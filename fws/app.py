"""REST + WebSocket gateway in front of a Fairino robot controller.

Owns the single-client 8083 telemetry connection, serialises the XML-RPC
channel behind one lock, and pre-flights motion against soft limits. Binds to
127.0.0.1 by default.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import threading
import time
import typing

from fastapi import (
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import Field, FiniteFloat
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import api_description, frames, logsafe, lua_api, stopping, torque_check
from . import capabilities as caps_mod
from . import cnde as cnde_mod
from . import config as config_mod
from . import faults as faults_mod
from . import heartbeat as heartbeat_mod
from . import mqtt as mqtt_mod
from . import release as release_mod
from .access import full_access, set_full_access
from .auth import KeyStore, is_open_path, register_open_path
from .backup_api import build as build_backup_api
from .capabilities import Capabilities
from .cell import STORE_FILENAME as CELL_FILENAME
from .cell import CellStore
from .commands_api import build_router
from .control import DOMAINS, MAX_TTL_S, Conflict, ControlLock, LeaseRefused
from .control_api import build as build_control_api
from .driver import (
    BACKGROUND_TIMEOUT_S,
    NOT_ASKED_WHY,
    SLOW_CALL_S,
    ControllerFault,
    GivenUp,
    LockBusy,
    NotAsked,
    Overtaken,
    RobotDriver,
    RobotError,
    TransportError,
    Unsendable,
    asked_now,
    background_calls,
)
from .eventbus import EdgeDetector, EventBus
from .events import AuditLog, request_actor
from .fault_evidence import FaultEvidence
from .files_api import build as build_files_api
from .finite import dumps as json_dumps
from .finite import finite, without_non_finite
from .finite_model import FiniteModel
from .firmware_api import build as build_firmware_api
from .firmware_api import tie_frame_to_firmware
from .force_api import build as build_force_api
from .force_control import FORCE_STATE_FILENAME, ForceControlState
from .global_speed import GlobalSpeed
from .gripper_api import build as build_gripper_api
from .grippers import Gripper
from .handguide import HandGuide
from .handguide_api import build as build_handguide_api
from .invoke_api import build as build_invoke_api
from .io_api import build as build_io_api
from .lua_api import router as lua_router
from .metrics import render as render_metrics
from .modbus import ModbusPool
from .model_api import build as build_model_api
from .move_api import build as build_move_api
from .pathrecord import PathRecorder, PathStore
from .pathrecord_api import build as build_pathrecord_api
from .poses import PoseStore
from .poses_api import build as build_poses_api
from .powerup_api import build as build_powerup_api
from .profile_api import build as build_profile_api
from .programs_api import build as build_programs_api
from .prompt_api import TemplateBuilder
from .prompt_api import build as build_prompt_api
from .push_setting import PushSetting
from .push_setting_api import build as build_push_setting_api
from .recorder import FlightRecorder
from .recorder_api import build as build_recorder_api
from .records import RecordStore
from .records_api import build as build_records_api
from .release_api import build as build_release_api
from .runners import AbortRegistry
from .safety_settings import build as build_safety_settings_api
from .sanding import STORE_FILENAME as SANDING_FILENAME
from .sanding import SandingStore
from .sanding_api import UI_PATH as SANDING_UI_PATH
from .sanding_api import a_stop_would_start
from .sanding_api import build as build_sanding_api
from .services_api import build as build_services_api
from .setup_api import build as build_setup_api
from .signals import STORE_FILENAME as SIGNALS_FILENAME
from .signals import SignalIO, SignalStore
from .snapshots import SnapshotError, SnapshotStore
from .snapshots_api import build as build_snapshots_api
from .snapshots_api import program_state, take_snapshot
from .start_notice import StartNotices
from .status import motion_refusal, robot_status
from .status_api import build as build_status_api
from .stop_again import StopAgain, could_not_say, went_through
from .stopping import (
    confirm_outputs,
    halves_left,
    on_a_stop_thread,
    safe_stop,
)
from .system_api import build as build_system_api
from .teach_api import build as build_teach_api
from .telemetry import Telemetry
from .templates_api import build_router as build_templates_api
from .trust import FieldTrust
from .updates_api import build as build_updates_api
from .zones import ZoneStore
from .zones_api import ZoneGuard
from .zones_api import build as build_zones_api


# Module-level settings so `uvicorn fws.app:app` keeps working with defaults.
# create_app() rebinds these; route handlers resolve them at call time.
def _pkg_version() -> str:
    """Report the installed package version to /docs and /openapi.json rather
    than a hardcoded string that drifts from the release."""
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version("fairino-fws")
    except PackageNotFoundError:  # editable checkout without metadata
        return "0.0.0+dev"


settings = config_mod.load()

_ERROR_POLL_INTERVAL_S = 0.5

# Credentials are struck out of the access log from the first request on.
logsafe.install()


#: How long the event loop may go without running before it counts as
#: stalled. While it is stalled no HTTP request is handled, POST /motion/stop
#: included.
LOOP_STALL_S = 0.25
#: How often the watch looks. It is also how exactly a pause is known: one
#: that begins just after a look is seen one look shorter than it was.
LOOP_LOOK_S = 0.02
_loop_stalls: dict[str, typing.Any] = {"count": 0, "worst_s": 0.0, "last": None}


async def _watch_event_loop(look_s: float = LOOP_LOOK_S) -> None:
    """Notice when something blocks the event loop, and say so.

    A blocked loop answers nothing: not the stop, not a status poll. That
    was invisible until a stop took 2.5 s to be handled (16 Dec 2026). Each
    stall is counted, shown in GET /system/health, and published as a
    gateway.stall event so it lands in the history next to what it delayed.

    A stall is counted when LOOP_STALL_S or more lie between two looks. The
    loop did not run for at least that time less one look, so every pause of
    LOOP_STALL_S or longer is counted, whenever it begins, and none that is
    more than one look shorter. What is reported as its length is the least
    it was; it was at most one look longer. Until 0.1.0a22 the watch looked
    every 0.1 s and counted when it woke more than LOOP_STALL_S late: a
    pause of 0.25 to 0.35 s was counted or not by where between two looks it
    began (three of five on the simulator).
    """
    while True:
        before = time.monotonic()
        await asyncio.sleep(look_s)
        between = time.monotonic() - before
        late = between - look_s
        if between >= LOOP_STALL_S:
            _loop_stalls["count"] += 1
            _loop_stalls["worst_s"] = max(_loop_stalls["worst_s"],
                                          round(late, 3))
            _loop_stalls["last"] = {"at": time.time(), "late_s": round(late, 3)}
            with contextlib.suppress(Exception):
                bus.publish("gateway.stall", late_s=round(late, 3))


@contextlib.asynccontextmanager
async def _lifespan(_: FastAPI):
    """Start telemetry, control and the fault poller; stop them on shutdown.

    The startup safety check runs here so every entry point that starts the
    server enforces it. A single-client 8083 connection left half-open blocks
    other consumers until the controller reclaims the slot.
    """
    logsafe.install()
    problems = settings.check_safe_to_start()
    if problems:
        raise RuntimeError(
            "FWS refuses to start:\n  - " + "\n  - ".join(problems))
    # This run's reader, by its own name: create_app() can rebind the global
    # while this run is still up (a gateway built inside another, an app
    # rebuilt in a test), and closing whatever the global then names left
    # this one reading, and retrying its port every 2 s, for good.
    reader = telemetry
    reader.start()
    evidence = fault_evidence
    control.start()
    # From here a stop of the watchdog that does not go through is run
    # again, and this run owes none from the run before it.
    stop_again.begin()
    # Probe capabilities once at startup; non-fatal, so an unreachable robot
    # still serves /health and /capabilities.
    # One stop flag per run of the app. Without it these loops outlived the
    # app they were started for and kept polling whatever driver and status
    # reader came next.
    done = threading.Event()
    # One answer to the fault poll per run, too. The record is the module's
    # and kept the last answer of the run before, so a second app in one
    # process (a test suite, fws.testing.harness used again) said that until
    # its own poller was first answered: a fault its controller did not
    # have, or "no fault" for one that had one. A run starts as the process
    # does, told nothing. This comes before the publisher and the loops
    # below, which read the record.
    _errors.update(main=0, sub=0, ok=False, msg=None, at=None)
    heartbeat_mod.configure(settings)
    ticker = None
    if settings.heartbeat.enabled:
        ticker = heartbeat_mod.HeartbeatTicker(
            lambda: driver, settings.heartbeat.counter_var,
            settings.heartbeat.period_s)
        ticker.start()
    _heartbeat["ticker"] = ticker
    # Off unless [mqtt] enabled. A thread of its own that reads the event
    # bus as any subscriber does and asks the controller nothing.
    publisher = None
    if settings.mqtt.enabled:
        publisher = mqtt_mod.Publisher(
            settings.mqtt, bus, state=_mqtt_state, fault=_mqtt_fault,
            info=_mqtt_info)
        publisher.start()
    _mqtt["publisher"] = publisher
    # Nobody waits on the start-up sweep either, so it asks as the loops
    # below do. A sweep a person asks for (POST /capabilities/refresh) does
    # not go through here and keeps the full timeout.
    threading.Thread(target=_in_background, args=(_safe_probe, done),
                     daemon=True).start()
    # Loops nobody waits on make short controller calls (fws/driver.py,
    # background_calls). The backup scheduler is left out: its own driver
    # needs minutes for a controller backup. The one question it asks
    # before a backup is marked where it is asked (scheduled_backup).
    for loop in (_error_poller, _recorder_sampler, _cross_checker,
                 _gripper_monitor, handguide.monitor_loop,
                 path_recorder.monitor_loop):
        threading.Thread(target=_in_background, args=(loop, done),
                         daemon=True).start()
    threading.Thread(target=_backup_scheduler, args=(done,),
                     daemon=True).start()
    # The zone monitor ends with the app too, on the same flag. It is not
    # run through _in_background: the stop it may issue is no background
    # call. The one question it may have for the controller is marked
    # where it is asked (fws/zones_api.py, _body_for_a_pass).
    threading.Thread(
        target=lambda: zone_guard.monitor_loop(
            bus.publish, _stop_all,
            lambda action, **kw: audit.record(action, **kw), done),
        daemon=True).start()
    # The description of the API, built now and off the loop, so that the
    # first request for it in the middle of a run finds it ready. It asks
    # the controller nothing, and nothing waits for it.
    threading.Thread(target=_describe_api, daemon=True,
                     name=api_description.AT_START).start()
    lag_task = asyncio.create_task(_watch_event_loop())
    try:
        yield
    finally:
        lag_task.cancel()
        done.set()
        if ticker is not None:
            ticker.stop()
        _heartbeat["ticker"] = None
        _stop_on_shutdown()
        # After the stop, so its record is among the last things said, and
        # never ahead of it: the wait for the broker is bounded.
        if publisher is not None:
            publisher.stop()
        _mqtt["publisher"] = None
        control.close()
        reader.close()
        evidence.drop_pending()


class JsonAnswer(JSONResponse):
    """Every answer is JSON that any parser reads.

    JSON has no NaN and no infinity, and the standard response refuses to
    write one: the request then ended as a 500 with no reason. The status
    readers withhold such readings (fws/finite.py), but a controller's
    answer to a read can hold one as well. It is written as null. The
    ordinary answer is rendered exactly as before; only one that was
    refused is walked.
    """

    def render(self, content: typing.Any) -> bytes:
        try:
            return super().render(content)
        except ValueError:
            return super().render(without_non_finite(content))


app = FastAPI(
    lifespan=_lifespan,
    default_response_class=JsonAnswer,
    title="Fairino Web Services",
    description=(
        "REST + WebSocket gateway for Fairino collaborative robots. "
        "NOTE: no endpoint here is an E-stop. The physical E-stop is "
        "hardware only. /motion/stop and /safety/stop are operational stops: "
        "safe outputs first, then the program, then motion."
    ),
    version=_pkg_version(),
)
# The framework builds /openapi.json on the event loop at the first request,
# which stopped the stream for 0.3 s on a Raspberry Pi 5. The gateway serves
# it itself and never builds it on the loop (fws/api_description.py). The
# function this returns builds it now; _lifespan runs it at every start.
_describe_api = api_description.install(app)


# A route that lets a wire error escape used to answer 500 with a traceback
# in the log -- the same answer a bug gets. Neither is a bug in the gateway:
# a TransportError means the controller did not answer (503, try again once
# it is back), a ControllerFault means it answered and refused (502).
refusal_log = logging.getLogger("fws.refusals")


@app.exception_handler(StarletteHTTPException)
async def _say_why(request: Request, exc: StarletteHTTPException):
    """Write the reason for a refusal where it can be read afterwards.

    The access log keeps the status and drops the text, so "it gave an
    error" could not be answered from the journal. Logged for anything that
    was asked to change something, and for every 5xx. The path is logged
    without its query string; a refusal text names no credential.
    """
    late = _overtaken_behind(exc)
    if late is not None:
        # The route caught the driver's refusal and answered in words of
        # its own, as it does for a controller that refuses (502) or does
        # not answer (503). Neither is what happened. Its words stay, and
        # whatever else it said (what became of a file).
        said = (dict(exc.detail) if isinstance(exc.detail, dict)
                else {"message": str(exc.detail)})
        exc = StarletteHTTPException(
            409, {**said, "code": OVERTAKEN, "call": late.call},
            headers=exc.headers)
    if exc.status_code >= 500 or (exc.status_code >= 400
                                  and request.method not in ("GET", "HEAD")):
        refusal_log.warning("%s %s -> %s: %s", request.method,
                            request.url.path, exc.status_code,
                            logsafe.redact(str(exc.detail)))
    if exc.status_code == 404 and exc.detail == "Not Found":
        # No route matched (a route's own 404 carries its reason). Say where
        # the routes are, instead of a bare "Not Found".
        exc = StarletteHTTPException(
            404, "Not Found: no route here. GET /openapi.json lists every "
                 "route, and /docs shows them.", headers=exc.headers)
    return await http_exception_handler(request, exc)


#: `detail.code` of the answer to a command that was not sent because of a
#: stop (driver.Overtaken). The status is 409.
OVERTAKEN = "overtaken_by_stop"


def _overtaken_behind(exc: BaseException) -> Overtaken | None:
    """The driver's refusal that `exc` was raised from, if it was one."""
    seen: set[int] = set()
    at: BaseException | None = exc
    while at is not None and id(at) not in seen:
        if isinstance(at, Overtaken):
            return at
        seen.add(id(at))
        at = at.__cause__ or at.__context__
    return None


@app.exception_handler(Overtaken)
async def _overtaken(request: Request, exc: Overtaken):
    """A command that was not sent, because a stop is running or has run
    since the request arrived: 409. The request was in order and nothing is
    wrong with the controller; the caller sends it again if it is still
    wanted. `detail.code` is the same every time, so that a program can
    tell this from the other reasons a route has for 409."""
    refusal_log.warning("%s %s -> 409: %s", request.method,
                        request.url.path, logsafe.redact(str(exc)))
    return JSONResponse(status_code=409, content={"detail": {
        "code": OVERTAKEN, "call": exc.call, "message": str(exc)}})


@app.exception_handler(TransportError)
async def _transport_error(request: Request, exc: TransportError):
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(ControllerFault)
async def _controller_fault(request: Request, exc: ControllerFault):
    return JSONResponse(status_code=502, content={"detail": str(exc)})


@app.exception_handler(Unsendable)
async def _unsendable(request: Request, exc: Unsendable):
    """Not a wire error at all: the request held a number XML-RPC cannot
    carry, and nothing was sent. The caller's to correct, so 422."""
    return JSONResponse(status_code=422, content={"detail": str(exc)})


def _writable(value: typing.Any) -> typing.Any:
    """`value` as an answer can carry it. Every NaN and infinity as text
    ("nan", "inf", "-inf"): JSON has no way to write them. And every text
    that is no UTF-8 with what cannot be written spelled out: a JSON body
    can spell half of a surrogate pair, which reads as "\\ud800" here."""
    if isinstance(value, float) and not math.isfinite(value):
        return repr(value)
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return value.encode("utf-8", "backslashreplace").decode("utf-8")
        return value
    if isinstance(value, dict):
        return {_writable(key): _writable(item)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_writable(item) for item in value]
    return value


