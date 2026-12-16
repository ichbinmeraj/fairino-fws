"""Single-writer control lock and the disconnect watchdog."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.control import ControlLock


@pytest.fixture
def client(fake):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
    }))
    with TestClient(app_mod.app) as c:
        app_mod.control._leases.clear()
        yield c
        app_mod.control._leases.clear()


class TestStopIsNeverLockable:
    """The single most important property in the lock design."""

    def test_stop_works_while_another_client_holds_motion(self, client):
        client.post("/api/v1/control",
                    json={"client_id": "other", "domains": ["motion"]})
        r = client.post("/api/v1/motion/stop")      # no token at all
        assert r.status_code == 200
        assert r.json()["results"]["ImmStopJOG"] == "ok"

    def test_reads_are_never_locked(self, client):
        client.post("/api/v1/control",
                    json={"client_id": "other", "domains": ["motion"]})
        for path in ("/api/v1/state", "/api/v1/system/health",
                     "/api/v1/robot/limits", "/api/v1/control"):
            assert client.get(path).status_code == 200, path


class TestLockSemantics:
    def test_unheld_domain_allows_writes_without_a_token_when_opted_out(
            self, client):
        """require_lease_for_writes = false keeps the old single-client rule.
        The default (a lease for every write) is in test_lease_required.py."""
        assert app_mod.control.require_lease is False
        r = client.post("/api/v1/motion/jog",
                        json={"joint": 1, "direction": 1, "step": 1.0, "vel": 5.0})
        assert r.status_code != 428
    def test_holder_can_write_with_its_token(self, client):
        token = client.post("/api/v1/control",
                            json={"client_id": "a", "domains": ["motion"]}
                            ).json()["token"]
        r = client.post("/api/v1/motion/jog",
                        json={"joint": 1, "direction": 1, "step": 1.0, "vel": 5.0},
                        headers={"X-FWS-Control-Token": token})
        assert r.status_code != 423

    def test_other_client_gets_428_without_a_token(self, client):
        client.post("/api/v1/control",
                    json={"client_id": "a", "domains": ["motion"]})
        r = client.post("/api/v1/motion/jog",
                        json={"joint": 1, "direction": 1, "step": 1.0, "vel": 5.0})
        assert r.status_code == 428

    def test_other_client_gets_423_with_a_wrong_token(self, client):
        client.post("/api/v1/control",
                    json={"client_id": "a", "domains": ["motion"]})
        r = client.post("/api/v1/motion/jog",
                        json={"joint": 1, "direction": 1, "step": 1.0, "vel": 5.0},
                        headers={"X-FWS-Control-Token": "not-the-token"})
        assert r.status_code == 423

    def test_second_acquire_is_423_and_names_the_holder(self, client):
        client.post("/api/v1/control",
                    json={"client_id": "first", "domains": ["motion"]})
        r = client.post("/api/v1/control",
                        json={"client_id": "second", "domains": ["motion"]})
        assert r.status_code == 423
        assert r.json()["detail"]["holder"]["client_id"] == "first"

    def test_the_holder_learns_someone_asked(self, client):
        """A console left holding control blocked an agent's upload with 423
        and nobody at the cell knew anyone was waiting."""
        app_mod._refused_at.clear()
        client.post("/api/v1/control",
                    json={"client_id": "console", "domains": ["program"]})
        for _ in range(3):           # a retry loop is recorded once
            r = client.post("/api/v1/control",
                            json={"client_id": "agent", "domains": ["program"]})
            assert r.status_code == 423
        rows = [e for e in app_mod.audit.recent(200)
                if e["action"] == "control.refused"]
        assert len(rows) == 1
        assert rows[0]["actor"] == "agent"
        assert rows[0]["holder"] == "console"
        assert rows[0]["domain"] == "program"
        # Nothing was released on the asker's behalf.
        assert client.get("/api/v1/control").json()["holders"]

    def test_domains_are_independent(self, client):
        client.post("/api/v1/control",
                    json={"client_id": "hmi", "domains": ["config"]})
        r = client.post("/api/v1/control",
                        json={"client_id": "jogger", "domains": ["motion"]})
        assert r.status_code == 201

    def test_release_frees_the_domain(self, client):
        token = client.post("/api/v1/control",
                            json={"client_id": "a", "domains": ["motion"]}
                            ).json()["token"]
        client.request("DELETE", "/api/v1/control",
                       headers={"X-FWS-Control-Token": token})
        assert client.post("/api/v1/control",
                           json={"client_id": "b", "domains": ["motion"]}
                           ).status_code == 201

    def test_a_stuck_lock_can_be_broken_without_the_dead_clients_token(
            self, client):
        client.post("/api/v1/control",
                    json={"client_id": "ghost", "domains": ["motion"], "ttl_s": 600})
        assert client.delete("/api/v1/control/motion").status_code == 200
        assert client.post("/api/v1/control",
                           json={"client_id": "b", "domains": ["motion"]}
                           ).status_code == 201


class TestDisconnectWatchdog:
    """Expiry IS disconnect. One mechanism, so the two cannot drift apart."""

    def test_lapsed_motion_lease_fires_the_stop(self):
        fired = []
        lock = ControlLock(on_lapse=lambda reason, lease: fired.append(lease))
        lease = lock.acquire("dying-client", ["motion"], ttl_s=5.0)
        lease.expires_at = time.time() - 0.01          # simulate a missed renewal
        lock.reap()
        assert len(fired) == 1
        assert fired[0].client_id == "dying-client"

    def test_lapsed_config_lease_does_not_stop_the_robot(self, client, fake):
        """Only `motion` implies the arm may be moving."""
        app_mod.control.acquire("cfg", ["config"], ttl_s=5.0)
        for lease in list(app_mod.control._leases.values()):
            lease.expires_at = time.time() - 0.01
        fake.calls.clear()
        app_mod.control.reap()
        assert "ImmStopJOG" not in [c[0] for c in fake.calls]

    def test_explicit_release_does_not_stop_the_robot(self, client, fake):
        """Saying goodbye is not disconnecting."""
        token = client.post("/api/v1/control",
                            json={"client_id": "a", "domains": ["motion"]}
                            ).json()["token"]
        fake.calls.clear()
        client.request("DELETE", "/api/v1/control",
                       headers={"X-FWS-Control-Token": token})
        app_mod.control.reap()
        assert "ImmStopJOG" not in [c[0] for c in fake.calls]

    def test_heartbeat_extends_the_lease(self, client):
        r = client.post("/api/v1/control",
                        json={"client_id": "a", "domains": ["motion"], "ttl_s": 5})
        token, first = r.json()["token"], r.json()["expires_at"]
        time.sleep(0.05)
        r2 = client.post("/api/v1/control/heartbeat?ttl_s=30",
                         headers={"X-FWS-Control-Token": token})
        assert r2.status_code == 200
        assert r2.json()["expires_at"] > first
        assert r2.json()["renewals"] == 1


class TestTheWatchdogCannotDieSilently:
    """A throwing lapse callback must not silently kill the watchdog thread."""

    @staticmethod
    def _boom(reason, lease):
        raise RuntimeError("watchdog callback failed")

    def _lapse(self, lock, client="c"):
        lease = lock.acquire(client, ["motion"])
        lease.expires_at = time.time() - 1      # TTL is clamped; force it
        return lease

    def test_a_throwing_callback_does_not_kill_the_thread(self):
        lock = ControlLock(on_lapse=self._boom)
        lock.start(0.05)
        try:
            self._lapse(lock, "first")
            time.sleep(0.3)
            assert lock.watchdog()["running"] is True
            # And it is still reaping, which is the assertion that matters.
            self._lapse(lock, "second")
            time.sleep(0.3)
            assert lock.watchdog()["lapse_callback_errors"] == 2
        finally:
            lock.close()

    def test_the_failure_is_counted_not_swallowed(self):
        lock = ControlLock(on_lapse=self._boom)
        lock.start(0.05)
        try:
            self._lapse(lock)
            time.sleep(0.3)
            w = lock.watchdog()
            assert w["lapse_callback_errors"] == 1
            assert "RuntimeError" in w["last_lapse_callback_error"]
        finally:
            lock.close()

    def test_a_failed_callback_makes_the_watchdog_unhealthy(self):
        """It means a stop was NOT issued for a holder that went away."""
        lock = ControlLock(on_lapse=self._boom)
        lock.start(0.05)
        try:
            self._lapse(lock)
            time.sleep(0.3)
            assert lock.watchdog()["healthy"] is False
        finally:
            lock.close()

    def test_one_bad_callback_does_not_deny_the_watchdog_to_others(self):
        """Guarded per lease, not per batch."""
        fired = []
        calls = {"n": 0}

        def flaky(reason, lease):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("first one throws")
            fired.append(lease.client_id)

        lock = ControlLock(on_lapse=flaky)
        try:
            a = lock.acquire("a", ["motion"])
            b = lock.acquire("b", ["config"])
            a.expires_at = b.expires_at = time.time() - 1
            lock.reap()
            assert len(fired) == 1, (
                "the second lease's watchdog must still fire")
        finally:
            lock.close()

    def test_a_never_started_lock_reports_not_running(self):
        """`healthy` must not be true merely because nothing has failed."""
        w = ControlLock().watchdog()
        assert w["running"] is False
        assert w["healthy"] is False

    def test_a_running_lock_reports_healthy_and_recent(self):
        lock = ControlLock()
        lock.start(0.05)
        try:
            time.sleep(0.2)
            w = lock.watchdog()
            assert w["healthy"] is True
            assert w["last_reap_age_s"] is not None
            assert w["last_reap_age_s"] < 1.0
        finally:
            lock.close()

    def test_the_meaning_is_published_not_left_to_the_reader(self):
        w = ControlLock().watchdog()
        assert "no stop is issued" in w["means"]


class TestLeaseErgonomics:
    """Two failure modes seen on live hardware (2026-08-19): a client asking
    for a TTL above the cap got a 422 and carried on unauthenticated, and a
    client that crashed holding a lease locked itself out for a full TTL."""

    def test_ttl_above_the_cap_is_clamped_and_reported(self, client):
        r = client.post("/api/v1/control",
                        json={"client_id": "c", "domains": ["motion"],
                              "ttl_s": 900})
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["expires_in_s"] <= 600.0
        assert body["ttl_clamped"] == {"requested_s": 900.0, "granted_s": 600.0}

    def test_ttl_within_the_cap_is_not_flagged(self, client):
        r = client.post("/api/v1/control",
                        json={"client_id": "c", "domains": ["motion"],
                              "ttl_s": 120})
        assert r.status_code == 201
        assert "ttl_clamped" not in r.json()

    def test_same_client_reacquires_its_own_live_lease(self, client):
        first = client.post("/api/v1/control",
                            json={"client_id": "runner",
                                  "domains": ["motion", "program"]}).json()
        r = client.post("/api/v1/control",
                        json={"client_id": "runner", "domains": ["motion"]})
        assert r.status_code == 201, r.text
        second = r.json()
        assert second["token"] != first["token"]
        # the old token is dead, the new one works
        assert client.post("/api/v1/control/heartbeat",
                           headers={"X-FWS-Control-Token": first["token"]}
                           ).status_code == 404
        assert client.post("/api/v1/control/heartbeat",
                           headers={"X-FWS-Control-Token": second["token"]}
                           ).status_code == 200

    def test_a_different_client_is_still_refused(self, client):
        client.post("/api/v1/control",
                    json={"client_id": "a", "domains": ["motion"]})
        r = client.post("/api/v1/control",
                        json={"client_id": "b", "domains": ["motion"]})
        assert r.status_code == 423


class TestLapseStopsTheProgramFirst:
    """A lapsed lease that held the program domain stops a running program
    through the interpreter before the motion cascade (a StopMotion cut into
    a program's move left the controller half-stopped on live hardware)."""

    def test_running_program_gets_programstop_before_stopmotion(self, client, fake):
        fake.state.program_state = 2          # running
        lease = app_mod.control.acquire("runner", ["motion", "program"])
        fake.calls.clear()
        app_mod._on_lease_lapse("test lapse", lease)
        names = [c[0] for c in fake.calls]
        assert "ProgramStop" in names
        assert "StopMotion" in names
        assert names.index("ProgramStop") < names.index("StopMotion")

    def test_idle_program_is_left_alone(self, client, fake):
        fake.state.program_state = 1          # stopped
        lease = app_mod.control.acquire("runner", ["motion", "program"])
        fake.calls.clear()
        app_mod._on_lease_lapse("test lapse", lease)
        names = [c[0] for c in fake.calls]
        assert "ProgramStop" not in names
        assert "StopMotion" in names

    def test_program_only_lease_does_not_fire_the_motion_cascade(self, client, fake):
        fake.state.program_state = 2
        lease = app_mod.control.acquire("runner", ["program"])
        fake.calls.clear()
        app_mod._on_lease_lapse("test lapse", lease)
        names = [c[0] for c in fake.calls]
        assert "ProgramStop" in names
        assert "StopMotion" not in names


class TestEnableReportsTheMode:
    """Enabling passes through manual on the wire; callers must be able to
    see that, and to ask for auto back in the same call."""

    def test_default_enable_leaves_manual_and_says_so(self, client, fake):
        fake.calls.clear()
        r = client.post("/api/v1/robot/enable",
                        json={"enable": True, "confirm": True})
        assert r.status_code == 200, r.text
        assert r.json() == {"enabled": True, "mode": "manual"}
        modes = [c[1] for c in fake.calls if c[0] == "Mode"]
        assert modes == [(1,)]

    def test_enable_with_mode_auto_reapplies_auto_after_enabling(self, client, fake):
        fake.calls.clear()
        r = client.post("/api/v1/robot/enable",
                        json={"enable": True, "confirm": True, "mode": "auto"})
        assert r.status_code == 200, r.text
        assert r.json() == {"enabled": True, "mode": "auto"}
        seq = [(c[0], c[1]) for c in fake.calls
               if c[0] in ("Mode", "RobotEnable")]
        assert seq == [("Mode", (1,)), ("RobotEnable", (1,)), ("Mode", (0,))]

    def test_mode_must_be_manual_or_auto(self, client):
        r = client.post("/api/v1/robot/enable",
                        json={"enable": True, "confirm": True, "mode": "drag"})
        assert r.status_code == 422


class TestWhoHeldControlIsOnRecord:
    """After a watchdog stop on the FR20 (11 Dec 2026) the history showed the
    stop and the jogs before it, and nothing saying who had taken control,
    from where, or for how long."""

    def _actions(self, client):
        events = client.get("/api/v1/events").json()["events"]
        return sorted((e for e in events
                       if e["action"].startswith(("control.", "watchdog."))),
                      key=lambda e: e["seq"])

    def test_taking_and_releasing_control_are_recorded(self, client):
        token = client.post("/api/v1/control", json={
            "client_id": "panel-1", "domains": ["motion", "program"],
            "ttl_s": 30}).json()["token"]
        h = {"X-FWS-Control-Token": token}
        client.post("/api/v1/control/heartbeat", headers=h)
        client.delete("/api/v1/control", headers=h)
        took, gave = self._actions(client)
        assert took["action"] == "control.acquire"
        assert took["actor"] == "panel-1" and took["ttl_s"] == 30.0
        assert took["domains"] == ["motion", "program"]
        assert took["address"] == "testclient"
        assert gave["action"] == "control.release"
        assert gave["actor"] == "panel-1" and gave["renewals"] == 1
        # The token is the credential: it is in no row.
        assert token not in str(self._actions(client))

    def test_heartbeats_are_not_recorded(self, client):
        token = client.post("/api/v1/control",
                            json={"client_id": "p"}).json()["token"]
        for _ in range(3):
            client.post("/api/v1/control/heartbeat",
                        headers={"X-FWS-Control-Token": token})
        assert [e["action"] for e in self._actions(client)] == [
            "control.acquire"]

    def test_a_release_with_no_lease_records_nothing(self, client):
        client.delete("/api/v1/control",
                      headers={"X-FWS-Control-Token": "nothing"})
        assert self._actions(client) == []

    def test_the_lapse_row_says_how_long_it_was_held(self, client):
        lease = app_mod.control.acquire("panel-1", ["motion"])
        lease.renewals = 62
        app_mod._on_lease_lapse("lease expired without renewal", lease)
        stop = self._actions(client)[-1]
        assert stop["action"] == "watchdog.stop"
        assert stop["renewals"] == 62 and stop["held_s"] >= 0
