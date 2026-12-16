"""A stop must be handled while other things are slow.

16 Dec 2026, FR20: a watcher sent POST /motion/stop during a touch probe and
the gateway handled it 2.5 s later, after the move had ended. Every HTTP
request stalled at the same time. The 10 Hz /ws/state loop read the soft
limits from the controller ON the event loop whenever they were not cached,
so a slow call holding the driver lock blocked every request.
"""
from __future__ import annotations

import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod


@pytest.fixture
def client(fake, tmp_path):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    with TestClient(app_mod.app) as c:
        yield c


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
