"""Teaching: waypoint sequences, free-drive, go to a pose, return home.

    GET    /api/v1/sequences                    list
    GET    /api/v1/sequences/{name}             read one
    PUT    /api/v1/sequences/{name}             write one
    DELETE /api/v1/sequences/{name}             forget one
    POST   /api/v1/sequences/{name}/program     Lua source from it
    POST   /api/v1/teach/stepped                a step copy of any program


    POST   /api/v1/teach/goto                   move to a taught pose
    POST   /api/v1/teach/return-home            move to the home pose

Building and generating are data operations and move nothing. The last three
act on the robot, and each is guarded in the handler that sends it:

FREE-DRIVE makes the arm compliant so a person can push it by hand. If the
payload set on the controller is wrong, a compliant arm drifts or drops. So
entering needs the motion lease, a confirmation that shows the payload the
controller is using, a stopped program and no fault. LEAVING is never
refused and needs nothing, like a stop.

GO TO sends the arm to an absolute target, so it is off until someone turns
it on in the workflow policy. It does not use the RPC move that once went
300 mm wrong. It writes a one-line program with a literal MoveJ, the form the
production programs use, uploads it as `fws_goto.lua`, runs the gateway's
path check on it, loads it and starts it. That replaces the loaded program:
the answer names the one that was loaded before, and the operator loads it
again afterwards. A go-to is refused in manual mode and when the mode is not
known, while a program runs, on a fault, on stale telemetry, above the
policy's speed cap, and when the target is outside the soft limits.

None of this is a safety function. The first go-to on each robot and each
firmware is a supervised test with a person at the E-stop.
"""
from __future__ import annotations

import contextlib
import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from . import handguide, programs_api, sequences, workflow
from .access import full_access
from .control import LeaseRefused
from .driver import RobotError
from .files import TransferError, upload_lua
from .lua_lint import fatal, lint_text
from .poses import PoseError
from .telemetry import FRESH_S

PREFIX = "/api/v1"
GOTO_PROGRAM = "fws_goto.lua"
PROGRAM_STATE = {1: "stopped", 2: "running", 3: "paused"}


class SequenceBody(BaseModel):
    steps: list[dict[str, Any]] = Field(max_length=sequences.MAX_STEPS)
    speed: float = Field(default=20.0, gt=0, le=100,
                         description="percent, for moves without their own")
    note: str = Field(default="", max_length=500)
    expect_revision: int | None = Field(
        default=None,
        description="refuse if the stored sequence is not at this revision")


class GenerateBody(BaseModel):
    step_mode: bool = Field(
        default=False, description="hold after every move until resumed")


class SteppedBody(BaseModel):
    source: str = Field(max_length=512 * 1024)


class GotoBody(BaseModel):
    pose: str
    speed: float = Field(default=5.0, gt=0, le=100)
    confirm: bool = False


class HomeBody(BaseModel):
    speed: float = Field(default=5.0, gt=0, le=100)
    confirm: bool = False


