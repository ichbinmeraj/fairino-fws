"""A lease that ran out gets its stop, whoever notices first.

The watchdog looks about once a second. Until this was fixed, a request for
control that came after a lease had run out and before the watchdog's next
look wrote the new lease over the old one. The watchdog then found nothing
that had run out, and sent no stop: the program of a client that had gone
away ran on, with whatever it had switched on, under the name of the client
that came next. The record had no stop in it either.

Seen on the simulator on 2 January 2027 with a client that asked for control
ten times a second: in each of 19 tries it had control within 0.1 s of the
other client's lease running out, and the program still ran three seconds
later. Not seen on a robot.

What holds now: a request for control over a domain whose lease has run out
issues that lease's stop first, and is granted after it.
"""
from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.control import Conflict, ControlLock


def run_out(lease):
    """What a holder that went away leaves behind: a lease past its time
    that the watchdog has not looked at yet. The shortest lease is five
    seconds, so a test sets the time instead of waiting for it."""
    lease.expires_at = time.time() - 0.01
    return lease


def who_holds(lock):
    return {domain: held["client_id"] for domain, held in lock.holders().items()}


@pytest.fixture
def stops():
    return []


@pytest.fixture
def lock(stops):
    return ControlLock(on_lapse=lambda reason, lease: stops.append(lease))


class TestAnotherClientTakesOver:
    def test_the_stop_is_not_taken_away(self, lock, stops):
        gone = run_out(lock.acquire("gone", ["motion", "program"]))
        lock.acquire("next", ["motion", "program"])
        assert stops == [gone]

    def test_the_stop_comes_before_the_new_holder_has_control(self):
        held_at_the_stop = []
        lock = ControlLock()
        lock.on_lapse = lambda reason, lease: held_at_the_stop.append(
            who_holds(lock))
        run_out(lock.acquire("gone", ["motion", "program"]))
        lock.acquire("next", ["motion", "program"])
        assert held_at_the_stop == [{}]
        assert who_holds(lock) == {"motion": "next", "program": "next"}

    def test_the_new_lease_has_its_whole_time(self):
        """The lease is made after the stop, so a stop that takes a while
        does not use up the time of the client that waited for it."""
        lock = ControlLock()
        lock.on_lapse = lambda reason, lease: time.sleep(0.3)
        run_out(lock.acquire("gone", ["motion"]))
        lease = lock.acquire("next", ["motion"], ttl_s=5.0)
        assert lease.expires_at - time.time() > 4.9

    def test_it_is_the_watchdogs_stop_with_the_watchdogs_reason(self):
        reasons = []
        lock = ControlLock(
            on_lapse=lambda reason, lease: reasons.append(reason))
        run_out(lock.acquire("gone", ["motion"]))
        lock.acquire("next", ["motion"])
        assert reasons == ["lease expired without renewal"]

    def test_the_watchdog_does_not_stop_a_second_time(self, lock, stops):
        run_out(lock.acquire("gone", ["motion", "program"]))
        lock.acquire("next", ["motion", "program"])
        lock.reap()
        assert len(stops) == 1

    def test_one_of_its_domains_is_enough(self, lock, stops):
        gone = run_out(lock.acquire("gone", ["motion", "program"]))
        lock.acquire("next", ["motion"])
        assert stops == [gone]
        # The lease is gone as a whole, as it is after the watchdog's look.
        assert set(lock._leases) == {"motion"}
        lock.reap()
        assert stops == [gone]

    def test_two_leases_that_ran_out_get_a_stop_each(self, lock, stops):
        run_out(lock.acquire("mover", ["motion"]))
        run_out(lock.acquire("runner", ["program"]))
        lock.acquire("next", ["motion", "program"])
        assert sorted(lease.client_id for lease in stops) == [
            "mover", "runner"]
        assert who_holds(lock) == {"motion": "next", "program": "next"}

    def test_a_lease_that_runs_out_during_that_stop_gets_its_stop_too(self):
        stops = []
        lock = ControlLock()

        def stop(reason, lease):
            stops.append(lease.client_id)
            if lease.client_id == "gone":
                # While the stop for "gone" is on its way the domain is
                # free: a third client takes it, and goes away as well.
                run_out(lock.acquire("third", ["motion"]))

        lock.on_lapse = stop
        run_out(lock.acquire("gone", ["motion"]))
        lock.acquire("next", ["motion"])
        assert stops == ["gone", "third"]
        assert who_holds(lock) == {"motion": "next"}

    def test_a_client_that_took_the_domain_during_that_stop_keeps_it(self):
        """The request looks again after the stop: it does not write its
        lease over one that is alive."""
        lock = ControlLock()
        lock.on_lapse = lambda reason, lease: lock.acquire("third", ["motion"])
        run_out(lock.acquire("gone", ["motion"]))
        with pytest.raises(Conflict):
            lock.acquire("next", ["motion"])
        assert who_holds(lock) == {"motion": "third"}


