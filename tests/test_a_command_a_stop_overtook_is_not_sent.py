"""What was asked for before a stop is not carried out after it.

Every call to the controller goes through one connection, one at a time. A
stop goes to the front of the queue for it. What had been waiting there was
sent as soon as the stop was through: a request to start a program that
waited for the link behind a slow call started the program after the stop
that came meanwhile. And between two calls of the stop routine any other
call could get the link.

Three things hold now.

  While a stop routine runs, nothing but that routine and another stop
  gets the link. Questions, and what the gateway does by itself, wait for
  it to end.

  A command that belongs to a request is not sent when a stop has run since
  the request arrived: while it waited for the link, between two of its
  calls, or before it had a thread to run on. The gateway notes when each
  request arrives.

  A command of a request that arrives while a stop runs is refused at
  once.

Some commands do not go over that link, and it holds them against nothing:
the start of a sander that is switched over the network, a write to an
output on a Modbus device, and what goes to the controller's shell and its
file service where the configuration turns those on. Whoever sends one asks
the driver first, and they are held against a stop the same way.

The answer is 409 with `detail.code` "overtaken_by_stop". A stop, switching
the sander off, the heartbeat of a lease and its release send nothing that
can be refused this way.

One thing more holds for the sander, and it is about no stop. Switching it
off (POST /sanding/sander/off) keeps nothing from the link and cancels
nothing else, but for the sander it has the last word: an "on" that was
asked for before the latest "off" is not carried out after it. That answer
is 409 with `detail.code` "overtaken_by_off".
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request
from test_sander_network import FakeBox

from fws import app as app_mod
from fws import config as config_mod
from fws import driver as driver_mod
from fws import onrobot, sanding_api, stopping
from fws.driver import (
    LockBusy,
    Overtaken,
    RobotDriver,
    RobotError,
    TransportError,
    asked_now,
)
from fws.modbus import ModbusClient
from fws.sanding import SandingHardware
from fws.services import ftp as ftp_mod
from fws.services import shell as shell_mod
from fws.testing.fake_ftp import FakeFtpServer
from fws.testing.fake_modbus import FakeModbusDevice
from fws.testing.fake_shell import FakeTelnetServer, qnx_like_handler

API = "/api/v1"
LUA = "-- fws test program, no motion\nlocal x = 1\n"
#: A command the simulator answers late, to keep the link taken. A stop
#: waits for a command that is on the wire; it ends only a read.
SLOW_COMMAND = "SetAO"
SLOW_READ = "GetTargetPayload"
KEPT_BACK_S = 1.0
#: Refused without waiting for anything, or through with nothing in the
#: way: a few milliseconds, with room for a busy test machine.
AT_ONCE_S = 0.5
CODE = "overtaken_by_stop"


def _until(pred, timeout=4.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.005)
    return pred()


def _in_a_thread(fn):
    """Run fn on a thread. Returns (thread, box): box["out"] or box["err"]
    when it has ended, and box["took_s"]."""
    box: dict = {}

    def run():
        t0 = time.monotonic()
        try:
            box["out"] = fn()
        except Exception as e:
            box["err"] = e
        box["took_s"] = time.monotonic() - t0

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, box


def _asked_for(fn):
    """fn as a request would run it: what it sends was asked for at the
    moment this is called on its thread."""
    def run():
        with asked_now():
            return fn()
    return run


def _a_stop_runs(driver, *calls):
    """A stop routine on a thread of its own, from its first call to its
    last, as the stop routes run one."""
    def routine():
        with driver.a_stop():
            for method in calls or ("StopMotion",):
                driver.stop_call(method)

    t, box = _in_a_thread(routine)
    t.join(10)
    assert "err" not in box, box


def _a_driver(fake, **kwargs):
    return RobotDriver(fake.host, timeout=5.0, port=fake.rpc_port,
                       **{"offline_after_failures": 0, **kwargs})


@pytest.fixture
def driver(fake):
    """A driver that has read the version of the robot software, as one in
    a gateway that runs has. Its first command would ask for it, and the
    lists below are of what a stop and a command send. Named before
    `asked` by every test, so that this read is not in that list."""
    d = _a_driver(fake)
    assert d.detect_firmware() is not None
    return d


@pytest.fixture
def at_the_driver(driver, monkeypatch):
    """The calls that have got as far as the driver, sent or not."""
    names: list[str] = []
    real = driver._call

    def noting(method, *args, **kwargs):
        names.append(method)
        return real(method, *args, **kwargs)

    monkeypatch.setattr(driver, "_call", noting)
    return names


@pytest.fixture
def the_link_is_taken(fake, driver, asked):
    """A command is on the wire and the simulator keeps its answer back."""
    fake.answer_late(SLOW_COMMAND, KEPT_BACK_S)
    t, box = _in_a_thread(lambda: driver._call(SLOW_COMMAND, 0, 10.0, 0))
    assert _until(lambda: SLOW_COMMAND in asked)
    yield box
    t.join(10)


class TestWhatWaitedForTheLink:
    """The link is taken. Behind it waits what a request asked for, and
    then a stop comes."""

    def test_a_command_is_not_sent_after_the_stop(
            self, driver, asked, at_the_driver, the_link_is_taken):
        t, box = _in_a_thread(_asked_for(lambda: driver._call("ProgramRun")))
        assert _until(lambda: "ProgramRun" in at_the_driver)
        time.sleep(0.1)                  # it waits for the link from here
        _a_stop_runs(driver)
        t.join(10)
        assert isinstance(box.get("err"), Overtaken), box
        assert asked == [SLOW_COMMAND, "StopMotion"]

    def test_a_question_is_asked_after_it(
            self, driver, asked, at_the_driver, the_link_is_taken):
        t, box = _in_a_thread(
            _asked_for(lambda: driver._call("GetProgramState")))
        assert _until(lambda: "GetProgramState" in at_the_driver)
        time.sleep(0.1)
        _a_stop_runs(driver)
        t.join(10)
        assert "err" not in box, box
        assert asked == [SLOW_COMMAND, "StopMotion", "GetProgramState"]

    def test_what_nobody_asked_for_waits_and_is_then_sent(
            self, driver, asked, at_the_driver, the_link_is_taken):
        """The gateway's own work in the background, such as the counter it
        writes for a program's heartbeat: no request is behind it, and a
        stop does not cancel it."""
        t, box = _in_a_thread(lambda: driver._call("SetDO", 3, 1, 0, 0))
        assert _until(lambda: "SetDO" in at_the_driver)
        time.sleep(0.1)
        _a_stop_runs(driver)
        t.join(10)
        assert "err" not in box, box
        assert asked == [SLOW_COMMAND, "StopMotion", "SetDO"]

    def test_the_link_is_given_back(self, driver, asked, at_the_driver,
                                    the_link_is_taken):
        t, box = _in_a_thread(_asked_for(lambda: driver._call("ProgramRun")))
        assert _until(lambda: "ProgramRun" in at_the_driver)
        time.sleep(0.1)
        _a_stop_runs(driver)
        t.join(10)
        assert isinstance(box.get("err"), Overtaken), box
        assert not driver.busy()
        t0 = time.monotonic()
        driver._call("GetProgramState")
        assert time.monotonic() - t0 < AT_ONCE_S


class TestWhileAStopRuns:
    def test_a_command_of_a_request_is_refused_at_once(self, fake, asked):
        """Before anything is asked on its behalf: this driver has not read
        the version of the robot software, which a command asks for first,
        and that question would wait for the stop to end."""
        driver = _a_driver(fake)
        with driver.a_stop():
            t, box = _in_a_thread(
                _asked_for(lambda: driver._call("ProgramRun")))
            t.join(10)
        assert isinstance(box.get("err"), Overtaken), box
        assert box["took_s"] < AT_ONCE_S
        assert "a stop is running" in str(box["err"])
        assert asked == []

    def test_nothing_else_gets_the_link_between_its_calls(self, driver,
                                                          asked):
        with driver.a_stop():
            driver.stop_call("StopMotion")
            question, q = _in_a_thread(
                lambda: driver._call("GetProgramState"))
            write, w = _in_a_thread(lambda: driver._call("SetDO", 3, 1, 0, 0))
            time.sleep(0.3)
            between = list(asked)
            driver.stop_call("ImmStopJOG")
        question.join(10)
        write.join(10)
        assert between == ["StopMotion"]
        assert asked[:2] == ["StopMotion", "ImmStopJOG"]
        assert sorted(asked[2:]) == ["GetProgramState", "SetDO"]
        assert "err" not in q and "err" not in w, (q, w)

    def test_another_stop_is_let_in(self, driver, asked):
        """Two stops at once: the calls of each go between the other's, and
        everything else stays out until the last of them has ended."""
        inside, go_on = threading.Event(), threading.Event()

        def first():
            with driver.a_stop():
                driver.stop_call("StopMotion")
                inside.set()
                go_on.wait(10)
                driver.stop_call("ImmStopJOG")

        t1, b1 = _in_a_thread(first)
        assert inside.wait(5)
        with driver.a_stop():
            driver.stop_call("ProgramStop")
        assert asked == ["StopMotion", "ProgramStop"]
        # The second has ended and the first has not.
        t, box = _in_a_thread(lambda: driver._call("GetProgramState"))
        time.sleep(0.3)
        still_out = list(asked)
        go_on.set()
        t1.join(10)
        t.join(10)
        assert still_out == ["StopMotion", "ProgramStop"]
        assert asked == ["StopMotion", "ProgramStop", "ImmStopJOG",
                         "GetProgramState"]
        assert "err" not in b1 and "err" not in box, (b1, box)

    def test_it_ends_with_the_routine_when_that_fails(self, driver, asked):
        """Seen as the next request sees it, from another thread: on the
        routine's own thread a call would be let through as the
        routine's."""
        with pytest.raises(RuntimeError, match="a step failed"), \
                driver.a_stop():
            raise RuntimeError("a step failed")
        t, box = _in_a_thread(
            lambda: driver._call("GetProgramState", lock_wait_s=1.0))
        t.join(10)
        assert "err" not in box, box
        assert box["took_s"] < AT_ONCE_S
        t, box = _in_a_thread(_asked_for(
            lambda: driver._call("SetDO", 3, 1, 0, 0, lock_wait_s=1.0)))
        t.join(10)
        assert "err" not in box, box
        assert asked == ["GetProgramState", "SetDO"]

    def test_and_its_thread_is_any_thread_again(self, driver, asked):
        """What the thread of a routine that failed sends afterwards is
        not the routine's: a command asked for before it is not sent."""
        with asked_now():
            with pytest.raises(RuntimeError, match="a step failed"), \
                    driver.a_stop():
                raise RuntimeError("a step failed")
            with pytest.raises(Overtaken):
                driver._call("SetDO", 3, 1, 0, 0)
        assert asked == []

    def test_the_routines_own_calls_go_through(self, driver, asked):
        """A step of a stop that is no call of the stop path neither waits
        for the stop to end nor is refused, whenever the request that
        brought the stop arrived."""
        with asked_now():
            time.sleep(0.01)
            with driver.a_stop():
                t0 = time.monotonic()
                driver._call("GetProgramState")
                driver._call("SetDO", 3, 0, 0, 0)
                took = time.monotonic() - t0
        assert took < AT_ONCE_S
        assert asked == ["GetProgramState", "SetDO"]

    def test_and_one_of_its_own_that_goes_to_the_front(self, driver, asked):
        """Nothing in the gateway sends one. It would wait for the stop it
        is a step of, and the front of the queue has no time limit."""
        def routine():
            with driver.a_stop():
                driver._call("GetProgramState", priority=True)

        t, box = _in_a_thread(routine)
        t.join(3)
        assert not t.is_alive(), "it waits for the routine it belongs to"
        assert "err" not in box, box
        assert asked == ["GetProgramState"]

    def test_its_own_call_waits_for_the_one_on_the_wire_and_no_longer(
            self, driver, asked, at_the_driver, the_link_is_taken):
        """With somebody else waiting for the stop to end: when the link
        comes free, the one who may take it is among those woken."""
        with driver.a_stop():
            other, o = _in_a_thread(lambda: driver._call("GetProgramState"))
            assert _until(lambda: "GetProgramState" in at_the_driver)
            time.sleep(0.1)              # it waits for the routine to end
            t0 = time.monotonic()
            driver._call("GetRobotErrorCode")
            took = time.monotonic() - t0
            inside = list(asked)
        other.join(10)
        assert inside == [SLOW_COMMAND, "GetRobotErrorCode"]
        assert took < KEPT_BACK_S + AT_ONCE_S
        assert asked == [SLOW_COMMAND, "GetRobotErrorCode",
                         "GetProgramState"]
        assert "err" not in o, o

    def test_who_does_not_wait_for_the_link_is_told_it_is_busy(
            self, driver, asked):
        """The loops in the background, which skip a turn sooner than
        queue for the link: between two calls of a stop the link is free,
        and it is still not theirs."""
        with driver.a_stop():
            t, box = _in_a_thread(
                lambda: driver._call("GetProgramState", lock_wait_s=0))
            t.join(10)
        assert isinstance(box.get("err"), LockBusy), box
        assert box["took_s"] < AT_ONCE_S
        assert asked == []

    def test_who_waits_a_given_time_gives_up_after_it(self, driver, asked):
        with driver.a_stop():
            t, box = _in_a_thread(
                lambda: driver._call("GetProgramState", lock_wait_s=0.3))
            t.join(10)
        assert isinstance(box.get("err"), LockBusy), box
        assert 0.25 < box["took_s"] < 0.3 + AT_ONCE_S
        assert asked == []

    def test_a_call_that_goes_to_the_front_and_is_no_stop_stays_out(
            self, driver, asked):
        """The start of a robot software install has priority and is not a
        call of the stop path."""
        with driver.a_stop():
            t, box = _in_a_thread(
                lambda: driver._call("GetProgramState", priority=True))
            time.sleep(0.3)
            meanwhile = list(asked)
        t.join(10)
        assert meanwhile == []
        assert asked == ["GetProgramState"]
        assert "err" not in box, box


