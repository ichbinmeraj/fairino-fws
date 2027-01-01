"""Robot driver: raw XML-RPC on port 20003 (does not use fairino-python-sdk).

Hard rules enforced here: no XML-RPC introspection (system.listMethods powers
off the controller); every jog is bounded by max_dis; explicit socket timeouts
on every call.
"""
from __future__ import annotations

import contextlib
import contextvars
import errno
import http.client
import socket
import threading
import time
import xmlrpc.client
from collections.abc import Callable, Hashable, Iterator
from dataclasses import dataclass
from typing import Any, ClassVar, NamedTuple

from . import firmware as fw
from .access import full_access
from .protocol.commands import COMMANDS
from .protocol.wire_values import unsendable

FORBIDDEN = ("system.listMethods", "system.methodHelp", "system.methodSignature")

# Circuit breaker: consecutive transport failures before the driver stops
# dialling, and how long it waits before trying again. Small on purpose --
# long enough to keep the HTTP surface alive, short enough that a controller
# coming back is noticed within a couple of seconds.
OFFLINE_AFTER_FAILURES = 3
OFFLINE_COOLDOWN_S = 2.0
# Failures only count as consecutive if they arrive close together. Three
# scattered over ten minutes is a flaky cable, not an absent controller, and
# treating them the same would eventually latch the breaker on any long-lived
# gateway that has ever seen a hiccup.
FAILURE_WINDOW_S = 10.0
# How long an ordinary call waits for the driver lock before it gives up with
# a 503. Without a bound, a controller that is slow but still answering never
# trips the breaker, and every worker thread piles up on the lock. Stop calls
# do not use this: they wait as long as it takes, at the front of the queue.
LOCK_WAIT_S = 10.0
#: A call that holds the connection longer than this is recorded: every other
#: call, a stop included, waited behind it.
SLOW_CALL_S = 0.5
# How long to wait for the controller to accept a connection, and how many
# fresh attempts to make. The controller closes 20003 after every request,
# so every call dials anew. While a program runs, 3.9.8 was seen ignoring
# SYNs: the kernel then retransmits at +1, +3 and +7 s, past the 5 s socket
# timeout, and every call (state reads, the stop's own queue) waited 5 s
# (FR20, 17 Dec 2026; 84k SYN retransmits in a week). A short connect
# timeout and a new socket beat riding the kernel's backoff. Nothing has
# been sent when a connect fails, so retrying it cannot repeat a command.
CONNECT_TIMEOUT_S = 1.0
CONNECT_ATTEMPTS = 2
#: What is kept of an answer that came with an HTTP status other than 200
#: (see RobotDriver.http_errors): this much of the beginning of its body,
#: this many of its headers, and this many characters of each header and of
#: the reason behind the status. What a device at the controller's address
#: sends is not the gateway's to choose, and it is kept in memory, written
#: to the journal and published as an event.
ERROR_BODY_BYTES = 400
ERROR_HEADERS = 24
ERROR_HEADER_CHARS = 200
_DEFAULT_WAIT = object()   # sentinel: use the driver's own lock wait


class PriorityLock:
    """A mutex where stop calls go ahead of everything that is waiting.

    One XML-RPC connection, one call at a time: that does not change. What
    changes is the order in which waiters get the connection. A stop that
    arrives behind the 2 Hz fault poller and a queue of uploads used to wait
    for all of them, each allowed its full socket timeout. Now it waits only
    for the one call already on the wire, and not for that one when it is a
    read: `on_wait` is where the driver ends a read for a stop (see
    RobotDriver._make_way). The lock itself interrupts nothing.

    While a stop routine runs the lock is reserved (see reserve): only a
    call of the stop path, and a call the routine makes itself, get it.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._held = False
        self._priority_waiting = 0
        # Those of them that are calls of the stop path (see stop_waiting).
        self._stops_waiting = 0
        # The stop routines that are running (see reserve), and when one
        # last ended (time.monotonic).
        self._reserved = 0
        self.unreserved_at = float("-inf")

    def acquire(self, *, priority: bool = False,
                timeout: float | None = None,
                on_wait: Any = None, through: bool = False) -> bool:
        """`on_wait` is for a call of the stop path, which is a priority
        caller: it is called once, when the lock is held by someone else,
        after this caller has taken its place at the front. From then on no
        ordinary caller gets the lock before it.

        `through` is for a call a stop routine makes itself. It waits for
        the call that has the lock and for nothing else: not for the
        routine it belongs to, and not for a caller who waits for that."""
        with self._cond:
            if priority:
                stop = on_wait is not None
                self._priority_waiting += 1
                self._stops_waiting += stop
                try:
                    if self._held and stop:
                        on_wait()
                    # The one other call that goes to the front (the start
                    # of a robot software install) is no stop: it keeps its
                    # place and stays out while a stop routine runs.
                    while self._held or (self._reserved and not stop
                                         and not through):
                        self._cond.wait()
                finally:
                    self._priority_waiting -= 1
                    self._stops_waiting -= stop
                self._held = True
                return True
            deadline = None if timeout is None else time.monotonic() + timeout
            while self._held or ((self._priority_waiting or self._reserved)
                                 and not through):
                if deadline is None:
                    self._cond.wait()
                    continue
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(left)
            self._held = True
            return True

    def release(self) -> None:
        with self._cond:
            self._held = False
            # Wake everyone only when a stop is waiting or a stop routine
            # runs, so that the one who may go next is among the woken;
            # otherwise one ordinary waiter is enough. Waking every waiter
            # on every release costs real CPU when many are queued.
            if self._priority_waiting or self._reserved:
                self._cond.notify_all()
            else:
                self._cond.notify()

    def reserve(self) -> None:
        """A stop routine begins. Until the last of them has ended
        (unreserve), the lock goes to calls of the stop path and to calls a
        routine makes itself. Everyone else waits, however the lock stands
        between two of the routine's calls."""
        with self._cond:
            self._reserved += 1

    def unreserve(self) -> None:
        with self._cond:
            self._reserved -= 1
            # Read in here, so that of two routines that end together the
            # later time is the one that stays.
            self.unreserved_at = time.monotonic()
            if not self._reserved:
                self._cond.notify_all()

    def reserved(self) -> bool:
        """True while a stop routine runs. Read without the lock's own
        mutex, as stop_waiting is."""
        return self._reserved > 0

    def locked(self) -> bool:
        with self._cond:
            return self._held

    def stop_waiting(self) -> bool:
        """True while a call of the stop path waits. Read without the
        lock's own mutex, on purpose: the caller holds another one (see
        RobotDriver._call), and a number is read whole."""
        return self._stops_waiting > 0


# Commands that must never reach the wire. Enforced here in the driver, below
# the HTTP passthrough gate, so nothing that imports this class can route
# around it. Kept as a literal floor that holds even if the generated registry
# is regenerated, reclassified, or absent.
REFUSED = frozenset({
    "ShutDownRobotOS",          # halts the OS; no reboot exists, needs mains
    "SetCtrlFirmwareUpgrade",   # firmware write
    "SetEndFirmwareUpgrade",    # firmware write
    "SetJointFirmwareUpgrade",  # firmware write
    "SoftwareUpgrade",          # firmware write
    "SetSysServoBootMode",      # puts EtherCAT slaves into boot mode
    "SlaveFileWrite",           # the primitive under the firmware writes
    "GetLuaList",               # reported to wedge the RPC channel
    # GetLuaListPrepare/GetLuaNameWithID are the real wire calls GetLuaList
    # wraps, each in an uncapped retry loop that can wedge the RPC channel.
    "GetLuaListPrepare",
    "GetLuaNameWithID",
    # Firmware writers also refused by the generated registry, kept here as a
    # hard floor.
    "JointAllParamUpgrade",     # firmware write, joint parameter block
    "KernelUpgrade",            # firmware write, OS kernel
    "SetEncoderUpgrade",        # firmware write, encoder
})


# Wire calls that can move the arm, an axis or tooling (or that nobody has
# classified, which is treated the same), and wire calls that change the
# controller's state. Both are checked against what the detected firmware
# expects before they are sent; see _firmware_gate. Reads are not checked,
# and a stop is never checked.
MOTION_CALLS = frozenset(
    c.wire_name for c in COMMANDS.values()
    if c.kind == "simple" and c.danger in ("motion", "unknown")
) | {"MoveL", "MoveJ", "MoveC", "Circle", "StartJOG"}
CONFIG_CALLS = frozenset(
    c.wire_name for c in COMMANDS.values()
    if c.kind == "simple" and c.danger == "config") - MOTION_CALLS
# What the command table says a call does, by the name it has on the wire.
_DOES: dict[str, set[str]] = {}
for _c in COMMANDS.values():
    if _c.wire_name:
        _DOES.setdefault(_c.wire_name, set()).add(_c.danger)
del _c


def is_read(method: str) -> bool:
    """Whether a call only asks. The command table says so for the calls it
    knows, whatever they are named: IsInDragTeach is a read, GetTPDStartPose
    is not. Of the calls it does not know, the ones named Get*: getters the
    vendor's SDK never wrapped, such as GetProgramState. Anything else is
    taken for a command."""
    known = _DOES.get(method)
    if known:
        return known == {"read"}
    return method.startswith("Get")

# How often a failed firmware read is retried.
FIRMWARE_RETRY_S = 15.0


class RobotError(RuntimeError):
    """Base for wire errors. Subclasses distinguish controller faults
    from transport failures."""


