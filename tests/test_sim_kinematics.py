"""The simulator's real-arm kinematics (fws/testing/kinematics.py, SimArm).

The simulator moves the chain the gateway itself uses (fws/model.py), so
what it reports for a joint set is what the model, the console and the
served URDF put those joints at. The facts pinned here were read off real
controllers; the rest checks the solver against fws.model's own forward
kinematics, never against itself.
"""
from __future__ import annotations

import math
import random

import pytest

from fws import arms
from fws import model as model_mod
from fws import setup_math as sm
from fws.testing import kinematics as k

READY = [0.0, -90.0, 90.0, -90.0, -90.0, 0.0]


def _apart(a, b) -> tuple[float, float]:
    """Millimetres and degrees between two poses."""
    ra, _ = sm.pose_parts(a)
    rb, _ = sm.pose_parts(b)
    return (math.dist(a[:3], b[:3]),
            sm.rotation_angle_deg(sm.mat_mul(ra, sm.transpose(rb))))


class TestRealFacts:
    def test_fr20_ready_pose_with_the_128_mm_tool(self):
        """Measured on the FR20 (22 Dec 2026, 18:41 UTC): GetForwardKin of
        [0, -90, 90, -90, -90, 0] with tool 1 = (0, 0, 128) active answered
        (-854.000, -166.000, 967.000, 180, 0, 90)."""
        got = k.arm("fr20").forward(READY, [0, 0, 128, 0, 0, 0])
        assert got == pytest.approx([-854.0, -166.0, 967.0, 180.0, 0.0, 90.0],
                                    abs=1e-3)

    def test_fr20_flange_is_the_tool_less_128_mm(self):
        """Same reading: the flange was 128 mm from the TCP along the tool
        axis."""
        flange = k.arm("fr20").flange(READY)
        assert flange[:3] == pytest.approx([-854.0, -166.0, 1095.0], abs=1e-3)

    def test_fr20_joint_ranges_are_the_ones_it_reported(self):
        """/api/v1/robot on the FR20, same day."""
        assert [list(r) for r in k.arm("fr20").limits] == [
            [-175, 175], [-265, 85], [-160, 160],
            [-265, 85], [-175, 175], [-175, 175]]

    def test_fr20_inverse_of_the_reading_is_the_ready_pose(self):
        got = k.arm("fr20").inverse([-854.0, -166.0, 967.0, 180.0, 0.0, 90.0],
                                    READY, [0, 0, 128, 0, 0, 0])
        assert got == pytest.approx(READY, abs=1e-3)


class TestSameChainAsTheGateway:
    @pytest.mark.parametrize("aid", k.known_arms())
    def test_flange_is_fws_model_flange(self, aid):
        sim = k.arm(aid)
        rng = random.Random(aid)
        for _ in range(20):
            q = [rng.uniform(lo, hi) for lo, hi in sim.limits]
            fr = model_mod.frames(sim.arm, q)
            assert sim.flange(q)[:3] == pytest.approx(
                list(model_mod.flange_point(sim.arm, fr)), abs=1e-9)

    def test_fr5_and_fr20_are_the_measured_chains(self):
        assert k.arm("fr5").arm is model_mod.BUILT_IN["fr5"]
        assert k.arm("fr20").arm is model_mod.BUILT_IN["fr20"]
        assert k.arm("fr5").measured and k.arm("fr20").measured

    def test_other_arms_say_their_chain_is_not_measured(self):
        assert not k.arm("fr10").measured

    @pytest.mark.parametrize("aid", k.known_arms())
    def test_model_string_names_the_arm(self, aid):
        assert arms.arm_id(k.arm(aid).model_string) == aid

    def test_unknown_arm_is_refused(self):
        with pytest.raises(ValueError, match="no chain"):
            k.arm("fr99")

    def test_tool_point_is_the_flange_plus_the_tool(self):
        sim = k.arm("fr5")
        q = [10.0, -70.0, 80.0, -40.0, 30.0, 20.0]
        tool = [5.0, -3.0, 120.0, 0.0, 15.0, 0.0]
        want = sm.compose(sim.flange(q), tool)
        assert _apart(sim.forward(q, tool), want)[0] < 1e-3


