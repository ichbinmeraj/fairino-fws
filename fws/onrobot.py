"""OnRobot Compute Box: the Sander over the network.

The Compute Box offers three ways in: digital inputs driving a WebLogic
program, EtherNet/IP, and the interface its own web client uses. This module
speaks the last one, because it is the only one that gives a target speed in
rpm and the sander's own state back, and because it could be read off the
box itself:

  GET /api/dc/sdr/start/{device}/{rpm}    start, or change speed while running
  GET /api/dc/sdr/stop/{device}           stop
  socket.io event "message", ~10 per second: every device's live variables

That is what web client 6.6.1 on Compute Box firmware 150 does with a Sander
on firmware 2.0.2. It is the vendor's interface but not a documented one, so
`status()` reports the versions it saw and the gateway never assumes a
command worked: a start is confirmed from the feed or reported unconfirmed.

Two properties of the box shape everything built on this:

* The start route is an unauthenticated GET. The box must sit on a network
  only the gateway host can reach.
* Nothing on the box stops the sander when its client goes away. If this
  process or its host dies while the sander runs, the sander keeps running.
  A network stop is an operational stop, never a safety function; cutting
  the tool's power belongs to the cell's safety circuit.

When the feed goes, the link says so. The feed is lost when the network's
part of it fails after messages of the sander had come: its connection
ends, or no frame comes on it for `SILENT_S`. The log then has one line
with the reason, and one more when messages come again, with how long the
feed stood still. Both are events as well (`sander.feed_lost`,
`sander.feed_back`), and `status()` counts the losses and keeps the last
one. The tries to come back write nothing. A feed that has not come up
since the link was made is no loss: the log says it once, and once more
when it comes. All of these are warnings: the gateway's server sets up its
own loggers only, so of this package's lines the ones below a warning are
not shown.
"""
from __future__ import annotations

import collections
import contextlib
import ipaddress
import json
import logging
import math
import threading
import time
import urllib.error
import urllib.request
from typing import Any

log = logging.getLogger(__name__)

SANDER_DEVICE_TYPE = 16
#: Limits the web client enforces before it sends a start. What the box does
#: with a value outside them is unknown, so the gateway never sends one.
MIN_RPM, MAX_RPM = 1000, 10000

ERROR_BITS = {
    0x001: "rpm deviation", 0x002: "motor voltage", 0x004: "motor current",
    0x008: "temperature", 0x010: "vibration", 0x020: "30 V supply",
    0x040: "24 V supply", 0x080: "12 V supply", 0x100: "5 V supply",
}


class SanderLinkError(Exception):
    """The box refused, did not answer, or answered something unexpected."""


def check_host(host: str) -> str:
    """The box's address: a literal private IPv4 address, nothing else.

    A hostname would be resolved at call time by whatever DNS the host uses,
    and a public address would send an unauthenticated start command across
    a network nobody controls.
    """
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError("the sander box address must be an IPv4 address, "
                         "not a name") from None
    if ip.version != 4 or not ip.is_private:
        raise ValueError("the sander box address must be a private IPv4 "
                         "address on the cell's own network")
    return str(ip)


def decode_errors(flags: int) -> list[str]:
    return [name for bit, name in ERROR_BITS.items() if flags & bit]


def guess_warning(value: Any) -> list[str]:
    """What a warning number would mean if the box used its fault flags for
    warnings.

    Nothing establishes that it does. The feed's `warning` is not
    documented; a Sander on firmware 2.0.2 read 32 there while it was off
    and no fault flag was set, and 32 is the flag ERROR_BITS names "30 V
    supply". So this is a guess, and it is named as one wherever it is
    shown. Anything but a whole number above zero gets none."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return []
    return decode_errors(value)


def at_rest(variable: dict[str, Any]) -> bool | None:
    """Whether the pad stands, going by one message of the feed: the box
    says stopped and its speed reads 0. False where it says anything else
    or reads a speed, None where it says stopped and the message has no
    speed that can be read.

    `motor_stopped` alone does not say it. It is the box's word that it
    took the stop: the answers to two "off"s that met a Sander at
    4000 rpm, with the pad in the air, read `motor_stopped` true,
    `motor_running` false and neither ramping flag at 1939 rpm (28 Dec
    2026) and at 3689 rpm (31 Dec 2026), and 0 rpm was read half a second
    after those stops.

    This is a reading of the sander's own feed and no safety function."""
    if not variable.get("motor_stopped"):
        return False
    rpm = variable.get("current_rpm")
    if (isinstance(rpm, bool) or not isinstance(rpm, (int, float))
            or not math.isfinite(rpm)):
        return None
    return rpm == 0


