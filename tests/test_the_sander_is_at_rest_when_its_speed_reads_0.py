"""A sander is at rest when its speed reads 0, not when its box says stopped.

The feed of an OnRobot Compute Box has a flag `motor_stopped` and a speed,
`current_rpm`. The gateway took the flag for a motor that stands: the
answer to an "off" was called confirmed "when its motor stands", the
console's card read "stopped" in the green of a tag that is in order and
said "Sander is stopped.", and the gateway's own page read "stopped" in the
grey of a sander that stands.

On a cell with an OnRobot Sander that had run at its set speed of 4000 rpm
with the pad in the air, the answers to two "off"s read `stopped` true,
`running` false and `ramping` false at 1939 rpm (28 Dec 2026) and at
3689 rpm (31 Dec 2026), each 0.07 s after the request. A recording with a
reading every 0.2 s read 14 and 33 rpm 0.3 s after the "off" and 0 rpm
0.5 s after it. So the flag says that the box took the stop, and the pad
can still turn.

What is held here: `at_rest` is true only while the feed is fresh, says
stopped and reads 0 rpm; the answer to an "off" comes when the box says
stopped, as before, and says whether the pad was at rest then; and both
pages show a pad that still turns as one.

`at_rest` is what the sander's own feed reads. It keeps nobody from the
pad and is no safety function.

A gateway before 0.1.0a30 gives no `at_rest`. The card's module is a plain
file, so a page can carry it and talk to such a gateway. The card then
works `at_rest` out from the feed's two values, by the gateway's rule.

Everything here runs against the simulator and the stand-in for the
sander's box (fws.testing.FakeSanderBox), whose run-down is a choice: the
speed falls in a straight line. No sander was switched for it.
"""
from __future__ import annotations

import copy
import json
import pathlib
import re
import shutil
import subprocess
import time

import pytest
from test_a_sander_whose_off_failed_is_not_off import (
    _node,
    _the_card_shows,
    _the_page_shows,
)
from test_the_sanders_record_after_a_stop import (
    P,
    _a_sander_on_an_output,
    _a_sander_on_the_network,
    _gateway,
    _sander,
    _switch_on,
    _until,
)

from fws import onrobot, sanding_api
from fws.testing import FakeSanderBox
from fws_console import WEB

API = "/api/v1"
PAGE = pathlib.Path(sanding_api.__file__).parent / "ui" / "sanding.html"
#: Longer than any test here takes: a pad that turns for the whole of it.
LONG = 60.0


@pytest.fixture
def box():
    with FakeSanderBox(feed_interval_s=0.03) as b:
        yield b


def _values(box):
    return box.message()["devices"][0]["variable"]


def _message(**variable):
    """One feed message with the sander's values as given."""
    return {"devices": [{
        "deviceId": 0, "deviceType": 16, "constants": {},
        "variable": {"error_flags": 0, "warning": 0, **variable}}]}


#: The values in the answer to the "off" of 28 Dec 2026, as the gateway
#: read them from the feed.
AS_SEEN = dict(motor_stopped=True, motor_running=False,
               motor_ramping_up=False, motor_ramping_down=False,
               current_rpm=1939, target_rpm=4000)


def _heard(**variable):
    """What the gateway's link says of one feed message."""
    link = onrobot.OnRobotSander("127.0.0.1", 9, feed=False)
    assert link.feed_message(_message(**variable))
    return link.status()


# --------------------------------------------------------------------------
# The stand-in does what the box was seen to do.
# --------------------------------------------------------------------------

class TestTheStandInsRunDown:
    def test_it_says_stopped_at_once_while_the_speed_still_falls(self, box):
        link = onrobot.OnRobotSander(box.host, box.port, feed=False)
        link.start(4000)
        box.run_down_s = LONG
        link.stop()
        v = _values(box)
        assert v["motor_stopped"] is True            # as recorded
        assert v["motor_running"] is False
        assert v["motor_ramping_down"] is False
        assert v["motor_ramping_up"] is False
        assert 0 < v["current_rpm"] <= 4000 and v["target_rpm"] == 4000
        assert box.running is False and 0 < box.rpm <= 4000

    def test_and_the_speed_reads_0_when_the_run_down_is_over(self, box):
        link = onrobot.OnRobotSander(box.host, box.port, feed=False)
        link.start(4000)
        box.run_down_s = 0.3
        link.stop()
        assert _until(lambda: _values(box)["current_rpm"] == 0, 5.0)
        assert _values(box)["motor_stopped"] is True and box.rpm == 0


