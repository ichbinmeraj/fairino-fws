"""Painting: back-and-forth strokes over a flat face.

Three taught corners describe the face. A is where the first stroke starts,
B where it ends, C is where the last stroke starts (the corner next to A on
the other edge). The gun keeps the orientation it was taught with at A, and
the tool point travels exactly where the corners were taught, so the taught
height IS the gun distance.

WHERE THE GUN SWITCHES. Each stroke runs past both edges of the face by the
overtravel distance, and the gun is switched while the arm stands still at
the ends of that longer line, off the part. Valve and hose delay then only
cost paint in the air beside the part; they cannot leave a bare edge or a run
on it. Switching the gun at an exact point on a moving path needs the valve's
measured response time on this cell and is not written here.

SPEED IS PERCENT. Film build follows real tool speed, and this firmware's
mm/s mode has not been measured, so the stroke speed is the percentage the
controller takes. Time one stroke on the first dry run to know the mm/s.
"""
from __future__ import annotations

import math
from typing import Any

from .engine import (
    WARNING,
    Context,
    Expansion,
    Field,
    Template,
    TemplateError,
    check,
)

MAX_ROWS = 60
G_FRAME, G_FACE, G_PATTERN, G_SPRAY, G_RECIPE = (
    "Tool", "Face to paint", "Pattern", "Spray outputs",
    "Recipe (recorded with the job, not used for motion)")

FIELDS = (
    Field("tool", "Tool number", "integer", G_FRAME, default=1, min=0, max=14,
          help="The tool frame of the gun. It must be the active tool on "
               "the controller, and the corners must be taught with it."),
    Field("safe_pose", "Safe pose", "pose", G_FACE,
          help="Where the arm starts and ends, clear of the part. A stored "
               "pose."),
    Field("corner_a", "Corner A: start of the first stroke", "pose", G_FACE,
          help="Taught at spray distance. The gun keeps this orientation."),
    Field("corner_b", "Corner B: end of the first stroke", "pose", G_FACE),
    Field("corner_c", "Corner C: start of the last stroke", "pose", G_FACE,
          help="The corner next to A, on the opposite edge."),
    Field("fan_width_mm", "Fan width on the part", "number", G_PATTERN,
          unit="mm", default=200, min=20, max=600,
          help="Measured on a test spray at the taught distance."),
    Field("overlap_pct", "Overlap between strokes", "number", G_PATTERN,
          unit="%", default=50, min=0, max=90),
    Field("overtravel_mm", "Overtravel past each edge", "number", G_PATTERN,
          unit="mm", default=50, min=20, max=300,
          help="The gun switches out here, off the part."),
    Field("stroke_speed_pct", "Stroke speed", "number", G_PATTERN, unit="%",
          default=20, min=1, max=100),
    Field("travel_speed_pct", "Speed between strokes", "number", G_PATTERN,
          unit="%", default=20, min=1, max=100),
    Field("passes", "Coats", "integer", G_PATTERN, default=1, min=1, max=10),
    Field("flash_off_s", "Wait between coats", "integer", G_PATTERN,
          unit="s", default=0, min=0, max=3600),
    Field("spray_do", "Gun output (control box)", "integer", G_SPRAY,
          min=0, max=15,
          help="Must be listed in [safety] safe_outputs, so a stop closes "
               "the gun."),
    Field("air_do", "Atomising air output (control box)", "integer", G_SPRAY,
          min=0, max=15, required=False,
          help="Leave empty if the air is not switched by the robot."),
    Field("air_lead_ms", "Air on before the first stroke", "integer", G_SPRAY,
          unit="ms", default=300, min=0, max=5000),
    Field("gun_lead_ms", "Wait after gun on", "integer", G_SPRAY, unit="ms",
          default=100, min=0, max=2000,
          help="Time for the fan to form before the stroke starts."),
    Field("gun_lag_ms", "Wait after gun off", "integer", G_SPRAY, unit="ms",
          default=100, min=0, max=2000),
    Field("paint", "Paint", "text", G_RECIPE, required=False,
          recorded_only=True),
    Field("batch", "Batch", "text", G_RECIPE, required=False,
          recorded_only=True),
    Field("gun_distance_mm", "Gun distance", "number", G_RECIPE, unit="mm",
          min=50, max=600, required=False, recorded_only=True),
    Field("fluid_flow_ml_min", "Fluid flow", "number", G_RECIPE,
          unit="ml/min", min=0, max=5000, required=False, recorded_only=True),
    Field("atomising_air_bar", "Atomising air pressure", "number", G_RECIPE,
          unit="bar", min=0, max=10, required=False, recorded_only=True),
    Field("fan_air_bar", "Fan air pressure", "number", G_RECIPE, unit="bar",
          min=0, max=10, required=False, recorded_only=True),
    Field("target_dft_um", "Target dry film thickness", "number", G_RECIPE,
          unit="um", min=0, max=2000, required=False, recorded_only=True),
    Field("note", "Note", "text", G_RECIPE, required=False,
          recorded_only=True),
)
RECIPE = tuple(f.name for f in FIELDS if f.recorded_only)


