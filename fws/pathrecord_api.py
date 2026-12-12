"""Routes for hand-guided paths (see fws/pathrecord.py for what they are).

    GET    /api/v1/handguide/recordings               what is recorded, and
                                                      whether one is running
    GET    /api/v1/handguide/recordings/{name}        one path, with samples
    POST   /api/v1/handguide/recordings               start recording
    POST   /api/v1/handguide/recordings/finish        stop recording
    DELETE /api/v1/handguide/recordings/{name}        forget a path
    POST   /api/v1/handguide/recordings/{name}/replay play it back

Recording starts only inside a hand-guide session, for the client that
opened it. Stopping is never gated. Replay is robot motion: it takes the
motion and program leases, AUTO mode, the arm standing at the start of the
path, the limit and zone checks on the gateway's copy, and a confirmation.
"""
from __future__ import annotations

import contextlib
import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from . import handguide as hg
from . import pathrecord as pr
from . import workflow
from .access import full_access
from .control import LeaseRefused
from .driver import RobotError
from .files import TransferError, upload_lua
from .lua_lint import fatal, lint_text
from .poses import PoseError
from .telemetry import FRESH_S

PREFIX = "/api/v1"
REPLAY_PROGRAM = "fws_replay.lua"


class StartBody(BaseModel):
    name: str | None = Field(
        default=None, max_length=24,
        description="path name; left out, the next free path_NNN is used")
    period_ms: int = Field(
        default=4, description="the controller's sampling period: 2, 4 or 8")
    overwrite: bool = Field(
        default=False, description="record over a path of the same name")


class ReplayBody(BaseModel):
    speed: float = Field(
        default=25.0, gt=0, le=100,
        description="percent of the speed the hand moved at; 100 replays "
                    "the path as it was recorded")
    confirm: bool = False


