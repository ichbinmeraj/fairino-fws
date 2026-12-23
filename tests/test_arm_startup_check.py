"""The built-in FR5 and FR20 chains are compared with the connected
controller before they are trusted.

Both chains were measured on the two arms this project runs, hardware
generation V6.0. A controller that names itself "FR5" is not thereby that
arm: FAIRINO's ROS 1 package describes an FR5 with 155 mm to the shoulder
and a 130 mm wrist offset where this one has 152 and 102. Until this check
existed, such an arm got the built-in lengths unasked, and the zone check
used them.

Every FK here is a calculation in the test. No controller, no motion.
"""
from __future__ import annotations

import threading
import time
import xml.etree.ElementTree as ET
from typing import ClassVar

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import driver as driver_mod
from fws import model as model_mod
from fws import zones as Z
from fws.driver import RobotError, TransportError, Version
from fws.testing import fake_controller as fc
from fws.testing import kinematics

FR5 = "FR5-V1-002(V6.0)"
FR10 = "FR10-V1-001(V6.0)"
FR20 = "FR20-V1-001(V6.0)"


@pytest.fixture(autouse=True)
def _nothing_asked_yet():
    """Every test starts as a gateway does: the built-in chains, and no
    controller asked. What other tests left behind is put back after."""
    arms, learned = dict(model_mod.ARMS), dict(model_mod.LEARNED)
    model_mod.ARMS.clear()
    model_mod.ARMS.update(model_mod.BUILT_IN)
    model_mod.LEARNED.clear()
    yield
    model_mod.ARMS.clear()
    model_mod.ARMS.update(arms)
    model_mod.LEARNED.clear()
    model_mod.LEARNED.update(learned)


def gateway(fake, *, simulator: bool = False) -> TestClient:
    """A gateway in front of the simulator, built and not started: no
    background thread asks anything, so a test decides when the controller
    is asked (app_mod._learn_arm) and what it answers.

    The fake stands in for a real controller here: it reports a
    controller's QNX release, not the simulator's mark, so what a test puts
    behind it is judged as a controller's answers. `simulator=True` leaves
    the mark, for the tests about the gateway's own simulator.

    The simulator starts with a 50 mm tool active. The kinematics a test
    puts behind it (`controller`) answer for whatever end point the test
    names, so the active tool starts at no offset here and a test that
    wants one sets both (`with_tool`)."""
    fake.state.tool_frames[fake.state.tool_num] = [0.0] * 6
    if not simulator:
        fake.qnx = fc.REAL_QNX
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
    }))
    return TestClient(app_mod.app)


def dead(*a, **k):
    raise TransportError("no route to host")


def controller(d1, a2, a3, d4, d5, end=(0.0, 0.0, 100.0)):
    """GetForwardKin of an FR arm with these five lengths. `end` is where
    the controller's answer points to in the last joint's frame: the
    flange, plus whatever tool frame is active."""
    arm = model_mod.Arm(
        "truth", model_mod.chain_from_lengths(d1, a2, a3, d4, d5), end, 0)

    def forward_kin(joints):
        fr = model_mod.frames(arm, joints)
        return [*model_mod.flange_point(arm, fr), 0.0, 0.0, 0.0]
    return forward_kin


def active(tool=(0.0, 0.0, 0.0), work=(0.0,) * 6):
    """What a controller says is active: the tool's offset from the flange
    and the work frame's offset from the base, x y z in millimetres and
    then rx ry rz in degrees. None stands for one it cannot be asked for."""
    def read():
        return {"tool": None if tool is None else [*tool, 0.0, 0.0, 0.0],
                "work": None if work is None else list(work)}
    return read


def with_tool(fake, *xyz):
    """Give the simulated controller's active tool this offset."""
    fake.state.tool_frames[fake.state.tool_num] = [*xyz, 0.0, 0.0, 0.0]


def with_work_frame(fake, *offset):
    """Give the simulated controller's active work frame this offset."""
    fake.state.work_frames[fake.state.wobj_num] = list(offset)


class TestAControllerThatAgrees:
    def test_it_keeps_the_built_in_chain(self):
        arm = model_mod.learn_arm(FR5, controller(152, 425, 395, 102, 102))
        assert arm is model_mod.BUILT_IN["fr5"]
        assert model_mod.ARMS["fr5"] is model_mod.BUILT_IN["fr5"]

    def test_the_answer_says_it_was_compared_and_with_how_many_poses(self):
        model_mod.learn_arm(FR5, controller(152, 425, 395, 102, 102))
        rec = model_mod.LEARNED["fr5"]
        assert rec["accepted"] is True
        assert rec["built_in"] == "agrees"
        assert rec["samples"] == 12
        assert rec["max_difference_mm"] == pytest.approx(0.0, abs=1e-3)
        assert rec["differs_in"] == []

    def test_the_fr20_is_compared_the_same_way(self):
        arm = model_mod.learn_arm(
            FR20, controller(215, 1000, 716, 166, 138, end=(0, 0, 120.0)))
        assert arm is model_mod.BUILT_IN["fr20"]
        assert model_mod.LEARNED["fr20"]["built_in"] == "agrees"

    def test_an_active_tool_frame_is_not_read_as_other_lengths(self):
        """GetForwardKin answers for the tool the controller has active.
        A gripper 150 mm long and 30 mm off the axis moves every answer;
        it does not make the arm another arm."""
        arm = model_mod.learn_arm(
            FR5, controller(152, 425, 395, 102, 102,
                            end=(30.0, -20.0, 250.0)))
        assert arm is model_mod.BUILT_IN["fr5"]
        rec = model_mod.LEARNED["fr5"]
        assert rec["built_in"] == "agrees"
        assert rec["end_point_mm"] == pytest.approx([30.0, -20.0, 250.0],
                                                    abs=1e-3)

    def test_three_tenths_of_a_millimetre_is_not_another_arm(self):
        """The same tolerance a fitted chain is held to: 0.5 mm."""
        arm = model_mod.learn_arm(
            FR5, controller(152.3, 425, 395, 102, 101.8))
        assert arm is model_mod.BUILT_IN["fr5"]
        rec = model_mod.LEARNED["fr5"]
        assert rec["built_in"] == "agrees"
        assert rec["max_difference_mm"] == pytest.approx(0.3, abs=1e-3)


class TestTheRealFr20:
    """What the FR20 this project runs answered through its gateway on
    22 Dec 2026 (robot software v3.9.8), for the twelve joint sets the
    check asks for. Tool 1 was active, 128 mm straight out of the flange,
    and work frame 0. Millimetres, as returned, rounded to three decimals.
    """

    ANSWERS: ClassVar[dict[tuple[int, ...], tuple[float, ...]]] = {
        (0, -90, 90, -90, -90, 0): (-854.000, -166.000, 967.000),
        (20, -70, 60, -80, -70, 15): (-1027.884, -641.037, 1045.981),
        (-30, -110, 100, -60, -100, 40): (-415.886, 98.159, 1002.323),
        (45, -60, 45, -120, -45, -30): (-757.892, -1240.651, 1239.921),
        (-60, -120, 70, -45, -120, 60): (-94.588, 79.831, 1427.584),
        (10, -45, 30, -100, -80, -60): (-1565.976, -488.414, 944.393),
        (90, -100, 110, -70, -60, 90): (290.000, -543.599, 820.476),
        (-90, -80, 50, -110, -110, -90): (-81.179, 1060.949, 1513.724),
        (30, -130, 120, -40, -30, 10): (113.880, -373.932, 921.682),
        (-15, -55, 80, -150, -135, 120): (-1384.762, 380.739, 667.062),
        (70, -95, 40, -85, -95, -120): (-70.042, -614.594, 1744.617),
        (-45, -65, 115, -95, -50, 150): (-828.383, 368.182, 340.904),
    }

    def forward_kin(self, joints):
        return [*self.ANSWERS[tuple(joints)], 0.0, 0.0, 0.0]

    def test_these_are_the_joint_sets_the_check_asks_for(self):
        assert set(self.ANSWERS) == set(model_mod.FIT_POSES)

    def test_it_agrees_with_the_built_in_chain(self):
        arm = model_mod.learn_arm(FR20, self.forward_kin)
        assert arm is model_mod.BUILT_IN["fr20"]
        rec = model_mod.LEARNED["fr20"]
        assert rec["built_in"] == "agrees"
        assert rec["max_difference_mm"] == pytest.approx(0.0, abs=0.01)
        assert rec["worst_mm"] < 0.001

    def test_its_answers_are_for_the_active_tool_not_the_flange(self):
        """The first row by hand: joints (0, -90, 90, -90, -90, 0) put the
        upper arm straight up and the tool straight down, so the height is
        215 + 1000 - 248 = 967. The flange alone would be at 1087. The
        248 is the 120 mm flange plus the 128 mm tool."""
        model_mod.learn_arm(FR20, self.forward_kin)
        assert model_mod.LEARNED["fr20"]["end_point_mm"] == pytest.approx(
            [0.0, 0.0, 248.0], abs=0.01)
        assert model_mod.BUILT_IN["fr20"].flange_mm == (0.0, 0.0, 120.0)


    def test_a_zero_is_not_written_with_a_minus_sign(self):
        """The fit puts the end point a ten-millionth of a millimetre to
        one side of the axis. Rounded, that is zero, and it is printed in
        the log and served as JSON: "-0.0" there reads as a finding."""
        model_mod.learn_arm(FR20, self.forward_kin)
        assert "-0.0" not in str(model_mod.LEARNED["fr20"]["end_point_mm"])


