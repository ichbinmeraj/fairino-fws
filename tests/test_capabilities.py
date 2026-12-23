"""Capability probing, and the difference between "no" and "no answer"."""
from __future__ import annotations

import threading
import time

import pytest

from fws import capabilities as caps_mod
from fws.capabilities import ABSENT, AVAILABLE, UNKNOWN, Capabilities
from fws.driver import ControllerFault, RobotError, TransportError, Unreadable

# A real entry, so require()'s re-probe can find it in PROBES.
FEATURE, METHOD = "payload.cog", "GetTargetPayloadCog"


class StubDriver:
    """Answers however the test needs, and counts the asking."""

    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.calls: list[str] = []

    def _call(self, method, *args, **kw):
        self.calls.append(method)
        b = self.behaviour
        if callable(b):
            b = b(method, len(self.calls))
        if isinstance(b, BaseException):
            raise b
        return b


def _caps(behaviour):
    return Capabilities(StubDriver(behaviour))


class StubDriverWithFault(StubDriver):
    """Like StubDriver, but also answers error_code() as the real driver does,
    so the probe can tell whether the controller is faulted."""

    def __init__(self, behaviour, fault=(0, 0)):
        super().__init__(behaviour)
        self.fault = fault

    def error_code(self):
        return self.fault


class TestTheThreeStates:
    def test_a_controller_fault_is_ABSENT(self):
        """A controller fault (-506) is recorded as ABSENT."""
        c = _caps(ControllerFault("GetX: fault -506: no such method", -506))
        c.probe()
        assert c.state(FEATURE) == ABSENT

    def test_a_transport_error_is_UNKNOWN_not_ABSENT(self):
        """A transport error is UNKNOWN, not ABSENT."""
        c = _caps(TransportError("GetX: transport error: timed out"))
        c.probe()
        assert c.state(FEATURE) == UNKNOWN, (
            "a dropped packet must never be recorded as a missing feature")
        assert "could not ask" in c._map[FEATURE].detail

    def test_an_error_code_in_a_normal_reply_is_ABSENT(self):
        c = _caps([-506, 0, 0])
        c.probe()
        assert c.state(FEATURE) == ABSENT
        assert "-506" in c._map[FEATURE].detail

    def test_a_zero_code_is_AVAILABLE(self):
        c = _caps([0, 1.0, 2.0])
        c.probe()
        assert c.state(FEATURE) == AVAILABLE

    def test_an_unprobed_feature_is_UNKNOWN_not_ABSENT(self):
        assert _caps([0]).state("payload.cog") == UNKNOWN


class TestProbingDuringAFaultDoesNotInventAbsence:
    """error 14 is the controller's faulted-state answer for many getters
    (I/O, payload, frame-number, position), not proof the firmware lacks them:
    the identical call succeeds once the fault clears. A probe that runs while
    the controller is faulted must therefore NOT cache those as ABSENT, or it
    would tell the operator their firmware is too old when it is merely
    faulted -- exactly the false "17 absent" we saw on a live FR5."""

    def test_error_code_while_faulted_is_UNKNOWN_not_ABSENT(self):
        c = Capabilities(StubDriverWithFault([14, 0.0], fault=(1, 22)))
        c.probe()
        assert c.state(FEATURE) == UNKNOWN
        assert "faulted" in c._map[FEATURE].detail

    def test_the_same_error_code_while_healthy_is_ABSENT(self):
        """With no fault, a non-zero code is a real 'no' from the firmware."""
        c = Capabilities(StubDriverWithFault([14, 0.0], fault=(0, 0)))
        c.probe()
        assert c.state(FEATURE) == ABSENT

    def test_a_missing_method_stays_ABSENT_even_while_faulted(self):
        """A method that truly does not exist faults with -506 (an exception),
        not an error code -- that is real absence and holds regardless of
        fault state."""
        c = Capabilities(StubDriverWithFault(
            ControllerFault("GetX: fault -506: no such method", -506),
            fault=(1, 22)))
        c.probe()
        assert c.state(FEATURE) == ABSENT

    def test_require_during_a_fault_never_blames_the_firmware(self):
        c = Capabilities(StubDriverWithFault([14, 0.0], fault=(1, 22)))
        c.probe()
        with pytest.raises(RobotError) as e:
            c.require(FEATURE)
        msg = str(e.value)
        assert "later-firmware" not in msg
        assert "refresh" in msg

    def test_a_driver_with_no_fault_read_falls_back_to_ABSENT(self):
        """A driver with no error_code() at all (the stubs of this file):
        classification falls back to the plain error-code rule. One that
        has it and could not read it is the class below."""
        c = _caps([14, 0.0])          # StubDriver has no error_code()
        c.probe()
        assert c.state(FEATURE) == ABSENT


