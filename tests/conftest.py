"""Shared fixtures."""
from __future__ import annotations

import contextlib
import gc
import os
import pathlib
import socket
import subprocess
import tempfile
import time
import typing

import pytest

# The shipping default is require_lease_for_writes = true: every write needs a
# lease. Most of this suite predates that and tests other behaviour (wire
# arguments, file routing, confirmations) by writing without one. Run those
# with the old rule rather than rewrite several hundred calls in the same
# change; tests/test_lease_required.py covers the new default explicitly by
# passing safety.require_lease_for_writes=True. Set before fws.app is imported,
# because the app loads its settings at import.
os.environ.setdefault("FWS_SAFETY__REQUIRE_LEASE_FOR_WRITES", "false")

# Site state (taught poses, the evidence about the status frame) goes to a
# scratch directory, not the checkout, and the evidence is wiped before every
# test: a field confirmed by one test must not arrive already trusted in the
# next.
# One per pytest-xdist worker: workers inherit the parent's environment, and
# state kept on disk (force_control.json, the trust file) written by one
# worker's test must not reach a test running on another.
_WORKER = os.environ.get("PYTEST_XDIST_WORKER")
if _WORKER or "FWS_SERVER__DATA_DIR" not in os.environ:
    os.environ["FWS_SERVER__DATA_DIR"] = tempfile.mkdtemp(
        prefix=f"fws-tests-{_WORKER or 'main'}-")

from fws.driver import RobotDriver  # noqa: E402 (data dir first)
from fws.telemetry import Telemetry  # noqa: E402
from fws.testing import FakeController  # noqa: E402


def pytest_addoption(parser):
    parser.addoption("--hardware", action="store_true", default=False,
                     help="run tests against a real robot (read-only)")
    parser.addoption("--hardware-motion", action="store_true", default=False,
                     help="run tests that MOVE a real robot")


def pytest_collection_modifyitems(config, items):
    """Gate hardware and motion tests behind opt-in flags."""
    import os

    skip_hw = pytest.mark.skip(reason="needs --hardware")
    skip_motion = pytest.mark.skip(
        reason="needs --hardware-motion, FWS_CELL_IS_CLEAR=1, and no CI env")
    for item in items:
        if "hardware_motion" in item.keywords:
            allowed = (config.getoption("--hardware-motion")
                       and os.environ.get("FWS_CELL_IS_CLEAR") == "1"
                       and not os.environ.get("CI"))
            if not allowed:
                item.add_marker(skip_motion)
        elif "hardware" in item.keywords and not config.getoption("--hardware"):
            item.add_marker(skip_hw)


@pytest.fixture(autouse=True)
def _no_stored_evidence():
    for d in (pathlib.Path(os.environ["FWS_SERVER__DATA_DIR"]),
              pathlib.Path(".")):
        (d / "telemetry_trust.json").unlink(missing_ok=True)
        (d / "force_control.json").unlink(missing_ok=True)
        (d / "force_zero.json").unlink(missing_ok=True)
    yield


@pytest.fixture(autouse=True)
def _no_state_left_by_the_last_test():
    """The gateway is one module-level app, so what a test leaves in it is
    still there when the next test starts, and which test suffers depends on
    the order they run in. Two things were leaking:

    - a control lease taken and not released, which refuses the next test's
      writes with 428;
    - the audit trail in memory and its sink's failure count: the next test
      reads the last one's events as its own, and health reports its healthy
      trail as not durable.

    A third would: a notice left on the start of a program
    (fws/start_notice.py), which refuses the next test's start with 409.
    And a fourth: the requests of the last test, which the next one would
    read as its own in GET /system/clients (fws/clients_seen.py).

    And a fifth: the link to a sander on the network, which a gateway
    closes when it shuts down. A test that never runs the gateway's start
    and shutdown leaves the link open, and the thread that reads its feed
    goes on trying the address of a box that is gone. Whatever answers
    there later, the box of another test for one, would be written into
    that test's log and onto its event bus as a feed that is back.

    Start every test with nobody in control, an empty, unfailed trail, no
    notice on any program, nobody seen asking and no link to a sander.
    """
    import sys

    def clear():
        app_mod = sys.modules.get("fws.app")
        if app_mod is not None:
            with app_mod.control._lock:
                app_mod.control._leases.clear()
            with app_mod.audit._lock:
                app_mod.audit._events.clear()
            app_mod.audit.sink_errors = 0
            app_mod.audit.sink_last_error = None
            with app_mod.start_notices._lock:
                app_mod.start_notices._items.clear()
            app_mod.seen_clients.begin()
            app_mod.sanding_routes.close_link()

    clear()
    yield
    clear()


