"""A stop must be handled while other things are slow.

16 Dec 2026, FR20: a watcher sent POST /motion/stop during a touch probe and
the gateway handled it 2.5 s later, after the move had ended. Every HTTP
request stalled at the same time. The 10 Hz /ws/state loop read the soft
limits from the controller ON the event loop whenever they were not cached,
so a slow call holding the driver lock blocked every request.
"""
from __future__ import annotations

import asyncio
import gc
import socket
import threading
import time
import types

import pytest
from conftest import collector_off
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import driver as driver_mod
from fws import handguide, zones_api


def _build(fake, tmp_path, **settings):
    """A gateway on the simulator: built, not started."""
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        **settings,
    }))


@pytest.fixture
def client(fake, tmp_path):
    _build(fake, tmp_path)
    with TestClient(app_mod.app) as c:
        yield c


def _guide(c):
    """Somebody guides the arm by hand: the lease, manual mode and the
    confirmation, as the page sends them. Returns the lease's header."""
    assert _until(lambda: c.get("/api/v1/state").json().get("joints"))
    h = {"X-FWS-Control-Token": c.post("/api/v1/control", json={
        "client_id": "alex", "domains": ["motion", "config"]}).json()["token"]}
    r = c.put("/api/v1/robot/mode", headers=h,
              json={"mode": "manual", "confirm": True})
    assert r.status_code == 200, r.text
    r = c.post("/api/v1/handguide/enter", headers=h, json={"confirm": True})
    assert r.status_code == 200, r.text
    return h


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


def _timeouts_carried(driver, monkeypatch, method, on_thread=None,
                      answered=lambda: True):
    """The list that fills, from now on, with the timeout each `method` of
    this driver carries: None for a call with none of its own, which gets
    the driver's full one. With `on_thread`, that thread's calls only.
    While `answered()` is false no `method` gets an answer, on any thread."""
    carried = []
    real = driver._rpc

    class Noting:
        def __getattr__(self, name):
            fn = getattr(real, name)

            def call(*a):
                if name == method:
                    if on_thread in (None, threading.get_ident()):
                        carried.append(driver._transport.call_timeout)
                    if not answered():
                        raise TimeoutError("the controller does not answer")
                return fn(*a)
            return call

    monkeypatch.setattr(driver, "_rpc", Noting())
    return carried


def _until(happened, timeout_s=5.0):
    """Wait for it, `timeout_s` at most. Says whether it happened, and does
    not ask again once it has: `happened` may be a step that is repeated."""
    deadline = time.monotonic() + timeout_s
    while not happened():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


class _Clock:
    """A module's `time` with a monotonic clock the test sets. Everything
    else is the real `time`."""

    def __init__(self, now):
        self.now = now

    def monotonic(self):
        return self.now

    def __getattr__(self, name):
        return getattr(time, name)


def _unanswered_on_a_clock(driver, monkeypatch, method):
    """From now on no `method` of this driver is answered, and the driver is
    on a clock the test owns. Such a call waits out the timeout it carries,
    the driver's full one when it carries none: that moves the clock and
    takes no time. Then it fails as a socket does. Returns the list that
    fills with how long each one held the link."""
    clock = _Clock(1000.0)
    monkeypatch.setattr(driver_mod, "time", clock)
    real, link = driver._rpc, driver._transport

    class Silent:
        def __getattr__(self, name):
            fn = getattr(real, name)

            def call(*a):
                if name != method:
                    return fn(*a)
                clock.now += (link._timeout if link.call_timeout is None
                              else link.call_timeout)
                raise TimeoutError("timed out")
            return call

    monkeypatch.setattr(driver, "_rpc", Silent())
    held = []
    note = driver._note_held

    def noting(name, held_s):
        if name == method:
            held.append(round(held_s, 3))
        return note(name, held_s)

    monkeypatch.setattr(driver, "_note_held", noting)
    return held


