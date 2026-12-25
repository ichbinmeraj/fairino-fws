"""The gateway a browser test drives is the gateway that ships.

The test run has settings of its own for FWS (tests/conftest.py): a write
needs no lease, and site state goes to the run's scratch folder. A gateway
started from a test inherits them unless it is told otherwise. Then the
console is never tested against the rule its users meet: a page that writes
without holding control is refused on a cell and goes through here. And the
points one test file teaches are on disk for the next file's gateway, and
for the in-process tests of the same worker.

So every browser test starts its gateway through `start_gateway`
(tests/conftest.py), which leaves the run's settings out.

And the address a test is given is its own gateway's. The starter picks a
free port and hands it to a new process, and for the second or so that
process takes to listen, any other program can take the port: with tests
running side by side, another test's listener does now and then. A starter
that takes "something answers on the port" for "the gateway is up" then
hands out another program's address, while the gateway it started ends
with "address already in use" and nobody reads that. So the starter goes
by what its own process says, starts again on another port when the port
was taken, and says what the gateway said when it does not come up or does
not last.

No browser is needed for any of these.
"""
from __future__ import annotations

import contextlib
import json
import pathlib
import socket
import sys
import time
import types
import urllib.error
import urllib.request

import pytest

HERE = pathlib.Path(__file__).parent
SIMULATOR = [sys.executable, "-m", "fws_console.cli", "--simulator"]
POINT = {"joints": [0.0, -90.0, 90.0, -90.0, -90.0, 0.0],
         "tcp": [500.0, 100.0, 300.0, 180.0, 0.0, 90.0],
         "tool": 1, "wobj": 0, "overwrite": True}


def _call(base, method, path, body=None, token=None):
    req = urllib.request.Request(
        base + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"content-type": "application/json",
                 **({"X-FWS-Control-Token": token} if token else {})})
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


@pytest.fixture(scope="module")
def started(tmp_path_factory, start_gateway):
    """A gateway started while the run's settings say: no lease is needed,
    and keep your files over there."""
    own = tmp_path_factory.mktemp("gateway")
    runs = tmp_path_factory.mktemp("the-runs-folder")
    with contextlib.ExitStack() as stack:
        with pytest.MonkeyPatch.context() as run:
            run.setenv("FWS_SAFETY__REQUIRE_LEASE_FOR_WRITES", "false")
            run.setenv("FWS_SERVER__DATA_DIR", str(runs))
            url = stack.enter_context(start_gateway(SIMULATOR, own))
        yield types.SimpleNamespace(url=url, own=own, runs=runs)


def test_a_write_without_control_is_refused_as_it_is_on_a_cell(started):
    with pytest.raises(urllib.error.HTTPError) as refused:
        _call(started.url, "PUT", "/api/v1/poses/written_without_control",
              POINT)
    assert refused.value.code == 428


def test_what_it_keeps_is_in_its_own_folder(started):
    token = _call(started.url, "POST", "/api/v1/control",
                  {"domains": ["config"], "client_id": "test-folder"})["token"]
    try:
        _call(started.url, "PUT", "/api/v1/poses/kept_here", POINT, token)
    finally:
        _call(started.url, "DELETE", "/api/v1/control", token=token)
    assert "kept_here" in (started.own / "poses.json").read_text("utf-8")
    assert list(started.runs.iterdir()) == []


def test_no_browser_test_starts_a_gateway_any_other_way():
    """One place decides how these gateways start. A test file that runs
    its own process is a gateway with the run's settings again."""
    starts = "subprocess." + "Popen"       # written so, or this file has it
    assert sorted(f.name for f in HERE.glob("test_*.py")
                  if starts in f.read_text("utf-8")) == []


# --- the gateway is the starter's own ----------------------------------------

def _starter_globals(start_gateway):
    """The module the starter lives in, to stand in for its port choice."""
    return start_gateway.__wrapped__.__globals__


def test_a_port_another_program_took_is_not_handed_out(
        tmp_path, start_gateway, monkeypatch):
    """Another program gets the port between the starter choosing it and
    the gateway asking for it. The gateway cannot have it; the address
    that comes back must not be the other program's."""
    g = _starter_globals(start_gateway)
    free_port = g["_free_port"]
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        taken = other.getsockname()[1]
        ports = iter([taken])
        monkeypatch.setitem(g, "_free_port",
                            lambda: next(ports, None) or free_port())
        with start_gateway(SIMULATOR, tmp_path) as url:
            assert url != f"http://127.0.0.1:{taken}"
            assert "telemetry_source" in _call(
                url, "GET", "/api/v1/system/health")


