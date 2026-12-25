"""A joint move is checked on the joints it gives (fws/pathcheck.py).

A MoveJ line names one place twice: six joints, then the pose of the tool
there. The joints are what a joint move goes to. FAIRINO's Python SDK
(v2.3.2, Robot.py, MoveJ) calls `joint_pos` the target and fills `desc_pos`
from it by forward kinematics when it is left at zeros.

The path check used to read the pose only and solve it backwards. The joints
that came out could be another configuration of the arm than the one in the
line: the base turned half round, the elbow the other way. The joint limits
and the zones were then checked on a configuration the program never asks
for, and that is wrong both ways:

    a line whose own joints are clear was failed for a zone that only the
    solved configuration crosses;
    a line whose own joints cross a zone, or pass a limit, passed whenever
    the solved configuration was clear.

So a MoveJ written in numbers is checked on its own joints: the joint
limits, the zones along the joint path from the target before it, and that
forward kinematics of those joints is the pose in the same line.

WHAT IS NOT ESTABLISHED. What a controller does with a MoveJ whose joints
and pose are two different places. Such a line is therefore not passed. It
is listed as unchecked with how far apart the two are, and both places are
checked: a problem at either fails it.

The arm in these tests is the simulator's FR20 with a tool 128 mm long
(fws/testing/kinematics.py), so the numbers are those of a real chain. The
joint sets are from a program of slow joint moves written for such an arm:
every one of its 29 MoveJ lines has its pose within 0.001 mm of its joints.
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import pathcheck
from fws.testing import kinematics

ARM = kinematics.arm("fr20")
TOOL = (0.0, 0.0, 128.0, 0.0, 0.0, 0.0)
LIMITS = [(-175.0, 175.0), (-265.0, 85.0), (-160.0, 160.0),
          (-265.0, 85.0), (-175.0, 175.0), (-175.0, 175.0)]

#: Two joint sets of that program, as it writes them.
LIFTED = [-160.0, -105.0, -90.0, -75.0, 90.0, 46.4]
LOWER = [-160.0, -120.0, -90.0, -60.0, 90.0, 46.4]

#: After the pose: tool, work frame, speed, acceleration, override, four
#: external axes, blend time, offset flag, six offsets. 29 in all.
TAIL = "1, 0, 3, 100, 100, 0, 0, 0, 0, -1, 0, 0, 0, 0, 0, 0, 0"


def forward(joints) -> list[float]:
    return ARM.forward(list(joints), tool=TOOL)


def movej(joints, pose=None, tail: str = TAIL) -> str:
    """A MoveJ line. With no pose given, the pose is where the joints are."""
    pose = forward(joints) if pose is None else pose
    numbers = ", ".join(f"{v:.3f}" for v in [*joints, *pose])
    return f"MoveJ({numbers}, {tail})\n"


def the_other_way_round(pose) -> list[float]:
    """Inverse kinematics that answers in another configuration than the
    program's: the base turned half round, as a solver seeded from another
    arm pose answers. For LOWER's pose it gives joint 1 at 5 degrees."""
    return ARM.inverse(list(pose), reference=[5.0, 5.0, -60.0, -214.0,
                                              90.0, -148.0], tool=TOOL)


def the_program_s_way(pose) -> list[float]:
    """Inverse kinematics that answers in the program's configuration."""
    return ARM.inverse(list(pose), reference=LIFTED, tool=TOOL)


def never(pose):
    raise AssertionError("a joint move was solved backwards from its pose")


def something_ahead(previous, joints, call) -> str | None:
    """A stand-in for a zone: something stands where joint 1 points between
    -30 and 40 degrees, and a path that sweeps joint 1 through there meets
    it."""
    start = joints[0] if previous is None else previous[0]
    low, high = sorted((start, joints[0]))
    if low <= 40.0 and high >= -30.0:
        return "would enter zone 'column'"
    return None


def check(source: str, **more) -> dict:
    told = {"inverse_kin": never, "forward_kin": forward,
            "joint_limits": lambda: LIMITS}
    told.update(more)
    return pathcheck.validate(source, **told)


def whys(report: dict) -> list[str]:
    return [entry["why"] for entry in report["unchecked_detail"]]


