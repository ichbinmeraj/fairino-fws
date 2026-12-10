"""I/O names, and switching an output by its name.

    GET    /api/v1/io/map                    every named channel, live values
                                             where the status frame has them,
                                             and hazard outputs the stop
                                             routine does not cover
    PUT    /api/v1/io/map/{kind}/{index}     name a channel
    DELETE /api/v1/io/map/{kind}/{index}     remove the name
    PUT    /api/v1/io/named/{name}           switch an output by name

Switching by name is the guarded way to force an output by hand: the caller
says "spray_valve", not "3", needs the motion lease and a confirmation, and
for an output marked as a hazard also a written reason. The older
`PUT /io/digital/outputs/{index}` still exists for programs that know their
wiring; it does not know which outputs are hazards.

Live values come from the status frame and carry their age. An input or
output is shown only when that field of the frame is trusted on this firmware
(fws/trust.py) and the frame is fresh; otherwise the value is null, which
means unknown, never "off".
"""
from __future__ import annotations

import time
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from . import frames, iomap
from .access import full_access
from .control import LeaseRefused
from .driver import RobotError
from .telemetry import FRESH_S

PREFIX = "/api/v1"

Kind = Literal["di", "do", "tool_di", "tool_do", "ai", "ao", "tool_ai",
               "tool_ao"]

# kind -> (status key, trust key) for the bit masks in the status frame.
_LIVE = {"di": ("digital_in", "digital_in"),
         "do": ("digital_out", "digital_out"),
         "tool_di": ("tool_di", "tool_di"),
         "tool_do": ("tool_do", "tool_do")}


class ChannelBody(BaseModel):
    name: str
    note: str = Field(default="", max_length=300)
    hazard: bool = Field(
        default=False,
        description="switching this output can hurt someone or spoil a part")
    safe_value: float = Field(default=0.0, ge=0, le=100)
    by: str = Field(default="", max_length=80)
    reason: str = Field(default="", max_length=300)


class NamedOutputBody(BaseModel):
    value: float = Field(ge=0, le=100,
                         description="digital: 0 or 1. analog: percent")
    confirm: bool = False
    reason: str = Field(default="", max_length=300,
                        description="required for a hazard output")


