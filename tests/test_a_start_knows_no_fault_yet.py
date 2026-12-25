"""A gateway that starts has not been told of a fault yet.

The fault poller's last answer is kept in one record of the module. It
stayed there when the app ended, so a second app in the same process began
with it. Until its own poller was first answered, it said what the app
before it had been told as its own: in the MQTT `fault` message, which the
broker retains, in the `/ws/state` frame, in the metrics and in the
recorder's rows. That was a fault this controller did not have, or "no
fault" for one that had one.

A gateway in service is the one app of its process and was not affected. A
test suite holds many, and so does anybody who uses `fws.testing.harness`
more than once. It was found by a test of the MQTT topic that read 1/113
for a healthy controller whenever the test before it on the same worker had
ended in that fault.
"""
from __future__ import annotations

import contextlib
import time

import pytest
from fastapi.testclient import TestClient
from test_mqtt import Broker, wait_for

from fws import app as app_mod
from fws import config as config_mod
from fws.testing.fake_controller import FakeController

API = "/api/v1"
MQTT = {"mqtt.enabled": True, "mqtt.robot_id": "fr5-cell1"}


def _settings(controller, folder, **extra):
    return config_mod.load(**{
        "robot.ip": controller.host, "robot.rpc_port": controller.rpc_port,
        "robot.telemetry_port": controller.stream_port,
        "robot.upload_port": controller.upload_port,
        "robot.download_port": controller.download_port,
        "server.data_dir": str(folder), **extra})


def _answer():
    e = app_mod._errors
    return e.get("ok"), e.get("main"), e.get("sub")


def _a_run_that_was_told(main: int, sub: int, folder) -> None:
    """A whole run of the gateway on a controller of its own, as every test
    of a suite has one: started, told `main`/`sub` by it, and ended."""
    with FakeController(jog_start_latency_s=0.05,
                        transfer_port_delay_s=0.05) as before:
        time.sleep(0.15)
        if main or sub:
            before.trip_fault(main, sub)
        app_mod.create_app(_settings(before, folder))
        started = time.time()
        with TestClient(app_mod.app):
            wait_for(lambda: _answer() == (True, main, sub)
                     and app_mod._errors["at"] >= started,
                     why=f"the fault poll was never answered {main}/{sub}")


@pytest.fixture
def told_of_a_fault(tmp_path):
    _a_run_that_was_told(1, 22, tmp_path / "the run before")


@pytest.fixture
def told_of_no_fault(tmp_path):
    _a_run_that_was_told(0, 0, tmp_path / "the run before")


@pytest.fixture
def went_unanswered(tmp_path):
    """A whole run of the gateway whose controller was not there: its fault
    poll was never answered, and the record says why."""
    with FakeController() as gone:
        pass
    app_mod.create_app(_settings(gone, tmp_path / "the run before"))
    started = time.time()
    with TestClient(app_mod.app):
        wait_for(lambda: app_mod._errors.get("msg")
                 and app_mod._errors["at"] >= started,
                 why="the fault poll never failed")
    assert app_mod._errors["ok"] is False


@pytest.fixture
def not_answered_yet(monkeypatch):
    """This run's fault poller is kept from asking, so the time before its
    first answer lasts as long as a test needs."""
    monkeypatch.setattr(app_mod, "_error_poller", lambda done: None)


@contextlib.contextmanager
def _this_run(controller, tmp_path, **extra):
    app_mod.create_app(_settings(controller, tmp_path / "this run", **extra))
    with TestClient(app_mod.app) as c:
        yield c


@contextlib.contextmanager
def _this_run_with_a_broker(controller, tmp_path):
    with Broker() as b, _this_run(controller, tmp_path, **MQTT,
                                  **{"mqtt.port": b.port}):
        yield b


def _said(b: Broker) -> list[tuple]:
    return [(m["payload"]["known"], m["payload"]["faulted"],
             m["payload"]["main"], m["payload"]["sub"])
            for m in b.topics("/fault")]


