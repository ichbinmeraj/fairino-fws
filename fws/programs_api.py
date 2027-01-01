"""Program CRUD and execution control.

`GET /programs` lists an FWS-side index of what this gateway uploaded, not the
controller's directory (GetLuaList is quarantined; SDK issue #21 reports it
wedging the RPC channel). Running a program commands unbounded motion, so `run`
requires the motion lock, confirmation and a non-faulted controller.
"""
from __future__ import annotations

import contextlib
import json
import pathlib
import re
import threading
import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import Field, field_validator

from . import start_notice, stopping, support_matrix
from .access import full_access
from .control import LeaseRefused
from .driver import NOT_KNOWN, Overtaken, RobotError, TransportError
from .events import request_actor
from .files import TransferError, delete_lua, download_lua, upload_lua
from .finite_model import FiniteModel
from .pathcheck import validate as validate_path

router = APIRouter(prefix="/api/v1", tags=["programs"])

MAX_PROGRAM_BYTES = 512 * 1024
PROGRAM_STATE = {1: "stopped", 2: "running", 3: "paused"}

#: Where the controller keeps programs. ProgramLoad takes the full path.
#: OBSERVED on the FR20 (v3.8.1.1) in the gateway's log, 12 Dec 2026, not in
#: a controlled test: given a bare file name the controller answers 0,
#: reports that bare name as loaded, and a following ProgramRun answers 0
#: and runs nothing. NOT YET CONFIRMED on that arm: that a load by full
#: path runs. The vendor SDK examples load by full path.
PROGRAM_DIR = "/fruser/"
#: How long a started program may take to be seen running.
RUN_CONFIRM_S = 1.5
#: How long a question waits that follows a command whose answer was lost:
#: for the link, and then for the answer. After a load it asks what the
#: controller has loaded, and after a start each look at what the program
#: is doing.
READ_BACK_S = 2.0


def program_path(name: str) -> str:
    return name if name.startswith("/") else PROGRAM_DIR + name


def load_form(d) -> str:
    """How this controller wants ProgramLoad to name a program:
    "full_path" (measured on 3.8.1.1 and 3.8.5.1) or "name_only" (Fairino's
    change log from 3.9.7; documented, not measured). An unknown firmware
    gets the measured form."""
    version = None
    with contextlib.suppress(Exception):
        version = d.detect_firmware()
    return support_matrix.program_load_form(version) or "full_path"


def load_argument(d, name: str) -> str:
    """What ProgramLoad is sent for `name` on this controller."""
    base = name.rsplit("/", 1)[-1]
    return base if load_form(d) == "name_only" else program_path(name)


def runnable_loaded(d, loaded: str) -> bool:
    """Whether the controller's GetLoadedProgram answer names a program it
    can run. On full-path firmware a bare name is accepted at load time and
    then runs nothing (seen on the FR20, 3.8.1.1)."""
    return load_form(d) == "name_only" or "/" in loaded


def _named(method: str, e: Exception) -> str:
    """The driver's words for a `method` that failed, with its name in
    front once. The driver's errors begin with the call they are about,
    and that can be another one, made first on this one's behalf (the
    version of the robot software)."""
    said = str(e)
    return said if said.startswith(f"{method}:") else f"{method}: {said}"


def _answered_with(e: HTTPException) -> int:
    """The status a refusal is answered with: 409 where it was raised from
    the driver's refusal of a command that a stop overtook, whatever status
    the route gave it (app._say_why), and else its own."""
    return 409 if isinstance(e.__cause__, Overtaken) else e.status_code


def _after_a_lost_answer(d, e: TransportError, arg: str, path: str) -> str:
    """What to say of a ProgramLoad that went out and was not answered, or
    whose answer could not be read: the driver's words, and what the
    controller reports as loaded when it is asked once, right afterwards.

    The load is not sent a second time: a command is sent once. A start
    runs whatever is loaded, so the program that was loaded before is
    named where it still is. The program that was asked for shows nothing
    where it is reported: it may have been loaded before.

    OBSERVED on an FR20 on robot software 3.9.8 (26 Dec 2026), once: the
    controller's own server answered a load with HTTP 408. Three seconds
    later it still reported the program that had been loaded before, and
    it took the same load when that was sent again. Whether a controller
    carries out, later, a load it answered so or did not answer in time
    is not known, so this says what is loaded now and no more."""
    said = _named("ProgramLoad", e)
    loaded, why = None, ""
    try:
        rtn = d._call("GetLoadedProgram", lock_wait_s=READ_BACK_S,
                      timeout_s=READ_BACK_S)
    except RobotError as back:
        why = str(back).rstrip(".")
    else:
        code = rtn[0] if isinstance(rtn, list) and rtn else rtn
        if code != 0:
            why = f"GetLoadedProgram returned error {code}"
        elif (isinstance(rtn, list) and len(rtn) > 1
              and isinstance(rtn[1], str)):
            loaded = rtn[1]
        else:
            why = "GetLoadedProgram gave no name"
    if loaded is None:
        return (f"{said} What it has loaded now could not be read either "
                f"({why}). Nothing was started. Read what is loaded before "
                f"a start: GET /api/v1/execution.")
    asked = (f"{said.removesuffix(NOT_KNOWN).rstrip()} Asked right "
             f"afterwards, the controller reports")
    # As after a load that was answered: name-only firmware may report the
    # name or the path, and both are this program.
    if loaded in (arg, path):
        return (f"{asked} {loaded} as loaded. Whether this load did that is "
                f"not known: it may have been loaded before. Nothing was "
                f"started. Try again to be sure.")
    if not loaded:
        return (f"{asked} no program as loaded, so {arg} is not loaded. "
                f"Nothing was started. Try again.")
    return (f"{asked} {loaded} as loaded, not {arg}: a start now would run "
            f"{loaded}. Nothing was started. Try again.")


