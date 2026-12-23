"""Publish state, faults and events to an MQTT broker. Publish only.

WHAT THIS SOLVES. A PLC, a historian or a fleet agent that already speaks
MQTT had to poll the REST API or hold a WebSocket per robot. With `[mqtt]`
enabled the gateway pushes the same facts to one broker, under topics that
are the same for every robot:

    <prefix>/<robot_id>/status          retained   online or not (last will),
                                                   and what the gateway is
    <prefix>/<robot_id>/state           retained   the robot's state, each
                                                   state_period_s
    <prefix>/<robot_id>/fault           retained   the latched fault, on change
    <prefix>/<robot_id>/event/<kind>               every event of the bus,
                                                   fault.latched as
                                                   event/fault/latched

NO COMMAND COMES IN THIS WAY, BY CONSTRUCTION. This client cannot subscribe:
it has no code that builds a SUBSCRIBE packet, so a broker has nothing to
deliver to it, and a PUBLISH that arrives anyway is counted and dropped
unread. Whatever is written to the broker, by whoever, the gateway does not
act on it. tests/test_mqtt.py holds both.

IT MUST NEVER SLOW A ROBOT COMMAND. The publisher is one thread of its own
that reads the event bus as any other subscriber does, through a bounded
queue. A broker that is slow, gone or refusing costs events (the oldest
first, counted, and the count rides on the next event), never a command.

IT OPENS NO PORT. The gateway dials out to the one broker that is
configured. A broker whose address is a public one is refused unless
`allow_public_broker` says so, and that is judged on the address the
connection actually reached, not on the name in the config.

The wire is MQTT 3.1.1 (OASIS standard, 29 Oct 2014), which every broker
speaks, written here on the standard library alone: CONNECT with a last
will, PUBLISH at QoS 0 and 1, PINGREQ, DISCONNECT. Not a general client.

None of this is a safety function. A retained `state` is the last thing the
gateway said, not what the arm is doing now: read `ts` and `status`.
"""
from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import logging
import re
import socket
import ssl
import struct
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from typing import Any

from .finite import dumps as json_dumps

log = logging.getLogger(__name__)

#: One topic level of ours: no wildcard, no separator, no space, no `$`.
SEGMENT = r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}"
ROBOT_ID = re.compile(rf"{SEGMENT}\Z")
PREFIX = re.compile(rf"{SEGMENT}(/{SEGMENT}){{0,7}}\Z")

STATE_SCHEMA = "fws.state/1"
STATUS_SCHEMA = "fws.status/1"
FAULT_SCHEMA = "fws.fault/1"

#: Events held while the broker is away or slow. Oldest dropped, and counted.
OUTBOX_DEPTH = 1000
#: QoS 1 messages sent and not yet acknowledged.
MAX_IN_FLIGHT = 20
#: A send, a connect or an acknowledgement that takes longer ends the
#: connection, and the publisher dials again.
IO_TIMEOUT_S = 5.0
ACK_TIMEOUT_S = 15.0
#: Seconds between attempts to reach the broker, the last one repeated.
BACKOFF_S = (1.0, 2.0, 5.0, 10.0, 30.0)

_CONNACK, _PUBLISH, _PUBACK, _PINGRESP = 2, 3, 4, 13
_CONNACK_REFUSALS = {
    1: "the broker does not speak MQTT 3.1.1",
    2: "the broker rejected the client identifier",
    3: "the broker is unavailable",
    4: "bad user name or password",
    5: "not authorised",
}


class BrokerRefused(ConnectionError):
    """The broker, or our own rule about brokers, ended the connection."""