class TestAControllerWithOtherLengths:
    """155 mm to the shoulder and a 130 mm wrist offset: the FR5 that
    FAIRINO's `fr5_robot.urdf` describes."""

    def test_it_gets_its_own_chain(self):
        arm = model_mod.learn_arm(FR5, controller(155, 425, 395, 130, 102))
        assert arm is not model_mod.BUILT_IN["fr5"]
        assert model_mod.arm_for(FR5) is arm
        assert model_mod.lengths_of(arm) == pytest.approx(
            (155.0, 425.0, 395.0, 130.0, 102.0), abs=1e-3)
        assert "measured at startup" in arm.provenance

    def test_the_answer_names_the_lengths_that_differ(self):
        model_mod.learn_arm(FR5, controller(155, 425, 395, 130, 102))
        rec = model_mod.LEARNED["fr5"]
        assert rec["accepted"] is True
        assert rec["built_in"] == "replaced"
        assert rec["differs_in"] == ["d1", "d4"]
        # 130 - 102 on the wrist; the shoulder is only 3 mm off.
        assert rec["max_difference_mm"] == pytest.approx(28.0, abs=1e-3)
        assert rec["built_in_mm"] == {"d1": 152.0, "a2": 425.0, "a3": 395.0,
                                      "d4": 102.0, "d5": 102.0}
        assert rec["fitted_mm"]["d4"] == pytest.approx(130.0, abs=1e-3)

    def test_its_flange_is_not_the_tip_of_the_active_tool(self):
        """The fit cannot tell the flange distance from the tool: both lie
        along the last axis. With a 150 mm tool active the end point is
        250 mm out. Taking that for the flange would put the flange at the
        tool tip, and the zone check would stop covering the tool between
        the two. The built-in flange distance is kept and said to be
        unchecked."""
        arm = model_mod.learn_arm(
            FR5, controller(155, 425, 395, 130, 102, end=(0.0, 0.0, 250.0)))
        assert arm.flange_mm == (0.0, 0.0, 100.0)
        assert model_mod.LEARNED["fr5"]["end_point_mm"] == pytest.approx(
            [0.0, 0.0, 250.0], abs=1e-3)
        assert "flange" in arm.provenance

    def test_the_measured_chain_itself_is_left_alone(self):
        model_mod.learn_arm(FR5, controller(155, 425, 395, 130, 102))
        assert model_mod.BUILT_IN["fr5"].chain == model_mod.FR5_CHAIN

    def test_a_later_controller_that_agrees_gets_the_built_in_chain_back(
            self):
        model_mod.learn_arm(FR5, controller(155, 425, 395, 130, 102))
        arm = model_mod.learn_arm(FR5, controller(152, 425, 395, 102, 102))
        assert arm is model_mod.BUILT_IN["fr5"]
        assert model_mod.ARMS["fr5"] is model_mod.BUILT_IN["fr5"]
        assert model_mod.LEARNED["fr5"]["built_in"] == "agrees"


class TestAControllerNoFrChainReproduces:
    @staticmethod
    def odd(joints):
        return [joints[0] * 7.0, joints[1] ** 2 / 10, 400.0, 0, 0, 0]

    def test_the_built_in_model_is_not_served_for_it(self):
        """The same rule as for a model with nothing built in: wrong
        geometry is worse than none for a zone check."""
        assert model_mod.learn_arm(FR5, self.odd) is None
        assert model_mod.arm_for(FR5) is None
        rec = model_mod.LEARNED["fr5"]
        assert rec["accepted"] is False
        assert rec["built_in"] == "refused"
        assert rec["rms_mm"] > model_mod.FIT_TOLERANCE_MM

    def test_a_later_controller_that_agrees_gets_the_model_back(self):
        model_mod.learn_arm(FR5, self.odd)
        arm = model_mod.learn_arm(FR5, controller(152, 425, 395, 102, 102))
        assert arm is model_mod.BUILT_IN["fr5"]
        assert model_mod.arm_for(FR5) is model_mod.BUILT_IN["fr5"]


def sim_forward(aid="fr5", tool=(0.0, 0.0, 50.0)):
    """The simulator's own GetForwardKin, with this tool active."""
    sim = kinematics.arm(aid)
    return lambda joints: sim.forward(joints, [*tool, 0.0, 0.0, 0.0])


class TestTheGatewaysOwnSimulator:
    """`fws --simulator` moves the gateway's own chain for its arm
    (fws/testing/kinematics.py). Its answers agree with that chain by
    construction, so agreeing must never read as evidence about a real
    arm."""

    def test_it_agrees_and_is_not_called_an_fr5_that_agrees(self):
        arm = model_mod.learn_arm(FR5, sim_forward(), frames=active(
            tool=(0.0, 0.0, 50.0)), simulator=True)
        assert arm is model_mod.BUILT_IN["fr5"]
        assert model_mod.ARMS["fr5"] is model_mod.BUILT_IN["fr5"]
        rec = model_mod.LEARNED["fr5"]
        assert rec["accepted"] is True
        assert rec["built_in"] == "simulator"
        assert rec["simulator"] is True
        assert rec["differs_in"] == []
        assert rec["flange"]["mm"] == pytest.approx(100.0, abs=1e-3)
        assert "proves nothing about a real arm" in rec["verdict"]

    def test_its_answers_are_the_built_in_chain(self):
        """The same answers from a real controller would be an agreement:
        the simulator really moves the measured FR5."""
        model_mod.learn_arm(FR5, sim_forward(), frames=active(
            tool=(0.0, 0.0, 50.0)))
        assert model_mod.LEARNED["fr5"]["built_in"] == "agrees"

    def test_an_fr20_simulator_too(self):
        model_mod.learn_arm(FR20, sim_forward("fr20", (0.0, 0.0, 128.0)),
                            frames=active(tool=(0.0, 0.0, 128.0)),
                            simulator=True)
        rec = model_mod.LEARNED["fr20"]
        assert rec["built_in"] == "simulator"
        assert rec["flange"]["mm"] == pytest.approx(120.0, abs=1e-3)

    def test_an_arm_with_nothing_built_in_says_it_too(self):
        model_mod.learn_arm(FR10, sim_forward("fr10", (0.0, 0.0, 0.0)),
                            frames=active(), simulator=True)
        rec = model_mod.LEARNED["fr10"]
        assert rec["accepted"] is True and rec["simulator"] is True
        assert rec["verdict"].startswith(
            "this is the gateway's own simulator")
        assert "agrees with the published lengths" in rec["verdict"]

    def test_the_gateway_knows_its_simulator_by_the_version_it_reports(
            self, fake):
        c = gateway(fake, simulator=True)
        app_mod._learn_arm()
        fit = c.get("/api/v1/model").json()["fit"]
        assert fit["built_in"] == "simulator"
        assert "proves nothing about a real arm" in fit["verdict"]


class TestAControllerThatCannotBeAsked:
    def test_nothing_changes_and_nothing_is_claimed(self):
        """Could not ask is not evidence of anything. The caller hears the
        error and decides when to ask again."""
        with pytest.raises(TransportError):
            model_mod.learn_arm(FR5, dead)
        assert model_mod.ARMS["fr5"] is model_mod.BUILT_IN["fr5"]
        assert "fr5" not in model_mod.LEARNED


class TestAnswersThatChangeWhileAsking:
    """The twelve questions take a moment. A program that switches the
    active tool in that moment moves the later answers, and the mix of the
    two looks like no FR arm at all: the model would be withdrawn for a
    reason that has nothing to do with the arm."""

    @staticmethod
    def switching(after: int):
        """An FR5 whose tool changes from none to 150 mm after `after`
        questions."""
        bare = controller(152, 425, 395, 102, 102)
        tool = controller(152, 425, 395, 102, 102, end=(0.0, 0.0, 250.0))
        asked = []

        def forward_kin(joints):
            asked.append(1)
            return (bare if len(asked) <= after else tool)(joints)
        return forward_kin

    def test_nothing_is_settled_and_the_caller_is_told(self):
        with pytest.raises(model_mod.Unsteady):
            model_mod.learn_arm(FR5, self.switching(after=6))
        assert model_mod.ARMS["fr5"] is model_mod.BUILT_IN["fr5"]
        assert "fr5" not in model_mod.LEARNED

    def test_a_change_just_before_the_last_question_is_seen_too(self):
        with pytest.raises(model_mod.Unsteady):
            model_mod.learn_arm(FR5, self.switching(after=11))

    def test_an_arm_with_nothing_built_in_is_not_fitted_to_the_mix(self):
        fr10 = controller(180, 700, 586, 159, 114, end=(0.0, 0.0, 107.0))
        tool = controller(180, 700, 586, 159, 114, end=(0.0, 0.0, 257.0))
        asked = []

        def forward_kin(joints):
            asked.append(1)
            return (fr10 if len(asked) <= 6 else tool)(joints)
        with pytest.raises(model_mod.Unsteady):
            model_mod.learn_arm("FR10-V1-001(V6.0)", forward_kin)
        assert "fr10" not in model_mod.ARMS
        assert "fr10" not in model_mod.LEARNED

    def test_the_gateway_asks_again(self, fake, monkeypatch, capsys):
        gateway(fake)
        steady = controller(152, 425, 395, 102, 102)
        attempts = iter([self.switching(after=6), steady])
        current = {"fk": next(attempts), "asked": 0}

        def forward_kin(joints):
            return current["fk"](joints)

        def version(*a, _real=app_mod.driver.version, **k):
            # Each attempt starts by asking which arm this is.
            current["asked"] += 1
            if current["asked"] == 2:
                current["fk"] = next(attempts)
            return _real(*a, **k)
        monkeypatch.setattr(app_mod.driver, "forward_kin", forward_kin)
        monkeypatch.setattr(app_mod.driver, "version", version)
        monkeypatch.setattr(app_mod, "MODEL_RETRY_S", 0.01)
        app_mod._learn_arm(threading.Event())
        assert current["asked"] == 2
        assert model_mod.LEARNED["fr5"]["built_in"] == "agrees"
        assert "changed while" in capsys.readouterr().out


