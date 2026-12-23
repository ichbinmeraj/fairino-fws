"""Robot status, the status-frame layout, and the controller's own watchdogs.

Reads:
    GET  /api/v1/robot/status               mode, E-stop, faults, I/O,
                                            each with its trust and its age
    GET  /api/v1/telemetry/layout           where each field sits on this
                                            firmware and how far it is trusted
    GET  /api/v1/telemetry/raw              the last raw frames, as hex
    GET  /api/v1/safety/controller-watchdog the controller-side stop on lost
                                            communication

Writes (config lease, audited, reason required):
    POST   /api/v1/telemetry/trust/{key}/attest
    DELETE /api/v1/telemetry/trust/{key}
    PUT    /api/v1/safety/controller-watchdog
    PUT    /api/v1/safety/output-reset

None of this is a safety function. The controller-side watchdog is the
nearest thing to one that software can switch on, because it keeps working
when this gateway and the computer it runs on are gone; it still has to be
tested on each robot before anyone relies on it.
"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import Field

from . import firmware as fw
from . import frames, torque_check
from .control import LeaseRefused
from .driver import ControllerFault, RobotError
from .finite_model import FiniteModel
from .status import robot_status

# SetRobotStopOnComDisc port ids. The gateway holds 8083 open for as long as
# it runs, so losing that connection is what "the gateway is gone" looks like
# from the controller.
PORT_IDS = {8080: 0, 8083: 1, 20002: 2, 20004: 3}
WATCHED_PORT = 8083
WATCHDOG_CACHE_S = 30.0


class AttestRequest(FiniteModel):
    who: str = Field(min_length=2, description="who was at the cell")
    note: str = Field(min_length=5, description="what was done and seen")
    confirm: bool = False


class WatchdogRequest(FiniteModel):
    enable: bool
    confirm_ms: int = Field(
        default=1000, ge=0, le=5000,
        description="how long the connection must be gone before the "
                    "controller stops the robot")
    reason: str = Field(min_length=5)
    confirm: bool = Field(
        default=False, description="must be true to switch the watchdog OFF")


class OutputResetRequest(FiniteModel):
    reset: bool = Field(description="true: the controller drops its outputs "
                                    "whenever the robot stops or pauses")
    reason: str = Field(min_length=5)
    confirm: bool = Field(
        default=False, description="must be true to switch the reset OFF")


def build(get_driver, get_telemetry, get_settings, get_control,
          audit) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["status"])
    cache: dict[str, Any] = {"at": 0.0, "value": None}

    def _lock(domain: str, token: str | None) -> None:
        try:
            get_control().gate(domain, token)
        except LeaseRefused as e:
            raise HTTPException(e.status, str(e)) from e

    # --------------------------------------------------------------- status
    @router.get("/robot/status")
    def status():
        """What the controller reports about itself, judged before it is
        shown. A value is null when the frame is not fresh or when the
        field's position is not trusted on this firmware; `why` says which.
        `trust` is checked, confirmed, documented or contradicted."""
        return robot_status(
            get_telemetry().snapshot(),
            last_set_mode=get_driver().last_set_mode,
            safe_outputs=get_settings().safety.safe_outputs)

    @router.get("/telemetry/layout")
    def layout():
        """Where each field sits in this firmware's status frame, how far it
        is trusted, and the evidence behind that."""
        t = get_telemetry()
        snap = t.snapshot()
        n = snap.get("frame_len")
        lay = frames.layout_for(n) if n else None
        return {
            "source": snap.get("source", "8083"),
            # CNDE only: the fields asked for and accepted by name, any the
            # controller refused, and any type it reported differently.
            "cnde": ({"fields": snap.get("fields"),
                      "refused_fields": snap.get("refused_fields"),
                      "type_notes": snap.get("type_notes"),
                      "bad_frames": snap.get("bad_frames"),
                      "frame_hz": snap.get("frame_hz")}
                     if snap.get("source") == "cnde" else None),
            "frame_len": n,
            "known_lengths": frames.known_lengths(),
            "layout": None if lay is None else lay.label,
            "note": None if lay is None else lay.note,
            "fresh": snap["fresh"],
            "age_s": snap["age_s"],
            "trust": t.trust.levels(n),
            "evidence": t.trust.evidence(n),
            "fields": [] if lay is None else lay.describe(),
            "values": snap.get("status") if snap["fresh"] else None,
            "means": {
                "checked": "compared with the controller's RPC answers on "
                           "this firmware, on site",
                "confirmed": "confirmed at run time: the frame followed "
                             "commands, matched RPC answers, or a person at "
                             "the cell attested it",
                "documented": "position from the vendor manual only; shown, "
                              "but no guard uses it",
                "contradicted": "did not agree with the controller; not "
                                "shown and not used",
                "named": "CNDE: asked for by name and accepted by name by "
                         "the controller, in a frame of exactly the "
                         "configured size",
            },
        }

    @router.get("/telemetry/raw")
    def raw(n: int = 10):
        """The last frames exactly as received (hex). For working out the
        layout of a firmware nobody has seen: capture in two known states and
        compare with tools/frame_diff.py."""
        return {"frames": get_telemetry().raw_frames(max(1, min(n, 64)))}

    @router.post("/telemetry/trust/{key}/attest")
    def attest(key: str, req: AttestRequest,
               x_fws_control_token: str | None = Header(default=None)):
        """Record that a person at the cell saw this field follow the real
        thing, for fields nothing else can confirm (the E-stop).
        From then on guards may use the field.

        For `joint_torque` that is not enough: it claims that the reading
        is N·m at the joint, so it takes a comparison with a known torque
        (docs/joint-torque.md)."""
        _lock("config", x_fws_control_token)
        if not req.confirm:
            raise HTTPException(400, (
                torque_check.ATTESTING if key == "joint_torque" else
                "this makes guards rely on the field; resend with "
                "confirm=true once someone at the cell has seen it follow"))
        t = get_telemetry()
        n = t.snapshot().get("frame_len")
        if t.trust.level(n, key) is None:
            raise HTTPException(404, (
                f"no field '{key}' in this firmware's status frame; see "
                f"GET /api/v1/telemetry/layout"))
        t.trust.attest(n, key, req.who, req.note)
        audit("telemetry.trust.attest", key=key, who=req.who, note=req.note,
              frame_len=n)
        return {"key": key, "trust": t.trust.level(n, key)}

    @router.delete("/telemetry/trust/{key}")
    def forget(key: str, reason: str,
               x_fws_control_token: str | None = Header(default=None)):
        """Drop the stored evidence for a field, back to what the layout
        says. For after a firmware change or a wiring change."""
        _lock("config", x_fws_control_token)
        t = get_telemetry()
        n = t.snapshot().get("frame_len")
        if t.trust.level(n, key) is None:
            raise HTTPException(404, f"no field '{key}' in this layout")
        t.trust.forget(n, key)
        audit("telemetry.trust.forget", key=key, reason=reason, frame_len=n)
        return {"key": key, "trust": t.trust.level(n, key)}

    # ------------------------------------------------- controller watchdog
    def read_watchdog(*, fresh: bool = False) -> dict[str, Any]:
        """The controller's stop-on-lost-communication setting for 8083."""
        now = time.monotonic()
        if (not fresh and cache["value"] is not None
                and now - cache["at"] < WATCHDOG_CACHE_S):
            return cache["value"]
        out: dict[str, Any] = {"port": WATCHED_PORT, "supported": None,
                               "enabled": None, "confirm_ms": None}
        try:
            r = get_driver()._call("GetRobotStopOnComDisc",
                                   [PORT_IDS[WATCHED_PORT]], lock_wait_s=1.0)
            if isinstance(r, list) and r and r[0] == 0 and len(r) >= 3:
                out.update(supported=True, enabled=bool(r[1]),
                           confirm_ms=int(r[2]))
            else:
                out["why"] = f"the controller answered {r!r}"
        except ControllerFault as e:
            out.update(supported=False, why=(
                f"this firmware does not have the setting ({e})"))
        except RobotError as e:
            out["why"] = f"could not ask the controller: {e}"
        out["means"] = (
            "When enabled, the controller itself stops the robot if the "
            "gateway's 8083 connection is gone for confirm_ms: the gateway "
            "crashed, the computer lost power, or the cable was pulled. "
            "Whether it also switches outputs off is a separate setting "
            "(PUT /api/v1/safety/output-reset). Test both on the robot "
            "before relying on them.")
        if out["supported"] is not None:
            cache.update(at=now, value=out)
        return out

    router.read_watchdog = read_watchdog     # for /system/health

    @router.get("/safety/controller-watchdog")
    def watchdog():
        return read_watchdog(fresh=True)

    @router.put("/safety/controller-watchdog")
    def set_watchdog(req: WatchdogRequest,
                     x_fws_control_token: str | None = Header(default=None)):
        """Switch the controller's stop-on-lost-communication on or off for
        the gateway's 8083 connection.

        With it on, restarting the gateway stops the robot too, once the
        connection has been gone for confirm_ms. That is the intent: a
        gateway that is not there cannot stop anything.
        """
        _lock("config", x_fws_control_token)
        if not req.enable and not req.confirm:
            raise HTTPException(400, (
                "switching this off removes the only stop that works when "
                "the gateway is gone; resend with confirm=true"))
        audit("safety.controller_watchdog", enable=req.enable,
              confirm_ms=req.confirm_ms, reason=req.reason)
        try:
            r = get_driver()._call(
                "SetRobotStopOnComDisc",
                [PORT_IDS[WATCHED_PORT], int(req.enable), req.confirm_ms])
        except ControllerFault as e:
            raise HTTPException(501, (
                f"this firmware does not have the setting: {e}")) from e
        code = r[0] if isinstance(r, list) else r
        if code != 0:
            raise HTTPException(502, f"SetRobotStopOnComDisc returned {code}")
        cache["value"] = None
        return {"applied": True, "now": read_watchdog(fresh=True)}

    @router.put("/safety/output-reset")
    def set_output_reset(req: OutputResetRequest,
                         x_fws_control_token: str | None = Header(default=None)):
        """Make the controller drop its control-box outputs whenever the
        robot stops or pauses, and not restore them on resume.

        This is what switches a sander or spray gun off when the stop comes
        from the controller itself, with the gateway gone. The firmware has
        no call to read the setting back, so the answer reports what was
        sent, not what is stored.
        """
        _lock("config", x_fws_control_token)
        if not req.reset and not req.confirm:
            raise HTTPException(400, (
                "switching this off leaves tool outputs on after a "
                "controller-side stop; resend with confirm=true"))
        audit("safety.output_reset", reset=req.reset, reason=req.reason)
        sent: dict[str, Any] = {}
        for method in ("SetOutputResetCtlBoxDO", "SetOutputResetCtlBoxAO"):
            try:
                # One argument up to robot software 3.9.2; 3.9.3 added a
                # second ("reload after a program stop"), kept at 0 here.
                takes = fw.expect(method, get_driver().detect_firmware())
                args = ((int(req.reset),) if "1" in takes.shapes
                        else (int(req.reset), 0))
                r = get_driver()._call(method, *args)
                code = r[0] if isinstance(r, list) else r
                sent[method] = "ok" if code == 0 else f"error {code}"
            except ControllerFault as e:
                sent[method] = f"not on this firmware: {e}"
        if sent["SetOutputResetCtlBoxDO"] != "ok":
            raise HTTPException(502, {"message": (
                "the controller did not accept the digital output reset"),
                "sent": sent})
        return {"applied": True, "reset": req.reset, "sent": sent,
                "readback": "not possible on this firmware"}

    return router