# --------------------------------------------------------------------------
# What the link makes of one message of the feed.
# --------------------------------------------------------------------------

class TestWhatTheLinkReads:
    def test_a_box_that_says_stopped_at_1939_rpm_is_not_at_rest(self):
        st = _heard(**AS_SEEN)
        assert st["fresh"] is True
        assert (st["stopped"], st["running"], st["ramping"]) == (
            True, False, False)
        assert st["current_rpm"] == 1939
        assert st["at_rest"] is False

    def test_a_box_that_says_stopped_at_0_rpm_is(self):
        st = _heard(**{**AS_SEEN, "current_rpm": 0})
        assert st["stopped"] is True and st["at_rest"] is True

    def test_a_sander_that_was_started_is_not_while_it_still_reads_0(self):
        """The answer to an "on" on that cell: running and ramping, at
        0 rpm."""
        st = _heard(motor_stopped=False, motor_running=True,
                    motor_ramping_up=True, motor_ramping_down=False,
                    current_rpm=0, target_rpm=4000)
        assert st["current_rpm"] == 0 and st["at_rest"] is False

    @pytest.mark.parametrize("speed", [
        None, "0", True, float("nan"), float("inf")],
        ids=["none", "text", "yes", "not a number", "without end"])
    def test_stopped_with_a_speed_that_cannot_be_read_is_not_known(
            self, speed):
        st = _heard(**{**AS_SEEN, "current_rpm": speed})
        assert st["stopped"] is True and st["at_rest"] is None

    def test_a_message_without_a_speed_is_not_known(self):
        values = {k: v for k, v in AS_SEEN.items() if k != "current_rpm"}
        assert _heard(**values)["at_rest"] is None

    def test_any_speed_but_0_is_a_pad_that_turns(self):
        for speed in (1, 0.5, 14, -3):
            st = _heard(**{**AS_SEEN, "current_rpm": speed})
            assert st["at_rest"] is False, speed

    def test_what_the_feed_said_a_while_ago_says_nothing_of_now(self):
        link = onrobot.OnRobotSander("127.0.0.1", 9, feed=False)
        assert link.feed_message(_message(**{**AS_SEEN, "current_rpm": 0}))
        assert link.status()["at_rest"] is True
        time.sleep(0.05)
        old = link.status(max_age_s=0.01)
        assert old["fresh"] is False and old["stopped"] is True
        assert old["current_rpm"] == 0               # history, as before
        assert old["at_rest"] is None

    def test_nor_does_a_feed_that_was_never_heard(self):
        link = onrobot.OnRobotSander("127.0.0.1", 9, feed=False)
        st = link.status()
        assert st["fresh"] is False and st["at_rest"] is None


# --------------------------------------------------------------------------
# The routes.
# --------------------------------------------------------------------------

def _off(c):
    t0 = time.monotonic()
    r = c.post(f"{P}/sander/off")
    took = time.monotonic() - t0
    assert r.status_code == 200, r.text
    return r.json(), took