class TestTheFlangeIsComparedWhenTheToolIsKnown:
    """GetForwardKin's end point is the flange plus the active tool. With
    the tool's own offset read from the same controller, what is left is
    the controller's flange distance, and it is compared like the other
    five lengths."""

    def test_the_real_fr20s_flange_is_confirmed(self):
        """Tool 1 was active when the FR20 answered, offset (0, 0, 128):
        248 - 128 = 120, the built-in flange distance."""
        arm = model_mod.learn_arm(FR20, TestTheRealFr20().forward_kin,
                                  frames=active(tool=(0.0, 0.0, 128.0)))
        assert arm is model_mod.BUILT_IN["fr20"]
        rec = model_mod.LEARNED["fr20"]
        assert rec["built_in"] == "agrees"
        assert rec["flange"]["from"] == "controller"
        assert rec["flange"]["mm"] == pytest.approx(120.0, abs=0.01)
        assert rec["flange"]["tool_offset_mm"] == [0.0, 0.0, 128.0]
        assert rec["fitted_mm"]["d6"] == pytest.approx(120.0, abs=0.01)
        assert rec["built_in_mm"]["d6"] == 120.0

    def test_a_tool_is_not_a_longer_flange(self):
        """An FR5 with a 150 mm gripper active: the end point is 250 mm
        out, 150 of it tool."""
        arm = model_mod.learn_arm(
            FR5, controller(152, 425, 395, 102, 102, end=(0.0, 0.0, 250.0)),
            frames=active(tool=(0.0, 0.0, 150.0)))
        assert arm is model_mod.BUILT_IN["fr5"]
        rec = model_mod.LEARNED["fr5"]
        assert rec["built_in"] == "agrees"
        assert rec["flange"]["mm"] == pytest.approx(100.0, abs=1e-3)

    def test_a_longer_flange_replaces_the_flange_and_nothing_else(self):
        """No tool active, and the controller puts its flange 110 mm out
        where the measured FR5 has 100."""
        arm = model_mod.learn_arm(
            FR5, controller(152, 425, 395, 102, 102, end=(0.0, 0.0, 110.0)),
            frames=active())
        assert arm.flange_mm == pytest.approx((0.0, 0.0, 110.0), abs=1e-3)
        assert model_mod.lengths_of(arm) == pytest.approx(
            (152, 425, 395, 102, 102), abs=1e-3)
        rec = model_mod.LEARNED["fr5"]
        assert rec["built_in"] == "replaced"
        assert rec["differs_in"] == ["d6"]
        assert rec["max_difference_mm"] == pytest.approx(10.0, abs=1e-3)
        assert model_mod.ARMS["fr5"] is arm
        assert model_mod.BUILT_IN["fr5"].flange_mm == (0.0, 0.0, 100.0)

    def test_other_lengths_come_with_the_controllers_own_flange(self):
        """The other FR5 generation, a 150 mm tool active, and its flange
        104 mm out: end point 254."""
        arm = model_mod.learn_arm(
            FR5, controller(155, 425, 395, 130, 102, end=(0.0, 0.0, 254.0)),
            frames=active(tool=(0.0, 0.0, 150.0)))
        assert arm.flange_mm == pytest.approx((0.0, 0.0, 104.0), abs=1e-3)
        assert model_mod.LEARNED["fr5"]["differs_in"] == ["d1", "d4", "d6"]
        assert "less the active tool" in arm.provenance

    def test_without_the_tools_offset_the_flange_is_not_compared(self):
        arm = model_mod.learn_arm(
            FR5, controller(152, 425, 395, 102, 102, end=(0.0, 0.0, 250.0)),
            frames=active(tool=None))
        assert arm is model_mod.BUILT_IN["fr5"]
        rec = model_mod.LEARNED["fr5"]
        assert rec["built_in"] == "agrees"
        assert rec["flange"]["from"] == "built_in"
        assert rec["flange"]["mm"] == 100.0
        assert "could not be read" in rec["flange"]["why"]
        assert "d6" not in rec["fitted_mm"]
        assert "d6" not in rec["built_in_mm"]

    def test_a_tool_that_does_not_account_for_the_end_point_changes_nothing(
            self):
        """The end point is 40 mm off the last axis and the tool the
        controller names is on it. Taking that tool off would be a guess:
        the flange is left as built in, and said to be uncompared."""
        arm = model_mod.learn_arm(
            FR5, controller(152, 425, 395, 102, 102, end=(40.0, 0.0, 250.0)),
            frames=active(tool=(0.0, 0.0, 150.0)))
        assert arm is model_mod.BUILT_IN["fr5"]
        flange = model_mod.LEARNED["fr5"]["flange"]
        assert flange["from"] == "built_in"
        assert "does not account" in flange["why"]

    def test_a_replaced_flange_is_no_longer_the_fitted_shell(self):
        """The FR5's capsules were fitted around the arm with the 100 mm
        flange. Around another flange they are an estimate, and padded."""
        model_mod.learn_arm(
            FR5, controller(152, 425, 395, 102, 102, end=(0.0, 0.0, 110.0)),
            frames=active())
        b = Z.body_for(FR5)
        assert b.provenance == "estimated"
        assert b.padding_mm == Z.ESTIMATED_PADDING_MM


class TestAWorkFrameIsActive:
    """How GetForwardKin answers while a work frame is active has not been
    seen on hardware. If its answers are then in that frame, a frame 100 mm
    above the base reads as an arm with a 100 mm shorter column, and one
    shifted sideways or turned as no FR arm at all. Neither is evidence
    about the arm, so nothing is concluded until no work frame is active."""

    UP = (0.0, 0.0, 100.0, 0.0, 0.0, 0.0)

    def test_nothing_is_settled_and_the_caller_is_told(self):
        with pytest.raises(model_mod.WorkFrameActive):
            model_mod.learn_arm(FR5, controller(152, 425, 395, 102, 102),
                                frames=active(work=self.UP))
        assert model_mod.ARMS["fr5"] is model_mod.BUILT_IN["fr5"]
        assert "fr5" not in model_mod.LEARNED

    def test_a_shorter_column_is_not_what_it_is_taken_for(self):
        """These are the answers of an FR5 seen from a frame 100 mm up, if
        GetForwardKin follows the work frame: a 52 mm column fits them to
        the last digit. Without the work frame they would replace the
        chain."""
        with pytest.raises(model_mod.WorkFrameActive):
            model_mod.learn_arm(FR5, controller(52, 425, 395, 102, 102),
                                frames=active(work=self.UP))
        assert model_mod.lengths_of(model_mod.ARMS["fr5"])[0] == 152.0

    def test_the_controller_is_not_asked_for_answers_it_cannot_use(self):
        asked = []
        answers = controller(152, 425, 395, 102, 102)

        def forward_kin(joints):
            asked.append(1)
            return answers(joints)
        with pytest.raises(model_mod.WorkFrameActive):
            model_mod.learn_arm(FR5, forward_kin, frames=active(work=self.UP))
        assert asked == []

    def test_a_turned_frame_counts_as_much_as_a_shifted_one(self):
        with pytest.raises(model_mod.WorkFrameActive):
            model_mod.learn_arm(
                FR5, controller(152, 425, 395, 102, 102),
                frames=active(work=(0.0, 0.0, 0.0, 0.0, 0.0, 30.0)))

    def test_an_arm_with_nothing_built_in_is_not_fitted(self):
        with pytest.raises(model_mod.WorkFrameActive):
            model_mod.learn_arm(
                FR10, controller(180, 700, 586, 159, 114,
                                 end=(0.0, 0.0, 106.0)),
                frames=active(work=self.UP))
        assert "fr10" not in model_mod.ARMS
        assert "fr10" not in model_mod.LEARNED

    def test_it_is_a_reason_to_ask_again_like_answers_that_changed(self):
        assert issubclass(model_mod.WorkFrameActive, model_mod.NotSettled)
        assert issubclass(model_mod.Unsteady, model_mod.NotSettled)

    def test_a_work_frame_of_zeros_is_no_work_frame(self):
        arm = model_mod.learn_arm(FR5, controller(152, 425, 395, 102, 102),
                                  frames=active())
        assert arm is model_mod.BUILT_IN["fr5"]
        assert model_mod.LEARNED["fr5"]["work_frame"] == "none"

    def test_a_work_frame_that_cannot_be_read_is_said_not_assumed(self):
        """Firmware with no call for it. The comparison is still made, as
        it always was, and the answer says what it could not rule out."""
        arm = model_mod.learn_arm(FR5, controller(152, 425, 395, 102, 102),
                                  frames=active(work=None))
        assert arm is model_mod.BUILT_IN["fr5"]
        assert model_mod.LEARNED["fr5"]["work_frame"] == "not read"

    def test_asked_without_what_is_active_it_says_the_same(self):
        model_mod.learn_arm(FR5, controller(152, 425, 395, 102, 102))
        assert model_mod.LEARNED["fr5"]["work_frame"] == "not read"


