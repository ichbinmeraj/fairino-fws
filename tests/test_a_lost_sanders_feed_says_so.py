"""A sander's feed that is lost says so, and says when it is back.

The live values of an OnRobot Sander come over one connection to its box
(`fws/onrobot.py`). When the network ended that connection, or the box
fell silent on it, the sander's state said `feed lost: ...` and the link
tried again by itself. The log had no line of it and the event stream no
event, and the state did not say since when: at one cell a feed read
"lost" on the day after, and nothing anywhere said when it had gone.

What is pinned here:

* the feed is lost when the state turns to `feed lost: ...` after
  messages of the sander had come. The log has one line for it with the
  reason, and one more when messages come again, with how long the feed
  stood still;
* the tries to come back write nothing, however many there are;
* a feed that has not come up at all says so once for a link, and once
  more when it then comes;
* the sander's state counts the losses and keeps the last one, with when
  it was;
* a loss and its end are events, `sander.feed_lost` and
  `sander.feed_back`;
* a feed that comes and goes all the time does not fill the log or the
  event stream: six losses an hour are written, the state counts every
  one, and a line and an event say that further ones are left out;
* a link that is closed has lost nothing, and a gateway that shuts down
  closes its link.

Simulator only. The box is the stand-in of `fws.testing`.
"""
from __future__ import annotations

import logging
import socket
import time

import pytest
from test_the_sanders_record_after_a_stop import (
    API,
    P,
    _a_sander_on_the_network,
    _gateway,
    _sander,
)

from fws import app as app_mod
from fws import onrobot
from fws.testing import FakeSanderBox

LOST = "the sander's status feed is lost after "
BACK = "the sander's status feed is back: it stood still for "
NOT_UP = "the sander's status feed has not come up: "
UP = "the sander's status feed is up: its first message came "
LEFT_OUT = "further ones are counted and not written"


@pytest.fixture
def box():
    with FakeSanderBox(feed_interval_s=0.03) as b:
        yield b


class Clock:
    """A clock a test sets."""

    def __init__(self, at: float = 50_000.0) -> None:
        self.at = at

    def __call__(self) -> float:
        return self.at

    def pass_(self, seconds: float) -> None:
        self.at += seconds