class TestTheJointsInTheLineAreTheOnesChecked:
    def test_a_line_whose_halves_are_one_place_passes(self):
        report = check(movej(LIFTED) + movej(LOWER))
        assert (report["checked"], report["passed"], report["failed"],
                report["unchecked"]) == (2, 2, 0, 0)
        assert report["safe_to_run"] is True

    def test_its_pose_is_not_solved_backwards(self):
        """`never` raises when it is asked. A check that solved the pose
        would report the line as unreachable."""
        report = check(movej(LOWER), inverse_kin=never)
        assert report["failed"] == 0, report["failures"]

    def test_the_zones_are_asked_about_the_joints_in_the_line(self):
        seen = []

        def zones(previous, joints, call):
            seen.append((previous, list(joints), call))

        check(movej(LIFTED) + movej(LOWER), zone_check=zones,
              inverse_kin=the_other_way_round)
        assert seen == [(None, LIFTED, "MoveJ"), (LIFTED, LOWER, "MoveJ")]

    def test_a_line_is_not_failed_for_a_zone_only_the_solved_joints_cross(
            self):
        """The false alarm as it was met: a solver seeded elsewhere answers
        joint 1 at 5 degrees for a line that says -160, and the zone is
        ahead of the arm, not behind it."""
        assert the_other_way_round(forward(LOWER))[0] == pytest.approx(
            5.0, abs=0.1)
        report = check(movej(LIFTED) + movej(LOWER),
                       zone_check=something_ahead,
                       inverse_kin=the_other_way_round)
        assert report["failed"] == 0, report["failures"]
        assert report["zones"]["paths_checked"] == 1

    def test_a_line_whose_own_joints_cross_a_zone_fails(self):
        """The dangerous direction: the line says joint 1 at 5 degrees, into
        the zone, and a solver seeded behind the arm answers -160."""
        ahead = the_other_way_round(forward(LOWER))
        assert the_program_s_way(forward(ahead))[0] == pytest.approx(
            -160.0, abs=0.1)
        report = check(movej(ahead), zone_check=something_ahead,
                       inverse_kin=the_program_s_way)
        assert report["failed"] == 1 and report["safe_to_run"] is False
        assert report["failures"][0]["problems"] == [
            "would enter zone 'column'"]

    def test_a_joint_past_its_limit_fails(self):
        """Joint 3 at -159 is inside the arm's range and inside the band
        the check keeps free at each end of it (2 degrees, when the caller
        names no other)."""
        folded = [-160.0, -105.0, -159.0, -6.0, 90.0, 46.4]
        report = check(movej(folded),
                       inverse_kin=lambda pose: [0.0, -90.0, 90.0, -90.0,
                                                 -90.0, 0.0])
        assert report["failed"] == 1
        assert report["failures"][0]["problems"] == [
            "J3 would be -159.00deg, outside its safe band [-158.0, 158.0]"]

    def test_the_way_to_a_linear_move_starts_at_the_joint_move_s_joints(self):
        seen = []

        def zones(previous, joints, call):
            seen.append((previous, call))

        linear = ("MoveL(j1, j2, j3, j4, j5, j6, "
                  + ", ".join(f"{v:.3f}" for v in forward(LOWER))
                  + ", 1, 0, 3, 100, 100, 0, 0, 0, 0, 0, 0, 0)\n")
        check(movej(LIFTED) + linear, zone_check=zones,
              inverse_kin=the_program_s_way)
        assert seen == [(None, "MoveJ"), (LIFTED, "MoveL")]

    def test_a_failure_names_the_joints_the_line_gives(self):
        folded = [-160.0, -105.0, -159.0, -6.0, 90.0, 46.4]
        failure = check(movej(folded))["failures"][0]
        assert failure["joints"] == folded
        assert failure["pose"] == [round(v, 3) for v in forward(folded)]

    def test_names_for_the_tool_and_the_work_frame_change_nothing(self):
        """The program these joint sets are from writes `TOOL, USER` there,
        two local names. They are not part of where the arm goes."""
        named = TAIL.replace("1, 0,", "TOOL, USER,", 1)
        report = check("local TOOL, USER = 1, 0\n"
                       + movej(LIFTED, tail=named) + movej(LOWER, tail=named))
        assert (report["checked"], report["passed"]) == (2, 2)