class TestTheRoutes:
    def test_an_off_is_answered_when_the_box_says_stopped(
            self, fake, tmp_path, box):
        """As on the cell: 0.07 s after the request, at 1939 rpm. It does
        not wait for the pad."""
        c = _gateway(fake, tmp_path, safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=4000)
        box.run_down_s = LONG
        body, took = _off(c)
        assert body["result"] == "ok" and body["confirmed"] is True
        assert took < 2.0, f"the off was answered after {took:.1f} s"
        live = body["live"]
        assert live["stopped"] is True and live["running"] is False
        assert live["ramping"] is False
        assert 0 < live["current_rpm"] <= 4000

    def test_and_it_says_that_the_pad_was_not_at_rest_then(
            self, fake, tmp_path, box):
        c = _gateway(fake, tmp_path, safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=4000)
        box.run_down_s = LONG
        body, _ = _off(c)
        assert body["confirmed"] is True
        assert body["live"]["at_rest"] is False
        assert body["at_rest"] is False

    def test_an_off_for_a_sander_that_stands_says_at_rest(
            self, fake, tmp_path, box):
        c = _gateway(fake, tmp_path, safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=4000)
        body, _ = _off(c)                            # it stands at once
        assert body["confirmed"] is True and body["at_rest"] is True
        assert body["live"]["current_rpm"] == 0

    def test_the_state_reads_off_and_not_at_rest_while_the_pad_turns(
            self, fake, tmp_path, box):
        c = _gateway(fake, tmp_path, safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=4000)
        box.run_down_s = LONG
        _off(c)
        s = _sander(c)
        assert s["state"]["value"] == "off"          # the box's word
        assert s["state"]["at_rest"] is False
        assert s["live"]["at_rest"] is False
        assert s["live"]["current_rpm"] > 0

    def test_and_at_rest_once_the_speed_reads_0(self, fake, tmp_path, box):
        c = _gateway(fake, tmp_path, safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=4000)
        box.run_down_s = 2.0          # room for a slow machine's "off"
        body, _ = _off(c)
        assert body["at_rest"] is False
        assert _until(lambda: _sander(c)["state"]["at_rest"] is True, 8.0)
        s = _sander(c)
        assert s["state"]["value"] == "off"
        assert s["live"]["current_rpm"] == 0 and s["live"]["at_rest"] is True

    def test_a_sander_that_was_never_started_is_at_rest(
            self, fake, tmp_path, box):
        c = _gateway(fake, tmp_path, safe_outputs=())
        _a_sander_on_the_network(c, box.port)
        s = _sander(c)
        assert s["state"]["value"] == "off" and s["state"]["at_rest"] is True

    def test_a_sander_that_runs_is_not(self, fake, tmp_path, box):
        c = _gateway(fake, tmp_path, safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=4000)
        s = _sander(c)
        assert s["state"]["value"] == "on" and s["state"]["at_rest"] is False

    def test_a_feed_that_does_not_answer_says_nothing_of_rest(
            self, fake, tmp_path, box):
        """Its last word was a sander that stood. That is history."""
        c = _gateway(fake, tmp_path, safe_outputs=())
        _a_sander_on_the_network(c, box.port)
        assert _sander(c)["state"]["at_rest"] is True
        box.feed_paused = True
        assert _until(lambda: not _sander(c)["live"]["fresh"], 6.0)
        s = _sander(c)
        assert s["state"]["value"] == "unknown"
        assert s["state"]["at_rest"] is None
        assert s["live"]["at_rest"] is None

    def test_a_sander_on_an_output_cannot_be_read(self, fake, tmp_path):
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        assert _sander(c)["state"]["at_rest"] is None
        body, _ = _off(c)
        assert body["result"] == "ok" and "live" not in body
        assert body["at_rest"] is None
        s = _sander(c)
        assert s["state"]["value"] == "off" and s["state"]["at_rest"] is None

    def test_the_record_of_an_off_keeps_what_the_speed_read(
            self, fake, tmp_path, box):
        c = _gateway(fake, tmp_path, safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=4000)
        box.run_down_s = LONG
        body, _ = _off(c)
        ev = c.get(f"{API}/events?action=sanding.sander.off").json()
        entry = ev["events"][0]
        assert entry["confirmed"] is True and entry["at_rest"] is False
        assert entry["current_rpm"] == body["live"]["current_rpm"] > 0


# --------------------------------------------------------------------------
# What a person sees: the console's card and the gateway's own page, each
# given the gateway's answer as it came.
# --------------------------------------------------------------------------

def _dir(tmp_path, name):
    d = tmp_path / name
    d.mkdir()
    return d