def _ignores_connects_on_a_clock(driver, monkeypatch):
    """From now on the controller accepts no connection from the driver,
    and the driver is on a clock the test owns. An attempt to connect waits
    out the time it is given, which moves the clock and takes no time, and
    fails as a socket does. Returns the list that fills with each call and
    how long it held the link."""
    clock = _Clock(1000.0)
    monkeypatch.setattr(driver_mod, "time", clock)

    class NoConnects:
        def create_connection(self, address, timeout, *more):
            clock.now += timeout
            raise TimeoutError("timed out")

        def __getattr__(self, name):
            return getattr(socket, name)

    monkeypatch.setattr(driver_mod, "socket", NoConnects())
    held = []
    note = driver._note_held

    def noting(name, held_s):
        held.append((name, round(held_s, 3)))
        return note(name, held_s)

    monkeypatch.setattr(driver, "_note_held", noting)
    return held


@pytest.fixture
def frames_only(fake, tmp_path):
    """A gateway that is built and reads the status stream, with none of
    its loops running: what the controller is asked, the test asks."""
    _build(fake, tmp_path)
    app_mod.telemetry.start()
    try:
        assert _until(lambda: app_mod.telemetry.snapshot().get("fresh"))
        yield
    finally:
        app_mod.telemetry.close()


def _slow_calls_in(published):
    return [e["method"] for e in published if e["kind"] == "driver.slow_call"]


# A read the simulator answers and nothing in the gateway sends, so a slow
# one is the test's own call and no loop's.
ONLY_HERE = "GetSDKVersion"

# The two calls of the gateway's own monitors that the command table and
# the name Get* say different things about: a read that is not named so
# (the hand-guide monitor's question), and a call named so that is no read
# (the path recorder's, when its monitor ends a recording).
NOT_NAMED_GET, NAMED_GET = "IsInDragTeach", "GetTPDStartPose"

# A zone the simulator's arm is in, wherever it stands.
ARM_IS_IN_IT = {"shape": "box", "center": [0, 0, 500],
                "size": [4000, 4000, 4000]}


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


class TestACountOfStallsIsTheGatewaysOwn:
    """A full garbage collection of the test process stalls every event
    loop in it, and the tests that count stalls keep the collector from
    starting meanwhile (`no_collection` in conftest.py, with what was
    measured). The switch is the whole process's: left off, the process
    would only grow."""

    def test_the_collector_is_off_inside_and_on_again_after(self):
        assert gc.isenabled()
        with collector_off():
            assert not gc.isenabled()
        assert gc.isenabled()

    def test_also_after_a_test_that_fails(self):
        with pytest.raises(RuntimeError, match="the test failed"), \
                collector_off():
            raise RuntimeError("the test failed")
        assert gc.isenabled()

    def test_one_that_was_off_before_stays_off(self):
        gc.disable()
        try:
            with collector_off():
                pass
            assert not gc.isenabled()
        finally:
            gc.enable()

    def test_the_fixture_is_that_switch(self, no_collection):
        assert not gc.isenabled()


@pytest.mark.usefixtures("no_collection")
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


def _pause(block_s, after_s=0.0):
    """The watch as the gateway starts it, and one thing that blocks its
    loop for `block_s`, `after_s` after the watch went to sleep. Returns how
    many stalls the watch counted and what it reported last."""
    before = app_mod._loop_stalls["count"]

    async def run():
        task = asyncio.create_task(app_mod._watch_event_loop())
        await asyncio.sleep(0)         # the watch has just gone to sleep
        if after_s:
            await asyncio.sleep(after_s)
        time.sleep(block_s)            # something blocks the loop
        await asyncio.sleep(0.15)      # the watch wakes and looks
        task.cancel()

    asyncio.run(run())
    return (app_mod._loop_stalls["count"] - before,
            app_mod._loop_stalls["last"])


