"""The watchdog's stop is tried again when it did not go through.

The lease watchdog stops what a client was driving when that client goes
away. The stop routine runs its steps once, and a step can fail: the
controller refuses a call, answers it with an HTTP error, or does not answer
in time. A client that asks for a stop reads the answer and can ask again.
After the watchdog's stop nobody does, because the client it was for is
gone: until this change the program of that client ran on, and the only
trace was `ok: false` in one audit entry.

What holds now: a stop of the watchdog that did not go through is run again
after 1, 2, 4, 8 and 15 seconds (`[safety] watchdog_stop_again_s`), until
it goes through, until a client answers for the cell again, or until the
tries are used up. A further try sends again what the try before it left,
and not what went through: the gateway does not see what a person starts
at the pendant in that half minute. Every try is in the audit trail, and
health says when the gateway has given up.

Simulator only. No stop of a robot was seen to fail this way. An FR20 on
robot software 3.9.8 answered other calls with "HTTP 408 Request Timeout"
(a load, two reads, a start), which is one way a call of a stop could fail.
"""
from __future__ import annotations

import pathlib
import threading
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from fws import app as app_mod
from fws import config as config_mod
from fws import records, stopping
from fws.control import ControlLock, Lease
from fws.stop_again import (
    DEFAULT_AFTER_S,
    StopAgain,
    could_not_say,
    went_through,
)

ROOT = pathlib.Path(__file__).resolve().parent.parent

NOT_THROUGH = {"ok": False, "failed": ["ProgramStop"],
               "results": {"ProgramStop": "error: refused"}}


def a_lease(client="gone", domains=("motion", "program")):
    now = time.time()
    return Lease(token="t-" + client, client_id=client, domains=domains,
                 acquired_at=now - 40, expires_at=now)


def until(condition, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.005)
    return False


class Cell:
    """What the stop routine meets: its next `fails` runs do not go
    through, and the ones after that do."""

    def __init__(self, fails):
        self.fails = fails
        self.runs = []

    def run(self, lease, before):
        self.runs.append(lease.client_id)
        if len(self.runs) <= self.fails:
            return {"ok": False, "failed": ["ProgramStop"],
                    "results": {"ProgramStop": "error: refused"},
                    "link": {"waited_s": 0.0},
                    "outputs_confirmed": None, "outputs": []}
        return {"ok": True, "failed": [],
                "results": {"ProgramStop": "ok"}, "link": {"waited_s": 0.0},
                "outputs_confirmed": True,
                "outputs": [{"output": "gun", "confirmed": True}]}


class Made:
    """A StopAgain with everything around it made for the test: the cell,
    the record, who answers for the cell, and a wait that takes no time."""

    def __init__(self, fails=0, after_s=DEFAULT_AFTER_S, holders=()):
        self.cell = Cell(fails)
        self.record = []
        self.waits = []
        self.asked = []
        self.holders = list(holders)       # one answer for each question
        self.again = StopAgain(
            run=self.cell.run, holder=self.holder,
            record=lambda action, **fields: self.record.append(
                (action, fields)),
            after_s=after_s, wait=self.wait)
        self.again.begin()

    def holder(self, lease, at):
        self.asked.append((lease.client_id, at))
        return self.holders.pop(0) if self.holders else None

    def wait(self, seconds):
        self.waits.append(seconds)
        return False

    def owe(self, lease=None, report=NOT_THROUGH):
        self.again.owe(lease or a_lease(), report, time.time())
        assert until(lambda: not self.again.state()["owed"])

    def said(self, action):
        return [fields for name, fields in self.record if name == action]


class TestWhatCountsAsGoneThrough:
    def test_every_step_taken(self):
        assert went_through({"ok": True, "failed": []})

    def test_not_with_a_step_that_failed(self):
        assert not went_through({"ok": False, "failed": ["StopMotion"]})

    def test_not_with_an_output_away_from_its_safe_value_afterwards(self):
        assert not went_through({"ok": True, "failed": [],
                                 "outputs_confirmed": False})

    def test_an_output_that_could_not_be_read_says_nothing(self):
        assert went_through({"ok": True, "failed": [],
                             "outputs_confirmed": None})

    def test_a_report_that_does_not_say_is_not_a_yes(self):
        assert not went_through({})


class TestARunThatCouldNotSay:
    def test_it_did_not_go_through(self):
        report = could_not_say(RuntimeError("nobody foresaw this"))
        assert report == {"ok": False, "results": {}, "failed": [
            "error: RuntimeError: nobody foresaw this"]}
        assert not went_through(report)


class TestItIsTriedAgain:
    def test_until_it_goes_through(self):
        made = Made(fails=1)
        made.owe()
        assert made.cell.runs == ["gone", "gone"]
        assert [(t["attempt"], t["ok"]) for t in
                made.said("watchdog.stop.again")] == [(2, False), (3, True)]

    def test_after_the_waits_it_was_given(self):
        made = Made(fails=2)
        made.owe()
        assert made.waits == [1.0, 2.0, 4.0]

    def test_it_is_the_stop_for_the_lease_that_ran_out(self):
        made = Made()
        seen = []
        made.again._run = lambda lease, before: seen.append(lease) or {
            "ok": True, "failed": []}
        lease = a_lease("runner", ("program",))
        made.owe(lease)
        assert seen == [lease]

    def test_a_run_is_told_what_the_run_before_said(self):
        """So that it can send again what is left, and not the rest."""
        made = Made(fails=1)
        told = []
        run = made.cell.run
        made.again._run = lambda lease, before: (
            told.append(before) or run(lease, before))
        made.owe()
        assert told[0] == NOT_THROUGH           # the watchdog's own run
        assert told[1]["failed"] == ["ProgramStop"]
        assert told[1] is not told[0]           # the first of the further ones

    def test_for_an_output_that_is_not_at_its_safe_value(self):
        made = Made()
        made.owe(report={"ok": True, "failed": [],
                         "outputs_confirmed": False})
        assert made.cell.runs == ["gone"]

    def test_a_try_is_recorded_with_what_the_stop_said(self):
        made = Made(fails=1)
        made.owe()
        first, second = made.said("watchdog.stop.again")
        assert first["actor"] == "gone"
        assert first["domains"] == ["motion", "program"]
        assert first["failed"] == ["ProgramStop"]
        assert first["results"] == {"ProgramStop": "error: refused"}
        assert first["link"] == {"waited_s": 0.0}
        assert first["outputs_confirmed"] is None
        assert second["failed"] == []
        assert second["results"] == {"ProgramStop": "ok"}
        assert second["outputs_confirmed"] is True
        assert second["outputs"] == [{"output": "gun", "confirmed": True}]
        assert first["after_s"] >= 0 and second["after_s"] >= first["after_s"]

    def test_a_try_says_when_the_next_one_comes(self):
        made = Made(fails=99, after_s=(1.0, 2.0))
        made.owe()
        assert [t["again_in_s"] for t in
                made.said("watchdog.stop.again")] == [2.0, None]

    def test_the_first_wait_is_known_before_the_first_record(self):
        assert Made().again.first_wait() == 1.0
        assert Made(after_s=()).again.first_wait() is None

    def test_two_stops_are_tried_side_by_side(self):
        made = Made(fails=2)           # the next two runs fail, whoever's
        made.again.owe(a_lease("one"), NOT_THROUGH, time.time())
        made.again.owe(a_lease("two"), NOT_THROUGH, time.time())
        assert until(lambda: not made.again.state()["owed"])
        assert sorted(set(made.cell.runs)) == ["one", "two"]
        assert sorted(e["actor"] for e in
                      made.said("watchdog.stop.ended")) == ["one", "two"]


