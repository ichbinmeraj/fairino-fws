"""Waypoint sequences: an ordered list of taught poses with what happens
between them, and the Lua program generated from it.

A sequence is the thing a person builds while teaching: "go to approach, go to
pick, switch the gripper on, wait, go to approach again". It refers to poses by
NAME (fws/poses.py), so re-teaching a pose updates every sequence that uses it.
The generated program contains LITERAL targets, resolved at generation time,
because literal targets are what the path check can solve before anything
moves.

Step kinds:

    move        go to a named pose. motion "joint" (MoveJ) or "linear"
                (MoveL). `blend` rounds the corner instead of stopping at the
                point: milliseconds for a joint move, a radius in mm for a
                linear one
    arc         MoveC through a `via` pose to a `to` pose
    wait        WaitMs
    wait_input  WaitDI / WaitToolDI: hold until an input has a value, and
                stop with an error if it does not arrive in time
    output      SetDO / SetToolDO
    repeat      start of a block that runs `count` times
    end         end of the innermost repeat block
    counter     set or add to a named number (for counting parts or passes)
    pause       Pause(0): the program holds until someone presses resume
    comment     a line of text for the reader

WHAT IS MEASURED AND WHAT IS NOT. The MoveJ and MoveL argument counts, SetDO,
WaitMs and Pause were compiled on firmware v3.8.5.1 (fws/protocol/
lua_firmware.py). Compiling proves the name and the count, not the meaning of
each argument. On any other firmware the generator says so in `warnings`
instead of guessing: read them before uploading.

Linear moves and arcs are generated only when `features.enable_movel` is on,
the same switch that guards the absolute move route, for the same reason: the
straight-line family has not been proven on these robots yet.
"""
from __future__ import annotations

import hashlib
import math
import pathlib
import re
import time
from typing import Any

from . import lua_text
from .poses import NAME_RE, Pose, PoseError
from .protocol.lua_firmware import LUA_FIRMWARE
from .workflow import JsonFile, shared

MOVEJ_ARITY = 29
MOVEL_ARITY = 33
MOVEC_ARITY = 56
MAX_STEPS = 500
MAX_DEPTH = 3
STEP_KINDS = ("move", "arc", "wait", "wait_input", "output", "repeat", "end",
              "counter", "pause", "comment")
COUNTER_RE = re.compile(r"^[a-z][a-z0-9_]{0,30}\Z")
#: The largest whole number a Lua 5.1 number counts in ones: it is a double.
#: Which Lua the controller runs is not documented, so the programs are
#: written for 5.1, and a counter is kept to what 5.1 holds exactly.
COUNTER_TOP = 2 ** 53
LUA_KEYWORDS = frozenset((
    "and", "break", "do", "else", "elseif", "end", "false", "for", "function",
    "goto", "if", "in", "local", "nil", "not", "or", "repeat", "return", "then",
    "true", "until", "while"))

# A motion call that sits alone on one line. Anything else (a call split over
# lines, a call inside an expression) is left untouched by stepped().
_MOTION_LINE = re.compile(
    r"^\s*(MoveJ|MoveL|MoveC|Circle|Lin|PTP|ARC|Spiral|NewSpiral)\s*\(.*\)\s*;?"
    r"\s*(--.*)?\Z")


class SequenceError(ValueError):
    """A refusal with a reason the caller can show a person."""


def normalise_firmware(software: str | None) -> str | None:
    """'V3.8.5.1', 'v3.8.5.1' and '3.8.5.1' are one firmware."""
    if not software:
        return None
    m = re.search(r"(\d+(?:\.\d+)+)", str(software))
    return f"v{m.group(1)}" if m else None