def build(get_recorder, get_store, get_guide, get_driver, get_telemetry,
          get_poses, get_settings, get_control, audit, get_limits=None,
          get_margin=None, get_zone_guard=None) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["handguide"])

    def _gate(domain: str, token: str | None) -> None:
        try:
            get_control().gate(domain, token)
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

    def _get(name: str) -> dict[str, Any]:
        try:
            return get_store().get(name)
        except pr.PathError as e:
            raise HTTPException(
                422 if "invalid" in str(e) else 404, str(e)) from e

    def _at_start(rec: dict[str, Any]) -> dict[str, Any]:
        snap, age = _fresh()
        joints, start = snap.get("joints"), rec.get("start_joints")
        if not joints or not start or age is None or age > FRESH_S:
            return {"known": False, "at_start": False, "error_deg": None}
        err = pr.joint_error(joints, start)
        return {"known": True, "at_start": err <= pr.AT_START_DEG,
                "error_deg": round(err, 2)}

    # ---------------------------------------------------------------- read
    @router.get("/handguide/recordings")
    def listing():
        """Recorded paths, newest first, and the recording that is running
        now, if any."""
        return {
            "recording": get_recorder().running(),
            "last": get_recorder().last(),
            "items": get_store().list(),
            "periods_ms": list(pr.PERIODS_MS),
            "max_record_s": pr.MAX_RECORD_S,
            "at_start_deg": pr.AT_START_DEG,
            "replay_program": REPLAY_PROGRAM,
        }

    @router.get("/handguide/recordings/{name}")
    def one(name: str):
        """One path with the gateway's samples ([t, j1..j6], seconds and
        degrees), and whether the arm stands at its start now."""
        rec = _get(name)
        return {**rec, "now": _at_start(rec)}

    # --------------------------------------------------------------- record
    @router.post("/handguide/recordings", status_code=201)
    def start(body: StartBody,
              x_fws_control_token: str | None = Header(default=None)):
        """Start recording the path the hand takes. Only inside a hand-guide
        session, for the client that opened it."""
        _gate("motion", x_fws_control_token)
        guide, recorder, store = get_guide(), get_recorder(), get_store()
        if not guide.active:
            raise HTTPException(409, (
                "no hand-guide session is open. Start hand-guiding with "
                "POST /api/v1/handguide/enter first; the recording follows "
                "the hand, so there is nothing to record before that"))
        if not (guide.holds(x_fws_control_token) or full_access()):
            raise HTTPException(423, (
                "this hand-guide session belongs to another client"))
        if recorder.active:
            raise HTTPException(409, (
                f"{recorder.running()['name']} is being recorded. Stop it "
                f"with POST /api/v1/handguide/recordings/finish"))
        if body.period_ms not in pr.PERIODS_MS:
            raise HTTPException(422, "period_ms must be 2, 4 or 8")
        try:
            name = pr.validate_name(body.name or store.next_name())
        except pr.PathError as e:
            raise HTTPException(422, str(e)) from e
        if store.exists(name) and not body.overwrite:
            raise HTTPException(409, (
                f"a path named {name} exists. Choose another name, or "
                f"resend with overwrite=true"))
        snap, age = _fresh()
        if not snap.get("joints") or age is None or age > FRESH_S:
            raise HTTPException(503, (
                "refusing to record without a fresh status frame: the "
                "gateway could not keep its own copy of the path"))

        d = get_driver()
        tool = wobj = 0
        with contextlib.suppress(RobotError, IndexError, TypeError,
                                 ValueError):
            tool = int(d._call("GetActualTCPNum", 0)[1])
            wobj = int(d._call("GetActualWObjNum", 0)[1])
        by = _holder(x_fws_control_token)
        audit("handguide.record.start", actor=by, name=name,
              period_ms=body.period_ms, tool=tool, wobj=wobj)
        # Wire: (type 1 = joint positions, name, period_ms, DI mask, DO mask)
        sends = (
            ("SetTPDParam", lambda: d._call(
                "SetTPDParam", 1, name, body.period_ms, 0, 0)),
            ("SetTPDStart", lambda: d._call(
                "SetTPDStart", 1, name, body.period_ms, 0, 0)),
        )
        for method, send in sends:
            try:
                rtn = send()
            except RobotError as e:
                audit("handguide.record.refused", actor=by, name=name,
                      method=method, error=str(e))
                raise HTTPException(502, (
                    f"the controller refused {method} ({e}). Nothing is "
                    f"being recorded.")) from e
            code = rtn[0] if isinstance(rtn, list) else rtn
            if code != 0:
                audit("handguide.record.refused", actor=by, name=name,
                      method=method, code=code)
                raise HTTPException(502, (
                    f"{method} returned error {code}. Nothing is being "
                    f"recorded."))
        return {"recording": recorder.begin(
            name, by=by, period_ms=body.period_ms, tool=tool, wobj=wobj),
            "note": ("the controller is recording. Stop with POST "
                     "/api/v1/handguide/recordings/finish; it also stops when "
                     "hand-guiding ends.")}

    @router.post("/handguide/recordings/finish")
    def finish(x_fws_control_token: str | None = Header(default=None)):
        """Stop recording and keep the path. Never gated. This ends the
        recording only: it is not a motion stop and is not named one."""
        out = get_recorder().stop("asked through the API",
                                  actor=_holder(x_fws_control_token))
        if out is None:
            return {"recording": None, "saved": None,
                    "note": "nothing was being recorded"}
        if not out["ok"]:
            raise HTTPException(502, {
                "message": (
                    f"the recording was closed on the gateway, but the "
                    f"controller did not confirm the stop "
                    f"({out['controller_stop']}). Check the pendant before "
                    f"replaying {out['name']}."),
                "saved": out})
        return {"recording": None, "saved": out}

    @router.delete("/handguide/recordings/{name}")
    def delete(name: str,
               x_fws_control_token: str | None = Header(default=None)):
        """Forget a path, on the gateway and on the controller."""
        _gate("motion", x_fws_control_token)
        rec = _get(name)
        if (get_recorder().running() or {}).get("name") == name:
            raise HTTPException(409, f"{name} is being recorded")
        controller = "ok"
        try:
            rtn = get_driver()._call("SetTPDDelete", name)
            code = rtn[0] if isinstance(rtn, list) else rtn
            if code != 0:
                controller = f"error {code}"
        except RobotError as e:
            controller = f"error: {e}"
        get_store().delete(name)
        with contextlib.suppress(PoseError):
            get_poses().delete(rec.get("start_pose") or "")
        audit("handguide.record.delete", name=name, controller=controller)
        return {"deleted": name, "controller": controller}

    # --------------------------------------------------------------- replay
    @router.post("/handguide/recordings/{name}/replay")
    def replay(name: str, body: ReplayBody,
               x_fws_control_token: str | None = Header(default=None)):
        """Play a recorded path back, from its start."""
        settings = get_settings()
        pol = workflow.policy(settings.server.data_dir).get()
        if not (pol["goto_enabled"] or full_access()):
            raise HTTPException(403, (
                "replaying a path is switched off with go-to moves "
                "(workflow policy goto_enabled = false). A replay is real "
                "motion started from here. Turn it on with "
                "PUT /api/v1/workflow/policy when someone can watch the arm "
                "with a hand on the E-stop, and make the first replay slow."))
        rec = _get(name)
        _gate("motion", x_fws_control_token)
        _gate("program", x_fws_control_token)
        if get_recorder().active:
            raise HTTPException(409, "a path is being recorded; stop it first")
        if get_guide().active:
            raise HTTPException(409, (
                "the arm is in hand-guide mode. Stop hand-guiding first; a "
                "replay needs the arm holding its position"))
        samples = rec.get("samples") or []
        start = rec.get("start_joints")
        if len(samples) < 2 or not start:
            raise HTTPException(409, (
                f"{name} has no usable copy on the gateway "
                f"({len(samples)} samples), so its start and its path "
                f"cannot be checked. Record it again."))

        d = get_driver()
        snap, age = _fresh()
        joints = snap.get("joints")
        if not joints or age is None or age > FRESH_S:
            raise HTTPException(503, (
                "refusing to move without a live, trusted position: the last "
                "status frame is "
                + ("missing" if age is None else f"{age:.1f} s old")))
        mode, mode_source = hg.mode(d, snap, age)
        if mode != "auto" and not full_access():
            raise HTTPException(409, (
                "a replay is run only in AUTO mode, and the mode is "
                + ("MANUAL" if mode == "manual" else "not known")
                + f" (source: {mode_source}). Set AUTO with "
                "PUT /api/v1/robot/mode once the cell is clear."))
        state = hg.program_state(d)
        if state != 1:
            raise HTTPException(409, (
                "a replay replaces the loaded program, so the interpreter "
                "must be stopped; it is "
                + hg.PROGRAM_STATE.get(state or 0, "not readable")))
        try:
            main, sub = d.error_code()
        except RobotError as e:
            raise HTTPException(502, f"cannot read fault state: {e}") from e
        if main or sub:
            raise HTTPException(409, (
                f"the controller is faulted (main {main}, sub {sub}); clear "
                f"that first"))
        err = pr.joint_error(joints, start)
        if err > pr.AT_START_DEG and not full_access():
            raise HTTPException(409, {
                "code": "not_at_start",
                "message": (
                    f"the arm is not at the start of {name}: the largest "
                    f"joint difference is {err:.2f} deg (allowed "
                    f"{pr.AT_START_DEG:g}). Go to {rec.get('start_pose')} "
                    f"first with POST /api/v1/teach/goto."),
                "start_pose": rec.get("start_pose"),
                "error_deg": round(err, 2)})

        limits = get_limits() if get_limits else None
        margin = get_margin() if get_margin else 0.0
        if limits and not full_access():
            for s in samples:
                for i, (lo, hi) in enumerate(limits):
                    if not (lo + margin <= s[1 + i] <= hi - margin):
                        raise HTTPException(409, (
                            f"blocked: {s[0]:.1f} s into {name}, J{i + 1} is "
                            f"at {s[1 + i]:.2f} deg, outside its safe band "
                            f"[{lo + margin:.1f}, {hi - margin:.1f}]"))
        zones_checked = False
        if get_zone_guard is not None:
            check = get_zone_guard().program_checker()
            if check is not None:
                prev = None
                for s in samples:
                    problem = check(prev, s[1:], "MoveTPD")
                    if problem:
                        raise HTTPException(409, (
                            f"blocked: {s[0]:.1f} s into {name}: {problem}"))
                    prev = s[1:]
                zones_checked = True

        if not (body.confirm or full_access()):
            raise HTTPException(400, {
                "message": (
                    f"this replays {name}: {rec.get('duration_s')} s of "
                    f"hand-guided motion, at {body.speed:g}% of the speed "
                    f"the hand moved at. The arm moves by itself along the "
                    f"whole path. The checks used the gateway's copy "
                    f"({len(samples)} samples), which is coarser than the "
                    f"controller's recording. It also replaces the loaded "
                    f"program with {REPLAY_PROGRAM}. Clear the cell, keep "
                    f"the E-stop in reach, then resend with confirm=true"),
                "duration_s": rec.get("duration_s"),
                "samples": len(samples), "zones_checked": zones_checked})

        source = pr.replay_source(name, body.speed)
        problems = fatal(lint_text(source))
        if problems:                           # pragma: no cover - guard
            raise HTTPException(500, f"generated program failed lint: "
                                     f"{problems[0]}")
        previous = None
        with contextlib.suppress(RobotError, IndexError, TypeError):
            previous = d._call("GetLoadedProgram")[1] or None
        try:
            upload_lua(d, REPLAY_PROGRAM, source.encode())
        except (TransferError, RobotError) as e:
            raise HTTPException(502, f"could not upload the replay: {e}") \
                from e
        # Recorded BEFORE anything that moves.
        audit("handguide.replay", actor=_holder(x_fws_control_token),
              name=name, speed=body.speed, duration_s=rec.get("duration_s"),
              samples=len(samples), zones_checked=zones_checked,
              previous_program=previous, mode_source=mode_source)
        for method, args in (("ProgramLoad", (REPLAY_PROGRAM,)),
                             ("ProgramRun", ())):
            try:
                rtn = d._call(method, *args)
            except RobotError as e:
                raise HTTPException(502, f"{method}: {e}") from e
            code = rtn[0] if isinstance(rtn, list) else rtn
            if code != 0:
                raise HTTPException(502, f"{method} returned error {code}")
        return {
            "moving": True, "name": name, "speed": body.speed,
            "duration_s": rec.get("duration_s"),
            "loaded_program": REPLAY_PROGRAM,
            "previous_program": previous,
            "zones_checked": zones_checked,
            "note": (f"{REPLAY_PROGRAM} is now the loaded program. Watch "
                     f"GET /api/v1/execution for the end of the replay; "
                     f"stop with POST /api/v1/safety/stop."),
        }

    return router
