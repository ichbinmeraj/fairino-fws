"""Commissioning the force sensor: five steps in order, and one record.

Every part of a force sensor's setup had a route, and nothing said which
comes first or whether it was done. `GET /force/commissioning` answers both
from the gateway's own record, and `POST /force/commissioning/verify` adds
the one step that checks the sensor against something outside itself: a
known weight.
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import force_commission as fc

G = 9.80665


class TestTheWeight:
    def test_the_right_weight_passes_whichever_way_the_sensor_points(self):
        down = fc.check_weight(2.0, [0.1, -0.2, 0.3], [0.1, -0.2, 0.3 - 2 * G])
        assert down["verdict"] == "pass" and down["measured_n"] == 19.613
        along_x = fc.check_weight(2.0, [0.0, 0.0, 0.0], [2 * G, 0.0, 0.0])
        assert along_x["verdict"] == "pass"
        assert along_x["measured_mass_kg"] == 2.0

    def test_the_limit_is_the_larger_of_half_a_newton_and_five_percent(self):
        # 0.5 kg weighs 4.9 N: 5 % is 0.25 N, so half a newton decides.
        assert fc.check_weight(0.5, [0, 0, 0], [0, 0, -4.9 - 0.45])["verdict"] == "pass"
        assert fc.check_weight(0.5, [0, 0, 0], [0, 0, -4.9 - 0.55])["verdict"] == "fail"
        # 5 kg weighs 49.03 N: 5 % is 2.45 N.
        assert fc.check_weight(5.0, [0, 0, 0], [0, 0, -51.3])["verdict"] == "pass"
        assert fc.check_weight(5.0, [0, 0, 0], [0, 0, -51.7])["verdict"] == "fail"

    def test_too_much_and_too_little_are_said_apart(self):
        more = fc.check_weight(1.0, [0, 0, 0], [0, 0, -12.0])
        less = fc.check_weight(1.0, [0, 0, 0], [0, 0, -7.0])
        assert "more than it should" in more["detail"] and more["error_n"] > 0
        assert "less than it should" in less["detail"] and less["error_n"] < 0
        assert less["error_percent"] == pytest.approx(-28.6, abs=0.1)

    def test_a_sensor_that_saw_nothing_is_not_called_inaccurate(self):
        out = fc.check_weight(2.0, [0, 0, 0], [0.0, 0.1, -0.2])
        assert out["verdict"] == "no_change"
        assert "did not see it" in out["detail"]

    def test_the_limits_are_said_to_be_chosen(self):
        assert "chosen, not measured" in fc.check_weight(
            1.0, [0, 0, 0], [0, 0, -9.8])["tolerance_note"]


def held(at, **more):
    return {"at": at, **more}


class TestTheSteps:
    def test_nothing_on_record_is_five_steps_to_do(self):
        s = fc.summary(mount=None, reference=None, payload=None, zero=None,
                       verify=None)
        assert [x["id"] for x in s["steps"]] == [
            "mount", "frame", "payload", "zero", "verify"]
        assert {x["state"] for x in s["steps"]} == {"todo"}
        assert s["next"] == "mount" and s["complete"] is False

    def test_done_in_order_is_complete(self):
        s = fc.summary(
            mount=held(1, slot=10, offset=[0, 0, 35, 0, 0, 0],
                       mount_angle_deg=0, install="robot end"),
            reference=held(2, frame="tool"),
            payload=held(3, mass_kg=1.2, cog_mm=[0, 0, 40]),
            zero=held(4, joints=[0] * 6), verify=held(5, verdict="pass"))
        assert s["complete"] is True and s["next"] is None
        assert {x["state"] for x in s["steps"]} == {"done"}

    def test_a_later_payload_makes_the_zero_and_the_check_old(self):
        s = fc.summary(mount=held(1, slot=10), reference=held(2, frame="tool"),
                       payload=held(9), zero=held(4), verify=held(5, verdict="pass"))
        states = {x["id"]: x["state"] for x in s["steps"]}
        assert states == {"mount": "done", "frame": "done", "payload": "done",
                          "zero": "redo", "verify": "redo"}
        assert s["next"] == "zero"
        zero = s["steps"][3]
        assert "Tell it what hangs below it" in zero["detail"]

    def test_a_step_done_out_of_order_does_not_skip_the_earlier_ones(self):
        s = fc.summary(mount=None, reference=None, payload=None,
                       zero=held(4), verify=None)
        assert s["next"] == "mount"
        assert s["steps"][3]["state"] == "done"

    def test_a_check_that_did_not_pass_is_not_done(self):
        s = fc.summary(mount=held(1, slot=10), reference=held(2, frame="tool"),
                       payload=held(3), zero=held(4),
                       verify=held(5, verdict="fail", detail="2 N less"))
        assert s["steps"][4]["state"] == "failed"
        assert s["complete"] is False and s["next"] == "verify"

    def test_the_sensor_record_has_the_settings_and_nothing_of_the_steps(self):
        s = fc.summary(
            mount=held(1, slot=10, offset=[0, 0, 35, 0, 0, 12],
                       mount_angle_deg=12, install="robot end",
                       written_by="meri"),
            reference=held(2, frame="base"),
            payload=held(3, mass_kg=1.2, cog_mm=[0, 0, 40]),
            zero=held(4, joints=[1] * 6, reading=[0] * 6),
            verify=held(5, verdict="pass", known_mass_kg=2.0, measured_n=19.6,
                        expected_n=19.613, error_n=-0.013, joints=[1] * 6))
        assert s["sensor"] == {
            "mount": {"slot": 10, "offset": [0, 0, 35, 0, 0, 12],
                      "mount_angle_deg": 12, "install": "robot end"},
            "reference_frame": "base",
            "payload_kg": 1.2, "payload_cog_mm": [0, 0, 40],
            "zero": {"at": 4, "joints": [1] * 6},
            "verify": {"at": 5, "verdict": "pass", "known_mass_kg": 2.0,
                       "measured_n": 19.6, "expected_n": 19.613,
                       "error_n": -0.013, "joints": [1] * 6},
        }


@pytest.fixture
def client(fake, tmp_path):
    settings = config_mod.load(**{
        "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path)})
    app_mod.create_app(settings)
    with TestClient(app_mod.app) as c:
        yield c


def live_fz(client, want):
    """Wait until the gateway's stream carries the reading asked for."""
    for _ in range(100):
        fz = client.get("/api/v1/sensors/force").json()["force_n"]["fz"]
        if abs(fz - want) < 0.01:
            return
        time.sleep(0.05)
    raise AssertionError(f"fz stayed at {fz}, wanted {want}")