@pytest.mark.usefixtures("no_collection")
class TestAPauseIsCountedWheneverItStarts:
    """The watch sleeps, wakes and sees how late it woke. A pause that
    starts just after it went to sleep makes it late by the pause less one
    sleep, so with a sleep of 0.1 s and a count above 0.25 s late, a pause of
    0.25 to 0.35 s was counted or not by where in a sleep it began. Measured
    on the simulator: three of five pauses of 0.28 to 0.30 s were counted.
    A count of none must mean that there was none."""

    @pytest.mark.parametrize("after_s", [0.0, 0.01, 0.03, 0.06, 0.09])
    def test_a_pause_as_long_as_the_threshold_is_counted(self, after_s):
        counted, _ = _pause(app_mod.LOOP_STALL_S + 0.01, after_s)
        assert counted == 1

    def test_how_long_it_was_is_known_to_within_one_look(self):
        counted, last = _pause(0.4)
        assert counted == 1
        assert 0.4 - app_mod.LOOP_LOOK_S <= last["late_s"] < 1.0

    @pytest.mark.parametrize("after_s", [0.0, 0.01, 0.03])
    def test_a_short_pause_is_not_counted(self, after_s):
        counted, _ = _pause(0.05, after_s)
        assert counted == 0

    def test_health_says_how_often_the_watch_looks(self, client):
        stalls = client.get("/api/v1/system/health").json()["event_loop_stalls"]
        assert stalls["looks_every_s"] == app_mod.LOOP_LOOK_S
        # One look is a small part of what counts as a stall: what is
        # counted below the threshold is never far below it.
        assert app_mod.LOOP_LOOK_S <= app_mod.LOOP_STALL_S / 10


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
    """Since 17 Dec 2026 (9ba366f, after calls of up to 5 s on the FR20's
    controller connection) the gateway starts the loops nobody waits on
    through _in_background, and a read made there carries the short
    background timeout. A stop goes ahead of the calls that wait, not of
    the one on the wire (PriorityLock), so how long such a read may hold
    the link is how long a stop may wait for it.

    No test held that: with the mark taken out of _in_background the whole
    suite passed (23 Dec 2026). The fault poller passes a timeout of its
    own, and in the test of how long a background read holds the link no
    other loop makes a read."""

    def test_a_read_made_in_such_a_loop_carries_the_short_timeout(
            self, fake, tmp_path, monkeypatch):
        _build(fake, tmp_path)
        carried = _timeouts_carried(app_mod.driver, monkeypatch, ONLY_HERE)
        app_mod._in_background(lambda done: app_mod.driver._call(ONLY_HERE),
                               threading.Event())
        # And only there: the same read by a caller someone waits on has no
        # timeout of its own, so the driver's full one applies.
        app_mod.driver._call(ONLY_HERE)
        assert carried == [driver_mod.BACKGROUND_TIMEOUT_S, None]

    def test_a_command_made_in_such_a_loop_carries_none(
            self, fake, tmp_path, monkeypatch):
        """Reads only. A command cut short after the controller acted would
        be reported as failed when it happened (the note in the driver's
        _call), so it keeps the driver's full timeout."""
        _build(fake, tmp_path)
        carried = _timeouts_carried(app_mod.driver, monkeypatch, "SetSpeed")
        app_mod._in_background(lambda done: app_mod.driver.set_speed(20),
                               threading.Event())
        assert carried == [None]

    def test_a_timeout_of_the_callers_own_is_kept(self, fake, tmp_path,
                                                  monkeypatch):
        """The fault poller brings one. So does the position check: the
        short one, said by itself, because its turn is not always taken
        by a loop."""
        _build(fake, tmp_path)
        carried = _timeouts_carried(app_mod.driver, monkeypatch, ONLY_HERE)
        app_mod._in_background(
            lambda done: app_mod.driver._call(ONLY_HERE, timeout_s=1.5),
            threading.Event())
        assert carried == [1.5]

    def test_a_call_on_the_stop_path_is_never_cut_short(self, fake, tmp_path,
                                                        monkeypatch):
        """Whatever the call is, and such a loop makes them: the zone
        monitor's stop, and the hand-guide monitor's way out of the mode.
        A stop takes the time it needs."""
        _build(fake, tmp_path)
        carried = _timeouts_carried(app_mod.driver, monkeypatch, ONLY_HERE)
        app_mod._in_background(
            lambda done: app_mod.driver.stop_call(ONLY_HERE),
            threading.Event())
        assert carried == [None]

    def test_a_read_by_the_command_table_carries_it_whatever_its_name(
            self, fake, tmp_path, monkeypatch):
        """What a read is, is said in one place, the driver's is_read: the
        command table for the calls it knows, and the name Get* only for
        the rest. This rule went by the name alone until 23 Dec 2026, so
        the hand-guide monitor's question, IsInDragTeach once a second
        during a session, kept the full timeout."""
        _build(fake, tmp_path)
        assert driver_mod.is_read(NOT_NAMED_GET)
        carried = _timeouts_carried(app_mod.driver, monkeypatch,
                                    NOT_NAMED_GET)
        app_mod._in_background(
            lambda done: app_mod.driver._call(NOT_NAMED_GET),
            threading.Event())
        app_mod.driver._call(NOT_NAMED_GET)
        assert carried == [driver_mod.BACKGROUND_TIMEOUT_S, None]

    def test_a_call_the_table_does_not_call_a_read_carries_none(
            self, fake, tmp_path, monkeypatch):
        """Whatever its name. GetTPDStartPose is named like a getter and
        the command table has it as a change: asked about a recording with
        no file it latched a fault on one cell (the table's basis). Going
        by the name, the path recorder's monitor cut it short, and a call
        cut short after the controller acted is reported as failed when it
        happened."""
        _build(fake, tmp_path)
        assert not driver_mod.is_read(NAMED_GET)
        fake.tpd_starts["demo"] = list(fake.state.joints)
        carried = _timeouts_carried(app_mod.driver, monkeypatch, NAMED_GET)
        app_mod._in_background(
            lambda done: app_mod.driver._call(NAMED_GET, "demo"),
            threading.Event())
        assert carried == [None]

    def test_such_a_read_holds_the_link_briefly_and_is_not_counted(
            self, fake, tmp_path, monkeypatch):
        """Three in a row that nobody answers, as from the hand-guide
        monitor. With the full timeout each held the link for all of it,
        and after the third the driver took the controller for
        unreachable and refused every call but a stop for a while."""
        _build(fake, tmp_path)
        d = app_mod.driver
        held = _unanswered_on_a_clock(d, monkeypatch, NOT_NAMED_GET)

        def monitor(done):
            for _ in range(3):
                with pytest.raises(driver_mod.TransportError):
                    d._call(NOT_NAMED_GET)

        app_mod._in_background(monitor, threading.Event())
        assert held == [driver_mod.BACKGROUND_TIMEOUT_S] * 3
        assert d._consecutive_transport_failures == 0
        assert d._offline_until == 0.0

    def test_such_a_call_holds_it_for_the_full_time_and_is_counted(
            self, fake, tmp_path, monkeypatch):
        """The other way round: it is a command to the driver, so its
        failures are evidence that the controller is gone, also in a loop
        nobody waits on."""
        _build(fake, tmp_path)
        d = app_mod.driver
        fake.tpd_starts["demo"] = list(fake.state.joints)
        held = _unanswered_on_a_clock(d, monkeypatch, NAMED_GET)
        full = d._transport._timeout
        assert full > driver_mod.BACKGROUND_TIMEOUT_S

        def monitor(done):
            for _ in range(3):
                with pytest.raises(driver_mod.TransportError):
                    d._call(NAMED_GET, "demo")

        app_mod._in_background(monitor, threading.Event())
        assert held == [full] * 3
        assert d._consecutive_transport_failures == 3
        assert d._offline_until > driver_mod.time.monotonic()

    def test_the_hand_guide_monitor_asks_that_way(self, client,
                                                  monkeypatch):
        """Whether the arm is still in hand-guide mode: once a second for
        as long as somebody guides it."""
        monkeypatch.setattr(handguide, "QUERY_EVERY_S", 0.05)
        _guide(client)
        # The test asks for nothing from here on, so every question is the
        # monitor's.
        carried = _timeouts_carried(app_mod.driver, monkeypatch,
                                    NOT_NAMED_GET)
        assert _until(lambda: len(carried) >= 2)
        assert set(carried) == {driver_mod.BACKGROUND_TIMEOUT_S}

    def test_the_path_recorders_monitor_asks_for_the_start_with_the_full_one(
            self, client, monkeypatch):
        """Hand-guiding ends, so the monitor ends the recording and asks
        the controller where its copy starts: a call that is no read, made
        by a loop nobody waits on."""
        recordings = "/api/v1/handguide/recordings"
        h = _guide(client)
        r = client.post(recordings, headers=h, json={"name": "demo"})
        assert r.status_code == 201, r.text
        carried = _timeouts_carried(app_mod.driver, monkeypatch, NAMED_GET)
        assert client.post("/api/v1/handguide/exit").status_code == 200
        assert _until(lambda: client.get(recordings).json()["last"])
        last = client.get(recordings).json()["last"]
        assert last["stopped_because"] == "hand-guiding ended"
        assert last["start_source"] == "controller"
        assert carried == [None]

    def test_the_short_timeout_is_no_longer_than_the_fault_pollers(self):
        """How long a background read may hold the link is measured on the
        fault poller's read, which passes a timeout of its own: under a
        second while the controller ignores connects
        (tests/test_controller_ignores_connects.py). A loop with no timeout
        of its own gets this one, so it must not be the longer of the two."""
        assert driver_mod.BACKGROUND_TIMEOUT_S <= app_mod.ERROR_POLL_TIMEOUT_S

    def test_the_gateway_starts_its_loops_that_way(self, fake, tmp_path,
                                                   monkeypatch):
        """All six, and the start-up sweep with the arm check that follows
        it, and nothing else. Not the backup scheduler: its own driver
        needs minutes for a controller backup (the note where they are
        started). Not the zone monitor: the stop it may issue is no
        background call, so only its question is marked (below)."""
        started = []
        monkeypatch.setattr(app_mod, "_in_background",
                            lambda loop, done: started.append(loop))
        _build(fake, tmp_path)
        with TestClient(app_mod.app):
            _until(lambda: len(started) >= 7)
        assert set(started) == {
            app_mod._safe_probe,
            app_mod._error_poller, app_mod._recorder_sampler,
            app_mod._cross_checker, app_mod._gripper_monitor,
            app_mod.handguide.monitor_loop,
            app_mod.path_recorder.monitor_loop}
        assert len(started) == 7

    def test_the_start_up_sweep_asks_that_way(self, fake, tmp_path,
                                              monkeypatch):
        """Nobody waits on it. With the full call timeout its first three
        calls held the link for 2 s each when the gateway was started
        while the controller ignored connects, and the driver then took
        the controller for unreachable (the simulator, 23 Dec 2026). A
        sweep a person asks for keeps the full timeout."""
        _build(fake, tmp_path)
        # Asked by the sweep and by nothing else in the gateway.
        carried = _timeouts_carried(app_mod.driver, monkeypatch,
                                    "GetControllerIP")
        with TestClient(app_mod.app) as c:
            assert _until(lambda: app_mod.capabilities.probed_at is not None)
            assert carried == [driver_mod.BACKGROUND_TIMEOUT_S]
            r = c.post("/api/v1/capabilities/refresh")
            assert r.status_code == 200, r.text
        assert carried == [driver_mod.BACKGROUND_TIMEOUT_S, None]

    def test_the_zone_monitor_asks_which_arm_this_is_that_way(
            self, fake, tmp_path, monkeypatch):
        """Which arm this is, is asked on every pass, five times a second,
        until it has been answered once. With the full call timeout each
        question held the link for 2 s while the controller ignored
        connects, and after three the driver took the controller for
        unreachable (the simulator, 23 Dec 2026)."""
        # The gateway's own monitor is off, as in tests/test_zones_api.py.
        # The pass is made here, on this thread, and only this thread's
        # questions are looked at: the start-up check asks the same one.
        _build(fake, tmp_path, **{"zones.monitor": False})
        with TestClient(app_mod.app) as c:
            guard = app_mod.zone_guard
            r = c.put("/api/v1/zones/table", json={
                "shape": "box", "center": [600, 0, -200],
                "size": [800, 1200, 100]})
            assert r.status_code == 200, r.text
            carried = _timeouts_carried(
                app_mod.driver, monkeypatch, "GetSoftwareVersion",
                on_thread=threading.get_ident())

            def a_pass_asked():
                # The start-up arm check asks the same question on its own
                # thread and tells the guard the answer (remember_model);
                # with it a pass has nothing to ask. Which of the two is
                # first is not decided here. On a slow runner the check
                # was, and this test waited for a question nobody asked. So
                # the answer is forgotten before each try: by the guard,
                # and by the driver, which keeps it from every answer and
                # hands it to the guard unasked. A pass asks nothing before
                # the first frame is in.
                guard.forget_model()
                app_mod.driver.hardware = None
                guard.monitor_once(lambda kind, **kw: None, lambda: {},
                                   lambda action, **kw: None)
                return carried
            assert _until(a_pass_asked)
            assert carried == [driver_mod.BACKGROUND_TIMEOUT_S]

            # And only there: asked for a route, where a person waits, the
            # same question has no timeout of its own.
            def a_route_asked():
                guard.forget_model()
                app_mod.driver.hardware = None
                guard.body()
                return len(carried) > 1
            assert _until(a_route_asked)
        assert carried == [driver_mod.BACKGROUND_TIMEOUT_S, None]

    def test_the_backup_schedule_asks_whether_a_program_runs_that_way(
            self, fake, tmp_path, monkeypatch):
        """Its thread is not started through _in_background either: the
        backup itself needs minutes. Before a backup that is due, it asks
        the controller whether a program runs, once a minute until the
        backup is made, and nobody waits on that."""
        _build(fake, tmp_path, **{"backup.enabled": True})
        carried = _timeouts_carried(app_mod.driver, monkeypatch,
                                    "GetProgramState")
        assert app_mod.scheduled_backup() == "stored"
        assert carried == [driver_mod.BACKGROUND_TIMEOUT_S]

    def test_the_position_check_asks_that_way(self, frames_only,
                                              monkeypatch):
        """Its two reads, every ten seconds while no program runs. It
        brought a timeout of its own, 1.0 s, since the commit that gave
        the loops nobody waits on their short one (9ba366f)."""
        joints = _timeouts_carried(app_mod.driver, monkeypatch,
                                   "GetActualJointPosDegree")
        tcp = _timeouts_carried(app_mod.driver, monkeypatch,
                                "GetActualTCPPose")
        assert _until(
            lambda: app_mod._cross_check_once().startswith("compared"))
        assert joints and tcp
        assert set(joints + tcp) == {driver_mod.BACKGROUND_TIMEOUT_S}

    def test_the_position_check_does_not_wait_for_the_link(
            self, frames_only, monkeypatch):
        """It asks only if the link is free at that moment. A call that
        waits for the link takes a turn when it comes, and this one must
        never take a turn a stop is waiting for (the note where it asks)."""
        lock = app_mod.driver._lock
        waits = []
        acquire = lock.acquire

        def noting(*, priority=False, timeout=None):
            waits.append(timeout)
            return acquire(priority=priority, timeout=timeout)

        monkeypatch.setattr(lock, "acquire", noting)
        assert _until(
            lambda: app_mod._cross_check_once().startswith("compared"))
        assert waits and set(waits) == {0}

    def test_the_position_check_holds_the_link_briefly_when_unanswered(
            self, frames_only, monkeypatch):
        """Behind a controller that ignores connects the driver tries to
        connect twice, each time for as long as the call may take at most:
        2.0 s with the check's own 1.0 s, which is how long a stop could
        wait behind it, every ten seconds (the simulator, 23 Dec 2026).
        A turn that got no answer is no evidence for or against the frame,
        and the next turn asks again."""
        held = _ignores_connects_on_a_clock(app_mod.driver, monkeypatch)
        assert app_mod._cross_check_once() == (
            "skipped: the controller did not answer")
        # Two attempts of 0.4 s: 0.8 s.
        assert held == [("GetActualJointPosDegree",
                         driver_mod.CONNECT_ATTEMPTS
                         * driver_mod.BACKGROUND_TIMEOUT_S)]
        # Nor is it evidence that the controller is gone.
        assert app_mod.driver._consecutive_transport_failures == 0


