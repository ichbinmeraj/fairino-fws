"""The sander's feed goes on after an error that is not the network's.

The live values of an OnRobot Sander are read on a thread of their own
(`fws/onrobot.py`). That thread took a lost connection, a refused one and
a silent box as what they are: it said so in `live.feed` and tried again.
An error of any other kind ended the thread. Nothing started the feed
again before the gateway was restarted, and `live.feed` kept what it had
said last, so the sander read as "not answering" with no reason, or with
an old one.

What is pinned here:

* a message or a frame of a shape this module does not know is passed
  over, and the feed stays as it is;
* an error of the module's own is said in `live.feed` and once in the
  log, and the feed is taken up again by itself;
* what the network does keeps its own words, "feed lost";
* a sander's message whose fault flags are no number is not taken, and
  `live.feed` says so: asking for the sander's state never fails on what
  a box sent, and a start is refused with that reason.

Simulator only. The box is the stand-in of `fws.testing`. What a real box
sends that this module does not know is not on record: the shapes below
are made up.
"""
from __future__ import annotations

import copy
import logging
import time

import pytest
from test_the_sanders_record_after_a_stop import (
    API,
    P,
    _a_sander_on_the_network,
    _gateway,
    _sander,
)

from fws import onrobot
from fws.finite import dumps
from fws.testing import FakeSanderBox


@pytest.fixture
def box():
    with FakeSanderBox(feed_interval_s=0.03) as b:
        yield b


def _until(what, timeout=4.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.02)
    return bool(what())


# A "devices" that is no list, a list with things in it that are no device,
# and messages that are no object at all.
UNKNOWN_SHAPES = [
    {"devices": 5},
    {"devices": True},
    {"devices": "abc"},
    {"devices": {"0": {"deviceId": 0}}},
    {"devices": [5, None, "x", [], {"deviceId": 0}]},
    {"devices": [{"deviceId": 0, "deviceType": 16, "variable": [1, 2]}]},
    {"other": 1},
    [],
    None,
    "x",
    7,
]


class TestAShapeItDoesNotKnow:
    @pytest.mark.parametrize("message", UNKNOWN_SHAPES, ids=repr)
    def test_such_a_message_holds_no_sander(self, message):
        assert onrobot.pick_sander(message, 0) is None

    @pytest.mark.parametrize("message", UNKNOWN_SHAPES, ids=repr)
    def test_it_changes_nothing_that_was_heard(self, box, message):
        link = onrobot.OnRobotSander(box.host, box.port, feed=False)
        assert link.feed_message(box.message()) is True
        before = link.status()
        assert link.feed_message(message) is False
        after = link.status()
        assert (after["fresh"], after["feed"], after["current_rpm"]) == (
            before["fresh"], before["feed"], before["current_rpm"])

    def test_a_frame_nested_too_deep_is_no_event(self):
        # The JSON reader gives up on it with an error that is no
        # ValueError.
        assert onrobot.parse_frame("42" + "[" * 100_000) == ("other", None)

    def test_the_feed_goes_on_over_it(self, box):
        """The box sends a few messages this module does not know, then its
        usual ones. The feed is the same connection before and after."""
        usual, left = box.message, [len(UNKNOWN_SHAPES)]

        def message():
            if left[0] > 0:
                left[0] -= 1
                return UNKNOWN_SHAPES[left[0]]
            return usual()

        box.message = message
        link = onrobot.OnRobotSander(box.host, box.port)
        try:
            assert _until(lambda: link.status()["fresh"]), link.status()
            assert left[0] == 0                      # it was sent them all
            assert link.status()["feed"] == "connected"
            assert link._thread.is_alive()
        finally:
            link.close()


