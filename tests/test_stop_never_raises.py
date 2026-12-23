"""The stop routine runs every step, whatever a step raises.

fws/stopping.py says so: "Every step runs even if an earlier one fails", and
safe_stop "never raises". Both held for what the driver raises about a
controller that refuses or cannot be reached (RobotError, OSError). Anything
else ended the routine at the step that raised it:

- a safe value that cannot be turned into an output state: NaN where 0 or 1
  belongs raises ValueError in int();
- an answer that cannot be read: http.client.IncompleteRead when the
  controller hangs up inside its answer, an XML parse error, an HTTP status
  that is not 200. The driver passes those on as they are.

The safe outputs are the first step. With a bad one nothing was stopped at
all, POST /motion/stop answered 500, and the lease watchdog stopped nothing.
"""
from __future__ import annotations

import http.client
import math
import threading
import types
import xml.parsers.expat
import xmlrpc.client

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import stopping

OUTPUTS = [{"kind": "digital", "index": 3, "safe_value": 0, "name": "gun"},
           {"kind": "digital", "index": 4, "safe_value": 0, "name": "lamp"}]

#: What reading an answer can raise that is neither RobotError nor OSError.
UNREADABLE = {
    "the answer is cut short": http.client.IncompleteRead(b"<?xml"),
    "the answer is not XML": xml.parsers.expat.ExpatError("no element found"),
    "the answer is HTTP 500": xmlrpc.client.ProtocolError(
        "controller/RPC2", 500, "Internal Server Error", {}),
    "anything else": RuntimeError("not foreseen"),
}

MOTION = ("ProgramStop", "ImmStopJOG", "StopMotion")


def _settings(fake, **extra):
    return config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        **extra,
    })


@pytest.fixture
def client(fake):
    app_mod.create_app(_settings(fake, **{"safety.safe_outputs": OUTPUTS}))
    app_mod.control._leases.clear()
    fake.state.program_state = 2          # a program is running
    with TestClient(app_mod.app) as c:
        yield c


def _names(fake) -> list[str]:
    return [name for name, _ in fake.calls]


def _answers_badly(monkeypatch, method: str, error: Exception) -> list[str]:
    """From now on `method` reaches the controller, and reading its answer
    raises `error`. Returns the list that every call the gateway makes is
    added to, in order (the simulator's own list holds commands only)."""
    real = app_mod.driver._rpc
    asked: list[str] = []

    class Proxy:
        def __getattr__(self, name):
            fn = getattr(real, name)

            def call(*args):
                asked.append(name)
                answer = fn(*args)
                if name == method:
                    raise error
                return answer
            return call

    monkeypatch.setattr(app_mod.driver, "_rpc", Proxy())
    return asked


def _not_a_number(kind: str, value: float) -> list:
    """Two safe outputs, the first with a value no output can take. Built
    without validation: this is about the stop itself and whatever reaches
    it, so it must not depend on what the settings refuse."""
    return [config_mod.SafeOutput.model_construct(
                kind=kind, index=1, safe_value=value, name="first"),
            config_mod.SafeOutput(kind="digital", index=4, safe_value=0,
                                  name="lamp")]


