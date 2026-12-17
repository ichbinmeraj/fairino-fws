"""A TCP front door that stops answering connects, like a 3.9.8 controller
during a program run.

The FR20 on 3.9.8 closes its XML-RPC port after every reply, so each call
connects anew, and while a program runs it was seen ignoring the SYNs for
seconds (17 Dec 2026: 84k SYN retransmits on the Pi in a week; every call
that met one waited out the 5 s socket timeout).

This proxy sits in front of a FakeController's RPC port. While `dropping()`
is true it stops accepting and keeps its accept queue full, so the kernel
drops new SYNs and a client's connect() times out, exactly as on the real
cell. Otherwise it relays each connection to the fake.
"""
from __future__ import annotations

import contextlib
import socket
import threading
from collections.abc import Callable


class SynDropProxy:
    def __init__(self, target_port: int, dropping: Callable[[], bool],
                 host: str = "127.0.0.1"):
        self.host = host
        self.target = (host, target_port)
        self.dropping = dropping
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind((host, 0))
        # A queue of one: two unaccepted connections fill it, and then the
        # kernel drops further SYNs instead of completing them.
        self._srv.listen(1)
        self._srv.settimeout(0.02)
        self.port = self._srv.getsockname()[1]
        self._plugs: list[socket.socket] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.relayed = 0
        # Open relays. The fake may keep a connection alive between calls;
        # the real controller closes after every reply, so a call made
        # during a drop must dial. Dropping closes these first.
        self._live: set[socket.socket] = set()
        self._live_lock = threading.Lock()

    def __enter__(self) -> SynDropProxy:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=2)
        self._unplug()
        self._srv.close()

    # -- the queue ---------------------------------------------------------
    def _plug(self) -> None:
        """Fill the accept queue so later SYNs are dropped."""
        while len(self._plugs) < 3:
            c = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            c.setblocking(False)
            with contextlib.suppress(BlockingIOError, OSError):
                c.connect((self.host, self.port))
            self._plugs.append(c)

    def _unplug(self) -> None:
        for c in self._plugs:
            with contextlib.suppress(OSError):
                c.close()
        self._plugs.clear()

    def _cut_live(self) -> None:
        with self._live_lock:
            live, self._live = self._live, set()
        for c in live:
            with contextlib.suppress(OSError):
                c.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                c.close()

    # -- the loop ----------------------------------------------------------
    def _run(self) -> None:
        while not self._stop.is_set():
            if self.dropping():
                if not self._plugs:
                    self._cut_live()
                    self._plug()
                self._stop.wait(0.01)
                continue
            if self._plugs:
                self._unplug()
            try:
                conn, _ = self._srv.accept()
            except (TimeoutError, OSError):
                continue
            if self.dropping() and not self._plugs:
                # Accepted in the instant dropping began: refuse it.
                conn.close()
                continue
            threading.Thread(target=self._relay, args=(conn,),
                             daemon=True).start()

    def _relay(self, client: socket.socket) -> None:
        try:
            # A plug left over from a drop period: nothing to relay.
            client.settimeout(5)
            up = socket.create_connection(self.target, timeout=5)
        except OSError:
            client.close()
            return
        self.relayed += 1
        with self._live_lock:
            self._live.update((client, up))

        def pipe(a: socket.socket, b: socket.socket) -> None:
            with contextlib.suppress(OSError):
                while True:
                    data = a.recv(65536)
                    if not data:
                        break
                    b.sendall(data)
            with contextlib.suppress(OSError):
                b.shutdown(socket.SHUT_WR)

        t = threading.Thread(target=pipe, args=(up, client), daemon=True)
        t.start()
        pipe(client, up)
        t.join(timeout=5)
        with self._live_lock:
            self._live.discard(client)
            self._live.discard(up)
        for s in (client, up):
            with contextlib.suppress(OSError):
                s.close()
