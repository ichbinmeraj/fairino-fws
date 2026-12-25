"""Routes for hand-guide mode (see fws/handguide.py for what it is).

    GET    /api/v1/handguide            state, and what stands in the way
    POST   /api/v1/handguide/enter      make the arm compliant
    POST   /api/v1/handguide/exit       make it hold position again
    POST   /api/v1/handguide/points     save the pose under the hand

Entering changes how the arm behaves, so it takes the motion lease and a
confirmation. Leaving is never gated.
"""
from __future__ import annotations

import re
import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import Field

from . import handguide as hg
from . import sequences
from .control import LeaseRefused
from .driver import RobotError, full_access, last_read
from .finite_model import FiniteModel
from .poses import Pose, PoseError
from .telemetry import FRESH_S

PREFIX = "/api/v1"
POINT_PREFIX = "hg"


class EnterBody(FiniteModel):
    confirm: bool = Field(
        default=False,
        description="required: a person must be at the arm before it goes "
                    "compliant")


class PointBody(FiniteModel):
    name: str | None = Field(
        default=None, max_length=64,
        description="pose name; left out, the next free hg_NNN is used")
    note: str = Field(default="", max_length=200)
    sequence: str | None = Field(
        default=None, max_length=64,
        description="also append a joint move to this waypoint sequence, "
                    "creating it when it does not exist")
    speed: float = Field(default=20.0, gt=0, le=100)


