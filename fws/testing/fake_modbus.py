"""A fake Modbus TCP device: a machine, a screwdriver box or a vacuum unit.

Serves the six functions fws/modbus.py speaks, from four in-memory tables a
test can set and read:

    device.coils[0] = 1                  # what the gateway wrote, or will read
    device.discrete_inputs[3] = 1        # "door closed"
    device.holding_registers[10] = 1200  # a torque setpoint
    device.input_registers[2] = 873      # a measured value

Scenario switches, for the failures that matter on a real cell:

    device.silent = True       accept the request and never answer
    device.exception = 4       answer every request with this exception code
    device.drop_next = True    close the connection instead of answering once

It is weaker than a real device in one way worth knowing: it accepts every
address from 0 to 65535, where a real device answers "illegal data address"
outside its map. Set `device.max_address` to model that.
"""
from __future__ import annotations

import contextlib
import socket
import socketserver
import struct
import threading
from collections import defaultdict


class FakeModbusDevice:
    def __init__(self, host: str = "127.0.0.1", unit_id: int = 1):
        self.host = host
        self.unit_id = unit_id
        self.coils: dict[int, int] = defaultdict(int)
        self.discrete_inputs: dict[int, int] = defaultdict(int)
        self.holding_registers: dict[int, int] = defaultdict(int)
        self.input_registers: dict[int, int] = defaultdict(int)
        self.writes: list[tuple[str, int, int]] = []     # for assertions
        self.requests = 0
        self.silent = False
        self.exception: int | None = None
        self.drop_next = False
        self.max_address = 0xFFFF
        self._server: socketserver.ThreadingTCPServer | None = None
        self.port = 0

    # ------------------------------------------------------------ lifecycle
    def start(self) -> FakeModbusDevice:
        device = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                sock: socket.socket = self.request
                with contextlib.suppress(OSError, struct.error):
                    while True:
                        head = _recv_exact(sock, 7)
                        if head is None:
                            return
                        tid, _proto, length, unit = struct.unpack(">HHHB", head)
                        pdu = _recv_exact(sock, length - 1)
                        if pdu is None:
                            return
                        device.requests += 1
                        if device.drop_next:
                            device.drop_next = False
                            return
                        if device.silent:
                            continue
                        answer = device._answer(pdu)
                        sock.sendall(struct.pack(
                            ">HHHB", tid, 0, len(answer) + 1, unit) + answer)

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._server = Server((self.host, 0), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever,
                         daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def __enter__(self) -> FakeModbusDevice:
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    # -------------------------------------------------------------- protocol
    def _answer(self, pdu: bytes) -> bytes:
        fn = pdu[0]
        if self.exception is not None:
            return bytes([fn | 0x80, self.exception])
        if fn not in (1, 2, 3, 4, 5, 6) or len(pdu) < 5:
            return bytes([fn | 0x80, 1])
        address, arg = struct.unpack_from(">HH", pdu, 1)
        if fn in (1, 2):
            if address + arg - 1 > self.max_address:
                return bytes([fn | 0x80, 2])
            table = self.coils if fn == 1 else self.discrete_inputs
            out = bytearray((arg + 7) // 8)
            for i in range(arg):
                if table[address + i]:
                    out[i // 8] |= 1 << (i % 8)
            return bytes([fn, len(out)]) + bytes(out)
        if fn in (3, 4):
            if address + arg - 1 > self.max_address:
                return bytes([fn | 0x80, 2])
            table = self.holding_registers if fn == 3 else self.input_registers
            values = [table[address + i] & 0xFFFF for i in range(arg)]
            return bytes([fn, 2 * arg]) + struct.pack(f">{arg}H", *values)
        if address > self.max_address:
            return bytes([fn | 0x80, 2])
        if fn == 5:
            if arg not in (0, 0xFF00):
                return bytes([fn | 0x80, 3])
            self.coils[address] = 1 if arg else 0
            self.writes.append(("coil", address, self.coils[address]))
        else:
            self.holding_registers[address] = arg
            self.writes.append(("holding_register", address, arg))
        return pdu[:5]


def _recv_exact(sock: socket.socket, n: int) -> bytes | None:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf
