"""GET /api/v1/system/firmware: what firmware this is and how far it is known.

One place that answers, for the controller actually connected: which robot
software it runs, how well FWS knows that release, whether the status frame
it sends fits, and whether each call the gateway sends is in the shape that
release expects. It reads; it changes nothing on the controller.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from . import capabilities as caps_mod
from . import firmware as fw
from . import frames
from .capabilities import PROBES

# Every wire call FWS's own routes send, with the shape(s) it is built in.
# tests/test_firmware.py reads the source and fails if this drifts.
GATEWAY_SENDS: dict[str, tuple[str, ...]] = {
    "ActGripper": ("2",), "DragTeachSwitch": ("1",),
    "FT_Activate": ("1",), "FT_SetRCS": ("2",), "FT_SetZero": ("1",),
    "FileDelete": ("2",), "FileDownload": ("2",), "FileUpload": ("2",),
    "GetAI": ("2",), "GetActualJointPosDegree": ("1",),
    "GetActualTCPNum": ("1",), "GetActualTCPPose": ("1",),
    "GetActualToolFlangePose": ("1",), "GetActualWObjNum": ("1",),
    "GetCurrentLine": ("0",), "GetDI": ("2",), "GetDIConfig": ("0",),
    "GetForceSensorPayload": ("0",), "GetForceSensorPayloadCog": ("0",),
    "GetForwardKin": ("1",), "GetInverseKin": ("3",),
    "GetInverseKinRef": ("3",), "GetTPDStartPose": ("1",),
    "GetGripperCurPosition": ("0",),
    "GetJointSoftLimitDeg": ("1",),
    # The joint torque comparison (fws/torque_check.py). The vendor's
    # Python SDK for robot software 3.7.6 to 4.0.2 does not send it (in
    # the newest, the function of that name reads the status data); the
    # controller answered it on robot software 3.8.1.1 and 3.8.5.1.
    "GetJointTorques": ("1",),
    "GetLoadedProgram": ("0",),
    "GetMotionQueueLength": ("0",), "GetProgramState": ("0",),
    "GetRobotErrorCode": ("0",), "GetRobotInstallAngle": ("0",),
    "GetRobotMotionDone": ("0",), "GetRobotStopOnComDisc": ("1",),
    "GetSlaveFirmVersion": ("0",),
    "GetSlaveHardVersion": ("0",), "GetSoftwareVersion": ("0",),
    "GetTCPOffset": ("1",), "GetTLSEnableState": ("0",),
    "GetTargetPayload": ("1",),
    "GetTargetPayloadCog": ("1",), "GetToolDI": ("2",),
    "GetWObjOffset": ("1",), "ImmStopJOG": ("0",),
    "IsInDragTeach": ("0",),
    "LuaUpLoadUpdate": ("1",), "Mode": ("1",), "MoveGripper": ("10",),
    # Built per firmware by RobotDriver.move_l.
    "MoveL": ("[33]", "13", "12"),
    "PointTableDownload": ("1",), "PointTableSwitch": ("1",),
    "PointTableUpload": ("1",), "ProgramLoad": ("1",), "ProgramRun": ("0",),
    "ProgramStop": ("0",), "ResetAllError": ("0",), "RobotEnable": ("1",),
    "SetAO": ("3",), "SetDO": ("4",), "SetForceSensorPayload": ("1",),
    "SetForceSensorPayloadCog": ("3",), "SetLoadWeight": ("2",),
    "SetRobotStopOnComDisc": ("1",), "SetSpeed": ("1",),
    "SetSysVarValue": ("2",),
    "SetTPDDelete": ("1",), "SetTPDParam": ("5",), "SetTPDStart": ("5",),
    "SetToolAO": ("3",),
    "SetToolCoord": ("6",), "SetToolDO": ("4",), "SetWObjCoord": ("3",),
    "SetWebTPDStop": ("0",),
    "ShutDownRobotOS": ("0",), "SoftwareUpgrade": ("0",),
    "StartJOG": ("6",), "StopMotion": ("0",),
}

FITS = "fits"
DOES_NOT_FIT = "does not fit"
NOT_KNOWN = "not known for this firmware"
NOT_IN_SDK = "not in the vendor SDK for this release"


def call_sheet(version: fw.FirmwareVersion | None) -> list[dict[str, Any]]:
    """Each call the gateway sends, against what this firmware expects."""
    rows = []
    for method, sends in sorted(GATEWAY_SENDS.items()):
        e = fw.expect(method, version)
        if e.known:
            verdict = FITS if any(e.accepts(s) for s in sends) else DOES_NOT_FIT
        elif e.basis == fw.UNCERTAIN:
            verdict = NOT_KNOWN
        else:
            verdict = NOT_IN_SDK
        rows.append({"method": method, "gateway_sends": list(sends),
                     "expected": list(e.shapes), "basis": e.basis,
                     "since": e.since, "verdict": verdict})
    return rows


def probe_sheet(caps: caps_mod.Capabilities,
                version: fw.FirmwareVersion | None) -> list[dict[str, Any]]:
    """Where the live probe and the table disagree. The probe is the
    authority; a disagreement is something worth knowing about this
    firmware, not an error."""
    rows = []
    for feature, method, _ in PROBES:
        state = caps.state(feature)
        e = fw.expect(method, version)
        if state == caps_mod.ABSENT and e.basis in (fw.BY_RELEASE,
                                                    fw.BRACKETED):
            note = (f"the vendor SDK for robot software {e.release} sends "
                    f"{method}, but this controller does not answer it")
        elif state == caps_mod.AVAILABLE and e.basis == fw.NOT_YET:
            note = (f"the vendor SDK first sends {method} for robot software "
                    f"{e.since}, but this controller already answers it")
        else:
            continue
        rows.append({"feature": feature, "method": method, "probe": state,
                     "table": e.basis, "since": e.since, "note": note})
    return rows


def tie_frame_to_firmware(driver: Any, telemetry: Any) -> None:
    """Tell the status reader which firmware its frames come from, so
    evidence gathered about one firmware is dropped when another shows up
    with the same frame length. Cheap; safe to call on every poll."""
    software = getattr(driver, "software", None)
    trust = getattr(telemetry, "trust", None)
    if not software or trust is None:
        return
    snap = telemetry.snapshot()
    frame_len = snap.get("frame_len")
    if isinstance(frame_len, int):
        trust.set_software(frame_len, software)
    elif snap.get("source") == "cnde":
        # No frame length to key on: the named source keeps what its
        # comparisons have shown for one robot software.
        trust.set_software(None, software)


def build(get_driver: Any, get_telemetry: Any, get_capabilities: Any,
          ) -> APIRouter:
    router = APIRouter(prefix="/api/v1/system", tags=["system"])

    @router.get("/firmware")
    def firmware(refresh: bool = False) -> dict[str, Any]:
        """Which robot software the controller runs and how far FWS knows it.

        `level` is one of verified, documented, between, newer, older,
        unknown. `calls` lists every wire call the gateway sends with the
        shape this firmware expects; a row that does not fit is a call the
        gateway refuses to send here. `frame` says whether the 8083 status
        frame has the length this firmware should send. `refresh=true`
        reads the version from the controller again."""
        driver, telemetry = get_driver(), get_telemetry()
        version = driver.detect_firmware(force=refresh)
        tie_frame_to_firmware(driver, telemetry)
        seen = telemetry.snapshot().get("frame_len")
        frame = fw.frame_check(version, seen if isinstance(seen, int) else None)
        frame["layout_known"] = (seen in frames.known_lengths()
                                 if isinstance(seen, int) else None)
        calls = call_sheet(version)
        out = fw.report(driver.software, version)
        out.update(
            frame=frame,
            calls=calls,
            refused_here=[c["method"] for c in calls
                          if c["verdict"] in (DOES_NOT_FIT, NOT_KNOWN)
                          and fw.refusal(
                              c["method"], _as_args(c["gateway_sends"][0]),
                              version, driver.trust_unlisted_firmware,
                              moves=c["method"] in _motion_calls())],
            probe_differences=probe_sheet(get_capabilities(), version),
            trust_unlisted_firmware=driver.trust_unlisted_firmware,
            command_encryption=command_encryption(driver, version),
        )
        return out

    return router


#: Robot software 4.0.0 added encryption for the command protocol: mutual
#: TLS on 8080 and DTLS on UDP 20007, with client certificates. The vendor's
#: 4.0.2 SDK still reaches XML-RPC 20003 and CNDE 20005 in plain text, reads
#: GetTLSEnableState over XML-RPC, and refuses to connect when its own
#: setting disagrees (error -22). FWS uses neither 8080 nor 20007, so it is
#: not blocked; the state is reported so a person knows what other tools
#: on the cell need. Sources: the vendor's release notes for 4.0.0 and the
#: source of its 4.0.2 SDK.
TLS_FROM = (4, 0, 0)


def command_encryption(driver: Any, version: Any) -> dict[str, Any]:
    """Whether the controller encrypts its command protocol (4.0 and
    later). Reads only, and never queues behind other calls."""
    if version is None:
        return {"applies": None, "enabled": None,
                "note": "the robot software version is not known"}
    if tuple(version.parts) < TLS_FROM:
        return {"applies": False, "enabled": False,
                "note": "this release predates command encryption (4.0.0)"}
    out: dict[str, Any] = {"applies": True, "enabled": None}
    try:
        r = driver._call("GetTLSEnableState", lock_wait_s=0.5)
        code = r[0] if isinstance(r, list) else r
        if code == 0 and isinstance(r, list) and len(r) > 1:
            out["enabled"] = int(r[1]) == 1
        else:
            out["error"] = f"GetTLSEnableState returned {r!r}"
    except Exception as e:  # reported, never raised: this is information
        out["error"] = f"{type(e).__name__}: {e}"
    out["note"] = (
        "FWS talks XML-RPC on 20003 and status on 8083 or 20005, which stay "
        "plain text. With encryption on, tools that use 8080 or UDP 20007 "
        "(the vendor SDKs) need the controller's client certificates.")
    return out


def _motion_calls() -> frozenset[str]:
    from .driver import MOTION_CALLS
    return MOTION_CALLS


def _as_args(shape: str) -> tuple[Any, ...]:
    """Placeholder arguments of the given shape, for asking refusal()."""
    if shape.startswith("["):
        return ([0] * int(shape[1:-1]),)
    return (0,) * int(shape)
