"""The sander's record after a stop says what that stop did to the sander.

The stop routine switches a sander off without passing through the
sander's own routes: it tells the box of a sander on the network to stop,
and it drives the output of a sander on the controller to its safe value.
GET /sanding/sander is where that reaches the record of what the gateway
last commanded.

The record gave way to a stop as soon as one had begun, whatever became of
its command for the sander:

* A stop whose write of the sander's output the controller did not take
  left "off" by "a gateway stop" on record, and `state.value` read "off"
  for an output that was still on.
* A stop that could not reach the sander's box left the same "off". The
  next stop that could not reach it either then said that the gateway had
  not started the sander, and did not count as failed.
* While a stop was under way and had sent nothing yet, the record said
  "off" already.
* A stop that set the sander's output to a safe value of 1 was taken for
  one that had switched it off.
* An "off (failed)" stayed on record after a stop that did switch the
  sander off.
* And a stop that failed left a record alone that said "off", or nothing:
  for a sander that a program on the controller had started, or somebody
  at the box's own address.

Now the record follows the command: the box's answer to the stop, and for
an output the write after the program was stopped, which is the one that
says how the stop left it. The driver keeps both by the run of the routine
(RobotDriver.note_safe_stop), and the latest stop since the last command
is the one that counts.

Everything here runs against the simulator, and the sander on the network
is the stand-in for its box (fws.testing.FakeSanderBox). No sander was
switched, and none of this was seen on a cell.
"""
from __future__ import annotations

import math
import shutil
import threading
import time
import urllib.request

import pytest
from test_a_sander_whose_off_failed_is_not_off import _off, _the_card_shows
from test_the_sanders_record_after_a_stop import (
    API,
    OUTPUT,
    _a_sander_on_an_output,
    _a_sander_on_the_network,
    _gateway,
    _sander,
    _switch_on,
    _until,
)

from fws import app as app_mod
from fws import config as config_mod
from fws import onrobot, sanding_api, stopping
from fws.testing import FakeSanderBox

BY_A_STOP = "a gateway stop"


def _stop(c) -> dict:
    r = c.post(f"{API}/motion/stop")
    assert r.status_code == 200, r.text
    return r.json()


def _last(c) -> tuple[str | None, str | None]:
    last = _sander(c)["last_command"]
    return last["commanded"], last["by"]


@pytest.fixture
def writes(fake, monkeypatch):
    """The simulator's answer to each write that switches the sander's
    output off (SetDO 3, 0). They are numbered from 1, and the write is
    refused with an error code where `writes["refuse"](number)` says so.
    `writes["hold"]`, when set, is an event the first such write waits for
    before it is answered, and `writes["held"]` is set when it waits.
    Every other call is answered as it is."""
    w: dict = {"refuse": lambda n: False, "n": 0, "hold": None,
               "held": threading.Event()}
    inner = fake._rpc._dispatch

    def dispatch(method, params):
        if (method == "SetDO"
                and [int(v) for v in params[:2]] == [OUTPUT, 0]):
            w["n"] += 1
            n = w["n"]
            if n == 1 and w["hold"] is not None:
                w["held"].set()
                w["hold"].wait(20)
            if w["refuse"](n):
                return 14
        return inner(method, params)

    monkeypatch.setattr(fake._rpc, "_dispatch", dispatch)
    return w


# --------------------------------------------------------------------------
# A sander on an output of the controller.
# --------------------------------------------------------------------------

