"""A stop must be handled while other things are slow.

16 Dec 2026, FR20: a watcher sent POST /motion/stop during a touch probe and
the gateway handled it 2.5 s later, after the move had ended. Every HTTP
request stalled at the same time. The 10 Hz /ws/state loop read the soft
limits from the controller ON the event loop whenever they were not cached,
so a slow call holding the driver lock blocked every request.
"""
from __future__ import annotations

import asyncio
import threading
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import driver as driver_mod


def _build(fake, tmp_path):
    """A gateway on the simulator: built, not started."""
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))


@pytest.fixture
def client(fake, tmp_path):
    _build(fake, tmp_path)
    with TestClient(app_mod.app) as c:
        yield c


def _hold_the_link(driver, monkeypatch, method):
    """From now on `method` holds this driver's link for 0.6 s."""
    real = driver._rpc

    class Slow:
        def __getattr__(self, name):
            fn = getattr(real, name)

            def call(*a):
                if name == method:
                    time.sleep(0.6)
                return fn(*a)
            return call

    monkeypatch.setattr(driver, "_rpc", Slow())


def _slow_calls_in(published):
    return [e["method"] for e in published if e["kind"] == "driver.slow_call"]


# A read the simulator answers and nothing in the gateway sends, so a slow
# one is the test's own call and no loop's.
ONLY_HERE = "GetSDKVersion"


class TestTheStateStreamNeverCallsTheRobotOnTheLoop:
    def test_a_slow_limits_read_does_not_hold_up_a_stop(
            self, client, monkeypatch):
        monkeypatch.setattr(app_mod, "_LIMITS", None)

        def joint_limits():
            # A call that waited for a busy driver and then gave up: nothing
            # is cached, so the old loop tried again on its next tick.
            time.sleep(1.5)
            raise app_mod.RobotError("driver busy")

        monkeypatch.setattr(app_mod.driver, "joint_limits", joint_limits)
        with client.websocket_connect("/ws/state") as ws:
            ws.receive_text()
            ws.receive_text()
            t0 = time.monotonic()
            r = client.post("/api/v1/motion/stop")
            took = time.monotonic() - t0
        assert r.status_code == 200
        assert took < 1.0, f"the stop waited {took:.2f} s behind the stream"

    def test_the_stream_sends_limits_once_they_arrive(self, client,
                                                      monkeypatch):
        monkeypatch.setattr(app_mod, "_LIMITS", None)
        monkeypatch.setattr(app_mod.driver, "joint_limits",
                            lambda: [(-1.0, 1.0)] * 6)
        with client.websocket_connect("/ws/state") as ws:
            deadline = time.monotonic() + 3.0
            got = None
            while time.monotonic() < deadline:
                import json
                got = json.loads(ws.receive_text()).get("limits")
                if got:
                    break
        assert got == [[-1.0, 1.0]] * 6


class TestStallsAreSeen:
    def test_a_blocked_loop_is_counted(self):
        before = app_mod._loop_stalls["count"]

        async def run():
            task = asyncio.create_task(app_mod._watch_event_loop(0.05))
            await asyncio.sleep(0.1)
            time.sleep(0.5)            # something blocks the loop
            await asyncio.sleep(0.2)
            task.cancel()

        asyncio.run(run())
        assert app_mod._loop_stalls["count"] > before
        assert app_mod._loop_stalls["last"]["late_s"] >= 0.3

    def test_health_reports_stalls(self, client):
        d = client.get("/api/v1/system/health").json()
        assert "count" in d["event_loop_stalls"]
        assert d["event_loop_stalls"]["threshold_s"] == app_mod.LOOP_STALL_S


class TestStandstillMeansStill:
    """The old check passed any joint slower than 0.05 deg per frame."""

    def _feed(self, monkeypatch, step_deg):
        state = {"n": 0}

        def snap():
            state["n"] += 1
            n = state["n"]
            return {"connected": True, "frames": n, "ts": time.time(),
                    "joints": [n * step_deg, 0, 0, 0, 0, 0]}

        monkeypatch.setattr(app_mod.telemetry, "snapshot", snap)

    def test_a_slow_move_is_not_standstill(self, monkeypatch):
        # 0.01 deg per frame: passed the old per-frame test every time.
        self._feed(monkeypatch, 0.01)
        assert app_mod._confirm_standstill(window_s=0.8) is False

    def test_a_still_arm_is_standstill(self, monkeypatch):
        self._feed(monkeypatch, 0.0)
        assert app_mod._confirm_standstill(window_s=0.8) is True


