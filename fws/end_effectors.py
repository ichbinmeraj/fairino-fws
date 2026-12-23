"""An end effector as one record: what is bolted to the flange, whole.

WHY. One physical tool used to be described in five places: its tool point
(cell tools), its weight (cell payloads), its signals and open/close (the
gripper section of io.json), its size for the zone check (one
`tool_radius_mm` for the whole cell) and, with a force sensor, the sensor's
own payload and reference frame. Nothing tied them together, so changing the
tool meant five edits and five chances to leave one stale. A payload left
over from the last tool is the classic cause of an arm that sags or faults.

WHAT THE RECORD IS. An entry in the `end_effectors` section of the cell
model (fws/cell.py):

    tool          name of its tool point in the cell model's tools
    payload       name of its mass and centre of gravity in payloads
    shape         a few capsules and boxes in the FLANGE frame, used by the
                  zone check and drawn in the 3D view
    signals       names from the signal map that belong to this tool
    actions       named lists of signal writes: open, close, on, off, ...
    force_sensor  optional: the mass below the sensor and the frame its
                  readings use

The tool point and the payload stay where they are, in their own sections,
because that is where they are taught, compared with the controller and
written to it. The record points at them; it does not keep a second copy
that could go stale.

WHAT THIS MODULE IS. The shape arithmetic and the record's checks, with no
web framework and no controller in it. The routes are in
fws/end_effectors_api.py, the zone check that uses the shape in
fws/zones.py.

A BOX IS CHECKED AS CAPSULES THAT ENCLOSE IT. The zone check works on
capsules (fws/zones.py says why). A box is cut into slabs along its middle
dimension, each slab wrapped in one capsule along the box's longest side.
The capsules always contain the whole box and reach past it, most at the
two ends of the long side; `cover_overshoot_mm` says by how much, so the
error is always toward "closer to the zone" and is a number a person can
read.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from . import setup_math as sm

Vec3 = tuple[float, float, float]

MAX_PRIMITIVES = 8
#: A tool this far from the flange is a typing mistake, not a tool.
MAX_REACH_MM = 2000.0
MAX_RADIUS_MM = 500.0
#: The most slabs one box is cut into.
MAX_SLABS = 6
#: The tool point may sit this far outside the shape before the record says
#: so: a finger tip or a spray fan's working point often does, a little.
TCP_OUTSIDE_NOTE_MM = 15.0
#: The live tool offset and the mounted record's may differ by this much
#: and still be the same tool.
SAME_TOOL_MM = 2.0

ACTION_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}\Z")
MAX_ACTIONS = 12
MAX_WRITES = 8
MAX_SIGNALS = 32


class EndEffectorError(ValueError):
    """A refusal with a reason the caller can show a person."""


# ------------------------------------------------------------------ shape
@dataclass(frozen=True)
class Primitive:
    """One piece of a tool, in the flange frame, millimetres and degrees.

    capsule  a, b (the ends of its axis) and radius
    box      center, size (full extents x, y, z) and rpy_deg, the box's
             turn in the flange frame (same angle convention as a pose)
    """

    type: str
    a: Vec3 = (0.0, 0.0, 0.0)
    b: Vec3 = (0.0, 0.0, 0.0)
    radius: float = 0.0
    center: Vec3 = (0.0, 0.0, 0.0)
    size: Vec3 = (0.0, 0.0, 0.0)
    rpy_deg: Vec3 = (0.0, 0.0, 0.0)
    label: str = ""

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": self.type}
        if self.type == "capsule":
            out.update(a=list(self.a), b=list(self.b), radius=self.radius)
        else:
            out.update(center=list(self.center), size=list(self.size),
                       rpy_deg=list(self.rpy_deg))
        if self.label:
            out["label"] = self.label
        return out


def _vec3(label: str, v: Any, *, limit: float = MAX_REACH_MM) -> Vec3:
    try:
        out = tuple(float(x) for x in v)
    except (TypeError, ValueError) as e:
        raise EndEffectorError(f"{label} must be three numbers") from e
    if len(out) != 3 or not all(math.isfinite(x) for x in out):
        raise EndEffectorError(f"{label} must be three finite numbers")
    if any(abs(x) > limit for x in out):
        raise EndEffectorError(
            f"{label} is more than {limit:g} from the flange; check the "
            f"units (mm)")
    return out  # type: ignore[return-value]


def parse_shape(raw: Any) -> list[Primitive]:
    """Check a shape as it arrives and return its pieces. An empty or
    missing shape is no shape: the zone check then falls back to the one
    capsule from the flange to the tool point."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise EndEffectorError("shape must be a list of capsules and boxes")
    if len(raw) > MAX_PRIMITIVES:
        raise EndEffectorError(
            f"a shape has at most {MAX_PRIMITIVES} pieces; {len(raw)} given")
    out: list[Primitive] = []
    for i, item in enumerate(raw):
        where = f"shape[{i}]"
        if not isinstance(item, dict):
            raise EndEffectorError(f"{where} must be an object")
        kind = item.get("type")
        label = str(item.get("label") or "")[:60]
        if kind == "capsule":
            try:
                radius = float(item.get("radius"))  # type: ignore[arg-type]
            except (TypeError, ValueError) as e:
                raise EndEffectorError(
                    f"{where}: a capsule needs a radius") from e
            if not math.isfinite(radius) or not 0 < radius <= MAX_RADIUS_MM:
                raise EndEffectorError(
                    f"{where}: radius must be above 0 and at most "
                    f"{MAX_RADIUS_MM:g} mm")
            out.append(Primitive(
                "capsule", a=_vec3(f"{where}.a", item.get("a")),
                b=_vec3(f"{where}.b", item.get("b")), radius=radius,
                label=label))
        elif kind == "box":
            size = _vec3(f"{where}.size", item.get("size"))
            if any(s <= 0 for s in size):
                raise EndEffectorError(
                    f"{where}: every side of a box must be above 0")
            out.append(Primitive(
                "box", center=_vec3(f"{where}.center", item.get("center")),
                size=size,
                rpy_deg=_vec3(f"{where}.rpy_deg",
                              item.get("rpy_deg") or (0.0, 0.0, 0.0),
                              limit=360.0),
                label=label))
        else:
            raise EndEffectorError(
                f"{where}: type must be 'capsule' or 'box', not {kind!r}")
    return out


