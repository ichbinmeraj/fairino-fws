"""A controller that ignores connects while a program runs must not stall
the gateway.

FR20 on 3.9.8, 17 Dec 2026. The controller closes its RPC port after every
reply, so each call connects anew. While a program ran it ignored the SYNs
for seconds; the kernel retried at +1, +3 and +7 s, past the 5 s call
timeout. Every background call that met one (the position cross-check, the
fault poller) held the one controller connection for 5 s, and GET
/robot/state, which asked the controller for the program state and the
fault, waited behind them: 46 calls of exactly 5.005 s, on a 15 s rhythm.

The fake here really drops the SYNs (tests use SynDropProxy, which keeps
its accept queue full), so these tests fail on the old transport.
"""
from __future__ import annotations

import socket
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import driver as driver_mod
from fws.driver import RobotDriver, TransportError
from fws.testing import FakeController
from fws.testing.syn_drop import SynDropProxy

STATE_READ_LIMIT_S = 0.2
#: How long a background read may hold the link behind a controller that
#: ignores connects. It holds it for 0.8 s (two attempts of 0.4 s), and a
#: call with the full timeout for 2.0 s. With busy threads in the test
#: process a hold of 0.8 s was measured at up to 1.23 s (23 Dec 2026).
HELD_BRIEFLY_S = 1.5


