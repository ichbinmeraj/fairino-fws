"""The sander's record after a stop says how that stop left the sander's
output.

A stop writes to the outputs of the controller in this order: [safety]
safe_outputs as the settings file lists them, then the named signals that
have a safe value. It does all of that before the program is stopped and
again after. One output can be written more than once on the way: it can
be listed twice, and a named signal can sit on an output that the list
names as well. The last write stands.

The routine noted each entry of the list by itself, and no named signal.
The record of a sander on an output went by the note for that output at 0:

* 0 and then 1 in one stop left "off" by "a gateway stop" on record, for
  an output that stood at 1.
* A stop whose only write to the output was a 1 left the record as it was.
  An "off" stayed an "off", and where nothing was on record nothing came of
  a stop that had started the sander.
* A 0 from a named signal, on an output that the list does not name, left
  the record as it was: "on" for a sander that the stop had switched off.
* A 0 from the list that the controller did not take, and then a 0 from a
  named signal that it took, read "off (failed)" for a sander that stood.
* A 0 that was taken and then a 1 that was not read "off". A write that
  fails may have been carried out all the same, when only its answer got
  lost.

Now the routine notes for each output that it wrote to how the run left
it: at which value, or that this cannot be said (stopping.left_at,
RobotDriver.note_safe_stop_output). The record follows that: "off" where
the output was left at 0, "on" where a digital output was left at 1, and
"off (failed)" for everything else.

The gateway starts no sander on an output that a stop would set to
anything but 0 (tests/test_a_stop_that_would_start_the_sander.py). So here
the sander is started on a cell whose stop switches it off, and what a
stop writes is changed afterwards.

Everything here runs against the simulator. No sander was switched, and
none of this was seen on a cell.
"""
from __future__ import annotations

import json
import math
import threading
import time

import pytest
from test_a_sander_whose_off_failed_is_not_off import (
    _off,
    _the_card_shows,
    _the_page_shows,
)
from test_a_stop_that_would_start_the_sander import (
    _a_sander_on_an_analog_output,
    _named,
    _out,
    _signal,
)
from test_the_sanders_record_after_a_stop import (
    API,
    OUTPUT,
    P,
    _a_sander_on_an_output,
    _gateway,
    _lease,
    _sander,
    _switch_on,
)

from fws import app as app_mod
from fws import config as config_mod
from fws import sanding_api, stopping
from fws.sanding import SandingHardware
from fws.signals import AO_COUNTS_PER_PERCENT

BY_A_STOP = "a gateway stop"
ANALOG = 1
SPINDLE = {"name": "spindle", "kind": "ao", "index": ANALOG,
           "writable": True, "scale": 30, "unit": "rpm"}


def _last(c) -> tuple[str | None, str | None]:
    last = _sander(c)["last_command"]
    return last["commanded"], last["by"]


@pytest.fixture
def wire(fake, monkeypatch):
    """The simulator's answers to the writes of the sander's output (SetDO
    3). `wire["refuse"](value, n)` says which of them it answers with an
    error code: `value` is what the write sets the output to, and `n`
    counts the writes of that value from 1, since `wire["seen"]` was last
    emptied. A write that is refused changes nothing in the simulator.
    Every other call is answered as it is."""
    w: dict = {"refuse": lambda value, n: False, "seen": {}}
    inner = fake._rpc._dispatch

    def dispatch(method, params):
        if method == "SetDO" and int(params[0]) == OUTPUT:
            value = int(params[1])
            n = w["seen"][value] = w["seen"].get(value, 0) + 1
            if w["refuse"](value, n):
                return 14
        return inner(method, params)

    monkeypatch.setattr(fake._rpc, "_dispatch", dispatch)
    return w


def _stop(c, wire=None, refuse=None) -> dict:
    """A gateway stop, through the route that needs no key. With `refuse`
    the simulator does not take the writes of the sander's output that it
    names, counted from this stop on (see `wire`)."""
    if refuse is not None:
        wire["seen"].clear()
        wire["refuse"] = refuse
    try:
        r = c.post(f"{API}/motion/stop")
    finally:
        if refuse is not None:
            wire["refuse"] = lambda value, n: False
    assert r.status_code == 200, r.text
    return r.json()


def _a_sander_on_a_digital_output(c, index):
    """The hardware profile of a sander on that digital output, and the
    lease its "on" needs. Returns the lease's header."""
    hw = SandingHardware(
        compliance="active_flange", device="test flange",
        force_min_n=5, force_max_n=100, stroke_mm=35, tool_mass_kg=5.2,
        robot_payload_kg=20, pad_diameter_mm=127, orbit_mm=5,
        speed_min_rpm=1000, speed_max_rpm=10000,
        sander_output={"kind": "digital", "index": index})
    h = _lease(c, "config", "motion", "program")
    r = c.put(f"{P}/hardware", headers=h, json={
        "hardware": hw.model_dump(), "confirm": True, "reason": "test setup"})
    assert r.status_code == 200, r.text
    return h