@pytest.fixture
def no_collection():
    """Python's garbage collector does not start by itself while a test
    counts the pauses of an event loop.

    A full collection keeps the interpreter for as long as it runs, and
    with it every event loop in the process: to the gateway's watch that
    is a stall like any other. In a process that runs this suite the heap
    is large. Over one run on four workers (Python 3.13, 25 Dec 2026) 36
    collections took 50 ms or more, all of them full ones: 0.07 to 0.34 s,
    ten of them 0.23 s or more, on whichever thread happened to allocate,
    the one that builds the API description among them. The watch counts
    0.25 s between two looks. A test that says "no stall was counted"
    failed once in two such runs; in the run that recorded them the watch
    counted two stalls in tests that block nothing, each at the same
    instant as a full collection of 0.24 and 0.23 s.

    That is this process, with some six thousand tests in it. A gateway
    started against the simulator held about 130 000 objects, and a full
    collection took it 0.05 to 0.06 s on the same machine. What one costs a
    gateway on a robot's computer is not measured.

    What was garbage before stays until the test is over.
    """
    with collector_off():
        yield


@contextlib.contextmanager
def collector_off():
    """The switch behind `no_collection`. It is one for the whole process,
    so it is put back as it was, whatever the test did."""
    was_on = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_on:
            gc.enable()


@pytest.fixture
def fake():
    with FakeController(jog_start_latency_s=0.05,
                        transfer_port_delay_s=0.05) as controller:
        time.sleep(0.15)
        yield controller


@pytest.fixture
def asked(fake, monkeypatch):
    """Every command the simulator is asked for from here on, in order,
    known to it or not. `fake.calls` holds only what the simulator records
    for a test to read, and that leaves out most reads: "this was not sent"
    said of one of those would pass whatever was sent."""
    names: list[str] = []
    inner = fake._rpc._dispatch

    def dispatch(method, params):
        names.append(method)
        return inner(method, params)

    monkeypatch.setattr(fake._rpc, "_dispatch", dispatch)
    return names


@pytest.fixture
def code_lines():
    """The lines of a program that are code, without what follows `--` on
    them. A line is what str.splitlines calls one: \\n and \\r, which end a
    line for Lua, and the eight other characters that end one for the
    gateway's own readers of a program (the heartbeat that is added to it,
    the lint). So a line that text brought into a program shows here,
    whichever reader would have met it."""
    def read(source: str) -> list[str]:
        out = []
        for line in source.splitlines():
            code = line.split("--", 1)[0].strip()
            if code:
                out.append(code)
        return out

    return read


#: The Lua interpreters a program is put to. lupa carries the reference
#: implementation of each.
LUA_VERSIONS = ("lua51", "lua52", "lua53", "lua54", "luajit21")


class LuaRan:
    """What a program did when real Lua ran it: every call of a recorded
    function, as (name, arguments), in the order Lua made them, and the
    error that ended it, if one did."""

    def __init__(self, calls: list, error: str | None) -> None:
        self.calls = calls
        self.error = error

    def poses(self, at: int = 6) -> list[tuple[str, tuple]]:
        """The recorded calls as (name, the six numbers of the pose), for
        those that carry one at argument `at`."""
        return [(name, tuple(float(v) for v in args[at:at + 6]))
                for name, args in self.calls
                if len(args) >= at + 6
                and all(isinstance(v, int | float) for v in args[at:at + 6])]


@pytest.fixture(params=LUA_VERSIONS)
def lua(request):
    """Real Lua as the referee of what a program runs.

    `lua(source, record=names, quiet=names)` runs the program in a fresh
    interpreter of one Lua version (the test runs once for each) and
    returns a LuaRan. Every name in `record` is a function that writes down
    its call and does nothing else; every name in `quiet` is a function that
    does nothing. They are Lua functions, so `type(MoveL)` says "function",
    as it does on a controller that has MoveL. The program cannot reach
    Python.

    This is Lua as its authors ship it. Which Lua a controller runs is not
    documented, so what is proven here is proven of Lua, not of a robot.
    """
    module = pytest.importorskip(f"lupa.{request.param}")

    def run(source: str, record=(), quiet=()) -> LuaRan:
        runtime = module.LuaRuntime(register_eval=False,
                                    register_builtins=False)
        calls: list = []

        def note(name, *args):
            calls.append((name, args))

        make = runtime.eval(
            "function(note) return function(name) return function(...) "
            "note(name, ...) end end end")(note)
        names = runtime.globals()
        for name in record:
            names[name] = make(name)
        nothing = runtime.eval("function() end")
        for name in quiet:
            names[name] = nothing
        try:
            runtime.execute(source)
        except Exception as e:       # whatever Lua raises
            return LuaRan(calls, str(e))
        return LuaRan(calls, None)

    run.version = request.param
    return run


@pytest.fixture
def driver(fake):
    return RobotDriver(fake.host, timeout=3.0, port=fake.rpc_port,
                       upload_port=fake.upload_port,
                       download_port=fake.download_port)


@pytest.fixture
def telemetry(fake):
    stream = Telemetry(fake.host, port=fake.stream_port)
    stream.start()
    deadline = time.time() + 3.0
    while time.time() < deadline and not stream.snapshot().get("joints"):
        time.sleep(0.02)
    yield stream
    stream.close()


