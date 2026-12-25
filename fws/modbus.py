"""A small Modbus TCP client for machine and tool signals.

A machine being tended, a screwdriver controller or a vacuum unit usually
offers its handshake as Modbus TCP coils and registers. This is the client the
gateway uses to read them and, for a device that is not marked read-only, to
write them. Standard library only, like the rest of the wire layer.

Only the six functions a handshake needs are implemented:

    01 read coils              05 write single coil
    02 read discrete inputs    06 write single register
    03 read holding registers
    04 read input registers

WHAT THIS IS NOT. It is not Modbus RTU: a device on the tool flange's RS-485
is reached by the controller, not by this host. It is not a safety channel
either. A signal that must be off for safety belongs on a hardwired interlock.

A write of one coil or one register sets a value, so sending it twice does
the same thing as sending it once. That is why a write is retried once on a
connection the device has dropped, and why the multi-write functions are left
out.
"""
from __future__ import annotations

import contextlib
import socket
import struct
import threading
import time
from collections.abc import Callable
from typing import Any

BIT_TABLES = {"coil": 1, "discrete_input": 2}
REGISTER_TABLES = {"holding_register": 3, "input_register": 4}
TABLES = (*BIT_TABLES, *REGISTER_TABLES)
WRITABLE_TABLES = ("coil", "holding_register")
MAX_BITS = 2000          # per request, from the Modbus specification
MAX_REGISTERS = 125

EXCEPTIONS = {
    1: "illegal function",
    2: "illegal data address",
    3: "illegal data value",
    4: "device failure",
    5: "acknowledge",
    6: "device busy",
    8: "memory parity error",
    10: "gateway path unavailable",
    11: "gateway target device failed to respond",
}


