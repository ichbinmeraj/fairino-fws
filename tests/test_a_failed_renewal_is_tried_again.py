"""A renewal of a lease that fails is tried again.

The Python client renews its lease at a third of the lease's time, "so two
consecutive failed renewals still leave headroom before the gateway's
watchdog fires". It never used that room. The first renewal that failed,
for whatever reason, ended the thread that renews; the lease ran out, and
the gateway stopped what the client drove, over one answer that did not
come.

And the client said what was not so. The next command raised `LeaseLost`,
"the gateway's watchdog stops motion". An exception leaves the
`with fws.control()` block, the block gave the lease back on its way out,
and a lease that is given back stops nothing: the program ran on with
nobody in control.

Against a real gateway over real HTTP, as tests/test_client.py does it.
Nothing of the gateway is made up. What fails is the client's own call: a
renewal that does not reach the gateway, or one whose answer does not come
back.
"""
from __future__ import annotations

import time

import pytest

from fws.client import (
    FwsClient,
    FwsError,
    LeaseLost,
    _refusal,
    _stands_until,
)
from fws.testing import gateway

#: The gateway's shortest lease. A renewal is due every 1.67 s, and one that
#: failed is tried again after 0.5 s.
TTL = 5.0
PERIOD = TTL / 3.0

LUA = "-- a program for these tests: it moves nothing\nlocal n = 1\n"


class Renewals:
    """Stands between a client and the renewals it sends.

    `fail(n)` true: renewal n, counted from 1, does not reach the gateway.
    `error(n)` a status: it is answered with that HTTP error, as by a proxy
    in front of a gateway that is starting, and does not reach the gateway.
    `lose_answer(n)` true: it reaches the gateway, which renews the lease,
    and its answer does not come back.
    `slow(n)` seconds: it reaches the gateway, and its answer takes that
    long to come back.

    And `grant(answer)` is what the client gets for the answer to its
    asking for control.
    """

    def __init__(self, fws: FwsClient) -> None:
        self.fws = fws
        self._post = fws.post
        self.sent: list[float] = []
        self.timeouts: list[float | None] = []
        self.fail = lambda n: False
        self.error = lambda n: None
        self.lose_answer = lambda n: False
        self.slow = lambda n: 0.0
        self.grant = lambda answer: answer
        fws.post = self          # type: ignore[method-assign]

    def __call__(self, path, *a, **k):
        if path == "/api/v1/control":
            return self.grant(self._post(path, *a, **k))
        if "/control/heartbeat" not in path:
            return self._post(path, *a, **k)
        self.sent.append(time.monotonic())
        self.timeouts.append(k.get("timeout"))
        n = len(self.sent)
        where = f"{self.fws.url}{path}"
        if self.fail(n):
            raise FwsError(f"could not reach {where}: <urlopen error "
                           "[Errno 111] Connection refused>")
        if self.error(n):
            raise _refusal(self.error(n), "the gateway is not there", path)
        got = self._post(path, *a, **k)
        time.sleep(self.slow(n))
        if self.lose_answer(n):
            raise FwsError(f"could not reach {where}: <urlopen error "
                           "timed out>")
        return got


def wait_for(what, within: float, every: float = 0.05):
    end = time.monotonic() + within
    while True:
        got = what()
        if got or time.monotonic() >= end:
            return got
        time.sleep(every)


def on_record(fws: FwsClient, action: str) -> list[dict]:
    return fws.get(f"/api/v1/events?limit=200&action={action}")["events"]


def holder(fws: FwsClient, domain: str = "motion") -> str | None:
    held = fws.get("/api/v1/control")["holders"].get(domain)
    return held["client_id"] if held else None