# ------------------------------------------------------------- the wire
def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        n, low = divmod(n, 128)
        out.append(low | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _text(s: str | bytes) -> bytes:
    raw = s.encode() if isinstance(s, str) else s
    return struct.pack("!H", len(raw)) + raw


def _packet(first: int, body: bytes) -> bytes:
    return bytes([first]) + _varint(len(body)) + body


def connect_packet(client_id: str, keepalive_s: int, will_topic: str,
                   will_payload: bytes, username: str = "",
                   password: str | None = None) -> bytes:
    """CONNECT: clean session, with a retained QoS 1 last will."""
    flags = 0x02 | 0x04 | (1 << 3) | 0x20
    payload = _text(client_id) + _text(will_topic) + _text(will_payload)
    if username:
        flags |= 0x80
        payload += _text(username)
        if password is not None:
            flags |= 0x40
            payload += _text(password)
    head = _text("MQTT") + bytes([4, flags]) + struct.pack("!H", keepalive_s)
    return _packet(0x10, head + payload)


def publish_packet(topic: str, payload: bytes, *, qos: int = 0,
                   retain: bool = False, packet_id: int = 0) -> bytes:
    body = _text(topic)
    if qos:
        body += struct.pack("!H", packet_id)
    return _packet(0x30 | (qos << 1) | int(retain), body + payload)


PINGREQ = b"\xc0\x00"
DISCONNECT = b"\xe0\x00"


def split_packets(buf: bytearray) -> list[tuple[int, bytes]]:
    """Take every whole packet off the front of `buf`: (type, body)."""
    out: list[tuple[int, bytes]] = []
    while True:
        if len(buf) < 2:
            return out
        length, shift, i = 0, 0, 1
        while True:
            if i >= len(buf):
                return out
            byte = buf[i]
            length |= (byte & 0x7F) << shift
            i += 1
            if not byte & 0x80:
                break
            shift += 7
            if shift > 21:
                raise BrokerRefused("the broker sent a packet with no "
                                    "valid length")
        if len(buf) < i + length:
            return out
        out.append((buf[0] >> 4, bytes(buf[i:i + length])))
        del buf[:i + length]


# ------------------------------------------------------------ the names
def client_id(prefix: str, robot_id: str) -> str:
    """23 letters and digits, which every 3.1.1 broker must accept. The
    same robot always gets the same one, so a second gateway started with
    this robot's id takes the first one's place at the broker instead of
    both writing one robot's topics."""
    digest = hashlib.sha1(f"{prefix}/{robot_id}".encode()).hexdigest()
    return "fws" + digest[:20]


def event_topic(base: str, kind: str) -> str:
    """fault.latched goes to <base>/event/fault/latched. A kind is the
    gateway's own word, but a command's name can come from a caller, so
    what a topic may not hold (a wildcard, a separator, a space) becomes
    an underscore."""
    levels = [re.sub(r"[^A-Za-z0-9_-]", "_", part) or "_"
              for part in str(kind).split(".")]
    return f"{base}/event/" + "/".join(levels)


def host_is_loopback(host: str) -> bool:
    """By literal address only; a name other than localhost is not."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return True          # not an address we can judge: not allowed
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return not (ip.is_loopback or ip.is_private or ip.is_link_local)


# ---------------------------------------------------------- the messages
def state_message(status: dict[str, Any]) -> dict[str, Any]:
    """The `state` message, from the document GET /api/v1/robot/status
    serves. Flat, and the same keys on every robot and every firmware.

    A value is null when it is not known: the status frame is not fresh,
    this firmware's frame does not carry the field, or the field's position
    is not trusted. Null never means false. The REST document says why."""

    def val(key: str) -> Any:
        item = status.get(key)
        return item.get("value") if isinstance(item, dict) else None

    fault = val("fault")
    pos = status.get("position") or {}
    # A position is shown only from a place in the frame that is trusted.
    shown = pos.get("trust") not in (None, "contradicted")
    program = status.get("program") or {}
    return {
        "schema": STATE_SCHEMA,
        "fresh": bool(status.get("fresh")),
        "age_s": status.get("age_s"),
        "stream_connected": bool(status.get("stream_connected")),
        "mode": val("mode"),
        "enabled": val("enabled"),
        "estop": val("estop"),
        "program_state": val("program_state"),
        "program": {"file": program.get("file"),
                    "line": program.get("line")},
        "moving": val("moving"),
        "faulted": fault.get("faulted") if isinstance(fault, dict) else None,
        "fault": ({"main": fault.get("main"), "sub": fault.get("sub")}
                  if isinstance(fault, dict) else None),
        "joints_deg": pos.get("joints") if shown else None,
        "tcp": pos.get("tcp") if shown else None,
        "safe_outputs": [
            {"name": o.get("name"), "value": o.get("value"),
             "safe": o.get("safe")}
            for o in status.get("safe_outputs") or []],
    }


class Publisher:
    """The thread that owns the broker connection.

    `state`, `fault` and `info` are callables that return the message to
    send, a plain dict. They are called on this thread and never under a
    lock of the gateway's; one that raises costs that message only.
    """

    def __init__(self, cfg: Any, bus: Any, *,
                 state: Callable[[], dict[str, Any]],
                 fault: Callable[[], dict[str, Any]],
                 info: Callable[[], dict[str, Any]]) -> None:
        if not ROBOT_ID.match(cfg.robot_id or ""):
            raise ValueError("mqtt.robot_id is not a usable topic level")
        if not PREFIX.match(cfg.topic_prefix or ""):
            raise ValueError("mqtt.topic_prefix is not a usable topic")
        self.cfg = cfg
        self.bus = bus
        self._state, self._fault, self._info = state, fault, info
        self.base = f"{cfg.topic_prefix}/{cfg.robot_id}"
        self.port = cfg.port or (8883 if cfg.tls else 1883)
        self._password: str | None = None
        if cfg.password_file is not None:
            self._password = cfg.password_file.read_text().strip("\r\n")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._outbox: deque[dict[str, Any]] = deque()
        # Sent at QoS 1 and not acknowledged: id -> (sent at, the event or
        # None for a message that is made again on the next connection).
        self._in_flight: OrderedDict[int, tuple[float, Any]] = OrderedDict()
        self._next_id = 0
        self._sock: Any = None
        self._buf = bytearray()
        self._last_sent = 0.0
        self._last_heard = 0.0
        self._ping_at: float | None = None
        # What health reports. Written by the one thread; read as a whole.
        self.connected = False
        self.connected_at: float | None = None
        self.connects = 0
        self.last_error: str | None = None
        self.sent = {"state": 0, "fault": 0, "event": 0, "status": 0}
        self.dropped_events = 0
        self._dropped_unsaid = 0
        self.ignored_inbound = 0

    # ----------------------------------------------------------- outside
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="fws-mqtt")
        self._thread.start()

    def stop(self, timeout_s: float = 3.0) -> None:
        """Say `online: false` if the broker is there, and end."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout_s)

    def health(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "direction": "publish only; nothing is subscribed to",
            "broker": f"{self.cfg.host}:{self.port}",
            "tls": bool(self.cfg.tls),
            "topics": f"{self.base}/#",
            "connected": self.connected,
            "connected_at": self.connected_at,
            "connects": self.connects,
            "last_error": self.last_error,
            "sent": dict(self.sent),
            "waiting": len(self._outbox) + len(self._in_flight),
            "dropped_events": self.dropped_events,
            "ignored_inbound": self.ignored_inbound,
        }

    # ------------------------------------------------------------ thread
    def _run(self) -> None:
        sub = self.bus.subscribe(list(self.cfg.events) or None)
        attempt = 0
        try:
            while not self._stop.is_set():
                try:
                    self._session(sub)
                    attempt = 0
                except Exception as e:
                    was_up = self.connected
                    self.last_error = f"{type(e).__name__}: {e}"[:300]
                    if was_up or attempt == 0:
                        log.warning("mqtt: %s", self.last_error)
                    if was_up:
                        attempt = 0
                finally:
                    self._hang_up()
                wait = BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
                attempt += 1
                deadline = time.monotonic() + wait
                # Events keep being taken while the broker is away, so the
                # newest OUTBOX_DEPTH are there when it is back.
                while not self._stop.is_set():
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    self._take_events(sub, min(left, 0.25))
        finally:
            sub.close()

    def _hang_up(self) -> None:
        self.connected = False
        # What was never acknowledged is sent again on the next connection,
        # ahead of what came after it. A consumer may see it twice (QoS 1
        # is at least once) and tells by `seq`.
        again = [ev for _, ev in self._in_flight.values() if ev is not None]
        self._in_flight.clear()
        self._outbox.extendleft(reversed(again))
        self._trim()
        if self._sock is not None:
            with contextlib.suppress(Exception):
                self._sock.close()
        self._sock = None
        self._buf.clear()
        self._ping_at = None

    def _trim(self) -> None:
        while len(self._outbox) > OUTBOX_DEPTH:
            self._outbox.popleft()
            self.dropped_events += 1
            self._dropped_unsaid += 1

    def _take_events(self, sub: Any, timeout: float) -> None:
        event = sub.get(timeout=timeout)
        taken = 0
        while event is not None:
            self._outbox.append(event)
            taken += 1
            if taken >= 100:
                break
            event = sub.get(timeout=0)
        self._trim()

    def _dial(self) -> None:
        cfg = self.cfg
        sock = socket.create_connection((cfg.host, self.port),
                                        timeout=IO_TIMEOUT_S)
        try:
            peer = sock.getpeername()[0]
            if _is_public(peer) and not cfg.allow_public_broker:
                raise BrokerRefused(
                    f"{cfg.host} is {peer}, a public address, and "
                    f"mqtt.allow_public_broker is false: nothing was sent")
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if cfg.tls:
                ctx = ssl.create_default_context(
                    cafile=str(cfg.ca_file) if cfg.ca_file else None)
                if cfg.cert_file:
                    ctx.load_cert_chain(
                        str(cfg.cert_file),
                        str(cfg.key_file) if cfg.key_file else None)
                sock = ctx.wrap_socket(sock, server_hostname=cfg.host)
        except BaseException:
            sock.close()
            raise
        self._sock = sock

    def _send(self, data: bytes) -> None:
        self._sock.settimeout(IO_TIMEOUT_S)
        self._sock.sendall(data)
        self._last_sent = time.monotonic()

    def _read(self, wait_s: float = 0.0) -> list[tuple[int, bytes]]:
        """Whatever whole packets have arrived, waiting at most wait_s for
        the first byte."""
        sock = self._sock
        sock.settimeout(wait_s if wait_s > 0 else 0.0)
        try:
            while True:
                try:
                    data = sock.recv(4096)
                except (BlockingIOError, ssl.SSLWantReadError,
                        ssl.SSLWantWriteError, TimeoutError):
                    break
                if not data:
                    raise BrokerRefused("the broker closed the connection")
                self._buf += data
                self._last_heard = time.monotonic()
                sock.settimeout(0.0)
        finally:
            sock.settimeout(IO_TIMEOUT_S)
        return split_packets(self._buf)

    def _publish(self, leaf: str, message: dict[str, Any], *, qos: int,
                 retain: bool, topic: str | None = None,
                 keep: Any = None) -> int:
        payload = json_dumps(message).encode()
        pid = 0
        if qos:
            self._next_id = self._next_id % 0xFFFF + 1
            pid = self._next_id
            self._in_flight[pid] = (time.monotonic(), keep)
        self._send(publish_packet(topic or f"{self.base}/{leaf}", payload,
                                  qos=qos, retain=retain, packet_id=pid))
        return pid

    def _handle(self, packets: list[tuple[int, bytes]]) -> None:
        for kind, body in packets:
            if kind == _PUBACK and len(body) >= 2:
                self._in_flight.pop(struct.unpack("!H", body[:2])[0], None)
            elif kind == _PINGRESP:
                self._ping_at = None
            else:
                # Nothing is subscribed to, so nothing should arrive. What
                # does is never read: no topic, no payload, no reply.
                self.ignored_inbound += 1

    def _status(self, online: bool, **more: Any) -> dict[str, Any]:
        return {"schema": STATUS_SCHEMA, "online": online,
                "robot_id": self.cfg.robot_id, "ts": time.time(), **more}

    def _session(self, sub: Any) -> None:
        self._dial()
        will = json_dumps(self._status(
            False, reason="the gateway's connection to the broker was "
                          "lost")).encode()
        self._send(connect_packet(
            client_id(self.cfg.topic_prefix, self.cfg.robot_id),
            int(self.cfg.keepalive_s), f"{self.base}/status", will,
            self.cfg.username, self._password))
        deadline = time.monotonic() + IO_TIMEOUT_S
        answer: list[tuple[int, bytes]] = []
        while not answer:
            if time.monotonic() > deadline:
                raise BrokerRefused("the broker did not answer CONNECT")
            answer = self._read(0.2)
        kind, body = answer[0]
        if kind != _CONNACK or len(body) < 2:
            raise BrokerRefused("the broker did not answer CONNECT with "
                                "CONNACK")
        if body[1] != 0:
            raise BrokerRefused(_CONNACK_REFUSALS.get(
                body[1], f"the broker refused the connection ({body[1]})"))
        self._handle(answer[1:])
        self.connected = True
        self.connected_at = time.time()
        self.connects += 1
        self.last_error = None
        log.info("mqtt: connected to %s:%s, publishing under %s/",
                 self.cfg.host, self.port, self.base)

        # Sent on the first pass of the loop, and again when what it says
        # about the gateway changes: the robot software is not known yet
        # when a gateway has just started.
        last_info: Any = None
        last_fault: Any = None
        next_state = 0.0
        keepalive = float(self.cfg.keepalive_s)

        while not self._stop.is_set():
            self._take_events(sub, 0.05)
            now = time.monotonic()
            if now >= next_state:
                next_state = now + float(self.cfg.state_period_s)
                info: dict[str, Any] = {}
                with contextlib.suppress(Exception):
                    info = dict(self._info())
                if info != last_info:
                    self._publish("status", self._status(True, **info),
                                  qos=1, retain=True)
                    self.sent["status"] += 1
                    last_info = info
                with contextlib.suppress(Exception):
                    fault = self._fault()
                    if fault != last_fault:
                        self._publish("fault", {"schema": FAULT_SCHEMA,
                                                "ts": time.time(), **fault},
                                      qos=1, retain=True)
                        self.sent["fault"] += 1
                        last_fault = fault
                state = None
                with contextlib.suppress(Exception):
                    state = self._state()
                if state is not None:
                    self._publish("state", {"ts": time.time(), **state},
                                  qos=0, retain=True)
                    self.sent["state"] += 1
            while self._outbox and len(self._in_flight) < MAX_IN_FLIGHT:
                event = self._outbox.popleft()
                out = event
                if self._dropped_unsaid:
                    out = {**event, "dropped": self._dropped_unsaid
                           + int(event.get("dropped") or 0)}
                    self._dropped_unsaid = 0
                self._publish("", out, qos=1, retain=False, keep=event,
                              topic=event_topic(self.base,
                                                event.get("kind", "")))
                self.sent["event"] += 1
            self._handle(self._read())
            now = time.monotonic()
            if self._ping_at is None and (
                    now - self._last_sent >= keepalive / 2
                    or now - self._last_heard >= keepalive / 2):
                self._send(PINGREQ)
                self._ping_at = now
            elif self._ping_at is not None and now - self._ping_at > keepalive:
                raise BrokerRefused("the broker stopped answering")
            if self._in_flight:
                oldest = next(iter(self._in_flight.values()))[0]
                if now - oldest > ACK_TIMEOUT_S:
                    raise BrokerRefused(
                        "the broker did not acknowledge a message")

        # A clean end. DISCONNECT makes the broker discard the will, so the
        # gateway says it is offline itself, and waits a moment for the
        # broker to have it.
        pid = self._publish("status", self._status(
            False, reason="the gateway was stopped"), qos=1, retain=True)
        deadline = time.monotonic() + 1.0
        while pid in self._in_flight and time.monotonic() < deadline:
            self._handle(self._read(0.1))
        self._send(DISCONNECT)