NO_ANSWER = TransportError("GetX: transport error: timed out")


# The ways a fault read can end without saying whether there is a fault.
COULD_NOT_READ = {
    "no answer": NO_ANSWER,
    "an answer that cannot be read": Unreadable(
        "GetRobotErrorCode: the answer could not be read", "cut short"),
    "an error code": RobotError("GetRobotErrorCode: error 14"),
    "an answer of another shape": ValueError("too many values to unpack"),
}


class FaultReadFails(StubDriver):
    """A driver whose fault read ends the way the test says, and is
    counted. `error` None: it is read, and there is no fault."""

    def __init__(self, behaviour, error):
        super().__init__(behaviour)
        self.error = error
        self.fault_reads = 0

    def error_code(self):
        self.fault_reads += 1
        if self.error is not None:
            raise self.error
        return (0, 0)


class TestAFaultStateNobodyCouldRead:
    """It may be a fault. A getter that answers a non-zero code is then
    UNKNOWN and never ABSENT: ABSENT is not asked again, and require()
    tells the operator that the firmware lacks the feature.

    The start-up sweep asks with the short background timeout, so its one
    fault read fails whenever the controller takes longer than that to
    answer it. On the simulator, faulted, with every answer held back for
    1.22 s from that read on, frames.flange_pose came out ABSENT
    (23 Dec 2026)."""

    @pytest.mark.parametrize("error", list(COULD_NOT_READ.values()),
                             ids=list(COULD_NOT_READ))
    def test_a_code_is_UNKNOWN_not_ABSENT(self, error):
        c = Capabilities(FaultReadFails([14, 0.0], error))
        c.probe()
        assert c.state(FEATURE) == UNKNOWN
        assert "could not be read" in c._map[FEATURE].detail
        assert "14" in c._map[FEATURE].detail

    def test_the_code_for_no_such_command_is_UNKNOWN_too(self):
        """-506 as a code in an ordinary reply is no exception: under a
        fault a code says nothing about the firmware, and this state may be
        one."""
        c = Capabilities(FaultReadFails([-506, 0, 0], NO_ANSWER))
        c.probe()
        assert c.state(FEATURE) == UNKNOWN
        assert "-506" in c._map[FEATURE].detail

    def test_a_missing_method_stays_ABSENT(self):
        """Refused as an XML-RPC fault: the method does not exist, whatever
        the fault state (as while faulted, above)."""
        c = Capabilities(FaultReadFails(
            ControllerFault("GetX: fault -506: no such method", -506),
            NO_ANSWER))
        c.probe()
        assert c.state(FEATURE) == ABSENT

    def test_a_zero_code_is_AVAILABLE_all_the_same(self):
        c = Capabilities(FaultReadFails([0, 1.0], NO_ANSWER))
        c.probe()
        assert c.state(FEATURE) == AVAILABLE

    def test_require_does_not_blame_the_firmware(self):
        c = Capabilities(FaultReadFails([14, 0.0], NO_ANSWER))
        c.probe()
        with pytest.raises(RobotError) as e:
            c.require(FEATURE)
        msg = str(e.value)
        assert "later-firmware" not in msg
        assert "refresh" in msg

    def test_it_is_settled_once_the_fault_state_can_be_read(self):
        """require() asks again. With the fault state read and no fault,
        the code is the firmware's no after all."""
        d = FaultReadFails([14, 0.0], NO_ANSWER)
        c = Capabilities(d)
        c.probe()
        d.error = None
        with pytest.raises(RobotError) as e:
            c.require(FEATURE)
        assert c.state(FEATURE) == ABSENT
        assert "later-firmware" in str(e.value)

    def test_asked_again_without_it_a_code_is_still_UNKNOWN(self):
        """Asking one feature again reads the fault state itself when a
        code comes back (require, has). The same rule holds there."""
        d = FaultReadFails(NO_ANSWER, None)
        c = Capabilities(d)
        c.probe()
        assert c.state(FEATURE) == UNKNOWN
        d.behaviour, d.error = [14, 0.0], NO_ANSWER
        with pytest.raises(RobotError) as e:
            c.require(FEATURE)
        assert c.state(FEATURE) == UNKNOWN
        assert "later-firmware" not in str(e.value)

    def test_the_sweep_reads_it_once_all_the_same(self):
        """Not again for every code that comes back: each such read would
        hold the link as long as the first."""
        d = FaultReadFails([14, 0.0], NO_ANSWER)
        Capabilities(d).probe()
        assert d.fault_reads == 1