class TestAnErrorOfItsOwn:
    def _breaks(self, link, times, text="made up for this test"):
        """The next `times` messages end in an error that is not the
        network's, through the seam the feed hands its messages to."""
        usual, left = link.feed_message, [times]

        def broken(message):
            if left[0] > 0:
                left[0] -= 1
                raise RuntimeError(text)
            return usual(message)

        link.feed_message = broken
        return left

    def test_it_is_said_and_the_feed_is_taken_up_again(self, box):
        link = onrobot.OnRobotSander(box.host, box.port)
        try:
            assert _until(lambda: link.status()["fresh"])
            left = self._breaks(link, 2)
            assert _until(lambda: link.status()["feed"].startswith(
                "feed error: RuntimeError: made up for this test")), \
                link.status()["feed"]
            # It comes back by itself: the same thread, a fresh value, and
            # the feed's text says so.
            assert _until(lambda: left[0] == 0
                          and link.status(max_age_s=0.3)["fresh"]
                          and link.status()["feed"] == "connected", 8.0), \
                link.status()
            assert link._thread.is_alive()
        finally:
            link.close()

    def test_the_log_has_it_once_for_as_long_as_it_stays_the_same(
            self, box, caplog):
        link = onrobot.OnRobotSander(box.host, box.port)
        try:
            assert _until(lambda: link.status()["fresh"])
            with caplog.at_level(logging.WARNING, logger="fws.onrobot"):
                left = self._breaks(link, 3)
                assert _until(lambda: left[0] == 0
                              and link.status()["feed"] == "connected", 10.0)
            said = [r.getMessage() for r in caplog.records
                    if r.name == "fws.onrobot"]
            assert len(said) == 1, said
            assert "RuntimeError: made up for this test" in said[0]
            assert "\n" not in said[0]
        finally:
            link.close()

    def test_it_is_in_the_log_again_once_the_feed_was_heard_in_between(
            self, box, caplog):
        link = onrobot.OnRobotSander(box.host, box.port, feed=False)
        with caplog.at_level(logging.WARNING, logger="fws.onrobot"):
            link._own_error(RuntimeError("the same"))
            link._own_error(RuntimeError("the same"))
            assert link.feed_message(box.message()) is True
            assert link.status()["feed"] == "connected"
            link._own_error(RuntimeError("the same"))
        assert len(caplog.records) == 2, caplog.messages
        assert link.status()["feed"] == "feed error: RuntimeError: the same"

    def test_the_log_takes_no_more_than_twenty_of_them_from_one_link(
            self, box, caplog):
        """A box that sent something else each time would fill the journal.
        The state goes on saying every one."""
        link = onrobot.OnRobotSander(box.host, box.port, feed=False)
        with caplog.at_level(logging.WARNING, logger="fws.onrobot"):
            for n in range(25):
                link._own_error(RuntimeError(f"number {n}"))
        said = caplog.messages
        assert len(said) == link.FEED_ERRORS_LOGGED == 20, len(said)
        assert "number 19" in said[-1]
        assert "no more of these are written here" in said[-1]
        assert all("no more of these" not in m for m in said[:-1])
        assert link.status()["feed"] == "feed error: RuntimeError: number 24"

    def test_its_text_is_one_short_line(self, box):
        """What the error says may come from what a box sent. It goes into
        an answer and into the log, so it is one line of a bounded length."""
        link = onrobot.OnRobotSander(box.host, box.port)
        try:
            assert _until(lambda: link.status()["fresh"])
            self._breaks(link, 1, "first line\nsecond line " + "x" * 2000)
            assert _until(lambda: link.status()["feed"].startswith(
                "feed error: "))
            text = link.status()["feed"]
            if text.startswith("feed error: "):      # not yet back
                assert "\n" not in text
                assert len(text) <= 300
                assert "first line second line" in text
        finally:
            link.close()

    def test_a_closed_link_ends_its_thread(self, box):
        link = onrobot.OnRobotSander(box.host, box.port)
        assert _until(lambda: link.status()["fresh"])
        self._breaks(link, 10**6)                    # it never gets better
        assert _until(lambda: link.status()["feed"].startswith("feed error"))
        link.close()
        assert _until(lambda: not link._thread.is_alive(), 8.0)