class TestTheTwoHalvesMustBeOnePlace:
    def _off(self, **change) -> list[float]:
        pose = forward(LIFTED)
        for index, by in change.items():
            pose[int(index[1:])] += by
        return pose

    def _unchecked(self, pose, **more) -> str:
        report = check(movej(LIFTED, pose), inverse_kin=the_program_s_way,
                       **more)
        assert (report["checked"], report["failed"],
                report["unchecked"]) == (0, 0, 1), report
        assert report["motion_calls_found"] == 1
        assert report["safe_to_run"] is False
        assert report["complete"] is False
        (entry,) = report["unchecked_detail"]
        assert (entry["line"], entry["call"]) == (1, "MoveJ")
        return entry["why"]

    def test_a_pose_turned_five_degrees_from_the_joints_is_not_passed(self):
        why = self._unchecked(self._off(p5=5.0))
        assert "not the same place" in why
        assert "0.0 mm and 5.0 deg" in why
        assert "not established" in why

    def test_a_pose_two_millimetres_from_the_joints_is_not_passed(self):
        why = self._unchecked(self._off(p0=2.0))
        assert "2.0 mm and 0.0 deg" in why

    def test_how_far_apart_is_in_the_report_as_numbers(self):
        """Whoever reads the report with a program has the distance without
        reading it out of a sentence."""
        report = check(movej(LIFTED, self._off(p0=2.0, p5=5.0)),
                       inverse_kin=the_program_s_way)
        (entry,) = report["unchecked_detail"]
        assert entry["joints_from_pose"] == {
            "mm": pytest.approx(2.0, abs=0.001),
            "deg": pytest.approx(5.0, abs=0.001)}

    def test_a_line_that_fails_in_doubt_carries_the_distance_too(self):
        pose = forward(LOWER)
        pose[5] += 5.0
        report = check(movej(LOWER, pose), zone_check=something_ahead,
                       inverse_kin=the_other_way_round)
        (failure,) = report["failures"]
        assert failure["joints_from_pose"] == {
            "mm": pytest.approx(0.0, abs=0.001),
            "deg": pytest.approx(5.0, abs=0.001)}

    def test_no_distance_is_given_where_none_was_measured(self):
        def no_answer(joints):
            raise ValueError("no answer")

        report = check(movej(LIFTED), forward_kin=no_answer,
                       inverse_kin=the_program_s_way)
        (entry,) = report["unchecked_detail"]
        assert "could not be compared" in entry["why"]
        assert "joints_from_pose" not in entry

        report = check("PTP(p1, 30, -1, 0)\n")
        (entry,) = report["unchecked_detail"]
        assert "joints_from_pose" not in entry

        # Failed on a limit alone: nothing was asked, so nothing was measured.
        report = check(movej([-160.0, -105.0, -170.0, -75.0, 90.0, 46.4]))
        (failure,) = report["failures"]
        assert "joints_from_pose" not in failure

    def test_the_report_says_what_the_joints_were_compared_for(self):
        """Forward kinematics answers for the tool and the work frame that
        are active. A line written for another tool reads as two places,
        and the report has to say what it compared."""
        why = self._unchecked(self._off(p2=128.0))
        assert "the tool and the work frame that are active now" in why

    def test_a_pose_left_at_zeros_is_not_passed(self):
        """The SDK fills a pose of zeros in before it sends the move. A Lua
        program has no such help, and what a controller does with the zeros
        is not established."""
        report = check(movej(LIFTED, [0.0] * 6),
                       inverse_kin=the_program_s_way)
        assert report["passed"] == 0 and report["safe_to_run"] is False

    def test_what_rounding_leaves_is_one_place(self):
        report = check(movej(LIFTED, self._off(p0=0.4, p3=0.2)))
        assert (report["passed"], report["unchecked"]) == (1, 0)

    def test_the_limits_of_one_place_are_in_the_report(self):
        told = check(movej(LIFTED))["joint_moves"]
        assert told["count"] == 1
        assert told["same_place_within"] == {"mm": 1.0, "deg": 0.5}

    def test_angles_are_compared_as_a_turn(self):
        """-180 and 180 are one direction, and so are two sets of three
        angles that name one orientation."""
        pose = forward(LIFTED)
        assert abs(pose[3]) == pytest.approx(180.0, abs=1e-6)
        pose[3] = -pose[3]
        report = check(movej(LIFTED, pose))
        assert (report["passed"], report["unchecked"]) == (1, 0)

    def test_a_tilted_tool_is_compared_as_well(self):
        """A joint set of the same program with the tool 16 degrees off
        the vertical, where no angle of the pose is a round number."""
        tilted = [-160.0, -135.0, -90.0, -67.5, 90.0, 46.4]
        assert forward(tilted)[4] == pytest.approx(-16.089, abs=0.001)
        report = check(movej(tilted))
        assert (report["passed"], report["unchecked"]) == (1, 0)

    def test_both_places_are_checked_when_they_differ(self):
        """The pose half is solved backwards, as every other move is. Here
        it solves to a configuration that crosses the zone, and that fails
        the line: the arm may go there."""
        pose = forward(LOWER)
        pose[5] += 5.0
        report = check(movej(LOWER, pose), zone_check=something_ahead,
                       inverse_kin=the_other_way_round)
        assert report["failed"] == 1
        problems = report["failures"][0]["problems"]
        assert problems[0] == ("at the pose in the line, solved backwards: "
                               "would enter zone 'column'")
        assert "not the same place" in problems[1]

    def test_a_pose_that_cannot_be_reached_fails_the_line(self):
        def no_solution(pose):
            raise ValueError("error 112")

        report = check(movej(LIFTED, [0.0] * 6), inverse_kin=no_solution)
        assert report["failed"] == 1
        problems = report["failures"][0]["problems"]
        assert problems[0] == ("at the pose in the line, solved backwards: "
                               "unreachable: no inverse-kinematics solution "
                               "(error 112)")

    def test_the_joints_are_checked_when_the_halves_differ(self):
        folded = [-160.0, -105.0, -159.0, -6.0, 90.0, 46.4]
        pose = forward(folded)
        pose[5] += 5.0
        report = check(movej(folded, pose),
                       inverse_kin=lambda pose: [0.0, -90.0, 90.0, -90.0,
                                                 -90.0, 0.0])
        assert report["failed"] == 1
        problems = report["failures"][0]["problems"]
        assert problems[0].startswith("J3 would be -159.00deg")
        assert "not the same place" in problems[-1]

    def test_the_next_path_starts_at_the_joints_of_the_line(self):
        seen = []

        def zones(previous, joints, call):
            seen.append(previous)

        pose = forward(LIFTED)
        pose[5] += 5.0
        check(movej(LIFTED, pose) + movej(LOWER), zone_check=zones,
              inverse_kin=the_other_way_round)
        assert seen[-1] == LIFTED

    def test_a_path_is_counted_once_for_a_line_checked_at_both_places(self):
        pose = forward(LOWER)
        pose[5] += 5.0
        report = check(movej(LIFTED) + movej(LOWER, pose),
                       zone_check=lambda previous, joints, call: None,
                       inverse_kin=the_program_s_way)
        assert report["zones"]["paths_checked"] == 1