@app.exception_handler(RequestValidationError)
async def _refused_body(request: Request, exc: RequestValidationError):
    """FastAPI's own answer to a body that fails validation, made writable.

    That answer quotes the offending input. Python reads NaN, Infinity and
    1e999 from a request body, and none of them can be written back as JSON,
    so the answer failed while it was being written and the caller got a 500
    with no reason. Here they are quoted as text. The same for half of a
    surrogate pair in a text, which JSON can spell and UTF-8 cannot carry."""
    return JSONResponse(status_code=422, content={
        "detail": _writable(jsonable_encoder(exc.errors()))})


driver = RobotDriver(settings.robot.ip,
                     timeout=settings.robot.rpc_timeout_s,
                     port=settings.robot.rpc_port,
                     upload_port=settings.robot.upload_port,
                     download_port=settings.robot.download_port,
                     offline_after_failures=settings.robot.offline_after_failures,
                     trust_unlisted_firmware=(
                         settings.robot.trust_unlisted_firmware),
                     connect_timeout_s=settings.robot.rpc_connect_timeout_s,
                     connect_attempts=settings.robot.rpc_connect_attempts)


def _note_slow_call(link: RobotDriver, method: str, held_s: float) -> None:
    """A controller call held the connection long enough to delay others,
    a stop included. Published so it sits in the history next to the gap.

    Only for the driver the process holds. The events and their history are
    the process's, and a call of an earlier gateway's driver can end after
    the next gateway is built: a read that was waiting out dropped connects
    comes back later. That driver's own count keeps the call."""
    if link is not driver:
        return
    with contextlib.suppress(Exception):
        bus.publish("driver.slow_call", method=method,
                    held_s=round(held_s, 3))


#: How many answers with an HTTP error get a line in the journal, for one
#: driver. A device that answers every call so is no controller, and what
#: it sends must not fill the journal. Each one is counted and published
#: all the same.
HTTP_ERRORS_SAID = 50


def _note_http_error(link: RobotDriver, note: dict[str, typing.Any],
                     nth: int) -> None:
    """The controller's own server answered a call with an HTTP status
    that is not 200 (RobotDriver._http_error_of). What the answer held goes
    to the journal and to the event stream, for whoever asks later why it
    came: the status alone has not said.

    The journal's line is one line whatever the answer held. Its reason,
    headers and body are text from outside, so they are written as JSON,
    in which a line feed or a control character is an escape.

    Only for the driver the process holds, as in _note_slow_call."""
    if link is not driver:
        return
    said = {k: note[k] for k in ("method", "status", "reason", "after_s",
                                 "headers", "body", "body_bytes")}
    with contextlib.suppress(Exception):
        bus.publish("driver.http_error", **said)
    with contextlib.suppress(Exception):
        if nth <= HTTP_ERRORS_SAID:
            print("[robot] the controller answered a call with an HTTP "
                  f"error: {json.dumps(said)}", flush=True)
        if nth == HTTP_ERRORS_SAID:
            print(f"[robot] that was HTTP error answer number {nth} since "
                  "this gateway started. Further ones are counted and not "
                  "written here: GET /api/v1/system/health has the count, "
                  "and each is the event driver.http_error.", flush=True)


def _http_errors_told() -> dict[str, typing.Any]:
    """What GET /system/health says of them: how many, how many with each
    status, and of the last one the call, the status and when. Not what
    the answer held: health is read without a key, and that is whatever a
    device at the controller's address sent."""
    kept = driver.http_errors
    last = kept["last"]
    return {"count": kept["count"], "by_status": dict(kept["by_status"]),
            "last": last and {k: last[k] for k in (
                "method", "status", "reason", "after_s", "at")}}


def _make_telemetry() -> typing.Any:
    """The status reader, with its evidence store, wired to the driver so
    commands the gateway sends become evidence about the frame."""
    trust = FieldTrust(settings.server.data_dir / "telemetry_trust.json")
    link = driver
    link.on_slow = lambda method, held_s: _note_slow_call(link, method, held_s)
    link.on_http_error = lambda note, nth: _note_http_error(link, note, nth)
    r = settings.robot

    def frame_reader() -> Telemetry:
        return Telemetry(r.ip, port=r.telemetry_port, trust=trust,
                         fresh_s=settings.safety.telemetry_max_age_s)

    def cnde_reader() -> cnde_mod.CndeTelemetry:
        return cnde_mod.CndeTelemetry(
            r.ip, r.cnde_port, period_ms=r.cnde_period_ms,
            fresh_s=settings.safety.telemetry_max_age_s,
            trust_path=settings.server.data_dir / "cnde_trust.json")

    if r.telemetry_source == "cnde":
        reader: typing.Any = cnde_reader()
    elif r.telemetry_source == "auto":
        reader = cnde_mod.AutoTelemetry(cnde_reader(), frame_reader)
    else:
        reader = frame_reader()

    def on_sent(method: str, args: tuple, result: typing.Any) -> None:
        # Commands are evidence for whichever status source is active.
        reader.trust.observe_command(method, args, result)

    def program_runs() -> bool | None:
        """For the driver, which holds two slow questions back while a
        program runs or is paused (driver.NOT_WHILE_A_PROGRAM_RUNS): what
        the status stream says of that. The trusted value or the byte as
        read, as for the position check; either one saying so is enough.
        None when the stream cannot say: no fresh frame, or a value that
        is none of stopped, running and paused. The driver then asks the
        controller."""
        frame = reader.snapshot()
        if not frame.get("fresh"):
            return None
        seen = [state for state in (frame.get("program_state"),
                                    frame.get("raw_program_state"))
                if state is not None]
        if any(state in (2, 3) for state in seen):
            return True
        if seen and all(state == 1 for state in seen):
            return False
        return None

    driver.on_sent = on_sent
    # Told nothing about programs, the driver holds nothing back: that is
    # what the setting asks for, and what health then warns of.
    driver.program_runs = (None if r.ask_payload_during_program
                           else program_runs)
    return reader


telemetry = _make_telemetry()
keys = KeyStore(settings.auth.api_keys_file)
capabilities = Capabilities(driver)
audit = AuditLog()
bus = EventBus()
edges = EdgeDetector(bus)
#: The program heartbeat's writer, while the app runs (fws/heartbeat.py).
_heartbeat: dict[str, typing.Any] = {"ticker": None}
#: The limit on fetching the controller log for faults: one fetch in this
#: many seconds, and this many in the window. Repeated file-transfer load
#: wedged the controller once, so they are not settings.
FAULT_LOG_MIN_INTERVAL_S = 15.0
FAULT_LOG_BUDGET = 4
FAULT_LOG_WINDOW_S = 600.0


def _fault_log_hold() -> str | None:
    """A reason not to start a retry of a fault's log fetch now, or None.

    What the download does to a running program has not been measured (the
    scheduled backup waits for the same reason). The first fetch comes
    seconds after the fault. A retry comes later, when somebody may have
    started the program again. The status stream answers and the
    controller is not asked. A paused program holds nothing: a fault often
    leaves it paused, which is when the log is wanted."""
    frame = telemetry.snapshot()
    if not frame.get("fresh"):
        return ("the status stream could not say whether a program was "
                "running")
    if frame.get("program_state") == 2 or frame.get("raw_program_state") == 2:
        return "a program was running"
    return None


def _new_fault_evidence() -> FaultEvidence:
    """The controller log kept per fault, with its own rate-limited
    fetcher (the transfer slot keeps it off every other transfer)."""
    from .lua_verdict import LogFetcher
    fetcher = LogFetcher(lambda: driver,
                         min_interval_s=FAULT_LOG_MIN_INTERVAL_S,
                         budget=FAULT_LOG_BUDGET, window_s=FAULT_LOG_WINDOW_S,
                         for_upload=False)
    fl = settings.fault_logs
    return FaultEvidence(
        settings.server.data_dir,
        lambda since: fetcher.fetch_or_wait(covering_since=since),
        delay_s=fl.delay_s, keep=fl.keep, enabled=fl.fetch_on_fault,
        hold=_fault_log_hold)


fault_evidence = _new_fault_evidence()
#: Whether the controller may still have force control switched on.
force_state = ForceControlState(
    settings.server.data_dir / FORCE_STATE_FILENAME)
# Every audited command is also pushed, so a client learns what
# happened as it happens instead of polling for it.
audit.on_record = bus.publish
abortables = AbortRegistry()
poses = PoseStore(settings.server.data_dir / "poses.json")
cell = CellStore(settings.server.data_dir / CELL_FILENAME)
recorder = FlightRecorder(settings.server.data_dir,
                           sample_hz=settings.server.recorder_hz)
sanding = SandingStore(settings.server.data_dir / SANDING_FILENAME)
# Zones are data, in data_dir beside the poses; the guard is what the motion
# routes ask before they transmit.
zone_guard = ZoneGuard(ZoneStore(settings.server.data_dir / "zones.json"),
                       lambda: settings, lambda: driver, lambda: telemetry,
                       lambda: cell)


def _new_records(data_dir) -> RecordStore:
    from .faults import describe_fault
    return RecordStore(data_dir / "records.sqlite3",
                       max_events=settings.records.max_events,
                       describe_fault=describe_fault,
                       snapshot=lambda: telemetry.snapshot())


# The durable history: every audited command and every edge, plus one row
# per latched fault. Fed from the bus hook so nothing is lost to a slow
# subscriber.
records = _new_records(settings.server.data_dir)
bus.on_publish = lambda event: records.on_bus_event(event)


def _new_snapshots() -> SnapshotStore:
    return SnapshotStore(settings.server.data_dir, keep=settings.backup.keep,
                         volatile=settings.backup.ignore_changes_in)


snapshots = _new_snapshots()
_BACKUP_POLL_S = 60.0
# After a failed attempt, try again this soon rather than a whole interval
# later -- but not every minute against a controller that is refusing.
_BACKUP_RETRY_S = 3600.0


def backup_due(now: float | None = None) -> bool:
    """Is a scheduled backup owed? Counted from the last ATTEMPT, so a
    failing controller is retried hourly, not hammered."""
    if not settings.backup.enabled:
        return False
    now = time.time() if now is None else now
    st = snapshots.status()
    last = st.get("last_attempt_at")
    if last is None:
        return True
    wait = settings.backup.every_hours * 3600.0
    if st.get("last_error"):
        wait = min(wait, _BACKUP_RETRY_S)
    return now - float(last) >= wait


def _skipped_run(status: dict) -> dict | None:
    """The run of skipped passes that is going on, from the backup status,
    or None. A record without its start is of one pass: an earlier version
    wrote it, and kept it after the backups that followed. The status is a
    file, so a record is used only when all of it can be."""
    run = status.get("skipped")
    if (isinstance(run, dict)
            and isinstance(run.get("at"), (int, float))
            and isinstance(run.get("since"), (int, float))
            and isinstance(run.get("count"), int)
            and isinstance(run.get("why"), str)):
        return run
    return None


def _skip_backup(why: str) -> str:
    """Record a pass of the schedule that started no backup. It is neither
    an attempt nor a failure: the backup stays due, so the next pass asks
    again, and the last good backup stays as old as it is. The run of
    skipped passes is counted from its first, so that health can say how
    long it has gone on; a backup that is tried ends it."""
    now = time.time()
    run = _skipped_run(snapshots.status())
    snapshots._set_status(skipped={
        "at": now, "why": why,
        "since": run["since"] if run else now,
        "count": (run["count"] if run else 0) + 1,
        "asks_again_at": now + _BACKUP_POLL_S})
    return f"skipped: {why}"


def scheduled_backup() -> str:
    """One pass of the schedule. Returns what it did, for the log and tests.

    Building the archive loads the controller for seconds, and what that
    does to a running program has not been measured. So a backup starts
    only when the controller says that no program is running. A state that
    could not be read, or one the gateway does not know, starts none: on
    the simulator of 3.8.5.1 a controller that ignored connects during a
    run was taken for idle that way (23 Dec 2026)."""
    if not backup_due():
        return "not due"
    # The status stream can only say "not now", and saves the question:
    # the trusted value or the byte as read, as for the cross-check below.
    frame = telemetry.snapshot()
    if frame.get("fresh") and (frame.get("program_state") in (2, 3)
                               or frame.get("raw_program_state") in (2, 3)):
        return _skip_backup("a program was running or paused, by the status "
                            "stream; the controller was not asked")
    # Nobody waits on this question, and it is asked every minute until
    # the backup is made. The backup itself keeps the full call timeout.
    with background_calls():
        state = program_state(driver)
    if state in (2, 3):
        return _skip_backup("a program was running or paused")
    if state != 1:
        return _skip_backup("the controller did not say whether a program "
                            "is running")
    try:
        out = take_snapshot(snapshots, driver, settings,
                            reason="scheduled", actor="schedule")
    except SnapshotError as e:
        audit.record("backup.failed", actor="schedule", error=str(e)[:300])
        return f"failed: {e}"
    m = out["manifest"]
    if out["stored"]:
        audit.record("backup.snapshot", actor="schedule", id=out["id"],
                     stored=True, complete=m["complete"],
                     content_hash=m["content_hash"], reason="scheduled")
    return "stored" if out["stored"] else "unchanged"


def _backup_scheduler(done: threading.Event) -> None:
    # Let the links come up first; end with the app like the other loops.
    if done.wait(min(_BACKUP_POLL_S, 30.0)):
        return
    while True:
        try:
            result = scheduled_backup()
            if result not in ("not due", "unchanged") and not (
                    result.startswith("skipped")):
                print(f"[backup] scheduled: {result}", flush=True)
        except Exception as e:
            print(f"[backup] scheduled pass failed: {e}", flush=True)
        if done.wait(_BACKUP_POLL_S):
            return


def _build_signals():
    """The named-signal layer for the current settings: the map on disk, the
    Modbus devices from the config file, and the gripper on top of them."""
    pool = ModbusPool(settings.modbus.devices)
    store = SignalStore(settings.server.data_dir / SIGNALS_FILENAME)
    io = SignalIO(store, lambda: driver, lambda: telemetry, pool,
                  lambda: capabilities)
    grip = Gripper(store, io, lambda: driver, bus.publish,
                   lambda action, **kw: audit.record(action, **kw))
    return pool, store, io, grip


modbus_pool, signals, signal_io, gripper = _build_signals()
# Hand-guide mode: the record of who made the arm compliant, and the way
# out of it that every stop takes (fws/handguide.py).
handguide = HandGuide(lambda: driver, lambda: telemetry, lambda: control,
                      lambda action, **kw: audit.record(action, **kw),
                      lambda kind, **kw: bus.publish(kind, **kw))



# The global speed as far as the gateway vouches for it: what this process
# set, while it has kept the controller in view (fws/global_speed.py).
global_speed = GlobalSpeed(settings.server.data_dir, lambda: telemetry,
                           lambda: driver.firmware)

# Hand-guided paths: the controller records, the gateway keeps a copy it
# can show and check (fws/pathrecord.py).
PATHS_DIRNAME = "handguide_paths"
path_store = PathStore(settings.server.data_dir / PATHS_DIRNAME)
path_recorder = PathRecorder(
    lambda: driver, lambda: telemetry, lambda: handguide,
    lambda: path_store, lambda: poses,
    lambda action, **kw: audit.record(action, **kw),
    lambda kind, **kw: bus.publish(kind, **kw))


def _leave_handguide_on_stop(stop_driver) -> str | None:
    """Every stop that halts motion also ends hand-guiding: the arm goes
    back to holding its position. Nothing is sent when nobody is guiding."""
    # A recording ends with the hand-guiding it belongs to.
    path_recorder.stop("a stop was issued", driver=stop_driver)
    left = handguide.leave_if_active("a stop was issued", driver=stop_driver)
    return None if left is None else left["result"]


stopping.AFTER_STOP[:] = [("LeaveHandGuide", _leave_handguide_on_stop)]