class TestEveryStepIsTriedWhateverOneOfThemRaises:
    @pytest.mark.parametrize("error", UNREADABLE.values(), ids=UNREADABLE)
    @pytest.mark.parametrize("step", ["SetDO", "ProgramStop", "ImmStopJOG",
                                      "StopMotion"])
    def test_a_step_whose_answer_cannot_be_read(self, client, fake,
                                                monkeypatch, step, error):
        _answers_badly(monkeypatch, step, error)
        fake.calls.clear()
        r = client.post("/api/v1/motion/stop")
        assert r.status_code == 200, r.text
        body = r.json()
        names = _names(fake)
        # Both outputs, before the program is stopped and again after it.
        assert names.count("SetDO") == 4, names
        first, last = names.index("SetDO"), (len(names) - 1
                                             - names[::-1].index("SetDO"))
        for sent in MOTION:
            assert first < names.index(sent) < last, (sent, names)
        assert body["ok"] is False
        assert any(step in entry or "gun" in entry
                   for entry in body["failed"]), body["failed"]

    @pytest.mark.parametrize("error", UNREADABLE.values(), ids=UNREADABLE)
    def test_a_program_state_that_cannot_be_read_gets_the_program_stopped(
            self, client, fake, monkeypatch, error):
        asked = _answers_badly(monkeypatch, "GetProgramState", error)
        fake.calls.clear()
        r = client.post("/api/v1/motion/stop")
        assert r.status_code == 200, r.text
        assert asked.index("GetProgramState") < asked.index("ProgramStop")
        names = _names(fake)
        for sent in MOTION:
            assert sent in names
        assert r.json()["ok"] is True       # every command got through

    def test_the_failed_step_is_said_with_its_reason(self, client, fake,
                                                     monkeypatch):
        _answers_badly(monkeypatch, "ImmStopJOG",
                       UNREADABLE["the answer is cut short"])
        body = client.post("/api/v1/motion/stop").json()
        assert body["results"]["ImmStopJOG"].startswith("error: ")
        assert "IncompleteRead" in body["results"]["ImmStopJOG"]
        assert body["results"]["StopMotion"] == "ok"
        assert body["failed"] == ["ImmStopJOG"]

    def test_the_keyed_stop_is_the_same_routine(self, client, fake,
                                                monkeypatch):
        _answers_badly(monkeypatch, "SetDO", UNREADABLE["anything else"])
        fake.calls.clear()
        r = client.post("/api/v1/safety/stop")
        assert r.status_code == 200, r.text
        assert "StopMotion" in _names(fake)

    def test_a_lapsed_lease_still_stops_the_arm(self, client, fake,
                                                monkeypatch):
        _answers_badly(monkeypatch, "SetDO", UNREADABLE["anything else"])
        lease = app_mod.control.acquire("dashboard", ["motion"])
        fake.calls.clear()
        app_mod._on_lease_lapse("expired", lease)
        assert "StopMotion" in _names(fake)

    def test_runners_that_cannot_be_told_cost_nothing_else(self, client,
                                                           fake):
        class Runners:
            failed_last_call = 0

            def request_abort_all(self):
                raise RuntimeError("not foreseen")

        fake.calls.clear()
        out = stopping.safe_stop(app_mod.driver,
                                 app_mod.settings.safety.safe_outputs,
                                 Runners())
        names = _names(fake)
        assert names.count("SetDO") == 4, names   # driven again after it
        assert out["results"]["runners"].startswith("error: ")
        # Nobody foresaw it, so it is named by its kind as well.
        assert "RuntimeError: not foreseen" in out["results"]["runners"]
        assert "runners" in out["failed"] and out["ok"] is False


class TestASafeValueNoOutputCanTake:
    @pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf],
                             ids=["nan", "inf", "-inf"])
    @pytest.mark.parametrize("kind", ["digital", "tool_digital", "analog"])
    def test_it_costs_that_output_and_nothing_else(self, client, fake, kind,
                                                   value):
        app_mod.settings.safety.safe_outputs = _not_a_number(kind, value)
        fake.calls.clear()
        r = client.post("/api/v1/motion/stop")
        assert r.status_code == 200, r.text
        body = r.json()
        names = _names(fake)
        for sent in MOTION:
            assert sent in names, names
        # The other output: before the program is stopped and after.
        assert [tuple(a[:2]) for n, a in fake.calls if n == "SetDO"] == [
            (4, 0), (4, 0)]
        assert body["ok"] is False
        assert "safe_outputs: first" in body["failed"]
        row = body["results"]["safe_outputs"][0]
        assert row["result"].startswith("error: "), row
        assert "not a finite number" in row["result"], row

    @pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf],
                             ids=["nan", "inf", "-inf"])
    def test_it_is_not_sent_to_an_analog_output(self, client, fake, value):
        """A digital one cannot be: int() refuses it. An analog one could,
        as <double>nan</double>, and the stop path is not checked for what
        it sends (tests/test_driver_unsendable.py)."""
        app_mod.settings.safety.safe_outputs = _not_a_number("analog", value)
        fake.calls.clear()
        client.post("/api/v1/motion/stop")
        assert "SetAO" not in _names(fake)

    @pytest.mark.parametrize("kind", ["digital", "tool_digital", "analog"])
    def test_nothing_is_said_to_have_been_commanded(self, client, kind):
        """Asked of the routine itself: in a route's answer a NaN is
        written as null wherever it stands."""
        out = stopping.safe_stop(app_mod.driver,
                                 _not_a_number(kind, math.nan))
        first, lamp = out["results"]["safe_outputs"]
        assert first["commanded"] is None
        assert lamp == {"output": "lamp", "commanded": 0, "result": "ok"}

    @pytest.mark.parametrize("kind", ["digital", "tool_digital", "analog"])
    def test_the_readback_says_there_is_nothing_to_compare_with(
            self, client, fake, kind):
        app_mod.settings.safety.safe_outputs = _not_a_number(kind, math.nan)
        r = client.post("/api/v1/motion/stop")
        assert r.status_code == 200, r.text
        assert "NaN" not in r.text
        row = r.json()["outputs"][0]
        assert row["expected"] is None and row["confirmed"] is None
        assert "not a finite number" in row["why"]