class TestARenewalThatFails:
    def test_it_is_tried_again_soon(self):
        """Not a whole period later: the lease's time is running."""
        with gateway() as g, FwsClient(g.url) as fws:
            r = Renewals(fws)
            r.fail = lambda n: n == 1
            with fws.control("motion", client_id="t", ttl_s=TTL):
                assert wait_for(lambda: len(r.sent) >= 2, PERIOD + 1.5), (
                    "no second renewal was sent after the first had failed")
                assert r.sent[1] - r.sent[0] < PERIOD - 0.5
                assert fws._lease_error is None
                fws.enable(False)      # a command raises where it is lost
                # One that got through: the next is a whole period later.
                assert wait_for(lambda: len(r.sent) >= 3, PERIOD + 1.5)
                assert r.sent[2] - r.sent[1] > PERIOD - 0.4

    @pytest.mark.parametrize("status", [503, 500, 401])
    def test_an_error_answer_is_tried_again_as_well(self, status):
        """Only 404 on a renewal is the gateway's word that the lease is
        gone. Any other error answer says nothing about the lease."""
        with gateway() as g, FwsClient(g.url) as fws:
            r = Renewals(fws)
            r.error = lambda n: status if n == 1 else None
            with fws.control("motion", client_id="t", ttl_s=TTL):
                assert wait_for(lambda: len(r.sent) >= 2, PERIOD + 1.5)
                assert r.sent[1] - r.sent[0] < PERIOD - 0.5
                assert fws._lease_error is None
                fws.enable(False)

    def test_two_in_a_row_leave_the_lease_standing(self):
        """What a renewal every third of the lease's time is for."""
        with gateway() as g, FwsClient(g.url) as fws:
            r = Renewals(fws)
            r.fail = lambda n: n in (1, 2)
            began = time.monotonic()
            with fws.control("motion", client_id="t", ttl_s=TTL):
                time.sleep(max(0.0, began + TTL + 1.5 - time.monotonic()))
                assert holder(fws) == "t", "the lease ran out"
                assert on_record(fws, "watchdog.stop") == []
                fws.enable(False)
            assert holder(fws) is None

    def test_none_that_gets_through_ends_it_when_the_time_is_over(self):
        with gateway() as g, FwsClient(g.url) as fws:
            r = Renewals(fws)
            r.fail = lambda n: True
            began = time.monotonic()
            with fws.control("motion", client_id="t", ttl_s=TTL):
                time.sleep(TTL - 1.2)
                # The lease still stands, and the client goes by that.
                fws.enable(False)
                assert fws._hb.is_alive()
                assert wait_for(lambda: fws._lease_error is not None, 3.0)
                assert time.monotonic() - began > TTL - 0.5
                with pytest.raises(LeaseLost) as e:
                    fws.enable(False)
            said = str(e.value)
            assert "could not be renewed" in said and "watchdog" in said
            assert "Connection refused" in said     # the last try's own words
            assert "not sent" in said
            assert len(r.sent) >= 4                 # at 1.67 s, then every 0.5
            # It was not given back. So it ran out, and the gateway did what
            # the error says.
            stops = wait_for(lambda: on_record(fws, "watchdog.stop"), 3.0)
            assert [s["actor"] for s in stops] == ["t"]
            assert on_record(fws, "control.release") == []

    def test_the_time_is_counted_from_the_last_one_that_got_through(self):
        with gateway() as g, FwsClient(g.url) as fws:
            r = Renewals(fws)
            r.fail = lambda n: n != 2
            with fws.control("motion", client_id="t", ttl_s=TTL):
                assert wait_for(lambda: len(r.sent) >= 2, PERIOD + 1.5)
                renewed = r.sent[1]
                # The time of the grant is over, and the lease still stands.
                time.sleep(max(0.0, renewed + TTL - 1.0 - time.monotonic()))
                assert fws._lease_error is None
                assert holder(fws) == "t"
                assert wait_for(lambda: fws._lease_error is not None, 3.0)
                assert time.monotonic() - renewed > TTL - 0.5
                with pytest.raises(LeaseLost) as e:
                    fws.enable(False)
            # Those that failed in a row, and not the one before them.
            assert f"{len(r.sent) - 2} renewals in a row failed" in \
                str(e.value)

    def test_the_time_counts_from_when_a_renewal_was_sent(self):
        """Not from when its answer came. The gateway renewed the lease
        somewhere in between, so only the earlier of the two is a time that
        the lease is sure to stand from."""
        with gateway() as g, FwsClient(g.url) as fws:
            r = Renewals(fws)
            slow = 2.5
            r.slow = lambda n: slow if n == 1 else 0.0
            r.fail = lambda n: n >= 2
            with fws.control("motion", client_id="t", ttl_s=TTL):
                assert wait_for(lambda: len(r.sent) >= 2,
                                2 * PERIOD + slow + 1.5)
                assert wait_for(lambda: fws._lease_error is not None,
                                TTL + 1.0)
                # Counted from the answer, it would be `slow` later.
                assert time.monotonic() - r.sent[0] < TTL + slow / 2

    def test_the_grant_says_how_long_the_lease_stands(self):
        """A gateway gives less time than was asked for above 600 s, and
        says so in the grant's `expires_in_s`. No test can wait that long.
        So this one changes that number on its way back to the client: the
        field is the gateway's, the value here is made up."""
        with gateway() as g, FwsClient(g.url) as fws:
            r = Renewals(fws)
            r.fail = lambda n: True
            r.grant = lambda answer: {**answer, "expires_in_s": 2.5}
            began = time.monotonic()
            with fws.control("motion", client_id="t", ttl_s=TTL):
                assert wait_for(lambda: fws._lease_error is not None, 3.5)
                assert 2.0 < time.monotonic() - began < TTL - 1.0

    def test_the_gateways_word_that_it_is_gone_ends_it_at_once(self):
        """404 is the gateway's answer that it has no such lease, and
        nothing is tried again against that."""
        with gateway() as g, FwsClient(g.url) as fws:
            r = Renewals(fws)
            began = time.monotonic()
            with fws.control("motion", client_id="t", ttl_s=TTL):
                # An administrator breaks the lease.
                FwsClient(g.url).delete("/api/v1/control/motion")
                assert wait_for(lambda: fws._lease_error is not None,
                                PERIOD + 1.0)
                assert time.monotonic() - began < TTL - 1.0
                n = len(r.sent)
                with pytest.raises(LeaseLost) as e:
                    fws.enable(False)
                time.sleep(1.2)
                assert len(r.sent) == n, (
                    "a renewal was sent after the gateway's word")
            said = str(e.value)
            assert "no longer has" in said and "watchdog" in said
            assert "not sent" in said

    def test_it_does_not_wait_for_an_answer_longer_than_a_period(self):
        """A client waits 15 s for an answer unless it is told otherwise,
        and a lease of 5 s has run out by then."""
        with gateway() as g, FwsClient(g.url) as fws:
            r = Renewals(fws)
            r.fail = lambda n: n >= 2
            with fws.control("motion", client_id="t", ttl_s=TTL):
                assert wait_for(lambda: fws._lease_error is not None,
                                2 * TTL)
            assert len(r.timeouts) >= 4
            assert all(t is not None and 0 < t <= PERIOD + 0.01
                       for t in r.timeouts), r.timeouts
            # The last tries have less than a period left, and wait no
            # longer than that, down to half a second.
            assert min(r.timeouts) == pytest.approx(0.5, abs=0.01)

    def test_nor_longer_than_the_client_waits_for_any_answer(self):
        with gateway() as g, FwsClient(g.url, timeout=0.8) as fws:
            r = Renewals(fws)
            with fws.control("motion", client_id="t", ttl_s=TTL):
                assert wait_for(lambda: len(r.sent) >= 1, PERIOD + 1.0)
            assert all(t is not None and 0 < t <= 0.8 for t in r.timeouts), (
                r.timeouts)


