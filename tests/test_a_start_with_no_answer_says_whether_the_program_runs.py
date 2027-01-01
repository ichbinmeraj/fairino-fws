"""A start whose answer was lost says whether the program runs.

A command is sent once (tests/test_a_command_is_put_once.py). When the
answer to ProgramRun does not come back, or cannot be read, the gateway
does not send the start again, and it said only that nobody knows whether
the controller carried it out. Whoever asked for the start was left to
find out whether the arm moves.

OBSERVED on an FR20 on robot software 3.9.8 (28 Dec 2026), once: a
ProgramRun sent a few seconds after a load that the controller had answered
was answered "HTTP 408 Request Timeout" by the controller's own server. The
program did not run, and the same start was taken about ten minutes later.
Why it answered so, and whether a start answered so is ever carried out, is
not known.

So the gateway looks for the program as it does after a start that was
answered, for the same time. Seen running, the program runs, whatever
became of the answer: the start is answered as a start, and says that its
own answer was lost. Not seen running, the answer is 503, as for any call
the controller did not answer, and says what the controller reports the
program as. Where that cannot be read either, it says so. It sends nothing
a second time.

The simulator answers a call with an HTTP status for these tests
(FakeController.answer_with_http), which starts nothing, and late for the
start that is carried out and not answered in time (answer_late).
Everything here runs on the simulator.
"""
from __future__ import annotations

import contextlib
import pathlib
import threading
import time
import xmlrpc.client

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import programs_api
from fws.driver import (
    ControllerFault,
    Overtaken,
    RobotDriver,
    TransportError,
    Unreadable,
)
from fws.testing import FakeController

API = "/api/v1"
LUA = "-- a test program, no motion\nlocal x = 1\n"
ONE = "/fruser/one.lua"
NOT_KNOWN = "It is not known whether the controller carried it out."
ANSWERED_408 = ("ProgramRun: the answer could not be read "
                "(HTTP 408 Request Timeout).")
TIMED_OUT = "ProgramRun: transport error: timed out."
STATE_408 = ("GetProgramState: the answer could not be read "
             "(HTTP 408 Request Timeout)")
#: The watch for a started program in most of these tests, which wait it
#: out (a_short_watch).
SHORT_S = 0.3


def _not_seen(said: str, seconds: str = f"{SHORT_S:g}",
              state: str = "stopped") -> str:
    """The answer to a start that got no answer and was not seen running."""
    return (f"{said} In the {seconds} s after it the program was not seen "
            f"running: the controller reports it as {state}. Whether the "
            f"controller starts it later is not known. The start was not "
            f"sent again. Read GET /api/v1/execution before another start.")


def _not_read(said: str, why: str) -> str:
    """The same where the program's state could not be read either."""
    return (f"{said} {NOT_KNOWN} What the program is doing could not be "
            f"read either ({why}). The start was not sent again. Treat the "
            f"arm as moving until GET /api/v1/execution says what the "
            f"program is doing.")


def _note(said: str) -> str:
    """What a start says that was seen running and got no answer."""
    return (f"No answer to the start itself could be read "
            f"({said.rstrip('.')}). The program was seen running right "
            f"afterwards, so it is reported as started. The start was sent "
            f"once.")


def _until(what, within_s: float = 3.0) -> bool:
    deadline = time.monotonic() + within_s
    while time.monotonic() < deadline:
        if what():
            return True
        time.sleep(0.02)
    return bool(what())


def _refused(d, **how) -> HTTPException:
    with pytest.raises(HTTPException) as refused:
        programs_api.run_on_controller(d, **how)
    return refused.value


def _looks(d, monkeypatch) -> list[dict]:
    """How each look at the program's state is put to this driver, from
    here on."""
    given: list[dict] = []
    real = d._call

    def call(method, *args, **how):
        if method == "GetProgramState":
            given.append(dict(how))
        return real(method, *args, **how)

    monkeypatch.setattr(d, "_call", call)
    return given


@pytest.fixture(autouse=True)
def a_short_watch(monkeypatch):
    """A started program is looked for during RUN_CONFIRM_S, and a start
    that is not seen running waits that out. 0.3 s here; the value is what
    the gateway ships with."""
    shipped = programs_api.RUN_CONFIRM_S
    monkeypatch.setattr(programs_api, "RUN_CONFIRM_S", SHORT_S)
    return shipped