class ControllerFault(RobotError):
    """The controller answered with an error. Real information about the
    firmware (e.g. -506 = method absent)."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.fault_code = code


#: How the error of a command ends that went out and whose answer did not
#: come or could not be read, and how it ends where nothing went out.
NOT_KNOWN = "It is not known whether the controller carried it out."
NOT_SENT = "It was not sent."


class TransportError(RobotError):
    """The request never reached the controller, or no answer came. Says
    nothing about firmware support.

    `maybe_carried_out` is True for a command that went out and whose
    answer did not come, or could not be read: nobody can tell from here
    whether the controller carried it out, and the message ends with
    NOT_KNOWN. It is False for a command that was not sent, and for every
    read."""

    maybe_carried_out: bool = False


class Unreadable(TransportError):
    """The controller answered and the answer could not be read: cut short,
    not XML, not an XML-RPC answer, or an HTTP status that is not 200. Says
    nothing about firmware support, and nothing about whether a command was
    carried out. The controller is there, so it does not count toward
    treating it as unreachable. Answers 503 like any TransportError."""

    def __init__(self, message: str, why: str = ""):
        super().__init__(message)
        self.why = why


class Unsendable(RobotError):
    """Not sent: an argument holds a number XML-RPC cannot carry (not a
    number, an infinity, an integer beyond 32 bits). It says nothing about
    the controller or the link, and it does not count as a failed call."""


class GivenUp(TransportError):
    """A read that was on the wire when a stop arrived, and was ended so
    that the stop could be sent. The controller may have answered it a
    moment later; nobody was there to read that."""


class Overtaken(RobotError):
    """A command that was not sent because of a stop: one is running, or
    one has run since the request this command belongs to arrived (see
    asked_now). Nothing went to the controller. It says nothing about the
    controller or the link, and it does not count as a failed call.

    `call` is the command."""

    def __init__(self, call: str, *, running: bool) -> None:
        super().__init__(
            f"{call}: not sent: a stop is running. Ask again when it is "
            f"done, if this is still wanted." if running else
            f"{call}: not sent: a stop has run since this was asked for, "
            f"and what was asked for before a stop is not carried out "
            f"after it. Ask again if it is still wanted.")
        self.call = call


# When the work that is done in this context was asked for, as
# time.monotonic() gave it, or None where nobody said (see asked_now). A
# context variable and not a thread's own: it goes with a request from the
# event loop into the worker thread that runs it.
_asked: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "fws_asked", default=None)


@contextlib.contextmanager
def asked_now() -> Iterator[None]:
    """What is sent inside this was asked for now: by a request that has
    just arrived, which is what the gateway wraps in it, or by whatever a
    program that uses the driver by itself counts as one piece of work.

    A command sent inside it is not sent when a stop routine is running, or
    has run since this was entered (RobotDriver.a_stop, and _call for what
    "command" means there). A stop is asked for last and carried out
    first; what was asked for before it is not carried out after it.

    One inside another changes nothing: the work is as old as its
    beginning."""
    if _asked.get() is not None:
        yield
        return
    mark = _asked.set(time.monotonic())
    try:
        yield
    finally:
        _asked.reset(mark)


def asked_at() -> float | None:
    """When the work that is done in this context was asked for, as
    time.monotonic() gave it, or None where nobody said (asked_now).

    For whoever holds a command against something that is no stop routine,
    and so cannot ask RobotDriver.not_overtaken: the "on" of a sander
    against its "off" (sanding_api)."""
    return _asked.get()


class _OutputLeft(NamedTuple):
    """What the driver keeps of one output of the controller that runs of
    the stop routine wrote to (RobotDriver.note_safe_stop_output)."""

    #: The run that noted it, as safe_stops_begun gave it. Of runs that
    #: wrote to it at once, the one that began last.
    run: tuple[int, float | None]
    #: Where the output was left. None: it cannot be said.
    at: float | None
    #: How many runs had begun when it was last noted. A run with a
    #: higher number began after every write that is in this.
    begun: int
    #: One run only has noted it since the runs before had made their
    #: last write to it.
    alone: bool
    #: How many notes had been kept, for all outputs, when it was last
    #: noted (RobotDriver.safe_stop_outputs_noted).
    noted: int


class _Flight:
    """The call that has the link now."""

    __slots__ = ("given_up", "method", "read", "since")

    def __init__(self, method: str, read: bool) -> None:
        self.method = method
        #: A read may be ended for a stop. A command is waited for: what
        #: became of one that was cut off, nobody knows. A call on the stop
        #: path is neither: nothing ends it.
        self.read = read
        self.given_up = False
        self.since = time.monotonic()


#: Reads the gateway does not send while the status stream says that a
#: program runs or is paused.
#:
#: MEASURED on an FR20 on robot software 3.9.8 (25 Dec 2026), a program
#: running under force: the controller answered these two after 2 to 5 s,
#: or not within the 5 s the gateway waits, 74 times in half an hour. Each
#: had the one link for that long. With no program running they were
#: answered in under half a second. GetForceSensorPayload was asked every
#: five seconds in the same runs and never took half a second, so it is
#: not here.
#:
#: Not measured: a paused program (held back like a running one, as the
#: gateway's own position and torque checks are), other robot software,
#: other arms, and GetTargetPayloadWithID, which nothing asks in a loop.
NOT_WHILE_A_PROGRAM_RUNS = frozenset({"GetTargetPayload",
                                      "GetTargetPayloadCog"})
#: What a caller is told, after the name of the call.
NOT_ASKED_WHY = ("not asked while a program runs or is paused (the "
                 "controller can take seconds to answer it then)")
#: Commands after which an answer kept from before says nothing any more.
_CHANGES_THE_PAYLOAD = frozenset({"SetLoadWeight", "SetLoadCoord"})


class NotAsked(TransportError):
    """A read the gateway held back (NOT_WHILE_A_PROGRAM_RUNS). Nothing was
    sent, and it says nothing about the controller or the link.

    `last` is the last answer the controller gave to that question, as it
    gave it, `at` when that was (seconds since the epoch) and `age_s` how
    long ago. All three are None when there is no such answer: none yet,
    or the payload was set through the gateway since."""

    def __init__(self, message: str, last: Any = None,
                 at: float | None = None, age_s: float | None = None):
        super().__init__(message)
        self.last = last
        self.at = at
        self.age_s = age_s


def target_payload(driver: Any) -> dict[str, Any]:
    """The payload the controller holds for the arm: `mass_kg` and
    `cog_mm`, each None where the controller did not say.

    While a program runs or is paused the two questions are not asked
    (NOT_WHILE_A_PROGRAM_RUNS). The values are then the last answers, where
    there are any, and three more keys say so: `not_read` (why), and
    `read_at` and `age_s` for the older of the answers given (None when
    there is no earlier answer to give)."""
    out: dict[str, Any] = {"mass_kg": None, "cog_mm": None}
    held: list[NotAsked] = []
    # Each call is written out, with its name as a literal: the list of
    # what the gateway sends is checked against the source that way
    # (tests/test_firmware.py).
    asks: tuple[tuple[str, Callable[[], Any], Callable[[Any], Any]], ...] = (
        ("mass_kg", lambda: driver._call("GetTargetPayload", 0),
         lambda r: float(r[1])),
        ("cog_mm", lambda: driver._call("GetTargetPayloadCog", 0),
         lambda r: [float(v) for v in r[1:4]]))
    for key, ask, take in asks:
        try:
            rtn = ask()
        except NotAsked as e:
            held.append(e)
            rtn = e.last
        except RobotError:
            continue
        # A number that follows an error code is not the payload.
        if not (isinstance(rtn, list) and rtn and rtn[0] == 0):
            continue
        with contextlib.suppress(IndexError, TypeError, ValueError):
            out[key] = take(rtn)
    if held:
        # The older of the answers that are given. One that was never
        # answered has no age and gives no value either.
        oldest = max(held, key=lambda e: e.age_s or 0.0)
        out["not_read"] = NOT_ASKED_WHY
        out["read_at"] = oldest.at
        out["age_s"] = (None if oldest.age_s is None
                        else round(oldest.age_s, 1))
    return out


def last_read(load: dict[str, Any]) -> str:
    """For a `target_payload` that is an earlier answer: how long ago it
    was read and why it was not read now, worded to follow "when it was
    last read"."""
    age = load.get("age_s")
    return ((f", {age:g} s ago" if age is not None else "")
            + f" ({load['not_read']})")


class LockBusy(TransportError):
    """An ordinary call gave up waiting for the driver lock. The controller
    may be fine; the gateway is busy. Answers 503 like any TransportError."""


def _why_unreadable(e: Exception) -> str:
    """What the library made of an answer it could not use, in a few
    words."""
    if isinstance(e, xmlrpc.client.ProtocolError):
        return f"HTTP {e.errcode} {e.errmsg}".strip()
    if isinstance(e, xmlrpc.client.ResponseError):
        # With text it comes from _Transport.parse_response. The library's
        # own, for XML that is no XML-RPC answer, has none.
        return str(e.args[0]) if e.args else "not an XML-RPC answer"
    text = str(e)
    return f"{type(e).__name__}: {text}" if text else type(e).__name__


@dataclass
class Version:
    hardware: str
    software: str
    qnx: str


# Background loops (fault poller, samplers, monitors) mark their thread so
# that every controller call they make is short unless it says otherwise.
# Only a caller that a person is waiting on, or the stop, gets the full
# call timeout. See background_calls().
_background = threading.local()
BACKGROUND_TIMEOUT_S = 0.4