def _watchdog_stop(lease, before=None) -> dict[str, typing.Any]:
    """One run of the watchdog's stop for what `lease` was driving, and what
    the status frames show of the safe outputs after it: what the record
    says of that run. Never raises, as neither of its two parts does.

    Runs the shared stop routine (fws/stopping.py), so the safe outputs go off
    first. Before, the watchdog stopped motion and the program but left the
    outputs alone: a dashboard that died mid-spray left the gun on.

    A running program is stopped through the interpreter (ProgramStop) BEFORE
    the motion cascade: a StopMotion cut into a program's move leaves the
    interpreter half-stopped, and on v3.8.5.1 an upload into that state
    wedged the controller until a reboot (measured 2026-08-19). So no run
    sends a stop of motion without the program's stop before it.

    The watchdog runs it when a lease lapses, and again for a run that did
    not go through (fws/stop_again.py). `before` is then the report of the
    run before, and this run sends again what that one left: the program's
    stop or the stops of motion where one of those failed
    (stopping.halves_left), and the safe outputs and the tools in any case.
    What went through is not sent again: the gateway does not see what a
    person started at the pendant since, and a stop that is owed because a
    tool did not answer must not end that. A run that raised says nothing
    of what it left, and the run after it is all of the routine: not
    knowing what is left is a reason to stop, not to leave.

    The report has `left` on top of what the record says: the halves this
    run did not get through, for the run after it.
    """
    held = set(lease.domains)
    program = "program" in held or "motion" in held
    motion = "motion" in held
    left = before.get("left") if before is not None else None
    if left is not None:
        motion = motion and left[1]
        program = program and (left[0] or motion)
    out = safe_stop(driver, settings.safety.safe_outputs, abortables,
                    program=program, motion=motion, signals=signal_io)
    readback = confirm_outputs(telemetry, settings.safety.safe_outputs,
                               time.time())
    return {"results": out["results"], "ok": out["ok"],
            "failed": out["failed"], "link": out.get("link"),
            "outputs_confirmed": readback["confirmed"],
            "outputs": readback["outputs"],
            "left": halves_left(out)}


def _on_lease_lapse(reason: str, lease) -> None:
    """Disconnect watchdog: a lapsed lease makes safe what it was driving
    (see _watchdog_stop). A lease on the settings alone was driving
    nothing."""
    held = set(lease.domains)
    if not (held & {"motion", "program"}):
        return
    issued_at = time.time()
    raised = None
    try:
        report = _watchdog_stop(lease)
    except Exception as e:
        # Neither part of that run raises. If one does all the same,
        # nothing is known of the run: it did not go through. It is in the
        # trail as that and is run again, and the watchdog hears of the
        # error at the end of this, as it did when that was all.
        raised = e
        report = could_not_say(e)
    # A run that did not go through is run again. Its record says when, or
    # that it will not be (None), and is written before the first of those
    # runs can be in the trail. One that went through says nothing of it.
    again = ({} if went_through(report)
             else {"again_in_s": stop_again.first_wait()})
    said = {key: value for key, value in report.items() if key != "left"}
    try:
        # The most important line the audit trail can hold: the gateway
        # stopped the arm on its own, because a client went away mid-move.
        # It used to exist ONLY as a print, so an incident review found the
        # arm stopped and nothing saying who or why.
        audit.record("watchdog.stop", actor=lease.client_id, reason=reason,
                     domains=sorted(lease.domains),
                     held_s=round(issued_at - lease.acquired_at, 1),
                     renewals=lease.renewals, **said, **again)
        print(f"[watchdog] {lease.client_id} lapsed ({reason}); "
              f"stop issued: {report['results'] or report['failed']}",
              flush=True)
    finally:
        # Whatever became of the record and the line: a stop that did not
        # go through is owed another run.
        stop_again.owe(lease, report, issued_at)
    if raised is not None:
        raise raised


def _answers_for_the_cell(lease, at: float) -> str | None:
    """The client that answers for the cell since the watchdog's stop for
    `lease`, which began at `at` (ControlLock.in_charge), or None.

    A lease that ran out did so before its stop began, and a request for
    control that found it first was given control right after the stop it
    ran: the earlier of the two moments is before every client that came
    after that lease.
    """
    return control.in_charge(min(at, lease.expires_at), apart_from=lease)


def _record_of_a_further_stop(action: str, **fields: typing.Any) -> None:
    """Where a further run of the watchdog's stop is said, and where it
    ended: the audit trail, and a line of output as the watchdog's own run
    has one."""
    audit.record(action, **fields)
    if action == "watchdog.stop.again":
        print(f"[watchdog] the stop for {fields.get('actor')} was run again "
              f"(run {fields.get('attempt')}): "
              f"{fields.get('results') or fields.get('failed')}", flush=True)
    else:
        print(f"[watchdog] the stop for {fields.get('actor')} is over "
              f"({fields.get('why')}) after {fields.get('attempts')} run(s)",
              flush=True)


def _watchdog_stop_waits() -> tuple[float, ...]:
    """The waits before each further run of the watchdog's stop
    ([safety] watchdog_stop_again_s), and none where a write needs no
    lease. A client can start a program there while it holds nothing, so
    the gateway cannot tell that somebody answers for the cell again, and
    a further run could go into that client's work."""
    if full_access() or not settings.safety.require_lease_for_writes:
        return ()
    return tuple(settings.safety.watchdog_stop_again_s)


control = ControlLock(on_lapse=_on_lease_lapse,
                      require_lease=settings.safety.require_lease_for_writes)
# The watchdog's stop, run again when it did not go through
# (fws/stop_again.py). One for the process, as `control` is. It runs
# nothing again before a run of the app begins (_lifespan).
stop_again = StopAgain(run=_watchdog_stop, holder=_answers_for_the_cell,
                       record=_record_of_a_further_stop,
                       after_s=_watchdog_stop_waits())
# What clients have left on the start of a program (fws/start_notice.py).
# In memory only: a run of the gateway knows of no notice from the run
# before it.
start_notices = StartNotices()
#: The push of the sanding jobs, where another program owns it.
push_setting = PushSetting()


def create_app(new_settings: config_mod.Settings | None = None) -> FastAPI:
    """Rebind module globals to a specific configuration before startup.

    Route handlers read these globals at call time, so rebinding is sufficient.
    """
    global settings, driver, telemetry, keys, capabilities, LIMIT_MARGIN
    global poses, recorder, records, snapshots, sanding, cell
    global path_store, global_speed, start_notices, push_setting
    global modbus_pool, signals, signal_io, gripper, force_state
    global fault_evidence, torque_asked
    if new_settings is not None:
        settings = new_settings
        fault_evidence = _new_fault_evidence()
        # A new controller: whether it answers GetJointTorques is not
        # known from the last one.
        torque_asked = torque_check.Asked()
        # A new controller: nothing is known about its force-control mode.
        force_state = ForceControlState(
            settings.server.data_dir / FORCE_STATE_FILENAME)
        # Latch the developer switch before anything can consult it.
        set_full_access(settings.features.full_access)
        driver = RobotDriver(settings.robot.ip,
                             timeout=settings.robot.rpc_timeout_s,
                             port=settings.robot.rpc_port,
                             upload_port=settings.robot.upload_port,
                             download_port=settings.robot.download_port,
                             offline_after_failures=(
                                 settings.robot.offline_after_failures),
                             trust_unlisted_firmware=(
                                 settings.robot.trust_unlisted_firmware),
                             connect_timeout_s=(
                                 settings.robot.rpc_connect_timeout_s),
                             connect_attempts=(
                                 settings.robot.rpc_connect_attempts))
        telemetry = _make_telemetry()
        # Another controller's payloads are not this one's.
        _payloads_compared.update(_NEVER_COMPARED)
        # A new gateway vouches for no speed an earlier one set.
        global_speed = GlobalSpeed(settings.server.data_dir,
                                   lambda: telemetry,
                                   lambda: driver.firmware)
        # Nor does it know of a notice that was left with an earlier one.
        start_notices = StartNotices()
        push_setting = PushSetting()
        keys = KeyStore(settings.auth.api_keys_file)
        capabilities = Capabilities(driver)
        LIMIT_MARGIN = settings.limits.limit_margin_deg
        control.require_lease = settings.safety.require_lease_for_writes
        stop_again.after_s = _watchdog_stop_waits()
        # The durable sink was supported by AuditLog and wired by nobody, so
        # every trail died with the process.
        audit.path = settings.audit_file()
        poses = PoseStore(settings.server.data_dir / "poses.json")
        cell = CellStore(settings.server.data_dir / CELL_FILENAME)
        recorder = FlightRecorder(settings.server.data_dir,
                           sample_hz=settings.server.recorder_hz)
        modbus_pool.close()
        modbus_pool, signals, signal_io, gripper = _build_signals()
        sanding = SandingStore(
            settings.server.data_dir / SANDING_FILENAME)
        records.close()
        records = _new_records(settings.server.data_dir)
        snapshots = _new_snapshots()
        handguide._session = None
        handguide._last_exit = None
        path_store = PathStore(settings.server.data_dir / PATHS_DIRNAME)
        path_recorder._rec = None
        path_recorder._last = None
        path_recorder._replay = None
        zone_guard.store = ZoneStore(settings.server.data_dir / "zones.json")
        zone_guard.forget_model()
        zone_guard.monitor_state.update(inside={}, primed=False, joints=None)
    return app


def _safe_probe(done: threading.Event | None = None) -> None:
    try:
        found = capabilities.probe(done=done)
        if done is not None and done.is_set():
            # The app ended during the sweep, which then asked nothing more
            # and kept nothing. There is nothing to report or to learn.
            return
        n = sum(1 for c in found.values() if c.state == caps_mod.AVAILABLE)
        unknown = sum(1 for c in found.values()
                      if c.state == caps_mod.UNKNOWN)
        # Unknowns are reported separately, not folded into "unavailable".
        extra = (f", {unknown} UNKNOWN (could not ask -- not evidence they "
                 f"are missing)" if unknown else "")
        print(f"[capabilities] {n}/{len(found)} features available on "
              f"this controller{extra}", flush=True)
        if found and unknown == len(found):
            # Nothing at all could be asked: the person who just typed the
            # address needs that said plainly, not as 32 unknown features.
            r = settings.robot
            print(f"[robot] the controller at {r.ip}:{r.rpc_port} answered "
                  "none of the gateway's questions. "
                  "Check that it is on and cabled, and the address given "
                  "with --robot-ip (192.168.57.2 on the user LAN port, "
                  "192.168.58.2 on the teach port). The gateway keeps "
                  "trying; the console shows when it connects.", flush=True)
    except Exception as e:
        print(f"[capabilities] probe failed: {e}", flush=True)
    _learn_arm(done)


#: How long to wait before asking a controller again that could not be
#: asked which arm it is (off, still booting, or not answering mid-run).
MODEL_RETRY_S = 15.0
#: How long to wait before asking again a controller whose answers no FR
#: chain reproduced. Slower: it may stay that way for hours.
MODEL_RECHECK_S = 60.0


def _learn_arm(done: threading.Event | None = None) -> None:
    """Settle which kinematic chain this controller gets, from its own
    GetForwardKin (a calculation on the controller; nothing moves).

    The FR5 and the FR20 have a chain built in, measured on the arms this
    project runs; it is compared with the controller and kept, replaced by
    the controller's own lengths, or withdrawn (model.learn_arm). Any other
    FR arm gets a chain fitted to its controller, so the 3D view, the URDF
    and the zone check work on it.

    A controller that cannot be asked is asked again every MODEL_RETRY_S
    until it answers or `done` is set: the gateway on a cell's computer is
    usually up before the controller has booted. So is one that answered
    and settled nothing (model.NotSettled): a work frame is active, or the
    active tool changed while it was being asked.

    A controller whose answers no FR chain reproduces gets no model, and
    is asked again every MODEL_RECHECK_S. Such answers need not be about
    the arm: a setting that changes what GetForwardKin means reads the
    same, and the model would otherwise be gone until the gateway was
    restarted.

    With no `done` the controller is asked once. Every call carries the
    short background timeout, because nobody waits on this thread."""
    from . import model as model_mod
    told: set[type | str | None] = set()
    while not (done is not None and done.is_set()):
        try:
            with background_calls():
                line, settled = _ask_which_arm(done)
        except Exception as e:
            # Each reason is said once, not on every attempt.
            unsettled = isinstance(e, model_mod.NotSettled)
            reason = type(e) if unsettled else None
            if reason not in told:
                again = (f"; asking again every {MODEL_RETRY_S:.0f} s"
                         if done is not None else "")
                if unsettled:
                    print(f"[model] nothing settled yet: {e}. Until then a "
                          f"built-in chain is unchecked and any other arm "
                          f"has no model{again}", flush=True)
                else:
                    print(f"[model] could not ask the controller which arm "
                          f"this is ({e}). Until it answers, a built-in "
                          f"chain is unchecked and any other arm has no "
                          f"model{again}", flush=True)
                told.add(reason)
            if done is None or done.wait(MODEL_RETRY_S):
                return
            continue
        if settled or done is None:
            if line:
                print(line, flush=True)
            return
        if "refused" not in told:
            print(f"{line}; asking again every {MODEL_RECHECK_S:.0f} s, in "
                  f"case a frame or mode setting is the cause", flush=True)
            told.add("refused")
        if done.wait(MODEL_RECHECK_S):
            return


def _ask_which_arm(done: threading.Event | None) -> tuple[str | None, bool]:
    """One attempt: (the log line for what was found, whether that settles
    it). A controller that got no model is not settled; see _learn_arm.
    (None, True) when the gateway stopped while asking, or the arm was
    fitted earlier. Raises when the controller could not be asked."""
    from . import arms as arms_mod
    from . import model as model_mod
    drv = driver

    def still_running() -> None:
        # A comparison still running when the gateway stops must not
        # finish against, or write into, whatever gateway comes next.
        if done is not None and done.is_set():
            raise _Stopped

    def forward_kin(joints: list[float]) -> list[float]:
        still_running()
        return drv.forward_kin(joints)

    def frames() -> dict[str, list[float] | None]:
        """What the controller has active (model.learn_arm): the tool's
        offset and the work frame's. None for one this firmware has no
        call for; any other failure is raised, because a read refused for
        now (error 14 while faulted) says nothing about either."""
        still_running()
        out: dict[str, list[float] | None] = {}
        for key, read in (("tool", drv.tool_offset),
                          ("work", drv.work_frame_offset)):
            try:
                out[key] = read()
            except ControllerFault:
                out[key] = None
        # The last reading is the last call before the result is written.
        still_running()
        return out

    version = drv.version()
    hw = version.hardware
    # The zone guard needs the same answer, and with it the zone monitor
    # asks nothing (fws/zones_api.py). The guard is the process's and asks
    # the driver the process holds, so it is told what that driver's
    # controller said, and nothing once this gateway has stopped.
    if drv is driver and not (done is not None and done.is_set()):
        zone_guard.remember_model(hw)
    aid = arms_mod.arm_id(hw)
    if aid not in model_mod.BUILT_IN and model_mod.arm_for(hw) is not None:
        return None, True                # fitted earlier in this process
    spec = arms_mod.spec_for(hw)
    try:
        model_mod.learn_arm(hw, forward_kin,
                            reach_mm=spec.reach_mm if spec else 0.0,
                            frames=frames,
                            simulator=model_mod.is_simulator(version.qnx))
    except _Stopped:
        return None, True
    name = aid or hw
    found = model_mod.LEARNED.get(aid or "")
    if found is None:
        # A controller whose name is no FR arm's: nothing to fit, and
        # nothing to ask again.
        return f"[model] {name}: NO MODEL -- not an FR arm", True
    # A model refused after a fit is worth asking for again.
    return f"[model] {name}: {found['verdict']}", found["accepted"]


class _Stopped(Exception):
    """The gateway stopped while the controller was being asked."""