def load_on_controller(d, name: str) -> str:
    """ProgramLoad in the form this firmware takes (full path up to 3.9.6,
    name only from 3.9.7), then ask the controller what it loaded.

    Raises HTTP 409 while a program is running or paused, and 502 when the
    controller refuses, or accepts and then reports another program: a load
    that answered 0 is not yet a loaded program. Raises 503 when the load
    was not sent or not answered, or its answer could not be read; where it
    went out, the message says what the controller reports as loaded
    (_after_a_lost_answer).
    Returns the path that was loaded.
    """
    path = program_path(name)
    arg = load_argument(d, name)
    # A load into a live program is refused here, by name, and not left to
    # whatever the controller answers: seen on the FR20 as a bare 502 with
    # nothing to say why. An unreadable state is not a reason to refuse.
    state = None
    with contextlib.suppress(RobotError, IndexError, TypeError):
        state = d._call("GetProgramState")[1]
    if state in (2, 3):
        running = None
        with contextlib.suppress(RobotError, IndexError, TypeError):
            running = d._call("GetLoadedProgram")[1]
        raise HTTPException(409, (
            f"a program is {PROGRAM_STATE[state]} on the controller"
            f"{f' ({running})' if running else ''}. Wait for it to end or "
            f"stop it, then load {name} again. Nothing was loaded."))
    try:
        rtn = d._call("ProgramLoad", arg)
    except TransportError as e:
        # The controller did not answer, or was not asked: 503, as for any
        # call it did not answer. Where the load went out, nobody knows
        # what became of it, and the controller is asked what it has
        # loaded now.
        raise HTTPException(503, (
            _after_a_lost_answer(d, e, arg, path) if e.maybe_carried_out
            else _named("ProgramLoad", e))) from e
    except RobotError as e:
        raise HTTPException(502, _named("ProgramLoad", e)) from e
    code = rtn[0] if isinstance(rtn, list) else rtn
    if code != 0:
        raise HTTPException(502, f"ProgramLoad returned error {code}")
    loaded = None
    with contextlib.suppress(RobotError, IndexError, TypeError):
        loaded = d._call("GetLoadedProgram")[1]
    # Name-only firmware may report the name or the path; both are this
    # program. Full-path firmware must report the path itself.
    accepted = {arg, path}
    if loaded is not None and loaded not in accepted:
        raise HTTPException(502, (
            f"the controller accepted the load of {arg} but reports "
            f"{loaded or 'no program'} as loaded. Nothing was started."))
    return arg


def _watched_for(d, **how: Any) -> tuple[bool, int | None, str]:
    """Look for a started program during RUN_CONFIRM_S, ten times a second
    at most. Returns whether it was seen running or paused. Where it was
    not: the state the controller last reported, or None and why no state
    could be read. `how` is how each look is put to the driver."""
    state: int | None = None
    why = ""
    deadline = time.monotonic() + RUN_CONFIRM_S
    while True:
        try:
            rtn = d._call("GetProgramState", **how)
        except RobotError as e:
            why = str(e).rstrip(".")
        else:
            seen = None
            with contextlib.suppress(IndexError, TypeError):
                seen = rtn[1]
            if seen in (2, 3):
                return True, seen, ""
            code = rtn[0] if isinstance(rtn, list) and rtn else rtn
            if code != 0:
                why = f"GetProgramState returned error {code}"
            elif isinstance(seen, int) and not isinstance(seen, bool):
                state, why = seen, ""
            else:
                why = "GetProgramState gave no state"
        if time.monotonic() >= deadline:
            return False, state, why
        time.sleep(0.1)


def _after_a_lost_start(d, said: str) -> str | None:
    """What to say of a ProgramRun that went out and was not answered, or
    whose answer could not be read: `said`, the driver's words for it, and
    what the program was seen doing afterwards. None when it was seen
    running: the program runs, whatever became of the answer.

    The start is not sent a second time: a command is sent once. The
    program is looked for as after a start that was answered, for the same
    time. Each look waits no longer than READ_BACK_S for the link and for
    its answer: it is made for a message, after a call that has failed
    already. A look is a read, so a stop ends one that is on the wire.

    OBSERVED on an FR20 on robot software 3.9.8 (28 Dec 2026), once: the
    controller's own server answered a start with HTTP 408, a few seconds
    after a load that it had answered. The program did not run, and the
    same start was taken about ten minutes later. Whether a controller
    carries out, later, a start it answered so or did not answer in time
    is not known, so this says what the program was seen doing and that
    the rest is not known."""
    seen, state, why = _watched_for(d, lock_wait_s=READ_BACK_S,
                                    timeout_s=READ_BACK_S)
    if seen:
        return None
    if state is None:
        return (f"{said} What the program is doing could not be read either "
                f"({why}). The start was not sent again. Treat the arm as "
                f"moving until GET /api/v1/execution says what the program "
                f"is doing.")
    return (f"{said.removesuffix(NOT_KNOWN).rstrip()} In the "
            f"{RUN_CONFIRM_S:g} s after it the program was not seen running: "
            f"the controller reports it as "
            f"{PROGRAM_STATE.get(state, f'state {state}')}. Whether the "
            f"controller starts it later is not known. The start was not "
            f"sent again. Read GET /api/v1/execution before another start.")