@pytest.fixture(autouse=True)
def _no_controller_software_between_tests():
    """fws.faults.CURRENT_SOFTWARE is set by a running app's fault poller;
    a test must not inherit the last app's firmware."""
    from fws import faults
    faults.CURRENT_SOFTWARE = None
    yield
    faults.CURRENT_SOFTWARE = None


def _as_installed() -> dict[str, str]:
    """The environment without the test run's own settings for FWS."""
    return {k: v for k, v in os.environ.items() if not k.startswith("FWS_")}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


#: How long a gateway has to come up, and how often one is started when the
#: port it was given turned out to be taken.
_START_S = 30.0
_STARTS = 3
#: What a gateway says once it has its port (uvicorn's line), and what it
#: says when another program holds that port (asyncio's wording).
_RUNNING = "Uvicorn running on http://127.0.0.1:{port} "
_PORT_TAKEN = "error while attempting to bind on address"


def _tail(said: str, lines: int = 25) -> str:
    return "\n".join(said.splitlines()[-lines:]) or "(nothing)"


def _came_up(proc, log: pathlib.Path, port: int) -> tuple[bool, str]:
    """Whether the process said it is running on the port, and all it said.

    Its own word, and not an answer on the port: between `_free_port()`
    and the process asking for the port, about a second passes, and
    another program can take the port meanwhile. Then something answers
    there that is not this gateway."""
    running = _RUNNING.format(port=port)
    deadline = time.monotonic() + _START_S
    while True:
        # Asked before its words are read, so that the last of them are in.
        ended = proc.poll() is not None
        said = log.read_text("utf-8", errors="replace")
        if running in said:
            return True, said
        if ended or time.monotonic() > deadline:
            return False, said
        time.sleep(0.1)


def _ended_by_itself(proc, log: pathlib.Path) -> str:
    return ("the gateway ended by itself while its tests ran (exit code "
            f"{proc.returncode}). It said:\n"
            + _tail(log.read_text("utf-8", errors="replace")))


class _Address(str):
    """Where a started gateway answers, as text: `f"{url}/api/v1/state"`.

    `said()` is everything its process has written so far, for a test of
    what a gateway writes to its log."""

    said: typing.Callable[[], str]


@contextlib.contextmanager
def _started(command, folder):
    with tempfile.TemporaryDirectory(prefix="fws-test-gateway-") as kept:
        for attempt in range(1, _STARTS + 1):
            port = _free_port()
            log = pathlib.Path(kept) / f"said-{attempt}.txt"
            with log.open("ab") as out:
                proc = subprocess.Popen(
                    [*command, "--port", str(port)], cwd=folder,
                    env=_as_installed(), stdout=out, stderr=subprocess.STDOUT)
            try:
                up, said = _came_up(proc, log, port)
                if up:
                    url = _Address(f"http://127.0.0.1:{port}")
                    url.said = lambda log=log: log.read_text(
                        "utf-8", errors="replace")
                    try:
                        yield url
                    except Exception as inside:
                        # A failure in there is the test's own, unless the
                        # gateway is gone: then that is what to read first.
                        if proc.poll() is None:
                            raise
                        raise pytest.fail.Exception(
                            _ended_by_itself(proc, log)) from inside
                    if proc.poll() is not None:
                        pytest.fail(_ended_by_itself(proc, log))
                    return
                if proc.poll() is None:
                    pytest.fail(
                        f"the gateway did not say it is running within "
                        f"{_START_S:g} s. It said:\n{_tail(said)}")
                if _PORT_TAKEN not in said or attempt == _STARTS:
                    pytest.fail(
                        "the gateway ended before its tests began (exit "
                        f"code {proc.returncode}). It said:\n{_tail(said)}")
                # Another program took the port first: once more, elsewhere.
            finally:
                proc.terminate()
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    proc.kill()


@pytest.fixture(scope="session")
def start_gateway():
    """How a browser test starts its gateway: as a person who installed the
    package starts it.

    `with start_gateway(command, folder) as url:` runs `command --port N` in
    `folder` until the block ends, and yields the address once that process
    says it is running on it. `url.said()` is what the process has written
    up to then. A port another program took first is not
    handed out: the gateway is started again on another one. A gateway
    that does not come up, or ends while the block runs, fails the test
    with what it said.

    This run has settings of its own for FWS (the top of this file): a write
    needs no lease, and site state goes to the run's scratch folder. A
    process started from a test inherits them. A gateway that did was not
    the gateway that ships: a page could write without holding control and
    no test saw the refusal, and what one test file taught was on disk for
    the next file's gateway and for the in-process tests of the same worker.
    So every FWS_* variable is left out, and the gateway keeps its files in
    the folder it is started in. tests/console/browser/
    test_gateway_as_installed.py holds the starter to all of that, and to
    being the only one the browser tests use.
    """
    return _started