class TestALeaseThatWasGivenUp:
    def test_it_is_not_given_back_so_the_gateway_stops_what_it_drove(self):
        """The renewals arrive and their answers do not, so the gateway has
        a lease that the client has given up. The error that says so leaves
        the block. Giving the lease back there would be a goodbye, and the
        gateway stops nothing after a goodbye."""
        with gateway() as g, FwsClient(g.url) as fws:
            r = Renewals(fws)
            r.lose_answer = lambda n: True
            with pytest.raises(LeaseLost), \
                    fws.control("motion", "program", client_id="t",
                                ttl_s=TTL):
                fws.upload_program("job.lua", LUA)
                fws.run_program("job.lua")
                assert fws.execution()["state"] == "running"
                assert wait_for(lambda: fws._lease_error is not None,
                                TTL + 2.0)
                fws.enable(False)      # raises, and the error leaves the block
            # The gateway still has the lease: every renewal reached it.
            assert holder(fws) == "t"
            assert on_record(fws, "control.release") == []
            assert fws.execution()["state"] == "running"
            stops = wait_for(lambda: on_record(fws, "watchdog.stop"),
                             TTL + 2.0)
            assert [s["actor"] for s in stops] == ["t"]
            assert wait_for(
                lambda: fws.execution()["state"] == "stopped", 2.0)

    def test_nor_is_it_given_back_by_closing_the_client(self):
        """A client that is closed says goodbye for a lease that it still
        holds. For one that it has given up, that is the same goodbye by
        another door."""
        with gateway() as g, FwsClient(g.url) as watch:
            fws = FwsClient(g.url)
            r = Renewals(fws)
            r.lose_answer = lambda n: True
            block = fws.control("motion", "program", client_id="t",
                                ttl_s=TTL)
            block.__enter__()
            try:
                fws.upload_program("job.lua", LUA)
                fws.run_program("job.lua")
                assert wait_for(lambda: fws._lease_error is not None,
                                TTL + 2.0)
                fws.close()
                assert holder(watch) == "t"
                assert on_record(watch, "control.release") == []
                stops = wait_for(lambda: on_record(watch, "watchdog.stop"),
                                 TTL + 2.0)
                assert [s["actor"] for s in stops] == ["t"]
            finally:
                block.__exit__(None, None, None)

    def test_one_that_is_only_at_risk_is_given_back_as_ever(self):
        """Leaving the block is a goodbye while the lease is the client's,
        also between a renewal that failed and the next try."""
        with gateway() as g, FwsClient(g.url) as fws:
            r = Renewals(fws)
            r.fail = lambda n: True
            with fws.control("motion", client_id="t", ttl_s=TTL):
                assert wait_for(lambda: len(r.sent) >= 2, PERIOD + 1.5)
                beat = fws._hb
            assert not beat.is_alive()
            assert [e["actor"]
                    for e in on_record(fws, "control.release")] == ["t"]
            assert holder(fws) is None
            assert on_record(fws, "watchdog.stop") == []


class TestHowLongALeaseStands:
    """From before a request was sent, for as long as its answer says."""

    def test_it_is_what_the_gateway_answered(self):
        assert _stands_until(100.0, {"expires_in_s": 4.98}, 30.0) == \
            pytest.approx(104.98)

    @pytest.mark.parametrize("answer", [
        None, {}, [], "ok",
        {"expires_in_s": None}, {"expires_in_s": "soon"},
        {"expires_in_s": True}, {"expires_in_s": float("nan")},
        {"expires_in_s": float("inf")}, {"expires_in_s": 0},
        {"expires_in_s": -2.0},
    ])
    def test_an_answer_that_does_not_say_is_the_time_asked_for(self, answer):
        assert _stands_until(100.0, answer, 30.0) == 130.0