class TestWhatIsActiveChangesWhileAsking:
    """The tool's offset is read before the twelve questions and again
    after them. A program that switched tools before the first question
    leaves answers that agree with each other and with neither reading
    alone; only the two readings show it."""

    @staticmethod
    def readings(*each):
        each = iter(each)
        return lambda: next(each)()

    def test_another_tool_after_than_before_settles_nothing(self):
        with pytest.raises(model_mod.Unsteady):
            model_mod.learn_arm(
                FR5, controller(152, 425, 395, 102, 102,
                                end=(0.0, 0.0, 300.0)),
                frames=self.readings(active(tool=(0.0, 0.0, 150.0)),
                                     active(tool=(0.0, 0.0, 200.0))))
        assert model_mod.ARMS["fr5"] is model_mod.BUILT_IN["fr5"]
        assert "fr5" not in model_mod.LEARNED

    def test_a_work_frame_that_appears_while_asking_settles_nothing(self):
        with pytest.raises(model_mod.NotSettled):
            model_mod.learn_arm(
                FR5, controller(152, 425, 395, 102, 102),
                frames=self.readings(
                    active(), active(work=TestAWorkFrameIsActive.UP)))
        assert "fr5" not in model_mod.LEARNED

    def test_an_arm_with_nothing_built_in_is_not_fitted_across_a_switch(
            self):
        with pytest.raises(model_mod.Unsteady):
            model_mod.learn_arm(
                FR10, controller(180, 700, 586, 159, 114,
                                 end=(0.0, 0.0, 306.0)),
                frames=self.readings(active(tool=(0.0, 0.0, 150.0)),
                                     active(tool=(0.0, 0.0, 200.0))))
        assert "fr10" not in model_mod.ARMS

    def test_the_same_tool_twice_is_steady(self):
        arm = model_mod.learn_arm(
            FR5, controller(152, 425, 395, 102, 102, end=(0.0, 0.0, 250.0)),
            frames=self.readings(active(tool=(0.0, 0.0, 150.0)),
                                 active(tool=(0.0, 0.0, 150.0))))
        assert arm is model_mod.BUILT_IN["fr5"]


class TestWhatTheComparisonRestsOn:
    @pytest.mark.parametrize("aid", sorted(model_mod.BUILT_IN))
    def test_every_built_in_chain_is_five_lengths_on_the_fr_structure(
            self, aid):
        """The fit can only find five lengths. A built-in chain with
        anything else in it (a sideways offset, another twist) could not
        be compared this way, and must not be added without changing the
        comparison."""
        arm = model_mod.BUILT_IN[aid]
        assert arm.chain == model_mod.chain_from_lengths(
            *model_mod.lengths_of(arm))

    @pytest.mark.parametrize("aid", sorted(model_mod.BUILT_IN))
    def test_every_built_in_flange_lies_on_the_last_axis(self, aid):
        """The flange is compared as one distance along that axis. A
        built-in flange with a sideways part could not be."""
        assert model_mod.BUILT_IN[aid].flange_mm[:2] == (0.0, 0.0)


class TestTheZoneBodyOfAReplacedChain:
    """The FR5's capsules were fitted around the shell of the arm the chain
    was measured on. On a chain with a 130 mm wrist offset they would sit
    28 mm short of the housing they stand for, with no padding, and still
    be called fitted."""

    def test_it_is_not_called_fitted_and_it_is_padded(self):
        model_mod.learn_arm(FR5, controller(155, 425, 395, 130, 102))
        b = Z.body_for(FR5)
        assert b.provenance == "estimated"
        assert b.padding_mm == Z.ESTIMATED_PADDING_MM
        assert "lengths" in b.note

    def test_each_shape_moves_with_the_joint_it_sits_at(self):
        fitted = Z.body_for(FR5).links
        model_mod.learn_arm(FR5, controller(155, 425, 395, 130, 102))
        links = Z.body_for(FR5).links
        # The shoulder housing, drawn 140..155 mm up a 152 mm column that
        # is now 155 mm: the far end goes up the full 3 mm, the near end
        # 140/152 of it.
        assert (links[0].frame, links[0].r) == (1, 88)
        assert links[0].a == pytest.approx((0, 0, 142.763), abs=1e-3)
        assert links[0].b == pytest.approx((0, 0, 158.0), abs=1e-3)
        # The wrist housing, drawn 85..110 mm along a 102 mm offset that
        # is now 130 mm: 85 + 28 * 85/102, and 110 + 28.
        assert (links[7].frame, links[7].r) == (4, 68)
        assert links[7].a == pytest.approx((0, 0, 108.333), abs=1e-3)
        assert links[7].b == pytest.approx((0, 0, 138.0), abs=1e-3)
        # A length that did not change leaves its shapes where they were.
        assert links[1:7] == fitted[1:7]
        assert links[8:] == fitted[8:]

    def test_an_arm_that_agrees_keeps_the_fitted_shell(self):
        fitted = Z.body_for(FR5)
        model_mod.learn_arm(FR5, controller(152, 425, 395, 102, 102))
        b = Z.body_for(FR5)
        assert b.provenance == "fitted" and b.padding_mm == 0
        assert b.links == fitted.links

    def test_a_longer_upper_arm_stretches_its_tube_and_carries_the_elbow(
            self):
        fr5 = model_mod.BUILT_IN["fr5"]
        longer = model_mod.Arm(
            "fr5", model_mod.chain_from_lengths(152, 525, 395, 102, 102),
            fr5.flange_mm, 0)
        was = Z.body_for(FR5).links
        now = Z.reseated(was, fr5, longer)
        # Shoulder end of the upper arm: stays.
        assert now[1] == was[1]
        # The tube ran from 60 to 365 mm along a 425 mm link: each end
        # keeps its share of the 100 mm added.
        assert now[2].a == pytest.approx((-74.118, 0, 131), abs=1e-3)
        assert now[2].b == pytest.approx((-450.882, 0, 131), abs=1e-3)
        # The elbow housing sits on the elbow.
        assert now[3].a == pytest.approx((-525, 0, 100), abs=1e-3)
        assert now[3].b == pytest.approx((-525, 0, 160), abs=1e-3)
        assert [c.r for c in now] == [c.r for c in was]

    @pytest.mark.parametrize("model", [FR5, FR20])
    def test_the_same_lengths_leave_every_shape_where_it_was(self, model):
        arm = model_mod.arm_for(model)
        was = Z.body_for(model).links
        assert Z.reseated(was, arm, arm) == was

    def test_a_replaced_fr20_chain_keeps_the_fr20s_shapes_on_its_lengths(
            self):
        """A forearm of 700 mm where the measured FR20 has 716."""
        was = Z.body_for(FR20).links
        model_mod.learn_arm(
            FR20, controller(215, 1000, 700, 166, 138, end=(0, 0, 120.0)))
        b = Z.body_for(FR20)
        assert b.provenance == "estimated"
        assert b.padding_mm == Z.ESTIMATED_PADDING_MM
        # The forearm tube ends at the wrist, and the housing there moves
        # with it.
        assert (was[6].a, was[6].b) == ((0, 0, 16), (-716, 0, 16))
        assert b.links[6].a == pytest.approx((0, 0, 16), abs=1e-3)
        assert b.links[6].b == pytest.approx((-700, 0, 16), abs=1e-3)
        assert b.links[7].a == pytest.approx((-700, 0, -44), abs=1e-3)
        assert b.links[7].b == pytest.approx((-700, 0, 96), abs=1e-3)

    def test_a_refused_model_has_no_body(self):
        """No body means the zone check refuses motion while zones exist
        (ZoneSettings.model), the same as for any arm with no geometry."""
        model_mod.learn_arm(FR5, TestAControllerNoFrChainReproduces.odd)
        assert Z.body_for(FR5) is None

    @pytest.mark.parametrize("aid", sorted(model_mod.BUILT_IN))
    def test_every_built_in_arm_has_shapes_to_move(self, aid):
        d1, a2, a3, d4, d5 = model_mod.lengths_of(model_mod.BUILT_IN[aid])
        model_mod.learn_arm(
            aid, controller(d1, a2, a3, d4 + 10, d5,
                            end=model_mod.BUILT_IN[aid].flange_mm))
        assert Z.body_for(aid).provenance == "estimated"


class TestTheGatewayAsksItsController:
    def test_an_fr5_of_another_generation_is_served_with_its_own_lengths(
            self, fake, monkeypatch):
        c = gateway(fake)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            controller(155, 425, 395, 130, 102))
        app_mod._learn_arm()
        d = c.get("/api/v1/model").json()
        assert d["model"] == "fr5"
        assert d["chain"][1]["xyz_mm"] == pytest.approx([0, 0, 155], abs=1e-3)
        assert d["chain"][4]["xyz_mm"] == pytest.approx([0, 0, 130], abs=1e-3)
        assert d["flange_mm"] == [0.0, 0.0, 100.0]
        assert d["fit"]["built_in"] == "replaced"
        assert d["fit"]["differs_in"] == ["d1", "d4"]

    def test_what_is_said_about_a_replaced_chain_is_about_that_chain(
            self, fake, monkeypatch):
        """Not the 59 poses and the 0.00 mm of the arm this project
        measured: those belong to another arm."""
        c = gateway(fake)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            controller(155, 425, 395, 130, 102))
        app_mod._learn_arm()
        d = c.get("/api/v1/model").json()
        assert "startup" in d["measured_how"]
        assert d["samples"] == 12
        assert d["worst_case_mm"] == d["fit"]["worst_mm"]
        assert "0.00 mm" not in d["verification"]
        assert "GetForwardKin" in d["verification"]
        assert "fr5v6" not in d["note"]

    def test_its_urdf_carries_its_lengths(self, fake, monkeypatch):
        c = gateway(fake)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            controller(155, 425, 395, 130, 102))
        app_mod._learn_arm()
        root = ET.fromstring(c.get("/api/v1/model/urdf?visuals=none").text)
        origin = {j.get("name"): j.find("origin").get("xyz").split()
                  for j in root.findall("joint")}
        assert origin["j2"][2] == "0.155000"
        assert origin["j5"][2] == "0.130000"

    def test_an_arm_that_agrees_says_so_and_keeps_what_was_measured(
            self, fake, monkeypatch):
        c = gateway(fake)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            controller(152, 425, 395, 102, 102))
        app_mod._learn_arm()
        d = c.get("/api/v1/model").json()
        assert d["fit"]["built_in"] == "agrees"
        assert d["samples"] == 59
        assert d["chain"][1]["xyz_mm"] == [0.0, 0.0, 152.0]

    def test_the_simulator_is_said_to_be_the_simulator(self, fake):
        c = gateway(fake, simulator=True)
        app_mod._learn_arm()
        assert c.get("/api/v1/model").json()["fit"]["built_in"] == "simulator"

    def test_before_the_controller_was_asked_nothing_is_claimed(self, fake):
        c = gateway(fake)
        assert c.get("/api/v1/model").json()["fit"] is None

    def test_a_refused_model_answers_404_and_says_why(
            self, fake, monkeypatch):
        c = gateway(fake)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            TestAControllerNoFrChainReproduces.odd)
        app_mod._learn_arm()
        r = c.get("/api/v1/model")
        assert r.status_code == 404
        d = r.json()["detail"]
        assert d["fit"]["built_in"] == "refused"
        assert "no FR chain" in d["message"]
        assert d["published"] == "/api/v1/arms/fr5/urdf"
        assert c.get("/api/v1/model/urdf").status_code == 404

    def test_the_running_gateway_asks_by_itself(self, fake, monkeypatch):
        client = gateway(fake)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            controller(155, 425, 395, 130, 102))
        with client:
            until = time.monotonic() + 10
            while (time.monotonic() < until and model_mod.LEARNED.get(
                    "fr5", {}).get("built_in") != "replaced"):
                time.sleep(0.02)
            assert model_mod.LEARNED["fr5"]["built_in"] == "replaced"


