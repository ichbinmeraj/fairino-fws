"""The simulator moves the arm it names, as the gateway models that arm.

What the gateway serves about the arm (the chain under /model, the zone
body) and what the simulator reports (joints, TCP, flange) must describe one
arm. Before, the simulator moved a schematic arm of its own while the
gateway served the FR5, and each needed a special case.
"""
from __future__ import annotations

import time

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


def test_known_divergence_a_target_far_from_its_seed():
    """KNOWN DIVERGENCE, not a wish: the FR20 (3.9.8, 20 Dec 2026, tool 1
    = (0, 0, 128)) answered GetInverseKinRef for this side-face pose from
    the level-pad joints with a non-zero code (which one was not recorded).
    The simulator solves it in the seed's own configuration with J6 turned
    184 degrees, the joints a second seed found on the arm. So the chain is
    right and the controller's solver stays nearer its seed. When the
    measured rows say how near, this test changes to expect error 112."""
    sim = kinematics.arm("fr20")
    tool = [0.0, 0.0, 128.0, 0.0, 0.0, 0.0]
    pose = [1189.84, 881.46, 119.69, -91.39, 39.45, 88.71]
    seed = [42.78, -141.74, -79.68, -45.80, 91.12, 44.10]
    got = sim.inverse(pose, seed, tool)
    assert got == pytest.approx(
        [37.11, -167.77, -25.52, -165.35, 127.50, -139.72], abs=0.02)
    assert sim.configuration(got) == sim.configuration(seed) == 5
    assert abs(got[5] - seed[5]) == pytest.approx(183.8, abs=0.1)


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
