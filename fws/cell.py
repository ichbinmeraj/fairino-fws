"""The cell model: one file per robot that says what is bolted to it and
where things are.

WHY ONE FILE. A tool point, a table frame and a payload were each a set of
numbers typed into the controller and remembered by nobody. A person, the
console, the 3D preview and later a program-writing agent all need the same
answers to the same questions -- which tool is this, where is the table, how
heavy is the sander, how was that measured and when -- and they must not each
keep a private copy. This file is that single answer. It lives in
`server.data_dir` next to the taught poses, is written atomically, and is
plain JSON so anything can read it.

WHAT IS IN IT. Only setup data a program or a planner needs:

    robot      which arm this is, and its rated payload
    tools      named tool points (offset from the flange), how each was
               found, and which controller slot it was written to
    frames     named work frames (pose in the base frame), same provenance
    payloads   named loads (mass and centre of gravity)
    end_effectors   one record per physical tool: its tool point and
               payload by name, its shape, its signals and actions, its
               force sensor settings (fws/end_effectors.py), and
               `mounted_end_effector`, the one the gateway last mounted
    limits, recipes   reserved; other parts of the gateway fill them

Keep-out zones (`zones.json`) and named I/O signals (`io.json`) have their
own stores and owners; a reader that wants one document gets them merged in
by `CellStore.document()`.

THE CONTROLLER IS NOT THE SOURCE OF TRUTH. Some firmware cannot be asked what
a numbered tool holds (no lookup by number), so "read it back from the
robot" is not available everywhere. The cell model records what was written
and whether it could be confirmed; where the controller can be read, the
setup routes compare the two and report drift.
"""
from __future__ import annotations

import contextlib
import json
import os
import pathlib
import re
import tempfile
import threading
import time
from typing import Any

from . import arms as _arm_specs

SCHEMA_VERSION = 1
STORE_FILENAME = "cell.json"

# Names end up in generated programs and in prompts, so they stay simple.
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}\Z")

# Sections with named entries that this module validates.
ENTRY_SECTIONS = ("tools", "frames", "payloads", "end_effectors")
# Sections kept for other owners. Stored and returned untouched.
OPEN_SECTIONS = ("limits", "recipes")
# Sections that live in a sibling file owned by another module. They are
# merged in on read and never written from here.
LINKED_SECTIONS = {"zones": "zones.json", "io": "io.json"}

# Controller slots. Tool 0 and work frame 0 are the controller's own
# "nothing set" entries and are never written from here.
SLOT_RANGE = {"tools": (1, 14), "frames": (1, 14), "payloads": (0, 14)}

# Rated and maximum payload per arm, from the vendor catalogue (fws/arms.py,
# every FR model). An arm not listed there gets no payload ceiling check,
# only the generic one.
ARMS: dict[str, dict[str, float]] = {
    aid: {"rated_payload_kg": float(s.rated_payload_kg),
          "max_payload_kg": float(s.max_payload_kg),
          "reach_mm": float(s.reach_mm)}
    for aid, s in _arm_specs.SPECS.items()
}

CONVENTIONS = {
    "length": "mm",
    "angle": "deg",
    "mass": "kg",
    "pose": "[x, y, z, rx, ry, rz]",
    "rotation": "fixed-axis XYZ, R = Rz(rz) * Ry(ry) * Rx(rx)",
    "tool_offset": "tool point in the flange frame",
    "frame_pose": "work frame in the robot base frame",
    "payload_cog": "centre of gravity in the flange frame",
}


class CellError(ValueError):
    """A refusal with a reason the caller can show a person."""


def validate_name(name: str) -> str:
    if not NAME_RE.match(name or ""):
        raise CellError(
            f"invalid name {name!r}: start with a letter, then letters, "
            f"digits, dot, dash or underscore, up to 64 characters")
    return name


def arm_from_hardware(hardware: str | None) -> str | None:
    """'FR20-V1-002(V6.0)' -> 'fr20'. None when the string says nothing."""
    return _arm_specs.arm_id(hardware)


def _empty() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": 0,
        "updated_at": None,
        "conventions": dict(CONVENTIONS),
        "robot": {"name": None, "model": None, "hardware": None,
                  "firmware": None, "rated_payload_kg": None,
                  "max_payload_kg": None},
        "tools": {},
        "frames": {},
        "payloads": {},
        "end_effectors": {},
        "mounted_end_effector": None,
        "io": {},
        "limits": {},
        "recipes": {},
    }


