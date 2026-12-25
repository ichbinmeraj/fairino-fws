"""Zones through the HTTP API, against the simulator.

The property under test everywhere: a refused move never reaches the wire.
Each refusal is followed by a look at what the fake controller received.
"""
from __future__ import annotations

import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import driver as driver_mod
from fws.testing import kinematics
from fws.testing.fake_controller import DEFAULT_TOOL

FR5 = kinematics.arm("fr5")


def _forward(joints):
    """The simulator's TCP for `joints`: the FR5 with its 50 mm tool."""
    return FR5.forward(joints, DEFAULT_TOOL)


def _client(fake, tmp_path, **over):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        **over,
    }))
    return TestClient(app_mod.app)


def _ready(c):
    """A lease, an enabled arm, and fresh telemetry."""
    app_mod.control._leases.clear()
    token = c.post("/api/v1/control", json={"client_id": "t"}).json()["token"]
    h = {"X-FWS-Control-Token": token}
    c.post("/api/v1/robot/enable", json={"enable": True, "confirm": True},
           headers=h)
    deadline = time.time() + 3
    while time.time() < deadline:
        if c.get("/api/v1/zones/status").json()["fresh"]:
            return h
        time.sleep(0.05)
    raise AssertionError("telemetry never became fresh")


def _tcp(c):
    return _forward(c.get("/api/v1/zones/status").json()["joints"])


def _wall_ahead_of_j1(c, direction=1):
    """A box the tool swings into when J1 turns `direction` by ~12 deg."""
    j = c.get("/api/v1/zones/status").json()["joints"]
    j[0] += 20 if direction else -20
    x, y, z = _forward(j)[:3]
    return {"shape": "box", "center": [x, y, z], "size": [40, 40, 400]}


def _jogs(fake):
    return [c for c in fake.calls if c[0] == "StartJOG"]