class TestUnrecognisedRepliesAreNotSuccess:
    """An unrecognised reply shape is UNKNOWN, not AVAILABLE."""

    @pytest.mark.parametrize("reply", [None, [], "unexpected", {"a": 1}])
    def test_an_unexpected_shape_is_UNKNOWN(self, reply):
        c = _caps(reply)
        c.probe()
        assert c.state(FEATURE) == UNKNOWN, (
            f"{reply!r} read as AVAILABLE under the old boolean test")
        assert "unrecognised reply" in c._map[FEATURE].detail

    def test_a_bare_zero_is_still_AVAILABLE(self):
        """Some getters answer with a bare int. That must keep working."""
        c = _caps(0)
        c.probe()
        assert c.state(FEATURE) == AVAILABLE


class TestRequireSaysWhichKindOfNo:
    def test_ABSENT_blames_the_firmware_because_that_is_true(self):
        c = _caps(ControllerFault("GetX: fault -506: nope", -506))
        c.probe()
        with pytest.raises(RobotError) as e:
            c.require(FEATURE)
        assert "does not support" in str(e.value)
        assert "later-firmware" in str(e.value)

    def test_UNKNOWN_never_blames_the_firmware(self):
        """UNKNOWN never blames the firmware."""
        c = _caps(TransportError("GetX: transport error: timed out"))
        c.probe()
        with pytest.raises(RobotError) as e:
            c.require(FEATURE)
        msg = str(e.value)
        assert "does not know whether" in msg
        assert "NOT evidence the feature is missing" in msg
        assert "later-firmware" not in msg, (
            "a network fault must never be reported as a firmware limitation")
        assert "refresh" in msg, "and it must say how to find out"

    def test_UNKNOWN_re_asks_and_succeeds_if_the_link_recovered(self):
        """UNKNOWN re-asks and succeeds if the link recovered."""
        # Key on the METHOD, not the call index: probe() walks all 32
        # entries, so counting calls does not isolate one feature.
        down = {"v": True}

        def flaky(method, n):
            if method == METHOD and down["v"]:
                return TransportError("timed out")
            return [0, 1.0]

        c = _caps(flaky)
        c.probe()
        assert c.state(FEATURE) == UNKNOWN
        down["v"] = False                       # the link comes back
        c.require(FEATURE)                      # must not raise
        assert c.state(FEATURE) == AVAILABLE, "and the answer is remembered"

    def test_ABSENT_is_not_re_asked(self):
        """ABSENT is not re-asked."""
        c = _caps(ControllerFault("GetX: fault -506: nope", -506))
        c.probe()
        before = len(c.driver.calls)
        for _ in range(3):
            with pytest.raises(RobotError):
                c.require(FEATURE)
        assert len(c.driver.calls) == before

    def test_a_feature_that_is_not_probed_at_all_says_so(self):
        c = _caps([0])
        with pytest.raises(RobotError) as e:
            c.require("not.a.real.feature")
        assert "not a probed capability" in str(e.value)


class TestReporting:
    def test_the_summary_separates_absent_from_unknown(self):
        c = _caps(lambda method, n: ([0] if n % 3 == 0
                                     else ControllerFault("f", -506)
                                     if n % 3 == 1 else TransportError("t")))
        c.probe()
        d = c.as_dict()
        assert d["absent"] > 0 and d["unknown"] > 0
        assert d["available"] + d["absent"] + d["unknown"] == d["total"]
        assert d["unavailable"] == d["absent"] + d["unknown"], (
            "the legacy field is kept, but it is the one that summed two "
            "different things and hid the bug")

    def test_every_entry_carries_its_state_not_just_a_boolean(self):
        c = _caps(TransportError("t"))
        c.probe()
        entry = c.as_dict()["groups"]["payload"]["cog"]
        assert entry["state"] == UNKNOWN
        assert entry["available"] is False, (
            "`available` stays False for UNKNOWN -- right for 'may I use "
            "this', which is why `state` exists for the other question")

    def test_the_states_are_explained_in_the_payload(self):
        d = _caps([0]).as_dict()
        assert "NOT evidence" in d["states"][UNKNOWN]
        assert "fact about this firmware" in d["states"][ABSENT]