def _recorder_sampler(done: threading.Event):
    """Feed the flight recorder at server.recorder_hz (10 Hz by default,
    the 8083 push rate; up to 100 Hz on CNDE).

    Samples the telemetry snapshot rather than tapping the parser: the
    recorder must never be able to slow down or break the stream reader.
    """
    while not done.is_set():
        period = 1.0 / recorder.sample_hz
        try:
            frame = telemetry.snapshot()
            recorder.feed({**frame,
                           "error_main": _errors.get("main"),
                           "error_sub": _errors.get("sub")})
        except Exception:
            # Recording is diagnostics. It must never take the gateway down.
            pass
        done.wait(period)


def _gripper_monitor(stop: threading.Event):
    """Watch a closed gripper for a lost part, four times a second.

    Skips a turn while the driver is busy, like the fault poller: it must not
    queue for the connection a stop may need. Idle unless a gripper is
    defined and commanded closed.
    """
    while not stop.wait(0.25):
        try:
            if not driver.busy():
                gripper.tick()
        except Exception:
            # Monitoring is a report. It must never take the gateway down.
            pass


def _stop_on_shutdown() -> None:
    """The gateway is going away. If a client is driving the cell through
    it, make the cell safe first: once the gateway is gone, nothing is left
    to notice that client disappearing.

    This covers a restart, a deploy and a clean shutdown. It cannot cover a
    crash, a power cut or a pulled cable: for those, the controller's own
    watchdog is the only thing still running (GET
    /api/v1/safety/controller-watchdog).

    A client that went away in the last second is the lease watchdog's, and
    it looks one last time here.
    """
    # A compliant arm with no gateway watching it is left holding position,
    # whatever the stop_on_shutdown setting says about programs.
    try:
        path_recorder.stop("the gateway is shutting down")
        handguide.leave_if_active("the gateway is shutting down")
    except Exception as e:
        print(f"[shutdown] hand-guide exit failed: {type(e).__name__}: {e}",
              flush=True)
    # The watchdog looks one last time. A lease that ran out in the last
    # second is not held any more, so the stop below does not see it, and
    # with the gateway the watchdog goes too: nothing would be left to give
    # that lease its stop. Whatever stop_on_shutdown says, which is about a
    # client that is still there.
    try:
        control.reap()
    except Exception as e:     # shutdown must finish whatever happens here
        print(f"[shutdown] the watchdog's last look failed: "
              f"{type(e).__name__}: {e}", flush=True)
    # A stop of the watchdog that did not go through, and that was to be
    # run again: once more now, which is the last run there can be. The
    # further runs go with the gateway too. Not for a stop that a client
    # answers for again: the stop below is for a client that is there.
    try:
        stop_again.last_try()
    except Exception as e:     # shutdown must finish whatever happens here
        print(f"[shutdown] the last run of the watchdog's stop failed: "
              f"{type(e).__name__}: {e}", flush=True)
    if not settings.safety.stop_on_shutdown:
        return
    held = {d for d in control.holders() if d in ("motion", "program")}
    if not held:
        return
    try:
        out = safe_stop(driver, settings.safety.safe_outputs, abortables,
                        signals=signal_io)
        audit.record("shutdown.stop", domains=sorted(held),
                     results=out["results"], ok=out["ok"],
                     failed=out["failed"], link=out.get("link"))
        print(f"[shutdown] lease held on {sorted(held)}; stop issued: "
              f"{out['results']}", flush=True)
    except Exception as e:     # shutdown must finish whatever happens here
        print(f"[shutdown] stop failed: {type(e).__name__}: {e}", flush=True)


def _left_undone(stop: dict[str, typing.Any]) -> str:
    """What a run of the watchdog's stop left undone, for a sentence: the
    steps that failed, and a safe output that a frame from after the run
    shows away from its safe value."""
    said = [str(name) for name in stop.get("failed") or []]
    if stop.get("outputs_confirmed") is False:
        said.append("a safe output is not at its safe value")
    return ", ".join(said) or "the run did not say what it left"


CROSS_CHECK_JOINT_TOL_DEG = 0.5
CROSS_CHECK_TCP_TOL_MM = 2.0
NO_POSITION_TO_COMPARE = ("skipped: the position in the status frame is not "
                          "a finite number")


def _frame_after_this(wait_s: float = 0.5) -> dict[str, typing.Any] | None:
    """The status data as soon as one more frame is in, or None if none
    came within `wait_s`.

    For the comparisons with the controller's RPC answers, which call it
    the moment the answer is in: the reading it returns then arrived after
    the answer. A frame that came in while the controller was still
    working on the answer does not do, though it is newer than the reading
    taken before the question. The arm can start to move, or the load on
    it change, after that frame and before the answer is made, and the
    comparison would count a difference that the frame never had.
    """
    seen = telemetry.snapshot().get("frames")
    deadline = time.monotonic() + wait_s
    while True:
        now = telemetry.snapshot()
        if now.get("fresh") and now.get("frames") != seen:
            return now
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.02)


def _no_answer(e: RobotError) -> str:
    """What a check says of a turn whose question got no answer. A question
    the gateway ended itself, for a stop, is not one the controller left
    unanswered."""
    if isinstance(e, GivenUp):
        return "skipped: a stop was waiting for the link"
    return "skipped: the controller did not answer"


def _cross_check_once() -> str:
    """Compare the joints and TCP in the status frame with what the
    controller answers over RPC, and record the result as evidence.

    Only when the arm is still: the two readings are taken at different
    moments, so a moving arm would disagree with itself. Returns what
    happened, for the tests.
    """
    before = telemetry.snapshot()
    if not before.get("fresh"):
        return "skipped: no fresh frame"
    if before.get("raw_joints") is None or before.get("raw_tcp") is None:
        # Withheld by the reader: a number in it is not finite (or, on
        # CNDE, the controller does not send it). Nothing to compare, so
        # the controller is not asked either.
        return NO_POSITION_TO_COMPARE
    # Not while a program runs or is paused: the arm is (or may start)
    # moving, so the comparison would be thrown away anyway, and its two
    # controller calls would hold the connection a stop may need. On the
    # FR20 a status gap repeated on a fixed cycle during runs (16 Dec 2026).
    # The byte as read counts too: on a firmware where program_state is not
    # confirmed yet (3.9.8's 657-byte frame) the trusted value is None, the
    # check ran through every run, and while a program runs the controller
    # can ignore connects for seconds (17 Dec 2026: 46 calls held 5 s each).
    if (before.get("program_state") in (2, 3)
            or before.get("raw_program_state") in (2, 3)):
        return "skipped: a program is running"
    if driver.busy():
        return "skipped: driver busy"
    try:
        # Do not queue: this must never take a turn a stop is waiting for.
        # And never hold the connection long if the controller is slow: the
        # one short timeout of the loops nobody waits on, also when the
        # turn is not taken by the loop. With 1.0 s of its own the check
        # held the link for 2.0 s behind a controller that ignored connects
        # (the simulator, 23 Dec 2026). An answer that comes later than
        # that skips this turn, and the next one asks again.
        rpc_j = driver._ok(driver._call("GetActualJointPosDegree", 0,
                                        lock_wait_s=0,
                                        timeout_s=BACKGROUND_TIMEOUT_S),
                           "joints")
        rpc_t = driver._ok(driver._call("GetActualTCPPose", 0,
                                        lock_wait_s=0,
                                        timeout_s=BACKGROUND_TIMEOUT_S),
                           "tcp")
    except RobotError as e:
        return _no_answer(e)
    # A frame that arrived after the RPC answers, so the two readings
    # bracket them.
    after = _frame_after_this()
    if after is None:
        return "skipped: no new frame"
    if after.get("raw_joints") is None or after.get("raw_tcp") is None:
        return NO_POSITION_TO_COMPARE
    if not finite([rpc_j[:6], rpc_t[:3]]):
        # Every comparison with NaN is false, and max() keeps its first
        # value when the next one is NaN: NaN first made the difference NaN
        # ("not within tolerance", counted against the frame), NaN later
        # was skipped and the rest counted as agreement. Neither is
        # evidence about the frame.
        return "skipped: the controller's answer is not a finite number"
    bj, aj = before["raw_joints"], after["raw_joints"]
    if max(abs(a - b) for a, b in zip(aj, bj, strict=True)) > 0.02:
        return "skipped: the arm is moving"
    n = after["frame_len"]
    dj = max(abs(a - float(b)) for a, b in zip(aj, rpc_j[:6], strict=True))
    dt = max(abs(a - float(b))
             for a, b in zip(after["raw_tcp"][:3], rpc_t[:3], strict=True))
    telemetry.trust.compare(n, "joints", dj <= CROSS_CHECK_JOINT_TOL_DEG,
                            detail=f"largest joint difference {dj:.3f} deg")
    telemetry.trust.compare(n, "tcp", dt <= CROSS_CHECK_TCP_TOL_MM,
                            detail=f"largest TCP difference {dt:.2f} mm")
    return f"compared: joints {dj:.3f} deg, tcp {dt:.2f} mm"


#: What this gateway knows about asking its controller for joint torques.
torque_asked = torque_check.Asked()


def _torque_check_once() -> str:
    """Compare the joint torque in the status data with what the
    controller answers over RPC, and record the result as evidence
    (fws/torque_check.py says what counts, and what a match is worth:
    agreement about where the number comes from, never confirmation of
    what it measures).

    Only while there is something to learn. A reading that a person
    confirmed or that was contradicted is settled; one that was compared
    on site (the FR5's 433-byte frame) or that already matched three times
    agrees, and its controller is not asked again. After a comparison that
    settled nothing the controller is asked again only once the arm stands
    somewhere else.

    When to ask, and how, are the position check's rules above: not while
    a program runs, only if the link is free at that moment, and with the
    short timeout of the loops nobody waits on. Returns what happened, for
    the tests and for GET /sensors/joint_torques.
    """
    said = torque_asked.said
    before = telemetry.snapshot()
    if not before.get("fresh"):
        return said("skipped: no fresh frame")
    # The store, not the frame's copy of it: the store changes with the
    # comparison that settles the matter, the copy a frame later, and in
    # between the controller would be asked once more for nothing.
    if telemetry.trust.level(before.get("frame_len"),
                             "joint_torque") != frames.DOCUMENTED:
        return said("skipped: nothing to compare")
    if telemetry.trust.agrees(before.get("frame_len"), "joint_torque"):
        return said("skipped: already compared, and the status data holds "
                    "the controller's own answer")
    first = torque_check.six(before.get("joint_torque_unconfirmed"))
    if first is None or before.get("raw_joints") is None:
        # Withheld by the reader: a number in it is not finite.
        return said("skipped: no joint torque in the status data to compare")
    if (before.get("program_state") in (2, 3)
            or before.get("raw_program_state") in (2, 3)):
        return said("skipped: a program is running")
    if torque_asked.unanswered:
        # It said so once. Asking again every ten seconds would learn
        # nothing and cost a connection each time.
        return said(f"skipped: this controller does not answer "
                    f"GetJointTorques ({torque_asked.unanswered})")
    if torque_check.same_pose(before["raw_joints"], torque_asked.nothing_at):
        # The reading at rest depends on the pose, so this pose would say
        # what it said last time.
        return said("skipped: the arm stands where the last comparison "
                    "settled nothing")
    if driver.busy():
        return said("skipped: driver busy")
    try:
        # The argument is the one the call answered with on site (robot
        # software 3.8.1.1, 3.8.5.1 and 3.9.8). The vendor's Python SDK for
        # robot software 3.7.6 to 4.0.2 sends no such call.
        answer = driver._ok(driver._call("GetJointTorques", 1,
                                         lock_wait_s=0,
                                         timeout_s=BACKGROUND_TIMEOUT_S),
                            "joint torques")
    except ControllerFault as e:
        # The controller answered, and the answer is a fault: no such
        # call, or not with this argument. A fact about this controller.
        torque_asked.unanswered = str(e).split(": ", 1)[-1][:90]
        return said(f"skipped: this controller does not answer "
                    f"GetJointTorques ({torque_asked.unanswered})")
    except RobotError as e:
        # No answer, or an error code. Many getters answer a code only
        # because the controller is faulted, so that is not "no such
        # call": the next turn asks again.
        return said(_no_answer(e))
    rpc = torque_check.six(answer)
    if rpc is None:
        return said("skipped: the controller's answer is not six finite "
                    "numbers")
    # A frame that arrived after the answer, so two readings bracket it.
    after = _frame_after_this()
    if after is None:
        return said("skipped: no new frame")
    second = torque_check.six(after.get("joint_torque_unconfirmed"))
    if second is None or after.get("raw_joints") is None:
        return said("skipped: no joint torque in the status data to compare")
    if max(abs(a - b) for a, b in zip(after["raw_joints"],
                                      before["raw_joints"],
                                      strict=True)) > 0.02:
        return said("skipped: the arm is moving")
    verdict = torque_check.judge(first, second, rpc)
    if verdict.kind == torque_check.UNSTEADY:
        return said(f"skipped: the joint torque is not steady: "
                    f"{verdict.detail}")
    settled = verdict.kind in (torque_check.MATCH, torque_check.MISMATCH)
    torque_asked.nothing_at = None if settled else list(after["raw_joints"])
    if not settled:
        if verdict.kind == torque_check.UNLOADED:
            return said(f"compared: all six are near zero, so that they "
                        f"agree says nothing ({verdict.detail})")
        return said(f"compared: neither the same nor far apart, which "
                    f"settles nothing ({verdict.detail})")
    telemetry.trust.compare(
        after.get("frame_len"), "joint_torque",
        verdict.kind == torque_check.MATCH, detail=verdict.detail)
    if verdict.kind == torque_check.MATCH:
        return said(f"compared: joint torque matches, {verdict.detail}")
    return said(f"compared: joint torque does NOT match, {verdict.detail}")


def _torque_comparison() -> dict:
    """For GET /sensors/joint_torques: whether the comparison runs, whether
    this controller can be asked, and what the last turn said."""
    return {"comparing": settings.safety.cross_check_s > 0,
            "unanswered": torque_asked.unanswered,
            "last": torque_asked.last}


def _cross_checker(done: threading.Event):
    while True:
        period = settings.safety.cross_check_s
        if done.wait(period if period > 0 else 5.0):
            return
        if period <= 0:
            continue
        with contextlib.suppress(Exception):
            _cross_check_once()
        # Its own turn, and its own failure: one must not cost the other.
        with contextlib.suppress(Exception):
            _torque_check_once()


def _motion_guard() -> None:
    """Refuse to START motion on what is known to be wrong: a stale status
    frame, an untrusted position, an active E-stop, drag mode, or a
    mode someone changed at the pendant. Never called on a stop."""
    if full_access():
        return
    why = motion_refusal(
        telemetry.wait_fresh(),
        last_set_mode=driver.last_set_mode,
        last_set_mode_at=driver.last_set_mode_at,
        check_mode=settings.safety.refuse_motion_on_mode_mismatch)
    if why:
        raise HTTPException(409, f"refused: {why}")


_errors: dict = {"main": 0, "sub": 0, "ok": False, "at": None}
#: The last time GET /system/health compared the force sensor's payload
#: with the arm's, and what it saw: when by the clock and by the monotonic
#: clock, the two masses, and whether they differed. Health says it while
#: a program runs or is paused, when the arm's payload is not asked for.
_NEVER_COMPARED: dict[str, typing.Any] = {
    "at": None, "mono": None, "sensor_kg": None, "robot_kg": None,
    "mismatch": None}
_payloads_compared: dict[str, typing.Any] = dict(_NEVER_COMPARED)
#: The MQTT publisher, while the app runs with [mqtt] enabled (fws/mqtt.py).
_mqtt: dict[str, typing.Any] = {"publisher": None}


def _mqtt_state() -> dict:
    """The `state` message: what GET /robot/status says, made flat. Read
    from the status stream; the controller is not asked."""
    return mqtt_mod.state_message(robot_status(
        telemetry.snapshot(), last_set_mode=driver.last_set_mode,
        safe_outputs=settings.safety.safe_outputs))