def _a_stop_writes(c, h, *values, named=(), kind="digital", index=OUTPUT):
    """From here on a stop writes to the sander's output what the settings
    list for it (`values`, one entry each, in that order) and then what
    the named signals in `named` put there."""
    app_mod.settings.safety.safe_outputs = tuple(
        config_mod.SafeOutput(kind=kind, index=index, name="sander",
                              safe_value=v) for v in values)
    r = c.put(f"{API}/io/signals", headers=h, json={
        "signals": list(named), "reason": "test wiring", "confirm": True})
    assert r.status_code == 200, r.text


def _on_record(c, h, wire, word) -> None:
    """Bring what the gateway last commanded to `word`, on a cell whose
    stop switches the sander off. None: nothing was ever commanded."""
    if word is None:
        return
    _switch_on(c, h)
    if word == "off":
        assert _off(c)["result"] == "ok"
    elif word == "off (failed)":
        wire["refuse"] = lambda value, n: value == 0
        assert _off(c)["result"] != "ok"
        wire["refuse"] = lambda value, n: False
    assert _last(c)[0] == word
    assert _last(c)[1] != BY_A_STOP


@pytest.fixture
def cell(fake, tmp_path, wire):
    """A gateway with a sander on digital output 3, which its settings
    list among the safe outputs with 0. Returns the client and the header
    of a lease for settings, motion and programs."""
    c = _gateway(fake, tmp_path)
    return c, _a_sander_on_an_output(c)


# What a stop writes to the sander's output so that it stands at 1 after
# it: the settings' entries for it, and the named signals on it.
AT_1 = [
    pytest.param((0, 1), (), id="listed with 0 and then with 1"),
    pytest.param((0,), (_signal(1),), id="a named signal after the list"),
    pytest.param((0,), (_signal(0, invert=True),),
                 id="an inverted named signal after the list"),
    pytest.param((1,), (), id="listed with 1"),
    pytest.param((), (_signal(1),), id="a named signal and no entry"),
]
# And so that it stands at 0.
AT_0 = [
    pytest.param((1, 0), (), id="listed with 1 and then with 0"),
    pytest.param((1,), (_signal(0),), id="a named signal after a 1"),
    pytest.param((), (_signal(0),), id="a named signal and no entry"),
    pytest.param((0,), (_signal(1, invert=True),),
                 id="an inverted named signal after the list"),
    pytest.param((0, 0), (), id="listed twice with 0"),
]


# --------------------------------------------------------------------------
# A sander on a digital output.
# --------------------------------------------------------------------------

class TestAStopThatLeavesTheOutputAt1:
    @pytest.mark.parametrize("values, named", AT_1)
    @pytest.mark.parametrize("word", [None, "off", "off (failed)", "on"])
    def test_has_started_the_sander_and_the_record_says_so(
            self, cell, fake, wire, values, named, word):
        """Whatever was on record. After an "off" that went through, the
        record read "off" on. Where nothing was on record, nothing came of
        it. And where the stop wrote a 0 on the way, it read "off" by "a
        gateway stop"."""
        c, h = cell
        _on_record(c, h, wire, word)
        _a_stop_writes(c, h, *values, named=named)
        before = time.time()
        assert _stop(c)["ok"] is True
        after = time.time()
        assert fake.state.do[OUTPUT] == 1            # it runs
        s = _sander(c)
        last = s["last_command"]
        assert (last["commanded"], last["by"]) == ("on", BY_A_STOP)
        assert before <= last["at"] <= after
        assert s["state"] == {
            "value": "on",
            "source": "commanded by the gateway, not read back"}

    @pytest.mark.parametrize("then_off", [False, True],
                             ids=["after a start", "after a start and its off"])
    def test_it_does_not_say_the_speed_of_a_start_before_it(
            self, cell, fake, wire, then_off):
        """The stop set the output and no speed. What a start before it
        asked for is not what the sander is known to run at now."""
        c, h = cell
        _switch_on(c, h, speed_rpm=3000)
        assert _sander(c)["last_command"]["speed_rpm"] == 3000
        if then_off:
            assert _off(c)["result"] == "ok"
            assert _sander(c)["last_command"]["speed_rpm"] == 3000
        _a_stop_writes(c, h, 0, 1)
        assert _stop(c)["ok"] is True
        assert fake.state.do[OUTPUT] == 1
        last = _sander(c)["last_command"]
        assert (last["commanded"], last["by"]) == ("on", BY_A_STOP)
        assert last["speed_rpm"] is None

    def test_it_is_written_down_once_and_not_each_time_somebody_asks(
            self, cell, tmp_path):
        """The console asks about the sander every few seconds."""
        c, h = cell
        _a_stop_writes(c, h, 0, 1)
        _stop(c)
        assert _last(c) == ("on", BY_A_STOP)
        (kept,) = tmp_path.rglob(sanding_api.SANDER_STATE_FILENAME)
        written = kept.stat().st_mtime_ns
        at = _sander(c)["last_command"]["at"]
        time.sleep(0.05)
        for _ in range(3):
            assert _last(c) == ("on", BY_A_STOP)
        assert kept.stat().st_mtime_ns == written
        assert _sander(c)["last_command"]["at"] == at

    def test_an_off_after_it_is_the_one_on_record(self, cell, fake, wire):
        """The stop is from before that "off", and says nothing about what
        came after it."""
        c, h = cell
        _a_stop_writes(c, h, 0, 1)
        _stop(c)
        assert _last(c) == ("on", BY_A_STOP)
        assert _off(c)["result"] == "ok"
        for _ in range(2):
            commanded, by = _last(c)
            assert commanded == "off" and by != BY_A_STOP
        assert fake.state.do[OUTPUT] == 0

    def test_and_the_next_stop_starts_it_again(self, cell, fake, wire):
        c, h = cell
        _a_stop_writes(c, h, 0, 1)
        _stop(c)
        _off(c)
        first = _sander(c)["last_command"]["at"]
        time.sleep(0.05)
        _stop(c)
        assert fake.state.do[OUTPUT] == 1
        last = _sander(c)["last_command"]
        assert (last["commanded"], last["by"]) == ("on", BY_A_STOP)
        assert last["at"] > first

    def test_a_stop_that_leaves_it_at_0_after_one_that_did_not_is_an_off(
            self, cell, fake, wire):
        """The latest stop is the one that counts."""
        c, h = cell
        _a_stop_writes(c, h, 0, 1)
        _stop(c)
        assert _last(c) == ("on", BY_A_STOP)
        _a_stop_writes(c, h, 0)
        _stop(c)
        assert fake.state.do[OUTPUT] == 0
        assert _last(c) == ("off", BY_A_STOP)
        _a_stop_writes(c, h, 1)
        _stop(c)
        assert fake.state.do[OUTPUT] == 1
        assert _last(c) == ("on", BY_A_STOP)