class TestTheZoneMonitorDoesNotKeepAsking:
    """Short as it is, the question on every pass was on the link 0.8 s of
    each second while the controller ignored connects, and the fault
    poller, which skips a tick when the driver is busy, did not get to ask
    once in 9 s (the simulator, 23 Dec 2026). A question that could not be
    asked is asked again when zones_api.MODEL_ASK_AGAIN_S have passed."""

    SHORT = driver_mod.BACKGROUND_TIMEOUT_S

    @pytest.fixture
    def cell(self, fake, tmp_path, monkeypatch):
        """A gateway started while its controller does not say which arm it
        is, to anyone, until `link["up"]`: the start-up arm check could not
        ask either. A zone the arm is in is stored, and the gateway's own
        monitor is off.

        `a_pass()` is one pass of the monitor, made on the test's thread.
        `asked` fills with the timeout of each question that thread asks,
        and `events` with what a pass publishes. The first question has
        been asked, in vain."""
        _build(fake, tmp_path, **{"zones.monitor": False})
        cell = types.SimpleNamespace(
            guard=app_mod.zone_guard, link={"up": False}, events=[])
        cell.asked = _timeouts_carried(
            app_mod.driver, monkeypatch, "GetSoftwareVersion",
            on_thread=threading.get_ident(), answered=lambda: cell.link["up"])
        cell.a_pass = lambda: cell.guard.monitor_once(
            lambda kind, **kw: cell.events.append(kind), lambda: {},
            lambda action, **kw: None)
        with TestClient(app_mod.app) as c:
            r = c.put("/api/v1/zones/cell", json=ARM_IS_IN_IT)
            assert r.status_code == 200, r.text
            # A pass asks nothing before the first frame is in.
            assert _until(lambda: cell.a_pass() or cell.asked)
            yield cell

    def test_the_next_passes_do_not_ask(self, cell):
        for _ in range(5):
            cell.a_pass()
        assert cell.asked == [self.SHORT]

    def test_it_asks_again_when_the_wait_is_over(self, cell, monkeypatch):
        monkeypatch.setattr(zones_api, "MODEL_ASK_AGAIN_S", 0.0)
        cell.a_pass()
        assert cell.asked == [self.SHORT, self.SHORT]
        # Answered once, it is not asked again, wait or no wait.
        cell.link["up"] = True
        cell.a_pass()
        cell.a_pass()
        assert cell.asked == [self.SHORT] * 3
        assert cell.events == ["zone.entered"]

    def test_the_wait_is_two_seconds(self, cell, monkeypatch):
        """Its length, on a clock the test sets. A monitor that could not
        ask sees no arm in its zones for that long after the controller
        answers again, so a wait of a minute would be a blind minute."""
        clock = _Clock(1000.0)
        monkeypatch.setattr(zones_api, "time", clock)
        # The wait the fixture began ran on the real clock: begin it anew.
        cell.guard.forget_model()
        cell.a_pass()
        assert cell.asked == [self.SHORT] * 2
        clock.now = 1000.0 + 1.9
        cell.a_pass()
        assert cell.asked == [self.SHORT] * 2
        clock.now = 1000.0 + 2.1
        cell.a_pass()
        assert cell.asked == [self.SHORT] * 3

    def test_a_route_asks_during_the_wait_and_the_monitor_has_its_answer(
            self, cell):
        """A person waits on a route, so it asks whenever it is called, and
        with no timeout of its own. What it learns is the monitor's at
        once: the wait is for a question, not for the model."""
        cell.guard.body()
        assert cell.asked == [self.SHORT, None]
        cell.link["up"] = True
        assert cell.guard.body() is not None
        cell.a_pass()
        assert cell.asked == [self.SHORT, None, None]
        assert cell.events == ["zone.entered"]

    def test_forgetting_the_model_ends_the_wait(self, cell):
        """create_app() does that: the next gateway's monitor asks on its
        first pass, whatever the one before it was told."""
        cell.guard.forget_model()
        cell.a_pass()
        assert cell.asked == [self.SHORT, self.SHORT]

    @staticmethod
    def _somebody_else_is_answered(cell, monkeypatch):
        """The controller answers again, and another caller asks it which
        arm this is. The driver keeps the model string from every answer
        to that question, whoever asked (Driver._note_version). The
        start-up arm check, which asks in the background, has not got to
        telling the guard."""
        monkeypatch.setattr(cell.guard, "remember_model", lambda model: None)
        cell.link["up"] = True
        asker = threading.Thread(target=app_mod.driver.version)
        asker.start()
        asker.join(5)
        assert app_mod.driver.hardware

    def test_what_the_driver_was_told_is_the_monitors_at_once(
            self, cell, monkeypatch):
        """Also during the wait, which is for a question: with the answer
        in the driver's hands there is none to ask. A gateway with zones
        stored asked the controller for its version once more at every
        start, when the monitor's first pass fell between the start-up
        sweep's answer and the arm check's (the simulator, 25 Dec 2026)."""
        self._somebody_else_is_answered(cell, monkeypatch)
        cell.a_pass()
        assert cell.asked == [self.SHORT]
        assert cell.events == ["zone.entered"]

    def test_a_route_does_not_ask_what_the_driver_was_told(
            self, cell, monkeypatch):
        self._somebody_else_is_answered(cell, monkeypatch)
        assert cell.guard.body() is not None
        assert cell.asked == [self.SHORT]