class TestWhatARequestAskedFor:
    def test_before_a_stop_is_not_sent_after_it(self, driver, asked):
        """Between two calls of one request: the first was a question, the
        stop came, and the command that follows is not sent."""
        with asked_now():
            driver._call("GetProgramState")
            _a_stop_runs(driver)
            with pytest.raises(Overtaken) as e:
                driver._call("ProgramRun")
        assert asked == ["GetProgramState", "StopMotion"]
        assert e.value.call == "ProgramRun"
        assert "a stop has run since" in str(e.value)

    def test_a_question_is_still_asked(self, driver, asked):
        with asked_now():
            _a_stop_runs(driver)
            driver._call("GetProgramState")
        assert asked == ["StopMotion", "GetProgramState"]

    def test_after_the_stop_is_sent(self, driver, asked):
        _a_stop_runs(driver)
        with asked_now():
            driver._call("ProgramRun")
        assert asked == ["StopMotion", "ProgramRun"]

    def test_while_the_stop_ran_is_not_sent_after_it(self, driver, asked):
        """It arrived during the stop, and got as far as the driver when
        the stop had ended."""
        with driver.a_stop():
            mark = asked_now()
            mark.__enter__()
        try:
            with pytest.raises(Overtaken):
                driver._call("ProgramRun")
        finally:
            mark.__exit__(None, None, None)
        assert asked == []

    def test_at_the_same_reading_of_the_clock_it_is_not_sent(self, driver,
                                                             asked):
        """A clock that ticks slowly gives the arrival of a request and the
        end of a stop the same reading. The request then counts as the
        earlier one: that is the side on which nothing is sent."""
        with asked_now():
            driver._lock.unreserved_at = driver_mod._asked.get()
            with pytest.raises(Overtaken, match="a stop has run since"):
                driver._call("SetDO", 3, 1, 0, 0)
        assert asked == []

    def test_a_call_of_the_stop_path_is_never_refused(self, driver, asked):
        with asked_now():
            _a_stop_runs(driver)
            driver.stop_call("StopMotion")
            driver.set_safe_digital(3, 0)
            with driver.a_stop():
                t, box = _in_a_thread(
                    _asked_for(lambda: driver.stop_call("ImmStopJOG")))
                t.join(10)
        assert "err" not in box, box
        assert asked == ["StopMotion", "StopMotion", "SetDO", "ImmStopJOG"]

    def test_with_nobody_asking_nothing_is_refused(self, driver, asked):
        _a_stop_runs(driver)
        driver._call("ProgramRun")
        assert asked == ["StopMotion", "ProgramRun"]
        assert driver_mod._asked.get() is None

    def test_one_inside_another_keeps_the_time_of_the_outer(self, driver,
                                                             asked):
        """A request is one piece of work, whatever it calls on its way."""
        with asked_now():
            _a_stop_runs(driver)
            with asked_now(), pytest.raises(Overtaken):
                driver._call("ProgramRun")
        assert asked == ["StopMotion"]


class TestACommandThatDoesNotGoOverTheLink:
    """The start of a tool on the network, a write to a Modbus device.
    Who sends one asks the driver first (not_overtaken), and is told what
    a command to the controller would have been told."""

    def test_it_is_refused_while_a_stop_runs(self, driver, asked):
        with driver.a_stop():
            t, box = _in_a_thread(
                _asked_for(lambda: driver.not_overtaken("SanderStart")))
            t.join(10)
        err = box.get("err")
        assert isinstance(err, Overtaken), box
        assert err.call == "SanderStart"
        assert "a stop is running" in str(err)

    def test_and_when_one_has_run_since_it_was_asked_for(self, driver,
                                                         asked):
        def work():
            _a_stop_runs(driver)
            driver.not_overtaken("ModbusWrite")

        t, box = _in_a_thread(_asked_for(work))
        t.join(10)
        err = box.get("err")
        assert isinstance(err, Overtaken), box
        assert err.call == "ModbusWrite"
        assert "a stop has run since" in str(err)

    def test_not_when_it_was_asked_for_after_the_stop(self, driver, asked):
        _a_stop_runs(driver)
        with asked_now():
            driver.not_overtaken("SanderStart")

    def test_not_where_nobody_asked(self, driver, asked):
        with driver.a_stop():
            t, box = _in_a_thread(lambda: driver.not_overtaken("SanderStart"))
            t.join(10)
        assert "err" not in box, box

    def test_not_what_the_stop_routine_sends_itself(self, driver, asked):
        with asked_now(), driver.a_stop():
            driver.not_overtaken("ModbusWrite")

    def test_asking_sends_the_controller_nothing(self, driver, asked):
        with asked_now():
            driver.not_overtaken("SanderStart")
        with driver.a_stop():
            t, box = _in_a_thread(
                _asked_for(lambda: driver.not_overtaken("SanderStart")))
            t.join(10)
        assert isinstance(box.get("err"), Overtaken), box
        assert asked == []


class TestTheRefusal:
    @pytest.fixture
    def refused(self, driver):
        with driver.a_stop(), pytest.raises(Overtaken) as e:
            t, box = _in_a_thread(
                _asked_for(lambda: driver._call("ProgramRun")))
            t.join(10)
            raise box["err"]
        return e.value

    def test_it_is_the_drivers_and_says_that_nothing_was_sent(self, refused):
        assert isinstance(refused, RobotError)
        assert refused.call == "ProgramRun"
        assert str(refused).startswith("ProgramRun: not sent: ")

    def test_it_is_no_lost_link(self, refused):
        """Not an answer the routes turn into 503, and nothing the circuit
        breaker counts."""
        assert not isinstance(refused, TransportError)

    def test_it_is_not_held_against_the_controller(self, fake, asked):
        driver = _a_driver(fake, offline_after_failures=2)
        with driver.a_stop():
            for _ in range(5):
                t, box = _in_a_thread(
                    _asked_for(lambda: driver._call("ProgramRun")))
                t.join(10)
                assert isinstance(box.get("err"), Overtaken), box
        driver._call("GetProgramState")
        assert asked == ["GetProgramState"]


class _Bare:
    """What the stop routine needs of a driver, and nothing that says a
    stop runs."""

    def __init__(self):
        self.sent: list[str] = []

    def stop_call(self, method, *args):
        self.sent.append(method)
        return [0, 1]

    def program_stop(self):
        self.sent.append("ProgramStop")

    def stop(self):
        self.sent.append("ImmStopJOG")

    def stop_motion(self):
        self.sent.append("StopMotion")