@pytest.fixture
def one_is_loaded(fake):
    fake.state.loaded_program = ONE
    return fake


@pytest.fixture
def asked_from_the_start(driver, asked):
    """What the simulator is asked from here on (`asked`), by a driver that
    knows which robot software this is. It asks that once, before its first
    command, and a gateway has asked long before anybody starts a
    program."""
    assert driver.detect_firmware() is not None
    asked.clear()
    return asked


# ------------------------------------------------------------ the simulator
class TestWhatTheSimulatorDoesWithSuchAStart:
    """What the rest of this file goes by."""

    def test_answered_with_an_http_status_it_starts_nothing(
            self, one_is_loaded, driver):
        fake = one_is_loaded
        fake.answer_with_http("ProgramRun")
        with pytest.raises(Unreadable) as caught:
            driver._call("ProgramRun")
        assert str(caught.value) == f"{ANSWERED_408} {NOT_KNOWN}"
        assert caught.value.maybe_carried_out is True
        assert fake.state.program_state == 1
        assert "ProgramRun" not in [name for name, _ in fake.calls]

    def test_answered_late_it_is_carried_out_when_its_answer_goes(
            self, one_is_loaded):
        fake = one_is_loaded
        fake.answer_late("ProgramRun", 0.6)
        impatient = RobotDriver(fake.host, timeout=0.2, port=fake.rpc_port)
        with pytest.raises(TransportError) as caught:
            impatient._call("ProgramRun")
        assert str(caught.value) == f"{TIMED_OUT} {NOT_KNOWN}"
        assert caught.value.maybe_carried_out is True
        assert fake.state.program_state == 1
        assert _until(lambda: fake.state.program_state == 2)


# ---------------------------------------------------------------- the start
class TestAStartTheControllerAnsweredWithAnHttpStatus:
    """What was seen on the FR20: the program did not run."""

    @pytest.fixture
    def refused(self, one_is_loaded, driver, asked_from_the_start):
        one_is_loaded.answer_with_http("ProgramRun")
        return _refused(driver)

    def test_it_answers_503(self, refused):
        assert refused.status_code == 503

    def test_it_says_what_the_controller_answered(self, refused):
        assert refused.detail.startswith(ANSWERED_408)

    def test_it_says_what_the_program_was_seen_doing(self, refused):
        assert refused.detail == _not_seen(ANSWERED_408)

    def test_it_does_not_say_that_nobody_knows_what_became_of_it(
            self, refused):
        """What can be known has been looked for, and what is left is
        said as what it is: whether it starts later."""
        assert NOT_KNOWN not in refused.detail

    def test_the_call_is_named_once(self, refused):
        assert refused.detail.count("ProgramRun") == 1

    def test_the_start_is_not_sent_a_second_time(self, refused, fake, asked):
        assert fake.http_answers == [("ProgramRun", 408)]
        assert "ProgramRun" not in asked     # none came after the first
        assert fake.state.program_state == 1

    def test_the_program_is_looked_for_and_nothing_else_is_asked(
            self, refused, asked):
        assert len(asked) >= 2
        assert set(asked) == {"GetProgramState"}

    def test_it_is_raised_from_what_the_driver_said(self, refused):
        """The gateway looks behind a route's answer for the driver's
        error (a command that a stop overtook)."""
        assert isinstance(refused.__cause__, Unreadable)

    def test_the_same_start_sent_again_is_taken(self, refused, fake, driver):
        assert programs_api.run_on_controller(driver) is True
        assert fake.state.program_state == 2


class TestWhoeverTakesNotSeenForAnAnswer:
    """After a start that was answered, a program that is not seen running
    may have finished at once, and a route that says so asks for False
    (strict=False). After a start that was not answered it may not have
    been taken at all, and that is no False."""

    def test_is_told_the_same(self, one_is_loaded, driver):
        one_is_loaded.answer_with_http("ProgramRun")
        refused = _refused(driver, strict=False)
        assert refused.status_code == 503
        assert refused.detail == _not_seen(ANSWERED_408)


