"""Tool, work-frame and payload setup, saved to the cell model.

    GET    /api/v1/cell                         the whole cell model
    GET    /api/v1/cell/schema                  what a reader can rely on
    PUT    /api/v1/cell/robot                   name the arm
    .../api/v1/cell/end-effectors/...           one record per physical tool
                                                and the step that mounts it
                                                (fws/end_effectors_api.py)
    PUT    /api/v1/cell/{tools|frames|payloads}/{name}
    DELETE /api/v1/cell/{tools|frames|payloads}/{name}
    POST   /api/v1/cell/{tools|frames|payloads}/{name}/apply
                                                write one entry to the controller

    GET    /api/v1/setup/status                 what the controller says now,
                                                next to what the model says
    GET    /api/v1/setup/flange                 capture: where the flange is
    POST   /api/v1/setup/tool/solve             try a set of points, save nothing
    POST   /api/v1/setup/frame/solve
    POST   /api/v1/setup/payload/combine
    POST   /api/v1/setup/rotation-check         test the angle convention

THREE KINDS OF CALL, THREE GATES.

Capturing and solving read the robot and change nothing, so they are open.

Saving to the cell model changes a file on the gateway. It needs a reason,
and is refused while someone else holds the config lease.

Applying writes to the controller: SetToolCoord, SetWObjCoord, SetLoadWeight
and SetLoadCoord. A wrong tool or frame silently moves every later target; a
wrong payload weakens collision detection. So it needs the config lease to be
HELD by the caller, confirm=true and a reason; it is refused while a program
runs or is paused, and it is audited with the value that was there before.

NOTHING HERE MOVES THE ARM. Teaching is done by jogging the arm from the
pendant or the jog routes; these routes only read where it ended up.

FIRMWARE. The only thing teaching needs from a controller is the flange pose,
and there are two ways to get it, so the same routes work whether or not the
firmware has `GetActualToolFlangePose`, `GetToolCoordWithID` or any of the
vendor's own point-teaching calls. Where a write cannot be read back the
result says so instead of claiming success.
"""
from __future__ import annotations

import contextlib
import time
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import Field

from . import end_effectors_api, tool_table
from . import firmware as fw
from . import setup_math as sm
from .access import full_access
from .cell import ARMS, SCHEMA, CellError, CellStore, arm_from_hardware
from .control import LeaseRefused
from .driver import RobotError, last_read, target_payload
from .finite_model import FiniteModel

PREFIX = "/api/v1"

# Frames arrive at 10 Hz; see poses_api for why a stale frame is refused.
STALE_AFTER_S = 1.0
# Two flange reads this far apart must agree, or the arm is still moving.
SETTLE_GAP_S = 0.15
SETTLE_MM = 0.2
SETTLE_DEG = 0.05
# A read-back equals what was written within these.
MATCH_MM = 0.02
MATCH_DEG = 0.02
MATCH_KG = 0.002

Section = Literal["tools", "frames", "payloads"]
Six = list[float]


class _Change(FiniteModel):
    slot: int | None = Field(
        default=None, description="controller slot this entry is meant for")
    note: str = Field(default="", max_length=500)
    reason: str = Field(
        min_length=3, max_length=300,
        description="why this is being set or changed; kept with the entry")
    overwrite: bool = Field(default=False)


class ToolPoints(FiniteModel):
    points: list[Six] = Field(
        description="flange poses from GET /setup/flange, each with the "
                    "tool tip on the same fixed point")
    z_point: Six | None = Field(
        default=None,
        description="flange pose after backing the tool straight off the "
                    "fixed point along its working direction, orientation "
                    "held. Start from the LAST entry of points")
    x_point: Six | None = Field(
        default=None,
        description="flange pose after moving from the last point so the "
                    "fixed point is on the tool's +X side, orientation held")
    rotation: list[float] | None = Field(
        default=None, min_length=3, max_length=3,
        description="tool rotation [rx, ry, rz] to use when no z_point is "
                    "taught; default is the flange's own axes")


class ToolBody(_Change):
    offset: Six | None = Field(
        default=None, description="enter the tool point directly instead of "
                                  "teaching it")
    teach: ToolPoints | None = None
    payload: str | None = Field(
        default=None, description="name of a payload in the cell model")


class FramePoints(FiniteModel):
    origin: Six
    x_point: Six
    xy_point: Six
    tool: str | None = Field(
        default=None,
        description="cell-model tool whose tip touched the three points. "
                    "Omit only when touching with the bare flange centre")


class FrameBody(_Change):
    pose: Six | None = None
    teach: FramePoints | None = None


class Part(FiniteModel):
    name: str = Field(max_length=64)
    mass_kg: float = Field(gt=0, le=50)
    cog_mm: list[float] = Field(default=[0.0, 0.0, 0.0],
                                min_length=3, max_length=3)


class PayloadParts(FiniteModel):
    parts: list[Part] = Field(min_length=1, max_length=20)


class PayloadBody(_Change):
    mass_kg: float | None = Field(default=None, ge=0, le=50)
    cog_mm: list[float] | None = Field(default=None, min_length=3,
                                       max_length=3)
    parts: list[Part] | None = Field(default=None, max_length=20)


