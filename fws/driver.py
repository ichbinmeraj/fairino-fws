"""Robot driver: raw XML-RPC on port 20003 (does not use fairino-python-sdk).

Hard rules enforced here: no XML-RPC introspection (system.listMethods powers
off the controller); every jog is bounded by max_dis; explicit socket timeouts
on every call.
"""
from __future__ import annotations

import contextlib
import http.client
import socket
import threading
import time
import xmlrpc.client
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, ClassVar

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
_DEFAULT_WAIT = object()   # sentinel: use the driver's own lock wait


class PriorityLock:
    """A mutex where stop calls go ahead of everything that is waiting.

    One XML-RPC connection, one call at a time: that does not change. What
    changes is the order in which waiters get the connection. A stop that
    arrives behind the 2 Hz fault poller and a queue of uploads used to wait
    for all of them, each allowed its full socket timeout. Now it waits only
    for the one call already on the wire.

    It cannot interrupt that call. Cutting the in-flight request would need a
    second connection to 20003, which the firmware may not tolerate; test that
    on the bench before relying on it.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._held = False
        self._priority_waiting = 0

    def acquire(self, *, priority: bool = False,
                timeout: float | None = None) -> bool:
        with self._cond:
            if priority:
                self._priority_waiting += 1
                try:
                    while self._held:
                        self._cond.wait()
                finally:
                    self._priority_waiting -= 1
                self._held = True
                return True
            deadline = None if timeout is None else time.monotonic() + timeout
            while self._held or self._priority_waiting:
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
            # Wake everyone only when a stop is waiting, so it is the one that
            # gets in; otherwise one ordinary waiter is enough. Waking every
            # waiter on every release costs real CPU when many are queued.
            if self._priority_waiting:
                self._cond.notify_all()
            else:
                self._cond.notify()

    def locked(self) -> bool:
        with self._cond:
            return self._held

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


class TransportError(RobotError):
    """The request never reached the controller, or no answer came. Says
    nothing about firmware support."""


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


class _Connection(http.client.HTTPConnection):
    """An HTTP connection that dials with its own short timeout and tries a
    fresh socket instead of waiting out the kernel's SYN backoff."""

    connect_timeout_s = CONNECT_TIMEOUT_S
    connect_attempts = CONNECT_ATTEMPTS
    stalls: ConnectStalls | None = None
    #: Called when a socket to the controller is open. Until then nothing
    #: of the request has been sent.
    on_open: Any = None

    def connect(self) -> None:
        last: OSError | None = None
        started = time.monotonic()
        attempts = max(1, self.connect_attempts)
        for attempt in range(1, attempts + 1):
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
            if attempt > 1 and self.stalls is not None:
                self.stalls.note("recovered", attempt,
                                 time.monotonic() - started)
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
        conn.on_open = self._note_open
        return conn

    def _note_open(self) -> None:
        self.opened = True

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
        if self.ask_again:
            return super().request(host, handler, request_body, verbose)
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
        self.slow_calls: dict[str, Any] = {"count": 0, "worst_s": 0.0,
                                           "by_method": {}, "last": None}
        self._lock = PriorityLock()
        self._lock_wait_s = lock_wait_s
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
              ask_again: bool = False) -> Any:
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
        """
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
            self._lock.acquire(priority=True)
        else:
            wait = (self._lock_wait_s if lock_wait_s is _DEFAULT_WAIT
                    else lock_wait_s)
            if not self._lock.acquire(timeout=wait):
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
        self._transport.call_timeout = timeout_s
        # A read changes nothing by being asked twice, and a stop is sent
        # again as a person would send it. Any other command is put once,
        # the one that goes to the front of the queue included.
        self._transport.ask_again = ask_again or is_read(method)
        self._transport.opened = False
        try:
            try:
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
                # What became of a command, as far as it can be told from
                # here: with no connection opened nothing was sent, and
                # after that nobody knows.
                said = f"{method}: transport error: {e}"
                if not is_read(method):
                    said += (". It is not known whether the controller "
                             "carried it out." if self._transport.opened
                             else ". It was not sent.")
                # A call given a shortened timeout (a background read) is
                # not evidence that the controller is gone: on 3.9.8 it
                # ignores connects for seconds during a run. Counting those
                # tripped the breaker and refused pause, resume and loads
                # mid-run. Only full-timeout failures count.
                if timeout_s is not None:
                    raise TransportError(said) from e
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
                raise TransportError(said) from e
            except (http.client.HTTPException, xmlrpc.client.Error) as e:
                # An answer came and could not be read: an HTTP status that
                # is not 200, or a body the library could not make a value
                # of (see _Transport.parse_response). The controller is
                # there, so this resets the count as a fault does.
                self._consecutive_transport_failures = 0
                why = _why_unreadable(e)
                raise Unreadable(
                    f"{method}: the answer could not be read ({why})."
                    + ("" if is_read(method) else
                       " It is not known whether the controller carried it "
                       "out."), why) from e
            self._consecutive_transport_failures = 0
            if method == "GetSoftwareVersion":
                self._note_version(result)
        finally:
            self._transport.call_timeout = None
            self._lock.release()
            self._note_held(method, time.monotonic() - held_from)
        if self.on_sent is not None:
            with contextlib.suppress(Exception):
                self.on_sent(method, args, result)
        return result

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
