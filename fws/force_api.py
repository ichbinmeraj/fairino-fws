"""Force and torque: sensing, sensor setup, and where FWS stops.

The gateway owns sensor setup (activate, zero, payload, reference frame, read),
all one-shot with no motion. Force-reactive strategies (constant-force,
insertion, surface finding) wrap motion and belong in the Lua program; see
GET /force/strategies.
"""
from __future__ import annotations

import contextlib
import time
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import Field

from . import force_commission, force_zero, frames, torque_check
from .access import full_access
from .control import LeaseRefused
from .driver import NOT_ASKED_WHY, NotAsked, RobotError
from .finite_model import FiniteModel
from .protocol.lua_bridge import (
    ARGUMENT_ORDER_CONFLICTS,
    FORCE_LUA_ONLY,
    FORCE_RPC_ONLY,
    REFUSE_TO_GENERATE,
)

router = APIRouter(prefix="/api/v1", tags=["force"])


class PayloadRequest(FiniteModel):
    """Payload below the force sensor.

    Distinct from the robot payload at PUT /robot/payload: this feeds the
    sensor's gravity compensation, that feeds the arm's dynamic model. They are
    independent.
    """

    mass_kg: float = Field(ge=0, le=50)
    cog_mm: list[float] | None = Field(
        default=None, min_length=3, max_length=3,
        description="centre of mass [x, y, z] in mm, in the sensor frame")
    confirm: bool = Field(
        default=False,
        description="required: wrong compensation makes every force reading "
                    "wrong, and force readings gate collision detection")


class ZeroRequest(FiniteModel):
    confirm: bool = Field(default=False)


class ReferenceRequest(FiniteModel):
    """Which frame force readings and force-control axes are expressed in."""

    frame: Literal["tool", "base"] = Field(
        description="tool: axes turn with the tool (the sensor frame's "
                    "own axes); base: axes stay fixed to the robot base")
    confirm: bool = Field(
        default=False,
        description="required: FT_Control, FT_Guard and FT_FindSurface "
                    "take their axes from this frame, so a program written "
                    "for one frame pushes along the wrong axis in the other")


class ActivateRequest(FiniteModel):
    state: int = Field(ge=0, le=1, description="0 = off, 1 = on")
    confirm: bool = Field(default=False)


class VerifyRequest(FiniteModel):
    """A known weight hung on the tool, and the reading before and after."""

    known_mass_kg: float = Field(
        gt=0, le=50, description="the mass of the weight, in kg")
    before: list[float] = Field(
        min_length=3, max_length=3,
        description="[fx, fy, fz] in N from GET /sensors/force just before "
                    "the weight was hung, arm still")
    after: list[float] | None = Field(
        default=None, min_length=3, max_length=3,
        description="[fx, fy, fz] in N with the weight hanging. Left out, "
                    "the gateway takes the live reading now")


#: How long the off program gets to run and end.
OFF_SETTLE_S = 3.0

# FT_SetRCS's first argument. The SDK manual lists only these two.
REFERENCE_CODES = {"tool": 0, "base": 1}

# What the sanding work on the FR20 (firmware 3.8.1.1) showed, 16 Dec 2026:
# writing a tool slot with SetToolCoord also makes that slot the active tool.
WRITE_ACTIVATES = ("On the FR20 (robot software 3.8.1.1) writing a tool slot "
                   "also made it the ACTIVE tool, so jogging and every move "
                   "without an explicit tool number then used it. Observed, "
                   "not documented by Fairino.")


class ForceOffRequest(FiniteModel):
    confirm: bool = Field(
        default=False,
        description="required: this replaces the loaded program with a "
                    "one-line program and runs it")


class RestartedRequest(FiniteModel):
    """A person's statement that the controller was power-cycled."""

    confirm: bool = Field(
        default=False,
        description="required: you state the controller itself was "
                    "restarted (not only the gateway or the Pi)")
    note: str = Field(
        min_length=3, max_length=500,
        description="who restarted it and when, for the audit log")


class BlockRequest(FiniteModel):
    confirm: bool = Field(default=False)
    note: str = Field(min_length=3, max_length=500,
                      description="why, for the audit log")


class AllowOnceRequest(FiniteModel):
    program: str = Field(min_length=1, max_length=100,
                         description="the verify program, as named on the "
                                     "controller (e.g. ft_verify_movel.lua)")
    confirm: bool = Field(default=False)
    reason: str = Field(min_length=3, max_length=500)


def _withheld(snap: dict[str, Any], what: str) -> JSONResponse:
    """The answer when the reader withheld a reading because a number in it
    is NaN or an infinity (fws/finite.py).

    503, as whenever the reading is not there: a client that computes with
    the value never meets a null. `not_finite` is the reason in a form a
    program can read.
    """
    return JSONResponse(status_code=503, content={
        "detail": (f"the {what} in the last status frame is not a finite "
                   "number (NaN or infinity)"),
        "not_finite": list(snap["not_finite"])})


