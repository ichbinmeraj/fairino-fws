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
from pydantic import Field

from . import handguide as hg
from . import heartbeat, programs_api, workflow
from . import pathrecord as pr
from .access import full_access
from .control import LeaseRefused
from .driver import RobotError
from .faults import summary
from .files import TransferError, upload_lua
from .finite_model import FiniteModel
from .lua_lint import fatal, lint_text
from .poses import PoseError
from .telemetry import FRESH_S

PREFIX = "/api/v1"
REPLAY_PROGRAM = "fws_replay.lua"
#: The lowest global speed a replay starts at. At 5 % an FR20 replay of a
#: 20 s path ran 22 minutes and the controller answered no command, stops
#: included, until it ended.
MIN_REPLAY_GLOBAL_PCT = 10


class StartBody(FiniteModel):
    name: str | None = Field(
        default=None, max_length=24,
        description="path name; left out, the next free path_NNN is used")
    period_ms: int = Field(
        default=4, description="the controller's sampling period: 2, 4 or 8")
    overwrite: bool = Field(
        default=False, description="record over a path of the same name")


class ReplayBody(FiniteModel):
    speed: float = Field(
        default=25.0, gt=0, le=100,
        description="percent of the speed the hand moved at; 100 replays "
                    "the path as it was recorded")
    smooth: bool = Field(
        default=False,
        description="MoveTPD's blend argument: false sends 0, which is what "
                    "has run on the FR20; true sends 1, not yet run there")
    confirm: bool = False


#: How long after SetTPDStart the fault state is read.
START_SETTLE_S = 0.3


def _minutes(duration_s, speed_pct: float, global_pct: float) -> str:
    """How long a replay takes, in words."""
    if not duration_s:
        return "an unknown time"
    s = float(duration_s) * 100.0 / speed_pct * 100.0 / global_pct
    return f"{s:.0f} s" if s < 120 else f"{s / 60:.0f} min"


def _fault(d) -> dict | None:
    """The controller's fault as code and text, or None when it has none.
    A fault that cannot be read is reported as none: it stops nothing here
    and the next check reads it again."""
    try:
        main, sub = d.error_code()
    except (RobotError, OSError, IndexError, TypeError, ValueError):
        return None
    if not (main or sub):
        return None
    return {"main": main, "sub": sub, "code": f"{main}/{sub}",
            "text": summary(main, sub)}


