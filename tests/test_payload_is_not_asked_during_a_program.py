"""The arm's payload is not asked for while a program runs or is paused.

25 Dec 2026, an FR20 on robot software 3.9.8, a program running under force:
GetTargetPayload and GetTargetPayloadCog were answered after 2 to 5 s, or
not within the 5 s the gateway waits, 74 times in half an hour. Each of
them had the one link to the controller for that long, and a stop sent
meanwhile waited for it (tests/test_a_stop_passes_a_read.py). With no
program running the same two questions were answered in under half a
second. GetForceSensorPayload was asked as often in those runs and was
never late.

Two things asked them, each every five seconds: a program on the cell's
computer through GET /system/health, and a console left on its Teach page
through GET /handguide.

So the driver does not send those two questions while the status stream
says that a program runs or is paused. What asked for them gets the last
answer and its age, and is told that it was not read now.
"""
from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import capabilities as caps_mod
from fws import config as config_mod
from fws import driver as driver_mod
from fws import handguide as hg
from fws.driver import (
    NOT_WHILE_A_PROGRAM_RUNS,
    NotAsked,
    RobotDriver,
    RobotError,
    TransportError,
    target_payload,
)

MASS, COG = "GetTargetPayload", "GetTargetPayloadCog"
WHY = ("not asked while a program runs or is paused (the controller can "
       "take seconds to answer it then)")


@pytest.fixture
def driver(fake):
    return RobotDriver(fake.host, timeout=5.0, port=fake.rpc_port,
                       offline_after_failures=0)


@pytest.fixture
def arrived(fake, monkeypatch):
    """Every request the simulator takes from here on, in its order."""
    names: list[str] = []
    inner = fake._rpc._dispatch

    def dispatch(method, params):
        names.append(method)
        return inner(method, params)

    monkeypatch.setattr(fake._rpc, "_dispatch", dispatch)
    return names


@pytest.fixture
def running(driver):
    """The status stream says that a program runs, from the moment the
    test sets box["on"]."""
    box = {"on": False}
    driver.program_runs = lambda: box["on"]
    return box


class TestWhichQuestionsAreHeldBack:
    def test_the_two_that_were_late(self):
        assert {MASS, COG} == NOT_WHILE_A_PROGRAM_RUNS

    @pytest.mark.parametrize("method", [MASS, COG])
    def test_neither_is_sent_while_a_program_runs(self, driver, arrived,
                                                  running, method):
        running["on"] = True
        with pytest.raises(NotAsked) as e:
            driver._call(method, 0)
        assert str(e.value) == f"{method}: {WHY}"
        assert arrived == []
        assert not driver.busy()

    def test_it_is_the_kind_of_failure_that_answers_try_again(self):
        """503 from a route, like a driver that is busy: nothing about the
        controller's robot software, and nothing was sent."""
        assert issubclass(NotAsked, TransportError)
        assert issubclass(NotAsked, RobotError)

    @pytest.mark.parametrize("method, args", [
        ("GetForceSensorPayload", ()),      # asked as often, never late
        ("GetSDKVersion", ()),
        ("GetRobotErrorCode", ()),
    ])
    def test_any_other_read_is_sent(self, driver, arrived, running, method,
                                    args):
        running["on"] = True
        driver._call(method, *args)
        assert arrived == [method]

    @pytest.mark.parametrize("method", [MASS, COG])
    def test_both_are_sent_while_none_runs(self, driver, arrived, running,
                                           method):
        assert driver._call(method, 0)[0] == 0
        assert arrived == [method]

    def test_a_driver_nobody_told_about_programs_asks(self, fake, arrived):
        """A driver on its own, in a script: nothing says whether a program
        runs, so nothing is held back."""
        d = RobotDriver(fake.host, timeout=5.0, port=fake.rpc_port)
        assert d.program_runs is None
        assert d._call(MASS, 0)[0] == 0

    def test_it_is_no_evidence_that_the_controller_is_gone(self, fake):
        d = RobotDriver(fake.host, timeout=5.0, port=fake.rpc_port,
                        offline_after_failures=1)
        d.program_runs = lambda: True
        for _ in range(3):
            with pytest.raises(NotAsked):
                d._call(MASS, 0)
        assert d.error_code() == (0, 0)


STATE = "GetProgramState"


def _raises():
    raise RuntimeError("no stream")