@pytest.fixture
def turning(fake, tmp_path, box):
    """A gateway whose sander was switched off and whose pad still turns.
    Yields the client and the answer to that "off"."""
    c = _gateway(fake, _dir(tmp_path, "data"), safe_outputs=())
    h = _a_sander_on_the_network(c, box.port)
    _switch_on(c, h, speed_rpm=4000)
    box.run_down_s = LONG
    body, _ = _off(c)
    return c, body


def _rpm(n):
    return f"{round(n):,} rpm"


class TestTheConsolesCard:
    def test_a_pad_that_still_turns_is_not_shown_as_stopped(
            self, turning, tmp_path):
        c, _ = turning
        s = _sander(c)
        shown = _the_card_shows(_dir(tmp_path, "a"), s)
        assert shown["cls"] == "tag warn"
        assert shown["text"] == (
            f"OFF, STILL TURNING {_rpm(s['live']['current_rpm'])}")

    def test_a_sander_at_rest_is(self, fake, tmp_path, box):
        c = _gateway(fake, _dir(tmp_path, "data"), safe_outputs=())
        _a_sander_on_the_network(c, box.port)
        shown = _the_card_shows(_dir(tmp_path, "a"), _sander(c))
        assert (shown["cls"], shown["text"]) == ("tag ok", "stopped")

    def test_a_sander_that_runs_reads_as_it_did(self, fake, tmp_path, box):
        c = _gateway(fake, _dir(tmp_path, "data"), safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=4000)
        shown = _the_card_shows(_dir(tmp_path, "a"), _sander(c))
        assert (shown["cls"], shown["text"]) == (
            "tag warn", "RUNNING 4,000 rpm")

    def test_stopped_without_a_speed_is_neither(self, turning, tmp_path):
        c, _ = turning
        s = _sander(c)
        s["live"].update(current_rpm=None, at_rest=None)
        s["state"]["at_rest"] = None
        shown = _the_card_shows(_dir(tmp_path, "a"), s)
        assert (shown["cls"], shown["text"]) == (
            "tag", "off, speed not read")


def _said(tmp_path, call):
    """What sander.js answers for `call`, a call of one of its functions
    as JavaScript."""
    work = _dir(tmp_path, "said")
    for module in ("sander.js", "ui.js", "words.js"):
        shutil.copy(WEB / "js" / module, work / module)
    (work / "package.json").write_text('{"type": "module"}')
    (work / "run.js").write_text(
        "const m = await import('./sander.js');\n"
        f"console.log(JSON.stringify(m.{call}));\n")
    return json.loads(subprocess.run(
        [_node(), "run.js"], cwd=work, check=True, capture_output=True,
        text=True).stdout)


def _after_stop_is_pressed(tmp_path, answer, state):
    """What the card's Stop says for the gateway's answer to the "off":
    what it shows as a toast and what it writes to the log. The card's own
    module is run by node, with stand-ins for the page's elements."""
    work = _dir(tmp_path, "pressed")
    for module in ("sander.js", "ui.js", "words.js"):
        shutil.copy(WEB / "js" / module, work / module)
    (work / "package.json").write_text('{"type": "module"}')
    (work / "run.js").write_text(
        "const made = {};\n"
        "const element = () => ({ className: '', textContent: '',\n"
        "  innerHTML: '', value: '', disabled: false, hidden: false,\n"
        "  dataset: {}, title: '' });\n"
        "const host = { hidden: false, innerHTML: '', closest: () => null,\n"
        "  querySelector: (sel) => (made[sel] ??= element()) };\n"
        "globalThis.document = { hidden: false, dispatchEvent() {} };\n"
        "const { sanderCard } = await import('./sander.js');\n"
        "const toasts = [], logs = [];\n"
        f"const api = {{ get: async () => ({json.dumps(state)}),\n"
        f"  post: async () => ({json.dumps(answer)}) }};\n"
        "const card = sanderCard(host, api,\n"
        "  (text, kind) => logs.push([text, kind]),\n"
        "  (text, kind) => toasts.push([text, kind]));\n"
        "await card.refresh();\n"
        "await made['#sd-off'].onclick();\n"
        "console.log(JSON.stringify({ toasts, logs }));\n"
        "process.exit(0);\n")
    return json.loads(subprocess.run(
        [_node(), "run.js"], cwd=work, check=True, capture_output=True,
        text=True).stdout)