class Heard:
    """What a link said to the event bus."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def __call__(self, kind: str, **fields) -> None:
        self.events.append((kind, fields))

    def kinds(self) -> list[str]:
        return [kind for kind, _ in self.events]


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def heard():
    return Heard()


@pytest.fixture
def link(box, clock, heard):
    """A link with no thread of its own: the test is its feed."""
    made = onrobot.OnRobotSander(box.host, box.port, feed=False,
                                 on_event=heard)
    made._now = clock
    return made


@pytest.fixture
def said(caplog):
    """The lines the link wrote to the log, as they stand now."""
    caplog.set_level(logging.WARNING, logger="fws.onrobot")
    return lambda: [r.getMessage() for r in caplog.records
                    if r.name == "fws.onrobot"]


@pytest.fixture
def quick(monkeypatch):
    """The feed takes a box for gone after one second without a frame and
    not after five: the same code, and a test that does not wait for it."""
    monkeypatch.setattr(onrobot.OnRobotSander, "SILENT_S", 1.0)


def _until(what, timeout=4.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.02)
    return bool(what())


def _messages_come(link, box, clock, *, messages=3, for_s=8.0):
    """`messages` of them: the first now and the last `for_s` later."""
    for i in range(messages):
        if i:
            clock.pass_(for_s / (messages - 1))
        assert link.feed_message(box.message()) is True


class TestALoss:
    def test_a_feed_that_carried_messages_and_ended_is_a_loss(
            self, link, box, clock, said):
        _messages_come(link, box, clock, messages=3, for_s=8.0)
        clock.pass_(5.0)            # the wait for a frame that ran out
        before = time.time()
        link._lost(TimeoutError("timed out"))
        st = link.status()
        assert st["feed"] == "feed lost: timed out"
        assert st["feed_losses"] == 1
        loss = st["feed_last_loss"]
        assert before - 1 <= loss.pop("at") <= time.time() + 1
        # For how long messages had come, and how many.
        assert loss == {"number": 1, "reason": "timed out",
                        "lasted_s": 8.0, "messages": 3,
                        "stood_still_s": None}
        assert said() == [
            "the sander's status feed is lost after 8.0 s and 3 messages: "
            "timed out (it is tried again by itself)"]

    def test_the_tries_to_come_back_write_nothing(
            self, link, box, clock, said):
        _messages_come(link, box, clock)
        link._lost(TimeoutError("timed out"))
        for _ in range(40):
            clock.pass_(5.0)
            link._lost(OSError("[Errno 111] Connection refused"))
        assert len(said()) == 1
        st = link.status()
        # The state goes on saying what the last try met,
        assert st["feed"] == "feed lost: [Errno 111] Connection refused"
        # and the loss is the one loss, with the reason it had.
        assert st["feed_losses"] == 1
        assert st["feed_last_loss"]["number"] == 1
        assert st["feed_last_loss"]["reason"] == "timed out"

    def test_one_message_is_one_message(self, link, box, clock, said):
        _messages_come(link, box, clock, messages=1)
        link._lost(OSError("reset"))
        assert said() == [
            "the sander's status feed is lost after 0.0 s and 1 message: "
            "reset (it is tried again by itself)"]
        assert link.status()["feed_last_loss"]["lasted_s"] == 0.0

    def test_a_reason_is_one_short_line(self, link, box, clock, said):
        """It can be what a box sent, and it goes into the log, into an
        answer and into an event."""
        _messages_come(link, box, clock)
        link._lost(OSError("first line\nsecond line " + "x" * 600))
        [line] = said()
        assert "\n" not in line
        st = link.status()
        reason = st["feed_last_loss"]["reason"]
        assert reason.startswith("first line second line xxx")
        assert len(reason) <= 280
        assert st["feed"] == "feed lost: " + reason

    def test_an_error_without_words_reads_as_its_kind(
            self, link, box, clock):
        _messages_come(link, box, clock)
        link._lost(TimeoutError())
        assert link.status()["feed"] == "feed lost: TimeoutError"
        assert link.status()["feed_last_loss"]["reason"] == "TimeoutError"


class TestItIsBack:
    def test_the_first_message_after_a_loss_says_how_long_it_stood_still(
            self, link, box, clock, said):
        _messages_come(link, box, clock)
        clock.pass_(5.0)                    # the silence that was noticed
        link._lost(TimeoutError("timed out"))
        clock.pass_(55.5)
        assert link.feed_message(box.message()) is True
        st = link.status()
        assert st["feed"] == "connected"
        assert st["feed_losses"] == 1
        # From the last message before the loss to the first one after.
        assert st["feed_last_loss"]["stood_still_s"] == 60.5
        assert said()[1:] == [
            "the sander's status feed is back: it stood still for 60.50 s"]

    def test_it_is_said_once(self, link, box, clock, said):
        _messages_come(link, box, clock)
        link._lost(TimeoutError("timed out"))
        for _ in range(10):
            clock.pass_(0.1)
            link.feed_message(box.message())
        assert len(said()) == 2
        assert link.status()["feed_last_loss"]["stood_still_s"] == 0.1

    def test_the_last_loss_stays_in_the_state_after_it(
            self, link, box, clock):
        """A person who reads the state the day after finds when it was."""
        _messages_come(link, box, clock)
        link._lost(TimeoutError("timed out"))
        clock.pass_(2.0)
        link.feed_message(box.message())
        clock.pass_(86_400.0)
        link.feed_message(box.message())
        loss = link.status()["feed_last_loss"]
        assert (loss["number"], loss["reason"], loss["stood_still_s"]) == (
            1, "timed out", 2.0)

    def test_a_second_loss_is_the_second(self, link, box, clock, said):
        _messages_come(link, box, clock)
        link._lost(TimeoutError("timed out"))
        clock.pass_(1.0)
        link.feed_message(box.message())
        clock.pass_(30.0)
        link.feed_message(box.message())
        link._lost(OSError("reset"))
        loss = link.status()["feed_last_loss"]
        loss.pop("at")
        # What it says of the time before it begins where the feed came
        # back.
        assert loss == {"number": 2, "reason": "reset", "lasted_s": 30.0,
                        "messages": 2, "stood_still_s": None}
        assert link.status()["feed_losses"] == 2
        assert [line[:38] for line in said()] == [
            LOST[:38], BACK[:38], LOST[:38]]


class TestAFeedThatHasNotComeUp:
    def test_it_says_so_once_for_a_link(self, link, clock, said):
        for _ in range(30):
            clock.pass_(5.0)
            link._lost(OSError("[Errno 111] Connection refused"))
        assert said() == [
            "the sander's status feed has not come up: [Errno 111] "
            "Connection refused (it is tried again by itself, and GET "
            "/api/v1/sanding/sander says how it stands in live.feed)"]

    def test_that_is_no_loss(self, link, clock, heard):
        link._lost(OSError("refused"))
        st = link.status()
        assert st["feed"] == "feed lost: refused"
        assert st["feed_losses"] == 0
        assert st["feed_last_loss"] is None
        assert heard.events == []

    def test_it_says_once_when_it_then_comes(
            self, link, box, clock, said, heard):
        link._lost(OSError("refused"))
        for _ in range(10):
            clock.pass_(5.0)
            link._lost(OSError("refused"))
        clock.pass_(5.5)
        link.feed_message(box.message())
        clock.pass_(0.1)
        link.feed_message(box.message())
        assert said()[1:] == [
            "the sander's status feed is up: its first message came "
            "55.5 s after the first try failed"]
        st = link.status()
        assert st["feed"] == "connected"
        assert (st["feed_losses"], st["feed_last_loss"]) == (0, None)
        assert heard.events == []

    def test_a_feed_that_came_at_once_says_nothing(
            self, link, box, clock, said):
        _messages_come(link, box, clock)
        assert said() == []

    def test_a_loss_after_it_is_the_first_loss(
            self, link, box, clock, said):
        link._lost(OSError("refused"))
        clock.pass_(3.0)
        _messages_come(link, box, clock)
        link._lost(OSError("reset"))
        assert link.status()["feed_last_loss"]["number"] == 1
        assert [line[:38] for line in said()] == [
            NOT_UP[:38], UP[:38], LOST[:38]]

    def test_a_link_that_had_its_feed_does_not_say_it(
            self, link, box, clock, said):
        _messages_come(link, box, clock)
        link._lost(TimeoutError("timed out"))
        link._lost(OSError("refused"))
        assert all("has not come up" not in line for line in said())

    def test_a_state_that_was_never_heard_has_the_count_too(self, link):
        st = link.status()
        assert st["fresh"] is False
        assert (st["feed_losses"], st["feed_last_loss"]) == (0, None)


class TestWhatIsNoLoss:
    def test_an_error_of_the_links_own_keeps_its_own_line(
            self, link, box, clock, said):
        _messages_come(link, box, clock)
        link._own_error(RuntimeError("made up for this test"))
        assert link.status()["feed_losses"] == 0
        [line] = said()
        assert "an error that is not the network's" in line
        # The feed is taken up again, as that line says, and it comes:
        # nothing more is written.
        clock.pass_(0.6)
        link.feed_message(box.message())
        assert len(said()) == 1
        assert link.status()["feed_losses"] == 0

    def test_but_a_network_that_then_does_not_bring_it_back_is_one(
            self, link, box, clock, said):
        """The line about the link's own error says the feed is taken up
        again. Where the network then has none, the feed is lost and
        nothing else would say so."""
        _messages_come(link, box, clock, messages=3, for_s=8.0)
        link._own_error(RuntimeError("made up for this test"))
        clock.pass_(0.5)
        link._lost(OSError("[Errno 111] Connection refused"))
        st = link.status()
        assert st["feed_losses"] == 1
        assert st["feed_last_loss"]["reason"] == (
            "[Errno 111] Connection refused")
        assert (st["feed_last_loss"]["lasted_s"],
                st["feed_last_loss"]["messages"]) == (8.0, 3)
        assert len(said()) == 2
        assert said()[1].startswith(LOST)

    def test_a_message_that_cannot_be_read_is_no_loss(
            self, link, box, clock, said):
        _messages_come(link, box, clock)
        message = box.message()
        message["devices"][0]["variable"]["error_flags"] = "no number"
        assert link.feed_message(message) is False
        st = link.status()
        assert st["feed"].startswith("feed error: ")
        assert st["feed_losses"] == 0

    def test_a_link_that_is_closed_has_lost_nothing(self, box, caplog):
        caplog.set_level(logging.WARNING, logger="fws.onrobot")
        heard = Heard()
        link = onrobot.OnRobotSander(box.host, box.port, on_event=heard)
        assert _until(lambda: link.status()["fresh"])
        link.close()
        link._thread.join(timeout=6.0)
        assert not link._thread.is_alive()
        assert link.status()["feed_losses"] == 0
        assert [r.getMessage() for r in caplog.records
                if r.name == "fws.onrobot"] == []
        assert heard.events == []

    def test_nor_has_one_that_is_closed_while_its_box_says_nothing(
            self, box, quick, caplog):
        """Its wait for a frame runs out after it was closed. Nobody
        reads that link any more."""
        caplog.set_level(logging.WARNING, logger="fws.onrobot")
        heard = Heard()
        link = onrobot.OnRobotSander(box.host, box.port, on_event=heard)
        assert _until(lambda: link.status()["fresh"])
        box.feed_paused = True
        link.close()
        link._thread.join(timeout=6.0)
        assert not link._thread.is_alive()
        assert link.status()["feed_losses"] == 0
        assert [r.getMessage() for r in caplog.records
                if r.name == "fws.onrobot"] == []
        assert heard.events == []


class TestTheEvents:
    def test_a_loss_and_its_end_are_events(self, link, box, clock, heard):
        _messages_come(link, box, clock, messages=3, for_s=8.0)
        link._lost(TimeoutError("timed out"))
        clock.pass_(30.0)
        link.feed_message(box.message())
        assert heard.events == [
            ("sander.feed_lost", {"number": 1, "reason": "timed out",
                                  "lasted_s": 8.0, "messages": 3}),
            ("sander.feed_back", {"number": 1, "stood_still_s": 30.0}),
        ]

    def test_a_listener_that_fails_costs_the_feed_nothing(
            self, box, clock, said):
        def fails(kind, **fields):
            raise RuntimeError("a listener of this test")
        link = onrobot.OnRobotSander(box.host, box.port, feed=False,
                                     on_event=fails)
        link._now = clock
        _messages_come(link, box, clock)
        link._lost(TimeoutError("timed out"))
        assert link.feed_message(box.message()) is True
        assert link.status()["feed"] == "connected"
        assert len(said()) == 2

    def test_a_link_without_a_listener_works(self, box, clock, said):
        link = onrobot.OnRobotSander(box.host, box.port, feed=False)
        link._now = clock
        _messages_come(link, box, clock)
        link._lost(TimeoutError("timed out"))
        link.feed_message(box.message())
        assert len(said()) == 2


class TestTheLogIsNotFilled:
    """A box that takes a connection, sends a message and drops it could
    do so every second. The state counts every loss. The log takes six
    an hour, and so does the event stream, whose events are kept on
    disk."""

    def _comes_and_goes(self, link, box, clock, times, every_s=1.0):
        for _ in range(times):
            clock.pass_(every_s / 2)
            link.feed_message(box.message())
            clock.pass_(every_s / 2)
            link._lost(OSError("reset"))

    def test_six_losses_an_hour_are_written_and_every_one_is_counted(
            self, link, box, clock, said, heard):
        assert link.LOSSES_SAID_AN_HOUR == 6
        self._comes_and_goes(link, box, clock, 50)
        lines = said()
        assert len([line for line in lines if line.startswith(LOST)]) == 6
        # A loss that has its line has one for its end too: the sixth
        # came back before the seventh, which has none.
        assert len([line for line in lines if line.startswith(BACK)]) == 6
        assert link.status()["feed_losses"] == 50
        assert link.status()["feed_last_loss"]["number"] == 50
        assert heard.kinds().count("sander.feed_lost") == 6
        assert heard.kinds().count("sander.feed_back") == 6

    def test_the_log_says_that_it_leaves_them_out(
            self, link, box, clock, said):
        self._comes_and_goes(link, box, clock, 50)
        assert [line for line in said() if LEFT_OUT in line] == [
            "the sander's status feed was lost again, and 6 losses were "
            "written here within an hour: further ones are counted and "
            "not written until an hour has had fewer. GET "
            "/api/v1/sanding/sander has the count and the last one in "
            "live.feed_losses and live.feed_last_loss"]
        assert len(said()) == 13

    def test_and_so_does_an_event(self, link, box, clock, heard):
        """Whoever follows the events took the sixth return for the
        state of things. The seventh loss is not among them."""
        self._comes_and_goes(link, box, clock, 50)
        assert [e for e in heard.events
                if e[0] == "sander.feed_unsteady"] == [
            ("sander.feed_unsteady", {"number": 7, "reason": "reset",
                                      "published_an_hour": 6})]
        assert len(heard.events) == 13

    def test_a_loss_that_was_not_written_has_no_line_for_its_end(
            self, link, box, clock, said, heard):
        self._comes_and_goes(link, box, clock, 10)
        lines, events = len(said()), len(heard.events)
        clock.pass_(1.0)
        link.feed_message(box.message())
        assert (len(said()), len(heard.events)) == (lines, events)
        # The state has it all the same.
        loss = link.status()["feed_last_loss"]
        assert (loss["number"], loss["stood_still_s"]) == (10, 1.5)

    def test_after_an_hour_with_fewer_they_are_written_again(
            self, link, box, clock, said):
        self._comes_and_goes(link, box, clock, 10)
        clock.pass_(3600.0)
        so_far = len(said())
        self._comes_and_goes(link, box, clock, 1)
        assert [line[:38] for line in said()[so_far:]] == [LOST[:38]]
        # And that lines are left out is said once more when they are.
        self._comes_and_goes(link, box, clock, 10)
        assert len([line for line in said() if LEFT_OUT in line]) == 2

    def test_that_lines_are_left_out_is_said_once_an_hour(
            self, link, box, clock, said):
        """Six losses ten minutes apart, and then one a second. Every ten
        minutes one of the six is an hour old, and a loss is written
        again. The one after it is left out again, and that is not said
        each time."""
        self._comes_and_goes(link, box, clock, 6, every_s=600.0)
        self._comes_and_goes(link, box, clock, 3600)
        lines = said()
        assert len([line for line in lines if line.startswith(LOST)]) == 12
        assert len([line for line in lines if LEFT_OUT in line]) == 1
        # An hour after it was said, it is said again.
        self._comes_and_goes(link, box, clock, 2)
        assert len([line for line in said() if LEFT_OUT in line]) == 2

    def test_losses_far_apart_are_all_written(self, link, box, clock, said):
        self._comes_and_goes(link, box, clock, 20, every_s=700.0)
        lines = said()
        assert len([line for line in lines if line.startswith(LOST)]) == 20
        assert all(LEFT_OUT not in line for line in lines)


class TestOverARealConnection:
    def test_the_feed_waits_five_seconds_for_a_frame(self):
        assert onrobot.OnRobotSander.SILENT_S == 5.0

    def test_a_box_that_falls_silent_and_speaks_again(
            self, box, quick, caplog):
        """It keeps the connection and sends nothing more, so the wait
        for a frame runs out."""
        caplog.set_level(logging.WARNING, logger="fws.onrobot")
        heard = Heard()
        link = onrobot.OnRobotSander(box.host, box.port, on_event=heard)
        try:
            assert _until(lambda: link.status()["fresh"])
            box.feed_paused = True
            # Well before the five seconds are over: SILENT_S is what the
            # feed waits.
            assert _until(lambda: link.status()["feed_losses"] == 1, 3.5), \
                link.status()
            st = link.status()
            assert st["feed"].startswith("feed lost: ")
            assert "timed out" in st["feed_last_loss"]["reason"]
            assert st["feed_last_loss"]["messages"] >= 1
            assert st["feed_last_loss"]["stood_still_s"] is None
            # Tries that meet a box which takes the connection and says
            # nothing: they write nothing.
            time.sleep(1.8)
            box.feed_paused = False
            assert _until(lambda: link.status()["feed"] == "connected",
                          8.0), link.status()
            loss = link.status()["feed_last_loss"]
            assert loss["number"] == 1
            assert loss["stood_still_s"] >= 2.5
            said = [r.getMessage() for r in caplog.records
                    if r.name == "fws.onrobot"]
            assert len(said) == 2, said
            assert said[0].startswith(LOST)
            assert said[1].startswith(BACK)
            assert heard.kinds() == ["sander.feed_lost", "sander.feed_back"]
        finally:
            link.close()

    def test_a_box_that_has_not_spoken_yet(self, box, quick, caplog):
        caplog.set_level(logging.WARNING, logger="fws.onrobot")
        heard = Heard()
        box.feed_paused = True
        link = onrobot.OnRobotSander(box.host, box.port, on_event=heard)
        try:
            assert _until(lambda: link.status()["feed"].startswith(
                "feed lost: "), 3.5), link.status()
            time.sleep(1.8)                     # one more try at least
            box.feed_paused = False
            assert _until(lambda: link.status()["fresh"], 8.0), link.status()
            said = [r.getMessage() for r in caplog.records
                    if r.name == "fws.onrobot"]
            assert len(said) == 2, said
            assert said[0].startswith(NOT_UP)
            assert said[1].startswith(UP)
            assert link.status()["feed_losses"] == 0
            assert heard.events == []
        finally:
            link.close()

    def test_a_box_that_is_not_there(self, caplog):
        caplog.set_level(logging.WARNING, logger="fws.onrobot")
        # An address that refuses for as long as the test runs: a port
        # that is taken and that nobody listens on.
        taken = socket.socket()
        taken.bind(("127.0.0.1", 0))
        link = onrobot.OnRobotSander("127.0.0.1", taken.getsockname()[1])
        try:
            assert _until(lambda: link.status()["feed"].startswith(
                "feed lost: "), 6.0), link.status()
            time.sleep(1.8)                     # tries 0.5 and 1 s apart
            said = [r.getMessage() for r in caplog.records
                    if r.name == "fws.onrobot"]
            assert len(said) == 1, said
            assert said[0].startswith(NOT_UP)
            assert link.status()["feed_losses"] == 0
        finally:
            link.close()
            taken.close()

    def test_a_box_that_drops_off_the_network(self, caplog):
        caplog.set_level(logging.WARNING, logger="fws.onrobot")
        box = FakeSanderBox(feed_interval_s=0.03)
        link = onrobot.OnRobotSander(box.host, box.port)
        try:
            assert _until(lambda: link.status()["fresh"])
            box.close()
            assert _until(lambda: link.status()["feed_losses"] == 1, 6.0), \
                link.status()
            assert link.status()["feed"].startswith("feed lost: ")
            said = [r.getMessage() for r in caplog.records
                    if r.name == "fws.onrobot"]
            assert said and said[0].startswith(LOST), said
        finally:
            link.close()
            box.close()


class TestThroughTheGateway:
    def test_the_sanders_state_and_the_event_stream_have_it(
            self, fake, tmp_path, box, quick, monkeypatch):
        with _gateway(fake, tmp_path) as c:
            published = []
            monkeypatch.setattr(app_mod.bus, "on_publish", published.append)
            _a_sander_on_the_network(c, box.port)
            live = _sander(c)["live"]
            assert live["fresh"] is True
            assert (live["feed_losses"], live["feed_last_loss"]) == (0, None)
            box.feed_paused = True
            assert _until(
                lambda: _sander(c)["live"]["feed_losses"] == 1, 3.5), \
                _sander(c)["live"]
            # "fresh" would not do here: a value is fresh for two
            # seconds, and the loss was noticed after one.
            assert _sander(c)["live"]["feed"].startswith("feed lost: ")
            box.feed_paused = False
            assert _until(
                lambda: _sander(c)["live"]["feed"] == "connected", 8.0), \
                _sander(c)["live"]
            loss = _sander(c)["live"]["feed_last_loss"]
            assert loss["number"] == 1
            assert loss["stood_still_s"] is not None
            events = [e for e in published
                      if e["kind"].startswith("sander.")]
            assert [e["kind"] for e in events] == [
                "sander.feed_lost", "sander.feed_back"]
            assert events[0]["number"] == events[1]["number"] == 1
            assert events[0]["reason"] == loss["reason"]
            assert events[1]["stood_still_s"] == loss["stood_still_s"]

    def test_a_gateway_that_shuts_down_closes_its_link(
            self, fake, tmp_path, monkeypatch, caplog):
        """A box that goes away after the gateway has shut down is no
        loss: the gateway is one app for the whole process, and the link
        of a run that is over would write into the log, and onto the
        event stream, of the run after it."""
        caplog.set_level(logging.WARNING, logger="fws.onrobot")
        published = []
        # The gateway is the inner one of the two: it shuts down, and
        # then its box goes away.
        with FakeSanderBox(feed_interval_s=0.03) as box, \
                _gateway(fake, tmp_path) as c:
            _a_sander_on_the_network(c, box.port)
            assert _sander(c)["live"]["fresh"] is True
            monkeypatch.setattr(app_mod.bus, "on_publish", published.append)
        time.sleep(0.5)
        assert [r.getMessage() for r in caplog.records
                if r.name == "fws.onrobot"] == []
        assert [e for e in published
                if e["kind"].startswith("sander.")] == []

    def test_the_next_use_after_that_makes_a_link_again(
            self, fake, tmp_path, box):
        with _gateway(fake, tmp_path) as c:
            _a_sander_on_the_network(c, box.port)
        box.warning = 32
        with _gateway(fake, tmp_path) as c:
            _a_sander_on_the_network(c, box.port)
            # What the box says now. The link of the run before is
            # closed, and would go on saying what it heard last.
            assert _until(lambda: _sander(c)["live"]["warning"] == 32,
                          5.0), _sander(c)["live"]

    def test_a_stop_reaches_the_box_after_the_link_was_closed(
            self, fake, tmp_path, box):
        """Closing the link ends its feed and takes nothing from a stop:
        the stop makes itself a link, as the first command did."""
        with _gateway(fake, tmp_path) as c:
            h = _a_sander_on_the_network(c, box.port)
            r = c.post(f"{P}/sander/on", headers=h,
                       json={"speed_rpm": 4000, "confirm": True})
            assert r.status_code == 200, r.text
            assert box.running
            app_mod.sanding_routes.close_link()
            r = c.post(f"{API}/motion/stop")            # the open stop route
            assert r.status_code == 200, r.text
            assert r.json()["results"]["SanderStop"] == "ok", r.json()
            assert not box.running
