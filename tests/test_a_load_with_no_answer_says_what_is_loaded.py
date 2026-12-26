"""A load whose answer was lost says what the controller reports as loaded.

A command is sent once (tests/test_a_command_is_put_once.py). When the
answer to ProgramLoad does not come back, or cannot be read, the gateway
does not send the load again, and it said only that nobody knows whether
the controller carried it out. The program that was loaded before may
still be the loaded one then, and a start runs whatever is loaded.

OBSERVED on an FR20 on robot software 3.9.8 (26 Dec 2026), once: a
ProgramLoad sent right after a program upload was answered "HTTP 408
Request Timeout" by the controller's own server. Three seconds later the
controller still reported the program that had been loaded before, and the
same load sent again was taken. Why it answered so, and whether a call
answered so is ever carried out, is not known.

So the gateway asks the controller once what it has loaded, and says it:
another program, which a start would now run; the program that was asked
for, which may have been loaded before and so proves nothing; or that this
could not be read either. It answers 503, as for any call the controller
did not answer, and it sends nothing a second time.

The simulator answers a call with an HTTP status for these tests
(FakeController.answer_with_http), and late for the load that times out
(answer_late). Everything here runs on the simulator.
"""
from __future__ import annotations

import contextlib
import socket
import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import programs_api
from fws.driver import (
    ControllerFault,
    RobotDriver,
    TransportError,
    Unreadable,
)
from fws.testing import FakeController

API = "/api/v1"
LUA = "-- a test program, no motion\nlocal x = 1\n"
ONE, TWO = "/fruser/one.lua", "/fruser/two.lua"
NOT_KNOWN = "It is not known whether the controller carried it out."
ANSWERED_408 = ("ProgramLoad: the answer could not be read "
                "(HTTP 408 Request Timeout).")


def _until(what, within_s: float = 3.0) -> bool:
    deadline = time.monotonic() + within_s
    while time.monotonic() < deadline:
        if what():
            return True
        time.sleep(0.02)
    return bool(what())


def _refused(d, name: str = "two.lua") -> HTTPException:
    with pytest.raises(HTTPException) as refused:
        programs_api.load_on_controller(d, name)
    return refused.value


@pytest.fixture
def one_is_loaded(fake):
    fake.state.loaded_program = ONE
    return fake


# ------------------------------------------------------------ the simulator
class TestTheSimulatorAnswersWithAnHttpStatus:
    def test_the_driver_calls_it_an_answer_it_could_not_read(
            self, fake, driver):
        fake.answer_with_http("ProgramLoad")
        with pytest.raises(Unreadable) as caught:
            driver._call("ProgramLoad", TWO)
        assert caught.value.why == "HTTP 408 Request Timeout"
        assert str(caught.value) == f"{ANSWERED_408} {NOT_KNOWN}"

    def test_the_call_is_not_carried_out(self, one_is_loaded, driver):
        fake = one_is_loaded
        fake.answer_with_http("ProgramLoad")
        with pytest.raises(Unreadable):
            driver._call("ProgramLoad", TWO)
        assert fake.state.loaded_program == ONE
        assert "ProgramLoad" not in [name for name, _ in fake.calls]

    def test_it_is_on_record(self, fake, driver):
        fake.answer_with_http("ProgramLoad")
        with pytest.raises(Unreadable):
            driver._call("ProgramLoad", TWO)
        assert fake.http_answers == [("ProgramLoad", 408)]

    def test_the_one_after_is_taken(self, one_is_loaded, driver):
        fake = one_is_loaded
        fake.answer_with_http("ProgramLoad")
        with pytest.raises(Unreadable):
            driver._call("ProgramLoad", TWO)
        assert driver._call("ProgramLoad", TWO) == 0
        assert fake.state.loaded_program == TWO

    def test_as_often_as_was_asked_for(self, one_is_loaded, driver):
        fake = one_is_loaded
        fake.answer_with_http("ProgramLoad", times=2)
        for _ in range(2):
            with pytest.raises(Unreadable):
                driver._call("ProgramLoad", TWO)
        assert driver._call("ProgramLoad", TWO) == 0
        assert fake.http_answers == [("ProgramLoad", 408)] * 2

    def test_with_any_status(self, fake, driver):
        fake.answer_with_http("GetLoadedProgram", 503, "Service Unavailable")
        with pytest.raises(Unreadable) as caught:
            driver._call("GetLoadedProgram")
        assert caught.value.why == "HTTP 503 Service Unavailable"
        assert fake.http_answers == [("GetLoadedProgram", 503)]

    def test_every_other_call_is_answered_as_usual(self, fake, driver):
        fake.answer_with_http("ProgramLoad")
        assert driver._call("GetProgramState")[0] == 0
        assert fake.http_answers == []
        with pytest.raises(Unreadable):          # and it is still to come
            driver._call("ProgramLoad", TWO)

    def test_nought_ends_it(self, one_is_loaded, driver):
        fake = one_is_loaded
        fake.answer_with_http("ProgramLoad", times=5)
        fake.answer_with_http("ProgramLoad", times=0)
        assert driver._call("ProgramLoad", TWO) == 0
        assert fake.http_answers == []