class TestAStatusThatCannotSay:
    """The status stream can be stale, or not there yet when a gateway
    starts during a run. Then the controller is asked whether a program
    runs, which it has answered at once every time, and the slow question
    goes out only when it says that none does."""

    @pytest.fixture(params=["says None", "raises"])
    def driver(self, driver, request):
        driver.program_runs = ((lambda: None) if request.param == "says None"
                               else _raises)
        return driver

    @pytest.mark.parametrize("method", [MASS, COG])
    def test_the_controller_is_asked_first(self, driver, arrived, method):
        assert driver._call(method, 0)[0] == 0
        assert arrived == [STATE, method]

    @pytest.mark.parametrize("state", [2, 3])
    def test_it_says_a_program_runs_or_is_paused(self, driver, fake, arrived,
                                                 state):
        driver._call(MASS, 0)
        fake.state.program_state = state
        del arrived[:]
        with pytest.raises(NotAsked) as e:
            driver._call(MASS, 0)
        assert str(e.value) == f"{MASS}: {WHY}"
        assert e.value.last[0] == 0, "the last answer is still given"
        assert arrived == [STATE]

    def test_it_does_not_answer(self, driver, fake, arrived):
        """Then nothing says that no program runs, and the slow question
        is not sent after it. The failure is the one that happened."""
        fake.answer_late(STATE, 1.5)
        t0 = time.monotonic()
        with pytest.raises(TransportError) as e:
            driver._call(MASS, 0, timeout_s=0.3)
        assert time.monotonic() - t0 < 1.2, "the caller's patience, once"
        assert not isinstance(e.value, NotAsked)
        assert str(e.value).startswith(f"{STATE}: ")
        assert MASS not in arrived

    @pytest.mark.parametrize("state", [0, 7])
    def test_it_answers_something_else(self, driver, fake, arrived, state):
        fake.state.program_state = state
        with pytest.raises(TransportError) as e:
            driver._call(MASS, 0)
        assert not isinstance(e.value, NotAsked)
        assert str(e.value) == (
            f"{MASS}: not sent: nothing says whether a program runs (the "
            f"status does not, and {STATE} answered [0, {state}])")
        assert arrived == [STATE]

    def test_it_is_not_asked_about_any_other_read(self, driver, arrived):
        driver._call("GetForceSensorPayload")
        assert arrived == ["GetForceSensorPayload"]


class TestAStatusThatSays:
    def test_no_program_then_the_controller_is_not_asked_whether(
            self, driver, arrived, running):
        driver._call(MASS, 0)
        assert arrived == [MASS]

    def test_a_program_then_the_controller_is_not_asked_whether(
            self, driver, arrived, running):
        running["on"] = True
        with pytest.raises(NotAsked):
            driver._call(MASS, 0)
        assert arrived == []


class TestTheLastAnswerIsKept:
    def test_with_the_time_it_came(self, fake, driver, running):
        fake.state.payload_kg = 2.5
        t0 = time.time()
        assert driver._call(MASS, 0) == [0, 2.5]
        running["on"] = True
        time.sleep(0.05)
        with pytest.raises(NotAsked) as e:
            driver._call(MASS, 0)
        assert e.value.last == [0, 2.5]
        assert t0 <= e.value.at <= time.time()
        assert 0.05 <= e.value.age_s < 2.0

    def test_none_before_the_first_answer(self, driver, running):
        running["on"] = True
        with pytest.raises(NotAsked) as e:
            driver._call(MASS, 0)
        assert (e.value.last, e.value.at, e.value.age_s) == (None, None, None)

    def test_each_question_has_its_own(self, fake, driver, running):
        fake.state.payload_kg = 2.5
        fake.state.payload_cog = [1.0, 2.0, 3.0]
        driver._call(COG, 0)
        running["on"] = True
        with pytest.raises(NotAsked) as e:
            driver._call(MASS, 0)
        assert e.value.last is None
        with pytest.raises(NotAsked) as e:
            driver._call(COG, 0)
        assert e.value.last == [0, 1.0, 2.0, 3.0]

    def test_whichever_way_it_was_asked(self, fake, driver, running):
        """The argument says whether the call may block, and the answer is
        the same number. The health check asks with 1, the pages with 0."""
        fake.state.payload_kg = 2.5
        driver._call(MASS, 1)
        running["on"] = True
        with pytest.raises(NotAsked) as e:
            driver._call(MASS, 0)
        assert e.value.last == [0, 2.5]

    def test_an_error_code_is_not_an_answer_to_keep(self, fake, driver,
                                                    running):
        funcs = fake._rpc.funcs
        real = funcs[MASS]
        funcs[MASS] = lambda *a: [14]
        try:
            assert driver._call(MASS, 0) == [14]
        finally:
            funcs[MASS] = real
        running["on"] = True
        with pytest.raises(NotAsked) as e:
            driver._call(MASS, 0)
        assert e.value.last is None

    @pytest.mark.parametrize("setter, args", [
        ("SetLoadWeight", (0, 4.0)),
        ("SetLoadCoord", (5.0, 6.0, 7.0)),      # three, on 3.8.5.1
    ])
    def test_a_payload_set_through_the_gateway_forgets_them(
            self, fake, driver, running, setter, args):
        """What was read before is not what the controller holds now, and
        the gateway knows that much itself."""
        driver._call(MASS, 0)
        driver._call(COG, 0)
        assert driver._call(setter, *args) == 0
        running["on"] = True
        for method in (MASS, COG):
            with pytest.raises(NotAsked) as e:
                driver._call(method, 0)
            assert e.value.last is None

    def test_one_whose_answer_never_came_forgets_them_too(self, fake):
        """Nobody knows whether the controller took it."""
        d = RobotDriver(fake.host, timeout=0.3, port=fake.rpc_port,
                        offline_after_failures=0)
        box = {"on": False}
        d.program_runs = lambda: box["on"]
        assert d.detect_firmware() is not None
        d._call(MASS, 0)
        fake.answer_late("SetLoadWeight", 1.0)
        with pytest.raises(TransportError):
            d._call("SetLoadWeight", 0, 4.0)
        box["on"] = True
        with pytest.raises(NotAsked) as e:
            d._call(MASS, 0)
        assert e.value.last is None

    def test_another_command_does_not(self, fake, driver, running):
        fake.state.payload_kg = 2.5
        driver._call(MASS, 0)
        assert driver._call("SetDO", 1, 1, 0, 0) == 0
        running["on"] = True
        with pytest.raises(NotAsked) as e:
            driver._call(MASS, 0)
        assert e.value.last == [0, 2.5]


