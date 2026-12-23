"""Joint torque that nobody has confirmed yet is shown as the controller
reports it, labelled, and without a unit.

On an FR20 with robot software 3.9.8, read over CNDE, the controller sends
joint torque under its own name. The gateway first dropped it, so the
console's Joint torque card stayed empty and GET /sensors/joint_torques
answered "no torque data", although the data was there (23 Dec 2026). The
force block has the same standing and is shown under `ft_unconfirmed`
(tests/test_unconfirmed_force_is_shown.py).

A person may see such a reading as long as it is labelled. Nothing that
decides or records may take it for a measurement: `joint_torque` in the
stream and every key ending in `_nm` stay empty until a person who compared
the reading with a known torque has attested it. That holds for the FR5's
433-byte frame too. Its joint torque was compared with GetJointTorques on
site, which shows where the number comes from and not what it measures
(tests/test_joint_torque_is_compared.py, docs/joint-torque.md).
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.testing import FakeController

# What each source makes of joint torque before anyone has looked at it.
COMPARED = "fr5-433"           # matched the controller's call on site:
#                                shown, labelled
CONTRADICTED = "fr20-429"      # did not match the controller: hidden
DOCUMENTED = "8083-657"        # where the manual puts it: shown, labelled
NAMED = "cnde"                 # sent under its own name: shown, labelled
UNCONFIRMED = (COMPARED, DOCUMENTED, NAMED)


def _wait(pred, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


@pytest.fixture(params=[COMPARED, CONTRADICTED, DOCUMENTED, NAMED])
def robot(request):
    kw = {"jog_start_latency_s": 0.05, "transfer_port_delay_s": 0.05}
    fake = {
        COMPARED: lambda: FakeController(frame_len=433, **kw),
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
    """What the simulated controller reports, as it reports it."""
    return [round(t, 5) for t in robot.state.joint_torque]


def test_the_reading_reaches_the_snapshot_under_the_right_name(client, robot):
    snap = app_mod.telemetry.snapshot()
    if robot.case == CONTRADICTED:
        # It disagreed with the controller: not shown under any name.
        assert snap["joint_torque"] is None
        assert snap["joint_torque_unconfirmed"] is None
    else:
        # What decides reads this key, and it stays empty...
        assert snap["joint_torque"] is None
        # ...and a person still sees the value, the same on every source.
        assert snap["joint_torque_unconfirmed"] == pytest.approx(
            _sent(robot), abs=1e-4)


def test_the_level_says_which_it_is(client, robot):
    level = app_mod.telemetry.snapshot()["trust"]["joint_torque"]
    assert level == {COMPARED: "documented", CONTRADICTED: "contradicted",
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
    assert d["trust"] == "documented"
    assert "nothing relies on it" in d["trust_note"]
    # The numbers, under a name that claims nothing about them...
    assert list(d["joint_torque_reported"]) == [f"j{i}" for i in range(1, 7)]
    assert list(d["joint_torque_reported"].values()) == pytest.approx(
        _sent(robot), abs=1e-4)
    # ...and nothing under the name that says newton metres.
    assert d["joint_torque_nm"] is None
    assert d["unit"] is None
    assert "N·m" in d["unit_note"] and "docs/joint-torque.md" in d["unit_note"]


def test_only_what_was_compared_says_so(client, robot):
    r = client.get("/api/v1/sensors/joint_torques")
    if robot.case == CONTRADICTED:
        pytest.skip("no reading is given")
    d = r.json()
    if robot.case == COMPARED:
        assert d["cross_checked_against"] == "GetJointTorques(1)"
        assert "holds the same number" in d["trust_note"]
    else:
        assert d["cross_checked_against"] is None
        assert "holds the same number" not in d["trust_note"]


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
        # What is known about the frame's number: a thousand times the
        # call's. Not which unit either of them is in.
        assert source == ("telemetry-8083 offset 108, divided by 1000 as "
                          "GetJointTorques answers it")


def test_robot_state_keeps_the_two_apart(client, robot):
    d = client.get("/api/v1/robot/state").json()
    assert d["joint_torque_trust"] == app_mod.telemetry.snapshot()[
        "trust"]["joint_torque"]
    assert d["joint_torque_nm"] is None
    assert "joint_torque_unconfirmed_nm" not in d
    if robot.case == CONTRADICTED:
        assert d["joint_torque_reported"] is None
    else:
        assert d["joint_torque_reported"] == pytest.approx(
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
    assert "fws_joint_torque_nm{" not in text


def test_the_metrics_carry_it_under_a_name_without_a_unit(client, robot):
    """A dashboard may plot what the controller reports. The metric's name
    and its help line say that it is that, and not N·m."""
    text = client.get("/api/v1/metrics").text
    if robot.case == CONTRADICTED:
        assert "fws_joint_torque_reported" not in text
        return
    assert _wait(lambda: 'fws_joint_torque_reported{joint="j2"}' in
                 client.get("/api/v1/metrics").text)
    text = client.get("/api/v1/metrics").text
    line, = [ln for ln in text.splitlines()
             if ln.startswith('fws_joint_torque_reported{joint="j2"}')]
    assert float(line.split()[-1]) == pytest.approx(_sent(robot)[1], abs=1e-4)
    help_line, = [ln for ln in text.splitlines()
                  if ln.startswith("# HELP fws_joint_torque_reported ")]
    assert "as the controller reports it" in help_line
    assert "no unit" in help_line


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
                          "note": "20 kg held 0.5 m from joint 3 read 98"},
                    headers=headers)
    assert r.status_code == 200, r.text
    assert _wait(lambda: app_mod.telemetry.snapshot()["joint_torque"]
                 is not None)
    snap = app_mod.telemetry.snapshot()
    assert snap["joint_torque_unconfirmed"] is None
    d = client.get("/api/v1/sensors/joint_torques").json()
    assert d["trust"] == "confirmed" and d["trust_note"] is None
    # Now, and only now, it has a unit, and the names that carry one fill.
    assert d["unit"] == "N·m" and d["unit_note"] is None
    assert list(d["joint_torque_nm"].values()) == pytest.approx(
        _sent(robot), abs=1e-4)
    assert d["joint_torque_reported"] == d["joint_torque_nm"]
    s = client.get("/api/v1/robot/state").json()
    assert s["joint_torque_nm"] == pytest.approx(_sent(robot), abs=1e-4)
    assert s["joint_torque_reported"] == s["joint_torque_nm"]
    metrics = client.get("/api/v1/metrics").text
    assert "fws_joint_torque_nm{" in metrics
    assert "fws_joint_torque_reported{" in metrics


def test_attesting_is_refused_until_it_is_said_what_that_claims(
        client, robot):
    if robot.case not in UNCONFIRMED:
        pytest.skip("only an unconfirmed reading can be attested")
    r = client.post("/api/v1/telemetry/trust/joint_torque/attest",
                    json={"who": "test",
                          "note": "it follows the arm when it moves"})
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert "known in N·m at the joint" in detail
    assert "follows the arm is not enough" in detail
    assert app_mod.telemetry.snapshot()["trust"]["joint_torque"] == (
        "documented")