class TestHasIsHonestlyNamed:
    def test_has_is_false_for_unknown_and_that_is_documented(self):
        c = _caps(TransportError("t"))
        c.probe()
        assert c.has(FEATURE) is False
        assert "UNKNOWN reads False" in Capabilities.has.__doc__

    def test_the_module_exposes_the_three_constants(self):
        assert {caps_mod.AVAILABLE, caps_mod.ABSENT, caps_mod.UNKNOWN} == {
            "available", "absent", "unknown"}


class TestUnknownIsRetriedLazily:
    """A probe that ran while the RPC channel was down must not blank a
    feature for the whole session (the startup sweep once timed out on 29 of
    32 features and /robot/state lost its program field for hours)."""

    def test_has_reprobes_an_unknown_verdict(self):
        seen: dict[str, int] = {}

        def behaviour(method, n):
            seen[method] = seen.get(method, 0) + 1
            if method == METHOD and seen[method] == 1:
                return TransportError("down")     # only this feature, only once
            return [0, 1.0, 2.0]
        c = _caps(behaviour)
        c.probe()
        assert c.state(FEATURE) == UNKNOWN
        assert c.has(FEATURE) is True          # re-probed on demand
        assert c.state(FEATURE) == AVAILABLE

    def test_reprobe_is_rate_limited(self):
        c = _caps(TransportError("still down"))
        c.probe()
        before = len(c.driver.calls)
        assert c.has(FEATURE) is False          # one re-probe
        assert len(c.driver.calls) == before + 1
        assert c.has(FEATURE) is False          # inside the interval: no call
        assert len(c.driver.calls) == before + 1

    def test_absent_is_not_reprobed(self):
        c = _caps(ControllerFault("GetX: fault -506: method not defined", -506))
        c.probe()
        assert c.state(FEATURE) == ABSENT
        before = len(c.driver.calls)
        assert c.has(FEATURE) is False
        assert len(c.driver.calls) == before


class _Clock:
    """A module's `time` with a monotonic clock the test sets. Everything
    else is the real `time`."""

    def __init__(self, now):
        self.now = now

    def monotonic(self):
        return self.now

    def __getattr__(self, name):
        return getattr(time, name)


FAULT_READ = "the fault read"


class Timed(StubDriver):
    """Every call takes the time the test says, on the test's clock.
    `script(what, n)` gives the seconds and the outcome of the n-th call;
    `what` is the method, or FAULT_READ for error_code(). `calls` lists
    both."""

    def __init__(self, clock, script):
        super().__init__(None)
        self.clock = clock
        self.script = script

    def _take(self, what):
        self.calls.append(what)
        took, outcome = self.script(what, len(self.calls))
        self.clock.now += took
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def _call(self, method, *args, **kw):
        return self._take(method)

    def error_code(self):
        return self._take(FAULT_READ)


def _answer(what):
    """What a healthy controller says to it."""
    return (0, 0) if what == FAULT_READ else [0, 1.0]


# The calls of a whole sweep, in their order.
WHOLE = (FAULT_READ, *(m for _, m, _ in caps_mod.PROBES))

# What counts as an answer to a probe.
ANSWERS = {
    "a value": [0, 1.0],
    "an error code": [14, 0.0],
    "no such method": ControllerFault(
        "GetX: fault -506: no such method", -506),
    "an answer that cannot be read": Unreadable(
        "GetX: the answer could not be read", "cut short"),
}