def build(get_driver, get_telemetry, get_settings, get_control,
          audit) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["io"])

    def _map() -> iomap.IoMap:
        return iomap.io_map(get_settings().server.data_dir)

    def _gate(domain: str, token: str | None) -> None:
        try:
            get_control().gate(domain, token)
        except LeaseRefused as e:
            raise HTTPException(e.status, str(e)) from e

    def _live() -> tuple[dict[str, int | None], float | None]:
        snap = get_telemetry().snapshot()
        ts = snap.get("ts")
        age = None if not ts else time.time() - ts
        status = snap.get("status") or {}
        trust = snap.get("trust") or {}
        masks: dict[str, int | None] = {}
        for kind, (key, tkey) in _LIVE.items():
            value = status.get(key)
            ok = (age is not None and age <= FRESH_S
                  and trust.get(tkey) in frames.TRUSTED
                  and isinstance(value, int))
            masks[kind] = value if ok else None
        return masks, age

    @router.get("/io/map")
    def get_map():
        m = _map()
        masks, age = _live()
        channels = []
        for c in m.all():
            mask = masks.get(c["kind"])
            channels.append({**c, "value": (
                None if mask is None else (mask >> c["index"]) & 1)})
        return {
            "channels": channels,
            "values_age_s": None if age is None else round(age, 2),
            "live_kinds": sorted(k for k, v in masks.items() if v is not None),
            "raw": masks,
            "stop_gaps": iomap.stop_coverage(
                channels, get_settings().safety.safe_outputs),
            "load_error": m.load_error,
            "note": ("value null means unknown: that field of the status "
                     "frame is not trusted on this firmware, or the frame is "
                     "stale. It never means off."),
        }

    @router.put("/io/map/{kind}/{index}")
    def put_channel(kind: Kind, index: int, body: ChannelBody,
                    request: Request,
                    x_fws_control_token: str | None = Header(default=None)):
        """Name a channel. Marking or unmarking an output as a hazard
        changes how it may be forced, so that needs a name and a reason."""
        _gate("config", x_fws_control_token)
        old = _map().get(kind, index)
        hazard_changed = bool((old or {}).get("hazard")) != body.hazard
        if hazard_changed and not full_access() and (
                len(body.by.strip()) < 2 or len(body.reason.strip()) < 5):
            raise HTTPException(400, (
                "changing whether an output is a hazard needs `by` (who) and "
                "`reason` (why)"))
        try:
            entry = _map().put(kind, index, name=body.name, note=body.note,
                               hazard=body.hazard, safe_value=body.safe_value)
        except iomap.IoMapError as e:
            raise HTTPException(
                409 if "already names" in str(e) else 422, str(e)) from e
        audit("io.name", kind=kind, index=index, name=body.name,
              hazard=body.hazard, by=body.by or None,
              reason=body.reason or None,
              key=getattr(request.state, "api_key_label", None))
        return entry

    @router.delete("/io/map/{kind}/{index}")
    def delete_channel(kind: Kind, index: int,
                       x_fws_control_token: str | None = Header(default=None)):
        _gate("config", x_fws_control_token)
        old = _map().get(kind, index)
        if old and old.get("hazard") and not full_access():
            raise HTTPException(409, (
                f"{old['name']} is marked as a hazard. Unmark it first (with "
                f"a reason), then remove the name."))
        try:
            _map().delete(kind, index)
        except iomap.IoMapError as e:
            raise HTTPException(404, str(e)) from e
        audit("io.unname", kind=kind, index=index)
        return {"deleted": f"{kind}:{index}"}

    @router.put("/io/named/{name}")
    def set_named(name: str, body: NamedOutputBody,
                  x_fws_control_token: str | None = Header(default=None)):
        """Switch an output by its name."""
        try:
            ch = _map().by_name(name)
        except iomap.IoMapError as e:
            raise HTTPException(404, str(e)) from e
        if not ch["output"]:
            raise HTTPException(422, f"{name} is an input; it cannot be set")
        _gate("motion", x_fws_control_token)
        if not (body.confirm or full_access()):
            what = "a HAZARD output" if ch["hazard"] else "an output"
            raise HTTPException(400, (
                f"{name} is {what} ({ch['kind']} {ch['index']}"
                + (f": {ch['note']}" if ch["note"] else "")
                + "). Resend with confirm=true"))
        to_safe = float(body.value) == float(ch["safe_value"])
        if ch["hazard"] and not to_safe and not full_access() \
                and len(body.reason.strip()) < 5:
            raise HTTPException(400, (
                f"{name} is marked as a hazard and {body.value:g} is not its "
                f"safe value. Forcing it by hand needs a written `reason`. "
                f"Make sure nobody is near the tool."))

        d = get_driver()
        kind, index = ch["kind"], ch["index"]
        digital = kind in ("do", "tool_do")
        if digital and body.value not in (0, 1):
            raise HTTPException(422, "a digital output takes 0 or 1")
        # Recorded before transmission, like every command that acts.
        audit("io.named_output", name=name, kind=kind, index=index,
              value=body.value, hazard=ch["hazard"],
              reason=body.reason or None)
        try:
            if kind == "do":
                rtn = d._call("SetDO", index, int(body.value), 0, 0)
            elif kind == "tool_do":
                rtn = d._call("SetToolDO", index, int(body.value), 0, 0)
            elif kind == "ao":
                rtn = d._call("SetAO", index, body.value * 40.95, 0)
            else:
                rtn = d._call("SetToolAO", index, body.value * 40.95, 0)
        except RobotError as e:
            raise HTTPException(502, str(e)) from e
        code = rtn[0] if isinstance(rtn, list) else rtn
        if code != 0:
            raise HTTPException(502, f"the controller returned error {code}")
        out: dict[str, Any] = {"name": name, "kind": kind, "index": index,
                               "value": body.value, "hazard": ch["hazard"]}
        out["note"] = ("commanded, not confirmed: read the value back from "
                       "GET /io/map if this firmware reports outputs")
        return out

    return router