class TestTheSameClientComesBack:
    def test_after_its_lease_ran_out_it_gets_the_stop_too(self, lock, stops):
        """A lease that ran out is a holder that went away, also when a
        client of that name is back a moment later: before, whether its
        program was stopped hung on which side of the watchdog's look it
        came back."""
        old = run_out(lock.acquire("runner", ["motion", "program"]))
        new = lock.acquire("runner", ["motion", "program"])
        assert stops == [old]
        assert new.token != old.token
        assert who_holds(lock) == {"motion": "runner", "program": "runner"}

    def test_in_time_it_gets_none(self, lock, stops):
        lock.acquire("runner", ["motion", "program"])
        lock.acquire("runner", ["motion", "program"])
        assert stops == []


class TestWhatStaysAsItWas:
    def test_a_live_lease_refuses_another_client(self, lock, stops):
        lock.acquire("holder", ["motion"])
        with pytest.raises(Conflict):
            lock.acquire("next", ["motion"])
        assert stops == []
        assert who_holds(lock) == {"motion": "holder"}

    def test_a_lease_on_another_domain_is_left_to_the_watchdog(
            self, lock, stops):
        """A request does not wait for a stop that is not in its way."""
        gone = run_out(lock.acquire("gone", ["motion"]))
        lock.acquire("next", ["config"])
        assert stops == []
        lock.reap()
        assert stops == [gone]

    def test_a_lease_that_was_given_back_gets_no_stop(self, lock, stops):
        gone = lock.acquire("gone", ["motion"])
        lock.release(gone.token)
        lock.acquire("next", ["motion"])
        lock.reap()
        assert stops == []

    def test_a_heartbeat_that_is_late_but_first_keeps_the_lease(
            self, lock, stops):
        """Its holder is there. A lease is past its time for good when the
        watchdog or a request for control has looked at it."""
        late = run_out(lock.acquire("late", ["motion"]))
        assert lock.renew(late.token, 5.0) is late
        with pytest.raises(Conflict):
            lock.acquire("next", ["motion"])
        lock.reap()
        assert stops == []

    def test_a_release_that_is_late_but_first_is_a_release(self, lock, stops):
        """Saying goodbye is not going away, a moment late or not."""
        late = run_out(lock.acquire("late", ["motion"]))
        assert lock.release(late.token) is True
        lock.acquire("next", ["motion"])
        lock.reap()
        assert stops == []

    def test_a_request_during_the_watchdogs_own_stop_does_not_wait(self):
        """The watchdog takes a lease out and then sends its stop, and in
        between the domain is free. A request that comes then is given
        control at once, and that stop can reach what its client starts:
        the docs say so, and this change leaves it."""
        begun, over = threading.Event(), threading.Event()

        def stop(reason, lease):
            begun.set()
            over.wait(5)

        lock = ControlLock(on_lapse=stop)
        run_out(lock.acquire("gone", ["motion"]))
        look = threading.Thread(target=lock.reap)
        look.start()
        try:
            assert begun.wait(5)
            lease = lock.acquire("next", ["motion"])
            assert lease.client_id == "next"
            assert look.is_alive()          # the stop is still on its way
        finally:
            over.set()
            look.join(5)


class TestTheWatchdogsHealth:
    def test_a_stop_that_raises_is_counted_and_control_is_given(self):
        def boom(reason, lease):
            raise RuntimeError("the stop routine failed")

        lock = ControlLock(on_lapse=boom)
        run_out(lock.acquire("gone", ["motion"]))
        lease = lock.acquire("next", ["motion"])
        assert lease.client_id == "next"
        health = lock.watchdog()
        assert health["lapse_callback_errors"] == 1
        assert "RuntimeError" in health["last_lapse_callback_error"]

    def test_a_request_for_control_is_not_the_watchdogs_look(
            self, lock, stops):
        """`last_reap_age_s` says when the watchdog's thread last looked. A
        request that issues a stop must not make a thread that is gone look
        alive."""
        run_out(lock.acquire("gone", ["motion"]))
        lock.acquire("next", ["motion"])
        assert len(stops) == 1
        assert lock.watchdog()["last_reap_age_s"] is None


class TestTheWatchdogAndARequestAtTheSameMoment:
    def test_there_is_one_stop_whoever_is_first(self):
        for _ in range(300):
            stops = []
            lock = ControlLock(
                on_lapse=lambda reason, lease, stops=stops: stops.append(lease))
            run_out(lock.acquire("gone", ["motion", "program"]))
            both = threading.Barrier(2)

            def look(lock=lock, both=both):
                both.wait()
                lock.reap()

            def ask(lock=lock, both=both):
                both.wait()
                lock.acquire("next", ["motion", "program"])

            threads = [threading.Thread(target=look),
                       threading.Thread(target=ask)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
            assert len(stops) == 1


def a_gateway(fake, **settings):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        **settings,
    }))
    return app_mod.app


