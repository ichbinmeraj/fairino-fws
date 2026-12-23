"""The controller profile: one document with everything a program generator
or a local agent must know about THIS controller (knowledge base 14 sec. 11).

Today these facts live in several modules -- the call shapes per firmware,
the measured Lua table, the status-frame layout and its field trust, the
fault table and how far it applies, the calls that must never be sent. An
agent that writes a program for this arm, or watches it, needs all of them
together and needs to know which are measured and which are only documented.
This route collects them; it reads only what the gateway already holds plus
the version and model the controller reports.

    GET /api/v1/system/profile

The shape is versioned (`profile_version`) so a fleet agent can rely on it.
"""
from __future__ import annotations

import contextlib
import time
from typing import Any

from fastapi import APIRouter

from . import arms, frames, heartbeat, support_matrix
from . import faults as faults_mod
from . import firmware as fw
from .driver import RobotError
from .firmware_api import DOES_NOT_FIT, FITS, call_sheet
from .force_control import OFF_CALL
from .protocol.commands import COMMANDS
from .protocol.lua_firmware import LUA_FIRMWARE

PROFILE_VERSION = 1

#: Things that froze or wedged a controller on site (knowledge base 14 sec.
#: 9). Every generator and agent must avoid them; most are also refused by
#: the gateway itself.
NEVER_DO = (
    "XML-RPC introspection (system.listMethods): left the controller needing "
    "a restart",
    "GetLuaList / GetLuaListPrepare / GetLuaNameWithID: wedge the RPC channel "
    "until a restart",
    "ShutDownRobotOS: no remote way back on",
    "upload or load a program while one runs or is paused: stopped it "
    "mid-move, once wedged the controller",
    "two file transfers at once: they collide on the one transfer slot",
    "a blocking move over RPC (blend -1): holds the one connection, so no "
    "stop gets through",
    "a replay at a very low global speed: the controller answered nothing for "
    "22 minutes",
)


def _lua(software: str | None) -> dict[str, Any]:
    key = None
    if software:
        for k in LUA_FIRMWARE:
            if k.lstrip("vV") in str(software):
                key = k
                break
    # Argument counts measured on an arm with exactly this build, or None.
    # A program generator must write these counts, not the manual's.
    counts = support_matrix.lua_calls_as_dict(
        fw.FirmwareVersion.parse(software))
    if key is None:
        return {"measured_on": None, "measured_firmware": sorted(LUA_FIRMWARE),
                "argument_counts": counts,
                "note": "no Lua table measured for this robot software: "
                        "every call shape in a generated program is unproven"
                        + (", except the counts in argument_counts"
                           if counts else "")}
    table = LUA_FIRMWARE[key]
    return {
        "measured_on": key,
        "argument_counts": counts,
        "present": sorted(n for n, a in table.items() if a.present),
        "absent": sorted(n for n, a in table.items() if not a.present),
        "arity_differs_from_manual": {
            n: a.documented_arity for n, a in table.items()
            if a.present and a.status == "wrong_arity"},
        "note": "present means the compiler resolved the name; it does not "
                "mean the call is safe or that its arguments are in the "
                "manual's order",
    }


def _faults(software: str | None) -> dict[str, Any]:
    series = faults_mod._series(software)
    key = faults_mod._key(series) if series else None
    older = series is not None and series[:3] < faults_mod.TABLE_FIRMWARE
    return {
        "table_firmware": ".".join(map(str, faults_mod.TABLE_FIRMWARE)),
        "applies": ("unknown firmware" if series is None
                    else "uncertain: older firmware" if older else "documented"),
        "not_in_this_firmwares_manual": sorted(
            f"{m}/{s}" for m, s in faults_mod.NOT_IN_MANUAL.get(key or "", ())),
        "observed": sorted(f"{m}/{s}" for m, s in faults_mod.OBSERVED),
        "decode": "GET /api/v1/errors/faults",
    }


def build(get_driver, get_telemetry) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["system"])

    @router.get("/system/profile")
    def profile():
        """Everything a program generator or an agent must know about this
        controller, in one versioned document. Read-only."""
        d, t = get_driver(), get_telemetry()
        version = None
        model = None
        with contextlib.suppress(RobotError, OSError):
            version = d.detect_firmware()
        with contextlib.suppress(RobotError, OSError, ValueError, TypeError):
            model = d.version().hardware
        software = getattr(d, "software", None)
        snap = t.snapshot()
        seen = snap.get("frame_len")
        layout = frames.layout_for(seen) if isinstance(seen, int) else None
        calls = call_sheet(version)
        out: dict[str, Any] = {
            "profile_version": PROFILE_VERSION,
            "generated_at": time.time(),
            "arm": arms.describe(model),
            "firmware": fw.report(software, version),
            "support": support_matrix.summary(software, version),
            "status_frame": {
                "length": seen,
                "layout": layout.label if layout else None,
                "known_lengths": frames.known_lengths(),
                "trust": snap.get("trust"),
                "rule": "an unknown length means unknown fields; a frame "
                        "older than ~0.3 s means unknown, never stopped",
            },
            "rpc": {
                "fits": sorted(c["method"] for c in calls
                               if c["verdict"] == FITS),
                "does_not_fit": sorted(c["method"] for c in calls
                                       if c["verdict"] == DOES_NOT_FIT),
                "not_known": sorted(c["method"] for c in calls
                                    if c["verdict"] not in (FITS, DOES_NOT_FIT)),
                "detail": "GET /api/v1/system/firmware",
            },
            "lua": _lua(software),
            "faults": _faults(software),
            "refused_calls": sorted(n for n, c in COMMANDS.items()
                                    if c.danger == "refused"),
            "never_do": list(NEVER_DO),
            "stops_without_the_gateway": {
                "controller_comms_loss_stop": "from robot software 3.9.4 "
                                              "(SetRobotStopOnComDisc)",
                "program_heartbeat": {"in_generated_programs": heartbeat.active(),
                                      "proven": False},
            },
            "force_control": {
                "off_call_measured": any(k in str(software or "")
                                         for k in OFF_CALL),
                "readable": False,
                "state": "GET /api/v1/force/control",
            },
        }
        return out

    @router.get("/system/support")
    def support():
        """Which robot software FWS supports, what each Fairino release
        changes for it, and where this controller sits. Read-only."""
        d = get_driver()
        version = None
        with contextlib.suppress(RobotError, OSError):
            version = d.detect_firmware()
        return support_matrix.report(getattr(d, "software", None), version)

    return router