class TestItEnds:
    def test_when_it_went_through(self):
        made = Made(fails=1)
        made.owe()
        (ended,) = made.said("watchdog.stop.ended")
        assert (ended["actor"], ended["why"], ended["attempts"],
                ended["ok"]) == ("gone", "went_through", 3, True)
        assert ended["domains"] == ["motion", "program"]
        assert made.record[-1][0] == "watchdog.stop.ended"

    def test_when_a_client_answers_for_the_cell_again(self):
        """Its stop would go into that client's work, and that client is
        there to stop what it finds running."""
        made = Made(fails=99, holders=[None, "next"])
        lease = a_lease()
        at = time.time() - 3
        made.again.owe(lease, NOT_THROUGH, at)
        assert until(lambda: not made.again.state()["owed"])
        assert made.cell.runs == ["gone"]        # the one try before it
        (ended,) = made.said("watchdog.stop.ended")
        assert (ended["why"], ended["holder"], ended["attempts"],
                ended["ok"]) == ("held_again", "next", 2, False)
        assert ended["failed"] == ["ProgramStop"]
        # Asked before each try, about the lease and the moment of its stop.
        assert made.asked == [("gone", at), ("gone", at)]

    def test_when_the_tries_are_used_up(self):
        made = Made(fails=99, after_s=(1.0, 2.0))
        made.owe()
        assert made.cell.runs == ["gone", "gone"]
        (ended,) = made.said("watchdog.stop.ended")
        assert (ended["why"], ended["attempts"], ended["ok"]) == (
            "gave_up", 3, False)
        assert ended["failed"] == ["ProgramStop"]
        assert "holder" not in ended

    def test_with_no_waits_it_is_not_tried_at_all(self):
        made = Made(fails=99, after_s=())
        made.owe()
        assert made.cell.runs == []
        (ended,) = made.said("watchdog.stop.ended")
        assert (ended["why"], ended["attempts"], ended["ok"]) == (
            "not_tried", 1, False)

    def test_a_stop_that_went_through_is_owed_nothing(self):
        made = Made()
        made.again.owe(a_lease(), {"ok": True, "failed": []}, time.time())
        assert made.again.state()["owed"] == []
        assert made.record == [] and made.cell.runs == []


class TestAtAShutdown:
    def _waiting(self, fails):
        """A stop that is owed, with its next try not due yet."""
        made = Made(fails=fails)
        due = threading.Event()
        made.again._wait = lambda seconds: due.wait(10) and False
        made.again.owe(a_lease(), NOT_THROUGH, time.time())
        assert until(lambda: made.again.state()["owed"])
        return made, due

    def test_it_is_tried_once_more(self):
        made, due = self._waiting(fails=0)
        made.again.last_try()
        assert made.cell.runs == ["gone"]
        (ended,) = made.said("watchdog.stop.ended")
        assert (ended["why"], ended["ok"]) == ("went_through", True)
        due.set()

    def test_and_not_after_that(self):
        made, due = self._waiting(fails=99)
        made.again.last_try()
        (ended,) = made.said("watchdog.stop.ended")
        assert (ended["why"], ended["ok"]) == ("shutdown", False)
        due.set()
        time.sleep(0.1)
        assert made.cell.runs == ["gone"]
        assert made.again.state()["owed"] == []

    def test_not_when_a_client_answers_for_the_cell(self):
        """The shutdown has a stop of its own for a client that is there."""
        made, due = self._waiting(fails=0)
        made.holders = ["next"]
        made.again.last_try()
        assert made.cell.runs == []
        (ended,) = made.said("watchdog.stop.ended")
        assert (ended["why"], ended["holder"]) == ("held_again", "next")
        due.set()

    def test_a_try_that_is_under_way_is_the_last(self):
        made = Made(fails=99)
        under_way, let_go = threading.Event(), threading.Event()

        def slow(lease, before):
            under_way.set()
            let_go.wait(10)
            return made.cell.run(lease, before)

        made.again._run = slow
        made.again.owe(a_lease(), NOT_THROUGH, time.time())
        assert under_way.wait(5)
        shut = threading.Thread(target=made.again.last_try)
        shut.start()
        time.sleep(0.05)
        assert shut.is_alive()             # it waits for that try
        let_go.set()
        shut.join(5)
        assert not shut.is_alive()
        assert made.cell.runs == ["gone"]  # and makes no other
        (ended,) = made.said("watchdog.stop.ended")
        assert ended["why"] == "shutdown"

    def test_a_try_that_does_not_end_does_not_hold_the_shutdown(self):
        made = Made(fails=99)
        under_way, let_go = threading.Event(), threading.Event()

        def hangs(lease, before):
            under_way.set()
            let_go.wait(10)
            return made.cell.run(lease, before)

        made.again._run = hangs
        made.again.owe(a_lease(), NOT_THROUGH, time.time())
        assert under_way.wait(5)
        started = time.monotonic()
        made.again.last_try(wait_s=0.1)
        assert time.monotonic() - started < 2
        (ended,) = made.said("watchdog.stop.ended")
        assert ended["why"] == "shutdown"
        let_go.set()
        time.sleep(0.1)
        # What that try said in the end is not added to a finished record.
        assert made.said("watchdog.stop.again") == []
        assert len(made.said("watchdog.stop.ended")) == 1

    def test_a_stop_that_fails_while_the_gateway_goes_away_is_not_tried(self):
        made = Made(fails=0)
        made.again.last_try()
        made.again.owe(a_lease(), NOT_THROUGH, time.time())
        assert made.cell.runs == []
        (ended,) = made.said("watchdog.stop.ended")
        assert (ended["why"], ended["attempts"]) == ("shutdown", 1)
        assert made.again.first_wait() is None

    def test_the_next_run_of_the_gateway_tries_again(self):
        made, due = self._waiting(fails=0)
        made.again.last_try()
        due.set()
        made.again.begin()
        made.again._wait = made.wait
        made.cell.fails, made.cell.runs = 1, []
        made.owe(a_lease("later"))
        assert made.cell.runs == ["later", "later"]

    def test_and_counts_from_nothing(self):
        made = Made(fails=99, after_s=(1.0,))
        made.owe()
        assert made.again.state()["not_through"] == 1
        made.again.last_try()
        made.again.begin()
        state = made.again.state()
        assert (state["tries"], state["not_through"],
                state["last_not_through"]) == (0, 0, None)

    def test_and_is_owed_nothing_of_the_run_before(self):
        """Also with no shutdown in between, as when the app is made anew
        in one process: a stop of the run before is not this run's."""
        made, due = self._waiting(fails=0)
        made.again.begin()
        assert made.again.state()["owed"] == []
        due.set()
        time.sleep(0.1)
        assert made.cell.runs == []
        assert made.record == []

    def test_the_shutdown_makes_the_last_runs_itself_one_after_the_other(
            self):
        """The thread of a stop wakes when the gateway goes away, and
        leaves its stop to the shutdown: no run of its own begins then."""
        runs = []
        first_under_way, let_go = threading.Event(), threading.Event()

        def run(lease, before):
            runs.append((lease.client_id, threading.current_thread().name))
            if len(runs) == 1:
                first_under_way.set()
                let_go.wait(10)
            return {"ok": True, "failed": []}

        again = StopAgain(run=run, holder=lambda lease, at: None,
                          record=lambda action, **fields: None,
                          after_s=(30.0,))
        again.begin()
        again.owe(a_lease("one"), NOT_THROUGH, time.time())
        again.owe(a_lease("two"), NOT_THROUGH, time.time())
        shut = threading.Thread(target=again.last_try, name="the-shutdown")
        shut.start()
        assert first_under_way.wait(5)
        time.sleep(0.1)                 # both threads have woken by now
        assert len(runs) == 1
        let_go.set()
        shut.join(5)
        assert runs == [("one", "the-shutdown"), ("two", "the-shutdown")]

    def test_a_stop_that_the_shutdown_ended_is_not_ended_a_second_time(self):
        """By a try that was under way then, and that finds a client
        there when it comes back."""
        made = Made(fails=0)
        asked, let_go = threading.Event(), threading.Event()

        def holder(lease, at):
            asked.set()
            let_go.wait(10)
            return "next"

        made.again._holder = holder
        made.again.owe(a_lease(), NOT_THROUGH, time.time())
        assert asked.wait(5)
        made.again.last_try(wait_s=0.1)
        let_go.set()
        time.sleep(0.1)
        (ended,) = made.said("watchdog.stop.ended")
        assert ended["why"] == "shutdown"
        state = made.again.state()
        assert (state["not_through"], state["handed_over"]) == (1, 0)