def parse_frame(text: str) -> tuple[str, Any]:
    """One Engine.IO v4 text frame -> (kind, payload).

    kinds: "open" (send the namespace connect), "ping" (answer "3"),
    "event" (payload is [name, data]), "other" (ignore).
    """
    if not text:
        return "other", None
    if text[0] == "0":
        return "open", None
    if text[0] == "2":
        return "ping", None
    if text.startswith("42"):
        try:
            data = json.loads(text[2:])
        except (ValueError, RecursionError):
            # No JSON, or nested deeper than the reader goes: no event.
            return "other", None
        if isinstance(data, list) and data and isinstance(data[0], str):
            return "event", data
    return "other", None


def pick_sander(message: Any, device_id: int) -> dict[str, Any] | None:
    """The sander's object out of one feed message, or None."""
    if not isinstance(message, dict):
        return None
    devices = message.get("devices")
    if not isinstance(devices, list):
        return None
    for dev in devices:
        if (isinstance(dev, dict) and dev.get("deviceId") == device_id
                and dev.get("deviceType") == SANDER_DEVICE_TYPE
                and isinstance(dev.get("variable"), dict)):
            return dev
    return None


def unreadable(dev: dict[str, Any]) -> str | None:
    """Why a sander's object of the feed cannot be read, or None where it
    can.

    The fault flags are the one value status() works on as a number, and
    a start is refused on them. Flags that are no number are not guessed
    at: read as 0 they would hide a fault. Such a message is not taken,
    what was heard before it stays and ages, and the feed says why."""
    flags = dev["variable"].get("error_flags")
    try:
        int(flags or 0)
    except (TypeError, ValueError, OverflowError):
        return f"error_flags is no number: {repr(flags)[:80]}"
    return None


def one_line(text: str) -> str:
    """One line of a bounded length. What is said about the feed can come
    from what a box sent, and it goes into an answer, into the log and
    into an event."""
    text = " ".join(text.split())
    return text if len(text) <= 280 else text[:277] + "..."