def _mqtt_fault() -> dict:
    """The `fault` message, from the fault poller's last answer. `checked_at`
    is when the controller last answered; it is left out of the comparison
    that decides whether the message is sent again."""
    e = dict(_errors)
    if not e.get("ok"):
        return {"known": False, "faulted": None, "main": None, "sub": None,
                "text": None, "resettable": None, "what_to_do": None,
                "why": "the controller has not answered the fault poll"}
    main, sub = int(e.get("main") or 0), int(e.get("sub") or 0)
    if not (main or sub):
        return {"known": True, "faulted": False, "main": 0, "sub": 0,
                "text": None, "resettable": None, "what_to_do": None}
    d = faults_mod.describe_fault(main, sub)
    return {"known": True, "faulted": True, "main": main, "sub": sub,
            "text": faults_mod.summary(main, sub),
            "resettable": d["resettable"], "what_to_do": d["what_to_do"]}


def _mqtt_info() -> dict:
    """What the `status` message says about this gateway when it comes
    online. Only what is already known: no call is made for it."""
    from .arms import arm_id
    hardware = getattr(driver, "hardware", None)
    return {"gateway": app.version,
            # The controller's own model string, and the arm the gateway
            # takes it for (fr5, fr20), or null when it names none it knows.
            "robot_hardware": hardware,
            "arm": arm_id(hardware) if hardware else None,
            "robot_software": getattr(driver, "software", None),
            "telemetry_source": telemetry.snapshot().get("source", "8083"),
            "read_only": settings.server.read_only}
# The poller's own call: short, so a controller that ignores connects
# (3.9.8 during runs) holds the one connection well under a second, and a
# stop queued behind it waits that long at most, not the 5 s call timeout.
ERROR_POLL_TIMEOUT_S = 0.4


def _compare_error_codes(main: int, sub: int) -> None:
    """Evidence for the fault codes in the status frame. Zero matching
    zero proves nothing, so only a latched fault counts as a match."""
    snap = telemetry.snapshot()
    st = snap.get("status")
    if not snap.get("fresh") or not st or st.get("main_errcode") is None:
        return
    same = (st["main_errcode"], st["sub_errcode"]) == (main, sub)
    telemetry.trust.compare(
        snap["frame_len"], "error_codes", same,
        informative=bool(main or sub),
        detail=(f"frame {st['main_errcode']}/{st['sub_errcode']}, "
                f"RPC {main}/{sub}"))


def _in_background(loop, done: threading.Event) -> None:
    with background_calls():
        loop(done)


def _error_poller(done: threading.Event):
    """Poll latched fault codes at 2 Hz on a background thread."""
    while not done.is_set():
        try:
            # Skip this tick if the driver is busy: the poller must not queue
            # behind other calls and take a turn on the connection that a stop
            # may need.
            if driver.busy():
                raise LockBusy("driver busy; poll skipped")
            main, sub = driver.error_code(timeout_s=ERROR_POLL_TIMEOUT_S)
            # The call can still be out when the app ends: a slow controller,
            # or one that ignores connects and leaves the call to its
            # timeout. What it brings back belongs to that app, so once the
            # flag is set nothing of it is written or raised. By then the
            # process may hold another app, and the record, the edges and the
            # driver named below are that one's.
            if done.is_set():
                return
            # Fault meanings depend on the robot software (fws/faults.py).
            faults_mod.CURRENT_SOFTWARE = getattr(driver, "software", None)
            before = (_errors.get("main") or 0, _errors.get("sub") or 0)
            _errors.update(main=main, sub=sub, ok=True, msg=None,
                           at=time.time())
            _compare_error_codes(main, sub)
            was_faulted = edges._faulted
            # Before the edge and the dump, so the alarm row exists for the
            # recording to attach to.
            with contextlib.suppress(Exception):
                records.observe_fault(main, sub)
            edges.fault(main, sub)
            # A program ended by a force fault never reached its
            # FT_Control(0, ...) line, and 3.8 cannot read the mode back.
            # Marked on the edge, or on the first reading after start-up.
            if edges._faulted and not was_faulted \
                    and force_state.note_fault(main, sub):
                bus.publish("force.control_may_be_on", main=main, sub=sub,
                            what_to_do=force_state.as_dict()["what_to_do"])
            # One fault replacing another without the arm reading healthy
            # (16 Dec: 1/20 Cartesian overspeed, then 1/149). The edge above
            # sees only the first; the first is the likely cause, and a later
            # force-group code must still mark force control.
            if was_faulted and edges._faulted and before != (main, sub) \
                    and any(before):
                bus.publish("fault.followed", main=main, sub=sub,
                            after=f"{before[0]}/{before[1]}",
                            text=faults_mod.summary(main, sub),
                            first_is_likely_cause=True)
                if force_state.note_fault(main, sub):
                    bus.publish("force.control_may_be_on", main=main, sub=sub,
                                what_to_do=force_state.as_dict()["what_to_do"])
            # The seconds BEFORE the fault are the ones worth having, and
            # they are already in the ring. Dump on the rising edge only.
            if edges._faulted and was_faulted is False:
                name = recorder.dump(f"fault {main}/{sub}")
                if name:
                    bus.publish("recording.dumped", file=name,
                                main=main, sub=sub)
                # The controller's own account of it, a few seconds later.
                fault_evidence.on_fault(main, sub, recording=name)
            elif was_faulted and not edges._faulted:
                fault_evidence.on_clear()
        except (LockBusy, GivenUp):
            # A turn that was not taken, or one that made way for a stop.
            # Neither says anything about the controller, so the last
            # answer stands.
            pass
        except RobotError as e:
            if done.is_set():
                return
            _errors.update(ok=False, msg=str(e), at=time.time())
        # What follows is not about the answer: it reads the stream's state
        # anew and hands it to the edges. A turn can get here after its app
        # has ended, when it gave up waiting for a busy driver or the app
        # ended while the answer was handled. So the flag is looked at again.
        if done.is_set():
            return
        snap = telemetry.snapshot()
        # Evidence about the status frame belongs to one firmware version.
        tie_frame_to_firmware(driver, telemetry)
        edges.stream(bool(snap.get("connected")))
        edges.program_state(snap.get("program_state"))
        done.wait(0.5)


# ---------------------------------------------------------------- models
class JogRequest(FiniteModel):
    # No NaN and no infinity, as in every model here, and full_access does
    # not lift that: infinity is not a distance or a speed.
    joint: int = Field(ge=1, le=6)
    # Bounded because the handler is truthy: without ge/le, a client sending
    # the plausible-looking -1 would be silently accepted and jog POSITIVE.
    direction: int = Field(ge=0, le=1, description="1 = positive, 0 = negative")
    # The step/vel ceilings are enforced in the handler, not here, so that
    # features.full_access can lift them. The model keeps only the bound that
    # is about meaning rather than magnitude: direction, above.
    step: float = Field(default=5.0, gt=0,
                        description="degrees; bounded by limits.jog_max_deg")
    vel: float = Field(default=10.0, gt=0,
                       description="percent; bounded by limits.jog_max_vel_pct")


class EnableRequest(FiniteModel):
    enable: bool
    confirm: bool = Field(default=False, description="must be true to enable")
    mode: str = Field(
        default="manual", pattern="^(manual|auto)$",
        description=("operating mode to leave the controller in after the "
                     "enable: the wire sequence always passes through manual, "
                     "so 'auto' (needed for program starts) is re-applied "
                     "afterwards; the response reports the resulting mode"))


# ---------------------------------------------------------------- system
@app.get("/api/v1/system/health")
def health():
    t = telemetry.snapshot()
    warnings: list[str] = []
    # Checks that could not run; kept distinct from "nothing is wrong".
    not_checked: list[dict] = []

    # A force-compensation mismatch is silent by construction; surface it here.
    try:
        # The arm's first. While a program runs or is paused it is not
        # asked (driver.NOT_WHILE_A_PROGRAM_RUNS: the controller took up to
        # 5 s over it then, with the one link held), and then the sensor's
        # is not asked either, for there is nothing to compare it with.
        r_kg = driver._call("GetTargetPayload", 1)
        s_kg = driver._call("GetForceSensorPayload")
        if (isinstance(s_kg, list) and isinstance(r_kg, list)
                and s_kg[0] == 0 and r_kg[0] == 0):
            differ = abs(float(s_kg[1]) - float(r_kg[1])) > 0.02
            _payloads_compared.update(
                at=time.time(), mono=time.monotonic(), sensor_kg=s_kg[1],
                robot_kg=r_kg[1], mismatch=differ)
            if differ:
                warnings.append(
                    f"force sensor payload is {s_kg[1]} kg while the arm "
                    f"carries {r_kg[1]} kg. The force CONTROL functions "
                    f"compensate with the sensor value, so a force-guarded "
                    f"move would trip at the wrong threshold. "
                    f"GET /api/v1/sensors/force is unaffected -- it is not "
                    f"compensated at all. See GET /api/v1/force/payload")
    except NotAsked:
        # Not compared now. What the last comparison saw is still said, and
        # a mismatch it saw stays a warning: nothing has shown it gone.
        last = _payloads_compared
        if last["mono"] is None:
            seen = "the two were never compared"
        else:
            ago = f"{time.monotonic() - last['mono']:.0f} s ago"
            seen = (f"when last compared, {ago}, the two "
                    f"{'differed' if last['mismatch'] else 'agreed'} (sensor "
                    f"{last['sensor_kg']} kg, arm {last['robot_kg']} kg)")
            if last["mismatch"]:
                warnings.append(
                    f"force sensor payload was {last['sensor_kg']} kg while "
                    f"the arm carried {last['robot_kg']} kg when the two "
                    f"were last compared, {ago}; not compared while a "
                    f"program runs or is paused. The force CONTROL "
                    f"functions compensate with the sensor value, so a "
                    f"force-guarded move would trip at the wrong threshold. "
                    f"See GET /api/v1/force/payload")
        not_checked.append({
            "check": "force payload compensation mismatch",
            "why": f"{NOT_ASKED_WHY}; {seen}",
            "means": ("FWS cannot say whether the force compensation is "
                      "correct now. This is not a clean result."),
        })
    except (RobotError, IndexError, ValueError, TypeError) as e:
        not_checked.append({
            "check": "force payload compensation mismatch",
            "why": f"{type(e).__name__}: {e}",
            "means": ("FWS cannot say whether the force compensation is "
                      "correct. This is not a clean result."),
        })

    if settings.robot.ask_payload_during_program:
        warnings.append(
            "the arm's payload is asked for while a program runs or is "
            "paused ([robot] ask_payload_during_program = true). On an FR20 "
            "on robot software 3.9.8 the controller took 2 to 5 s over "
            "those two reads then, with the one link to it held. A stop "
            "ends such a read, and how soon a controller then serves the "
            "stop has not been measured. The setting is there for that "
            "measurement: take it out again afterwards")

    # If the reap thread is not running, a client that disconnects while
    # holding `motion` never triggers a stop.
    wd = control.watchdog()
    if not wd["healthy"]:
        warnings.append(
            f"control watchdog is not healthy (running={wd['running']}, "
            f"reap_errors={wd['reap_errors']}, "
            f"lapse_callback_errors={wd['lapse_callback_errors']}). A lease "
            f"holder that disconnects may NOT trigger a stop.")
    # A stop that the watchdog ran for a client that went away, and that
    # did not go through: while it is run again, and after the gateway
    # gave up on it, until a client holds control again and answers for
    # what it finds.
    ws = stop_again.state()
    for owed in ws["owed"]:
        warnings.append(
            f"the watchdog's stop for {owed['client_id']} did not go "
            f"through ({_left_undone(owed)}) in {owed['attempts']} run(s), "
            f"and the gateway tries it again. What that client left "
            f"running may still run")
    gave_up = ws["last_not_through"]
    if gave_up and control.in_charge(gave_up["at"]) is None:
        warnings.append(
            f"the watchdog's stop for {gave_up['client_id']} did not go "
            f"through ({_left_undone(gave_up)}) in {gave_up['attempts']} "
            f"run(s), and the gateway runs it no more "
            f"({gave_up['why']}). Nobody has held motion or program "
            f"control since: what that client left running may still "
            f"run. Check the robot; use the pendant or the E-stop if it "
            f"still moves")

    if signals.load_error:
        warnings.append(
            f"the signal map ({SIGNALS_FILENAME}) could not be read "
            f"({signals.load_error}). No signal is named, and none of its "
            f"safe values is driven on a stop")
    not_used = gripper.stored_error()
    if not_used:
        warnings.append(
            f"the gripper definition in {SIGNALS_FILENAME} is not used "
            f"({not_used}). The gripper reads as not configured until it is "
            f"set again with PUT /api/v1/gripper/config")
    if not settings.safety.safe_outputs and not signals.safe_signals():
        warnings.append(
            "no safe outputs are configured ([safety] safe_outputs): a stop "
            "and the lease watchdog halt the program and motion but leave "
            "every tool output, including a spray gun, as it is")
    # A stop that sets the sander's output to something other than 0. Said
    # here, before anybody asks for a start: every stop does it, also on a
    # cell whose sander is started by a program or by hand.
    starts = a_stop_would_start(sanding.hardware().sander_output,
                                settings.safety.safe_outputs, signal_io)
    if starts:
        warnings.append(
            f"{starts}. The sanding hardware profile names that output as "
            f"the one that runs the sander (GET /api/v1/sanding/sander). "
            + ("With full access on, the gateway starts the sander all "
               "the same" if full_access() else
               "The gateway refuses to start the sander until every stop "
               "sets that output to 0 and to nothing else"))
    if not control.require_lease:
        warnings.append(
            "writes do not require a lease ([safety] require_lease_for_writes "
            "= false): a client that writes without one is not covered by "
            "the watchdog")

    if not t.get("connected", False):
        warnings.append(
            f"the {'CNDE' if t.get('source') == 'cnde' else '8083'} "
            f"telemetry stream is not connected, so live position, "
            f"force and motion state are unavailable or stale")
    elif t.get("layout") is None and t.get("frame_len"):
        warnings.append(
            f"the controller sends a {t['frame_len']}-byte status frame that "
            f"has no layout (known: {frames.known_lengths()}). Nothing is "
            f"read from it, so position is unknown and jogs are refused. "
            f"See GET /api/v1/telemetry/raw")
    elif not t.get("fresh"):
        warnings.append(
            f"the last status frame is {t.get('age_s')} s old; live values are "
            f"unknown until frames arrive again")
    bad = sorted(k for k, v in (t.get("trust") or {}).items()
                 if v == frames.CONTRADICTED)
    if bad:
        warnings.append(
            f"status frame fields that did NOT agree with the controller on "
            f"this firmware and are not used: {', '.join(bad)}. See GET "
            f"/api/v1/telemetry/layout")
    # Shown but not relied on: the vendor manual gives the position, and
    # nothing on this firmware has confirmed it yet.
    unconfirmed = sorted(k for k in ("robot_mode", "estop", "digital_out")
                         if (t.get("trust") or {}).get(k) == frames.DOCUMENTED)

    # The only stop that still works when this gateway is gone.
    cw = _status_router.read_watchdog()
    if cw["supported"] is False:
        warnings.append(
            "this firmware has no controller-side stop on lost "
            "communication: if the gateway or its computer dies, nothing "
            "stops the robot except the physical stops")
    elif cw["supported"] and not cw["enabled"]:
        warnings.append(
            "the controller-side stop on lost communication is OFF: if the "
            "gateway or its computer dies mid-motion, nothing stops the "
            "robot. See PUT /api/v1/safety/controller-watchdog")
    elif cw["supported"] is None:
        not_checked.append({
            "check": "controller-side stop on lost communication",
            "why": cw.get("why", "could not ask the controller"),
            "means": "unknown whether the robot stops if the gateway dies",
        })

    # The durable audit trail. A sink that has started failing is silent by
    # construction -- the API keeps answering and the in-memory deque keeps
    # filling -- so health is the only place it can surface.
    au = audit.health()
    if au["sink_errors"]:
        warnings.append(
            f"the audit file sink has failed {au['sink_errors']} time(s) "
            f"(last: {au['sink_last_error']}). Events are in memory only, so "
            f"a restart loses them.")

    rec = records.health()
    if not rec["durable"] or rec["dropped"]:
        warnings.append(
            f"the durable history ({rec['file']}) is not keeping up: "
            f"{rec['write_errors']} write error(s), {rec['dropped']} row(s) "
            f"dropped (last: {rec['last_error']}). Alarm and command history "
            f"has gaps until this is fixed.")

    bk = snapshots.health()
    if settings.backup.enabled:
        last_ok = bk.get("last_ok_at")
        late = settings.backup.every_hours * 3600.0 * 2
        # Passes the schedule skipped are not failures, so they leave no
        # last error: the warning names them instead.
        run = _skipped_run(bk)
        skips = (f"{run['count']} passes in a row were skipped: {run['why']}"
                 if run else None)
        if last_ok is None and bk.get("last_error"):
            warnings.append(
                f"no scheduled backup has succeeded yet (last error: "
                f"{bk['last_error']})")
        elif last_ok is not None and time.time() - last_ok > late:
            warnings.append(
                f"the last good backup is {(time.time() - last_ok) / 3600:.0f}"
                f" h old, more than twice the schedule "
                f"(last error: {bk.get('last_error')}"
                + (f"; {skips}" if skips else "") + ")")
        elif (last_ok is None and run
              and run["at"] - run["since"] > late):
            warnings.append(
                f"no scheduled backup has been made yet: for "
                f"{(run['at'] - run['since']) / 3600:.0f} h, more than twice "
                f"the schedule, {skips}")

    return {
        "audit": au,
        "records": rec,
        "backups": {"scheduled": settings.backup.enabled, **bk},
        "events": bus.health(),
        "mqtt": (_mqtt["publisher"].health() if _mqtt["publisher"]
                 else {"enabled": False}),
        "recorder": recorder.health(),
        "warnings": warnings,
        "checks_not_run": not_checked,
        "all_checks_ran": not not_checked,
        "stream_connected": t.get("connected", False),
        "frames": t.get("frames", 0),
        "bad_checksum": t.get("bad_checksum", 0),
        # Frames in which a reading was withheld because a number in it
        # was NaN or an infinity (fws/finite.py).
        "not_finite_frames": t.get("not_finite_frames", 0),
        "stream_error": t.get("error"),
        "stream_fresh": bool(t.get("fresh")),
        "stream_age_s": t.get("age_s"),
        # Where live status comes from: 8083 (fixed frame) or cnde (named
        # fields on TCP 20005); see docs/cnde.md.
        "telemetry_source": t.get("source", "8083"),
        # The status connection the gateway has now: its source, and its
        # number counted from 1 since the gateway started. None without
        # one. A controller that restarts cannot keep its connection, so a
        # number that has gone up is a stream that was made again.
        "status_connection": _status_connection(),
        # What became of the status connection before: the last one that
        # carried frames and ended without being asked to. Its number, why
        # it ended, how long it had lasted, and how long the stream stood
        # still until frames came again (None while none has come). None
        # while no connection was lost since the gateway started.
        "status_connection_last_loss": t.get("last_loss"),
        "telemetry_source_decision": t.get("source_decision"),
        # With robot.telemetry_source auto: why CNDE is not the source
        # while the 8083 frame stands in, and that it is asked again.
        "telemetry_source_note": t.get("source_note"),
        "cnde_refused_fields": t.get("refused_fields"),
        "cnde_bad_frames": t.get("bad_frames"),
        "frame_len": t.get("frame_len"),
        "frame_layout": t.get("layout"),
        "dropped_frames": t.get("dropped_frames"),
        "counter_step": t.get("counter_step"),
        "frame_hz": t.get("frame_hz"),
        "control_watchdog": wd,
        # The watchdog's stops that did not go through: the ones that are
        # being run again now, and what became of the others.
        "watchdog_stops": ws,
        "controller_watchdog": cw,
        # Times the event loop did not run for threshold_s or longer: while
        # it is blocked no request is handled, a stop included. A stall
        # lasted between its late_s and that plus looks_every_s.
        "event_loop_stalls": dict(_loop_stalls, threshold_s=LOOP_STALL_S,
                                  looks_every_s=LOOP_LOOK_S),
        # Connects to the RPC port the controller did not accept in time.
        # Each one used to cost a whole call timeout behind the one lock.
        "controller_connect_stalls": dict(
            driver.connect_stalls.as_dict(),
            timeout_s=settings.robot.rpc_connect_timeout_s,
            attempts=settings.robot.rpc_connect_attempts),
        # Calls that held the one controller connection long enough to make
        # every other call wait, the stop path included.
        "slow_controller_calls": dict(driver.slow_calls,
                                      threshold_s=SLOW_CALL_S),
        # Calls the controller's own server answered with an HTTP status
        # that is not 200. What each answer held is in the journal and in
        # the event driver.http_error.
        "controller_http_errors": _http_errors_told(),
        # How often the gateway itself reads the position over RPC to check
        # the status frame (0 = never). Not readable elsewhere without the
        # config file.
        "cross_check_s": settings.safety.cross_check_s,
        "status_fields_unconfirmed": unconfirmed,
        "config": settings.summary(),
    }