class TestHowCloseTheLinesThatPassAre:
    """A joint move passes when its joints are within a millimetre and half
    a degree of its pose. How close they are is worth having as a number: a
    line written for the active tool is a few hundredths of a millimetre
    away, and one that passes at 0.9 mm is a reason to look again. Whoever
    reads the report with a program gets it without a second question to
    the controller."""

    @staticmethod
    def _beside(*, mm: float = 0.0, deg: float = 0.0):
        """Forward kinematics that answers `mm` along x and `deg` about the
        tool's own axis away from where the joints are."""
        def forward_kin(joints):
            pose = forward(joints)
            pose[0] += mm
            pose[5] += deg
            return pose
        return forward_kin

    @staticmethod
    def _by_line(*answers):
        """Forward kinematics that answers with each of `answers` in turn."""
        left = list(answers)

        def forward_kin(joints):
            return left.pop(0)(joints)
        return forward_kin

    def test_the_largest_distance_among_them_is_in_the_report(self):
        told = check(
            movej(LIFTED) + movej(LOWER),
            forward_kin=self._by_line(self._beside(mm=0.3),
                                      self._beside(mm=0.6)))["joint_moves"]
        assert told["same_place"] == {
            "count": 2,
            "largest": {"mm": pytest.approx(0.6, abs=0.01),
                        "deg": pytest.approx(0.0, abs=0.01)}}

    def test_millimetres_and_degrees_are_each_the_largest_of_their_own(self):
        """The two numbers may come from two lines: each is a bound for
        every line that passed."""
        told = check(
            movej(LIFTED) + movej(LOWER),
            forward_kin=self._by_line(self._beside(mm=0.6),
                                      self._beside(mm=0.1, deg=0.3))
        )["joint_moves"]
        assert told["same_place"]["largest"] == {
            "mm": pytest.approx(0.6, abs=0.01),
            "deg": pytest.approx(0.3, abs=0.01)}

    def test_a_line_written_to_three_decimals_is_hundredths_away(self):
        """What the limit of one place was chosen against: the rounding of
        a program's own numbers."""
        largest = check(movej(LIFTED))["joint_moves"]["same_place"]["largest"]
        assert 0.0 <= largest["mm"] < 0.05
        assert 0.0 <= largest["deg"] < 0.005

    def test_a_line_whose_halves_are_two_places_is_not_among_them(self):
        report = check(
            movej(LIFTED) + movej(LOWER), inverse_kin=the_program_s_way,
            forward_kin=self._by_line(self._beside(mm=0.3),
                                      self._beside(mm=2.0)))
        assert report["joint_moves"]["count"] == 2
        assert report["joint_moves"]["same_place"] == {
            "count": 1,
            "largest": {"mm": pytest.approx(0.3, abs=0.01),
                        "deg": pytest.approx(0.0, abs=0.01)}}
        (entry,) = report["unchecked_detail"]
        assert entry["joints_from_pose"]["mm"] == pytest.approx(2.0, abs=0.01)

    def test_a_line_that_fails_on_a_zone_was_compared_all_the_same(self):
        """The count is of the lines whose two halves are one place, which
        is a statement about the program's text. Whether the place is
        allowed is said elsewhere in the report."""
        report = check(movej([5.0, *LIFTED[1:]]), zone_check=something_ahead)
        assert report["failed"] == 1
        assert report["joint_moves"]["same_place"]["count"] == 1

    def test_a_line_that_could_not_be_compared_is_not_among_them(self):
        def no_answer(joints):
            raise ValueError("no answer")

        told = check(movej(LIFTED), forward_kin=no_answer,
                     inverse_kin=the_program_s_way)["joint_moves"]
        assert told["count"] == 1
        assert told["same_place"] == {"count": 0, "largest": None}

    def test_a_program_without_a_joint_move_has_none(self):
        pose = ", ".join(f"{v:.3f}" for v in forward(LOWER))
        report = check(f"MoveCart({pose}, 1, 0, 3, 100, 100, -1, -1)\n",
                       inverse_kin=the_program_s_way)
        assert report["passed"] == 1, report
        assert report["joint_moves"]["same_place"] == {
            "count": 0, "largest": None}

    def test_the_numbers_are_rounded_to_a_thousandth(self):
        largest = check(
            movej(LIFTED),
            forward_kin=self._beside(mm=0.123456))["joint_moves"][
                "same_place"]["largest"]
        assert largest["mm"] == round(largest["mm"], 3)
        assert largest["deg"] == round(largest["deg"], 3)