class TestEditing:
    def test_create_read_list(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            r = c.put("/api/v1/zones/table", json={
                "shape": "box", "center": [600, 0, -200],
                "size": [800, 1200, 100], "note": "sanding table"})
            assert r.status_code == 200, r.text
            assert r.json()["revision"] == 1 and not r.json()["replaced"]
            assert c.get("/api/v1/zones/table").json()["note"] == "sanding table"
            doc = c.get("/api/v1/zones").json()
            assert [z["name"] for z in doc["zones"]] == ["table"]
            assert doc["frame"] == "robot base"
            assert doc["body"]["model"] == "fr5"
            layers = {e["layer"]: e for e in doc["enforcement"]}
            assert "NOT a safety function" in layers["gateway"]["nature"]
            assert "controller" in layers

    def test_a_malformed_zone_names_the_field(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            r = c.put("/api/v1/zones/t", json={
                "shape": "box", "center": [0, 0, 0], "size": [0, 1, 1]})
            assert r.status_code == 422 and "size" in r.json()["detail"]

    def test_replacing_needs_overwrite_and_a_reason(self, fake, tmp_path):
        z = {"shape": "cylinder", "base": [900, 900, 0], "radius": 100,
             "height": 2000}
        with _client(fake, tmp_path) as c:
            assert c.put("/api/v1/zones/col", json=z).status_code == 200
            assert c.put("/api/v1/zones/col", json=z).status_code == 409
            assert c.put("/api/v1/zones/col", json={
                **z, "overwrite": True}).status_code == 400
            r = c.put("/api/v1/zones/col", json={
                **z, "radius": 50, "overwrite": True,
                "reason": "column was measured again"})
            assert r.status_code == 200 and r.json()["replaced"]
            ev = c.get("/api/v1/events", params={"action": "zones.put"}).json()
            assert "measured again" in str(ev["events"])

    def test_deleting_needs_confirm_and_a_reason(self, fake, tmp_path):
        z = {"shape": "plane", "point": [0, 0, -500], "normal": [0, 0, 1]}
        with _client(fake, tmp_path) as c:
            c.put("/api/v1/zones/floor", json=z)
            assert c.delete("/api/v1/zones/floor").status_code == 400
            assert c.delete("/api/v1/zones/floor",
                            params={"confirm": True}).status_code == 400
            r = c.delete("/api/v1/zones/floor", params={
                "confirm": True, "reason": "floor plate removed"})
            assert r.status_code == 200
            assert c.get("/api/v1/zones/floor").status_code == 404

    def test_read_only_gateway_refuses_edits(self, fake, tmp_path):
        with _client(fake, tmp_path, **{"server.read_only": True}) as c:
            r = c.put("/api/v1/zones/t", json={
                "shape": "box", "center": [0, 0, 0], "size": [1, 1, 1]})
            assert r.status_code == 403

    def test_another_clients_lease_blocks_an_edit(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            app_mod.control._leases.clear()
            c.post("/api/v1/control", json={"client_id": "other",
                                            "domains": ["config"]})
            r = c.put("/api/v1/zones/t", json={
                "shape": "box", "center": [0, 0, 0], "size": [1, 1, 1]})
            assert r.status_code == 428
            app_mod.control._leases.clear()


class TestJogsAreChecked:
    def test_with_no_zones_a_jog_is_untouched(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            h = _ready(c)
            r = c.post("/api/v1/motion/jog", headers=h, json={
                "joint": 1, "direction": 1, "step": 5, "vel": 10})
            assert r.status_code == 200 and r.json()["zones"] is None
            assert len(_jogs(fake)) == 1

    def test_a_joint_jog_into_a_zone_never_reaches_the_wire(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            h = _ready(c)
            c.put("/api/v1/zones/wall", json=_wall_ahead_of_j1(c))
            r = c.post("/api/v1/motion/jog", headers=h, json={
                "joint": 1, "direction": 1, "step": 12, "vel": 10})
            assert r.status_code == 409
            assert "wall" in r.json()["detail"]
            assert _jogs(fake) == []

    def test_the_same_jog_the_other_way_goes_through(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            h = _ready(c)
            c.put("/api/v1/zones/wall", json=_wall_ahead_of_j1(c))
            r = c.post("/api/v1/motion/jog", headers=h, json={
                "joint": 1, "direction": 0, "step": 12, "vel": 10})
            assert r.status_code == 200, r.text
            z = r.json()["zones"]
            assert z["allowed"] and z["code"] == "clear"
            assert z["zones_revision"] == 1
            assert len(_jogs(fake)) == 1

    def test_a_linear_jog_into_a_zone_never_reaches_the_wire(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            h = _ready(c)
            x, y, z = _tcp(c)[:3]
            c.put("/api/v1/zones/block", json={
                "shape": "box", "center": [x, y, z - 120],
                "size": [300, 300, 100]})
            r = c.post("/api/v1/motion/jog/linear", headers=h, json={
                "axis": 3, "direction": 0, "step": 40, "vel": 10})
            assert r.status_code == 409 and "block" in r.json()["detail"]
            assert _jogs(fake) == []
            up = c.post("/api/v1/motion/jog/linear", headers=h, json={
                "axis": 3, "direction": 1, "step": 40, "vel": 10})
            assert up.status_code == 200, up.text

    def test_a_disabled_zone_lets_the_jog_through(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            h = _ready(c)
            c.put("/api/v1/zones/wall", json={**_wall_ahead_of_j1(c),
                                             "enabled": False})
            r = c.post("/api/v1/motion/jog", headers=h, json={
                "joint": 1, "direction": 1, "step": 12, "vel": 10})
            assert r.status_code == 200

    def test_zones_switched_off_are_not_checked(self, fake, tmp_path):
        with _client(fake, tmp_path, **{"zones.enabled": False}) as c:
            h = _ready(c)
            c.put("/api/v1/zones/wall", json=_wall_ahead_of_j1(c))
            r = c.post("/api/v1/motion/jog", headers=h, json={
                "joint": 1, "direction": 1, "step": 12, "vel": 10})
            assert r.status_code == 200


class TestFailingClosed:
    def test_stale_telemetry_refuses_when_zones_exist(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            h = _ready(c)
            c.put("/api/v1/zones/far", json={
                "shape": "box", "center": [5000, 5000, 5000],
                "size": [10, 10, 10]})
            app_mod.telemetry._set(ts=time.time() - 60)
            app_mod.telemetry.close()
            time.sleep(0.2)
            app_mod.telemetry._set(ts=time.time() - 60)
            r = c.post("/api/v1/motion/jog", headers=h, json={
                "joint": 1, "direction": 1, "step": 5, "vel": 10})
            # The gateway's own stale-status guard answers first; either
            # way nothing is sent.
            assert r.status_code == 409
            assert _jogs(fake) == []
            # And the zone guard refuses by itself, whoever asks it.
            with pytest.raises(HTTPException) as e:
                app_mod.zone_guard.preflight(
                    [0.0] * 6, path="joint", what="a test move")
            assert e.value.status_code == 409 and "fresh" in e.value.detail

    def test_an_arm_with_no_geometry_refuses(self, fake, tmp_path):
        """The simulator reports an FR5; pretend it reported something this
        gateway has never measured."""
        with _client(fake, tmp_path, **{"zones.model": "auto"}) as c:
            h = _ready(c)
            c.put("/api/v1/zones/far", json={
                "shape": "box", "center": [5000, 5000, 5000],
                "size": [10, 10, 10]})
            app_mod.zone_guard._model_string = "FR99-X"
            r = c.post("/api/v1/motion/jog", headers=h, json={
                "joint": 1, "direction": 1, "step": 5, "vel": 10})
            assert r.status_code == 409 and "geometry" in r.json()["detail"]
            assert _jogs(fake) == []

    def test_a_corrupt_zone_file_refuses_motion(self, fake, tmp_path):
        (tmp_path / "zones.json").write_text("{ broken")
        with _client(fake, tmp_path) as c:
            h = _ready(c)
            r = c.post("/api/v1/motion/jog", headers=h, json={
                "joint": 1, "direction": 1, "step": 5, "vel": 10})
            assert r.status_code == 409
            assert "could not be read" in r.json()["detail"]
            assert _jogs(fake) == []
            assert c.get("/api/v1/zones").json()["blocked"]


class TestTheDryRun:
    def test_check_answers_without_moving(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            _ready(c)
            c.put("/api/v1/zones/wall", json=_wall_ahead_of_j1(c))
            j = c.get("/api/v1/zones/status").json()["joints"]
            hit = c.post("/api/v1/zones/check", json={
                "joints": [j[0] + 12, *j[1:]]}).json()
            assert not hit["allowed"] and hit["zone"] == "wall"
            assert hit["moved"] is False
            ok = c.post("/api/v1/zones/check", json={
                "joints": [j[0] - 12, *j[1:]]}).json()
            assert ok["allowed"]
            assert _jogs(fake) == []

    def test_check_takes_a_pose_and_solves_it(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            _ready(c)
            pose = _tcp(c)
            r = c.post("/api/v1/zones/check", json={"pose": pose,
                                                    "path": "point"})
            assert r.status_code == 200 and len(r.json()["target_joints"]) == 6

    def test_check_wants_exactly_one_target(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            assert c.post("/api/v1/zones/check", json={}).status_code == 422


class TestStatusAndTheMonitor:
    def test_status_reports_clearance_and_the_body(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            _ready(c)
            c.put("/api/v1/zones/wall", json=_wall_ahead_of_j1(c))
            s = c.get("/api/v1/zones/status").json()
            assert s["fresh"] and s["inside"] == []
            assert s["readings"][0]["zone"] == "wall"
            assert s["readings"][0]["clearance_mm"] > 0
            assert {cap["link"] for cap in s["capsules"]} >= {"tool"}

    def test_the_monitor_publishes_edges_and_can_stop(self, fake, tmp_path):
        # The background monitor is off: it shares monitor_state, and on a
        # slow runner it took the entry edge between the two calls below
        # (CI, 21 Dec 2026), so the test saw no event.
        with _client(fake, tmp_path, **{"zones.stop_on_entry": True,
                                        "zones.monitor": False}) as c:
            _ready(c)
            guard = app_mod.zone_guard
            events, stops, audits = [], [], []
            pub = lambda kind, **kw: events.append((kind, kw))      # noqa: E731
            stop = lambda: stops.append(1) or {"ok": True}          # noqa: E731
            aud = lambda action, **kw: audits.append(action)        # noqa: E731
            guard.monitor_state.update(inside={}, primed=False, joints=None)
            guard.monitor_once(pub, stop, aud)                # baseline
            x, y, z = _tcp(c)[:3]
            c.put("/api/v1/zones/here", json={
                "shape": "box", "center": [x, y, z], "size": [50, 50, 50]})
            # the arm "moved": the previous sample was somewhere else
            guard.monitor_state["joints"] = [
                v + 1 for v in guard.monitor_state["joints"]]
            guard.monitor_once(pub, stop, aud)
            assert events[-1][0] == "zone.entered"
            assert events[-1][1]["zone"] == "here"
            assert stops == [1] and audits == ["zones.stop"]
            c.delete("/api/v1/zones/here",
                     params={"confirm": True, "reason": "test over"})
            guard.monitor_once(pub, stop, aud)
            assert events[-1] == ("zone.left", {"zone": "here"})
            assert stops == [1]

    def test_its_record_says_what_the_stop_waited_for(self, fake, tmp_path):
        """The monitor records what the stop routine gave back, whole, so
        `link` is in the entry, under `results` (fws/stopping.py, _link)."""
        with _client(fake, tmp_path, **{"zones.stop_on_entry": True,
                                        "zones.monitor": False}) as c:
            _ready(c)
            guard = app_mod.zone_guard
            pub = lambda kind, **kw: None                           # noqa: E731
            guard.monitor_state.update(inside={}, primed=False, joints=None)
            guard.monitor_once(pub, app_mod._stop_all, app_mod.audit.record)
            x, y, z = _tcp(c)[:3]
            c.put("/api/v1/zones/here", json={
                "shape": "box", "center": [x, y, z], "size": [50, 50, 50]})
            guard.monitor_state["joints"] = [
                v + 1 for v in guard.monitor_state["joints"]]
            guard.monitor_once(pub, app_mod._stop_all, app_mod.audit.record)
            entry = next(e for e in app_mod.audit.recent(50)
                         if e["action"] == "zones.stop")
            assert set(entry["results"]["link"]) == {
                "waited_s", "behind", "ended", "took_s"}

    def test_the_stop_it_issues_is_no_background_call(self, fake, tmp_path):
        """A pass asks the controller which arm this is with the short
        background timeout, because nobody waits on it
        (tests/test_stop_is_never_held_up.py). That mark is around the
        question only: the stop is made as any other stop is."""
        with _client(fake, tmp_path, **{"zones.stop_on_entry": True,
                                        "zones.monitor": False}) as c:
            _ready(c)
            guard = app_mod.zone_guard
            marks = []

            def stop():
                marks.append(getattr(driver_mod._background, "timeout_s",
                                     None))
                return {"ok": True}

            quiet = lambda *a, **kw: None                           # noqa: E731
            guard.monitor_state.update(inside={}, primed=False, joints=None)
            guard.monitor_once(quiet, stop, quiet)            # baseline
            x, y, z = _tcp(c)[:3]
            c.put("/api/v1/zones/here", json={
                "shape": "box", "center": [x, y, z], "size": [50, 50, 50]})
            # the arm "moved": the previous sample was somewhere else
            guard.monitor_state["joints"] = [
                v + 1 for v in guard.monitor_state["joints"]]
            guard.monitor_once(quiet, stop, quiet)
            assert marks == [None]

    def test_inside_at_startup_is_reported_not_stopped(self, fake, tmp_path):
        with _client(fake, tmp_path, **{"zones.stop_on_entry": True}) as c:
            _ready(c)
            x, y, z = _tcp(c)[:3]
            c.put("/api/v1/zones/here", json={
                "shape": "box", "center": [x, y, z], "size": [50, 50, 50]})
            guard = app_mod.zone_guard
            events, stops = [], []
            guard.monitor_state.update(inside={}, primed=False, joints=None)
            guard.monitor_once(lambda k, **kw: events.append((k, kw)),
                               lambda: stops.append(1), lambda a, **kw: None)
            assert events and events[0][1]["at_startup"] is True
            assert stops == []


class TestProgramsAreChecked:
    SRC = ("MoveJ({j}, {p}, 0, 0, 20, 100, 100, 0, 0, 0, 0, -1, 0, 0, 0, 0, "
           "0, 0, 0)\n")

    def _program(self, joints):
        pose = _forward(joints)
        return self.SRC.format(j=", ".join(f"{v:.3f}" for v in joints),
                               p=", ".join(f"{v:.3f}" for v in pose))

    def test_validate_flags_a_target_inside_a_zone(self, fake, tmp_path):
        from fws import pathcheck
        with _client(fake, tmp_path) as c:
            _ready(c)
            c.put("/api/v1/zones/wall", json=_wall_ahead_of_j1(c))
            j = c.get("/api/v1/zones/status").json()["joints"]
            bad = [j[0] + 10, *j[1:]]
            d = app_mod.driver
            report = pathcheck.validate(
                self._program(bad),
                inverse_kin=lambda pose: d.inverse_kin(pose, 0, -1),
                forward_kin=d.forward_kin,
                joint_limits=d.joint_limits,
                zone_check=app_mod.zone_guard.program_checker())
            assert report["failed"] == 1 and not report["safe_to_run"]
            assert "wall" in report["failures"][0]["problems"][-1]
            assert report["zones"]["checked"] and report["zones"]["revision"] == 1

    def test_validate_passes_a_program_that_stays_clear(self, fake, tmp_path):
        from fws import pathcheck
        with _client(fake, tmp_path) as c:
            _ready(c)
            c.put("/api/v1/zones/wall", json=_wall_ahead_of_j1(c))
            j = c.get("/api/v1/zones/status").json()["joints"]
            d = app_mod.driver
            report = pathcheck.validate(
                self._program([j[0] - 10, *j[1:]]),
                inverse_kin=lambda pose: d.inverse_kin(pose, 0, -1),
                forward_kin=d.forward_kin,
                joint_limits=d.joint_limits,
                zone_check=app_mod.zone_guard.program_checker())
            assert report["failed"] == 0, report["failures"]
            assert report["passed"] == 1, report["unchecked_detail"]
            assert report["zones"]["paths_checked"] == 1

    def test_with_no_zones_validate_is_unchanged(self, fake, tmp_path):
        with _client(fake, tmp_path):
            assert app_mod.zone_guard.program_checker() is None


@pytest.fixture(autouse=True)
def _no_leftover_leases():
    app_mod.control._leases.clear()     # leases outlive create_app
    yield
    app_mod.control._leases.clear()