class TestInverse:
    @pytest.mark.parametrize("aid", k.known_arms())
    def test_round_trip_with_a_tool(self, aid):
        sim = k.arm(aid)
        rng = random.Random(aid + "ik")
        for _ in range(60):
            q = [rng.uniform(lo, hi) for lo, hi in sim.limits]
            tool = [rng.uniform(-30, 30), rng.uniform(-30, 30),
                    rng.uniform(0, 200), rng.uniform(-60, 60),
                    rng.uniform(-60, 60), rng.uniform(-60, 60)]
            pose = sim.forward(q, tool)
            got = sim.inverse(pose, q, tool)
            mm, deg = _apart(sim.forward(got, tool), pose)
            assert mm < 0.01 and deg < 0.01
            for v, (lo, hi) in zip(got, sim.limits, strict=True):
                assert lo <= v <= hi

    def test_solves_from_the_reference(self):
        """Eight branches reach this pose; the one nearest the reference
        joints is the answer, as GetInverseKinRef gives."""
        sim = k.arm("fr5")
        pose = sim.forward(READY)
        assert len(sim.solutions(sim.flange(READY))) == 8
        assert sim.inverse(pose, READY) == pytest.approx(READY, abs=1e-3)
        flipped = sim.inverse(pose, [0, -90, -90, -90, -90, 0])
        assert flipped[2] < 0
        assert _apart(sim.forward(flipped), pose)[0] < 0.01

    def test_the_reference_configuration_is_kept(self):
        """Solving near the current joints keeps the arm's configuration
        (shoulder, elbow and wrist side), even where another branch is
        nearer by joint distance: the ready pose faces -x, so a target at
        +x is reached by turning J1 most of a turn."""
        sim = k.arm("fr5")
        tool = [0, 0, 50, 0, 0, 0]
        got = sim.inverse([450, 50, 300, 180, 0, 0], READY, tool)
        assert sim.configuration(got) == sim.configuration(READY)
        assert got[0] > 170

    def test_no_other_configuration_when_the_reference_one_leaves_a_range(
            self):
        """A little further round, J1 in the ready pose's configuration
        would be past 175 degrees. Other configurations reach the pose, but
        the controller refuses rather than switch (an FR20 on 3.9.8 did in
        all five such rows of tests/data/fr20_ikref_398.json), so this is
        error 112 too."""
        sim = k.arm("fr5")
        tool = [0, 0, 50, 0, 0, 0]
        pose = [450, 100, 300, 180, 0, 0]
        with pytest.raises(k.OutsideJointRanges, match="configuration"):
            sim.inverse(pose, READY, tool)
        flange = sm.compose(pose, sm.invert(tool))
        in_range = [cfg for cfg, q in sim.configurations(flange)
                    if sim._nearest_in_range(q, READY) is not None]
        assert in_range and sim.configuration(READY) not in in_range

    def test_a_line_in_front_of_the_ready_pose_stays_on_one_branch(self):
        sim = k.arm("fr5")
        tool = [0, 0, 50, 0, 0, 0]
        before = None
        for y in range(-250, 251, 25):
            q = sim.inverse([-450, y, 300, 180, 0, 0], READY, tool)
            if before is not None:
                assert max(abs(a - b) for a, b in zip(q, before, strict=True)) < 10
            before = q

    def test_whole_turns_go_to_the_side_of_the_reference(self):
        """J6 runs +-360 on the FR5: 170 and -190 are the same angle, and
        the answer takes the one nearer the reference."""
        sim = k.arm("fr5")
        q = [0.0, -90.0, 90.0, -90.0, -90.0, 170.0]
        pose = sim.forward(q)
        assert sim.inverse(pose, q)[5] == pytest.approx(170.0, abs=1e-3)
        near = [0.0, -90.0, 90.0, -90.0, -90.0, -180.0]
        assert sim.inverse(pose, near)[5] == pytest.approx(-190.0, abs=1e-3)

    def test_wrist_singularity_keeps_j6_at_the_reference(self):
        sim = k.arm("fr5")
        tool = [0, 0, 50, 0, 0, 0]
        q = [20.0, -80.0, 60.0, -70.0, 0.0, 15.0]
        pose = sim.forward(q, tool)
        assert sim.inverse(pose, q, tool) == pytest.approx(q, abs=1e-3)
        other = sim.inverse(pose, [20, -80, 60, -70, 0, 40], tool)
        assert other[5] == pytest.approx(40.0, abs=1e-3)
        assert _apart(sim.forward(other, tool), pose)[0] < 0.01


class TestRefusals:
    """Never more permissive than the arm: a path that validates on the
    simulator and is refused on the arm is the dangerous direction."""

    def test_beyond_reach(self):
        with pytest.raises(k.Unreachable, match="beyond its reach"):
            k.arm("fr20").inverse([0, 0, 2100, 0, 0, 0])

    def test_inside_the_base(self):
        with pytest.raises(k.Unreachable, match="too close to its base"):
            k.arm("fr5").inverse([0, 0, 100, 0, 0, 0], None, [0, 0, 50, 0, 0, 0])

    def test_reachable_only_outside_a_joint_range(self):
        """Every branch for this pose has the elbow past 160 degrees."""
        sim = k.arm("fr5")
        pose = sim.forward([0, -30, 165, -40, 60, 0])
        with pytest.raises(k.OutsideJointRanges, match="joint range"):
            sim.inverse(pose)

    def test_outside_a_joint_range_is_error_112_too(self):
        assert issubclass(k.OutsideJointRanges, k.Unreachable)

    def test_every_answer_lands_on_its_target(self):
        """An answer is a joint set that really puts the tool there."""
        sim = k.arm("fr5")
        rng = random.Random(7)
        for _ in range(300):
            pose = [rng.uniform(-1100, 1100), rng.uniform(-1100, 1100),
                    rng.uniform(-700, 1200), rng.uniform(-180, 180),
                    rng.uniform(-90, 90), rng.uniform(-180, 180)]
            try:
                q = sim.inverse(pose)
            except k.Unreachable:
                continue
            assert _apart(sim.forward(q), pose)[0] < 0.01
