"""A request to the controller is not held back for an acknowledgement.

http.client writes a request in two parts, the header and then the body. A
socket without TCP_NODELAY keeps the second small part until the peer has
acknowledged the first (Nagle's algorithm), and a peer may hold its
acknowledgement back for a while, as TCP allows. Every call then takes
that much longer. The standard library sets TCP_NODELAY in
HTTPConnection.connect() for this reason. The driver's connection has a
connect() of its own, for the short connect timeout and the second socket
(tests/test_controller_ignores_connects.py), and from 0.1.0a15 to 0.1.0a28
that one left the option out.

On an FR20 on 3.9.8 (28 Dec 2026, gateway 0.1.0a25) every call through the
gateway took about 0.2 s, whatever it asked: one read 0.21 to 0.28 s,
routes that make two calls about 0.4 s, routes that make three about
0.6 s, and a path check of 94 targets about 22 s. Whether the missing
option is what cost that time there is not shown: no call was timed on
that arm with the option set.

The simulator cannot show it. Like any Linux socket at the start of a
connection, it acknowledges at once. The server here is put in the
kernel's delayed-acknowledgement mode (TCP_QUICKACK off), which holds an
acknowledgement back for about 40 ms, and writes down when each part of a
request arrived. That mode is Linux's, so the tests that need it run on
Linux only, and only where a plain socket without the option really shows
the wait.
"""
from __future__ import annotations

import socket
import statistics
import threading
import time

import pytest

from fws import driver as driver_mod
from fws.driver import RobotDriver
from fws.testing import FakeController

#: The kernel holds an acknowledgement back for 40 ms in that mode. A body
#: that leaves with its header arrives within a fraction of a millisecond.
HELD_S = 0.03
NOT_HELD_S = 0.02
#: How long a client waits after connecting, so that the server has put
#: the accepted socket in delayed-acknowledgement mode before anything
#: arrives on it: the mode cannot be set on a socket before it is accepted.
AFTER_CONNECT_S = 0.03

ANSWER_BODY = (b'<?xml version="1.0"?><methodResponse><params><param><value>'
               b"<array><data><value><int>0</int></value><value><int>1</int>"
               b"</value></data></array></value></param></params>"
               b"</methodResponse>")
ANSWER = (b"HTTP/1.0 200 OK\r\nContent-Type: text/xml\r\nContent-Length: "
          + str(len(ANSWER_BODY)).encode() + b"\r\nConnection: close\r\n\r\n"
          + ANSWER_BODY)


class LateAck:
    """An XML-RPC server that acknowledges late and notes, for each
    request, how long after its first bytes the last of it arrived."""

    def __init__(self) -> None:
        self._srv = socket.socket()
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(8)
        self._srv.settimeout(0.2)
        self.host, self.port = self._srv.getsockname()
        #: Seconds between the first bytes of a request and its last.
        self.spread: list[float] = []
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self) -> LateAck:
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._done.set()
        self._thread.join(timeout=2.0)
        self._srv.close()

    @staticmethod
    def _late(sock: socket.socket) -> None:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_QUICKACK, 0)

    def _serve(self) -> None:
        while not self._done.is_set():
            try:
                conn, _addr = self._srv.accept()
            except OSError:
                continue
            with conn:
                # listen() puts the option back on the listening socket, so
                # it is set here, and again after every read: the kernel
                # may leave the mode by itself.
                self._late(conn)
                conn.settimeout(2.0)
                data, first, need = b"", None, None
                try:
                    while need is None or len(data) < need:
                        part = conn.recv(65536)
                        if not part:
                            break
                        now = time.monotonic()
                        first = now if first is None else first
                        data += part
                        self._late(conn)
                        end = data.find(b"\r\n\r\n")
                        if end >= 0 and need is None:
                            need = end + 4 + self._length(data[:end])
                    if need is not None and len(data) >= need:
                        self.spread.append(now - first)
                        conn.sendall(ANSWER)
                except OSError:
                    pass

    @staticmethod
    def _length(head: bytes) -> int:
        for line in head.decode("latin-1").lower().split("\r\n"):
            if line.startswith("content-length:"):
                return int(line.split(":", 1)[1])
        return 0


def _two_writes_without_the_option(server: LateAck) -> float:
    """A plain socket, Nagle's algorithm left on, that writes a request as
    http.client does: the header, then the body. Returns how long after
    the header the body arrived."""
    body = b"<methodCall><methodName>X</methodName></methodCall>"
    head = (b"POST /RPC2 HTTP/1.1\r\nHost: x\r\nContent-Length: "
            + str(len(body)).encode() + b"\r\n\r\n")
    before = len(server.spread)
    with socket.create_connection((server.host, server.port), 2.0) as s:
        time.sleep(AFTER_CONNECT_S)
        s.sendall(head)
        s.sendall(body)
        while s.recv(65536):
            pass
    assert len(server.spread) == before + 1
    return server.spread[-1]


@pytest.fixture
def late():
    if not hasattr(socket, "TCP_QUICKACK"):
        pytest.skip("delayed-acknowledgement mode is set with TCP_QUICKACK, "
                    "which this system does not have")
    with LateAck() as server:
        if _two_writes_without_the_option(server) < HELD_S:
            pytest.skip("this kernel acknowledged at once, so a held "
                        "request cannot be shown here")
        server.spread.clear()
        yield server


@pytest.fixture
def wait_after_connect(monkeypatch):
    """Lets the server set its mode before the request comes. The wait
    lies between the connect and the first write, where the driver has
    its own hook; what is written afterwards, and how, is the driver's."""
    noted = driver_mod._Transport._note_open

    def note_open(self) -> None:
        noted(self)
        time.sleep(AFTER_CONNECT_S)
    monkeypatch.setattr(driver_mod._Transport, "_note_open", note_open)


class TestTheServerReallyAcknowledgesLate:
    def test_a_socket_without_the_option_has_its_body_held(self, late):
        assert _two_writes_without_the_option(late) >= HELD_S


class TestTheDriver:
    def test_its_socket_does_not_wait_for_an_acknowledgement(self):
        with FakeController() as c:
            conn = driver_mod._Connection(c.host, c.rpc_port, timeout=2.0)
            conn.connect()
            try:
                assert conn.sock.getsockopt(
                    socket.IPPROTO_TCP, socket.TCP_NODELAY) != 0
            finally:
                conn.close()

    def test_a_call_to_a_peer_that_acknowledges_late_is_not_held(
            self, late, wait_after_connect):
        d = RobotDriver(late.host, timeout=5.0, port=late.port,
                        offline_after_failures=0)
        took = []
        for _ in range(5):
            t0 = time.monotonic()
            assert d._call("GetProgramState") == [0, 1]
            took.append(time.monotonic() - t0 - AFTER_CONNECT_S)
        assert len(late.spread) == 5
        # The median: one pause of the test process between the two writes
        # is not the driver's, and a held body shows in every call.
        assert statistics.median(late.spread) < NOT_HELD_S, (
            f"the body of a request arrived "
            f"{statistics.median(late.spread) * 1000:.0f} ms after its "
            f"header: it was held until the header was acknowledged")
        assert statistics.median(took) < NOT_HELD_S
        # And the server was still one that holds a body back, so that this
        # says something about the driver.
        if _two_writes_without_the_option(late) < HELD_S:
            pytest.skip("the kernel stopped holding acknowledgements back "
                        "while the driver was asked, so this run shows "
                        "nothing")