class TestTheFloorAndTheStart:
    FLOOR = 800.0          # LIFTED has the tool at 747.6 mm, LOWER at 475.0

    def test_a_joint_move_below_the_floor_fails_in_the_same_words(self):
        report = check(movej(LIFTED), z_floor=self.FLOOR)
        assert report["failures"][0]["problems"] == [
            "Z 747.6 is below the configured floor 800.0"]

    def test_both_heights_are_held_to_the_floor_when_the_halves_differ(self):
        """The line's pose is LOWER's and its joints are LIFTED's. Both are
        under the floor, and the report says which height is whose."""
        report = check(movej(LIFTED, forward(LOWER)), z_floor=self.FLOOR,
                       inverse_kin=the_program_s_way)
        problems = report["failures"][0]["problems"]
        assert problems[0] == ("at the pose in the line: Z 475.0 is below "
                               "the configured floor 800.0")
        assert problems[1] == ("at the joints in the line: Z 747.6 is below "
                               "the configured floor 800.0")
        assert "not the same place" in problems[-1]

    def test_the_first_joint_move_starts_from_where_the_arm_is(self):
        def zones(previous, joints, call):
            return something_ahead(previous, joints, call)

        zones.start = [20.0, -105.0, -90.0, -75.0, 90.0, 46.4]
        report = check(movej(LIFTED), zone_check=zones)
        assert report["failures"][0]["problems"] == [
            "would enter zone 'column' (the first move starts from where "
            "the arm is now)"]

    def test_what_is_unchecked_is_listed_in_the_order_of_the_lines(self):
        pose = forward(LIFTED)
        pose[5] += 5.0
        report = check("Lin(first, 100, -1, 0, 0)\n" + movej(LIFTED, pose)
                       + "Lin(last, 100, -1, 0, 0)\n",
                       inverse_kin=the_program_s_way)
        assert [(e["line"], e["call"]) for e in report["unchecked_detail"]] \
            == [(1, "Lin"), (2, "MoveJ"), (3, "Lin")]
        assert (report["motion_calls_found"], report["unchecked"]) == (3, 3)


class TestAJointThatIsNoFiniteNumber:
    """A run of 400 nines is a number to the reader of the text and
    infinity to float(). There is no such place: nothing is asked about it,
    and the line fails."""

    def _line(self) -> str:
        pose = ", ".join(f"{v:.3f}" for v in forward(LIFTED))
        return (f"MoveJ({'9' * 400}, -105.000, -90.000, -75.000, 90.000, "
                f"46.400, {pose}, {TAIL})\n")

    def test_the_line_fails_and_says_why(self):
        report = check(self._line(), inverse_kin=the_program_s_way)
        assert report["failed"] == 1
        assert report["failures"][0]["problems"] == [
            "a joint in the line is not a finite number"]

    def test_nothing_is_asked_about_it(self):
        asked = []

        def forward_kin(joints):
            asked.append(("forward", joints))
            return forward(LIFTED)

        def zones(previous, joints, call):
            asked.append(("zones", joints))

        def inverse(pose):
            asked.append(("inverse", pose))
            return LIFTED

        check(self._line(), forward_kin=forward_kin, zone_check=zones,
              inverse_kin=inverse)
        assert asked == []

    def test_the_next_path_does_not_start_there(self):
        seen = []

        def zones(previous, joints, call):
            seen.append(previous)

        check(movej(LIFTED) + self._line() + movej(LOWER), zone_check=zones)
        assert seen == [None, LIFTED]

    def test_a_pose_that_is_no_finite_number_fails_the_line_too(self):
        """Its joints are a place and its pose is none. Forward kinematics
        is not asked to compare with a number that is not one, and the pose
        cannot be solved backwards."""
        asked = []

        def forward_kin(joints):
            asked.append(joints)
            return forward(joints)

        def no_answer(pose):
            raise ValueError("inf is not a finite number")

        joints = ", ".join(f"{v:.3f}" for v in LIFTED)
        pose = forward(LIFTED)
        rest = ", ".join(f"{v:.3f}" for v in pose[1:])
        report = check(f"MoveJ({joints}, {'9' * 400}, {rest}, {TAIL})\n",
                       forward_kin=forward_kin, inverse_kin=no_answer)
        assert asked == []
        assert report["failed"] == 1
        assert report["failures"][0]["problems"] == [
            "at the pose in the line, solved backwards: unreachable: no "
            "inverse-kinematics solution (inf is not a finite number)",
            "its joints could not be compared with its pose: a number of "
            "its pose is not finite"]


