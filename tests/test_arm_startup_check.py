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
from fws.driver import TransportError

FR5 = "FR5-V1-002(V6.0)"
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


def gateway(fake) -> TestClient:
    """A gateway in front of the simulator, built and not started: no
    background thread asks anything, so a test decides when the controller
    is asked (app_mod._learn_arm) and what it answers."""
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


class TestTheGatewaysOwnSimulator:
    def test_it_is_recognised_and_keeps_the_model_it_is_drawn_with(self):
        """`fws --simulator` reports an FR5 model string and moves a
        schematic arm (fws/testing/kinematics.py). That is known and said
        everywhere; the check must not take the model away from it, and
        must not call it an FR5 that agrees either."""
        from fws.testing import kinematics
        arm = model_mod.learn_arm(FR5, kinematics.forward)
        assert arm is model_mod.BUILT_IN["fr5"]
        assert model_mod.ARMS["fr5"] is model_mod.BUILT_IN["fr5"]
        rec = model_mod.LEARNED["fr5"]
        assert rec["accepted"] is True
        assert rec["built_in"] == "simulator"
        assert "simulator" in rec["note"]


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
        c = gateway(fake)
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


class TestWhatTheLogSays:
    def ask(self, fake, monkeypatch, capsys, forward_kin=None) -> str:
        gateway(fake)
        if forward_kin is not None:
            monkeypatch.setattr(app_mod.driver, "forward_kin", forward_kin)
        capsys.readouterr()
        app_mod._learn_arm()
        return capsys.readouterr().out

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
        gateway(fake)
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
