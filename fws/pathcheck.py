"""Validate a Lua program's motion targets before the controller runs it.

Reads the program as text and checks motion calls whose target is written as
literal numbers. Calls with named points, run-time-computed poses, arcs,
splines and servo streaming cannot be resolved and are reported as unchecked,
never silently dropped: a report is `partial` unless every motion call was
resolvable. The opening transit (from wherever the arm is to the first target)
is reported separately.

The text is read the way Lua reads it (fws/lua_read.py), so a move Lua would
make is in the list, or the report says that something could not be checked:

    a move behind a string, a block comment or a carriage return is code to
    Lua and is listed. Line by line, each of those hid it.
    a move in the arguments of another call is listed. Lua makes it first.
    a motion function that is not called where it is named (stored, passed
    on, put in a table) can be called from anywhere under another name. No
    reader of the text can follow that, so the place is reported as
    unchecked. So is a use of the table of global names or of a function
    that runs text as code, and the controller's call for a subroutine in
    another file (NewDofile).
    asking whether something is there (`if type(MoveCart) == "function"`,
    `if debug then`) is not a use of it.
    a call written inside a string or a block comment is no move: Lua does
    not run it. It is not a target and not part of the path, so the way
    that is checked is the way Lua goes, from the move before it to the
    move after it. The report names it under `written_not_run`. Text in a
    string can be run with load(), and the report says so where load is
    used.

A JOINT MOVE IS CHECKED ON THE JOINTS IT GIVES. A MoveJ line names one place
twice: six joints, then the pose of the tool there. The joints are what a
joint move goes to: FAIRINO's Python SDK (v2.3.2, Robot.py, MoveJ) calls
`joint_pos` the target and fills `desc_pos` from it by forward kinematics
when it is left at zeros. Solving the pose backwards instead can answer in
another configuration of the arm than the line's (the base turned half
round, the elbow the other way), and the limits and zones of that
configuration are not the program's. So:

    the joint limits, and the zones along the joint path from the target
    before, are checked on the line's own joints;
    forward kinematics of those joints has to be the pose in the same line,
    within SAME_PLACE_MM and SAME_PLACE_DEG. It answers for the tool and the
    work frame that are active when the check runs, so a line written for
    another tool reads as two places;
    what a controller does with a MoveJ whose joints and pose are two
    places is NOT ESTABLISHED: no such line has been run on purpose. Such a
    line is not passed. It is listed as unchecked with how far apart the
    two are, and both places are checked: its joints, and its pose solved
    backwards as before. A problem at either fails it;
    a MoveJ whose joints are not numbers in the text goes to a place that
    is not in the text. Its pose is solved backwards and checked as before,
    and where that finds nothing the line is unchecked, not passed;
    joints that are no finite number, or past a soft limit, fail the line
    there and then. Nothing is asked about them: not the controller's
    kinematics, and not the zones. The path to the target after such a
    line is checked from the target before it;
    the path to the target after a line whose two halves differ is checked
    from that line's joints.

A linear move goes to its pose, and MoveCart is given nothing else. Those
are solved backwards from where the arm is now, as they always were. The
joints a MoveL line carries are not read.

A QUESTION THAT GOT NO ANSWER IS NOT A FINDING. The check asks its caller
for inverse and forward kinematics, and the caller asks a controller. A
question that was lost on the way says nothing about the target: taken for
"no solution" it failed a pose nobody had solved, and taken for "could not
be compared" it left a joint move unchecked, which holds no start, with its
joints not held to the floor. The caller names the errors that mean "no
answer" (`not_answered`), and one of those ends the check: it is raised as
it came, and there is no report. What the controller answers is a finding,
its refusal to solve a pose included.

SEEN on an FR20 on robot software 3.9.8 (28 Dec 2026): 2 of 94 targets of
a program were failed at a start. To one question the controller had
answered "HTTP 408 Request Timeout"; the other was a read the gateway had
ended itself, for a stop. The same program passed all 94 twice about ten
minutes later.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from . import lua_read
from .finite import finite
from .setup_math import mat_mul, rot_from_euler, rotation_angle_deg, transpose

# Motion calls whose target is a literal pose that can be extracted.
#   MoveL(j1..j6, x, y, z, rx, ry, rz, ...)      33 args
#   MoveJ(j1..j6, x, y, z, rx, ry, rz, ...)      29 args
# Both put the Cartesian pose at argument index 6..11.
COORDINATE_FORMS = {"MoveL": 6, "MoveJ": 6, "MoveCart": 0}

#: Calls that go to the six joints they begin with (arguments 0..5). The
#: pose that follows names the same place and is compared with them.
JOINT_MOVES = frozenset({"MoveJ"})

#: Forward kinematics of a joint move's joints and the pose in the same line
#: are one place within these. A program written to three decimals is far
#: inside them (0.0007 mm and 0.0005 degrees at worst over the 29 joint
#: moves of one such program for an FR20); a pose that is another place is
#: far outside. Between the two, a millimetre is less than any zone margin
#: or limit band decides on.
SAME_PLACE_MM = 1.0
SAME_PLACE_DEG = 0.5

JOINTS_NOT_IN_THE_TEXT = (
    "its joints are not literal numbers -- computed at run time, and a "
    "joint move goes to its joints, so where it goes is not in the program "
    "text. Its pose was solved backwards and checked, as before")

NOT_A_FINITE_JOINT = "a joint in the line is not a finite number"
AT_THE_POSE = "at the pose in the line: "
AT_THE_POSE_SOLVED = "at the pose in the line, solved backwards: "
AT_THE_JOINTS = "at the joints in the line: "

JOINT_MOVES_NOTE = (
    "a joint move (MoveJ) goes to the joints it gives, so its joint limits "
    "and zones are checked on those and not on a solution of its pose. "
    "Forward kinematics of the joints has to be the pose in the same line, "
    "for the tool and the work frame that are active now. What a controller "
    "does with a line where the two are different places is not "
    "established: such a line is listed as unchecked, and both places are "
    "checked. same_place counts the joint moves whose joints are at their "
    "pose, and gives the largest distance among them: each of the two "
    "numbers is a bound for every one of those lines.")

# Motion calls that are recognised but cannot be resolved, and why. Reported,
# never silently dropped.
UNRESOLVABLE = {
    "Lin": "takes a point name from the teaching database",
    "PTP": "takes a point name from the teaching database",
    "ARC": "takes point names, and the arc bulges away from its endpoints",
    "MoveC": "an arc: checking the endpoints says nothing about the middle",
    "Circle": "a full circle: endpoints prove nothing about the path",
    "NewSpiral": "a spiral; the path is not its endpoints",
    "Spiral": "a spiral; the path is not its endpoints",
    "ServoJ": "streamed servo motion, target per cycle",
    "ServoCart": "streamed servo motion, target per cycle",
    "MoveTPD": "replays a recorded trajectory FWS cannot read",
    "MoveTrajectory": "replays a trajectory file FWS cannot read",
    # The controller's call for a subroutine (manual, 3.1.4 Subroutines).
    "NewDofile": ("runs another program file as a subroutine, and the moves "
                  "of that file are not in this text; check that file on "
                  "its own"),
}

# Lua's own ways to a function that do not write its name. Each use is
# reported as unchecked: a move made through one is not in the text.
_GLOBALS = ("is Lua's table of global names: a function can be taken from "
            "it under a name put together at run time, and a move made that "
            "way is not in this list")
_TEXT_AS_CODE = ("runs text as code in Lua, and a move in that text is not "
                 "in this list. If this is a variable of the program's own, "
                 "give it another name")
_LUA_ITSELF = ("reaches into Lua itself, where any function can be found "
               "under another name. If this is a variable of the program's "
               "own, give it another name")
INDIRECT = {
    "_G": _GLOBALS, "_ENV": _GLOBALS, "getfenv": _GLOBALS,
    "setfenv": _GLOBALS,
    "load": _TEXT_AS_CODE, "loadstring": _TEXT_AS_CODE,
    "loadfile": _TEXT_AS_CODE, "dofile": _TEXT_AS_CODE,
    "require": _TEXT_AS_CODE,
    "debug": _LUA_ITSELF, "package": _LUA_ITSELF,
}

_NAMES = frozenset(COORDINATE_FORMS) | frozenset(UNRESOLVABLE) \
    | frozenset(INDIRECT)

#: What the report says of the calls it names under `written_not_run`, and
#: how many of them it shows.
WRITTEN_NOT_RUN = (
    "these calls are written inside a string or a block comment, where Lua "
    "does not run them. They are not part of the path and were not solved. "
    "Text in a string runs when it is handed to load(); a use of load is "
    "reported under unchecked")
WRITTEN_SHOWN = 50
_NUM = re.compile(r"^-?\d+(?:\.\d+)?\Z")


@dataclass
class Target:
    line: int
    call: str
    pose: list[float]
    joints: list[float] | None = None
    problems: list[str] = field(default_factory=list)
    #: The six joints a joint move begins with, when they are numbers in
    #: the text. None for every other call.
    given: list[float] | None = None
    #: How far forward kinematics puts those joints from the pose, in mm
    #: and degrees, when the two were found to be different places.
    apart: tuple[float, float] | None = None

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass
class Unresolved:
    line: int
    call: str
    why: str
    #: As Target.apart, for a joint move that is listed as unchecked.
    apart: tuple[float, float] | None = None


@dataclass
class NotRun:
    """A motion call that is written inside a string or a block comment."""
    line: int
    call: str
    inside: str         # "string" or "block comment"


def parse(src: str) -> tuple[list[Target], list[Unresolved]]:
    """Motion calls found in the program text, split into checkable
    Targets and Unresolved. A recognised-but-not-understood call becomes
    an Unresolved, never nothing, and so does a place where the program
    could make a move that is not in its text (see the module's text)."""
    targets, unresolved, _not_run = _read(src)
    return targets, unresolved


def _read(src: str) -> tuple[list[Target], list[Unresolved], list[NotRun]]:
    """parse(), and with it the motion calls that are written where Lua
    does not run them."""
    targets: list[Target] = []
    unresolved: list[Unresolved] = []
    not_run: list[NotRun] = []

    def unchecked(use: lua_read.Use, why: str) -> None:
        unresolved.append(Unresolved(use.line, use.name, why))

    for use in lua_read.uses(src, _NAMES):
        name = use.name
        if use.inside:
            # Not code. A word of Lua's own there (`load`, `_G`) is a word.
            if name not in INDIRECT:
                not_run.append(NotRun(use.line, name, use.inside))
            continue
        if name in INDIRECT:
            # A field of that name, a variable that is written to and a
            # question (`if debug then`) are not a way to Lua's function.
            if not use.qualified and use.how not in (
                    lua_read.DEFINED, lua_read.ASSIGNED, lua_read.TEST):
                unchecked(use, f"`{name}` {INDIRECT[name]}")
            continue
        if use.how == lua_read.TEST:
            continue
        if use.how == lua_read.VALUE:
            if not use.qualified:
                unchecked(use, (
                    "the function is taken as a value here and not called, "
                    "so it can be called under another name, and a move "
                    "made that way is not in this list"))
            continue
        if use.how in (lua_read.DEFINED, lua_read.ASSIGNED):
            if not use.qualified:
                unchecked(use, (
                    "the program gives this name a meaning of its own here "
                    "(a function or a value), so what a call of it does is "
                    "not known"))
            continue
        if use.how == lua_read.BARE_CALL:
            unchecked(use, (
                "it is called with a string or a table, without brackets; "
                "FWS does not recognise this form of the call"))
            continue
        if use.how == lua_read.OPEN_CALL:
            unchecked(use, ("its argument list is never closed -- the file "
                            "is truncated or malformed"))
            continue
        if name in UNRESOLVABLE:
            unchecked(use, UNRESOLVABLE[name])
            continue
        args = use.args or ()
        start = COORDINATE_FORMS[name]
        window = args[start:start + 6]
        if len(window) < 6:
            unchecked(use, (
                f"it has {len(args)} arguments, too few to hold a "
                f"pose at position {start}; FWS does not recognise "
                f"this form of the call"))
            continue
        if not all(_NUM.match(a) for a in window):
            unchecked(use, (
                "its target is not literal numbers -- computed at run "
                "time, so its value is not in the program text"))
            continue
        given = None
        if name in JOINT_MOVES and all(_NUM.match(a) for a in args[:6]):
            given = [float(a) for a in args[:6]]
        targets.append(Target(use.line, name, [float(a) for a in window],
                              given=given))
    return targets, unresolved, not_run


def _limit_problems(joints: list[float], limits, margin: float) -> list[str]:
    out = []
    for k, (lo, hi) in enumerate(limits):
        v = joints[k]
        if not (lo + margin <= v <= hi - margin):
            # Two decimals, and few digits for a number no joint has.
            shown = f"{v:.2f}" if abs(v) < 1e6 else f"{v:.3g}"
            out.append(
                f"J{k + 1} would be {shown}deg, outside its safe band "
                f"[{lo + margin:.1f}, {hi - margin:.1f}]")
    return out


def _apart(forward_kin, joints: list[float], pose: list[float],
           not_answered: tuple[type[BaseException], ...] = ()
           ) -> tuple[str | None, list[float] | None,
                      tuple[float, float] | None]:
    """Whether a joint move's joints are at the pose in its line.

    Returns the reason the line is not passed, where the joints are, and
    how far that is from the pose in mm and degrees. The reason is None
    when forward kinematics puts the joints within SAME_PLACE_MM and
    SAME_PLACE_DEG of the pose. The other two are None when the two could
    not be compared. The angles are compared as one turn: -180 and 180 are
    one direction.

    An error of forward kinematics that is one of `not_answered` is raised
    as it came (see validate).
    """
    cannot = "its joints could not be compared with its pose: "
    if forward_kin is None:
        return (cannot + "this check was given no forward kinematics",
                None, None)
    if not finite(pose):
        return cannot + "a number of its pose is not finite", None, None
    try:
        answer = forward_kin(list(joints))
    except not_answered:
        raise
    except Exception as e:
        return cannot + f"forward kinematics failed ({e})", None, None
    if (not isinstance(answer, list | tuple) or len(answer) < 6
            or not all(isinstance(v, int | float) and not isinstance(v, bool)
                       for v in answer[:6])
            or not finite([float(v) for v in answer[:6]])):
        return (cannot + f"forward kinematics answered "
                f"{repr(answer)[:80]}, where six numbers were expected",
                None, None)
    there = [float(v) for v in answer[:6]]
    mm = math.dist(there[:3], pose[:3])
    turn = rotation_angle_deg(mat_mul(
        transpose(rot_from_euler(*there[3:6])), rot_from_euler(*pose[3:6])))
    if mm <= SAME_PLACE_MM and turn <= SAME_PLACE_DEG:
        return None, there, (mm, turn)
    return (f"its joints and its pose are not the same place: forward "
            f"kinematics puts the joints {mm:.1f} mm and {turn:.1f} deg "
            f"from the pose in the line, for the tool and the work frame "
            f"that are active now. Which of the two a controller goes to "
            f"is not established, so the line is not passed"), there, (mm, turn)


def _distance(apart: tuple[float, float] | None) -> dict[str, Any]:
    """The report's `joints_from_pose` of a joint move whose joints and pose
    are two places: the distance its text gives, as numbers. Nothing for
    every other line."""
    if apart is None:
        return {}
    return {"joints_from_pose": {"mm": round(apart[0], 3),
                                 "deg": round(apart[1], 3)}}


def validate(src: str, *, inverse_kin, joint_limits, current_pose=None,
             limit_margin_deg: float = 2.0, z_floor: float | None = None,
             max_checks: int = 200, zone_check=None,
             forward_kin=None,
             not_answered: tuple[type[BaseException], ...] = ()
             ) -> dict[str, Any]:
    """Check every resolvable target; sends no motion. inverse_kin,
    forward_kin and joint_limits are injected to keep this module
    driver-free and testable.

    `forward_kin(joints) -> [x, y, z, rx, ry, rz]` is what a joint move's
    joints are compared with its pose by (see the module's text). Without
    it no joint move is passed.

    `not_answered` names the errors of inverse_kin and forward_kin that
    mean the question got no answer. One of those ends the check and is
    raised as it came: nothing was found out about the target, so there is
    no report to give. Every other error of the two is an answer and a
    finding, as before. With none named, every error is one. An error of
    joint_limits is raised whatever it is: without the limits nothing can
    be checked."""
    targets, unresolved, not_run = _read(src)
    limits = joint_limits()

    truncated = 0
    if len(targets) > max_checks:
        # Each check is an RPC, and the driver serialises the whole channel.
        # A thousand-move program must not hold that lock for minutes.
        truncated = len(targets) - max_checks
        targets = targets[:max_checks]

    # Zones (fws/zones.py): each target, and the way to it from the one
    # before. `zone_check(previous_joints, joints, call)` returns a problem
    # or None; its `.start` is where the arm is now, when that is known.
    previous = getattr(zone_check, "start", None) if zone_check else None
    from_live = previous is not None
    zone_segments = 0

    def zone_problem(joints: list[float], call: str) -> str | None:
        problem = zone_check(previous, joints, call)
        if problem and from_live:
            problem += " (the first move starts from where the arm is now)"
        return problem

    found = len(targets)
    read, targets = targets, []
    # Joint moves that are neither failed nor passed, and why.
    in_doubt: list[Unresolved] = []
    # How far the joints of each joint move that is one place are from its
    # pose, in mm and degrees.
    one_place: list[tuple[float, float]] = []

    for t in read:
        joint_move = t.call in JOINT_MOVES
        if joint_move and t.given is not None and not finite(t.given):
            # A run of digits long enough is infinity to float(). There is
            # no such place: nothing is asked about it, and the path to the
            # next target does not start there.
            t.problems.append(NOT_A_FINITE_JOINT)
            targets.append(t)
            continue
        if (joint_move and t.given is not None
                and any(not lo <= v <= hi for v, (lo, hi)
                        in zip(t.given, limits, strict=False))):
            # Past a soft limit the arm cannot be there, and the limit says
            # so. Nothing else is asked about such joints: not the
            # controller, and not the zones, whose check of a joint path
            # grows with its length.
            t.problems += _limit_problems(t.given, limits, limit_margin_deg)
            targets.append(t)
            continue
        own = there = doubt = None
        if joint_move and t.given is not None:
            own = [round(v, 4) for v in t.given]
            doubt, there, measured = _apart(forward_kin, t.given, t.pose,
                                            not_answered)
            if doubt:
                t.apart = measured
            elif measured is not None:
                one_place.append(measured)
        elif joint_move:
            doubt = JOINTS_NOT_IN_THE_TEXT

        # The pose, solved backwards: all there is to check of a move that
        # goes to its pose, and the other place a joint move in doubt may
        # go to.
        solved = None
        at_pose: list[str] = []
        if own is None or doubt:
            try:
                solved = [round(v, 4) for v in inverse_kin(t.pose)]
            except not_answered:
                raise
            except Exception as e:
                at_pose.append(
                    f"unreachable: no inverse-kinematics solution ({e})")
        if own is None and solved is None:
            t.problems += at_pose
            targets.append(t)
            continue

        t.joints = own if own is not None else solved
        t.problems += _limit_problems(t.joints, limits, limit_margin_deg)
        if z_floor is not None and t.pose[2] < z_floor:
            t.problems.append(
                f"{AT_THE_POSE if own is not None and doubt else ''}"
                f"Z {t.pose[2]:.1f} is below the configured floor "
                f"{z_floor:.1f}")
        if zone_check is not None:
            problem = zone_problem(t.joints, t.call)
            if problem:
                t.problems.append(problem)
        if own is not None and doubt:
            if (there is not None and z_floor is not None
                    and there[2] < z_floor):
                t.problems.append(
                    f"{AT_THE_JOINTS}Z {there[2]:.1f} is below the "
                    f"configured floor {z_floor:.1f}")
            if solved is not None:
                at_pose += _limit_problems(solved, limits, limit_margin_deg)
                if zone_check is not None:
                    problem = zone_problem(solved, t.call)
                    if problem:
                        at_pose.append(problem)
            t.problems += [AT_THE_POSE_SOLVED + p for p in at_pose]
        if zone_check is not None:
            zone_segments += previous is not None
            previous, from_live = t.joints, False

        if doubt and not t.problems:
            in_doubt.append(Unresolved(t.line, t.call, doubt, t.apart))
            continue
        if doubt and own is not None:
            t.problems.append(doubt)
        targets.append(t)

    if in_doubt:
        unresolved = sorted(unresolved + in_doubt, key=lambda u: u.line)

    failed = [t for t in targets if not t.ok]

    opening: dict[str, Any] | None = None
    if current_pose and read:
        first = read[0].pose
        pairs = zip(current_pose[:3], first[:3], strict=False)
        dist = sum((a - b) ** 2 for a, b in pairs) ** 0.5
        opening = {
            "from": [round(v, 2) for v in current_pose[:3]],
            "to": [round(v, 2) for v in first[:3]],
            "distance_mm": round(dist, 1),
            "note": ("when the program starts the arm travels this far to "
                     "reach its first target, as one uninterrupted move. "
                     "Nothing in the program says so -- it depends on where "
                     "the arm was left."),
        }

    complete = not unresolved and not truncated
    return {
        "motion_calls_found": found + len(unresolved) - len(in_doubt),
        "checked": len(targets),
        "passed": len(targets) - len(failed),
        "failed": len(failed),
        "unchecked": len(unresolved) + truncated,
        "safe_to_run": not failed and complete,
        "complete": complete,
        "verdict": _verdict(failed, unresolved, truncated, len(targets),
                            len(not_run)),
        "failures": [{"line": t.line, "call": t.call, "pose": t.pose,
                      **({} if t.given is None else {"joints": t.given}),
                      **_distance(t.apart),
                      "problems": t.problems} for t in failed],
        "unchecked_detail": (
            [{"line": u.line, "call": u.call, "why": u.why,
              **_distance(u.apart)} for u in unresolved]
            + ([{"line": None, "call": None,
                 "why": f"{truncated} further targets not checked: the "
                        f"per-request limit is {max_checks}, because each "
                        f"check is an RPC on the serialised command channel"}]
               if truncated else [])),
        "written_not_run": {
            "count": len(not_run),
            "calls": [{"line": w.line, "call": w.call, "inside": w.inside}
                      for w in not_run[:WRITTEN_SHOWN]],
            "note": WRITTEN_NOT_RUN,
        },
        "opening_transit": opening,
        "limits_used": [[round(lo, 1), round(hi, 1)] for lo, hi in limits],
        "limit_margin_deg": limit_margin_deg,
        "joint_moves": {
            "count": sum(1 for t in read if t.call in JOINT_MOVES),
            "same_place_within": {"mm": SAME_PLACE_MM, "deg": SAME_PLACE_DEG},
            "same_place": {
                "count": len(one_place),
                "largest": (None if not one_place else {
                    "mm": round(max(mm for mm, _ in one_place), 3),
                    "deg": round(max(deg for _, deg in one_place), 3)}),
            },
            "note": JOINT_MOVES_NOTE,
        },
        "zones": (None if zone_check is None else {
            "checked": True,
            "revision": getattr(zone_check, "revision", None),
            "paths_checked": zone_segments,
            "layer": "gateway (operational, not a safety function)",
            "note": ("each resolvable target and the path to it from the "
                     "previous resolvable target were checked against the "
                     "zones, with the tool that is active now. An "
                     "unresolvable call between two targets breaks that "
                     "chain: the path across it was checked as if the "
                     "unresolved motion were not there."),
        }),
        "what_this_does_not_prove": [
            "that the cell is clear",
            "that the path BETWEEN two checked points is clear -- only the "
            "endpoints were solved",
            "anything about arcs, splines or servo streaming",
            "anything about a pose the program computes at run time",
        ],
    }


def _verdict(failed, unresolved, truncated, checked, not_run=0) -> str:
    if failed:
        return (f"{len(failed)} of {checked} checked targets cannot be reached "
                f"or would violate a joint limit")
    if unresolved or truncated:
        n = len(unresolved) + truncated
        return (f"every checked target is reachable, but {n} motion call(s) "
                f"could not be checked -- this is NOT a clean bill of health")
    if not checked:
        return "no motion calls were found in this program" + (
            f"; {not_run} are written inside a string or a block comment, "
            f"where Lua does not run them" if not_run else "")
    return f"all {checked} motion targets are reachable and inside the limits"