class TestBeforeTheFirstAnswer:
    """The run before was told of 1/22. This one has been told nothing, and
    its controller is healthy."""

    @pytest.fixture
    def client(self, told_of_a_fault, not_answered_yet, fake, tmp_path):
        with _this_run(fake, tmp_path) as c:
            yield c

    def test_the_record_holds_no_answer(self, client):
        assert _answer() == (False, 0, 0)
        assert app_mod._errors.get("at") is None

    def test_nor_why_a_run_before_went_unanswered(
            self, went_unanswered, not_answered_yet, fake, tmp_path):
        with _this_run(fake, tmp_path):
            assert app_mod._errors.get("msg") is None
            assert app_mod._errors.get("at") is None

    def test_the_state_stream_names_no_fault_code(self, client):
        with client.websocket_connect("/ws/state") as ws:
            frame = ws.receive_json()
        assert (frame["error_main"], frame["error_sub"]) == (0, 0)

    def test_the_metrics_name_no_fault(self, client):
        lines = client.get(f"{API}/metrics").text.splitlines()
        assert "fws_robot_faulted 0" in lines
        assert "fws_robot_error_code 0" in lines

    def test_the_recorder_writes_no_fault_code(self, client):
        rows = wait_for(lambda: list(app_mod.recorder._ring),
                        why="the recorder was fed nothing")
        assert {(r["error_main"], r["error_sub"]) for r in rows} == {(0, 0)}

    def test_the_fault_topic_says_it_is_not_known(
            self, told_of_a_fault, not_answered_yet, fake, tmp_path):
        with _this_run_with_a_broker(fake, tmp_path) as b:
            wait_for(lambda: b.topics("/fault"))
            assert _said(b) == [(False, None, None, None)]


class TestNoFaultIsNotKnownEither:
    """The run before was told of no fault. This one's controller is in
    one, and has not been asked."""

    def test_the_fault_topic_does_not_say_no_fault(
            self, told_of_no_fault, not_answered_yet, fake, tmp_path):
        fake.trip_fault(1, 22)
        with _this_run_with_a_broker(fake, tmp_path) as b:
            wait_for(lambda: b.topics("/fault"))
            assert _said(b) == [(False, None, None, None)]
            assert _answer() == (False, 0, 0)


class TestWithNothingHeld:
    """As a gateway runs: its poller asks, and its controller answers."""

    def test_no_fault_message_names_the_fault_of_the_run_before(
            self, told_of_a_fault, fake, tmp_path):
        with _this_run_with_a_broker(fake, tmp_path) as b:
            wait_for(lambda: (True, False, 0, 0) in _said(b), 8,
                     why="the fault topic never said: no fault")
            said = _said(b)
        assert all(faulted is not True for _, faulted, _, _ in said), said

    def test_no_event_names_a_fault_of_the_run_before_as_the_cause(
            self, told_of_a_fault, fake, tmp_path):
        """`fault.followed` says that one fault replaced another, and that
        the first is the likely cause. The first was the other run's."""
        fake.trip_fault(1, 117)
        sub = app_mod.bus.subscribe(["fault"])
        try:
            started = time.time()
            with _this_run(fake, tmp_path):
                wait_for(lambda: _answer() == (True, 1, 117)
                         and app_mod._errors["at"] >= started, 8,
                         why="the fault poll was never answered 1/117")
            seen = []
            while (event := sub.get(timeout=0.2)) is not None:
                seen.append(event)
        finally:
            sub.close()
        assert [e for e in seen if e["kind"] == "fault.followed"] == [], seen

    def test_a_fault_there_at_the_start_is_the_first_thing_known(
            self, told_of_no_fault, fake, tmp_path):
        fake.trip_fault(1, 22)
        with _this_run_with_a_broker(fake, tmp_path) as b:
            known = wait_for(lambda: [s for s in _said(b) if s[0]], 8,
                             why="the fault topic never said what is known")
        assert known[0] == (True, True, 1, 22), _said(b)
        assert _answer() == (True, 1, 22)