def firmware_warnings(software: str | None, functions: set[str]) -> list[str]:
    """What the measured table says about these functions on this firmware."""
    fw = normalise_firmware(software)
    table = LUA_FIRMWARE.get(fw or "")
    if table is None:
        known = ", ".join(sorted(LUA_FIRMWARE)) or "none"
        return [(
            f"the Lua function table has not been measured on firmware "
            f"{fw or 'unknown'} (measured: {known}). The argument counts used "
            f"here are the v3.8.5.1 ones. Upload it, read the compiler "
            f"verdict, and make the first run a supervised one.")]
    out = []
    for name in sorted(functions):
        entry = table.get(name)
        if entry is None:
            out.append(f"{name} was not probed on {fw}")
        elif not entry.present:
            out.append(f"{name} does not exist on {fw}")
        elif entry.status != "ok":
            out.append(f"{name} on {fw}: {entry.status} "
                       f"(probed with {entry.probed_arity} arguments)")
    return out


def _nums(values: list[float]) -> str:
    return ", ".join(f"{v:.3f}" for v in values)


def _assert_arity(call: str, expected: int) -> str:
    n = call.count(",") + 1
    if n != expected:                         # pragma: no cover - guard
        raise RuntimeError(f"generated call has {n} args, expected {expected}")
    return call


def movej(p: Pose, speed: float, blend: float = -1) -> str:
    """Joint move to a pose: 6 joints, 6 Cartesian, tool, user, speed, acc,
    ovl, 4 external axes, blendT (-1 stops at the point, 0-500 ms blends into
    the next move), offset flag and 6 offsets."""
    return _assert_arity(
        f"MoveJ({_nums(p.joints)}, {_nums(p.tcp)}, {p.tool}, {p.wobj}, "
        f"{speed:g}, 100, 100, 0, 0, 0, 0, {blend:g}, 0, 0, 0, 0, 0, 0, 0)",
        MOVEJ_ARITY)


def movel(p: Pose, speed: float, blend: float = -1) -> str:
    """Straight-line move: ... speed, acc, ovl, blendR (-1 stops at the
    point, 0-1000 mm rounds the corner), blendRMode, 4 external axes, search,
    offset flag, 6 offsets, oacc, velAccParamMode 0 (percent)."""
    return _assert_arity(
        f"MoveL({_nums(p.joints)}, {_nums(p.tcp)}, {p.tool}, {p.wobj}, "
        f"{speed:g}, 100, 100, {blend:g}, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, "
        f"0, 0, 100, 0)",
        MOVEL_ARITY)


def movec(via: Pose, to: Pose, speed: float, blend: float = -1) -> str:
    """Arc through `via` to `to`. Each point: 6 joints, 6 Cartesian, tool,
    user, speed, acc, 4 external axes, offset flag, 6 offsets. Then ovl and
    blendR."""
    def point(p: Pose) -> str:
        return (f"{_nums(p.joints)}, {_nums(p.tcp)}, {p.tool}, {p.wobj}, "
                f"{speed:g}, 100, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0")
    return _assert_arity(
        f"MoveC({point(via)}, {point(to)}, 100, {blend:g})", MOVEC_ARITY)


def _pose_name(raw: Any, where: str) -> str:
    name = str(raw or "")
    if not NAME_RE.match(name):
        raise SequenceError(f"{where}: {name!r} is not a pose name")
    return name


def _counter_name(raw: Any, where: str) -> str:
    """A counter's name is written into the program as code. It is checked
    where a step is stored, and again where the program is written: what is
    stored may be older than a rule."""
    name = str(raw or "")
    if not COUNTER_RE.match(name) or name in LUA_KEYWORDS:
        raise SequenceError(
            f"{where}: a counter name is lower-case letters, digits "
            f"and underscore, starting with a letter")
    return name


