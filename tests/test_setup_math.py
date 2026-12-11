"""The arithmetic of tool, frame and payload setup.

These run without a gateway or a robot. Each one builds the situation a
person creates at the cell -- a tool tip held on a fixed pointer from several
directions, three touches on a table -- from a known answer, and checks the
answer comes back. The refusals matter as much as the answers: a tool point
solved from points that cannot determine it is worse than no tool point.
"""
from __future__ import annotations

import math
import random

import pytest

from fws import setup_math as sm

TOOL = [12.5, -30.0, 180.0]
PIN = [400.0, 100.0, 250.0]
SPREAD = ([180, 0, 0], [150, 20, 10], [200, -25, 40], [170, 30, -60])


def touching(angles, tool=TOOL, pin=PIN, noise=0.0, rng=None):
    """The flange pose that puts `tool` on `pin` at this orientation."""
    r = sm.rot_from_euler(*angles)
    p = sm.sub(pin, sm.mat_vec(r, tool))
    if noise:
        p = [v + rng.gauss(0, noise) for v in p]
    return [*p, *angles]


class TestAngles:
    def test_matrix_and_angles_round_trip(self):
        rng = random.Random(7)
        for _ in range(300):
            e = [rng.uniform(-179, 179), rng.uniform(-89, 89),
                 rng.uniform(-179, 179)]
            back = sm.euler_from_rot(sm.rot_from_euler(*e))
            assert back == pytest.approx(e, abs=1e-6)

    def test_straight_up_and_down_still_reproduce_the_rotation(self):
        """At ry = +-90 the angles are not unique; the rotation must be."""
        for e in ([30, 90, 50], [-20, -90, 10]):
            r = sm.rot_from_euler(*e)
            again = sm.rot_from_euler(*sm.euler_from_rot(r))
            assert sm.rotation_angle_deg(
                sm.mat_mul(sm.transpose(r), again)) < 1e-6

    def test_the_convention_is_z_then_y_then_x_about_fixed_axes(self):
        """rz alone turns X towards Y; pinned so nobody 'fixes' the order."""
        r = sm.rot_from_euler(0, 0, 90)
        assert sm.mat_vec(r, [1, 0, 0]) == pytest.approx([0, 1, 0], abs=1e-12)
        r = sm.rot_from_euler(90, 0, 90)          # Rz . Rx
        assert sm.mat_vec(r, [0, 1, 0]) == pytest.approx([0, 0, 1], abs=1e-12)

    def test_compose_and_invert_undo_each_other(self):
        a = [100, -50, 300, 20, -40, 75]
        b = [5, 6, 120, 10, 0, -30]
        assert sm.compose(sm.compose(a, b), sm.invert(b)) == pytest.approx(
            a, abs=1e-6)


class TestToolPoint:
    def test_four_clean_touches_give_the_tool_point(self):
        out = sm.solve_tcp([touching(e) for e in SPREAD])
        assert out["ok"] and out["quality"] == "good"
        assert out["position_mm"] == pytest.approx(TOOL, abs=1e-3)
        assert out["fixed_point_mm"] == pytest.approx(PIN, abs=1e-3)
        assert out["worst_mm"] == pytest.approx(0, abs=1e-3)

    def test_touch_error_shows_up_as_disagreement_not_as_confidence(self):
        rng = random.Random(3)
        out = sm.solve_tcp([touching(e, noise=0.3, rng=rng) for e in SPREAD])
        assert out["ok"]
        assert 0.05 < out["worst_mm"] < 1.5
        assert out["position_mm"] == pytest.approx(TOOL, abs=2.0)

    def test_one_bad_touch_is_refused_and_named(self):
        pts = [touching(e) for e in SPREAD] + [touching([160, -30, 100])]
        pts[2][0] += 15.0                       # point 3 missed by 15 mm
        out = sm.solve_tcp(pts)
        assert not out["ok"] and out["quality"] == "poor"
        assert "point 3" in out["problems"][0]

    def test_turning_only_about_one_axis_cannot_find_the_tool(self):
        """Spinning the wrist about the tool axis looks like four different
        poses and measures nothing along that axis."""
        with pytest.raises(sm.SetupError, match="tilted"):
            sm.solve_tcp([touching([180, 0, a]) for a in (0, 30, 60, 90)])

    def test_too_little_tilt_is_refused(self):
        pts = [touching(e) for e in
               ([180, 0, 0], [183, 2, 0], [178, -3, 4], [181, 3, -5])]
        out = sm.solve_tcp(pts)
        assert not out["ok"]
        assert "tilted too little" in out["problems"][0]

    def test_fewer_than_four_points_is_refused(self):
        with pytest.raises(sm.SetupError, match="at least 4"):
            sm.solve_tcp([touching(e) for e in SPREAD[:3]])

    def test_more_points_are_welcome(self):
        extra = (*SPREAD, [160, -30, 100], [205, 15, -20])
        out = sm.solve_tcp([touching(e) for e in extra])
        assert out["points"] == 6 and out["ok"]


