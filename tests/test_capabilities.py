"""Capability probing, and the difference between "no" and "no answer"."""
from __future__ import annotations

import threading

import pytest

from fws import capabilities as caps_mod
from fws.capabilities import ABSENT, AVAILABLE, UNKNOWN, Capabilities
from fws.driver import ControllerFault, RobotError, TransportError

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

    def test_an_unreadable_fault_state_falls_back_to_ABSENT(self):
        """If the fault code cannot be read at all (a stub without error_code),
        classification falls back to the plain error-code rule."""
        c = _caps([14, 0.0])          # StubDriver has no error_code()
        c.probe()
        assert c.state(FEATURE) == ABSENT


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