class TestTheDriverReadsWhatIsActive:
    def test_the_active_tools_offset(self, fake, driver):
        with_tool(fake, 10.0, -20.0, 128.0)
        assert driver.tool_offset() == [10.0, -20.0, 128.0, 0.0, 0.0, 0.0]

    def test_the_active_work_frames_offset(self, fake, driver):
        assert driver.work_frame_offset() == [0.0] * 6
        with_work_frame(fake, 0.0, 0.0, 100.0, 0.0, 0.0, 30.0)
        assert driver.work_frame_offset() == [0.0, 0.0, 100.0,
                                              0.0, 0.0, 30.0]

    def test_a_refusal_is_not_an_offset_of_zeros(self, fake, driver,
                                                 monkeypatch):
        """A faulted controller answers many reads with error 14 and
        zeros behind it. Zeros would read as "no tool"."""
        monkeypatch.setattr(driver, "_call",
                            lambda *a, **k: [14, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        with pytest.raises(RobotError):
            driver.tool_offset()
        with pytest.raises(RobotError):
            driver.work_frame_offset()

    def test_an_answer_that_is_not_six_numbers_is_not_an_offset(
            self, fake, driver, monkeypatch):
        monkeypatch.setattr(driver, "_call", lambda *a, **k: [0, 1.0, 2.0])
        with pytest.raises(RobotError):
            driver.tool_offset()

    @pytest.mark.parametrize("reply", [
        [0, [10.0, -20.0, 128.0, 0.0, 0.0, 0.0]],
        [0, 10.0, -20.0, 128.0, 0.0, 0.0, 0.0, 7.0],
    ])
    def test_the_other_shapes_a_controller_answers_in_are_read_the_same(
            self, fake, driver, monkeypatch, reply):
        """Six numbers in a list of their own, or with more behind them:
        the shapes fws.tool_table already reads this call in."""
        monkeypatch.setattr(driver, "_call", lambda *a, **k: reply)
        assert driver.tool_offset() == [10.0, -20.0, 128.0, 0.0, 0.0, 0.0]


class TestTheGatewayReadsWhatIsActive:
    """The gateway asks its controller which tool and work frame are
    active, before the twelve questions and after them
    (model.learn_arm)."""

    def test_the_active_tool_is_taken_off_the_end_point(
            self, fake, monkeypatch):
        c = gateway(fake)
        with_tool(fake, 0.0, 0.0, 128.0)
        monkeypatch.setattr(
            app_mod.driver, "forward_kin",
            controller(152, 425, 395, 102, 102, end=(0.0, 0.0, 228.0)))
        app_mod._learn_arm()
        fit = c.get("/api/v1/model").json()["fit"]
        assert fit["built_in"] == "agrees"
        assert fit["flange"] == {"mm": 100.0, "from": "controller",
                                 "tool_offset_mm": [0.0, 0.0, 128.0]}
        assert fit["work_frame"] == "none"

    def test_an_fr10_with_a_tool_is_served_with_its_own_flange(
            self, fake, monkeypatch):
        c = gateway(fake)
        monkeypatch.setattr(
            app_mod.driver, "version",
            lambda *a, **k: Version(hardware=FR10, software="V3.8.5",
                                    qnx="7.0"))
        with_tool(fake, 0.0, 0.0, 128.0)
        monkeypatch.setattr(
            app_mod.driver, "forward_kin",
            controller(180, 700, 586, 159, 114, end=(0.0, 0.0, 234.0)))
        app_mod._learn_arm()
        d = c.get("/api/v1/model").json()
        assert d["model"] == "fr10"
        assert d["flange_mm"] == pytest.approx([0.0, 0.0, 106.0], abs=1e-3)
        assert d["fit"]["flange"]["from"] == "controller"
        root = ET.fromstring(c.get("/api/v1/model/urdf?visuals=none").text)
        flange = next(j for j in root.findall("joint")
                      if j.get("name") == "flange")
        assert flange.find("origin").get("xyz").split()[2] == "0.106000"

    def test_firmware_with_no_call_for_the_tool_offset_still_gets_a_model(
            self, fake, monkeypatch):
        """The flange is then not compared, and the answer says so."""
        c = gateway(fake)
        fake.fail_once("GetTCPOffset", code=-506,
                       message="Method 'GetTCPOffset' not defined", times=50)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            controller(152, 425, 395, 102, 102))
        app_mod._learn_arm()
        fit = c.get("/api/v1/model").json()["fit"]
        assert fit["built_in"] == "agrees"
        assert fit["flange"]["from"] == "built_in"
        assert "could not be read" in fit["flange"]["why"]

    def test_firmware_with_no_call_for_the_work_frame_is_compared_and_says_so(
            self, fake, monkeypatch):
        c = gateway(fake)
        fake.fail_once("GetWObjOffset", code=-506,
                       message="Method 'GetWObjOffset' not defined", times=50)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            controller(152, 425, 395, 102, 102))
        app_mod._learn_arm()
        fit = c.get("/api/v1/model").json()["fit"]
        assert fit["built_in"] == "agrees"
        assert fit["work_frame"] == "not read"

    def test_while_a_work_frame_is_active_nothing_is_claimed(
            self, fake, monkeypatch):
        c = gateway(fake)
        with_work_frame(fake, 0.0, 0.0, 100.0, 0.0, 0.0, 0.0)
        # What an FR5 answers from a frame 100 mm up, if GetForwardKin
        # follows the work frame.
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            controller(52, 425, 395, 102, 102))
        app_mod._learn_arm()
        d = c.get("/api/v1/model").json()
        assert d["fit"] is None
        assert d["chain"][1]["xyz_mm"] == [0.0, 0.0, 152.0]

    def test_an_active_work_frame_makes_it_ask_again_later(
            self, fake, monkeypatch, capsys):
        gateway(fake)
        with_work_frame(fake, 0.0, 0.0, 100.0, 0.0, 0.0, 0.0)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            controller(152, 425, 395, 102, 102))
        monkeypatch.setattr(app_mod, "MODEL_RETRY_S", 0.01)
        real, attempts = app_mod.driver.version, []

        def version(*a, **k):
            # Each attempt starts by asking which arm this is. By the
            # third, the program is done with its work frame.
            attempts.append(1)
            if len(attempts) == 3:
                with_work_frame(fake, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
            return real(*a, **k)
        monkeypatch.setattr(app_mod.driver, "version", version)
        capsys.readouterr()
        app_mod._learn_arm(threading.Event())
        assert len(attempts) == 3
        assert model_mod.LEARNED["fr5"]["built_in"] == "agrees"
        out = capsys.readouterr().out
        # Said once, and not as a controller that could not be asked.
        assert out.count("a work frame is active") == 1
        assert "could not ask" not in out
        assert "asking again" in out

    def test_a_tool_offset_refused_for_now_is_asked_for_again(
            self, fake, monkeypatch):
        """A faulted controller answers many reads with error 14. That is
        not a controller without a tool, and not firmware without the
        call: it is asked again, and the flange is compared when it
        answers."""
        gateway(fake)
        real, calls = app_mod.driver.tool_offset, []

        def refuses_twice():
            calls.append(1)
            if len(calls) <= 2:
                raise RobotError("GetTCPOffset returned error 14")
            return real()
        monkeypatch.setattr(app_mod.driver, "tool_offset", refuses_twice)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            controller(152, 425, 395, 102, 102))
        monkeypatch.setattr(app_mod, "MODEL_RETRY_S", 0.01)
        app_mod._learn_arm(threading.Event())
        assert model_mod.LEARNED["fr5"]["flange"]["from"] == "controller"
        # Two refused attempts, then one that read it before the
        # questions and after them.
        assert len(calls) == 4

    def test_its_readings_never_hold_the_connection_long(
            self, fake, monkeypatch):
        gateway(fake)
        seen = []

        def spy_on(real):
            def spy():
                seen.append(getattr(driver_mod._background, "timeout_s",
                                    None))
                return real()
            return spy
        for name in ("tool_offset", "work_frame_offset"):
            monkeypatch.setattr(app_mod.driver, name,
                                spy_on(getattr(app_mod.driver, name)))
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            controller(152, 425, 395, 102, 102))
        app_mod._learn_arm()
        assert len(seen) == 4           # each, before the questions and after
        assert set(seen) == {driver_mod.BACKGROUND_TIMEOUT_S}

    def test_a_reading_after_the_gateway_stopped_is_dropped(
            self, fake, monkeypatch):
        gateway(fake)
        done = threading.Event()
        real, calls = app_mod.driver.tool_offset, []

        def stops_at_the_second_reading():
            calls.append(1)
            if len(calls) == 2:
                done.set()
            return real()
        monkeypatch.setattr(app_mod.driver, "tool_offset",
                            stops_at_the_second_reading)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            controller(152, 425, 395, 102, 102))
        app_mod._learn_arm(done)
        assert "fr5" not in model_mod.LEARNED


