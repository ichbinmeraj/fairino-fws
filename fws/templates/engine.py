"""Program templates: a form in, a checked Lua program out.

A template is a list of typed fields and one function that turns the filled
fields into a flat PLAN -- a list of plain steps (move, output, wait, repeat).
Everything after that is shared: one set of checks, one Lua writer. So a new
job type is a new list of fields and a new `expand`, and it cannot skip a
check or write a call this firmware does not take.

Nobody types Lua into a template, and that is the point. A person, a script or
a language model fills in numbers and pose names; the only Lua that reaches
the controller is the Lua written here. `build_plan` takes a plan directly,
for a caller that has no template for its job but still wants the checks.

NOTHING HERE MOVES THE ARM. Building asks the controller four read-only
questions (inverse kinematics, forward kinematics for the joint moves it
wrote, soft limits, active tool) and sends no motion and no output.
Uploading is a separate route with its own lease, and running stays where
it always was: /execution/run, with its own gate.

WHAT THE CHECKS DO NOT PROVE is in every result (`not_proven`), because a
green list reads as more than it is. The path check follows straight lines
between targets and joint moves only at their ends; it knows the joint limits
and the floor and nothing else in the cell.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .. import lua_text
from ..driver import RobotError
from ..lua_lint import ERROR as LINT_ERROR
from ..lua_lint import counts_checked_against, lint_text
from ..pathcheck import validate as validate_path
from ..poses import TOOL_NUMBERS, WOBJ_NUMBERS, PoseError
from ..protocol.lua_firmware import LUA_FIRMWARE
from . import lua as lua_writer

ERROR, WARNING, INFO = "error", "warning", "info"

# An output with one of these roles keeps doing harm while the arm stands
# still, so a stop has to switch it. The stop routine only knows the outputs
# named in [safety] safe_outputs.
PROCESS_ROLES = frozenset({"spray", "atomising_air", "paint_valve", "sander",
                           "blast", "dispense"})
HOLDING_ROLES = frozenset({"gripper", "vacuum"})
ROLES = PROCESS_ROLES | HOLDING_ROLES | {"signal", ""}

MAX_STEPS = 600
MAX_REPEAT = 100_000
MAX_PROGRAM_BYTES = 512 * 1024
# Each reach check is one RPC on the controller's single command channel.
IK_BUDGET = 200
SAMPLE_MM = 50.0
# Two solutions this far apart on one joint, a sample apart on a straight
# line, mean the arm changes configuration on the way.
FLIP_DEG = 45.0
DRY_RUN_SPEED_PCT = 10.0
MAX_WAIT_MS = 3_600_000
# Spraying on a spot for longer than this is a run on the part.
LONG_STANDSTILL_MS = 2000

NOT_PROVEN = [
    "that the cell is clear, or that nothing stands between two checked "
    "points other than the floor height and the joint limits",
    "the path of a joint move between its ends",
    "that an output does what its role says: the wiring is taken from the "
    "form",
    "that an output went off: firmware v3.8.5.1 has no output readback",
    "process quality: film thickness, grip force and cycle time need a "
    "supervised first run",
]


class TemplateError(ValueError):
    """A refusal with a reason a person can act on."""


# --------------------------------------------------------------- fields
@dataclass(frozen=True)
class Field:
    """One line of the form. `kind` is number, integer, bool, choice, text
    or pose. A pose is the name of a stored pose, or {"tcp": [6 numbers]}."""

    name: str
    label: str
    kind: str = "number"
    group: str = "General"
    unit: str = ""
    default: Any = None
    min: float | None = None
    max: float | None = None
    choices: tuple[str, ...] = ()
    required: bool = True
    recorded_only: bool = False
    help: str = ""

    def schema(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name, "label": self.label, "kind": self.kind,
            "group": self.group, "required": self.required,
        }
        for key in ("unit", "help"):
            if getattr(self, key):
                out[key] = getattr(self, key)
        for key in ("default", "min", "max"):
            if getattr(self, key) is not None:
                out[key] = getattr(self, key)
        if self.choices:
            out["choices"] = list(self.choices)
        if self.recorded_only:
            out["recorded_only"] = True
        return out


@dataclass
class Expansion:
    """What a template makes of its fields."""

    steps: list[dict[str, Any]]
    tool: int = 0
    wobj: int = 0
    facts: dict[str, Any] = field(default_factory=dict)
    checks: list[dict[str, Any]] = field(default_factory=list)
    record: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Template:
    id: str
    title: str
    version: int
    job_type: str
    summary: str
    fields: tuple[Field, ...]
    expand: Callable[[dict[str, Any], Context], Expansion]
    before_first_run: tuple[str, ...] = ()

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id, "title": self.title, "version": self.version,
            "job_type": self.job_type, "summary": self.summary,
            "fields": [f.schema() for f in self.fields],
            "before_first_run": list(self.before_first_run),
        }


@dataclass
class Context:
    """What a build may ask. `driver` answers IK, limits and the active
    tool; `settings` is the gateway's; `poses` resolves pose names."""

    driver: Any
    settings: Any
    poses: Any = None
    software: str | None = None
    ik_budget: int = IK_BUDGET