class TestTheStopRoutines:
    def test_the_stop_routine_is_one(self, fake, driver, asked):
        fake.answer_late("StopMotion", KEPT_BACK_S)
        t, box = _in_a_thread(lambda: stopping.safe_stop(driver, []))
        assert _until(lambda: "StopMotion" in asked)
        with asked_now(), pytest.raises(Overtaken):
            driver._call("ProgramRun")
        t.join(10)
        assert box["out"]["ok"], box
        assert "ProgramRun" not in asked

    def test_stopping_a_program_is_one(self, fake, driver, asked):
        fake.answer_late("StopMotion", KEPT_BACK_S)
        t, box = _in_a_thread(lambda: stopping.stop_program(driver))
        assert _until(lambda: "StopMotion" in asked)
        with asked_now(), pytest.raises(Overtaken):
            driver._call("ProgramRun")
        t.join(10)
        assert box["out"]["results"] == {"ProgramStop": "ok",
                                         "StopMotion": "ok"}, box
        assert "ProgramRun" not in asked

    def test_it_ends_when_the_routine_does(self, fake, driver, asked):
        stopping.safe_stop(driver, [])
        stopping.stop_program(driver)
        assert not driver._lock.reserved()
        with asked_now():
            driver._call("ProgramRun")
        assert asked[-1] == "ProgramRun"

    def test_on_a_driver_that_cannot_say_so_the_routine_still_runs(self):
        bare = _Bare()
        out = stopping.safe_stop(bare, [])
        assert out["results"]["StopMotion"] == "ok", out
        assert stopping.stop_program(bare)["results"] == {
            "ProgramStop": "ok", "StopMotion": "ok"}

    def test_switching_one_output_off_is_none(self, driver, asked):
        """One call of the stop path by itself, such as the sander's "off",
        is not a stop: what a request asked for before it is still sent."""
        with asked_now():
            driver.set_safe_digital(3, 0)
            driver._call("ProgramRun")
        assert asked == ["SetDO", "ProgramRun"]


# --------------------------------------------------------------- the routes

@pytest.fixture
def more_settings():
    """Settings a class of tests adds to the gateway's (a Modbus device)."""
    return {}


@pytest.fixture
def client(fake, tmp_path, more_settings):
    """A gateway on the simulator, started, its first sweep done."""
    fake.state.payload_kg = 2.5
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        **more_settings,
    }))
    with TestClient(app_mod.app) as c:
        app_mod.control._leases.clear()
        assert _until(lambda: app_mod.telemetry.snapshot().get("fresh"))
        assert _until(lambda: app_mod.capabilities.probed_at is not None,
                      timeout=10.0), "the first sweep never ended"
        yield c
        app_mod.control._leases.clear()


@pytest.fixture
def on_threads(client):
    """Requests sent from threads of their own, every one of them answered
    before the gateway is closed (the test client does not come back from
    its close while one is open)."""
    started: list[threading.Thread] = []

    def start(target, *args, **kwargs):
        t = threading.Thread(target=target, args=args, kwargs=kwargs,
                             daemon=True)
        started.append(t)
        t.start()
        return t

    yield start
    for t in started:
        t.join(60)


@pytest.fixture
def at_the_gateway(client, monkeypatch):
    """The calls that have got as far as the gateway's driver, as
    (name, on the stop path, name of the thread)."""
    seen: list[tuple[str, bool, str]] = []
    real = app_mod.driver._call

    def noting(method, *args, **kwargs):
        seen.append((method,
                     bool(kwargs.get("priority") and kwargs.get("ask_again")),
                     threading.current_thread().name))
        return real(method, *args, **kwargs)

    monkeypatch.setattr(app_mod.driver, "_call", noting)
    return seen


def _send(client, method, path, box, **kwargs):
    r = client.request(method, path, **kwargs)
    box.append((r.status_code, r.json() if r.content else None))


@pytest.fixture
def a_read_has_the_link(client, fake, on_threads):
    """A request for the arm's payload is on the wire and the simulator
    keeps its answer back. A stop ends it; whatever else arrives waits
    behind it for the link."""
    fake.answer_late(SLOW_READ, 3.0)
    on_threads(client.get, f"{API}/robot/payload")
    assert _until(lambda: fake.unanswered == 1), "the read never went out"
    yield
    fake.answer_late(SLOW_READ, 0)


OUTPUT_ON = {"value": 1, "confirm": True}


@pytest.fixture
def a_loaded_program(client):
    r = client.put(f"{API}/programs/run.lua", json={"content": LUA})
    assert r.status_code == 200, r.text
    r = client.post(f"{API}/programs/run.lua/load")
    assert r.status_code == 200, r.text


def _of_a_request(name, seen):
    """Whether a request has brought `name` as far as the driver. The fault
    poll asks some of the same things, on a thread of its own."""
    return any(call == name and thread.startswith("AnyIO")
               for call, _, thread in seen)


#: POST /execution/run without its check of the program's path, which
#: fetches the program's text from the controller first.
START_ONLY = {"confirm": True, "skip_validation": True,
              "validation_note": "test: the start by itself"}


class TestARequestThatAStopOvertook:
    def _a_start_and_then_a_stop(self, client, at_the_gateway, on_threads,
                                 body):
        """POST /execution/run asks the controller several things before it
        sends a command. The first of them waits for the link, a stop
        comes, and then they are answered."""
        answers: list = []
        run = on_threads(_send, client, "POST", f"{API}/execution/run",
                         answers, json=body)
        assert _until(lambda: _of_a_request("GetRobotErrorCode",
                                            at_the_gateway))
        time.sleep(0.2)
        assert client.post(f"{API}/motion/stop").status_code == 200
        run.join(20)
        return answers[0]

    def test_a_start_on_its_way_does_not_start_the_program(
            self, client, fake, asked, at_the_gateway, on_threads,
            a_loaded_program, a_read_has_the_link):
        status, body = self._a_start_and_then_a_stop(
            client, at_the_gateway, on_threads, START_ONLY)
        assert "ProgramRun" not in asked
        assert fake.state.program_state == 1
        assert status == 409, body
        assert body["detail"]["code"] == CODE
        assert body["detail"]["call"] == "ProgramRun"
        assert "a stop has run since" in body["detail"]["message"]
        # What it asked on the way was answered, after the stop.
        after = asked[asked.index("StopMotion"):]
        assert "GetRobotErrorCode" in after and "GetLoadedProgram" in after

    def test_nor_one_that_checks_the_path_first(
            self, client, fake, asked, at_the_gateway, on_threads,
            a_loaded_program, a_read_has_the_link):
        """The check fetches the program's text, and the controller opens a
        transfer for that: it is a command, the first this request has, and
        the request ends there."""
        asked.clear()
        status, body = self._a_start_and_then_a_stop(
            client, at_the_gateway, on_threads, {"confirm": True})
        assert "ProgramRun" not in asked and "FileDownload" not in asked
        assert fake.state.program_state == 1
        assert status == 409, body
        assert body["detail"]["code"] == CODE
        assert body["detail"]["call"] == "FileDownload"

    @pytest.mark.parametrize("method, path", [
        ("GET", "/programs/run.lua"),
        ("POST", "/programs/run.lua/validate"),
    ])
    def test_nor_is_a_program_fetched(
            self, client, fake, asked, at_the_gateway, on_threads,
            a_loaded_program, a_read_has_the_link, method, path):
        """Fetching a program's text counts as a command, whichever route
        asks for it: reading it, or checking its path. Each of the two
        routes had a status of its own for a fetch that failed (404, 502);
        this one is 409 with the code."""
        asked.clear()
        answers: list = []
        t = on_threads(_send, client, method, f"{API}{path}", answers)
        assert _until(lambda: _of_a_request("FileDownload", at_the_gateway))
        time.sleep(0.2)
        assert client.post(f"{API}/motion/stop").status_code == 200
        t.join(20)
        assert "FileDownload" not in asked
        status, body = answers[0]
        assert status == 409, body
        assert body["detail"]["code"] == CODE
        assert body["detail"]["call"] == "FileDownload"
        assert "a stop has run since" in body["detail"]["message"]

    def test_a_command_that_waited_for_the_link(
            self, client, fake, asked, at_the_gateway, on_threads,
            a_read_has_the_link):
        """A route that lets the driver's error out as it is."""
        answers: list = []
        t = on_threads(_send, client, "PUT",
                       f"{API}/io/digital/outputs/3", answers,
                       json=OUTPUT_ON)
        assert _until(lambda: _of_a_request("SetDO", at_the_gateway))
        time.sleep(0.2)
        assert client.post(f"{API}/motion/stop").status_code == 200
        t.join(20)
        assert "SetDO" not in asked
        status, body = answers[0]
        assert status == 409, body
        assert body["detail"]["code"] == CODE
        assert body["detail"]["call"] == "SetDO"
        assert body["detail"]["message"].startswith("SetDO: not sent: ")

    def test_one_that_arrives_while_a_stop_runs(self, client, fake, asked,
                                                on_threads):
        fake.answer_late("StopMotion", 1.5)
        on_threads(client.post, f"{API}/motion/stop")
        assert _until(lambda: "StopMotion" in asked)
        t0 = time.monotonic()
        r = client.put(f"{API}/io/digital/outputs/3", json=OUTPUT_ON)
        took = time.monotonic() - t0
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == CODE
        assert "a stop is running" in r.json()["detail"]["message"]
        assert took < AT_ONCE_S
        assert "SetDO" not in asked

    def test_a_question_that_arrives_while_a_stop_runs_is_answered(
            self, client, fake, asked, on_threads):
        fake.answer_late("StopMotion", 1.0)
        on_threads(client.post, f"{API}/motion/stop")
        assert _until(lambda: "StopMotion" in asked)
        r = client.get(f"{API}/robot/payload")
        assert r.status_code == 200, r.text
        assert SLOW_READ in asked[asked.index("StopMotion"):]

    def test_after_the_stop_a_new_request_is_carried_out(self, client,
                                                         asked):
        assert client.post(f"{API}/motion/stop").status_code == 200
        r = client.put(f"{API}/io/digital/outputs/3", json=OUTPUT_ON)
        assert r.status_code == 200, r.text
        assert "SetDO" in asked

    def test_it_is_written_where_refusals_are(self, client, fake, asked,
                                              on_threads, caplog):
        fake.answer_late("StopMotion", 1.0)
        on_threads(client.post, f"{API}/motion/stop")
        assert _until(lambda: "StopMotion" in asked)
        with caplog.at_level(logging.WARNING, logger="fws.refusals"):
            client.put(f"{API}/io/digital/outputs/3", json=OUTPUT_ON)
        said = [r.getMessage() for r in caplog.records
                if r.name == "fws.refusals"]
        assert len(said) == 1, said
        assert "/io/digital/outputs/3 -> 409: SetDO: not sent" in said[0]