def build(get_guide, get_driver, get_telemetry, get_poses, get_settings,
          get_control, audit) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["handguide"])

    def _gate(token: str | None) -> None:
        try:
            get_control().gate("motion", token)
        except LeaseRefused as e:
            raise HTTPException(e.status, str(e)) from e

    def _holder(token: str | None) -> str | None:
        lease = get_control().held_by("motion")
        if lease is not None and lease.token == token:
            return lease.client_id
        return None

    def _fresh() -> tuple[dict[str, Any], float | None]:
        snap = get_telemetry().snapshot()
        ts = snap.get("ts")
        return snap, (None if not ts else time.time() - ts)

    def _blockers(d, snap, age) -> tuple[list[dict[str, str]], str | None,
                                         str, dict[str, Any]]:
        """Everything that stands in the way of entering, in the order a
        person would fix it. Reads only."""
        out: list[dict[str, str]] = []
        firmware = hg.firmware_view(d)
        if not firmware["supported"]:
            out.append({"code": "firmware", "message": firmware["note"]})
        if not snap.get("joints") or age is None or age > FRESH_S:
            out.append({"code": "stale", "message": (
                "no fresh status from the controller ("
                + ("no frame yet" if age is None else f"{age:.1f} s old")
                + "), so the arm's position and mode are not known")})
        mode, source = hg.mode(d, snap, age)
        if mode != "manual":
            out.append({"code": "mode", "message": (
                "hand-guiding is entered from MANUAL mode, and the mode is "
                + ("AUTOMATIC" if mode == "auto" else "not known")
                + f" (source: {source}). Set manual with "
                "PUT /api/v1/robot/mode, with the person who will guide the "
                "arm standing at it")})
        state = hg.program_state(d)
        if state in (2, 3):
            out.append({"code": "program", "message": (
                f"a program is {hg.PROGRAM_STATE[state]}; stop it first")})
        elif state is None:
            out.append({"code": "program", "message": (
                "the controller did not say whether a program is running")})
        try:
            main, sub = d.error_code()
            if main or sub:
                out.append({"code": "fault", "message": (
                    f"the controller is faulted (main {main}, sub {sub}); "
                    f"clear that first")})
        except RobotError as e:
            out.append({"code": "fault",
                        "message": f"cannot read the fault state: {e}"})
        return out, mode, source, firmware

    # ---------------------------------------------------------------- state
    @router.get("/handguide")
    def state(detail: bool = True):
        """Whether the arm is in hand-guide mode, and what would stop it
        from entering. `active` is the controller's own answer; null means
        it did not say, never "off". With detail=false only the gateway's
        own record and the status frame are used, so the call is cheap
        enough to poll while someone is guiding."""
        guide = get_guide()
        snap, age = _fresh()
        session = guide.session()
        out: dict[str, Any] = {
            "session": session,
            "last_exit": guide.last_exit(),
            "status_age_s": None if age is None else round(age, 2),
            "joints": snap.get("joints") if (
                age is not None and age <= hg.STALE_EXIT_S) else None,
            "auto_exit": ["any stop", "control released or lost",
                          f"status older than {hg.STALE_EXIT_S:g} s",
                          "gateway shutdown"],
        }
        if not detail:
            out["active"] = (session or {}).get("controller_says") \
                if session else None
            return out
        d = get_driver()
        out["active"] = hg.drag_state(d)
        blockers, mode, source, firmware = _blockers(d, snap, age)
        load = hg.payload(d)
        out.update({
            "mode": mode, "mode_source": source,
            "payload": load, "warnings": hg.payload_warnings(load),
            "firmware": firmware,
            "can_enter": not blockers and session is None,
            "blockers": blockers,
        })
        return out

    # ---------------------------------------------------------------- enter
    @router.post("/handguide/enter")
    def enter(body: EnterBody,
              x_fws_control_token: str | None = Header(default=None)):
        """Make the arm compliant so a person can move it by hand."""
        _gate(x_fws_control_token)
        guide = get_guide()
        d = get_driver()
        snap, age = _fresh()
        blockers, _, source, firmware = _blockers(d, snap, age)
        if blockers and not full_access():
            raise HTTPException(409, {
                "message": "blocked: " + blockers[0]["message"],
                "blockers": blockers})
        load = hg.payload(d)
        warnings = hg.payload_warnings(load)
        if firmware["note"]:
            warnings.append(firmware["note"])
        if not (body.confirm or full_access()):
            mass = load["mass_kg"]
            raise HTTPException(400, {
                "message": (
                    "this makes the arm compliant: it stops holding its "
                    "position and follows a hand. It holds itself against "
                    "gravity with the payload set on the controller, which "
                    + ("is NOT READABLE" if mass is None
                       else f"is {mass:g} kg" if not load.get("not_read")
                       else f"was {mass:g} kg when it was last read"
                            + last_read(load))
                    + ". If that is not what is on the flange, the arm "
                    "drifts or drops when it goes compliant. A person must "
                    "be at the arm with a hand on it before this is sent. "
                    "Resend with confirm=true"),
                "payload": load, "warnings": warnings})

        by = _holder(x_fws_control_token)
        already = hg.drag_state(d)
        if already:
            # Entered from the pendant, or by a gateway that restarted.
            # Nothing is sent; the gateway starts watching it.
            audit("handguide.enter", actor=by, adopted=True, payload=load,
                  mode_source=source, warnings=warnings)
            session = guide.begin(token=x_fws_control_token, by=by,
                                  load=load, mode_source=source,
                                  adopted=True)
            return {"active": True, "adopted": True, "session": session,
                    "payload": load, "warnings": warnings}

        # Recorded BEFORE the call: if this process dies after it, the
        # trail still says the arm was made compliant, and for whom.
        audit("handguide.enter", actor=by, adopted=False, payload=load,
              mode_source=source, warnings=warnings,
              software=firmware["software"])
        refused = ("The arm was NOT made compliant by this call. On these "
                   "controllers hand-guiding is entered from manual mode "
                   "with the arm enabled.")
        try:
            rtn = d._call("DragTeachSwitch", 1)
        except RobotError as e:
            audit("handguide.refused", actor=by, error=str(e))
            raise HTTPException(
                502, f"the controller refused ({e}). {refused}") from e
        code = rtn[0] if isinstance(rtn, list) else rtn
        if code != 0:
            audit("handguide.refused", actor=by, code=code)
            raise HTTPException(
                502, f"{hg.ENTER} returned error {code}. {refused}")
        says = hg.drag_state(d)
        if says is False:
            audit("handguide.refused", actor=by, code=0,
                  controller_says=False)
            raise HTTPException(502, (
                "the controller accepted the command but reports that it is "
                "not in hand-guide mode. Treat the arm as holding position, "
                "and check the pendant."))
        session = guide.begin(token=x_fws_control_token, by=by, load=load,
                              mode_source=source)
        return {
            "active": says, "adopted": False, "session": session,
            "payload": load, "warnings": warnings,
            "note": ("`active` is the controller's own answer; null means "
                     "it did not say. Leave with POST /api/v1/handguide/exit."
                     )}

    # ----------------------------------------------------------------- exit
    @router.post("/handguide/exit")
    def leave(x_fws_control_token: str | None = Header(default=None)):
        """Make the arm hold its position again. Never gated: anybody who
        can reach the gateway may end hand-guiding."""
        guide = get_guide()
        out = guide.leave("asked through the API",
                          actor=_holder(x_fws_control_token))
        active = hg.drag_state(get_driver())
        if not out["ok"]:
            raise HTTPException(502, {
                "message": (
                    f"the controller did not accept the exit "
                    f"({out['result']}). If the arm is still compliant, "
                    f"keep a hand on it and leave the mode on the pendant."),
                "active": active})
        return {"active": active, "exit": out}

    # --------------------------------------------------------------- points
    def _next_name() -> str:
        taken = {p.name for p in get_poses().list()}
        nums = [int(m.group(1)) for n in taken
                if (m := re.fullmatch(rf"{POINT_PREFIX}_(\d+)", n))]
        return f"{POINT_PREFIX}_{(max(nums) + 1 if nums else 1):03d}"

    @router.post("/handguide/points", status_code=201)
    def record_point(body: PointBody,
                     x_fws_control_token: str | None = Header(default=None)):
        """Save the pose under the hand as a named pose, from one fresh
        status frame, and optionally append it to a waypoint sequence."""
        guide = get_guide()
        if not guide.active:
            raise HTTPException(409, (
                "no hand-guide session is open on this gateway. To record "
                "where the arm is at any other time, use "
                "POST /api/v1/poses/{name}/capture"))
        _gate(x_fws_control_token)
        if not (guide.holds(x_fws_control_token) or full_access()):
            raise HTTPException(423, (
                "this hand-guide session belongs to another client"))
        snap, age = _fresh()
        joints, tcp = snap.get("joints"), snap.get("tcp")
        if not joints or not tcp or age is None or age > FRESH_S:
            raise HTTPException(503, (
                "refusing to record a point from a stale pose: the last "
                "status frame is "
                + ("missing" if age is None else f"{age:.1f} s old")
                + ". The arm may have moved since."))
        d = get_driver()
        tool = wobj = 0
        try:
            tool = int(d._call("GetActualTCPNum", 0)[1])
            wobj = int(d._call("GetActualWObjNum", 0)[1])
        except (RobotError, IndexError, TypeError, ValueError):
            pass
        name = body.name or _next_name()
        try:
            pose = get_poses().save(Pose(
                name=name, joints=list(joints), tcp=list(tcp), tool=tool,
                wobj=wobj, note=body.note or "recorded while hand-guiding"))
        except PoseError as e:
            raise HTTPException(409 if "already exists" in str(e) else 422,
                                str(e)) from e
        guide.note_point(pose.name)

        appended = None
        if body.sequence:
            store = sequences.store(get_settings().server.data_dir)
            try:
                try:
                    seq = store.get(body.sequence)
                except sequences.SequenceError:
                    seq = {"steps": [], "speed": body.speed, "note": "",
                           "revision": None}
                steps = [*seq["steps"], {"kind": "move", "pose": pose.name,
                                         "speed": body.speed}]
                saved = store.save(
                    body.sequence, steps, speed=seq["speed"],
                    note=seq["note"], expect_revision=seq["revision"])
                appended = {"sequence": body.sequence,
                            "steps": len(saved["steps"]),
                            "revision": saved["revision"]}
            except sequences.SequenceError as e:
                # The pose is saved; say so instead of pretending neither
                # happened.
                raise HTTPException(409, {
                    "message": (f"{pose.name} was saved, but it could not "
                                f"be added to {body.sequence}: {e}"),
                    "pose": pose.as_dict()}) from e
        audit("handguide.point", name=pose.name, joints=pose.joints,
              tcp=pose.tcp, tool=tool, wobj=wobj, sequence=body.sequence)
        return {"pose": pose.as_dict(), "appended": appended,
                "points": (guide.session() or {}).get("points", [])}

    return router