def _box_frame(p: Primitive) -> tuple[list[list[float]], Vec3]:
    return sm.rot_from_euler(*p.rpy_deg), p.center


def _at(rot: list[list[float]], origin: Vec3, v: Vec3) -> Vec3:
    return (origin[0] + rot[0][0] * v[0] + rot[0][1] * v[1] + rot[0][2] * v[2],
            origin[1] + rot[1][0] * v[0] + rot[1][1] * v[1] + rot[1][2] * v[2],
            origin[2] + rot[2][0] * v[0] + rot[2][1] * v[1] + rot[2][2] * v[2])


def box_corners(p: Primitive) -> list[Vec3]:
    """The eight corners of a box, in the flange frame. Corner i has its
    x, y, z side chosen by bits 0, 1, 2 of i."""
    rot, origin = _box_frame(p)
    hx, hy, hz = (s / 2.0 for s in p.size)
    return [_at(rot, origin, (hx if i & 1 else -hx,
                              hy if i & 2 else -hy,
                              hz if i & 4 else -hz))
            for i in range(8)]


def box_cover(p: Primitive) -> list[tuple[Vec3, Vec3, float]]:
    """Capsules that contain a box: (a, b, radius) in the flange frame.

    The axes run along the longest side from face to face. The box is cut
    into slabs along its middle side so that each slab's cross-section is
    as near square as MAX_SLABS allows, and each capsule's radius is half
    that cross-section's diagonal. Every point of the box is then within
    one capsule; the capsules reach past the box by `cover_overshoot_mm`.
    """
    rot, origin = _box_frame(p)
    order = sorted(range(3), key=lambda i: p.size[i], reverse=True)
    long_i, mid_i, short_i = order
    long_s, mid_s, short_s = (p.size[i] for i in order)
    slabs = max(1, min(MAX_SLABS, math.ceil(mid_s / short_s - 1e-9)))
    width = mid_s / slabs
    radius = math.hypot(width, short_s) / 2.0
    out = []
    for k in range(slabs):
        offset = -mid_s / 2.0 + width * (k + 0.5)
        ends = []
        for sign in (-1.0, 1.0):
            v = [0.0, 0.0, 0.0]
            v[long_i] = sign * long_s / 2.0
            v[mid_i] = offset
            v[short_i] = 0.0
            ends.append(_at(rot, origin, (v[0], v[1], v[2])))
        out.append((ends[0], ends[1], radius))
    return out