class TestJointsPastASoftLimit:
    """The arm cannot be there, and the limit says so. Nothing else is
    asked about such joints: not the controller's forward kinematics, and
    not the zones, whose check of a joint path grows with its length."""

    BEYOND = (-400.0, *LIFTED[1:])
    WHY = "J1 would be -400.00deg, outside its safe band [-173.0, 173.0]"

    def test_the_line_fails_on_the_limit_and_nothing_is_asked(self):
        asked = []

        def forward_kin(joints):
            asked.append(("forward", joints))
            return forward(LIFTED)

        def zones(previous, joints, call):
            asked.append(("zones", joints))

        def inverse(pose):
            asked.append(("inverse", pose))
            return LIFTED

        report = check(movej(self.BEYOND, forward(LIFTED)),
                       forward_kin=forward_kin, zone_check=zones,
                       inverse_kin=inverse)
        assert asked == []
        assert report["failed"] == 1
        assert report["failures"][0]["problems"] == [self.WHY]
        assert report["failures"][0]["joints"] == list(self.BEYOND)

    def test_the_next_path_does_not_start_there(self):
        seen = []

        def zones(previous, joints, call):
            seen.append(previous)

        check(movej(LIFTED) + movej(self.BEYOND, forward(LIFTED))
              + movej(LOWER), zone_check=zones)
        assert seen == [None, LIFTED]

    def test_a_joint_in_the_band_kept_free_at_a_limit_is_still_compared(self):
        """Inside the soft limit the arm can be there, so the two halves
        of the line are compared as for any other."""
        asked = []

        def forward_kin(joints):
            asked.append(joints)
            return forward(joints)

        at_the_edge = [-174.0, *LIFTED[1:]]
        report = check(movej(at_the_edge), forward_kin=forward_kin)
        assert asked == [at_the_edge]
        assert report["failures"][0]["problems"] == [
            "J1 would be -174.00deg, outside its safe band [-173.0, 173.0]"]

    def test_a_joint_far_too_large_is_said_in_few_words(self):
        report = check(movej([1e300, *LIFTED[1:]], forward(LIFTED)))
        (why,) = report["failures"][0]["problems"]
        assert why == ("J1 would be 1e+300deg, outside its safe band "
                       "[-173.0, 173.0]")


class TestWhenTheJointsCannotBeCompared:
    def _why(self, **more) -> str:
        report = check(movej(LIFTED), inverse_kin=the_program_s_way, **more)
        assert (report["passed"], report["failed"],
                report["unchecked"]) == (0, 0, 1), report
        return whys(report)[0]

    def test_forward_kinematics_that_fails_does_not_pass_the_line(self):
        def fails(joints):
            raise RuntimeError("the controller did not answer")

        why = self._why(forward_kin=fails)
        assert "could not be compared" in why
        assert "the controller did not answer" in why

    @pytest.mark.parametrize("answer", [
        [1.0, 2.0, 3.0], None, "nothing", [1.0, 2.0, 3.0, 4.0, 5.0, "six"],
        [float("nan")] * 6, [float("inf"), 0.0, 0.0, 0.0, 0.0, 0.0]])
    def test_an_answer_that_is_not_six_numbers_does_not_pass_the_line(
            self, answer):
        why = self._why(forward_kin=lambda joints: answer)
        assert "could not be compared" in why

    def test_with_no_forward_kinematics_the_line_is_not_passed(self):
        why = self._why(forward_kin=None)
        assert "could not be compared" in why
        assert "no forward kinematics" in why

    def test_forward_kinematics_is_optional_for_a_caller(self):
        """A caller that gives none is told so for each joint move. The
        check is not refused."""
        report = pathcheck.validate(
            movej(LIFTED), inverse_kin=the_program_s_way,
            joint_limits=lambda: LIMITS)
        assert report["unchecked"] == 1

    def test_its_joints_are_checked_all_the_same(self):
        folded = [-160.0, -105.0, -159.0, -6.0, 90.0, 46.4]
        report = check(movej(folded), forward_kin=None,
                       inverse_kin=the_program_s_way)
        assert report["failed"] == 1
        assert report["failures"][0]["problems"][0].startswith(
            "J3 would be -159.00deg")


