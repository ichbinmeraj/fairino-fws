"""Robot software 3.9.8 closes the 8083 status stream when the client
half-closes its send side, and sends nothing first. Measured on the FR20
after its upgrade, 17 Dec 2026: with shutdown(SHUT_WR) right after connect
the gateway read 0 bytes and looped on "controller closed the stream";
a plain receive-only connection got 657-byte frames at once."""
from __future__ import annotations

import pathlib
import re
import socket
import time

import pytest

from fws.telemetry import Telemetry
from fws.testing import FakeController, fake_controller

TELEMETRY_SRC = (pathlib.Path(__file__).parent.parent / "fws"
                 / "telemetry.py").read_text()


@pytest.fixture
def fake398():
    with FakeController.for_release("v3.9.8") as controller:
        time.sleep(0.15)
        yield controller


def _read(sock, timeout=1.5) -> bytes:
    sock.settimeout(timeout)
    out = b""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            chunk = sock.recv(4096)
        except TimeoutError:
            break
        if not chunk:
            break
        out += chunk
        if len(out) >= 657:
            break
    return out


def _frame(sock, size=657) -> bytes:
    """Exactly one frame of the 3.9.8 stream."""
    out = b""
    while len(out) < size:
        chunk = sock.recv(size - len(out))
        assert chunk, "the stream ended"
        out += chunk
    return out


class TestTheFake:
    def test_a_half_closed_client_gets_nothing(self, fake398, monkeypatch):
        """The fake waits long here for the hang-up. With the 0.1 s it
        ships with, the test was also about how soon this client got from
        its connect() to its shutdown() on a busy machine: it failed once
        in 120 runs with three busy threads in the process (22 Dec 2026).
        The wait ends when the hang-up arrives, so the test is no slower."""
        monkeypatch.setattr(fake_controller, "HANG_UP_WAIT_S", 5.0)
        s = socket.create_connection((fake398.host, fake398.stream_port))
        s.shutdown(socket.SHUT_WR)
        s.settimeout(3.0)
        assert s.recv(4096) == b""      # ended: neither a frame nor silence
        s.close()

    def test_the_fake_as_shipped_waits_before_its_first_frame(self, fake398):
        """The two tests of a client that hangs up set the wait themselves,
        so neither holds the 0.1 s the fake ships with. This one does: a
        client that only listens gets its first frame no sooner. A lower
        bound, so a busy machine cannot fail it."""
        t0 = time.monotonic()
        s = socket.create_connection((fake398.host, fake398.stream_port))
        s.settimeout(3.0)
        _frame(s)
        waited = time.monotonic() - t0
        s.close()
        assert waited >= 0.09, f"the first frame came after {waited:.3f} s"

    def test_the_hang_up_may_come_a_moment_after_the_connection(
            self, fake398, monkeypatch):
        """A client that hangs up at once is still a moment behind its own
        connection, by as much as the machine is busy. The fake's first
        look came without waiting, and it sent a frame when it looked
        first: the test above failed 6 runs in 60 with one busy thread in
        the process (22 Dec 2026). Its first look now waits for the
        hang-up. Here it waits long, so that the waiting is tested and not
        the machine."""
        monkeypatch.setattr(fake_controller, "HANG_UP_WAIT_S", 5.0)
        s = socket.create_connection((fake398.host, fake398.stream_port))
        time.sleep(0.05)
        s.shutdown(socket.SHUT_WR)
        s.settimeout(3.0)
        assert s.recv(4096) == b""      # ended: neither a frame nor silence
        s.close()

    def test_a_fake_that_tolerates_a_half_close_does_not_wait(
            self, monkeypatch):
        """Only a fake that closes on a half-close waits for one. The
        default fake, on 3.8.5.1, starts its stream as fast as before:
        the wait is long here and its first frame comes all the same."""
        monkeypatch.setattr(fake_controller, "HANG_UP_WAIT_S", 5.0)
        with FakeController() as controller:
            s = socket.create_connection((controller.host,
                                          controller.stream_port))
            data = _read(s, timeout=2.0)
            s.close()
        assert data[:2] == b"\x5a\x5a"

    def test_only_the_first_look_waits(self, fake398, monkeypatch):
        """The looks before the later frames do not wait. If they did, a
        3.9.8 fake would stream at half its rate, five frames a second
        instead of ten, and no other test would say so."""
        monkeypatch.setattr(fake_controller, "HANG_UP_WAIT_S", 1.0)
        s = socket.create_connection((fake398.host, fake398.stream_port))
        s.settimeout(3.0)
        _frame(s)                       # the first, after the wait
        t0 = time.monotonic()
        _frame(s)
        gap = time.monotonic() - t0
        s.close()
        assert gap < 0.5, f"the second frame came {gap:.2f} s after the first"

    def test_a_receive_only_client_gets_657_byte_frames(self, fake398):
        s = socket.create_connection((fake398.host, fake398.stream_port))
        data = _read(s)
        s.close()
        assert data[:2] == b"\x5a\x5a"
        assert int.from_bytes(data[3:5], "little") == 650

    def test_older_releases_tolerate_it(self):
        assert FakeController.for_release("v3.8.1.1").closes_on_half_close is False
        assert FakeController.for_release("v3.9.8").closes_on_half_close is True


class TestManyOpenFiles:
    def test_the_hang_up_check_works_above_descriptor_1023(self):
        """select() refuses descriptors above 1023, which a long CI run
        reached (17 Dec 2026): the fake's frame thread died and the stream
        closed. Hold 1100 descriptors so the fake's sockets land above."""
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if hard != resource.RLIM_INFINITY and hard < 1300:
            pytest.skip("cannot open enough files here")
        if soft < 1300:
            resource.setrlimit(resource.RLIMIT_NOFILE, (1300, hard))
        held = [socket.socket() for _ in range(1100)]
        try:
            with FakeController.for_release("v3.9.8") as fake:
                time.sleep(0.15)
                s = socket.create_connection((fake.host, fake.stream_port))
                data = _read(s)
                s.close()
            assert data[:2] == b"\x5a\x5a"
        finally:
            for h in held:
                h.close()
            if soft < 1300:
                resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


class TestTheGateway:
    def test_it_streams_from_3_9_8(self, fake398):
        tel = Telemetry(fake398.host, fake398.stream_port)
        tel.start()
        try:
            deadline = time.monotonic() + 3.0
            snap = tel.snapshot()
            while not snap.get("fresh") and time.monotonic() < deadline:
                time.sleep(0.05)
                snap = tel.snapshot()
            assert snap.get("fresh"), snap.get("error")
            assert snap["frame_len"] == 657
        finally:
            tel.close()

    def test_it_never_sends_and_never_half_closes(self):
        assert not re.search(r"\.shutdown\(", TELEMETRY_SRC)
        assert not re.search(r"\bsock\.send", TELEMETRY_SRC)