def cover_overshoot_mm(p: Primitive) -> float:
    """How far the capsules of box_cover reach past the box at most: the
    radius, at the middle of each end face of the long side."""
    return box_cover(p)[0][2] if p.type == "box" else 0.0


def shape_capsules(shape: list[Primitive]) -> list[tuple[Vec3, Vec3, float]]:
    """The whole shape as capsules in the flange frame, for the zone
    check."""
    out: list[tuple[Vec3, Vec3, float]] = []
    for p in shape:
        if p.type == "capsule":
            out.append((p.a, p.b, p.radius))
        else:
            out.extend(box_cover(p))
    return out


def _segment_distance(p: Vec3, a: Vec3, b: Vec3) -> float:
    ab = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    ap = (p[0] - a[0], p[1] - a[1], p[2] - a[2])
    den = ab[0] ** 2 + ab[1] ** 2 + ab[2] ** 2
    t = 0.0 if den < 1e-12 else max(0.0, min(1.0, (
        ap[0] * ab[0] + ap[1] * ab[1] + ap[2] * ab[2]) / den))
    return math.dist(p, (a[0] + ab[0] * t, a[1] + ab[1] * t,
                         a[2] + ab[2] * t))


def outside_by_mm(shape: list[Primitive], point: Vec3) -> float:
    """How far a point in the flange frame lies outside what the zone check
    covers. 0 when it is inside."""
    caps = shape_capsules(shape)
    if not caps:
        return 0.0
    return max(0.0, min(_segment_distance(point, a, b) - r
                        for a, b, r in caps))


def shape_notes(shape: list[Primitive], tcp: Any) -> list[str]:
    """What a person should know about a shape before trusting it."""
    notes: list[str] = []
    if not shape:
        return notes
    over = max((cover_overshoot_mm(p) for p in shape), default=0.0)
    if over > 0:
        notes.append(
            f"a box is checked as capsules that enclose it; they reach up "
            f"to {over:.0f} mm past the box at the ends of its long side")
    try:
        tip = (float(tcp[0]), float(tcp[1]), float(tcp[2]))
    except (TypeError, ValueError, IndexError):
        return notes
    gap = outside_by_mm(shape, tip)
    if gap > TCP_OUTSIDE_NOTE_MM:
        notes.append(
            f"the tool point lies {gap:.0f} mm outside the shape. The zone "
            f"check covers the shape, not the tool point: add a piece that "
            f"reaches the tip if the tool is solid out to there")
    return notes