class TestSlowControllerCallsAreNamed:
    """A 1.2 s status gap every 15 s on the FR20 had nothing in the access
    log to explain it. The call that held the connection is now named."""

    def test_a_slow_call_is_recorded_and_published(self, client, fake,
                                                   monkeypatch):
        seen = []
        monkeypatch.setattr(app_mod.driver, "on_slow",
                            lambda m, s: seen.append((m, s)))
        before = app_mod.driver.slow_calls["count"]
        real = app_mod.driver._rpc

        class Slow:
            def __getattr__(self, name):
                fn = getattr(real, name)

                def call(*a):
                    if name == "GetSoftwareVersion":
                        time.sleep(0.6)
                    return fn(*a)
                return call

        monkeypatch.setattr(app_mod.driver, "_rpc", Slow())
        app_mod.driver._call("GetSoftwareVersion")
        assert app_mod.driver.slow_calls["count"] >= before + 1
        assert "GetSoftwareVersion" in app_mod.driver.slow_calls["by_method"]
        assert seen and seen[-1][0] == "GetSoftwareVersion"
        d = client.get("/api/v1/system/health").json()
        assert "GetSoftwareVersion" in d["slow_controller_calls"]["by_method"]

    def test_it_is_an_event_while_its_gateway_is_up(self, client,
                                                    monkeypatch):
        published = []
        monkeypatch.setattr(app_mod.bus, "on_publish", published.append)
        _hold_the_link(app_mod.driver, monkeypatch, ONLY_HERE)
        app_mod.driver._call(ONLY_HERE)
        assert ONLY_HERE in _slow_calls_in(published)

    def test_a_call_that_ends_under_the_next_gateway_is_no_event(
            self, fake, tmp_path, monkeypatch):
        """The events are the process's: what is published reaches the
        listeners of the gateway the process holds now and is written into
        its history. A call can end after the next gateway is built. In this
        suite a fault poll that was waiting out dropped connects when its
        test ended was reported during the next test, on that test's
        gateway (once in a full run, 23 Dec 2026). The driver still counts
        the call."""
        _build(fake, tmp_path)
        with TestClient(app_mod.app):
            earlier = app_mod.driver
        _build(fake, tmp_path)
        published = []
        monkeypatch.setattr(app_mod.bus, "on_publish", published.append)
        _hold_the_link(earlier, monkeypatch, ONLY_HERE)
        earlier._call(ONLY_HERE)
        assert earlier.slow_calls["by_method"][ONLY_HERE]["count"] == 1
        assert ONLY_HERE not in _slow_calls_in(published)

    def test_a_slow_stop_as_the_gateway_goes_away_is_an_event(
            self, fake, tmp_path, monkeypatch):
        """The stop on shutdown is sent after the run's own flag is set. A
        report that looked at that flag would lose the one slow call a
        reader of the history most wants named. So the report goes by the
        gateway the process holds, and this run's gateway is still that."""
        _build(fake, tmp_path)
        app_mod.control._leases.clear()
        published = []
        monkeypatch.setattr(app_mod.bus, "on_publish", published.append)
        try:
            with TestClient(app_mod.app):
                app_mod.control.acquire("panel", ["motion"])
                _hold_the_link(app_mod.driver, monkeypatch, "StopMotion")
        finally:
            app_mod.control._leases.clear()
        assert ("StopMotion", ()) in fake.calls
        assert "StopMotion" in _slow_calls_in(published)


class TestLoopsNobodyWaitsOnMakeShortReads:
    """17 Dec 2026, FR20: background calls that met ignored connects held
    the one controller connection for 5 s each, and GET /robot/state waited
    behind them (tests/test_controller_ignores_connects.py). A stop goes
    ahead of the calls that wait, not of the one on the wire
    (PriorityLock), so it would have waited as long. Since then the gateway
    starts such loops through _in_background, and a read made there carries
    the short background timeout.

    No test held that: with the mark taken out of _in_background the whole
    suite passed (23 Dec 2026). The fault poller passes a timeout of its
    own, and in the test of how long a background read holds the link no
    other loop makes a read."""

    def test_a_read_made_in_such_a_loop_carries_the_short_timeout(
            self, fake, tmp_path, monkeypatch):
        _build(fake, tmp_path)
        carried = []
        real = app_mod.driver._rpc

        class Spy:
            def __getattr__(self, name):
                fn = getattr(real, name)

                def call(*a):
                    if name == ONLY_HERE:
                        carried.append(app_mod.driver._transport.call_timeout)
                    return fn(*a)
                return call

        monkeypatch.setattr(app_mod.driver, "_rpc", Spy())
        app_mod._in_background(lambda done: app_mod.driver._call(ONLY_HERE),
                               threading.Event())
        # And only there: the same read by a caller someone waits on has no
        # timeout of its own, so the driver's full one applies.
        app_mod.driver._call(ONLY_HERE)
        assert carried == [driver_mod.BACKGROUND_TIMEOUT_S, None]

    def test_the_gateway_starts_its_loops_that_way(self, fake, tmp_path,
                                                   monkeypatch):
        """All six, and not the backup scheduler: its own driver needs
        minutes for a controller backup (the note where they are started)."""
        started = []
        monkeypatch.setattr(app_mod, "_in_background",
                            lambda loop, done: started.append(loop))
        _build(fake, tmp_path)
        with TestClient(app_mod.app):
            deadline = time.monotonic() + 5.0
            while len(started) < 6 and time.monotonic() < deadline:
                time.sleep(0.01)
        assert set(started) == {
            app_mod._error_poller, app_mod._recorder_sampler,
            app_mod._cross_checker, app_mod._gripper_monitor,
            app_mod.handguide.monitor_loop,
            app_mod.path_recorder.monitor_loop}
        assert len(started) == 6
