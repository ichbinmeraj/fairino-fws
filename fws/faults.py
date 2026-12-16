"""Controller faults: what a main/sub code pair means and what to do about it.

WHY. The controller reports its fault as two numbers, a main code and a sub
code (GetRobotErrorCode, and main_errcode / sub_errcode in the status frame).
Until this module the gateway looked each number up on its own in
protocol/error_codes.py -- but that table holds the RETURN CODES of SDK calls
("The tpd file creation failed" is return code 7), a different numbering
altogether. A 7/7 fault (an I/O channel configured for another function) was
therefore explained as a TPD file error, and the 1/117 that stopped a sanding
test was explained as nothing at all. A wrong explanation is worse than none:
it sends the person at the cell to look in the wrong place.

WHAT. Fairino's fault table, keyed by the pair, from the FAIRINO Collaborative
Robot User Manual 3.9.2, Appendix 1 ("robot fault code table"). The main code
names a group, the sub code the fault inside it; for most groups 1..6 is the
axis. Each entry carries whether the manual calls it resettable, so a reset
that cannot work is not offered as the fix.

THE CAVEATS, carried into every answer:

  * The manual documents firmware 3.9.2. The FR20 here runs 3.8.1.1 and the
    FR5 3.8.5.1, for which no table is published; the 3.7.7 manual has no
    numbered table at all. A meaning is DOCUMENTED, not verified, unless it is
    in OBSERVED -- those were seen on our hardware in a context that matched.
  * Descriptions of main codes 1 and 9 follow the manual's wording; the rest
    are close paraphrases of rows that say the same thing per axis.
  * "what_to_do" is ours, not Fairino's: the manual gives no handling column
    for this table. It is written for the person at the cell and never tells
    them to bypass anything.
"""
from __future__ import annotations

from typing import Any

SOURCE = "FAIRINO Collaborative Robot User Manual 3.9.2, Appendix 1"
CAVEAT = ("Fault meanings are documented for firmware 3.9.2. This controller "
          "may run older firmware, for which Fairino publishes no fault table, "
          "so a meaning is documented, not verified, unless marked observed.")

# main code -> group name
GROUPS: dict[int, str] = {
    1: "Command point error",
    2: "Drive fault",
    3: "Soft limit exceeded",
    4: "Collision",
    5: "Active slave count error",
    6: "Slave error",
    7: "I/O error",
    8: "Gripper error",
    9: "File error",
    10: "Singular pose",
    11: "Drive communication error",
    12: "External axis soft limit exceeded",
    13: "Parameter setting error",
}

# (main, sub) -> (description, resettable). None = the manual does not say.
_T: dict[tuple[int, int], tuple[str, bool | None]] = {}


def _add(main: int, rows: dict[int, str], resettable: bool | None) -> None:
    for sub, text in rows.items():
        _T[(main, sub)] = (text, resettable)