class TestTheWatchIsTheOneOfAnyStart:
    def test_it_is_as_long(self, one_is_loaded, driver, monkeypatch,
                           a_short_watch):
        assert a_short_watch == 1.5
        monkeypatch.setattr(programs_api, "RUN_CONFIRM_S", a_short_watch)
        one_is_loaded.answer_with_http("ProgramRun")
        began = time.monotonic()
        refused = _refused(driver)
        took = time.monotonic() - began
        assert 1.4 < took < 4.0, took
        assert refused.detail == _not_seen(ANSWERED_408, seconds="1.5")

    def test_a_program_that_stands_at_a_pause_counts_as_started(
            self, one_is_loaded, monkeypatch):
        """As after a start that was answered: a program can pause at its
        first line."""
        fake = one_is_loaded
        monkeypatch.setattr(programs_api, "RUN_CONFIRM_S", 3.0)

        def started_and_paused():
            # As answer_late() does with a start: carried out when its late
            # answer goes. This one leaves the program at a pause, and it
            # is never running on the way there.
            time.sleep(0.5)
            fake.state.program_state = 3
            return 0

        monkeypatch.setitem(fake._rpc.funcs, "ProgramRun", started_and_paused)
        impatient = RobotDriver(fake.host, timeout=0.2, port=fake.rpc_port)
        assert programs_api.run_on_controller(impatient) is True
        assert fake.state.program_state == 3


class TestAStartThatWasCarriedOutAndNotAnswered:
    """Not seen on a controller. The simulator carries a start out when its
    late answer goes, so the program runs a moment after the gateway gave
    up waiting for that answer."""

    @pytest.fixture
    def impatient(self, one_is_loaded, monkeypatch):
        # Seen running ends the watch, so a long one costs nothing here.
        monkeypatch.setattr(programs_api, "RUN_CONFIRM_S", 3.0)
        one_is_loaded.answer_late("ProgramRun", 0.5)
        return RobotDriver(one_is_loaded.host, timeout=0.2,
                           port=one_is_loaded.rpc_port)

    def test_it_was_seen_running_and_that_is_the_answer(self, impatient,
                                                        fake):
        assert programs_api.run_on_controller(impatient) is True
        assert fake.state.program_state == 2

    def test_the_caller_is_given_what_became_of_the_starts_own_answer(
            self, impatient):
        lost: list[str] = []
        assert programs_api.run_on_controller(impatient, lost=lost) is True
        assert lost == [TIMED_OUT]

    def test_also_the_caller_that_takes_not_seen_for_an_answer(
            self, impatient):
        lost: list[str] = []
        assert programs_api.run_on_controller(
            impatient, strict=False, lost=lost) is True
        assert lost == [TIMED_OUT]

    def test_the_start_is_sent_once(self, impatient, fake):
        programs_api.run_on_controller(impatient)
        assert _until(lambda: fake.unanswered == 0)
        assert [name for name, _ in fake.calls].count("ProgramRun") == 1

    def test_a_start_that_was_answered_gives_no_such_words(
            self, one_is_loaded, driver):
        lost: list[str] = []
        assert programs_api.run_on_controller(driver, lost=lost) is True
        assert lost == []


class TestAStartThatIsCarriedOutAfterTheWatch:
    """Why the answer says that it is not known whether the controller
    starts the program later. Not seen on a controller."""

    def test_the_answer_was_right_when_it_was_given(self, one_is_loaded):
        fake = one_is_loaded
        fake.answer_late("ProgramRun", 1.2)
        impatient = RobotDriver(fake.host, timeout=0.2, port=fake.rpc_port)
        refused = _refused(impatient)
        assert refused.status_code == 503
        assert refused.detail == _not_seen(TIMED_OUT)
        assert fake.state.program_state == 1
        assert _until(lambda: fake.state.program_state == 2)


