"""End effectors: one record per tool, and one step that mounts it.

    GET    /api/v1/cell/end-effectors            every record, which is mounted
    GET    /api/v1/cell/end-effectors/library    known tools, from data sheets
    GET    /api/v1/cell/end-effectors/{name}     one record, resolved, with
                                                 what mounting it would write
    PUT    /api/v1/cell/end-effectors/{name}     save one
    DELETE /api/v1/cell/end-effectors/{name}
    POST   /api/v1/cell/end-effectors/{name}/mount
                                                 write all of it to the
                                                 controller, in order
    POST   /api/v1/cell/end-effectors/unmount    record that nothing is mounted
    POST   /api/v1/cell/end-effectors/{name}/actions/{action}
                                                 run one of its actions

The record and its checks are in fws/end_effectors.py. These routes live on
the setup router (fws/setup_api.py) and use its gates: saving changes a file
and needs a reason; mounting writes to the controller and needs the config
lease held, confirm=true and a reason, and is refused while a program runs
or is paused.

MOUNTING SENDS NOTHING NEW. It is the payload write, then the tool point
write, of the cell model's own apply routes, then (when the record has
them) the force sensor's payload and reference frame as the force routes
send them. What is new is that they go together, in that order, and that
the answer says how far it got: half a tool on the controller must not
look like a whole one, or like none.

MOUNTING MOVES NOTHING and switches no signal. It does not zero a force
sensor either: that is only right with the tool hanging free and the arm
still, which this gateway cannot see.

NOT YET RUN ON A REAL ARM. Every test of the mount step is on the
simulator. The calls it sends are the ones the apply routes already send.
"""
from __future__ import annotations

import time
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import Field

from . import end_effector_library as library
from . import end_effectors as ee
from .access import full_access
from .cell import CellError, CellStore, validate_name
from .driver import RobotError
from .finite_model import FiniteModel
from .modbus import ModbusError
from .signals import SignalError

SECTION = "end_effectors"
RESERVED_NAMES = ("library", "unmount")
KINDS = ("", "gripper", "vacuum", "sander", "spray", "force_sensor", "other")
REFERENCE_CODES = {"tool": 0, "base": 1}

TESTED_ON = ("the mount step has been run on the simulator only, not yet "
             "on a real arm: watch the first one, and compare the pendant's "
             "tool and payload with this answer")


Three = list[float]


class ShapePiece(FiniteModel):
    """One capsule or box of a tool's shape, in the flange frame, mm."""

    type: Literal["capsule", "box"]
    a: Three | None = Field(default=None, min_length=3, max_length=3,
                            description="capsule: one end of its axis")
    b: Three | None = Field(default=None, min_length=3, max_length=3,
                            description="capsule: the other end")
    radius: float | None = Field(default=None, description="capsule: mm")
    center: Three | None = Field(default=None, min_length=3, max_length=3,
                                 description="box: its centre")
    size: Three | None = Field(default=None, min_length=3, max_length=3,
                               description="box: full extents x, y, z")
    rpy_deg: Three | None = Field(
        default=None, min_length=3, max_length=3,
        description="box: its turn in the flange frame, degrees")
    label: str = Field(default="", max_length=60)


class SignalWrite(FiniteModel):
    signal: str = Field(max_length=64)
    value: float


class ForceSensorSettings(FiniteModel):
    payload_kg: float | None = Field(
        default=None, ge=0, le=50,
        description="the mass below the sensor, not the arm's payload")
    payload_cog_mm: Three | None = Field(
        default=None, min_length=3, max_length=3,
        description="its centre of gravity in the sensor's frame")
    reference: Literal["tool", "base"] | None = Field(
        default=None,
        description="the frame readings and force-control axes use")
    note: str = Field(default="", max_length=300)