class TestWhatTheLogSays:
    def ask(self, fake, monkeypatch, capsys, forward_kin=None,
            tool=None, hardware=None) -> str:
        gateway(fake, simulator=forward_kin is None)
        if tool is not None:
            with_tool(fake, *tool)
        if hardware is not None:
            monkeypatch.setattr(
                app_mod.driver, "version",
                lambda *a, **k: Version(hardware=hardware,
                                        software="V3.8.5", qnx="7.0"))
        if forward_kin is not None:
            monkeypatch.setattr(app_mod.driver, "forward_kin", forward_kin)
        capsys.readouterr()
        app_mod._learn_arm()
        return capsys.readouterr().out

    def test_a_compared_flange_is_in_the_line(
            self, fake, monkeypatch, capsys):
        out = self.ask(fake, monkeypatch, capsys,
                       controller(152, 425, 395, 102, 102,
                                  end=(0.0, 0.0, 228.0)),
                       tool=(0.0, 0.0, 128.0))
        assert "[model] fr5: the built-in chain agrees" in out
        assert "flange 100.0 mm, the active tool taken off" in out

    def test_with_no_tool_active_it_says_so(self, fake, monkeypatch, capsys):
        out = self.ask(fake, monkeypatch, capsys,
                       controller(152, 425, 395, 102, 102))
        assert "flange 100.0 mm, no tool active" in out

    def test_a_flange_that_was_not_compared_is_said_not_to_be(
            self, fake, monkeypatch, capsys):
        fake.fail_once("GetTCPOffset", code=-506,
                       message="Method 'GetTCPOffset' not defined", times=50)
        out = self.ask(fake, monkeypatch, capsys,
                       controller(152, 425, 395, 102, 102))
        assert "[model] fr5: the built-in chain agrees" in out
        assert "flange not compared" in out and "could not be read" in out

    def test_another_flange_is_named_among_the_lengths(
            self, fake, monkeypatch, capsys):
        out = self.ask(fake, monkeypatch, capsys,
                       controller(152, 425, 395, 102, 102,
                                  end=(0.0, 0.0, 110.0)))
        assert "DIFFER" in out and "in d6" in out and "10.0 mm" in out

    def test_a_fitted_arm_says_where_its_flange_is_from(
            self, fake, monkeypatch, capsys):
        out = self.ask(fake, monkeypatch, capsys,
                       controller(180, 700, 586, 159, 114,
                                  end=(0.0, 0.0, 234.0)),
                       tool=(0.0, 0.0, 128.0), hardware=FR10)
        assert "[model] fr10: fitted from 12 GetForwardKin answers" in out
        assert "flange 106.0 mm, the active tool taken off" in out
        assert "agrees with the published lengths" in out

    def test_a_published_flange_is_said_to_be_the_published_one(
            self, fake, monkeypatch, capsys):
        fake.fail_once("GetTCPOffset", code=-506,
                       message="Method 'GetTCPOffset' not defined", times=50)
        out = self.ask(fake, monkeypatch, capsys,
                       controller(180, 700, 586, 159, 114,
                                  end=(0.0, 0.0, 234.0)), hardware=FR10)
        assert "flange 106.0 mm is the published one" in out
        assert "could not be read" in out

    def test_a_work_frame_that_could_not_be_read_is_in_the_line(
            self, fake, monkeypatch, capsys):
        fake.fail_once("GetWObjOffset", code=-506,
                       message="Method 'GetWObjOffset' not defined", times=50)
        out = self.ask(fake, monkeypatch, capsys,
                       controller(152, 425, 395, 102, 102))
        assert "work frame not read" in out

    def test_other_lengths_are_named_with_the_size_of_the_difference(
            self, fake, monkeypatch, capsys):
        out = self.ask(fake, monkeypatch, capsys,
                       controller(155, 425, 395, 130, 102))
        assert "[model] fr5:" in out
        assert "DIFFER" in out and "d1, d4" in out and "28.0 mm" in out
        assert "its own lengths are used" in out

    def test_an_arm_that_agrees_is_confirmed_in_one_line(
            self, fake, monkeypatch, capsys):
        out = self.ask(fake, monkeypatch, capsys,
                       controller(152, 425, 395, 102, 102))
        assert "[model] fr5: the built-in chain agrees" in out
        assert "12 GetForwardKin answers" in out
        assert out.count("[model]") == 1

    def test_a_refused_model_is_said_loudly(self, fake, monkeypatch, capsys):
        out = self.ask(fake, monkeypatch, capsys,
                       TestAControllerNoFrChainReproduces.odd)
        assert "[model] fr5: NO MODEL" in out
        assert "no FR chain" in out

    def test_the_simulator_is_named(self, fake, monkeypatch, capsys):
        out = self.ask(fake, monkeypatch, capsys)
        assert "[model] fr5:" in out and "simulator" in out


class TestAControllerThatIsNotThereYet:
    """The gateway on the cell's Pi is usually up before the controller
    has booted. Asking once at startup would mean never asking."""

    def test_it_is_asked_again_until_it_answers(
            self, fake, monkeypatch, capsys):
        gateway(fake, simulator=True)
        real, calls = app_mod.driver.version, []

        def late(*a, **k):
            calls.append(1)
            if len(calls) < 3:
                raise TransportError("no route to host")
            return real(*a, **k)
        monkeypatch.setattr(app_mod.driver, "version", late)
        monkeypatch.setattr(app_mod, "MODEL_RETRY_S", 0.01)
        app_mod._learn_arm(threading.Event())
        assert len(calls) == 3
        assert model_mod.LEARNED["fr5"]["built_in"] == "simulator"
        # Said once, not on every attempt.
        assert capsys.readouterr().out.count("could not ask") == 1

    def test_it_stops_asking_when_the_gateway_stops(self, fake, monkeypatch):
        gateway(fake)
        monkeypatch.setattr(app_mod.driver, "version", dead)
        monkeypatch.setattr(app_mod, "MODEL_RETRY_S", 0.01)
        done = threading.Event()
        t = threading.Thread(target=app_mod._learn_arm, args=(done,),
                             daemon=True)
        t.start()
        time.sleep(0.1)
        assert t.is_alive(), "still asking while the gateway runs"
        done.set()
        t.join(2)
        assert not t.is_alive()
        assert "fr5" not in model_mod.LEARNED

    def test_an_answer_that_arrives_after_the_gateway_stopped_is_dropped(
            self, fake, monkeypatch):
        """A half-finished comparison must not write into the next
        gateway's state."""
        gateway(fake)
        done = threading.Event()
        real = app_mod.driver.forward_kin

        def stops_midway(joints):
            done.set()
            return real(joints)
        monkeypatch.setattr(app_mod.driver, "forward_kin", stops_midway)
        app_mod._learn_arm(done)
        assert "fr5" not in model_mod.LEARNED

    def test_asked_directly_it_asks_once(self, fake, monkeypatch):
        gateway(fake)
        calls = []

        def never(*a, **k):
            calls.append(1)
            raise TransportError("no route to host")
        monkeypatch.setattr(app_mod.driver, "version", never)
        monkeypatch.setattr(app_mod, "MODEL_RETRY_S", 0.01)
        # On a thread, so that asking for ever fails here instead of
        # hanging the run.
        t = threading.Thread(target=app_mod._learn_arm, daemon=True)
        t.start()
        t.join(2)
        assert not t.is_alive(), "still asking, with nothing to stop it"
        assert len(calls) == 1

    def test_its_questions_never_hold_the_connection_long(
            self, fake, monkeypatch):
        """Nobody waits on this thread, so each call carries the short
        background timeout: on 3.9.8 the controller ignores connects for
        seconds during a run, and a full-length wait there holds the one
        connection a stop may need."""
        gateway(fake)
        real, seen = app_mod.driver.forward_kin, []

        def spy(joints):
            seen.append(getattr(driver_mod._background, "timeout_s", None))
            return real(joints)
        monkeypatch.setattr(app_mod.driver, "forward_kin", spy)
        app_mod._learn_arm()
        assert len(seen) == 13          # twelve joint sets, the first twice
        assert set(seen) == {driver_mod.BACKGROUND_TIMEOUT_S}