class TestWhatIsReadBackAfterwards:
    """The stop's answer also says what the status stream showed after it.
    That is read once the commands are out, and it is a report."""

    @staticmethod
    def _stream_fails(monkeypatch):
        def snapshot():
            raise RuntimeError("not foreseen")
        monkeypatch.setattr(app_mod.telemetry, "snapshot", snapshot)

    def test_a_stream_that_cannot_be_read_costs_the_confirmation_only(
            self, client, fake, monkeypatch):
        self._stream_fails(monkeypatch)
        fake.calls.clear()
        r = client.post("/api/v1/motion/stop")
        assert r.status_code == 200, r.text
        body = r.json()
        names = _names(fake)
        assert names.count("SetDO") == 4, names
        for sent in MOTION:
            assert sent in names
        steps = body["results"]
        assert steps["ImmStopJOG"] == steps["StopMotion"] == "ok"
        assert [row["result"] for row in steps["safe_outputs"]] == ["ok"] * 2
        assert body["confirmed"] is None             # unknown, not "still"
        assert body["outputs_confirmed"] is None

    def test_the_keyed_stop_answers_too(self, client, monkeypatch):
        self._stream_fails(monkeypatch)
        r = client.post("/api/v1/safety/stop")
        assert r.status_code == 200, r.text
        assert r.json()["outputs_confirmed"] is None

    def test_the_watchdog_still_writes_its_line(self, client, fake,
                                                monkeypatch):
        """What the gateway stopped on its own must be on record."""
        self._stream_fails(monkeypatch)
        lease = app_mod.control.acquire("dashboard", ["motion"])
        app_mod._on_lease_lapse("expired", lease)
        mine = [e for e in app_mod.audit.recent(50)
                if e["action"] == "watchdog.stop"]
        assert len(mine) == 1
        assert mine[0]["results"]["StopMotion"] == "ok"
        assert mine[0]["outputs_confirmed"] is None

    def test_it_says_why_nothing_was_read(self, client, monkeypatch):
        self._stream_fails(monkeypatch)
        out = stopping.confirm_outputs(
            app_mod.telemetry, app_mod.settings.safety.safe_outputs, 0.0)
        assert out["confirmed"] is None
        assert "RuntimeError: not foreseen" in out["why"]


class TestStepsOtherPartsAdd:
    """Named by kind too, like the routine's own steps: what such a step
    raises was never foreseen by whoever wrote it."""

    @staticmethod
    def _fails(*_):
        raise RuntimeError("not foreseen")

    def test_one_that_runs_after_the_motion_stop(self, client, monkeypatch):
        monkeypatch.setattr(stopping, "AFTER_STOP", [("Mine", self._fails)])
        out = stopping.safe_stop(app_mod.driver,
                                 app_mod.settings.safety.safe_outputs)
        assert out["results"]["Mine"] == "error: RuntimeError: not foreseen"

    def test_one_that_starts_with_the_stop(self, client, monkeypatch):
        monkeypatch.setattr(stopping, "FIRST_ON_STOP", [("Mine", self._fails)])
        out = stopping.safe_stop(app_mod.driver,
                                 app_mod.settings.safety.safe_outputs)
        assert out["results"]["Mine"] == "error: RuntimeError: not foreseen"


class TestAToolThatCannotBeToldAtAll:
    def test_a_thread_that_cannot_be_started_costs_that_tool_only(
            self, client, fake, monkeypatch):
        """Tools on a network of their own are told from a thread each, at
        the very start of a stop. A process that is out of threads cannot
        start one."""
        class NoMoreThreads(threading.Thread):
            def start(self):
                raise RuntimeError("can't start new thread")

        monkeypatch.setattr(stopping, "FIRST_ON_STOP",
                            [("tool", lambda: "ok")])
        # For the stop routine alone: the simulator answers from threads.
        monkeypatch.setattr(stopping, "threading",
                            types.SimpleNamespace(Thread=NoMoreThreads))
        fake.calls.clear()
        out = stopping.safe_stop(app_mod.driver,
                                 app_mod.settings.safety.safe_outputs)
        names = _names(fake)
        assert names.count("SetDO") == 4, names
        for sent in MOTION:
            assert sent in names
        assert out["results"]["tool"].startswith("error: ")
        assert "can't start new thread" in out["results"]["tool"]
        assert "tool" in out["failed"]
