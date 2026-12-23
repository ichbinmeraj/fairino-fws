"""Keep-out and keep-in zones: geometry the gateway refuses to move the arm into.

WHAT THIS IS. An operator describes the cell -- a table, a column, a wall, a
box the tool must stay inside -- as simple shapes in the robot's BASE frame,
in millimetres. Before the gateway transmits a jog or a move it builds the
arm's body at the start, at the target and along the path between them, and
refuses if any part of the arm (or the tool) would come closer to a zone than
the configured margin. A program's literal targets are checked the same way
before it runs.

WHAT THIS IS NOT. It is not a safety function. It is an OPERATIONAL guard in
ordinary software on an ordinary computer: it has no performance level, it
sees only motion that goes through this gateway's typed routes, and it knows
only the shapes someone typed in. It does not see the pendant, a program
already running on the controller, another client on the robot network, or
anything that was moved in the cell after the zones were drawn. The fence,
the E-stop and the controller's own safety configuration remain the
protection; this stops honest mistakes from reaching the wire. See
docs/zones.md for the controller-side features that should be set as well.

HOW THE ARM IS MODELLED. Each link is one or more capsules (a segment with a
radius) fixed in that link's frame, placed by the same measured kinematic
chain the console draws from (fws/model.py). A capsule is the right primitive
here: the distance from a capsule to a convex shape is the distance from its
axis to the shape minus the radius, the signed distance from a point on the
axis to a convex shape is a convex function along the axis, and so the exact
minimum is found by a one-dimensional search -- no mesh library, no
dependency outside the standard library.

FAILING CLOSED. When zones are enabled and the check cannot be made -- no
fresh joint angles, no geometry for this arm, a straight-line path the solver
could not follow -- the answer is a refusal that says why. A zone that
protects only when everything else is working is a promise, not a guard.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import pathlib
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from . import end_effectors as ee_mod
from . import model as model_mod
from .model import Mat3, Vec3, mat_mul, mat_vec

NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}\Z")
#: What the name check took until it was held to the end of the text: the
#: same, with one line feed behind it (in Python `$` also matches there). A
#: zone that was stored under such a name is still loaded, so that it goes
#: on protecting the cell and can be deleted. A new one is refused.
STORED_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}\n?\Z")
SHAPES = ("box", "cylinder", "plane")
KINDS = ("keep_out", "keep_in")
SCOPES = ("arm", "tool")
STORE_VERSION = 1
MAX_ZONES = 64

# Past this distance a cheap lower bound stands in for the exact clearance:
# nothing 150 mm away decides a verdict, and the bound errs toward "closer".
_FAR_MM = 150.0
# Two path samples closer than this are treated as one place.
_RESOLVE_MM = 0.5
# While retreating out of a zone, look at least this often.
_RETREAT_STEP_MM = 5.0
# A chord under-reads the arc a point really travels. Segments are kept short
# enough (see _MAX_SEG_DEG) that this covers the difference.
_ARC_FACTOR = 1.05
_MAX_SEG_DEG = 10.0


class ZoneError(ValueError):
    """A refusal with a reason the caller can show a human."""


class Unverifiable(Exception):
    """The path could not be checked. Carries the reason; means REFUSE."""


# --------------------------------------------------------------- vectors
def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _scale(a: Vec3, s: float) -> Vec3:
    return (a[0] * s, a[1] * s, a[2] * s)


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _norm(a: Vec3) -> float:
    return math.sqrt(_dot(a, a))


def _lerp(a: Vec3, b: Vec3, t: float) -> Vec3:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t)


def _transpose(m: Mat3) -> Mat3:
    return tuple(tuple(m[j][i] for j in range(3)) for i in range(3))


def _vec3(label: str, v: Any) -> Vec3:
    try:
        out = tuple(float(x) for x in v)
    except (TypeError, ValueError) as e:
        raise ZoneError(f"{label} must be three numbers") from e
    if len(out) != 3 or not all(math.isfinite(x) for x in out):
        raise ZoneError(f"{label} must be three finite numbers")
    return out  # type: ignore[return-value]


# ------------------------------------------------------------------ zones
@dataclass
class Zone:
    """One shape in the robot base frame, millimetres and degrees.

    box       center, size (full extents x, y, z), yaw_deg about base Z
    cylinder  base (centre of the bottom face), radius, height; axis is Z
    plane     point, normal; the ALLOWED side is the one the normal points to

    kind      keep_out: stay outside the shape. keep_in: stay inside it
              (box and cylinder only). A plane is always a boundary.
    scope     arm: every moving link and the tool. tool: only the tool.
    """

    name: str
    shape: str
    kind: str = "keep_out"
    scope: str = "arm"
    enabled: bool = True
    note: str = ""
    margin_mm: float = 0.0
    ignore_links: tuple[str, ...] = ()
    center: Vec3 = (0.0, 0.0, 0.0)
    size: Vec3 = (0.0, 0.0, 0.0)
    yaw_deg: float = 0.0
    base: Vec3 = (0.0, 0.0, 0.0)
    radius: float = 0.0
    height: float = 0.0
    point: Vec3 = (0.0, 0.0, 0.0)
    normal: Vec3 = (0.0, 0.0, 1.0)
    updated_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "name": self.name, "shape": self.shape, "kind": self.kind,
            "scope": self.scope, "enabled": self.enabled, "note": self.note,
            "margin_mm": self.margin_mm,
            "ignore_links": list(self.ignore_links),
        }
        if self.shape == "box":
            d.update(center=list(self.center), size=list(self.size),
                     yaw_deg=self.yaw_deg)
        elif self.shape == "cylinder":
            d.update(base=list(self.base), radius=self.radius,
                     height=self.height)
        else:
            d.update(point=list(self.point), normal=list(self.normal))
        d["updated_at"] = self.updated_at
        return d

    @staticmethod
    def from_dict(d: dict[str, Any], *, stored: bool = False) -> Zone:
        """Build and validate. Every refusal names the field. `stored` is
        for a zone read back from the zone file: its name is held to the
        rule it was stored under (STORED_NAME_RE)."""
        if not isinstance(d, dict):
            raise ZoneError("a zone must be an object")
        name = str(d.get("name", ""))
        if not (STORED_NAME_RE if stored else NAME_RE).match(name):
            raise ZoneError(
                f"invalid zone name {name!r}: start with a letter, then "
                f"letters, digits, dot, dash or underscore, up to 64 "
                f"characters")
        shape = d.get("shape")
        if shape not in SHAPES:
            raise ZoneError(f"shape must be one of {', '.join(SHAPES)}")
        kind = d.get("kind", "keep_out")
        if kind not in KINDS:
            raise ZoneError(f"kind must be one of {', '.join(KINDS)}")
        scope = d.get("scope", "arm")
        if scope not in SCOPES:
            raise ZoneError(f"scope must be one of {', '.join(SCOPES)}")
        try:
            margin = float(d.get("margin_mm", 0.0))
        except (TypeError, ValueError) as e:
            raise ZoneError("margin_mm must be a number") from e
        if not 0.0 <= margin <= 1000.0:
            raise ZoneError("margin_mm must be between 0 and 1000")
        ignore = d.get("ignore_links", ()) or ()
        if (not isinstance(ignore, (list, tuple))
                or not all(isinstance(x, str) for x in ignore)):
            raise ZoneError("ignore_links must be a list of link names")
        unknown = [x for x in ignore if x not in LINK_NAMES]
        if unknown:
            raise ZoneError(
                f"unknown link(s) {unknown}; links are "
                f"{', '.join(LINK_NAMES)}")
        z = Zone(name=name, shape=shape, kind=kind, scope=scope,
                 enabled=bool(d.get("enabled", True)),
                 note=str(d.get("note", ""))[:500], margin_mm=margin,
                 ignore_links=tuple(ignore))
        if d.get("updated_at") is not None:
            with contextlib.suppress(TypeError, ValueError):
                z.updated_at = float(d["updated_at"])
        if shape == "box":
            z.center = _vec3("center", d.get("center"))
            z.size = _vec3("size", d.get("size"))
            if min(z.size) <= 0:
                raise ZoneError("size must be three positive lengths")
            try:
                z.yaw_deg = float(d.get("yaw_deg", 0.0))
            except (TypeError, ValueError) as e:
                raise ZoneError("yaw_deg must be a number") from e
            if not math.isfinite(z.yaw_deg):
                raise ZoneError("yaw_deg must be a finite number")
        elif shape == "cylinder":
            z.base = _vec3("base", d.get("base"))
            try:
                z.radius = float(d.get("radius"))
                z.height = float(d.get("height"))
            except (TypeError, ValueError) as e:
                raise ZoneError("radius and height must be numbers") from e
            if (not (z.radius > 0 and z.height > 0)
                    or not math.isfinite(z.radius + z.height)):
                raise ZoneError("radius and height must be positive")
        else:
            if kind != "keep_out":
                raise ZoneError(
                    "a plane is a boundary, not a volume: leave kind as "
                    "keep_out and point the normal at the allowed side")
            z.point = _vec3("point", d.get("point"))
            n = _vec3("normal", d.get("normal"))
            length = _norm(n)
            if length < 1e-9:
                raise ZoneError("normal must not be zero")
            z.normal = _scale(n, 1.0 / length)
        return z

    # -- signed distance of a POINT to the shape: negative inside --------
    def sdf(self, p: Vec3) -> float:
        if self.shape == "box":
            yaw = math.radians(self.yaw_deg)
            c, s = math.cos(yaw), math.sin(yaw)
            dx, dy = p[0] - self.center[0], p[1] - self.center[1]
            q = (abs(c * dx + s * dy) - self.size[0] / 2.0,
                 abs(-s * dx + c * dy) - self.size[1] / 2.0,
                 abs(p[2] - self.center[2]) - self.size[2] / 2.0)
            outside = math.sqrt(sum(max(v, 0.0) ** 2 for v in q))
            return outside + min(max(q), 0.0)
        if self.shape == "cylinder":
            dr = math.hypot(p[0] - self.base[0],
                            p[1] - self.base[1]) - self.radius
            dz = abs(p[2] - self.base[2] - self.height / 2.0) - self.height / 2.0
            outside = math.hypot(max(dr, 0.0), max(dz, 0.0))
            return outside + min(max(dr, dz), 0.0)
        # plane: distance on the allowed side is positive
        return _dot(_sub(p, self.point), self.normal)

    def clearance(self, a: Vec3, b: Vec3, r: float, *,
                  exact: bool = False) -> float:
        """Free distance between a capsule and this zone's limit, before any
        margin. Negative means the capsule is through the limit by that much.
        """
        if self.shape == "plane":
            return min(self.sdf(a), self.sdf(b)) - r
        if self.kind == "keep_in":
            # Both shapes are convex, so depth inside is concave along the
            # axis and the worst point is an end.
            return -max(self.sdf(a), self.sdf(b)) - r
        mid = _lerp(a, b, 0.5)
        half = _norm(_sub(b, a)) / 2.0
        bound = self.sdf(mid) - half
        if not exact and bound - r > _FAR_MM:
            return bound - r
        if half < 1e-6:
            return self.sdf(a) - r
        # Convex along the axis: golden-section search for the minimum.
        lo, hi = 0.0, 1.0
        g = 0.6180339887498949
        x1, x2 = hi - g * (hi - lo), lo + g * (hi - lo)
        f1, f2 = self.sdf(_lerp(a, b, x1)), self.sdf(_lerp(a, b, x2))
        for _ in range(28):
            if f1 < f2:
                hi, x2, f2 = x2, x1, f1
                x1 = hi - g * (hi - lo)
                f1 = self.sdf(_lerp(a, b, x1))
            else:
                lo, x1, f1 = x1, x2, f2
                x2 = lo + g * (hi - lo)
                f2 = self.sdf(_lerp(a, b, x2))
        return min(f1, f2, self.sdf(a), self.sdf(b)) - r


# ------------------------------------------------------------------- body
LINK_NAMES = ("shoulder", "upper_arm", "forearm", "wrist1", "wrist2",
              "wrist3", "tool")


@dataclass(frozen=True)
class LinkCapsule:
    """A capsule fixed in a link frame (frame 1..6 of fws.model.frames)."""

    frame: int
    a: Vec3
    b: Vec3
    r: float


@dataclass(frozen=True)
class Capsule:
    """A capsule in the base frame, belonging to a named link."""

    link: str
    a: Vec3
    b: Vec3
    r: float


# FR5: fitted to the vendor's own collision meshes (frcobot_description,
# Apache-2.0) in these link frames. Each radius is the largest distance from
# any mesh vertex to its capsule's axis, rounded up -- the capsules enclose
# the shell.
_FR5_BODY: tuple[LinkCapsule, ...] = (
    LinkCapsule(1, (0, 0, 140), (0, 0, 155), 88),
    LinkCapsule(2, (0, 0, 100), (0, 0, 160), 72),
    LinkCapsule(2, (-60, 0, 131), (-365, 0, 131), 72),
    LinkCapsule(2, (-425, 0, 100), (-425, 0, 160), 72),
    LinkCapsule(3, (0, 0, -5), (0, 0, 20), 75),
    LinkCapsule(3, (-50, 0, 8), (-340, 0, 8), 75),
    LinkCapsule(3, (-395, 0, -5), (-395, 0, 20), 60),
    LinkCapsule(4, (0, 0, 85), (0, 0, 110), 68),
    LinkCapsule(5, (0, 0, 85), (0, 0, 110), 68),
    LinkCapsule(6, (0, 0, 70), (0, 0, 80), 45),
)

# FR20: ESTIMATED. No licensed shell mesh is available for this arm, so
# these follow the measured chain (the joints are where the real joints are,
# the links have the real lengths) with housing radii and the sideways
# offset of the upper arm judged from the arm's proportions. They are padded
# (see Body.padding_mm) and must be compared against the real arm with a
# tape measure before they are trusted near an obstacle.
_FR20_BODY: tuple[LinkCapsule, ...] = (
    LinkCapsule(1, (0, 0, 215), (0, 0, 275), 105),
    LinkCapsule(1, (0, 105, 215), (0, -110, 215), 100),
    LinkCapsule(2, (0, 0, 110), (0, 0, 265), 98),
    LinkCapsule(2, (0, 0, 190), (-1000, 0, 190), 72),
    LinkCapsule(2, (-1000, 0, 110), (-1000, 0, 265), 88),
    LinkCapsule(3, (0, 0, 71), (0, 0, 110), 82),
    LinkCapsule(3, (0, 0, 16), (-716, 0, 16), 58),
    LinkCapsule(3, (-716, 0, -44), (-716, 0, 96), 66),
    LinkCapsule(4, (0, 0, 96), (0, 0, 226), 62),
    LinkCapsule(4, (0, 0, 166), (0, -70, 166), 60),
    LinkCapsule(5, (0, 0, 70), (0, 0, 196), 58),
    LinkCapsule(5, (0, 0, 138), (0, 62, 138), 56),
    LinkCapsule(6, (0, 0, 62), (0, 0, 120), 54),
)

#: The shapes made for each arm in model.BUILT_IN.
_BUILT_IN_BODY = {"fr5": _FR5_BODY, "fr20": _FR20_BODY}

_FRAME_LINK = {1: "shoulder", 2: "upper_arm", 3: "forearm", 4: "wrist1",
               5: "wrist2", 6: "wrist3"}

ESTIMATED_PADDING_MM = 30.0


@dataclass(frozen=True)
class Body:
    """The arm as capsules, for one robot model."""

    model: str
    provenance: str             # "fitted" | "estimated"
    note: str
    arm: model_mod.Arm | None
    links: tuple[LinkCapsule, ...] = ()
    padding_mm: float = 0.0
    tool_radius_mm: float = 60.0
    #: The mounted end effector's shape (fws/end_effectors.py). None: the
    #: tool is the one capsule from the flange to the tool point.
    tool_shape: ee_mod.ToolShape | None = None

    @property
    def can_follow_lines(self) -> bool:
        """True when a straight TCP line can be solved on this model."""
        return self.arm is not None

    def frames(self, joints: list[float]):
        assert self.arm is not None
        return model_mod.frames(self.arm, joints)

    def tool_offset(self, joints: list[float],
                    tcp: list[float] | None) -> Vec3 | None:
        """The tool's TCP in the flange frame, recovered from one telemetry
        frame (joints and the TCP they produced). No RPC, and it cannot
        disagree with what the controller is using right now."""
        if self.arm is None or not tcp or len(tcp) < 3:
            return None
        fr = self.frames(joints)
        flange = model_mod.flange_point(self.arm, fr)
        off = mat_vec(_transpose(fr[-1][0]), _sub(tuple(tcp[:3]), flange))
        return off if _norm(off) > 0.5 else None

    def capsules(self, joints: list[float],
                 tool_offset: Vec3 | None = None) -> list[Capsule]:
        pad = self.padding_mm
        fr = self.frames(joints)
        out: list[Capsule] = []
        for lc in self.links:
            r, p = fr[lc.frame]
            out.append(Capsule(_FRAME_LINK[lc.frame],
                               _add(p, mat_vec(r, lc.a)),
                               _add(p, mat_vec(r, lc.b)), lc.r + pad))
        flange = model_mod.flange_point(self.arm, fr)
        tip = (flange if tool_offset is None
               else _add(flange, mat_vec(fr[-1][0], tool_offset)))
        shape = self.tool_shape
        if shape is not None:
            rot = fr[-1][0]
            for a, b, r in shape.capsules:
                out.append(Capsule("tool", _add(flange, mat_vec(rot, a)),
                                   _add(flange, mat_vec(rot, b)), r))
            # The shape is the mounted record's. When the controller's
            # active tool point is not that record's, or the two cannot
            # be compared, the tool on the flange may be another one, so
            # the plain capsule to the live tool point is checked as well:
            # both, never neither.
            if shape.matches(tool_offset) is True:
                return out
        out.append(Capsule("tool", flange, tip, self.tool_radius_mm))
        return out

    def tool_drawing(self, joints: list[float]) -> list[dict[str, Any]]:
        """The mounted tool's pieces in the BASE frame, for drawing: a box
        as its eight corners, a capsule as its two ends and radius."""
        shape = self.tool_shape
        if shape is None or self.arm is None:
            return []
        fr = self.frames(joints)
        rot = fr[-1][0]
        flange = model_mod.flange_point(self.arm, fr)

        def base(p: Vec3) -> list[float]:
            return [round(v, 1) for v in _add(flange, mat_vec(rot, p))]

        out: list[dict[str, Any]] = []
        for p in shape.primitives:
            if p.type == "box":
                out.append({"type": "box", "label": p.label, "corners": [
                    base(c) for c in ee_mod.box_corners(p)]})
            else:
                out.append({"type": "capsule", "label": p.label,
                            "a": base(p.a), "b": base(p.b),
                            "radius": p.radius})
        return out

    def describe(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "provenance": self.provenance,
            "note": self.note,
            "padding_mm": self.padding_mm,
            "tool_radius_mm": self.tool_radius_mm,
            "tool_shape": None if self.tool_shape is None else {
                "end_effector": self.tool_shape.name,
                "frame": "flange",
                "shape": [p.as_dict() for p in self.tool_shape.primitives],
                "checked_as_capsules": [
                    {"a": [round(v, 1) for v in a],
                     "b": [round(v, 1) for v in b], "radius": round(r, 1)}
                    for a, b, r in self.tool_shape.capsules],
                "note": "the mounted end effector's shape replaces the "
                        "one capsule of tool_radius_mm while the "
                        "controller's active tool point is this record's",
            },
            "links": [{"frame": c.frame, "link": _FRAME_LINK[c.frame],
                       "a": list(c.a), "b": list(c.b), "radius": c.r}
                      for c in self.links],
            "link_names": list(LINK_NAMES),
        }


def reseated(links: tuple[LinkCapsule, ...], was: model_mod.Arm,
             now: model_mod.Arm) -> tuple[LinkCapsule, ...]:
    """The same capsules on a chain with other lengths.

    A capsule is drawn in a link frame, between that link's joint and the
    next one. When the next joint is somewhere else on `now` than on `was`,
    each end of the capsule keeps its place between the two joints: an end
    at the far joint moves with it, an end at the near joint stays, a tube
    in between stretches. Radii and sideways offsets are kept; they belong
    to the shell, which nothing here measures.
    """
    def to_next(arm: model_mod.Arm, frame: int) -> Vec3:
        return arm.chain[frame].xyz_mm if frame < 6 else arm.flange_mm

    def move(p: Vec3, old: Vec3, new: Vec3) -> Vec3:
        span = sum(c * c for c in old)
        if span == 0.0 or old == new:
            return p
        along = sum(a * b for a, b in zip(p, old, strict=True)) / span
        t = min(1.0, max(0.0, along))
        return tuple(a + t * (n - o)
                     for a, o, n in zip(p, old, new, strict=True))

    return tuple(
        LinkCapsule(c.frame,
                    move(c.a, to_next(was, c.frame), to_next(now, c.frame)),
                    move(c.b, to_next(was, c.frame), to_next(now, c.frame)),
                    c.r)
        for c in links)


#: An arm with no shapes of its own may be this much larger than the
#: biggest arm that has some, and still borrow them: the same size of
#: housing, and well inside what ESTIMATED_PADDING_MM covers.
BORROWED_SHAPES_OVERSIZE = 1.05


def _shapes_from(arm: model_mod.Arm) -> tuple[str, bool] | None:
    """Whose shapes stand in for an arm that has none of its own: the
    smallest built-in arm whose two wrist offsets are at least this arm's.

    The wrist offsets are how far apart the wrist joints sit, which is set
    by the size of the joint housings. So they are the one hint the fitted
    lengths give about what the shapes' radii stand for.

    Returns (that arm's id, False). An arm a little over the biggest
    built-in one (BORROWED_SHAPES_OVERSIZE) gets (the biggest one's id,
    True). One well over it gets None: shapes known to be too small are
    worse than none."""
    def wrist(a: model_mod.Arm) -> tuple[float, float]:
        return model_mod.lengths_of(a)[3:5]
    d4, d5 = wrist(arm)
    by_size = sorted(_BUILT_IN_BODY,
                     key=lambda aid: wrist(model_mod.BUILT_IN[aid]))
    for aid in by_size:
        own4, own5 = wrist(model_mod.BUILT_IN[aid])
        if (d4 <= own4 + model_mod.FIT_TOLERANCE_MM
                and d5 <= own5 + model_mod.FIT_TOLERANCE_MM):
            return aid, False
    own4, own5 = wrist(model_mod.BUILT_IN[by_size[-1]])
    if max(d4 / own4, d5 / own5) <= BORROWED_SHAPES_OVERSIZE:
        return by_size[-1], True
    return None


def body_for(model_string: str | None, *,
             padding_mm: float | None = None,
             tool_radius_mm: float = 60.0) -> Body | None:
    """The body matching a controller's model string, or None when this
    gateway has no geometry for it. None means zones cannot be checked.

    The FR5 has a shell fitted to the vendor's meshes and the FR20 an
    estimated one. Any other arm has only what its controller said, its
    joints and lengths (model.learn_arm), and borrows the shapes of one of
    those two, moved to its own joints (_shapes_from, reseated)."""
    arm = model_mod.arm_for(model_string)
    if arm is None:
        return None
    built_in = model_mod.BUILT_IN.get(arm.name)
    if arm.name == "fr5" and arm is built_in:
        return Body("fr5", "fitted",
                    "Capsules fitted around the vendor's collision meshes.",
                    arm, _FR5_BODY,
                    padding_mm=0.0 if padding_mm is None else padding_mm,
                    tool_radius_mm=tool_radius_mm)
    if built_in is not None and arm is not built_in:
        # The startup check found other link lengths on this controller
        # than on the arm the shapes were made for (model.learn_arm).
        return Body(arm.name, "estimated",
                    "ESTIMATED body: this controller's link lengths differ "
                    "from the arm these shapes were made for. The joints "
                    "and lengths are this controller's own; each shape was "
                    "moved to the joint it sits at, and its radius and "
                    "sideways offset are the other arm's. Padded by "
                    "default; compare with the real arm before relying on "
                    "it near an obstacle.",
                    arm, reseated(_BUILT_IN_BODY[arm.name], built_in, arm),
                    padding_mm=(ESTIMATED_PADDING_MM if padding_mm is None
                                else padding_mm),
                    tool_radius_mm=tool_radius_mm)
    if built_in is not None:
        return Body(arm.name, "estimated",
                    "ESTIMATED body: joint positions and link lengths are "
                    "measured, housing radii and the upper arm's sideways "
                    "offset are not. Padded by default; compare with the "
                    "real arm before relying on it near an obstacle.",
                    arm, _BUILT_IN_BODY[arm.name],
                    padding_mm=(ESTIMATED_PADDING_MM if padding_mm is None
                                else padding_mm),
                    tool_radius_mm=tool_radius_mm)
    # An arm fitted from its controller: joints and lengths, and no shell.
    borrowed = _shapes_from(arm)
    if borrowed is None:
        return None
    donor, oversize = borrowed
    return Body(arm.name, "estimated",
                f"ESTIMATED body: this arm has no shapes of its own. The "
                f"{donor.upper()}'s were moved to this arm's joints, which "
                f"are its controller's own; their radii and sideways "
                f"offsets are the {donor.upper()}'s"
                + (f", and this arm is slightly larger than the "
                   f"{donor.upper()}" if oversize else "")
                + ". Padded by default; compare with the real arm before "
                  "relying on it near an obstacle.",
                arm, reseated(_BUILT_IN_BODY[donor],
                              model_mod.BUILT_IN[donor], arm),
                padding_mm=(ESTIMATED_PADDING_MM if padding_mm is None
                            else padding_mm),
                tool_radius_mm=tool_radius_mm)


# ------------------------------------------------------------- evaluation
@dataclass
class ZoneReading:
    zone: str
    clearance_mm: float          # after the margins; negative = violation
    link: str | None             # the link that is closest / furthest in


def evaluate(zones: list[Zone], capsules: list[Capsule], *,
             margin_mm: float = 0.0, exact: bool = False
             ) -> list[ZoneReading]:
    """Clearance of the body to every enabled zone, worst link per zone."""
    out: list[ZoneReading] = []
    for z in zones:
        if not z.enabled:
            continue
        worst, worst_link = math.inf, None
        for cap in capsules:
            if z.scope == "tool" and cap.link != "tool":
                continue
            if cap.link in z.ignore_links:
                continue
            c = z.clearance(cap.a, cap.b, cap.r, exact=exact)
            if c < worst:
                worst, worst_link = c, cap.link
        if worst_link is None:
            continue
        out.append(ZoneReading(z.name, worst - margin_mm - z.margin_mm,
                               worst_link))
    return out


# ---------------------------------------------------------- path checking
@dataclass
class Verdict:
    """The answer to "may the arm make this move", with the evidence."""

    allowed: bool
    code: str                    # clear | retreat | enters_zone |
    #                              deeper_into_zone | unverifiable | no_zones
    reason: str = ""
    zone: str | None = None
    link: str | None = None
    at_fraction: float | None = None
    min_clearance_mm: float | None = None
    start_clearance_mm: float | None = None
    end_clearance_mm: float | None = None
    path: str = "joint"
    evaluations: int = 0
    revision: int | None = None
    readings: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        def r(v):
            return None if v is None or not math.isfinite(v) else round(v, 1)
        return {
            "allowed": self.allowed, "code": self.code,
            "reason": self.reason, "zone": self.zone, "link": self.link,
            "at_fraction": (None if self.at_fraction is None
                            else round(self.at_fraction, 3)),
            "min_clearance_mm": r(self.min_clearance_mm),
            "start_clearance_mm": r(self.start_clearance_mm),
            "end_clearance_mm": r(self.end_clearance_mm),
            "path": self.path, "evaluations": self.evaluations,
            "zones_revision": self.revision,
            "end_readings": self.readings,
            "layer": "gateway (operational, not a safety function)",
        }


def _wrap(d: float) -> float:
    return (d + 180.0) % 360.0 - 180.0


def _rot_log(r: Mat3) -> Vec3:
    """Rotation matrix -> rotation vector (axis * angle, radians)."""
    tr = max(-1.0, min(3.0, r[0][0] + r[1][1] + r[2][2]))
    angle = math.acos(max(-1.0, min(1.0, (tr - 1.0) / 2.0)))
    if angle < 1e-9:
        return (0.0, 0.0, 0.0)
    v = (r[2][1] - r[1][2], r[0][2] - r[2][0], r[1][0] - r[0][1])
    s = 2.0 * math.sin(angle)
    if abs(s) > 1e-6:
        return _scale(v, angle / s)
    # Near a half turn: recover the axis from the diagonal.
    axis = [math.sqrt(max(0.0, (r[i][i] + 1.0) / 2.0)) for i in range(3)]
    k = max(range(3), key=lambda i: axis[i])
    for i in range(3):
        if i != k and r[k][i] + r[i][k] < 0:
            axis[i] = -axis[i]
    return _scale((axis[0], axis[1], axis[2]), angle)


def _rot_exp(w: Vec3) -> Mat3:
    """Rotation vector -> rotation matrix (Rodrigues)."""
    angle = _norm(w)
    if angle < 1e-12:
        return ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    x, y, z = _scale(w, 1.0 / angle)
    c, s = math.cos(angle), math.sin(angle)
    t = 1.0 - c
    return ((c + x * x * t, x * y * t - z * s, x * z * t + y * s),
            (y * x * t + z * s, c + y * y * t, y * z * t - x * s),
            (z * x * t - y * s, z * y * t + x * s, c + z * z * t))


def _solve6(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting, 6x6."""
    n = len(b)
    m = [[*row, b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda i: abs(m[i][col]))
        if abs(m[piv][col]) < 1e-12:
            raise Unverifiable("the straight-line solver met a singular "
                               "configuration")
        m[col], m[piv] = m[piv], m[col]
        for row in range(col + 1, n):
            f = m[row][col] / m[col][col]
            for k in range(col, n + 1):
                m[row][k] -= f * m[col][k]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        x[i] = (m[i][n] - sum(m[i][k] * x[k]
                              for k in range(i + 1, n))) / m[i][i]
    return x


class PathChecker:
    """Checks moves against one set of zones with one body.

    Stateless apart from its inputs, so one is built per request from the
    store's current zones: a zone edited between two jogs is seen by the
    second.
    """

    # Pose units for the line solver: a radian of orientation error is
    # weighed like this many millimetres of position error.
    _ROT_SCALE_MM = 300.0

    def __init__(self, zones: list[Zone], body: Body, *,
                 margin_mm: float = 0.0, revision: int | None = None,
                 max_evaluations: int = 4000) -> None:
        self.zones = [z for z in zones if z.enabled]
        self.body = body
        self.margin_mm = margin_mm
        self.revision = revision
        self.max_evaluations = max_evaluations
        self._count = 0

    # -- one configuration -------------------------------------------------
    def at(self, joints: list[float], tool_offset: Vec3 | None = None, *,
           exact: bool = False) -> tuple[list[Capsule], list[ZoneReading]]:
        self._count += 1
        if self._count > self.max_evaluations:
            raise Unverifiable(
                f"the path needed more than {self.max_evaluations} body "
                f"evaluations to check; shorten the move")
        caps = self.body.capsules(joints, tool_offset)
        return caps, evaluate(self.zones, caps, margin_mm=self.margin_mm,
                              exact=exact)

    # -- straight TCP line, followed in joint space -------------------------
    def _pose(self, joints: list[float], tool_offset: Vec3 | None
              ) -> tuple[Vec3, Mat3]:
        fr = self.body.frames(joints)
        arm = self.body.arm
        assert arm is not None
        flange = model_mod.flange_point(arm, fr)
        tip = (flange if tool_offset is None
               else _add(flange, mat_vec(fr[-1][0], tool_offset)))
        return tip, fr[-1][0]

    def _pose_error(self, joints, tool_offset, p_goal, r_goal) -> list[float]:
        p, r = self._pose(joints, tool_offset)
        w = _rot_log(mat_mul(r_goal, _transpose(r)))
        e = _sub(p_goal, p)
        s = self._ROT_SCALE_MM
        return [e[0], e[1], e[2], w[0] * s, w[1] * s, w[2] * s]

    def _track(self, q: list[float], tool_offset, p_goal, r_goal
               ) -> list[float]:
        """Newton steps from q to the joints that reach the goal pose on the
        same branch. Raises Unverifiable if it does not get there."""
        q = list(q)
        h = 1e-3                                   # degrees
        for _ in range(12):
            e = self._pose_error(q, tool_offset, p_goal, r_goal)
            if max(abs(v) for v in e) < 0.02:
                return q
            cols = []
            for j in range(6):
                qj = list(q)
                qj[j] += h
                ej = self._pose_error(qj, tool_offset, p_goal, r_goal)
                cols.append([(e[i] - ej[i]) / h for i in range(6)])
            jac = [[cols[j][i] for j in range(6)] for i in range(6)]
            # Damped least squares: stays finite beside a singularity, where
            # the plain inverse would throw the wrist across the cell.
            jt = [[jac[j][i] for j in range(6)] for i in range(6)]
            a = [[sum(jt[i][k] * jac[k][j] for k in range(6))
                  + (1e-3 if i == j else 0.0) for j in range(6)]
                 for i in range(6)]
            rhs = [sum(jt[i][k] * e[k] for k in range(6)) for i in range(6)]
            dq = _solve6(a, rhs)
            biggest = max(abs(v) for v in dq)
            if biggest > 5.0:                      # one sample, small step
                dq = [v * 5.0 / biggest for v in dq]
            q = [q[i] + dq[i] for i in range(6)]
        raise Unverifiable(
            "the straight-line path could not be followed in joint space "
            "(near a singularity or out of reach), so it could not be "
            "checked against the zones")

    def _line_waypoints(self, start: list[float], target: list[float],
                        tool_offset) -> list[list[float]]:
        p0, r0 = self._pose(start, tool_offset)
        p1, r1 = self._pose(target, tool_offset)
        w = _rot_log(mat_mul(r1, _transpose(r0)))
        n = max(1, math.ceil(_norm(_sub(p1, p0)) / 10.0),
                math.ceil(math.degrees(_norm(w)) / 2.0))
        if n > 600:
            raise Unverifiable("the straight-line move is too long to check "
                               "in one request; split it")
        way = [list(start)]
        q = list(start)
        for i in range(1, n + 1):
            s = i / n
            q = self._track(q, tool_offset, _lerp(p0, p1, s),
                            mat_mul(_rot_exp(_scale(w, s)), r0))
            way.append(q)
        gap = max(abs(_wrap(a - b)) for a, b in zip(q, target, strict=True))
        if gap > 2.0:
            raise Unverifiable(
                f"following the straight line arrives {gap:.1f} deg away "
                f"from the controller's joint solution, so the controller "
                f"would take a different path from the one checked")
        way[-1] = list(target)
        return way

    # -- the verdict --------------------------------------------------------
    def check(self, start: list[float], target: list[float], *,
              path: str = "joint", tool_offset: Vec3 | None = None
              ) -> Verdict:
        """May the arm go from `start` to `target`?

        path "joint": every joint moves linearly (a joint jog, MoveJ).
        path "linear": the TCP travels a straight line (a Cartesian jog,
        MoveL). On a body with no chain a linear request is checked as a
        joint path and says so.
        """
        v = Verdict(allowed=True, code="clear", path=path,
                    revision=self.revision)
        if not self.zones:
            v.code = "no_zones"
            return v
        self._count = 0
        try:
            if path == "linear" and self.body.can_follow_lines:
                way = self._line_waypoints(start, target, tool_offset)
            else:
                if path == "linear":
                    v.path = "joint (this model has no chain to solve a line)"
                way = [list(start), list(target)]
            self._walk(way, tool_offset, v)
        except Unverifiable as e:
            v.allowed = False
            v.code = "unverifiable"
            v.reason = (f"blocked: {e}. Zones are defined, and a move that "
                        f"cannot be checked against them is refused.")
        v.evaluations = self._count
        return v

    def _walk(self, way: list[list[float]], tool_offset, v: Verdict) -> None:
        caps0, read0 = self.at(way[0], tool_offset)
        inside = {r.zone: r.clearance_mm for r in read0 if r.clearance_mm < 0}
        v.start_clearance_mm = min((r.clearance_mm for r in read0),
                                   default=math.inf)
        lowest = [v.start_clearance_mm]
        total = max(1, len(way) - 1)

        def free(readings: list[ZoneReading]) -> float:
            return min((r.clearance_mm for r in readings
                        if r.zone not in inside), default=math.inf)

        def judge(readings: list[ZoneReading], frac: float) -> bool:
            """Record this sample; False stops the walk with a refusal."""
            lowest[0] = min(lowest[0], *(r.clearance_mm for r in readings))
            for r in readings:
                if r.zone in inside:
                    if r.clearance_mm < inside[r.zone] - _RESOLVE_MM:
                        v.allowed, v.code = False, "deeper_into_zone"
                        v.zone, v.link, v.at_fraction = r.zone, r.link, frac
                        v.reason = (
                            f"blocked: the {r.link} is already inside zone "
                            f"'{r.zone}' by {-inside[r.zone]:.0f} mm and "
                            f"this move takes it further in. Move the "
                            f"other way to back out.")
                        return False
                elif r.clearance_mm < 0:
                    v.allowed, v.code = False, "enters_zone"
                    v.zone, v.link, v.at_fraction = r.zone, r.link, frac
                    v.reason = (
                        f"blocked: the {r.link} would enter zone "
                        f"'{r.zone}' ({-r.clearance_mm:.0f} mm past its "
                        f"limit, {frac * 100:.0f}% of the way through the "
                        f"move).")
                    return False
            return True

        def seg(qa, ca, ra, fa, qb, cb, rb, fb) -> bool:
            dq = max(abs(b - a) for a, b in zip(qa, qb, strict=True))
            d = _ARC_FACTOR * max(
                max(_norm(_sub(x.a, y.a)), _norm(_sub(x.b, y.b)))
                for x, y in zip(ca, cb, strict=True))
            fine_enough = dq <= _MAX_SEG_DEG and (
                not inside or d <= _RETREAT_STEP_MM)
            if fine_enough and free(ra) + free(rb) > d:
                return True       # nothing can be reached between a and b
            if d < _RESOLVE_MM and dq <= _MAX_SEG_DEG:
                return True
            qm = [(a + b) / 2.0 for a, b in zip(qa, qb, strict=True)]
            fm = (fa + fb) / 2.0
            cm, rm = self.at(qm, tool_offset)
            if not judge(rm, fm):
                return False
            return (seg(qa, ca, ra, fa, qm, cm, rm, fm)
                    and seg(qm, cm, rm, fm, qb, cb, rb, fb))

        # The start is where the arm IS: it is the baseline, never a refusal.
        prev = (way[0], caps0, read0, 0.0)
        for i in range(1, len(way)):
            frac = i / total
            caps, read = self.at(way[i], tool_offset)
            if not judge(read, frac):
                break
            if not seg(prev[0], prev[1], prev[2], prev[3],
                       way[i], caps, read, frac):
                break
            prev = (way[i], caps, read, frac)
        else:
            end = prev[2]
            v.end_clearance_mm = min((r.clearance_mm for r in end),
                                     default=math.inf)
            v.readings = [{"zone": r.zone, "link": r.link,
                           "clearance_mm": round(r.clearance_mm, 1)}
                          for r in end]
            if inside:
                v.code = "retreat"
        v.min_clearance_mm = lowest[0]

    def check_point(self, joints: list[float],
                    tool_offset: Vec3 | None = None) -> Verdict:
        """A single configuration, with no path: is the arm clear THERE?"""
        v = Verdict(allowed=True, code="clear", path="point",
                    revision=self.revision)
        if not self.zones:
            v.code = "no_zones"
            return v
        self._count = 0
        _, read = self.at(joints, tool_offset, exact=True)
        v.evaluations = self._count
        v.readings = [{"zone": r.zone, "link": r.link,
                       "clearance_mm": round(r.clearance_mm, 1)}
                      for r in read]
        v.min_clearance_mm = v.end_clearance_mm = min(
            (r.clearance_mm for r in read), default=math.inf)
        worst = min(read, key=lambda r: r.clearance_mm, default=None)
        if worst is not None and worst.clearance_mm < 0:
            v.allowed, v.code = False, "enters_zone"
            v.zone, v.link = worst.zone, worst.link
            v.reason = (f"the {worst.link} is inside zone '{worst.zone}' by "
                        f"{-worst.clearance_mm:.0f} mm at that pose")
        return v


# ------------------------------------------------------------------ store
class ZoneStore:
    """Zones on disk, in `server.data_dir`. Small, so read and written whole.

    `revision` goes up by one on every change. A verdict carries the revision
    it was checked against, so a record of "this move was allowed" also says
    under which set of zones.
    """

    def __init__(self, path: pathlib.Path) -> None:
        self.path = pathlib.Path(path)
        self._lock = threading.Lock()
        self._zones: dict[str, Zone] = {}
        self.revision = 0
        self.load_error: str | None = None
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text())
        except FileNotFoundError:
            return
        except (OSError, json.JSONDecodeError) as e:
            # A zone file that cannot be read is NOT "no zones": the cell had
            # protection and now the gateway cannot tell what it was. Motion
            # is refused until someone looks (see ZoneStore.blocked).
            self.load_error = str(e)[:200]
            return
        try:
            self.revision = int(raw.get("revision", 0))
            for entry in raw.get("zones", []):
                z = Zone.from_dict(entry, stored=True)
                self._zones[z.name] = z
        except (ZoneError, AttributeError, TypeError, ValueError) as e:
            self._zones.clear()
            self.load_error = f"invalid zone in file: {e}"[:200]

    @property
    def blocked(self) -> str | None:
        """Why motion must be refused outright, or None."""
        if self.load_error:
            return (f"the zone file {self.path} could not be read "
                    f"({self.load_error}). The cell's zones are unknown, so "
                    f"motion is refused. Repair or remove the file and "
                    f"restart the gateway.")
        return None

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": STORE_VERSION, "revision": self.revision,
                   "frame": "robot base", "units": "mm, degrees",
                   "zones": [z.as_dict() for z in self._zones.values()]}
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent),
                                   prefix=".zones-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(payload, fh, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def list(self) -> list[Zone]:
        with self._lock:
            return sorted(self._zones.values(), key=lambda z: z.name)

    def get(self, name: str) -> Zone:
        with self._lock:
            try:
                return self._zones[name]
            except KeyError:
                raise ZoneError(f"no zone named {name!r}") from None

    def put(self, zone: Zone) -> Zone:
        with self._lock:
            if self.load_error:
                raise ZoneError(self.blocked or "zone file unreadable")
            if zone.name not in self._zones and len(self._zones) >= MAX_ZONES:
                raise ZoneError(f"at most {MAX_ZONES} zones")
            zone.updated_at = time.time()
            self._zones[zone.name] = zone
            self.revision += 1
            self._save_locked()
        return zone

    def delete(self, name: str) -> None:
        with self._lock:
            if name not in self._zones:
                raise ZoneError(f"no zone named {name!r}")
            del self._zones[name]
            self.revision += 1
            self._save_locked()

    def health(self) -> dict[str, Any]:
        with self._lock:
            return {"count": len(self._zones),
                    "enabled": sum(1 for z in self._zones.values()
                                   if z.enabled),
                    "revision": self.revision, "file": str(self.path),
                    "load_error": self.load_error}