class EndEffectorBody(FiniteModel):
    library: str | None = Field(
        default=None, max_length=64,
        description="id of a library entry to start from; anything given "
                    "here replaces the library's value")
    tool: str | None = Field(
        default=None, description="name of a tool point already in the "
                                  "cell model (for a taught one)")
    tcp: list[float] | None = Field(
        default=None, min_length=6, max_length=6,
        description="or the tool point itself, [x, y, z, rx, ry, rz] from "
                    "the flange; saved as the tool of the same name")
    tool_slot: int | None = Field(
        default=None, ge=1, le=14,
        description="controller tool number, with tcp")
    payload: str | None = Field(
        default=None, description="name of a payload already in the cell "
                                  "model")
    mass_kg: float | None = Field(
        default=None, ge=0, le=50,
        description="or the total mass on the flange; saved as the payload "
                    "of the same name")
    cog_mm: list[float] | None = Field(
        default=None, min_length=3, max_length=3,
        description="centre of gravity from the flange centre, with "
                    "mass_kg")
    payload_slot: int | None = Field(
        default=None, ge=0, le=14,
        description="controller payload number, with mass_kg")
    shape: list[ShapePiece] | None = Field(
        default=None, max_length=ee.MAX_PRIMITIVES,
        description="capsules {type, a, b, radius} and boxes {type, "
                    "center, size, rpy_deg} in the flange frame, mm")
    signals: list[str] | None = Field(default=None,
                                      max_length=ee.MAX_SIGNALS)
    actions: dict[str, list[SignalWrite]] | None = Field(
        default=None,
        description='named lists of signal writes, e.g. {"close": '
                    '[{"signal": "valve", "value": 1}]}')
    force_sensor: ForceSensorSettings | None = Field(
        default=None,
        description="payload_kg and payload_cog_mm below the sensor, and "
                    "reference 'tool' or 'base'")
    no_force_sensor: bool = Field(
        default=False, description="true removes stored force sensor "
                                   "settings from the record")
    kind: str | None = Field(default=None, max_length=20)
    note: str | None = Field(default=None, max_length=500)
    reason: str = Field(
        min_length=3, max_length=300,
        description="why this is being set or changed; kept with the record")
    overwrite: bool = Field(default=False)


class MountBody(FiniteModel):
    confirm: bool = Field(default=False)
    reason: str = Field(min_length=3, max_length=300)


class UnmountBody(FiniteModel):
    reason: str = Field(min_length=3, max_length=300)


class ActionBody(FiniteModel):
    confirm: bool = Field(
        default=False,
        description="must be true: an action closes a gripper or starts a "
                    "tool on whatever is in front of it")
    reason: str | None = Field(
        default=None, max_length=300,
        description="needed when the action drives a signal the map marks "
                    "as a hazard output away from its safe value")