class TestASanderOnAnOutput:
    @pytest.fixture
    def on(self, fake, tmp_path, writes):
        """A gateway with a sander on output 3, which is among the safe
        outputs, switched on. Yields the client and the lease's header."""
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        assert _last(c)[0] == "on"
        return c, h

    def test_a_stop_whose_write_the_controller_did_not_take_is_no_off(
            self, on, fake, writes):
        c, _ = on
        writes["refuse"] = lambda n: True
        before = time.time()
        out = _stop(c)
        after = time.time()
        assert out["ok"] is False
        assert "safe_outputs_after_program_stop: sander" in out["failed"]
        assert fake.state.do[OUTPUT] == 1            # it runs
        s = _sander(c)
        last = s["last_command"]
        assert (last["commanded"], last["by"]) == ("off (failed)", BY_A_STOP)
        assert before <= last["at"] <= after
        assert s["state"]["value"] == "unknown"
        assert "was not carried out" in s["state"]["source"]

    def test_the_write_after_the_program_was_stopped_is_the_one_that_counts(
            self, on, fake, writes):
        """The routine writes each safe output twice: at once, and again
        when the program is stopped, because a program can set an output
        between the two. Where the second write is not taken, the first
        does not say how the stop left the output."""
        c, _ = on
        writes["refuse"] = lambda n: n == 2
        out = _stop(c)
        assert out["failed"] == ["safe_outputs_after_program_stop: sander"]
        s = _sander(c)
        assert _last(c) == ("off (failed)", BY_A_STOP)
        assert s["state"]["value"] == "unknown"

    def test_a_stop_whose_second_write_was_taken_is_an_off(
            self, on, fake, writes):
        c, _ = on
        writes["refuse"] = lambda n: n == 1
        out = _stop(c)
        assert out["failed"] == ["safe_outputs: sander"]
        assert fake.state.do[OUTPUT] == 0
        s = _sander(c)
        assert _last(c) == ("off", BY_A_STOP)
        assert s["state"] == {
            "value": "off",
            "source": "commanded by the gateway, not read back"}

    def test_a_stop_that_has_sent_nothing_yet_has_not_switched_it_off(
            self, on, fake, writes):
        """The routine has begun and its first write is on its way. Nothing
        has switched the sander off yet, and the record does not say so."""
        c, _ = on
        writes["hold"] = threading.Event()
        stop = threading.Thread(target=lambda: _stop(c), daemon=True)
        stop.start()
        try:
            assert writes["held"].wait(10), "the stop never wrote"
            assert app_mod.driver.safe_stops_begun()[0] == 1
            assert fake.state.do[OUTPUT] == 1
            for _ in range(2):
                s = _sander(c)
                assert s["last_command"]["commanded"] == "on"
                assert s["state"]["value"] == "on"
        finally:
            writes["hold"].set()
            stop.join(20)
        assert not stop.is_alive()
        assert _last(c) == ("off", BY_A_STOP)

    def test_a_stop_that_sets_the_output_to_1_has_not_switched_it_off(
            self, fake, tmp_path, writes):
        """The settings can name 1 as the safe value of an output (a valve
        that is shut while it is on). Named for the sander's output it is
        no "off": the stop sets the output, and the sander runs on.

        The gateway starts no sander on such an output
        (tests/test_a_stop_that_would_start_the_sander.py). So the sander
        is started first here, and the safe value is another one when the
        stop comes."""
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        app_mod.settings.safety.safe_outputs = (config_mod.SafeOutput(
            kind="digital", index=OUTPUT, name="sander", safe_value=1),)
        assert _stop(c)["ok"] is True
        assert fake.state.do[OUTPUT] == 1
        s = _sander(c)
        assert s["last_command"]["commanded"] == "on"
        assert s["state"]["value"] == "on"

    def test_an_off_that_failed_gives_way_to_a_stop_that_was_taken(
            self, on, fake, writes):
        c, _ = on
        writes["refuse"] = lambda n: True
        assert _off(c)["result"].startswith("error")
        assert _last(c)[0] == "off (failed)"
        assert _last(c)[1] != BY_A_STOP
        writes["refuse"] = lambda n: False
        assert _stop(c)["ok"] is True
        assert fake.state.do[OUTPUT] == 0
        s = _sander(c)
        assert _last(c) == ("off", BY_A_STOP)
        assert s["state"]["value"] == "off"

    def test_but_not_to_a_stop_from_before_it(self, on, fake, writes):
        """A stop switched the sander off. Then a program on the controller
        sets the output, and the "off" that is sent for that is not carried
        out. The stop was before that "off": it has not made it good."""
        c, _ = on
        assert _stop(c)["ok"] is True
        assert _last(c) == ("off", BY_A_STOP)
        fake.state.do[OUTPUT] = 1          # a program on the controller
        writes["refuse"] = lambda n: True
        assert _off(c)["result"].startswith("error")
        for _ in range(2):
            s = _sander(c)
            assert s["last_command"]["commanded"] == "off (failed)"
            assert s["last_command"]["by"] != BY_A_STOP
            assert s["state"]["value"] == "unknown"

    def test_nor_does_a_restart_keep_it_from_one_that_was_taken(
            self, fake, tmp_path, writes):
        """A restart is a new process that reads the same files. Here it
        is a new gateway in the same process on a copy of the first one's
        files, so that nothing in memory carries over."""
        first, second = tmp_path / "a", tmp_path / "b"
        first.mkdir()
        c = _gateway(fake, first)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        writes["refuse"] = lambda n: True
        assert _off(c)["result"].startswith("error")
        writes["refuse"] = lambda n: False
        shutil.copytree(first, second)
        c2 = _gateway(fake, second)
        assert _last(c2)[0] == "off (failed)"
        assert _stop(c2)["ok"] is True
        assert _last(c2) == ("off", BY_A_STOP)

    def test_a_stop_that_fails_again_is_the_one_on_record(
            self, on, fake, writes):
        c, _ = on
        writes["refuse"] = lambda n: True
        _stop(c)
        first = _sander(c)["last_command"]
        time.sleep(0.05)
        _stop(c)
        second = _sander(c)["last_command"]
        assert (first["commanded"], first["by"]) == (
            "off (failed)", BY_A_STOP)
        assert (second["commanded"], second["by"]) == (
            "off (failed)", BY_A_STOP)
        assert second["at"] > first["at"]

    def test_it_is_written_down_once_and_not_each_time_somebody_asks(
            self, on, fake, writes, tmp_path):
        """The console asks about the sander every few seconds."""
        c, _ = on
        writes["refuse"] = lambda n: True
        _stop(c)
        assert _last(c) == ("off (failed)", BY_A_STOP)
        (kept,) = tmp_path.rglob(sanding_api.SANDER_STATE_FILENAME)
        written = kept.stat().st_mtime_ns
        time.sleep(0.05)
        for _ in range(3):
            assert _last(c) == ("off (failed)", BY_A_STOP)
        assert kept.stat().st_mtime_ns == written

    def test_a_stop_that_is_taken_after_one_that_failed_is_an_off(
            self, on, fake, writes):
        c, _ = on
        writes["refuse"] = lambda n: n <= 2          # the first stop's two
        assert _stop(c)["ok"] is False
        assert _last(c) == ("off (failed)", BY_A_STOP)
        before = time.time()
        assert _stop(c)["ok"] is True
        last = _sander(c)["last_command"]
        assert (last["commanded"], last["by"]) == ("off", BY_A_STOP)
        assert last["at"] >= before

    def test_one_that_fails_after_one_that_was_taken_is_the_one_on_record(
            self, on, fake, writes):
        """The first stop switched the sander off. A program on the
        controller sets the output again, and the next stop's write for
        it is not taken. Who has started the sander since the first stop
        the gateway cannot see, so the latest stop is the one that
        counts."""
        c, _ = on
        writes["refuse"] = lambda n: n > 2           # the second stop's two
        assert _stop(c)["ok"] is True
        fake.state.do[OUTPUT] = 1          # a program on the controller
        assert _stop(c)["ok"] is False
        assert fake.state.do[OUTPUT] == 1            # it runs
        s = _sander(c)
        assert _last(c) == ("off (failed)", BY_A_STOP)
        assert s["state"]["value"] == "unknown"

    def test_and_so_it_is_where_somebody_asked_in_between(
            self, on, fake, writes):
        c, _ = on
        writes["refuse"] = lambda n: n > 2
        assert _stop(c)["ok"] is True
        assert _last(c) == ("off", BY_A_STOP)
        fake.state.do[OUTPUT] = 1
        assert _stop(c)["ok"] is False
        assert _last(c) == ("off (failed)", BY_A_STOP)

    def test_a_stop_that_fails_after_an_off_is_on_record_too(
            self, on, fake, writes):
        """The sander was switched off through its own route, and a
        program on the controller has set the output since. A stop whose
        write is not taken has not switched that sander off."""
        c, _ = on
        assert _off(c)["result"] == "ok"             # write number 1
        fake.state.do[OUTPUT] = 1          # a program on the controller
        writes["refuse"] = lambda n: n > 1
        assert _stop(c)["ok"] is False
        s = _sander(c)
        assert _last(c) == ("off (failed)", BY_A_STOP)
        assert s["state"]["value"] == "unknown"

    def test_and_where_the_gateway_never_switched_the_sander(
            self, fake, tmp_path, writes):
        """Nothing is on record: the program on the controller starts the
        sander by itself, as a program for it usually does."""
        c = _gateway(fake, tmp_path)
        _a_sander_on_an_output(c)
        assert _last(c) == (None, None)
        fake.state.do[OUTPUT] = 1          # a program on the controller
        writes["refuse"] = lambda n: True
        assert _stop(c)["ok"] is False
        s = _sander(c)
        assert _last(c) == ("off (failed)", BY_A_STOP)
        assert s["state"]["value"] == "unknown"

    def test_a_stop_that_is_taken_where_nothing_was_on_record_is_an_off(
            self, fake, tmp_path, writes):
        """The gateway had commanded nothing, and so it could not say
        whether the sander ran. Now it has switched it off."""
        c = _gateway(fake, tmp_path)
        _a_sander_on_an_output(c)
        assert _last(c) == (None, None)
        assert _sander(c)["state"]["value"] == "unknown"
        before = time.time()
        assert _stop(c)["ok"] is True
        after = time.time()
        s = _sander(c)
        last = s["last_command"]
        assert (last["commanded"], last["by"]) == ("off", BY_A_STOP)
        assert before <= last["at"] <= after
        assert s["state"]["value"] == "off"

    def test_an_off_that_went_through_keeps_who_said_so_and_when(
            self, fake, tmp_path, writes):
        """A stop that is taken after it has switched off what the record
        says was off already."""
        c = _gateway(fake, tmp_path)
        _a_sander_on_an_output(c)
        assert _off(c)["result"] == "ok"
        mine = _sander(c)["last_command"]
        assert mine["by"] != BY_A_STOP
        assert _stop(c)["ok"] is True
        assert _sander(c)["last_command"] == mine

    def test_the_card_says_that_it_may_still_spin(
            self, on, fake, writes, tmp_path):
        c, _ = on
        writes["refuse"] = lambda n: True
        _stop(c)
        assert _the_card_shows(tmp_path, _sander(c)) == {
            "cls": "tag bad", "text": "state UNKNOWN",
            "why": ['The last "off" was not carried out. It may still be '
                    "spinning: check it by eye before anyone goes near it, "
                    "and press Stop again."]}