class TestWhatItSaysOfItself:
    def test_while_a_stop_is_owed(self):
        made = Made(fails=99)
        due = threading.Event()
        made.again._wait = lambda seconds: due.wait(10) and False
        made.again.owe(a_lease(), NOT_THROUGH, time.time() - 2)
        assert until(lambda: made.again.state()["owed"])
        (owed,) = made.again.state()["owed"]
        assert owed["client_id"] == "gone"
        assert owed["domains"] == ["motion", "program"]
        assert owed["attempts"] == 1
        assert owed["failed"] == ["ProgramStop"]
        assert 2 <= owed["since_s"] < 10
        made.again.last_try()
        due.set()

    def test_when_a_later_try_went_through(self):
        made = Made(fails=1)
        made.owe()
        state = made.again.state()
        assert (state["tries"], state["went_through_later"],
                state["not_through"], state["handed_over"]) == (2, 1, 0, 0)
        assert state["last_not_through"] is None

    def test_when_it_gave_up(self):
        made = Made(fails=99, after_s=(1.0,))
        made.owe()
        state = made.again.state()
        assert (state["tries"], state["went_through_later"],
                state["not_through"]) == (1, 0, 1)
        last = state["last_not_through"]
        assert (last["client_id"], last["why"], last["attempts"],
                last["failed"]) == ("gone", "gave_up", 2, ["ProgramStop"])
        assert last["domains"] == ["motion", "program"]
        assert last["at"] <= time.time()

    def test_when_a_client_took_over(self):
        made = Made(fails=99, holders=["next"])
        made.owe()
        state = made.again.state()
        assert (state["not_through"], state["handed_over"]) == (0, 1)

    def test_the_waits_it_goes_by(self):
        assert Made().again.state()["after_s"] == [1.0, 2.0, 4.0, 8.0, 15.0]
        assert sum(DEFAULT_AFTER_S) == 30.0


class TestItDoesNotEndOnAnError:
    def test_a_stop_that_raises_is_a_try_that_failed(self):
        made = Made(after_s=(1.0, 2.0))
        calls = []

        def run(lease, before):
            calls.append(before)
            if len(calls) == 1:
                raise RuntimeError("nobody foresaw this")
            return {"ok": True, "failed": []}

        made.again._run = run
        made.owe()
        first, second = made.said("watchdog.stop.again")
        assert first["ok"] is False
        assert first["failed"] == ["error: RuntimeError: nobody foresaw this"]
        assert second["ok"] is True
        assert made.said("watchdog.stop.ended")[0]["why"] == "went_through"
        # The run after it is told what is known of that one, which is
        # not what is left of the stop: all of it is run.
        assert calls[1] == {"ok": False, "results": {}, "failed": [
            "error: RuntimeError: nobody foresaw this"]}

    def test_a_record_that_cannot_be_written_does_not_end_the_tries(self):
        made = Made(fails=1)
        written = []

        def record(action, **fields):
            if not written:
                written.append(action)
                raise OSError("disk full")
            written.append(action)

        made.again._record = record
        made.owe()
        assert made.cell.runs == ["gone", "gone"]
        assert written[-1] == "watchdog.stop.ended"
        state = made.again.state()
        assert state["errors"] == 1
        assert "OSError: disk full" in state["last_error"]

    def test_not_knowing_who_answers_is_no_reason_to_wait(self):
        made = Made(fails=0)

        def holder(lease, at):
            raise RuntimeError("the table cannot be read")

        made.again._holder = holder
        made.owe()
        assert made.cell.runs == ["gone"]
        assert made.said("watchdog.stop.ended")[0]["why"] == "went_through"
        assert made.again.state()["errors"] == 1

    def test_a_run_that_reports_nothing_is_a_try_that_failed(self):
        made = Made(after_s=(1.0, 2.0))
        reports = [None, {"ok": True, "failed": []}]
        made.again._run = lambda lease, before: reports.pop(0)
        made.owe()
        first, second = made.said("watchdog.stop.again")
        assert first["ok"] is False
        assert first["failed"] == [
            "error: TypeError: the run reported NoneType"]
        assert second["ok"] is True
        assert made.said("watchdog.stop.ended")[0]["why"] == "went_through"
        assert made.again.state()["errors"] == 1

    def test_an_error_in_a_stops_own_thread_is_said_and_ends_that_stop(self):
        made = Made(fails=99)

        def wait(seconds):
            raise RuntimeError("the clock is gone")

        made.again._wait = wait
        made.owe()
        assert made.cell.runs == []
        (ended,) = made.said("watchdog.stop.ended")
        assert (ended["why"], ended["attempts"]) == ("gave_up", 1)
        state = made.again.state()
        assert (state["not_through"], state["errors"]) == (1, 1)
        assert state["last_error"] == "RuntimeError: the clock is gone"

    def test_an_error_in_one_last_try_does_not_stop_the_shutdown(self):
        """The stop after it gets its last run, and the shutdown goes
        on."""
        made = Made(fails=99, after_s=(30.0,))
        due = threading.Event()
        made.again._wait = lambda seconds: due.wait(10) and False
        made.again.owe(a_lease("one"), NOT_THROUGH, time.time())
        made.again.owe(a_lease("two"), NOT_THROUGH, time.time())
        assert until(lambda: len(made.again.state()["owed"]) == 2)
        real = made.again._a_try

        def a_try(item, *, last):
            if item.lease.client_id == "one":
                raise RuntimeError("nobody foresaw this")
            return real(item, last=last)

        made.again._a_try = a_try
        made.again.last_try()
        due.set()
        whys = {e["actor"]: e["why"]
                for e in made.said("watchdog.stop.ended")}
        assert whys == {"one": "shutdown", "two": "shutdown"}
        assert made.cell.runs == ["two"]
        state = made.again.state()
        assert state["owed"] == []
        assert state["last_error"] == "RuntimeError: nobody foresaw this"