def _shown(value: Any) -> str:
    """What the client wrote, short enough for one line of a refusal."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    text = repr(value)
    return text if len(text) <= 40 else text[:37] + "..."


def _number(raw: dict[str, Any], key: str, where: str) -> float:
    """A number as the client wrote it: a JSON number, or the text of one.

    NaN and the infinities are numbers to float(), and each is refused here
    by name. The range checks below would refuse them too, but only because
    each happens to be written as "not inside": one written as "outside"
    would let NaN through, since NaN is neither."""
    value = raw[key]
    number = None
    if isinstance(value, int | float | str) and not isinstance(value, bool):
        try:
            number = float(value)
        except (ValueError, OverflowError):      # 'abc'; a 400-digit integer
            number = None
    if number is None or not math.isfinite(number):
        raise SequenceError(
            f"{where}: {key} must be a number, not {_shown(value)}")
    return number


def _whole(raw: dict[str, Any], key: str, default: int, where: str) -> int:
    """A whole number as the client wrote it, or `default` when the step has
    no such key. 5, 5.0, "5" and true (as 1) are read as they always were.

    A fraction is refused: int() would cut 1.5 to 1 and 0.9 to 0, and the
    step would do something its author did not write. So is everything
    int() raises on (NaN, an infinity, null, text that is no number): the
    route catches a SequenceError and nothing else, so each of those would
    be answered 500."""
    if key not in raw:
        return default
    value = raw[key]
    if isinstance(value, int):                   # a bool is one: true is 1
        return int(value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            pass
    raise SequenceError(
        f"{where}: {key} must be a whole number, not {_shown(value)}")


def _speed_and_blend(raw: dict[str, Any], step: dict[str, Any], where: str,
                     blend_top: float, blend_unit: str) -> None:
    if raw.get("speed") is not None:
        speed = _number(raw, "speed", where)
        if not 0 < speed <= 100:
            raise SequenceError(f"{where}: speed must be 0-100 percent")
        step["speed"] = speed
    if raw.get("blend") is not None:
        blend = _number(raw, "blend", where)
        if not 0 <= blend <= blend_top:
            raise SequenceError(
                f"{where}: blend must be 0-{blend_top:g} {blend_unit}")
        step["blend"] = blend


def _channel(raw: dict[str, Any], where: str, what: str) -> tuple[str, int]:
    target = raw.get("target", "box")
    if target not in ("box", "tool"):
        raise SequenceError(f"{where}: target must be box or tool")
    index = _whole(raw, "index", -1, where)
    top = 15 if target == "box" else 1
    if not 0 <= index <= top:
        raise SequenceError(f"{where}: {target} {what} index must be 0-{top}")
    return target, index


def validate_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Check shape only. Pose names are resolved when a program is generated,
    so a sequence can be written before every pose is taught."""
    if len(steps) > MAX_STEPS:
        raise SequenceError(f"a sequence holds at most {MAX_STEPS} steps")
    out: list[dict[str, Any]] = []
    depth = 0
    for i, raw in enumerate(steps, start=1):
        kind = raw.get("kind")
        where = f"step {i}"
        step: dict[str, Any]
        if kind == "move":
            motion = raw.get("motion", "joint")
            if motion not in ("joint", "linear"):
                raise SequenceError(f"{where}: motion must be joint or linear")
            step = {"kind": "move", "pose": _pose_name(raw.get("pose"), where),
                    "motion": motion}
            if motion == "joint":
                _speed_and_blend(raw, step, where, 500, "ms")
            else:
                _speed_and_blend(raw, step, where, 1000, "mm")
        elif kind == "arc":
            step = {"kind": "arc", "via": _pose_name(raw.get("via"), where),
                    "to": _pose_name(raw.get("to"), where)}
            _speed_and_blend(raw, step, where, 1000, "mm")
        elif kind == "wait":
            ms = _whole(raw, "ms", 0, where)
            if not 0 < ms <= 600000:
                raise SequenceError(f"{where}: wait must be 1-600000 ms")
            step = {"kind": "wait", "ms": ms}
        elif kind == "wait_input":
            target, index = _channel(raw, where, "input")
            value = _whole(raw, "value", -1, where)
            if value not in (0, 1):
                raise SequenceError(f"{where}: input value must be 0 or 1")
            timeout = _whole(raw, "timeout_ms", 0, where)
            # No "wait for ever": a program stuck on a dead sensor with the
            # tool running is worse than one that stops and says why.
            if not 0 < timeout <= 600000:
                raise SequenceError(
                    f"{where}: timeout_ms must be 1-600000; a wait without a "
                    f"timeout is not offered")
            step = {"kind": "wait_input", "target": target, "index": index,
                    "value": value, "timeout_ms": timeout}
        elif kind == "output":
            target, index = _channel(raw, where, "output")
            value = _whole(raw, "value", -1, where)
            if value not in (0, 1):
                raise SequenceError(f"{where}: output value must be 0 or 1")
            step = {"kind": "output", "target": target, "index": index,
                    "value": value}
        elif kind == "repeat":
            count = _whole(raw, "count", 0, where)
            if not 1 <= count <= 100000:
                raise SequenceError(f"{where}: count must be 1-100000")
            depth += 1
            if depth > MAX_DEPTH:
                raise SequenceError(
                    f"{where}: repeat blocks nest at most {MAX_DEPTH} deep")
            step = {"kind": "repeat", "count": count}
        elif kind == "end":
            if depth == 0:
                raise SequenceError(f"{where}: end without a repeat")
            depth -= 1
            step = {"kind": "end"}
        elif kind == "counter":
            name = _counter_name(raw.get("name", ""), where)
            op = raw.get("op", "add")
            if op not in ("set", "add"):
                raise SequenceError(f"{where}: op must be set or add")
            value = _whole(raw, "value", 1, where)
            if abs(value) > COUNTER_TOP:
                raise SequenceError(
                    f"{where}: value must be between -{COUNTER_TOP} and "
                    f"{COUNTER_TOP}; past that a number in the program no "
                    f"longer counts in ones")
            step = {"kind": "counter", "name": name, "op": op,
                    "value": value}
        elif kind == "pause":
            step = {"kind": "pause"}
        elif kind == "comment":
            text = str(raw.get("text", ""))[:200]
            # The text ends up in a Lua comment: one line, plain ASCII.
            text = re.sub(r"[^\x20-\x7e]", "?", text)
            step = {"kind": "comment", "text": text}
        else:
            raise SequenceError(
                f"{where}: kind must be one of {', '.join(STEP_KINDS)}")
        out.append(step)
    if depth:
        raise SequenceError(f"{depth} repeat block(s) have no end")
    return out