class TestTheAnswer:
    """What the two handlers make of the refusal, without a gateway."""

    @staticmethod
    def _request():
        return Request({"type": "http", "method": "POST", "path": "/x",
                        "headers": [], "query_string": b""})

    @staticmethod
    def _body(response):
        import json
        return response.status_code, json.loads(response.body)

    def test_of_a_route_that_lets_it_out(self):
        e = Overtaken("ProgramRun", running=True)
        status, body = self._body(asyncio.run(
            app_mod._overtaken(self._request(), e)))
        assert status == 409
        assert body == {"detail": {"code": CODE, "call": "ProgramRun",
                                   "message": str(e)}}

    def test_of_a_route_that_puts_it_in_words_of_its_own(self):
        try:
            try:
                raise Overtaken("ProgramRun", running=False)
            except RobotError as e:
                raise HTTPException(502, f"ProgramRun: {e}") from e
        except HTTPException as e:
            wrapped = e
        status, body = self._body(asyncio.run(
            app_mod._say_why(self._request(), wrapped)))
        assert status == 409
        assert body["detail"]["code"] == CODE
        assert body["detail"]["call"] == "ProgramRun"
        assert body["detail"]["message"] == wrapped.detail

    def test_what_else_the_route_said_is_kept(self):
        """A route that answers with more than a sentence, such as what
        became of a file, still says it. This one does not name what it
        raises from, which changes nothing."""
        try:
            try:
                raise Overtaken("LuaUpLoadUpdate", running=False)
            except RobotError:
                raise HTTPException(502, {      # noqa: B904 (on purpose)
                    "message": "the upload was not finished",
                    "file_state": "replaced, not checked"})
        except HTTPException as e:
            wrapped = e
        status, body = self._body(asyncio.run(
            app_mod._say_why(self._request(), wrapped)))
        assert status == 409
        assert body["detail"] == {
            "message": "the upload was not finished",
            "file_state": "replaced, not checked",
            "code": CODE, "call": "LuaUpLoadUpdate"}

    def test_any_other_refusal_is_as_it_was(self):
        status, body = self._body(asyncio.run(app_mod._say_why(
            self._request(), HTTPException(409, "no program is loaded"))))
        assert (status, body) == (409, {"detail": "no program is loaded"})


# ------------------------------------- what does not go to the controller

STOP_AT_THE_BOX = "/api/dc/sdr/stop/0"
START_AT_THE_BOX = "/api/dc/sdr/start/0/4000"
SANDER_ON = {"speed_rpm": 4000, "confirm": True}


def _a_stop(client):
    """A whole stop, from the route that needs no key, answered."""
    r = client.post(f"{API}/motion/stop")
    assert r.status_code == 200, r.text


@pytest.fixture
def box():
    """The box a sander on the network is switched through: a stand-in."""
    b = FakeBox()
    yield b
    b.close()


def _a_sander_on_the_network(client, box, **more):
    """The sanding page's set-up for a sander behind a box. Ends when the
    gateway hears from the sander: it starts none that it cannot see."""
    hw = SandingHardware(
        compliance="robot_ft", device="OnRobot Sander",
        force_min_n=5, force_max_n=100, tool_mass_kg=3,
        pad_diameter_mm=127, orbit_mm=5,
        speed_min_rpm=1000, speed_max_rpm=10000,
        sander_link={"host": "127.0.0.1", "port": box.port}, **more)
    r = client.post(f"{API}/control", json={
        "client_id": "test", "domains": ["config", "motion"]})
    assert r.status_code == 201, r.text
    held = {"X-FWS-Control-Token": r.json()["token"]}
    r = client.put(f"{API}/sanding/hardware", headers=held, json={
        "hardware": hw.model_dump(), "confirm": True,
        "reason": "test setup"})
    assert r.status_code == 200, r.text
    assert client.delete(f"{API}/control", headers=held).status_code == 204
    assert _until(lambda: (client.get(f"{API}/sanding/sander").json()
                           .get("live") or {}).get("fresh")), \
        "the gateway never heard from the sander"


@pytest.fixture
def a_network_sander(client, box):
    _a_sander_on_the_network(client, box)


def _the_start_on_its_way(monkeypatch, before=None, after=None):
    """The start as the gateway sends it, with something happening right
    before it goes to the box, or right after the box's answer."""
    real = onrobot.OnRobotSander.start

    def start(link, rpm):
        if before is not None:
            before()
        real(link, rpm)
        if after is not None:
            after()

    monkeypatch.setattr(onrobot.OnRobotSander, "start", start)


class TestTheStartOfASanderOnTheNetwork:
    """It goes to the sander's box and not to the controller, so the link
    to the controller holds it against nothing. The route asks the driver
    itself: before it sends the start, and once more when the box has
    answered, because between those two nothing keeps a stop out."""

    def test_one_that_waited_through_a_stop_is_not_sent(
            self, client, fake, box, at_the_gateway, on_threads):
        """Where an input says that the extraction runs, the route asks the
        controller for it first. That question waited for the link behind
        a slow read, a stop came and switched the sander off, the question
        was answered, and the sander was started: after the stop."""
        fake.state.di[2] = 1
        _a_sander_on_the_network(client, box, extraction_input=2)
        fake.answer_late(SLOW_READ, 3.0)
        on_threads(client.get, f"{API}/robot/payload")
        assert _until(lambda: fake.unanswered == 1), "the read never went out"
        at_the_gateway.clear()
        answers: list = []
        t = on_threads(_send, client, "POST", f"{API}/sanding/sander/on",
                       answers, json=SANDER_ON)
        assert _until(lambda: _of_a_request("GetDI", at_the_gateway))
        time.sleep(0.2)                  # it waits for the link from here
        _a_stop(client)
        t.join(20)
        fake.answer_late(SLOW_READ, 0)
        status, body = answers[0]
        assert status == 409, body
        assert body["detail"]["code"] == CODE
        assert body["detail"]["call"] == "SanderStart"
        assert "a stop has run since" in body["detail"]["message"]
        assert box.calls == [STOP_AT_THE_BOX]

    def test_nor_one_whose_question_was_on_the_wire_when_the_stop_came(
            self, client, fake, box, on_threads):
        """The question for the extraction's input is on the wire and the
        controller is slow to answer it. A stop comes and does not wait
        for that answer. The route has not learned that the extraction
        runs, and starts no sander."""
        fake.state.di[2] = 1
        _a_sander_on_the_network(client, box, extraction_input=2)
        fake.answer_late("GetDI", 3.0)
        answers: list = []
        t = on_threads(_send, client, "POST", f"{API}/sanding/sander/on",
                       answers, json=SANDER_ON)
        assert _until(lambda: fake.unanswered == 1), \
            "the question never went out"
        _a_stop(client)
        t.join(20)
        fake.answer_late("GetDI", 0)
        status, body = answers[0]
        assert status == 409, body
        assert "not proven running" in str(body["detail"]), body
        assert box.calls == [STOP_AT_THE_BOX]

    def test_nor_does_one_stay_that_a_stop_passed_on_its_way_to_the_box(
            self, client, box, a_network_sander, monkeypatch):
        """The route has looked and seen no stop. Before its start reaches
        the box a whole stop runs, so the box gets the stop and then the
        start. The route looks again, and tells the box to stop."""
        _the_start_on_its_way(monkeypatch, before=lambda: _a_stop(client))
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["code"] == CODE
        assert detail["call"] == "SanderStart"
        assert detail["stopped_again"] == "ok"
        assert "told to stop again" in detail["message"]
        assert box.calls == [STOP_AT_THE_BOX, START_AT_THE_BOX,
                             STOP_AT_THE_BOX]
        assert box.target == 0
        state = client.get(f"{API}/sanding/sander").json()
        assert state["last_command"]["commanded"] == "off"
        # A start did go to the box, so it is in the record, with what
        # became of it.
        ev = client.get(f"{API}/events?action=sanding.sander.on").json()
        assert ev["events"][0]["overtaken_by_stop"] is True
        assert ev["events"][0]["stopped_again"] == "ok"

    def test_nor_one_that_was_sent_as_a_stop_began(
            self, client, fake, box, asked, a_network_sander, on_threads,
            monkeypatch):
        """The stop is still running when the box has answered the start.
        Which of the two the box took first cannot be told from here."""
        def a_stop_begins():
            fake.answer_late("StopMotion", 1.5)
            on_threads(client.post, f"{API}/motion/stop")
            assert _until(lambda: "StopMotion" in asked)

        _the_start_on_its_way(monkeypatch, after=a_stop_begins)
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["code"] == CODE
        assert detail["call"] == "SanderStart"
        assert detail["stopped_again"] == "ok"
        assert box.calls[0] == START_AT_THE_BOX
        # The stop's own, and the route's.
        assert _until(lambda: box.calls.count(STOP_AT_THE_BOX) == 2)
        assert box.target == 0

    def test_a_box_that_does_not_take_the_second_stop_is_said(
            self, client, box, a_network_sander, monkeypatch):
        def the_box_goes_quiet():
            box.answer_commands = False

        _the_start_on_its_way(monkeypatch, before=lambda: _a_stop(client),
                         after=the_box_goes_quiet)
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["code"] == CODE
        assert detail["stopped_again"].startswith("error: ")
        assert "may be running" in detail["message"]
        state = client.get(f"{API}/sanding/sander").json()
        assert state["last_command"]["commanded"] == "off (failed)"

    def test_what_it_remembers_is_the_stop_that_followed_the_second_look(
            self, client, box, a_network_sander, monkeypatch):
        """The second look has found no stop, and before the route has gone
        one step further a whole stop runs. The sander was started before
        that stop and the stop switched it off. The box's last command is
        "stop", and that is what the gateway says it last commanded."""
        real = app_mod.driver.not_overtaken
        looks: list[str] = []

        def look(call):
            real(call)
            looks.append(call)
            if looks.count("SanderStart") == 2:
                _a_stop(client)

        monkeypatch.setattr(app_mod.driver, "not_overtaken", look)
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        assert r.status_code == 200, r.text
        assert r.json()["confirmed"] is False
        assert box.calls == [START_AT_THE_BOX, STOP_AT_THE_BOX]
        state = client.get(f"{API}/sanding/sander").json()
        assert state["last_command"]["commanded"] == "off"
        assert state["last_command"]["by"] == "a gateway stop"

    def test_after_the_stop_a_new_start_is_sent(self, client, box,
                                                a_network_sander):
        _a_stop(client)
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        assert r.status_code == 200, r.text
        assert r.json()["confirmed"] is True
        assert box.calls == [STOP_AT_THE_BOX, START_AT_THE_BOX]
        assert box.target == 4000


