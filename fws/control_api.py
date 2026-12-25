"""Control-layer API: identity, state, I/O, frames, payload, execution.

Every write goes through the control lock; routes that depend on a firmware
feature check the capability map first and return 501 if it is absent.
"""
from __future__ import annotations

import contextlib
import time
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import Field

from . import arms as arms_mod
from . import faults as fault_table
from .access import full_access
from .control import LeaseRefused
from .driver import NOT_ASKED_WHY, NotAsked, RobotError
from .finite_model import FiniteModel
from .frames import DOCUMENTED, TRUSTED
from .protocol.error_codes import ERROR_CODES, describe
from .status import robot_status
from .stopping import on_a_stop_thread, safe_stop

router = APIRouter(prefix="/api/v1", tags=["control-layer"])

# Program state as the controller reports it.
PROGRAM_STATE = {1: "stopped", 2: "running", 3: "paused"}
# GET /robot/state answers from the status frame and the fault poller.
# When it must ask the controller itself, it asks briefly: a state read
# that waits seconds behind a stuck connect is the stall it exists to show.
POLL_FRESH_S = 2.0
STATE_LOCK_WAIT_S = 0.2
STATE_RPC_TIMEOUT_S = 0.5


class DigitalOutputRequest(FiniteModel):
    value: int = Field(ge=0, le=1)
    confirm: bool = Field(
        default=False,
        description="required: an output can actuate a gripper or a tool")


class AnalogOutputRequest(FiniteModel):
    value: float = Field(ge=0, le=100, description="percent")
    confirm: bool = Field(default=False)


class PayloadRequest(FiniteModel):
    mass_kg: float = Field(ge=0, le=50)
    load_num: int = Field(default=0, ge=0, le=14,
                          description="payload slot; 0 is the default")
    confirm: bool = Field(default=False)


class ToolFrameRequest(FiniteModel):
    """Define a tool (TCP) frame.

    `offset` is the tool centre point relative to the FLANGE centre, in
    mm and degrees: [x, y, z, rx, ry, rz].
    """

    offset: list[float] = Field(min_length=6, max_length=6)
    frame_type: int = Field(default=0, ge=0, le=1,
                            description="0 = tool frame, 1 = sensor frame")
    install: int = Field(default=0, ge=0, le=1,
                         description="0 = on the robot end, 1 = external")
    tool_id: int = Field(default=0, ge=0, le=15)
    load_num: int = Field(default=0, ge=0, le=14)
    confirm: bool = Field(default=False)


class WorkFrameRequest(FiniteModel):
    """Define a work object frame, relative to `ref_frame`."""

    offset: list[float] = Field(min_length=6, max_length=6)
    ref_frame: int = Field(default=0, ge=0, le=14)
    confirm: bool = Field(default=False)


#: Tool-flange digital inputs, by the vendor SDK's range for GetToolDI.
TOOL_DI = (0, 1)


class SpeedRequest(FiniteModel):
    percent: float = Field(gt=0, le=100)


class ModeRequest(FiniteModel):
    mode: Literal["auto", "manual"]
    confirm: bool = Field(
        default=False,
        description="required for auto: auto mode arms remote program starts")