@contextlib.contextmanager
def background_calls(timeout_s: float = BACKGROUND_TIMEOUT_S,
                     ) -> Iterator[None]:
    """Within this block, on this thread, driver reads (is_read) default to
    a short timeout: a loop nobody is waiting on must never hold the one
    controller connection for seconds. Any other call keeps the full one,
    and the stop path ignores it."""
    prev = getattr(_background, "timeout_s", None)
    _background.timeout_s = timeout_s
    try:
        yield
    finally:
        _background.timeout_s = prev


# What the calls of the stop path made on this thread waited for, while
# somebody listens (see stop_waits).
_heard = threading.local()


@contextlib.contextmanager
def stop_waits() -> Iterator[list[dict[str, Any]]]:
    """Inside this, every call of the stop path made on this thread leaves
    a note in the list this gives: the call, how long it waited for the
    link, the call that had the link, and whether that one was ended for it
    (a read) or waited for (a command). The stop routine reads them into
    its result (fws/stopping.py).

    One inside another hears its own calls, and the outer one hears its own
    again when the inner one is done."""
    prev = getattr(_heard, "waits", None)
    waits: list[dict[str, Any]] = []
    _heard.waits = waits
    try:
        yield waits
    finally:
        _heard.waits = prev


class ConnectStalls:
    """Connects the controller did not accept in time. Shared by a driver
    and its transport; read by /system/health."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.count = 0          # attempts that timed out
        self.recovered = 0      # calls that got through on a fresh attempt
        self.failed = 0         # calls that gave up after every attempt
        self.last: dict[str, Any] | None = None

    def note(self, kind: str, attempt: int, waited_s: float) -> None:
        with self._lock:
            if kind == "timeout":
                self.count += 1
            elif kind == "recovered":
                self.recovered += 1
            else:
                self.failed += 1
            self.last = {"kind": kind, "attempt": attempt,
                         "waited_s": round(waited_s, 3), "at": time.time()}

    def as_dict(self) -> dict[str, Any]:
        with self._lock:
            return {"count": self.count, "recovered": self.recovered,
                    "failed": self.failed, "last": self.last}


class _Response(http.client.HTTPResponse):
    """An answer that keeps the beginning of its body where its status is
    not 200.

    It reads nothing of its own. The library reads the body of such an
    answer to its end where the answer says how long it is, and throws it
    away (xmlrpc.client.Transport.single_request); where it does not say,
    the library reads none of it. The first ERROR_BODY_BYTES of what is
    read there are kept here. So a call takes as long as it took without
    this and ends the way it ended, a stop's too."""

    #: The beginning of the body, and how many bytes of it were read.
    kept = b""
    body_bytes = 0

    def read(self, amt: int | None = None) -> bytes:
        try:
            data = super().read(amt)
        except http.client.IncompleteRead as e:
            # The server closed before the length it had named. What came
            # is all there is of it.
            self._keep(e.partial)
            raise
        self._keep(data)
        return data

    def _keep(self, data: bytes) -> None:
        if self.status == 200:
            return                  # an answer, and the parser's to read
        room = ERROR_BODY_BYTES - len(self.kept)
        if room > 0:
            self.kept += data[:room]
        self.body_bytes += len(data)


class _Connection(http.client.HTTPConnection):
    """An HTTP connection that dials with its own short timeout and tries a
    fresh socket instead of waiting out the kernel's SYN backoff."""

    response_class = _Response
    connect_timeout_s = CONNECT_TIMEOUT_S
    connect_attempts = CONNECT_ATTEMPTS
    stalls: ConnectStalls | None = None
    #: The answer to the request in hand, once its status line and headers
    #: are in. None before that, and for a request that got none.
    answer: _Response | None = None
    #: Called when a socket to the controller is open. Until then nothing
    #: of the request has been sent.
    on_open: Any = None
    #: Says whether the call this connection is made for has been given up
    #: for a stop. Asked before each attempt to connect and once connected.
    given_up: Any = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # The socket is closed by the thread whose call it is and shut down
        # by the thread of a stop. Without this, a shutdown could reach a
        # descriptor that was closed a moment before and is another
        # socket's by now.
        self._sock_lock = threading.Lock()

    def _ended_for_a_stop(self) -> None:
        if self.given_up is not None and self.given_up():
            self.close()
            raise ConnectionAbortedError(
                errno.ECONNABORTED, "ended for a stop")

    def end_for_a_stop(self) -> None:
        """Called on the thread of a stop: whoever waits on this socket
        stops waiting. Nothing is closed here. The thread whose call it is
        closes it, as it does after any failure."""
        with self._sock_lock:
            sock = self.sock
            if sock is not None:
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        with self._sock_lock:
            super().close()

    def getresponse(self) -> http.client.HTTPResponse:
        self.answer = None
        answer = super().getresponse()
        if isinstance(answer, _Response):
            self.answer = answer
        return answer

    def connect(self) -> None:
        last: OSError | None = None
        started = time.monotonic()
        attempts = max(1, self.connect_attempts)
        for attempt in range(1, attempts + 1):
            self._ended_for_a_stop()
            t0 = time.monotonic()
            try:
                self.sock = socket.create_connection(
                    (self.host, self.port),
                    min(self.connect_timeout_s, self.timeout)
                    if isinstance(self.timeout, (int, float))
                    else self.connect_timeout_s,
                    getattr(self, "source_address", None))
            except TimeoutError as e:
                last = e
                if self.stalls is not None:
                    self.stalls.note("timeout", attempt,
                                     time.monotonic() - t0)
                continue
            # Connected: reads get the full call timeout again.
            self.sock.settimeout(self.timeout)
            # What the standard library's connect() does, which this one
            # stands in for. http.client writes the header of a request and
            # then its body, and without this the kernel keeps the body
            # until the controller has acknowledged the header (Nagle's
            # algorithm). A controller that holds its acknowledgement back
            # then makes every call that much longer, a stop's too. Where
            # the option cannot be set, the call is made all the same.
            with contextlib.suppress(OSError):
                self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if attempt > 1 and self.stalls is not None:
                self.stalls.note("recovered", attempt,
                                 time.monotonic() - started)
            # A stop that arrived while this was connecting found no socket
            # to shut down. Nothing has been sent yet, and nothing is.
            self._ended_for_a_stop()
            if self.on_open is not None:
                self.on_open()
            return
        if self.stalls is not None:
            self.stalls.note("failed", attempts, time.monotonic() - started)
        assert last is not None
        raise last


class _Transport(xmlrpc.client.Transport):
    """XML-RPC transport with a real socket timeout, a short connect
    timeout with a fresh-socket retry, and a per-call read timeout."""

    def __init__(self, timeout: float, *,
                 connect_timeout_s: float = CONNECT_TIMEOUT_S,
                 connect_attempts: int = CONNECT_ATTEMPTS,
                 stalls: ConnectStalls | None = None):
        super().__init__()
        self._timeout = timeout
        self.call_timeout: float | None = None   # set under the driver lock
        # Whether this call may be put a second time (see request). Set
        # under the driver lock, like the timeout.
        self.ask_again = False
        # Whether a connection was opened for the call in hand, at its
        # first try or at its second. Until one is, nothing has been sent.
        # Reset under the driver lock at the start of every call.
        self.opened = False
        # The call in hand, for as long as it has the link. Set under the
        # driver lock too.
        self.flight: _Flight | None = None
        self._connect_timeout_s = connect_timeout_s
        self._connect_attempts = connect_attempts
        self._stalls = stalls

    def make_connection(self, host: Any) -> http.client.HTTPConnection:
        # As the base class does, but with our connection class, and every
        # call dials anew. The base class keeps one connection object and,
        # with it, a socket the server left open. The controller closes its
        # end after every reply. Whether it says so (HTTP/1.0, or
        # "Connection: close") is not on record, and if it does not, the
        # library keeps the socket and writes the next request into it,
        # where it goes nowhere. So a kept socket is closed here first.
        cached = self._connection
        if cached and host == cached[0] and isinstance(cached[1], _Connection):
            conn = cached[1]
        else:
            chost, self._extra_headers, _x509 = self.get_host_info(host)
            conn = _Connection(chost)
            self._connection = host, conn
        conn.timeout = (self.call_timeout if self.call_timeout is not None
                        else self._timeout)
        conn.connect_timeout_s = self._connect_timeout_s
        conn.connect_attempts = self._connect_attempts
        conn.stalls = self._stalls
        conn.close()
        # One object serves every call: the answer of the call before is
        # not this one's.
        conn.answer = None
        conn.on_open = self._note_open
        conn.given_up = self._given_up
        return conn

    def _note_open(self) -> None:
        self.opened = True

    def _given_up(self) -> bool:
        flight = self.flight
        return flight is not None and flight.given_up

    def error_answer(self) -> _Response | None:
        """The answer of the call in hand, where it came with an HTTP
        status that is not 200. Asked with the link in hand, when the call
        has ended."""
        cached = self._connection
        conn = cached[1] if cached else None
        answer = conn.answer if isinstance(conn, _Connection) else None
        if answer is None or answer.status == 200:
            return None
        return answer

    def end_read(self) -> None:
        """Called on the thread of a stop, for the read that has the link:
        whatever it waits for on its socket, it stops waiting. The caller
        makes sure that the call in hand is still that read."""
        cached = self._connection
        conn = cached[1] if cached else None
        if isinstance(conn, _Connection):
            conn.end_for_a_stop()

    def request(self, host: Any, handler: str, request_body: Any,
                verbose: bool = False) -> Any:
        # The library puts a request a second time when the connection
        # drops after the first (RemoteDisconnected, ECONNRESET,
        # ECONNABORTED, EPIPE). That is meant for a kept connection that
        # has gone cold, where the first was never taken. Every call here
        # dials anew, so a connection that drops belongs to a controller
        # that accepted it and may have taken the request and carried it
        # out: a second send is a second command. Only what may be asked
        # twice is: a read, and a stop.
        #
        # A read that was ended for a stop looks like a connection that
        # dropped, and it is not asked again: the stop is waiting for the
        # link this would take. So the second try is written out here
        # instead of left to the library, which knows nothing of that.
        if not self.ask_again:
            return self.single_request(host, handler, request_body, verbose)
        try:
            return self.single_request(host, handler, request_body, verbose)
        except http.client.RemoteDisconnected:
            if self._given_up():
                raise
        except OSError as e:
            if self._given_up() or e.errno not in (
                    errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE):
                raise
        return self.single_request(host, handler, request_body, verbose)

    def parse_response(self, response: Any) -> Any:
        # The library reads an answer with an XML parser and a table of
        # converters, and each raises its own error for an answer it cannot
        # use: ExpatError for one cut short or not XML, ValueError for a
        # number that is not one, IndexError and TypeError for a structure
        # that does not close. Callers know two kinds of failure, so all of
        # these leave here as the library's one name for a broken answer.
        try:
            return super().parse_response(response)
        except (xmlrpc.client.Error, OSError):
            # A fault is an answer; a socket error is the link, not the
            # answer; ResponseError already says it.
            raise
        except Exception as e:
            raise xmlrpc.client.ResponseError(
                f"{type(e).__name__}: {e}") from e


