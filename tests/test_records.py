"""The durable history: alarms, and who commanded what."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.records import RecordStore


def _settings(fake, tmp_path, **extra):
    return config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        **extra,
    })


@pytest.fixture
def client(fake, tmp_path):
    app_mod.create_app(_settings(fake, tmp_path))
    with TestClient(app_mod.app) as c:
        app_mod.control._leases.clear()
        yield c
        app_mod.control._leases.clear()


def _wait(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        got = predicate()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError("condition never became true")


def _describe(code):
    return {"code": code, "known": code == 22,
            "description": "joint limit" if code == 22 else None}


class TestStore:
    def _store(self, tmp_path, **kw):
        return RecordStore(tmp_path / "records.sqlite3", describe=_describe,
                           **kw)

    def test_nothing_is_created_until_something_is_recorded(self, tmp_path):
        s = RecordStore(tmp_path / "sub" / "records.sqlite3")
        assert not (tmp_path / "sub").exists(), (
            "importing the gateway must not create files in a directory "
            "nobody chose")
        s.close()

    def test_commands_and_edges_share_one_sequence(self, tmp_path):
        s = self._store(tmp_path)
        s.on_bus_event({"seq": 1, "ts": 10.0, "kind": "audit.motion.jog",
                        "action": "motion.jog", "actor": "ana", "joint": 2})
        s.on_bus_event({"seq": 2, "ts": 11.0, "kind": "program.state",
                        "was": 1, "now": 2})
        s.flush()
        rows = s.events()
        assert [(r["kind"], r["source"], r["actor"]) for r in rows] == [
            ("motion.jog", "command", "ana"), ("program.state", "edge", None)]
        assert rows[0]["data"] == {"joint": 2}
        assert rows[0]["id"] < rows[1]["id"]

    def test_ids_continue_across_a_restart(self, tmp_path):
        s = self._store(tmp_path)
        s.on_bus_event({"ts": 1.0, "kind": "audit.motion.stop"})
        s.flush()
        first = s.events()[-1]["id"]
        s.close()
        s2 = self._store(tmp_path)
        s2.on_bus_event({"ts": 2.0, "kind": "audit.motion.stop"})
        s2.flush()
        assert [r["id"] for r in s2.events(after=first)] == [first + 1], (
            "a cursor kept by a consumer must stay valid when the gateway "
            "restarts")

    def test_motion_commands_carry_the_pose_they_started_from(self, tmp_path):
        s = self._store(tmp_path, snapshot=lambda: {
            "joints": [1.23456, 2, 3, 4, 5, 6], "tcp": [10, 20, 30, 0, 0, 0]})
        s.on_bus_event({"ts": 1.0, "kind": "audit.motion.jog", "joint": 1})
        s.on_bus_event({"ts": 2.0, "kind": "audit.poses.capture"})
        s.flush()
        jog, capture = s.events()
        assert jog["data"]["at"]["joints"][0] == 1.235
        assert "at" not in capture["data"]
        assert [r["kind"] for r in s.events(motion=True)] == ["motion.jog"]

    def test_kind_filter_takes_a_family_or_an_exact_kind(self, tmp_path):
        s = self._store(tmp_path)
        for kind in ("motion.jog", "motion.stop", "program.upload"):
            s.on_bus_event({"ts": 1.0, "kind": f"audit.{kind}"})
        s.flush()
        assert len(s.events(kind="motion")) == 2
        assert len(s.events(kind="motion.stop")) == 1

    def test_old_events_are_trimmed_and_alarms_are_not(self, tmp_path):
        s = self._store(tmp_path, max_events=100)
        s.observe_fault(0, 0)
        s.observe_fault(1, 22)
        for i in range(1000):
            s.on_bus_event({"ts": float(i), "kind": "audit.motion.jog"})
        s.flush()
        assert len(s.events(limit=2000)) <= 600
        assert len(s.alarms()) == 1

    def test_a_fault_opens_and_closes_one_alarm(self, tmp_path):
        s = self._store(tmp_path, snapshot=lambda: {
            "joints": [0] * 6, "tcp": [0] * 6, "program_state": 2,
            "loaded_program_truncated": "paint.lua\x00\x00"})
        s.observe_fault(0, 0)
        s.on_bus_event({"ts": time.time(), "kind": "audit.motion.jog",
                        "actor": "ana", "joint": 3})
        s.flush()
        s.observe_fault(1, 22)
        s.observe_fault(1, 22)          # the same reading again: no new row
        (a,) = s.alarms()
        assert a["active"] and a["code"] == "1/22"
        assert a["text"] == "joint limit" and a["known"]
        assert a["how_seen"] == "latched"
        assert a["context"]["loaded_program"] == "paint.lua"
        assert a["context"]["program_state"] == 2
        assert [c["kind"] for c in a["context"]["commands_before"]] == [
            "motion.jog"], "the commands before a fault are its context"
        s.on_bus_event({"ts": time.time(), "kind": "recording.dumped",
                        "file": "fault-x.jsonl"})
        s.observe_fault(0, 0)
        (a,) = s.alarms()
        assert not a["active"] and a["duration_s"] is not None
        assert a["recording"] == "fault-x.jsonl"
        assert "outside this gateway" in a["how_cleared"]

    def test_a_reset_through_the_gateway_is_named_as_the_cause(self, tmp_path):
        s = self._store(tmp_path)
        s.observe_fault(0, 0)
        s.observe_fault(1, 22)
        s.on_bus_event({"ts": time.time(), "kind": "audit.errors.reset",
                        "actor": "ana"})
        s.observe_fault(0, 0)
        assert s.alarms()[0]["how_cleared"] == (
            "reset through the gateway by ana")

    def test_a_fault_already_latched_at_startup_is_recorded(self, tmp_path):
        """The first reading is not an edge, and a restart is exactly when
        someone is looking."""
        s = self._store(tmp_path)
        s.observe_fault(1, 22)
        (a,) = s.alarms()
        assert a["how_seen"] == "already latched when the gateway started"

    def test_the_same_fault_across_a_restart_stays_one_alarm(self, tmp_path):
        s = self._store(tmp_path)
        s.observe_fault(1, 22)
        s.close()
        s2 = self._store(tmp_path)
        s2.observe_fault(1, 22)
        assert len(s2.alarms()) == 1 and s2.alarms()[0]["active"]

    def test_a_fault_that_cleared_while_down_is_closed(self, tmp_path):
        s = self._store(tmp_path)
        s.observe_fault(1, 22)
        s.close()
        s2 = self._store(tmp_path)
        s2.observe_fault(0, 0)
        (a,) = s2.alarms()
        assert not a["active"]
        assert a["how_cleared"] == "while the gateway was not running"

    def test_one_fault_replacing_another_is_two_alarms(self, tmp_path):
        s = self._store(tmp_path)
        s.observe_fault(0, 0)
        s.observe_fault(1, 22)
        s.observe_fault(1, 30)
        new, old = s.alarms()
        assert old["how_cleared"] == "replaced by another fault"
        assert new["active"] and new["how_seen"] == "followed another fault"

    def test_summary_ranks_by_count(self, tmp_path):
        s = self._store(tmp_path)
        s.observe_fault(0, 0)
        for code in (22, 30, 22, 22):
            s.observe_fault(1, code)
            s.observe_fault(0, 0)
        top = s.summary(0.0)
        assert [(c["code"], c["count"]) for c in top] == [
            ("1/22", 3), ("1/30", 1)]

    def test_an_unwritable_path_is_reported_not_raised(self, tmp_path):
        blocker = tmp_path / "file"
        blocker.write_text("x")
        s = RecordStore(blocker / "records.sqlite3")
        s.on_bus_event({"ts": 1.0, "kind": "audit.motion.jog"})
        s.observe_fault(1, 22)
        s.flush()
        h = s.health()
        assert h["durable"] is False and h["last_error"]
        assert s.events() == [] and s.alarms() == []


class TestRoutes:
    def test_a_jog_lands_in_the_durable_motion_history(self, client):
        r = client.post("/api/v1/motion/jog",
                        json={"joint": 1, "direction": 1, "step": 1.0,
                              "vel": 5.0})
        # The simulated arm is not enabled, so the controller refuses the jog
        # itself. The history records what the gateway accepted and sent.
        assert r.status_code in (200, 503), r.text
        app_mod.records.flush()
        d = client.get("/api/v1/history/motion").json()
        jog = next(e for e in d["events"] if e["kind"] == "motion.jog")
        assert jog["data"]["joint"] == 1
        assert len(jog["data"]["at"]["joints"]) == 6
        assert d["durable"] is True

    def test_history_survives_a_restart(self, client, fake, tmp_path):
        client.post("/api/v1/motion/stop")
        app_mod.records.flush()
        before = client.get("/api/v1/history").json()
        assert before["count"] >= 1
        app_mod.create_app(_settings(fake, tmp_path))
        with TestClient(app_mod.app) as again:
            after = again.get("/api/v1/history").json()
        assert [e["id"] for e in after["events"]][:before["count"]] == [
            e["id"] for e in before["events"]]

    def test_the_cursor_returns_only_newer_rows(self, client):
        client.post("/api/v1/motion/stop")
        app_mod.records.flush()
        first = client.get("/api/v1/history").json()
        again = client.get("/api/v1/history",
                           params={"after": first["next_after"]}).json()
        assert again["count"] == 0
        assert again["next_after"] == first["next_after"]

    def test_a_fault_becomes_an_alarm_with_its_dump(self, client, fake):
        _wait(lambda: app_mod.records.health()["events"] is not None
              and app_mod._errors.get("ok"))
        fake.trip_fault(1, 22)
        alarm = _wait(lambda: client.get(
            "/api/v1/alarms", params={"active": True}).json()["alarms"])[0]
        assert alarm["code"] == "1/22"
        fake.clear_fault()
        _wait(lambda: not client.get(
            "/api/v1/alarms", params={"active": True}).json()["alarms"])
        one = client.get(f"/api/v1/alarms/{alarm['id']}").json()
        assert one["duration_s"] is not None
        assert set(one["explain"]) == {"fault", "main", "sub"}
        assert one["explain"]["fault"]["description"] == (
            "JOG joint command limit exceeded")
        if one["recording"]:
            assert one["recording"]["download"].startswith(
                "/api/v1/recordings/fault-")
        summary = client.get("/api/v1/alarms/summary").json()
        assert summary["total"] == 1
        assert summary["codes"][0]["code"] == "1/22"

    def test_unknown_alarm_is_404(self, client):
        assert client.get("/api/v1/alarms/999").status_code == 404

    def test_health_reports_the_history(self, client):
        h = client.get("/api/v1/system/health").json()
        assert h["records"]["file"].endswith("records.sqlite3")
        assert h["records"]["dropped"] == 0