# --------------------------------------------------------------------------
# A sander on the network.
# --------------------------------------------------------------------------

class TestASanderOnTheNetwork:
    @pytest.fixture
    def box(self):
        with FakeSanderBox(feed_interval_s=0.03) as b:
            yield b

    @pytest.fixture
    def cell(self, fake, tmp_path, box, monkeypatch):
        """A gateway with a sander on the network that stands. Yields the
        client and the lease's header."""
        monkeypatch.setattr(sanding_api, "SANDER_OFF_CONFIRM_S", 0.2)
        c = _gateway(fake, tmp_path, safe_outputs=())
        return c, _a_sander_on_the_network(c, box.port)

    @pytest.fixture
    def on(self, cell, box):
        """The same, with the sander running."""
        c, h = cell
        _switch_on(c, h, speed_rpm=3000)
        assert box.running
        return c, h

    def test_a_stop_that_the_box_did_not_take_is_no_off(self, on, box):
        c, _ = on
        box.answer_commands = False
        before = time.time()
        out = _stop(c)
        after = time.time()
        assert str(out["results"]["SanderStop"]).startswith("error")
        assert box.running
        s = _sander(c)
        last = s["last_command"]
        assert (last["commanded"], last["by"]) == ("off (failed)", BY_A_STOP)
        assert before <= last["at"] <= after
        assert s["state"]["value"] == "on"           # so says its feed

    def test_a_stop_that_the_box_took_is_an_off(self, on, box):
        c, _ = on
        assert _stop(c)["results"]["SanderStop"] == "ok"
        assert not box.running
        assert _last(c) == ("off", BY_A_STOP)

    def test_a_stop_that_the_box_took_is_on_record_where_nothing_was(
            self, cell, box):
        """The gateway has not started the sander: it was started at the
        box's own address. A stop that the box takes has switched it off,
        and the record says who did."""
        c, _ = cell
        urllib.request.urlopen(
            f"http://{box.host}:{box.port}/api/dc/sdr/start/0/3000",
            timeout=2.0).close()
        assert _until(lambda: _sander(c)["state"]["value"] == "on", 3.0)
        assert _last(c) == (None, None)
        assert _stop(c)["results"]["SanderStop"] == "ok"
        assert not box.running
        assert _last(c) == ("off", BY_A_STOP)

    def test_the_next_stop_that_cannot_reach_it_is_a_failed_stop_too(
            self, on, box):
        """The box drops off the network while the sander runs. A stop
        cannot reach it, the console asks about the sander, and a second
        stop cannot reach it either. That one used to say that the gateway
        had not started the sander."""
        c, _ = on
        box.close()
        first = stopping.safe_stop(app_mod.driver, ())
        assert str(first["results"]["SanderStop"]).startswith("error")
        _sander(c)                              # somebody asks
        assert _until(lambda: not _sander(c)["live"]["fresh"], 6.0)
        second = stopping.safe_stop(app_mod.driver, ())
        assert str(second["results"]["SanderStop"]).startswith("error"), (
            second)
        assert "SanderStop" in second["failed"] and second["ok"] is False

    def test_a_stop_that_reaches_it_after_one_that_did_not_is_an_off(
            self, on, box):
        c, _ = on
        box.answer_commands = False
        _stop(c)
        assert _last(c) == ("off (failed)", BY_A_STOP)
        box.answer_commands = True
        assert _stop(c)["results"]["SanderStop"] == "ok"
        assert not box.running
        assert _last(c) == ("off", BY_A_STOP)

    def test_an_off_that_failed_gives_way_to_a_stop_that_the_box_took(
            self, on, box):
        c, _ = on
        box.answer_commands = False
        assert _off(c)["result"].startswith("error")
        assert _last(c)[0] == "off (failed)"
        box.answer_commands = True
        assert _stop(c)["results"]["SanderStop"] == "ok"
        assert not box.running
        assert _last(c) == ("off", BY_A_STOP)
        # And so says its feed, once that has caught up.
        assert _until(lambda: _sander(c)["state"]["value"] == "off", 3.0)

    def test_but_not_to_a_stop_from_before_it(self, on, box):
        """A stop switched the sander off. It is started again at the box's
        own address, which the gateway has no part in, and the "off" that
        is sent for that does not reach the box."""
        c, _ = on
        assert _stop(c)["results"]["SanderStop"] == "ok"
        assert _last(c) == ("off", BY_A_STOP)
        urllib.request.urlopen(
            f"http://{box.host}:{box.port}/api/dc/sdr/start/0/3000",
            timeout=2.0).close()
        assert box.running
        box.answer_commands = False
        assert _off(c)["result"].startswith("error")
        for _ in range(2):
            last = _sander(c)["last_command"]
            assert last["commanded"] == "off (failed)"
            assert last["by"] != BY_A_STOP

    def test_a_late_answer_to_a_stop_from_before_the_on_is_none_to_the_next(
            self, cell, box, monkeypatch):
        """A stop tells the box to stop, and the box is slow to answer:
        the routine has given up on it and ended. The sander is started.
        The next stop cannot reach the box. Then the answer to the first
        one comes in after all. It says nothing about the sander that was
        started after that stop was sent: the box is told to stop under
        the run of the routine that sent it, read before it is sent."""
        c, h = cell
        answered, late, n = threading.Event(), threading.Event(), []
        real = onrobot.OnRobotSander.stop

        def stop(self, timeout_s=None):
            n.append(1)
            first = len(n) == 1
            out = real(self, timeout_s)          # the box has it
            if first:
                answered.wait(20)                # its answer takes its time
                late.set()
            return out

        monkeypatch.setattr(onrobot.OnRobotSander, "stop", stop)
        monkeypatch.setattr(stopping, "FIRST_ON_STOP_WAIT_S", 0.1)
        try:
            gave_up = stopping.safe_stop(app_mod.driver, ())
            assert "no answer" in gave_up["results"]["SanderStop"]
            _switch_on(c, h, speed_rpm=3000)
            assert box.running
            box.answer_commands = False
            out = stopping.safe_stop(app_mod.driver, ())
            assert str(out["results"]["SanderStop"]).startswith("error")
        finally:
            answered.set()
        assert late.wait(10)
        time.sleep(0.2)                  # what the answer leads to is noted
        assert box.running
        s = _sander(c)
        assert _last(c) == ("off (failed)", BY_A_STOP)
        assert s["state"]["value"] == "on"

    def test_a_stop_that_cannot_reach_a_sander_that_stands_notes_nothing(
            self, on, box):
        """The sander was switched off, and then its box drops off the
        network. A stop that cannot reach it has nothing to stop: it is
        no failed stop, and it leaves the record as it is. A cell whose
        box is switched off for the night would have every stop fail
        from then on."""
        c, _ = on
        assert _off(c)["result"] == "ok"
        mine = _sander(c)["last_command"]
        box.close()
        for _ in range(2):
            out = stopping.safe_stop(app_mod.driver, ())
            assert "not reached" in out["results"]["SanderStop"]
            assert "SanderStop" not in out["failed"]
            assert _sander(c)["last_command"] == mine

    def test_nor_does_one_after_a_stop_that_nobody_has_asked_about(
            self, on, box):
        """A stop switched the sander off and nobody has asked about it
        since, so the record still says "on" when the box drops off the
        network and the next stop cannot reach it. That stop reads the
        record as the one before left it."""
        c, _ = on
        first = stopping.safe_stop(app_mod.driver, ())
        assert first["results"]["SanderStop"] == "ok"
        assert not box.running
        time.sleep(0.3)                  # its feed has said that it stands
        box.close()
        out = stopping.safe_stop(app_mod.driver, ())
        assert "not reached" in out["results"]["SanderStop"], out
        assert "SanderStop" not in out["failed"]
        assert _last(c) == ("off", BY_A_STOP)

    def test_a_stop_that_fails_for_a_sander_somebody_else_started_is_noted(
            self, cell, box):
        """The gateway has not started the sander: it was started at the
        box's own address. Its feed shows it running, so a stop that
        cannot reach the box has failed. And so has the next one, when
        the feed is gone as well: by then only the record says that a
        sander was left running."""
        c, _ = cell
        urllib.request.urlopen(
            f"http://{box.host}:{box.port}/api/dc/sdr/start/0/3000",
            timeout=2.0).close()
        assert _until(lambda: _sander(c)["state"]["value"] == "on", 3.0)
        assert _last(c) == (None, None)
        box.answer_commands = False
        first = stopping.safe_stop(app_mod.driver, ())
        assert str(first["results"]["SanderStop"]).startswith("error")
        assert box.running
        assert _last(c) == ("off (failed)", BY_A_STOP)
        box.close()
        assert _until(lambda: not _sander(c)["live"]["fresh"], 6.0)
        second = stopping.safe_stop(app_mod.driver, ())
        assert str(second["results"]["SanderStop"]).startswith("error"), (
            second)
        assert "SanderStop" in second["failed"]

    def test_the_card_says_that_it_may_still_spin(self, on, box, tmp_path):
        c, _ = on
        box.close()
        stopping.safe_stop(app_mod.driver, ())
        assert _until(lambda: not _sander(c)["live"]["fresh"], 6.0)
        shown = _the_card_shows(tmp_path, _sander(c))
        assert (shown["cls"], shown["text"]) == ("tag bad", "state UNKNOWN")
        assert len(shown["why"]) == 2, shown["why"]
        feed, record = shown["why"]
        assert feed.startswith("The sander's status feed is not answering")
        assert record.startswith('The last "off" was not carried out.')


