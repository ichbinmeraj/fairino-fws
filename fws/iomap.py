"""Names for inputs and outputs.

An index number means nothing to the person debugging a cell: "DO 3" is the
spray valve on one robot and a clamp on the next, and switching the wrong one
is how accidents with tools happen. This store gives each channel a name, a
note, and for outputs two facts that matter to safety:

    hazard      switching it can hurt someone or spoil a part (a spray gun, a
                sander, a blast valve). Forcing a hazard output by hand needs a
                written reason, and it should be in the stop routine's safe
                output list.
    safe_value  the value that is safe (0 for most, 1 for a normally-closed
                valve).

It is our own file because no firmware here stores I/O names in a way the
gateway can read. A cell model can point at it rather than keep a copy.
"""
from __future__ import annotations

import pathlib
import time
from typing import Any

from .poses import NAME_RE
from .workflow import JsonFile, shared

# kind -> (highest index, is an output)
KINDS: dict[str, tuple[int, bool]] = {
    "di": (15, False), "do": (15, True),
    "tool_di": (1, False), "tool_do": (1, True),
    "ai": (1, False), "ao": (1, True),
    "tool_ai": (0, False), "tool_ao": (0, True),
}


class IoMapError(ValueError):
    """A refusal with a reason the caller can show a person."""


def check_channel(kind: str, index: int) -> None:
    if kind not in KINDS:
        raise IoMapError(f"kind must be one of {', '.join(KINDS)}")
    top = KINDS[kind][0]
    if not 0 <= index <= top:
        raise IoMapError(f"{kind} index must be 0-{top}")


class IoMap:
    def __init__(self, path: pathlib.Path) -> None:
        self._file = JsonFile(path, {"version": 1, "channels": {}})

    @property
    def load_error(self) -> str | None:
        return self._file.load_error

    @staticmethod
    def _key(kind: str, index: int) -> str:
        return f"{kind}:{index}"

    def all(self) -> list[dict[str, Any]]:
        with self._file.lock:
            return sorted(self._file.data["channels"].values(),
                          key=lambda c: (c["kind"], c["index"]))

    def get(self, kind: str, index: int) -> dict[str, Any] | None:
        with self._file.lock:
            entry = self._file.data["channels"].get(self._key(kind, index))
            return dict(entry) if entry else None

    def by_name(self, name: str) -> dict[str, Any]:
        with self._file.lock:
            for entry in self._file.data["channels"].values():
                if entry["name"] == name:
                    return dict(entry)
        raise IoMapError(f"no input or output is named {name!r}")

    def put(self, kind: str, index: int, *, name: str, note: str = "",
            hazard: bool = False, safe_value: float = 0.0) -> dict[str, Any]:
        check_channel(kind, index)
        if not NAME_RE.match(name or ""):
            raise IoMapError(
                f"invalid name {name!r}: start with a letter, then letters, "
                f"digits, dot, dash or underscore, up to 64 characters")
        is_output = KINDS[kind][1]
        if hazard and not is_output:
            raise IoMapError("only an output can be marked as a hazard")
        key = self._key(kind, index)
        with self._file.lock:
            for other_key, other in self._file.data["channels"].items():
                if other["name"] == name and other_key != key:
                    raise IoMapError(
                        f"{name!r} already names {other['kind']} "
                        f"{other['index']}; names are unique")
            entry = {"kind": kind, "index": index, "name": name,
                     "note": str(note)[:300], "output": is_output,
                     "hazard": bool(hazard), "safe_value": float(safe_value),
                     "updated_at": time.time()}
            self._file.data["channels"][key] = entry
            self._file.save()
        return dict(entry)

    def delete(self, kind: str, index: int) -> None:
        check_channel(kind, index)
        with self._file.lock:
            if self._file.data["channels"].pop(
                    self._key(kind, index), None) is None:
                raise IoMapError(f"{kind} {index} has no name")
            self._file.save()

    def lua_labels(self) -> dict[tuple[str, int], str]:
        """(target, index) -> name, for comments in generated programs."""
        out: dict[tuple[str, int], str] = {}
        for c in self.all():
            if c["kind"] == "do":
                out[("box", c["index"])] = c["name"]
            elif c["kind"] == "tool_do":
                out[("tool", c["index"])] = c["name"]
            elif c["kind"] == "di":
                out[("box_in", c["index"])] = c["name"]
            elif c["kind"] == "tool_di":
                out[("tool_in", c["index"])] = c["name"]
        return out


def io_map(data_dir: str | pathlib.Path) -> IoMap:
    return shared(data_dir, "io_map.json", IoMap)


def stop_coverage(channels: list[dict[str, Any]],
                  safe_outputs) -> list[dict[str, Any]]:
    """Hazard outputs the stop routine does not make safe.

    The stop routine drives `[safety] safe_outputs` and nothing else. A hazard
    output that is named here but missing there stays on when the arm stops.
    Tool analog outputs cannot be listed in safe_outputs, so they are always
    reported.
    """
    covered = {(o.kind, o.index): o.safe_value for o in safe_outputs}
    gaps = []
    for c in channels:
        if not c.get("hazard"):
            continue
        kind = {"do": "digital", "ao": "analog",
                "tool_do": "tool_digital"}.get(c["kind"])
        if kind is None:
            gaps.append({**_ref(c), "problem": (
                "tool analog outputs cannot be put in [safety] safe_outputs, "
                "so a stop does not change this")})
        elif (kind, c["index"]) not in covered:
            gaps.append({**_ref(c), "problem": (
                "not in [safety] safe_outputs, so a stop leaves it as it is")})
        elif float(covered[(kind, c["index"])]) != float(c["safe_value"]):
            gaps.append({**_ref(c), "problem": (
                f"safe value here is {c['safe_value']:g} but the stop routine "
                f"drives {covered[(kind, c['index'])]:g}")})
    return gaps


def _ref(c: dict[str, Any]) -> dict[str, Any]:
    return {"name": c["name"], "kind": c["kind"], "index": c["index"]}