class TestWhenTheProgramsStateCannotBeReadEither:
    def _said(self, driver) -> str:
        refused = _refused(driver)
        assert refused.status_code == 503
        return refused.detail

    def test_an_answer_that_cannot_be_read(self, one_is_loaded, driver):
        one_is_loaded.answer_with_http("ProgramRun")
        one_is_loaded.answer_with_http("GetProgramState", times=1000)
        assert self._said(driver) == _not_read(ANSWERED_408, STATE_408)

    def test_a_refusal(self, one_is_loaded, driver):
        one_is_loaded.answer_with_http("ProgramRun")
        one_is_loaded.fail_once("GetProgramState", -3, "busy", times=1000)
        assert self._said(driver) == _not_read(
            ANSWERED_408, "GetProgramState: fault -3: busy")

    @pytest.mark.parametrize("answer", [[0], [0, "running"], [0, True]])
    def test_an_answer_without_a_state(self, one_is_loaded, driver,
                                       monkeypatch, answer):
        fake = one_is_loaded
        fake.answer_with_http("ProgramRun")
        monkeypatch.setitem(fake._rpc.funcs, "GetProgramState",
                            lambda: answer)
        assert self._said(driver) == _not_read(
            ANSWERED_408, "GetProgramState gave no state")

    @pytest.mark.parametrize("answer", [14, [14], [14, 1]])
    def test_an_error_code_in_place_of_a_state(self, one_is_loaded, driver,
                                               monkeypatch, answer):
        """As a controller in a fault answers many of its getters."""
        fake = one_is_loaded
        fake.answer_with_http("ProgramRun")
        monkeypatch.setitem(fake._rpc.funcs, "GetProgramState",
                            lambda: answer)
        assert self._said(driver) == _not_read(
            ANSWERED_408, "GetProgramState returned error 14")

    def test_a_state_the_gateway_has_no_word_for(self, one_is_loaded, driver,
                                                 monkeypatch):
        fake = one_is_loaded
        fake.answer_with_http("ProgramRun")
        monkeypatch.setitem(fake._rpc.funcs, "GetProgramState",
                            lambda: [0, 4])
        assert self._said(driver) == _not_seen(ANSWERED_408, state="state 4")

    def test_one_look_that_came_through_is_enough(self, one_is_loaded,
                                                  driver):
        one_is_loaded.answer_with_http("ProgramRun")
        one_is_loaded.answer_with_http("GetProgramState", times=1)
        assert self._said(driver) == _not_seen(ANSWERED_408)

    def test_also_when_the_looks_after_it_do_not(self, one_is_loaded, driver,
                                                 monkeypatch):
        fake = one_is_loaded
        fake.answer_with_http("ProgramRun")
        looks: list[int] = []

        def once_and_then_no_more():
            looks.append(1)
            if len(looks) == 1:
                return [0, 1]
            raise xmlrpc.client.Fault(-3, "busy")

        monkeypatch.setitem(fake._rpc.funcs, "GetProgramState",
                            once_and_then_no_more)
        assert self._said(driver) == _not_seen(ANSWERED_408)
        assert len(looks) >= 2

    def test_the_start_is_not_sent_a_second_time(self, one_is_loaded,
                                                 driver, asked):
        fake = one_is_loaded
        fake.answer_with_http("ProgramRun")
        fake.answer_with_http("GetProgramState", times=1000)
        self._said(driver)
        assert [m for m, _ in fake.http_answers].count("ProgramRun") == 1
        assert "ProgramRun" not in asked


class TestTheLooksDoNotWaitLong:
    """They are made for a message, after a call that has already failed."""

    def test_not_for_an_answer_that_is_late(self, one_is_loaded, driver,
                                            monkeypatch):
        fake = one_is_loaded
        monkeypatch.setattr(programs_api, "READ_BACK_S", 0.3)
        fake.answer_with_http("ProgramRun")
        fake.answer_late("GetProgramState", 2.0)
        began = time.monotonic()
        refused = _refused(driver)           # this driver waits 3 s
        took = time.monotonic() - began
        assert took < 1.5, took
        assert refused.detail == _not_read(
            ANSWERED_408, "GetProgramState: transport error: timed out")
        # A wait that was cut short says nothing about the link.
        assert driver._consecutive_transport_failures == 0

    def test_and_not_for_their_turn(self, one_is_loaded, driver,
                                    monkeypatch):
        """The same two seconds as the question after a load, where any
        other call waits ten for its turn on the link."""
        given = _looks(driver, monkeypatch)
        one_is_loaded.answer_with_http("ProgramRun")
        _refused(driver)
        assert programs_api.READ_BACK_S == 2.0
        assert given and all(
            how == {"lock_wait_s": 2.0, "timeout_s": 2.0} for how in given)

    def test_after_a_start_that_was_answered_they_are_put_as_before(
            self, one_is_loaded, driver, monkeypatch):
        given = _looks(driver, monkeypatch)
        assert programs_api.run_on_controller(driver) is True
        assert given == [{}]