class TestAStopThatLeavesTheOutputAt0:
    @pytest.mark.parametrize("values, named", AT_0)
    @pytest.mark.parametrize("word", [None, "off (failed)", "on"])
    def test_has_switched_the_sander_off(self, cell, fake, wire, values,
                                         named, word):
        """Also where a named signal wrote the 0, and the settings do not
        list the output or list it with 1: the record stayed "on" then."""
        c, h = cell
        _on_record(c, h, wire, word)
        _a_stop_writes(c, h, *values, named=named)
        before = time.time()
        assert _stop(c)["ok"] is True
        after = time.time()
        assert fake.state.do[OUTPUT] == 0
        s = _sander(c)
        last = s["last_command"]
        assert (last["commanded"], last["by"]) == ("off", BY_A_STOP)
        assert before <= last["at"] <= after
        assert s["state"]["value"] == "off"

    @pytest.mark.parametrize("values, named", AT_0)
    def test_an_off_that_went_through_keeps_who_said_so_and_when(
            self, cell, fake, wire, values, named):
        c, h = cell
        _on_record(c, h, wire, "off")
        was = _sander(c)["last_command"]
        _a_stop_writes(c, h, *values, named=named)
        assert _stop(c)["ok"] is True
        assert _sander(c)["last_command"] == was

    @pytest.mark.parametrize("index, named, sent", [
        (OUTPUT, _signal(1, index=5), "SetDO"),
        (1, {"name": "tool_valve", "kind": "tool_do", "index": 1,
             "writable": True, "safe_value": 1}, "SetToolDO"),
        (1, {**SPINDLE, "safe_value": 600}, "SetAO"),
    ], ids=["a digital output with another number",
            "the tool's digital output with the same number",
            "an analog output with the same number"])
    def test_a_1_on_another_output_is_none_on_the_sanders(
            self, fake, tmp_path, index, named, sent):
        c = _gateway(fake, tmp_path, safe_outputs=(index,))
        h = _a_sander_on_a_digital_output(c, index)
        _switch_on(c, h)
        assert fake.state.do[index] == 1
        _a_stop_writes(c, h, 0, named=[named], index=index)
        assert _stop(c)["ok"] is True
        # The other output was written, and not with 0.
        assert [x for x in fake.calls if x[0] == sent
                and int(x[1][0]) == named["index"] and x[1][1] != 0]
        assert fake.state.do[index] == 0
        assert _last(c) == ("off", BY_A_STOP)