def _status_connection() -> dict[str, typing.Any] | None:
    """The reader's link() as health shows it. Source and number come from
    one read, so the pair is one connection even at the instant the source
    changes from the 8083 frame to CNDE."""
    link = telemetry.link()
    return None if link is None else {"source": link[0], "number": link[1]}


@app.get("/api/v1/system/version")
def version():
    try:
        v = driver.version()
    except RobotError as e:
        raise HTTPException(503, str(e)) from e
    return {"hardware": v.hardware, "software": v.software, "qnx": v.qnx}


@app.get("/api/v1/state")
def state():
    t = telemetry.snapshot()
    try:
        main, sub = driver.error_code()
    except RobotError as e:
        raise HTTPException(503, str(e)) from e
    return {
        "joints": t.get("joints"),
        "tcp": t.get("tcp"),
        "force": t.get("ft"),
        # Readings withheld because a number in them is not finite: why a
        # value above is null although its place in the frame is trusted.
        "not_finite": list(t.get("not_finite") or []),
        "error_main": main,
        "error_sub": sub,
        "stream_connected": t.get("connected", False),
        "age_s": None if not t.get("ts") else round(time.time() - t["ts"], 3),
    }


# ---------------------------------------------------------------- control


@app.middleware("http")
async def _auth_middleware(request: Request, call_next):
    """API-key auth, active only when keys are configured.

    Open paths (stop, health) are never authenticated. Gated on `configured`:
    a key file with zero usable keys 401s every request rather than disabling
    auth.
    """
    if not keys.configured:
        return await call_next(request)
    label = keys.identify(request.headers.get("X-API-Key"))
    if is_open_path(request.url.path):
        # Open paths (the stop above all) are never refused for a missing or
        # wrong key. A valid key is still named in the audit trail.
        if label is None:
            return await call_next(request)
    elif label is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "missing or invalid X-API-Key"},
            headers={"WWW-Authenticate": "X-API-Key"},
        )
    request.state.api_key_label = label
    mark = request_actor.set(label)
    try:
        return await call_next(request)
    finally:
        request_actor.reset(mark)


# Added after (therefore wrapping) the auth middleware: whether a caller holds
# a key changes nothing about what a read-only gateway will do.
@app.middleware("http")
async def _read_only_middleware(request: Request, call_next):
    """Refuse every state-changing operation when server.read_only is set.

    The rule is by verb, not by route, so a route added later cannot slip
    through an incomplete denylist. This includes POST /motion/stop: a
    gateway that can stop a program someone else started is not read-only.
    The telemetry WebSocket is unaffected -- it is not an HTTP request.
    """
    if settings.server.read_only and request.method not in (
            "GET", "HEAD", "OPTIONS"):
        return JSONResponse(
            status_code=403,
            content={"detail": (
                "this gateway is running read-only: it observes the robot "
                "and commands nothing, including stop. Use the physical "
                "E-stop for emergencies. Restart without read_only to "
                "enable commanding."
            )},
        )
    return await call_next(request)


class _WhenAsked:
    """Notes when each request arrived, for whatever it sends to the
    controller afterwards (driver.asked_now): a command is not sent when a
    stop has run since. The note goes with the request into the thread
    that runs its route, and into the threads kept for stops.

    Not for the WebSockets, which send the controller no command.

    Plain ASGI and the outermost of the three, so the time is read before
    the request has waited for anything in here.
    """

    def __init__(self, inner: typing.Any) -> None:
        self.inner = inner

    async def __call__(self, scope: typing.Any, receive: typing.Any,
                       send: typing.Any) -> None:
        if scope["type"] != "http":
            await self.inner(scope, receive, send)
            return
        with asked_now():
            await self.inner(scope, receive, send)


# Added last, therefore around the two above.
app.add_middleware(_WhenAsked)


# ------------------------------------------------------------- control lock
class AcquireRequest(FiniteModel):
    client_id: str = Field(min_length=1, max_length=120)
    domains: list[str] = Field(default_factory=lambda: ["motion"])
    ttl_s: float = Field(
        default=30.0, ge=5.0,
        description=(f"seconds before the lease lapses without a heartbeat; "
                     f"values above {MAX_TTL_S:.0f} are clamped and reported "
                     f"as ttl_clamped, not rejected"))


def _require(domain: str, token: str | None) -> None:
    """Gate a write on the control lock: 428 without a valid lease, 423 if
    another client holds it. One implementation for every route: see
    ControlLock.gate."""
    try:
        control.gate(domain, token)
    except LeaseRefused as e:
        raise HTTPException(e.status, str(e)) from e


@app.get("/api/v1/control")
def control_status():
    return {"domains": list(DOMAINS), "holders": control.holders()}


def _from(request: Request) -> str | None:
    return request.client.host if request.client else None


_refused_at: dict[tuple[str, str], float] = {}
REFUSED_EVERY_S = 10.0


def _note_refused(client_id: str, e: Conflict, address: str | None) -> None:
    """Tell the holder that someone else asked for control.

    Without this, a console left holding control blocked an agent's upload
    with 423 and nobody at the cell knew anyone was waiting. Recorded once
    per asker and domain every REFUSED_EVERY_S, so a client retrying in a
    loop does not flood the history. The holder decides; nothing is
    released here."""
    key = (client_id, e.domain)
    now = time.time()
    if now - _refused_at.get(key, 0.0) < REFUSED_EVERY_S:
        return
    _refused_at[key] = now
    audit.record("control.refused", actor=client_id, domain=e.domain,
                 holder=e.holder.client_id, address=address)


@app.post("/api/v1/control", status_code=201)
def control_acquire(req: AcquireRequest, request: Request):
    try:
        lease = control.acquire(req.client_id, req.domains, req.ttl_s)
    except Conflict as e:
        _note_refused(req.client_id, e, _from(request))
        raise HTTPException(423, {
            "message": f"'{e.domain}' is already held",
            "holder": e.holder.as_dict(),
        }) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    # Who took control, from where and for how long: without this row the
    # history shows a watchdog stop and jogs, and nothing that connects them.
    # Heartbeats are not recorded; the lapse row carries their count.
    audit.record("control.acquire", actor=lease.client_id,
                 domains=sorted(lease.domains), address=_from(request),
                 ttl_s=round(lease.expires_at - lease.acquired_at, 1))
    out = lease.as_dict(redact=False)
    if req.ttl_s > MAX_TTL_S:
        # Say so in the grant rather than refusing: a client that asked for
        # more than the cap and got a 422 was observed to carry on without a
        # token, and every later command failed quietly (2026-08-19).
        out["ttl_clamped"] = {"requested_s": req.ttl_s, "granted_s": MAX_TTL_S}
    return out


@app.post("/api/v1/control/heartbeat")
async def control_heartbeat(
        x_fws_control_token: str | None = Header(default=None),
        ttl_s: float = Query(default=30.0, allow_inf_nan=False)):
    # A coroutine, so that it is answered on the event loop and not on a
    # worker thread: a lease that is not renewed in time stops the arm, and
    # with every worker waiting for the controller this waited with them
    # (9.6 s on the simulator). It asks the controller nothing and holds
    # the lease table's lock for a few lines.
    lease = control.renew(x_fws_control_token or "", ttl_s)
    if lease is None:
        raise HTTPException(404, "no lease for that token; it may have lapsed")
    return lease.as_dict()


@app.delete("/api/v1/control", status_code=204)
def control_release(request: Request,
                    x_fws_control_token: str | None = Header(default=None)):
    lease = control.find(x_fws_control_token or "")
    if control.release(x_fws_control_token or "") and lease is not None:
        audit.record("control.release", actor=lease.client_id,
                     domains=sorted(lease.domains), address=_from(request),
                     held_s=round(time.time() - lease.acquired_at, 1),
                     renewals=lease.renewals)
    return None


@app.delete("/api/v1/control/{domain}", status_code=200)
def control_break(domain: str):
    """Force-release a lease (administrative override).

    Breaking a lease that was driving motion or a program runs the stop
    routine, exactly as if the holder had lapsed: otherwise the arm keeps
    moving with nobody supervising it, and the watchdog that would have
    stopped it has just been switched off.
    """
    if domain not in DOMAINS:
        raise HTTPException(422, f"unknown domain '{domain}'")
    broken = control.break_lock(domain)
    stop = None
    if broken is not None and set(broken.domains) & {"motion", "program"}:
        _on_lease_lapse("lease broken by an administrator", broken)
        stop = "stop routine run (see the watchdog.stop audit event)"
    return {"broken": broken.as_dict() if broken else None, "stop": stop}


@app.post("/api/v1/robot/enable")
def robot_enable(req: EnableRequest,
         x_fws_control_token: str | None = Header(default=None)):
    _require("motion", x_fws_control_token)
    if req.enable and not (req.confirm or full_access()):
        raise HTTPException(400, "enabling requires confirm=true")
    audit.record("robot.enable", enable=req.enable, mode=req.mode)
    try:
        # Enabling goes through manual on the wire (the disarming direction).
        # Callers that then expect to start a program need auto back, and
        # several did not know the enable had switched them: report the mode
        # the controller is left in, and re-apply auto when asked to.
        driver.set_mode(manual=True)
        driver.enable(req.enable)
        if req.enable and req.mode == "auto":
            driver.set_mode(manual=False)
    except RobotError as e:
        raise HTTPException(503, str(e)) from e
    return {"enabled": req.enable, "mode": driver.last_set_mode}


LIMIT_MARGIN = settings.limits.limit_margin_deg


def _limits() -> list[tuple[float, float]] | None:
    """Soft limits, read once and cached. None if unavailable."""
    global _LIMITS
    if _LIMITS is None:
        try:
            _LIMITS = driver.joint_limits()
        except RobotError:
            return None
    return _LIMITS


_LIMITS: list[tuple[float, float]] | None = None
LIMITS_RETRY_S = 5.0


@app.get("/api/v1/robot/limits")
def limits():
    lim = _limits()
    if lim is None:
        raise HTTPException(503, "soft limits unavailable")
    t = telemetry.snapshot()
    j = t.get("joints") or [None] * 6
    return {
        "limits": [{"joint": i + 1, "min": lo, "max": hi, "current": j[i],
                    "headroom_neg": None if j[i] is None else round(j[i] - lo, 3),
                    "headroom_pos": None if j[i] is None else round(hi - j[i], 3)}
                   for i, (lo, hi) in enumerate(lim)],
        "margin": LIMIT_MARGIN,
    }