class CellStore:
    """The cell model on disk. Small, so it is read and written whole."""

    load_error: str | None = None

    def __init__(self, path: pathlib.Path) -> None:
        self.path = pathlib.Path(path)
        self._lock = threading.Lock()
        self._doc = _empty()
        self._load()

    # -- persistence -------------------------------------------------------
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text())
        except FileNotFoundError:
            return
        except (OSError, json.JSONDecodeError) as e:
            # Same policy as the pose store: keep the bad file, start empty,
            # and say so. Writing is refused while this is set, so a broken
            # file is never silently replaced by an empty one.
            self.load_error = str(e)[:200]
            return
        if not isinstance(raw, dict):
            self.load_error = "cell.json is not a JSON object"
            return
        doc = _empty()
        # Unknown top-level keys are kept: another module, or a newer
        # version of this one, may own them.
        doc.update(raw)
        for section in (*ENTRY_SECTIONS, *OPEN_SECTIONS, "io"):
            if not isinstance(doc.get(section), dict):
                doc[section] = {}
        if not isinstance(doc.get("robot"), dict):
            doc["robot"] = _empty()["robot"]
        if not isinstance(doc.get("mounted_end_effector"), dict):
            doc["mounted_end_effector"] = None
        doc["conventions"] = dict(CONVENTIONS)
        self._doc = doc

    def _save_locked(self) -> None:
        if self.load_error:
            raise CellError(
                f"the cell model file {self.path} could not be read "
                f"({self.load_error}) and will not be overwritten. Repair or "
                f"move it aside, then restart the gateway")
        self._doc["revision"] = int(self._doc.get("revision") or 0) + 1
        self._doc["updated_at"] = time.time()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent),
                                   prefix=".cell-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(self._doc, fh, indent=2)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    # -- reading -----------------------------------------------------------
    def document(self) -> dict[str, Any]:
        """The whole model as one document, linked sections merged in."""
        with self._lock:
            doc = json.loads(json.dumps(self._doc))
        for section, filename in LINKED_SECTIONS.items():
            linked = self.path.parent / filename
            try:
                data = json.loads(linked.read_text())
            except FileNotFoundError:
                continue
            except (OSError, json.JSONDecodeError) as e:
                doc[section] = {"source": filename,
                                "load_error": str(e)[:200]}
                continue
            if isinstance(data, dict):
                doc[section] = {"source": filename, **data}
            else:
                doc[section] = {"source": filename, section: data}
        return doc

    def get(self, section: str, name: str) -> dict[str, Any]:
        self._entry_section(section)
        with self._lock:
            try:
                return json.loads(json.dumps(self._doc[section][name]))
            except KeyError:
                raise CellError(f"no entry named {name!r} in {section}") \
                    from None

    def entries(self, section: str) -> dict[str, Any]:
        self._entry_section(section)
        with self._lock:
            return json.loads(json.dumps(self._doc[section]))

    def robot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._doc["robot"])

    def health(self) -> dict[str, Any]:
        with self._lock:
            return {
                "file": str(self.path),
                "revision": self._doc.get("revision", 0),
                "load_error": self.load_error,
                **{s: len(self._doc[s]) for s in ENTRY_SECTIONS},
            }

    # -- writing -----------------------------------------------------------
    @staticmethod
    def _entry_section(section: str) -> None:
        if section not in ENTRY_SECTIONS:
            raise CellError(f"unknown section {section!r}")

    def put(self, section: str, name: str, entry: dict[str, Any], *,
            overwrite: bool = False) -> dict[str, Any]:
        """Store one named entry. Slots are unique within a section: two
        names claiming the same controller slot is exactly the confusion
        this file exists to prevent."""
        self._entry_section(section)
        validate_name(name)
        slot = entry.get("slot")
        if slot is not None and section in SLOT_RANGE:
            lo, hi = SLOT_RANGE[section]
            if not isinstance(slot, int) or not lo <= slot <= hi:
                raise CellError(
                    f"{section} slot must be a whole number {lo}-{hi}")
        with self._lock:
            table = self._doc[section]
            if name in table and not overwrite:
                raise CellError(
                    f"{name!r} already exists in {section}. Setup data is "
                    f"production data; resend with overwrite=true to "
                    f"replace it")
            if slot is not None:
                for other, e in table.items():
                    if other != name and e.get("slot") == slot:
                        raise CellError(
                            f"slot {slot} is already used by {other!r}")
            table[name] = entry
            self._save_locked()
            return json.loads(json.dumps(entry))

    def update(self, section: str, name: str, **fields: Any) -> dict[str, Any]:
        """Merge fields into an existing entry (used to record a write to
        the controller without restating the entry)."""
        self._entry_section(section)
        with self._lock:
            try:
                entry = self._doc[section][name]
            except KeyError:
                raise CellError(f"no entry named {name!r} in {section}") \
                    from None
            entry.update(fields)
            self._save_locked()
            return json.loads(json.dumps(entry))

    def delete(self, section: str, name: str) -> None:
        self._entry_section(section)
        with self._lock:
            table = self._doc[section]
            if name not in table:
                raise CellError(f"no entry named {name!r} in {section}")
            if section == "payloads":
                users = [t for t, e in self._doc["tools"].items()
                         if e.get("payload") == name]
                if users:
                    raise CellError(
                        f"payload {name!r} is used by tool(s) "
                        f"{', '.join(sorted(users))}")
            if section in ("tools", "payloads"):
                key = "tool" if section == "tools" else "payload"
                users = [n for n, e in self._doc["end_effectors"].items()
                         if e.get(key) == name]
                if users:
                    raise CellError(
                        f"{key} {name!r} is used by end effector(s) "
                        f"{', '.join(sorted(users))}")
            if section == "end_effectors":
                mounted = self._doc.get("mounted_end_effector") or {}
                if mounted.get("name") == name:
                    raise CellError(
                        f"end effector {name!r} is used: it is the one "
                        f"mounted. Mount another, or record that nothing "
                        f"is mounted, before deleting it")
            if section == "tools":
                users = [f for f, e in self._doc["frames"].items()
                         if e.get("taught_with_tool") == name]
                # Not a refusal: the frame's numbers stand on their own. The
                # caller is told so the provenance gap is not a surprise.
                for f in users:
                    self._doc["frames"][f]["taught_with_tool_deleted"] = True
            del table[name]
            self._save_locked()

    def mounted(self) -> dict[str, Any] | None:
        """Which end effector the gateway last mounted, or None."""
        with self._lock:
            m = self._doc.get("mounted_end_effector")
            return dict(m) if isinstance(m, dict) else None

    def set_mounted(self, record: dict[str, Any] | None) -> None:
        """Record which end effector is on the flange, or that none is."""
        with self._lock:
            if record is not None and record.get("name") not in \
                    self._doc["end_effectors"]:
                raise CellError(
                    f"no entry named {record.get('name')!r} in "
                    f"end_effectors")
            self._doc["mounted_end_effector"] = record
            self._save_locked()

    def set_robot(self, **fields: Any) -> dict[str, Any]:
        """Record which arm this is. Only writes when something changed, so
        refreshing from the controller on every request costs nothing."""
        with self._lock:
            robot = self._doc["robot"]
            changed = {k: v for k, v in fields.items()
                       if v is not None and robot.get(k) != v}
            if not changed:
                return dict(robot)
            robot.update(changed)
            model = robot.get("model")
            if "model" in changed and model in ARMS:
                robot["rated_payload_kg"] = ARMS[model]["rated_payload_kg"]
                robot["max_payload_kg"] = ARMS[model]["max_payload_kg"]
            self._save_locked()
            return dict(robot)

    # -- sections owned elsewhere ------------------------------------------
    def get_section(self, section: str) -> Any:
        if section not in OPEN_SECTIONS:
            raise CellError(f"{section!r} is not an open section")
        with self._lock:
            return json.loads(json.dumps(self._doc.get(section, {})))

    def put_section(self, section: str, value: dict[str, Any]) -> None:
        if section not in OPEN_SECTIONS:
            raise CellError(f"{section!r} is not an open section")
        if not isinstance(value, dict):
            raise CellError(f"{section} must be an object")
        with self._lock:
            self._doc[section] = value
            self._save_locked()