class SequenceStore:
    def __init__(self, path: pathlib.Path) -> None:
        self._file = JsonFile(path, {"version": 1, "sequences": {}})

    @property
    def load_error(self) -> str | None:
        return self._file.load_error

    def list(self) -> list[dict[str, Any]]:
        with self._file.lock:
            return sorted(self._file.data["sequences"].values(),
                          key=lambda s: s["name"])

    def get(self, name: str) -> dict[str, Any]:
        with self._file.lock:
            try:
                return dict(self._file.data["sequences"][name])
            except KeyError:
                raise SequenceError(f"no sequence named {name!r}") from None

    def save(self, name: str, steps: list[dict[str, Any]], *,
             speed: float = 20.0, note: str = "",
             expect_revision: int | None = None) -> dict[str, Any]:
        if not NAME_RE.match(name or ""):
            raise SequenceError(
                f"invalid sequence name {name!r}: start with a letter, then "
                f"letters, digits, dot, dash or underscore, up to 64")
        if not 0 < speed <= 100:
            raise SequenceError("speed must be 0-100 percent")
        clean = validate_steps(steps)
        with self._file.lock:
            old = self._file.data["sequences"].get(name)
            revision = (old or {}).get("revision", 0)
            # Two people editing one list: the second save must not silently
            # undo the first.
            if expect_revision is not None and expect_revision != revision:
                raise SequenceError(
                    f"{name!r} changed since you loaded it (revision "
                    f"{revision}, you had {expect_revision}); reload it")
            seq = {"name": name, "steps": clean, "speed": float(speed),
                   "note": str(note)[:500], "revision": revision + 1,
                   "updated_at": time.time()}
            self._file.data["sequences"][name] = seq
            self._file.save()
        return dict(seq)

    def delete(self, name: str) -> None:
        with self._file.lock:
            if name not in self._file.data["sequences"]:
                raise SequenceError(f"no sequence named {name!r}")
            del self._file.data["sequences"][name]
            self._file.save()

    def using_pose(self, pose: str) -> list[str]:
        """Sequences that refer to a pose, so a delete can say what breaks."""
        with self._file.lock:
            return sorted(
                s["name"] for s in self._file.data["sequences"].values()
                if any(pose in (st.get("pose"), st.get("via"), st.get("to"))
                       for st in s["steps"]))