OFF_CODE = "overtaken_by_off"


def _an_off(client):
    """The sander switched off, answered."""
    r = client.post(f"{API}/sanding/sander/off")
    assert r.status_code == 200, r.text
    assert r.json()["result"] == "ok", r.text


def _the_first_off_at_the_box(monkeypatch, after):
    """The gateway's "stop" to the sander's box, with something happening
    right after the box has answered the first one."""
    real = onrobot.OnRobotSander.stop
    seen: list[int] = []

    def stop(link, timeout_s=None):
        real(link, timeout_s)
        seen.append(1)
        if len(seen) == 1:
            after()

    monkeypatch.setattr(onrobot.OnRobotSander, "stop", stop)


class TestASanderOnThatAnOffOvertook:
    """Switching the sander off is no stop: it keeps nothing from the link
    and cancels nothing else. For the sander it has the last word. An "on"
    that was asked for before the latest "off" is not carried out after
    it, and of two presses the later one wins."""

    def test_one_that_waited_through_an_off_is_not_sent(
            self, client, fake, box, at_the_gateway, on_threads):
        """The "on" asks the controller first whether the extraction runs,
        and that question waits for the link behind a slow read. The
        sander is switched off meanwhile. The question is answered, and
        the sander was started: after the "off"."""
        fake.state.di[2] = 1
        _a_sander_on_the_network(client, box, extraction_input=2)
        fake.answer_late(SLOW_READ, 1.5)
        on_threads(client.get, f"{API}/robot/payload")
        assert _until(lambda: fake.unanswered == 1), "the read never went out"
        at_the_gateway.clear()
        answers: list = []
        t = on_threads(_send, client, "POST", f"{API}/sanding/sander/on",
                       answers, json=SANDER_ON)
        assert _until(lambda: _of_a_request("GetDI", at_the_gateway))
        time.sleep(0.2)                  # it waits for the link from here
        _an_off(client)
        t.join(20)
        fake.answer_late(SLOW_READ, 0)
        status, body = answers[0]
        assert status == 409, body
        assert body["detail"]["code"] == OFF_CODE
        assert body["detail"]["call"] == "SanderStart"
        assert "has been switched off since" in body["detail"]["message"]
        assert "stopped_again" not in body["detail"]
        assert box.calls == [STOP_AT_THE_BOX]

    def test_one_that_arrives_while_an_off_is_under_way_is_refused(
            self, client, box, a_network_sander, on_threads, monkeypatch):
        """The box has the "off" and the gateway has not finished with it.
        In which order the box would take a start now cannot be told."""
        go_on = threading.Event()
        _the_first_off_at_the_box(monkeypatch, after=lambda: go_on.wait(10))
        off = on_threads(client.post, f"{API}/sanding/sander/off")
        assert _until(lambda: STOP_AT_THE_BOX in box.calls)
        t0 = time.monotonic()
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        took = time.monotonic() - t0
        go_on.set()
        off.join(20)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == OFF_CODE
        assert r.json()["detail"]["call"] == "SanderStart"
        assert "is being switched off" in r.json()["detail"]["message"]
        assert took < AT_ONCE_S
        assert START_AT_THE_BOX not in box.calls

    def test_nor_does_one_stay_that_an_off_passed_on_its_way_to_the_box(
            self, client, box, a_network_sander, monkeypatch):
        """The route has looked and seen no "off". Before its start reaches
        the box the sander is switched off, so the box gets the stop and
        then the start. The route looks again, and tells the box to
        stop."""
        _the_start_on_its_way(monkeypatch, before=lambda: _an_off(client))
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["code"] == OFF_CODE
        assert detail["call"] == "SanderStart"
        assert detail["stopped_again"] == "ok"
        assert "told to stop again" in detail["message"]
        assert box.calls == [STOP_AT_THE_BOX, START_AT_THE_BOX,
                             STOP_AT_THE_BOX]
        assert box.target == 0
        state = client.get(f"{API}/sanding/sander").json()
        assert state["last_command"]["commanded"] == "off"
        ev = client.get(f"{API}/events?action=sanding.sander.on").json()
        assert ev["events"][0]["overtaken_by_off"] is True
        assert ev["events"][0]["stopped_again"] == "ok"

    def test_nor_one_that_was_sent_as_an_off_began(
            self, client, box, a_network_sander, on_threads, monkeypatch):
        """The "off" is still under way when the box has answered the
        start. Which of the two the box took first cannot be told from
        here."""
        go_on = threading.Event()
        _the_first_off_at_the_box(monkeypatch, after=lambda: go_on.wait(10))

        def an_off_begins():
            on_threads(client.post, f"{API}/sanding/sander/off")
            assert _until(lambda: STOP_AT_THE_BOX in box.calls)

        _the_start_on_its_way(monkeypatch, after=an_off_begins)
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        go_on.set()
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["code"] == OFF_CODE
        assert detail["stopped_again"] == "ok"
        assert box.calls[0] == START_AT_THE_BOX
        # The "off" itself, and the route's.
        assert _until(lambda: box.calls.count(STOP_AT_THE_BOX) == 2)
        assert box.target == 0

    def test_a_box_that_does_not_take_the_second_stop_is_said(
            self, client, box, a_network_sander, monkeypatch):
        def the_box_goes_quiet():
            box.answer_commands = False

        _the_start_on_its_way(monkeypatch, before=lambda: _an_off(client),
                              after=the_box_goes_quiet)
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["code"] == OFF_CODE
        assert detail["stopped_again"].startswith("error: ")
        assert "may be running" in detail["message"]
        state = client.get(f"{API}/sanding/sander").json()
        assert state["last_command"]["commanded"] == "off (failed)"

    def test_after_the_off_a_new_on_is_sent(self, client, box,
                                            a_network_sander):
        _an_off(client)
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        assert r.status_code == 200, r.text
        assert r.json()["confirmed"] is True
        assert box.calls == [STOP_AT_THE_BOX, START_AT_THE_BOX]
        assert box.target == 4000

    def test_an_on_that_follows_the_off_wins_while_the_off_waits_for_the_feed(
            self, client, box, a_network_sander, on_threads, monkeypatch):
        """The "off" has gone to the box and been answered, and the route
        now waits for the sander's feed to say that it stands still. The
        person presses "on": the later press wins, at the box and in what
        the gateway says it last commanded."""
        go_on = threading.Event()
        real = onrobot.OnRobotSander.wait_stopped
        waits: list[float] = []

        def wait_stopped(link, after, timeout_s):
            waits.append(timeout_s)
            go_on.wait(10)
            return real(link, after, timeout_s)

        monkeypatch.setattr(onrobot.OnRobotSander, "wait_stopped",
                            wait_stopped)
        off = on_threads(client.post, f"{API}/sanding/sander/off")
        assert _until(lambda: waits), "the off never waited for the feed"
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        go_on.set()
        off.join(20)
        assert r.status_code == 200, r.text
        assert box.calls == [STOP_AT_THE_BOX, START_AT_THE_BOX]
        assert box.target == 4000
        state = client.get(f"{API}/sanding/sander").json()
        assert state["last_command"]["commanded"] == "on"

    def test_at_the_same_reading_of_the_clock_it_is_not_sent(
            self, client, box, a_network_sander, monkeypatch):
        """A clock that ticks slowly gives the arrival of the "on" and the
        end of the "off" the same reading. The "on" then counts as the
        earlier one: that is the side on which nothing is sent."""
        class Clock:
            """The module's clock, standing still."""

            def __getattr__(self, name):
                return getattr(time, name)

            @staticmethod
            def monotonic():
                return 1000.0

        monkeypatch.setattr(sanding_api, "time", Clock())
        monkeypatch.setattr(sanding_api, "asked_at", lambda: 1000.0)
        _an_off(client)
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == OFF_CODE
        assert "has been switched off since" in r.json()["detail"]["message"]
        assert box.calls == [STOP_AT_THE_BOX]

    def test_where_nobody_said_when_it_was_asked_for_it_is_sent_after_the_off(
            self, client, box, a_network_sander, monkeypatch):
        """The gateway notes for every request when it arrived. These
        routes mounted without that note have nothing to hold against the
        "off", and what cannot be shown to be the earlier one is sent."""
        monkeypatch.setattr(sanding_api, "asked_at", lambda: None)
        _an_off(client)
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        assert r.status_code == 200, r.text
        assert box.calls == [STOP_AT_THE_BOX, START_AT_THE_BOX]
        assert box.target == 4000

    def test_but_not_while_the_off_is_under_way(
            self, client, box, a_network_sander, on_threads, monkeypatch):
        """That the sander is being switched off right now needs no note
        of when the "on" was asked for."""
        monkeypatch.setattr(sanding_api, "asked_at", lambda: None)
        go_on = threading.Event()
        _the_first_off_at_the_box(monkeypatch, after=lambda: go_on.wait(10))
        off = on_threads(client.post, f"{API}/sanding/sander/off")
        assert _until(lambda: STOP_AT_THE_BOX in box.calls)
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        go_on.set()
        off.join(20)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == OFF_CODE
        assert "is being switched off" in r.json()["detail"]["message"]
        assert START_AT_THE_BOX not in box.calls

    def test_what_it_remembers_is_the_off_that_followed_the_second_look(
            self, client, box, a_network_sander, monkeypatch):
        """The route has looked twice and seen no "off", so the start
        stands. While it waits for the sander's feed, the sander is
        switched off. The "off" is the later of the two: at the box, and
        in what the gateway says it last commanded."""
        real = onrobot.OnRobotSander.wait_for
        waits: list[float] = []

        def wait_for(link, predicate, timeout_s):
            waits.append(timeout_s)
            if len(waits) == 1:          # the one of the "on"
                _an_off(client)
            return real(link, predicate, timeout_s)

        monkeypatch.setattr(onrobot.OnRobotSander, "wait_for", wait_for)
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        assert r.status_code == 200, r.text
        assert r.json()["confirmed"] is False
        assert box.calls == [START_AT_THE_BOX, STOP_AT_THE_BOX]
        state = client.get(f"{API}/sanding/sander").json()
        assert state["last_command"]["commanded"] == "off"

    def test_a_stop_is_named_before_an_off(
            self, client, box, a_network_sander, monkeypatch):
        """Both came while the start was on its way. The answer names the
        stop: that is the one a client must not miss."""
        def both():
            _an_off(client)
            _a_stop(client)

        _the_start_on_its_way(monkeypatch, before=both)
        r = client.post(f"{API}/sanding/sander/on", json=SANDER_ON)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == CODE
        assert box.calls[-1] == STOP_AT_THE_BOX
        assert box.target == 0


