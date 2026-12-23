"""The simulator moves the arm it names, as the gateway models that arm.

What the gateway serves about the arm (the chain under /model, the zone
body) and what the simulator reports (joints, TCP, flange) must describe one
arm. Before, the simulator moved a schematic arm of its own while the
gateway served the FR5, and each needed a special case.
"""
from __future__ import annotations

import json
import time
import xmlrpc.client
from pathlib import Path

import pytest

from fws import model as model_mod
from fws import setup_math as sm
from fws.testing import kinematics
from fws.testing.fake_controller import (
    DEFAULT_TOOL,
    REAL_QNX,
    SIMULATOR_QNX,
    FakeController,
)
from fws.testing.harness import gateway


@pytest.fixture(autouse=True)
def _the_built_in_chains():
    """A gateway's startup check records what it found in module state."""
    arms, learned = dict(model_mod.ARMS), dict(model_mod.LEARNED)
    yield
    model_mod.ARMS.clear()
    model_mod.ARMS.update(arms)
    model_mod.LEARNED.clear()
    model_mod.LEARNED.update(learned)


def _settled(g, deadline_s=5.0):
    """The gateway's own startup check, once it has answered."""
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        fit = g.get("/api/v1/model").json().get("fit")
        if fit:
            return fit
        time.sleep(0.05)
    raise AssertionError("the gateway never compared its chain")


@pytest.mark.parametrize("aid", ["fr5", "fr20"])
def test_the_reported_tcp_is_the_served_chain_plus_the_tool(aid):
    fake = FakeController(arm=aid, jog_start_latency_s=0.05,
                          transfer_port_delay_s=0.05)
    fake.start()
    try:
        fake.set_joints([12.0, -80.0, 75.0, -60.0, -95.0, 30.0])
        time.sleep(0.3)
        with gateway(controller=fake) as g:
            state = g.get("/api/v1/robot/state").json()
            arm = model_mod.BUILT_IN[aid]
            fr = model_mod.frames(arm, [12.0, -80.0, 75.0, -60.0, -95.0,
                                        30.0])
            flange = [*model_mod.flange_point(arm, fr),
                      *sm.euler_from_rot([list(r) for r in fr[-1][0]])]
            want = sm.compose(flange, DEFAULT_TOOL)
            assert state["tcp_pose"][:3] == pytest.approx(want[:3], abs=1e-3)
            assert g.get("/api/v1/zones").json()["body"]["model"] == aid
    finally:
        fake.stop()


def test_the_flange_pose_is_the_flange_not_the_tool(fake):
    flange = fake.state.flange()
    tcp = fake.state.tcp()
    assert sm.compose(flange, DEFAULT_TOOL)[:3] == pytest.approx(tcp[:3],
                                                                 abs=1e-3)
    assert flange != tcp


def test_the_simulator_says_its_agreement_proves_nothing(fake):
    """It moves the gateway's own chain, so the startup check agrees by
    construction, and the verdict says that is no evidence about an arm."""
    assert fake.qnx == SIMULATOR_QNX
    with gateway(controller=fake) as g:
        fit = _settled(g)
    assert fit["built_in"] == "simulator"
    assert fit["simulator"] is True
    assert fit["differs_in"] == []
    assert "proves nothing about a real arm" in fit["verdict"]


def test_the_same_answers_from_a_controller_are_an_agreement(fake):
    """Without the simulator's mark the same answers read as an FR5 that
    agrees: the simulator really does move the measured chain."""
    fake.qnx = REAL_QNX
    with gateway(controller=fake) as g:
        fit = _settled(g)
    assert fit["built_in"] == "agrees"
    assert "simulator" not in fit


def test_inverse_kinematics_outside_reach_is_error_112(driver):
    from fws.driver import RobotError
    with pytest.raises(RobotError, match="112"):
        driver.inverse_kin([2000.0, 0.0, 0.0, 180.0, 0.0, 0.0])


def test_inverse_kinematics_inside_reach_lands_on_the_tool_point(fake, driver):
    pose = fake.state.tcp([5.0, -85.0, 80.0, -80.0, -90.0, 10.0])
    joints = driver.inverse_kin(pose)
    assert fake.state.tcp(joints)[:3] == pytest.approx(pose[:3], abs=0.01)


def _limits(fake):
    from fws.driver import RobotDriver
    return RobotDriver(fake.host, port=fake.rpc_port).joint_limits()