def build(get_driver, get_settings, get_caps, get_control, audit,
          get_abortables=None, get_telemetry=None,
          confirm_outputs=None, get_signals=None,
          get_global_speed=None) -> APIRouter:
    """Resolve dependencies at call time so create_app can rebind them."""

    def _lock(domain: str, token: str | None) -> None:
        try:
            get_control().gate(domain, token)
        except LeaseRefused as e:
            raise HTTPException(e.status, str(e)) from e

    def _cap(feature: str) -> None:
        try:
            get_caps().require(feature)
        except RobotError as e:
            raise HTTPException(501, str(e)) from e

    def _ok(result: Any, method: str) -> list:
        if isinstance(result, list):
            if result[0] != 0:
                raise HTTPException(502, f"{method} returned error {result[0]}")
            return result[1:]
        if result != 0:
            raise HTTPException(502, f"{method} returned error {result}")
        return []

    # ------------------------------------------------------------- errors
    @router.get("/errors")
    def current_errors():
        """The controller's current fault, decoded to code, meaning and
        what to check."""
        d = get_driver()
        try:
            main, sub = d.error_code()
        except RobotError as e:
            raise HTTPException(503, str(e)) from e
        fault = fault_table.describe_fault(main, sub)
        # main/sub keep their old shape ({code, description, known}) but now
        # come from the fault table. They used to be looked up in the SDK
        # return-code table, a different numbering, and so were wrong.
        return {
            "faulted": bool(main or sub),
            "fault": fault,
            "main": ({"code": main, "description": fault["group"],
                      "known": fault["group"] is not None} if main else None),
            "sub": ({"code": sub, "description": fault["description"],
                     "known": fault["known"]} if sub else None),
            "raw": {"main": main, "sub": sub},
            "caveat": fault_table.CAVEAT,
        }

    @router.get("/errors/faults")
    def list_faults(q: str | None = None):
        """Every documented controller fault (main/sub pair): meaning,
        whether a reset clears it, and what to do. This is the table for
        the fault the controller is IN; /errors/codes is the table for what
        an SDK call RETURNS."""
        items = fault_table.table()
        if q:
            needle = q.lower().strip()
            items = [i for i in items
                     if needle == i["code"] or needle == str(i["main"])
                     or needle in (i["description"] or "").lower()
                     or needle in (i["group"] or "").lower()
                     or needle in (i["what_to_do"] or "").lower()]
        return {"total": len(fault_table.FAULTS), "matched": len(items),
                "source": fault_table.SOURCE, "caveat": fault_table.CAVEAT,
                "groups": {str(k): v for k, v in fault_table.GROUPS.items()},
                "faults": items}

    @router.get("/errors/faults/{main}/{sub}")
    def explain_fault(main: int, sub: int):
        return fault_table.describe_fault(main, sub)

    @router.get("/errors/codes")
    def list_error_codes(q: str | None = None, limit: int = 300):
        """The SDK return-code table, searchable: what a CALL answers when it
        fails. Not the controller's fault codes -- those are /errors/faults."""
        items = [describe(c) for c in sorted(ERROR_CODES)]
        if q:
            needle = q.lower()
            items = [i for i in items
                     if needle in (i.get("description") or "").lower()
                     or needle in (i.get("process") or "").lower()
                     or needle == str(i["code"])]
        return {"total": len(ERROR_CODES), "matched": len(items),
                "source": "Fairino command manual V3.9.8, section 10",
                "caveat": ("This controller runs v3.8.5.1, for which no "
                           "manual is published. Meanings are documented "
                           "for V3.9.8 unless marked as observed here."),
                "codes": items[:limit]}

    @router.get("/errors/codes/{code}")
    def explain_code(code: int):
        return describe(code)

    # ---------------------------------------------------------- discovery
    @router.get("/capabilities")
    def capabilities():
        """What this controller actually supports, probed rather than assumed."""
        return get_caps().as_dict()

    @router.post("/capabilities/refresh")
    def capabilities_refresh():
        get_caps().probe()
        return get_caps().as_dict()

    @router.get("/robot")
    def robot_identity():
        """Identity: model, firmware, mounting, and the sub-device versions."""
        d = get_driver()
        caps = get_caps()
        out: dict[str, Any] = {}
        v = _ok(d._call("GetSoftwareVersion"), "GetSoftwareVersion")
        out["model"], out["software"], out["os"] = v[0], v[1], v[2]
        # Which FR arm this is, with its catalogue rating and reach.
        out["arm"] = arms_mod.describe(out["model"])
        if caps.has("identity.install_angle"):
            a = _ok(d._call("GetRobotInstallAngle"), "GetRobotInstallAngle")
            out["install_angle_deg"] = a
        if caps.has("identity.slave_firmware"):
            out["slave_firmware"] = _ok(
                d._call("GetSlaveFirmVersion"), "GetSlaveFirmVersion")
        if caps.has("identity.slave_hardware"):
            out["slave_hardware"] = _ok(
                d._call("GetSlaveHardVersion"), "GetSlaveHardVersion")
        out["axes"] = 6
        return out

    # -------------------------------------------------------------- state
    @router.get("/robot/state")
    def robot_state():
        """Consolidated robot state.

        Motion and pose come from the 8083 stream; the rest via RPC. Telemetry
        age is reported as `stale`.
        """
        from . import app as gw
        d = get_driver()
        snap = gw.telemetry.snapshot()
        # None, not 0: a failed fault query must not read as "no fault"
        # (0 == healthy).
        main: int | None = None
        sub: int | None = None
        # From the status frame when it is fresh and its fields are trusted:
        # no controller call, so this route cannot be held up behind one.
        # While a program runs the controller can ignore connects for
        # seconds, and this route used to wait out each one (17 Dec 2026).
        fresh = bool(snap.get("fresh"))
        trust = snap.get("trust") or {}
        status = snap.get("status") or {}
        # A program running or paused, by the frame (trusted, else as read).
        frame_prog = snap.get("program_state")
        if frame_prog is None:
            frame_prog = snap.get("raw_program_state")
        running = fresh and frame_prog in (2, 3)
        polled = gw._errors
        polled_age = (None if not polled.get("at")
                      else time.time() - polled["at"])
        if (fresh and trust.get("error_codes") in TRUSTED
                and status.get("main_errcode") is not None
                and status.get("sub_errcode") is not None):
            main, sub = int(status["main_errcode"]), int(status["sub_errcode"])
            rpc_ok, source = True, "status frame"
        elif running and polled_age is not None:
            # During a run the controller may ignore connects for seconds,
            # so do not ask it here: the background poller asks twice a
            # second, and its answer (or its failure) costs no wait. One
            # older than POLL_FRESH_S is not the present: unknown.
            source = "poller"
            rpc_ok = bool(polled.get("ok")) and polled_age <= POLL_FRESH_S
            if rpc_ok:
                main, sub = polled.get("main"), polled.get("sub")
        else:
            # Not running: ask, so a fault that latched a moment ago shows.
            source = "rpc"
            try:
                main, sub = d.error_code(lock_wait_s=STATE_LOCK_WAIT_S,
                                         timeout_s=STATE_RPC_TIMEOUT_S)
                rpc_ok = True
            except RobotError:
                rpc_ok = False

        prog = None
        if fresh and snap.get("program_state") is not None:
            code = int(snap["program_state"])
            prog = {"code": code, "name": PROGRAM_STATE.get(code, "unknown"),
                    "source": "status frame", "trust": "confirmed"}
        elif fresh and snap.get("raw_program_state") is not None \
                and trust.get("program_state") == DOCUMENTED:
            # Where the manual puts it, on a firmware where it is not
            # confirmed yet (3.9.8). Labelled, and no RPC to wait on.
            code = int(snap["raw_program_state"])
            prog = {"code": code, "name": PROGRAM_STATE.get(code, "unknown"),
                    "source": "status frame", "trust": "documented"}
        elif get_caps().has("program.state"):
            try:
                code = _ok(d._call("GetProgramState",
                                   lock_wait_s=STATE_LOCK_WAIT_S,
                                   timeout_s=STATE_RPC_TIMEOUT_S),
                           "GetProgramState")[0]
                prog = {"code": code,
                        "name": PROGRAM_STATE.get(code, "unknown"),
                        "source": "rpc", "trust": "rpc"}
            except (RobotError, HTTPException):
                prog = None

        age = None if not snap.get("ts") else round(
            time.time() - snap["ts"], 3)
        return {
            "joints_deg": snap.get("joints"),
            "tcp_pose": snap.get("tcp"),
            # None until the force block is trusted on this source. On CNDE
            # it starts unconfirmed: the reading is then under
            # force_torque_unconfirmed, which no guard should act on.
            "force_torque": snap.get("ft"),
            "force_torque_unconfirmed": snap.get("ft_unconfirmed"),
            "force_torque_trust": (snap.get("trust") or {}).get("ft"),
            # In N·m only once a person has confirmed that it is N·m at
            # the joint (docs/joint-torque.md); None until then. The
            # controller's six numbers are under joint_torque_reported
            # either way, with the level that says which it is.
            "joint_torque_nm": snap.get("joint_torque"),
            "joint_torque_reported": (
                snap.get("joint_torque")
                if snap.get("joint_torque") is not None
                else snap.get("joint_torque_unconfirmed")),
            "joint_torque_trust": (snap.get("trust") or {}).get(
                "joint_torque"),
            # Readings withheld because a number in them is NaN or an
            # infinity (fws/finite.py): why a value above is null although
            # its place in the frame is trusted. Names as in the stream:
            # joints, tcp, joint_torque, ft, and on CNDE status.<name> and
            # dynamics.<name>.
            "not_finite": list(snap.get("not_finite") or []),
            # 20-byte fixed field, so it truncates. Enough to notice the loaded
            # program changed; `program.name` below is authoritative
            # (GetLoadedProgram).
            "loaded_program_truncated": snap.get("loaded_program_truncated"),
            "telemetry": {
                "connected": snap.get("connected", False),
                "age_s": age,
                "stale": age is None or age > 1.0,
                "frames": snap.get("frames", 0),
                "bad_checksum": snap.get("bad_checksum", 0),
                # Frames so far in which a reading was withheld as not
                # finite. It only grows: a reader that looks between two
                # frames can still tell that one was bad.
                "not_finite_frames": snap.get("not_finite_frames", 0),
            },
            "fault": {
                "main": main, "sub": sub,
                # null == UNKNOWN; a caller treating null as falsey treats it
                # as "not confirmed clear".
                "faulted": bool(main or sub) if rpc_ok else None,
                # Whether the controller answered the fault query: asked
                # here, or by the poller under POLL_FRESH_S ago. None when
                # the trusted status frame answered, or the poller's answer
                # is too old to say.
                "rpc_responding": (
                    rpc_ok if source == "rpc"
                    else bool(polled.get("ok")) if source == "poller"
                    and polled_age is not None
                    and polled_age <= POLL_FRESH_S
                    else None),
                "source": source,
                "explain": (fault_table.describe_fault(main, sub)
                            if rpc_ok and (main or sub) else None),
                "age_s": (None if source != "poller"
                          else round(polled_age, 3)),
                "note": None if rpc_ok else (
                    "the fault query failed, so `faulted` is null: FWS does "
                    "NOT know whether the controller is faulted"),
            },
            "program": prog,
            "control": get_control().holders(),
            # Liveness of the disconnect watchdog.
            "control_watchdog": get_control().watchdog(),
        }

    # ---------------------------------------------------------------- I/O
    @router.get("/io/digital/inputs/{index}")
    def digital_input(index: int):
        _cap("io.digital_in")
        v = _ok(get_driver()._call("GetDI", index, 0), "GetDI")
        return {"index": index, "value": int(v[0])}

    @router.get("/io/analog/inputs/{index}")
    def analog_input(index: int):
        _cap("io.analog_in")
        v = _ok(get_driver()._call("GetAI", index, 0), "GetAI")
        return {"index": index, "value": float(v[0])}

    @router.get("/io/tool/digital/inputs/{index}")
    def tool_digital_input(index: int):
        _cap("io.tool_digital_in")
        # The vendor SDK gives the range as 0 to 1. OBSERVED on the FR20
        # (v3.8.1.1), one coincidence and not proof: index 3 answered
        # error 75 in the same second the controller raised 7/7.
        if index not in TOOL_DI:
            raise HTTPException(422, (
                f"tool digital input {index} does not exist: the tool "
                f"flange has inputs {TOOL_DI[0]} and {TOOL_DI[-1]}. The "
                f"controller was not asked."))
        v = _ok(get_driver()._call("GetToolDI", index, 0), "GetToolDI")
        return {"index": index, "value": int(v[0])}

    @router.put("/io/digital/outputs/{index}")
    def set_digital_output(index: int, req: DigitalOutputRequest,
                           x_fws_control_token: str | None = Header(default=None)):
        """Set a digital output. Confirmation required: a DO commonly
        drives a gripper, clamp or tool changer."""
        _lock("motion", x_fws_control_token)
        if not (req.confirm or full_access()):
            raise HTTPException(400, (
                "setting a digital output can actuate a gripper or tool; "
                "resend with confirm=true"))
        _ok(get_driver()._call("SetDO", index, req.value, 0, 0), "SetDO")
        audit("io.digital_output", index=index, value=req.value)
        return {"index": index, "value": req.value}

    @router.put("/io/analog/outputs/{index}")
    def set_analog_output(index: int, req: AnalogOutputRequest,
                          x_fws_control_token: str | None = Header(default=None)):
        _lock("motion", x_fws_control_token)
        if not (req.confirm or full_access()):
            raise HTTPException(400, "resend with confirm=true")
        # The wire takes a 12-bit DAC count, not a percent:
        # SetAO(id, value * 40.95, block). 100% -> 4095.
        _ok(get_driver()._call("SetAO", index, req.value * 40.95, 0), "SetAO")
        audit("io.analog_output", index=index, percent=req.value)
        return {"index": index, "percent": req.value,
                "dac_count": round(req.value * 40.95)}

    # ------------------------------------------------------------- safety
    @router.post("/safety/stop")
    async def safety_stop(reason: str = "unspecified"):
        """Stop everything, in the order that limits damage.

        The same routine as POST /motion/stop and the lease watchdog
        (fws/stopping.py); this route adds a `reason` to the audit line. It
        needs no API key, like /motion/stop.

        THE ORDER IS THE POINT. Configured safe outputs go first
        (config: [safety] safe_outputs), because an arm that has come to rest
        with the tool still firing is not stopped in any sense the operator
        cares about -- on a spray cell it is a ruined part and a continuing
        release. Then the program, so it cannot issue another move into the
        gap; then jogs and motion; then the safe outputs again, because the
        program could have switched them back on before it was stopped.

        Every step runs even if an earlier one fails. A controller that refuses
        one call may honour the next, and abandoning the sequence at the first
        error would leave the arm moving.

        NOT gated by the control lease and NOT confirmable: a stop that can be
        declined because someone else holds the lock is a defect, not a safety
        feature. Always answers 200 with the per-step outcome; read `ok` to
        find out whether it all got through. `link` says what the stop
        waited for on the one connection to the controller, as in
        POST /motion/stop.

        It IS refused in read-only mode, like every other write here. That is
        deliberate and long-standing: a gateway configured to observe must not
        be able to halt a run someone else started. If you need stop, do not
        run read-only.

        NOT an emergency stop. This is a functional stop over a network to a
        controller that has to be listening. The physical E-stop is hardware
        and nothing here substitutes for it.
        """
        def now() -> dict:
            out = safe_stop(get_driver(), get_settings().safety.safe_outputs,
                            get_abortables() if get_abortables else None,
                            signals=get_signals() if get_signals else None)
            sent_at = time.time()  # the readback counts frames newer than this
            audit("safety.stop", reason=reason, results=out["results"],
                  link=out.get("link"))
            readback = (confirm_outputs(sent_at) if confirm_outputs
                        else {"confirmed": None, "outputs": []})
            body = {
                "stop_requested": True,
                "ok": out["ok"],
                "failed": out["failed"],
                "results": out["results"],
                "reason": reason,
                # How long the stop waited for the link to the controller,
                # and behind which call (fws/stopping.py).
                "link": out.get("link"),
                # Read back from status frames newer than the stop. null
                # means "cannot tell on this firmware", never "off".
                "outputs_confirmed": readback["confirmed"],
                "outputs": readback["outputs"],
                "note": (
                    "operational stop, not an emergency stop -- the physical "
                    "E-stop is hardware. A safe output counts as confirmed "
                    "only when a fresh status frame shows it and that field "
                    "is trusted on this firmware."
                ),
            }
            if "warning" in out:
                body["warning"] = out["warning"]
            return body

        # On a thread kept for stops, as POST /motion/stop is.
        return await on_a_stop_thread(now)

    # ------------------------------------------------------------- frames
    @router.get("/frames/tool")
    def tool_frame():
        """Active tool (TCP) frame: which one, and its offset from the flange."""
        _cap("frames.tool_number")
        d = get_driver()
        num = _ok(d._call("GetActualTCPNum", 0), "GetActualTCPNum")[0]
        out: dict[str, Any] = {"active": int(num)}
        if get_caps().has("frames.tool_offset"):
            out["offset"] = _ok(d._call("GetTCPOffset", 0), "GetTCPOffset")
        if get_caps().has("frames.flange_pose"):
            out["flange_pose"] = _ok(
                d._call("GetActualToolFlangePose", 0), "GetActualToolFlangePose")
        return out

    @router.get("/frames/work")
    def work_frame():
        """Active work object frame."""
        _cap("frames.wobj_number")
        d = get_driver()
        num = _ok(d._call("GetActualWObjNum", 0), "GetActualWObjNum")[0]
        out: dict[str, Any] = {"active": int(num)}
        if get_caps().has("frames.wobj_offset"):
            out["offset"] = _ok(d._call("GetWObjOffset", 0), "GetWObjOffset")
        return out

    @router.put("/frames/tool/{frame_id}")
    def set_tool_frame(frame_id: int, req: ToolFrameRequest,
                       x_fws_control_token: str | None = Header(default=None)):
        """Define a tool frame.

        The tool frame is where the controller believes the working point is; a
        wrong value silently shifts every later move and this gateway's own
        pre-flight. Tool frames are numbered 1-15 (work object frames 0-14).
        The active frame is not selected here: Fairino passes tool and
        workpiece numbers with each move.
        """
        _lock("config", x_fws_control_token)
        if not 1 <= frame_id <= 15:
            raise HTTPException(422, (
                "tool frame ids are 1-15 (work object frames are 0-14; the "
                "ranges differ)"))
        if not (req.confirm or full_access()):
            raise HTTPException(400, (
                "defining a tool frame changes where the controller believes "
                "the working point is. Every later move -- and this gateway's "
                "own pre-flight checks -- would shift with it, silently. "
                "Resend with confirm=true"))
        def active_tool() -> int | None:
            try:
                r = get_driver()._call("GetActualTCPNum", 0)
            except Exception:  # a courtesy read; never blocks the write
                return None
            if isinstance(r, list) and len(r) > 1 and r[0] == 0:
                return int(r[1])
            return None

        active_before = active_tool()
        # Wire: SetToolCoord(id, t_coord, type, install, toolID, loadNum)
        _ok(get_driver()._call("SetToolCoord", frame_id,
                               [float(v) for v in req.offset],
                               req.frame_type, req.install,
                               req.tool_id, req.load_num), "SetToolCoord")
        holder = get_control().held_by("config")
        audit("frames.tool", frame_id=frame_id, offset=req.offset,
              frame_type=req.frame_type, install=req.install,
              actor=holder.client_id if holder else "anonymous")
        out: dict[str, Any] = {"frame_id": frame_id, "offset": req.offset,
                               "frame_type": req.frame_type,
                               "note": "pass this tool number with each "
                                       "motion command"}
        # Say which tool is active now: on the FR20 the write itself made
        # the slot active, and a sensor frame as the active TCP moves every
        # jog's working point to the sensor.
        after = active_tool()
        out["active_tool_before"] = active_before
        if after is not None:
            out["active_tool_after"] = after
            if after == frame_id and active_before != frame_id:
                was = ("" if active_before is None
                       else f" (it was {active_before})")
                out["warning"] = (
                    f"tool {frame_id} is now the ACTIVE tool{was}. Jogging "
                    f"and moves without a tool number use it until another "
                    f"tool is written or selected")
        return out

    @router.put("/frames/work/{frame_id}")
    def set_work_frame(frame_id: int, req: WorkFrameRequest,
                       x_fws_control_token: str | None = Header(default=None)):
        """Define a work object frame. Redefining one silently relocates
        every position expressed in it."""
        _lock("config", x_fws_control_token)
        if not 0 <= frame_id <= 14:
            raise HTTPException(422, (
                "work object frame ids are 0-14 (tool frames are 1-15)"))
        if not (req.confirm or full_access()):
            raise HTTPException(400, (
                "redefining a work object frame relocates every position "
                "expressed in it. Resend with confirm=true"))
        # Wire: SetWObjCoord(id, coord, refFrame)
        _ok(get_driver()._call("SetWObjCoord", frame_id,
                               [float(v) for v in req.offset],
                               req.ref_frame), "SetWObjCoord")
        holder = get_control().held_by("config")
        audit("frames.work", frame_id=frame_id, offset=req.offset,
              ref_frame=req.ref_frame,
              actor=holder.client_id if holder else "anonymous")
        return {"frame_id": frame_id, "offset": req.offset,
                "ref_frame": req.ref_frame}

    # ------------------------------------------------------------ payload
    @router.get("/robot/payload")
    def get_payload():
        """The payload the controller holds for the arm.

        While a program runs or is paused the controller is not asked: on
        an FR20 on robot software 3.9.8 it took up to 5 s over this
        question then, with the one link to it held for that long. The
        answer is then the last one it gave, and three more fields say so:
        `not_read` (why), `read_at` (seconds since the epoch) and `age_s`.
        With no earlier answer it is 503."""
        _cap("payload.mass")
        d = get_driver()
        held: list[NotAsked] = []

        def earlier(e: NotAsked, method: str) -> list:
            """The answer from before, for a question that was held back."""
            if e.last is None:
                raise e
            held.append(e)
            return _ok(e.last, method)

        try:
            mass = _ok(d._call("GetTargetPayload", 0), "GetTargetPayload")
        except NotAsked as e:
            mass = earlier(e, "GetTargetPayload")
        out: dict[str, Any] = {"mass_kg": mass[0]}
        if get_caps().has("payload.cog"):
            try:
                out["cog_mm"] = _ok(d._call("GetTargetPayloadCog", 0),
                                    "GetTargetPayloadCog")
            except NotAsked as e:
                out["cog_mm"] = earlier(e, "GetTargetPayloadCog")
        if held:
            oldest = max(held, key=lambda e: e.age_s or 0.0)
            out.update(not_read=NOT_ASKED_WHY, read_at=oldest.at,
                       age_s=round(oldest.age_s or 0.0, 1))
        return out

    @router.put("/robot/payload")
    def set_payload(req: PayloadRequest,
                    x_fws_control_token: str | None = Header(default=None)):
        """Set payload mass. Confirmation required: payload feeds the
        dynamic model and collision detection."""
        _lock("config", x_fws_control_token)
        if not (req.confirm or full_access()):
            raise HTTPException(400, (
                "payload feeds collision detection; a wrong value degrades a "
                "safety-relevant function. Resend with confirm=true"))
        # SetLoadWeight(loadNum, weight). Load 0 is the default payload slot.
        _ok(get_driver()._call("SetLoadWeight", req.load_num, req.mass_kg),
            "SetLoadWeight")
        audit("robot.payload", mass_kg=req.mass_kg, load_num=req.load_num)
        return {"mass_kg": req.mass_kg, "load_num": req.load_num}

    # --------------------------------------------------------------- mode
    @router.get("/robot/mode")
    def robot_mode():
        """Operating mode (auto/manual), as far as it is knowable.

        No RPC reports the mode. The status frame has a mode byte, and it
        is used once it has been seen to follow the gateway's own mode
        commands on this firmware (source `telemetry-8083`). Until then the
        gateway answers with the last mode it set this session, and `reported`
        shows what the unconfirmed byte says. With neither, `mode` is null,
        which means UNKNOWN, not automatic.
        """
        mode = get_driver().last_set_mode
        st = (robot_status(get_telemetry().snapshot(), last_set_mode=mode)
              ["mode"] if get_telemetry else None)
        if st and st["value"] is not None and st["trust"] in TRUSTED:
            return {"mode": st["value"], "source": "telemetry-8083",
                    "trust": st["trust"], "last_set_by_gateway": mode,
                    "agrees": st["agrees"]}
        extra = ({} if not st else
                 {"reported": st["value"], "reported_trust": st["trust"]})
        if mode is not None:
            return {"mode": mode, "source": "last-set-by-gateway", **extra}
        return {"mode": None, "source": (
            "unknown: no RPC reports the mode, the mode byte in the status "
            "frame is not yet confirmed on this firmware, and the gateway "
            "has not set the mode this session"), **extra}

    @router.put("/robot/mode")
    def set_mode(req: ModeRequest,
                 x_fws_control_token: str | None = Header(default=None)):
        """Switch between automatic and manual mode.

        The controller silently ignores program starts in manual mode, so a
        program that "does nothing" when started is usually this switch.
        Switching to auto arms remote program starts and requires
        confirm=true; switching to manual disarms them and does not.
        """
        _lock("motion", x_fws_control_token)
        if req.mode == "auto" and not (req.confirm or full_access()):
            raise HTTPException(400, (
                "auto mode arms remote program starts; resend with "
                "confirm=true"))
        try:
            # Wire command Mode(0 = auto, 1 = manual); tracks last_set_mode.
            get_driver().set_mode(manual=req.mode == "manual")
        except RobotError as e:
            raise HTTPException(503, str(e)) from e
        audit("robot.mode", mode=req.mode)
        return {"mode": req.mode, "applied": True}

    # -------------------------------------------------------------- speed
    @router.put("/robot/speed")
    def set_speed(req: SpeedRequest,
                  x_fws_control_token: str | None = Header(default=None)):
        """Global speed override, percent."""
        _lock("motion", x_fws_control_token)
        _ok(get_driver()._call("SetSpeed", int(req.percent)), "SetSpeed")
        audit("robot.speed", percent=req.percent)
        get_global_speed().remember(int(req.percent))
        return {"percent": int(req.percent)}

    @router.get("/robot/speed")
    def get_speed():
        """The global speed as far as this gateway vouches for it.

        The controller is not asked: FWS knows no command that reads the
        global speed back. `percent` is the value set through this
        gateway, and only while the gateway has kept the controller in
        view since: this gateway process set it, and the status connection
        it had to the controller then is the one it has now. A controller
        that restarts cannot keep that connection.

        Otherwise `known` is false, `percent` is null and `why` says which
        of these it is: never set from here, set before the gateway was
        restarted, set without a status connection, the connection has
        ended since, or the controller's own status says another speed
        (below). `last_set` holds what was last set through this gateway
        either way, for a person to read. Set it again with
        `PUT /robot/speed`.

        `reported` holds what the controller's own status carries, as it
        comes: `speed_scale_auto` and `speed_scale_manual`, the CNDE fields
        the vendor's SDK names as the global speed percentage in automatic
        and in manual mode, with `fresh` and `age_s` of that status.
        Neither is ever taken as the speed (`confirmed` is false):
        `percent` is only ever a value set through this gateway. `reported`
        is null where the status has no such values: the 8083 frame, or a
        controller that refused both fields.

        On robot software 3.9.8, in automatic mode with no program running,
        the automatic-mode value was measured to follow the speed that is
        set, as a fraction of 1. There, and nowhere else, the gateway
        compares it with the speed it set, in status that arrived at least
        2 s after the set. `reported.agrees` is true when the two are
        within half a percent. When they are not it is false, and the
        gateway does not vouch for the speed it set: `known` is false and
        `why` names both values, until the two agree again or the speed is
        set again. Where it did not compare, `agrees` is null and
        `reported.not_compared` says why, and the pendant can change the
        speed without the gateway seeing it, as `note` says."""
        return get_global_speed().read()

    # ---------------------------------------------------- recovered from RPC
    @router.get("/robot/velocity")
    def velocity():
        """Actual and commanded velocity, joint and Cartesian.

        Read over XML-RPC (the SDK's state struct is the wrong shape on this
        firmware). Actual vs commanded distinguishes "not moving" from "told
        not to move", which the 8083 stream cannot.
        """
        d = get_driver()
        out: dict[str, Any] = {}
        for key, method, args in (
            ("joint_deg_s", "GetActualJointSpeedsDegree", (1,)),
            ("tcp_actual", "GetActualTCPSpeed", ()),
            ("tcp_commanded", "GetTargetTCPSpeed", ()),
            ("tcp_actual_composite", "GetActualTCPCompositeSpeed", ()),
            ("tcp_commanded_composite", "GetTargetTCPCompositeSpeed", ()),
        ):
            try:
                out[key] = _ok(d._call(method, *args), method)
            except (RobotError, HTTPException):
                out[key] = None
        out["composite_units"] = "[linear mm/s, angular deg/s]"
        out["source"] = "XML-RPC; not available from the 433-byte stream"
        return out

    @router.get("/robot/pose/flange")
    def flange_pose():
        """Flange pose, before the tool transform (unlike /state, which
        reports the TCP)."""
        try:
            pose = _ok(get_driver()._call("GetActualToolFlangePose", 1),
                       "GetActualToolFlangePose")
        except RobotError as e:
            raise HTTPException(503, str(e)) from e
        return {"flange": [round(v, 4) for v in pose],
                "units": "[x, y, z] mm, [rx, ry, rz] deg",
                "note": "before the tool transform; /state reports the TCP"}

    @router.get("/robot/frames/active")
    def active_frames():
        """Which tool and work frame the pose numbers are expressed in."""
        d = get_driver()
        out: dict[str, Any] = {}
        for key, method in (("tool", "GetActualTCPNum"),
                            ("work", "GetActualWObjNum")):
            try:
                out[key] = _ok(d._call(method, 1), method)[0]
            except (RobotError, HTTPException, IndexError):
                out[key] = None
        return out

    @router.get("/motion/queue")
    def motion_queue():
        """How many motion commands remain queued. Zero with motion_done
        false means the last is executing."""
        d = get_driver()
        try:
            depth = _ok(d._call("GetMotionQueueLength"),
                        "GetMotionQueueLength")[0]
        except (RobotError, HTTPException, IndexError) as e:
            raise HTTPException(503, f"motion queue unavailable: {e}") from e
        done = None
        with contextlib.suppress(RobotError):
            done = bool(_ok(d._call("GetRobotMotionDone"),
                            "GetRobotMotionDone")[0])
        return {"queued": depth, "motion_done": done}

    @router.get("/gripper")
    def gripper():
        """Gripper feedback where available. `fitted` is inferred from a
        non-zero reading (an absent gripper answers with zeros)."""
        d = get_driver()
        out: dict[str, Any] = {}
        for key, method in (("position", "GetGripperCurPosition"),
                            ("speed", "GetGripperCurSpeed"),
                            ("current", "GetGripperCurCurrent"),
                            ("voltage", "GetGripperVoltage"),
                            ("temperature", "GetGripperTemp")):
            try:
                v = _ok(d._call(method), method)
                out[key] = {"id": v[0], "value": v[1]} if len(v) > 1 else None
            except (RobotError, HTTPException):
                out[key] = None
        out["fitted"] = any(
            isinstance(v, dict) and v.get("value") for v in out.values())
        out["note"] = ("`fitted` is inferred from a non-zero reading; an "
                       "absent gripper answers with zeros, not an error")
        return out

    return router