@pytest.fixture
def outputs_set(fake, monkeypatch):
    """Every SetDO the simulator is asked for from here on, in order, as
    (output, value)."""
    seen: list[tuple[int, int]] = []
    inner = fake._rpc._dispatch

    def dispatch(method, params):
        if method == "SetDO":
            seen.append((int(params[0]), int(params[1])))
        return inner(method, params)

    monkeypatch.setattr(fake._rpc, "_dispatch", dispatch)
    return seen


ON_AT_AN_OUTPUT = {"confirm": True}


class TestAnOnThroughAnOutputThatAnOffOvertook:
    """A sander on a digital output of the controller. Its "on" and its
    "off" both go over the link, so the gateway looks for an "off" with
    the link in hand: what is sent then is sent before the next "off", and
    nothing has to be undone."""

    @pytest.fixture
    def more_settings(self):
        # The gateway starts no sander that a stop would not switch off.
        return {"safety.safe_outputs": [
            {"kind": "digital", "index": 3, "name": "sander"}]}

    def test_one_that_waited_for_the_link_through_an_off_is_not_sent(
            self, client, fake, a_sander, a_read_has_the_link,
            at_the_gateway, outputs_set, on_threads):
        """The "on" waits for the link behind a slow read. The "off" goes
        to the front, as every call of the stop path does, and is sent
        first. Then the "on" was sent: the sander ran after the "off"."""
        at_the_gateway.clear()
        answers: list = []
        t = on_threads(_send, client, "POST", f"{API}/sanding/sander/on",
                       answers, json=ON_AT_AN_OUTPUT)
        assert _until(lambda: _of_a_request("SetDO", at_the_gateway))
        time.sleep(0.2)                  # it waits for the link from here
        _an_off(client)
        t.join(20)
        status, body = answers[0]
        assert status == 409, body
        assert body["detail"]["code"] == OFF_CODE
        assert body["detail"]["call"] == "SanderStart"
        # "is being" or "has been": the "on" gets the link the moment the
        # "off" gives it back, and the "off" may still be writing down
        # what it did.
        assert "switched off" in body["detail"]["message"]
        assert "stopped_again" not in body["detail"]
        assert outputs_set == [(3, 0)]
        assert fake.state.do[3] == 0
        state = client.get(f"{API}/sanding/sander").json()
        assert state["last_command"]["commanded"] == "off"

    def test_one_that_arrives_while_an_off_is_under_way_is_refused(
            self, client, fake, asked, a_sander, outputs_set, on_threads):
        fake.answer_late("SetDO", 1.5)
        off = on_threads(client.post, f"{API}/sanding/sander/off")
        assert _until(lambda: "SetDO" in asked)
        t0 = time.monotonic()
        r = client.post(f"{API}/sanding/sander/on", json=ON_AT_AN_OUTPUT)
        took = time.monotonic() - t0
        off.join(20)
        fake.answer_late("SetDO", 0)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == OFF_CODE
        assert "is being switched off" in r.json()["detail"]["message"]
        assert took < AT_ONCE_S
        assert outputs_set == [(3, 0)]

    def test_after_the_off_a_new_on_is_sent(self, client, fake, a_sander,
                                            outputs_set):
        _an_off(client)
        r = client.post(f"{API}/sanding/sander/on", json=ON_AT_AN_OUTPUT)
        assert r.status_code == 200, r.text
        assert outputs_set == [(3, 0), (3, 1)]
        assert fake.state.do[3] == 1
        state = client.get(f"{API}/sanding/sander").json()
        assert state["last_command"]["commanded"] == "on"

    def _the_same_sander(self, client, **more):
        r = client.post(f"{API}/control", json={
            "client_id": "test", "domains": ["config", "motion"]})
        assert r.status_code == 201, r.text
        held = {"X-FWS-Control-Token": r.json()["token"]}
        r = client.put(f"{API}/sanding/hardware", headers=held, json={
            "hardware": {**SANDER, **more},
            "confirm": True, "reason": "test setup"})
        assert r.status_code == 200, r.text
        assert client.delete(f"{API}/control",
                             headers=held).status_code == 204

    @pytest.fixture
    def a_sander_with_presets(self, client):
        """The same sander, with output 4 selecting one of two speeds that
        are programmed in its control box."""
        self._the_same_sander(client, speed_control="presets",
                              speed_select_outputs=[4],
                              speed_presets_rpm=[2000, 4000])

    @pytest.fixture
    def a_sander_with_a_speed_output(self, client):
        """The same sander, with analog output 1 scaling its speed."""
        self._the_same_sander(client, speed_control="analog",
                              speed_output=1)

    def _an_on_with_a_speed_waits_through_an_off(
            self, client, at_the_gateway, on_threads, first_call):
        """An "on" that names a speed. Its first call to the controller
        (`first_call`) waits for the link, and meanwhile the sander is
        switched off. Returns the answer to the "on"."""
        at_the_gateway.clear()
        answers: list = []
        t = on_threads(_send, client, "POST", f"{API}/sanding/sander/on",
                       answers, json={"speed_rpm": 4000, "confirm": True})
        assert _until(lambda: _of_a_request(first_call, at_the_gateway))
        time.sleep(0.2)                  # it waits for the link from here
        _an_off(client)
        t.join(20)
        return answers[0]

    def test_nor_are_the_outputs_set_that_select_its_speed(
            self, client, fake, a_sander_with_presets, a_read_has_the_link,
            at_the_gateway, outputs_set, on_threads):
        """They are set first, so that the sander never starts at a stale
        selection. Of an "on" that an "off" overtook nothing is sent."""
        status, body = self._an_on_with_a_speed_waits_through_an_off(
            client, at_the_gateway, on_threads, "SetDO")
        assert status == 409, body
        assert body["detail"]["code"] == OFF_CODE
        assert outputs_set == [(3, 0)]

    def test_nor_is_the_output_set_that_scales_its_speed(
            self, client, fake, asked, a_sander_with_a_speed_output,
            a_read_has_the_link, at_the_gateway, outputs_set, on_threads):
        status, body = self._an_on_with_a_speed_waits_through_an_off(
            client, at_the_gateway, on_threads, "SetAO")
        assert status == 409, body
        assert body["detail"]["code"] == OFF_CODE
        assert "SetAO" not in asked
        assert outputs_set == [(3, 0)]

    def _the_on_at_the_controller(self, fake, monkeypatch, then):
        """The controller's answer to the sander's "on", with something
        happening right before it is given."""
        inner = fake._rpc._dispatch

        def dispatch(method, params):
            out = inner(method, params)
            if method == "SetDO" and [int(v) for v in params[:2]] == [3, 1]:
                then()
            return out

        monkeypatch.setattr(fake._rpc, "_dispatch", dispatch)

    def _an_off_comes(self, client, at_the_gateway, on_threads):
        """What starts an "off" and returns when its command is at the
        driver, waiting for the link; and whether it got that far."""
        reached: list[bool] = []

        def comes():
            on_threads(client.post, f"{API}/sanding/sander/off")
            reached.append(_until(lambda: any(
                call == "SetDO" and stop_path
                for call, stop_path, _ in at_the_gateway)))

        return comes, reached

    def test_nor_does_one_stay_that_an_off_followed_to_the_controller(
            self, client, fake, a_sander, at_the_gateway, outputs_set,
            on_threads, monkeypatch):
        """The "on" has the link and is on the wire when the "off" comes.
        The "off" follows it on the same link. The request for the "on"
        drives the output off itself all the same: its answer is then
        true whatever becomes of the other request."""
        comes, reached = self._an_off_comes(client, at_the_gateway,
                                            on_threads)
        self._the_on_at_the_controller(fake, monkeypatch, comes)
        r = client.post(f"{API}/sanding/sander/on", json=ON_AT_AN_OUTPUT)
        assert reached == [True], "the off never got to the driver"
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["code"] == OFF_CODE
        assert detail["call"] == "SanderStart"
        assert detail["stopped_again"] == "ok"
        assert "switched off again" in detail["message"]
        # The "on", and the two that switch off: the route's and the
        # "off" itself, in whichever order they got the link.
        assert _until(lambda: len(outputs_set) == 3), outputs_set
        assert outputs_set == [(3, 1), (3, 0), (3, 0)]
        assert fake.state.do[3] == 0
        state = client.get(f"{API}/sanding/sander").json()
        assert state["last_command"]["commanded"] == "off"
        ev = client.get(f"{API}/events?action=sanding.sander.on").json()
        assert ev["events"][0]["overtaken_by_off"] is True
        assert ev["events"][0]["stopped_again"] == "ok"
        assert ev["events"][0]["output"] == 3

    def test_a_controller_that_does_not_take_the_second_off_is_said(
            self, client, fake, a_sander, at_the_gateway, on_threads,
            monkeypatch):
        inner = fake._rpc._dispatch

        def dispatch(method, params):
            if method == "SetDO" and [int(v) for v in params[:2]] == [3, 0]:
                return 14                # refused, whoever sends it
            return inner(method, params)

        monkeypatch.setattr(fake._rpc, "_dispatch", dispatch)
        comes, reached = self._an_off_comes(client, at_the_gateway,
                                            on_threads)
        self._the_on_at_the_controller(fake, monkeypatch, comes)
        r = client.post(f"{API}/sanding/sander/on", json=ON_AT_AN_OUTPUT)
        assert reached == [True], "the off never got to the driver"
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["code"] == OFF_CODE
        assert detail["stopped_again"].startswith("error: ")
        assert "may be running" in detail["message"]
        assert fake.state.do[3] == 1
        state = client.get(f"{API}/sanding/sander").json()
        assert state["last_command"]["commanded"] == "off (failed)"

    def test_an_off_cancels_nothing_else(
            self, client, fake, a_sander, a_read_has_the_link,
            at_the_gateway, outputs_set, on_threads):
        """Another output, asked for before the "off" and still waiting
        for the link, is set after it. The "off" is one call of the stop
        path and no stop."""
        at_the_gateway.clear()
        answers: list = []
        t = on_threads(_send, client, "PUT",
                       f"{API}/io/digital/outputs/5", answers,
                       json=OUTPUT_ON)
        assert _until(lambda: _of_a_request("SetDO", at_the_gateway))
        time.sleep(0.2)                  # it waits for the link from here
        _an_off(client)
        t.join(20)
        status, body = answers[0]
        assert status == 200, body
        assert outputs_set == [(3, 0), (5, 1)]