class TestACommandTheSimulatorAnswersLate:
    """What answer_late does with a command, which its text now says: the
    simulator waits first and carries the command out when the answer
    goes. Whoever gave up waiting finds it done a moment later."""

    def test_it_is_carried_out_when_its_answer_goes(self, one_is_loaded):
        fake = one_is_loaded
        fake.answer_late("ProgramLoad", 0.6)
        impatient = RobotDriver(fake.host, timeout=0.2, port=fake.rpc_port)
        with pytest.raises(TransportError) as caught:
            impatient._call("ProgramLoad", TWO)
        assert "timed out" in str(caught.value)
        assert fake.state.loaded_program == ONE
        assert _until(lambda: fake.state.loaded_program == TWO)


# --------------------------------------------------- what the driver knows
class TestTheErrorSaysWhetherTheCommandMayHaveBeenCarriedOut:
    """In a word a program can read, beside the sentence for a person."""

    def test_one_whose_answer_could_not_be_read_may(self, fake, driver):
        fake.answer_with_http("ProgramLoad")
        with pytest.raises(TransportError) as caught:
            driver._call("ProgramLoad", TWO)
        assert caught.value.maybe_carried_out is True

    def test_one_that_was_not_answered_in_time_may(self, fake):
        fake.answer_late("ProgramLoad", 0.6)
        impatient = RobotDriver(fake.host, timeout=0.2, port=fake.rpc_port)
        with pytest.raises(TransportError) as caught:
            impatient._call("ProgramLoad", TWO)
        assert caught.value.maybe_carried_out is True
        assert str(caught.value).endswith(NOT_KNOWN)

    def test_one_that_met_nobody_was_not(self):
        server = socket.create_server(("127.0.0.1", 0))
        port = server.getsockname()[1]
        server.close()                       # nothing listens there now
        nobody = RobotDriver("127.0.0.1", timeout=1.0, port=port)
        with pytest.raises(TransportError) as caught:
            nobody._call("ResetAllError")
        assert caught.value.maybe_carried_out is False
        assert str(caught.value).endswith("It was not sent.")

    def test_one_that_was_not_tried_was_not(self):
        """After three calls in a row that failed the controller is taken
        for unreachable for a moment, and the next is not put at all."""
        server = socket.create_server(("127.0.0.1", 0))
        port = server.getsockname()[1]
        server.close()
        nobody = RobotDriver("127.0.0.1", timeout=1.0, port=port,
                             offline_after_failures=3)
        for _ in range(3):
            with pytest.raises(TransportError):
                nobody._call("ResetAllError")
        with pytest.raises(TransportError) as caught:
            nobody._call("ResetAllError")
        assert "not attempted" in str(caught.value)
        assert caught.value.maybe_carried_out is False

    def test_a_read_carries_nothing_out(self, fake, driver):
        """Whatever became of its answer."""
        fake.answer_with_http("GetLoadedProgram")
        with pytest.raises(Unreadable) as caught:
            driver._call("GetLoadedProgram")
        assert caught.value.maybe_carried_out is False
        assert "carried it out" not in str(caught.value)