class TestToolDirection:
    """The tool axis is taught by backing straight off the pointer."""

    def _moves(self, tool_rot):
        ref = touching(SPREAD[0])
        r_ref, p_ref = sm.pose_parts(ref)
        rt = sm.rot_from_euler(*tool_rot)
        z = sm.mat_vec(r_ref, [rt[i][2] for i in range(3)])
        x = sm.mat_vec(r_ref, [rt[i][0] for i in range(3)])
        z_point = [*(p_ref[i] - 80 * z[i] for i in range(3)), *ref[3:]]
        x_point = [*(p_ref[i] - 60 * x[i] for i in range(3)), *ref[3:]]
        return ref, z_point, x_point

    @pytest.mark.parametrize("tool_rot", [[0, 0, 0], [0, 30, 0],
                                          [20, -35, 60], [0, 90, 0]])
    def test_two_moves_recover_the_tool_rotation(self, tool_rot):
        ref, z_point, x_point = self._moves(tool_rot)
        out = sm.solve_tool_orientation(ref, z_point, x_point)
        got = sm.rot_from_euler(*out["rotation_deg"])
        want = sm.rot_from_euler(*tool_rot)
        assert sm.rotation_angle_deg(
            sm.mat_mul(sm.transpose(want), got)) < 1e-3

    def test_z_alone_keeps_the_tool_axis_and_picks_a_sensible_x(self):
        ref, z_point, _ = self._moves([0, 30, 0])
        out = sm.solve_tool_orientation(ref, z_point)
        got = sm.rot_from_euler(*out["rotation_deg"])
        want = sm.rot_from_euler(0, 30, 0)
        assert [got[i][2] for i in range(3)] == pytest.approx(
            [want[i][2] for i in range(3)], abs=1e-6)
        assert out["x_axis"] == "nearest to flange X"

    def test_a_move_that_turned_the_tool_is_refused(self):
        ref, z_point, _ = self._moves([0, 0, 0])
        z_point[4] += 5.0
        with pytest.raises(sm.SetupError, match="turned"):
            sm.solve_tool_orientation(ref, z_point)

    def test_a_move_too_short_to_measure_is_refused(self):
        ref = touching(SPREAD[0])
        near = [ref[0], ref[1], ref[2] + 5.0, *ref[3:]]
        with pytest.raises(sm.SetupError, match=r"only 5\.0 mm"):
            sm.solve_tool_orientation(ref, near)

    def test_x_along_z_is_refused(self):
        ref, z_point, _ = self._moves([0, 0, 0])
        with pytest.raises(sm.SetupError, match="almost along"):
            sm.solve_tool_orientation(ref, z_point, z_point)