class TestASweepEndsItselfWhenNothingAnswers:
    """A sweep is 33 calls in a row on the one controller link: the fault
    read and the 32 probes. Once its calls have gone unanswered in a row
    for capabilities.SWEEP_GIVES_UP_AFTER_S, from the start of the first
    that failed to the end of the latest, it asks no more. What it did not
    ask is UNKNOWN and is asked when it is needed, like any UNKNOWN.

    Until 23 Dec 2026 the driver ended such a sweep: three failed calls
    and it took the controller for unreachable, so the rest were not
    attempted. The start-up sweep now asks with the short background
    timeout, and a call that fails with that one is not counted. Nothing
    ended it: behind a controller that took no connects it made all 33
    calls, 0.8 s each, and in its 26.5 s the fault poller, which skips a
    tick when the link is busy, got one turn (the simulator)."""

    @pytest.fixture
    def clock(self, monkeypatch):
        clock = _Clock(1000.0)
        monkeypatch.setattr(caps_mod, "time", clock)
        return clock

    @staticmethod
    def _sweep(clock, script):
        """The sweep's result. What it asked is in `.driver.calls`."""
        c = Capabilities(Timed(clock, script))
        c.probe()
        return c

    @staticmethod
    def _asked(c, upto=None):
        assert c.driver.calls == list(WHOLE[:upto])

    def test_a_whole_sweep_is_the_fault_read_and_every_probe(self, clock):
        c = self._sweep(clock, lambda what, n: (0.005, _answer(what)))
        self._asked(c)

    def test_behind_a_controller_that_takes_no_connects_it_makes_two_calls(
            self, clock):
        """0.8 s each with the short timeout (two connects of 0.4 s): the
        fault read, one probe, and 1.6 s have passed."""
        c = self._sweep(clock, lambda what, n: (0.8, NO_ANSWER))
        self._asked(c, upto=2)

    def test_it_outlasts_a_gap_of_1_2_seconds(self, clock):
        """Three calls in a row that wait 0.4 s in vain, and the fourth is
        answered: the FR20's stall of about 1.22 s (16 Dec 2026, not
        understood yet), met with the short timeout. The sweep goes on,
        and only those three are UNKNOWN."""
        def script(what, n):
            if n in (6, 7, 8):
                return 0.4, NO_ANSWER
            return 0.005, _answer(what)
        c = self._sweep(clock, script)
        self._asked(c)
        unknown = [f for f, _, _ in caps_mod.PROBES if c.state(f) == UNKNOWN]
        assert unknown == [f for f, _, _ in caps_mod.PROBES[4:7]]

    @pytest.mark.parametrize("third, upto", [(0.5, 4), (0.49, None)])
    def test_one_and_a_half_seconds_is_the_limit(self, clock, third, upto):
        """Three probes in a row unanswered: for 1.5 s the sweep ends, for
        1.49 s it goes on."""
        took = {2: 0.5, 3: 0.5, 4: third}

        def script(what, n):
            if n in took:
                return took[n], NO_ANSWER
            return 0.0, _answer(what)
        c = self._sweep(clock, script)
        self._asked(c, upto=upto)

    def test_it_counts_from_the_first_call_that_failed(self, clock):
        """A fault read that was answered is no part of the run: two
        probes of 0.8 s follow."""
        def script(what, n):
            if what == FAULT_READ:
                return 0.3, _answer(what)
            return 0.8, NO_ANSWER
        c = self._sweep(clock, script)
        self._asked(c, upto=3)

    def test_the_fault_read_is_one_of_its_calls(self, clock):
        """Unanswered for 0.8 s, and then everything answers: no run of
        1.5 s, and nothing is left out."""
        def script(what, n):
            if what == FAULT_READ:
                return 0.8, NO_ANSWER
            return 0.005, _answer(what)
        c = self._sweep(clock, script)
        self._asked(c)

    @pytest.mark.parametrize("answer", list(ANSWERS.values()),
                             ids=list(ANSWERS))
    def test_any_answer_ends_the_run_of_failures(self, clock, answer):
        """Every other probe waits 0.8 s in vain and the one after it is
        answered: never 1.5 s in a row, however long that goes on."""
        def script(what, n):
            if what == FAULT_READ:
                return 0.0, _answer(what)
            return (0.8, NO_ANSWER) if n % 2 == 0 else (0.0, answer)
        c = self._sweep(clock, script)
        self._asked(c)

    def test_a_fault_read_answered_unreadably_is_an_answer_too(self, clock):
        def script(what, n):
            if what == FAULT_READ:
                return 0.8, ANSWERS["an answer that cannot be read"]
            return 0.8, NO_ANSWER
        c = self._sweep(clock, script)
        self._asked(c, upto=3)

    def test_a_probe_FWS_did_not_send_leaves_the_run_as_it_is(self, clock):
        """It is no answer, so it does not end the run: the probes before
        and after it wait 0.8 s in vain and the sweep ends there. And it is
        no call that went unanswered, however long it took to refuse: after
        an answered fault read, one alone ends nothing."""
        not_sent = RobotError("GetX: refused")

        def between(what, n):
            if what == FAULT_READ:
                return 0.0, _answer(what)
            return (0.0, not_sent) if n == 3 else (0.8, NO_ANSWER)
        self._asked(self._sweep(clock, between), upto=4)

        def alone(what, n):
            return (2.0, not_sent) if n == 2 else (0.0, _answer(what))
        self._asked(self._sweep(clock, alone))

    def test_the_run_is_from_its_first_start_to_its_latest_end(self, clock):
        """Not the failed calls' own time added up. Two that wait 0.5 s in
        vain with 0.6 s between them, in which nothing was answered, are
        1.6 s without an answer."""
        def script(what, n):
            if what == FAULT_READ:
                return 0.0, _answer(what)
            if n == 3:
                return 0.6, RobotError("GetX: refused")
            return 0.5, NO_ANSWER
        self._asked(self._sweep(clock, script), upto=4)

    def test_a_slow_answer_is_an_answer(self, clock):
        """It is time without an answer that counts. A controller that
        takes a second for each of its answers is asked everything."""
        c = self._sweep(clock, lambda what, n: (1.0, _answer(what)))
        self._asked(c)

    def test_with_the_full_timeout_one_failed_call_is_enough(self, clock):
        """A sweep a person asked for (POST /capabilities/refresh) waits 2 s
        for the first call behind a controller that takes no connects."""
        c = self._sweep(clock, lambda what, n: (2.0, NO_ANSWER))
        self._asked(c, upto=1)

    def test_what_it_did_not_ask_is_UNKNOWN_and_says_so(self, clock):
        c = self._sweep(clock, lambda what, n: (0.8, NO_ANSWER))
        first, *rest = [c._map[f] for f, _, _ in caps_mod.PROBES]
        assert first.state == UNKNOWN and first.detail.startswith(
            "could not ask")
        assert len(rest) == 31
        for cap in rest:
            assert cap.state == UNKNOWN
            assert cap.detail == (
                "not asked: the controller had not answered for 1.6 s")
        assert c.as_dict()["unknown"] == 32
        assert c.probed_at is not None

    def test_what_it_did_not_ask_is_asked_when_it_is_needed(self, clock):
        c = self._sweep(clock, lambda what, n: (0.8, NO_ANSWER))
        c.driver.script = lambda what, n: (0.005, _answer(what))
        c.require(FEATURE)
        assert c.state(FEATURE) == AVAILABLE
        assert c.has("program.state") is True
        assert c.driver.calls[2:] == [METHOD, "GetProgramState"]

    def test_the_next_sweep_starts_anew(self, clock):
        """What one sweep met is not held against the next."""
        c = self._sweep(clock, lambda what, n: (0.8, NO_ANSWER))
        del c.driver.calls[:]
        c.driver.script = lambda what, n: (0.005, _answer(what))
        c.probe()
        self._asked(c)
        assert c.as_dict()["unknown"] == 0