# ----------------------------------------------------------------- the load
class TestALoadTheControllerAnsweredWithAnHttpStatus:
    """What was seen on the FR20: the program loaded before is still the
    loaded one."""

    @pytest.fixture
    def refused(self, one_is_loaded, driver, asked):
        one_is_loaded.answer_with_http("ProgramLoad")
        return _refused(driver)

    def test_it_answers_503(self, refused):
        assert refused.status_code == 503

    def test_it_says_what_the_controller_answered(self, refused):
        assert refused.detail.startswith(ANSWERED_408)

    def test_it_names_what_is_loaded_and_what_was_asked_for(self, refused):
        assert (f"the controller reports {ONE} as loaded, not {TWO}"
                in refused.detail)

    def test_it_says_what_a_start_would_run(self, refused):
        assert f"a start now would run {ONE}" in refused.detail

    def test_it_does_not_say_that_nobody_knows(self, refused):
        """What can be known has been asked for."""
        assert NOT_KNOWN not in refused.detail

    def test_it_says_what_to_do(self, refused):
        assert refused.detail.endswith("Nothing was started. Try again.")

    def test_the_call_is_named_once(self, refused):
        assert refused.detail.count("ProgramLoad") == 1

    def test_the_load_is_not_sent_a_second_time(self, refused, fake, asked):
        assert fake.http_answers == [("ProgramLoad", 408)]
        assert "ProgramLoad" not in asked    # none came after the first
        assert fake.state.loaded_program == ONE

    def test_what_is_loaded_is_asked_once(self, refused, asked):
        assert asked.count("GetLoadedProgram") == 1

    def test_it_is_raised_from_what_the_driver_said(self, refused):
        """The gateway looks behind a route's answer for the driver's
        error (a command that a stop overtook)."""
        assert isinstance(refused.__cause__, Unreadable)

    def test_the_same_load_sent_again_is_taken(self, refused, fake, driver):
        assert programs_api.load_on_controller(driver, "two.lua") == TWO
        assert fake.state.loaded_program == TWO


class TestWhenNoProgramIsLoaded:
    def test_it_says_so(self, fake, driver):
        fake.state.loaded_program = ""
        fake.answer_with_http("ProgramLoad")
        said = _refused(driver).detail
        assert (f"the controller reports no program as loaded, so {TWO} is "
                f"not loaded" in said)
        assert "a start now would run" not in said
        assert said.endswith("Nothing was started. Try again.")


class TestOnSoftwareThatLoadsByName:
    """From 3.9.7 a load is sent with the name only, and the controller
    reports what it was given."""

    def test_the_names_are_the_controllers(self):
        with FakeController.for_release(
                "v3.9.8", jog_start_latency_s=0.05,
                transfer_port_delay_s=0.05) as fake:
            fake.state.loaded_program = "one.lua"
            d = RobotDriver(fake.host, timeout=3.0, port=fake.rpc_port)
            fake.answer_with_http("ProgramLoad")
            said = _refused(d).detail
        assert ("the controller reports one.lua as loaded, not two.lua"
                in said)
        assert "a start now would run one.lua" in said

    def test_reported_by_its_path_it_is_the_same_program(self):
        """Whether such a controller reports the name or the path is not
        measured, so both are the program that was asked for, as after a
        load that was answered."""
        with FakeController.for_release(
                "v3.9.8", jog_start_latency_s=0.05,
                transfer_port_delay_s=0.05) as fake:
            fake.state.loaded_program = TWO
            d = RobotDriver(fake.host, timeout=3.0, port=fake.rpc_port)
            fake.answer_with_http("ProgramLoad")
            said = _refused(d).detail
        assert f"the controller reports {TWO} as loaded. Whether" in said
        assert "a start now would run" not in said


class TestWhenTheControllerReportsTheProgramThatWasAskedFor:
    """It may have been loaded before, so it does not show that this load
    was carried out. A program that was uploaded again and loaded again is
    the usual case."""

    @pytest.fixture
    def refused(self, fake, driver, asked):
        fake.state.loaded_program = TWO
        fake.answer_with_http("ProgramLoad")
        return _refused(driver)

    def test_it_answers_503(self, refused):
        assert refused.status_code == 503

    def test_it_says_that_this_proves_nothing(self, refused):
        assert refused.detail == (
            f"{ANSWERED_408} Asked right afterwards, the controller reports "
            f"{TWO} as loaded. Whether this load did that is not known: it "
            f"may have been loaded before. Nothing was started. Try again "
            f"to be sure.")

    def test_the_load_is_not_sent_a_second_time(self, refused, fake, asked):
        assert fake.http_answers == [("ProgramLoad", 408)]
        assert "ProgramLoad" not in asked


