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

The answer is 409 with `detail.code` "overtaken_by_stop". A stop, switching
the sander off, the heartbeat of a lease and its release send nothing that
can be refused this way.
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

from fws import app as app_mod
from fws import config as config_mod
from fws import driver as driver_mod
from fws import stopping
from fws.driver import (
    LockBusy,
    Overtaken,
    RobotDriver,
    RobotError,
    TransportError,
    asked_now,
)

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
def client(fake, tmp_path):
    """A gateway on the simulator, started, its first sweep done."""
    fake.state.payload_kg = 2.5
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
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