def test_a_gateway_that_ends_at_once_is_reported_with_what_it_said(
        tmp_path, start_gateway):
    """Not thirty seconds of waiting and then "did not start"."""
    ends = [sys.executable, "-c",
            "import sys; print('no such arm: fr99'); sys.exit(7)"]
    began = time.monotonic()
    with pytest.raises(pytest.fail.Exception) as failed, \
            start_gateway(ends, tmp_path):
        pass
    assert time.monotonic() - began < 10
    assert "no such arm: fr99" in str(failed.value)
    assert "exit code 7" in str(failed.value)


def test_a_gateway_that_never_comes_up_is_reported_with_what_it_said(
        tmp_path, start_gateway, monkeypatch):
    monkeypatch.setitem(_starter_globals(start_gateway), "_START_S", 1.5)
    hangs = [sys.executable, "-c",
             "import time; print('still thinking', flush=True); "
             "time.sleep(60)"]
    with pytest.raises(pytest.fail.Exception) as failed, \
            start_gateway(hangs, tmp_path):
        pass
    assert "still thinking" in str(failed.value)
    assert "did not say it is running" in str(failed.value)


#: A stand-in for a gateway: it takes the port it is given, says what a
#: gateway says once it has one, and serves nothing.
_STAND_IN = """
import socket, sys, time
port = int(sys.argv[sys.argv.index("--port") + 1])
s = socket.socket(); s.bind(("127.0.0.1", port)); s.listen()
print("INFO:     Uvicorn running on "
      f"http://127.0.0.1:{port} (Press CTRL+C to quit)", flush=True)
"""
#: One that ends by itself half a second later, and one that stays.
_ENDS_BY_ITSELF = _STAND_IN + """
time.sleep(0.5)
print("something went wrong in here", flush=True)
sys.exit(4)
"""
_STAYS = _STAND_IN + "time.sleep(60)\n"


def test_a_gateway_that_ends_while_its_tests_run_is_reported(
        tmp_path, start_gateway):
    """The tests of such a gateway fail on "connection refused", which says
    nothing about why. The starter says what the gateway said."""
    with pytest.raises(pytest.fail.Exception) as failed, \
            start_gateway([sys.executable, "-c", _ENDS_BY_ITSELF], tmp_path):
        time.sleep(1.5)
    assert "ended by itself" in str(failed.value)
    assert "exit code 4" in str(failed.value)
    assert "something went wrong in here" in str(failed.value)


def test_what_its_gateway_said_comes_with_a_failure_inside(
        tmp_path, start_gateway):
    """A page that cannot be opened because the gateway has ended: the
    failure that comes out says so, and keeps the one it came from."""
    with pytest.raises(pytest.fail.Exception) as failed, \
            start_gateway([sys.executable, "-c", _ENDS_BY_ITSELF], tmp_path):
        time.sleep(1.5)
        raise ConnectionRefusedError("net::ERR_CONNECTION_REFUSED")
    assert "ended by itself" in str(failed.value)
    assert "something went wrong in here" in str(failed.value)
    assert isinstance(failed.value.__cause__, ConnectionRefusedError)


def test_a_failure_inside_is_left_alone_while_the_gateway_runs(
        tmp_path, start_gateway):
    with pytest.raises(LookupError, match="the test's own"), \
            start_gateway([sys.executable, "-c", _STAYS], tmp_path):
        raise LookupError("the test's own failure")


def test_only_a_taken_port_is_a_reason_to_start_again(tmp_path, start_gateway):
    """A gateway that falls over at its start for any other reason is a
    finding. Starting it again until it stays would hide it."""
    falls_over_once = _STAND_IN.replace("import socket, sys, time", """
import pathlib, socket, sys, time
if not pathlib.Path("started-before").exists():
    pathlib.Path("started-before").write_text("yes")
    print("fell over at the first start", flush=True)
    sys.exit(5)
""") + "time.sleep(60)\n"
    with pytest.raises(pytest.fail.Exception) as failed, \
            start_gateway([sys.executable, "-c", falls_over_once], tmp_path):
        pass
    assert "fell over at the first start" in str(failed.value)
    assert "exit code 5" in str(failed.value)


def test_a_port_that_is_taken_every_time_ends_the_trying(
        tmp_path, start_gateway):
    never_gets_it = """
import pathlib, sys
with open("starts", "a") as f:
    f.write("one\\n")
print("ERROR:    [Errno 98] error while attempting to bind on address "
      "('127.0.0.1', 1): address already in use", flush=True)
sys.exit(3)
"""
    with pytest.raises(pytest.fail.Exception) as failed, \
            start_gateway([sys.executable, "-c", never_gets_it], tmp_path):
        pass
    assert (tmp_path / "starts").read_text().count("one") == 3
    assert "address already in use" in str(failed.value)


def test_a_gateway_that_lasts_is_ended_without_a_word(tmp_path, start_gateway):
    with start_gateway(SIMULATOR, tmp_path) as url:
        assert "telemetry_source" in _call(
            url, "GET", "/api/v1/system/health")