# ---------------------------------------------------------------- actions
def parse_actions(raw: Any) -> dict[str, list[dict[str, Any]]]:
    """Named lists of signal writes: {"close": [{"signal": ..., "value":
    ...}]}. The signals are checked against the map by the caller, which
    has the map."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise EndEffectorError("actions must be an object of named lists")
    if len(raw) > MAX_ACTIONS:
        raise EndEffectorError(f"at most {MAX_ACTIONS} actions")
    out: dict[str, list[dict[str, Any]]] = {}
    for name, writes in raw.items():
        if not isinstance(name, str) or not ACTION_RE.match(name):
            raise EndEffectorError(
                f"action name {name!r}: lower-case letters, digits and "
                f"underscore, starting with a letter, up to 32 characters")
        if not isinstance(writes, list) or not writes:
            raise EndEffectorError(
                f"action {name!r} needs a list of signal writes")
        if len(writes) > MAX_WRITES:
            raise EndEffectorError(
                f"action {name!r}: at most {MAX_WRITES} writes")
        steps = []
        for w in writes:
            if (not isinstance(w, dict) or not isinstance(w.get("signal"), str)
                    or isinstance(w.get("value"), bool)
                    or not isinstance(w.get("value"), (int, float))
                    or not math.isfinite(w["value"])):
                raise EndEffectorError(
                    f"action {name!r}: each write is "
                    f'{{"signal": name, "value": number}}')
            steps.append({"signal": w["signal"], "value": float(w["value"])})
        out[name] = steps
    return out


def parse_signals(raw: Any) -> list[str]:
    if raw is None:
        return []
    if (not isinstance(raw, list) or len(raw) > MAX_SIGNALS
            or not all(isinstance(s, str) and s for s in raw)):
        raise EndEffectorError(
            f"signals must be a list of at most {MAX_SIGNALS} signal names")
    seen: list[str] = []
    for s in raw:
        if s not in seen:
            seen.append(s)
    return seen


# ------------------------------------------------------------ force sensor
def parse_force_sensor(raw: Any) -> dict[str, Any] | None:
    """The force sensor's own settings for this tool.

    payload_kg / payload_cog_mm  what hangs BELOW the sensor, in the
                                 sensor frame. Not the arm's payload: a
                                 part mounted above the sensor is carried
                                 by the arm and not seen by the sensor.
    reference                    "tool" or "base": the frame readings and
                                 force-control axes use (FT_SetRCS).
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise EndEffectorError("force_sensor must be an object")
    out: dict[str, Any] = {}
    if raw.get("payload_kg") is not None:
        try:
            mass = float(raw["payload_kg"])
        except (TypeError, ValueError) as e:
            raise EndEffectorError(
                "force_sensor.payload_kg must be a number") from e
        if not math.isfinite(mass) or not 0 <= mass <= 50:
            raise EndEffectorError(
                "force_sensor.payload_kg must be between 0 and 50")
        out["payload_kg"] = mass
        cog = raw.get("payload_cog_mm")
        out["payload_cog_mm"] = (None if cog is None else list(_vec3(
            "force_sensor.payload_cog_mm", cog, limit=1000.0)))
    elif raw.get("payload_cog_mm") is not None:
        raise EndEffectorError(
            "force_sensor.payload_cog_mm needs payload_kg with it")
    ref = raw.get("reference")
    if ref is not None:
        if ref not in ("tool", "base"):
            raise EndEffectorError(
                "force_sensor.reference must be 'tool' or 'base'")
        out["reference"] = ref
    if raw.get("note"):
        out["note"] = str(raw["note"])[:300]
    if not any(k in out for k in ("payload_kg", "reference")):
        raise EndEffectorError(
            "force_sensor needs payload_kg, reference or both. Leave it "
            "out for a tool with no force sensor")
    return out


# ------------------------------------------------------- for the zone check
@dataclass(frozen=True)
class ToolShape:
    """The mounted end effector's shape, as the zone check wants it."""

    name: str
    capsules: tuple[tuple[Vec3, Vec3, float], ...]
    primitives: tuple[Primitive, ...]
    #: The record's tool point in the flange frame, to tell whether the
    #: controller's active tool is this one. None when the record has none.
    tcp: Vec3 | None = None

    def matches(self, live_offset: Vec3 | None) -> bool | None:
        """Whether the tool offset recovered from live telemetry is this
        tool's. None when there is nothing to compare with."""
        if self.tcp is None:
            return None
        live = live_offset or (0.0, 0.0, 0.0)
        return math.dist(live, self.tcp) <= SAME_TOOL_MM


def tool_shape(name: str, entry: dict[str, Any],
               tool_entry: dict[str, Any] | None) -> ToolShape | None:
    """A stored record as a ToolShape. None when it has no shape, or its
    stored shape no longer passes the checks (the zone check then uses its
    plain capsule, which is what it did before there were shapes)."""
    try:
        prims = parse_shape(entry.get("shape"))
    except EndEffectorError:
        return None
    if not prims:
        return None
    tcp: Vec3 | None = None
    try:
        off = (tool_entry or {}).get("offset") or []
        tcp = (float(off[0]), float(off[1]), float(off[2]))
    except (TypeError, ValueError, IndexError):
        tcp = None
    return ToolShape(name, tuple(shape_capsules(prims)), tuple(prims), tcp)