class TestAStartThatIsNotWatched:
    """A program too short to be seen running is not looked for after a
    start that was answered (expect_running=False), so there is nothing to
    look for after one that was not."""

    def test_it_says_that_nobody_knows(self, one_is_loaded, driver,
                                       asked_from_the_start):
        one_is_loaded.answer_with_http("ProgramRun")
        refused = _refused(driver, expect_running=False)
        assert refused.status_code == 503
        assert refused.detail == f"{ANSWERED_408} {NOT_KNOWN}"
        assert isinstance(refused.__cause__, Unreadable)
        assert asked_from_the_start == []


class TestAStartThatWasNotSent:
    """Nothing went out, so there is nothing to look for."""

    def test_a_controller_that_went_away(self, monkeypatch):
        with FakeController(jog_start_latency_s=0.05,
                            transfer_port_delay_s=0.05) as gone:
            d = RobotDriver(gone.host, timeout=1.0, port=gone.rpc_port,
                            offline_after_failures=0)
            assert d.detect_firmware() is not None
        put: list[str] = []                  # nothing listens there now
        real = d._call

        def call(method, *args, **how):
            put.append(method)
            return real(method, *args, **how)

        monkeypatch.setattr(d, "_call", call)
        refused = _refused(d)
        assert refused.status_code == 503
        assert refused.detail == str(refused.__cause__)
        assert refused.detail.startswith("ProgramRun: transport error: ")
        assert refused.detail.endswith("It was not sent.")
        assert put == ["ProgramRun"]


class TestAStartTheControllerRefuses:
    """An answer that says no can be read, and is 502 as before."""

    def test_it_keeps_the_controllers_words(self, one_is_loaded, driver,
                                            asked):
        one_is_loaded.fail_once("ProgramRun", -4, "no")
        refused = _refused(driver)
        assert refused.status_code == 502
        assert refused.detail == "ProgramRun: fault -4: no"
        assert isinstance(refused.__cause__, ControllerFault)
        assert "GetProgramState" not in asked

    def test_an_error_code_is_what_it_was(self, one_is_loaded, driver,
                                          asked):
        one_is_loaded.trip_fault()
        refused = _refused(driver)
        assert refused.status_code == 502
        assert refused.detail == "ProgramRun returned error 14"
        assert "GetProgramState" not in asked


class TestWhatIsWrittenAboutIt:
    """The docs and the changelog quote the answer. They quote this one."""

    @pytest.fixture
    def said(self, a_short_watch):
        return _not_seen(ANSWERED_408, seconds=f"{a_short_watch:g}")

    @staticmethod
    def _text(name: str) -> str:
        page = pathlib.Path(__file__).resolve().parent.parent / name
        return " ".join(page.read_text(encoding="utf-8").split())

    def test_the_docs(self, said):
        assert said in self._text("docs/motion.md")

    def test_the_changelog(self, said):
        quoted = said[said.index("In the "):]
        assert f'"...{quoted}"' in self._text("CHANGELOG.md")


# ------------------------------------------------------ through the gateway
@contextlib.contextmanager
def _gateway(fake, tmp_path, **more):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        **more,
    }))
    with TestClient(app_mod.app) as c:
        app_mod.capabilities.probe()
        app_mod.control._leases.clear()
        r = c.put(f"{API}/programs/one.lua",
                  json={"content": LUA, "overwrite": True})
        assert r.status_code in (200, 201), r.text
        assert c.post(f"{API}/programs/one.lua/load").status_code == 200
        yield c
        app_mod.control._leases.clear()


@pytest.fixture
def client(fake, tmp_path):
    with _gateway(fake, tmp_path) as c:
        yield c


@pytest.fixture
def impatient_client(fake, tmp_path, monkeypatch):
    """A gateway that waits 0.3 s for an answer, and a start that is
    carried out after 0.6 s."""
    monkeypatch.setattr(programs_api, "RUN_CONFIRM_S", 3.0)
    with _gateway(fake, tmp_path, **{"robot.rpc_timeout_s": 0.3}) as c:
        fake.answer_late("ProgramRun", 0.6)
        yield c