class TestThePayloadAsTheGatewayCanTellIt:
    """target_payload: what the pages show."""

    def test_read_now(self, fake, driver, running):
        fake.state.payload_kg = 2.5
        fake.state.payload_cog = [1.0, 2.0, 3.0]
        assert target_payload(driver) == {"mass_kg": 2.5,
                                          "cog_mm": [1.0, 2.0, 3.0]}

    def test_the_last_answers_while_a_program_runs(self, fake, driver,
                                                   running, arrived):
        fake.state.payload_kg = 2.5
        fake.state.payload_cog = [1.0, 2.0, 3.0]
        target_payload(driver)
        del arrived[:]
        running["on"] = True
        fake.state.payload_kg = 9.0             # nobody reads this now
        time.sleep(0.05)
        load = target_payload(driver)
        assert arrived == []
        assert (load["mass_kg"], load["cog_mm"]) == (2.5, [1.0, 2.0, 3.0])
        assert load["not_read"] == WHY
        assert 0.05 <= load["age_s"] < 2.0
        assert load["read_at"] == pytest.approx(time.time() - load["age_s"],
                                                abs=0.5)
        assert set(load) == {"mass_kg", "cog_mm", "not_read", "read_at",
                             "age_s"}

    def test_the_age_is_that_of_the_older_answer(self, fake, driver,
                                                 running):
        driver._call(MASS, 0)
        time.sleep(0.3)
        driver._call(COG, 0)
        running["on"] = True
        load = target_payload(driver)
        assert load["age_s"] >= 0.3

    def test_with_no_earlier_answer(self, driver, running):
        running["on"] = True
        assert target_payload(driver) == {
            "mass_kg": None, "cog_mm": None, "not_read": WHY,
            "read_at": None, "age_s": None}

    def test_with_one_earlier_answer_the_age_is_that_ones(self, fake, driver,
                                                          running):
        """The mass was read before the program started and the centre of
        gravity never was. The mass is given, and it is not given without
        its age."""
        fake.state.payload_kg = 2.5
        before = time.time()
        driver._call(MASS, 0)
        time.sleep(0.2)
        running["on"] = True
        load = target_payload(driver)
        assert (load["mass_kg"], load["cog_mm"]) == (2.5, None)
        assert load["not_read"] == WHY
        assert 0.2 <= load["age_s"] < 2.0
        assert before - 0.5 <= load["read_at"] <= time.time()

    def test_a_controller_that_does_not_answer_is_not_that(self, fake,
                                                           driver):
        """Nothing held back, and no answer: the two values are unknown,
        and nothing says that they were not asked."""
        fake.fail_once(MASS)
        fake.fail_once(COG)
        assert target_payload(driver) == {"mass_kg": None, "cog_mm": None}

    @pytest.mark.parametrize("answer", [[14, 9.0], [14], 14, None, "no"])
    def test_an_answer_with_an_error_code_is_no_payload(self, answer):
        """A number that follows an error code is not the payload, as the
        vendor's SDK has it (it returns the code alone then), and as the
        setup status had it before it read the payload through here."""
        class Refusing:
            def _call(self, method, *args):
                return answer if method == MASS else [14, 1.0, 2.0, 3.0]

        assert target_payload(Refusing()) == {"mass_kg": None,
                                              "cog_mm": None}

    def test_one_answered_and_one_refused(self):
        class Half:
            def _call(self, method, *args):
                return [0, 2.5] if method == MASS else [14, 1.0, 2.0, 3.0]

        assert target_payload(Half()) == {"mass_kg": 2.5, "cog_mm": None}

    def test_any_driver_will_do(self):
        class Other:
            def _call(self, method, *args):
                return [0, 1.5] if method == MASS else [0, 0.0, 0.0, 10.0]

        assert target_payload(Other()) == {"mass_kg": 1.5,
                                           "cog_mm": [0.0, 0.0, 10.0]}


def test_the_reason_is_one_sentence_everywhere():
    assert driver_mod.NOT_ASKED_WHY == WHY


# ------------------------------------------------------------ the gateway
API = "/api/v1"
SENSOR = "GetForceSensorPayload"
CHECK = "force payload compensation mismatch"