# What a reader can rely on. Served at GET /api/v1/cell/schema.
_POSE = {"type": "array", "items": {"type": "number"},
         "minItems": 6, "maxItems": 6}
_VEC3 = {"type": "array", "items": {"type": "number"},
         "minItems": 3, "maxItems": 3}
_CONTROLLER = {
    "description": "The last write of this entry to the controller. Absent "
                   "when it was never written.",
    "type": "object",
    "properties": {
        "slot": {"type": "integer"},
        "written_at": {"type": "number", "description": "unix seconds"},
        "written": {"description": "the values that were sent"},
        "verified": {
            "enum": [True, False, None],
            "description": "true: read back and equal. false: read back and "
                           "different. null: this firmware cannot be asked."},
        "detail": {"type": "string"},
        "reason": {"type": "string"},
        "by": {"type": "string"},
    },
}
_COMMON = {
    "slot": {"type": ["integer", "null"],
             "description": "controller slot this entry is meant for"},
    "method": {"type": "string"},
    "note": {"type": "string"},
    "reason": {"type": "string", "description": "why it was last changed"},
    "updated_at": {"type": "number"},
    "updated_by": {"type": "string"},
    "controller": _CONTROLLER,
}

SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "FWS cell model",
    "type": "object",
    "required": ["schema_version", "robot", "tools", "frames", "payloads"],
    "properties": {
        "schema_version": {"const": SCHEMA_VERSION},
        "revision": {"type": "integer",
                     "description": "goes up by one on every write"},
        "updated_at": {"type": ["number", "null"]},
        "conventions": {"type": "object"},
        "robot": {
            "type": "object",
            "properties": {
                "name": {"type": ["string", "null"]},
                "model": {"type": ["string", "null"],
                          "description": "fr5, fr20, ..."},
                "hardware": {"type": ["string", "null"]},
                "firmware": {"type": ["string", "null"]},
                "rated_payload_kg": {"type": ["number", "null"]},
                "max_payload_kg": {"type": ["number", "null"]},
            },
        },
        "tools": {
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "required": ["offset", "method"],
                "properties": {
                    **_COMMON,
                    "offset": {**_POSE, "description":
                               "tool point in the flange frame"},
                    "method": {"enum": ["entered", "4-point", "6-point"]},
                    "payload": {"type": ["string", "null"],
                                "description": "name of an entry in payloads"},
                    "quality": {"type": "object"},
                    "points": {"type": "array",
                               "description": "the flange poses it was "
                                              "solved from"},
                },
            },
        },
        "frames": {
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "required": ["pose", "method"],
                "properties": {
                    **_COMMON,
                    "pose": {**_POSE, "description":
                             "frame in the robot base frame"},
                    "method": {"enum": ["entered", "3-point"]},
                    "taught_with_tool": {"type": ["string", "null"]},
                    "quality": {"type": "object"},
                    "points": {"type": "object"},
                },
            },
        },
        "payloads": {
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "required": ["mass_kg", "cog_mm", "method"],
                "properties": {
                    **_COMMON,
                    "mass_kg": {"type": "number", "minimum": 0},
                    "cog_mm": _VEC3,
                    "method": {"enum": ["entered", "parts"]},
                    "parts": {"type": "array"},
                },
            },
        },
        "end_effectors": {
            "type": "object",
            "description": "one record per physical tool",
            "additionalProperties": {
                "type": "object",
                "required": ["tool", "payload"],
                "properties": {
                    "tool": {"type": "string",
                             "description": "name of an entry in tools"},
                    "payload": {"type": "string",
                                "description": "name of an entry in "
                                               "payloads"},
                    "shape": {
                        "type": "array", "maxItems": 8,
                        "description": "capsules and boxes in the flange "
                                       "frame, mm; used by the zone check",
                        "items": {"oneOf": [
                            {"type": "object",
                             "required": ["type", "a", "b", "radius"],
                             "properties": {
                                 "type": {"const": "capsule"},
                                 "a": _VEC3, "b": _VEC3,
                                 "radius": {"type": "number"},
                                 "label": {"type": "string"}}},
                            {"type": "object",
                             "required": ["type", "center", "size"],
                             "properties": {
                                 "type": {"const": "box"},
                                 "center": _VEC3, "size": _VEC3,
                                 "rpy_deg": _VEC3,
                                 "label": {"type": "string"}}},
                        ]},
                    },
                    "signals": {"type": "array", "items": {"type": "string"},
                                "description": "names from the signal map"},
                    "actions": {
                        "type": "object",
                        "description": "named lists of signal writes",
                        "additionalProperties": {
                            "type": "array",
                            "items": {"type": "object",
                                      "required": ["signal", "value"]}}},
                    "force_sensor": {
                        "type": ["object", "null"],
                        "properties": {
                            "payload_kg": {"type": "number"},
                            "payload_cog_mm": {"oneOf": [_VEC3,
                                                         {"type": "null"}]},
                            "reference": {"enum": ["tool", "base"]}}},
                    "library": {"type": "object",
                                "description": "the library entry it was "
                                               "made from, with its sources"},
                    "kind": {"type": "string"},
                    "note": {"type": "string"},
                    "reason": {"type": "string"},
                    "updated_at": {"type": "number"},
                    "updated_by": {"type": "string"},
                    "last_mount": {"type": "object"},
                },
            },
        },
        "mounted_end_effector": {
            "type": ["object", "null"],
            "description": "the end effector the gateway last mounted; "
                           "null when none, or when it was recorded that "
                           "nothing is mounted",
        },
        "zones": {"description": "merged in from zones.json when present"},
        "io": {"type": "object",
               "description": "merged in from io.json when present"},
        "limits": {"type": "object"},
        "recipes": {"type": "object"},
    },
}