class TestAStopOfWhichItCannotBeSaid:
    """A write that the controller did not take may have been carried out
    all the same: its answer can get lost on the way. So after one the
    output is known only where it stood at that value already."""

    @pytest.mark.parametrize("values, named, refuse, taken", [
        pytest.param((0,), (_signal(1),), lambda value, n: value == 1, 0,
                     id="a 0 that was taken and a 1 that was not"),
        pytest.param((0, 1), (), lambda value, n: value == 1, 0,
                     id="the same, listed twice"),
        pytest.param((1, 0), (), lambda value, n: value == 0, 1,
                     id="a 1 that was taken and a 0 that was not"),
        pytest.param((), (_signal(0),), lambda value, n: True, None,
                     id="a named signal's 0 that was not taken"),
        pytest.param((0, 1), (), lambda value, n: True, None,
                     id="no write was taken"),
        pytest.param((0, 0), (), lambda value, n: True, None,
                     id="neither of two writes of 0 was taken"),
    ])
    @pytest.mark.parametrize("word", [None, "off", "off (failed)", "on"])
    def test_is_on_record_as_an_off_that_failed(
            self, cell, fake, wire, values, named, refuse, taken, word):
        """`taken`: the value of the only writes that the simulator took,
        None where it took none."""
        c, h = cell
        _on_record(c, h, wire, word)
        was = fake.state.do.get(OUTPUT, 0)
        _a_stop_writes(c, h, *values, named=named)
        before = time.time()
        assert _stop(c, wire, refuse)["ok"] is False
        after = time.time()
        # Where the simulator's output stands, which the gateway cannot
        # see: a write that it refuses changes nothing in it.
        assert fake.state.do.get(OUTPUT, 0) == (was if taken is None
                                                else taken)
        s = _sander(c)
        last = s["last_command"]
        assert (last["commanded"], last["by"]) == ("off (failed)", BY_A_STOP)
        assert before <= last["at"] <= after
        assert s["state"]["value"] == "unknown"
        assert s["state"]["last_command"] == "off (failed)"

    @pytest.mark.parametrize("values, named, refuse", [
        pytest.param((0,), (_signal(0),),
                     lambda value, n: n in (1, 3),
                     id="the list's 0 was not taken, a named signal's was"),
        pytest.param((0, 0), (), lambda value, n: n == 3,
                     id="the first of two writes of 0 was not taken"),
        pytest.param((0, 0), (), lambda value, n: n == 4,
                     id="the second of two writes of 0 was not taken"),
        pytest.param((0,), (_signal(0),),
                     lambda value, n: n in (2, 4),
                     id="the list's 0 was taken, a named signal's was not"),
    ])
    def test_but_a_0_that_was_taken_among_writes_of_0_is_an_off(
            self, cell, fake, wire, values, named, refuse):
        """Whether the write of 0 that failed was carried out or not, the
        output stands at 0."""
        c, h = cell
        _on_record(c, h, wire, "on")
        _a_stop_writes(c, h, *values, named=named)
        assert _stop(c, wire, refuse)["ok"] is False
        assert fake.state.do[OUTPUT] == 0
        assert _last(c) == ("off", BY_A_STOP)

    def test_and_a_1_that_was_taken_after_a_0_that_was_not_is_an_on(
            self, cell, fake, wire):
        c, h = cell
        _on_record(c, h, wire, "off")
        _a_stop_writes(c, h, 0, 1)
        assert _stop(c, wire, lambda value, n: value == 0)["ok"] is False
        assert fake.state.do[OUTPUT] == 1
        assert _last(c) == ("on", BY_A_STOP)

    def test_only_the_writes_after_the_program_was_stopped_count(
            self, cell, fake, wire):
        """A program can set the output between the two rounds, so the
        first round does not say how the stop left it."""
        c, h = cell
        _on_record(c, h, wire, "on")
        _a_stop_writes(c, h, 0, named=[_signal(1)])
        # The first round's 1 is not taken, the second round's is.
        out = _stop(c, wire, lambda value, n: value == 1 and n == 1)
        assert out["failed"] == ["safe_signals: valve"]
        assert fake.state.do[OUTPUT] == 1
        assert _last(c) == ("on", BY_A_STOP)
        _off(c)
        # And the other way round.
        out = _stop(c, wire, lambda value, n: value == 1 and n == 2)
        assert out["failed"] == ["safe_signals_after_program_stop: valve"]
        assert _last(c) == ("off (failed)", BY_A_STOP)


class TestWhatAPersonSeesOfAnOnByAStop:
    """The tag says "commanded on". Nobody has commanded it: a stop left
    the output at 1. The console's card and the gateway's own page are
    each given the gateway's answer as it came."""

    STARTED = ("A gateway stop left its output at 1, which starts it. It "
               "may be spinning: check it by eye before anyone goes near "
               "it, and press Stop.")
    EVERY_STOP = ("Every gateway stop sets output 3 to 1, which would start "
                  "this sander. Start is refused until a stop sets that "
                  "output to 0.")

    @pytest.fixture
    def answer(self, cell):
        c, h = cell
        _a_stop_writes(c, h, 0, 1)
        _stop(c)
        s = _sander(c)
        assert (s["last_command"]["commanded"],
                s["last_command"]["by"]) == ("on", BY_A_STOP)
        return s

    def test_the_consoles_card_says_that_a_stop_started_it(self, answer,
                                                           tmp_path):
        assert _the_card_shows(tmp_path, answer) == {
            "cls": "tag warn", "text": "commanded on — not read back",
            "why": [self.STARTED, self.EVERY_STOP]}

    def test_also_when_the_settings_have_been_put_right_since(
            self, cell, answer, tmp_path):
        """The sander that the stop started is not switched off by that."""
        c, h = cell
        _a_stop_writes(c, h, 0)
        assert _the_card_shows(tmp_path, _sander(c)) == {
            "cls": "tag warn", "text": "commanded on — not read back",
            "why": [self.STARTED]}

    def test_the_gateways_own_page_says_it_too(self, answer, tmp_path):
        shown = _the_page_shows(tmp_path, answer)
        assert (shown["cls"], shown["text"]) == ("pill warn", "commanded on")
        assert shown["detail"].startswith("by a gateway stop, ")
        assert shown["detail"].endswith(
            "Output state cannot be read back. That stop left the output "
            "at 1, which starts the sander: look at it, and switch it off.")

    def test_neither_says_it_of_an_on_that_somebody_asked_for(
            self, cell, tmp_path):
        c, h = cell
        _switch_on(c, h)
        s = _sander(c)
        assert _the_card_shows(tmp_path, s)["why"] == []
        assert _the_page_shows(tmp_path, s)["detail"].endswith(
            "Output state cannot be read back.")

    @pytest.mark.parametrize("record", [
        {"commanded": "off", "by": BY_A_STOP},
        {"commanded": "off (failed)", "by": BY_A_STOP},
        {"commanded": "on", "by": "a gateway stop that never was"},
        {"commanded": "on", "by": None},
        {"commanded": None, "by": None},
    ], ids=["an off by a stop", "a failed off by a stop",
            "an on by somebody of a similar name", "an on by nobody",
            "nothing"])
    def test_nor_of_any_other_record(self, answer, tmp_path, record):
        s = {**answer, "safe_value": 0,
             "last_command": {**answer["last_command"], **record}}
        assert self.STARTED not in _the_card_shows(tmp_path, s)["why"]
        assert "That stop left the output at 1" not in _the_page_shows(
            tmp_path, s)["detail"]