# --------------------------------------------------------------------------
# What a further run sends again: the stop routine's part.

class TestWhichPartOfAStopIsLeft:
    """(the program's stop, the stops of motion) that a run did not get
    through, as its report names them. The safe outputs and the tools are
    of neither: they are in every run."""

    def test_nothing_of_a_run_that_went_through(self):
        assert stopping.halves_left({"ok": True, "failed": []}) == (
            False, False)

    def test_the_program(self):
        assert stopping.halves_left({"failed": ["ProgramStop"]}) == (
            True, False)

    @pytest.mark.parametrize("step", ["ImmStopJOG", "StopMotion", "runners"])
    def test_the_motion(self, step):
        assert stopping.halves_left({"failed": [step]}) == (False, True)

    def test_a_step_that_another_part_adds_to_a_stop_of_motion(
            self, monkeypatch):
        monkeypatch.setattr(stopping, "AFTER_STOP",
                            [("LeaveHandGuide", lambda driver: None)])
        assert stopping.halves_left({"failed": ["LeaveHandGuide"]}) == (
            False, True)

    def test_both(self):
        assert stopping.halves_left({
            "failed": ["ProgramStop", "StopMotion"]}) == (True, True)

    def test_neither_for_an_output_or_a_tool(self):
        assert stopping.halves_left({"failed": [
            "safe_outputs: gun", "safe_outputs_after_program_stop: gun",
            "safe_signals: vacuum", "SanderStop"]}) == (False, False)

    def test_the_routine_names_its_steps_so(self, monkeypatch):
        """What halves_left reads is what a run reports: a stop that the
        controller refuses altogether leaves both."""
        monkeypatch.setattr(stopping, "FIRST_ON_STOP", [])
        monkeypatch.setattr(stopping, "AFTER_STOP", [])

        class Refuses:
            def __getattr__(self, name):
                def refuse(*args, **kwargs):
                    raise OSError("no")
                return refuse

        out = stopping.safe_stop(Refuses(), ())
        assert {"ProgramStop", "ImmStopJOG", "StopMotion"} <= set(
            out["failed"])
        assert stopping.halves_left(out) == (True, True)


# --------------------------------------------------------------------------
# Who answers for the cell: the lease table's part.

class TestWhoAnswersForTheCell:
    """A try must not go into the work of a client that came after the
    one it is for. The lease table says who that is: whoever holds motion
    or program control, and whoever was given it in between, also when it
    gave it back. A program that such a client started and left running
    on purpose is its own."""

    @pytest.fixture
    def lock(self):
        return ControlLock()

    def test_nobody(self, lock):
        assert lock.in_charge(0.0) is None

    @pytest.mark.parametrize("domain", ["motion", "program"])
    def test_the_client_that_holds_it(self, lock, domain):
        lock.acquire("holder", [domain])
        assert lock.in_charge(time.time() + 60) == "holder"

    def test_not_a_client_that_holds_the_settings_only(self, lock):
        lock.acquire("setter", ["config"])
        assert lock.in_charge(0.0) is None

    def test_a_client_that_was_given_it_since_and_gave_it_back(self, lock):
        since = time.time()
        lease = lock.acquire("quick", ["program"])
        lock.release(lease.token)
        assert lock.holders() == {}
        assert lock.in_charge(since) == "quick"

    def test_not_a_client_that_had_it_before(self, lock):
        lease = lock.acquire("earlier", ["program"])
        lock.release(lease.token)
        assert lock.in_charge(lease.acquired_at + 0.001) is None

    def test_not_for_the_settings_given_since(self, lock):
        since = time.time()
        lock.release(lock.acquire("setter", ["config"]).token)
        assert lock.in_charge(since) is None

    def test_the_last_one_that_was_given_it(self, lock):
        since = time.time()
        lock.release(lock.acquire("one", ["motion"]).token)
        lock.release(lock.acquire("two", ["program"]).token)
        assert lock.in_charge(since) == "two"

    def test_a_lease_that_ran_out_is_not_in_charge_after_its_stop(self):
        """The lease the tries are for is out of the table by then, and
        was given before its own stop."""
        stops = []
        lock = ControlLock(on_lapse=lambda reason, lease: stops.append(lease))
        lease = lock.acquire("gone", ["motion", "program"])
        lease.expires_at = time.time() - 0.01
        lock.reap()
        assert stops == [lease]
        assert lock.in_charge(lease.expires_at, apart_from=lease) is None

    def test_a_lease_broken_on_one_domain_still_answers_on_the_other(
            self, lock):
        lease = lock.acquire("stuck", ["motion", "program"])
        assert lock.break_lock("motion") is lease
        assert lock.in_charge(time.time(), apart_from=lease) == "stuck"

    def test_the_lease_the_stop_is_for_is_no_client_that_came_after(
            self, lock):
        """Also when it was broken in the moment it was given, with a
        clock that says the same time twice."""
        lease = lock.acquire("stuck", ["program"])
        assert lock.break_lock("program") is lease
        assert lock.in_charge(lease.acquired_at) == "stuck"
        assert lock.in_charge(lease.acquired_at, apart_from=lease) is None

    def test_a_client_that_came_after_counts_apart_from_that_lease(
            self, lock):
        lease = lock.acquire("stuck", ["program"])
        lock.break_lock("program")
        lock.release(lock.acquire("next", ["program"]).token)
        assert lock.in_charge(lease.acquired_at, apart_from=lease) == "next"