class ModbusError(RuntimeError):
    """The device did not answer, or answered with an exception."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class ModbusClient:
    """One device. Calls are serialised; the connection is kept open and
    reopened when the device drops it."""

    def __init__(self, host: str, port: int = 502, unit_id: int = 1,
                 timeout: float = 1.0):
        self.host, self.port = host, int(port)
        self.unit_id = int(unit_id)
        self.timeout = float(timeout)
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()
        self._tid = 0
        self.last_ok: float | None = None
        self.last_error: str | None = None

    # ------------------------------------------------------------ transport
    def close(self) -> None:
        with self._lock:
            self._drop()

    def _drop(self) -> None:
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._sock.close()
        self._sock = None

    def _recv_exact(self, sock: socket.socket, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("device closed the connection")
            buf += chunk
        return buf

    def _exchange(self, pdu: bytes, timeout: float) -> bytes:
        if self._sock is None:
            self._sock = socket.create_connection(
                (self.host, self.port), timeout=timeout)
            self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock = self._sock
        sock.settimeout(timeout)
        self._tid = (self._tid + 1) & 0xFFFF
        sock.sendall(struct.pack(">HHHB", self._tid, 0, len(pdu) + 1,
                                 self.unit_id) + pdu)
        while True:
            tid, proto, length, _unit = struct.unpack(
                ">HHHB", self._recv_exact(sock, 7))
            if proto != 0 or not 2 <= length <= 256:
                raise ConnectionError("not a Modbus TCP answer")
            body = self._recv_exact(sock, length - 1)
            if tid == self._tid:
                return body
            # An answer to a request this client gave up on. Skip it.

    def _request(self, pdu: bytes, timeout: float | None = None,
                 first: Callable[[], None] | None = None) -> bytes:
        timeout = self.timeout if timeout is None else timeout
        with self._lock:
            if first is not None:
                # With the device in hand: no other request to it goes out
                # between this look and what is sent below.
                first()
            body = b""
            for attempt in (1, 2):
                was_open = self._sock is not None
                try:
                    body = self._exchange(pdu, timeout)
                    break
                except (OSError, struct.error) as e:
                    self._drop()
                    # One retry, and only for a connection that was already
                    # open: that is the device having dropped an idle link.
                    stale = was_open and not isinstance(e, TimeoutError)
                    if attempt == 2 or not stale:
                        self.last_error = f"{type(e).__name__}: {e}"
                        raise ModbusError(
                            f"Modbus device {self.host}:{self.port} did not "
                            f"answer ({type(e).__name__}: {e})") from e
            if body and body[0] == pdu[0] | 0x80:
                code = body[1] if len(body) > 1 else 0
                self.last_error = f"exception {code}"
                raise ModbusError(
                    f"Modbus device {self.host}:{self.port} refused function "
                    f"{pdu[0]}: {EXCEPTIONS.get(code, 'exception')} "
                    f"(code {code})", code)
            if not body or body[0] != pdu[0]:
                self._drop()
                self.last_error = "unexpected answer"
                raise ModbusError(
                    f"Modbus device {self.host}:{self.port} answered function "
                    f"{body[0] if body else '?'} to a request for {pdu[0]}")
            self.last_ok, self.last_error = time.time(), None
            return body[1:]

    # ---------------------------------------------------------------- reads
    def read(self, table: str, address: int, count: int = 1) -> list[int]:
        """Read `count` values from one of the four tables."""
        if table in BIT_TABLES:
            if not 1 <= count <= MAX_BITS:
                raise ModbusError(f"count must be 1..{MAX_BITS}")
            data = self._request(struct.pack(
                ">BHH", BIT_TABLES[table], address, count))
            if len(data) < 1 + (count + 7) // 8:
                raise ModbusError("short answer to a bit read")
            raw = data[1:]
            return [(raw[i // 8] >> (i % 8)) & 1 for i in range(count)]
        if table in REGISTER_TABLES:
            if not 1 <= count <= MAX_REGISTERS:
                raise ModbusError(f"count must be 1..{MAX_REGISTERS}")
            data = self._request(struct.pack(
                ">BHH", REGISTER_TABLES[table], address, count))
            if len(data) < 1 + 2 * count:
                raise ModbusError("short answer to a register read")
            return list(struct.unpack_from(f">{count}H", data, 1))
        raise ModbusError(f"unknown table {table!r}; one of {TABLES}")

    # --------------------------------------------------------------- writes
    def write(self, table: str, address: int, value: int,
              timeout: float | None = None,
              first: Callable[[], None] | None = None) -> None:
        """Write one coil or one holding register.

        `first` is called with this device in hand, before anything is
        sent: no other request to the device goes out between that call
        and this write. What it raises goes to the caller, and nothing is
        sent. It is how a write is held against a stop (signals.py)."""
        if table == "coil":
            pdu = struct.pack(">BHH", 5, address, 0xFF00 if value else 0)
        elif table == "holding_register":
            if not 0 <= int(value) <= 0xFFFF:
                raise ModbusError("a register holds 0..65535")
            pdu = struct.pack(">BHH", 6, address, int(value))
        else:
            raise ModbusError(f"{table} cannot be written")
        echo = self._request(pdu, timeout, first)
        if echo != pdu[1:]:
            raise ModbusError("the device did not echo the write")


class ModbusPool:
    """The configured devices, by name. Built from [modbus] in fws.toml, so
    the set of hosts the gateway will dial is fixed at start and cannot be
    changed through the API."""

    def __init__(self, devices: Any = ()):
        self._settings = {d.name: d for d in devices}
        self._clients = {
            d.name: ModbusClient(d.host, d.port, d.unit_id, d.timeout_s)
            for d in devices}

    def names(self) -> list[str]:
        return sorted(self._clients)

    def has(self, name: str) -> bool:
        return name in self._clients

    def client(self, name: str) -> ModbusClient:
        try:
            return self._clients[name]
        except KeyError:
            raise ModbusError(
                f"no Modbus device named {name!r} is configured "
                f"([[modbus.devices]] in fws.toml)") from None

    def read_only(self, name: str) -> bool:
        return bool(self._settings[name].read_only)

    def describe(self) -> list[dict[str, Any]]:
        out = []
        for name in self.names():
            s, c = self._settings[name], self._clients[name]
            out.append({
                "name": name, "host": s.host, "port": s.port,
                "unit_id": s.unit_id, "read_only": s.read_only,
                "timeout_s": s.timeout_s,
                "last_ok_age_s": (None if c.last_ok is None
                                  else round(time.time() - c.last_ok, 3)),
                "last_error": c.last_error,
            })
        return out

    def close(self) -> None:
        for c in self._clients.values():
            c.close()