class TestWhenWhatIsLoadedCannotBeReadEither:
    def _said(self, driver) -> str:
        refused = _refused(driver)
        assert refused.status_code == 503
        return refused.detail

    def test_an_answer_that_cannot_be_read(self, one_is_loaded, driver):
        one_is_loaded.answer_with_http("ProgramLoad")
        one_is_loaded.answer_with_http("GetLoadedProgram")
        assert self._said(driver) == (
            f"{ANSWERED_408} {NOT_KNOWN} What it has loaded now could not "
            f"be read either (GetLoadedProgram: the answer could not be "
            f"read (HTTP 408 Request Timeout)). Nothing was started. Read "
            f"what is loaded before a start: GET /api/v1/execution.")

    def test_a_refusal(self, one_is_loaded, driver):
        one_is_loaded.answer_with_http("ProgramLoad")
        one_is_loaded.fail_once("GetLoadedProgram", -3, "busy")
        said = self._said(driver)
        assert NOT_KNOWN in said
        assert ("could not be read either (GetLoadedProgram: fault -3: "
                "busy)") in said

    def test_an_error_code(self, one_is_loaded, driver, monkeypatch):
        fake = one_is_loaded
        fake.answer_with_http("ProgramLoad")
        monkeypatch.setitem(fake._rpc.funcs, "GetLoadedProgram",
                            lambda: [14, ""])
        said = self._said(driver)
        assert NOT_KNOWN in said
        assert ("could not be read either (GetLoadedProgram returned "
                "error 14)") in said
        assert "no program" not in said

    def test_nothing_is_asked_a_third_time(self, one_is_loaded, driver,
                                           asked):
        """The answer of the HTTP status is not in `asked`: one question
        of each kind went out, and that was all."""
        fake = one_is_loaded
        fake.answer_with_http("ProgramLoad")
        fake.answer_with_http("GetLoadedProgram")
        self._said(driver)
        assert fake.http_answers == [("ProgramLoad", 408),
                                     ("GetLoadedProgram", 408)]
        assert "ProgramLoad" not in asked
        assert "GetLoadedProgram" not in asked


class TestTheQuestionDoesNotWaitLong:
    """It is asked for a message, after a call that has already failed."""

    def test_not_for_an_answer_that_is_late(self, one_is_loaded, driver,
                                            monkeypatch):
        fake = one_is_loaded
        monkeypatch.setattr(programs_api, "READ_BACK_S", 0.3)
        fake.answer_with_http("ProgramLoad")
        fake.answer_late("GetLoadedProgram", 2.0)
        began = time.monotonic()
        refused = _refused(driver)           # this driver waits 3 s
        took = time.monotonic() - began
        assert took < 1.5, took
        assert ("could not be read either (GetLoadedProgram: transport "
                "error: timed out)") in refused.detail
        # A wait that was cut short says nothing about the link.
        assert driver._consecutive_transport_failures == 0

    def test_and_not_for_its_turn(self, one_is_loaded, driver, monkeypatch):
        """The same two seconds, where any other call waits ten for its
        turn on the link."""
        given: dict = {}
        real = driver._call

        def call(method, *args, **how):
            if method == "GetLoadedProgram":
                given.update(how)
            return real(method, *args, **how)

        monkeypatch.setattr(driver, "_call", call)
        one_is_loaded.answer_with_http("ProgramLoad")
        _refused(driver)
        assert programs_api.READ_BACK_S == 2.0
        assert given == {"lock_wait_s": 2.0, "timeout_s": 2.0}


class TestALoadThatWasNotAnsweredInTime:
    """Not seen on a controller for a load. The simulator carries the load
    out when its late answer goes, so what is loaded changes afterwards:
    the reason to say what a start would run now, and no more."""

    @pytest.fixture
    def impatient(self, one_is_loaded):
        one_is_loaded.answer_late("ProgramLoad", 0.9)
        return RobotDriver(one_is_loaded.host, timeout=0.3,
                           port=one_is_loaded.rpc_port)

    def test_it_says_what_is_loaded_so_far(self, impatient, fake):
        refused = _refused(impatient)
        assert refused.status_code == 503
        assert refused.detail == (
            f"ProgramLoad: transport error: timed out. Asked right "
            f"afterwards, the controller reports {ONE} as loaded, not "
            f"{TWO}: a start now would run {ONE}. Nothing was started. Try "
            f"again.")
        assert _until(lambda: fake.state.loaded_program == TWO)

    def test_the_load_is_sent_once(self, impatient, fake):
        _refused(impatient)
        assert _until(lambda: fake.unanswered == 0)
        assert [name for name, _ in fake.calls].count("ProgramLoad") == 1