def run_on_controller(d, *, expect_running: bool = True,
                      strict: bool = True,
                      lost: list[str] | None = None) -> bool | None:
    """ProgramRun, then watch for the interpreter to report running.

    Returns True when it was seen running, None when that was not looked
    for. Raises HTTP 502 when the controller refuses the start, or accepts
    it and never reports running (`expect_running`): "accepted" is not
    "moving", and saying so sends a person back to press the button again.
    With strict=False a program that was not seen running returns False
    instead, for programs short enough to finish between two looks.

    Raises 503 when the start was not sent or not answered, or its answer
    could not be read. Where it went out, the program is looked for all
    the same (_after_a_lost_start). Seen running, the start is a start:
    this returns True, and the driver's words for what became of the
    start's own answer are added to `lost` where the caller gave a list.
    Not seen running, the 503 says what the controller reports the program
    as, also with strict=False: a start that was answered and not seen
    running may have finished at once, and one that was not answered may
    not have been taken at all. Where nobody looks for the program
    (`expect_running` false), the 503 is the driver's words. The start is
    sent once in every case.
    """
    try:
        rtn = d._call("ProgramRun")
    except TransportError as e:
        # The controller did not answer, or was not asked: 503, as for any
        # call it did not answer.
        said = _named("ProgramRun", e)
        if not (e.maybe_carried_out and expect_running):
            raise HTTPException(503, said) from e
        told = _after_a_lost_start(d, said)
        if told is not None:
            raise HTTPException(503, told) from e
        if lost is not None:
            lost.append(said.removesuffix(NOT_KNOWN).rstrip())
        return True
    except RobotError as e:
        raise HTTPException(502, _named("ProgramRun", e)) from e
    code = rtn[0] if isinstance(rtn, list) else rtn
    if code != 0:
        raise HTTPException(502, f"ProgramRun returned error {code}")
    if not expect_running:
        return None
    if _watched_for(d)[0]:
        return True
    if not strict:
        return False
    raise HTTPException(502, (
        f"the controller accepted the start but the program was not seen "
        f"running within {RUN_CONFIRM_S:g} s. Treat the arm as NOT moving "
        f"under this program, and check the pendant before trying again."))


class UploadRequest(FiniteModel):
    content: str = Field(description="Lua source")
    overwrite: bool = Field(default=False)


class SelectRequest(FiniteModel):
    """Choose the program to run, and optionally start it in one call."""

    start: bool = Field(default=False, description="also run it immediately")
    confirm: bool = Field(
        default=False,
        description="required when start=true: a program commands unbounded "
                    "motion")
    start_notice_seen: str | None = Field(
        default=None, max_length=start_notice.MAX_ID,
        description="the id of the notice on the start of this program "
                    "that whoever sends this has read: start although it "
                    "stands (PUT /programs/{name}/start-notice)")


class StartNoticeRequest(FiniteModel):
    """A short text on the start of a program, and how long it stands."""

    text: str = Field(
        description=f"what whoever is about to start the program should "
                    f"know: one line of plain text, 1 to "
                    f"{start_notice.MAX_TEXT} characters, no control "
                    f"characters")
    ttl_s: float = Field(
        default=start_notice.DEFAULT_TTL_S, gt=0,
        le=start_notice.MAX_TTL_S,
        description="seconds until the notice lapses by itself")

    @field_validator("text")
    @classmethod
    def _one_plain_line(cls, text: str) -> str:
        return start_notice.plain_line(text)


class RunRequest(FiniteModel):
    confirm: bool = Field(
        default=False,
        description="required: a program can command unbounded motion")
    skip_validation: bool = Field(
        default=False,
        description="run without checking the program's motion targets. "
                    "Needed for programs FWS cannot read statically -- point "
                    "names, computed poses, arcs -- and recorded in the audit "
                    "log with the reason the check was skipped")
    validation_note: str = Field(
        default="",
        description="why validation was skipped; recorded in the audit log")
    start_notice_seen: str | None = Field(
        default=None, max_length=start_notice.MAX_ID,
        description="the id of the notice on the start of the loaded "
                    "program that whoever sends this has read: start "
                    "although it stands. GET /execution shows the notice, "
                    "and a start that does not name it is refused with it "
                    "(409, code start_notice)")


# Checks that run before a loaded program is started, after the gateway's own
# (lease, confirm, fault). Each takes the program's file name and either
# returns a dict that is added to the audit line and the answer, or raises
# HTTPException to refuse the start. fws/release_api.py registers one.
RUN_GATES: list[Any] = []