def check(name: str, ok: bool, text: str, *, severity: str | None = None,
          step: int | None = None) -> dict[str, Any]:
    """One line of the check list. A check that did not pass is an `error`
    (no program is written) or a `warning` (a person decides)."""
    if severity is None:
        severity = INFO if ok else ERROR
    return {"name": name, "ok": ok, "severity": severity, "step": step,
            "text": text}


# ------------------------------------------------------- reading the form
def _number(f: Field, value: Any) -> float | int:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise TemplateError(f"{f.label}: needs a number")
    try:
        v = float(value)
    except (ValueError, OverflowError):   # text that is no number; a whole
        # number no double holds, which a client can write with 400 digits
        raise TemplateError(f"{f.label}: needs a number") from None
    if not math.isfinite(v):
        raise TemplateError(f"{f.label}: needs a number")
    if f.kind == "integer":
        if v != int(v):
            raise TemplateError(f"{f.label}: needs a whole number")
        v = int(v)
    unit = f" {f.unit}" if f.unit else ""
    if f.min is not None and v < f.min:
        raise TemplateError(f"{f.label}: {v:g}{unit} is below the minimum "
                            f"{f.min:g}{unit}")
    if f.max is not None and v > f.max:
        raise TemplateError(f"{f.label}: {v:g}{unit} is above the maximum "
                            f"{f.max:g}{unit}")
    return v


def _six(label: str, values: Any) -> list[float]:
    if not isinstance(values, list | tuple) or len(values) != 6:
        raise TemplateError(f"{label}: needs six numbers")
    out = []
    for v in values:
        number = None
        if isinstance(v, int | float) and not isinstance(v, bool):
            try:
                number = float(v)
            except OverflowError:         # a whole number no double holds
                number = None
        if number is None or not math.isfinite(number):
            raise TemplateError(f"{label}: needs six numbers")
        out.append(number)
    return out


#: What a pose given as numbers may carry under each key: what a stored
#: pose may, so one pose is as good written one way as the other.
POSE_NUMBERS = {"tool": TOOL_NUMBERS, "wobj": WOBJ_NUMBERS}


def _number_of(label: str, key: str, value: Any) -> int:
    """The tool or the frame number of a pose that is given as numbers: 1,
    1.0, "1" and true (as 1) are read as they always were.

    int() would cut 1.5 to 1, and it raises on NaN, an infinity and text
    that is no number. Nothing that reads a form catches what int() raises,
    so each of those would be answered 500."""
    number = None
    whole = isinstance(value, float) and value.is_integer()
    if isinstance(value, int) or whole:          # a bool is one: true is 1
        number = int(value)
    elif isinstance(value, str):
        try:
            number = int(value)
        except ValueError:
            number = None
    if number is None:
        raise TemplateError(f"{label}: its {key} needs a whole number")
    first, last = POSE_NUMBERS[key]
    if not first <= number <= last:
        raise TemplateError(
            f"{label}: its {key} must be {first} to {last}")
    return number


def resolve_pose(label: str, value: Any, poses: Any) -> dict[str, Any]:
    """A stored pose by name, or explicit numbers. A stored pose carries the
    joints it was taught with; explicit numbers are solved later."""
    if isinstance(value, str):
        if poses is None:
            raise TemplateError(f"{label}: no pose store to look up "
                                f"{value!r} in")
        try:
            p = poses.get(value)
        except PoseError as e:
            raise TemplateError(f"{label}: {e}") from e
        return {"name": p.name, "tcp": list(p.tcp), "joints": list(p.joints),
                "tool": p.tool, "wobj": p.wobj}
    if isinstance(value, dict) and "tcp" in value:
        out: dict[str, Any] = {"name": str(value.get("name", ""))[:64],
                               "tcp": _six(label, value["tcp"]),
                               "joints": None, "tool": None, "wobj": None}
        if value.get("joints") is not None:
            out["joints"] = _six(f"{label} joints", value["joints"])
        for key in ("tool", "wobj"):
            if value.get(key) is not None:
                out[key] = _number_of(label, key, value[key])
        return out
    raise TemplateError(f"{label}: give the name of a stored pose, or "
                        f'{{"tcp": [x, y, z, rx, ry, rz]}}')