class TestTheArmCheckTellsTheZoneMonitor:
    """The start-up arm check asks the controller which arm this is, in the
    background and until it is answered (app._learn_arm). It tells the zone
    guard, so a monitor whose first zone is stored while a program runs has
    nothing to ask. Without that, a controller that ignored connects for
    the whole run left the monitor blind until the run ended, in a gateway
    that had known the arm since it started (the simulator, 23 Dec 2026)."""

    SHORT = driver_mod.BACKGROUND_TIMEOUT_S

    @pytest.fixture
    def told(self, fake, tmp_path, monkeypatch):
        """A gateway whose arm check has been answered, its own monitor
        off. Then the run begins: from here on the controller does not say
        which arm it is until `link["up"]`. `a_pass`, `asked` and `events`
        as in the class above."""
        _build(fake, tmp_path, **{"zones.monitor": False})
        with TestClient(app_mod.app) as c:
            told = types.SimpleNamespace(
                guard=app_mod.zone_guard, link={"up": False}, events=[],
                client=c)
            assert _until(lambda: told.guard._model_string is not None), (
                "the arm check did not tell the zone guard")
            told.asked = _timeouts_carried(
                app_mod.driver, monkeypatch, "GetSoftwareVersion",
                on_thread=threading.get_ident(),
                answered=lambda: told.link["up"])
            told.a_pass = lambda: told.guard.monitor_once(
                lambda kind, **kw: told.events.append(kind), lambda: {},
                lambda action, **kw: None)
            yield told

    def test_a_zone_stored_during_a_run_is_watched_and_nothing_is_asked(
            self, told):
        r = told.client.put("/api/v1/zones/cell", json=ARM_IS_IN_IT)
        assert r.status_code == 200, r.text
        # A pass sees nothing before the first frame is in.
        assert _until(lambda: told.a_pass() or told.events)
        assert told.events == ["zone.entered"]
        assert told.asked == []

    def test_forgetting_the_model_forgets_what_it_was_told(self, told):
        """create_app() forgets for the next gateway, whose controller may
        be another arm, and gives it a driver that has heard nothing. The
        next arm check tells the guard again."""
        r = told.client.put("/api/v1/zones/cell", json=ARM_IS_IN_IT)
        assert r.status_code == 200, r.text
        told.guard.forget_model()
        app_mod.driver.hardware = None
        assert _until(lambda: told.a_pass() or told.asked)
        assert (told.asked, told.events) == ([self.SHORT], [])
        told.link["up"] = True
        app_mod._learn_arm()
        told.a_pass()
        assert told.asked == [self.SHORT, self.SHORT]
        assert told.events == ["zone.entered"]