# Set by build(): `check_path(name)` checks a program's literal targets in
# the text read back from the controller, `check_source(text)` in a text that
# has not been sent yet. Other routers use them so that every path check in
# the gateway applies the same limits. Both take `not_done`, what is not
# done when the check cannot be made, and raise NotChecked then.
HOOKS: dict[str, Any] = {}


class NotChecked(HTTPException):
    """A path check that could not be made: the program's text was not
    read back from the controller (502), or a question of the check to the
    controller got no answer (503). Neither is a finding about the
    program, so there is no report: nothing failed, nothing is left
    unchecked, and nothing goes on record.

    It is an HTTPException, so a route that does nothing about it answers
    with it. Its text begins with what was not done for it, in the words
    of whoever asked for the check."""


def _no_answer(not_done: str, e: Exception) -> NotChecked:
    """The answer to a check that ended at a question nobody answered."""
    return NotChecked(503, (
        f"{not_done}: a question of the path check to the controller got "
        f"no answer ({str(e).rstrip('.')}). That is not a finding about "
        f"the program. Ask again if it is still wanted."))


def _run_gates(name: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for gate in RUN_GATES:
        out.update(gate(name) or {})
    return out


# One ProgramIndex per data directory, shared by every router that manages Lua
# files. Each index caches entries in memory, so two objects over one path
# would drift the moment either writes.
_REGISTRY: dict[str, ProgramIndex] = {}
_REGISTRY_LOCK = threading.Lock()


def program_index(data_dir: str | pathlib.Path) -> ProgramIndex:
    """The one index for `data_dir`. Both programs_api and files_api use it."""
    key = str(data_dir)
    with _REGISTRY_LOCK:
        if key not in _REGISTRY:
            _REGISTRY[key] = ProgramIndex(pathlib.Path(key) / "programs.json")
        return _REGISTRY[key]


class ProgramIndex:
    """What this gateway uploaded, persisted beside the taught points;
    not the controller's directory."""

    def __init__(self, path: pathlib.Path):
        self.path = path
        self._lock = threading.Lock()
        self._items: dict[str, dict] = {}
        if path.exists():
            try:
                self._items = json.loads(path.read_text())
            except (OSError, ValueError):
                self._items = {}

    def _save(self) -> None:
        # An index write must never fail a robot operation.
        with contextlib.suppress(OSError):
            self.path.write_text(json.dumps(self._items, indent=2))

    def record(self, name: str, **meta: Any) -> None:
        with self._lock:
            self._items[name] = {"name": name, "uploaded_at": time.time(),
                                 **meta}
            self._save()

    def forget(self, name: str) -> None:
        with self._lock:
            self._items.pop(name, None)
            self._save()

    def all(self) -> list[dict]:
        with self._lock:
            return sorted(self._items.values(), key=lambda x: x["name"])


def _upload_failure(name: str, error: Exception) -> HTTPException:
    """A rejected upload, with the compiler's reason if it can be had.

    `LuaUpLoadUpdate` returns only 0 or -1; the reason goes to the controller
    log, which fws/lua_verdict.py fetches (rate-limited) on compiler rejection.
    """
    text = str(error)
    if "LuaUpLoadUpdate" not in text:
        return HTTPException(502, text)
    detail: dict[str, Any] = {
        "message": f"the controller's Lua compiler rejected {name}",
        "returned": -1,
        "file_state": ("the bytes were transferred and are on the controller "
                       "under this name; they are not compiled, and if this "
                       "name held a working program it has been overwritten"),
        "see_also": "GET /api/v1/files/-/verdicts for the log-fetch budget",
    }
    return HTTPException(422, detail)


def build(get_driver, get_settings, get_caps, get_control, audit,
          guard=None, get_zone_guard=None,
          get_start_notices=None) -> APIRouter:
    # Resolved per call, not captured at build time, since create_app rebinds
    # settings.
    def index() -> ProgramIndex:
        return program_index(get_settings().server.data_dir)

    own_notices = start_notice.StartNotices()

    def notices() -> start_notice.StartNotices:
        return get_start_notices() if get_start_notices else own_notices

    def _who(token: str | None) -> str:
        """Who is asking: the client that holds `program` when this is its
        token, else the name of the request's key, else "anonymous"."""
        lease = get_control().held_by("program")
        if lease is not None and token and lease.token == token:
            return lease.client_id
        return request_actor.get() or "anonymous"

    def _held_for(notice: start_notice.Notice, what: str,
                  how: str) -> HTTPException:
        """The refusal of a start that did not name the notice on it as
        seen. `what` is the state the program is in, `how` the way on.

        The words are for whoever reads them, and that may be a program
        acting for a person: they say to show the notice first, and that
        the start is sent again only if it is still wanted."""
        return HTTPException(409, {
            "code": "start_notice",
            "message": (f'{what}: a notice from {notice.by} stands on it: '
                        f'"{notice.text}" Show it to whoever asked for '
                        f'this start. If they want the start all the same, '
                        f'{how}.'),
            "notice": notice.as_dict(),
        })

    def _passed(notice: start_notice.Notice | None) -> dict[str, Any]:
        """A start went out over `notice`: the notice has done its work and
        goes, and the audit line of the start says what it was."""
        if notice is None:
            return {}
        notices().passed(notice)
        return {"start_notice_seen": {"text": notice.text, "by": notice.by}}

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

    def _safe_name(name: str) -> str:
        """Reject traversal and anything that is not a plain Lua filename."""
        if "/" in name or "\\" in name or ".." in name:
            raise HTTPException(422, "program name must not contain a path")
        if not name.endswith(".lua"):
            raise HTTPException(422, "program name must end in .lua")
        if not name[:-4] or len(name) > 100:
            raise HTTPException(422, "implausible program name")
        return name

    def _load(name: str) -> None:
        """Load, and leave a line in the audit log when it fails: a person
        who reports "loading gave an error" needs the text to exist
        somewhere after the page has dropped it."""
        try:
            load_on_controller(get_driver(), name)
        except HTTPException as e:
            audit("program.load_failed", name=name, status=e.status_code,
                  detail=str(e.detail))
            raise

    def _start(d, program: str, notice: start_notice.Notice | None,
               release: dict[str, Any], **line: Any
               ) -> tuple[bool | None, dict[str, Any]]:
        """Start what is loaded, and leave a line in the audit log whatever
        becomes of it: `execution.run` for a start that went through, and
        `execution.run_failed` for one that did not, with the status and
        the words it was answered with. A start may have gone out before
        it failed, so the trail holds every one. `line` is what both lines
        say besides.

        Returns whether the program was seen running, and what the answer
        says besides where the start's own answer was lost and the program
        was seen running all the same."""
        lost: list[str] = []
        try:
            seen = run_on_controller(d, strict=False, lost=lost)
        except HTTPException as e:
            audit("execution.run_failed", program=program, **line,
                  status=_answered_with(e), detail=str(e.detail))
            raise
        audit("execution.run", program=program, **line, seen_running=seen,
              **release, **({"answer_lost": lost[0]} if lost else {}),
              **_passed(notice))
        if not lost:
            return seen, {}
        return seen, {"start_answered": False, "note": (
            f"No answer to the start itself could be read "
            f"({lost[0].rstrip('.')}). The program was seen running right "
            f"afterwards, so it is reported as started. The start was sent "
            f"once.")}

    # ------------------------------------------------------------ programs
    @router.get("/programs")
    def list_programs():
        """Programs uploaded through this gateway; not the controller's
        directory (GetLuaList is quarantined)."""
        return {
            "programs": index().all(),
            "source": "fws-index",
            "complete": False,
            "note": ("Programs uploaded through this gateway only. The "
                     "controller's own listing command (GetLuaList) is "
                     "quarantined: it is reported to wedge the RPC channel "
                     "until the controller is restarted."),
        }

    @router.put("/programs/{name}")
    def upload_program(name: str, req: UploadRequest,
                       x_fws_control_token: str | None = Header(default=None)):
        _lock("program", x_fws_control_token)
        name = _safe_name(name)
        body = req.content.encode()
        if len(body) > MAX_PROGRAM_BYTES:
            raise HTTPException(413, f"program exceeds {MAX_PROGRAM_BYTES} bytes")
        if not req.overwrite and any(p["name"] == name for p in index().all()):
            raise HTTPException(409, (
                f"{name} already exists in this gateway's index; resend with "
                f"overwrite=true"))
        # An upload while the interpreter is running stops the running
        # program mid-move (measured on v3.8.5.1), and one that landed in the
        # half-stopped state after a watchdog stop wedged the controller until
        # a reboot. Refuse while running or paused; a stopped program is fine.
        code = None
        try:
            code = _ok(get_driver()._call("GetProgramState"),
                       "GetProgramState")[0]
        except (RobotError, HTTPException):
            code = None
        if code in (2, 3):
            raise HTTPException(409, (
                f"a program is {PROGRAM_STATE.get(code, 'active')} on the "
                f"controller; stop it (POST /execution/stop) before uploading "
                f"{name} -- uploading into a live program stops it mid-move"))
        try:
            info = upload_lua(get_driver(), name, body)
        except (TransferError, RobotError) as e:
            # Return the compiler's verdict on rejection; see _upload_failure.
            raise _upload_failure(name, e) from e
        index().record(name, bytes=info["bytes"], md5=info["md5"])
        audit("program.upload", name=name, bytes=info["bytes"],
              md5=info["md5"])
        return info

    @router.get("/programs/{name}")
    def download_program(name: str):
        name = _safe_name(name)
        try:
            body = download_lua(get_driver(), name)
        except (TransferError, RobotError) as e:
            raise HTTPException(404, f"{name}: {e}") from e
        return {"name": name, "bytes": len(body),
                "content": body.decode("utf-8", "replace")}

    @router.delete("/programs/{name}")
    def delete_program(name: str,
                       x_fws_control_token: str | None = Header(default=None)):
        _lock("program", x_fws_control_token)
        name = _safe_name(name)
        loaded = None
        with contextlib.suppress(RobotError, HTTPException):
            loaded = _ok(get_driver()._call("GetLoadedProgram"),
                         "GetLoadedProgram")[0]
        if loaded and loaded.rsplit("/", 1)[-1] == name:
            raise HTTPException(409, (
                f"{name} is the currently loaded program; load another "
                f"before deleting it"))
        already_gone = False
        try:
            delete_lua(get_driver(), name)
        except (TransferError, RobotError) as e:
            # Error 144 is "the LUA file does not exist" -- the state the caller
            # asked for, so reconcile the index instead of failing. Matched as a
            # whole code: "returned 144" is a prefix of "returned 1440".
            if not re.search(r"returned 144\b", str(e)):
                raise HTTPException(502, str(e)) from e
            already_gone = True
        index().forget(name)
        audit("program.delete", name=name, already_gone=already_gone)
        return {"deleted": name, "already_absent_on_controller": already_gone}

    @router.post("/programs/{name}/load")
    def load_program(name: str,
                     x_fws_control_token: str | None = Header(default=None)):
        _lock("program", x_fws_control_token)
        name = _safe_name(name)
        _load(name)
        audit("program.load", name=name)
        return {"loaded": name}

    @router.post("/programs/{name}/select")
    def select_program(name: str, req: SelectRequest,
                       x_fws_control_token: str | None = Header(default=None)):
        """Load a program and optionally start it, with the same guards
        as run: motion lock, confirmation, non-faulted controller, and a
        notice that a client left on its start (`start_notice_seen`). A
        start that the controller did not answer is answered as
        POST /execution/run answers it."""
        _lock("program", x_fws_control_token)
        name = _safe_name(name)
        _load(name)
        audit("program.select", name=name, start=req.start)
        out = {"selected": name, "started": False}
        if not req.start:
            return out

        _lock("motion", x_fws_control_token)
        if guard:
            guard()
        if not (req.confirm or full_access()):
            raise HTTPException(400, (
                f"{name} is now selected but NOT started: running a program "
                f"commands motion this gateway does not bound. Clear the "
                f"cell, then POST /execution/run with confirm=true, or "
                f"repeat this call with confirm=true."))
        d = get_driver()
        main, sub = d.error_code()
        if main or sub:
            raise HTTPException(409, (
                f"{name} selected, but the controller is faulted "
                f"(main {main}, sub {sub}); reset errors before running"))
        notice = notices().get(name)
        if notice is not None and req.start_notice_seen != notice.id:
            raise _held_for(
                notice, f"{name} is now selected but NOT started",
                f'POST /execution/run with confirm=true and '
                f'start_notice_seen="{notice.id}", or repeat this call '
                f'with start_notice_seen="{notice.id}"')
        release = _run_gates(name)
        seen, lost = _start(d, name, notice, release, via="select")
        out["started"] = True
        out["seen_running"] = seen
        out.update(lost)
        return out

    @router.put("/programs/{name}/start-notice")
    def set_start_notice(name: str, req: StartNoticeRequest,
                         x_fws_control_token: str | None = Header(default=None)):
        """Leave a notice on the start of a program.

        For a client that loads a program and then gives control back, so
        that a person can move the arm by hand before the run: the text
        says what whoever starts the program should know, for example that
        the client's own checks are not on yet. While it stands, `GET
        /execution` shows it when this program is the loaded one, and a
        start through the gateway (`POST /execution/run`, or `select` with
        `start`) is refused with it (409, code `start_notice`) and carried
        out when sent again with `start_notice_seen` set to the notice's
        `id`: the start names the notice that was read, so a notice that
        took its place in the meantime is said too.

        It is a notice and no lock. Whoever has read it can start all the
        same; a start from the pendant or from the controller's own web
        interface never meets it; a restart of the gateway forgets it. It
        goes when the program has been started through the gateway, when it
        is cleared (DELETE), and when its time is up. A second notice on
        the same program takes the place of the first. The same text from
        the same client again renews the notice: `id` and `set_at` stay and
        its end is `ttl_s` from now, so a client can keep the time short
        and leave its notice again while it waits. The client that left it
        is held like any other: it takes the notice off when what it says
        is no longer so, or starts with `start_notice_seen`. Sends nothing
        to the controller.
        """
        _lock("program", x_fws_control_token)
        name = _safe_name(name)
        by = _who(x_fws_control_token)
        notice = notices().set(name, req.text, by, req.ttl_s)
        audit("program.start_notice", name=name, text=notice.text,
              ttl_s=req.ttl_s, renewed=notice.renewed, actor=by)
        return notice.as_dict()

    @router.get("/programs/{name}/start-notice")
    def read_start_notice(name: str):
        """The notice that stands on the start of a program, or null:
        whether that program is loaded or not. Needs no control and asks
        the controller nothing."""
        name = _safe_name(name)
        notice = notices().get(name)
        return {"program": name,
                "start_notice": notice.as_dict() if notice else None}

    @router.delete("/programs/{name}/start-notice")
    def clear_start_notice(name: str,
                           x_fws_control_token: str | None = Header(default=None)):
        """Take the notice off the start of a program. `was` is the notice
        that stood there, or null. Sends nothing to the controller."""
        _lock("program", x_fws_control_token)
        name = _safe_name(name)
        was = notices().clear(name)
        audit("program.start_notice_cleared", name=name,
              text=was.text if was else None,
              actor=_who(x_fws_control_token))
        return {"cleared": name, "was": was.as_dict() if was else None}

    def _check_path(name: str, *,
                    not_done: str | None = None) -> dict[str, Any]:
        """Check every literal motion target in a program, in the text the
        controller gives back for it: that copy is what is loaded and run.

        `not_done` is what is not done when the check cannot be made, in
        the words of whoever asks for it: a start says that its program
        was not started. NotChecked begins with it."""
        try:
            src = download_lua(get_driver(), name).decode("utf-8", "replace")
        except (TransferError, RobotError) as e:
            raise NotChecked(502, (
                f"{not_done or f'cannot validate {name}'}: its source could "
                f"not be read back from the controller ({e})")) from e
        return _check_source(src,
                             not_done=not_done or f"{name} was not checked")

    def _check_source(src: str, *,
                      not_done: str = "the program was not checked"
                      ) -> dict[str, Any]:
        """Check every literal motion target in a program's text. Sends no
        motion and writes nothing: GetInverseKin and GetForwardKin are
        calculations on the controller.

        A question of the check that got no answer ends it (NotChecked,
        503): the soft limits, or the kinematics of one target. The check
        used to go on past a lost kinematics question and report the
        target as one that cannot be reached, or as a joint move it could
        not compare, which holds no start."""
        d = get_driver()

        def ik(pose):
            return d.inverse_kin(pose, kind=0, config=-1)

        current = None
        with contextlib.suppress(RobotError):
            current = d._call("GetActualTCPPose", 1)[1:]
        try:
            return validate_path(
                src, inverse_kin=ik, forward_kin=d.forward_kin,
                joint_limits=d.joint_limits, current_pose=current,
                limit_margin_deg=get_settings().limits.limit_margin_deg,
                # pathcheck has always supported the floor; nothing passed
                # it, so a configured z_floor_mm silently protected nothing.
                z_floor=get_settings().limits.z_floor_mm,
                zone_check=(get_zone_guard().program_checker()
                            if get_zone_guard is not None else None),
                not_answered=(TransportError,))
        except TransportError as e:
            raise _no_answer(not_done, e) from e

    HOOKS["check_path"] = _check_path
    HOOKS["check_source"] = _check_source

    @router.post("/programs/{name}/validate")
    def validate_program(name: str):
        """Check a program's motion targets without running it.

        Each literal motion target is checked with the controller's own
        kinematics against its soft limits and the zones: a linear move
        solved backwards from its pose, a joint move (MoveJ) on the joints
        it gives, which have to be at the pose in the same line. Read
        `unchecked` before trusting `safe_to_run`: point names, computed
        poses and a joint move whose joints and pose are two places cannot
        be passed.

        A check that could not be made gives no report. 503: a question of
        the check to the controller got no answer, its soft limits or the
        kinematics of one target. 502: the program's text could not be read
        back. Neither is a finding about the program: nothing failed and
        nothing is unchecked. Ask again.
        """
        name = _safe_name(name)
        report = _check_path(name)
        audit("program.validate", name=name,
              safe=report["safe_to_run"], failed=report["failed"],
              unchecked=report["unchecked"])
        return {"program": name, **report}

    # ----------------------------------------------------------- execution
    @router.get("/execution")
    def execution():
        """What the program engine is doing.

        A controller that cannot be reached is reported, not raised. This is
        the endpoint an application polls while a job runs, and a 500 with a
        stack trace tells its operator nothing; "unknown, and here is why"
        tells them the robot went away. `state` is null in that case, never a
        guess -- unknown must not be dressed up as stopped.
        """
        d = get_driver()
        try:
            code = _ok(d._call("GetProgramState"), "GetProgramState")[0]
        except RobotError as e:
            return {
                "state": None,
                "state_code": None,
                "reachable": False,
                "note": f"the controller did not answer: {e}",
                "start_notice": None,
            }
        out: dict[str, Any] = {"state": PROGRAM_STATE.get(code, "unknown"),
                               "state_code": code,
                               "reachable": True}
        # The extras are best-effort: losing the loaded name or the line
        # number must not cost the caller the program state it came for.
        if get_caps().has("program.loaded"):
            with contextlib.suppress(RobotError):
                out["loaded"] = _ok(d._call("GetLoadedProgram"),
                                    "GetLoadedProgram")[0]
        if get_caps().has("program.current_line"):
            with contextlib.suppress(RobotError):
                out["current_line"] = _ok(d._call("GetCurrentLine"),
                                          "GetCurrentLine")[0]
        # The notice a client left on the start of the loaded program, or
        # null: for a page to show before anyone presses Run. It costs the
        # controller no call.
        notice = notices().on_loaded(out.get("loaded"))
        out["start_notice"] = notice.as_dict() if notice else None
        return out

    @router.post("/execution/run")
    def run(req: RunRequest,
            x_fws_control_token: str | None = Header(default=None)):
        """Start the loaded program.

        A Lua program commands motion directly on the controller: the gateway's
        jog bounds, step limits and IK pre-flight do not apply.

        Its literal targets are checked first, as POST
        /programs/{name}/validate checks them, unless `skip_validation` is
        set. A target that fails refuses the start: 409, with the failures.
        A check that could not be made refuses it as well, and is no
        finding about the program: 503 when a question of the check to the
        controller got no answer, 502 when the program's text could not be
        read back. Both say that the program was not started. Where a stop
        has run since the start was asked for, the answer is the one of a
        command that a stop overtook: 409, `detail.code`
        `overtaken_by_stop`.

        `running` and `seen_running` say whether the program was seen
        running right after the start. When the controller does not answer
        the start itself, or its answer cannot be read, the start is not
        sent a second time, and the program is looked for all the same.
        Seen running, the answer is as for any start, with
        `start_answered: false` and a `note`. Not seen running, the answer
        is 503 and says what the controller reports the program as, or
        that this could not be read either. A start that fails is in the
        audit log as `execution.run_failed`.
        """
        _lock("motion", x_fws_control_token)
        if guard:
            guard()
        d = get_driver()
        if not (req.confirm or full_access()):
            raise HTTPException(400, (
                "running a program commands motion the gateway does not "
                "bound -- FWS's jog limits and kinematics pre-flight do not "
                "apply. Clear the cell, then resend with confirm=true"))
        try:
            main, sub = d.error_code()
        except RobotError as e:
            raise HTTPException(502, f"cannot read fault state: {e}") from e
        if main or sub:
            raise HTTPException(409, (
                f"controller is faulted (main {main}, sub {sub}); reset "
                f"errors before running"))
        loaded = None
        if get_caps().has("program.loaded"):
            loaded = _ok(d._call("GetLoadedProgram"), "GetLoadedProgram")[0]
        if not loaded:
            raise HTTPException(409, "no program is loaded")
        if not runnable_loaded(d, loaded):
            raise HTTPException(409, (
                f"the controller reports {loaded} as loaded without its "
                f"folder, which is a program it cannot run (it accepts the "
                f"start and runs nothing). Load it again from the Programs "
                f"page, which loads it by its full path"))

        # A notice that a client left on this program: said before
        # anything else is asked of the controller for this start, unless
        # the start names it as seen.
        notice = notices().on_loaded(loaded)
        if notice is not None and req.start_notice_seen != notice.id:
            raise _held_for(
                notice, f"{loaded} was NOT started",
                f'send it again with start_notice_seen="{notice.id}"')

        # Pre-flight: solve the program's literal motion targets before running.
        report = None
        if req.skip_validation:
            audit("execution.validation_skipped", program=loaded,
                  reason=req.validation_note or "(none given)")
        else:
            try:
                report = _check_path(loaded.rsplit("/", 1)[-1],
                                     not_done=f"{loaded} was NOT started")
            except NotChecked as e:
                # A stop takes the link from a read that is on the wire,
                # and that read can be a question of this check (503). The
                # start is then one that a stop overtook, and is answered
                # as one: it would not have gone out after the stop,
                # whatever the check came to. The program's text is
                # fetched with a command, which is refused by itself after
                # a stop and keeps its own name in the answer (502).
                if e.status_code == 503:
                    d.not_overtaken("ProgramRun")
                raise
            if report["failed"]:
                raise HTTPException(409, {
                    "message": (f"{loaded} was NOT started: "
                                f"{report['verdict']}"),
                    "failures": report["failures"],
                    "opening_transit": report["opening_transit"],
                    "override": ("resend with skip_validation=true and a "
                                 "validation_note if you believe the check is "
                                 "wrong; it is recorded in the audit log"),
                })

        release = _run_gates(loaded.rsplit("/", 1)[-1])
        seen, lost = _start(
            d, loaded, notice, release,
            validated=None if report is None else report["complete"],
            checked=None if report is None else report["checked"],
            unchecked=None if report is None else report["unchecked"])
        return {"running": seen, "seen_running": seen, "program": loaded,
                **({} if seen else {"note": (
                    "the controller accepted the start, but the program was "
                    "not seen running. It may have finished at once; if the "
                    "arm did not move, check the pendant.")}),
                **lost,
                **release,
                "validation": report if report is not None
                else {"skipped": True, "note": req.validation_note}}

    def _simple(action: str, method: str, domain: str = "motion"):
        def handler(x_fws_control_token: str | None = Header(default=None)):
            _lock(domain, x_fws_control_token)
            _ok(get_driver()._call(method), method)
            audit(f"execution.{action}")
            return {"action": action, "ok": True}
        return handler

    router.add_api_route("/execution/pause", _simple("pause", "ProgramPause"),
                         methods=["POST"])
    router.add_api_route("/execution/resume", _simple("resume", "ProgramResume"),
                         methods=["POST"])

    @router.post("/execution/stop")
    async def stop_program():
        """Stop the running program. Not lockable or confirmable, like
        every stop in FWS.

        Sends ProgramStop, then StopMotion, each on the stop path: to the
        front of the queue for the one connection to the controller, and a
        read that has the connection is ended for it. Each is attempted
        whatever became of the other; `results` says what came of each, and
        the route answers 200 either way. `link` says what the two waited
        for, as in POST /motion/stop.

        It drives no safe output and ends no jog. POST /motion/stop does.
        """
        def now() -> dict:
            out = stopping.stop_program(get_driver())
            audit("execution.stop", results=out["results"], link=out["link"])
            return {"stop_requested": True, "results": out["results"],
                    "link": out["link"]}

        # On a thread kept for stops, as POST /motion/stop is.
        return await stopping.on_a_stop_thread(now)

    return router