class TestARefusedModelIsAskedAgain:
    """A refusal used to be final for the life of the gateway. But the
    answers no FR chain reproduces need not be about the arm: whatever
    setting changes what GetForwardKin means (an external tool, a mode
    nobody here has seen) reads the same, and the model was gone until
    someone restarted the gateway. So the controller is asked again, more
    slowly, until it gives answers an FR chain reproduces."""

    ODD = staticmethod(TestAControllerNoFrChainReproduces.odd)

    @staticmethod
    def refused_for(n, monkeypatch, then):
        """The controller's kinematics are odd for the first `n` attempts
        and `then` afterwards. Returns the list of attempts made."""
        real, attempts = app_mod.driver.version, []
        state = {"fk": TestARefusedModelIsAskedAgain.ODD}

        def version(*a, **k):
            # Each attempt starts by asking which arm this is.
            attempts.append(1)
            if len(attempts) > n:
                state["fk"] = then
            return real(*a, **k)
        monkeypatch.setattr(app_mod.driver, "version", version)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            lambda joints: state["fk"](joints))
        monkeypatch.setattr(app_mod, "MODEL_RECHECK_S", 0.01)
        return attempts

    def test_a_later_agreement_puts_the_model_back(
            self, fake, monkeypatch, capsys):
        c = gateway(fake)
        attempts = self.refused_for(1, monkeypatch,
                                    controller(152, 425, 395, 102, 102))
        capsys.readouterr()
        app_mod._learn_arm(threading.Event())
        assert len(attempts) == 2
        assert model_mod.ARMS["fr5"] is model_mod.BUILT_IN["fr5"]
        assert model_mod.LEARNED["fr5"]["built_in"] == "agrees"
        assert c.get("/api/v1/model").status_code == 200
        out = capsys.readouterr().out
        assert out.count("NO MODEL") == 1
        assert "asking again" in out
        assert "the built-in chain agrees" in out

    def test_until_then_no_model_is_served(self, fake, monkeypatch):
        c = gateway(fake)
        seen = []
        attempts = self.refused_for(2, monkeypatch,
                                    controller(152, 425, 395, 102, 102))
        real = app_mod.driver.version

        def looks_in_between(*a, **k):
            if attempts:
                seen.append("fr5" in model_mod.ARMS)
            return real(*a, **k)
        monkeypatch.setattr(app_mod.driver, "version", looks_in_between)
        app_mod._learn_arm(threading.Event())
        # Looked at before attempts two and three: refused both times.
        assert seen == [False, False]
        assert c.get("/api/v1/model").status_code == 200

    def test_it_is_said_once_however_often_it_is_refused(
            self, fake, monkeypatch, capsys):
        gateway(fake)
        attempts = self.refused_for(3, monkeypatch,
                                    controller(152, 425, 395, 102, 102))
        capsys.readouterr()
        app_mod._learn_arm(threading.Event())
        assert len(attempts) == 4
        assert capsys.readouterr().out.count("NO MODEL") == 1

    def test_asked_directly_a_refusal_is_the_answer(
            self, fake, monkeypatch, capsys):
        gateway(fake)
        attempts = self.refused_for(99, monkeypatch, self.ODD)
        capsys.readouterr()
        # On a thread, so that asking for ever fails here, not hangs.
        t = threading.Thread(target=app_mod._learn_arm, daemon=True)
        t.start()
        t.join(5)
        assert not t.is_alive(), "still asking, with nothing to stop it"
        assert len(attempts) == 1
        out = capsys.readouterr().out
        assert "NO MODEL" in out and "asking again" not in out

    def test_it_stops_asking_when_the_gateway_stops(self, fake, monkeypatch):
        gateway(fake)
        attempts = self.refused_for(10 ** 6, monkeypatch, self.ODD)
        done = threading.Event()
        t = threading.Thread(target=app_mod._learn_arm, args=(done,),
                             daemon=True)
        t.start()
        until = time.monotonic() + 5
        while len(attempts) < 3 and time.monotonic() < until:
            time.sleep(0.01)
        assert len(attempts) >= 3, "asked again while the gateway runs"
        done.set()
        t.join(5)
        assert not t.is_alive()
        assert "fr5" not in model_mod.ARMS

    def test_an_arm_with_nothing_built_in_is_asked_again_too(
            self, fake, monkeypatch):
        gateway(fake)
        attempts = self.refused_for(
            1, monkeypatch,
            controller(180, 700, 586, 159, 114, end=(0.0, 0.0, 106.0)))
        counting = app_mod.driver.version

        def an_fr10(*a, **k):
            counting(*a, **k)
            return Version(hardware=FR10, software="V3.8.5", qnx="7.0")
        monkeypatch.setattr(app_mod.driver, "version", an_fr10)
        app_mod._learn_arm(threading.Event())
        assert len(attempts) == 2
        assert model_mod.LEARNED["fr10"]["accepted"] is True
        assert model_mod.lengths_of(model_mod.ARMS["fr10"]) == pytest.approx(
            (180, 700, 586, 159, 114), abs=1e-3)

    def test_a_controller_that_is_no_fr_arm_is_not_asked_again(
            self, fake, monkeypatch, capsys):
        """Its name says what it is. There is nothing to fit, and nothing
        a setting could change."""
        gateway(fake)
        attempts = []

        def not_an_arm(*a, **k):
            attempts.append(1)
            return Version(hardware="XYZ-100", software="V1", qnx="7.0")
        monkeypatch.setattr(app_mod.driver, "version", not_an_arm)
        monkeypatch.setattr(app_mod, "MODEL_RECHECK_S", 0.01)
        capsys.readouterr()
        t = threading.Thread(target=app_mod._learn_arm,
                             args=(threading.Event(),), daemon=True)
        t.start()
        t.join(5)
        assert not t.is_alive(), "still asking a controller that is no arm"
        assert len(attempts) == 1
        out = capsys.readouterr().out
        assert "NO MODEL" in out and "asking again" not in out

    def test_it_asks_again_more_slowly_than_a_controller_that_is_not_there(
            self):
        """A controller that is booting answers within the minute. One
        that is refused may stay so for hours, and each attempt is
        fourteen questions on the connection a running program uses."""
        assert app_mod.MODEL_RECHECK_S > app_mod.MODEL_RETRY_S

    def test_the_wait_after_a_refusal_is_that_slower_one(
            self, fake, monkeypatch):
        gateway(fake)
        attempts = self.refused_for(1, monkeypatch,
                                    controller(152, 425, 395, 102, 102))
        # Were the short wait used, this would return at once.
        monkeypatch.setattr(app_mod, "MODEL_RETRY_S", 0.0)
        monkeypatch.setattr(app_mod, "MODEL_RECHECK_S", 0.4)
        began = time.monotonic()
        app_mod._learn_arm(threading.Event())
        assert len(attempts) == 2
        assert time.monotonic() - began >= 0.4


class TestTheFallbackIsTheMeasuredFr5:
    """With the controller silent nobody can say which arm this is, and the
    page falls back to the FR5 and says so. That has to be the chain this
    project measured, not whatever the last controller left behind."""

    def test_a_refused_model_does_not_break_the_fallback(
            self, fake, monkeypatch):
        c = gateway(fake)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            TestAControllerNoFrChainReproduces.odd)
        app_mod._learn_arm()
        assert "fr5" not in model_mod.ARMS
        for name in ("version", "joint_limits", "forward_kin"):
            monkeypatch.setattr(app_mod.driver, name, dead)
        r = c.get("/api/v1/model")
        assert r.status_code == 200
        assert r.json()["chain"][1]["xyz_mm"] == [0.0, 0.0, 152.0]
        assert c.get("/api/v1/model/urdf?visuals=none").status_code == 200

    def test_the_default_urdf_is_the_measured_fr5_whatever_is_connected(
            self):
        model_mod.learn_arm(FR5, controller(155, 425, 395, 130, 102))
        root = ET.fromstring(model_mod.urdf(visuals="none"))
        origin = {j.get("name"): j.find("origin").get("xyz").split()
                  for j in root.findall("joint")}
        assert origin["j2"][2] == "0.152000"