def read_form(template: Template, params: dict[str, Any], poses: Any
              ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Every field checked against its own limits. All problems are
    reported, not only the first: a form shows them next to each field."""
    if not isinstance(params, dict):
        raise TemplateError("params must be an object of field values")
    known = {f.name for f in template.fields}
    problems = [check(f"field.{k}", False,
                      f"{k!r} is not a field of this template")
                for k in params if k not in known]
    out: dict[str, Any] = {}
    for f in template.fields:
        value = params.get(f.name, f.default)
        if value is None or value == "":
            if f.required:
                problems.append(check(f"field.{f.name}", False,
                                      f"{f.label}: is required"))
            out[f.name] = None
            continue
        try:
            if f.kind in ("number", "integer"):
                out[f.name] = _number(f, value)
            elif f.kind == "bool":
                if not isinstance(value, bool):
                    raise TemplateError(f"{f.label}: needs true or false")
                out[f.name] = value
            elif f.kind == "choice":
                if str(value) not in f.choices:
                    raise TemplateError(
                        f"{f.label}: must be one of {', '.join(f.choices)}")
                out[f.name] = str(value)
            elif f.kind == "pose":
                out[f.name] = resolve_pose(f.label, value, poses)
            else:
                text = str(value)
                if len(text) > 200:
                    raise TemplateError(f"{f.label}: at most 200 characters")
                out[f.name] = text
        except TemplateError as e:
            problems.append(check(f"field.{f.name}", False, str(e)))
            out[f.name] = None
    return out, problems


# ------------------------------------------------------- reading the plan
def _req_int(step: dict, key: str, lo: int, hi: int, i: int) -> int:
    v = step.get(key)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise TemplateError(f"step {i}: {key} must be a whole number "
                            f"{lo} to {hi}")
    return v


def _clean_step(step: Any, i: int, depth: int) -> dict[str, Any]:
    if not isinstance(step, dict) or "op" not in step:
        raise TemplateError(f"step {i}: needs an op")
    op = step["op"]
    label = lua_text.one_line(step.get("label", ""))[:80]
    if op in ("move_j", "move_l"):
        speed = step.get("speed_pct")
        if isinstance(speed, bool) or not isinstance(speed, int | float) \
                or not 0 < speed <= 100:
            raise TemplateError(f"step {i}: speed_pct must be above 0, up "
                                f"to 100")
        out = {"op": op, "pose": _six(f"step {i} pose", step.get("pose")),
               "speed_pct": float(speed), "label": label, "joints": None,
               "blend_mm": -1.0}
        if step.get("joints") is not None:
            if op != "move_j":
                raise TemplateError(f"step {i}: only a joint move may carry "
                                    f"taught joints")
            out["joints"] = _six(f"step {i} joints", step["joints"])
        blend = step.get("blend_mm", -1)
        if blend != -1:
            if op != "move_l" or isinstance(blend, bool) \
                    or not isinstance(blend, int | float) \
                    or not 0 <= blend <= 1000:
                raise TemplateError(f"step {i}: blend_mm is for straight "
                                    f"moves, -1 (stop at the point) or 0 to "
                                    f"1000")
            out["blend_mm"] = float(blend)
        return out
    if op == "set_do":
        where = step.get("where", "box")
        if where not in ("box", "tool"):
            raise TemplateError(f"step {i}: where must be box or tool")
        role = str(step.get("role", ""))
        if role not in ROLES:
            raise TemplateError(f"step {i}: unknown role {role!r}; use one "
                                f"of {', '.join(sorted(r for r in ROLES if r))}")
        return {"op": op, "where": where,
                "id": _req_int(step, "id", 0, 15 if where == "box" else 1, i),
                "value": _req_int(step, "value", 0, 1, i),
                "role": role, "label": label}
    if op == "wait_ms":
        return {"op": op, "ms": _req_int(step, "ms", 0, MAX_WAIT_MS, i),
                "not_after_last": bool(step.get("not_after_last", False)),
                "label": label}
    if op == "wait_di":
        where = step.get("where", "box")
        if where not in ("box", "tool"):
            raise TemplateError(f"step {i}: where must be box or tool")
        if step.get("on_timeout", "stop") != "stop":
            raise TemplateError(f"step {i}: on_timeout can only be stop. A "
                                f"program that carries on without its signal "
                                f"is not written here")
        return {"op": op, "where": where,
                "id": _req_int(step, "id", 0, 15 if where == "box" else 1, i),
                "value": _req_int(step, "value", 0, 1, i),
                "timeout_ms": _req_int(step, "timeout_ms", 1, 600_000, i),
                "label": label}
    if op == "repeat":
        if depth:
            raise TemplateError(f"step {i}: a repeat inside a repeat is not "
                                f"supported")
        body = step.get("steps")
        if not isinstance(body, list) or not body:
            raise TemplateError(f"step {i}: repeat needs steps")
        return {"op": op, "count": _req_int(step, "count", 1, MAX_REPEAT, i),
                "label": label,
                "steps": [_clean_step(s, i, depth + 1) for s in body]}
    if op == "comment":
        return {"op": op,
                "text": lua_text.one_line(step.get("text", ""))[:120]}
    raise TemplateError(f"step {i}: unknown op {op!r}")


def clean_plan(steps: Any) -> list[dict[str, Any]]:
    """The plan with every step checked and nothing else kept. Raises on the
    first malformed step: a plan is machine-written, so one bad step means
    the writer is wrong."""
    if not isinstance(steps, list) or not steps:
        raise TemplateError("the plan has no steps")
    out = [_clean_step(s, i, 0) for i, s in enumerate(steps, 1)]
    if sum(1 for _ in walk(out)) > MAX_STEPS:
        raise TemplateError(f"the plan has more than {MAX_STEPS} steps")
    return out


def walk(steps: list[dict[str, Any]]):
    """Every step once, in program order, with its top-level number and
    whether it sits inside a repeat."""
    for i, s in enumerate(steps, 1):
        if s["op"] == "repeat":
            for inner in s["steps"]:
                yield i, inner, True
        else:
            yield i, s, False


# -------------------------------------------------------------- the checks
def _firmware(ctx: Context) -> str | None:
    """The controller's robot software, asked for once a build and kept in
    the build's context. None when the controller did not give it."""
    if ctx.software:
        return ctx.software
    try:
        ctx.software = str(ctx.driver.version().software)
    except (RobotError, OSError, ValueError, TypeError):
        return None
    return ctx.software


def _firmware_key(software: str) -> str | None:
    """`V3.8.5.1`, `v3.8.5.1` and `3.8.5.1` are one firmware."""
    m = re.search(r"\d+(?:\.\d+)+", software)
    return f"v{m.group(0)}" if m else None


def check_firmware(ctx: Context, functions: set[str]) -> list[dict[str, Any]]:
    """Every function the program calls, against what was measured on this
    firmware. Unknown is a warning and absent is an error: they are not the
    same thing."""
    software = _firmware(ctx)
    if software is None:
        return [check("firmware", False, (
            "the controller did not give its software version, so the Lua "
            "functions used could not be compared with what that firmware "
            "takes"), severity=WARNING)]
    table = LUA_FIRMWARE.get(_firmware_key(software) or "")
    if table is None:
        return [check("firmware", False, (
            f"the Lua functions used ({', '.join(sorted(functions))}) are "
            f"not measured on firmware {software}; measured: "
            f"{', '.join(sorted(LUA_FIRMWARE)) or 'none'}. Upload this to "
            f"that controller and read the compiler's answer before a first "
            f"run"), severity=WARNING)]
    out = []
    for name in sorted(functions):
        entry = table.get(name)
        if entry is None:
            out.append(check("firmware", False, (
                f"{name} was never measured on firmware {software}"),
                severity=WARNING))
        elif not entry.present:
            out.append(check("firmware", False, (
                f"{name} does not exist on firmware {software}")))
        elif entry.status == "wrong_arity":
            out.append(check("firmware", False, (
                f"{name} exists on firmware {software}, but not with the "
                f"documented number of arguments")))
    if not out:
        out.append(check("firmware", True, (
            f"every function used ({', '.join(sorted(functions))}) compiles "
            f"on firmware {software}")))
    return out


def check_outputs(steps: list[dict[str, Any]], settings: Any, dry_run: bool
                  ) -> list[dict[str, Any]]:
    """A process output is only written if a stop will switch it off."""
    out: list[dict[str, Any]] = []
    safe = {int(o.index): float(o.safe_value)
            for o in settings.safety.safe_outputs if o.kind == "digital"}
    roles: dict[tuple[str, int], str] = {}
    last: dict[tuple[str, int], int] = {}
    live: dict[tuple[str, int], int] = {}
    for i, s, _ in walk(steps):
        if s["op"] == "wait_ms" and s["ms"] > LONG_STANDSTILL_MS:
            on = [k for k, v in live.items()
                  if roles[k] in ("spray", "blast", "dispense", "sander")
                  and v != safe.get(k[1], 0)]
            if on and not dry_run:
                out.append(check("outputs.standstill", False, (
                    f"step {i} waits {s['ms']} ms with the "
                    f"{roles[on[0]]} output on and the arm standing still"),
                    severity=WARNING, step=i))
        if s["op"] != "set_do":
            continue
        key = (s["where"], s["id"])
        role = s["role"]
        if key in roles and roles[key] != role:
            out.append(check("outputs.one_role", False, (
                f"{s['where']} output {s['id']} is used as {roles[key]} and "
                f"as {role}. One output, one job"), step=i))
        roles.setdefault(key, role)
        last[key] = s["value"]
        live[key] = s["value"]
    for (where, idx), role in sorted(roles.items()):
        name = f"{where} output {idx} ({role or 'no role'})"
        if role in PROCESS_ROLES:
            if dry_run:
                out.append(check("outputs.dry_run", True, (
                    f"dry run: {name} is not switched; its lines are "
                    f"written as comments")))
                continue
            if where != "box" or idx not in safe:
                out.append(check("outputs.stop_switches_it_off", False, (
                    f"{name} is not in [safety] safe_outputs, so a stop in "
                    f"the middle of the program would leave it on. Add it "
                    f"there (control-box outputs only), or build a dry run")))
                continue
            if last[(where, idx)] != safe[idx]:
                out.append(check("outputs.ends_safe", False, (
                    f"the program ends with {name} at {last[(where, idx)]}, "
                    f"and its safe value is {safe[idx]:g}")))
                continue
            out.append(check("outputs.stop_switches_it_off", True, (
                f"{name} is in the stop routine's safe outputs and the "
                f"program ends with it at its safe value")))
        elif role in HOLDING_ROLES and where == "box" and idx in safe:
            out.append(check("outputs.stop_releases_part", False, (
                f"{name} is in [safety] safe_outputs, so every stop drives "
                f"it to {safe[idx]:g}. If that value opens the gripper, a "
                f"stop drops the part"), severity=WARNING))
    return out


def _active(driver: Any, method: str) -> int | None:
    try:
        return int(driver._call(method, 0)[1])
    except (RobotError, OSError, IndexError, TypeError, ValueError):
        return None


def check_frames(ctx: Context, tool: int, wobj: int) -> list[dict[str, Any]]:
    """The controller solves reach for the tool that is active on it now. A
    plan for another tool would be checked against the wrong arm."""
    out = []
    if wobj != 0:
        out.append(check("frames.base_only", False, (
            f"the plan is in work frame {wobj}. The reach check solves in "
            f"the base frame only, so a plan in a work frame cannot be "
            f"checked yet. Use frame 0")))
    active = _active(ctx.driver, "GetActualTCPNum")
    if active is None:
        out.append(check("frames.active_tool", False, (
            f"the controller did not say which tool is active, so it is not "
            f"known whether reach was solved for tool {tool}"),
            severity=WARNING))
    elif active != tool:
        out.append(check("frames.active_tool", False, (
            f"the plan uses tool {tool}, and tool {active} is active on the "
            f"controller. Reach would be solved for the wrong tool point. "
            f"Activate tool {tool} or change the plan")))
    else:
        out.append(check("frames.active_tool", True, (
            f"tool {tool} is the active tool on the controller")))
    return out


class _Reach:
    """Inverse kinematics with a cache and a budget, so the same pose is
    asked once and a long program cannot hold the command channel."""

    def __init__(self, driver: Any, budget: int) -> None:
        self.driver = driver
        self.budget = budget
        self.asked = 0
        self.cache: dict[tuple[float, ...], list[float] | Exception] = {}

    def solve(self, pose: list[float]) -> list[float]:
        key = tuple(round(v, 3) for v in pose)
        if key not in self.cache:
            if self.asked >= self.budget:
                raise TemplateError("reach check budget used up")
            self.asked += 1
            try:
                self.cache[key] = [round(float(v), 4) for v in
                                   self.driver.inverse_kin(list(key))]
            except RobotError as e:
                self.cache[key] = e
        hit = self.cache[key]
        if isinstance(hit, Exception):
            raise hit
        return hit


def check_reach(steps: list[dict[str, Any]], ctx: Context
                ) -> list[dict[str, Any]]:
    """Solve every target, and points along every straight move. Fills in
    `joints` on each move, which the Lua needs."""
    out: list[dict[str, Any]] = []
    moves = [(i, s) for i, s, _ in walk(steps)
             if s["op"] in ("move_j", "move_l")]
    if not moves:
        return [check("reach", False, "the plan has no moves",
                      severity=WARNING)]
    if moves[0][1]["op"] != "move_j":
        out.append(check("reach.first_move", False, (
            "the first move must be a joint move: it starts from wherever "
            "the arm was left, and a straight line from an unknown place is "
            "not a path anyone chose"), step=moves[0][0]))
    try:
        limits = ctx.driver.joint_limits()
    except (RobotError, OSError) as e:
        return [*out, check("reach", False, (
            f"reach was not checked: the controller did not give its joint "
            f"limits ({e})"))]
    margin = ctx.settings.limits.limit_margin_deg
    floor = ctx.settings.limits.z_floor_mm
    reach = _Reach(ctx.driver, ctx.ik_budget)

    # Targets first, then spend what is left of the budget along the lines.
    lines = []
    prev = None
    for i, s in moves:
        if s["op"] == "move_l" and prev is not None:
            lines.append((i, prev, s))
        prev = s
    solve_needed = len({tuple(round(v, 3) for v in s["pose"])
                        for _, s in moves if s["joints"] is None})
    spare = max(0, ctx.ik_budget - solve_needed)
    total_mm = sum(math.dist(a["pose"][:3], b["pose"][:3])
                   for _, a, b in lines)
    spacing = SAMPLE_MM
    if total_mm / spacing > spare:
        spacing = total_mm / max(spare, 1)

    def judge(pose: list[float], joints: list[float], what: str, i: int
              ) -> bool:
        good = True
        for k, (lo, hi) in enumerate(limits):
            if not lo + margin <= joints[k] <= hi - margin:
                out.append(check("reach.joint_limit", False, (
                    f"step {i}, {what}: joint {k + 1} would be "
                    f"{joints[k]:.1f} deg, outside {lo + margin:.1f} to "
                    f"{hi - margin:.1f}"), step=i))
                good = False
        if floor is not None and pose[2] < floor:
            out.append(check("reach.floor", False, (
                f"step {i}, {what}: height {pose[2]:.1f} mm is below the "
                f"floor at {floor:.1f} mm"), step=i))
            good = False
        return good

    failed: set[int] = set()
    try:
        for i, s in moves:
            if s["joints"] is not None:
                if not judge(s["pose"], s["joints"], "taught pose", i):
                    failed.add(i)
                continue
            try:
                s["joints"] = reach.solve(s["pose"])
            except RobotError as e:
                out.append(check("reach.target", False, (
                    f"step {i}: the target "
                    f"{[round(v, 1) for v in s['pose'][:3]]} cannot be "
                    f"reached ({e})"), step=i))
                failed.add(i)
                continue
            if not judge(s["pose"], s["joints"], "target", i):
                failed.add(i)
        sampled = 0
        for i, a, b in lines:
            if i in failed or a["joints"] is None or b["joints"] is None:
                continue
            length = math.dist(a["pose"][:3], b["pose"][:3])
            n = max(1, math.ceil(length / spacing))
            before = a["joints"]
            for k in range(1, n + 1):
                t = k / n
                pose = [a["pose"][j] + (b["pose"][j] - a["pose"][j]) * t
                        for j in range(6)]
                try:
                    joints = b["joints"] if k == n else reach.solve(pose)
                except RobotError as e:
                    out.append(check("reach.along_line", False, (
                        f"step {i}: the straight line leaves the arm's reach "
                        f"{length * t:.0f} mm along it ({e})"), step=i))
                    failed.add(i)
                    break
                sampled += k != n
                jump = max(abs(x - y) for x, y in zip(joints, before,
                                                      strict=True))
                if jump > FLIP_DEG:
                    out.append(check("reach.flip", False, (
                        f"step {i}: a joint turns {jump:.0f} deg within "
                        f"{length / n:.0f} mm of straight travel, "
                        f"{length * t:.0f} mm along the line. The arm would "
                        f"change its configuration or pass a singularity "
                        f"there"), step=i))
                    failed.add(i)
                    break
                if k != n and not judge(pose, joints,
                                        f"{length * t:.0f} mm along the line",
                                        i):
                    failed.add(i)
                    break
                before = joints
    except TemplateError:
        out.append(check("reach.budget", False, (
            f"the plan needs more than {ctx.ik_budget} reach checks, and "
            f"each one is a call on the controller's one command channel. "
            f"Use fewer targets")))
        return out
    except OSError as e:
        out.append(check("reach", False, (
            f"reach was not checked: the controller did not answer ({e})")))
        return out
    if not failed and not any(not c["ok"] and c["severity"] == ERROR
                              for c in out):
        out.append(check("reach", True, (
            f"all {len(moves)} targets are inside the joint limits"
            + (f" and above the floor at {floor:g} mm" if floor is not None
               else "")
            + (f"; {len(lines)} straight moves were also solved at "
               f"{sampled} points along the way, about every "
               f"{spacing:.0f} mm" if lines else ""))))
    if floor is None:
        out.append(check("reach.no_floor", False, (
            "no floor height is set (limits.z_floor_mm), so nothing stops a "
            "target below the table"), severity=WARNING))
    return out


def _functions_used(steps: list[dict[str, Any]], dry_run: bool) -> set[str]:
    used = set()
    for _, s, _ in walk(steps):
        op = s["op"]
        if op == "move_j":
            used.add("MoveJ")
        elif op == "move_l":
            used.add("MoveL")
        elif op == "set_do":
            if not (dry_run and s["role"] in PROCESS_ROLES):
                used.add("SetDO" if s["where"] == "box" else "SetToolDO")
        elif op == "wait_ms":
            used.add("WaitMs")
        elif op == "wait_di":
            used.add("WaitDI" if s["where"] == "box" else "WaitToolDI")
    return used


def _blocking(checks: list[dict[str, Any]]) -> bool:
    return any(not c["ok"] and c["severity"] == ERROR for c in checks)


def build_plan(steps: Any, ctx: Context, *, tool: int = 0, wobj: int = 0,
               dry_run: bool = False, title: str = "plan",
               header: list[str] | None = None) -> dict[str, Any]:
    """Check a plan and, if nothing blocks, write its Lua.

    `lua` is None whenever a check failed with severity error: a program
    that did not pass is not handed out, so it cannot be uploaded by
    mistake. Warnings do not block; they are for a person to read.
    """
    checks: list[dict[str, Any]] = []
    try:
        plan = clean_plan(steps)
        if not 0 <= int(tool) <= 14 or not 0 <= int(wobj) <= 14:
            raise TemplateError("tool and wobj must be 0 to 14")
    except TemplateError as e:
        return _result(None, None, [check("plan", False, str(e))], dry_run)

    if dry_run:
        for _, s, _ in walk(plan):
            if s["op"] in ("move_j", "move_l"):
                s["speed_pct"] = min(s["speed_pct"], DRY_RUN_SPEED_PCT)
        checks.append(check("dry_run", True, (
            f"dry run: process outputs are not switched and every move is "
            f"capped at {DRY_RUN_SPEED_PCT:g} percent speed")))

    straight = any(s["op"] == "move_l" for _, s, _ in walk(plan))
    if straight and not ctx.settings.features.enable_movel:
        checks.append(check("straight_moves", False, (
            "this plan uses straight moves, and they are switched off on "
            "this gateway (features.enable_movel). They stay off until a "
            "straight move has been proven on this controller with a person "
            "at the stop button")))
    checks += check_outputs(plan, ctx.settings, dry_run)
    checks += check_firmware(ctx, _functions_used(plan, dry_run))
    checks += check_frames(ctx, int(tool), int(wobj))
    checks += check_reach(plan, ctx)
    if _blocking(checks):
        return _result(plan, None, checks, dry_run)

    source = lua_writer.write(plan, tool=int(tool), wobj=int(wobj),
                              dry_run=dry_run, title=title,
                              header=header or [],
                              process_roles=PROCESS_ROLES)
    if len(source.encode()) > MAX_PROGRAM_BYTES:
        checks.append(check("size", False, (
            f"the program is larger than {MAX_PROGRAM_BYTES} bytes")))
        return _result(plan, None, checks, dry_run)

    # The text is checked for the robot software it will be uploaded to:
    # argument counts differ between releases (fws/support_matrix.py).
    software = _firmware(ctx)
    findings = lint_text(source, firmware=software)
    for f in findings:
        checks.append(check("lint", False, f"line {f.line}: {f.rule}, "
                                           f"{f.detail}",
                            severity=ERROR if f.severity == LINT_ERROR
                            else WARNING))
    if not findings:
        checks.append(check("lint", True, (
            "the program text passes the firmware rules (ASCII only, no "
            "operators this parser lacks, argument counts: "
            f"{counts_checked_against(software)})")))

    # The same call the run gate makes, on the same text, so a program that
    # builds here is not then refused by /execution/run for its targets. A
    # joint move is checked on the joints written into it, which the
    # controller's forward kinematics has to put at its pose (fws/pathcheck).
    cache = {tuple(round(v, 3) for v in s["pose"]): s["joints"]
             for _, s, _ in walk(plan) if s["op"] in ("move_j", "move_l")}

    def ik(pose: list[float]) -> list[float]:
        return cache.get(tuple(round(v, 3) for v in pose)) \
            or ctx.driver.inverse_kin(pose, kind=0, config=-1)

    try:
        report = validate_path(
            source, inverse_kin=ik, forward_kin=ctx.driver.forward_kin,
            joint_limits=ctx.driver.joint_limits,
            limit_margin_deg=ctx.settings.limits.limit_margin_deg,
            z_floor=ctx.settings.limits.z_floor_mm)
    except (RobotError, OSError) as e:
        checks.append(check("run_gate", False, (
            f"the run gate's path check could not be made ({e})")))
        return _result(plan, None, checks, dry_run)
    if report["safe_to_run"]:
        checks.append(check("run_gate", True, (
            f"the run gate's own path check reads this program and passes "
            f"it: {report['verdict']}")))
    else:
        checks.append(check("run_gate", False, (
            f"the run gate's path check would refuse this program: "
            f"{report['verdict']}")))
    return _result(plan, None if _blocking(checks) else source, checks,
                   dry_run)


def _result(plan: list[dict[str, Any]] | None, source: str | None,
            checks: list[dict[str, Any]], dry_run: bool) -> dict[str, Any]:
    return {
        "ok": source is not None,
        "dry_run": dry_run,
        "plan": plan,
        "lua": source,
        "sha256": (hashlib.sha256(source.encode()).hexdigest()
                   if source is not None else None),
        "lines": source.count("\n") if source is not None else None,
        "checks": checks,
        "errors": sum(1 for c in checks
                      if not c["ok"] and c["severity"] == ERROR),
        "warnings": sum(1 for c in checks
                        if not c["ok"] and c["severity"] == WARNING),
        "not_proven": NOT_PROVEN,
    }


def params_hash(params: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(params, sort_keys=True, default=str).encode()
    ).hexdigest()[:16]


def build_template(template: Template, params: dict[str, Any], ctx: Context,
                   *, dry_run: bool = False) -> dict[str, Any]:
    """Fill a template and check what comes out."""
    base = {"template": template.id, "template_version": template.version,
            "job_type": template.job_type}
    try:
        values, problems = read_form(template, params, ctx.poses)
    except TemplateError as e:
        return {**base, "params": None, "facts": {}, "record": None,
                **_result(None, None, [check("form", False, str(e))],
                          dry_run)}
    plain = {k: (v if not isinstance(v, dict) else
                 (v["name"] or {"tcp": v["tcp"]}))
             for k, v in values.items()}
    if problems:
        return {**base, "params": plain, "facts": {}, "record": None,
                **_result(None, None, problems, dry_run)}
    try:
        exp = template.expand(values, ctx)
    except TemplateError as e:
        return {**base, "params": plain, "facts": {}, "record": None,
                **_result(None, None, [check("form", False, str(e))],
                          dry_run)}
    digest = params_hash(plain)
    result = build_plan(
        exp.steps, ctx, tool=exp.tool, wobj=exp.wobj, dry_run=dry_run,
        title=f"{template.id} v{template.version}",
        header=[f"template: {template.id} version {template.version}",
                f"form values: {digest} (sha256, first 16)",
                "Do not edit this file. Change the form and build again."])
    result["checks"] = exp.checks + result["checks"]
    result["errors"] = sum(1 for c in result["checks"]
                           if not c["ok"] and c["severity"] == ERROR)
    result["warnings"] = sum(1 for c in result["checks"]
                             if not c["ok"] and c["severity"] == WARNING)
    if result["errors"]:
        result.update(ok=False, lua=None, sha256=None, lines=None)
    # What a job record needs to say which program made a part: the recipe,
    # the form values and the hash of the exact text (project rule 17).
    record = {**base, "params_sha256_16": digest, "params": plain,
              "recipe": exp.record, "program_sha256": result["sha256"],
              "dry_run": dry_run}
    return {**base, "params": plain, "facts": exp.facts, "record": record,
            "before_first_run": list(template.before_first_run), **result}
