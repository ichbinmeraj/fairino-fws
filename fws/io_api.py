"""Signals over HTTP: the I/O view, the name map, guarded writes, Modbus.

    GET  /api/v1/io                     every controller input and output
    GET  /api/v1/io/signals             the name map (io.json)
    PUT  /api/v1/io/signals             replace the name map
    GET  /api/v1/signals                every named signal with its value
    GET  /api/v1/signals/{name}         one signal
    PUT  /api/v1/signals/{name}         write one output
    GET  /api/v1/modbus/devices         the configured Modbus devices
    GET  /api/v1/modbus/devices/{name}/read   look at a device's tables

WRITES GO BY NAME. An output is written through its name, and only when the
map marks it writable. There is no route here that writes a Modbus address
by number: a machine's start coil is reached as `machine_start` or not at
all, which is the whole point of naming it. The older
PUT /io/digital/outputs/{index} is unchanged.

An output marked `hazard` also needs a reason to leave its safe value.
A write needs the motion lease and confirm=true, like every output write in
the gateway: an output closes a gripper, starts a spindle, opens a door.
Changing the map needs the config lease, confirm=true and a reason, and is
refused while the gripper definition still uses a name the new map drops.

This layer is for setting a cell up, looking at it and testing it. A
handshake that a running program depends on belongs in that program, on the
controller, where it does not wait on a network.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import Field

from .access import full_access
from .control import LeaseRefused
from .driver import ControllerFault, RobotError, TransportError
from .finite_model import FiniteModel
from .modbus import TABLES, ModbusError
from .signals import SignalError, validate_signals

PREFIX = "/api/v1"


class SignalMapRequest(FiniteModel):
    signals: list[dict[str, Any]] = Field(max_length=400)
    revision: int | None = Field(
        default=None,
        description="the revision this change was made from; refused with "
                    "409 if the map has moved on")
    reason: str = Field(min_length=3, max_length=200,
                        description="why the map changes; kept in the audit "
                                    "trail")
    confirm: bool = Field(default=False)


class SignalWriteRequest(FiniteModel):
    value: float
    confirm: bool = Field(
        default=False,
        description="required: an output can actuate a gripper, a tool or "
                    "a machine")
    reason: str | None = Field(
        default=None, min_length=3, max_length=200,
        description="required when a hazard output is driven to anything "
                    "but its safe value; kept in the audit trail")


def raise_http(e: Exception) -> None:
    """Turn a signal-layer failure into the gateway's usual answers: 4xx for
    a refusal, 502 when a device answered and refused, 503 when it did not
    answer."""
    if isinstance(e, SignalError):
        raise HTTPException(e.status, str(e)) from e
    if isinstance(e, ModbusError):
        raise HTTPException(502 if e.code is not None else 503, str(e)) from e
    if isinstance(e, (TransportError, ControllerFault)):
        raise e                        # the app's handlers answer 503 / 502
    if isinstance(e, RobotError):
        raise HTTPException(502, str(e)) from e
    raise e


def build(get_io, get_gripper, get_control, audit,
          get_settings=None) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["signals"])

    def _lock(domain: str, token: str | None) -> None:
        try:
            get_control().gate(domain, token)
        except LeaseRefused as e:
            raise HTTPException(e.status, str(e)) from e

    def _stop_gaps(io) -> list[dict[str, Any]]:
        safe = get_settings().safety.safe_outputs if get_settings else ()
        return io.store.stop_gaps(safe)

    # ----------------------------------------------------------------- view
    @router.get("/io")
    def io_view(verify: bool = False):
        """Every input and output of the controller, with its name where the
        map has one. Values come from the status frame and are null when it
        is not fresh; `trust` says how far each group can be believed on
        this firmware. With verify=true the inputs are also read over RPC,
        differences are listed, and the result counts as trust evidence."""
        return get_io().controller_view(verify=verify)

    # ------------------------------------------------------------------ map
    @router.get("/io/signals")
    def signal_map():
        """The name map: what a person or a program generator needs to use
        the cell's I/O by name. `lua` is the controller call for a signal."""
        io = get_io()
        doc = io.store.document()
        doc["load_error"] = io.store.load_error
        doc["modbus_devices"] = io.pool.names()
        doc["stop_gaps"] = _stop_gaps(io)
        return doc

    @router.put("/io/signals")
    def replace_signal_map(
            req: SignalMapRequest,
            x_fws_control_token: str | None = Header(default=None)):
        """Replace the whole map. One name per address, one address per
        name; a Modbus signal must sit on a device named in fws.toml."""
        _lock("config", x_fws_control_token)
        if not (req.confirm or full_access()):
            raise HTTPException(400, (
                "changing the signal map changes what every name means to "
                "the programs that use it. Resend with confirm=true"))
        io = get_io()
        try:
            signals = validate_signals(req.signals, io.pool.names(),
                                       io.pool.read_only)
            new_names = {s.name for s in signals}
            used = get_gripper().config().signal_names()
            dropped = sorted(used - new_names)
            if dropped:
                raise SignalError(
                    f"the gripper uses {', '.join(dropped)}. Change the "
                    f"gripper (PUT /api/v1/gripper/config) before removing "
                    f"or renaming them", 409)
            for s in signals:
                if s.name in used and not s.writable:
                    cfg = get_gripper().config()
                    if any(a.signal == s.name
                           for a in (*cfg.close, *cfg.open)):
                        raise SignalError(
                            f"the gripper writes {s.name}; it must stay "
                            f"writable", 409)
            before = {s.name: s for s in io.store.all()}
            revision = io.store.replace(signals, req.revision)
        except SignalError as e:
            raise_http(e)
        after = {s.name: s for s in signals}
        audit("io.signals.replace", revision=revision, reason=req.reason,
              count=len(signals),
              added=sorted(set(after) - set(before)),
              removed=sorted(set(before) - set(after)),
              changed=sorted(n for n in set(after) & set(before)
                             if after[n] != before[n]))
        doc = io.store.document()
        doc["stop_gaps"] = _stop_gaps(io)
        return doc

    # --------------------------------------------------------------- values
    @router.get("/signals")
    def read_signals(rpc: bool = False):
        """Every named signal with its value. By default controller values
        come from the status frame only, so the call is cheap enough to poll;
        rpc=true asks the controller for each input instead."""
        io = get_io()
        return {"revision": io.store.revision,
                "signals": io.read_all(rpc=rpc)}

    @router.get("/signals/{name}")
    def read_signal(name: str):
        """One signal. An input is asked of the controller when the status
        frame cannot be trusted for it. Check `trusted` before acting on
        `value`; a null value means unknown, and `error` says why."""
        try:
            return get_io().read(name)
        except SignalError as e:
            raise_http(e)

    @router.put("/signals/{name}")
    def write_signal(name: str, req: SignalWriteRequest,
                     x_fws_control_token: str | None = Header(default=None)):
        """Write one output by name. The value is in the signal's own terms:
        0 or 1 for digital (after `invert`), engineering units for analog."""
        _lock("motion", x_fws_control_token)
        io = get_io()
        try:
            sig = io.store.get(name)
            io.check_writable(sig)
            if not (req.confirm or full_access()):
                raise HTTPException(400, (
                    f"writing {name} can actuate a gripper, a tool or a "
                    f"machine. Resend with confirm=true"))
            if (sig.needs_reason(req.value) and not req.reason
                    and not full_access()):
                raise HTTPException(400, (
                    f"{name} is marked as a hazard output. Switching it "
                    f"away from its safe value by hand needs a reason; "
                    f"resend with reason"))
            result = io.write(sig, req.value)
        except (SignalError, ModbusError, RobotError) as e:
            raise_http(e)
        audit("signal.write", name=name, value=req.value, source=sig.source,
              kind=sig.kind, index=sig.index, hazard=sig.hazard,
              reason=req.reason)
        return result

    # --------------------------------------------------------------- modbus
    @router.get("/modbus/devices")
    def modbus_devices():
        """The Modbus devices named in fws.toml, and when each last
        answered."""
        return {"devices": get_io().pool.describe()}

    @router.get("/modbus/devices/{name}/read")
    def modbus_read(name: str, table: str, address: int, count: int = 1):
        """Read a device's coils or registers by address, to work out or
        check a signal list. Reading only."""
        if table not in TABLES:
            raise HTTPException(422, f"table is one of {list(TABLES)}")
        if not 0 <= address <= 0xFFFF or not 1 <= count <= 125:
            raise HTTPException(422, "address 0..65535, count 1..125")
        io = get_io()
        if not io.pool.has(name):
            raise HTTPException(404, f"no Modbus device named {name!r}")
        try:
            values = io.pool.client(name).read(table, address, count)
        except ModbusError as e:
            raise_http(e)
        return {"device": name, "table": table, "address": address,
                "values": values}

    return router