class RobotDriver:
    """Single-writer driver; all calls serialised through one lock
    (20003 may not tolerate concurrent clients)."""

    def __init__(self, ip: str = "192.168.57.2", timeout: float = 5.0,
                 port: int = 20003, upload_port: int = 20010,
                 download_port: int = 20011,
                 offline_after_failures: int = OFFLINE_AFTER_FAILURES,
                 lock_wait_s: float | None = LOCK_WAIT_S,
                 trust_unlisted_firmware: bool = False,
                 connect_timeout_s: float = CONNECT_TIMEOUT_S,
                 connect_attempts: int = CONNECT_ATTEMPTS):
        self.ip = ip
        self.port = port
        # File transfer ports. Configurable because they must be redirectable
        # for testing; on real hardware they are fixed and open on demand.
        self.upload_port = upload_port
        self.download_port = download_port
        # The firmware offers no way to READ the auto/manual mode, so the
        # driver remembers the last mode it successfully commanded. None
        # means "never set by this process", not automatic.
        self.last_set_mode: str | None = None
        # The robot software version, as last reported by the controller.
        # None means not read yet (or not readable), never "assume the usual
        # one": see fws/firmware.py for what is and is not sent then.
        self.software: str | None = None
        #: The controller's own model string, from the same reply.
        self.hardware: str | None = None
        self.firmware: fw.FirmwareVersion | None = None
        self.trust_unlisted_firmware = trust_unlisted_firmware
        self._firmware_tried = 0.0
        self.last_set_mode_at: float | None = None
        # Called as on_sent(method, args, result) after a wire call returned.
        # Used to gather evidence about the status frame (fws/trust.py). It
        # runs with the driver lock released and can never fail a call.
        self.on_sent = None
        # Called as on_slow(method, held_s) when a call held the connection
        # longer than SLOW_CALL_S. Never fails a call.
        self.on_slow = None
        # Called as on_http_error(note, nth) when a call was answered with
        # an HTTP status that is not 200: what http_errors keeps as its
        # last, and which one it is, counted from 1. It runs with the link
        # given back and can never fail a call.
        self.on_http_error: Any = None
        # Called with nothing; says whether the status stream shows, now,
        # a program that runs or is paused: True, False, or None when the
        # stream cannot say. While it says True the reads in
        # NOT_WHILE_A_PROGRAM_RUNS are not sent, and on None the controller
        # is asked first (see _held_back). Left None, as on a driver that
        # stands alone, nothing is held back.
        self.program_runs: Any = None
        # The last good answer to each of those reads: (answer, when by
        # the clock, when by the monotonic clock).
        self._kept: dict[str, tuple[Any, float, float]] = {}
        self.slow_calls: dict[str, Any] = {"count": 0, "worst_s": 0.0,
                                           "by_method": {}, "last": None}
        # Answers that came with an HTTP status other than 200 (see
        # _http_error_of): how many, how many with each status, and what
        # the last one held. Counted with the link in hand.
        self.http_errors: dict[str, Any] = {"count": 0, "by_status": {},
                                            "last": None}
        self._lock = PriorityLock()
        self._lock_wait_s = lock_wait_s
        # The call that has the link, for a stop to end if it is a read.
        # Its own small lock: a stop looks at it on its thread while the
        # call's thread sets and clears it.
        self._flight_lock = threading.Lock()
        self._in_flight: _Flight | None = None
        # How many stop routines run on the thread that reads this (see
        # a_stop): what such a thread sends is the routine's own.
        self._routine = threading.local()
        # How many runs of the routine that makes the outputs safe have
        # begun, and when the latest did (see safe_stops_begun). The lock
        # is for two that begin together; reading needs none.
        self._safe_stops: tuple[int, float | None] = (0, None)
        self._safe_stops_lock = threading.Lock()
        # What became of the commands of those runs, by the name of what
        # each was sent for (see note_safe_stop): the latest run whose
        # command was taken, and the latest whose command was not. Under
        # the same lock.
        self._left_by_safe_stops: dict[
            Hashable, list[tuple[int, float | None] | None]] = {}
        # How those runs left each output of the controller that they
        # wrote to (see note_safe_stop_output), by the output's kind and
        # number. Under the same lock.
        self._outputs_left_by_safe_stops: dict[
            tuple[str, int], _OutputLeft] = {}
        # How many such notes have been kept, for all outputs together
        # (see safe_stop_outputs_noted). Counted under the same lock;
        # reading needs none.
        self._safe_stop_outputs_noted = 0
        # Circuit breaker. See _call: after this many consecutive transport
        # failures the driver stops dialling for a moment instead of making
        # every caller wait out the socket timeout behind the lock.
        self._consecutive_transport_failures = 0
        self._last_transport_failure = 0.0
        self._offline_until = 0.0
        # 0 disables the breaker; see RobotSettings.offline_after_failures.
        self._offline_after_failures = int(offline_after_failures)
        self.connect_stalls = ConnectStalls()
        self._transport = _Transport(
            timeout, connect_timeout_s=min(connect_timeout_s, timeout),
            connect_attempts=connect_attempts, stalls=self.connect_stalls)
        self._rpc = xmlrpc.client.ServerProxy(
            f"http://{ip}:{port}", transport=self._transport,
            allow_none=True,
        )

    # -- plumbing ---------------------------------------------------------
    def _call(self, method: str, *args: Any,
              allow_refused: bool = False, priority: bool = False,
              lock_wait_s: Any = _DEFAULT_WAIT,
              timeout_s: float | None = None,
              ask_again: bool = False,
              first: Callable[[], None] | None = None) -> Any:
        """Send one command. allow_refused is a keyword-only escape hatch
        for the single route (shutdown) that legitimately needs a refused
        command.

        priority=True is for the stop path only (see stop_call): it skips the
        circuit breaker and goes to the front of the lock queue. lock_wait_s
        overrides how long an ordinary call waits for the lock (0 = do not
        wait at all, None = wait forever); the default uses the driver's.
        timeout_s shortens this one call's socket timeout, for background
        reads that must never hold the connection long.

        A command is put to the controller once. If its connection drops it
        is not sent a second time, because the first may have been carried
        out. A read is asked again, once. ask_again=True says the same of
        this call: it is for stop_call, whose calls make the cell safer
        however often they arrive.

        A call with both, priority and ask_again, is a call of the stop
        path. A read that has the link when it arrives is ended for it (see
        _make_way). The one other call that goes to the front, the start of
        a robot software install, has priority alone and waits for that
        read as every call does.

        While a stop routine runs (a_stop) the link is kept for calls of
        the stop path and for what the routine itself sends. Every other
        call waits here until the routine has ended, and a command some
        request asked for is not sent at all (_not_overtaken).

        first is the caller's own last look. It is called with the link in
        hand, after the look for a stop and right before the command is
        sent. What it raises goes to the caller, and nothing is sent. It
        is how a command is held against something that goes over this
        link and is no stop routine (the "on" of a sander against its
        "off"): what is sent after such a look goes out before whatever
        waits for the link. It must be quick, send nothing, and raise no
        OSError, which is read here as a lost connection.
        """
        # What a stop routine sends on its own thread, and a call of the
        # stop path wherever it comes from: neither waits for a routine to
        # end, and neither is refused because of one. (not_overtaken is
        # what lets the routine's own calls through.)
        own = bool(getattr(self._routine, "depth", 0))
        refusable = not (priority and ask_again)
        if not full_access() and (method in FORBIDDEN
                                  or method.startswith("system.")):
            raise RobotError(f"introspection is blocked: {method}")
        if method in REFUSED and not allow_refused and not full_access():
            raise RobotError(
                f"{method} is refused by FWS and will not be sent. It writes "
                f"firmware, halts the controller, or wedges the RPC channel. "
                f"See SAFETY.md. If you are certain, the caller must pass "
                f"allow_refused=True explicitly.")
        if not priority:
            # A rule of the protocol, not one of the guards, so full access
            # does not lift it. A stop is not checked: its arguments are the
            # gateway's own, and a stop that is refused is the worse mistake.
            found = unsendable(args)
            if found is not None:
                where, why = found
                at = f"argument {where[0]}" + "".join(
                    f", element {i}" for i in where[1:])
                raise Unsendable(
                    f"{method}: not sent -- {at}: {why}. XML-RPC cannot "
                    f"carry it, and what a controller makes of it is not "
                    f"known.")
        # Before anything is asked on the command's behalf (the version
        # of the robot software, below): that question would wait for the
        # stop to end, and the refusal with it.
        if refusable:
            self._not_overtaken(method)
        if method in NOT_WHILE_A_PROGRAM_RUNS and self._held_back(
                method, lock_wait_s, timeout_s):
            kept = self._kept.get(method)
            raise NotAsked(
                f"{method}: {NOT_ASKED_WHY}",
                *((kept[0], kept[1], time.monotonic() - kept[2])
                  if kept else ()))
        if (not priority and not full_access()
                and (method in MOTION_CALLS or method in CONFIG_CALLS)):
            self._firmware_gate(method, args)
        # FAIL FAST WHEN THE CONTROLLER IS GONE.
        #
        # Every call is serialised through one lock and every call waits out
        # its own socket timeout. With the controller unreachable that is
        # seconds per call, callers queue behind the lock, and the worker
        # threads fill up until the gateway stops answering HTTP at all --
        # including the endpoints that need no robot, which are exactly the
        # ones somebody is reaching for when the robot has vanished. Measured
        # on a cell with the arm unplugged: /openapi.json stopped answering.
        #
        # So after a few consecutive transport failures the driver declares
        # the controller down and refuses immediately for a short cooldown.
        # One call per cooldown still dials, so recovery is automatic and
        # takes at most that long. A controller that ANSWERS -- even to refuse
        # -- resets this: only transport failures count.
        #
        # A stop never takes this exit. Refusing a stop because earlier calls
        # failed is the wrong way round: the stop costs one socket timeout at
        # worst, and it is the call someone needs most when the link is bad.
        now = time.monotonic()
        if not priority and now < self._offline_until:
            raise TransportError(
                f"{method}: not attempted -- the controller at {self.ip} has "
                f"failed {self._consecutive_transport_failures} calls in a row "
                f"and is treated as unreachable for another "
                f"{self._offline_until - now:.1f} s. Reads that need no robot "
                f"still work."
            )
        if priority:
            asked = time.monotonic()
            met: list[tuple[str, bool] | None] = []
            self._lock.acquire(
                priority=True, through=own,
                on_wait=((lambda: met.append(self._make_way()))
                         if ask_again else None))
            if ask_again:
                heard = getattr(_heard, "waits", None)
                if heard is not None:
                    behind = met[0] if met else None
                    heard.append({
                        "call": method,
                        "waited_s": time.monotonic() - asked,
                        "behind": behind[0] if behind else None,
                        "ended": behind[1] if behind else None})
        else:
            wait = (self._lock_wait_s if lock_wait_s is _DEFAULT_WAIT
                    else lock_wait_s)
            if not self._lock.acquire(timeout=wait, through=own):
                raise LockBusy(
                    f"{method}: not attempted -- the driver was busy for "
                    f"{wait:.1f} s with other calls. Try again; a stop is "
                    f"never refused this way.")
        if timeout_s is None and not priority and is_read(method):
            # Reads only: a command cut short after the controller acted
            # would be reported as failed when it happened. What a read is,
            # is_read says, and not the name: GetTPDStartPose is none.
            timeout_s = getattr(_background, "timeout_s", None)
        held_from = time.monotonic()
        flight = _Flight(method, read=not priority and is_read(method))
        with self._flight_lock:
            self._in_flight = flight
            # A stop that took its place at the front between this call
            # getting the link and saying so here found nothing to end. It
            # is waiting all the same, so the read does not go out.
            if flight.read and self._lock.stop_waiting():
                flight.given_up = True
        self._transport.flight = flight
        self._transport.call_timeout = timeout_s
        # A read changes nothing by being asked twice, and a stop is sent
        # again as a person would send it. Any other command is put once,
        # the one that goes to the front of the queue included.
        self._transport.ask_again = ask_again or is_read(method)
        self._transport.opened = False
        http_error: tuple[dict[str, Any], int] | None = None
        try:
            try:
                if flight.given_up:
                    raise GivenUp(
                        f"{method}: not sent: a stop was waiting for the "
                        f"link")
                # Once more, with the link in hand: a stop may have come
                # and gone while this waited for it. In here, so that the
                # link is given back.
                if refusable:
                    self._not_overtaken(method)
                if first is not None:
                    first()
                if method in _CHANGES_THE_PAYLOAD:
                    # Whatever comes of it, an answer kept from before may
                    # not be what the controller holds after.
                    self._kept.clear()
                result = getattr(self._rpc, method)(*args)
            except xmlrpc.client.Fault as e:
                # The controller answered, so the transport is fine.
                self._consecutive_transport_failures = 0
                raise ControllerFault(
                    f"{method}: fault {e.faultCode}: {e.faultString}",
                    code=e.faultCode,
                ) from e
            except OSError as e:
                # Includes socket.timeout, ConnectionRefusedError and
                # ConnectionResetError, all OSError subclasses.
                failed_at = time.monotonic()
                if flight.given_up:
                    # Ended for a stop, by the gateway itself: that says
                    # nothing about the controller, so the breaker does
                    # not count it.
                    raise self._gave_up(flight, failed_at) from e
                # What became of a command, as far as it can be told from
                # here: with no connection opened nothing was sent, and
                # after that nobody knows.
                unknown = not is_read(method) and self._transport.opened
                said = f"{method}: transport error: {e}"
                if not is_read(method):
                    said += f". {NOT_KNOWN}" if unknown else f". {NOT_SENT}"
                error = TransportError(said)
                error.maybe_carried_out = unknown
                # A call given a shortened timeout (a background read) is
                # not evidence that the controller is gone: on 3.9.8 it
                # ignores connects for seconds during a run. Counting those
                # tripped the breaker and refused pause, resume and loads
                # mid-run. Only full-timeout failures count.
                if timeout_s is not None:
                    raise error from e
                if failed_at - self._last_transport_failure > FAILURE_WINDOW_S:
                    self._consecutive_transport_failures = 0
                self._last_transport_failure = failed_at
                self._consecutive_transport_failures += 1
                if (self._offline_after_failures
                        and self._consecutive_transport_failures
                        >= self._offline_after_failures):
                    self._offline_until = failed_at + OFFLINE_COOLDOWN_S
                    # A controller that went away may come back as a
                    # different firmware (that is what an upgrade looks
                    # like from here). Read the version again.
                    self.software, self.firmware = None, None
                raise error from e
            except (http.client.HTTPException, xmlrpc.client.Error) as e:
                if flight.given_up:
                    # Ended for a stop while the answer was arriving: what
                    # there is of it is no answer.
                    raise self._gave_up(flight, time.monotonic()) from e
                # An answer came and could not be read: an HTTP status that
                # is not 200, or a body the library could not make a value
                # of (see _Transport.parse_response). The controller is
                # there, so this resets the count as a fault does.
                self._consecutive_transport_failures = 0
                # What an answer with such a status held, for whoever asks
                # later why it came. Said once the link is given back.
                http_error = self._http_error_of(method, flight)
                why = _why_unreadable(e)
                unread = Unreadable(
                    f"{method}: the answer could not be read ({why})."
                    + ("" if is_read(method) else f" {NOT_KNOWN}"), why)
                unread.maybe_carried_out = not is_read(method)
                raise unread from e
            self._consecutive_transport_failures = 0
            if method == "GetSoftwareVersion":
                self._note_version(result)
            # Kept for the time it is not asked. An error code is no answer
            # to the question.
            if (method in NOT_WHILE_A_PROGRAM_RUNS
                    and isinstance(result, list) and result
                    and result[0] == 0):
                self._kept[method] = (result, time.time(), time.monotonic())
        finally:
            # Before the link is given to the next call: from here on a
            # stop finds no read of this call to end, and so cannot reach
            # the socket of the call that follows.
            with self._flight_lock:
                self._in_flight = None
            self._transport.flight = None
            self._transport.call_timeout = None
            self._lock.release()
            self._note_held(method, time.monotonic() - held_from)
            if http_error is not None and self.on_http_error is not None:
                with contextlib.suppress(Exception):
                    self.on_http_error(*http_error)
        if self.on_sent is not None:
            with contextlib.suppress(Exception):
                self.on_sent(method, args, result)
        return result

    def _held_back(self, method: str, lock_wait_s: Any,
                   timeout_s: float | None) -> bool:
        """Whether `method`, one of NOT_WHILE_A_PROGRAM_RUNS, stays unsent
        now.

        `program_runs` says yes or no where the status stream can. Where it
        cannot (it gives None, or fails: a stream that is stale, or not
        there yet on a gateway that starts during a run), the controller is
        asked, with the caller's own patience, and only "no program" lets
        the question out. No answer to that is the caller's failure, as it
        happened. An answer that is none of stopped, running and paused
        leaves nothing that says no program runs, so the question is not
        sent then either.

        A driver nobody gave a `program_runs` holds nothing back.
        """
        says = self.program_runs
        if says is None:
            return False
        try:
            runs = says()
        except Exception:
            runs = None
        if runs is not None:
            return bool(runs)
        rtn = self._call("GetProgramState", lock_wait_s=lock_wait_s,
                         timeout_s=timeout_s)
        state = (rtn[1] if isinstance(rtn, list) and len(rtn) > 1
                 and rtn[0] == 0 else None)
        if state == 1:
            return False
        if state in (2, 3):
            return True
        raise TransportError(
            f"{method}: not sent: nothing says whether a program runs (the "
            f"status does not, and GetProgramState answered {rtn!r})")

    def _make_way(self) -> tuple[str, bool] | None:
        """A stop has taken its place at the front and the link is held.
        If a read holds it, the read is ended: its socket is shut down, so
        whatever it waits for there it stops waiting for, and its thread
        gives the link up. A command is left alone and waited for, and so
        is another call of the stop path.

        Says which call holds the link and whether it was ended, or None
        when that call has not said yet which it is.

        This opens no second connection. The stop dials when the read's
        thread has closed its socket and released the link, so the
        controller sees what it sees when a read times out: a client that
        hangs up without waiting for the answer, and a new connection
        after. It only sees it sooner.

        A read that is still connecting has no socket to shut down. It
        finds out when that attempt to connect ends, within the connect
        timeout, and sends nothing.

        Runs on the stop's thread, inside PriorityLock.acquire.
        """
        with self._flight_lock:
            flight = self._in_flight
            if flight is None:
                # It got the link a moment ago. If it is a read, it finds
                # this stop waiting and does not go out (see _call).
                return None
            if not flight.read:
                return flight.method, False
            flight.given_up = True
            # Under the same lock that clears _in_flight: the socket this
            # reaches is that read's, or none.
            self._transport.end_read()
            return flight.method, True

    @staticmethod
    def _gave_up(flight: _Flight, at: float) -> GivenUp:
        return GivenUp(
            f"{flight.method}: given up after {at - flight.since:.2f} s on "
            f"the wire: a stop was waiting for the link")

    def _http_error_of(self, method: str, flight: _Flight
                       ) -> tuple[dict[str, Any], int] | None:
        """What the answer of the call in hand held, where it came with an
        HTTP status that is not 200, and which such answer it is, counted
        from 1. None for every other answer. Called with the link in hand,
        which is what keeps the count; it never fails a call.

        SEEN on an FR20 on robot software 3.9.8 (23, 26 and 28 Dec 2026):
        the controller's own server answered two program loads, the read
        after one of them, two questions of a path check and a start with
        "HTTP 408 Request Timeout". The gateway kept the status line of
        each and nothing else, so what that server calls itself, what it
        sent with the status and how long it took to are not known. This
        keeps them for the next one. It does not say why one comes.

        `after_s` runs from the moment the call had the link to the moment
        its answer had been read, the connect included.
        """
        try:
            answer = self._transport.error_answer()
            if answer is None:
                return None
            note = {
                "method": method,
                "status": int(answer.status),
                "reason": str(answer.reason or "")[:ERROR_HEADER_CHARS],
                "after_s": round(time.monotonic() - flight.since, 3),
                "headers": {
                    str(name)[:ERROR_HEADER_CHARS]:
                        str(value)[:ERROR_HEADER_CHARS]
                    for name, value in answer.getheaders()[:ERROR_HEADERS]},
                # As text, whatever it is: a byte that is no UTF-8 becomes
                # the replacement character.
                "body": answer.kept.decode("utf-8", "replace"),
                "body_bytes": answer.body_bytes,
                "at": time.time()}
            kept = self.http_errors
            kept["count"] += 1
            status = str(note["status"])
            kept["by_status"][status] = kept["by_status"].get(status, 0) + 1
            kept["last"] = note
            return note, kept["count"]
        except Exception:
            return None

    def _note_held(self, method: str, held_s: float) -> None:
        """Record a call that kept everyone else waiting. On the FR20 a
        status gap of 1.2 s every 15 s was seen with nothing in the access
        log to explain it (16 Dec 2026); this names the call."""
        if held_s <= SLOW_CALL_S:
            return
        with contextlib.suppress(Exception):
            s = self.slow_calls
            s["count"] += 1
            s["worst_s"] = max(s["worst_s"], round(held_s, 3))
            m = s["by_method"].setdefault(method, {"count": 0, "worst_s": 0.0})
            m["count"] += 1
            m["worst_s"] = max(m["worst_s"], round(held_s, 3))
            s["last"] = {"method": method, "held_s": round(held_s, 3),
                         "at": time.time()}
            if self.on_slow is not None:
                self.on_slow(method, held_s)

    # -- firmware ---------------------------------------------------------
    def _note_version(self, result: Any) -> None:
        """Remember the robot software version from a GetSoftwareVersion
        reply ([0, hardware, software, qnx]), whoever asked for it."""
        if (isinstance(result, list) and len(result) >= 3 and result[0] == 0
                and isinstance(result[2], str)):
            self.software = result[2]
            self.hardware = result[1] if isinstance(result[1], str) else None
            self.firmware = fw.FirmwareVersion.parse(result[2])

    def detect_firmware(self, *, force: bool = False,
                        ) -> fw.FirmwareVersion | None:
        """The controller's firmware version, read once and remembered.

        A failed read is retried at most every FIRMWARE_RETRY_S unless
        forced, and leaves the answer None: unknown, not assumed."""
        if self.firmware is not None and not force:
            return self.firmware
        now = time.monotonic()
        if not force and now - self._firmware_tried < FIRMWARE_RETRY_S:
            return self.firmware
        self._firmware_tried = now
        with contextlib.suppress(RobotError):
            self._call("GetSoftwareVersion")
        return self.firmware

    def _firmware_gate(self, method: str, args: tuple[Any, ...]) -> None:
        """Refuse a call whose shape does not fit this firmware.

        If the version has not been read yet it is read now. A controller
        that does not answer raises its TransportError from here, which is
        the honest reason nothing moved. Stops never come through this."""
        if self.firmware is None:
            try:
                self._call("GetSoftwareVersion")
            except TransportError:
                raise
            except RobotError:
                pass          # answered, but no readable version: unknown
        reason = fw.refusal(method, args, self.firmware,
                            self.trust_unlisted_firmware,
                            moves=method in MOTION_CALLS)
        if reason:
            raise RobotError(reason)

    def busy(self) -> bool:
        """True while a call holds the connection. A hint, not a guarantee:
        it can change the moment it is read."""
        return self._lock.locked()

    @contextlib.contextmanager
    def a_stop(self, *, safe_stop: bool = False) -> Iterator[None]:
        """A stop routine runs inside this, from before its first call to
        after its last (fws/stopping.py: safe_stop and stop_program).

        Until the last routine that runs has ended, the link goes to the
        calls of the stop path, whoever makes them, and to what this
        routine sends on this thread. Every other call waits: a question
        is asked when the routine has ended, and so is what the gateway
        sends by itself in the background. Each call of a stop already
        went to the front of the queue, but between two of them the link
        was free, and a call that waited for it could take it there: an
        output set again after the stop had made it safe, and before the
        program was stopped. The routine's thread is usually the quicker
        one; it is not when a step of the routine takes its time between
        two calls.

        A command some request asked for does not wait. It is not sent
        (see _not_overtaken).

        One call of the stop path by itself (a tool switched off, the arm
        taken out of hand-guide) is no routine and has none of this.

        `safe_stop` is for the routine that makes the outputs safe and
        tells the tools to stop (stopping.safe_stop), and for no other:
        its runs are counted, from here on (see safe_stops_begun).
        """
        self._lock.reserve()
        outer = getattr(self._routine, "safe_stop", None)
        if safe_stop:
            # After the link is kept for the routine and before its first
            # call: a command that is let through from now on is one the
            # routine's own follow.
            with self._safe_stops_lock:
                self._safe_stops = (self._safe_stops[0] + 1, time.time())
                # Which run this thread is in, for what it notes of it
                # (note_safe_stop). Another may begin before it ends.
                self._routine.safe_stop = self._safe_stops
        self._routine.depth = getattr(self._routine, "depth", 0) + 1
        try:
            yield
        finally:
            self._routine.depth -= 1
            self._routine.safe_stop = outer
            self._lock.unreserve()

    def safe_stops_begun(self) -> tuple[int, float | None]:
        """How many runs of the stop routine that makes the outputs safe
        (stopping.safe_stop) have begun on this driver, and when the
        latest of them began (time.time(); None before the first). Nothing
        is sent to find that out.

        It is for whoever keeps a record of something that routine
        switches off without telling them (the sander: fws/sanding_api.py).
        Read before the look that lets an "on" through (not_overtaken),
        the number says afterwards whether a run has begun since: such a
        run sent its "off" after that "on". A run from before the look had
        ended when the "on" was let through, or the look refused it.

        A routine that stops the program and the motion and nothing else
        (stopping.stop_program) is not counted. It switches nothing off.

        That a run has begun does not say what it did. How it left an
        output of the controller is in safe_stop_left_output, and what
        became of its command for a tool in safe_stops_left. Nor does it
        say that the run has made its last write: see
        safe_stop_outputs_noted.
        """
        return self._safe_stops

    def note_safe_stop(self, what: Hashable, took: bool,
                       run: tuple[int, float | None] | None = None) -> None:
        """Note what became of the command that a run of that routine
        sent for `what`: whether it was taken. Nothing is sent.

        `what` names the thing the command was for: a tool on a network
        of its own, by a name its owner chooses. An output of the
        controller has a note of its own (note_safe_stop_output), because
        one run can write to it more than once.

        `run` says which run sent it, as safe_stops_begun gave it before
        the command went out. It is for a step that has a thread to
        itself (stopping.FIRST_ON_STOP). Left out, it is the run of the
        routine on this thread, and outside one nothing is noted: one
        call of the stop path by itself is no run.

        A run is held against a record by when it began, never by when
        its answer came. An answer can be late: the routine gives up on a
        tool after a second, and what the tool says then is still the
        answer to a command from before whatever was sent since.
        """
        if run is None:
            run = getattr(self._routine, "safe_stop", None)
        if run is None:
            return
        with self._safe_stops_lock:
            left = self._left_by_safe_stops.setdefault(what, [None, None])
            i = 0 if took else 1
            noted = left[i]
            # Two runs at once note in either order. The later run stays.
            if noted is None or noted[0] <= run[0]:
                left[i] = run

    def safe_stops_left(self, what: Hashable) -> tuple[
            tuple[int, float | None] | None, tuple[int, float | None] | None]:
        """For `what` (see note_safe_stop): the latest run of the stop
        routine whose command for it was taken, and the latest whose
        command was not. Each is a run as safe_stops_begun gives it, the
        number it began as and when it began, or None where there has
        been none. Nothing is sent.

        It is for the record of something that routine switches off
        without telling its owner (the sander: fws/sanding_api.py). Such a
        record notes how many runs had begun when its own command went
        out. A run with a higher number sent its command after that one,
        and here is what became of it.

        That a command was taken is the tool's answer to it, and no
        reading of the tool.
        """
        with self._safe_stops_lock:
            left = self._left_by_safe_stops.get(what)
            return (left[0], left[1]) if left else (None, None)

    def note_safe_stop_output(
            self, kind: str, index: int, left_at: float | None,
            run: tuple[int, float | None] | None = None) -> None:
        """Note how a run of that routine left an output of the
        controller that it wrote to: at `left_at`, the value it was
        written with, or None where that cannot be said
        (stopping.left_at). Nothing is sent.

        One note for an output and a run, when the run has made its last
        write to it. A run writes to an output more than once where the
        settings list it twice, and where a named signal sits on an
        output that the settings list as well. The last write stands, so
        a note for each write would say "left at 0" of an output that the
        same run then set to 1.

        `kind` is the output's kind as [safety] safe_outputs names it.
        `run` as for note_safe_stop: left out, it is the run of the
        routine on this thread, and outside one nothing is noted.

        Runs can be under way at the same moment, and each notes where
        its own writes left the output. In which order the writes of two
        of them went out, nobody has noted. Of two such runs the note of
        the one that began later was kept, whichever of them had written
        last: where every stop writes 1 and then 0, and the 0 of the run
        that began earlier was not taken, "left at 0" was kept for an
        output that stood at 1 (reproduced on the simulator, 26 Dec 2026;
        not seen on a cell).

        So the notes of runs at once are held against each other. A run
        that began when the runs before had noted the output wrote after
        them, and what it says stands alone. A run that had begun before
        that wrote at the same time as they did: the output is then known
        only where it says what they said, because the write that was
        made last is one of theirs. The run that is kept is the one of
        them that began last.
        """
        if run is None:
            run = getattr(self._routine, "safe_stop", None)
        if run is None:
            return
        key = (str(kind), int(index))
        at = None if left_at is None else float(left_at)
        with self._safe_stops_lock:
            self._safe_stop_outputs_noted += 1
            noted = self._safe_stop_outputs_noted
            begun = self._safe_stops[0]
            kept = self._outputs_left_by_safe_stops.get(key)
            if kept is None or run[0] > kept.begun:
                # It began after the last of those notes, and a run
                # notes after its last write.
                left = _OutputLeft(run, at, begun, True, noted)
            elif kept.alone and run[0] == kept.run[0]:
                # The same run once more, and no other has noted since.
                left = _OutputLeft(kept.run, at, begun, True, noted)
            else:
                left = _OutputLeft(
                    run if run[0] > kept.run[0] else kept.run,
                    at if at == kept.at else None,
                    begun, False, noted)
            self._outputs_left_by_safe_stops[key] = left

    def safe_stop_outputs_noted(self) -> int:
        """How many notes of how a run of the stop routine left an output
        of the controller have been kept (note_safe_stop_output), for all
        outputs together. Nothing is sent.

        It is for the record of something on such an output that the
        routine switches without telling its owner (the sander:
        fws/sanding_api.py). Read before a command of the owner's own goes
        out, it says afterwards which notes are from after that:
        safe_stop_left_output gives, with how an output was left, how many
        notes there were when it was last noted.

        How many runs had begun does not say that (safe_stops_begun). A
        run writes to the outputs before the program is stopped and again
        after, so a command can go out in the middle of a run that began
        before it, and that run's last write follows the command.

        One count for all outputs, because which output the owner's thing
        is on can change.

        A run notes when all its writes are done. So a note from after a
        command says that the run was still writing when the command went
        out. Its last write to that output may have come just before the
        command all the same.
        """
        return self._safe_stop_outputs_noted

    def safe_stop_left_output(self, kind: str, index: int) -> tuple[
            tuple[int, float | None], float | None, int] | None:
        """The latest run of the stop routine that wrote to this output
        of the controller, how the output was left, and how many notes
        had been kept when that was last noted. None altogether where no
        run has written to the output. Nothing is sent.

        The run is as safe_stops_begun gives it, the number it began as
        and when it began. Of runs that wrote to the output at once it is
        the one that began last.

        The value is the one the output was written with: 0 or 1 for a
        digital output, percent of its range for an analog one. It is
        None where it cannot be said: a write was not taken
        (stopping.left_at), or runs that wrote to the output at once did
        not leave it at the same value (note_safe_stop_output).

        The count is as safe_stop_outputs_noted gives it. It is for the
        record of something on that output which the routine switches
        without telling its owner (the sander: fws/sanding_api.py). Such
        a record reads the count before its own command goes out. Where
        this one is higher, a run was still writing to the output then,
        or has written to it since.

        That a write was taken is the controller's answer to it. It is
        not a reading of the output: an output is commanded and never
        confirmed (config.SafeOutput).
        """
        with self._safe_stops_lock:
            kept = self._outputs_left_by_safe_stops.get(
                (str(kind), int(index)))
        return None if kept is None else (kept.run, kept.at, kept.noted)

    def _not_overtaken(self, method: str) -> None:
        """Raise Overtaken when `method` is a command that a request asked
        for (asked_now) and a stop routine is running, or one has ended
        since that request arrived.

        A request to start a program asks the controller a few things
        first. On the simulator those questions waited for the link behind
        a slow read, a stop came and was served first, the questions were
        answered, and the program was started: after the stop, by a request
        from before it (25 Dec 2026; not seen on a cell). So what a request
        sends is held against the moment the request arrived, not the
        moment the command got as far as this. A request that arrives
        while a stop runs is told so at once, and sends its command again
        when the stop is done.

        A question is never refused: asking changes nothing, and the
        answer is then one from after the stop. What nobody asked for (no
        asked_now around it: the gateway's own work in the background) is
        not refused either. It waits for the link like a question.
        """
        if not is_read(method):
            self.not_overtaken(method)

    def not_overtaken(self, call: str) -> None:
        """Raise Overtaken for `call`, a command, when a request asked for
        it (asked_now) and a stop routine is running, or one has ended
        since that request arrived. Nothing is sent to find that out.

        _call asks this for every command it sends. It is there by itself
        for the commands that do not go over this link, which this link
        therefore holds against nothing: the start of a tool on the
        network, a write to a device on Modbus. Whoever sends one asks
        here first, under the name the refusal is to carry.

        Nobody has the link in hand at that moment, so a stop can begin
        as soon as this has returned. Who sends such a command either
        looks again when it has been sent, and undoes it (the start of a
        sander on the network), or looks while holding what the stop's own
        command to the same device waits for (a write to a Modbus device).

        What a stop routine sends itself, on its own thread, is never
        refused, here as in _call.
        """
        if getattr(self._routine, "depth", 0):
            return
        asked = _asked.get()
        if asked is None:
            return
        if self._lock.reserved():
            raise Overtaken(call, running=True)
        # `<=`: where the clock gives both the same reading, the request
        # counts as the earlier one. That is the side on which nothing is
        # sent.
        if asked <= self._lock.unreserved_at:
            raise Overtaken(call, running=False)

    def stop_call(self, method: str, *args: Any) -> Any:
        """Send one stop-path command: front of the queue, past the breaker.

        Only for calls that make the cell safer (safe outputs, ProgramStop,
        StopMotion, ImmStopJOG). Anything else sent this way would jump the
        queue for no reason and starve the stop it is supposed to serve.

        If the connection drops, such a call is sent a second time, as a
        read is and as no other command is. So it is also only for calls
        that do no harm by arriving twice.
        """
        return self._call(method, *args, priority=True, ask_again=True)

    @staticmethod
    def _ok(result: Any, method: str) -> list[Any]:
        """Fairino returns [errcode, ...]; errcode 0 means success."""
        if isinstance(result, list):
            if result[0] != 0:
                raise RobotError(f"{method} returned error {result[0]}")
            return result[1:]
        if result != 0:
            raise RobotError(f"{method} returned error {result}")
        return []

    # -- read-only --------------------------------------------------------
    def version(self) -> Version:
        hw, sw, qnx = self._ok(self._call("GetSoftwareVersion"), "GetSoftwareVersion")
        return Version(hardware=hw, software=sw, qnx=qnx)

    def joints(self) -> list[float]:
        return self._ok(self._call("GetActualJointPosDegree", 0), "joints")

    def tcp_pose(self) -> list[float]:
        return self._ok(self._call("GetActualTCPPose", 0), "tcp_pose")

    def error_code(self, **call: Any) -> tuple[int, int]:
        """(main, sub). `call` passes lock_wait_s / timeout_s to _call."""
        r = self._call("GetRobotErrorCode", **call)
        return int(r[1]), int(r[2])

    def motion_done(self) -> bool:
        return bool(self._ok(self._call("GetRobotMotionDone"), "motion_done")[0])

    def forward_kin(self, joints: list[float]) -> list[float]:
        return self._ok(
            self._call("GetForwardKin", [float(j) for j in joints]), "forward_kin"
        )

    def _six(self, method: str) -> list[float]:
        """A read that answers six numbers after its error code: flat, or
        in a list of their own (the two shapes fws.tool_table reads). An
        error code, or fewer than six numbers, raises: zeros behind an
        error are not an offset of zero."""
        got = self._ok(self._call(method, 0), method)
        if len(got) == 1 and isinstance(got[0], list):
            got = got[0]
        if len(got) < 6:
            raise RobotError(
                f"{method} returned {len(got)} values where six were "
                f"expected")
        return [float(v) for v in got[:6]]

    def tool_offset(self) -> list[float]:
        """The active tool's offset from the flange: x, y, z in millimetres,
        then rx, ry, rz in degrees. GetForwardKin answers for this tool."""
        return self._six("GetTCPOffset")

    def work_frame_offset(self) -> list[float]:
        """The active work frame's offset from the base, the same six
        numbers. All zero when no work frame is active."""
        return self._six("GetWObjOffset")

    # -- state changing ---------------------------------------------------
    def set_mode(self, manual: bool) -> None:
        """0 = automatic, 1 = manual."""
        self._ok(self._call("Mode", 1 if manual else 0), "Mode")
        self.last_set_mode = "manual" if manual else "auto"
        self.last_set_mode_at = time.time()

    def enable(self, on: bool) -> None:
        """Releases/engages the brakes. Not an emergency stop in either
        direction — the physical E-stop is hardware only."""
        self._ok(self._call("RobotEnable", 1 if on else 0), "RobotEnable")

    def jog(self, joint: int, positive: bool, max_dis: float,
            vel: float) -> None:
        """Bounded single-joint jog. Wire arg order is (ref, nb, dir,
        vel, acc, max_dis) — not the SDK's Python signature order."""
        if not 1 <= joint <= 6:
            raise RobotError("joint must be 1..6")
        if not 0 < max_dis <= 15.0:
            raise RobotError("max_dis must be in (0, 15] degrees")
        if not 0 < vel <= 30.0:
            raise RobotError("vel must be in (0, 30] percent")
        self._ok(
            self._call("StartJOG", 0, joint, 1 if positive else 0,
                       float(vel), 100.0, float(max_dis)),
            "StartJOG",
        )

    # ref values for StartJOG, from the SDK's own documentation:
    #   0 = joint space, 2 = base frame, 4 = tool frame, 8 = workpiece frame
    FRAME_REF: ClassVar[dict[str, int]] = {"base": 2, "tool": 4}

    def jog_linear(self, axis: int, positive: bool, max_dis: float,
                   vel: float, frame: str = "base") -> None:
        """Bounded Cartesian jog. axis 1/2/3 translate X/Y/Z (mm); axis
        4/5/6 rotate X/Y/Z (deg). Wire order StartJOG(ref, nb, dir, vel,
        acc, max_dis)."""
        ref = self.FRAME_REF.get(frame)
        if ref is None:
            raise RobotError(f"unknown frame {frame!r}")
        if not 1 <= axis <= 6:
            raise RobotError("axis must be 1..6")
        cap = 50.0 if axis <= 3 else 15.0      # mm for translation, deg for rotation
        if not 0 < max_dis <= cap:
            raise RobotError(f"max_dis must be in (0, {cap}]")
        if not 0 < vel <= 30.0:
            raise RobotError("vel must be in (0, 30] percent")
        self._ok(
            self._call("StartJOG", ref, axis, 1 if positive else 0,
                       float(vel), 100.0, float(max_dis)),
            "StartJOG",
        )

    def inverse_kin(self, pose: list[float], kind: int = 0,
                    config: int = -1) -> list[float]:
        """Cartesian pose -> joint angles. kind: 0 = absolute base frame,
        1 = relative base, 2 = relative tool. config -1 solves from the
        current joint position."""
        r = self._call("GetInverseKin", int(kind),
                       [float(x) for x in pose], int(config))
        if not isinstance(r, list) or r[0] != 0:
            raise RobotError(f"GetInverseKin returned {r}")
        return [float(x) for x in r[1:7]]

    def move_l(self, pose: list[float], joints: list[float], tool: int = 0,
               user: int = 0, vel: float = 20.0, ovl: float = 100.0,
               blend_r: float = 0.0, acc: float = 0.0) -> None:
        """Linear Cartesian move — a single command, not a path runner.

        On the wire MoveL takes ONE flat 33-element array, not the separate
        arguments its Python signature advertises:

            [0:6]   joint_pos j1..j6      (IK solution for the target pose)
            [6:12]  desc_pos x,y,z,rx,ry,rz
            [12]    tool          [13]  user
            [14]    vel           [15]  acc          [16] ovl
            [17]    blendR        [18]  blendMode
            [19:23] exaxis_pos    [23]  search       [24] offset_flag
            [25:31] offset_pos    [31]  oacc         [32] velAccParamMode

        blend_r -1.0 blocks until the move completes (holding the lock for the
        whole move, making a stop impossible); default 0.0 is non-blocking and
        motion_done() is polled instead.
        """
        if len(pose) != 6 or len(joints) != 6:
            raise RobotError("pose and joints must each have 6 elements")
        if not 0 < vel <= 50.0:
            raise RobotError("vel must be in (0, 50] percent")
        j = [float(x) for x in joints]
        p = [float(x) for x in pose]
        head = [int(tool), int(user), float(vel), float(acc), float(ovl),
                float(blend_r)]
        exaxis, offset = [0.0, 0.0, 0.0, 0.0], [0.0] * 6
        # The shape MoveL takes depends on the firmware (see fws/firmware.py):
        # twelve arguments up to robot software 3.8.1, thirteen once blendMode
        # was added, one flat list of 33 values from 3.8.5. Only the list has
        # been run on a robot (v3.8.5.1); the other two are what Fairino's SDK
        # for those releases sends, and need a first move at low speed.
        shapes = fw.expect("MoveL", self.detect_firmware()).shapes
        if "[33]" in shapes or not shapes:
            # No known shape (unlisted firmware): build the list anyway and
            # let the gate in _call decide whether it may be sent.
            args: tuple[Any, ...] = (
                j + p + head
                + [0]                      # blendMode 0 = inscribed transition
                + exaxis
                + [0, 0]                   # search, offset_flag
                + offset
                + [100.0, 0],              # oacc, velAccParamMode 0 = percent
            )
        elif "13" in shapes:
            args = (j, p, *head, 0, exaxis, 0, 0, offset)
        elif "12" in shapes:
            args = (j, p, *head, exaxis, 0, 0, offset)
        else:
            raise RobotError(
                f"MoveL not sent: FWS has no builder for the shape this "
                f"firmware takes ({', '.join(shapes)}). See "
                f"GET /api/v1/system/firmware.")
        self._ok(self._call("MoveL", *args), "MoveL")

    def stop_motion(self) -> None:
        """Stop a program-space move (MoveL/MoveJ).

        ImmStopJOG does NOT stop these -- it only stops jogs. NOT an
        emergency stop.
        """
        self._ok(self.stop_call("StopMotion"), "StopMotion")

    def set_speed(self, vel: float) -> None:
        """Global speed override, percent."""
        if not 0 < vel <= 100:
            raise RobotError("vel must be in (0, 100]")
        self._ok(self._call("SetSpeed", int(vel)), "SetSpeed")

    def stop(self) -> None:
        """Functional stop of jog motion. NOT an emergency stop."""
        self._ok(self.stop_call("ImmStopJOG"), "ImmStopJOG")

    def program_stop(self) -> None:
        """Stop the controller's Lua interpreter so it issues no new move or
        output. Sent on the stop path. NOT an emergency stop."""
        self._ok(self.stop_call("ProgramStop"), "ProgramStop")

    def set_safe_digital(self, index: int, value: int) -> None:
        """Drive a control-box DO to its safe value on the stop path."""
        self._ok(self.stop_call("SetDO", int(index), int(value), 0, 0), "SetDO")

    def set_safe_tool_digital(self, index: int, value: int) -> None:
        """Drive a tool-flange DO to its safe value on the stop path."""
        self._ok(self.stop_call("SetToolDO", int(index), int(value), 0, 0),
                 "SetToolDO")

    def set_safe_analog(self, index: int, percent: float) -> None:
        """Drive a control-box AO to its safe value on the stop path. The
        wire takes a 12-bit DAC count, so 100 % is 4095."""
        self._ok(self.stop_call("SetAO", int(index), float(percent) * 40.95, 0),
                 "SetAO")

    def reset_errors(self) -> None:
        """Clear latched controller faults.

        Does NOT clear the underlying condition. If the arm is sitting on a
        soft limit, the fault returns the moment you jog further into it --
        you must jog away from the limit after resetting.
        """
        self._ok(self._call("ResetAllError"), "ResetAllError")

    def joint_limits(self) -> list[tuple[float, float]]:
        """Soft limits as [(min, max)] per joint, read from the controller."""
        r = self._call("GetJointSoftLimitDeg", 1)
        if not isinstance(r, list) or r[0] != 0:
            raise RobotError(f"GetJointSoftLimitDeg returned {r}")
        v = r[1:13]
        return [(float(v[2 * i]), float(v[2 * i + 1])) for i in range(6)]