def extend(router: APIRouter, *, get_store, get_control, audit, who,
           not_held_by_another, must_hold, program_in_the_way, send,
           refresh_robot,
           payload_warnings, apply_tool, apply_payload, apply_body,
           get_signal_io=None) -> None:
    """Add the end effector routes to the setup router. The callables are
    the setup router's own helpers, so one set of gates serves both."""

    def _refuse(e: Exception, status: int = 422):
        raise HTTPException(status, str(e)) from e

    def _name(name: str) -> str:
        try:
            validate_name(name)
        except CellError as e:
            _refuse(e)
        if name in RESERVED_NAMES:
            raise HTTPException(422, f"{name!r} is not available as a name")
        return name

    def _get(section: str, name: Any) -> dict[str, Any] | None:
        if not isinstance(name, str):
            return None
        try:
            return get_store().get(section, name)
        except CellError:
            return None

    # ------------------------------------------------------------ the view
    def _plan(entry: dict[str, Any], tool: dict[str, Any] | None,
              load: dict[str, Any] | None) -> list[dict[str, Any]]:
        """What Mount would send, in order. Built from the stored values,
        so the dialog and the write cannot disagree."""
        steps: list[dict[str, Any]] = []
        if load is not None:
            steps.append({
                "step": "payload", "slot": load.get("slot"),
                "calls": ["SetLoadWeight", "SetLoadCoord"],
                "mass_kg": load.get("mass_kg"), "cog_mm": load.get("cog_mm"),
                "what": "the arm's payload: feeds its dynamic model and "
                        "collision detection"})
        if tool is not None:
            steps.append({
                "step": "tool", "slot": tool.get("slot"),
                "calls": ["SetToolCoord"], "offset": tool.get("offset"),
                "what": "the tool point: every later move and jog uses it. "
                        "On the firmware observed so far this write also "
                        "makes the slot the active tool"})
        fs = entry.get("force_sensor") or {}
        if fs.get("payload_kg") is not None:
            steps.append({
                "step": "force_sensor_payload",
                "calls": ["SetForceSensorPayload"] + (
                    ["SetForceSensorPayloadCog"]
                    if fs.get("payload_cog_mm") is not None else []),
                "mass_kg": fs["payload_kg"],
                "cog_mm": fs.get("payload_cog_mm"),
                "what": "what hangs below the force sensor: feeds the "
                        "sensor's gravity compensation"})
        if fs.get("reference"):
            steps.append({
                "step": "force_sensor_reference", "calls": ["FT_SetRCS"],
                "frame": fs["reference"],
                "what": "the frame force readings and force-control axes "
                        "use"})
        return steps

    def _problems(entry: dict[str, Any], tool: dict[str, Any] | None,
                  load: dict[str, Any] | None) -> list[str]:
        out = []
        if tool is None:
            out.append(f"its tool point {entry.get('tool')!r} is not in "
                       f"the cell model")
        elif tool.get("slot") is None:
            out.append(f"its tool point {entry.get('tool')!r} has no "
                       f"controller slot")
        if load is None:
            out.append(f"its payload {entry.get('payload')!r} is not in "
                       f"the cell model")
        elif load.get("slot") is None:
            out.append(f"its payload {entry.get('payload')!r} has no "
                       f"controller slot")
        return out

    def _missing_signals(entry: dict[str, Any]) -> list[str]:
        if get_signal_io is None:
            return []
        store = get_signal_io().store
        names = set(entry.get("signals") or [])
        for writes in (entry.get("actions") or {}).values():
            names |= {w.get("signal") for w in writes}
        return sorted(n for n in names
                      if isinstance(n, str) and store.find(n) is None)

    def _reason_actions(entry: dict[str, Any]) -> list[str]:
        """The actions that drive a hazard output away from its safe
        value, so the caller knows to ask for a reason first."""
        if get_signal_io is None:
            return []
        store = get_signal_io().store
        out = []
        for act, writes in (entry.get("actions") or {}).items():
            for w in writes:
                sig = store.find(w.get("signal"))
                try:
                    if sig is not None and sig.needs_reason(w.get("value")):
                        out.append(act)
                        break
                except (TypeError, ValueError):
                    continue
        return sorted(out)

    def _view(name: str, entry: dict[str, Any],
              mounted: dict[str, Any] | None) -> dict[str, Any]:
        tool = _get("tools", entry.get("tool"))
        load = _get("payloads", entry.get("payload"))
        notes: list[str] = []
        capsules: list[dict[str, Any]] = []
        try:
            prims = ee.parse_shape(entry.get("shape"))
            notes = ee.shape_notes(prims, (tool or {}).get("offset"))
            capsules = [{"a": [round(v, 1) for v in a],
                         "b": [round(v, 1) for v in b],
                         "radius": round(r, 1)}
                        for a, b, r in ee.shape_capsules(prims)]
        except ee.EndEffectorError as e:
            notes = [f"the stored shape is not usable ({e}); the zone "
                     f"check uses its plain tool capsule instead"]
        if not entry.get("shape"):
            notes.append("no shape: the zone check treats this tool as one "
                         "capsule from the flange to the tool point, with "
                         "the radius zones.tool_radius_mm")
        problems = _problems(entry, tool, load)
        missing = _missing_signals(entry)
        return {
            "name": name, **entry,
            "tool_point": None if tool is None else {
                "name": entry.get("tool"), "offset": tool.get("offset"),
                "slot": tool.get("slot"), "method": tool.get("method"),
                "controller": tool.get("controller")},
            "load": None if load is None else {
                "name": entry.get("payload"), "mass_kg": load.get("mass_kg"),
                "cog_mm": load.get("cog_mm"), "slot": load.get("slot"),
                "warnings": load.get("warnings") or [],
                "controller": load.get("controller")},
            "shape_notes": notes,
            "checked_as_capsules": capsules,
            "missing_signals": missing,
            "actions_needing_reason": _reason_actions(entry),
            "mounted": bool(mounted and mounted.get("name") == name),
            "can_mount": not problems,
            "problems": problems,
            "mount_plan": _plan(entry, tool, load),
        }

    def _mounted_view(store: CellStore) -> dict[str, Any] | None:
        m = store.mounted()
        if m is None:
            return None
        m["note"] = ("the end effector this gateway last mounted. A tool "
                     "changed on the pendant, or by hand, does not show "
                     "here")
        return m

    # --------------------------------------------------------------- reads
    @router.get("/cell/end-effectors")
    def list_end_effectors():
        """Every end effector in the cell model, each with its tool point,
        payload and shape resolved, and which one is mounted."""
        store: CellStore = get_store()
        mounted = store.mounted()
        return {
            "frame": "flange", "units": "mm, degrees, kg",
            "mounted": _mounted_view(store),
            "end_effectors": {
                name: _view(name, entry, mounted)
                for name, entry in sorted(store.entries(SECTION).items())},
            "library": "/api/v1/cell/end-effectors/library",
        }

    @router.get("/cell/end-effectors/library")
    def end_effector_library():
        """Tools people put on FAIRINO arms, with the numbers their data
        sheets give and where each was read. A value no data sheet gave is
        null and named in `not_in_data_sheet`."""
        return {
            "read_on": library.READ_ON,
            "how_read": library.HOW_READ,
            "note": "mass is the tool alone unless an entry says more; a "
                    "shape here is an enclosing capsule derived from the "
                    "outer dimensions, not a data sheet shape",
            "entries": list(library.LIBRARY),
            "fairino_gripper_companies": library.FAIRINO_GRIPPER_COMPANIES,
        }

    @router.get("/cell/end-effectors/{name}")
    def get_end_effector(name: str):
        store: CellStore = get_store()
        try:
            entry = store.get(SECTION, name)
        except CellError as e:
            _refuse(e, 404)
        return _view(name, entry, store.mounted())

    # --------------------------------------------------------------- write
    def _check_signals(signals: list[str],
                       actions: dict[str, list[dict[str, Any]]]) -> None:
        """Against the signal map, now and not at the first use: every
        name exists, and an action writes only writable signals within
        their bounds."""
        if get_signal_io is None:
            if signals or actions:
                raise HTTPException(501, (
                    "this gateway was built without the signal map, so an "
                    "end effector cannot name signals"))
            return
        store = get_signal_io().store
        try:
            for name in signals:
                store.get(name)
            for action, writes in actions.items():
                for w in writes:
                    sig = store.get(w["signal"])
                    if not sig.writable:
                        raise SignalError(
                            f"action {action!r} writes {sig.name}, which "
                            f"is not marked writable in the signal map",
                            422)
                    sig.to_raw(w["value"])
        except SignalError as e:
            raise HTTPException(
                e.status if e.status != 404 else 422, (
                    f"{e}. Name the signal first on the I/O page "
                    f"(PUT /api/v1/io/signals)" if e.status == 404
                    else str(e))) from e

    @router.put("/cell/end-effectors/{name}")
    def put_end_effector(
            name: str, body: EndEffectorBody,
            x_fws_control_token: str | None = Header(default=None)):
        """Save an end effector.

        Its tool point is either a tool already in the cell model (`tool`,
        for one that was taught) or given here (`tcp` and `tool_slot`); its
        payload likewise (`payload`, or `mass_kg`, `cog_mm` and
        `payload_slot`). Given here, they are saved as the tool and the
        payload of the same name, so there is still one copy of each.
        `library` starts from a known tool's data sheet. On an existing
        record (with overwrite=true) anything left out keeps its value.
        """
        not_held_by_another(x_fws_control_token)
        _name(name)
        store: CellStore = get_store()
        old = _get(SECTION, name)
        if old is not None and not body.overwrite:
            raise HTTPException(409, (
                f"{name!r} already exists in end_effectors. Setup data is "
                f"production data; resend with overwrite=true to replace "
                f"it"))
        old = old or {}
        lib = None
        if body.library is not None:
            lib = library.BY_ID.get(body.library)
            if lib is None:
                raise HTTPException(404, (
                    f"no library entry {body.library!r}. See "
                    f"GET /api/v1/cell/end-effectors/library"))
        if body.tool is not None and body.tcp is not None:
            raise HTTPException(422, "give either tool or tcp, not both")
        if body.payload is not None and body.mass_kg is not None:
            raise HTTPException(422, "give either payload or mass_kg, not "
                                     "both")
        if body.kind is not None and body.kind not in KINDS:
            raise HTTPException(422, f"kind must be one of "
                                     f"{', '.join(k for k in KINDS if k)}")
        stamp = {"reason": body.reason, "updated_at": time.time(),
                 "updated_by": who(x_fws_control_token)}

        # ---- the tool point
        new_tool: dict[str, Any] | None = None
        tool_name = body.tool or old.get("tool")
        tcp = body.tcp
        if tcp is None and body.tool is None and not old and lib:
            xyz = lib["tcp_mm"]["value"]
            tcp = None if xyz is None else [*xyz, 0.0, 0.0, 0.0]
        if body.tool is not None:
            if _get("tools", body.tool) is None:
                raise HTTPException(404, f"no tool named {body.tool!r} in "
                                         f"the cell model")
        elif tcp is not None or body.tool_slot is not None:
            tool_name = tool_name or name
            existing = _get("tools", tool_name) or {}
            if tcp is None:
                tcp = existing.get("offset")
            if tcp is None:
                raise HTTPException(422, (
                    "give tcp, the tool point from the flange as "
                    "[x, y, z, rx, ry, rz], or the name of a tool taught "
                    "on the Setup page."
                    + (f" The data sheet of {lib['name']} does not give "
                       f"one" + (f" ({lib['tcp_mm']['note']})"
                                 if lib["tcp_mm"]["note"] else "") + "."
                       if lib else "")))
            slot = (body.tool_slot if body.tool_slot is not None
                    else existing.get("slot"))
            if slot is None:
                raise HTTPException(422, (
                    "give tool_slot: the controller tool number (1-14) "
                    "this tool point is written to when it is mounted"))
            new_tool = {**stamp, "slot": slot, "note": "",
                        "offset": [float(v) for v in tcp],
                        "method": "entered"}
            if lib and body.tcp is None:
                new_tool["note"] = (f"tool point from the library entry "
                                    f"{lib['id']}")
        elif tool_name is None:
            why = ""
            if lib and lib["tcp_mm"]["value"] is None:
                why = (f" The data sheet of {lib['name']} does not give "
                       f"one"
                       + (f" ({lib['tcp_mm']['note']})"
                          if lib["tcp_mm"]["note"] else "") + ".")
            raise HTTPException(422, (
                "an end effector needs a tool point: give tcp and "
                "tool_slot, or the name of a tool taught on the Setup "
                "page." + why))

        # ---- the payload
        new_load: dict[str, Any] | None = None
        load_name = body.payload or old.get("payload")
        mass, cog = body.mass_kg, body.cog_mm
        if body.payload is None and not old and lib:
            if mass is None:
                mass = lib["mass_kg"]["value"]
            if cog is None:
                cog = lib["cog_mm"]["value"]
        if body.payload is not None:
            if _get("payloads", body.payload) is None:
                raise HTTPException(404, f"no payload named "
                                         f"{body.payload!r} in the cell "
                                         f"model")
        elif (mass is not None or cog is not None
              or body.payload_slot is not None):
            load_name = load_name or name
            existing = _get("payloads", load_name) or {}
            if mass is None:
                mass = existing.get("mass_kg")
            if cog is None:
                cog = existing.get("cog_mm")
            if mass is None:
                raise HTTPException(422, "give mass_kg: the total mass on "
                                         "the flange")
            if cog is None:
                raise HTTPException(422, (
                    "give cog_mm: the centre of gravity from the flange "
                    "centre, in mm."
                    + (f" The data sheet of {lib['name']} does not give "
                       f"one: measure it, or estimate it from where the "
                       f"tool balances" if lib else "")))
            slot = (body.payload_slot if body.payload_slot is not None
                    else existing.get("slot"))
            if slot is None:
                raise HTTPException(422, (
                    "give payload_slot: the controller payload number "
                    "(0-14) the mass is written to when it is mounted"))
            refresh_robot()
            new_load = {**stamp, "slot": slot, "note": "",
                        "mass_kg": float(mass),
                        "cog_mm": [float(v) for v in cog],
                        "method": "entered"}
            new_load["warnings"] = payload_warnings(
                new_load["mass_kg"], new_load["cog_mm"], refuse=True)
            if lib and (body.mass_kg is None or body.cog_mm is None):
                new_load["note"] = (
                    f"from the library entry {lib['id']}: "
                    f"{lib['mass_kg']['includes']}")
        elif load_name is None:
            raise HTTPException(422, (
                "an end effector needs a payload: give mass_kg, cog_mm and "
                "payload_slot, or the name of a payload in the cell model. "
                "A tool mounted with the last tool's payload is what this "
                "record exists to prevent"))

        # ---- shape, signals, actions, force sensor
        try:
            raw_shape: Any = (None if body.shape is None else [
                p.model_dump(exclude_none=True) for p in body.shape])
            if raw_shape is None:
                raw_shape = old.get("shape")
            if raw_shape is None and lib:
                raw_shape = lib["shape"]["value"]
            shape = [p.as_dict() for p in ee.parse_shape(raw_shape)]
            signals = ee.parse_signals(
                body.signals if body.signals is not None
                else old.get("signals"))
            actions = ee.parse_actions(
                {k: [w.model_dump() for w in v]
                 for k, v in body.actions.items()}
                if body.actions is not None else old.get("actions"))
            force = (None if body.no_force_sensor
                     else ee.parse_force_sensor(
                         body.force_sensor.model_dump(exclude_none=True))
                     if body.force_sensor is not None
                     else old.get("force_sensor"))
        except ee.EndEffectorError as e:
            _refuse(e)
        if body.signals is not None or body.actions is not None:
            _check_signals(signals, actions)

        # ---- save: the parts first, the record that points at them last
        try:
            if new_load is not None:
                store.put("payloads", load_name, new_load, overwrite=True)
                audit("setup.payloads.save", name=load_name,
                      slot=new_load["slot"], method="entered",
                      reason=body.reason, end_effector=name)
            if new_tool is not None:
                new_tool["payload"] = load_name
                store.put("tools", tool_name, new_tool, overwrite=True)
                audit("setup.tools.save", name=tool_name,
                      slot=new_tool["slot"], method="entered",
                      reason=body.reason, end_effector=name)
            elif (_get("tools", tool_name) or {}).get("payload") != load_name:
                # The tool write carries the payload's slot number, taken
                # from the tool's own entry: keep the two in step.
                store.update("tools", tool_name, payload=load_name)
            entry: dict[str, Any] = {
                **{k: v for k, v in old.items() if k == "last_mount"},
                **stamp,
                "tool": tool_name, "payload": load_name,
                "kind": body.kind if body.kind is not None
                else old.get("kind") or (lib["kind"] if lib else ""),
                "note": body.note if body.note is not None
                else old.get("note", ""),
                "shape": shape, "signals": signals, "actions": actions,
                "force_sensor": force,
            }
            if lib:
                entry["library"] = {
                    "id": lib["id"], "name": lib["name"],
                    "vendor": lib["vendor"], "read_on": library.READ_ON,
                    "sources": lib["sources"],
                    "shape_from_library": body.shape is None
                    and old.get("shape") is None and bool(shape),
                }
            elif old.get("library"):
                entry["library"] = old["library"]
            store.put(SECTION, name, entry, overwrite=True)
        except CellError as e:
            _refuse(e, 409 if "already" in str(e) else 422)
        audit("setup.end_effectors.save", name=name, tool=tool_name,
              payload=load_name, shape_pieces=len(shape),
              library=lib["id"] if lib else None, reason=body.reason)
        return _view(name, entry, store.mounted())

    @router.delete("/cell/end-effectors/{name}")
    def delete_end_effector(
            name: str,
            x_fws_control_token: str | None = Header(default=None)):
        """Forget an end effector. Its tool point and payload stay in the
        cell model, and the controller is not touched."""
        not_held_by_another(x_fws_control_token)
        try:
            get_store().delete(SECTION, name)
        except CellError as e:
            _refuse(e, 404 if "no entry" in str(e) else 409)
        audit("setup.end_effectors.delete", name=name)
        return {"deleted": name, "section": SECTION,
                "note": "the controller was not changed; its tool point "
                        "and payload are still in the cell model"}

    # --------------------------------------------------------------- mount
    @router.post("/cell/end-effectors/unmount")
    def unmount(body: UnmountBody,
                x_fws_control_token: str | None = Header(default=None)):
        """Record that no end effector is mounted. Nothing is sent to the
        controller: its tool and payload stay as they are until another
        tool is mounted or they are changed at the robot. The zone check
        goes back to its plain tool capsule."""
        not_held_by_another(x_fws_control_token)
        store: CellStore = get_store()
        before = store.mounted()
        try:
            store.set_mounted(None)
        except CellError as e:
            _refuse(e)
        audit("setup.end_effectors.unmount",
              name=(before or {}).get("name"), reason=body.reason)
        return {"mounted": None, "was": before,
                "note": "the controller was not changed: it still holds "
                        "the last tool point and payload written to it"}

    @router.post("/cell/end-effectors/{name}/mount")
    def mount(name: str, body: MountBody,
              x_fws_control_token: str | None = Header(default=None)):
        """Mount this tool: write its payload, its tool point and, when it
        has them, its force sensor settings to the controller, in that
        order, and record it as the mounted end effector.

        Needs the config lease held, confirm=true and a reason; refused
        while a program runs or is paused. Moves nothing, switches no
        signal and does not zero a force sensor. If a step fails the
        answer says which steps the controller already took.
        """
        must_hold(x_fws_control_token)
        store: CellStore = get_store()
        try:
            entry = store.get(SECTION, name)
        except CellError as e:
            _refuse(e, 404)
        tool = _get("tools", entry.get("tool"))
        load = _get("payloads", entry.get("payload"))
        problems = _problems(entry, tool, load)
        if problems:
            raise HTTPException(422, (
                f"{name!r} cannot be mounted: " + "; ".join(problems)))
        assert tool is not None and load is not None
        # The stored record is checked again before the first write: a
        # cell.json edited by hand must be refused with nothing written,
        # not fail after the payload and the tool point went out.
        try:
            fs = ee.parse_force_sensor(entry.get("force_sensor")) or {}
        except ee.EndEffectorError as e:
            raise HTTPException(422, (
                f"{name!r} cannot be mounted: its stored force sensor "
                f"settings are not usable ({e}). Nothing was written. Save "
                f"the record again with valid settings")) from e
        plan = _plan(entry, tool, load)
        if not (body.confirm or full_access()):
            raise HTTPException(400, {
                "message": (
                    f"mounting {name!r} writes payload slot "
                    f"{load['slot']} and tool slot {tool['slot']} on the "
                    f"controller"
                    + (", and its force sensor settings"
                       if entry.get("force_sensor") else "")
                    + ". Every later move uses them, and a wrong payload "
                      "weakens collision detection. Resend with "
                      "confirm=true"),
                "plan": plan})
        busy = program_in_the_way()
        if busy:
            raise HTTPException(409, (
                f"a program is {busy}. Stop it before mounting a tool: "
                f"the change would apply mid-path"))
        if (tool.get("payload") or None) != entry.get("payload"):
            store.update("tools", entry["tool"], payload=entry["payload"])

        done: list[dict[str, Any]] = []
        failed: dict[str, Any] | None = None
        warnings: list[str] = []
        actor = who(x_fws_control_token)
        inner = apply_body(confirm=True, reason=(
            f"mount {name}: {body.reason}")[:300])

        def step(label: str, fn) -> Any:
            nonlocal failed
            if failed is not None:
                return None
            try:
                out = fn()
            except HTTPException as e:
                failed = {"step": label, "status": e.status_code,
                          "detail": e.detail}
                return None
            except Exception as e:
                # Whatever went wrong, the steps before this one reached
                # the controller: the answer and the record must say so.
                failed = {"step": label, "status": 502,
                          "detail": f"{type(e).__name__}: {e}"}
                return None
            done.append({"step": label, **(out or {})})
            return out

        def write_payload() -> dict[str, Any]:
            c = apply_payload(entry["payload"], inner,
                              x_fws_control_token)["controller"]
            if c.get("verified") is False:
                raise HTTPException(502, c.get("detail"))
            return {"slot": c.get("slot"), "written": c.get("written"),
                    "verified": c.get("verified"), "detail": c.get("detail")}

        def write_tool() -> dict[str, Any]:
            c = apply_tool(entry["tool"], inner,
                           x_fws_control_token)["controller"]
            if c.get("verified") is False:
                raise HTTPException(502, c.get("detail"))
            return {"slot": c.get("slot"), "written": c.get("written"),
                    "verified": c.get("verified"), "detail": c.get("detail"),
                    "active_tool_after": c.get("active_tool_after")}

        def write_sensor_payload() -> dict[str, Any]:
            send("SetForceSensorPayload", float(fs["payload_kg"]))
            cog = fs.get("payload_cog_mm")
            if cog is not None:
                send("SetForceSensorPayloadCog", *[float(v) for v in cog])
            audit("force.payload", mass_kg=fs["payload_kg"], cog_mm=cog,
                  end_effector=name)
            return {"mass_kg": fs["payload_kg"], "cog_mm": cog}

        def write_reference() -> dict[str, Any]:
            code = REFERENCE_CODES[fs["reference"]]
            send("FT_SetRCS", code, [0.0] * 6)
            # The same record the force routes keep: the controller cannot
            # be asked which frame it uses (GET /force/frame).
            audit("force.reference", frame=fs["reference"], code=code,
                  actor=actor, end_effector=name)
            return {"frame": fs["reference"]}

        step("payload", write_payload)
        tool_out = step("tool", write_tool)
        if fs.get("payload_kg") is not None:
            step("force_sensor_payload", write_sensor_payload)
        if fs.get("reference"):
            step("force_sensor_reference", write_reference)

        record = {"at": time.time(), "by": actor, "reason": body.reason,
                  "done": done, "failed": failed,
                  "complete": failed is None}
        if failed is not None:
            try:
                store.update(SECTION, name, last_mount=record)
            except CellError as e:
                record["cell_model_error"] = str(e)
            audit("setup.end_effectors.mount", name=name, complete=False,
                  done=[d["step"] for d in done], failed=failed["step"],
                  reason=body.reason, actor=actor)
            took = [d["step"] for d in done] or ["nothing"]
            raise HTTPException(502, {
                "message": (
                    f"mounting {name!r} stopped at the {failed['step']} "
                    f"step. The controller already took: "
                    f"{', '.join(took)}. It may now hold parts of two "
                    f"tools: fix the cause and mount again, or set tool "
                    f"and payload at the robot. Which end effector is "
                    f"recorded as mounted was not changed"),
                "done": done, "failed": failed, "plan": plan})

        active_after = (tool_out or {}).get("active_tool_after")
        if active_after is not None and active_after != tool["slot"]:
            warnings.append(
                f"the tool point was written to slot {tool['slot']}, but "
                f"the controller's active tool is {active_after}. Select "
                f"tool {tool['slot']} on the teach pendant or the web app")
        if any(d.get("verified") is None
               for d in done if d["step"] in ("payload", "tool")):
            warnings.append(
                "this robot software could not be asked what a slot "
                "holds, so not every write was read back")
        if fs:
            warnings.append(
                "the force sensor was not zeroed: do that with the tool "
                "hanging free and the arm still (POST /api/v1/force/zero)")
        if entry.get("actions") or entry.get("signals"):
            warnings.append("no signal was switched by mounting")
        pointer = {"name": name, "at": record["at"], "by": actor,
                   "reason": body.reason, "tool": entry["tool"],
                   "tool_slot": tool["slot"], "payload": entry["payload"],
                   "payload_slot": load["slot"],
                   "active_tool_after": active_after}
        try:
            store.update(SECTION, name, last_mount=record)
            store.set_mounted(pointer)
        except CellError as e:
            # The controller HAS been written. Say so rather than fail the
            # request and leave the caller thinking nothing happened.
            record["cell_model_error"] = str(e)
            warnings.append(
                f"the controller was written, but the cell model could "
                f"not record it ({e})")
        audit("setup.end_effectors.mount", name=name, complete=True,
              done=[d["step"] for d in done], reason=body.reason,
              tool_slot=tool["slot"], payload_slot=load["slot"],
              actor=actor)
        return {"mounted": name, "complete": True, "done": done,
                "warnings": warnings, "record": pointer,
                "moved": False, "tested_on": TESTED_ON}

    # ------------------------------------------------------------- actions
    @router.post("/cell/end-effectors/{name}/actions/{action}")
    def run_action(name: str, action: str, body: ActionBody,
                   x_fws_control_token: str | None = Header(default=None)):
        """Run one of the mounted end effector's actions: its list of
        signal writes, in order. Refused for a tool that is not the
        mounted one, so "close" can never reach the wrong tool's valve.
        Needs the motion lease and confirm=true, like the gripper."""
        store: CellStore = get_store()
        try:
            entry = store.get(SECTION, name)
        except CellError as e:
            _refuse(e, 404)
        writes = (entry.get("actions") or {}).get(action)
        if writes is None:
            have = ", ".join(sorted(entry.get("actions") or {})) or "none"
            raise HTTPException(404, (
                f"{name!r} has no action {action!r} (it has: {have})"))
        mounted = store.mounted()
        if not mounted or mounted.get("name") != name:
            raise HTTPException(409, (
                f"{name!r} is not the mounted end effector"
                + (f" ({mounted['name']!r} is)" if mounted else
                   " (none is recorded as mounted)")
                + ". Mount it first: an action only runs on the tool "
                  "that is on the flange"))
        if get_signal_io is None:
            raise HTTPException(501, "this gateway was built without the "
                                     "signal map")
        if not full_access():
            control = get_control()
            if control.held_by("motion") is None:
                raise HTTPException(428, (
                    "hold the 'motion' control lock: a tool that closes or "
                    "starts is motion, and a holder that disappears must "
                    "be stoppable."))
            ok, why = control.check("motion", x_fws_control_token)
            if not ok:
                raise HTTPException(423, why)
            if not body.confirm:
                raise HTTPException(400, (
                    f"{action!r} on {name!r} switches "
                    f"{', '.join(w['signal'] for w in writes)}: a gripper "
                    f"closes on whatever is in it, a tool starts where it "
                    f"is. Resend with confirm=true"))
        missing = _missing_signals(entry)
        if missing:
            raise HTTPException(409, (
                f"{name!r} uses signals that are no longer in the map: "
                f"{', '.join(missing)}"))
        io = get_signal_io()
        from .io_api import raise_http
        # Every write is checked before the first one is sent, so a
        # refusal never follows a write: a valve pair is switched whole or
        # not at all, as far as the gateway can tell beforehand.
        checked = []
        hazard: list[str] = []
        try:
            for w in writes:
                sig = io.store.get(w["signal"])
                io.check_writable(sig)
                sig.to_raw(w["value"])
                if sig.needs_reason(w["value"]):
                    hazard.append(sig.name)
                checked.append((sig, w["value"]))
        except SignalError as e:
            e.args = (f"{e}. Nothing was written",)
            raise_http(e)
        reason = (body.reason or "").strip() or None
        if hazard and reason is None and not full_access():
            raise HTTPException(400, (
                f"{action!r} on {name!r} switches {', '.join(hazard)} away "
                f"from its safe value, and the map marks it as a hazard "
                f"output. That needs a reason; resend with reason. Nothing "
                f"was written"))
        sent: list[dict[str, Any]] = []
        audit("end_effector.action", name=name, act=action,
              values=[{"signal": sig.name, "value": v}
                      for sig, v in checked],
              hazard=hazard, reason=reason)
        for sig, value in checked:
            try:
                io.write(sig, value)
            except (SignalError, RobotError, ModbusError) as e:
                # Say how far it got: a half-switched valve pair is the
                # state a person at the cell needs to know about.
                e.args = (f"{e} (written before this failed: "
                          f"{[d['signal'] for d in sent] or 'nothing'})",)
                raise_http(e)
            sent.append({"signal": sig.name, "value": value})
        return {"end_effector": name, "action": action, "sent": sent}
