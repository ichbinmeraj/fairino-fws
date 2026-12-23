"""Joint torque that nobody has confirmed yet is shown, labelled.

On an FR20 with robot software 3.9.8, read over CNDE, the controller sends
joint torque under its own name. Nothing had compared it with the
controller's own answer, so the gateway dropped it: the console's Joint
torque card stayed empty and GET /sensors/joint_torques answered "no torque
data", although the data was there (23 Dec 2026). The force block has the
same standing and is shown under `ft_unconfirmed`
(tests/test_unconfirmed_force_is_shown.py); joint torque had been left out.

A person may see a documented reading as long as it is labelled. Nothing
that decides or records may take it for a measurement: `joint_torque` stays
trusted-only.
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.testing import FakeController

# What each source makes of joint torque before anyone has looked at it.
CHECKED = "fr5-433"            # compared on site: trusted
CONTRADICTED = "fr20-429"      # did not match the controller: hidden
DOCUMENTED = "8083-657"        # where the manual puts it: shown, labelled
NAMED = "cnde"                 # sent under its own name: shown, labelled
UNCONFIRMED = (DOCUMENTED, NAMED)


def _wait(pred, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


@pytest.fixture(params=[CHECKED, CONTRADICTED, DOCUMENTED, NAMED])
def robot(request):
    kw = {"jog_start_latency_s": 0.05, "transfer_port_delay_s": 0.05}
    fake = {
        CHECKED: lambda: FakeController(frame_len=433, **kw),
        CONTRADICTED: lambda: FakeController(frame_len=429, **kw),
        DOCUMENTED: lambda: FakeController.for_release(
            "v3.9.8", has_cnde=False, **kw),
        NAMED: lambda: FakeController.for_release("v3.9.8", **kw),
    }[request.param]()
    fake.case = request.param
    with fake as c:
        time.sleep(0.15)
        yield c


@pytest.fixture
def client(robot, tmp_path):
    settings = {
        "robot.ip": robot.host,
        "robot.rpc_port": robot.rpc_port,
        "robot.telemetry_port": robot.stream_port,
        "robot.upload_port": robot.upload_port,
        "robot.download_port": robot.download_port,
        "server.data_dir": str(tmp_path),
        # The comparison with the controller's answers is not what is asked
        # about here, and it must not move a level while a test looks.
        "safety.cross_check_s": 0,
    }
    if robot.case == NAMED:
        settings["robot.cnde_port"] = robot.cnde_port
        settings["robot.telemetry_source"] = "cnde"
    app_mod.create_app(config_mod.load(**settings))
    with TestClient(app_mod.app) as c:
        app_mod.control._leases.clear()
        assert _wait(lambda: app_mod.telemetry.snapshot().get("fresh"))
        yield c
        app_mod.control._leases.clear()


def _sent(robot) -> list[float]:
    """What the simulated controller reports, in N·m."""
    return [round(t, 5) for t in robot.state.joint_torque]


def test_the_reading_reaches_the_snapshot_under_the_right_name(client, robot):
    snap = app_mod.telemetry.snapshot()
    if robot.case == CHECKED:
        assert snap["joint_torque"] == pytest.approx(_sent(robot), abs=1e-4)
        assert snap["joint_torque_unconfirmed"] is None
    elif robot.case == CONTRADICTED:
        # It disagreed with the controller: not shown under any name.
        assert snap["joint_torque"] is None
        assert snap["joint_torque_unconfirmed"] is None
    else:
        # What decides reads this key, and it stays empty...
        assert snap["joint_torque"] is None
        # ...and a person still sees the value, in N·m on both sources.
        assert snap["joint_torque_unconfirmed"] == pytest.approx(
            _sent(robot), abs=1e-4)


def test_the_level_says_which_it_is(client, robot):
    level = app_mod.telemetry.snapshot()["trust"]["joint_torque"]
    assert level == {CHECKED: "checked", CONTRADICTED: "contradicted",
                     DOCUMENTED: "documented", NAMED: "documented"}[robot.case]


def test_sensors_joint_torques_answers_and_says_how_far_to_trust_it(
        client, robot):
    r = client.get("/api/v1/sensors/joint_torques")
    if robot.case == CONTRADICTED:
        assert r.status_code == 503
        # Not "there is no torque data": there is, and it was not believed.
        assert "did not match" in r.json()["detail"]
        return
    assert r.status_code == 200, r.text
    d = r.json()
    assert list(d["joint_torque_nm"]) == [f"j{i}" for i in range(1, 7)]
    assert list(d["joint_torque_nm"].values()) == pytest.approx(
        _sent(robot), abs=1e-4)
    if robot.case == CHECKED:
        assert d["trust"] == "confirmed" and d["trust_note"] is None
    else:
        assert d["trust"] == "documented"
        assert "nothing relies on it" in d["trust_note"]


def test_the_answer_names_where_the_reading_came_from(client, robot):
    r = client.get("/api/v1/sensors/joint_torques")
    if robot.case == CONTRADICTED:
        pytest.skip("no reading is given")
    source = r.json()["source"]
    if robot.case == NAMED:
        # It said "telemetry-8083 offset 108" whatever the gateway read.
        assert source == "CNDE actual_joint_torque (TCP 20005)"
        assert "8083" not in source
    else:
        assert source == "telemetry-8083 offset 108, scaled from milli-N·m"


def test_robot_state_keeps_the_two_apart(client, robot):
    d = client.get("/api/v1/robot/state").json()
    assert d["joint_torque_trust"] == app_mod.telemetry.snapshot()[
        "trust"]["joint_torque"]
    if robot.case == CHECKED:
        assert d["joint_torque_nm"] is not None
        assert d["joint_torque_unconfirmed_nm"] is None
    elif robot.case == CONTRADICTED:
        assert d["joint_torque_nm"] is None
        assert d["joint_torque_unconfirmed_nm"] is None
    else:
        assert d["joint_torque_nm"] is None
        assert d["joint_torque_unconfirmed_nm"] == pytest.approx(
            _sent(robot), abs=1e-4)


def test_the_state_stream_carries_it(client, robot):
    if robot.case not in UNCONFIRMED:
        pytest.skip("nothing unconfirmed to carry")
    with client.websocket_connect("/ws/state") as ws:
        f = ws.receive_json()
        for _ in range(10):
            if f.get("joint_torque_unconfirmed"):
                break
            f = ws.receive_json()
    assert f["joint_torque"] is None
    assert f["joint_torque_unconfirmed"] == pytest.approx(
        _sent(robot), abs=1e-4)


def test_the_metrics_do_not_take_it_for_a_measurement(client, robot):
    text = client.get("/api/v1/metrics").text
    if robot.case == CHECKED:
        assert "fws_joint_torque_nm{" in text
    else:
        assert "fws_joint_torque_nm{" not in text


def test_a_reading_with_a_number_that_is_not_one_is_withheld_and_named(
        client, robot):
    if robot.case not in UNCONFIRMED:
        pytest.skip("covered for trusted readings in "
                    "tests/test_readings_not_finite.py")
    robot.state.joint_torque[1] = float("nan")
    assert _wait(lambda: "joint_torque" in (
        app_mod.telemetry.snapshot().get("not_finite") or ()))
    snap = app_mod.telemetry.snapshot()
    assert snap["joint_torque"] is None
    assert snap["joint_torque_unconfirmed"] is None
    r = client.get("/api/v1/sensors/joint_torques")
    assert r.status_code == 503
    assert "joint_torque" in r.json()["not_finite"]


def test_an_attested_reading_moves_to_joint_torque(client, robot):
    if robot.case not in UNCONFIRMED:
        pytest.skip("only an unconfirmed reading can be attested")
    lease = client.post("/api/v1/control", json={
        "client_id": "test", "domains": ["config"], "ttl_s": 30})
    assert lease.status_code == 201, lease.text
    headers = {"X-FWS-Control-Token": lease.json()["token"]}
    r = client.post("/api/v1/telemetry/trust/joint_torque/attest",
                    json={"who": "test", "confirm": True,
                          "note": "compared with the pendant's torque page"},
                    headers=headers)
    assert r.status_code == 200, r.text
    assert _wait(lambda: app_mod.telemetry.snapshot()["joint_torque"]
                 is not None)
    snap = app_mod.telemetry.snapshot()
    assert snap["joint_torque_unconfirmed"] is None
    d = client.get("/api/v1/sensors/joint_torques").json()
    assert d["trust"] == "confirmed" and d["trust_note"] is None