@app.post("/api/v1/motion/jog")
def jog(req: JogRequest,
         x_fws_control_token: str | None = Header(default=None)):
    _require("motion", x_fws_control_token)
    _motion_guard()
    # Pre-flight against soft limits from the 8083 stream: RPC position getters
    # return error 14 while the controller is faulted.
    lim = _limits()
    joints = telemetry.snapshot().get("joints")
    if lim and joints and not full_access():
        lo, hi = lim[req.joint - 1]
        cur = joints[req.joint - 1]
        predicted = cur + (req.step if req.direction else -req.step)
        if predicted > hi - LIMIT_MARGIN or predicted < lo + LIMIT_MARGIN:
            raise HTTPException(409, (
                f"blocked: J{req.joint} would reach {predicted:.3f}deg, "
                f"outside the safe band [{lo + LIMIT_MARGIN:.1f}, "
                f"{hi - LIMIT_MARGIN:.1f}]. Currently at {cur:.3f}deg. "
                f"Jog the other way."))
    if not full_access():
        if req.step > settings.limits.jog_max_deg:
            raise HTTPException(422, f"step exceeds configured limit "
                                     f"{settings.limits.jog_max_deg} deg")
        if req.vel > settings.limits.jog_max_vel_pct:
            raise HTTPException(422, f"vel exceeds configured limit "
                                     f"{settings.limits.jog_max_vel_pct}%")
    # Zones: the whole arm, along the whole step, from one fresh frame.
    def _jog_target(start: list[float]) -> list[float]:
        target = list(start)
        target[req.joint - 1] += req.step if req.direction else -req.step
        return target

    zone_verdict = zone_guard.preflight(
        _jog_target, path="joint", what=f"a J{req.joint} jog")
    audit.record("motion.jog", joint=req.joint, direction=req.direction,
                 step=req.step, vel=req.vel)
    try:
        driver.jog(req.joint, bool(req.direction), req.step, req.vel)
    except RobotError as e:
        raise HTTPException(503, str(e)) from e
    return {"joint": req.joint, "step": req.step, "bounded": True,
            "zones": zone_verdict.as_dict() if zone_verdict else None}


class LinearJogRequest(FiniteModel):
    # Same as JogRequest: infinity is not a distance or a speed.
    axis: int = Field(ge=1, le=6, description="1-3 = X/Y/Z, 4-6 = RX/RY/RZ")
    # Same bound and reason as JogRequest.direction.
    direction: int = Field(ge=0, le=1, description="1 = positive, 0 = negative")
    # Ceilings enforced in the handler so full_access can lift them; see
    # JogRequest.
    step: float = Field(default=10.0, gt=0,
                        description="mm for axes 1-3, degrees for 4-6")
    vel: float = Field(default=10.0, gt=0)
    frame: str = Field(default="base", description="base or tool")


AXIS_NAMES = {1: "X", 2: "Y", 3: "Z", 4: "RX", 5: "RY", 6: "RZ"}


@app.post("/api/v1/motion/jog/linear")
def jog_linear(req: LinearJogRequest,
         x_fws_control_token: str | None = Header(default=None)):
    """Cartesian jog: solved backwards through IK and refused if any joint
    would exceed a soft limit."""
    _require("motion", x_fws_control_token)
    _motion_guard()
    cap = (settings.limits.jog_max_mm if req.axis <= 3
           else settings.limits.rotation_max_deg)
    if not full_access():
        if req.step > cap:
            raise HTTPException(422,
                                f"step must be <= {cap} for axis {req.axis}")
        if req.vel > settings.limits.jog_max_vel_pct:
            raise HTTPException(422, f"vel exceeds configured limit "
                                     f"{settings.limits.jog_max_vel_pct}%")

    delta = [0.0] * 6
    delta[req.axis - 1] = req.step if req.direction else -req.step
    kind = 1 if req.frame == "base" else 2      # relative, base or tool frame

    try:
        target_joints = driver.inverse_kin(delta, kind=kind, config=-1)
    except RobotError as e:
        raise HTTPException(409, (
            f"blocked: no inverse-kinematics solution for a "
            f"{delta[req.axis - 1]:+g} move on {AXIS_NAMES[req.axis]} "
            f"({req.frame} frame). The pose is unreachable or near a "
            f"singularity. Underlying: {e}")) from e

    lim = _limits()
    if lim and not full_access():
        for i, (lo, hi) in enumerate(lim):
            if not (lo + LIMIT_MARGIN <= target_joints[i] <= hi - LIMIT_MARGIN):
                raise HTTPException(409, (
                    f"blocked: moving {AXIS_NAMES[req.axis]} by "
                    f"{delta[req.axis - 1]:+g} would put J{i + 1} at "
                    f"{target_joints[i]:.2f}deg, outside its safe band "
                    f"[{lo + LIMIT_MARGIN:.1f}, {hi - LIMIT_MARGIN:.1f}]."))

    floor = settings.limits.z_floor_mm
    if floor is not None and not full_access():
        # Solve the target FORWARD rather than adding the delta to the
        # current Z: in the tool frame a Z step is not a base-frame Z step,
        # and a floor that only works in one frame is worse than none.
        try:
            predicted = driver.forward_kin(target_joints)
        except RobotError as e:
            # A configured floor that could not be checked must refuse.
            raise HTTPException(409, (
                f"blocked: a z_floor of {floor:.1f}mm is configured but the "
                f"predicted TCP height could not be computed ({e}), so the "
                f"floor could not be checked.")) from e
        if predicted[2] < floor:
            raise HTTPException(409, (
                f"blocked: moving {AXIS_NAMES[req.axis]} by "
                f"{delta[req.axis - 1]:+g} would put the TCP at Z "
                f"{predicted[2]:.1f}mm, below the configured floor "
                f"{floor:.1f}mm."))

    # Zones: the whole arm along the straight line to the solved target.
    zone_verdict = zone_guard.preflight(
        target_joints, path="linear",
        what=f"a {AXIS_NAMES[req.axis]} jog")
    audit.record("motion.jog_linear", axis=AXIS_NAMES[req.axis],
                 direction=req.direction, step=req.step, vel=req.vel,
                 frame=req.frame)
    try:
        driver.jog_linear(req.axis, bool(req.direction), req.step,
                          req.vel, req.frame)
    except RobotError as e:
        raise HTTPException(503, str(e)) from e
    return {
        "axis": AXIS_NAMES[req.axis], "frame": req.frame, "step": req.step,
        "predicted_joints": [round(j, 3) for j in target_joints],
        "zones": zone_verdict.as_dict() if zone_verdict else None,
    }


#: How long a reset waits for the controller to report the fault gone. The
#: FR20 took up to a few seconds after a force-control limit (16 Dec 2026):
#: read at once, the answer was "still faulted" and the operator pressed
#: reset again, six times.
RESET_SETTLE_S = 3.0
RESET_POLL_S = 0.2


@app.get("/api/v1/safety/heartbeat")
def heartbeat_status():
    """The heartbeat inside FWS-generated programs.

    On robot software 3.8 nothing outside the controller can stop a running
    program once the Pi or the gateway dies. With [heartbeat] enabled, the
    gateway changes a system variable every period_s, and every program FWS
    generates watches it: safe outputs off and the program ended when it
    stands still for timeout_ms. Off by default until the bench test in
    docs/heartbeat.md has passed.
    """
    hb = settings.heartbeat
    ticker = _heartbeat["ticker"]
    return {
        "enabled": hb.enabled,
        "added_to_generated_programs": heartbeat_mod.active(),
        "counter_var": hb.counter_var, "lost_var": hb.lost_var,
        "period_s": hb.period_s, "timeout_ms": hb.timeout_ms,
        "writer": ticker.as_dict() if ticker else None,
        "safe_outputs": [o.model_dump() for o in settings.safety.safe_outputs],
        "proven": False,
        "note": ("not yet bench-tested on robot software 3.8: see "
                 "docs/heartbeat.md. Programs you upload yourself do not "
                 "get it; generated ones (go-to, replay, templates, prompt "
                 "builds) do while it is enabled."),
    }


class FaultLogRequest(FiniteModel):
    reason: str = Field(min_length=3, max_length=300,
                        description="why, for the audit log")


@app.get("/api/v1/system/support-bundle",
         response_class=Response,
         responses={200: {"content": {"application/zip": {}}}})
async def support_bundle(request: Request):
    """One zip for a bug report: health, version, firmware, support,
    profile, status, faults and the controller's kept logs as this gateway
    answers them, the configuration with secrets struck out, and the last
    500 audit lines. Read-only; nothing is written to the controller."""
    from . import support_bundle as bundle
    data = settings.model_dump(mode="json")
    body = await bundle.build(app, request.headers.items(), data,
                              settings.audit_file(), _pkg_version())
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    return Response(body, media_type="application/zip", headers={
        "Content-Disposition":
            f'attachment; filename="fws-support-{stamp}.zip"'})


@app.get("/api/v1/errors/logs")
def fault_logs():
    """The controller's own log, kept for each fault: newest first, with
    the fault, its flight recording and how many notable lines it holds."""
    return {"logs": fault_evidence.list(), "fetch": fault_evidence.state()}


@app.get("/api/v1/errors/logs/{evidence_id}")
def fault_log(evidence_id: str):
    """One kept log: the lines naming a fault or an error, per log file."""
    d = fault_evidence.get(evidence_id)
    if d is None:
        raise HTTPException(404, f"no fault log {evidence_id!r}")
    return d


@app.get("/api/v1/errors/logs/{evidence_id}/archive")
def fault_log_archive(evidence_id: str):
    """The whole rblog.tar.gz as the controller sent it."""
    from fastapi.responses import FileResponse
    p = fault_evidence.archive_path(evidence_id)
    if p is None:
        raise HTTPException(404, f"no archive for {evidence_id!r}")
    return FileResponse(p, media_type="application/gzip", filename=p.name)


@app.post("/api/v1/errors/logs")
def fetch_fault_log(req: FaultLogRequest):
    """Fetch the controller log now and keep it. A read: nothing on the
    controller changes. Rate-limited, and it waits for the transfer slot."""
    out = fault_evidence.fetch_now(req.reason)
    _audit("errors.log_fetched", reason=req.reason, saved=out.get("saved"),
           id=out.get("id"), why=out.get("why"))
    if not out.get("saved"):
        raise HTTPException(503, f"controller log not fetched: {out.get('why')}")
    return out


@app.post("/api/v1/errors/reset")
def reset_errors():
    """Clear latched faults, and wait up to RESET_SETTLE_S to see the result.

    `cleared` is true once the controller reports no fault. `relatched`
    means it cleared and then came back: the cause still holds (a force
    limit still exceeded, an arm still past a soft limit), so pressing
    reset again will not help; `what_to_do` says what will. Faults the
    manual lists as not resettable say so too.
    """
    audit.record("errors.reset")
    try:
        before = driver.error_code()
        driver.reset_errors()
    except RobotError as e:
        raise HTTPException(503, str(e)) from e
    t0 = time.monotonic()
    main, sub = before
    seen_clear = False
    relatched = False
    while True:
        try:
            main, sub = driver.error_code()
        except RobotError as e:
            raise HTTPException(503, str(e)) from e
        if main == 0 and sub == 0:
            seen_clear = True
            # Hold on a moment longer: a cause that still holds latches the
            # fault again within a poll or two.
            if time.monotonic() - t0 >= 0.6:
                break
        elif seen_clear:
            relatched = True
            break
        if time.monotonic() - t0 >= RESET_SETTLE_S:
            break
        time.sleep(RESET_POLL_S)
    cleared = main == 0 and sub == 0
    _errors.update(main=main, sub=sub, ok=True, at=time.time())
    out: dict[str, typing.Any] = {
        "error_main": main, "error_sub": sub, "cleared": cleared,
        "relatched": relatched,
        "waited_s": round(time.monotonic() - t0, 2),
        "before": {"main": before[0], "sub": before[1]},
    }
    # A force-limit fault can leave FT_Control on; the reset does not
    # switch it off, so say so where the operator is looking.
    force_state.note_fault(*before)
    if force_state.may_be_on:
        out["force_control"] = force_state.as_dict(
            getattr(driver, "software", None))
    if not cleared:
        from .faults import describe_fault
        d = describe_fault(main, sub)
        out["fault"] = d
        if relatched:
            out["why"] = ("the fault cleared and came straight back: what "
                          "caused it still holds. Pressing reset again will "
                          "not help.")
        elif d.get("resettable") is False:
            out["why"] = ("the manual lists this fault as one a reset does "
                          "not clear.")
        else:
            out["why"] = (f"the controller still reported the fault after "
                          f"{RESET_SETTLE_S:g} s.")
        out["what_to_do"] = d.get("what_to_do")
    return out



# ----------------------------------------------------------------- stop path
def _confirm_standstill(window_s: float = 1.5, tol: float = 0.02,
                        hold_s: float = 0.4,
                        max_age_s: float = 0.3) -> bool | None:
    """Confirm standstill from the 8083 stream.

    Returns True (standstill seen in fresh frames), False (new frames kept
    showing motion until the window ended), or None (no fresh telemetry, or
    no new frame at all: unknown).

    Only NEW frames count. When the stream drops, the last joint values stay
    in the snapshot; comparing those with themselves used to report
    "standstill confirmed" while the gateway could see nothing at all.

    Still means: every joint stayed within `tol` degrees of where it was at
    the start of the still run, for at least `hold_s` of new frames. This
    used to compare each frame with the one before it, 0.05 degrees per
    frame: at about 10 frames a second any joint slower than 0.5 deg/s
    passed, so a slow probe descent on the FR20 (a few mm/s) read as
    "standstill confirmed" (16 Dec 2026). Measuring from an anchor catches
    a slow move however small its steps.
    """
    def fresh(snap: dict) -> bool:
        ts = snap.get("ts")
        return (bool(snap.get("connected")) and snap.get("joints") is not None
                and ts is not None and time.time() - ts <= max_age_s)

    first = telemetry.snapshot()
    if not fresh(first):
        return None
    anchor, anchor_ts = first["joints"], first["ts"]
    prev_frames = first.get("frames")
    seen_new = False
    deadline = time.monotonic() + window_s
    while time.monotonic() < deadline:
        time.sleep(0.05)
        snap = telemetry.snapshot()
        if not fresh(snap):
            return None
        if snap.get("frames") == prev_frames:
            continue                # no new frame yet; nothing learned
        seen_new = True
        prev_frames = snap.get("frames")
        cur = snap["joints"]
        if max(abs(a - b) for a, b in zip(cur, anchor, strict=True)) >= tol:
            anchor, anchor_ts = cur, snap["ts"]     # moved: start again here
            continue
        if snap["ts"] - anchor_ts >= hold_s:
            return True
    # No new frame in the whole window: the stream is connected but silent,
    # so nothing is known. False is kept for "frames arrived and showed
    # motion".
    return False if seen_new else None


def _stop_all() -> dict:
    """The full stop routine: safe outputs, ProgramStop, ImmStopJOG,
    StopMotion, runner aborts, safe outputs again. See fws/stopping.py."""
    return safe_stop(driver, settings.safety.safe_outputs, abortables,
                     signals=signal_io)


def _confirm_outputs(sent_at: float) -> dict:
    """Read the safe outputs back from frames newer than the stop's
    commands."""
    return confirm_outputs(telemetry, settings.safety.safe_outputs, sent_at)


@app.post("/api/v1/motion/stop")
async def stop():
    """Operational stop. NOT an emergency or protective stop.

    Runs the same routine as POST /safety/stop and the lease watchdog: the
    configured safe outputs (spray off) first, then the controller program,
    then jogs and program-space moves, then gateway path runners. Needs no
    key and no lease. Does not stop pendant motion. Always returns 200; read
    `ok` and `failed` for what got through, and `confirmed` for what the
    telemetry saw (null = unknown, never assumed).

    `link` says what the stop waited for on the one connection to the
    controller: `waited_s` (its calls together), `behind` (the call that
    had the connection during the longest wait, or null), `ended` (true
    when that was a read the gateway ended for this stop, false when it
    was a command the stop waited for) and `took_s` (the whole routine).

    While the routine runs, only a stop's calls are sent to the controller.
    A command that another request asked for before the routine had ended
    is not sent: that request is answered 409 with `detail.code`
    "overtaken_by_stop", and its caller sends it again if it is still
    wanted.
    """
    def now() -> dict:
        out = _stop_all()
        sent_at = time.time()   # the readback counts frames newer than this
        # Recorded AFTER the stop, unlike every other command: nothing may
        # sit between a stop request and the stop itself.
        audit.record("motion.stop", results=out["results"], ok=out["ok"],
                     link=out.get("link"))
        readback = _confirm_outputs(sent_at)
        try:
            standstill = _confirm_standstill()
        except Exception:       # a report on a stop that is sent: unknown
            standstill = None
        body = {
            "stop_requested": True,
            "ok": out["ok"],
            "failed": out["failed"],
            "results": out["results"],
            # How long the stop waited for the link to the controller, and
            # behind which call (fws/stopping.py).
            "link": out.get("link"),
            "confirmed": standstill,
            "confirmation_source": "telemetry-8083",
            # true / false / null per output and overall. null is "cannot
            # tell", never "off".
            "outputs_confirmed": readback["confirmed"],
            "outputs": readback["outputs"],
        }
        if "warning" in out:
            body["warning"] = out["warning"]
        return body

    # On a thread kept for stops, not on one of the worker threads every
    # other route shares: those can all be waiting for the link.
    return await on_a_stop_thread(now)


