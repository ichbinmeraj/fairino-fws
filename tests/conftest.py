"""Shared fixtures."""
from __future__ import annotations

import os
import pathlib
import tempfile
import time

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

    Start every test with nobody in control and an empty, unfailed trail.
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

    clear()
    yield
    clear()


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