class CountingFaultReads(StubDriverWithFault):
    def __init__(self, behaviour):
        super().__init__(behaviour)
        self.fault_reads = 0

    def error_code(self):
        self.fault_reads += 1
        return super().error_code()


class TestASweepEndsWithItsApp:
    """The startup sweep runs on its own thread and asks one question per
    feature. An app that ends meanwhile must not go on asking: the answers
    are for nobody, and in a process that builds another app (this suite
    does, for every test) they come from whatever has that port next."""

    def test_it_asks_nothing_more_once_the_flag_is_set(self):
        ended = threading.Event()

        def behaviour(method, n):
            if n == 5:
                ended.set()         # the app ends while the fifth is answered
            return 0
        c = _caps(behaviour)
        c.probe(done=ended)
        assert len(c.driver.calls) == 5

    def test_a_flag_set_before_it_starts_means_no_call_at_all(self):
        ended = threading.Event()
        ended.set()
        c = Capabilities(CountingFaultReads(0))
        c.probe(done=ended)
        assert c.driver.calls == []
        assert c.driver.fault_reads == 0, "the fault read is a call too"

    def test_a_sweep_that_was_cut_short_keeps_nothing(self):
        """Half a sweep stored as the map would read as: the rest was never
        probed. The map and its time stay as the last whole sweep left them,
        and that is what the cut-short sweep returns."""
        c = _caps(0)
        whole = c.probe()
        at = c.probed_at
        ended = threading.Event()

        def behaviour(method, n):
            ended.set()
            return ControllerFault("GetX: fault -506: no such method", -506)
        c.driver.behaviour = behaviour
        got = c.probe(done=ended)
        assert got == whole
        assert c.state(caps_mod.PROBES[0][0]) == AVAILABLE
        assert c.probed_at == at

    def test_a_flag_that_is_never_set_changes_nothing(self):
        c = _caps(0)
        found = c.probe(done=threading.Event())
        assert len(c.driver.calls) == len(caps_mod.PROBES)
        assert set(found) == {f for f, _, _ in caps_mod.PROBES}
        assert c.probed_at is not None

    def test_the_startup_thread_hands_its_flag_to_the_sweep(
            self, monkeypatch, capsys):
        """fws/app.py starts the sweep with the flag of its own run. Started
        after that run has ended, it asks nothing, reports nothing, and does
        not go on to ask which arm this is."""
        from fws import app as app_mod
        stub = CountingFaultReads(0)
        monkeypatch.setattr(app_mod, "capabilities", Capabilities(stub))
        asked_for_the_arm = []
        monkeypatch.setattr(app_mod, "_ask_which_arm",
                            lambda done: asked_for_the_arm.append(1))
        ended = threading.Event()
        ended.set()
        app_mod._safe_probe(ended)
        assert stub.calls == [] and stub.fault_reads == 0
        assert asked_for_the_arm == []
        assert "features available" not in capsys.readouterr().out