_add(1, {
    1: "Joint command point error",
    2: "Linear target point error (including tool mismatch)",
    3: "Arc intermediate point error (including tool mismatch)",
    4: "Arc target point error (including tool mismatch)",
    5: "Arc command points too close",
    6: "Full circle/helix intermediate point 1 error (including tool mismatch)",
    7: "Full circle/helix intermediate point 2 error (including tool mismatch)",
    8: "Full circle/helix intermediate point 3 error (including tool mismatch)",
    9: "Full circle/helix command points too close",
    10: "TPD command point error",
    11: "TPD command tool does not match current tool",
    12: "TPD current command and next command start point deviation too large",
    13: "Internal/external tool switching error",
    14: "New helix start point error",
    15: "New spline command point error",
    17: "PTP joint command limit exceeded",
    18: "TPD joint command limit exceeded",
    19: "LIN/ARC joint command limit exceeded",
    21: "Joint space torque command limit exceeded",
    22: "JOG joint command limit exceeded",
    23: "Axis 1 joint space command speed limit exceeded",
    24: "Axis 2 joint space command speed limit exceeded",
    25: "Axis 3 joint space command speed limit exceeded",
    26: "Axis 4 joint space command speed limit exceeded",
    27: "Axis 5 joint space command speed limit exceeded",
    28: "Axis 6 joint space command speed limit exceeded",
    31: "DMP target point error (including tool mismatch)",
    33: ("Next command joint configuration changed (next command has "
         "singular pose, use PTP command or change next point)"),
    34: ("Current command joint configuration changed (next command has "
         "singular pose, use PTP command or change next point)"),
    35: "LIN command joint speed limit exceeded",
    36: "LIN command adaptive speed exceeds threshold",
    37: "Unreachable point in trajectory",
    38: "Unreachable point in trajectory - singular pose",
    49: ("Command error, only LIN and ARC commands allowed between ARCSTART "
         "and ARCEND"),
    50: ("Command error, only LIN and ARC commands allowed between WEAVESTART "
         "and WEAVEEND"),
    51: "Weaving parameter error",
    52: "Weaving command points too close",
    53: "Unreachable point in weaving trajectory - singular pose",
    54: "Unreachable point in weaving trajectory - joint command limit exceeded",
    55: ("Unreachable point in weaving trajectory - planning anomaly (tool z "
         "coincides with forward direction x angle)"),
    56: ("Unreachable point in weaving trajectory - planning anomaly (arc "
         "waypoint error)"),
    65: "Laser sensor command deviation too large",
    66: "Laser sensor command interrupted, seam tracking ended early",
    81: "External axis command speed limit exceeded",
    83: "Extended peripheral (external axis/IO) communication error",
    84: "Extended peripheral (external axis/IO) communication packet loss error",
    97: ("Conveyor tracking - start point and reference point pose change "
         "too large"),
    113: "Constant force control - X direction exceeds max adjustment distance",
    114: "Constant force control - Y direction exceeds max adjustment distance",
    115: "Constant force control - Z direction exceeds max adjustment distance",
    116: "Constant force control - RX direction exceeds max adjustment angle",
    117: "Constant force control - RY direction exceeds max adjustment angle",
    118: "Constant force control - RZ direction exceeds max adjustment angle",
    119: "External sensor data error",
    120: "Helix exploration motion failed",
    121: "Rotational insertion motion failed",
    122: "Linear insertion motion failed",
    123: "Surface positioning motion failed",
    129: "Exceeded max torque record points",
    130: "Speed switching error",
    147: "Focus following error",
    148: "Attitude speed limit exceeded",
    149: "Joint status word feedback abnormal",
}, resettable=True)
_add(1, {
    20: "Cartesian space command overspeed",
    29: "Joint feedback speed limit exceeded",
    30: "Joint command and feedback deviation too large, requires restart",
    82: ("External axis command and feedback deviation too large, requires "
         "homing or restart"),
}, resettable=False)

_add(2, {a: f"Drive fault on axis {a}" for a in range(1, 7)}, resettable=False)
_add(3, {a: f"Axis {a} exceeded its soft limit" for a in range(1, 7)},
     resettable=True)
_add(4, {a: f"Collision detected on axis {a}" for a in range(1, 7)},
     resettable=True)
_add(4, {7: "End effector collision"}, resettable=True)
_add(5, {1: "Active slave count error"}, resettable=False)
_add(6, {
    1: "Slave offline",
    2: "Slave status does not match the set value",
    3: "Slave not configured",
    4: "Slave configuration error",
    5: "Slave initialization error",
    6: "Slave mailbox communication initialization error",
}, resettable=False)
_add(7, {
    1: "I/O channel error",
    2: "I/O value error",
    3: "WaitDI timeout",
    4: "WaitAI timeout",
    5: "WaitAxleDI timeout",
    6: "WaitAxleAI timeout",
    7: "I/O channel is configured for another function",
    8: "Arc start timeout",
    9: "Arc end timeout",
    10: "Search positioning timeout",
    11: "Conveyor I/O detection timeout",
    12: "WaitAuxDI timeout",
    13: "WaitAuxAI timeout",
    14: "Wire search positioning timeout",
}, resettable=True)
_add(8, {1: "Gripper motion timeout"}, resettable=True)
_add(9, {
    1: "zbt config file version error, initialization error",
    2: "zbt config file load failed, initialization error",
    3: "user config file version error, initialization error",
    4: "user config file load failed, initialization error",
    5: "exaxis config file version error, initialization error",
    6: "exaxis config file load failed, initialization error",
    7: "Robot model inconsistent, requires reconfiguration",
    8: "dhpara config file version error, initialization error",
    9: "dhpara config file load failed, initialization error",
    10: "Robot model not set",
    11: "load config file version error, initialization error",
    12: "load config file load failed, initialization error",
    13: "speed config file version error, initialization error",
    14: "speed config file load failed, initialization error",
}, resettable=False)
_add(10, {1: "Singular pose"}, resettable=None)
_add(11, {a: f"Drive communication error on axis {a}" for a in range(1, 7)},
     resettable=False)
_add(12, {a: f"External axis {a} exceeded its soft limit" for a in range(1, 5)},
     resettable=True)