def _sub(a: list[float], b: list[float]) -> list[float]:
    return [a[k] - b[k] for k in range(3)]


def expand(v: dict[str, Any], ctx: Context) -> Expansion:
    tool = v["tool"]
    safe, a, b, c = (v[k] for k in ("safe_pose", "corner_a", "corner_b",
                                    "corner_c"))
    checks: list[dict[str, Any]] = []
    for label, p in (("Safe pose", safe), ("Corner A", a), ("Corner B", b),
                     ("Corner C", c)):
        if p["tool"] is not None and p["tool"] != tool:
            raise TemplateError(
                f"{label} was taught with tool {p['tool']}, and the form "
                f"says tool {tool}. A pose only means the same place with "
                f"the tool it was taught with")
        if p["wobj"]:
            raise TemplateError(
                f"{label} was taught in work frame {p['wobj']}. This "
                f"template works in the base frame (frame 0) only")
    if safe["joints"] is None:
        raise TemplateError("Safe pose must be a stored pose, so the arm "
                            "returns to joints a person taught")

    pa, pb, pc = a["tcp"][:3], b["tcp"][:3], c["tcp"][:3]
    ori = a["tcp"][3:]
    u, w = _sub(pb, pa), _sub(pc, pa)
    length, width = math.hypot(*u), math.hypot(*w)
    if length < 10:
        raise TemplateError("Corners A and B are less than 10 mm apart: "
                            "that is not a stroke")
    uh = [x / length for x in u]
    one_row = width < 1.0
    if not one_row:
        cos = abs(sum(u[k] * w[k] for k in range(3))) / (length * width)
        off = 90 - math.degrees(math.acos(min(1.0, cos)))
        if off > 30:
            raise TemplateError(
                f"The edge A to C is {off:.0f} deg away from square to the "
                f"stroke A to B. Check which corner is which")
        if off > 10:
            checks.append(check("paint.square", False, (
                f"the edge A to C is {off:.0f} deg away from square to the "
                f"strokes, so the rows form a slanted patch"),
                severity=WARNING))
    for label, p in (("B", b), ("C", c)):
        turn = max(abs((p["tcp"][k] - a["tcp"][k] + 180) % 360 - 180)
                   for k in (3, 4, 5))
        if turn > 2:
            checks.append(check("paint.orientation", False, (
                f"corner {label} was taught with the gun turned "
                f"{turn:.0f} deg from corner A. The whole face is painted "
                f"with the orientation of corner A"), severity=WARNING))

    pitch_wanted = v["fan_width_mm"] * (1 - v["overlap_pct"] / 100)
    rows = 1 if one_row else math.ceil(width / pitch_wanted - 1e-9) + 1
    if rows > MAX_ROWS:
        raise TemplateError(
            f"{rows} strokes are needed for a {width:.0f} mm face at "
            f"{pitch_wanted:.0f} mm apart; the most is {MAX_ROWS}. Check "
            f"the fan width and the overlap")
    pitch = 0.0 if rows == 1 else width / (rows - 1)
    overlap = 100.0 if rows == 1 else 100 * (1 - pitch / v["fan_width_mm"])
    if not one_row and not 30 <= overlap <= 70:
        checks.append(check("paint.overlap", False, (
            f"the strokes overlap by {overlap:.0f} percent of the fan. "
            f"About 50 percent gives an even film; much less leaves "
            f"stripes, much more builds runs"), severity=WARNING))

    over = v["overtravel_mm"]
    spray = {"op": "set_do", "where": "box", "id": v["spray_do"],
             "role": "spray"}
    air = None if v["air_do"] is None else {
        "op": "set_do", "where": "box", "id": v["air_do"],
        "role": "atomising_air"}
    if air and air["id"] == spray["id"]:
        raise TemplateError("The gun and the atomising air are on the same "
                            "output")
    home = {"op": "move_j", "pose": safe["tcp"], "joints": safe["joints"],
            "speed_pct": v["travel_speed_pct"], "label": "safe pose"}

    coat: list[dict[str, Any]] = []
    if air:
        coat += [{**air, "value": 1, "label": "atomising air on"},
                 {"op": "wait_ms", "ms": v["air_lead_ms"]}]
    for r in range(rows):
        t = 0.0 if rows == 1 else r / (rows - 1)
        start = [pa[k] + w[k] * t - uh[k] * over for k in range(3)]
        end = [pa[k] + w[k] * t + uh[k] * (length + over) for k in range(3)]
        if r % 2:
            start, end = end, start
        coat.append({"op": "move_j" if r == 0 else "move_l",
                     "pose": [*start, *ori],
                     "speed_pct": v["travel_speed_pct"],
                     "label": f"stroke {r + 1} of {rows}: lead-in"})
        coat += [{**spray, "value": 1, "label": "gun on"},
                 {"op": "wait_ms", "ms": v["gun_lead_ms"]},
                 {"op": "move_l", "pose": [*end, *ori],
                  "speed_pct": v["stroke_speed_pct"],
                  "label": f"stroke {r + 1}"},
                 {**spray, "value": 0, "label": "gun off"},
                 {"op": "wait_ms", "ms": v["gun_lag_ms"]}]
    if air:
        coat.append({**air, "value": 0, "label": "atomising air off"})
    coat.append(home)
    if v["passes"] > 1 and v["flash_off_s"]:
        coat.append({"op": "wait_ms", "ms": v["flash_off_s"] * 1000,
                     "not_after_last": True, "label": "flash-off"})

    steps: list[dict[str, Any]] = [
        {"op": "comment", "text": f"paint rows: {rows} strokes, "
                                  f"{v['passes']} coat(s)"},
        {**spray, "value": 0, "label": "start with the gun closed"},
    ]
    if air:
        steps.append({**air, "value": 0})
    steps.append(home)
    if v["passes"] > 1:
        steps.append({"op": "repeat", "count": v["passes"], "label": "coats",
                      "steps": coat})
    else:
        steps += coat

    stroke = length + 2 * over
    facts = {
        "strokes": rows,
        "stroke_pitch_mm": round(pitch, 1),
        "overlap_pct": round(overlap, 1),
        "face_mm": [round(length, 1), round(width, 1)],
        "stroke_length_mm": round(stroke, 1),
        "sprayed_path_mm_per_coat": round(stroke * rows, 0),
        "paint_past_the_edges_pct": round(100 * 2 * over / stroke, 0),
        "coats": v["passes"],
        "gun_switches": "at standstill, in the overtravel off the part",
        "speed": "percent of the controller's speed, not mm/s",
    }
    return Expansion(steps=steps, tool=tool, wobj=0, facts=facts,
                     checks=checks,
                     record={k: v[k] for k in RECIPE if v[k] is not None})


TEMPLATE = Template(
    id="paint_rows", title="Painting: strokes over a flat face", version=1,
    job_type="paint", summary=(
        "Back-and-forth strokes over a flat face, from three taught "
        "corners. The gun switches off the part, past each edge."),
    fields=FIELDS, expand=expand,
    before_first_run=(
        "Run a dry run first (gun not switched, 10 percent speed) with a "
        "person at the stop button, and watch the whole path.",
        "Time one stroke on the dry run: speed is percent, and film "
        "thickness follows real mm/s.",
        "Check that a stop closes the gun on this cell: press stop with "
        "the gun output on, booth empty.",
        "Booth ventilation and door interlocks are not known to this "
        "program. They must be wired, not assumed.",
    ))