class TestNotCovered:
    """What the gateway does not handle is said, and said truthfully."""
    AREAS = ("conveyor tracking", "external axes", "welding", "vision",
             "palletizing")

    def test_the_answer_lists_the_five_areas(self):
        got = caps_mod.not_covered()
        assert tuple(e["area"] for e in got) == self.AREAS
        for e in got:
            assert e["in_fws"] == "no route, no console page and no test"

    def test_the_counts_are_the_command_tables_own(self):
        from fws.protocol.commands import COMMANDS
        got = {e["area"]: e for e in caps_mod.not_covered()}
        assert got["conveyor tracking"]["commands_in_table"] == sum(
            1 for n, c in COMMANDS.items()
            if n.startswith("Conveyor") and c.kind == "simple") > 0
        assert got["external axes"]["commands_in_table"] > 0
        assert got["welding"]["commands_in_table"] > 0
        for area in ("vision", "palletizing"):
            assert got[area]["commands_in_table"] == 0
            assert "none of the controller's calls" in (
                got[area]["through_the_command_route"])

    def test_a_welding_pattern_does_not_count_other_calls(self):
        """`Arc` anywhere in a name would count SetSearchArc-like calls;
        the pattern is anchored where the word is short."""
        import re

        from fws.protocol.commands import COMMANDS
        pattern = next(e["commands"] for e in caps_mod.NOT_COVERED
                       if e["area"] == "welding")
        for name in COMMANDS:
            if re.search(pattern, name):
                assert re.search(
                    r"ARC|Arc|Weld|Weave|WireSearch|LaserSeam", name), name
                assert not name.startswith(("Move", "Get")) or re.search(
                    r"Weld|Weave|Wire|Laser|Seam", name), name

    def test_no_route_of_the_gateway_is_for_one_of_them(self):
        import fws.app as app_mod
        paths = " ".join(app_mod.app.openapi()["paths"]).lower()
        assert "/api/v1/capabilities" in paths
        for word in ("conveyor", "weld", "extaxis", "external-ax", "pallet",
                     "vision", "camera"):
            assert word not in paths, word

    def test_the_capabilities_answer_carries_the_list(self):
        d = _caps([0]).as_dict()
        assert tuple(e["area"] for e in d["not_covered"]) == self.AREAS

    def test_the_docs_name_every_area(self):
        import pathlib
        page = (pathlib.Path(__file__).resolve().parents[1] / "docs"
                / "reference-and-deployment.md").read_text().lower()
        section = page[page.index("### not covered"):
                       page.index("### firmware: which release")]
        for area in self.AREAS:
            assert f"| {area} |" in section, area