# --------------------------------------------------------------------------
# A sander on an analog output.
# --------------------------------------------------------------------------

class TestASanderOnAnAnalogOutput:
    """The gateway neither starts such a sander nor switches it off: what
    a stop does to its output is all its record ever holds."""

    @pytest.fixture
    def cell(self, fake, tmp_path):
        c = _gateway(fake, tmp_path, safe_outputs=())
        _a_sander_on_an_analog_output(c, ANALOG)
        return c, _lease(c, "config")

    def _analog(self, fake) -> list[float]:
        return [x[1][1] / AO_COUNTS_PER_PERCENT for x in fake.calls
                if x[0] == "SetAO" and int(x[1][0]) == ANALOG]

    @pytest.mark.parametrize("values, named", [
        ((0,), ()),
        ((40, 0), ()),
        ((), ({**SPINDLE, "safe_value": 0},)),
        ((40,), ({**SPINDLE, "safe_value": 0},)),
    ], ids=["listed with 0", "listed with 40 % and then with 0",
            "a named signal and no entry", "a named signal after 40 %"])
    def test_a_stop_that_leaves_it_at_0_is_an_off(self, cell, fake, values,
                                                  named):
        c, h = cell
        _a_stop_writes(c, h, *values, named=named, kind="analog",
                       index=ANALOG)
        assert _stop(c)["ok"] is True
        assert self._analog(fake)[-1] == 0
        assert _last(c) == ("off", BY_A_STOP)

    @pytest.mark.parametrize("values, named, percent", [
        ((40,), (), 40),
        ((0, 40), (), 40),
        ((0,), ({**SPINDLE, "safe_value": 600},), 20),
        ((), ({**SPINDLE, "safe_value": 600},), 20),
        ((1,), (), 1),
        ((0,), ({**SPINDLE, "safe_value": 30},), 1),
    ], ids=["listed with 40 %", "listed with 0 and then with 40 %",
            "a named signal after the list", "a named signal and no entry",
            "listed with 1 %", "a named signal that leaves it at 1 %"])
    @pytest.mark.parametrize("after_an_off", [False, True])
    def test_one_that_leaves_it_anywhere_else_is_none(
            self, cell, fake, values, named, percent, after_an_off):
        """Not an "on" either: only a digital output at 1 is the gateway's
        own start. That holds at 1 % too, the number that is a start on a
        digital output. The output stands at a value that may run the
        sander, and the record says that it may be running."""
        c, h = cell
        if after_an_off:
            _a_stop_writes(c, h, 0, kind="analog", index=ANALOG)
            _stop(c)
            assert _last(c) == ("off", BY_A_STOP)
        _a_stop_writes(c, h, *values, named=named, kind="analog",
                       index=ANALOG)
        assert _stop(c)["ok"] is True
        assert self._analog(fake)[-1] == pytest.approx(percent)
        s = _sander(c)
        assert _last(c) == ("off (failed)", BY_A_STOP)
        assert s["state"]["value"] == "unknown"

    @pytest.mark.parametrize("more", [
        {"safe_value": 6000}, {"safe_value": 600, "max": 300}],
        ids=["over 100 %", "over its own maximum"])
    def test_a_named_signal_that_cannot_be_sent_has_written_nothing(
            self, cell, fake, more):
        """It is reported and not sent, so the list's 0 stands."""
        c, h = cell
        _a_stop_writes(c, h, 0, named=[{**SPINDLE, **more}], kind="analog",
                       index=ANALOG)
        out = _stop(c)
        assert out["failed"] == ["safe_signals: spindle",
                                 "safe_signals_after_program_stop: spindle"]
        assert self._analog(fake) == [0, 0]
        assert _last(c) == ("off", BY_A_STOP)


# --------------------------------------------------------------------------
# What the routine notes with the driver, and what the driver keeps.
# --------------------------------------------------------------------------

T, F = True, False


class TestWhereASeriesOfWritesLeavesAnOutput:
    @pytest.mark.parametrize("tried, at", [
        ([], None),
        ([(0, T)], 0),
        ([(1, T)], 1),
        ([(0, F)], None),
        ([(0, T), (1, T)], 1),
        ([(1, T), (0, T)], 0),
        ([(0, T), (1, F)], None),
        ([(1, T), (0, F)], None),
        ([(0, F), (1, T)], 1),
        ([(0, T), (0, F)], 0),
        ([(0, F), (0, T)], 0),
        ([(0, F), (0, F)], None),
        ([(0, T), (1, F), (0, T)], 0),
        ([(0, T), (1, F), (1, F)], None),
        ([(0, T), (1, F), (0, F)], None),
        ([(0, T), (1, T), (1, F), (1, F)], 1),
        ([(40.0, T), (40, F)], 40),
        ([(0.0, T), (0, F), (0.0, F)], 0),
    ])
    def test_left_at(self, tried, at):
        assert stopping.left_at(tried) == at