class TestWhatTheNetworkDoesKeepsItsOwnWords:
    def test_a_box_that_went_away_reads_as_a_lost_feed(self, box):
        link = onrobot.OnRobotSander(box.host, box.port)
        try:
            assert _until(lambda: link.status()["fresh"])
            box.close()
            assert _until(lambda: link.status()["feed"].startswith(
                "feed lost: "), 8.0), link.status()["feed"]
            assert link._thread.is_alive()
        finally:
            link.close()


# --------------------------------------------------------------------------
# A sander's message with a value that cannot be read.
# --------------------------------------------------------------------------

def _with(message, **values):
    """A feed message with some of the sander's values replaced.
    `constants=` replaces the object next to them."""
    message = copy.deepcopy(message)
    dev = message["devices"][0]
    if "constants" in values:
        dev["constants"] = values.pop("constants")
    dev["variable"].update(values)
    return message


#: Fault flags that are no number.
NO_NUMBER = ["abc", [1], {"a": 1}, float("nan"), float("inf")]

#: What a JSON message can hold in the place of a value.
ODD = [None, True, False, 0, -1, 2**70, 1.5, float("nan"), float("inf"),
       "", "abc", [], [1], {}, {"a": 1}]


class TestAValueItCannotRead:
    """A start is refused on the sander's fault flags, so they are the one
    value the link works on as a number. Read as 0, flags that are no
    number would hide a fault. So a message with such flags is not taken,
    and the feed says so."""

    @pytest.mark.parametrize("flags", NO_NUMBER, ids=repr)
    def test_a_message_whose_fault_flags_are_no_number_is_not_taken(
            self, box, flags):
        link = onrobot.OnRobotSander(box.host, box.port, feed=False)
        assert link.feed_message(
            _with(box.message(), error_flags=flags)) is False
        st = link.status()
        assert st["fresh"] is False
        assert st["feed"].startswith("feed error: "), st
        assert "error_flags" in st["feed"]

    @pytest.mark.parametrize("flags", NO_NUMBER, ids=repr)
    def test_what_was_heard_before_it_stays(self, box, flags):
        link = onrobot.OnRobotSander(box.host, box.port, feed=False)
        box.error_flags = 0x008
        assert link.feed_message(box.message()) is True
        assert link.feed_message(
            _with(box.message(), error_flags=flags)) is False
        st = link.status()
        assert (st["error_flags"], st["errors"]) == (0x008, ["temperature"])
        assert st["feed"].startswith("feed error: "), st

    def test_the_next_message_it_can_read_is_taken(self, box):
        link = onrobot.OnRobotSander(box.host, box.port, feed=False)
        link.feed_message(_with(box.message(), error_flags="abc"))
        assert link.feed_message(box.message()) is True
        st = link.status()
        assert (st["fresh"], st["feed"]) == (True, "connected")

    def test_the_log_has_it_once_while_it_stays_the_same(self, box, caplog):
        link = onrobot.OnRobotSander(box.host, box.port, feed=False)
        with caplog.at_level(logging.WARNING, logger="fws.onrobot"):
            for _ in range(5):
                link.feed_message(_with(box.message(), error_flags="abc"))
        said = [r.getMessage() for r in caplog.records
                if "error_flags" in r.getMessage()]
        assert len(said) == 1, said

    def test_what_it_says_of_a_long_value_is_short(self, box):
        link = onrobot.OnRobotSander(box.host, box.port, feed=False)
        link.feed_message(_with(box.message(), error_flags="x" * 100_000))
        feed = link.status()["feed"]
        assert feed.startswith("feed error: ") and len(feed) <= 300, feed

    @pytest.mark.parametrize("constants", [[1, 2], "x", 5, True], ids=repr)
    def test_constants_that_are_no_object_leave_serial_and_firmware_unknown(
            self, box, constants):
        link = onrobot.OnRobotSander(box.host, box.port, feed=False)
        assert link.feed_message(
            _with(box.message(), constants=constants)) is True
        st = link.status()
        assert (st["serial"], st["firmware"]) == (None, None)
        assert (st["fresh"], st["feed"]) == (True, "connected")

    def test_asking_never_fails_whatever_one_value_is(self, box):
        """Each value of the stand-in's message in turn, and the constants
        next to them, replaced by each thing a JSON message can hold. The
        state can be asked for, and written as the answer to a request."""
        usual = box.message()
        failed = []
        for name in [*usual["devices"][0]["variable"], "constants"]:
            for value in ODD:
                link = onrobot.OnRobotSander(box.host, box.port, feed=False)
                try:
                    link.feed_message(_with(usual, **{name: value}))
                    dumps(link.status())
                except Exception as e:
                    failed.append(f"{name}={value!r}: {type(e).__name__}: {e}")
        assert not failed, failed

    def test_over_the_feed_it_is_said_and_the_feed_goes_on(self, box):
        usual = box.message
        box.message = lambda: _with(usual(), error_flags="abc")
        link = onrobot.OnRobotSander(box.host, box.port)
        try:
            assert _until(lambda: link.status()["feed"].startswith(
                "feed error: ")), link.status()
            assert link.status()["fresh"] is False
            box.message = usual
            assert _until(lambda: link.status()["fresh"]), link.status()
            assert link.status()["feed"] == "connected"
            assert link._thread.is_alive()
        finally:
            link.close()