_add(13, {
    1: "Tool number out of range",
    2: "Positioning completion threshold error",
    3: "Collision level error",
    4: "Load weight error",
    5: "Load center of mass X error",
    6: "Load center of mass Y error",
    7: "Load center of mass Z error",
    8: "DI filter time error",
    9: "AxleDI filter time error",
    10: "AI filter time error",
    11: "AxleAI filter time error",
    12: "DI high/low level range error",
    13: "DO high/low level range error",
    14: "Workpiece number out of range",
    15: "External axis number out of range",
    16: "Conveyor encoder channel error",
    17: "Conveyor workpiece axis number error",
}, resettable=True)

FAULTS = _T

# Seen on our own hardware, in a context that matched the documented meaning.
OBSERVED: dict[tuple[int, int], str] = {
    (1, 117): ("FR20, firmware 3.8.1.1, 16 Dec 2026: latched during a sanding "
               "test when FT_Control tilted the pad past its max_ang of 3 deg."),
}

# Seen on our hardware where the documented meaning does NOT fit, or is not
# known to apply. Shown instead of the table's text on that firmware.
SEEN_ON: dict[tuple[int, int], dict[str, str]] = {
    (1, 149): {
        "3.8.1": ("FR20, firmware 3.8.1.1, 16 Dec 2026: latched whenever force "
                  "control started pressing at the end of a descent, and while "
                  "arming FT_Guard. The controller's own fault recording shows "
                  "J5 moving smoothly to 90.000 deg: a commanded move, not a "
                  "sensor glitch. Cause not found."),
    },
}

# Faults the manual of an older firmware does not list. The 3.9.2 meaning is
# then not given at all: it would be a label from another firmware.
NOT_IN_MANUAL: dict[str, frozenset[tuple[int, int]]] = {
    # The 3.8.1 manual has no 1/149 (checked 16 Dec 2026, sanding thread).
    "3.8.1": frozenset({(1, 149)}),
}

#: The firmware the fault table was written for.
TABLE_FIRMWARE = (3, 9, 2)

#: Robot software of the controller the gateway is talking to, set by the
#: app whenever it reads the version. describe_fault() uses it when no
#: software is passed.
CURRENT_SOFTWARE: str | None = None


def _series(software: str | None) -> tuple[int, ...] | None:
    """'v3.8.1.1' -> (3, 8, 1, 1); None when not readable."""
    import re
    m = re.search(r"(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?", str(software or ""))
    if not m:
        return None
    return tuple(int(g) for g in m.groups() if g is not None)


def _key(series: tuple[int, ...]) -> str:
    return ".".join(str(v) for v in series[:3])


def _applies(main: int, sub: int,
             software: str | None) -> tuple[str, str | None]:
    """How far the 3.9.2 table can be trusted on this firmware:
    ("table", None)       firmware 3.9.2 or later, or not known;
    ("older", key)        older firmware, the code is not known to differ;
    ("not_listed", key)   the older firmware's manual does not list it."""
    series = _series(software)
    if series is None or series[:3] >= TABLE_FIRMWARE:
        return "table", None
    key = _key(series)
    if (main, sub) in NOT_IN_MANUAL.get(key, frozenset()):
        return "not_listed", key
    return "older", key

_FORCE_AXES = {113: "X", 114: "Y", 115: "Z", 116: "RX", 117: "RY", 118: "RZ"}


def _what_to_do(main: int, sub: int, resettable: bool | None) -> str | None:
    """Plain next steps for the person at the cell. Ours, not Fairino's."""
    if main == 1 and sub in _FORCE_AXES:
        axis = _FORCE_AXES[sub]
        limit = "max_dis" if sub <= 115 else "max_ang"
        return (f"Force control (FT_Control) tried to correct further in {axis} "
                f"than the program allows ({limit}), so the robot stopped. "
                "Reset the fault, then move the tool clear of the part along "
                "the tool's own axis before anything else. Before running "
                f"again, check the force target and gains, the sensor zero and "
                f"its mounting angle, and whether {limit} is too tight for "
                "this surface.")
    if main == 1 and sub in (33, 34, 38, 53):
        return ("The path passes through or near a singular pose. Reset, then "
                "change the next point or reach it with a joint move (MoveJ).")
    if main == 1 and sub in (17, 18, 19, 22, 37, 54):
        return ("A point on the path is outside a joint's range. Reset, then "
                "re-teach or move the point; check the tool and work frames "
                "the program uses.")
    if main == 1 and (23 <= sub <= 28 or sub in (20, 35, 148)):
        return ("The commanded speed was too high for this move. Lower the "
                "program speed or the global speed override.")
    if main == 3:
        return (f"Axis {sub} reached its soft limit. Reset, then jog that "
                "axis back inside its range in the opposite direction.")
    if main == 4:
        return ("The robot detected a collision. Look at the cell before "
                "anything else: clear the obstruction, check the payload "
                "setting matches the real tool, then reset.")
    if main == 7 and 3 <= sub <= 6:
        return ("The program waited for an input that never came. Check the "
                "signal's wiring and the device that should set it.")
    if main == 7 and sub == 7:
        return ("The program used an I/O channel that is configured for "
                "another function. Check the channel's configuration on the "
                "controller.")
    if main == 13 and 4 <= sub <= 7:
        return ("The payload (weight or centre of mass) was refused. Check "
                "the values written in the payload setup.")
    if resettable is False:
        return ("The manual says a reset does not clear this. It needs the "
                "controller restarted or serviced; note the code and call the "
                "person responsible for the robot.")
    return None