class TestAJointMoveWhoseNumbersAreNotInTheText:
    POSE = ", ".join(f"{v:.3f}" for v in forward(LOWER))

    def test_joints_worked_out_at_run_time_are_not_passed(self):
        """The pose is in the text and the joints are not. A joint move
        goes to its joints, so where this one goes is not in the text."""
        report = check(f"MoveJ(j1, j2, j3, j4, j5, j6, {self.POSE}, {TAIL})\n",
                       inverse_kin=the_program_s_way)
        assert (report["passed"], report["failed"],
                report["unchecked"]) == (0, 0, 1)
        (why,) = whys(report)
        assert "its joints are not literal numbers" in why
        assert "a joint move goes to its joints" in why

    def test_their_pose_is_solved_backwards_and_checked_as_before(self):
        report = check(f"MoveJ(j1, j2, j3, j4, j5, j6, {self.POSE}, {TAIL})\n",
                       zone_check=something_ahead,
                       inverse_kin=the_other_way_round)
        assert report["failed"] == 1
        assert report["failures"][0]["problems"] == [
            "would enter zone 'column'"]
        assert "joints" not in report["failures"][0]

    def test_one_joint_that_is_a_name_is_enough(self):
        joints = "-160.000, -120.000, elbow, -60.000, 90.000, 46.400"
        report = check(f"MoveJ({joints}, {self.POSE}, {TAIL})\n",
                       inverse_kin=the_program_s_way)
        assert (report["passed"], report["unchecked"]) == (0, 1)

    def test_a_pose_worked_out_at_run_time_is_unchecked_as_before(self):
        joints = ", ".join(f"{v:.3f}" for v in LOWER)
        report = check(f"MoveJ({joints}, x, y, z, rx, ry, rz, {TAIL})\n")
        assert (report["checked"], report["unchecked"]) == (0, 1)
        assert "not literal numbers" in whys(report)[0]


class TestOtherMovesAreSolvedFromTheirPoseAsBefore:
    """A linear move goes to its pose, and MoveCart is given nothing else.
    Their answers are what they were."""

    POSE = tuple(round(v, 3) for v in forward(LOWER))

    def _line(self, call: str) -> str:
        pose = ", ".join(f"{v:.3f}" for v in self.POSE)
        if call == "MoveCart":
            return f"MoveCart({pose}, 1, 0, 3, 100, 100, -1, -1)\n"
        return (f"MoveL(-160.000, -120.000, -90.000, -60.000, 90.000, "
                f"46.400, {pose}, 1, 0, 3, 100, 100, 0, 0, 0, 0, 0, 0, 0)\n")

    @pytest.mark.parametrize("call", ["MoveL", "MoveCart"])
    def test_the_pose_is_solved_and_the_solved_joints_are_checked(
            self, call):
        solved, zoned = [], []

        def inverse(pose):
            solved.append(list(pose))
            return the_other_way_round(pose)

        def forward_kin(joints):
            raise AssertionError("forward kinematics was asked")

        def zones(previous, joints, name):
            zoned.append(list(joints))

        report = check(self._line(call), inverse_kin=inverse,
                       forward_kin=forward_kin, zone_check=zones)
        assert solved == [list(self.POSE)]
        assert zoned == [[round(v, 4)
                          for v in the_other_way_round(self.POSE)]]
        assert (report["checked"], report["passed"]) == (1, 1)

    @pytest.mark.parametrize("call", ["MoveL", "MoveCart"])
    def test_a_failure_is_worded_as_before(self, call):
        report = check(self._line(call), inverse_kin=the_other_way_round,
                       zone_check=something_ahead)
        assert report["failures"] == [{
            "line": 1, "call": call, "pose": list(self.POSE),
            "problems": ["would enter zone 'column'"]}]

    def test_a_program_without_a_joint_move_counts_none(self):
        told = check(self._line("MoveL"),
                     inverse_kin=the_program_s_way)["joint_moves"]
        assert told["count"] == 0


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
        app_mod.capabilities.probe()
        app_mod.control._leases.clear()
        yield c
        app_mod.control._leases.clear()