def build(get_driver, get_telemetry, get_control, audit,
          get_records=None, get_force_state=None,
          get_data_dir=None, get_torque_comparison=None) -> APIRouter:
    """Resolve dependencies at call time so create_app can rebind them."""

    def _lock(domain: str, token: str | None) -> None:
        try:
            get_control().gate(domain, token)
        except LeaseRefused as e:
            raise HTTPException(e.status, str(e)) from e

    def _ok(result: Any, method: str) -> list:
        if isinstance(result, list):
            if result[0] != 0:
                raise HTTPException(502, f"{method} returned error {result[0]}")
            return result[1:]
        if result != 0:
            raise HTTPException(502, f"{method} returned error {result}")
        return []

    def _call(method: str, *args: Any) -> list:
        try:
            return _ok(get_driver()._call(method, *args), method)
        except RobotError as e:
            raise HTTPException(503, str(e)) from e

    # ------------------------------------------------------------- sensing
    @router.get("/sensors/force")
    def force():
        """Wrist force/torque from the 8083 stream at ~10 Hz.

        These numbers include the tool's weight and are NOT gravity-compensated:
        "RCS" is the reference coordinate system (a frame transform), not
        compensation.
        """
        snap = get_telemetry().snapshot()
        ft = snap.get("ft")
        trust = "confirmed"
        if ft is None and snap.get("ft_unconfirmed") is not None:
            # Shown, labelled: the manual's position for the force block on
            # a firmware where nobody has confirmed it yet (FR20, 429 bytes).
            ft = snap["ft_unconfirmed"]
            trust = "documented"
        if ft is None and "ft" in (snap.get("not_finite") or ()):
            # Withheld by the reader: a number in the force block is NaN or
            # an infinity (the FR20's at a fault, 16 Dec 2026).
            return _withheld(snap, "force reading")
        if ft is None:
            raise HTTPException(503, "no force data in the telemetry stream")
        lay = frames.layout_for(snap.get("frame_len"))
        offset = (lay.fields["ft"].offset
                  if lay is not None and lay.has("ft") else None)
        source = (f"telemetry-8083 offset {offset}"
                  if snap.get("source", "8083") == "8083"
                  else "CNDE ft_sensor_data (TCP 20005)")
        return {
            "trust": trust,
            "trust_note": (
                None if trust == "confirmed" else
                "read from where the vendor manual puts the force block; not "
                "yet confirmed on this firmware, so no guard uses it. Confirm "
                "with POST /api/v1/telemetry/trust/ft/attest once someone has "
                "seen it follow a push on the tool"),
            "force_n": {"fx": ft[0], "fy": ft[1], "fz": ft[2]},
            "torque_nm": {"tx": ft[3], "ty": ft[4], "tz": ft[5]},
            "magnitude_n": round((ft[0] ** 2 + ft[1] ** 2 + ft[2] ** 2) ** 0.5, 4),
            # Not gravity-compensated: "RCS" is a frame transform, and the
            # reading swings with wrist rotation.
            "gravity_compensated": False,
            "what_this_is": ("the sensor reading transformed into the "
                             "reference coordinate system. Tool weight is IN "
                             "these numbers and rotates with the wrist"),
            "frame": "sensor reference frame, set by FT_SetRCS",
            "source": source,
            "raw_available": False,
            "raw_detail": "FT_GetForceTorqueOrigin answers error 3 at every "
                          "arity on v3.8.5.1; the raw block is not in the "
                          "433-byte frame either",
            "if_you_need_gravity_removed": (
                "you must do it yourself, or use the controller's force "
                "CONTROL functions (FT_Control, FT_Guard), which compensate "
                "internally using the payload set at PUT /force/payload. See "
                "GET /force/strategies"),
        }

    def _live():
        snap = get_telemetry().snapshot()
        ft, trust = snap.get("ft"), "confirmed"
        if ft is None and snap.get("ft_unconfirmed") is not None:
            ft, trust = snap["ft_unconfirmed"], "documented"
        still = (snap.get("program_state") in (None, 1)
                 and snap.get("motion_done") in (None, 1, True)
                 and bool(snap.get("fresh", True)))
        joints = snap.get("joints")
        return (list(joints) if joints else None,
                list(ft) if ft is not None else None,
                trust if ft is not None else None, still)

    @router.get("/force/drift")
    def force_drift():
        """How far the sensor has drifted since the gateway last zeroed it.

        Only at the pose it was zeroed in, with the arm still: elsewhere the
        tool's weight changes the reading and the answer is
        `not_comparable`. `warn` from 1 N, `rezero` from 2 N."""
        if get_data_dir is None:
            raise HTTPException(503, "drift tracking is not wired here")
        joints, ft, trust, still = _live()
        return force_zero.drift(force_zero.load(get_data_dir()), joints, ft,
                                still, trust)

    @router.get("/sensors/joint_torques")
    def joint_torques():
        """Per-joint torque as the controller reports it: the drives' own
        reading, independent of the wrist sensor.

        `joint_torque_reported` is the controller's six numbers, whatever
        they measure. `joint_torque_nm` and `unit` are filled only once a
        person who compared the reading with a known torque has attested
        it: the controller's manual calls the number N·m, and on the one
        arm where it was compared with the arm's own weight it was not
        (docs/joint-torque.md).

        `trust` is `documented` until then: the reading is shown, and
        nothing relies on it. `cross_checked_against` says whether it was
        found to hold what the controller's own call answers, which shows
        where the number comes from and not what it measures.
        """
        snap = get_telemetry().snapshot()
        level = (snap.get("trust") or {}).get("joint_torque")
        t = snap.get("joint_torque")
        confirmed = t is not None
        if t is None and snap.get("joint_torque_unconfirmed") is not None:
            # Shown, labelled, as GET /sensors/force does for a force block
            # nobody has confirmed.
            t = snap["joint_torque_unconfirmed"]
        if t is None and "joint_torque" in (snap.get("not_finite") or ()):
            return _withheld(snap, "joint torque reading")
        if t is None and level == frames.CONTRADICTED:
            # There is torque data; it was not believed. Say that, and not
            # that there is none.
            raise HTTPException(503, (
                "the joint torque in this robot software's status data did "
                "not match the controller's own answer, so it is not shown "
                "and not used"))
        if t is None:
            raise HTTPException(503, "no torque data in the telemetry stream")
        if snap.get("source", "8083") == "8083":
            lay = frames.layout_for(snap.get("frame_len"))
            offset = (lay.fields["joint_torque"].offset
                      if lay is not None and lay.has("joint_torque")
                      else None)
            source = (f"telemetry-8083 offset {offset}, divided by 1000 as "
                      f"GetJointTorques answers it")
            where = "read from where the vendor manual puts joint torque"
        else:
            source = "CNDE actual_joint_torque (TCP 20005)"
            where = ("sent by the controller under the name "
                     "actual_joint_torque")
        comparison = (get_torque_comparison() if get_torque_comparison
                      else {"comparing": False, "unanswered": None,
                            "last": None})
        agrees = get_telemetry().trust.agrees(snap.get("frame_len"),
                                              "joint_torque")
        reported = {f"j{i + 1}": t[i] for i in range(6)}
        return {
            "trust": "confirmed" if confirmed else "documented",
            "trust_note": (
                None if confirmed else
                f"{where}; nobody has confirmed what it measures, so "
                f"nothing relies on it. "
                + torque_check.what_is_known(
                    agrees=agrees, comparing=comparison["comparing"],
                    unanswered=comparison["unanswered"])),
            # While it is unconfirmed: what the last turn of the comparison
            # said, in the gateway's own words.
            "last_comparison": None if confirmed else comparison["last"],
            # A unit only on a person's word (POST /telemetry/trust/
            # joint_torque/attest), and the key that names one with it.
            "unit": "N·m" if confirmed else None,
            "unit_note": None if confirmed else torque_check.NO_UNIT,
            "joint_torque_nm": reported if confirmed else None,
            "joint_torque_reported": reported,
            "source": source,
            # On site for the FR5's 433-byte frame; by the gateway's own
            # comparisons elsewhere. Agreement, not confirmation.
            "cross_checked_against": ("GetJointTorques(1)" if agrees
                                      else None),
        }

    # -------------------------------------------------------------- setup
    @router.get("/force/config")
    def force_config():
        """Everything the controller reports about the sensor."""
        out: dict[str, Any] = {}
        for key, method, args in (
            ("sensor", "FT_GetConfig", ()),
            ("payload_kg", "GetForceSensorPayload", ()),
            ("payload_cog_mm", "GetForceSensorPayloadCog", ()),
            ("drag_state", "GetForceAndTorqueDragState", ()),
            ("axle_sensor", "AxleSensorConfigGet", ()),
        ):
            try:
                out[key] = _ok(get_driver()._call(method, *args), method)
            except (RobotError, HTTPException) as e:
                out[key] = {"unavailable": str(getattr(e, "detail", e))}
        out["sensor_fields"] = ["company", "device", "softversion", "bus"]
        return out

    @router.get("/force/payload")
    def get_payload():
        """The sensor's payload compensation and the robot's, side
        by side. They are set by different commands and can
        disagree.

        While a program runs or is paused the controller is not asked for
        the robot's (see GET /robot/payload). `robot_payload_kg` is then
        its last answer, or null, with `robot_payload_not_read`,
        `robot_payload_read_at` and `robot_payload_age_s` beside it. A
        number read now is not compared with one from before: `mismatch`
        is null and `mismatch_not_checked` says why."""
        sensor = _call("GetForceSensorPayload")
        cog = _call("GetForceSensorPayloadCog")
        held: NotAsked | None = None
        try:
            robot: list | None = _ok(
                get_driver()._call("GetTargetPayload", 1), "GetTargetPayload")
        except NotAsked as e:
            held = e
            try:
                robot = (None if e.last is None
                         else _ok(e.last, "GetTargetPayload"))
            except HTTPException:
                robot = None
        except (RobotError, HTTPException):
            robot = None
        s_kg = sensor[0] if sensor else None
        r_kg = robot[0] if robot else None
        # Surface the disagreement: the two payloads are independent, and there
        # is no uncompensated reading on this firmware to catch a mismatch.
        mismatch = None
        if (held is None and s_kg is not None and r_kg is not None
                and abs(s_kg - r_kg) > 0.02):
            mismatch = {
                "sensor_kg": s_kg,
                "robot_kg": r_kg,
                "difference_kg": round(r_kg - s_kg, 4),
                "consequence": (
                    "the force CONTROL functions (FT_Control, FT_Guard) "
                    "compensate using the sensor payload, so a wrong value "
                    "makes a force-guarded move trip at the wrong threshold. "
                    "It does NOT affect GET /sensors/force, which is not "
                    "compensated at all."),
                "how_to_fix": (
                    "set the mass BELOW the sensor with PUT /force/payload -- "
                    "which is not always the robot payload, since a tool "
                    "mounted above the sensor is carried by the arm and not "
                    "seen by it -- then POST /force/zero with the tool "
                    "hanging free and the arm still"),
            }
        out = {
            "sensor_payload_kg": s_kg,
            "sensor_payload_cog_mm": cog,
            "robot_payload_kg": r_kg,
            "mismatch": mismatch,
            "note": "sensor_payload feeds gravity compensation for force "
                    "readings; robot_payload feeds the arm's dynamic model "
                    "and collision detection. Setting one does not set the "
                    "other.",
        }
        if held is not None:
            out.update(
                robot_payload_not_read=NOT_ASKED_WHY,
                robot_payload_read_at=held.at,
                robot_payload_age_s=(None if held.age_s is None
                                     else round(held.age_s, 1)),
                mismatch_not_checked="the arm's payload is " + NOT_ASKED_WHY)
        return out

    @router.put("/force/payload")
    def set_payload(req: PayloadRequest,
                    x_fws_control_token: str | None = Header(default=None)):
        """Tell the sensor what hangs below it. Confirmation
        required: a wrong mass biases every force reading."""
        if not (req.confirm or full_access()):
            raise HTTPException(422, "confirm=true required: wrong "
                                     "compensation silently biases every "
                                     "force reading")
        _lock("config", x_fws_control_token)
        _call("SetForceSensorPayload", float(req.mass_kg))
        if req.cog_mm is not None:
            _call("SetForceSensorPayloadCog", *[float(v) for v in req.cog_mm])
        audit("force.payload", mass_kg=req.mass_kg, cog_mm=req.cog_mm)
        return {"sensor_payload_kg": req.mass_kg,
                "sensor_payload_cog_mm": req.cog_mm}

    @router.post("/force/zero")
    def zero(req: ZeroRequest,
             x_fws_control_token: str | None = Header(default=None)):
        """Tare the sensor. Do this with the tool hanging free and
        the arm still, or contact force is baked into the offset."""
        if not (req.confirm or full_access()):
            raise HTTPException(422, "confirm=true required: zero the sensor "
                                     "only with the tool free and the arm "
                                     "still")
        _lock("config", x_fws_control_token)
        _call("FT_SetZero", 1)
        audit("force.zero")
        if get_data_dir is not None:
            # What the sensor reads just after, at this pose: the baseline
            # GET /force/drift compares against (fws/force_zero.py).
            time.sleep(0.5)
            joints, ft, trust, _ = _live()
            with contextlib.suppress(OSError):
                force_zero.record(get_data_dir(), joints, ft, trust)
        return {"zeroed": True,
                "warning": "readings are now relative to this pose and this "
                           "contact state"}

    @router.post("/force/activate")
    def activate(req: ActivateRequest,
                 x_fws_control_token: str | None = Header(default=None)):
        """Turn the force sensor on or off. Turning it off silently
        removes force-based protection (guards, compliance,
        insertion)."""
        if not (req.confirm or full_access()):
            raise HTTPException(422, "confirm=true required")
        _lock("config", x_fws_control_token)
        _call("FT_Activate", int(req.state))
        audit("force.activate", state=req.state)
        return {"active": bool(req.state)}

    # ------------------------------------------------------- sensor frame
    def _history(kind: str, limit: int = 200) -> list[dict[str, Any]]:
        if get_records is None:
            return []
        with contextlib.suppress(Exception):
            return get_records().events(kind=kind, limit=limit,
                                        newest_first=True)
        return []

    def _read(method: str, *args: Any) -> list | None:
        try:
            r = get_driver()._call(method, *args)
        except Exception:  # a read here is best effort
            return None
        if isinstance(r, list) and r and r[0] == 0:
            return r[1:]
        return None

    def _sensor_frames() -> list[dict[str, Any]]:
        """The tool slots this gateway wrote as sensor frames, by slot."""
        sensors: dict[int, dict[str, Any]] = {}
        typed: set[int] = set()
        for e in _history("frames.tool"):
            d = e.get("data") or {}
            slot = d.get("frame_id")
            if slot is None or int(slot) in typed:
                continue
            typed.add(int(slot))   # newest write wins: a slot later
            if d.get("frame_type") == 1:  # rewritten as a tool is not a sensor
                off = d.get("offset") or [0] * 6
                sensors[int(slot)] = {
                    "slot": int(slot), "offset": off,
                    "mount_angle_deg": off[5] if len(off) > 5 else None,
                    "install": "external" if d.get("install") == 1
                    else "robot end",
                    "written_at": e["ts"], "written_by": e.get("actor")}
        return sorted(sensors.values(), key=lambda r: r["slot"])

    @router.get("/force/frame")
    def force_frame():
        """Where the force sensor sits and which axes its numbers use.

        Two separate settings, often confused:

        - the SENSOR FRAME says where the sensor is mounted: a tool slot
          written with type 1 (sensor), its offset from the flange to the
          sensor's measuring origin, and rz its turn about the flange axis.
          The payload identification (FT_PdIdenRecord) is told which slot.
        - the REFERENCE FRAME (FT_SetRCS) says whether readings and the
          force-control axes turn with the tool or stay fixed to the base.

        Fairino gives no way to read either back, so this answers from this
        gateway's own record of what it wrote, and says when it has none.
        """
        ref_rows = _history("force.reference", 1)
        reference: dict[str, Any] = {"frame": None, "known": False}
        if ref_rows:
            e = ref_rows[0]
            d = e.get("data") or {}
            reference = {"frame": d.get("frame"), "known": True,
                         "set_at": e["ts"], "set_by": e.get("actor")}
        else:
            reference["why"] = (
                "the controller has no command to read this back, and this "
                "gateway has not set it. The SDK examples run with the tool "
                "frame; set it here once so it is known")
        sensors = _sensor_frames()
        active = _read("GetActualTCPNum", 0)
        return {
            "reference": reference,
            "sensor_frames": sensors,
            "sensor_frames_note": (
                "from this gateway's record of PUT /frames/tool with "
                "frame_type 1. A sensor frame set on the teach pendant or "
                "the web app does not show here"),
            "active_tool": int(active[0]) if active else None,
            "sensor": _read("FT_GetConfig"),
            "write_activates_the_slot": WRITE_ACTIVATES,
            "how_to_set": {
                "sensor_frame": "PUT /frames/tool/{slot} with frame_type 1",
                "reference": "PUT /force/reference",
            },
        }

    @router.put("/force/reference")
    def set_reference(req: ReferenceRequest,
                      x_fws_control_token: str | None = Header(default=None)):
        """Choose the frame force readings and force-control axes use
        (FT_SetRCS). A force program written for one frame pushes along a
        different axis in the other, so this asks for confirmation."""
        if not (req.confirm or full_access()):
            raise HTTPException(422, (
                "confirm=true required: FT_Control, FT_Guard and "
                "FT_FindSurface take their axes from this frame, so a force "
                "program written for the other frame would push the wrong "
                "way"))
        _lock("config", x_fws_control_token)
        # Wire: FT_SetRCS(ref, coord). The manual's default coord is a list
        # of zeros (its text says six values, its default shows seven); it
        # only matters for a custom frame, which the manual does not list.
        _call("FT_SetRCS", REFERENCE_CODES[req.frame], [0.0] * 6)
        holder = get_control().held_by("config")
        audit("force.reference", frame=req.frame,
              code=REFERENCE_CODES[req.frame],
              actor=holder.client_id if holder else "anonymous")
        return {"frame": req.frame, "code": REFERENCE_CODES[req.frame],
                "note": "readings from GET /sensors/force now use this "
                        "frame; re-zero with the tool free if you compare "
                        "against values taken before"}

    # ------------------------------------------------------- commissioning
    def _commissioning() -> dict[str, Any]:
        sensors = _sensor_frames()
        mount = None
        if sensors:
            newest = max(sensors, key=lambda r: r["written_at"])
            mount = {**newest, "at": newest["written_at"]}
        reference = None
        for e in _history("force.reference", 1):
            reference = {"frame": (e.get("data") or {}).get("frame"),
                         "at": e["ts"]}
        payload = None
        for e in _history("force.payload", 1):
            d = e.get("data") or {}
            payload = {"mass_kg": d.get("mass_kg"), "cog_mm": d.get("cog_mm"),
                       "at": e["ts"]}
        zero = verify = None
        if get_data_dir is not None:
            zero = force_zero.load(get_data_dir())
            verify = force_commission.load(get_data_dir())
        return force_commission.summary(
            mount=mount, reference=reference, payload=payload, zero=zero,
            verify=verify)

    @router.get("/force/commissioning")
    def commissioning():
        """How far the force sensor's setup has come: five steps in order
        (mount, frame, payload, zero, verify with a known weight), which one
        is next, and the sensor's settings as one record under `sensor`.

        A step that was done before an earlier step was done again reads
        `redo`. Answered from this gateway's own record; nothing is asked of
        the controller."""
        return _commissioning()

    @router.post("/force/commissioning/verify")
    def commissioning_verify(
            req: VerifyRequest,
            x_fws_control_token: str | None = Header(default=None)):
        """Check the sensor against a known weight and keep the result.

        Take a reading with the tool free, hang the weight, wait until it
        hangs still, then send both. The change in the reading is compared
        with the weight. Sends nothing to the controller; the result is
        kept as the last step of GET /force/commissioning."""
        if get_data_dir is None:
            raise HTTPException(503, "commissioning is not wired here")
        _lock("config", x_fws_control_token)
        joints, ft, trust, still = _live()
        if not still:
            raise HTTPException(409, "the arm is moving or a program runs: "
                                     "check the weight with the arm still")
        after = req.after
        if after is None:
            if ft is None:
                raise HTTPException(503, "no force data in the telemetry "
                                         "stream")
            after = list(ft[:3])
        check = force_commission.check_weight(req.known_mass_kg, req.before,
                                              after)
        holder = get_control().held_by("config")
        actor = holder.client_id if holder else "anonymous"
        try:
            rec = force_commission.record(get_data_dir(), check, joints,
                                          trust, actor)
        except OSError as e:
            raise HTTPException(503, f"the result could not be kept: {e}") from e
        audit("force.verify", known_mass_kg=req.known_mass_kg,
              measured_n=check["measured_n"], verdict=check["verdict"],
              actor=actor)
        return {**rec, "commissioning": _commissioning()}

    # ------------------------------------------------- leftover force control
    def _software() -> str | None:
        try:
            return get_driver().version().software
        except (RobotError, ValueError, TypeError, AttributeError):
            return None

    def _state():
        if get_force_state is None:
            raise HTTPException(501, "force-control state is not tracked by "
                                     "this gateway")
        return get_force_state()

    @router.get("/force/control")
    def force_control_state():
        """Whether the controller may still have force control (FT_Control)
        switched on.

        Robot software 3.8 cannot report it, so this is the gateway's own
        record: a force-limit fault (1/113..1/118) or 1/149 marks it
        "may_be_on" until it is switched off through POST
        /force/control/off. Whether a mode left on causes the 1/149 seen on
        the FR20 is not settled.
        """
        return _state().as_dict(_software())

    @router.post("/force/control/off")
    def force_control_off(req: ForceOffRequest,
                          x_fws_control_token: str | None = Header(default=None)):
        """Switch force control off: run FT_Control(0, ...) as a one-line
        program with no motion in it.

        Sent only where the Lua call shape is measured on this firmware, only
        with the interpreter stopped and no fault latched (reset first), and
        it replaces the loaded program, so it asks for confirmation.
        """
        from . import programs_api
        from .files import TransferError, upload_lua
        from .force_control import OFF_PROGRAM, off_source
        from .lua_lint import fatal, lint_text

        state = _state()
        software = _software()
        source = off_source(software)
        if source is None:
            raise HTTPException(409, (
                f"no measured Lua form of FT_Control for robot software "
                f"{software or 'unknown'}; the gateway sends the off command "
                f"only where it is measured "
                f"({', '.join(state.as_dict()['off_measured_on'])}). Put "
                f"FT_Control(0, ...) at the start of your own program instead"))
        if not (req.confirm or full_access()):
            raise HTTPException(422, (
                f"confirm=true required: this replaces the loaded program "
                f"with {OFF_PROGRAM} (one FT_Control(0, ...) line, no motion) "
                f"and runs it"))
        _lock("program", x_fws_control_token)
        d = get_driver()
        try:
            main, sub = d.error_code()
        except RobotError as e:
            raise HTTPException(503, f"cannot read fault state: {e}") from e
        if main or sub:
            raise HTTPException(409, (
                f"fault {main}/{sub} is latched; the controller will not run "
                f"a program until it is reset. Reset first "
                f"(POST /api/v1/errors/reset), then switch force control off"))
        problems = fatal(lint_text(source))
        if problems:                                   # pragma: no cover
            raise HTTPException(500, f"off program failed lint: {problems[0]}")
        previous = None
        with contextlib.suppress(RobotError, IndexError, TypeError):
            previous = d._call("GetLoadedProgram")[1] or None
        try:
            upload_lua(d, OFF_PROGRAM, source.encode())
        except (TransferError, RobotError) as e:
            raise HTTPException(502, f"could not upload {OFF_PROGRAM}: {e}") from e
        holder = get_control().held_by("program")
        actor = holder.client_id if holder else "anonymous"
        audit("force.control_off", program=OFF_PROGRAM, software=software,
              previous_program=previous, actor=actor)
        programs_api.load_on_controller(d, OFF_PROGRAM)
        programs_api.run_on_controller(d, expect_running=False)
        # One line: wait for the interpreter to come back to "stopped" and
        # for no fault, so "off" is reported only once it ran.
        ended, fault = False, (0, 0)
        deadline = time.monotonic() + OFF_SETTLE_S
        while time.monotonic() < deadline:
            time.sleep(0.2)
            with contextlib.suppress(RobotError, IndexError, TypeError):
                fault = tuple(d.error_code())
                if d._call("GetProgramState")[1] == 1:
                    ended = True
                    break
        if fault != (0, 0):
            raise HTTPException(502, (
                f"{OFF_PROGRAM} ran and the controller raised {fault[0]}/"
                f"{fault[1]}; force control is NOT known to be off"))
        if not ended:
            raise HTTPException(502, (
                f"{OFF_PROGRAM} was started but not seen ending within "
                f"{OFF_SETTLE_S:g} s; force control is NOT known to be off"))
        state.note_off(actor)
        return {
            "off": True, "loaded_program": OFF_PROGRAM,
            "previous_program": previous,
            "force_control": state.as_dict(software),
            "note": (f"{OFF_PROGRAM} is now the loaded program. Load "
                     f"{previous or 'your program'} again before the next "
                     f"run."),
        }

    @router.post("/force/control/restarted")
    def force_control_restarted(req: RestartedRequest,
                                x_fws_control_token: str | None = Header(default=None)):
        """Clear the force-motion block after a controller restart.

        After a force-group fault the gateway refuses programs that move with
        force control on (see GET /force/control, `force_motion`). Robot
        software 3.8 gives no way to tell a controller restart from a network
        drop, so a person states it here. Sends nothing to the controller.
        """
        state = _state()
        if not req.confirm:
            raise HTTPException(422, (
                "confirm=true required: you state the controller was "
                "power-cycled. FT_Control(0, ...) or a gateway restart does "
                "not count"))
        _lock("program", x_fws_control_token)
        holder = get_control().held_by("program")
        actor = holder.client_id if holder else "anonymous"
        cleared = state.note_restarted(actor, req.note)
        audit("force.motion_unblocked", actor=actor, note=req.note,
              cleared=cleared)
        return {"cleared": cleared is not None, "was": cleared,
                "force_control": state.as_dict(_software())}

    def _actor() -> str:
        holder = get_control().held_by("program")
        return holder.client_id if holder else "anonymous"

    @router.post("/force/control/block")
    def force_control_block(req: BlockRequest,
                            x_fws_control_token: str | None = Header(default=None)):
        """Block programs that move under force control, by hand: for a
        force fault this gateway did not see. Sends nothing to the robot."""
        if not req.confirm:
            raise HTTPException(422, "confirm=true required")
        _lock("program", x_fws_control_token)
        state = _state()
        set_now = state.note_block(_actor(), req.note)
        audit("force.motion_blocked", actor=_actor(), note=req.note,
              already=not set_now)
        return {"blocked": True, "already": not set_now,
                "force_control": state.as_dict(_software())}

    @router.post("/force/control/allow-once")
    def force_control_allow_once(
            req: AllowOnceRequest,
            x_fws_control_token: str | None = Header(default=None)):
        """Let one named program that moves under force control start once
        while blocked: the small in-air verify move. Expires in 10 minutes.
        Every other refusal (release, path, fault) still applies."""
        if not req.confirm:
            raise HTTPException(422, (
                "confirm=true required: this lets one program move under "
                "force control while the controller may plan a wrong first "
                "target. Run it in the air, small, with the cell clear"))
        _lock("program", x_fws_control_token)
        state = _state()
        if not state.force_motion_blocked:
            raise HTTPException(409, "nothing is blocked")
        state.allow_once(req.program, _actor(), req.reason)
        audit("force.motion_allowed_once", actor=_actor(),
              program=req.program, reason=req.reason)
        return {"allowed": req.program, "expires_in_s": state.ALLOW_S}

    @router.post("/force/control/verified")
    def force_control_verified(req: BlockRequest,
                               x_fws_control_token: str | None = Header(default=None)):
        """Clear the block after a verify run the gateway let through, when
        no force-group fault latched since it started."""
        if not req.confirm:
            raise HTTPException(422, "confirm=true required")
        _lock("program", x_fws_control_token)
        state = _state()
        out = state.verified(_actor(), req.note)
        audit("force.motion_verified", actor=_actor(), note=req.note,
              cleared=out["cleared"], why=out.get("why"))
        if not out["cleared"]:
            raise HTTPException(409, out["why"])
        return {**out, "force_control": state.as_dict(_software())}

    def force_motion_gate(name: str) -> dict[str, Any]:
        """Run gate: while force motion is suspect, read the program back and
        refuse it if it moves with force control on."""
        if get_force_state is None:
            return {}
        state = get_force_state()
        if not state.force_motion_blocked:
            return {}
        from .files import TransferError, download_lua
        from .force_control import moves_under_force
        from .lua_lint import _strip_comments_keeping_lines
        info = state.suspect_dict()
        try:
            raw = download_lua(get_driver(), name)
        except (TransferError, RobotError) as e:
            raise HTTPException(409, {
                "message": (f"{name} was NOT started: force motion is blocked "
                            f"since fault {info.get('fault')}, and the program "
                            f"could not be read back to check it ({e})"),
                "force_motion": info}) from e
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        line = moves_under_force(_strip_comments_keeping_lines(text))
        if line is None:
            return {"force_motion": {"blocked": True, "program_checked": True,
                                     "moves_under_force": False}}
        allowance = state.take_allowance(name)
        if allowance is not None:
            audit("force.motion_run_allowed", program=name, line=line,
                  by=allowance["by"], reason=allowance["reason"])
            return {"force_motion": {"blocked": True, "allowed_once": True,
                                     "moves_under_force": True}}
        audit("force.motion_refused", program=name, line=line,
              fault=info.get("fault"))
        raise HTTPException(409, {
            "message": (f"{name} was NOT started: it moves with force control "
                        f"on (first move at line {line}), and since fault "
                        f"{info.get('fault')} the controller's planner may "
                        f"send a wrong first target for such moves. Restart "
                        f"the controller, then POST "
                        f"/api/v1/force/control/restarted"),
            "line": line, "force_motion": info})

    from . import programs_api
    programs_api.RUN_GATES[:] = [g for g in programs_api.RUN_GATES
                                 if not getattr(g, "_fws_force_motion", False)]
    force_motion_gate._fws_force_motion = True     # type: ignore[attr-defined]
    programs_api.RUN_GATES.append(force_motion_gate)

    # --------------------------------------------------------- the boundary
    @router.get("/force/strategies")
    def strategies():
        """What force-reactive motion exists, and why FWS does not run it.

        Constant-force, insertion and surface finding modify how the next move
        behaves; issuing the mode from the gateway and the move from a program
        leaves them unsynchronised. They belong in the Lua program, next to
        their moves.
        """
        return {
            "principle": "force strategies wrap motion, so they run on the "
                         "controller, in the same program as the moves",
            "setup_here": ["POST /force/activate", "POST /force/zero",
                           "PUT /force/payload", "GET /force/config",
                           "GET /sensors/force", "GET /sensors/joint_torques"],
            "strategies_in_lua": {
                "constant_force": "FT_Control",
                "collision_guard": "FT_Guard",
                "spiral_insertion": "FT_SpiralSearch",
                "linear_insertion": "FT_LinInsertion",
                "rotary_insertion": "FT_RotInsertion",
                "surface_finding": "FT_FindSurface",
                "compliance": "FT_ComplianceStart / FT_ComplianceStop",
                "centre_finding": "FT_CalCenterStart / FT_CalCenterEnd",
                "tap_detection": "FT_Click (Lua only)",
                "torque_recording": "TorqueRecordStart / End / Reset (Lua only)",
            },
            "lua_only": list(FORCE_LUA_ONLY),
            "rpc_only": list(FORCE_RPC_ONLY),
            "argument_order_conflicts": ARGUMENT_ORDER_CONFLICTS,
            "refused_for_generation": REFUSE_TO_GENERATE,
            "see_also": "GET /api/v1/lua/functions?section=3.6",
        }

    return router