def build(get_recorder, get_store, get_guide, get_driver, get_telemetry,
          get_poses, get_settings, get_control, audit, get_limits=None,
          get_margin=None, get_zone_guard=None,
          get_global_speed=None) -> APIRouter:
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
            "replaying": get_recorder().replaying(),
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
        # The controller can answer 0 and then fault on the file (7/7, "The
        # tpd file creation failed", seen on the FR20). That is not a
        # recording.
        time.sleep(START_SETTLE_S)
        fault = _fault(d)
        if fault:
            with contextlib.suppress(RobotError, OSError):
                d.stop_call("SetWebTPDStop")
            audit("handguide.record.refused", actor=by, name=name,
                  method="SetTPDStart", fault=fault["code"])
            raise HTTPException(502, (
                f"the controller faulted when the recording started "
                f"({fault['text']}). Nothing is being recorded."))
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
                    f"controller did not close it cleanly "
                    f"({out['controller_stop']}). {out['name']} will not "
                    f"be replayed from here; record it again."),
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
        try:
            # The name is written into the replay program inside quotes. A
            # recording kept under a name that is no longer taken can be
            # read and deleted, and is not replayed.
            pr.validate_name(name)
        except pr.PathError as e:
            raise HTTPException(422, str(e)) from e
        _gate("motion", x_fws_control_token)
        _gate("program", x_fws_control_token)
        if get_recorder().active:
            raise HTTPException(409, "a path is being recorded; stop it first")
        running = get_recorder().replaying()
        if running:
            raise HTTPException(409, (
                f"{running['name']} is being replayed since "
                f"{running['for_s']:.0f} s and has not been seen to end."))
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

        if rec.get("controller_fault") or rec.get(
                "controller_stop", "ok") != "ok":
            raise HTTPException(409, {
                "code": "bad_recording",
                "message": (
                    f"{name} was not closed cleanly on the controller "
                    f"({rec.get('controller_stop')}), so its file there "
                    f"cannot be relied on. Record it again.")})
        if (not rec.get("replayed") and body.speed > pr.UNPROVEN_MAX_PCT
                and not full_access()):
            raise HTTPException(409, {
                "code": "unproven_speed",
                "message": (
                    f"{name} has never completed a replay, so its first "
                    f"one runs at {pr.UNPROVEN_MAX_PCT:g}% or slower; "
                    f"{body.speed:g}% was asked. Faster replays open once "
                    f"one has run to the end of the path."),
                "max_speed": pr.UNPROVEN_MAX_PCT})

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
        corrected = False
        if "start_source" not in rec:
            # Recorded before the gateway asked the controller where the
            # path begins: its start is the gateway's first sample, which
            # is not the recording's first point. Ask now, once.
            got = pr.controller_start(d, name, start, rec.get("start_tcp"))
            pr.apply_controller_start(rec, got)
            with contextlib.suppress(OSError):
                get_store().save(rec)
            if got.get("ok"):
                corrected = get_recorder().save_start(rec)
                start = rec["start_joints"]
                audit("handguide.record.start_corrected", name=name,
                      moved_mm=got.get("moved_mm"))
            fault = _fault(d)
            if fault:
                raise HTTPException(409, (
                    f"asking the controller for the start of {name} left "
                    f"a fault ({fault['text']}). Clear it, then try "
                    f"again."))
        err = pr.joint_error(joints, start)
        if err > pr.AT_START_DEG and not full_access():
            raise HTTPException(409, {
                "code": "not_at_start",
                "message": (
                    f"the arm is not at the start of {name}: the largest "
                    f"joint difference is {err:.2f} deg (allowed "
                    f"{pr.AT_START_DEG:g}). Go to {rec.get('start_pose')} "
                    f"first with POST /api/v1/teach/goto."
                    + (" The start was just corrected to the first point "
                       "the controller recorded, so go to start again."
                       if corrected else "")),
                "start_corrected": corrected,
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

        gs = get_global_speed().read()
        if not gs["known"]:
            raise HTTPException(409, {
                "code": "global_speed_unknown",
                "why": gs["why"],
                "last_set": gs["last_set"],
                "message": (
                    f"the robot's global speed is not known. {gs['why']} "
                    "The replay percentage multiplies it: at a global "
                    "speed of 5% an FR20 took 22 minutes for a 20 s path "
                    "and answered no command meanwhile. "
                    "Set it first with PUT /api/v1/robot/speed.")})
        if gs["percent"] < MIN_REPLAY_GLOBAL_PCT:
            raise HTTPException(409, {
                "code": "global_speed_too_low",
                "message": (
                    f"the global speed was last set from here to "
                    f"{gs['percent']}%. Replays start only from "
                    f"{MIN_REPLAY_GLOBAL_PCT}%: at 5% an FR20 replay of a "
                    f"20 s path ran 22 minutes and the controller answered "
                    f"no command, stops included, until it ended. Set the "
                    f"global speed higher with PUT /api/v1/robot/speed and "
                    f"slow the replay with its own speed instead."),
                "global_speed": gs["percent"],
                "min_global_speed": MIN_REPLAY_GLOBAL_PCT})
        expected_s = round(float(rec.get("duration_s") or 0.0) * 100.0
                           / body.speed * 100.0 / gs["percent"], 1)
        # Where the controller's status was compared with that speed and
        # agrees, say so. Anywhere else the gateway has only its own word.
        since = ("the controller's status says the same now"
                 if (gs.get("reported") or {}).get("agrees") is True
                 else "the pendant can have changed it since")
        if not (body.confirm or full_access()):
            raise HTTPException(400, {
                "message": (
                    f"this replays {name}: {rec.get('duration_s')} s of "
                    f"hand-guided motion, at {body.speed:g}% of the speed "
                    f"the hand moved at. The arm moves by itself along the "
                    f"whole path. The checks used the gateway's copy "
                    f"({len(samples)} samples), which is coarser than the "
                    f"controller's recording. It also replaces the loaded "
                    f"program with {REPLAY_PROGRAM}. "
                    f"STOP FROM HERE MAY NOT WORK: in one very slow "
                    f"replay on the FR20 the controller answered no "
                    f"command, stops included, until it ended, and a stop "
                    f"during a replay has not been tried. Count on the "
                    f"E-stop or the pendant only. "
                    f"The percentage multiplies the robot's global speed. "
                    f"That was last set from here to {gs['percent']}% "
                    f"({gs['age_s'] / 60:.0f} min ago; {since}), so the "
                    f"arm moves at about "
                    f"{body.speed * gs['percent'] / 100:g}% of the "
                    f"recorded speed and the replay takes about "
                    f"{_minutes(rec.get('duration_s'), body.speed, gs['percent'])}. "
                    f"Clear the cell, stand at the E-stop, then resend "
                    f"with confirm=true"),
                "no_remote_stop": True,
                "global_speed": gs["percent"],
                "expected_s": expected_s,
                "duration_s": rec.get("duration_s"),
                "samples": len(samples), "zones_checked": zones_checked})

        source = pr.replay_source(name, body.speed, body.smooth)
        problems = fatal(lint_text(source))
        if problems:                           # pragma: no cover - guard
            raise HTTPException(500, f"generated program failed lint: "
                                     f"{problems[0]}")
        previous = None
        with contextlib.suppress(RobotError, IndexError, TypeError):
            previous = d._call("GetLoadedProgram")[1] or None
        try:
            upload_lua(d, REPLAY_PROGRAM, heartbeat.wrap(source).encode())
        except (TransferError, RobotError) as e:
            raise HTTPException(502, f"could not upload the replay: {e}") \
                from e
        # Recorded BEFORE anything that moves.
        audit("handguide.replay", actor=_holder(x_fws_control_token),
              name=name, speed=body.speed, smooth=body.smooth,
              duration_s=rec.get("duration_s"),
              samples=len(samples), zones_checked=zones_checked,
              previous_program=previous, mode_source=mode_source)
        # The pendant or WebApp can change the global speed without this
        # gateway seeing, and 3.8 cannot read it back: send the value
        # every number above was worked out from, right before the start.
        try:
            err = d._call("SetSpeed", int(gs["percent"]))
        except RobotError as e:
            raise HTTPException(502, (
                f"could not re-set the global speed to {gs['percent']}% "
                f"before the replay, so it did not start: {e}")) from e
        if err not in (0, None):
            raise HTTPException(502, (
                f"the controller refused SetSpeed({gs['percent']}) with "
                f"error {err}; the replay did not start"))
        get_global_speed().remember(int(gs["percent"]))
        programs_api.load_on_controller(d, REPLAY_PROGRAM)
        programs_api.run_on_controller(d)
        # "Seen running" is not "moving": the controller can start the
        # program and fault on the path file within a second.
        deadline = time.monotonic() + pr.FAULT_WATCH_S
        while True:
            fault = _fault(d)
            if fault or time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        if fault:
            audit("handguide.replay.faulted",
                  actor=_holder(x_fws_control_token), name=name,
                  speed=body.speed, main=fault["main"], sub=fault["sub"])
            raise HTTPException(502, {
                "code": "replay_faulted",
                "message": (
                    f"the replay of {name} started and the controller "
                    f"faulted at once ({fault['text']}). Do not expect "
                    f"motion from it. "
                    + ("On the FR20 this fault meant that the arm was not "
                       "on the first point of the recording as the "
                       "controller holds it. "
                       + ("The start used here came from the controller, "
                          "so look at the controller's log."
                          if rec.get("start_source") == "controller" else
                          "The controller could not be asked for that "
                          f"point ({rec.get('start_unknown_because')}); "
                          "record the path again and hold the arm still "
                          "for two seconds after starting.")
                       if fault["sub"] == 12 else
                       "Pressing Play again will raise the same fault "
                       "until the cause is fixed.")),
                "fault": fault})
        get_recorder().replay_started(name, body.speed,
                                      rec.get("duration_s"), expected_s)
        return {
            "moving": True, "name": name, "speed": body.speed,
            "fault_watch_s": pr.FAULT_WATCH_S,
            "no_remote_stop": True,
            "global_speed": gs["percent"], "expected_s": expected_s,
            "duration_s": rec.get("duration_s"),
            "loaded_program": REPLAY_PROGRAM,
            "previous_program": previous,
            "zones_checked": zones_checked,
            "note": (f"{REPLAY_PROGRAM} is now the loaded program. A stop "
                     f"from here may not reach the controller during a "
                     f"replay: count on the E-stop or the pendant. "
                     f"GET /api/v1/handguide/recordings shows the replay "
                     f"under 'replaying' until it has ended."),
        }

    return router