class TestALoadThatWasNotSent:
    """Nothing went out, so there is nothing to ask about."""

    @staticmethod
    def _watched(d, monkeypatch) -> list[str]:
        """Every call that is put to this driver from here on."""
        put: list[str] = []
        real = d._call

        def call(method, *args, **how):
            put.append(method)
            return real(method, *args, **how)

        monkeypatch.setattr(d, "_call", call)
        return put

    def test_a_controller_that_went_away(self, monkeypatch):
        with FakeController(jog_start_latency_s=0.05,
                            transfer_port_delay_s=0.05) as gone:
            d = RobotDriver(gone.host, timeout=1.0, port=gone.rpc_port,
                            offline_after_failures=0)
            assert d.detect_firmware() is not None
        put = self._watched(d, monkeypatch)  # nothing listens there now
        refused = _refused(d)
        assert refused.status_code == 503
        assert refused.detail == str(refused.__cause__)
        assert refused.detail.startswith("ProgramLoad: transport error: ")
        assert refused.detail.endswith("It was not sent.")
        assert put[-1] == "ProgramLoad"      # and nothing after it
        assert "GetLoadedProgram" not in put

    def test_a_controller_that_was_never_there(self, monkeypatch):
        """The load is not reached: the robot software's version is asked
        first, on its behalf, and that is what fails."""
        server = socket.create_server(("127.0.0.1", 0))
        port = server.getsockname()[1]
        server.close()
        nobody = RobotDriver("127.0.0.1", timeout=1.0, port=port,
                             offline_after_failures=0)
        put = self._watched(nobody, monkeypatch)
        refused = _refused(nobody)
        assert refused.status_code == 503
        assert refused.detail.startswith(
            "ProgramLoad: GetSoftwareVersion: transport error: ")
        assert "GetLoadedProgram" not in put


class TestALoadTheControllerRefuses:
    """An answer that says no can be read, and is 502 as before."""

    def test_it_keeps_the_controllers_words(self, one_is_loaded, driver,
                                            asked):
        one_is_loaded.fail_once("ProgramLoad", -4, "no such program")
        refused = _refused(driver)
        assert refused.status_code == 502
        assert refused.detail == "ProgramLoad: fault -4: no such program"
        assert isinstance(refused.__cause__, ControllerFault)
        assert "GetLoadedProgram" not in asked


# ------------------------------------------------------ through the gateway
@contextlib.contextmanager
def _gateway(fake, tmp_path):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    with TestClient(app_mod.app) as c:
        app_mod.capabilities.probe()
        app_mod.control._leases.clear()
        yield c
        app_mod.control._leases.clear()


@pytest.fixture
def client(fake, tmp_path):
    with _gateway(fake, tmp_path) as c:
        for name in ("one.lua", "two.lua"):
            r = c.put(f"{API}/programs/{name}",
                      json={"content": LUA, "overwrite": True})
            assert r.status_code in (200, 201), r.text
        assert c.post(f"{API}/programs/one.lua/load").status_code == 200
        yield c


class TestThroughTheGateway:
    def test_the_route_answers_503_with_those_words(self, client, fake):
        fake.answer_with_http("ProgramLoad")
        r = client.post(f"{API}/programs/two.lua/load")
        assert r.status_code == 503, r.text
        assert r.json()["detail"] == (
            f"{ANSWERED_408} Asked right afterwards, the controller reports "
            f"{ONE} as loaded, not {TWO}: a start now would run {ONE}. "
            f"Nothing was started. Try again.")

    def test_what_is_loaded_is_what_it_said(self, client, fake):
        fake.answer_with_http("ProgramLoad")
        client.post(f"{API}/programs/two.lua/load")
        assert client.get(f"{API}/execution").json()["loaded"] == ONE

    def test_the_words_are_in_the_audit_log(self, client, fake):
        fake.answer_with_http("ProgramLoad")
        r = client.post(f"{API}/programs/two.lua/load")
        rows = app_mod.audit.recent(50, "program.load_failed")
        assert rows, "the failed load left no audit line"
        assert rows[0]["status"] == 503
        assert rows[0]["detail"] == r.json()["detail"]

    def test_they_are_where_refusals_are_written(self, client, fake, caplog):
        fake.answer_with_http("ProgramLoad")
        with caplog.at_level("WARNING", logger="fws.refusals"):
            client.post(f"{API}/programs/two.lua/load")
        assert any("/programs/two.lua/load -> 503" in m and ONE in m
                   for m in caplog.messages), caplog.messages

    def test_the_same_load_sent_again_is_taken(self, client, fake):
        fake.answer_with_http("ProgramLoad")
        assert client.post(
            f"{API}/programs/two.lua/load").status_code == 503
        r = client.post(f"{API}/programs/two.lua/load")
        assert r.status_code == 200, r.text
        assert client.get(f"{API}/execution").json()["loaded"] == TWO

    def test_a_load_with_a_start_starts_nothing(self, client, fake, asked):
        fake.answer_with_http("ProgramLoad")
        r = client.post(f"{API}/programs/two.lua/select",
                        json={"start": True, "confirm": True})
        assert r.status_code == 503, r.text
        assert "ProgramRun" not in asked
        assert fake.state.program_state != 2