class TestThroughTheGateway:
    """The route gives the check the controller's own forward kinematics,
    as it gives it the controller's inverse kinematics."""

    API = "/api/v1"

    def _arm(self, client) -> dict:
        """Where the simulated arm stands, its soft limits, and the band
        the gateway keeps free at each end of them."""
        deadline = time.time() + 3
        while True:
            told = client.get(f"{self.API}/robot/limits").json()
            if all(row["current"] is not None for row in told["limits"]) \
                    or time.time() > deadline:
                return told
            time.sleep(0.05)

    def _joints(self, client, **turned) -> list[float]:
        joints = [row["current"] for row in self._arm(client)["limits"]]
        for name, by in turned.items():
            joints[int(name[1:]) - 1] += by
        return joints

    def _in_the_band_of_joint_1(self, client) -> list[float]:
        """Joint 1 inside its soft limit and inside the band the gateway
        keeps free there: half the band from the limit."""
        told = self._arm(client)
        joints = [row["current"] for row in told["limits"]]
        joints[0] = told["limits"][0]["min"] + told["margin"] / 2
        return joints

    def _pose(self, client, joints) -> list[float]:
        r = client.post(f"{self.API}/motion/preview", json=joints)
        assert r.status_code == 200, r.text
        return r.json()["tcp"]

    def _validate(self, client, source: str) -> dict:
        r = client.put(f"{self.API}/programs/joints.lua",
                       json={"content": source, "overwrite": True})
        assert r.status_code == 200, r.text
        r = client.post(f"{self.API}/programs/joints.lua/validate")
        assert r.status_code == 200, r.text
        return r.json()

    def test_a_joint_move_is_compared_and_not_solved(self, client, asked):
        joints = self._joints(client, j1=10.0)
        source = movej(joints, self._pose(client, joints))
        del asked[:]
        report = self._validate(client, source)
        assert (report["checked"], report["passed"]) == (1, 1), report
        assert report["safe_to_run"] is True
        assert "GetForwardKin" in asked
        assert "GetInverseKin" not in asked

    def test_how_close_a_passed_line_is_comes_from_the_controller(
            self, client):
        """The distance is between the line's pose and the controller's own
        forward kinematics of the line's joints."""
        joints = self._joints(client, j1=10.0)
        report = self._validate(
            client, movej(joints, self._pose(client, joints)))
        assert report["passed"] == 1, report
        same = report["joint_moves"]["same_place"]
        assert same["count"] == 1
        assert 0.0 <= same["largest"]["mm"] < 0.05
        assert 0.0 <= same["largest"]["deg"] < 0.005

    def test_a_joint_that_is_no_finite_number_is_answered_in_json(
            self, client, asked):
        """Nothing is asked of the controller about it, and the answer is
        JSON a strict reader takes: the joint is null there."""
        joints = self._joints(client, j1=10.0)
        pose = ", ".join(f"{v:.3f}" for v in self._pose(client, joints))
        rest = ", ".join(f"{v:.3f}" for v in joints[1:])
        source = f"MoveJ({'9' * 400}, {rest}, {pose}, {TAIL})\n"
        r = client.put(f"{self.API}/programs/joints.lua",
                       json={"content": source, "overwrite": True})
        assert r.status_code == 200, r.text
        del asked[:]
        r = client.post(f"{self.API}/programs/joints.lua/validate")
        assert r.status_code == 200, r.text
        assert "Infinity" not in r.text and "NaN" not in r.text
        report = r.json()
        assert report["failed"] == 1
        assert report["failures"][0]["joints"][0] is None
        assert report["failures"][0]["problems"] == [
            "a joint in the line is not a finite number"]
        assert "GetForwardKin" not in asked and "GetInverseKin" not in asked

    def test_a_pose_that_is_elsewhere_is_reported(self, client):
        joints = self._joints(client, j1=10.0)
        elsewhere = self._pose(client, self._joints(client, j1=20.0))
        report = self._validate(client, movej(joints, elsewhere))
        assert (report["passed"], report["unchecked"]) == (0, 1), report
        assert "not the same place" in whys(report)[0]
        assert report["safe_to_run"] is False

    def test_a_joint_past_its_soft_limit_fails(self, client):
        joints = self._in_the_band_of_joint_1(client)
        report = self._validate(client,
                                movej(joints, self._pose(client, joints)))
        assert report["failed"] == 1, report
        assert report["failures"][0]["problems"][0].startswith("J1 would be")
        assert report["failures"][0]["joints"] == [
            round(v, 3) for v in joints]

    def test_such_a_program_is_not_started(self, client, fake):
        joints = self._in_the_band_of_joint_1(client)
        client.put(f"{self.API}/programs/joints.lua", json={
            "content": movej(joints, self._pose(client, joints)),
            "overwrite": True})
        assert client.post(
            f"{self.API}/programs/joints.lua/load").status_code == 200
        r = client.post(f"{self.API}/execution/run", json={"confirm": True})
        assert r.status_code == 409, r.text
        assert "was NOT started" in r.json()["detail"]["message"]
        assert "ProgramRun" not in [c[0] for c in fake.calls]

    def test_a_program_with_two_places_in_a_line_is_not_refused_a_start(
            self, client):
        """Only a failure refuses a start, as before. A line that is not
        passed is in the report the start answers with."""
        joints = self._joints(client, j1=10.0)
        elsewhere = self._pose(client, self._joints(client, j1=20.0))
        client.put(f"{self.API}/programs/joints.lua", json={
            "content": movej(joints, elsewhere), "overwrite": True})
        assert client.post(
            f"{self.API}/programs/joints.lua/load").status_code == 200
        r = client.post(f"{self.API}/execution/run", json={"confirm": True})
        assert r.status_code == 200, r.text
        assert r.json()["validation"]["unchecked"] == 1
        assert r.json()["validation"]["safe_to_run"] is False