class TestTheRecordSaysItInWords:
    """`verdict`: what was found, in the sentence the gateway writes to its
    log. It is kept with the record, so the log, GET /model, GET /arms and
    whatever prints them say the same thing about this controller."""

    def numbers(self, rec) -> str:
        return (f"{rec['samples']} GetForwardKin answers, "
                f"{rec['rms_mm']} mm RMS")

    def test_an_arm_that_agrees(self):
        model_mod.learn_arm(FR5, controller(152, 425, 395, 102, 102),
                            frames=active())
        rec = model_mod.LEARNED["fr5"]
        assert rec["samples"] == 12
        assert rec["verdict"] == (
            "the built-in chain agrees with this controller "
            f"({self.numbers(rec)}; largest difference in a length 0.0 mm; "
            "flange 100.0 mm, no tool active)")

    def test_an_arm_with_other_lengths(self):
        model_mod.learn_arm(FR5, controller(155, 425, 395, 130, 102),
                            frames=active())
        rec = model_mod.LEARNED["fr5"]
        assert rec["verdict"] == (
            "this controller's link lengths DIFFER from the built-in chain "
            "in d1, d4 by up to 28.0 mm -- its own lengths are used "
            f"({self.numbers(rec)}; flange 100.0 mm, no tool active); the "
            "zone body is now an estimate")

    def test_the_gateways_own_simulator(self):
        model_mod.learn_arm(FR5, sim_forward(), frames=active(
            tool=(0.0, 0.0, 50.0)), simulator=True)
        rec = model_mod.LEARNED["fr5"]
        assert rec["verdict"] == (
            "this is the gateway's own simulator, which moves the gateway's "
            "own chain for this model, so agreeing with it proves nothing "
            "about a real arm: the built-in chain agrees with this "
            f"controller ({self.numbers(rec)}; largest difference in a "
            "length 0.0 mm; flange 100.0 mm, the active tool taken off)")

    def test_a_built_in_arm_no_fr_chain_reproduces(self):
        model_mod.learn_arm(FR5, TestAControllerNoFrChainReproduces.odd)
        rec = model_mod.LEARNED["fr5"]
        assert rec["verdict"] == (
            "NO MODEL -- no FR chain of any lengths reproduces this "
            "controller's kinematics, so the built-in chain cannot be "
            "confirmed for it; no model is served for it")

    def test_an_arm_with_nothing_built_in(self):
        model_mod.learn_arm(
            FR10, controller(180, 700, 586, 159, 114, end=(0.0, 0.0, 234.0)),
            frames=active(tool=(0.0, 0.0, 128.0)))
        rec = model_mod.LEARNED["fr10"]
        assert rec["verdict"] == (
            f"fitted from {self.numbers(rec)}; flange 106.0 mm, the active "
            "tool taken off; agrees with the published lengths")

    def test_an_arm_with_nothing_built_in_and_other_lengths_than_published(
            self):
        """The FR10's published d1 is 180 mm; this one's is 190."""
        model_mod.learn_arm(
            FR10, controller(190, 700, 586, 159, 114, end=(0.0, 0.0, 106.0)),
            frames=active())
        rec = model_mod.LEARNED["fr10"]
        assert rec["verdict"] == (
            f"fitted from {self.numbers(rec)}; flange 106.0 mm, no tool "
            "active; DIFFERS from the published lengths in d1 by up to "
            "10.0 mm -- this controller's own lengths are used")

    def test_an_arm_with_nothing_built_in_that_is_refused(self):
        model_mod.learn_arm(FR10, TestAControllerNoFrChainReproduces.odd)
        assert model_mod.LEARNED["fr10"]["verdict"] == (
            "NO MODEL -- the FR chain structure does not reproduce this "
            "controller's kinematics; no model is served for it")

    @pytest.mark.parametrize("forward_kin", [
        controller(152, 425, 395, 102, 102),
        controller(155, 425, 395, 130, 102),
        TestAControllerNoFrChainReproduces.odd,
        None,                                  # the simulator's own
    ], ids=["agrees", "replaced", "refused", "simulator"])
    def test_the_log_line_is_the_verdict(
            self, fake, monkeypatch, capsys, forward_kin):
        gateway(fake, simulator=forward_kin is None)
        if forward_kin is not None:
            monkeypatch.setattr(app_mod.driver, "forward_kin", forward_kin)
        capsys.readouterr()
        app_mod._learn_arm()
        out = capsys.readouterr().out
        assert out == f"[model] fr5: {model_mod.LEARNED['fr5']['verdict']}\n"

    def test_the_model_serves_it(self, fake, monkeypatch):
        c = gateway(fake)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            controller(152, 425, 395, 102, 102))
        app_mod._learn_arm()
        verdict = c.get("/api/v1/model").json()["fit"]["verdict"]
        assert verdict.startswith(
            "the built-in chain agrees with this controller (12 ")
        assert c.get("/api/v1/arms").json()["fits"]["fr5"][
            "verdict"] == verdict

    def test_a_refused_model_says_it_in_its_refusal(self, fake, monkeypatch):
        c = gateway(fake)
        monkeypatch.setattr(app_mod.driver, "forward_kin",
                            TestAControllerNoFrChainReproduces.odd)
        app_mod._learn_arm()
        detail = c.get("/api/v1/model").json()["detail"]
        assert detail["fit"]["verdict"].startswith("NO MODEL -- no FR chain")


class TestWhatTheModelSaysAboutItsOwnNumbers:
    """GET /model describes the chain it serves. A built-in chain was
    measured on an arm this project runs, which need not be the one
    connected; what the connected controller said is under `fit`."""

    def model(self, fake, monkeypatch, forward_kin=None, hardware=None):
        c = gateway(fake, simulator=forward_kin is None)
        if hardware is not None:
            monkeypatch.setattr(
                app_mod.driver, "version",
                lambda *a, **k: Version(hardware=hardware,
                                        software="V3.8.5", qnx="7.0"))
        if forward_kin is not None:
            monkeypatch.setattr(app_mod.driver, "forward_kin", forward_kin)
        app_mod._learn_arm()
        return c.get("/api/v1/model").json()

    def test_a_built_in_chain_names_the_arm_it_was_measured_on(
            self, fake, monkeypatch):
        d = self.model(fake, monkeypatch, controller(152, 425, 395, 102, 102))
        assert d["fitted_against"] == (
            "the GetForwardKin of the FR5 this project runs; `fit` says how "
            "the connected controller compares")

    def test_on_the_simulator_it_does_not_say_this_controller(
            self, fake, monkeypatch):
        d = self.model(fake, monkeypatch)
        assert d["fit"]["built_in"] == "simulator"
        assert "this controller's own" not in d["fitted_against"]
        assert "the FR5 this project runs" in d["fitted_against"]

    def test_before_anything_was_asked_it_does_not_say_this_controller(
            self, fake):
        d = gateway(fake).get("/api/v1/model").json()
        assert d["fit"] is None
        assert "this controller's own" not in d["fitted_against"]

    def test_the_fr20_names_the_fr20(self, fake, monkeypatch):
        d = self.model(fake, monkeypatch,
                       controller(215, 1000, 716, 166, 138,
                                  end=(0.0, 0.0, 120.0)), hardware=FR20)
        assert d["fit"]["built_in"] == "agrees"
        assert "the FR20 this project runs" in d["fitted_against"]

    def test_the_fr20s_check_is_the_fr20s_own(self, fake, monkeypatch):
        """Its chain was fitted over 63 poses, and the flange pose that arm
        reported matched it to 0.01 mm. The console's 0.00 mm is the FR5's
        and is not said of it."""
        d = self.model(fake, monkeypatch,
                       controller(215, 1000, 716, 166, 138,
                                  end=(0.0, 0.0, 120.0)), hardware=FR20)
        assert "on the FR20 this project runs" in d["verification"]
        assert "63 poses" in d["verification"]
        assert "to 0.01 mm" in d["verification"]
        assert "0.00 mm" not in d["verification"]
        assert "`fit`" in d["verification"]

    def test_a_replaced_chain_was_fitted_to_this_controller(
            self, fake, monkeypatch):
        d = self.model(fake, monkeypatch, controller(155, 425, 395, 130, 102))
        assert d["fitted_against"] == "this controller's own GetForwardKin"

    def test_a_fitted_chain_was_fitted_to_this_controller(
            self, fake, monkeypatch):
        d = self.model(fake, monkeypatch,
                       controller(180, 700, 586, 159, 114,
                                  end=(0.0, 0.0, 106.0)), hardware=FR10)
        assert d["fitted_against"] == "this controller's own GetForwardKin"

    def test_the_check_of_a_built_in_chain_names_its_arm_and_points_to_fit(
            self, fake, monkeypatch):
        d = self.model(fake, monkeypatch)
        assert "on the FR5 this project runs" in d["verification"]
        assert "holding 0.00 mm on the live arm" not in d["verification"]
        assert "`fit`" in d["verification"]

    def test_a_fitted_chain_says_where_its_flange_is_from(
            self, fake, monkeypatch):
        """Since the active tool is taken off the end point, 'the flange
        distance is not part of the fit' no longer says what was done."""
        d = self.model(fake, monkeypatch, controller(155, 425, 395, 130, 102))
        assert "not part of the fit" not in d["verification"]
        assert "fit.flange" in d["verification"]


class TestTheZoneGuardIsToldWhichArmThisIs:
    """The zone guard needs the controller's model string and asked for it
    itself: the monitor on every pass until it was answered, also while a
    program ran on a controller that ignored connects (the simulator,
    23 Dec 2026). The arm check asks the same question in the background
    and tells the guard, which then has nothing to ask
    (tests/test_stop_is_never_held_up.py)."""

    def test_when_the_controller_has_said_it(self, fake, monkeypatch):
        gateway(fake)
        assert app_mod.zone_guard._model_string is None
        app_mod._learn_arm()
        assert app_mod.zone_guard._model_string == FR5

    def test_also_when_the_arm_was_fitted_earlier_in_this_process(
            self, fake, monkeypatch):
        """The chain of an arm with none built in is fitted once in a
        process. Its next gateway's guard was made to forget, as
        create_app() does, and is told again."""
        gateway(fake)
        monkeypatch.setattr(
            app_mod.driver, "version",
            lambda *a, **k: Version(hardware=FR10, software="V3.8.5",
                                    qnx="7.0"))
        monkeypatch.setattr(
            app_mod.driver, "forward_kin",
            controller(180, 700, 586, 159, 114, end=(0.0, 0.0, 106.0)))
        app_mod._learn_arm()
        assert model_mod.arm_for(FR10) is not None
        app_mod.zone_guard.forget_model()
        app_mod._learn_arm()
        assert app_mod.zone_guard._model_string == FR10

    def test_not_by_a_check_of_an_earlier_gateways_controller(
            self, fake, monkeypatch):
        """A gateway built while an earlier one's check is still out: the
        guard asks the driver the process holds now, and what another
        driver's controller said is not about that one."""
        gateway(fake)
        real = app_mod.driver.version

        def version():
            gateway(fake)       # the next gateway, while the question is out
            return real()

        monkeypatch.setattr(app_mod.driver, "version", version)
        app_mod._learn_arm()
        assert app_mod.zone_guard._model_string is None

    def test_not_by_a_check_whose_gateway_has_stopped(self, fake, monkeypatch):
        """The guard is one per process. A check that is still out when its
        gateway stops would tell the next gateway's guard which arm the old
        controller is."""
        gateway(fake)
        stopped = threading.Event()
        real = app_mod.driver.version

        def version():
            stopped.set()       # the gateway stops while the question is out
            return real()

        monkeypatch.setattr(app_mod.driver, "version", version)
        app_mod._learn_arm(stopped)
        assert app_mod.zone_guard._model_string is None