def _wait(pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


# ------------------------------------------------------------------ driver
@pytest.fixture
def plain():
    with FakeController(jog_start_latency_s=0.05,
                        transfer_port_delay_s=0.05) as c:
        time.sleep(0.1)
        yield c


class TestTheProxyIsARealSynDrop:
    def test_a_plain_socket_connect_times_out_while_dropping(self, plain):
        with SynDropProxy(plain.rpc_port, lambda: True) as p:
            time.sleep(0.05)
            s = socket.socket()
            s.settimeout(0.3)
            with pytest.raises(TimeoutError):
                s.connect((p.host, p.port))
            s.close()


class TestTheDriver:
    def test_a_dropped_connect_costs_the_connect_budget_not_the_call_timeout(
            self, plain):
        drop = {"on": False}
        with SynDropProxy(plain.rpc_port, lambda: drop["on"]) as p:
            d = RobotDriver(plain.host, timeout=5.0, port=p.port,
                            connect_timeout_s=0.3, connect_attempts=2,
                            offline_after_failures=0)
            assert d.error_code() == (0, 0)
            drop["on"] = True
            time.sleep(0.05)
            t0 = time.monotonic()
            with pytest.raises(TransportError):
                d.error_code()
            took = time.monotonic() - t0
            # Two 0.3 s attempts, not the 5 s timeout nor the kernel's
            # +1/+3/+7 s SYN backoff.
            assert 0.5 < took < 1.2, took
            st = d.connect_stalls.as_dict()
            assert st["count"] == 2 and st["failed"] == 1
            assert st["last"]["kind"] == "failed"
            drop["on"] = False
            time.sleep(0.05)
            assert d.error_code() == (0, 0)

    def test_a_fresh_socket_gets_through_and_is_counted(self, plain,
                                                        monkeypatch):
        real = socket.create_connection
        calls = {"n": 0}

        def flaky(*a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise TimeoutError("SYN ignored")
            return real(*a, **k)

        monkeypatch.setattr(driver_mod.socket, "create_connection", flaky)
        d = RobotDriver(plain.host, timeout=5.0, port=plain.rpc_port)
        assert d.error_code() == (0, 0)
        st = d.connect_stalls.as_dict()
        assert st == {**st, "count": 1, "recovered": 1, "failed": 0}

    def test_a_per_call_timeout_also_caps_the_connect(self, plain):
        with SynDropProxy(plain.rpc_port, lambda: True) as p:
            time.sleep(0.05)
            d = RobotDriver(plain.host, timeout=5.0, port=p.port,
                            connect_timeout_s=1.0, connect_attempts=2,
                            offline_after_failures=0)
            t0 = time.monotonic()
            with pytest.raises(TransportError):
                d.error_code(timeout_s=0.15)
            assert time.monotonic() - t0 < 0.6

    def test_short_background_failures_never_trip_the_breaker(self, plain):
        """Three failed polls in a row used to declare the controller gone
        and refuse every ordinary call for 2 s: a resume after Pause, a
        mode change, a load. A controller ignoring connects during a run
        is not a controller that is gone."""
        drop = {"on": True}
        with SynDropProxy(plain.rpc_port, lambda: drop["on"]) as p:
            time.sleep(0.05)
            d = RobotDriver(plain.host, timeout=5.0, port=p.port,
                            connect_timeout_s=0.1, connect_attempts=1)
            with driver_mod.background_calls(0.1):
                for _ in range(6):
                    with pytest.raises(TransportError) as e:
                        d.error_code()
                    assert "not attempted" not in str(e.value)
            assert d._offline_until == 0.0
            drop["on"] = False
            time.sleep(0.05)
            # An ordinary call is attempted at once, and answered.
            assert d.error_code() == (0, 0)

    def test_full_timeout_failures_still_trip_it(self, plain):
        with SynDropProxy(plain.rpc_port, lambda: True) as p:
            time.sleep(0.05)
            d = RobotDriver(plain.host, timeout=0.2, port=p.port,
                            connect_timeout_s=0.1, connect_attempts=1)
            for _ in range(3):
                with pytest.raises(TransportError):
                    d.error_code()
            with pytest.raises(TransportError, match="not attempted"):
                d.error_code()

    def test_the_call_timeout_is_restored_after_a_short_call(self, plain):
        d = RobotDriver(plain.host, timeout=5.0, port=plain.rpc_port)
        d.error_code(timeout_s=0.15)
        assert d._transport.call_timeout is None
        conn = d._transport.make_connection(f"{plain.host}:{plain.rpc_port}")
        assert conn.timeout == 5.0


# ------------------------------------------------------------- the gateway
@pytest.fixture(params=["v3.8.5.1", "v3.8.1.1", "v3.9.8"])
def cell(request, tmp_path):
    """A fake of one release behind a door that drops connects while a
    program runs, and a gateway talking through that door."""
    with FakeController.for_release(
            request.param, jog_start_latency_s=0.05,
            transfer_port_delay_s=0.05) as fake:
        time.sleep(0.15)
        with SynDropProxy(fake.rpc_port,
                          lambda: fake.state.program_state == 2) as door:
            app_mod.create_app(config_mod.load(**{
                "robot.ip": fake.host,
                "robot.rpc_port": door.port,
                "robot.telemetry_port": fake.stream_port,
                "robot.upload_port": fake.upload_port,
                "robot.download_port": fake.download_port,
                "server.data_dir": str(tmp_path),
            }))
            with TestClient(app_mod.app) as c:
                assert _wait(lambda: app_mod.telemetry.snapshot()
                             .get("fresh"))
                # Let the start-up probe finish and the fault poller answer
                # once before the run: a gateway is restarted between runs,
                # not during one.
                assert _wait(lambda: app_mod.capabilities._map, 10.0)
                assert _wait(_idle, 10.0)
                assert _wait(lambda: app_mod._errors.get("ok"))
                yield fake, c
                fake.state.program_state = 1


def _idle() -> bool:
    """No controller call for a little while (polls only)."""
    for _ in range(15):
        if app_mod.driver.busy():
            return False
        time.sleep(0.02)
    return True


def _run(fake):
    fake.state.program_state = 2
    assert _wait(lambda: _frame_program(app_mod.telemetry.snapshot()) == 2,
                 2.0)


def _frame_program(snap):
    raw = snap.get("raw_program_state")
    return raw if raw is not None else snap.get("program_state")


class TestWhileTheControllerIgnoresConnects:
    def test_state_reads_never_wait_on_the_controller(self, cell):
        fake, c = cell
        _run(fake)
        time.sleep(0.6)     # the poller is now meeting dropped connects
        worst = 0.0
        for _ in range(25):
            t0 = time.monotonic()
            r = c.get("/api/v1/robot/state")
            worst = max(worst, time.monotonic() - t0)
            assert r.status_code == 200
            time.sleep(0.04)
        assert worst < STATE_READ_LIMIT_S, worst
        d = r.json()
        assert d["program"]["code"] == 2
        assert d["program"]["source"] == "status frame"
        assert d["fault"]["source"] in ("status frame", "poller")

    def test_the_program_state_says_how_far_to_trust_it(self, cell):
        fake, c = cell
        _run(fake)
        p = c.get("/api/v1/robot/state").json()["program"]
        lvl = (app_mod.telemetry.snapshot().get("trust") or {}).get(
            "program_state")
        assert p["trust"] == ("confirmed" if lvl in ("checked", "confirmed")
                              else "documented")

    def test_the_cross_check_stays_off_the_link(self, cell):
        fake, _ = cell
        _run(fake)
        t0 = time.monotonic()
        out = app_mod._cross_check_once()
        assert out == "skipped: a program is running"
        assert time.monotonic() - t0 < 0.05

    def test_the_fault_poller_never_holds_the_link_for_long(self, cell):
        fake, _ = cell
        _run(fake)
        assert _wait(lambda: "GetRobotErrorCode" in
                     app_mod.driver.slow_calls["by_method"], 6.0), (
            app_mod.driver.slow_calls, app_mod.driver.connect_stalls.as_dict(),
            app_mod._errors)
        time.sleep(1.5)
        # Every background read: 2 attempts x min(connect timeout 1 s, the
        # background call timeout 0.4 s), never the 5 s call timeout.
        for method in ("GetRobotErrorCode", "GetGripperCurPosition",
                       "GetActualJointPosDegree", "GetActualTCPPose"):
            m = app_mod.driver.slow_calls["by_method"].get(method)
            assert m is None or m["worst_s"] < HELD_BRIEFLY_S, (method, m)

    def test_health_counts_the_stalls(self, cell):
        fake, c = cell
        _run(fake)
        assert _wait(lambda: app_mod.driver.connect_stalls.failed >= 1, 6.0)
        h = c.get("/api/v1/system/health").json()
        s = h["controller_connect_stalls"]
        assert s["count"] >= 1 and s["failed"] >= 1
        assert s["timeout_s"] == 1.0 and s["attempts"] == 2
        assert s["last"]["kind"] in ("timeout", "failed")

    def test_after_the_run_the_controller_answers_again(self, cell):
        fake, c = cell
        _run(fake)
        time.sleep(0.6)
        fake.state.program_state = 1
        ended = time.time()
        assert _wait(lambda: _frame_program(app_mod.telemetry.snapshot())
                     == 1, 2.0)
        # An answer from after the run. One from just before it is still
        # under a second old here, while the poller's next call, which met
        # the dropped connects, holds the link: the state read below then
        # gave up waiting for the link and said "unknown" (CI, 22 Dec 2026).
        # The breaker may hold off for its 2 s cooldown after failures.
        assert _wait(lambda: app_mod._errors.get("ok")
                     and app_mod._errors["at"] > ended, 5.0)
        r = c.get("/api/v1/robot/state").json()
        assert r["fault"]["faulted"] is False


# ------------------------------------------- a gateway started during a run
@pytest.fixture
def started_during_a_run(tmp_path):
    """A gateway started while the program already runs: the controller
    ignores its connects from the first call on (the simulator of
    3.8.5.1)."""
    with FakeController.for_release(
            "v3.8.5.1", jog_start_latency_s=0.05,
            transfer_port_delay_s=0.05) as fake:
        time.sleep(0.15)
        fake.state.program_state = 2
        with SynDropProxy(fake.rpc_port,
                          lambda: fake.state.program_state == 2) as door:
            time.sleep(0.05)
            app_mod.create_app(config_mod.load(**{
                "robot.ip": fake.host,
                "robot.rpc_port": door.port,
                "robot.telemetry_port": fake.stream_port,
                "robot.upload_port": fake.upload_port,
                "robot.download_port": fake.download_port,
                "server.data_dir": str(tmp_path),
            }))
            with TestClient(app_mod.app) as c:
                yield fake, c
                fake.state.program_state = 1


def _feature(c, group, leaf):
    return c.get("/api/v1/capabilities").json()["groups"][group][leaf]


class TestAGatewayStartedDuringARun:
    """The start-up sweep is 33 calls in a row on the one controller link,
    and here none of them is answered. With the full call timeout the
    first three held the link for 2 s each; the driver then took the
    controller for unreachable, and that ended the sweep. It asks with the
    short background timeout now. A call that fails with that one is not
    counted, so the sweep ends itself
    (capabilities.SWEEP_GIVES_UP_AFTER_S): two calls of 0.8 s."""

    def test_the_sweep_ends_itself_and_holds_the_link_briefly(
            self, started_during_a_run):
        _fake, c = started_during_a_run
        assert _wait(lambda: app_mod.capabilities.probed_at is not None, 10.0)
        caps = c.get("/api/v1/capabilities").json()
        assert caps["unknown"] == caps["total"] == 32
        # The one probe it made, and one it did not get to.
        asked = caps["groups"]["gripper"]["position"]
        assert asked["detail"].startswith("could not ask"), asked
        left = caps["groups"]["identity"]["controller_ip"]
        assert left["detail"].startswith("not asked"), left
        d = app_mod.driver
        for method, m in d.slow_calls["by_method"].items():
            assert m["worst_s"] < HELD_BRIEFLY_S, (method, m)
        assert d._offline_until == 0.0, "taken for unreachable"

    def test_what_it_did_not_ask_is_asked_when_a_route_needs_it(
            self, started_during_a_run):
        fake, c = started_during_a_run
        assert _wait(lambda: app_mod.capabilities.probed_at is not None, 10.0)
        assert _feature(c, "identity", "install_angle")["state"] == "unknown"
        fake.state.program_state = 1
        ended = time.time()
        assert _wait(lambda: app_mod._errors.get("ok")
                     and app_mod._errors["at"] > ended, 5.0)
        # GET /robot shows the mounting when the controller has that read.
        assert c.get("/api/v1/robot").status_code == 200
        assert _feature(c, "identity", "install_angle")["state"] == "available"