def states(client):
    d = client.get("/api/v1/force/commissioning").json()
    return {s["id"]: s["state"] for s in d["steps"]}, d


class TestTheRoutes:
    def test_the_existing_routes_fill_the_steps_in(self, client, fake):
        st, d = states(client)
        assert set(st.values()) == {"todo"} and d["next"] == "mount"

        client.put("/api/v1/frames/tool/10", json={
            "offset": [0, 0, 35.5, 0, 0, 0], "frame_type": 1, "install": 0,
            "confirm": True}).raise_for_status()
        client.put("/api/v1/force/reference",
                   json={"frame": "tool", "confirm": True}).raise_for_status()
        client.put("/api/v1/force/payload", json={
            "mass_kg": 1.25, "cog_mm": [0, 0, 40], "confirm": True}
        ).raise_for_status()
        client.post("/api/v1/force/zero",
                    json={"confirm": True}).raise_for_status()
        st, d = states(client)
        assert st == {"mount": "done", "frame": "done", "payload": "done",
                      "zero": "done", "verify": "todo"}
        assert d["next"] == "verify"
        assert d["sensor"]["mount"]["slot"] == 10
        assert d["sensor"]["mount"]["offset"][2] == 35.5
        assert d["sensor"]["reference_frame"] == "tool"
        assert d["sensor"]["payload_kg"] == 1.25
        assert d["sensor"]["payload_cog_mm"] == [0, 0, 40]

    def test_a_hung_weight_passes_and_completes_the_record(self, client, fake):
        for path, body in (
                ("/api/v1/frames/tool/10", {"offset": [0, 0, 35.5, 0, 0, 0],
                                            "frame_type": 1, "install": 0}),
                ("/api/v1/force/reference", {"frame": "tool"}),
                ("/api/v1/force/payload", {"mass_kg": 1.25})):
            client.put(path, json={**body, "confirm": True}).raise_for_status()
        client.post("/api/v1/force/zero",
                    json={"confirm": True}).raise_for_status()
        before = client.get("/api/v1/sensors/force").json()["force_n"]
        fake.hang_weight(2.0)
        live_fz(client, -2 * G)
        calls = len(fake.calls)
        # `after` left out: the gateway takes the live reading itself.
        r = client.post("/api/v1/force/commissioning/verify", json={
            "known_mass_kg": 2.0,
            "before": [before["fx"], before["fy"], before["fz"]]})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["verdict"] == "pass" and d["measured_n"] == 19.613
        assert d["joints"] and d["commissioning"]["complete"] is True
        # Nothing was written to the controller for it.
        sent = [c[0] for c in fake.calls[calls:]]
        assert not [m for m in sent if m.startswith(("Set", "FT_Set"))]

        # The wrong mass for the same reading does not pass, and the record
        # says so.
        r = client.post("/api/v1/force/commissioning/verify", json={
            "known_mass_kg": 3.0, "before": [0, 0, 0],
            "after": [0, 0, -2 * G]})
        assert r.json()["verdict"] == "fail"
        st, d = states(client)
        assert st["verify"] == "failed" and d["complete"] is False

    def test_doing_the_payload_again_makes_the_later_steps_old(self, client):
        client.put("/api/v1/force/payload", json={
            "mass_kg": 1.0, "confirm": True}).raise_for_status()
        client.post("/api/v1/force/zero",
                    json={"confirm": True}).raise_for_status()
        assert states(client)[0]["zero"] == "done"
        time.sleep(0.02)
        client.put("/api/v1/force/payload", json={
            "mass_kg": 1.4, "confirm": True}).raise_for_status()
        assert states(client)[0]["zero"] == "redo"

    def test_a_check_is_refused_while_a_program_runs(self, client, fake):
        fake.state.program_state = 2
        for _ in range(100):
            if client.get("/api/v1/state").json().get("program_state") == 2:
                break
            time.sleep(0.05)
        r = client.post("/api/v1/force/commissioning/verify", json={
            "known_mass_kg": 2.0, "before": [0, 0, 0], "after": [0, 0, -19.6]})
        assert r.status_code == 409 and "arm still" in r.json()["detail"]
        assert states(client)[0]["verify"] == "todo"

    @pytest.mark.parametrize("body", [
        {"known_mass_kg": 0, "before": [0, 0, 0]},
        {"known_mass_kg": 2.0, "before": [0, 0]},
        {"known_mass_kg": 2.0},
        {"known_mass_kg": 2.0, "before": [0, 0, 0], "after": [0, 0]},
    ])
    def test_a_body_that_cannot_be_a_check_is_refused(self, client, body):
        r = client.post("/api/v1/force/commissioning/verify", json=body)
        assert r.status_code == 422