class TestWorkFrame:
    FRAME = (300.0, -200.0, 50.0, 5.0, -3.0, 40.0)

    def _at(self, local):
        r, p = sm.pose_parts(self.FRAME)
        return sm.add(p, sm.mat_vec(r, local))

    def test_three_touches_give_the_frame(self):
        out = sm.solve_frame(self._at([0, 0, 0]), self._at([250, 0, 0]),
                             self._at([80, 200, 0]))
        assert out["pose"] == pytest.approx(list(self.FRAME), abs=1e-3)

    def test_the_third_point_only_chooses_the_side(self):
        """It need not be on the Y axis, only off the X axis."""
        a = sm.solve_frame(self._at([0, 0, 0]), self._at([250, 0, 0]),
                           self._at([0, 150, 0]))
        b = sm.solve_frame(self._at([0, 0, 0]), self._at([250, 0, 0]),
                           self._at([220, 90, 0]))
        assert a["pose"] == pytest.approx(b["pose"], abs=1e-3)

    def test_a_table_taught_left_to_right_then_away_has_z_up(self):
        out = sm.solve_frame([0, 0, 0], [300, 0, 0], [0, 200, 0])
        assert out["pose"] == pytest.approx([0, 0, 0, 0, 0, 0], abs=1e-9)

    def test_points_in_a_line_are_refused(self):
        with pytest.raises(sm.SetupError, match="in a line"):
            sm.solve_frame([0, 0, 0], [300, 0, 0], [150, 5, 0])

    def test_points_too_close_are_refused(self):
        with pytest.raises(sm.SetupError, match=r"only 10\.0 mm"):
            sm.solve_frame([0, 0, 0], [10, 0, 0], [0, 200, 0])

    def test_the_tool_point_is_what_touches_not_the_flange(self):
        flange = touching([180, 0, 0])
        assert sm.tool_point(flange, [*TOOL, 0, 0, 0]) == pytest.approx(PIN)


class TestPayload:
    def test_parts_add_up_with_a_weighted_centre(self):
        out = sm.combine_payload([
            {"name": "sander", "mass_kg": 2.4, "cog_mm": [0, 0, 90]},
            {"name": "bracket", "mass_kg": 0.6, "cog_mm": [0, 20, 15]},
        ])
        assert out["mass_kg"] == pytest.approx(3.0)
        assert out["cog_mm"] == pytest.approx([0, 4, 75])

    def test_a_weightless_part_is_refused(self):
        with pytest.raises(sm.SetupError, match="above 0"):
            sm.combine_payload([{"name": "hose", "mass_kg": 0}])


class TestAngleConventionCheck:
    """The check must pass on a real six-axis chain and fail when the three
    angles are read in the wrong order."""

    @staticmethod
    def _chain(joints):
        """A generic 6R arm with the FR-style layout: enough to be a real
        rigid chain, with joint 1 about base Z and joint 6 about tool Z."""
        def rz(a):
            return sm.rot_from_euler(0, 0, a)

        def rx(a):
            return sm.rot_from_euler(a, 0, 0)

        r = [[1.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0]]
        p = [0.0, 0.0, 0.0]
        steps = (((0, 0, 152), 90), ((-425, 0, 0), 0), ((-395, 0, 0), 0),
                 ((0, 0, 102), 90), ((0, 0, 102), -90), ((0, 0, 100), 0))
        for q, (xyz, twist) in zip(joints, steps, strict=True):
            r = sm.mat_mul(r, rz(q))
            p = sm.add(p, sm.mat_vec(r, xyz))
            r = sm.mat_mul(r, rx(twist))
        return p, r

    def test_a_real_chain_reported_in_this_convention_verifies(self):
        def fk(joints):
            p, r = self._chain(joints)
            return [*p, *sm.euler_from_rot(r)]
        assert sm.check_euler_convention(fk)["status"] == "verified"

    def test_the_same_chain_read_in_another_order_is_a_mismatch(self):
        def fk(joints):
            p, r = self._chain(joints)
            # Report angles of the TRANSPOSE: what a reader gets when the
            # controller means Rx.Ry.Rz and we assume Rz.Ry.Rx.
            rx, ry, rz = sm.euler_from_rot(sm.transpose(r))
            return [*p, -rx, -ry, -rz]
        out = sm.check_euler_convention(fk)
        assert out["status"] == "mismatch"
        assert out["worst_angle_error_deg"] > 1.0

    def test_degrees_not_radians(self):
        assert sm.rotation_angle_deg(sm.rot_from_euler(0, 0, 25)) == \
            pytest.approx(25.0)
        assert math.isclose(sm.norm([3, 4, 0]), 5.0)


def test_a_rounded_zero_has_no_sign():
    out = sm.solve_frame([0, 0, 0], [300, 0, 0], [0, 200, 0])
    assert "-0.0" not in str(out["pose"])