# --------------------------------------------------------------------------
# Through the gateway, against the simulated controller.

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


#: This suite runs with writes that need no lease (tests/conftest.py), and
#: there nothing is tried again. These tests are about a gateway as it
#: ships.
AS_SHIPPED = {"safety.require_lease_for_writes": True}
QUICK = {**AS_SHIPPED, "safety.watchdog_stop_again_s": [0.2, 0.2, 0.2]}


@pytest.fixture
def gateway(fake):
    """A gateway that tries again after a fifth of a second, three times,
    with the watchdog's own thread ended: the watchdog looks when a test
    says so (`control.reap()`)."""
    with TestClient(a_gateway(fake, **QUICK)) as c:
        app_mod.control._leases.clear()
        app_mod.control.close()
        app_mod.control._thread.join(5)
        yield c
        app_mod.control._leases.clear()


def goes_away(client, fake, *, refused, domains=("motion", "program"),
              name="gone"):
    """A client takes control, its program runs, and its lease runs out
    with the watchdog not there yet. The controller refuses the next
    `refused` calls of ProgramStop."""
    fake.state.program_state = 2
    r = client.post("/api/v1/control", json={
        "client_id": name, "domains": list(domains), "ttl_s": 5})
    assert r.status_code == 201, r.text
    for lease in list(app_mod.control._leases.values()):
        lease.expires_at = time.time() - 0.01
    if refused:
        fake.fail_once("ProgramStop", times=refused)
    fake.calls.clear()
    fake.refused.clear()


def said(action):
    return [e for e in reversed(app_mod.audit.recent(500))
            if e["action"] == action]


def ended():
    return said("watchdog.stop.ended")


def program_stops(fake):
    """How often the controller was asked to stop the program: the calls
    it took and the ones it refused."""
    return ([call[0] for call in fake.calls].count("ProgramStop")
            + fake.refused.count("ProgramStop"))


class TestThroughTheGateway:
    def test_a_stop_that_was_refused_is_sent_again(self, gateway, fake):
        goes_away(gateway, fake, refused=1)
        app_mod.control.reap()
        assert fake.state.program_state == 2        # it runs on, for now
        assert until(ended)
        assert program_stops(fake) == 2
        assert fake.state.program_state == 1

    def test_the_record_tells_it_in_order(self, gateway, fake):
        goes_away(gateway, fake, refused=1)
        app_mod.control.reap()
        assert until(ended)
        (first,) = said("watchdog.stop")
        assert (first["actor"], first["ok"], first["again_in_s"]) == (
            "gone", False, 0.2)
        assert first["failed"] == ["ProgramStop"]
        (again,) = said("watchdog.stop.again")
        assert (again["actor"], again["attempt"], again["ok"],
                again["again_in_s"]) == ("gone", 2, True, None)
        assert again["results"]["ProgramStop"] == "ok"
        assert 0.2 <= again["after_s"] < 5
        (end,) = ended()
        assert (end["actor"], end["why"], end["attempts"]) == (
            "gone", "went_through", 2)
        assert first["seq"] < again["seq"] < end["seq"]

    def test_a_stop_that_went_through_is_as_it_was(self, gateway, fake):
        goes_away(gateway, fake, refused=0)
        app_mod.control.reap()
        (first,) = said("watchdog.stop")
        assert first["ok"] is True and "again_in_s" not in first
        time.sleep(0.5)
        assert program_stops(fake) == 1
        assert said("watchdog.stop.again") == [] and ended() == []
        state = gateway.get("/api/v1/system/health").json()["watchdog_stops"]
        assert (state["owed"], state["tries"]) == ([], 0)

    def test_one_that_is_never_taken_is_given_up(self, gateway, fake):
        goes_away(gateway, fake, refused=99)
        app_mod.control.reap()
        assert until(ended)
        assert program_stops(fake) == 4             # the first and three more
        assert fake.state.program_state == 2
        (end,) = ended()
        assert (end["why"], end["attempts"], end["ok"]) == (
            "gave_up", 4, False)
        assert [t["again_in_s"] for t in said("watchdog.stop.again")] == [
            0.2, 0.2, None]

    def test_health_says_so_until_a_client_takes_control(self, gateway, fake):
        goes_away(gateway, fake, refused=99)
        app_mod.control.reap()
        assert until(ended)
        health = gateway.get("/api/v1/system/health").json()
        state = health["watchdog_stops"]
        assert (state["not_through"], state["tries"]) == (1, 3)
        assert state["last_not_through"]["client_id"] == "gone"
        assert state["after_s"] == [0.2, 0.2, 0.2]
        warned = [w for w in health["warnings"] if "watchdog's stop" in w]
        assert len(warned) == 1
        assert "gone" in warned[0] and "ProgramStop" in warned[0]
        r = gateway.post("/api/v1/control", json={
            "client_id": "next", "domains": ["program"]})
        assert r.status_code == 201, r.text
        health = gateway.get("/api/v1/system/health").json()
        assert [w for w in health["warnings"] if "watchdog's stop" in w] == []
        assert health["watchdog_stops"]["not_through"] == 1

    def test_health_says_that_a_stop_is_being_tried_again(
            self, fake):
        with TestClient(a_gateway(fake, **AS_SHIPPED, **{
                "safety.watchdog_stop_again_s": [5.0]})) as client:
            app_mod.control._leases.clear()
            app_mod.control.close()
            app_mod.control._thread.join(5)
            goes_away(client, fake, refused=1)
            app_mod.control.reap()
            health = client.get("/api/v1/system/health").json()
            (owed,) = health["watchdog_stops"]["owed"]
            assert (owed["client_id"], owed["attempts"], owed["failed"]) == (
                "gone", 1, ["ProgramStop"])
            warned = [w for w in health["warnings"] if "watchdog's stop" in w]
            assert len(warned) == 1 and "tries it again" in warned[0]

    def test_the_metrics_count_it(self, gateway, fake):
        goes_away(gateway, fake, refused=99)
        app_mod.control.reap()
        assert until(ended)
        text = gateway.get("/api/v1/metrics").text
        assert "fws_watchdog_stop_tries_total 3" in text
        assert "fws_watchdog_stops_not_through_total 1" in text
        assert "fws_watchdog_stops_owed 0" in text

    def test_the_metrics_say_while_a_stop_is_owed(self, fake):
        with TestClient(a_gateway(fake, **AS_SHIPPED, **{
                "safety.watchdog_stop_again_s": [5.0]})) as client:
            app_mod.control._leases.clear()
            app_mod.control.close()
            app_mod.control._thread.join(5)
            goes_away(client, fake, refused=1)
            app_mod.control.reap()
            text = client.get("/api/v1/metrics").text
            assert "fws_watchdog_stops_owed 1" in text