def _left(d, kind="digital", index=OUTPUT):
    return d.safe_stop_left_output(kind, index)


class TestWhatTheRoutineNotes:
    @pytest.fixture
    def d(self, fake, tmp_path, wire):
        _gateway(fake, tmp_path, safe_outputs=())
        return app_mod.driver

    def test_nothing_before_the_first_run(self, d):
        assert _left(d) is None

    @pytest.mark.parametrize("values, named, at", [
        ((0,), (), 0), ((1,), (), 1), ((0, 1), (), 1), ((1, 0), (), 0),
        ((0,), (_signal(1),), 1), ((1,), (_signal(0),), 0),
        ((), (_signal(1),), 1), ((), (_signal(0, invert=True),), 1),
        ((0.4,), (), 0), ((1.7,), (), 1),
    ])
    def test_where_the_run_left_each_output_it_wrote_to(self, d, values,
                                                        named, at):
        outs = tuple(_out("digital", OUTPUT, v) for v in values)
        io = _named(*named)
        assert stopping.safe_stop(d, outs, signals=io)["ok"] is True
        run = d.safe_stops_begun()
        assert run[0] == 1
        assert _left(d) == (run, at)
        assert type(_left(d)[1]) is float

    def test_by_its_kind_and_its_number(self, d, fake):
        """Each as it stands on the wire: an analog output in percent of
        its range, whatever unit its named signal has."""
        outs = (_out("digital", 5, 1), _out("analog", 0, 12.5),
                _out("tool_digital", 1, 1))
        io = _named(
            {"name": "tool_valve", "kind": "tool_do", "index": 0,
             "writable": True, "safe_value": 1},
            {**SPINDLE, "safe_value": 600},
            {"name": "tool_light", "kind": "tool_ao", "index": 0,
             "writable": True, "safe_value": 25},
            {"name": "lamp", "kind": "do", "index": 6, "writable": True},
            {"name": "machine_start", "source": "machine", "kind": "coil",
             "index": OUTPUT, "writable": True, "safe_value": 1})
        stopping.safe_stop(d, outs, signals=io)
        run = d.safe_stops_begun()
        assert _left(d, "digital", 5) == (run, 1.0)
        assert _left(d, "analog", 0) == (run, 12.5)
        assert _left(d, "tool_digital", 1) == (run, 1.0)
        assert _left(d, "tool_digital", 0) == (run, 1.0)
        assert _left(d, "analog", ANALOG) == (run, 20.0)
        assert _left(d, "tool_analog", 0) == (run, 25.0)
        # Not written: a signal with no safe value, the output that a
        # Modbus device's coil shares its number with, another kind.
        assert _left(d, "digital", 6) is None
        assert _left(d, "digital", OUTPUT) is None
        assert _left(d, "analog", 5) is None
        assert sorted(d._outputs_left_by_safe_stops) == [
            ("analog", 0), ("analog", ANALOG), ("digital", 5),
            ("tool_analog", 0), ("tool_digital", 0), ("tool_digital", 1)]

    @pytest.mark.parametrize("values, named, refuse, at", [
        ((0,), (), lambda value, n: True, None),
        ((0,), (_signal(1),), lambda value, n: value == 1, None),
        ((0,), (_signal(1),), lambda value, n: value == 0, 1),
        ((0,), (_signal(0),), lambda value, n: n in (1, 3), 0),
        ((0,), (_signal(0),), lambda value, n: n in (2, 4), 0),
        ((1, 0), (), lambda value, n: value == 0, None),
        # Only the round after the program was stopped is noted.
        ((0,), (), lambda value, n: n == 1, 0),
        ((0,), (), lambda value, n: n == 2, None),
    ])
    def test_and_that_it_cannot_be_said_where_a_write_was_not_taken(
            self, d, wire, values, named, refuse, at):
        outs = tuple(_out("digital", OUTPUT, v) for v in values)
        wire["refuse"] = refuse
        assert stopping.safe_stop(d, outs, signals=_named(*named))[
            "ok"] is False
        assert _left(d) == (d.safe_stops_begun(), at)

    def test_one_note_for_an_output_and_a_run_after_its_last_write(
            self, d, fake, monkeypatch):
        """While the run is still writing, nothing is noted of it: a stop
        that has not got that far has switched nothing off yet."""
        noted = []
        note = type(d).note_safe_stop_output

        def spy(self, kind, index, left_at, run=None):
            sent = [x for x in fake.calls if x[0] in ("SetDO", "SetAO")]
            noted.append((kind, index, left_at, len(sent)))
            return note(self, kind, index, left_at, run)

        monkeypatch.setattr(type(d), "note_safe_stop_output", spy)
        outs = (_out("digital", OUTPUT, 0), _out("analog", 0, 30),
                _out("digital", OUTPUT, 1))
        io = _named(_signal(0), {**SPINDLE, "index": 0, "safe_value": 600})
        stopping.safe_stop(d, outs, signals=io)
        # Five writes before the program is stopped and five after.
        assert sorted(noted) == [("analog", 0, 20.0, 10),
                                 ("digital", OUTPUT, 0, 10)]

    @pytest.mark.parametrize("kind", ["digital", "analog"])
    def test_a_value_that_no_output_can_be_set_to_is_no_write(self, d, kind):
        nan = _out(kind, 2, math.nan)
        for _ in range(2):
            assert stopping.safe_stop(
                d, (nan, _out("digital", OUTPUT, 0)))["ok"] is False
        assert _left(d, kind, 2) is None
        assert _left(d) == (d.safe_stops_begun(), 0.0)
        assert list(d._outputs_left_by_safe_stops) == [("digital", OUTPUT)]

    def test_nor_is_a_named_signal_that_cannot_be_sent(self, d, fake):
        io = _named({**SPINDLE, "safe_value": 6000})
        out = stopping.safe_stop(d, (_out("analog", ANALOG, 0),), signals=io)
        assert out["failed"] == ["safe_signals: spindle",
                                 "safe_signals_after_program_stop: spindle"]
        assert _left(d, "analog", ANALOG) == (d.safe_stops_begun(), 0.0)

    def test_the_latest_run_is_the_one_that_is_kept(self, d, wire):
        outs = (_out("digital", OUTPUT, 0),)
        stopping.safe_stop(d, outs)
        first = d.safe_stops_begun()
        assert _left(d) == (first, 0.0)
        wire["refuse"] = lambda value, n: True
        stopping.safe_stop(d, outs)
        second = d.safe_stops_begun()
        assert (first[0], second[0]) == (1, 2)
        assert _left(d) == (second, None)
        # A run that does not write to the output leaves what is kept.
        stopping.safe_stop(d, (_out("digital", 5, 0),))
        assert d.safe_stops_begun()[0] == 3
        assert _left(d) == (second, None)

    def test_a_late_note_of_an_earlier_run_does_not_replace_a_later_one(
            self, d):
        with d.a_stop(safe_stop=True):
            one = d.safe_stops_begun()
        with d.a_stop(safe_stop=True):
            two = d.safe_stops_begun()
            d.note_safe_stop_output("digital", OUTPUT, 1)
        d.note_safe_stop_output("digital", OUTPUT, 0, one)
        assert _left(d) == (two, 1.0)
        d.note_safe_stop_output("digital", OUTPUT, None, two)
        assert _left(d) == (two, None)

    def test_two_runs_at_once_each_note_under_their_own_number(self, d):
        inside, go = threading.Event(), threading.Event()

        def first():
            with d.a_stop(safe_stop=True):
                inside.set()
                go.wait(10)
                d.note_safe_stop_output("digital", OUTPUT, 0)
                d.note_safe_stop_output("digital", 5, 0)

        t = threading.Thread(target=first, daemon=True)
        t.start()
        assert inside.wait(10)
        one = d.safe_stops_begun()
        with d.a_stop(safe_stop=True):
            two = d.safe_stops_begun()
            d.note_safe_stop_output("digital", OUTPUT, 1)
        go.set()
        t.join(10)
        assert (one[0], two[0]) == (1, 2)
        assert _left(d) == (two, 1.0)
        assert _left(d, index=5) == (one, 0.0)

    def test_what_is_noted_outside_the_routine_is_not_kept(self, d):
        """Switching a tool off is one call of the stop path and no
        routine, and the routine that stops the program and nothing else
        makes nothing safe (RobotDriver.a_stop)."""
        with d.a_stop(safe_stop=True):
            pass
        d.set_safe_digital(OUTPUT, 0)
        d.note_safe_stop_output("digital", OUTPUT, 0)
        with d.a_stop():
            d.note_safe_stop_output("digital", OUTPUT, 0)
        assert _left(d) is None

    def test_a_driver_that_cannot_keep_it_costs_the_stop_nothing(
            self, d, fake, monkeypatch):
        """A stand-in for a driver in a test, or a driver from before this
        was kept, has no such note. The routine runs as it did."""
        monkeypatch.delattr(type(d), "note_safe_stop_output")
        out = stopping.safe_stop(d, (_out("digital", OUTPUT, 0),),
                                 signals=_named(_signal(1)))
        assert out["ok"] is True, out
        assert [x[1][1] for x in fake.calls if x[0] == "SetDO"] == [
            0, 1, 0, 1]

    @pytest.mark.parametrize("entries", [
        lambda: [{"output": "valve", "commanded": 1, "result": "ok"}],
        lambda: [{"output": "valve", "commanded": 1, "result": "ok",
                  "_wrote": "not what it should be"}],
        lambda: [{"output": "valve", "commanded": 1, "result": "ok",
                  "_wrote": ("digital", "three", 1)}],
        lambda: [{"output": "valve", "commanded": 1, "result": "ok",
                  "_wrote": ("digital", OUTPUT)}],
        lambda: 1 / 0,
    ], ids=["says nothing of what it wrote", "says something else",
            "names no output", "leaves the value out", "raises"])
    def test_after_named_signals_that_do_not_say_what_they_wrote_no_output_is_known(
            self, d, entries):
        """The named signals are written after the safe outputs, so what
        they wrote is what stands. A layer that does not say it (one that
        failed as a whole, a stand-in in a test) may have written to any
        output of the run. The stop itself answers what it answered."""
        class Layer:
            def drive_safe(self, driver):
                return entries()

            def settle(self, results):
                pass

        outs = (_out("digital", OUTPUT, 0), _out("analog", ANALOG, 0))
        out = stopping.safe_stop(d, outs, signals=Layer())
        assert out["results"]["safe_outputs_after_program_stop"] == [
            {"output": "digital output 3", "commanded": 0, "result": "ok"},
            {"output": "analog output 1", "commanded": 0, "result": "ok"}]
        run = d.safe_stops_begun()
        assert _left(d) == (run, None)
        assert _left(d, "analog", ANALOG) == (run, None)

    def test_one_that_says_it_for_each_of_them_is_taken_at_its_word(self, d):
        """Also where it wrote to no output of the controller."""
        class Layer:
            def drive_safe(self, driver):
                return [{"output": "machine_start", "commanded": 1,
                         "result": "error: no such device", "_wrote": None},
                        {"output": "valve", "commanded": 1, "result": "ok",
                         "_wrote": ("digital", OUTPUT, 1)}]

            def settle(self, results):
                pass

        outs = (_out("digital", OUTPUT, 0), _out("analog", ANALOG, 0))
        out = stopping.safe_stop(d, outs, signals=Layer())
        run = d.safe_stops_begun()
        assert _left(d) == (run, 1.0)
        assert _left(d, "analog", ANALOG) == (run, 0.0)
        json.dumps(out)