class TestTheSimulatedSensor:
    """What the simulator's reading does, so the page can be tried on it."""

    def test_zero_takes_the_reading_and_a_weight_shows_after_it(
            self, client, fake):
        fake.set_force([0.5, -0.2, -12.0, 0.0, 0.0, 0.0])
        live_fz(client, -12.0)
        client.post("/api/v1/force/zero",
                    json={"confirm": True}).raise_for_status()
        live_fz(client, 0.0)
        fake.hang_weight(1.0)
        live_fz(client, -G)
        fake.hang_weight(0)
        live_fz(client, 0.0)
        # What set_force put there is still below the zero.
        assert fake.state.ft[2] == -12.0


def test_keeping_a_check_needs_control_like_every_write(fake, tmp_path):
    settings = config_mod.load(**{
        "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        "safety.require_lease_for_writes": True})
    app_mod.create_app(settings)
    app_mod.control._leases.clear()
    body = {"known_mass_kg": 2.0, "before": [0, 0, 0], "after": [0, 0, -19.6]}
    try:
        with TestClient(app_mod.app) as c:
            r = c.post("/api/v1/force/commissioning/verify", json=body)
            assert r.status_code == 428
            assert fc.load(tmp_path) is None
            token = c.post("/api/v1/control", json={
                "client_id": "dash", "domains": ["config"]}).json()["token"]
            r = c.post("/api/v1/force/commissioning/verify", json=body,
                       headers={"X-FWS-Control-Token": token})
            assert r.status_code == 200 and r.json()["by"] == "dash"
    finally:
        app_mod.control.require_lease = False