@pytest.fixture
def client(fake):
    with TestClient(a_gateway(fake)) as c:
        app_mod.control._leases.clear()
        yield c
        app_mod.control._leases.clear()


def before_the_watchdogs_next_look(control):
    """The watchdog looks about once a second, and what these tests are
    about happens between two of its looks. Its thread is ended here, so
    that the moment lasts as long as a test needs it."""
    control.close()
    control._thread.join(5)
    assert not control._thread.is_alive()


class TestThroughTheGateway:
    def _record(self, client):
        events = client.get("/api/v1/events").json()["events"]
        return [(e["action"], e["actor"])
                for e in sorted(events, key=lambda e: e["seq"])
                if e["action"].startswith(("control.", "watchdog."))]

    def _gone(self, client, fake):
        before_the_watchdogs_next_look(app_mod.control)
        fake.state.program_state = 2          # a program runs
        r = client.post("/api/v1/control", json={
            "client_id": "gone", "domains": ["motion", "program"],
            "ttl_s": 5})
        assert r.status_code == 201, r.text
        for lease in list(app_mod.control._leases.values()):
            run_out(lease)
        fake.calls.clear()

    def test_the_program_is_stopped_and_then_control_is_given(
            self, client, fake):
        self._gone(client, fake)
        r = client.post("/api/v1/control", json={
            "client_id": "next", "domains": ["motion", "program"]})
        assert r.status_code == 201, r.text
        sent = [call[0] for call in fake.calls]
        assert "ProgramStop" in sent
        assert "StopMotion" in sent
        assert sent.index("ProgramStop") < sent.index("StopMotion")
        assert r.json()["client_id"] == "next"

    def test_the_record_has_the_stop_before_the_new_holder(
            self, client, fake):
        self._gone(client, fake)
        client.post("/api/v1/control", json={
            "client_id": "next", "domains": ["motion", "program"]})
        assert self._record(client) == [
            ("control.acquire", "gone"),
            ("watchdog.stop", "gone"),
            ("control.acquire", "next"),
        ]

    def test_the_same_client_back_after_its_lease_ran_out(self, client, fake):
        self._gone(client, fake)
        r = client.post("/api/v1/control", json={
            "client_id": "gone", "domains": ["motion", "program"]})
        assert r.status_code == 201, r.text
        assert "ProgramStop" in [call[0] for call in fake.calls]
        assert self._record(client) == [
            ("control.acquire", "gone"),
            ("watchdog.stop", "gone"),
            ("control.acquire", "gone"),
        ]


class TestTheGatewayGoesAwayInThatSecond:
    """A clean shutdown stops the cell for a client that holds control. A
    lease that ran out a moment before is not held any more, and with the
    gateway the watchdog goes too: its last look is the shutdown's."""

    def _stops(self):
        return [(e["actor"], e["reason"]) for e in app_mod.audit.recent(200)
                if e["action"] == "watchdog.stop"]

    def _shut_down_with_a_lease_that_ran_out(self, fake, **settings):
        with TestClient(a_gateway(fake, **settings)):
            app_mod.control._leases.clear()
            before_the_watchdogs_next_look(app_mod.control)
            fake.state.program_state = 2          # a program runs
            run_out(app_mod.control.acquire("gone", ["motion", "program"]))
            fake.calls.clear()
        return [call[0] for call in fake.calls]

    def test_the_lease_gets_its_stop(self, fake):
        sent = self._shut_down_with_a_lease_that_ran_out(fake)
        assert "ProgramStop" in sent
        assert "StopMotion" in sent
        assert self._stops() == [("gone", "lease expired without renewal")]

    def test_also_where_the_stop_at_a_shutdown_is_switched_off(self, fake):
        """That setting is about a client that is still there. A client
        that went away is the watchdog's, with the gateway up or not."""
        sent = self._shut_down_with_a_lease_that_ran_out(
            fake, **{"safety.stop_on_shutdown": False})
        assert "ProgramStop" in sent
        assert "StopMotion" in sent
        assert self._stops() == [("gone", "lease expired without renewal")]

    def test_a_shutdown_with_nobody_driving_stops_nothing(self, fake):
        with TestClient(a_gateway(fake)):
            app_mod.control._leases.clear()
            fake.calls.clear()
        assert "StopMotion" not in [call[0] for call in fake.calls]
        assert self._stops() == []

    def test_a_last_look_that_fails_does_not_end_the_shutdown(
            self, fake, monkeypatch):
        """The stop for a client that is still there comes after it."""

        def boom():
            raise RuntimeError("the look failed")

        with TestClient(a_gateway(fake)):
            app_mod.control._leases.clear()
            app_mod.control.acquire("holder", ["motion"])
            monkeypatch.setattr(app_mod.control, "reap", boom)
            fake.calls.clear()
        assert "StopMotion" in [call[0] for call in fake.calls]