@app.post("/api/v1/motion/preview")
def preview(joints: list[FiniteFloat]):
    """Forward kinematics: TCP pose for a given joint configuration."""
    try:
        return {"tcp": driver.forward_kin(joints)}
    except Unsendable as e:
        raise HTTPException(422, str(e)) from e
    except RobotError as e:
        raise HTTPException(503, str(e)) from e


# GET /api/v1/sensors/force is in fws/force_api.py, with the sensor setup it
# depends on.


# ---------------------------------------------------------------- stream
def _ws_key(ws: WebSocket) -> tuple[str | None, str | None]:
    """The API key a WebSocket client presented, and the subprotocol to
    select.

    A key belongs in a header, where no access log prints it: `X-API-Key`
    from a program, or the `fws.key.<base64url>` subprotocol from a browser,
    which cannot set headers on a WebSocket. `?key=` is still read so a
    console from before this change keeps working, and its value is struck
    out of the log (fws/logsafe.py); new clients must not use it.
    """
    offered = [p.strip() for p in
               ws.headers.get("sec-websocket-protocol", "").split(",")
               if p.strip()]
    from_protocol, subprotocol = logsafe.ws_credentials(offered)
    key = (ws.headers.get("x-api-key") or from_protocol
           or ws.query_params.get("key"))
    return key, subprotocol


#: What /ws/state pushes unless asked: the 8083 push rate.
STATE_STREAM_DEFAULT_HZ = 10.0


def _stream_period_s(asked: str | None, top_hz: float) -> float:
    """The pause between two frames of /ws/state for `?hz=` as it was written.

    `?hz=N` asks for a faster push, from 1 Hz up to `top_hz`
    (server.state_stream_max_hz). What is no rate reads as the default, and
    NaN is one of those. It is named here because the clamp does not catch
    it: NaN is neither under the floor nor over the cap, so `min(max(...))`
    hands it on as it came. A pause of NaN seconds raises in the event loop
    (uvloop, and asyncio from Python 3.13), which ends the stream after its
    first frame; asyncio before 3.13 takes it and ends the pause when any
    other timer of the loop is due. An infinity has a side and is clamped
    like any number."""
    try:
        hz = float(asked or STATE_STREAM_DEFAULT_HZ)
    except ValueError:
        hz = STATE_STREAM_DEFAULT_HZ
    if math.isnan(hz):
        hz = STATE_STREAM_DEFAULT_HZ
    return 1.0 / min(max(hz, 1.0), top_hz)


@app.websocket("/ws/state")
async def ws_state(ws: WebSocket):
    # HTTP auth middleware does not run for WebSocket scopes, so enforce the key
    # here.
    key, subprotocol = _ws_key(ws)
    if keys.configured and keys.identify(key) is None:
        await ws.close(code=1008)   # policy violation
        return
    await ws.accept(subprotocol=subprotocol)
    period_s = _stream_period_s(ws.query_params.get("hz"),
                                settings.server.state_stream_max_hz)
    # The soft limits come from the controller. Reading them here, on the
    # event loop, blocked EVERY request (POST /motion/stop included) for as
    # long as the driver lock was held by another call, ten times a second
    # per open console, whenever the limits were not cached yet. A stop sent
    # during a 16 Dec 2026 probe took 2.5 s to be handled. So they are read
    # off the loop, and the stream carries None until they arrive.
    limits_task: asyncio.Task | None = None
    limits_tried = 0.0
    try:
        while True:
            if (_LIMITS is None and limits_task is None
                    and time.monotonic() - limits_tried > LIMITS_RETRY_S):
                limits_tried = time.monotonic()
                limits_task = asyncio.create_task(asyncio.to_thread(_limits))
            if limits_task is not None and limits_task.done():
                limits_task = None     # the result is in _LIMITS, or retried
            t = telemetry.snapshot()
            # Spread the snapshot rather than listing keys, so the stream cannot
            # drift into a subset of the REST view.
            await ws.send_text(json_dumps({
                **{k: v for k, v in t.items() if k != "ts"},
                "force": t.get("ft"),
                "error_main": _errors.get("main"),
                "error_sub": _errors.get("sub"),
                "limits": _LIMITS,
                # The frame's timestamp and its age at send, so a client can
                # tell a fresh frame from a stale repeat without diffing the
                # values a parked arm sends identically. None before frame one.
                "ts": t.get("ts"),
                "age_s": (None if not t.get("ts")
                          else round(time.time() - t["ts"], 3)),
            }))
            await asyncio.sleep(period_s)
    except WebSocketDisconnect:
        pass


@app.websocket("/ws/events")
async def ws_events(ws: WebSocket):
    """Edge-triggered events: commands, faults latching and clearing, the
    watchdog stopping the arm.

    /ws/state is a 10 Hz sample of what IS; this is a push of what CHANGED.
    """
    key, subprotocol = _ws_key(ws)
    if keys.configured and keys.identify(key) is None:
        await ws.close(code=1008)
        return
    topics = ws.query_params.get("topics")
    sub = bus.subscribe(topics.split(",") if topics else None)
    await ws.accept(subprotocol=subprotocol)
    try:
        while True:
            # The queue is thread-fed, so read it off the event loop: a
            # blocking get() here would stall every other request.
            event = await asyncio.to_thread(sub.get, 1.0)
            if event is None:
                # Silence and a dead socket otherwise look identical.
                await ws.send_text(json.dumps({"kind": "keepalive"}))
                continue
            await ws.send_text(json_dumps(event, default=str))
    except WebSocketDisconnect:
        pass
    finally:
        sub.close()


@app.get("/api/v1/metrics", response_class=PlainTextResponse)
def metrics():
    """Prometheus exposition of the counters FWS already keeps.

    Deliberately NOT on the always-open list: it carries live joint
    positions, and this gateway treats live state as needing a key.
    """
    caps = None
    with contextlib.suppress(Exception):
        d = capabilities.as_dict()
        caps = {k: d.get(k) for k in ("available", "absent", "unknown")}
    return PlainTextResponse(
        render_metrics(
            telemetry_snapshot=telemetry.snapshot(),
            errors=_errors,
            watchdog=control.watchdog(),
            watchdog_stops=stop_again.state(),
            audit_health=audit.health(),
            bus_health=bus.health(),
            recorder_health=recorder.health(),
            capabilities=caps,
            lock_holders=control.holders(),
            status_link=telemetry.link(),
            loop_stalls=dict(_loop_stalls),
            slow_calls=dict(driver.slow_calls),
            connect_stalls=driver.connect_stalls.as_dict(),
        ),
        media_type="text/plain; version=0.0.4; charset=utf-8")


@app.get("/api/v1/events/stream")
async def events_stream(topics: str | None = None):
    """The same events as Server-Sent Events, for anything that would rather
    not hold a WebSocket open (curl, a shell script, an EventSource)."""
    from fastapi.responses import StreamingResponse

    sub = bus.subscribe(topics.split(",") if topics else None)

    async def gen():
        try:
            yield ": FWS event stream\n\n"
            while True:
                event = await asyncio.to_thread(sub.get, 1.0)
                if event is None:
                    yield ": keepalive\n\n"
                    continue
                yield (f"event: {event['kind']}\n"
                       f"data: {json_dumps(event, default=str)}\n\n")
        finally:
            sub.close()

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


# Routers resolve driver and settings at call time, so create_app() can rebind
# them without re-registering routes.
app.include_router(build_router(lambda: driver, lambda: settings))
_audit = lambda action, **kw: audit.record(action, **kw)   # noqa: E731
app.include_router(build_control_api(
    lambda: driver, lambda: settings, lambda: capabilities,
    lambda: control, _audit, lambda: abortables,
    lambda: telemetry, lambda sent_at: _confirm_outputs(sent_at),
    get_signals=lambda: signal_io,
    get_global_speed=lambda: global_speed,
))
_status_router = build_status_api(
    lambda: driver, lambda: telemetry, lambda: settings, lambda: control,
    _audit)
app.include_router(_status_router)
app.include_router(build_safety_settings_api(
    lambda: driver, lambda **kw: _status_router.read_watchdog(**kw)))
app.include_router(build_programs_api(
    lambda: driver, lambda: settings, lambda: capabilities,
    lambda: control, _audit, lambda: _motion_guard(),
    lambda: zone_guard,
    get_start_notices=lambda: start_notices,
))
app.include_router(build_force_api(
    lambda: driver, lambda: telemetry, lambda: control, _audit,
    get_records=lambda: records,
    get_force_state=lambda: force_state,
    get_data_dir=lambda: settings.server.data_dir,
    get_torque_comparison=lambda: _torque_comparison(),
))
# The Lua check is for the robot software of the controller in use. The
# driver remembers what it reported; reading that sends nothing.
lua_api.controller_software = lambda: getattr(driver, "software", None)
app.include_router(lua_router)
app.include_router(build_profile_api(lambda: driver, lambda: telemetry))
app.include_router(build_updates_api(
    lambda: driver, lambda: settings, lambda: control, _audit,
    lambda: telemetry))
app.include_router(build_powerup_api(lambda: driver))
# Sanding: hardware profile, recipes, coverage, disc life and the sander's
# own output. The page is static and holds no key, so it loads without one;
# every number on it comes from the API above.
app.include_router(build_sanding_api(
    lambda: driver, lambda: telemetry, lambda: settings, lambda: sanding,
    lambda: control, _audit, get_poses=lambda: poses,
    get_signals=lambda: signal_io,
))
register_open_path(SANDING_UI_PATH)
app.include_router(build_push_setting_api(
    lambda: push_setting, lambda: control, _audit))
# Generic invoker and controller file manager. fws/invoke.py owns the gating
# matrix; TYPED_ROUTE_OWNED keeps bounded commands reachable only via the typed
# routes.
app.include_router(build_invoke_api(
    lambda: driver, lambda: control, _audit,
))
app.include_router(build_files_api(
    lambda: driver, lambda: settings, lambda: control, _audit,
))
app.include_router(build_system_api(
    lambda: driver, lambda: settings, lambda: control, _audit,
))
app.include_router(build_backup_api(
    lambda: driver, lambda: settings, lambda: control, _audit,
))
# Named poses, stored by the gateway. Not the controller's point tables --
# this firmware cannot write one named point into a table.
# The measured kinematic model, as URDF. No URDF matched to this firmware
# is published anywhere, and the vendor's is measurably worse.
app.include_router(build_model_api(lambda: driver))
# The gripper: bounded arguments over a documented-but-unmeasured wire
# call, gated on the capability probe so a command to a gripper that is
# not fitted refuses instead of silently doing nothing.
app.include_router(build_gripper_api(
    lambda: driver, lambda: capabilities, lambda: control, _audit,
    lambda: gripper,
))
# Named signals: the cell's inputs and outputs by what they mean, on the
# controller or on a Modbus device, with writes by name only.
app.include_router(build_io_api(
    lambda: signal_io, lambda: gripper, lambda: control, _audit,
    lambda: settings,
))
# Absolute moves. Off unless features.enable_movel is set: the wire
# layout once produced an unintended ~300 mm motion on this firmware.
app.include_router(build_move_api(
    lambda: driver, lambda: settings, _limits, lambda: LIMIT_MARGIN,
    lambda: control, _audit, lambda: _motion_guard(),
    lambda: zone_guard,
))
# Telemetry recordings, and the dump taken automatically on a fault.
app.include_router(build_recorder_api(lambda: recorder, _audit))
app.include_router(build_firmware_api(
    lambda: driver, lambda: telemetry, lambda: capabilities))
# Kept, hashed backups and the approved restore.
app.include_router(build_snapshots_api(
    lambda: driver, lambda: settings, lambda: control, lambda: snapshots,
    _audit,
))
# The durable alarm and command history.
app.include_router(build_records_api(lambda: records, lambda: recorder))
app.include_router(build_poses_api(
    lambda: driver, lambda: telemetry, lambda: poses, lambda: control, _audit,
))
# Program templates: a form in, a checked Lua program out. Building sends
# no motion; deploying uploads under the program lease and never runs.
app.include_router(build_templates_api(
    lambda: driver, lambda: settings, lambda: poses, lambda: control, _audit,
))
# Tool, work-frame and payload setup, saved to the cell model: the one file
# per robot that the console, the preview and a planner all read.
app.include_router(build_setup_api(
    lambda: driver, lambda: telemetry, lambda: capabilities, lambda: cell,
    lambda: control, _audit, get_records=lambda: records,
    get_signal_io=lambda: signal_io,
))
# Teaching and the release flow: waypoint sequences, free-drive, go to a
# pose, the per-version release record that /execution/run consults, and
# names for inputs and outputs.
app.include_router(build_teach_api(
    lambda: driver, lambda: telemetry, lambda: poses, lambda: settings,
    lambda: control, _audit, _limits, lambda: LIMIT_MARGIN,
    lambda: zone_guard, lambda: signals,
))
# Hand-guide mode: a person moves the arm by hand. Entering is guarded,
# leaving never is, and every stop leaves it.
app.include_router(build_handguide_api(
    lambda: handguide, lambda: driver, lambda: telemetry, lambda: poses,
    lambda: settings, lambda: control, _audit,
))
# Hand-guided paths: record what the hand did, and play it back.
app.include_router(build_pathrecord_api(
    lambda: path_recorder, lambda: path_store, lambda: handguide,
    lambda: driver, lambda: telemetry, lambda: poses, lambda: settings,
    lambda: control, _audit, _limits, lambda: LIMIT_MARGIN,
    lambda: zone_guard, get_global_speed=lambda: global_speed,
))
app.include_router(build_release_api(
    lambda: driver, lambda: settings, lambda: control, _audit,
))
# Programs from a prompt. A local model answers with template values or a
# plan; the template engine above judges it and writes the Lua. This router
# carries the answer there, keeps the draft, and uploads on request.
# `prompt_builder` replaces the engine in tests.
prompt_builder = None


def _prompt_deployed(name: str, digest: str, draft_id: str,
                     key: str | None) -> None:
    """Every upload from the prompt route is marked as generated in the
    release record, whoever wrote the answer: such a version needs every
    check and an approval by another key before /execution/run starts it,
    whatever release_mode says (fws/release.py)."""
    release_mod.register_origin(settings.server.data_dir, name, digest,
                                origin="generated", ref=draft_id, key=key)


app.include_router(build_prompt_api(
    lambda: driver, lambda: settings, lambda: control, lambda: poses, _audit,
    lambda: prompt_builder or TemplateBuilder(driver, settings, poses),
    _prompt_deployed,
))
# Keep-out and keep-in zones: edited here, enforced inside the motion routes.
app.include_router(build_zones_api(
    lambda: zone_guard, lambda: settings, lambda: driver, lambda: control,
    _audit,
))
# Controller QNX base services (FTP/telnet/qconn/8060). Each route is dark
# unless its feature flag is on; privileged ones require auth (enforced at
# startup by config.check_safe_to_start).
app.include_router(build_services_api(
    lambda: settings, lambda: control, _audit, lambda: driver,
))


@app.get("/api/v1/events")
def events(limit: int = 100, action: str | None = None):
    """Audit trail of commands and state changes."""
    return {"count": len(audit), "events": audit.recent(limit, action)}


@app.get("/")
def index():
    """Service descriptor.

    FWS is an API-only gateway and ships no user interface. This root exists
    so a bare GET / discovers the API rather than returning 404.
    """
    return {
        "service": "fws",
        "description": "REST + WebSocket gateway for Fairino collaborative robots",
        "api": "/api/v1",
        "docs": "/docs",
        "openapi": "/openapi.json",
        "websocket": "/ws/state",
        "read_only": settings.server.read_only,
        "full_access": settings.features.full_access,
    }
