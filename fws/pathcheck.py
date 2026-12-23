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
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import lua_read

# Motion calls whose target is a literal pose that can be extracted.
#   MoveL(j1..j6, x, y, z, rx, ry, rz, ...)      33 args
#   MoveJ(j1..j6, x, y, z, rx, ry, rz, ...)      29 args
# Both put the Cartesian pose at argument index 6..11.
COORDINATE_FORMS = {"MoveL": 6, "MoveJ": 6, "MoveCart": 0}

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

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass
class Unresolved:
    line: int
    call: str
    why: str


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
        targets.append(Target(use.line, name, [float(a) for a in window]))
    return targets, unresolved, not_run


def validate(src: str, *, inverse_kin, joint_limits, current_pose=None,
             limit_margin_deg: float = 2.0, z_floor: float | None = None,
             max_checks: int = 200, zone_check=None) -> dict[str, Any]:
    """Check every resolvable target; sends no motion. inverse_kin and
    joint_limits are injected to keep this module driver-free and testable."""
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

    for t in targets:
        try:
            t.joints = [round(v, 4) for v in inverse_kin(t.pose)]
        except Exception as e:
            t.problems.append(f"unreachable: no inverse-kinematics solution ({e})")
            continue
        for k, (lo, hi) in enumerate(limits):
            v = t.joints[k]
            if not (lo + limit_margin_deg <= v <= hi - limit_margin_deg):
                t.problems.append(
                    f"J{k + 1} would be {v:.2f}deg, outside its safe band "
                    f"[{lo + limit_margin_deg:.1f}, {hi - limit_margin_deg:.1f}]")
        if z_floor is not None and t.pose[2] < z_floor:
            t.problems.append(
                f"Z {t.pose[2]:.1f} is below the configured floor {z_floor:.1f}")
        if zone_check is not None:
            problem = zone_check(previous, t.joints, t.call)
            if problem and from_live:
                problem += (" (the first move starts from where the arm is "
                            "now)")
            if problem:
                t.problems.append(problem)
            zone_segments += previous is not None
            previous, from_live = t.joints, False

    failed = [t for t in targets if not t.ok]

    opening: dict[str, Any] | None = None
    if current_pose and targets:
        first = targets[0].pose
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
        "motion_calls_found": len(targets) + len(unresolved),
        "checked": len(targets),
        "passed": len(targets) - len(failed),
        "failed": len(failed),
        "unchecked": len(unresolved) + truncated,
        "safe_to_run": not failed and complete,
        "complete": complete,
        "verdict": _verdict(failed, unresolved, truncated, len(targets),
                            len(not_run)),
        "failures": [{"line": t.line, "call": t.call,
                      "pose": t.pose, "problems": t.problems} for t in failed],
        "unchecked_detail": (
            [{"line": u.line, "call": u.call, "why": u.why} for u in unresolved]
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