def _run(client, **body):
    return client.post(f"{API}/execution/run", json={"confirm": True, **body})


def _select(client, **body):
    return client.post(f"{API}/programs/one.lua/select",
                       json={"start": True, "confirm": True, **body})


def _lines(action: str) -> list[dict]:
    """The audit lines of exactly this action, the newest first."""
    return [row for row in app_mod.audit.recent(50, action)
            if row["action"] == action]


def _leave_a_notice(client) -> str:
    r = client.put(f"{API}/programs/one.lua/start-notice",
                   json={"text": "The checks for this run are not on yet."})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _notice(client):
    return client.get(f"{API}/execution").json()["start_notice"]


class TestAStartThroughTheGatewayThatStartedNothing:
    def test_the_route_answers_503_with_those_words(self, client, fake):
        fake.answer_with_http("ProgramRun")
        r = _run(client)
        assert r.status_code == 503, r.text
        assert r.json()["detail"] == _not_seen(ANSWERED_408)

    def test_what_execution_says_is_what_it_said(self, client, fake):
        fake.answer_with_http("ProgramRun")
        _run(client)
        assert client.get(f"{API}/execution").json()["state"] == "stopped"

    def test_the_start_is_in_the_audit_log(self, client, fake):
        """It went out. The trail has to hold it, whatever became of it."""
        fake.answer_with_http("ProgramRun")
        r = _run(client)
        rows = _lines("execution.run_failed")
        assert len(rows) == 1, rows
        assert rows[0]["program"] == ONE
        assert rows[0]["status"] == 503
        assert rows[0]["detail"] == r.json()["detail"]

    def test_and_not_as_a_start_that_was_carried_out(self, client, fake):
        fake.answer_with_http("ProgramRun")
        _run(client)
        assert _lines("execution.run") == []

    def test_the_words_are_where_refusals_are_written(self, client, fake,
                                                      caplog):
        fake.answer_with_http("ProgramRun")
        with caplog.at_level("WARNING", logger="fws.refusals"):
            _run(client)
        assert any("/execution/run -> 503" in m and "not seen running" in m
                   for m in caplog.messages), caplog.messages

    def test_the_same_start_sent_again_is_taken(self, client, fake):
        fake.answer_with_http("ProgramRun")
        assert _run(client).status_code == 503
        r = _run(client)
        assert r.status_code == 200, r.text
        assert r.json()["running"] is True
        assert client.get(f"{API}/execution").json()["state"] == "running"

    def test_a_notice_on_the_start_stays(self, client, fake):
        """It goes when the program has been started through the gateway,
        and this start was not seen to start it."""
        seen = _leave_a_notice(client)
        fake.answer_with_http("ProgramRun")
        assert _run(client, start_notice_seen=seen).status_code == 503
        assert _notice(client)["id"] == seen

    def test_a_load_with_a_start_says_the_same(self, client, fake):
        fake.answer_with_http("ProgramRun")
        r = _select(client)
        assert r.status_code == 503, r.text
        assert r.json()["detail"] == _not_seen(ANSWERED_408)
        rows = _lines("execution.run_failed")
        assert len(rows) == 1, rows
        assert rows[0]["via"] == "select"
        assert rows[0]["status"] == 503
        assert rows[0]["detail"] == r.json()["detail"]


class TestEveryStartThatFailedIsInTheAuditLog:
    """As every load that failed is (program.load_failed)."""

    def test_one_the_controller_refused(self, client, fake):
        fake.fail_once("ProgramRun", -1, "no")
        r = _run(client)
        assert r.status_code == 502, r.text
        assert r.json()["detail"] == "ProgramRun: fault -1: no"
        rows = _lines("execution.run_failed")
        assert [(row["status"], row["detail"]) for row in rows] == [
            (502, "ProgramRun: fault -1: no")]

    def test_one_that_a_stop_overtook_with_the_status_it_was_answered_with(
            self, client, monkeypatch):
        """Nothing was sent, and the route answers 409 for it whatever
        status the refusal was raised with."""
        real = app_mod.driver._call

        def call(method, *args, **how):
            if method == "ProgramRun":
                raise Overtaken("ProgramRun", running=False)
            return real(method, *args, **how)

        monkeypatch.setattr(app_mod.driver, "_call", call)
        r = _run(client)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "overtaken_by_stop"
        rows = _lines("execution.run_failed")
        assert [row["status"] for row in rows] == [409]
        assert rows[0]["detail"].startswith("ProgramRun: not sent: ")

    def test_a_start_that_went_through_leaves_none(self, client):
        assert _run(client).status_code == 200
        assert _lines("execution.run_failed") == []