def _until(pred, timeout=4.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return False


def _shows(state):
    snap = app_mod.telemetry.snapshot()
    return snap.get("fresh") and state in (snap.get("program_state"),
                                          snap.get("raw_program_state"))


def _program(fake, state):
    """The simulator's program state, once the gateway's stream shows it."""
    fake.state.program_state = state
    assert _until(lambda: _shows(state)), "the stream never showed it"


@pytest.fixture
def client(fake, tmp_path):
    """A gateway on the simulator, started, its first sweep of the
    controller done: after that nothing in it asks for a payload unless a
    test does."""
    fake.state.payload_kg = 2.5
    fake.state.payload_cog = [1.0, 2.0, 3.0]
    fake.state.ft_payload_kg = 2.5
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


def _payload_questions(arrived):
    return [m for m in arrived if m in (MASS, COG, SENSOR)]


class TestTheGatewayTellsItsDriver:
    def test_from_the_status_stream(self, client, fake):
        runs = app_mod.driver.program_runs
        assert runs() is False
        _program(fake, 2)
        assert runs() is True
        _program(fake, 3)
        assert runs() is True
        _program(fake, 1)
        assert runs() is False

    @pytest.mark.parametrize("frame", [
        {"fresh": False, "program_state": 2, "raw_program_state": 2},
        {"fresh": False, "program_state": 1, "raw_program_state": 1},
        {"fresh": True, "program_state": None, "raw_program_state": None},
        {"fresh": True, "program_state": None, "raw_program_state": 0},
        {"fresh": True, "program_state": None, "raw_program_state": 7},
        {"fresh": True},
        {},
    ])
    def test_a_stream_that_cannot_say_says_neither(self, client, monkeypatch,
                                                   frame):
        """Not yes and not no: the driver then asks the controller."""
        monkeypatch.setattr(app_mod.telemetry, "snapshot", lambda: frame)
        assert app_mod.driver.program_runs() is None

    @pytest.mark.parametrize("trusted, as_read, runs", [
        (None, 2, True), (None, 3, True), (None, 1, False),
        (2, 2, True), (1, 1, False),
        (1, 2, True), (2, 1, True),     # either one saying so is enough
    ])
    def test_the_byte_as_read_counts_where_it_is_not_trusted_yet(
            self, client, monkeypatch, trusted, as_read, runs):
        monkeypatch.setattr(app_mod.telemetry, "snapshot", lambda: {
            "fresh": True, "program_state": trusted,
            "raw_program_state": as_read})
        assert app_mod.driver.program_runs() is runs


class TestAGatewayThatStartsDuringARun:
    def test_its_first_sweep_sends_neither_question(self, fake, arrived,
                                                    tmp_path):
        """Whichever is first, the status stream or the sweep of what the
        controller can do."""
        fake.state.program_state = 2
        app_mod.create_app(config_mod.load(**{
            "robot.ip": fake.host,
            "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.upload_port": fake.upload_port,
            "robot.download_port": fake.download_port,
            "server.data_dir": str(tmp_path),
        }))
        with TestClient(app_mod.app):
            assert _until(lambda: app_mod.capabilities.probed_at is not None,
                          timeout=10.0), "the first sweep never ended"
            states = [app_mod.capabilities.state(f)
                      for f in ("payload.mass", "payload.cog")]
        assert [m for m in arrived if m in (MASS, COG)] == []
        # Not sent is not "this robot software has no such call".
        assert states == [caps_mod.UNKNOWN, caps_mod.UNKNOWN]

    def test_the_arms_payload_route_does_not_know_until_the_run_has_ended(
            self, fake, arrived, tmp_path):
        """There is no earlier answer to give, and nothing has shown that
        this robot software has the call: 501 with the reason, as for any
        probe that could not be asked. The first request after the run asks
        and answers."""
        fake.state.program_state = 2
        app_mod.create_app(config_mod.load(**{
            "robot.ip": fake.host,
            "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.upload_port": fake.upload_port,
            "robot.download_port": fake.download_port,
            "server.data_dir": str(tmp_path),
        }))
        with TestClient(app_mod.app) as c:
            assert _until(lambda: app_mod.capabilities.probed_at is not None,
                          timeout=10.0), "the first sweep never ended"
            during = c.get("/api/v1/robot/payload")
            sent_during = [m for m in arrived if m in (MASS, COG)]
            fake.state.program_state = 1
            assert _until(lambda: app_mod.driver.program_runs() is False,
                          timeout=5.0), "the status never said: no program"
            after = c.get("/api/v1/robot/payload")
        assert during.status_code == 501
        assert "FWS did not send this probe" in during.json()["detail"]
        assert WHY in during.json()["detail"]
        assert sent_during == []
        assert after.status_code == 200
        assert after.json()["mass_kg"] == fake.state.payload_kg
        assert "not_read" not in after.json()


class TestHealth:
    """GET /system/health compared the two payloads on every call, and a
    program on the cell's computer calls it every five seconds."""

    def _not_run(self, body):
        return [e for e in body["checks_not_run"] if e["check"] == CHECK]

    def test_with_no_program_it_compares_as_before(self, client, arrived):
        body = client.get(f"{API}/system/health").json()
        assert sorted(_payload_questions(arrived)) == sorted([MASS, SENSOR])
        assert self._not_run(body) == []

    def test_while_a_program_runs_it_asks_neither(self, client, fake,
                                                  arrived):
        _program(fake, 2)
        del arrived[:]
        body = client.get(f"{API}/system/health").json()
        assert _payload_questions(arrived) == []
        (entry,) = self._not_run(body)
        assert entry["why"].startswith(WHY)
        assert "not a clean result" in entry["means"]
        assert body["all_checks_ran"] is False

    def test_a_mismatch_it_saw_before_is_still_shown(self, client, fake,
                                                     arrived):
        fake.state.ft_payload_kg = 1.0          # the arm carries 2.5
        before = client.get(f"{API}/system/health").json()
        assert any("force sensor payload is 1.0 kg" in w
                   for w in before["warnings"])
        _program(fake, 2)
        del arrived[:]
        time.sleep(0.05)
        body = client.get(f"{API}/system/health").json()
        assert _payload_questions(arrived) == []
        (w,) = [w for w in body["warnings"] if "force sensor payload" in w]
        assert w.startswith(
            "force sensor payload was 1.0 kg while the arm carried 2.5 kg "
            "when the two were last compared, ")
        assert "s ago" in w and "not compared while a program runs" in w
        (entry,) = self._not_run(body)
        assert "last compared" in entry["why"]

    def test_with_no_mismatch_before_there_is_no_warning(self, client, fake):
        client.get(f"{API}/system/health")
        _program(fake, 2)
        body = client.get(f"{API}/system/health").json()
        assert [w for w in body["warnings"] if "payload" in w] == []
        (entry,) = self._not_run(body)
        assert "last compared" in entry["why"] and "agreed" in entry["why"]

    def test_never_compared_says_so(self, client, fake):
        _program(fake, 2)
        (entry,) = self._not_run(client.get(f"{API}/system/health").json())
        assert entry["why"] == f"{WHY}; the two were never compared"

    def test_it_compares_again_when_the_program_has_ended(self, client, fake,
                                                          arrived):
        _program(fake, 2)
        client.get(f"{API}/system/health")
        _program(fake, 1)
        del arrived[:]
        body = client.get(f"{API}/system/health").json()
        assert sorted(_payload_questions(arrived)) == sorted([MASS, SENSOR])
        assert self._not_run(body) == []

    def test_a_new_gateway_remembers_no_comparison(self, client, fake,
                                                   tmp_path):
        fake.state.ft_payload_kg = 1.0
        client.get(f"{API}/system/health")
        assert app_mod._payloads_compared["at"] is not None
        app_mod.create_app(config_mod.load(**{
            "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "server.data_dir": str(tmp_path / "next")}))
        assert app_mod._payloads_compared["at"] is None


class TestTheArmsPayloadRoute:
    """GET /robot/payload."""

    def test_with_no_program_it_is_what_it_was(self, client):
        assert client.get(f"{API}/robot/payload").json() == {
            "mass_kg": 2.5, "cog_mm": [1.0, 2.0, 3.0]}

    def test_while_a_program_runs_it_is_the_last_answer(self, client, fake,
                                                        arrived):
        client.get(f"{API}/robot/payload")
        _program(fake, 2)
        fake.state.payload_kg = 9.0
        del arrived[:]
        time.sleep(0.05)
        r = client.get(f"{API}/robot/payload")
        assert r.status_code == 200
        body = r.json()
        assert _payload_questions(arrived) == []
        assert (body["mass_kg"], body["cog_mm"]) == (2.5, [1.0, 2.0, 3.0])
        assert body["not_read"] == WHY
        assert body["age_s"] >= 0 and body["read_at"] <= time.time()
        assert set(body) == {"mass_kg", "cog_mm", "not_read", "read_at",
                             "age_s"}

    def test_with_no_earlier_answer_it_says_try_again(self, client, fake):
        _program(fake, 2)
        app_mod.driver._kept.clear()
        r = client.get(f"{API}/robot/payload")
        assert r.status_code == 503
        assert r.json()["detail"] == f"{MASS}: {WHY}"


class TestTheSensorsPayloadRoute:
    """GET /force/payload: the sensor's payload beside the arm's."""

    def test_with_no_program_it_is_what_it_was(self, client):
        body = client.get(f"{API}/force/payload").json()
        assert body["robot_payload_kg"] == 2.5
        assert "robot_payload_not_read" not in body
        assert "mismatch_not_checked" not in body

    def test_while_a_program_runs_the_arms_is_the_last_answer(
            self, client, fake, arrived):
        client.get(f"{API}/force/payload")
        _program(fake, 2)
        fake.state.ft_payload_kg = 1.0          # the sensor's is read now
        del arrived[:]
        body = client.get(f"{API}/force/payload").json()
        assert _payload_questions(arrived) == [SENSOR]
        assert body["sensor_payload_kg"] == 1.0
        assert body["robot_payload_kg"] == 2.5
        assert body["robot_payload_not_read"] == WHY
        assert body["robot_payload_age_s"] >= 0
        # A number read now is not compared with one read before the run.
        assert body["mismatch"] is None
        assert body["mismatch_not_checked"] == (
            "the arm's payload is " + WHY)

    def test_with_no_earlier_answer(self, client, fake):
        _program(fake, 2)
        app_mod.driver._kept.clear()
        body = client.get(f"{API}/force/payload").json()
        assert body["robot_payload_kg"] is None
        assert body["robot_payload_not_read"] == WHY
        assert body["robot_payload_age_s"] is None


class TestTheTeachPage:
    """GET /handguide, which a console on its Teach page asks every five
    seconds."""

    def test_with_no_program_the_payload_is_what_it_was(self, client):
        assert client.get(f"{API}/handguide").json()["payload"] == {
            "mass_kg": 2.5, "cog_mm": [1.0, 2.0, 3.0]}

    def test_while_a_program_runs_no_payload_is_asked_for(self, client, fake,
                                                          arrived):
        client.get(f"{API}/handguide")
        _program(fake, 2)
        del arrived[:]
        body = client.get(f"{API}/handguide").json()
        assert _payload_questions(arrived) == []
        assert body["payload"]["mass_kg"] == 2.5
        assert body["payload"]["not_read"] == WHY
        assert body["warnings"] == []
        assert "program" in [b["code"] for b in body["blockers"]]

    def test_with_no_earlier_answer_the_warning_says_what_happened(self):
        load = {"mass_kg": None, "cog_mm": None, "not_read": WHY,
                "read_at": None, "age_s": None}
        (w,) = hg.payload_warnings(load)
        assert w.startswith("the payload on the controller is " + WHY)
        assert "could not be read" not in w

    def test_a_payload_nobody_could_read_is_still_called_that(self):
        (w,) = hg.payload_warnings({"mass_kg": None, "cog_mm": None})
        assert "could not be read" in w

    def test_a_zero_read_now_is_still_called_that(self):
        (w,) = hg.payload_warnings({"mass_kg": 0.0, "cog_mm": [0.0] * 3})
        assert w.startswith("the payload on the controller is 0 kg. ")

    def test_an_old_zero_is_not_shown_as_the_present_one(self):
        (w,) = hg.payload_warnings({
            "mass_kg": 0.0, "cog_mm": [0.0] * 3, "not_read": WHY,
            "read_at": 1.0, "age_s": 12.3})
        assert w.startswith(
            "the payload on the controller was 0 kg when it was last read, "
            "12.3 s ago (" + WHY + "). ")
        assert "bare flange" in w

    def test_the_confirmation_does_not_show_an_old_payload_as_the_present(
            self, client, fake, monkeypatch):
        """Entering is refused while a program runs, by a question of its
        own to the controller. Should the status stream say "runs" a moment
        after that, the payload shown is an earlier answer, and says so."""
        r = client.put(f"{API}/robot/mode",
                       json={"mode": "manual", "confirm": True})
        assert r.status_code == 200, r.text
        client.get(f"{API}/handguide")              # 2.5 kg is read
        monkeypatch.setattr(app_mod.driver, "program_runs", lambda: True)
        r = client.post(f"{API}/handguide/enter", json={})
        assert r.status_code == 400, r.text
        d = r.json()["detail"]
        assert ("which was 2.5 kg when it was last read, " in d["message"]
                and " s ago (" + WHY + "). " in d["message"])
        assert "which is 2.5 kg" not in d["message"]
        assert d["payload"]["not_read"] == WHY

    def test_the_confirmation_of_a_payload_read_now_is_what_it_was(
            self, client, fake):
        r = client.put(f"{API}/robot/mode",
                       json={"mode": "manual", "confirm": True})
        assert r.status_code == 200, r.text
        d = client.post(f"{API}/handguide/enter", json={}).json()["detail"]
        assert "which is 2.5 kg. If that is not" in d["message"]


class TestTheSetupPage:
    """GET /setup/status."""

    def test_with_no_program_it_is_what_it_was(self, client):
        active = client.get(f"{API}/setup/status").json()["active"]
        assert (active["payload_kg"], active["payload_cog_mm"]) == (
            2.5, [1.0, 2.0, 3.0])
        assert "payload_not_read" not in active

    def test_while_a_program_runs_it_shows_the_last_answer(self, client,
                                                           fake, arrived):
        client.get(f"{API}/setup/status")
        _program(fake, 2)
        del arrived[:]
        active = client.get(f"{API}/setup/status").json()["active"]
        assert _payload_questions(arrived) == []
        assert (active["payload_kg"], active["payload_cog_mm"]) == (
            2.5, [1.0, 2.0, 3.0])
        assert active["payload_not_read"] == WHY
        assert active["payload_age_s"] >= 0
        assert active["payload_read_at"] <= time.time()

    def _a_tool_with_another_payload(self, client):
        r = client.put(f"{API}/cell/payloads/head", json={
            "mass_kg": 4.0, "cog_mm": [0, 0, 60], "reason": "weighed"})
        assert r.status_code == 200, r.text
        r = client.put(f"{API}/cell/tools/disc", json={
            "slot": 1, "offset": [0, 0, 50, 0, 0, 0], "payload": "head",
            "reason": "drawing"})
        assert r.status_code == 200, r.text

    def _payload_drift(self, client):
        return [d for d in client.get(f"{API}/setup/status").json()["drift"]
                if d["kind"] == "payload"]

    def test_a_difference_from_the_cell_model_read_now(self, client):
        self._a_tool_with_another_payload(client)
        (d,) = self._payload_drift(client)
        assert d["controller"] == 2.5
        assert d["note"].endswith("the controller's active payload differs")

    def test_a_difference_seen_in_an_old_answer_says_how_old(self, client,
                                                             fake):
        self._a_tool_with_another_payload(client)
        client.get(f"{API}/setup/status")
        _program(fake, 2)
        (d,) = self._payload_drift(client)
        assert d["controller"] == 2.5
        assert "the controller's active payload differed when it was last "\
            "read, " in d["note"]
        assert d["note"].endswith(" s ago (" + WHY + ")")


class TestAPayloadWrittenAsAProgramStarts:
    """Writing a payload is refused while a program runs, by a question of
    its own to the controller. Should the status stream say "runs" a
    moment after that, what was written is not read back, and the answer
    says that, not that the robot software reports no payload."""

    def _apply(self, client):
        r = client.put(f"{API}/cell/payloads/head", json={
            "slot": 0, "mass_kg": 3.0, "cog_mm": [0, 4, 75],
            "reason": "weighed"})
        assert r.status_code == 200, r.text
        tok = client.post(f"{API}/control", json={
            "client_id": "engineer", "domains": ["config"]}).json()["token"]
        r = client.post(f"{API}/cell/payloads/head/apply",
                        headers={"X-FWS-Control-Token": tok},
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 200, r.text
        return r.json()["controller"]

    def test_read_now_it_is_verified_as_before(self, client, fake):
        ctl = self._apply(client)
        assert ctl["verified"] is True
        assert ctl["read_back"] == {"mass_kg": 3.0, "cog_mm": [0.0, 4.0, 75.0]}

    def test_held_back_it_says_so(self, client, fake, monkeypatch):
        monkeypatch.setattr(app_mod.driver, "program_runs", lambda: True)
        ctl = self._apply(client)
        assert fake.state.payload_kg == 3.0, "it was written"
        assert ctl["verified"] is None and ctl["read_back"] is None
        # The answer from before the write is not offered as what is there.
        assert ctl["before"] is None
        assert ctl["detail"] == f"the payload was not read back: {WHY}"


class TestTheFirstSweep:
    """A gateway that starts while a program runs asks the controller what
    it can do. The two payload questions are not sent, and that says
    nothing about the robot software or the link."""

    def test_a_question_held_back_is_not_one_left_unanswered(self, fake):
        d = RobotDriver(fake.host, timeout=5.0, port=fake.rpc_port,
                        offline_after_failures=0)
        d.program_runs = lambda: True
        caps = caps_mod.Capabilities(d)
        sweep = caps_mod._Sweep()
        cap = caps._probe_one("payload.mass", MASS, (0,), sweep)
        assert cap.state == caps_mod.UNKNOWN
        assert cap.detail.startswith("FWS did not send this probe: ")
        assert "not asked while a program runs" in cap.detail
        assert sweep.unanswered_for_s == 0.0 and sweep._since is None


class TestARunWithItsPollers:
    """What was on the link in the run that showed it (an FR20 on robot
    software 3.9.8, 25 Dec 2026): a program ran, a program on the cell's
    computer asked for the gateway's health every five seconds, a console
    stood on its Teach page, and the controller answered the two payload
    questions seconds late. Here both ask twenty times as often."""

    def test_nothing_slow_is_asked_and_a_stop_goes_out_at_once(
            self, client, fake, arrived):
        fake.answer_late(MASS, 3.0, only_while_running=True)
        fake.answer_late(COG, 3.0, only_while_running=True)
        _program(fake, 2)
        slow_before = app_mod.driver.slow_calls["count"]
        del arrived[:]
        done = threading.Event()
        answers: list[int] = []

        def poll(path):
            while not done.is_set():
                answers.append(client.get(path).status_code)
                done.wait(0.05)

        pollers = [threading.Thread(target=poll, args=(f"{API}{path}",),
                                    daemon=True)
                   for path in ("/system/health", "/handguide")]
        for t in pollers:
            t.start()
        try:
            time.sleep(0.6)
            polled = len(answers)
            t0 = time.monotonic()
            r = client.post(f"{API}/motion/stop")
            took = time.monotonic() - t0
        finally:
            done.set()
            for t in pollers:
                t.join(10)
        assert r.status_code == 200, r.text
        assert took < 1.0, f"the stop took {took:.2f} s"
        assert r.json()["link"]["waited_s"] < 0.5
        # Once the program is stopped the two are asked again, so what
        # counts is what arrived before the stop did.
        during_the_run = arrived[:arrived.index("ProgramStop")]
        assert [m for m in during_the_run if m in (MASS, COG)] == []
        assert "GetForceSensorPayload" not in during_the_run
        assert app_mod.driver.slow_calls["count"] == slow_before
        assert polled >= 10 and set(answers) == {200}


# ------------------------------------------------------ asked all the same
ASK = "robot.ask_payload_during_program"


@pytest.fixture
def asking(fake, tmp_path):
    """A gateway that was told to ask all the same, started, its first
    sweep of the controller done."""
    fake.state.payload_kg = 2.5
    fake.state.payload_cog = [1.0, 2.0, 3.0]
    fake.state.ft_payload_kg = 2.5
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        ASK: True,
    }))
    with TestClient(app_mod.app) as c:
        app_mod.control._leases.clear()
        assert _until(lambda: app_mod.telemetry.snapshot().get("fresh"))
        assert _until(lambda: app_mod.capabilities.probed_at is not None,
                      timeout=10.0), "the first sweep never ended"
        yield c
        app_mod.control._leases.clear()


def _says_it_asks(body):
    return [w for w in body["warnings"] if "ask_payload_during_program" in w]


class TestASettingThatAsksAllTheSame:
    """`[robot] ask_payload_during_program`, for one measurement on an arm:
    how long a stop takes there while the controller owes the answer to one
    of the two reads. The gateway ends such a read for a stop
    (tests/test_a_stop_passes_a_read.py); how soon a controller then serves
    the stop has not been measured, and with the two reads held back there
    is no read left that is known to be slow."""

    def test_it_is_off_unless_it_is_set(self, client):
        assert app_mod.settings.robot.ask_payload_during_program is False
        assert app_mod.driver.program_runs is not None

    def test_set_the_driver_is_told_nothing_about_programs(self, asking):
        assert app_mod.settings.robot.ask_payload_during_program is True
        assert app_mod.driver.program_runs is None

    def test_set_both_are_asked_while_a_program_runs(self, asking, fake,
                                                     arrived):
        _program(fake, 2)
        fake.state.payload_kg = 9.0
        del arrived[:]
        r = asking.get(f"{API}/robot/payload")
        assert r.status_code == 200, r.text
        assert r.json() == {"mass_kg": 9.0, "cog_mm": [1.0, 2.0, 3.0]}
        assert _payload_questions(arrived) == [MASS, COG]

    def test_set_health_compares_while_a_program_runs(self, asking, fake,
                                                      arrived):
        _program(fake, 2)
        del arrived[:]
        body = asking.get(f"{API}/system/health").json()
        assert sorted(_payload_questions(arrived)) == sorted([MASS, SENSOR])
        assert [e for e in body["checks_not_run"]
                if e["check"] == CHECK] == []

    @pytest.mark.parametrize("state", [1, 2])
    def test_set_health_says_so_whether_a_program_runs_or_not(
            self, asking, fake, state):
        _program(fake, state)
        (w,) = _says_it_asks(asking.get(f"{API}/system/health").json())
        assert "[robot] ask_payload_during_program = true" in w
        assert "A stop ends such a read" in w
        assert "not been measured" in w

    def test_off_health_has_no_such_warning(self, client):
        assert _says_it_asks(client.get(f"{API}/system/health").json()) == []

    def test_the_lines_of_the_check_and_of_a_start_say_it(self, fake):
        off = config_mod.load(**{"robot.ip": fake.host})
        on = config_mod.load(**{"robot.ip": fake.host, ASK: True})
        assert off.summary()["ask_payload_during_program"] is False
        said = on.summary()["ask_payload_during_program"]
        assert said.startswith("ON -- ")
        assert dict(on.summary_lines())["ask_payload_during_program"] == said

    def test_health_gives_it_to_a_program(self, asking):
        body = asking.get(f"{API}/system/health").json()
        assert body["config"]["ask_payload_during_program"].startswith("ON")

    def test_set_a_stop_ends_one_of_them_and_says_so(self, asking, fake,
                                                     arrived):
        """What the measurement reads on an arm: `link` in the answer to
        the stop."""
        fake.answer_late(MASS, 3.0, only_while_running=True)
        _program(fake, 2)
        answers: list = []
        t = threading.Thread(
            target=lambda: answers.append(
                asking.get(f"{API}/robot/payload").status_code),
            daemon=True)
        t.start()
        assert _until(lambda: fake.unanswered == 1), "the read never went out"
        t0 = time.monotonic()
        r = asking.post(f"{API}/motion/stop")
        took = time.monotonic() - t0
        t.join(10)
        assert r.status_code == 200, r.text
        link = r.json()["link"]
        assert (link["behind"], link["ended"]) == (MASS, True)
        assert link["waited_s"] < 0.5 and took < 1.5, (link, took)
        assert answers == [503]