class TestTheOffItself:
    def test_with_a_box_and_an_output_both_are_switched_before_it_waits(
            self, client, fake, box, asked, on_threads, monkeypatch):
        """The feed of a sander that does not stop is waited for three
        seconds. The output is not what waits for that."""
        _a_sander_on_the_network(
            client, box, sander_output={"kind": "digital", "index": 3})
        go_on = threading.Event()
        real = onrobot.OnRobotSander.wait_stopped
        waits: list[float] = []

        def wait_stopped(link, after, timeout_s):
            waits.append(timeout_s)
            go_on.wait(10)
            return real(link, after, timeout_s)

        monkeypatch.setattr(onrobot.OnRobotSander, "wait_stopped",
                            wait_stopped)
        asked.clear()
        off = on_threads(client.post, f"{API}/sanding/sander/off")
        assert _until(lambda: waits), "the off never waited for the feed"
        sent = list(asked)
        go_on.set()
        off.join(20)
        assert "SetDO" in sent
        assert box.calls == [STOP_AT_THE_BOX]


class TestALookWithTheLinkInHand:
    """_call takes a `first`: called with the link in hand, right before
    the command is sent. It is how a command is held against something
    that goes over the same link and is no stop (the sander's "off")."""

    def test_it_is_called_with_the_link_in_hand(self, driver, asked):
        held: list[bool] = []
        driver._call("SetDO", 1, 1, 0, 0,
                     first=lambda: held.append(driver._lock._held))
        assert held == [True]
        assert asked == ["SetDO"]

    def test_what_it_raises_goes_to_the_caller_and_nothing_is_sent(
            self, driver, asked):
        class No(Exception):
            pass

        def no():
            raise No

        with pytest.raises(No):
            driver._call("SetDO", 1, 1, 0, 0, first=no)
        assert asked == []
        # And the link is given back.
        driver._call("SetDO", 1, 1, 0, 0)
        assert asked == ["SetDO"]

    def test_a_stop_is_looked_for_before_it(
            self, driver, asked, at_the_driver, the_link_is_taken):
        """The command waits for the link and a stop goes through. With
        the link in hand the driver looks for a stop first: what a stop
        overtook is refused as that, and the caller's own look is not
        asked."""
        looked: list[int] = []
        t, box = _in_a_thread(_asked_for(lambda: driver._call(
            "SetDO", 3, 1, 0, 0, first=lambda: looked.append(1))))
        assert _until(lambda: "SetDO" in at_the_driver)
        time.sleep(0.1)                  # it waits for the link from here
        _a_stop_runs(driver)
        t.join(10)
        assert isinstance(box.get("err"), Overtaken), box
        assert looked == []
        assert asked == [SLOW_COMMAND, "StopMotion"]


class TestWhenTheWorkWasAskedFor:
    def test_it_can_be_read(self):
        assert driver_mod.asked_at() is None
        before = time.monotonic()
        with asked_now():
            at = driver_mod.asked_at()
            with asked_now():            # one inside another: the outer's
                assert driver_mod.asked_at() == at
        assert before <= at <= time.monotonic()
        assert driver_mod.asked_at() is None


VALVE = {"name": "valve", "source": "machine", "kind": "coil", "index": 0,
         "writable": True, "safe_value": 0}


class TestAWriteToAModbusDevice:
    """It goes to the device and not to the controller. The gateway looks
    for a stop with the device in hand: what a stop writes to that device
    waits for the same hand, so it comes after this write or instead of
    it."""

    @pytest.fixture
    def machine(self):
        with FakeModbusDevice() as d:
            yield d

    @pytest.fixture
    def more_settings(self, machine):
        return {"modbus.devices": [{
            "name": "machine", "host": machine.host, "port": machine.port,
            "timeout_s": 0.5, "read_only": False}]}

    @pytest.fixture
    def a_valve(self, client):
        """An output on the device that a stop drives to 0."""
        r = client.put(f"{API}/io/signals", json={
            "signals": [VALVE], "reason": "test wiring", "confirm": True})
        assert r.status_code == 200, r.text

    def test_one_that_waited_through_a_stop_is_not_sent(
            self, client, machine, a_valve, on_threads, monkeypatch):
        device = app_mod.modbus_pool.client("machine")
        at_the_device = threading.Event()
        real = device.write

        def write(*args, **kwargs):
            at_the_device.set()
            return real(*args, **kwargs)

        monkeypatch.setattr(device, "write", write)
        answers: list = []
        with device._lock:           # the device is busy with something else
            t = on_threads(_send, client, "PUT", f"{API}/signals/valve",
                           answers, json=OUTPUT_ON)
            assert at_the_device.wait(4)
            time.sleep(0.2)          # it waits for the device from here
            stop = on_threads(client.post, f"{API}/motion/stop")
            assert _until(app_mod.driver._lock.reserved)
        t.join(20)
        stop.join(20)
        status, body = answers[0]
        assert status == 409, body
        assert body["detail"]["code"] == CODE
        assert body["detail"]["call"] == "ModbusWrite"
        # What the stop wrote is there (a stop drives its outputs twice),
        # and what the request asked for is not.
        assert _until(lambda: ("coil", 0, 0) in machine.writes)
        assert set(machine.writes) == {("coil", 0, 0)}, machine.writes
        assert machine.coils[0] == 0

    def test_one_that_arrives_while_a_stop_runs_is_refused(
            self, client, fake, asked, machine, a_valve, on_threads):
        fake.answer_late("StopMotion", 1.5)
        on_threads(client.post, f"{API}/motion/stop")
        assert _until(lambda: "StopMotion" in asked)
        t0 = time.monotonic()
        r = client.put(f"{API}/signals/valve", json=OUTPUT_ON)
        took = time.monotonic() - t0
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == CODE
        assert r.json()["detail"]["call"] == "ModbusWrite"
        assert "a stop is running" in r.json()["detail"]["message"]
        assert took < AT_ONCE_S
        assert ("coil", 0, 1) not in machine.writes

    def test_after_the_stop_a_new_write_is_sent(self, client, machine,
                                                a_valve):
        _a_stop(client)
        r = client.put(f"{API}/signals/valve", json=OUTPUT_ON)
        assert r.status_code == 200, r.text
        assert machine.writes[-1] == ("coil", 0, 1)

    def test_the_look_is_taken_with_the_device_in_hand(self, machine):
        device = ModbusClient(machine.host, machine.port, timeout=0.5)
        held: list[bool] = []
        device.write("coil", 3, 1,
                     first=lambda: held.append(device._lock.locked()))
        assert held == [True]
        assert machine.writes == [("coil", 3, 1)]

    def test_and_what_it_refuses_is_not_sent(self, machine):
        device = ModbusClient(machine.host, machine.port, timeout=0.5)

        def no():
            raise Overtaken("ModbusWrite", running=True)

        with pytest.raises(Overtaken):
            device.write("coil", 3, 1, first=no)
        assert machine.writes == [] and machine.requests == 0
        assert not device._lock.locked()
        device.write("coil", 3, 1)
        assert machine.writes == [("coil", 3, 1)]


SERVICE_KEY = "service-test-key"
SHELL = {"command": "echo hi", "confirm": True}
RESTART = {"confirm": True, "i_understand_the_arm_may_move_or_stop": True}
REBOOT = {"confirm": True, "i_have_physical_or_switched_power": True}
FILE = {"path": "new.lua", "content_base64": "LS0gbmV3Cg==", "confirm": True}