def test_the_twelve_real_fr20_readings_through_the_gateway():
    """The FR20's GetForwardKin answers of 22 Dec 2026 (tool 1 = 128 mm,
    work frame 0; kept once, in tests/test_arm_startup_check.py), asked of
    an FR20 simulator with the same tool through POST /motion/preview. The
    readings were kept as positions; the first one's angles were recorded
    too, (180, 0, 90)."""
    from test_arm_startup_check import TestTheRealFr20

    fake = FakeController(arm="fr20")
    fake.start()
    try:
        fake.state.tool_frames[1] = [0.0, 0.0, 128.0, 0.0, 0.0, 0.0]
        fake.state.tool_num = 1
        with gateway(controller=fake) as g:
            for joints, want in TestTheRealFr20.ANSWERS.items():
                r = g.post("/api/v1/motion/preview", json=list(joints))
                assert r.status_code == 200, r.text
                tcp = r.json()["tcp"]
                assert tcp[:3] == pytest.approx(list(want), abs=0.01), joints
                if joints == (0, -90, 90, -90, -90, 0):
                    assert tcp[3:] == pytest.approx([180.0, 0.0, 90.0],
                                                    abs=0.01)
    finally:
        fake.stop()


_FR20_IKREF = json.loads(
    (Path(__file__).parent / "data" / "fr20_ikref_398.json").read_text())
_TOOL_128 = [0.0, 0.0, 128.0, 0.0, 0.0, 0.0]
_SOLVED = [r for r in _FR20_IKREF["rows"] if r[2] == 0]
_REFUSED = [r for r in _FR20_IKREF["rows"] if r[2] != 0]


def test_the_measured_rows_are_the_ones_described():
    assert len(_SOLVED) == 60
    assert sorted(r[2] for r in _REFUSED) == [38] + [112] * 6


@pytest.mark.parametrize("pose,seed,code,joints", _SOLVED)
def test_the_fr20_inverse_agrees_with_the_arm(pose, seed, code, joints):
    """GetInverseKinRef on an FR20 at 3.9.8 with tool (0, 0, 128), 23 Dec
    2026 (tests/data/fr20_ikref_398.json): the same joints to 0.01 degrees,
    from seeds up to 217 degrees away."""
    got = kinematics.arm("fr20").inverse(pose, seed, _TOOL_128)
    assert got == pytest.approx(joints, abs=0.01)


@pytest.fixture(scope="module")
def fr20_398():
    fake = FakeController(arm="fr20", software_version="v3.9.8")
    fake.start()
    fake.state.tool_frames[1] = list(_TOOL_128)
    fake.state.tool_num = 1
    try:
        with xmlrpc.client.ServerProxy(
                f"http://{fake.host}:{fake.rpc_port}/RPC2") as rpc:
            yield fake, rpc
    finally:
        fake.stop()


@pytest.mark.parametrize("pose,seed,code,joints", _REFUSED)
def test_the_fr20_refuses_what_the_arm_refused_with_its_code(
        fr20_398, pose, seed, code, joints):
    """One row beyond reach (the arm answered 38), one too close to the
    base (112), and five where the seed's configuration has no joint set in
    range while another configuration has (112: the arm does not switch),
    asked of a 3.9.8 FR20 simulator the way the arm was asked."""
    _, rpc = fr20_398
    assert rpc.GetInverseKinRef(0, pose, seed) == [code] + [0.0] * 6


def test_the_fake_answers_a_solved_row_through_rpc(fr20_398):
    pose, seed, _, joints = _SOLVED[0]
    _, rpc = fr20_398
    r = rpc.GetInverseKinRef(0, pose, seed)
    assert r[0] == 0 and r[1:] == pytest.approx(joints, abs=0.01)


def test_before_3_9_8_beyond_reach_stays_112():
    pose, seed = next((r[0], r[1]) for r in _REFUSED if r[2] == 38)
    fake = FakeController(arm="fr20", software_version="v3.8.5.1")
    fake.start()
    fake.state.tool_frames[1] = list(_TOOL_128)
    fake.state.tool_num = 1
    try:
        with xmlrpc.client.ServerProxy(
                f"http://{fake.host}:{fake.rpc_port}/RPC2") as rpc:
            assert rpc.GetInverseKinRef(0, pose, seed)[0] == 112
    finally:
        fake.stop()


def test_an_fr20_names_itself_and_reports_its_own_ranges():
    fake = FakeController(arm="fr20")
    fake.start()
    try:
        with gateway(controller=fake) as g:
            robot = g.get("/api/v1/robot").json()
        assert robot["model"] == "FR20-V1-002(V6.0)"
        assert robot["os"] == SIMULATOR_QNX
        assert [list(r) for r in _limits(fake)] == [
            list(r) for r in kinematics.arm("fr20").limits]
    finally:
        fake.stop()


def test_the_fr20_ranges_are_the_ones_its_controller_reports():
    """GetJointSoftLimitDeg on an FR20 at 3.9.8, 23 Dec 2026: the ranges the
    five range refusals above were made by."""
    assert [list(r) for r in kinematics.arm("fr20").limits] == [
        [-175, 175], [-265, 85], [-160, 160],
        [-265, 85], [-175, 175], [-175, 175]]