class TestWhatStopSays:
    def test_a_pad_that_still_turns_is_not_said_to_be_stopped(
            self, turning, tmp_path):
        c, off = turning
        speed = _rpm(off["live"]["current_rpm"])
        said = _after_stop_is_pressed(tmp_path, off, _sander(c))
        assert said["toasts"] == [[
            f"Sander is switched off. Its pad still turns at {speed}: "
            "wait until the card reads stopped.", "warn"]]
        assert said["logs"] == [[
            f"sander switched off, still turning at {speed}", "warn"]]

    def test_a_sander_at_rest_is(self, fake, tmp_path, box):
        c = _gateway(fake, _dir(tmp_path, "data"), safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=4000)
        off, _ = _off(c)
        said = _after_stop_is_pressed(tmp_path, off, _sander(c))
        assert said["toasts"] == [["Sander is stopped.", "ok"]]
        assert said["logs"] == [["sander stopped", "ok"]]

    def test_a_speed_that_was_not_read_is_said(self, turning, tmp_path):
        c, off = turning
        off["live"].update(current_rpm=None, at_rest=None)
        off["at_rest"] = None
        said = _after_stop_is_pressed(tmp_path, off, _sander(c))
        assert said["toasts"] == [[
            "Sander is switched off. Its speed was not read: wait until "
            "the pad stands.", "warn"]]
        assert said["logs"] == [[
            "sander switched off, speed not read", "warn"]]

    def test_a_sander_on_an_output_is_switched_off_and_no_more(
            self, fake, tmp_path):
        """No speed is read from it, so nothing says that it stands. The
        controller took the "off", and that is no warning: the words say
        what is left to do."""
        c = _gateway(fake, _dir(tmp_path, "data"))
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        off, _ = _off(c)
        said = _after_stop_is_pressed(tmp_path, off, _sander(c))
        assert said["toasts"] == [[
            "Sander is switched off. Its speed is not read on this cell: "
            "wait until the pad stands.", "ok"]]
        assert said["logs"] == [["sander switched off", "ok"]]

    def test_an_off_that_was_not_confirmed_reads_as_it_did(
            self, turning, tmp_path):
        c, off = turning
        off["confirmed"] = False
        said = _after_stop_is_pressed(tmp_path, off, _sander(c))
        assert said["toasts"] == [[
            "Stop was sent, but the sander has not confirmed it. Check the "
            "sander.", "err"]]
        assert said["logs"] == [["sander stop sent, not confirmed", "err"]]


class TestWhatStartSays:
    """The answer to an "on" on that cell was confirmed while the feed read
    0 rpm and ramping. The card said "Sander is running at 4,000 rpm."."""

    def test_a_confirmed_on_says_the_speed_that_was_set(self, tmp_path):
        said = _said(tmp_path, "onSaid({confirmed: true}, 4000)")
        assert said == {
            "toast": "Sander is on, set to 4,000 rpm.",
            "log": "sander started at 4,000 rpm"}

    def test_one_that_was_not_confirmed_reads_as_it_did(self, tmp_path):
        said = _said(tmp_path, "onSaid({confirmed: false}, 4000)")
        assert said == {
            "toast": "Start was sent, but the sander has not confirmed it.",
            "log": "sander started at 4,000 rpm (not confirmed by the "
                   "sander)"}

    def test_the_card_says_it_in_those_words(self):
        source = (WEB / "js" / "sander.js").read_text()
        assert "onSaid(r, speed)" in source
        assert "Sander is running at" not in source