class TestACommandToAServiceOfTheController:
    """The controller's shell and its file service are reached over
    connections of their own, where the configuration turns them on. A
    command for one of them is held against a stop after the login, right
    before it is sent."""

    @pytest.fixture
    def services(self):
        ftp = FakeFtpServer(files={"/fruser/old.lua": b"-- old\n"})
        shell = FakeTelnetServer(password="s3cret",
                                 handler=qnx_like_handler())
        with ftp, shell:
            yield {"ftp": ftp, "shell": shell}

    @pytest.fixture
    def more_settings(self, services, tmp_path):
        # The gateway does not start with these services on and no keys.
        keys = tmp_path / "keys"
        keys.write_text(f"{SERVICE_KEY}  test\n")
        return {
            "auth.api_keys_file": str(keys),
            "services.ftp_enabled": True,
            "services.shell_enabled": True,
            "services.ftp_port": services["ftp"].port,
            "services.shell_port": services["shell"].port,
            "services.shell_user": "root",
            "services.shell_password": "s3cret",
            "services.shell_prompt": "#",
            "services.shell_restart_command": "echo restarted",
            "services.shell_reboot_command": "echo rebooted",
            "services.connect_timeout_s": 30.0,
            "services.command_timeout_s": 30.0,
        }

    @pytest.fixture
    def keyed(self, client):
        client.headers["X-API-Key"] = SERVICE_KEY
        return client

    @pytest.fixture
    def a_stop_comes_after_the_login(self, keyed, monkeypatch):
        """The gateway has logged in to the service. Before it sends
        anything there, a whole stop runs."""
        shell_login = shell_mod.ShellClient.login
        ftp_connect = ftp_mod.FtpClient.connect

        def login(shell):
            shell_login(shell)
            _a_stop(keyed)

        def connect(ftp):
            ftp_connect(ftp)
            _a_stop(keyed)

        monkeypatch.setattr(shell_mod.ShellClient, "login", login)
        monkeypatch.setattr(ftp_mod.FtpClient, "connect", connect)

    @pytest.mark.parametrize("route, body, call, command", [
        ("/controller/shell", SHELL, "ShellCommand", "echo hi"),
        ("/controller/restart", RESTART, "ControllerRestart",
         "echo restarted"),
        ("/controller/reboot", REBOOT, "ControllerReboot", "echo rebooted"),
    ])
    def test_a_command_on_the_shell_is_not_sent(
            self, keyed, services, a_stop_comes_after_the_login, route,
            body, call, command):
        r = keyed.post(f"{API}{route}", json=body)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == CODE
        assert r.json()["detail"]["call"] == call
        assert "a stop has run since" in r.json()["detail"]["message"]
        assert command not in services["shell"].commands_seen

    def test_and_the_record_says_that_it_was_not(
            self, keyed, services, a_stop_comes_after_the_login):
        """The entry is written before the command runs, so that one which
        hangs the shell has left a trace. One that was never sent gets a
        second entry that says so."""
        keyed.post(f"{API}/controller/shell", json=SHELL)
        ev = keyed.get(f"{API}/events?action=controller.shell").json()
        said = [e for e in ev["events"] if e["command"] == "echo hi"]
        # The newer one first.
        assert [e.get("sent") for e in said] == [False, None], said
        assert said[0]["overtaken_by_stop"] is True

    def test_a_question_on_the_shell_is_asked(
            self, keyed, services, a_stop_comes_after_the_login):
        r = keyed.get(f"{API}/controller/processes")
        assert r.status_code == 200, r.text
        assert "pidin" in services["shell"].commands_seen

    def test_a_file_is_not_written(self, keyed, services,
                                   a_stop_comes_after_the_login):
        r = keyed.put(f"{API}/controller/files", json=FILE)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == CODE
        assert r.json()["detail"]["call"] == "FtpWrite"
        assert services["ftp"].uploaded == {}

    def test_nor_deleted(self, keyed, services,
                         a_stop_comes_after_the_login):
        r = keyed.delete(f"{API}/controller/files",
                         params={"path": "old.lua", "confirm": True})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == CODE
        assert r.json()["detail"]["call"] == "FtpDelete"
        assert services["ftp"].deleted == []

    def test_a_file_is_still_listed_and_read(
            self, keyed, services, a_stop_comes_after_the_login):
        r = keyed.get(f"{API}/controller/files")
        assert r.status_code == 200, r.text
        r = keyed.get(f"{API}/controller/files/download",
                      params={"path": "old.lua"})
        assert r.status_code == 200, r.text

    def test_after_the_stop_they_are_sent(self, keyed, services):
        _a_stop(keyed)
        assert keyed.post(f"{API}/controller/shell",
                          json=SHELL).status_code == 200
        assert keyed.post(f"{API}/controller/restart",
                          json=RESTART).status_code == 200
        assert keyed.post(f"{API}/controller/reboot",
                          json=REBOOT).status_code == 200
        assert keyed.put(f"{API}/controller/files",
                         json=FILE).status_code == 200
        assert keyed.delete(f"{API}/controller/files", params={
            "path": "old.lua", "confirm": True}).status_code == 200
        # Without the line the gateway sends after each, to see its end.
        assert [c for c in services["shell"].commands_seen
                if "__fws_end" not in c] == [
            "echo hi", "echo restarted", "echo rebooted"]
        assert services["ftp"].uploaded == {"/fruser/new.lua": b"-- new\n"}
        assert services["ftp"].deleted == ["/fruser/old.lua"]


SANDER = {"compliance": "active_flange", "device": "test flange",
          "force_min_n": 5, "force_max_n": 100, "stroke_mm": 35,
          "tool_mass_kg": 5.2, "robot_payload_kg": 20,
          "pad_diameter_mm": 127, "orbit_mm": 5,
          "speed_min_rpm": 1000, "speed_max_rpm": 10000,
          "sander_output": {"kind": "digital", "index": 3},
          "extraction_input": None}


@pytest.fixture
def a_sander(client):
    """A sander on digital output 3, as the sanding page sets one up."""
    r = client.post(f"{API}/control", json={
        "client_id": "test", "domains": ["config", "motion"]})
    assert r.status_code == 201, r.text
    held = {"X-FWS-Control-Token": r.json()["token"]}
    r = client.put(f"{API}/sanding/hardware", headers=held, json={
        "hardware": SANDER, "confirm": True, "reason": "test setup"})
    assert r.status_code == 200, r.text
    assert client.delete(f"{API}/control", headers=held).status_code == 204


class TestWhatIsNeverRefused:
    """While a stop runs, and right after it."""

    @pytest.fixture
    def a_stop_is_running(self, client, fake, asked, on_threads):
        fake.answer_late("StopMotion", 1.5)
        on_threads(client.post, f"{API}/motion/stop")
        assert _until(lambda: "StopMotion" in asked)

    @pytest.mark.parametrize("route", ["/motion/stop", "/safety/stop",
                                       "/execution/stop"])
    def test_another_stop(self, client, a_stop_is_running, route):
        r = client.post(f"{API}{route}")
        assert r.status_code == 200, r.text

    def test_stops_in_a_row_from_one_client(self, client, asked):
        for _ in range(4):
            for route in ("/motion/stop", "/execution/stop", "/safety/stop"):
                assert client.post(f"{API}{route}").status_code == 200
        assert asked.count("StopMotion") == 12

    def test_switching_the_sander_off(self, client, a_sander, asked,
                                      on_threads, a_stop_is_running):
        """A dozen of them, as the programs that watch a run send them
        after a stop."""
        answers: list = []
        offs = [on_threads(_send, client, "POST",
                           f"{API}/sanding/sander/off", answers)
                for _ in range(12)]
        for t in offs:
            t.join(20)
        assert [status for status, _ in answers] == [200] * 12
        assert {body["result"] for _, body in answers} == {"ok"}
        assert asked.count("SetDO") == 12

    def test_switching_a_sander_on_the_network_off(
            self, client, box, a_network_sander, a_stop_is_running):
        r = client.post(f"{API}/sanding/sander/off")
        assert r.status_code == 200, r.text
        assert r.json()["result"] == "ok"
        # The stop's own, and this one.
        assert _until(lambda: box.calls == [STOP_AT_THE_BOX] * 2), box.calls

    def test_the_heartbeat_of_a_lease_and_its_release(self, client,
                                                      a_stop_is_running):
        r = client.post(f"{API}/control", json={
            "client_id": "test", "domains": ["motion"]})
        assert r.status_code == 201, r.text
        held = {"X-FWS-Control-Token": r.json()["token"]}
        assert client.post(f"{API}/control/heartbeat",
                           headers=held).status_code == 200
        assert client.delete(f"{API}/control", headers=held).status_code == 204


class TestWhatAStopSends:
    """Nothing but a stop gets the link while one runs, so a step of the
    routine that went as an ordinary call would wait for the routine to
    end. Each of its calls is a call of the stop path."""

    @pytest.mark.parametrize("route", ["/motion/stop", "/safety/stop",
                                       "/execution/stop"])
    def test_every_call_of_a_stop_is_on_the_stop_path(
            self, client, fake, a_sander, at_the_gateway, route):
        fake.state.program_state = 2
        at_the_gateway.clear()
        assert client.post(f"{API}{route}").status_code == 200
        of_the_stop = [(name, stop_path) for name, stop_path, thread
                       in at_the_gateway
                       if thread.startswith(("fws-stop", "stop-"))]
        assert of_the_stop, at_the_gateway
        assert [name for name, stop_path in of_the_stop if not stop_path] == []
        assert "StopMotion" in [name for name, _ in of_the_stop]


class TestWhenARequestArrived:
    def test_the_gateway_notes_it_for_what_the_request_sends(self, client,
                                                             monkeypatch):
        noted: list[float | None] = []
        real = app_mod.driver._call

        def noting(method, *args, **kwargs):
            if method == SLOW_READ:
                noted.append(driver_mod._asked.get())
            return real(method, *args, **kwargs)

        monkeypatch.setattr(app_mod.driver, "_call", noting)
        t0 = time.monotonic()
        assert client.get(f"{API}/robot/payload").status_code == 200
        t1 = time.monotonic()
        assert len(noted) == 1
        assert noted[0] is not None and t0 <= noted[0] <= t1

    def test_on_a_stop_thread_too(self, client, monkeypatch):
        noted: list[float | None] = []
        real = app_mod.driver._call

        def noting(method, *args, **kwargs):
            if method == "StopMotion":
                noted.append(driver_mod._asked.get())
            return real(method, *args, **kwargs)

        monkeypatch.setattr(app_mod.driver, "_call", noting)
        t0 = time.monotonic()
        assert client.post(f"{API}/motion/stop").status_code == 200
        assert len(noted) == 1
        assert noted[0] is not None and t0 <= noted[0] <= time.monotonic()

    def test_what_the_gateway_does_by_itself_has_none(self, client,
                                                      monkeypatch):
        """The fault poll and the checks in the background."""
        noted: list[tuple[str, float | None]] = []
        real = app_mod.driver._call

        def noting(method, *args, **kwargs):
            noted.append((threading.current_thread().name,
                          driver_mod._asked.get()))
            return real(method, *args, **kwargs)

        monkeypatch.setattr(app_mod.driver, "_call", noting)
        assert _until(lambda: len(noted) >= 3, timeout=10.0), noted
        assert {when for _, when in noted} == {None}, noted