class ApplyBody(FiniteModel):
    confirm: bool = Field(default=False)
    reason: str = Field(min_length=3, max_length=300)


class RobotBody(FiniteModel):
    name: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, pattern=r"^fr\d{1,2}$",
                              description="fr5, fr20, ...")
    reason: str = Field(min_length=3, max_length=300)


def _num(values: Any, n: int) -> list[float] | None:
    """The first n numbers of an RPC answer's payload, or None."""
    try:
        out = [float(v) for v in list(values)[:n]]
    except (TypeError, ValueError):
        return None
    return out if len(out) == n else None


def _pose_equal(a: Six, b: Six) -> bool:
    if any(abs(a[i] - b[i]) > MATCH_MM for i in range(3)):
        return False
    ra, _ = sm.pose_parts(a)
    rb, _ = sm.pose_parts(b)
    return sm.rotation_angle_deg(sm.mat_mul(sm.transpose(ra), rb)) <= MATCH_DEG


def build(get_driver, get_telemetry, get_caps, get_store, get_control,
          audit, get_records=None, get_signal_io=None) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["setup"])
    rotation_check: dict[str, Any] = {"status": "not checked"}

    # ------------------------------------------------------------ helpers
    def _refuse(e: Exception, status: int = 422):
        raise HTTPException(status, str(e)) from e

    def _who(token: str | None) -> str:
        lease = get_control().held_by("config")
        if lease is not None and token and get_control().check(
                "config", token)[0]:
            return lease.client_id
        return "anonymous"

    def _not_held_by_another(token: str | None) -> None:
        """The gateway's ordinary write gate, as for taught poses."""
        try:
            get_control().gate("config", token)
        except LeaseRefused as e:
            raise HTTPException(e.status, str(e)) from e

    def _must_hold(token: str | None) -> None:
        """Stricter: a write to the controller needs a named holder even
        where leases are optional, so the audit entry always points at
        someone and a lapse of that client is noticed."""
        _not_held_by_another(token)
        if full_access():
            return
        if get_control().held_by("config") is None:
            raise HTTPException(428, (
                "writing setup data to the controller needs the 'config' "
                "control lease. Take control first (POST /api/v1/control "
                "with domains ['config'])"))

    def _read(method: str, *args: Any) -> list | None:
        """An optional read. None when this firmware lacks the call, the
        controller refuses it right now, or it cannot be reached."""
        try:
            r = get_driver()._call(method, *args)
        except RobotError:
            return None
        if isinstance(r, list) and r and r[0] == 0:
            return r[1:]
        return None

    def _has(feature: str) -> bool:
        try:
            return bool(get_caps().has(feature))
        except Exception:
            return False

    def _fresh_telemetry() -> dict[str, Any] | None:
        snap = get_telemetry().snapshot()
        ts = snap.get("ts")
        if not ts or time.time() - ts > STALE_AFTER_S:
            return None
        return snap

    def _flange_once() -> tuple[Six, str]:
        """Where the flange is, and how that was learnt.

        First choice is the controller's own flange getter. Without it the
        flange is the reported tool pose with the active tool offset taken
        back off -- which needs a fresh frame and the active offset, and is
        only valid when poses are reported in the base frame.
        """
        if _has("frames.flange_pose"):
            direct = _num(_read("GetActualToolFlangePose", 0) or [], 6)
            if direct:
                return direct, "controller flange pose"

        snap = _fresh_telemetry()
        if snap is None or not snap.get("tcp"):
            raise HTTPException(503, (
                "no live pose: the controller did not answer its flange "
                "getter and the status stream has no fresh frame. The arm "
                "may be faulted or the stream down; check "
                "GET /api/v1/system/health"))
        tcp = [float(v) for v in snap["tcp"]]
        wobj = _num(_read("GetActualWObjNum", 0) or [], 1)
        if wobj is not None and int(wobj[0]) != 0:
            raise HTTPException(409, (
                f"work frame {int(wobj[0])} is active, so the reported pose "
                f"is not in the base frame. Select work frame 0 on the "
                f"pendant while teaching"))
        offset = _num(_read("GetTCPOffset", 0) or [], 6)
        if offset is None:
            num = _num(_read("GetActualTCPNum", 0) or [], 1)
            if num is not None and int(num[0]) == 0:
                return tcp, "status stream, tool 0 active"
            raise HTTPException(503, (
                "cannot work out the flange pose: this controller did not "
                "report the active tool offset. Select tool 0 (no tool) on "
                "the pendant while teaching, so the reported pose IS the "
                "flange pose"))
        if all(abs(v) < 1e-9 for v in offset):
            return tcp, "status stream, active tool offset is zero"
        return (sm.compose(tcp, sm.invert(offset)),
                "status stream with the active tool offset removed")

    def _program_state() -> int | None:
        """The controller's program state (2 running, 3 paused), or None
        when it cannot be told."""
        state = _num(_read("GetProgramState") or [], 1)
        if state is not None:
            return int(state[0])
        snap = _fresh_telemetry()
        if snap is not None and snap.get("program_state") is not None:
            return int(snap["program_state"])
        return None

    def _running() -> bool | None:
        """True/False when it can be told, None when it cannot."""
        state = _program_state()
        return None if state is None else state == 2

    def _program_in_the_way() -> str | None:
        """"running" or "paused" while a program would meet a changed tool,
        frame or payload mid-path. A paused one counts: it goes on from the
        line it stopped at, with whatever it finds then. None when no
        program is, and when the state cannot be told."""
        state = _program_state()
        return None if state is None else {2: "running",
                                           3: "paused"}.get(state)

    def _refresh_robot() -> None:
        """Note which arm this is, when the controller will say."""
        try:
            v = get_driver().version()
        except (RobotError, ValueError, TypeError):
            return
        store: CellStore = get_store()
        fields: dict[str, Any] = {"hardware": v.hardware,
                                  "firmware": v.software}
        if not store.robot().get("model"):
            fields["model"] = arm_from_hardware(v.hardware)
        try:
            store.set_robot(**fields)
        except CellError:
            return

    def _stamp(body: _Change, token: str | None) -> dict[str, Any]:
        return {"slot": body.slot, "note": body.note, "reason": body.reason,
                "updated_at": time.time(), "updated_by": _who(token)}

    def _save(section: Section, name: str, entry: dict[str, Any],
              overwrite: bool) -> dict[str, Any]:
        try:
            saved = get_store().put(section, name, entry, overwrite=overwrite)
        except CellError as e:
            _refuse(e, 409 if ("already" in str(e)) else 422)
        _refresh_robot()
        audit(f"setup.{section}.save", name=name, slot=entry.get("slot"),
              method=entry.get("method"), reason=entry.get("reason"))
        return saved

    # ------------------------------------------------------------- solving
    def _solve_tool(t: ToolPoints) -> dict[str, Any]:
        try:
            result = sm.solve_tcp(t.points)
            rotation = [0.0, 0.0, 0.0]
            orientation: dict[str, Any] | None = None
            if t.z_point is not None:
                orientation = sm.solve_tool_orientation(
                    t.points[-1], t.z_point, t.x_point)
                rotation = orientation["rotation_deg"]
            elif t.x_point is not None:
                raise sm.SetupError(
                    "an X point needs a Z point: the tool axis is taught "
                    "first")
            elif t.rotation is not None:
                rotation = [float(v) for v in t.rotation]
        except sm.SetupError as e:
            _refuse(e)
        result["offset"] = result["position_mm"] + rotation
        result["method"] = "6-point" if t.z_point is not None else "4-point"
        result["orientation"] = orientation
        if orientation:
            result["advice"] = result["advice"] + orientation["advice"]
            result["rotation_check"] = rotation_check["status"]
        return result

    def _solve_frame(t: FramePoints) -> dict[str, Any]:
        offset = [0.0] * 6
        if t.tool is not None:
            try:
                offset = get_store().get("tools", t.tool)["offset"]
            except CellError as e:
                _refuse(e, 404)
        try:
            pts = [sm.tool_point(sm._six(label, p), offset)
                   for label, p in (("origin", t.origin),
                                    ("X point", t.x_point),
                                    ("XY point", t.xy_point))]
            result = sm.solve_frame(*pts)
        except sm.SetupError as e:
            _refuse(e)
        result["taught_with_tool"] = t.tool
        result["rotation_check"] = rotation_check["status"]
        if t.tool is None:
            result["advice"].append(
                "taught with the bare flange centre: the frame is only as "
                "good as the flange centre could be placed on each point")
        return result

    # ------------------------------------------------------ end effectors
    # Registered before the routes of the three plain sections, so that
    # /cell/end-effectors/{name} is not read as /cell/{section}/{name}.
    # The helpers it borrows are defined further down; it calls them late.
    end_effectors_api.extend(
        router, get_store=get_store, get_control=get_control, audit=audit,
        who=_who, not_held_by_another=_not_held_by_another,
        must_hold=_must_hold, program_in_the_way=_program_in_the_way,
        send=lambda *a: _send(*a), refresh_robot=_refresh_robot,
        payload_warnings=lambda *a, **k: _payload_warnings(*a, **k),
        apply_tool=lambda *a: apply_tool(*a),
        apply_payload=lambda *a: apply_payload(*a),
        apply_body=ApplyBody, get_signal_io=get_signal_io)

    # ----------------------------------------------------------- the model
    @router.get("/cell")
    def cell():
        """The whole cell model as one document. This is the file a planner
        or a program-writing agent reads before it writes a target."""
        store: CellStore = get_store()
        return {**store.document(), "_file": store.health()}

    @router.get("/cell/schema")
    def cell_schema():
        return SCHEMA

    @router.put("/cell/robot")
    def put_robot(body: RobotBody,
                  x_fws_control_token: str | None = Header(default=None)):
        """Say which arm this is, when the controller's own answer is not
        enough to tell. The model decides the payload ceiling."""
        _not_held_by_another(x_fws_control_token)
        try:
            robot = get_store().set_robot(name=body.name, model=body.model)
        except CellError as e:
            _refuse(e)
        audit("setup.robot", name=body.name, model=body.model,
              reason=body.reason)
        return robot

    @router.put("/cell/tools/{name}")
    def put_tool(name: str, body: ToolBody,
                 x_fws_control_token: str | None = Header(default=None)):
        """Save a tool point, entered or taught. A taught one is solved here
        from its points, and refused if the points do not agree -- so what is
        stored is never a number someone copied from a screen."""
        _not_held_by_another(x_fws_control_token)
        if (body.offset is None) == (body.teach is None):
            raise HTTPException(422, "give either offset or teach, not both")
        entry = _stamp(body, x_fws_control_token)
        if body.teach is not None:
            result = _solve_tool(body.teach)
            if not result["ok"]:
                raise HTTPException(422, {
                    "message": "these points are not good enough to save: "
                               + "; ".join(result["problems"]),
                    "result": result})
            entry.update(
                offset=result["offset"], method=result["method"],
                points=body.teach.model_dump(exclude_none=True),
                quality={k: result[k] for k in (
                    "quality", "rms_mm", "worst_mm", "spread", "points",
                    "residuals_mm", "fixed_point_mm")})
            if result["orientation"]:
                entry["quality"]["rotation_check"] = rotation_check["status"]
        else:
            try:
                entry.update(offset=sm._six("offset", body.offset),
                             method="entered")
            except sm.SetupError as e:
                _refuse(e)
        if body.payload is not None:
            try:
                get_store().get("payloads", body.payload)
            except CellError as e:
                _refuse(e, 404)
        entry["payload"] = body.payload
        return _save("tools", name, entry, body.overwrite)

    @router.put("/cell/frames/{name}")
    def put_frame(name: str, body: FrameBody,
                  x_fws_control_token: str | None = Header(default=None)):
        """Save a work frame, entered or taught by three points."""
        _not_held_by_another(x_fws_control_token)
        if (body.pose is None) == (body.teach is None):
            raise HTTPException(422, "give either pose or teach, not both")
        entry = _stamp(body, x_fws_control_token)
        if body.teach is not None:
            result = _solve_frame(body.teach)
            entry.update(
                pose=result["pose"], method="3-point",
                taught_with_tool=body.teach.tool,
                points=body.teach.model_dump(exclude={"tool"}),
                quality={k: result[k] for k in (
                    "x_length_mm", "xy_length_mm", "angle_at_origin_deg",
                    "deg_per_mm_of_touch_error", "rotation_check")})
        else:
            try:
                entry.update(pose=sm._six("pose", body.pose),
                             method="entered")
            except sm.SetupError as e:
                _refuse(e)
        return _save("frames", name, entry, body.overwrite)

    @router.put("/cell/payloads/{name}")
    def put_payload(name: str, body: PayloadBody,
                    x_fws_control_token: str | None = Header(default=None)):
        """Save a payload: a total, or a list of parts that is added up
        here. Refused above the arm's maximum payload."""
        _not_held_by_another(x_fws_control_token)
        if (body.mass_kg is None) == (body.parts is None):
            raise HTTPException(422, "give either mass_kg or parts, not both")
        entry = _stamp(body, x_fws_control_token)
        if body.parts is not None:
            try:
                total = sm.combine_payload(
                    [p.model_dump() for p in body.parts])
            except sm.SetupError as e:
                _refuse(e)
            entry.update(mass_kg=total["mass_kg"], cog_mm=total["cog_mm"],
                         parts=total["parts"], method="parts")
        else:
            entry.update(mass_kg=float(body.mass_kg),
                         cog_mm=[float(v) for v in
                                 (body.cog_mm or [0.0, 0.0, 0.0])],
                         method="entered")
        _refresh_robot()
        entry["warnings"] = _payload_warnings(entry["mass_kg"],
                                              entry["cog_mm"], refuse=True)
        return _save("payloads", name, entry, body.overwrite)

    def _payload_warnings(mass: float, cog: list[float], *,
                          refuse: bool) -> list[str]:
        robot = get_store().robot()
        out = []
        ceiling, rated = robot.get("max_payload_kg"), robot.get(
            "rated_payload_kg")
        if ceiling and mass > ceiling and refuse:
            raise HTTPException(422, (
                f"{mass:g} kg is above this arm's maximum payload of "
                f"{ceiling:g} kg ({robot.get('model')})"))
        if rated and mass > rated:
            out.append(f"{mass:g} kg is above the rated payload of "
                       f"{rated:g} kg; the arm's speed and reach limits "
                       f"shrink above rated load")
        if not rated:
            out.append("the arm model is not known, so the mass was not "
                       "checked against a payload limit. Set it with "
                       "PUT /api/v1/cell/robot")
        if sm.norm(cog) > 300.0:
            out.append(f"the centre of gravity is {sm.norm(cog):.0f} mm from "
                       f"the flange; check the units (mm) and the sign")
        return out

    @router.delete("/cell/{section}/{name}")
    def delete_entry(section: Section, name: str,
                     x_fws_control_token: str | None = Header(default=None)):
        """Forget an entry. The controller is not touched: a slot that was
        written keeps its values until something else is written there."""
        _not_held_by_another(x_fws_control_token)
        try:
            get_store().delete(section, name)
        except CellError as e:
            _refuse(e, 404 if "no entry" in str(e) else 409)
        audit(f"setup.{section}.delete", name=name)
        return {"deleted": name, "section": section,
                "note": "the controller was not changed"}

    # ------------------------------------------------- reading the robot
    @router.get("/setup/flange")
    def flange():
        """Capture: where the flange is right now, for a teaching point.

        Read twice a moment apart and refused if the two differ, so a point
        is never captured from an arm that is still settling.
        """
        first, source = _flange_once()
        time.sleep(SETTLE_GAP_S)
        second, _ = _flange_once()
        moved = sm.norm(sm.sub(second[:3], first[:3]))
        r1, _ = sm.pose_parts(first)
        r2, _ = sm.pose_parts(second)
        turned = sm.rotation_angle_deg(sm.mat_mul(sm.transpose(r1), r2))
        if moved > SETTLE_MM or turned > SETTLE_DEG:
            raise HTTPException(409, (
                f"the arm is still moving ({moved:.2f} mm in "
                f"{SETTLE_GAP_S:.2f} s). Let it come to rest, then capture"))
        snap = _fresh_telemetry()
        return {
            "flange": [round(v, 4) for v in second],
            "source": source,
            "joints": snap.get("joints") if snap else None,
            "captured_at": time.time(),
        }

    @router.post("/setup/tool/solve")
    def tool_solve(body: ToolPoints):
        """Work out a tool point from captured points without saving it, so
        a wizard can show the fit after every point."""
        return _solve_tool(body)

    @router.post("/setup/frame/solve")
    def frame_solve(body: FramePoints):
        return _solve_frame(body)

    @router.post("/setup/payload/combine")
    def payload_combine(body: PayloadParts):
        try:
            total = sm.combine_payload([p.model_dump() for p in body.parts])
        except sm.SetupError as e:
            _refuse(e)
        total["warnings"] = _payload_warnings(
            total["mass_kg"], total["cog_mm"], refuse=False)
        return total

    @router.post("/setup/rotation-check")
    def run_rotation_check():
        """Test the angle convention against this controller's own forward
        kinematics. A calculation on the controller; nothing moves."""
        try:
            result = sm.check_euler_convention(get_driver().forward_kin)
        except (RobotError, sm.SetupError) as e:
            result = {"status": "not checked",
                      "note": f"the controller's forward kinematics could "
                              f"not be used: {str(e)[:160]}"}
        result["checked_at"] = time.time()
        rotation_check.clear()
        rotation_check.update(result)
        return result

    @router.get("/setup/status")
    def status():
        """What the controller reports now, next to what the cell model
        holds, and where the two disagree."""
        store: CellStore = get_store()
        tool_n = _num(_read("GetActualTCPNum", 0) or [], 1)
        wobj_n = _num(_read("GetActualWObjNum", 0) or [], 1)
        # Not asked for while a program runs or is paused: then it is the
        # controller's last answer, and three more fields say so.
        load = target_payload(get_driver())
        active = {
            "tool": None if tool_n is None else int(tool_n[0]),
            "tool_offset": _num(_read("GetTCPOffset", 0) or [], 6),
            "frame": None if wobj_n is None else int(wobj_n[0]),
            "frame_pose": _num(_read("GetWObjOffset", 0) or [], 6),
            "payload_kg": load["mass_kg"],
            "payload_cog_mm": load["cog_mm"],
        }
        if "not_read" in load:
            active.update(payload_not_read=load["not_read"],
                          payload_read_at=load["read_at"],
                          payload_age_s=load["age_s"])

        drift: list[dict[str, Any]] = []
        named: dict[str, str | None] = {"tool": None, "frame": None}
        for kind, section, key, live in (
                ("tool", "tools", "offset", active["tool_offset"]),
                ("frame", "frames", "pose", active["frame_pose"])):
            for name, e in store.entries(section).items():
                if e.get("slot") is None or e["slot"] != active[kind]:
                    continue
                named[kind] = name
                if live is not None and not _pose_equal(e[key], live):
                    drift.append({
                        "kind": kind, "name": name, "slot": e["slot"],
                        "cell_model": e[key], "controller": live,
                        "note": f"the controller's {kind} {e['slot']} is not "
                                f"what the cell model holds for {name!r}"})
        if named["tool"]:
            pname = store.get("tools", named["tool"]).get("payload")
            if pname and active["payload_kg"] is not None:
                want = store.get("payloads", pname)
                if abs(want["mass_kg"] - active["payload_kg"]) > MATCH_KG:
                    drift.append({
                        "kind": "payload", "name": pname,
                        "cell_model": want["mass_kg"],
                        "controller": active["payload_kg"],
                        "note": f"tool {named['tool']!r} carries payload "
                                f"{pname!r} in the cell model, but the "
                                f"controller's active payload "
                                + ("differs" if "not_read" not in load else
                                   "differed when it was last read"
                                   + last_read(load))})

        robot = store.robot()
        if not robot.get("firmware"):
            # Nothing saved yet, so the file has not learnt which arm this
            # is. Show what the controller says without writing on a GET.
            try:
                v = get_driver().version()
                robot.update(hardware=v.hardware, firmware=v.software)
                model = robot.get("model") or arm_from_hardware(v.hardware)
                if model:
                    robot.update(model=model, **{
                        k: ARMS[model][k] for k in (
                            "rated_payload_kg", "max_payload_kg")
                        if model in ARMS})
            except (RobotError, ValueError, TypeError):
                pass

        program = _program_state()
        return {
            "robot": robot,
            "active": active,
            "active_names": named,
            "drift": drift,
            "program_running": None if program is None else program == 2,
            "program_paused": None if program is None else program == 3,
            "firmware_can": {
                "report_flange_pose": _has("frames.flange_pose"),
                "look_up_tool_by_number": _has("frames.tool_by_id"),
                "look_up_payload_by_number": _has("payload.by_id"),
                "report_active_tool_offset": active["tool_offset"] is not None,
                "forward_kinematics": _has("kinematics.forward"),
            },
            "rotation_check": dict(rotation_check),
            "cell_model": store.health(),
        }

    # ------------------------------------------- writing to the controller
    def _before_apply(section: Section, name: str, body: ApplyBody,
                      token: str | None) -> dict[str, Any]:
        _must_hold(token)
        try:
            entry = get_store().get(section, name)
        except CellError as e:
            _refuse(e, 404)
        if entry.get("slot") is None:
            raise HTTPException(422, (
                f"{name!r} has no controller slot. Save it with a slot "
                f"number before writing it to the controller"))
        if not (body.confirm or full_access()):
            what = {
                "tools": "changes where the controller believes the working "
                         "point is. Every later move, and every taught point "
                         "used with this tool number, shifts with it",
                "frames": "relocates every position expressed in this work "
                          "frame",
                "payloads": "feeds the arm's collision detection and dynamic "
                            "model; a wrong value weakens a safety-relevant "
                            "function",
            }[section]
            raise HTTPException(400, (
                f"writing {name!r} to controller slot {entry['slot']} "
                f"{what}. Resend with confirm=true"))
        busy = _program_in_the_way()
        if busy:
            raise HTTPException(409, (
                f"a program is {busy}. Stop it before changing a tool, "
                f"frame or payload: the change would apply mid-path"))
        return entry

    def _record(section: Section, name: str, body: ApplyBody,
                token: str | None, **fields: Any) -> dict[str, Any]:
        controller = {"written_at": time.time(), "reason": body.reason,
                      "by": _who(token), **fields}
        try:
            get_store().update(section, name, controller=controller)
        except CellError as e:
            # The controller HAS been written. Say so rather than fail the
            # request and leave the caller thinking nothing happened.
            controller["cell_model_error"] = str(e)
        audit(f"setup.{section}.apply", name=name, **{
            k: v for k, v in controller.items() if k != "by"},
              actor=controller["by"])
        return {"name": name, "controller": controller,
                "program_state_known": _running() is not None}

    def _send(method: str, *args: Any) -> None:
        try:
            r = get_driver()._call(method, *args)
        except RobotError as e:
            raise HTTPException(502, f"{method} failed: {e}") from e
        code = r[0] if isinstance(r, list) else r
        if code != 0:
            raise HTTPException(502, f"{method} returned error {code}")

    # ------------------------------------------------------- slot overview
    def _history(kinds: tuple[str, ...]) -> list[dict[str, Any]]:
        if get_records is None:
            return []
        out: list[dict[str, Any]] = []
        with contextlib.suppress(Exception):
            for k in kinds:
                out += get_records().events(kind=k, limit=500,
                                            newest_first=True)
        return sorted(out, key=lambda e: e["ts"], reverse=True)

    def _slots(section: Section, lo: int, hi: int) -> dict[str, Any]:
        tool = section == "tools"
        by_id = _has("frames.tool_by_id") if tool else None
        active_raw = _read("GetActualTCPNum" if tool else "GetActualWObjNum", 0)
        active = int(active_raw[0]) if active_raw else None
        active_value = _num(_read("GetTCPOffset" if tool else "GetWObjOffset",
                                  0) or [], 6)
        names: dict[int, str] = {}
        with contextlib.suppress(Exception):
            for name, entry in get_store().entries(section).items():
                if isinstance(entry, dict) and entry.get("slot") is not None:
                    names[int(entry["slot"])] = name
        last: dict[int, dict[str, Any]] = {}
        # The history stores audited commands without the bus's "audit."
        for e in _history((f"frames.{'tool' if tool else 'work'}",
                           f"setup.{section}.apply")):
            d = e.get("data") or {}
            slot = d.get("frame_id", d.get("slot"))
            if slot is None or int(slot) in last:
                continue
            last[int(slot)] = {"at": e["ts"], "by": e.get("actor"),
                               "value": d.get("offset", d.get("written")),
                               "via": e["kind"],
                               # 1 = a force sensor frame, 0 = a tool (TCP)
                               "frame_type": d.get("frame_type", 0)}
        rows = []
        for n in range(lo, hi + 1):
            value, source = None, None
            if n == active and active_value:
                value, source = active_value, "the controller (active)"
            elif by_id:
                got = _num(_read("GetToolCoordWithID" if tool
                                 else "GetWObjCoordWithID", n) or [], 6)
                if got:
                    value, source = got, "the controller (by number)"
            rows.append({"slot": n, "active": n == active, "value": value,
                         "source": source, "cell_name": names.get(n),
                         "last_written_here": last.get(n),
                         "in_use": bool(value and any(abs(v) > 1e-6
                                                      for v in value))
                         if value else None})
        return {"active": active, "slots": rows}

    @router.get("/frames/tool-table")
    def tool_table_check():
        """Whether the active tool's offset matches its slot read by number.
        The controller's inverse kinematics use the slot; after the FR20's
        upgrade to 3.9.8 the slots were reset while the active offset
        survived, and joints solved 128 mm low. Read-only."""
        return tool_table.check(get_driver()._call)

    @router.get("/frames/tools/{slot}")
    def tool_slot(slot: int):
        """One tool slot, read from the controller by its number
        (GetToolCoordWithID, robot software 3.8.6 and later). Read-only."""
        if not 0 <= slot <= 14:
            raise HTTPException(422, "tool slots are numbered 0 to 14")
        if not _has("frames.tool_by_id"):
            raise HTTPException(501, (
                "this firmware cannot read a tool slot by its number "
                "(GetToolCoordWithID arrived in robot software 3.8.6)"))
        got = _num(_read("GetToolCoordWithID", slot) or [], 6)
        if got is None:
            raise HTTPException(502, f"the controller did not answer for "
                                     f"tool slot {slot}")
        active = _num(_read("GetActualTCPNum", 0) or [], 1)
        return {"slot": slot, "value": got,
                "active": active is not None and int(active[0]) == slot,
                "source": "the controller (by number)"}

    @router.get("/frames/slots")
    def frame_slots():
        """Every tool and work frame slot: its value where the controller
        will say, the name the cell model gives it, and the last time this
        gateway wrote it. Firmware before 3.8.6 has no lookup by number, so
        there only the ACTIVE slot is read from the controller and the rest
        come from this gateway's own record."""
        tools = _slots("tools", 0, 14)
        frames = _slots("frames", 0, 14)
        by_id = _has("frames.tool_by_id")
        return {
            "tools": tools, "frames": frames,
            "lookup_by_number": by_id,
            "note": None if by_id else (
                "This firmware cannot read a tool slot by its number "
                "(GetToolCoordWithID arrived in robot software 3.8.6), so "
                "only the active tool is read from the controller. Other "
                "slots show what this gateway wrote and when; a slot set "
                "from the teach pendant or the web app does not show here."),
        }

    @router.post("/cell/tools/{name}/apply")
    def apply_tool(name: str, body: ApplyBody,
                   x_fws_control_token: str | None = Header(default=None)):
        """Write a tool point to its controller slot, then try to read it
        back. On firmware with no lookup by number the read-back is only
        possible when that tool is the active one; otherwise `verified` is
        null and the cell model is the record of what the slot holds."""
        entry = _before_apply("tools", name, body, x_fws_control_token)
        slot, offset = entry["slot"], [float(v) for v in entry["offset"]]
        load_slot = 0
        if entry.get("payload"):
            try:
                load_slot = get_store().get(
                    "payloads", entry["payload"]).get("slot") or 0
            except CellError:
                load_slot = 0

        def read_back() -> tuple[Six | None, str]:
            if _has("frames.tool_by_id"):
                got = _num(_read("GetToolCoordWithID", slot) or [], 6)
                if got:
                    return got, "looked up by number"
            n = _num(_read("GetActualTCPNum", 0) or [], 1)
            if n is not None and int(n[0]) == slot:
                got = _num(_read("GetTCPOffset", 0) or [], 6)
                if got:
                    return got, "read from the active tool"
            return None, (f"this firmware has no lookup by number and tool "
                          f"{slot} is not the active tool, so the write "
                          f"could not be read back")

        def active_tool() -> int | None:
            n = _num(_read("GetActualTCPNum", 0) or [], 1)
            return None if n is None else int(n[0])

        active_before = active_tool()
        before, _ = read_back()
        # Wire: SetToolCoord(id, t_coord, type, install, toolID, loadNum)
        _send("SetToolCoord", slot, offset, 0, 0, 0, load_slot)
        after, how = read_back()
        active_after = active_tool()
        verified = None if after is None else _pose_equal(offset, after)
        extra: dict[str, Any] = {}
        # On the FR20 the write itself made the slot the active tool. The
        # gateway does not switch it back: re-selecting means rewriting the
        # other slot, and its type and load cannot be read back. Say it.
        if (active_after is not None and active_before is not None
                and active_after != active_before):
            extra["warning"] = (
                f"the active tool changed from {active_before} to "
                f"{active_after} with this write. Jogging and moves without "
                f"a tool number now use tool {active_after}. Select tool "
                f"{active_before} again on the teach pendant or the web app "
                f"if that is the tool on the flange")
        return _record(
            "tools", name, body, x_fws_control_token, slot=slot,
            written=offset, before=before, read_back=after,
            verified=verified, active_tool_before=active_before,
            active_tool_after=active_after, **extra,
            detail=how if verified is not False else
            f"{how}, and it does NOT match what was sent")

    @router.post("/cell/frames/{name}/apply")
    def apply_frame(name: str, body: ApplyBody,
                    x_fws_control_token: str | None = Header(default=None)):
        """Write a work frame to its controller slot, then try to read it
        back (only possible when that frame is the active one)."""
        entry = _before_apply("frames", name, body, x_fws_control_token)
        slot, pose = entry["slot"], [float(v) for v in entry["pose"]]

        def read_back() -> tuple[Six | None, str]:
            got = _num(_read("GetWObjCoordWithID", slot) or [], 6)
            if got:
                return got, "looked up by number"
            n = _num(_read("GetActualWObjNum", 0) or [], 1)
            if n is not None and int(n[0]) == slot:
                got = _num(_read("GetWObjOffset", 0) or [], 6)
                if got:
                    return got, "read from the active work frame"
            return None, (f"this firmware has no lookup by number and work "
                          f"frame {slot} is not the active one, so the "
                          f"write could not be read back")

        before, _ = read_back()
        # Wire: SetWObjCoord(id, coord, refFrame)
        _send("SetWObjCoord", slot, pose, 0)
        after, how = read_back()
        verified = None if after is None else _pose_equal(pose, after)
        return _record(
            "frames", name, body, x_fws_control_token, slot=slot,
            written=pose, before=before, read_back=after, verified=verified,
            detail=how if verified is not False else
            f"{how}, and it does NOT match what was sent")

    @router.post("/cell/payloads/{name}/apply")
    def apply_payload(name: str, body: ApplyBody,
                      x_fws_control_token: str | None = Header(default=None)):
        """Write a payload's mass and centre of gravity to its slot.

        The mass is sent first. If the controller then refuses the centre of
        gravity, the answer says the mass WAS written -- half a payload on
        the controller must not look like none.
        """
        entry = _before_apply("payloads", name, body, x_fws_control_token)
        slot = entry["slot"]
        mass = float(entry["mass_kg"])
        cog = [float(v) for v in entry["cog_mm"]]
        _payload_warnings(mass, cog, refuse=True)

        def read_back() -> tuple[dict[str, Any] | None, str]:
            if _has("payload.by_id"):
                got = _read("GetTargetPayloadWithID", slot)
                nums = _num(got or [], 4)
                if nums:
                    return ({"mass_kg": nums[0], "cog_mm": nums[1:4]},
                            "looked up by number")
            load = target_payload(get_driver())
            if "not_read" in load:
                # Held back because the status says a program runs. What
                # the controller answered before is not what is there now.
                return None, ("the payload was not read back: "
                              f"{load['not_read']}")
            if load["mass_kg"] is not None:
                return ({"mass_kg": load["mass_kg"],
                         "cog_mm": load["cog_mm"]},
                        "read from the active payload")
            return None, "this firmware did not report a payload"

        before, _ = read_back()
        # Wire: SetLoadWeight(loadNum, weight); SetLoadCoord(x, y, z, loadNum)
        # from release 3.8.6, SetLoadCoord(x, y, z) before it. The shape is
        # chosen before the mass goes out, so a firmware that takes neither
        # is refused whole instead of left with half a payload.
        cog_args: tuple[Any, ...] = (cog[0], cog[1], cog[2], slot)
        takes = fw.expect("SetLoadCoord",
                          getattr(get_driver(), "firmware", None))
        if takes.known and not takes.accepts("4"):
            if not takes.accepts("3"):
                raise HTTPException(409, (
                    f"blocked: release {takes.release} takes SetLoadCoord in "
                    f"a shape this gateway does not send, so the centre of "
                    f"gravity could not follow the mass. Nothing was "
                    f"written."))
            cog_args = cog_args[:3]
        _send("SetLoadWeight", slot, mass)
        cog_error = None
        try:
            _send("SetLoadCoord", *cog_args)
        except HTTPException as e:
            cog_error = str(e.detail)
        after, how = read_back()

        verified: bool | None = None
        detail = how
        if after is not None:
            same = abs(after["mass_kg"] - mass) <= MATCH_KG and (
                after["cog_mm"] is None or all(
                    abs(after["cog_mm"][i] - cog[i]) <= 0.05
                    for i in range(3)))
            if same:
                verified = True
            elif how == "looked up by number":
                verified = False
                detail = f"{how}, and it does NOT match what was sent"
            else:
                detail = (f"the active payload reads differently; this "
                          f"firmware cannot say whether slot {slot} is the "
                          f"active one, so the write is unconfirmed")
        if cog_error:
            verified = False
            detail = (f"the MASS was written, but the centre of gravity was "
                      f"refused ({cog_error}). Set it on the pendant")
        return _record(
            "payloads", name, body, x_fws_control_token, slot=slot,
            written={"mass_kg": mass, "cog_mm": cog}, before=before,
            read_back=after, verified=verified, detail=detail)

    return router


__all__ = ["ARMS", "build"]