class TestAClientThatCameAfter:
    """No try goes into the work of a client that took control after the
    one that went away."""

    def test_a_client_that_takes_control_ends_the_tries(self, gateway, fake):
        goes_away(gateway, fake, refused=99)
        app_mod.control.reap()
        r = gateway.post("/api/v1/control", json={
            "client_id": "next", "domains": ["motion", "program"]})
        assert r.status_code == 201, r.text
        assert until(ended)
        (end,) = ended()
        assert (end["why"], end["holder"], end["attempts"]) == (
            "held_again", "next", 1)
        time.sleep(0.5)
        assert program_stops(fake) == 1
        state = gateway.get("/api/v1/system/health").json()["watchdog_stops"]
        assert (state["handed_over"], state["not_through"]) == (1, 0)

    def test_also_one_that_gave_control_back_at_once(self, gateway, fake):
        """It may have started a program and left it running on purpose."""
        goes_away(gateway, fake, refused=99)
        app_mod.control.reap()
        r = gateway.post("/api/v1/control", json={
            "client_id": "quick", "domains": ["program"]})
        assert r.status_code == 201, r.text
        r = gateway.delete("/api/v1/control", headers={
            "X-FWS-Control-Token": r.json()["token"]})
        assert r.status_code == 204, r.text
        assert until(ended)
        (end,) = ended()
        assert (end["why"], end["holder"], end["attempts"]) == (
            "held_again", "quick", 1)
        time.sleep(0.5)
        assert program_stops(fake) == 1

    def test_a_client_whose_own_request_found_the_lease(self, gateway, fake):
        """Its request ran the stop that failed, and was given control
        after it."""
        goes_away(gateway, fake, refused=99)
        r = gateway.post("/api/v1/control", json={
            "client_id": "next", "domains": ["motion", "program"]})
        assert r.status_code == 201, r.text
        assert until(ended)
        (end,) = ended()
        assert (end["why"], end["holder"], end["attempts"]) == (
            "held_again", "next", 1)
        time.sleep(0.5)
        assert program_stops(fake) == 1

    def test_one_that_came_before_the_watchdog_looked(self, gateway, fake):
        """The lease held motion alone and had run out. Before the
        watchdog came to it, another client was given the program and gave
        it back. That client came after the lease, whenever the stop for
        the lease began."""
        goes_away(gateway, fake, refused=99, domains=("motion",))
        r = gateway.post("/api/v1/control", json={
            "client_id": "between", "domains": ["program"]})
        assert r.status_code == 201, r.text
        r = gateway.delete("/api/v1/control", headers={
            "X-FWS-Control-Token": r.json()["token"]})
        assert r.status_code == 204, r.text
        assert said("watchdog.stop") == []      # the lease is still there
        app_mod.control.reap()
        assert until(ended)
        (end,) = ended()
        assert (end["why"], end["holder"], end["attempts"]) == (
            "held_again", "between", 1)
        time.sleep(0.5)
        assert program_stops(fake) == 1

    def test_a_client_that_holds_the_settings_only_ends_nothing(
            self, gateway, fake):
        goes_away(gateway, fake, refused=1)
        app_mod.control.reap()
        r = gateway.post("/api/v1/control", json={
            "client_id": "setter", "domains": ["config"]})
        assert r.status_code == 201, r.text
        assert until(ended)
        assert ended()[0]["why"] == "went_through"
        assert program_stops(fake) == 2


class TestAFurtherRunSendsWhatIsLeft:
    """What went through is not sent again. Half a minute is long enough
    for a person to start something at the pendant, which the gateway
    does not see: a stop that stopped the program and the arm, and failed
    at a tool, must not stop that."""

    def _sent(self, fake):
        return [call[0] for call in fake.calls] + list(fake.refused)

    def test_the_programs_stop_alone(self, gateway, fake):
        goes_away(gateway, fake, refused=1)
        app_mod.control.reap()
        assert {"StopMotion", "ImmStopJOG"} <= set(self._sent(fake))
        fake.calls.clear()
        fake.refused.clear()
        assert until(ended)
        sent = self._sent(fake)
        assert "ProgramStop" in sent
        assert not {"StopMotion", "ImmStopJOG"} & set(sent)
        assert ended()[0]["why"] == "went_through"
        assert fake.state.program_state == 1

    def test_the_stops_of_motion_come_with_the_programs_stop(
            self, gateway, fake):
        """A stop of motion that cuts into a program's move leaves the
        interpreter half-stopped, so no run sends one without the
        program's stop before it: a program that was started at the
        pendant in the meantime is stopped first, through the
        interpreter."""
        goes_away(gateway, fake, refused=0)
        fake.fail_once("StopMotion", times=1)
        app_mod.control.reap()
        (first,) = said("watchdog.stop")
        assert first["failed"] == ["StopMotion"]
        assert fake.state.program_state == 1    # the program was stopped
        fake.calls.clear()
        fake.refused.clear()
        fake.state.program_state = 2            # one runs again
        assert until(ended)
        sent = self._sent(fake)
        assert {"ProgramStop", "ImmStopJOG", "StopMotion"} <= set(sent)
        assert sent.index("ProgramStop") < sent.index("StopMotion")
        assert fake.state.program_state == 1
        assert ended()[0]["why"] == "went_through"

    def test_neither_when_only_an_output_was_not_switched(self, fake):
        with TestClient(a_gateway(fake, **QUICK, **{"safety.safe_outputs": [
                {"kind": "digital", "index": 3, "safe_value": 0,
                 "name": "gun"}]})) as client:
            app_mod.control._leases.clear()
            app_mod.control.close()
            app_mod.control._thread.join(5)
            goes_away(client, fake, refused=0)
            fake.fail_once("SetDO", times=1)
            app_mod.control.reap()
            (first,) = said("watchdog.stop")
            assert first["failed"] == ["safe_outputs: gun"]
            assert fake.state.program_state == 1    # the program was stopped
            fake.calls.clear()
            fake.refused.clear()
            # A person starts a program at the pendant in the meantime.
            fake.state.program_state = 2
            assert until(ended)
            sent = self._sent(fake)
            assert "SetDO" in sent
            assert not {"ProgramStop", "StopMotion", "ImmStopJOG"} & set(sent)
            assert fake.state.program_state == 2    # it is left alone
            assert ended()[0]["why"] == "went_through"

    def test_what_a_run_is_asked_to_stop(self, gateway, monkeypatch):
        asked = []

        def safe_stop(driver, safe_outputs, abortables=None, *,
                      program=True, motion=True, signals=None):
            asked.append((program, motion))
            return {"results": {}, "failed": [], "ok": True}

        monkeypatch.setattr(app_mod, "safe_stop", safe_stop)
        both = a_lease()
        runner = a_lease("runner", ("program",))
        mover = a_lease("mover", ("motion",))
        for lease, before, stops in (
                # The watchdog's own run: what the lease was driving.
                (both, None, (True, True)),
                (runner, None, (True, False)),
                (mover, None, (True, True)),
                # After it, what the run before left of that.
                (both, {"left": (True, False)}, (True, False)),
                (both, {"left": (False, False)}, (False, False)),
                (both, {"left": (True, True)}, (True, True)),
                (runner, {"left": (True, False)}, (True, False)),
                (runner, {"left": (False, False)}, (False, False)),
                (mover, {"left": (True, False)}, (True, False)),
                # No stop of motion without the program's stop before it.
                (both, {"left": (False, True)}, (True, True)),
                (mover, {"left": (False, True)}, (True, True)),
                # Nothing of what the lease did not hold.
                (runner, {"left": (True, True)}, (True, False)),
                (runner, {"left": (False, True)}, (False, False)),
                # A run that raised says nothing of its steps. Not
                # knowing what is left is a reason to run all of it.
                (both, could_not_say(RuntimeError("x")), (True, True)),
                (runner, could_not_say(RuntimeError("x")), (True, False))):
            asked.clear()
            app_mod._watchdog_stop(lease, before)
            assert asked == [stops], (lease.domains, before)

    def test_a_run_says_what_it_left(self, gateway, monkeypatch):
        monkeypatch.setattr(app_mod, "safe_stop", lambda *a, **kw: {
            "results": {"ProgramStop": "error: refused"},
            "failed": ["ProgramStop"], "ok": False})
        assert app_mod._watchdog_stop(a_lease())["left"] == (True, False)

    def test_the_record_does_not_carry_that_note(self, gateway, fake):
        goes_away(gateway, fake, refused=1)
        app_mod.control.reap()
        assert until(ended)
        for entry in (said("watchdog.stop") + said("watchdog.stop.again")
                      + ended()):
            assert "left" not in entry


