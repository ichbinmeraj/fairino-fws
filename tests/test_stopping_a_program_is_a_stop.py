"""POST /execution/stop is a stop, and is sent as one.

It stops the running program with ProgramStop and StopMotion, and it is
what the Stop button of the console's program card sends. It sent the two
as ordinary calls. So it waited in the queue for the link behind whatever
was there before it, a read the controller answered late among them, and
while the circuit breaker held the controller for gone it was refused
without being sent. POST /motion/stop did neither: its calls go on the stop
path (RobotDriver.stop_call).

Now the two calls of this route go the same way: to the front of the queue,
past the breaker, and a read that has the link is ended for them
(tests/test_a_stop_passes_a_read.py). What the route sends is what it sent.
"""
from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import stopping
from fws.driver import RobotDriver, RobotError

API = "/api/v1"
SLOW_READ = "GetTargetPayload"
KEPT_BACK_S = 4.0


def _until(pred, timeout=4.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return False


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
def gateway(fake, tmp_path):
    """A gateway on the simulator that is built and not started: none of
    its loops asks the controller anything, so what is on the link is the
    test's."""
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    return TestClient(app_mod.app)


@pytest.fixture
def a_read_has_the_link(fake, gateway):
    fake.answer_late(SLOW_READ, KEPT_BACK_S)
    box: dict = {}

    def read():
        try:
            box["answer"] = app_mod.driver._call(SLOW_READ, 0)
        except Exception as e:
            box["error"] = e

    t = threading.Thread(target=read, daemon=True)
    t.start()
    assert _until(lambda: fake.unanswered == 1), "the read never went out"
    yield box
    fake.answer_late(SLOW_READ, 0)
    t.join(KEPT_BACK_S + 2)


class TestWithAReadOnTheWire:
    def test_the_program_is_stopped_at_once(self, fake, gateway, arrived,
                                            a_read_has_the_link):
        fake.state.program_state = 2
        t0 = time.monotonic()
        r = gateway.post(f"{API}/execution/stop")
        took = time.monotonic() - t0
        assert r.status_code == 200, r.text
        assert took < KEPT_BACK_S / 2, f"it took {took:.2f} s"
        assert r.json()["results"] == {"ProgramStop": "ok",
                                       "StopMotion": "ok"}
        assert fake.state.program_state == 1
        # After the read, the next two things the controller got.
        assert arrived[arrived.index(SLOW_READ) + 1:] == ["ProgramStop",
                                                          "StopMotion"]

    def test_the_read_was_ended_for_it(self, fake, gateway,
                                       a_read_has_the_link):
        gateway.post(f"{API}/execution/stop")
        assert _until(lambda: "error" in a_read_has_the_link)
        assert "a stop was waiting for the link" in str(
            a_read_has_the_link["error"])

    def test_it_says_what_it_waited_for(self, fake, gateway,
                                        a_read_has_the_link):
        link = gateway.post(f"{API}/execution/stop").json()["link"]
        assert link["behind"] == SLOW_READ and link["ended"] is True
        assert 0 <= link["waited_s"] < 0.5
        assert link["waited_s"] <= link["took_s"] < KEPT_BACK_S / 2


class TestWhileTheControllerIsHeldForGone:
    """After a few calls in a row that got no answer, the driver refuses
    ordinary calls for a moment without sending them. A stop is sent."""

    def test_it_is_sent(self, fake, gateway, arrived):
        app_mod.driver._offline_until = time.monotonic() + 60.0
        with pytest.raises(RobotError):
            app_mod.driver._call("GetSDKVersion")
        fake.state.program_state = 2
        r = gateway.post(f"{API}/execution/stop")
        assert r.status_code == 200, r.text
        assert r.json()["results"] == {"ProgramStop": "ok",
                                       "StopMotion": "ok"}
        assert arrived == ["ProgramStop", "StopMotion"]
        assert fake.state.program_state == 1


class TestWhatItAnswers:
    def test_with_nothing_in_the_way(self, fake, gateway):
        body = gateway.post(f"{API}/execution/stop").json()
        assert body["stop_requested"] is True
        assert body["results"] == {"ProgramStop": "ok", "StopMotion": "ok"}
        assert body["link"]["behind"] is None
        assert body["link"]["ended"] is None
        assert body["link"]["waited_s"] < 0.5

    def test_a_call_that_fails_does_not_cost_the_other(self, fake, gateway,
                                                       arrived, monkeypatch):
        def refuse():
            raise RobotError("ProgramStop returned error 3")

        monkeypatch.setattr(app_mod.driver, "program_stop", refuse)
        r = gateway.post(f"{API}/execution/stop")
        assert r.status_code == 200
        assert r.json()["results"] == {
            "ProgramStop": "error: ProgramStop returned error 3",
            "StopMotion": "ok"}
        assert arrived == ["StopMotion"]

    def test_whatever_a_call_fails_with(self, fake, gateway, monkeypatch):
        """An error nobody foresaw is one failed step, and the route still
        answers 200."""
        def boom():
            raise ZeroDivisionError("division by zero")

        monkeypatch.setattr(app_mod.driver, "stop_motion", boom)
        r = gateway.post(f"{API}/execution/stop")
        assert r.status_code == 200
        assert r.json()["results"] == {
            "ProgramStop": "ok",
            "StopMotion": "error: ZeroDivisionError: division by zero"}

    def test_its_record_says_what_it_waited_for(self, fake, gateway,
                                                a_read_has_the_link):
        gateway.post(f"{API}/execution/stop")
        rows = [e for e in app_mod.audit.recent(50)
                if e["action"] == "execution.stop"]
        assert rows, "no execution.stop in the audit log"
        assert rows[0]["results"] == {"ProgramStop": "ok", "StopMotion": "ok"}
        assert rows[0]["link"]["behind"] == SLOW_READ
        assert rows[0]["link"]["ended"] is True


class TestTheRoutineItRuns:
    def test_the_two_calls_in_their_order_on_the_stop_path(self, fake,
                                                           arrived):
        driver = RobotDriver(fake.host, timeout=5.0, port=fake.rpc_port)
        on_the_stop_path: list[str] = []
        real = driver.stop_call

        def stop_call(method, *args):
            on_the_stop_path.append(method)
            return real(method, *args)

        driver.stop_call = stop_call
        out = stopping.stop_program(driver)
        assert out["results"] == {"ProgramStop": "ok", "StopMotion": "ok"}
        assert arrived == ["ProgramStop", "StopMotion"]
        assert on_the_stop_path == ["ProgramStop", "StopMotion"]
        assert set(out["link"]) == {"waited_s", "behind", "ended", "took_s"}

    def test_it_never_raises(self, fake):
        """A controller that is not there: both calls fail, and that is the
        answer."""
        driver = RobotDriver("127.0.0.1", timeout=0.3, port=1)
        out = stopping.stop_program(driver)
        assert sorted(out["results"]) == ["ProgramStop", "StopMotion"]
        assert all(v.startswith("error: ") for v in out["results"].values())


class TestWhoMaySendIt:
    """It is not one of the open paths. With API keys configured it needs
    one, and without one nothing is sent. The stop that needs no key is
    POST /motion/stop, which stops the program as well. That is as it was:
    this change is about how the two calls are sent."""

    @pytest.fixture
    def with_keys(self, fake, tmp_path):
        keys = tmp_path / "keys"
        keys.write_text("a-key-for-this-test  the console\n")
        app_mod.create_app(config_mod.load(**{
            "robot.ip": fake.host,
            "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.upload_port": fake.upload_port,
            "robot.download_port": fake.download_port,
            "server.data_dir": str(tmp_path / "data"),
            "auth.api_keys_file": str(keys),
        }))
        return TestClient(app_mod.app)

    def test_without_a_key_it_is_refused_and_nothing_is_sent(
            self, with_keys, arrived):
        r = with_keys.post(f"{API}/execution/stop")
        assert r.status_code == 401
        assert arrived == []

    def test_with_one_it_is_sent(self, with_keys, arrived):
        r = with_keys.post(f"{API}/execution/stop",
                           headers={"X-API-Key": "a-key-for-this-test"})
        assert r.status_code == 200, r.text
        assert arrived == ["ProgramStop", "StopMotion"]

    def test_the_stop_that_needs_none(self, with_keys, fake, arrived):
        fake.state.program_state = 2            # a program runs
        r = with_keys.post(f"{API}/motion/stop")
        assert r.status_code == 200, r.text
        assert "ProgramStop" in arrived and "StopMotion" in arrived
        assert fake.state.program_state == 1