class TestAStartThroughTheGatewayThatWasSeenRunning:
    def test_the_route_answers_as_for_a_start(self, impatient_client):
        r = _run(impatient_client)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["running"] is True
        assert body["seen_running"] is True
        assert body["program"] == ONE

    def test_and_says_that_the_starts_own_answer_was_lost(
            self, impatient_client):
        body = _run(impatient_client).json()
        assert body["start_answered"] is False
        assert body["note"] == _note(TIMED_OUT)

    def test_the_audit_line_of_the_start_says_so_too(self, impatient_client):
        _run(impatient_client)
        rows = _lines("execution.run")
        assert len(rows) == 1, rows
        assert rows[0]["program"] == ONE
        assert rows[0]["seen_running"] is True
        assert rows[0]["answer_lost"] == TIMED_OUT
        assert _lines("execution.run_failed") == []

    def test_a_notice_that_the_start_named_goes(self, impatient_client):
        seen = _leave_a_notice(impatient_client)
        r = _run(impatient_client, start_notice_seen=seen)
        assert r.status_code == 200, r.text
        assert r.json()["start_answered"] is False
        assert _notice(impatient_client) is None

    def test_the_start_is_sent_once(self, impatient_client, fake):
        _run(impatient_client)
        assert _until(lambda: fake.unanswered == 0)
        assert [name for name, _ in fake.calls].count("ProgramRun") == 1

    def test_a_load_with_a_start_says_the_same(self, impatient_client):
        r = _select(impatient_client)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["started"] is True
        assert body["seen_running"] is True
        assert body["start_answered"] is False
        assert body["note"] == _note(TIMED_OUT)
        rows = _lines("execution.run")
        assert rows[0]["via"] == "select"
        assert rows[0]["answer_lost"] == TIMED_OUT


class TestAStartThatWasAnsweredSaysNothingOfIt:
    def test_not_in_its_answer(self, client):
        r = _run(client)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["running"] is True
        assert "start_answered" not in body
        assert "note" not in body

    def test_not_in_its_audit_line(self, client):
        _run(client)
        rows = _lines("execution.run")
        assert len(rows) == 1, rows
        assert rows[0]["seen_running"] is True
        assert "answer_lost" not in rows[0]

    def test_and_a_load_with_a_start_neither(self, client):
        r = _select(client)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["started"] is True
        assert "start_answered" not in body
        assert "note" not in body


class TestAStopDoesNotWaitForALook:
    """The looks are reads, and a stop ends a read that is on the wire
    (tests/test_a_stop_passes_a_read.py)."""

    def test_it_is_answered_while_a_look_waits_for_its_answer(
            self, client, fake):
        fake.answer_with_http("ProgramRun")
        fake.answer_late("GetProgramState", 3.0)
        answers: list = []

        def start():
            answers.append(_run(client))

        asking = threading.Thread(target=start, daemon=True)
        asking.start()
        try:
            # The start was answered 408, and the look after it is waiting.
            assert _until(lambda: fake.http_answers == [("ProgramRun", 408)]
                          and fake.unanswered >= 1)
            # Only that look is kept waiting. A stop asks for the program's
            # state too, and its own question is answered at once.
            fake.answer_late("GetProgramState", 0)
            began = time.monotonic()
            stopped = client.post(f"{API}/motion/stop")
            took = time.monotonic() - began
        finally:
            fake.answer_late("GetProgramState", 0)
            asking.join(20)
        assert stopped.status_code == 200, stopped.text
        assert took < 1.5, took              # a look waits 2 s for its answer
        # What the stop met on the link was the look, and it ended it.
        link = stopped.json()["link"]
        assert link["behind"] == "GetProgramState", link
        assert link["ended"] is True, link
        assert answers and answers[0].status_code == 503, answers
        assert "ProgramRun" not in [name for name, _ in fake.calls]