class TestHowOftenTheCardAsks:
    """Once a second while the pad turns, so that the tag follows it down
    to "stopped"."""

    @pytest.mark.parametrize("live, turns", [
        ({"fresh": True, "stopped": False, "at_rest": False}, True),
        ({"fresh": True, "stopped": True, "at_rest": False}, True),
        ({"fresh": True, "stopped": True, "at_rest": True}, False),
        ({"fresh": True, "stopped": True, "at_rest": None}, False),
        ({"fresh": False, "stopped": True, "at_rest": None}, False),
        (None, False),
    ], ids=["running", "switched off and turning", "at rest",
            "no speed", "no feed", "no link"])
    def test_it_asks_each_second_while_the_pad_turns(
            self, tmp_path, live, turns):
        assert _said(tmp_path, f"stillTurns({json.dumps(live)})") is turns

    def test_the_cards_timer_goes_by_that(self):
        source = (WEB / "js" / "sander.js").read_text()
        assert "stillTurns(last && last.live)" in source


class TestTheGatewaysOwnPage:
    def test_a_pad_that_still_turns_is_not_shown_as_stopped(
            self, turning, tmp_path):
        c, _ = turning
        s = _sander(c)
        shown = _the_page_shows(tmp_path, s)
        assert shown["cls"] == "pill warn"
        assert shown["text"] == (
            f"off, still turning at {round(s['live']['current_rpm'])} rpm")

    def test_a_sander_at_rest_is(self, fake, tmp_path, box):
        c = _gateway(fake, _dir(tmp_path, "data"), safe_outputs=())
        _a_sander_on_the_network(c, box.port)
        shown = _the_page_shows(tmp_path, _sander(c))
        assert (shown["cls"], shown["text"]) == ("pill idle", "stopped")

    def test_a_sander_that_runs_reads_as_it_did(self, fake, tmp_path, box):
        c = _gateway(fake, _dir(tmp_path, "data"), safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=4000)
        shown = _the_page_shows(tmp_path, _sander(c))
        assert (shown["cls"], shown["text"]) == ("pill warn", "4000 rpm")

    def test_stopped_without_a_speed_is_neither(self, turning, tmp_path):
        c, _ = turning
        s = _sander(c)
        s["live"].update(current_rpm=None, at_rest=None)
        shown = _the_page_shows(tmp_path, s)
        assert (shown["cls"], shown["text"]) == (
            "pill warn", "off, speed not read")

    def test_it_looks_again_in_a_second_while_the_pad_turns(
            self, turning, tmp_path):
        """The page asks every five seconds. Its pill would read "off,
        still turning" for that long after a pad has come to rest."""
        c, _ = turning
        assert _the_page_looks_again(tmp_path, _sander(c)) == [1000]

    def test_and_at_its_own_pace_otherwise(self, fake, tmp_path, box):
        c = _gateway(fake, _dir(tmp_path, "data"), safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        assert _the_page_looks_again(_dir(tmp_path, "rest"), _sander(c)) == []
        _switch_on(c, h, speed_rpm=4000)
        assert _the_page_looks_again(_dir(tmp_path, "runs"), _sander(c)) == []


def _the_page_looks_again(tmp_path, sander) -> list:
    """After how many milliseconds the page's own refresh() asks to be
    run again, for an overview whose sander is `sander`: the waits it
    hands to setTimeout. The function is run by node as it stands in the
    page, with stand-ins for what it calls."""
    page = PAGE.read_text()
    start = page.index("\nasync function refresh(")
    ends = [i for i in (page.find("\nfunction ", start + 1),
                        page.find("\nasync function ", start + 1)) if i > 0]
    script = tmp_path / "again.js"
    script.write_text(
        "const waits = [];\n"
        "const setTimeout = (fn, ms) => { waits.push(ms); return 1; };\n"
        "const clearTimeout = () => {};\n"
        "const $ = () => ({});\n"
        "const S = '';\n"
        "let hardware = null, recipes = [];\n"
        "const pill = () => {}, renderReadiness = () => {},\n"
        "  renderSander = () => {}, renderDisc = () => {},\n"
        "  renderHardware = () => {}, renderRecipes = () => {};\n"
        f"const call = async () => ({{ sander: {json.dumps(sander)} }});\n"
        + page[start:min(ends)]
        + "\nawait refresh();\nconsole.log(JSON.stringify(waits));\n")
    script.rename(tmp_path / "again.mjs")
    return json.loads(subprocess.run(
        [_node(), str(tmp_path / "again.mjs")], check=True,
        capture_output=True, text=True).stdout)


# --------------------------------------------------------------------------
# The card, fed by a gateway that does not say `at_rest`.
# --------------------------------------------------------------------------

def _without_at_rest(answer):
    """The gateway's answer as one before 0.1.0a30 gives it: the same values
    and no `at_rest`, in the answer, in its `live` and in its `state`."""
    out = copy.deepcopy(answer)
    out.pop("at_rest", None)
    for part in ("live", "state"):
        if isinstance(out.get(part), dict):
            out[part].pop("at_rest", None)
    return out


class TestAGatewayThatSaysNoAtRest:
    """A gateway before 0.1.0a30 answers with `stopped` and `current_rpm`
    and no `at_rest`. The card read `at_rest` alone. So on a page that
    carries this card and talks to such a gateway, every sander that was
    switched off read "off, speed not read", and Stop said that the speed
    was not read, with the speed in the answer.

    The card now works `at_rest` out from those two values where the
    gateway does not give it, by the gateway's own rule. A gateway that
    gives it, null included, is taken at its word."""

    def test_a_pad_that_still_turns_is_shown_as_one(self, turning, tmp_path):
        c, _ = turning
        s = _without_at_rest(_sander(c))
        assert "at_rest" not in s["live"] and "at_rest" not in s["state"]
        shown = _the_card_shows(_dir(tmp_path, "a"), s)
        assert (shown["cls"], shown["text"]) == (
            "tag warn",
            f"OFF, STILL TURNING {_rpm(s['live']['current_rpm'])}")

    def test_a_sander_at_rest_reads_stopped(self, fake, tmp_path, box):
        c = _gateway(fake, _dir(tmp_path, "data"), safe_outputs=())
        _a_sander_on_the_network(c, box.port)
        s = _without_at_rest(_sander(c))
        assert s["live"]["stopped"] is True and s["live"]["current_rpm"] == 0
        shown = _the_card_shows(_dir(tmp_path, "a"), s)
        assert (shown["cls"], shown["text"]) == ("tag ok", "stopped")

    def test_a_sander_that_runs_reads_as_it_did(self, fake, tmp_path, box):
        c = _gateway(fake, _dir(tmp_path, "data"), safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=4000)
        shown = _the_card_shows(
            _dir(tmp_path, "a"), _without_at_rest(_sander(c)))
        assert (shown["cls"], shown["text"]) == (
            "tag warn", "RUNNING 4,000 rpm")

    def test_stopped_without_a_speed_is_still_not_known(
            self, turning, tmp_path):
        c, _ = turning
        s = _without_at_rest(_sander(c))
        s["live"]["current_rpm"] = None
        shown = _the_card_shows(_dir(tmp_path, "a"), s)
        assert (shown["cls"], shown["text"]) == (
            "tag", "off, speed not read")

    def test_stop_says_that_the_pad_still_turns(self, turning, tmp_path):
        c, off = turning
        off = _without_at_rest(off)
        assert "at_rest" not in off and "at_rest" not in off["live"]
        speed = _rpm(off["live"]["current_rpm"])
        said = _after_stop_is_pressed(
            tmp_path, off, _without_at_rest(_sander(c)))
        assert said["toasts"] == [[
            f"Sander is switched off. Its pad still turns at {speed}: "
            "wait until the card reads stopped.", "warn"]]
        assert said["logs"] == [[
            f"sander switched off, still turning at {speed}", "warn"]]

    def test_stop_says_stopped_for_a_pad_that_stands(
            self, fake, tmp_path, box):
        c = _gateway(fake, _dir(tmp_path, "data"), safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=4000)
        off, _ = _off(c)
        assert off["live"]["current_rpm"] == 0
        said = _after_stop_is_pressed(
            tmp_path, _without_at_rest(off), _without_at_rest(_sander(c)))
        assert said["toasts"] == [["Sander is stopped.", "ok"]]
        assert said["logs"] == [["sander stopped", "ok"]]

    @pytest.mark.parametrize("live, rest", [
        ({"fresh": True, "stopped": True, "current_rpm": 0}, True),
        ({"fresh": True, "stopped": True, "current_rpm": 3689}, False),
        ({"fresh": True, "stopped": True, "current_rpm": -5}, False),
        ({"fresh": True, "stopped": False, "current_rpm": 0}, False),
        ({"fresh": True, "stopped": True, "current_rpm": None}, None),
        ({"fresh": True, "stopped": True}, None),
        ({"fresh": True, "stopped": True, "current_rpm": "0"}, None),
        ({"fresh": True, "stopped": True, "current_rpm": True}, None),
        ({"fresh": False, "stopped": True, "current_rpm": 0}, None),
        (None, None),
    ], ids=["0 rpm", "3689 rpm", "any speed but 0", "started, still 0 rpm",
            "no speed", "no speed at all", "a speed as text",
            "a truth value", "no fresh feed", "no link"])
    def test_it_is_worked_out_by_the_gateways_rule(
            self, tmp_path, live, rest):
        """The rule of `fws.onrobot.at_rest` and of `status()`, which the
        tests of the link above hold."""
        assert _said(tmp_path, f"atRest({json.dumps(live)})") is rest

    @pytest.mark.parametrize("word, speed", [
        (None, 0), (False, 0), (True, 3689),
    ], ids=["null at 0 rpm", "false at 0 rpm", "true at 3689 rpm"])
    def test_a_gateway_that_says_it_is_taken_at_its_word(
            self, tmp_path, word, speed):
        live = {"fresh": True, "stopped": True, "current_rpm": speed,
                "at_rest": word}
        assert _said(tmp_path, f"atRest({json.dumps(live)})") is word

    @pytest.mark.parametrize("live, turns", [
        ({"fresh": True, "stopped": False, "current_rpm": 4000}, True),
        ({"fresh": True, "stopped": True, "current_rpm": 3689}, True),
        ({"fresh": True, "stopped": True, "current_rpm": 0}, False),
        ({"fresh": True, "stopped": True, "current_rpm": None}, False),
        ({"fresh": False, "stopped": True, "current_rpm": 3689}, False),
    ], ids=["running", "switched off and turning", "at rest", "no speed",
            "no feed"])
    def test_the_card_asks_each_second_while_that_pad_turns(
            self, tmp_path, live, turns):
        assert _said(tmp_path, f"stillTurns({json.dumps(live)})") is turns

    def test_the_card_reads_at_rest_in_one_place(self):
        """The tag, the words after Stop and the timer all go by the one
        function, so none of them can read the field by itself again."""
        source = (WEB / "js" / "sander.js").read_text()
        body = source.split("export function atRest(live)", 1)[1]
        body, rest = body.split("\n}\n", 1)
        assert "live.at_rest" in body
        assert ".at_rest" not in re.sub(r"/\*.*?\*/|//[^\n]*", "", rest,
                                        flags=re.S)


# --------------------------------------------------------------------------
# What is written about it.
# --------------------------------------------------------------------------

class TestTheWords:
    def test_no_docstring_says_that_the_flag_is_a_motor_that_stands(self):
        """The routes' own text is what GET /openapi.json hands out."""
        for route in ("sander_off", "sander_state"):
            text = re.sub(r"\s+", " ", _doc(sanding_api, route))
            assert "its motor stands" not in text, route
            assert "at_rest" in text, route
        text = re.sub(r"\s+", " ", onrobot.OnRobotSander.wait_stopped.__doc__)
        assert "the motor stands" not in text

    def test_the_off_route_says_that_it_is_no_safety_function(self):
        text = re.sub(r"\s+", " ", _doc(sanding_api, "sander_off"))
        assert "no safety function" in text


def _doc(module, name):
    """The docstring of the route function `name` in the module's source:
    the routes are made inside a function, so they are not attributes."""
    source = pathlib.Path(module.__file__).read_text(encoding="utf-8")
    start = re.search(rf"\n    (?:async )?def {name}\(", source).start()
    quotes = source.index('"""', start)
    return source[quotes + 3:source.index('"""', quotes + 3)]
