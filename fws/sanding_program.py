"""A sanding program from four taught corners.

WHAT THIS IS. A person teaches the four corners of a flat surface with the
pad resting on it. This turns those four poses and a recipe into the lanes of
fws/sanding.py's coverage plan, placed on the taught surface, and into a Lua
program of straight moves along them.

WHAT IT GENERATES TODAY. The DRY RUN only: the same lanes, lifted off the
surface, with no force call and nothing that switches the sander. That is the
program a person watches before anything touches the part.

WHAT IT REFUSES, AND WHY. The contact program needs the constant-force call
next to its moves. That call's argument list is not measured on this firmware
(fws/protocol/lua_firmware.py records FT_Control as refused at its documented
count on the one firmware that was probed), so writing it here would be a
guess with a spinning sander on the end of it. `mode="contact"` is refused
with that reason until a force program has been proven by hand
(PUT /api/v1/sanding/hardware/force-program) AND the call has a measured
shape. Linear moves are refused while features.enable_movel is off, for the
reason fws/sequences.py gives.

THE GEOMETRY. Corners are given in order round the surface: 1 -> 2 is the
stroke direction (the plan's x), 1 -> 4 is across it (the plan's y). A point
of the plan is placed by blending the four corners, so a surface that is a
few millimetres out of square is followed and not cut across. Every target
keeps the orientation taught at corner 1. The lift is along the surface
normal, on the side the tool came from.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import Any, Literal

from . import lua_text
from .poses import Pose
from .sanding import SandingError
from .sequences import movej, movel
from .setup_math import cross, dot, norm, rot_from_euler, sub, unit

Mode = Literal["dry_run", "contact"]

# Opposite sides of what was taught may differ by this much before the four
# points stop being treated as one rectangle.
SIDE_TOLERANCE_MM = 15.0
SQUARE_TOLERANCE_DEG = 5.0
# How far corner 3 may sit off the plane through corners 1, 2 and 4.
FLAT_TOLERANCE_MM = 5.0
# The pad was "flat on the surface" if the tool axis is this close to the
# surface normal at every corner.
PAD_FLAT_TOLERANCE_DEG = 8.0
MIN_DRY_LIFT_MM = 20.0
MAX_DRY_LIFT_MM = 300.0

Solve = Callable[[list[float], list[float]], list[float]]


def _finding(fid: str, level: str, message: str) -> dict[str, str]:
    return {"id": fid, "level": level, "message": message}


def surface(corners: Sequence[Pose]) -> dict[str, Any]:
    """The rectangle four taught poses describe, and what is wrong with it."""
    if len(corners) != 4:
        raise SandingError("give exactly four corner poses, in order round "
                           "the surface")
    frames = {(c.tool, c.wobj) for c in corners}
    if len(frames) != 1:
        raise SandingError(
            "the four corners were taught with different tool or work frame "
            f"numbers ({sorted(frames)}); teach them again with one tool "
            "active")
    tool, wobj = next(iter(frames))
    if wobj != 0:
        raise SandingError(
            f"the corners are in work frame {wobj}; this generator places "
            "targets in the base frame only. Teach the corners with work "
            "frame 0 active.")

    p = [list(c.tcp[:3]) for c in corners]
    side = [sub(p[1], p[0]), sub(p[2], p[3]), sub(p[3], p[0]),
            sub(p[2], p[1])]
    lengths = [norm(v) for v in side]
    if min(lengths) < 1.0:
        raise SandingError("two of the corners are the same point")
    length = (lengths[0] + lengths[1]) / 2.0
    width = (lengths[2] + lengths[3]) / 2.0
    ex, ey = unit(side[0]), unit(side[2])
    normal = unit(cross(ex, ey))
    tool_z = [row[2] for row in rot_from_euler(*corners[0].tcp[3:6])]
    # The tool axis points into the surface, so "up, off the surface" is the
    # side of the plane the tool axis points away from.
    if dot(normal, tool_z) > 0:
        normal = [-v for v in normal]

    findings: list[dict[str, str]] = []
    if abs(lengths[0] - lengths[1]) > SIDE_TOLERANCE_MM or \
            abs(lengths[2] - lengths[3]) > SIDE_TOLERANCE_MM:
        findings.append(_finding(
            "corners.not_a_rectangle", "block",
            f"opposite sides differ by more than {SIDE_TOLERANCE_MM:g} mm "
            f"({lengths[0]:.0f}/{lengths[1]:.0f} and "
            f"{lengths[2]:.0f}/{lengths[3]:.0f} mm). Check the order of the "
            "corners, then teach them again."))
    skew = abs(90.0 - math.degrees(math.acos(
        max(-1.0, min(1.0, dot(ex, ey))))))
    if skew > SQUARE_TOLERANCE_DEG:
        findings.append(_finding(
            "corners.not_square", "block",
            f"the first corner is {skew:.1f} degrees away from a right "
            "angle. Corners go round the surface: 1 to 2 along the strokes, "
            "1 to 4 across them."))
    off_plane = abs(dot(sub(p[2], p[0]), normal))
    if off_plane > FLAT_TOLERANCE_MM:
        findings.append(_finding(
            "corners.not_flat", "block",
            f"corner 3 is {off_plane:.1f} mm off the plane through the "
            "other three. This generator sands flat surfaces only."))
    worst_tilt = 0.0
    for c in corners:
        z = [row[2] for row in rot_from_euler(*c.tcp[3:6])]
        tilt = math.degrees(math.acos(max(-1.0, min(1.0, -dot(z, normal)))))
        worst_tilt = max(worst_tilt, tilt)
    if worst_tilt > PAD_FLAT_TOLERANCE_DEG:
        findings.append(_finding(
            "corners.pad_not_flat", "block",
            f"the tool axis is {worst_tilt:.1f} degrees away from square to "
            "the surface at one of the corners. Teach the corners with the "
            "pad lying flat, and check that the sander's tool is the active "
            "one."))

    return {
        "length_mm": round(length, 2), "width_mm": round(width, 2),
        "origin_mm": [round(v, 3) for v in p[0]],
        "normal": [round(v, 5) for v in normal],
        "orientation_deg": [round(v, 3) for v in corners[0].tcp[3:6]],
        "tool": tool, "wobj": wobj,
        "off_plane_mm": round(off_plane, 2),
        "pad_tilt_deg": round(worst_tilt, 2),
        "corners": [c.name for c in corners],
        "findings": findings,
        "blocked": any(f["level"] == "block" for f in findings),
        "_points": p,
    }


def place(surf: dict[str, Any], x: float, y: float, lift_mm: float
          ) -> list[float]:
    """A plan point (x along the strokes, y across) as a base-frame pose."""
    p = surf["_points"]
    u = x / surf["length_mm"]
    v = y / surf["width_mm"]
    w = [(1 - u) * (1 - v), u * (1 - v), u * v, (1 - u) * v]
    pos = [sum(w[k] * p[k][i] for k in range(4)) + lift_mm * surf["normal"][i]
           for i in range(3)]
    return [round(c, 3) for c in pos] + list(surf["orientation_deg"])


def generate(corners: Sequence[Pose], plan: dict[str, Any], solve: Solve, *,
             mode: Mode = "dry_run", lift_mm: float = 50.0,
             speed_pct: float = 10.0, allow_linear: bool,
             name: str = "sanding") -> dict[str, Any]:
    """Lua source for the lanes of `plan` on the taught surface.

    `solve(pose, reference_joints)` returns the joints for a base-frame pose,
    nearest to the reference; it raises SandingError when there is none.
    Sends nothing anywhere.
    """
    if mode == "contact":
        raise SandingError(
            "the contact program is not generated yet: the constant-force "
            "call (FT_Control) has no measured argument list on this "
            "firmware, and it must be proven by hand before the gateway "
            "writes it. Generate mode 'dry_run' to run the lanes in the air.")
    if not allow_linear:
        raise SandingError(
            "straight-line moves are disabled (features.enable_movel = "
            "false). Sanding lanes are straight lines; turn the switch on "
            "after a supervised first linear move on this robot.")
    if not MIN_DRY_LIFT_MM <= lift_mm <= MAX_DRY_LIFT_MM:
        raise SandingError(
            f"lift_mm must be between {MIN_DRY_LIFT_MM:g} and "
            f"{MAX_DRY_LIFT_MM:g} for a dry run")
    if not 1.0 <= speed_pct <= 100.0:
        raise SandingError("speed_pct must be between 1 and 100")

    surf = surface(corners)
    if surf["blocked"]:
        raise SandingError("; ".join(
            f["message"] for f in surf["findings"] if f["level"] == "block"))
    strokes = plan["strokes"]
    if not strokes:
        raise SandingError("the plan has no strokes")

    ref = list(corners[0].joints)
    targets: list[dict[str, Any]] = []

    def target(x: float, y: float, what: str) -> Pose:
        nonlocal ref
        tcp = place(surf, x, y, lift_mm)
        try:
            joints = [round(float(j), 3) for j in solve(tcp, ref)]
        except SandingError as e:
            raise SandingError(f"{what}: {e}") from e
        ref = joints
        targets.append({"what": what, "tcp": tcp, "joints": joints})
        return Pose(name=what, joints=joints, tcp=tcp, tool=surf["tool"],
                    wobj=surf["wobj"])

    lines = [
        lua_text.comment(f"generated by FWS: sanding lanes {name}, DRY RUN"),
        lua_text.comment(
            f"{len(strokes)} strokes on a {surf['length_mm']:g} x "
            f"{surf['width_mm']:g} mm surface, taught as "
            f"{', '.join(surf['corners'])}"),
        lua_text.comment(
            f"Every target is {lift_mm:g} mm off the surface. No force "
            "call, and nothing here"),
        "-- switches the sander. Literal targets, so the path check can "
        "solve each one.",
        "",
    ]
    first = strokes[0]
    start = target(first["from_mm"][0], first["from_mm"][1],
                   "stroke 1 start")
    lines.append(movej(start, speed_pct) + "  -- above the first lane")
    for s in strokes:
        label = f"pass {s['pass']} stroke {s['stroke']}"
        if s is not first:
            link = target(s["from_mm"][0], s["from_mm"][1], f"{label} start")
            lines.append(movel(link, speed_pct) + "  "
                         + lua_text.comment(f"to {label}"))
        end = target(s["to_mm"][0], s["to_mm"][1], f"{label} end")
        lines.append(movel(end, speed_pct) + "  " + lua_text.comment(label))
    lines.append("")

    public = {k: v for k, v in surf.items() if not k.startswith("_")}
    return {
        "source": lua_text.join(lines),
        "mode": mode, "surface": public, "targets": targets,
        "moves": len(targets), "lift_mm": lift_mm, "speed_pct": speed_pct,
        "functions": ["MoveJ", "MoveL"],
        "warnings": [
            "DRY RUN: the lanes are in the air and the sander is not "
            "switched. This program does not sand.",
            "speed_pct is the controller's percentage, not the recipe's "
            "feed in mm/s. The feed is not applied in a dry run.",
        ],
    }