class TestAFirstRunThatRaised:
    """Neither part of the watchdog's stop raises. If one does all the
    same, nothing is known of that run, and that is a run that did not
    go through."""

    @pytest.fixture
    def raises_once(self, monkeypatch):
        real = app_mod.safe_stop
        asked = []

        def safe_stop(*args, **kwargs):
            asked.append((kwargs["program"], kwargs["motion"]))
            if len(asked) == 1:
                raise RuntimeError("nobody foresaw this")
            return real(*args, **kwargs)

        monkeypatch.setattr(app_mod, "safe_stop", safe_stop)
        return asked

    def test_it_is_in_the_trail_and_is_run_again(
            self, gateway, fake, raises_once):
        goes_away(gateway, fake, refused=0)
        app_mod.control.reap()
        (first,) = said("watchdog.stop")
        assert first["ok"] is False
        assert first["failed"] == ["error: RuntimeError: nobody foresaw this"]
        assert first["results"] == {}
        assert first["again_in_s"] == 0.2
        assert until(ended)
        assert ended()[0]["why"] == "went_through"
        assert ended()[0]["attempts"] == 2
        assert fake.state.program_state == 1
        # What that run did is not known, so the next one is all of it.
        assert raises_once == [(True, True), (True, True)]

    def test_the_watchdog_counts_the_error_as_before(
            self, gateway, fake, raises_once):
        errors = app_mod.control.watchdog()["lapse_callback_errors"]
        goes_away(gateway, fake, refused=0)
        app_mod.control.reap()
        state = app_mod.control.watchdog()
        assert state["lapse_callback_errors"] == errors + 1
        assert state["last_lapse_callback_error"] == (
            "RuntimeError: nobody foresaw this")
        assert until(ended)


class TestARecordThatCannotBeWritten:
    """The audit trail is a file, and a disk can be full."""

    def test_the_stop_is_owed_its_further_runs_all_the_same(
            self, gateway, fake, monkeypatch):
        real = app_mod.audit.record

        def record(action, **fields):
            if action == "watchdog.stop":
                raise OSError("disk full")
            return real(action, **fields)

        monkeypatch.setattr(app_mod.audit, "record", record)
        goes_away(gateway, fake, refused=1)
        app_mod.control.reap()
        assert until(ended)
        assert ended()[0]["why"] == "went_through"
        assert program_stops(fake) == 2
        assert fake.state.program_state == 1


class TestALeaseBrokenByAnAdministrator:
    def test_its_stop_is_tried_again_too(self, gateway, fake):
        goes_away(gateway, fake, refused=1, domains=("program",),
                  name="stuck")
        for lease in list(app_mod.control._leases.values()):
            lease.expires_at = time.time() + 30     # held, not run out
        r = gateway.delete("/api/v1/control/program")
        assert r.status_code == 200, r.text
        assert until(ended)
        (first,) = said("watchdog.stop")
        assert (first["reason"], first["ok"]) == (
            "lease broken by an administrator", False)
        assert ended()[0]["why"] == "went_through"
        assert program_stops(fake) == 2

    def test_not_while_that_client_holds_its_other_domain(self, gateway, fake):
        goes_away(gateway, fake, refused=99, name="stuck")
        for lease in list(app_mod.control._leases.values()):
            lease.expires_at = time.time() + 30
        r = gateway.delete("/api/v1/control/motion")
        assert r.status_code == 200, r.text
        assert until(ended)
        (end,) = ended()
        assert (end["why"], end["holder"]) == ("held_again", "stuck")
        assert program_stops(fake) == 1


