"""Hand-guide mode: entering is guarded, leaving never is, every stop leaves.

Everything runs against the simulated controller. Nothing here moves a robot.
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import handguide as hg

API = "/api/v1"


@pytest.fixture
def client(fake, tmp_path):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    with TestClient(app_mod.app) as c:
        app_mod.control._leases.clear()
        deadline = time.time() + 3
        while time.time() < deadline and not c.get(
                f"{API}/state").json().get("joints"):
            time.sleep(0.05)
        yield c
        app_mod.control._leases.clear()


def _lease(c):
    tok = c.post(f"{API}/control", json={
        "client_id": "meri", "domains": ["motion", "config"],
    }).json()["token"]
    return {"X-FWS-Control-Token": tok}


def _manual(c, h=None):
    r = c.put(f"{API}/robot/mode", headers=h or {},
              json={"mode": "manual", "confirm": True})
    assert r.status_code == 200, r.text


def _enter(c, h=None):
    return c.post(f"{API}/handguide/enter", headers=h or {},
                  json={"confirm": True})


def _switches(fake):
    return [tuple(c[1]) for c in fake.calls if c[0] == "DragTeachSwitch"]


def _wait(pred, timeout=4.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.05)
    return False


class TestEntering:
    def test_the_state_says_what_stands_in_the_way(self, client, fake):
        body = client.get(f"{API}/handguide").json()
        assert body["session"] is None and body["active"] is False
        assert body["can_enter"] is False
        assert [b["code"] for b in body["blockers"]] == ["mode"]
        assert body["firmware"]["supported"] is True
        _manual(client)
        body = client.get(f"{API}/handguide").json()
        assert body["can_enter"] is True and body["mode"] == "manual"

    def test_it_is_entered_from_manual_mode_only(self, client, fake):
        r = _enter(client)
        assert r.status_code == 409
        assert "MANUAL" in r.json()["detail"]["message"]
        client.put(f"{API}/robot/mode",
                   json={"mode": "auto", "confirm": True})
        r = _enter(client)
        assert r.status_code == 409
        assert "AUTOMATIC" in r.json()["detail"]["message"]
        assert _switches(fake) == []

    def test_the_confirmation_shows_the_payload(self, client, fake):
        _manual(client)
        fake.state.payload_kg = 2.5
        r = client.post(f"{API}/handguide/enter", json={})
        assert r.status_code == 400
        d = r.json()["detail"]
        assert "2.5 kg" in d["message"] and "drifts or drops" in d["message"]
        assert d["warnings"] == [] and _switches(fake) == []

    def test_an_unset_payload_is_called_out(self, client, fake):
        _manual(client)
        fake.state.payload_kg = 0.0
        r = client.post(f"{API}/handguide/enter", json={})
        assert "0 kg" in r.json()["detail"]["warnings"][0]
        assert client.get(f"{API}/handguide").json()["warnings"]

    def test_not_while_a_program_runs_or_on_a_fault(self, client, fake):
        _manual(client)
        fake.state.program_state = 2
        r = _enter(client)
        assert r.status_code == 409
        assert "running" in r.json()["detail"]["message"]
        fake.state.program_state = 1
        fake.trip_fault()
        r = _enter(client)
        assert r.status_code == 409
        assert "faulted" in r.json()["detail"]["message"]
        assert _switches(fake) == []

    def test_entering_needs_control_when_someone_else_holds_it(
            self, client, fake):
        _manual(client)
        app_mod.control.acquire("someone-else", ["motion"])
        assert _enter(client).status_code in (423, 428)
        assert _switches(fake) == []

    def test_enter_opens_a_session_and_is_audited_first(self, client, fake):
        h = _lease(client)
        _manual(client, h)
        r = _enter(client, h)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["active"] is True and body["session"]["by"] == "meri"
        assert _switches(fake) == [(1,)] and fake.state.drag_teach
        state = client.get(f"{API}/handguide").json()
        assert state["active"] is True and state["session"]["points"] == []
        assert state["can_enter"] is False
        actions = [e["action"] for e in app_mod.audit.recent(50)]
        assert "handguide.enter" in actions

    def test_a_refusal_by_the_controller_is_not_a_session(
            self, client, fake):
        _manual(client)

        def DragTeachSwitch(on):
            return 30
        fake._rpc.register_function(DragTeachSwitch)
        r = _enter(client)
        assert r.status_code == 502 and "NOT made compliant" in r.json()[
            "detail"]
        assert client.get(f"{API}/handguide").json()["session"] is None

    def test_a_mode_entered_on_the_pendant_is_adopted_not_resent(
            self, client, fake):
        _manual(client)
        fake.state.drag_teach = True
        r = _enter(client)
        assert r.status_code == 200 and r.json()["adopted"] is True
        assert _switches(fake) == []

    def test_firmware_without_the_call_is_refused(self, client, fake,
                                                  monkeypatch):
        _manual(client)
        monkeypatch.setattr(hg, "firmware_view", lambda d: {
            "software": "v0", "calls": {}, "supported": False,
            "note": "DragTeachSwitch is not in the SDK for v0"})
        r = _enter(client)
        assert r.status_code == 409
        assert r.json()["detail"]["blockers"][0]["code"] == "firmware"


class TestLeaving:
    def test_leaving_is_never_held_up_by_someone_elses_lease(
            self, client, fake):
        h = _lease(client)
        _manual(client, h)
        assert _enter(client, h).status_code == 200
        r = client.post(f"{API}/handguide/exit")        # no token at all
        assert r.status_code == 200 and r.json()["active"] is False
        assert _switches(fake)[-1] == (0,)
        assert client.get(f"{API}/handguide").json()["session"] is None

    def test_exit_works_with_no_session(self, client, fake):
        fake.state.drag_teach = True
        r = client.post(f"{API}/handguide/exit")
        assert r.status_code == 200 and not fake.state.drag_teach

    def test_a_stop_leaves_hand_guide(self, client, fake):
        h = _lease(client)
        _manual(client, h)
        _enter(client, h)
        r = client.post(f"{API}/safety/stop")
        assert r.status_code == 200, r.text
        assert not fake.state.drag_teach
        state = client.get(f"{API}/handguide").json()
        assert state["session"] is None
        assert state["last_exit"]["reason"] == "a stop was issued"

    def test_a_stop_outside_hand_guide_sends_no_switch(self, client, fake):
        client.post(f"{API}/safety/stop")
        assert _switches(fake) == []

    def test_releasing_control_leaves_hand_guide(self, client, fake):
        h = _lease(client)
        _manual(client, h)
        _enter(client, h)
        client.delete(f"{API}/control", headers=h)
        app_mod.control._leases.clear()
        assert _wait(lambda: not fake.state.drag_teach)
        last = client.get(f"{API}/handguide").json()["last_exit"]
        assert "released or lost" in last["reason"] or "lapsed" in last[
            "reason"]

    def test_a_stale_status_stream_leaves_hand_guide(self, client, fake,
                                                     monkeypatch):
        h = _lease(client)
        _manual(client, h)
        _enter(client, h)
        monkeypatch.setattr(hg, "STALE_EXIT_S", -1.0)   # every frame is old
        assert _wait(lambda: not fake.state.drag_teach)
        assert "stale" in client.get(
            f"{API}/handguide").json()["last_exit"]["reason"]

    def test_the_controller_leaving_by_itself_closes_the_session(
            self, client, fake, monkeypatch):
        monkeypatch.setattr(hg, "QUERY_EVERY_S", 0.05)
        h = _lease(client)
        _manual(client, h)
        _enter(client, h)
        fake.state.drag_teach = False                    # pendant, fault
        assert _wait(lambda: client.get(
            f"{API}/handguide?detail=false").json()["session"] is None)
        assert _switches(fake) == [(1,)]                 # nothing re-sent
        assert "by itself" in client.get(
            f"{API}/handguide").json()["last_exit"]["reason"]

    def test_a_failed_exit_says_so(self, client, fake):
        h = _lease(client)
        _manual(client, h)
        _enter(client, h)

        def DragTeachSwitch(on):
            return 30
        fake._rpc.register_function(DragTeachSwitch)
        r = client.post(f"{API}/handguide/exit")
        assert r.status_code == 502
        assert "keep a hand on it" in r.json()["detail"]["message"]


class TestRecordingPoints:
    def test_points_need_an_open_session(self, client):
        r = client.post(f"{API}/handguide/points", json={})
        assert r.status_code == 409

    def test_points_are_named_in_order_from_the_live_pose(
            self, client, fake):
        h = _lease(client)
        _manual(client, h)
        _enter(client, h)
        r = client.post(f"{API}/handguide/points", headers=h, json={})
        assert r.status_code == 201, r.text
        assert r.json()["pose"]["name"] == "hg_001"
        fake.state.joints[0] += 15                       # the hand moves it
        assert _wait(lambda: abs(client.get(f"{API}/state").json()[
            "joints"][0] - fake.state.joints[0]) < 0.01)
        r = client.post(f"{API}/handguide/points", headers=h, json={})
        second = r.json()
        assert second["pose"]["name"] == "hg_002"
        assert second["points"] == ["hg_001", "hg_002"]
        assert second["pose"]["joints"][0] == pytest.approx(
            fake.state.joints[0])
        assert client.get(f"{API}/poses/hg_001").status_code == 200

    def test_a_point_can_go_straight_into_a_sequence(self, client, fake):
        h = _lease(client)
        _manual(client, h)
        _enter(client, h)
        for _ in range(2):
            r = client.post(f"{API}/handguide/points", headers=h,
                            json={"sequence": "taught", "speed": 15})
            assert r.status_code == 201, r.text
        assert r.json()["appended"]["steps"] == 2
        seq = client.get(f"{API}/sequences/taught").json()
        assert [s["pose"] for s in seq["steps"]] == ["hg_001", "hg_002"]
        assert seq["steps"][0]["speed"] == 15

    def test_a_taken_name_is_refused(self, client, fake):
        h = _lease(client)
        _manual(client, h)
        _enter(client, h)
        client.post(f"{API}/handguide/points", headers=h,
                    json={"name": "pick"})
        r = client.post(f"{API}/handguide/points", headers=h,
                        json={"name": "pick"})
        assert r.status_code == 409

    def test_another_client_cannot_record_into_the_session(
            self, client, fake):
        h = _lease(client)
        _manual(client, h)
        _enter(client, h)
        r = client.post(f"{API}/handguide/points", json={})
        assert r.status_code in (423, 428)