def store(data_dir: str | pathlib.Path) -> SequenceStore:
    return shared(data_dir, "sequences.json", SequenceStore)


def generate(seq: dict[str, Any], get_pose, *, allow_linear: bool,
             step_mode: bool = False, software: str | None = None,
             io_names: dict[tuple[str, int], str] | None = None
             ) -> dict[str, Any]:
    """Turn a sequence into Lua source. Sends nothing anywhere.

    `get_pose(name)` returns a Pose or raises PoseError. `step_mode` adds a
    Pause(0) after every move, for a first run one move at a time.
    """
    io_names = io_names or {}
    lines = [
        lua_text.comment(f"generated by FWS from sequence {seq['name']} "
                         f"(revision {seq.get('revision', 0)})"),
        "-- Literal targets, so the path check can solve every one of them",
        "-- before anything moves. Edit the sequence, not this file.",
    ]
    if step_mode:
        lines.append("-- STEP COPY: holds after every move until resumed.")
    lines.append("")

    warnings: list[str] = []
    used: set[str] = set()
    poses_used: list[str] = []
    frames_seen: set[tuple[int, int]] = set()
    counters: list[str] = []
    moves = 0
    depth = 0

    def emit(text: str) -> None:
        lines.append("    " * depth + text)

    def pose_of(name: str, i: int) -> Pose:
        try:
            pose = get_pose(name)
        except PoseError as e:
            raise SequenceError(f"step {i}: {e}") from e
        poses_used.append(pose.name)
        frames_seen.add((pose.tool, pose.wobj))
        return pose

    def refuse_straight(i: int, what: str) -> None:
        if not allow_linear:
            raise SequenceError(
                f"step {i}: {what} are disabled (features.enable_movel = "
                f"false). The straight-line family has not been proven on "
                f"this robot; use a joint move, or turn the switch on after "
                f"a supervised first move.")

    # Counters are declared once at the top so a loop does not reset them.
    for i, step in enumerate(seq["steps"], start=1):
        if step["kind"] != "counter":
            continue
        name = _counter_name(step["name"], f"step {i}")
        if name not in counters:
            counters.append(name)
    for name in counters:
        emit(f"{name} = 0")
    if counters:
        emit("")

    for i, step in enumerate(seq["steps"], start=1):
        kind = step["kind"]
        speed = float(step.get("speed") or seq.get("speed") or 20.0)
        blend = float(step.get("blend", -1))
        if kind == "move":
            linear = step.get("motion") == "linear"
            if linear:
                refuse_straight(i, "straight-line moves")
            pose = pose_of(step["pose"], i)
            # A note is free text. It is one line of the program, whatever
            # is in it (fws/lua_text.py).
            emit(lua_text.comment(
                f"{i}: {pose.name}"
                + (f"  ({pose.note})" if pose.note else "")))
            emit(movel(pose, speed, blend) if linear
                 else movej(pose, speed, blend))
            used.add("MoveL" if linear else "MoveJ")
            moves += 1
            if step_mode:
                emit("Pause(0)")
                used.add("Pause")
        elif kind == "arc":
            refuse_straight(i, "arcs")
            via, to = pose_of(step["via"], i), pose_of(step["to"], i)
            emit(lua_text.comment(
                f"{i}: arc through {via.name} to {to.name}"))
            emit(movec(via, to, speed, blend))
            used.add("MoveC")
            moves += 1
            if step_mode:
                emit("Pause(0)")
                used.add("Pause")
        elif kind == "wait":
            emit(f"WaitMs({step['ms']})")
            used.add("WaitMs")
        elif kind == "wait_input":
            fn = "WaitDI" if step["target"] == "box" else "WaitToolDI"
            label = io_names.get((step["target"] + "_in", step["index"]))
            # Last argument 0: on timeout the program stops with an error.
            emit(f"{fn}({step['index']}, {step['value']}, "
                 f"{step['timeout_ms']}, 0)"
                 + ("  " + lua_text.comment(label) if label else ""))
            used.add(fn)
        elif kind == "output":
            fn = "SetDO" if step["target"] == "box" else "SetToolDO"
            label = io_names.get((step["target"], step["index"]))
            emit(f"{fn}({step['index']}, {step['value']}, 0, 0)"
                 + ("  " + lua_text.comment(label) if label else ""))
            used.add(fn)
        elif kind == "repeat":
            emit(f"for fws_i{depth + 1} = 1, {step['count']} do")
            depth += 1
        elif kind == "end":
            depth -= 1
            emit("end")
        elif kind == "counter":
            emit(f"{step['name']} = {step['value']}" if step["op"] == "set"
                 else f"{step['name']} = {step['name']} + {step['value']}")
        elif kind == "pause":
            emit("Pause(0)")
            used.add("Pause")
        elif kind == "comment":
            emit(lua_text.comment(step["text"]))

    if step_mode and any(st["kind"] in ("repeat",) for st in seq["steps"]):
        warnings.append("this step copy holds after every move on every "
                        "pass of a repeat block")
    if any(st.get("blend") is not None for st in seq["steps"]):
        warnings.append(
            "blended moves do not stop at their point: the path check solves "
            "the taught points, and the arm cuts the corner between them")
    if "WaitDI" in used or "WaitToolDI" in used:
        warnings.append(
            "the last WaitDI argument (0 = stop with an error on timeout) is "
            "taken from the manual and has not been watched on a robot yet")
    if "MoveC" in used:
        warnings.append(
            "MoveC compiles with 56 arguments on v3.8.5.1, but an arc has "
            "never been run from this gateway and the path check cannot "
            "solve the curve. First run supervised, at low speed.")
    if not moves:
        warnings.append("this sequence has no move steps")
    if len(frames_seen) > 1:
        warnings.append(
            "the poses were taught with different tool or work frame "
            "numbers: " + ", ".join(f"tool {t} / frame {w}"
                                    for t, w in sorted(frames_seen))
            + ". Each move uses the numbers its pose was taught with.")
    if "Pause" in used:
        warnings.append(
            "Pause(0) compiles on v3.8.5.1, but that it holds the program "
            "until resume has not been watched on a robot yet. Make the "
            "first run a supervised one at low speed.")
    warnings += firmware_warnings(software, used)

    source = lua_text.join(lines) + "\n"
    return {
        "source": source,
        "sha256": hashlib.sha256(source.encode()).hexdigest(),
        "sequence": seq["name"],
        "revision": seq.get("revision", 0),
        "moves": moves,
        "poses": list(dict.fromkeys(poses_used)),
        "counters": counters,
        "functions": sorted(used),
        "step_mode": step_mode,
        "warnings": warnings,
    }