def _advice(main: int, sub: int, resettable: bool | None) -> str | None:
    text = _what_to_do(main, sub, resettable)
    if text and resettable is False and not text.startswith("The manual says"):
        text = ("The manual says a reset does not clear this; the controller "
                "needs a restart. " + text)
    return text


def describe_fault(main: int, sub: int,
                   software: str | None = None) -> dict[str, Any]:
    """The meaning of a controller fault, for a person and for a program.

    Always answers; an unknown pair says so rather than guessing. The table
    is Fairino's 3.9.2 one: on older robot software a meaning is marked
    uncertain, and a code that firmware's manual does not list gets no
    meaning at all (`certainty` says which)."""
    main, sub = int(main), int(sub)
    if software is None:
        software = CURRENT_SOFTWARE
    out: dict[str, Any] = {
        "code": f"{main}/{sub}", "main": main, "sub": sub,
        "faulted": bool(main or sub),
    }
    if not (main or sub):
        return {**out, "known": True, "group": None,
                "description": "No fault", "resettable": None,
                "what_to_do": None, "observed": None}
    group = GROUPS.get(main)
    entry = FAULTS.get((main, sub))
    desc, resettable = entry if entry else (None, None)
    out.update({
        "known": entry is not None,
        "group": group,
        "description": desc,
        "resettable": resettable,
        "what_to_do": _advice(main, sub, resettable),
        "observed": OBSERVED.get((main, sub)),
        "source": SOURCE,
        "software": software,
    })
    applies, key = _applies(main, sub, software)
    seen = SEEN_ON.get((main, sub), {}).get(key or "")
    if seen:
        out["seen_on_this_firmware"] = seen
    if applies == "table":
        out["certainty"] = "documented" if entry else "unknown"
        if OBSERVED.get((main, sub)):
            out["certainty"] = "observed"
    elif applies == "older":
        out["certainty"] = "uncertain" if entry else "unknown"
        if OBSERVED.get((main, sub)):
            out["certainty"] = "observed"
        elif entry:
            out["note"] = (f"meaning from the 3.9.2 table; robot software "
                           f"{software} may number its faults differently")
    else:                                            # not_listed
        out.update({
            "certainty": "unknown",
            "description": None,
            "table_3_9_2_says": desc,
            "what_to_do": (
                "Fairino's manual for this robot software does not list "
                f"{main}/{sub}, so the 3.9.2 meaning is not given here. Note "
                "what the arm was doing, keep the controller's own fault data "
                "(System settings, 15 s around the fault), and ask Fairino."),
            "note": (f"{main}/{sub} is not in the manual for robot software "
                     f"{key}; the 3.9.2 table's text "
                     f"({desc!r}) may not apply"),
        })
        out["resettable"] = None
    if entry is None:
        out["note"] = (
            f"{main}/{sub} is not in the 3.9.2 fault table"
            + (f" (main code {main} is '{group}')" if group else "")
            + ". Older firmware may use codes documented nowhere.")
    return out


def summary(main: int, sub: int, software: str | None = None) -> str:
    """One line: "1/117 Command point error: Constant force control - ..."."""
    d = describe_fault(main, sub, software)
    if not d["faulted"]:
        return "no fault"
    text = d["description"] or d["group"] or "not in the fault table"
    if d.get("certainty") == "uncertain":
        text += " (3.9.2 meaning, uncertain on this firmware)"
    elif d.get("table_3_9_2_says"):
        text += " (not in this firmware's manual; meaning unknown)"
    head = f"{d['code']} {d['group']}: " if d["group"] and d["description"] \
        else f"{d['code']} "
    return head + text


def table() -> list[dict[str, Any]]:
    """Every documented fault, in code order."""
    return [describe_fault(m, s) for m, s in sorted(FAULTS)]