class TestTheGatewayGoesAway:
    def _shut_down_while_a_stop_is_owed(self, fake, refused):
        with TestClient(a_gateway(fake, **AS_SHIPPED, **{
                "safety.watchdog_stop_again_s": [30.0]})) as client:
            app_mod.control._leases.clear()
            app_mod.control.close()
            app_mod.control._thread.join(5)
            goes_away(client, fake, refused=refused)
            app_mod.control.reap()
            assert program_stops(fake) == 1
            started = time.monotonic()
        return time.monotonic() - started

    def test_the_stop_is_tried_once_more_on_the_way_out(self, fake):
        took = self._shut_down_while_a_stop_is_owed(fake, refused=1)
        assert took < 10                    # it did not wait the 30 s out
        assert program_stops(fake) == 2
        assert fake.state.program_state == 1
        (end,) = ended()
        assert (end["why"], end["attempts"]) == ("went_through", 2)

    def test_and_the_record_says_when_that_failed_too(self, fake):
        self._shut_down_while_a_stop_is_owed(fake, refused=99)
        assert program_stops(fake) == 2
        (end,) = ended()
        assert (end["why"], end["attempts"], end["ok"]) == (
            "shutdown", 2, False)

    def test_a_lease_that_the_last_look_finds_gets_both(self, fake):
        """Its stop is the watchdog's last look, and the try after it is
        the last one there can be."""
        with TestClient(a_gateway(fake, **QUICK)) as client:
            app_mod.control._leases.clear()
            app_mod.control.close()
            app_mod.control._thread.join(5)
            goes_away(client, fake, refused=1)
        assert program_stops(fake) == 2
        assert ended()[0]["why"] == "went_through"

    def test_an_error_in_that_last_run_does_not_stop_the_shutdown(
            self, fake, monkeypatch):
        """What comes after it is the stop for a client that is still
        there."""
        with TestClient(a_gateway(fake, **AS_SHIPPED)) as client:
            fake.state.program_state = 2
            r = client.post("/api/v1/control", json={
                "client_id": "there", "domains": ["motion", "program"]})
            assert r.status_code == 201, r.text

            def last_try(*args, **kwargs):
                raise RuntimeError("nobody foresaw this")

            monkeypatch.setattr(app_mod.stop_again, "last_try", last_try)
            fake.calls.clear()
        assert "ProgramStop" in [call[0] for call in fake.calls]
        assert fake.state.program_state == 1


class TestTheSetting:
    def test_with_no_waits_nothing_is_tried_again(self, fake):
        with TestClient(a_gateway(fake, **AS_SHIPPED, **{
                "safety.watchdog_stop_again_s": []})) as client:
            app_mod.control._leases.clear()
            app_mod.control.close()
            app_mod.control._thread.join(5)
            goes_away(client, fake, refused=99)
            app_mod.control.reap()
            (first,) = said("watchdog.stop")
            assert first["again_in_s"] is None
            (end,) = ended()
            assert (end["why"], end["attempts"]) == ("not_tried", 1)
            time.sleep(0.3)
            assert program_stops(fake) == 1
            health = client.get("/api/v1/system/health").json()
            assert health["watchdog_stops"]["after_s"] == []
            assert health["watchdog_stops"]["not_through"] == 1

    @pytest.mark.parametrize("how", [
        {"safety.require_lease_for_writes": False},
        {"features.full_access": True},
    ])
    def test_nor_where_a_write_needs_no_lease(self, fake, how):
        """There a client can start a program with no lease, and the
        gateway cannot tell that somebody answers for the cell again."""
        with TestClient(a_gateway(fake, **{**QUICK, **how})) as client:
            app_mod.control._leases.clear()
            app_mod.control.close()
            app_mod.control._thread.join(5)
            goes_away(client, fake, refused=99)
            app_mod.control.reap()
            assert ended()[0]["why"] == "not_tried"
            time.sleep(0.5)
            assert program_stops(fake) == 1
            health = client.get("/api/v1/system/health").json()
            assert health["watchdog_stops"]["after_s"] == []

    def test_the_default(self):
        assert config_mod.load().safety.watchdog_stop_again_s == (
            1.0, 2.0, 4.0, 8.0, 15.0) == DEFAULT_AFTER_S

    @pytest.mark.parametrize("waits", [
        [0.1],                      # a storm of stops
        [61.0],                     # a stop long after anyone remembers why
        [1.0] * 11,
        [float("nan")],
        [-1.0],
        ["soon"],
    ])
    def test_it_refuses_what_makes_no_sense(self, waits):
        with pytest.raises(ValidationError):
            config_mod.load(**{"safety.watchdog_stop_again_s": waits})


class TestTheRunRecords:
    """The store of what was commanded takes the rows of a command that
    can change what moves, with the pose at that moment."""

    def test_a_further_try_is_such_a_command(self):
        assert records.is_motion("watchdog.stop.again")

    def test_and_is_found_with_the_watchdogs_stop(self, tmp_path):
        store = records.RecordStore(tmp_path / "records.db")
        try:
            for action in ("watchdog.stop", "watchdog.stop.again",
                           "watchdog.stop.ended", "control.acquire"):
                store.on_bus_event({"kind": "audit." + action,
                                    "ts": time.time(), "actor": "gone"})
            store.flush()
            assert [e["kind"] for e in store.events(motion=True)] == [
                "watchdog.stop", "watchdog.stop.again",
                "watchdog.stop.ended"]
        finally:
            store.close()


class TestItIsWrittenDown:
    def _text(self, name):
        return (ROOT / name).read_text(encoding="utf-8")

    def test_the_setting_is_in_the_example_file(self):
        assert "# watchdog_stop_again_s = [1, 2, 4, 8, 15]" in self._text(
            "fws.toml.example")

    @pytest.mark.parametrize("word", [
        "watchdog_stop_again_s", "watchdog.stop.again", "watchdog.stop.ended",
        "went_through", "held_again", "gave_up", "not_tried", "shutdown",
        "watchdog_stops",
    ])
    def test_the_docs_name_it(self, word):
        assert word in self._section()

    def _section(self):
        """The part of the page that is about this."""
        page = self._text("docs/control-and-safety.md")
        return page.split(
            "### When the watchdog's stop does not go through", 1)[1].split(
                "\n### ", 1)[0]

    def test_the_docs_say_what_a_further_run_sends(self):
        section = " ".join(self._section().split())
        assert ("A further run sends again what the run before it left"
                in section)
        assert "pendant" in section
        assert ("never sent without the program's stop before it"
                in section)

    def test_the_docs_say_what_becomes_of_a_run_that_raised(self):
        section = " ".join(self._section().split())
        assert "the whole routine for what the lease held" in section

    @pytest.mark.parametrize("word", [
        "watchdog.stop.again", "watchdog.stop.ended", "watchdog_stops",
        "fws_watchdog_stop_tries_total",
        "fws_watchdog_stops_not_through_total", "fws_watchdog_stops_owed",
    ])
    def test_the_page_on_events_and_health_names_it(self, word):
        assert word in self._text("docs/events-and-observability.md")

    def test_a_command_is_still_sent_once(self):
        """The page that says so names the one thing that is run again."""
        text = self._text("docs/control-and-safety.md")
        section = text.split("## A command is sent once", 1)[1].split(
            "\n## ", 1)[0]
        assert "watchdog_stop_again_s" in section

    def test_the_changelog_has_it(self):
        unreleased = " ".join(
            self._text("CHANGELOG.md").split("## [", 2)[1].split())
        assert "watchdog_stop_again_s" in unreleased
        assert "what the run before it left" in unreleased
        assert "pendant" in unreleased