# --------------------------------------------------------------------------
# What the driver keeps of the runs of the stop routine.
# --------------------------------------------------------------------------

def _safe(index=OUTPUT, value=0.0, kind="digital"):
    return config_mod.SafeOutput(kind=kind, index=index, name="sander",
                                 safe_value=value)


def _left(d, index=OUTPUT, value=0, kind="digital"):
    return d.safe_stops_left(stopping.safe_output(kind, index, value))


class TestWhatTheDriverKeepsOfARun:
    @pytest.fixture
    def d(self, fake, tmp_path, writes):
        _gateway(fake, tmp_path)
        return app_mod.driver

    def test_nothing_before_the_first_run(self, d):
        assert _left(d) == (None, None)
        assert d.safe_stops_left("a tool") == (None, None)

    def test_the_latest_run_that_left_it_so_and_the_latest_that_did_not(
            self, d, writes):
        stopping.safe_stop(d, (_safe(),))
        first = d.safe_stops_begun()
        assert first[0] == 1
        assert _left(d) == (first, None)
        writes["refuse"] = lambda n: True
        stopping.safe_stop(d, (_safe(),))
        second = d.safe_stops_begun()
        assert second[0] == 2
        assert _left(d) == (first, second)

    def test_one_note_for_a_run_and_it_is_the_second_write(self, d, writes):
        writes["refuse"] = lambda n: n == 2
        stopping.safe_stop(d, (_safe(),))
        assert _left(d) == (None, d.safe_stops_begun())

    def test_an_output_is_kept_by_the_value_that_was_written(self, d):
        stopping.safe_stop(d, (_safe(value=1.0),))
        assert _left(d, value=0) == (None, None)
        assert _left(d, value=1) == (d.safe_stops_begun(), None)

    def test_and_by_its_kind_and_its_number(self, d):
        stopping.safe_stop(d, (_safe(index=5), _safe(index=2, kind="analog"),
                               _safe(index=1, kind="tool_digital")))
        run = d.safe_stops_begun()
        assert _left(d, index=5) == (run, None)
        assert _left(d, index=2, kind="analog") == (run, None)
        assert _left(d, index=1, kind="tool_digital") == (run, None)
        assert _left(d) == (None, None)
        assert _left(d, index=5, kind="analog") == (None, None)

    def test_an_output_is_noted_at_the_value_as_it_was_written(self, d):
        """A digital output is written as a whole number, so a safe value
        of 0.4 leaves it at 0."""
        stopping.safe_stop(d, (_safe(value=0.4),))
        assert _left(d, value=0) == (d.safe_stops_begun(), None)

    @pytest.mark.parametrize("kind", ["digital", "analog"])
    def test_a_value_that_no_output_can_be_set_to_is_not_kept(self, d, kind):
        """Such a value is not sent, so there is nothing to note. (As a
        name it would be a new one each time: NaN equals nothing.) The
        outputs after it are noted as they are written."""
        nan = config_mod.SafeOutput.model_construct(
            kind=kind, index=2, safe_value=math.nan, name="first")
        for _ in range(3):
            assert stopping.safe_stop(d, (nan, _safe()))["ok"] is False
        assert list(d._left_by_safe_stops) == [
            stopping.safe_output("digital", OUTPUT, 0)]
        assert _left(d) == (d.safe_stops_begun(), None)

    def test_what_is_noted_outside_the_routine_is_not_kept(self, d):
        """Switching a tool off is one call of the stop path and no
        routine, and the routine that stops the program and nothing else
        makes nothing safe (RobotDriver.a_stop). A run that has ended on
        this thread is not the one either."""
        with d.a_stop(safe_stop=True):
            pass
        d.set_safe_digital(OUTPUT, 0)
        d.note_safe_stop("a tool", True)
        with d.a_stop():
            d.note_safe_stop("a tool", False)
        assert d.safe_stops_left("a tool") == (None, None)
        assert _left(d) == (None, None)

    def test_a_routine_inside_the_run_leaves_the_run_as_it_is(self, d):
        """Stopping the program again from inside the run (a step that
        calls stopping.stop_program) is a routine of its own on the same
        thread. What the run notes after it is still the run's."""
        with d.a_stop(safe_stop=True):
            run = d.safe_stops_begun()
            with d.a_stop():
                pass
            d.note_safe_stop("a tool", True)
        assert d.safe_stops_left("a tool") == (run, None)

    def test_a_run_notes_under_its_own_number(self, d):
        """Two runs at once, on two threads. What the first notes when
        the second has begun is still the first one's."""
        inside, go = threading.Event(), threading.Event()

        def first():
            with d.a_stop(safe_stop=True):
                inside.set()
                go.wait(10)
                d.note_safe_stop("a tool", True)

        t = threading.Thread(target=first, daemon=True)
        t.start()
        assert inside.wait(10)
        one = d.safe_stops_begun()
        with d.a_stop(safe_stop=True):
            two = d.safe_stops_begun()
            d.note_safe_stop("a tool", False)
        go.set()
        t.join(10)
        assert (one[0], two[0]) == (1, 2)
        assert d.safe_stops_left("a tool") == (one, two)

    def test_a_late_note_of_an_earlier_run_does_not_replace_a_later_one(
            self, d):
        with d.a_stop(safe_stop=True):
            one = d.safe_stops_begun()
        with d.a_stop(safe_stop=True):
            two = d.safe_stops_begun()
            d.note_safe_stop("a tool", True)
            d.note_safe_stop("a tool", False)
        d.note_safe_stop("a tool", True, one)
        d.note_safe_stop("a tool", False, one)
        assert d.safe_stops_left("a tool") == (two, two)

    def test_a_step_with_a_thread_to_itself_says_which_run_it_was(self, d):
        """A tool on its own network is told to stop on a thread of its
        own (stopping.FIRST_ON_STOP), which is in no routine."""
        with d.a_stop(safe_stop=True):
            run = d.safe_stops_begun()
        t = threading.Thread(
            target=lambda: d.note_safe_stop("a tool", False, run))
        t.start()
        t.join(10)
        assert d.safe_stops_left("a tool") == (None, run)

    def test_a_driver_that_cannot_keep_it_costs_the_stop_nothing(
            self, d, monkeypatch):
        """A stand-in for a driver in a test, or a driver from before this
        was kept, has no such note. The routine runs as it did."""
        monkeypatch.delattr(type(d), "note_safe_stop")
        out = stopping.safe_stop(d, (_safe(),))
        assert out["ok"] is True, out
        assert out["results"]["safe_outputs_after_program_stop"] == [
            {"output": "sander", "commanded": 0.0, "result": "ok"}]