class TestWhatAStopSendsAndAnswers:
    """The note is kept in memory. Nothing about the stop itself is
    changed by it."""

    def test_the_named_signal_layer_says_what_it_put_on_the_wire(
            self, fake, tmp_path):
        """For each signal on an output of the controller, as
        SignalIO.stop_writes() works it out beforehand."""
        _gateway(fake, tmp_path, safe_outputs=())
        io = _named(
            _signal(1), _signal(0, name="inverted", index=2, invert=True),
            {**SPINDLE, "safe_value": 600},
            {"name": "too_much", "kind": "ao", "index": 0, "writable": True,
             "safe_value": 150},
            {"name": "machine_start", "source": "machine", "kind": "coil",
             "index": OUTPUT, "writable": True, "safe_value": 1})
        entries = io.drive_safe(app_mod.driver)
        io.settle(entries)
        # Every entry says it, also the two that wrote to no output of
        # the controller.
        assert [(e["output"], e["_wrote"], e["result"] == "ok")
                for e in entries] == [
            ("valve", ("digital", OUTPUT, 1), True),
            ("inverted", ("digital", 2, 1), True),
            ("spindle", ("analog", ANALOG, 20.0), True),
            ("too_much", None, False),
            ("machine_start", None, False)]
        assert [(*e["_wrote"], e["output"]) for e in entries
                if e["_wrote"] is not None] == io.stop_writes()

    def test_a_stop_answers_what_it_answered_before(self, cell):
        c, h = cell
        _a_stop_writes(c, h, 0, named=[_signal(1),
                                       {**SPINDLE, "safe_value": 600}])
        out = _stop(c)
        named = [{"output": "valve", "commanded": 1, "result": "ok"},
                 {"output": "spindle", "commanded": 600, "result": "ok"}]
        assert out["results"]["safe_signals"] == named
        assert out["results"]["safe_signals_after_program_stop"] == named
        assert out["results"]["safe_outputs_after_program_stop"] == [
            {"output": "sander", "commanded": 0, "result": "ok"}]

    def test_and_so_does_the_routine_called_by_itself(self, fake, tmp_path):
        """What the routine returns is written into the audit log as it
        is, so nothing in it may be anything but plain data."""
        _gateway(fake, tmp_path, safe_outputs=())
        io = _named(_signal(1), {
            "name": "machine_start", "source": "machine", "kind": "coil",
            "index": OUTPUT, "writable": True, "safe_value": 1})
        out = stopping.safe_stop(app_mod.driver,
                                 (_out("digital", OUTPUT, 0),), signals=io)
        for key in ("safe_signals", "safe_signals_after_program_stop"):
            assert [sorted(e) for e in out["results"][key]] == [
                ["commanded", "output", "result"]] * 2
        json.dumps(out)

    def test_a_stop_sends_what_it_sent_before_in_the_same_order(
            self, cell, fake):
        c, h = cell
        _a_stop_writes(c, h, 0, named=[_signal(1),
                                       {**SPINDLE, "safe_value": 600}])
        n = len(fake.calls)
        _stop(c)
        twenty = 20 * AO_COUNTS_PER_PERCENT
        assert fake.calls[n:] == [
            ("SetDO", (OUTPUT, 0)), ("SetDO", (OUTPUT, 1)),
            ("SetAO", (ANALOG, twenty)),
            ("ImmStopJOG", ()), ("StopMotion", ()),
            ("SetDO", (OUTPUT, 0)), ("SetDO", (OUTPUT, 1)),
            ("SetAO", (ANALOG, twenty))]
