"""Pick and place with a gripper or suction cup on one output.

Two taught poses, pick and place. The arm comes in above each one by the
clearance, goes straight down, switches the gripper, waits, and goes straight
up. "Above" is base-frame Z, so this assumes the arm stands upright on its
base.

WHAT TELLS IT A PART IS THERE. Nothing, unless an input says so. With a
grip-confirm input the program stops at the pick if the signal does not come.
Without one it carries an empty gripper to the place position and reports
nothing, and the form says so as a warning.

Only a gripper switched by one digital output is written. A servo gripper
(MoveGripper) has not been measured on a real gripper here.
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

G_TOOL, G_PLACES, G_MOTION, G_GRIP, G_SIGNALS, G_CYCLE = (
    "Tool", "Positions", "Motion", "Gripper", "Signals", "Cycle")

FIELDS = (
    Field("tool", "Tool number", "integer", G_TOOL, default=1, min=0, max=14,
          help="The tool frame of the gripper. It must be the active tool "
               "on the controller, and the poses must be taught with it."),
    Field("safe_pose", "Safe pose", "pose", G_PLACES,
          help="Where the arm starts and ends. A stored pose."),
    Field("pick", "Pick pose", "pose", G_PLACES,
          help="Gripper around the part, taught with the part in place."),
    Field("place", "Place pose", "pose", G_PLACES),
    Field("clearance_mm", "Clearance above pick and place", "number",
          G_MOTION, unit="mm", default=100, min=20, max=500),
    Field("travel_speed_pct", "Travel speed", "number", G_MOTION, unit="%",
          default=20, min=1, max=100),
    Field("approach_speed_pct", "Speed down to and up from the part",
          "number", G_MOTION, unit="%", default=10, min=1, max=100),
    Field("gripper_where", "Gripper output is on", "choice", G_GRIP,
          default="box", choices=("box", "tool")),
    Field("gripper_do", "Gripper output", "integer", G_GRIP, min=0, max=15),
    Field("gripper_kind", "Kind", "choice", G_GRIP, default="gripper",
          choices=("gripper", "vacuum")),
    Field("grip_value", "Output value that grips", "integer", G_GRIP,
          default=1, min=0, max=1),
    Field("grip_wait_ms", "Wait after gripping", "integer", G_GRIP,
          unit="ms", default=300, min=0, max=10000),
    Field("release_wait_ms", "Wait after releasing", "integer", G_GRIP,
          unit="ms", default=300, min=0, max=10000),
    Field("grip_ok_where", "Grip-confirm input is on", "choice", G_SIGNALS,
          default="box", choices=("box", "tool")),
    Field("grip_ok_di", "Grip-confirm input", "integer", G_SIGNALS, min=0,
          max=15, required=False,
          help="Leave empty if the gripper has no sensor. The program then "
               "cannot tell an empty gripper."),
    Field("grip_ok_value", "Value that means gripped", "integer", G_SIGNALS,
          default=1, min=0, max=1),
    Field("grip_ok_timeout_ms", "Stop if not gripped within", "integer",
          G_SIGNALS, unit="ms", default=2000, min=100, max=60000),
    Field("part_ready_di", "Part-ready input (control box)", "integer",
          G_SIGNALS, min=0, max=15, required=False,
          help="Wait for this before each pick. Leave empty to pick "
               "without waiting."),
    Field("part_ready_value", "Value that means ready", "integer", G_SIGNALS,
          default=1, min=0, max=1),
    Field("part_ready_timeout_s", "Stop if no part within", "integer",
          G_SIGNALS, unit="s", default=30, min=1, max=600),
    Field("cycles", "Number of cycles", "integer", G_CYCLE, default=1, min=1,
          max=10000),
)


def expand(v: dict[str, Any], ctx: Context) -> Expansion:
    tool = v["tool"]
    safe, pick, place = v["safe_pose"], v["pick"], v["place"]
    for label, p in (("Safe pose", safe), ("Pick pose", pick),
                     ("Place pose", place)):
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
    limit = 15 if v["gripper_where"] == "box" else 1
    if v["gripper_do"] > limit:
        raise TemplateError(f"The tool flange has outputs 0 and 1 only; "
                            f"output {v['gripper_do']} does not exist there")
    if v["grip_ok_di"] is not None and v["grip_ok_where"] == "tool" \
            and v["grip_ok_di"] > 1:
        raise TemplateError(f"The tool flange has inputs 0 and 1 only; "
                            f"input {v['grip_ok_di']} does not exist there")
    apart = math.dist(pick["tcp"][:3], place["tcp"][:3])
    if apart < 1:
        raise TemplateError("Pick and place are the same position")

    checks: list[dict[str, Any]] = []
    if v["grip_ok_di"] is None:
        checks.append(check("pick_place.no_grip_confirm", False, (
            "no grip-confirm input: the program cannot tell an empty "
            "gripper, a missed pick or a dropped part"), severity=WARNING))
    if v["cycles"] > 1 and v["part_ready_di"] is None:
        checks.append(check("pick_place.no_part_ready", False, (
            f"{v['cycles']} cycles and no part-ready input: after the "
            f"first part the pick position is empty unless something "
            f"refills it in time, and nothing tells the program"),
            severity=WARNING))

    up = v["clearance_mm"]
    above_pick = [pick["tcp"][0], pick["tcp"][1], pick["tcp"][2] + up,
                  *pick["tcp"][3:]]
    above_place = [place["tcp"][0], place["tcp"][1], place["tcp"][2] + up,
                   *place["tcp"][3:]]
    fast, slow = v["travel_speed_pct"], v["approach_speed_pct"]
    grip = {"op": "set_do", "where": v["gripper_where"],
            "id": v["gripper_do"], "role": v["gripper_kind"]}
    on, off = v["grip_value"], 1 - v["grip_value"]
    home = {"op": "move_j", "pose": safe["tcp"], "joints": safe["joints"],
            "speed_pct": fast, "label": "safe pose"}

    cycle: list[dict[str, Any]] = []
    if v["part_ready_di"] is not None:
        cycle.append({"op": "wait_di", "where": "box",
                      "id": v["part_ready_di"],
                      "value": v["part_ready_value"],
                      "timeout_ms": v["part_ready_timeout_s"] * 1000,
                      "label": "wait for a part, stop if none comes"})
    cycle += [
        {"op": "move_j", "pose": above_pick, "speed_pct": fast,
         "label": "above pick"},
        {"op": "move_l", "pose": pick["tcp"], "speed_pct": slow,
         "label": "down to the part"},
        {**grip, "value": on, "label": "grip"},
        {"op": "wait_ms", "ms": v["grip_wait_ms"]},
    ]
    if v["grip_ok_di"] is not None:
        cycle.append({"op": "wait_di", "where": v["grip_ok_where"],
                      "id": v["grip_ok_di"], "value": v["grip_ok_value"],
                      "timeout_ms": v["grip_ok_timeout_ms"],
                      "label": "gripped? stop here if not"})
    cycle += [
        {"op": "move_l", "pose": above_pick, "speed_pct": slow,
         "label": "lift"},
        {"op": "move_j", "pose": above_place, "speed_pct": fast,
         "label": "above place"},
        {"op": "move_l", "pose": place["tcp"], "speed_pct": slow,
         "label": "down to place"},
        {**grip, "value": off, "label": "release"},
        {"op": "wait_ms", "ms": v["release_wait_ms"]},
        {"op": "move_l", "pose": above_place, "speed_pct": slow,
         "label": "retreat"},
    ]

    steps: list[dict[str, Any]] = [
        {"op": "comment", "text": f"pick and place, {v['cycles']} cycle(s)"},
        home,
        {**grip, "value": off, "label": "start open, at the safe pose"},
        {"op": "wait_ms", "ms": v["release_wait_ms"]},
    ]
    if v["cycles"] > 1:
        steps.append({"op": "repeat", "count": v["cycles"],
                      "label": "cycles", "steps": cycle})
    else:
        steps += cycle
    steps.append(home)

    facts = {
        "cycles": v["cycles"],
        "pick_to_place_mm": round(apart, 1),
        "clearance_mm": up,
        "grip_confirmed_by": ("nothing" if v["grip_ok_di"] is None else
                              f"{v['grip_ok_where']} input {v['grip_ok_di']}"),
        "part_lost_on_the_way": "not detected",
        "speed": "percent of the controller's speed, not mm/s",
    }
    return Expansion(steps=steps, tool=tool, wobj=0, facts=facts,
                     checks=checks, record={})


TEMPLATE = Template(
    id="pick_place", title="Pick and place", version=1, job_type="handling",
    summary=("Take a part from one taught pose to another with a gripper "
             "or suction cup on one output, for a number of cycles."),
    fields=FIELDS, expand=expand,
    before_first_run=(
        "Run a first cycle at low speed without a part, with a person at "
        "the stop button.",
        "Set the payload for the gripper with and without the part before "
        "running with a part: a wrong payload weakens collision detection.",
        "Decide what a stop should do with a held part. If the gripper "
        "output is in the safe outputs, a stop opens it.",
        "The joint move between the two clearance points is not checked "
        "against anything in the cell.",
    ))