def build(get_driver, get_telemetry, get_poses, get_settings, get_control,
          audit, get_limits=None, get_margin=None,
          get_zone_guard=None, get_signals=None) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["teach"])

    def data_dir():
        return get_settings().server.data_dir

    def _seqs() -> sequences.SequenceStore:
        return sequences.store(data_dir())

    def _gate(domain: str, token: str | None) -> None:
        try:
            get_control().gate(domain, token)
        except LeaseRefused as e:
            raise HTTPException(e.status, str(e)) from e

    def _software() -> str | None:
        try:
            return get_driver().version().software
        except (RobotError, ValueError, TypeError):
            return None

    def _program_state() -> int | None:
        try:
            rtn = get_driver()._call("GetProgramState")
        except RobotError:
            return None
        return rtn[1] if isinstance(rtn, list) and len(rtn) > 1 else None

    def _fresh() -> tuple[dict[str, Any], float | None]:
        snap = get_telemetry().snapshot()
        ts = snap.get("ts")
        return snap, (None if not ts else time.time() - ts)

    def _mode(snap: dict[str, Any], age: float | None) -> tuple[str | None, str]:
        """auto / manual / None, and where the answer came from."""
        return handguide.mode(get_driver(), snap, age)

    # ------------------------------------------------------------ sequences
    @router.get("/sequences")
    def list_sequences():
        s = _seqs()
        return {"sequences": s.list(), "load_error": s.load_error,
                "step_kinds": list(sequences.STEP_KINDS)}

    @router.get("/sequences/{name}")
    def get_sequence(name: str):
        try:
            return _seqs().get(name)
        except sequences.SequenceError as e:
            raise HTTPException(404, str(e)) from e

    @router.put("/sequences/{name}")
    def put_sequence(name: str, body: SequenceBody,
                     x_fws_control_token: str | None = Header(default=None)):
        """Write a sequence. It is the data a later program is built from,
        so it needs the config lease like a pose does."""
        _gate("config", x_fws_control_token)
        try:
            seq = _seqs().save(name, body.steps, speed=body.speed,
                               note=body.note,
                               expect_revision=body.expect_revision)
        except sequences.SequenceError as e:
            raise HTTPException(
                409 if "changed since" in str(e) else 422, str(e)) from e
        audit("sequences.write", name=name, steps=len(seq["steps"]),
              revision=seq["revision"])
        return seq

    @router.delete("/sequences/{name}")
    def delete_sequence(name: str,
                        x_fws_control_token: str | None = Header(default=None)):
        _gate("config", x_fws_control_token)
        try:
            _seqs().delete(name)
        except sequences.SequenceError as e:
            raise HTTPException(404, str(e)) from e
        audit("sequences.delete", name=name)
        return {"deleted": name}

    @router.post("/sequences/{name}/program")
    def sequence_program(name: str, body: GenerateBody):
        """Lua source for a sequence. Nothing is uploaded or run: upload it
        with PUT /programs/{name}, then take it through
        /release/programs/{name}/check."""
        try:
            seq = _seqs().get(name)
        except sequences.SequenceError as e:
            raise HTTPException(404, str(e)) from e
        try:
            out = sequences.generate(
                seq, get_poses().get,
                allow_linear=(get_settings().features.enable_movel
                              or full_access()),
                step_mode=body.step_mode, software=_software(),
                io_names=(get_signals().io_names()
                          if get_signals is not None else None))
        except sequences.SequenceError as e:
            raise HTTPException(422, str(e)) from e
        findings = fatal(lint_text(out["source"]))
        out["lint_errors"] = [str(f) for f in findings]
        out["next"] = ("PUT /api/v1/programs/{name} to upload, then "
                       "POST /api/v1/release/programs/{name}/check")
        return out

    @router.get("/poses/{name}/usage")
    def pose_usage(name: str):
        """Sequences that use a pose, to look at before changing it."""
        return {"pose": name, "sequences": _seqs().using_pose(name),
                "home": workflow.policy(data_dir()).get()["home_pose"] == name}

    @router.post("/teach/stepped")
    def stepped(body: SteppedBody):
        """A copy of a program that holds after each motion line.

        This firmware family has no single-step command on its RPC interface,
        so stepping is written into a copy of the program. The copy is a new
        file with a new hash and goes through the same release checks.
        """
        return sequences.stepped(body.source)

    # ----------------------------------------------------------------- goto
    def _goto(pose_name: str, speed: float, confirm: bool, token: str | None,
              *, action: str) -> dict[str, Any]:
        settings = get_settings()
        pol = workflow.policy(data_dir()).get()
        if not (pol["goto_enabled"] or full_access()):
            raise HTTPException(403, (
                "go-to moves are switched off (workflow policy goto_enabled "
                "= false). A go-to sends the arm to an absolute target in "
                "one move. Turn it on with PUT /api/v1/workflow/policy when "
                "someone can watch the arm with a hand on the E-stop, and "
                "make the first one small and slow."))
        try:
            pose = get_poses().get(pose_name)
        except PoseError as e:
            raise HTTPException(404, str(e)) from e
        _gate("motion", token)
        _gate("program", token)
        cap = min(float(pol["goto_max_speed_pct"]),
                  float(settings.limits.jog_max_vel_pct))
        if speed > cap and not full_access():
            raise HTTPException(422, (
                f"speed {speed:g}% is above the go-to cap of {cap:g}%"))

        d = get_driver()
        snap, age = _fresh()
        joints = snap.get("joints")
        if not joints or age is None or age > FRESH_S:
            raise HTTPException(503, (
                "refusing to move without a live, trusted position: the last "
                "status frame is "
                + ("missing" if age is None else f"{age:.1f} s old")
                + ". Check GET /api/v1/system/health."))
        mode, mode_source = _mode(snap, age)
        if mode != "auto" and not full_access():
            raise HTTPException(409, (
                "a go-to is sent only in AUTO mode, and the mode is "
                + ("MANUAL" if mode == "manual" else "not known")
                + f" (source: {mode_source}). In manual mode the person at "
                "the robot is in charge. Set AUTO with PUT /api/v1/robot/mode "
                "once the cell is clear."))
        state = _program_state()
        if state != 1:
            raise HTTPException(409, (
                "a go-to replaces the loaded program, so the interpreter "
                "must be stopped; it is "
                + PROGRAM_STATE.get(state or 0, "not readable")))
        try:
            main, sub = d.error_code()
        except RobotError as e:
            raise HTTPException(502, f"cannot read fault state: {e}") from e
        if main or sub:
            raise HTTPException(409, (
                f"the controller is faulted (main {main}, sub {sub}); a "
                f"go-to is not a way out of a fault"))

        limits = get_limits() if get_limits else None
        margin = get_margin() if get_margin else 0.0
        if limits and not full_access():
            for i, (lo, hi) in enumerate(limits):
                if not (lo + margin <= pose.joints[i] <= hi - margin):
                    raise HTTPException(409, (
                        f"blocked: {pose.name} has J{i + 1} at "
                        f"{pose.joints[i]:.2f} deg, outside its safe band "
                        f"[{lo + margin:.1f}, {hi - margin:.1f}]"))
        # Keep-out zones, asked before the confirmation so nobody is invited
        # to confirm a move that would be refused. The guard takes its own
        # fresh frame and refuses (409) when the swept arm or tool enters a
        # zone, or when zones exist and the move cannot be checked.
        zone_verdict = None
        if get_zone_guard is not None:
            zone_verdict = get_zone_guard().preflight(
                pose.joints, path="joint", what=f"the move to {pose.name}")
        travel = [round(pose.joints[i] - joints[i], 2) for i in range(6)]

        if not (confirm or full_access()):
            raise HTTPException(400, {
                "message": (
                    f"this moves the arm to {pose.name} in ONE joint move "
                    f"from where it is now, at {speed:g}%. It does not go "
                    f"around anything. Largest joint travel: "
                    f"{max(abs(t) for t in travel):.1f} deg. It also replaces "
                    f"the loaded program with {GOTO_PROGRAM}. Clear the "
                    f"cell, then resend with confirm=true"),
                "joint_travel_deg": travel,
                "target_joints": pose.joints,
                "target_tcp": pose.tcp})

        source = (f"-- generated by FWS: {action} {pose.name}\n"
                  + sequences.movej(pose, speed) + "\n")
        problems = fatal(lint_text(source))
        if problems:                           # pragma: no cover - guard
            raise HTTPException(500, f"generated program failed lint: "
                                     f"{problems[0]}")

        previous = None
        with contextlib.suppress(RobotError, IndexError, TypeError):
            previous = d._call("GetLoadedProgram")[1] or None

        try:
            upload_lua(d, GOTO_PROGRAM, source.encode())
        except (TransferError, RobotError) as e:
            raise HTTPException(502, f"could not upload the move: {e}") from e
        report = programs_api.HOOKS["check_path"](GOTO_PROGRAM)
        if report["failed"] or not report["complete"]:
            raise HTTPException(409, {
                "message": f"blocked by the path check: {report['verdict']}",
                "failures": report["failures"],
                "unchecked": report["unchecked_detail"]})

        # Recorded BEFORE anything that moves: if this process dies after
        # the start, the trail still says what was sent.
        audit(f"teach.{action}", pose=pose.name, joints=pose.joints,
              tcp=pose.tcp, speed=speed, travel_deg=travel,
              previous_program=previous, mode_source=mode_source)
        for method, args in (("ProgramLoad", (GOTO_PROGRAM,)),
                             ("ProgramRun", ())):
            try:
                rtn = d._call(method, *args)
            except RobotError as e:
                raise HTTPException(502, f"{method}: {e}") from e
            code = rtn[0] if isinstance(rtn, list) else rtn
            if code != 0:
                raise HTTPException(502, f"{method} returned error {code}")
        return {
            "moving": True,
            "pose": pose.name,
            "speed": speed,
            "joint_travel_deg": travel,
            "loaded_program": GOTO_PROGRAM,
            "previous_program": previous,
            "zones": zone_verdict.as_dict() if zone_verdict else None,
            "note": (f"{GOTO_PROGRAM} is now the loaded program. Load "
                     f"{previous or 'your program'} again before the next "
                     f"run. Watch GET /api/v1/execution for the end of the "
                     f"move; stop with POST /api/v1/safety/stop."),
        }

    @router.post("/teach/goto")
    def goto(body: GotoBody,
             x_fws_control_token: str | None = Header(default=None)):
        """Move to a taught pose in one joint move. Off by default."""
        return _goto(body.pose, body.speed, body.confirm,
                     x_fws_control_token, action="goto")

    @router.post("/teach/return-home")
    def return_home(body: HomeBody,
                    x_fws_control_token: str | None = Header(default=None)):
        """Go back to the home pose after a stop.

        After a stop the arm can be anywhere, in the middle of a stroke or
        next to a fixture. This is the same single joint move as a go-to,
        with the same refusals; it does not plan a way around the part. The
        refusal without confirm shows how far each joint will travel: look at
        the arm before confirming, and jog it clear first if it is close to
        anything.
        """
        home = workflow.policy(data_dir()).get()["home_pose"]
        if not home:
            raise HTTPException(409, (
                "no home pose is set. Teach one, then name it with PUT "
                "/api/v1/workflow/policy (home_pose)."))
        return _goto(home, body.speed, body.confirm, x_fws_control_token,
                     action="return_home")

    return router