class TestThroughTheGateway:
    """The same for a sander on the network behind the gateway's API."""

    def _flags_that_are_no_number(self, box):
        usual = box.message
        box.message = lambda: _with(usual(), error_flags="abc")

    def test_the_sanders_state_is_answered_and_says_why(
            self, fake, tmp_path, box):
        with _gateway(fake, tmp_path) as c:
            _a_sander_on_the_network(c, box.port)
            self._flags_that_are_no_number(box)
            assert _until(lambda: _sander(c)["live"]["feed"].startswith(
                "feed error: ")), _sander(c)["live"]
            assert "error_flags" in _sander(c)["live"]["feed"]

    def test_a_start_is_refused_with_that_reason(self, fake, tmp_path, box):
        with _gateway(fake, tmp_path) as c:
            h = _a_sander_on_the_network(c, box.port)
            self._flags_that_are_no_number(box)
            # What was heard last is history after two seconds.
            assert _until(lambda: not _sander(c)["live"]["fresh"],
                          timeout=6.0), _sander(c)["live"]
            r = c.post(f"{P}/sander/on", headers=h,
                       json={"speed_rpm": 4000, "confirm": True})
            assert r.status_code == 503, r.text
            assert "feed error: " in r.text and "error_flags" in r.text
            assert not [x for x in box.calls if "/start/" in x], box.calls

    def test_a_stop_that_cannot_reach_the_box_says_so_and_notes_it(
            self, fake, tmp_path, box):
        """The sander's step of a gateway stop reads the feed when the box
        does not answer its "off". It says what it says of any box that
        does not answer, and the record has the failed "off"."""
        with _gateway(fake, tmp_path) as c:
            h = _a_sander_on_the_network(c, box.port)
            r = c.post(f"{P}/sander/on", headers=h,
                       json={"speed_rpm": 4000, "confirm": True})
            assert r.status_code == 200, r.text
            self._flags_that_are_no_number(box)
            assert _until(lambda: _sander(c)["live"]["feed"].startswith(
                "feed error: ")), _sander(c)["live"]
            box.answer_commands = False
            r = c.post(f"{API}/motion/stop")
            box.answer_commands = True
            assert r.status_code == 200, r.text
            step = str(r.json()["results"]["SanderStop"])
            assert step.startswith("error: the box answered"), step
            assert _sander(c)["last_command"]["commanded"] == "off (failed)"