def stepped(source: str) -> dict[str, Any]:
    """A copy of any program that holds after each motion line.

    The controller's RPC interface on these firmwares has no single-step
    command, so stepping is done in the program: a Pause(0) after every motion
    call that sits alone on one line. Calls split across lines or nested in an
    expression are left alone and counted, so the caller knows the copy does
    not hold there. The copy is a different file with a different hash: it
    goes through the same checks as any program.
    """
    out: list[str] = []
    inserted = 0
    skipped = 0
    for line in source.splitlines():
        out.append(line)
        code = line.split("--", 1)[0]
        if _MOTION_LINE.match(line):
            indent = line[: len(line) - len(line.lstrip())]
            out.append(f"{indent}Pause(0)")
            inserted += 1
        elif re.search(r"\b(MoveJ|MoveL|MoveC|Circle|Lin|PTP|ARC)\s*\(", code):
            skipped += 1
    text = "\n".join(out) + "\n"
    warnings = []
    if skipped:
        warnings.append(
            f"{skipped} motion call(s) are not alone on one line and got no "
            f"pause after them")
    if not inserted:
        warnings.append("no motion lines were found; the copy is unchanged")
    warnings.append(
        "Pause(0) compiles on v3.8.5.1, but that it holds the program until "
        "resume has not been watched on a robot yet. A pause inside a loop "
        "holds on every pass.")
    return {"source": text, "pauses_inserted": inserted,
            "motion_calls_not_stepped": skipped,
            "sha256": hashlib.sha256(text.encode()).hexdigest(),
            "warnings": warnings}