class OnRobotSander:
    """One Sander behind one Compute Box.

    Commands are short blocking HTTP calls with their own timeout. The feed
    runs on a daemon thread that reconnects by itself; `status()` only ever
    returns what it last heard, with its age.

    `on_event(kind, **fields)` is told of a loss of the feed and of its
    end: the gateway gives its event bus. What it raises is dropped.
    """

    #: How long the feed waits for the next frame before it takes the box
    #: for gone and connects again.
    SILENT_S = 5.0
    #: How many losses of its feed one link writes to the log, and tells
    #: its listener, within an hour. A feed that comes and goes every
    #: second would otherwise fill the log, and the gateway keeps every
    #: event on disk. The state counts every loss.
    LOSSES_SAID_AN_HOUR = 6

    def __init__(self, host: str, port: int = 80, device_id: int = 0, *,
                 timeout_s: float = 1.0, feed: bool = True, on_event=None):
        self.host = check_host(host)
        self.port = int(port)
        self.device_id = int(device_id)
        self.timeout_s = timeout_s
        self._on_event = on_event
        self._lock = threading.Lock()
        self._last: dict[str, Any] | None = None
        self._last_at: float | None = None
        self._feed_error: str | None = "not connected yet"
        # The clock the losses are measured by. A test sets it.
        self._now = time.monotonic
        # Whether the feed carries: the last thing that happened to it was
        # a message of the sander, and the network has not failed since.
        self._carrying = False
        # When messages began to come (the first one since the feed came,
        # or came back), how many have come since, and when the last did.
        self._came_at: float | None = None
        self._came = 0
        self._heard_at: float | None = None
        self._losses = 0
        self._last_loss: dict[str, Any] | None = None
        # The loss that no message has ended yet: when the last message
        # before it came (None while there is no such loss), and whether
        # the log has its line.
        self._open_since: float | None = None
        self._open_said = False
        # When the losses were that the log has a line of within the last
        # hour, and when it last said that further ones are left out.
        self._written_at: collections.deque[float] = collections.deque()
        self._left_out_at: float | None = None
        # A feed that has not come up since the link was made: whether the
        # log has said so, and when (None again once it came).
        self._not_up_said = False
        self._not_up_at: float | None = None
        # What is wrong with the feed and not the network's, as the log has
        # it, until a message is taken again. And how many such lines were
        # written.
        self._feed_error_logged: str | None = None
        self._feed_errors_logged = 0
        self._closed = threading.Event()
        # Never through a proxy: the box is on the cell's own cable.
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}))
        self._thread: threading.Thread | None = None
        if feed:
            self._thread = threading.Thread(
                target=self._run_feed, name="onrobot-sander-feed", daemon=True)
            self._thread.start()

    # ------------------------------------------------------------ commands
    def _get(self, path: str, timeout_s: float | None = None) -> str:
        url = f"http://{self.host}:{self.port}/{path}"
        try:
            with self._opener.open(url, timeout=timeout_s or self.timeout_s) as r:
                body = r.read(2048).decode("utf-8", "replace")
                if r.status != 200:
                    raise SanderLinkError(f"the box answered HTTP {r.status}")
                return body
        except urllib.error.HTTPError as e:
            raise SanderLinkError(f"the box answered HTTP {e.code}") from e
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            raise SanderLinkError(f"the box did not answer: {e}") from e

    def start(self, rpm: int) -> None:
        """Start, or change speed while running. Refuses a speed the web
        client itself would refuse."""
        if isinstance(rpm, bool) or int(rpm) != rpm:
            raise SanderLinkError("the speed must be a whole number of rpm")
        rpm = int(rpm)
        if not MIN_RPM <= rpm <= MAX_RPM:
            raise SanderLinkError(
                f"{rpm} rpm is outside the sander's {MIN_RPM} to {MAX_RPM}")
        self._get(f"api/dc/sdr/start/{self.device_id}/{rpm}")

    def stop(self, timeout_s: float | None = None) -> None:
        self._get(f"api/dc/sdr/stop/{self.device_id}", timeout_s)

    # -------------------------------------------------------------- status
    def status(self, max_age_s: float = 2.0) -> dict[str, Any]:
        """What the feed last said. `fresh` is False when that is older than
        max_age_s or nothing was ever heard; the values are then history.

        `at_rest` is the one value here that is about now and not a field
        of the feed: true only while the feed is fresh, says stopped and
        reads 0 rpm (at_rest above), and None, not known, where the feed
        is not fresh.

        `feed_losses` is how often this link lost its feed, and
        `feed_last_loss` the last time: `number`, `at` (when the gateway
        noticed it, seconds since 1970), `reason`, for how long messages
        had come before it and how many (`lasted_s`, `messages`), and
        `stood_still_s`, from the last message before it to the first one
        after, or None while none has come. Both begin again with a new
        link: when the gateway starts, and when its hardware profile names
        another box or another device on it."""
        return self._status_and_when(max_age_s)[0]

    def _status_and_when(self, max_age_s: float = 2.0
                         ) -> tuple[dict[str, Any], float | None]:
        """status(), and the moment (time.monotonic()) the feed said it;
        None when nothing was ever heard."""
        with self._lock:
            dev, at, err = self._last, self._last_at, self._feed_error
            losses = {"feed_losses": self._losses,
                      "feed_last_loss": (dict(self._last_loss)
                                         if self._last_loss else None)}
        if dev is None or at is None:
            return ({"fresh": False, "age_s": None, "feed": err or "no data",
                     "at_rest": None, **losses}, None)
        v = dev["variable"]
        age = time.monotonic() - at
        fresh = age <= max_age_s
        flags = int(v.get("error_flags") or 0)       # see unreadable()
        const = dev.get("constants")
        if not isinstance(const, dict):
            const = {}               # serial and firmware: not known
        return {
            "fresh": fresh,
            "age_s": round(age, 2),
            "feed": err or "connected",
            "running": bool(v.get("motor_running")),
            "stopped": bool(v.get("motor_stopped")),
            "at_rest": at_rest(v) if fresh else None,
            "ramping": bool(v.get("motor_ramping_up")
                            or v.get("motor_ramping_down")),
            "current_rpm": v.get("current_rpm"),
            "target_rpm": v.get("target_rpm"),
            "temperature_c": v.get("current_temp_c"),
            "motor_power_w": v.get("motor_power_w"),
            "vibration_g": v.get("vibration_g"),
            "warning": v.get("warning"),
            "warning_guess": guess_warning(v.get("warning")),
            "error_flags": flags,
            "errors": decode_errors(flags),
            "button_pressed": bool(v.get("button_pressed")),
            "serial": const.get("serialNumber"),
            "firmware": const.get("firmwareVersion"),
            **losses,
        }, at

    def wait_for(self, predicate, timeout_s: float) -> dict[str, Any]:
        """Poll status() until predicate(status) or the time is up; returns
        the last status either way."""
        deadline = time.monotonic() + timeout_s
        while True:
            st = self.status()
            if st["fresh"] and predicate(st):
                return st
            if time.monotonic() >= deadline:
                return st
            time.sleep(0.05)

    def wait_stopped(self, after: float, timeout_s: float
                     ) -> tuple[dict[str, Any], bool]:
        """Wait until the feed says "stopped", in a message that came at
        or after `after` (a time.monotonic() value). Returns the last
        status, and whether such a message came in time.

        That is the box's word that it took the stop. The pad can still
        turn then, and this does not wait for it: the status that is
        returned says whether it was at rest (`at_rest`).

        `after` is the moment the sander was told to stop. What its feed
        said before that says nothing about the stop: a sander that stood,
        was started and is told to stop again has "stopped" in every
        message from before the start.

        Only `motor_stopped` is waited for, never a `target_rpm` of 0. The
        feed's `target_rpm` is the speed last set, and a stop leaves it:
        with a Sander of firmware 2.0.2 set to 4000 rpm it read 4000 while
        the sander ran, at the stop and minutes after it (five recordings,
        18 and 19 Dec 2026), and 4000 with `motor_stopped` true in the
        answer to an "off" (25 Dec 2026).
        """
        deadline = time.monotonic() + timeout_s
        while True:
            st, heard_at = self._status_and_when()
            if heard_at is not None and heard_at >= after and st["stopped"]:
                return st, True
            if time.monotonic() >= deadline:
                return st, False
            time.sleep(0.05)

    # ---------------------------------------------------------------- feed
    def _note(self, dev: dict[str, Any]) -> None:
        now = self._now()
        line: tuple | None = None
        event: tuple | None = None
        with self._lock:
            self._last, self._last_at = dev, time.monotonic()
            self._feed_error = None
            self._feed_error_logged = None
            if not self._carrying:
                # The first message since the feed came, or came back.
                self._carrying = True
                self._came_at, self._came = now, 0
                since, self._open_since = self._open_since, None
                if since is not None and self._last_loss is not None:
                    still = round(now - since, 3)
                    loss = self._last_loss = {**self._last_loss,
                                              "stood_still_s": still}
                    if self._open_said:
                        line = ("the sander's status feed is back: it "
                                "stood still for %.2f s", still)
                        event = ("sander.feed_back", {
                            "number": loss["number"],
                            "stood_still_s": still})
                elif self._not_up_at is not None:
                    line = ("the sander's status feed is up: its first "
                            "message came %.1f s after the first try "
                            "failed", now - self._not_up_at)
                    self._not_up_at = None
            self._came += 1
            self._heard_at = now
        self._tell(line, event)

    def _lost(self, e: BaseException) -> None:
        """The network's part of the feed failed: its connection ended, no
        frame came on it for SILENT_S, or a try to connect did not get
        one. The state says so in `feed`, every time.

        It is a loss when messages of the sander had come and the network
        had not failed since: the loss is counted and kept, written to the
        log and told as an event. After that the tries to come back write
        nothing, until a message ends the loss (_note).

        An error of this module's own (_own_error) is not one: it has its
        line, which says that the feed is taken up again. When the network
        then has no feed, that is the loss, and it is said here.

        Of a feed that comes and goes, LOSSES_SAID_AN_HOUR losses within an
        hour are written and told, each with its end. The state counts the
        others, and a line and an event say that they are left out, once
        an hour at most."""
        reason = one_line(str(e) or type(e).__name__)
        now = self._now()
        line: tuple | None = None
        event: tuple | None = None
        with self._lock:
            self._feed_error = f"feed lost: {reason}"
            if self._carrying and self._heard_at is not None \
                    and self._came_at is not None:
                self._carrying = False
                self._losses += 1
                loss = self._last_loss = {
                    "number": self._losses, "at": round(time.time(), 3),
                    "reason": reason,
                    "lasted_s": round(self._heard_at - self._came_at, 1),
                    "messages": self._came, "stood_still_s": None}
                self._open_since = self._heard_at
                written = self._written_at
                while written and now - written[0] >= 3600.0:
                    written.popleft()
                self._open_said = len(written) < self.LOSSES_SAID_AN_HOUR
                if self._open_said:
                    written.append(now)
                    line = ("the sander's status feed is lost after %.1f s "
                            "and %d message%s: %s (it is tried again by "
                            "itself)", loss["lasted_s"], loss["messages"],
                            "" if loss["messages"] == 1 else "s", reason)
                    event = ("sander.feed_lost", {
                        k: loss[k] for k in ("number", "reason", "lasted_s",
                                             "messages")})
                elif self._left_out_at is None \
                        or now - self._left_out_at >= 3600.0:
                    self._left_out_at = now
                    line = ("the sander's status feed was lost again, and "
                            "%d losses were written here within an hour: "
                            "further ones are counted and not written "
                            "until an hour has had fewer. GET "
                            "/api/v1/sanding/sander has the count and the "
                            "last one in live.feed_losses and "
                            "live.feed_last_loss", self.LOSSES_SAID_AN_HOUR)
                    event = ("sander.feed_unsteady", {
                        "number": loss["number"], "reason": reason,
                        "published_an_hour": self.LOSSES_SAID_AN_HOUR})
            elif self._heard_at is None and not self._not_up_said:
                self._not_up_said = True
                self._not_up_at = now
                line = ("the sander's status feed has not come up: %s (it "
                        "is tried again by itself, and GET "
                        "/api/v1/sanding/sander says how it stands in "
                        "live.feed)", reason)
        self._tell(line, event)

    def _tell(self, line: tuple | None, event: tuple | None) -> None:
        """Write a line about the feed and tell the listener. Never with
        the lock held: a log handler and a listener can take their time.
        And whatever the listener raises, the feed goes on."""
        if line is not None:
            log.warning(*line)
        if event is not None and self._on_event is not None:
            with contextlib.suppress(Exception):
                self._on_event(event[0], **event[1])

    def feed_message(self, message: Any) -> bool:
        """Take one feed message (also the seam the tests use). False
        where it holds no sander, and where it holds one that cannot be
        read: then the feed says why, and what was heard before stays."""
        dev = pick_sander(message, self.device_id)
        if dev is None:
            return False
        why = unreadable(dev)
        if why is not None:
            self._feed_fault(
                f"a message of the sander cannot be read, {why}",
                "a message of the sander's status feed cannot be read and "
                "is not taken")
            return False
        self._note(dev)
        return True

    def _run_feed(self) -> None:
        try:
            from websockets.exceptions import WebSocketException
            from websockets.sync.client import connect
        except ImportError:                      # pragma: no cover
            with self._lock:
                self._feed_error = "the websockets package is not installed"
            return
        url = (f"ws://{self.host}:{self.port}/socket.io/"
               f"?EIO=4&transport=websocket")
        delay = 0.5
        while not self._closed.is_set():
            try:
                with connect(url, open_timeout=3, close_timeout=1,
                             proxy=None, max_size=2**20) as ws:
                    delay = 0.5
                    while not self._closed.is_set():
                        kind, data = parse_frame(
                            str(ws.recv(timeout=self.SILENT_S)))
                        if kind == "open":
                            ws.send("40")
                        elif kind == "ping":
                            ws.send("3")
                        elif kind == "event" and data[0] == "message" \
                                and len(data) > 1:
                            self.feed_message(data[1])
            except (WebSocketException, OSError, TimeoutError) as e:
                if self._closed.is_set():
                    # Asked for. Nobody reads a link that is closed, and
                    # it has lost nothing.
                    break
                self._lost(e)
            except Exception as e:
                # Not the network's: this module's own error, or something
                # from the box that it cannot take. It must not end the
                # thread. Nothing would start the feed again before the
                # gateway is restarted, and the state would keep what it
                # said last. So it is said, and the feed is taken up again
                # like one that was lost.
                self._own_error(e)
            self._closed.wait(delay)
            delay = min(delay * 2, 5.0)

    #: How many lines about its feed one link writes to the log. The state
    #: says every error, and every message that was not taken.
    FEED_ERRORS_LOGGED = 20

    def _own_error(self, e: Exception) -> None:
        self._feed_fault(
            f"{type(e).__name__}: {e}",
            "the sander's status feed ended with an error that is not the "
            "network's, and is taken up again")

    def _feed_fault(self, what: str, for_the_log: str) -> None:
        """Say in `feed` what is wrong that is not the network's, and
        write it to the log once."""
        text = one_line(what)
        with self._lock:
            self._feed_error = f"feed error: {text}"
            # Once for as long as it stays the same and no message is
            # taken in between.
            new = text != self._feed_error_logged
            if new:
                self._feed_error_logged = text
                self._feed_errors_logged += 1
            nth = self._feed_errors_logged
        if new and nth <= self.FEED_ERRORS_LOGGED:
            log.warning(
                "%s: %s%s", for_the_log, text,
                " (no more of these are written here; GET "
                "/api/v1/sanding/sander says each one in live.feed)"
                if nth == self.FEED_ERRORS_LOGGED else "")

    def close(self) -> None:
        self._closed.set()
        t = self._thread
        if t is not None:
            with contextlib.suppress(RuntimeError):
                t.join(timeout=0.1)
