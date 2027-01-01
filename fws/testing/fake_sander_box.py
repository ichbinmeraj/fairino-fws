"""A stand-in for an OnRobot Compute Box with one Sander on it.

It speaks what fws/onrobot.py speaks to the real box:

    GET /api/dc/sdr/start/{device}/{rpm}    start, or a new speed while running
    GET /api/dc/sdr/stop/{device}           stop
    socket.io event "message"               the sander's live values

So a gateway that is given its address switches it and reads it as it would
a sander on the cell's network:

    from fws.testing import FakeSanderBox, gateway

    with gateway() as g, FakeSanderBox() as box:
        ...                    # PUT /api/v1/sanding/hardware with
                               # sander_link={"host": box.host, "port": box.port}
        box.calls              # the path of every command it got, in order
        box.running, box.rpm   # what the sander does now
        box.set_rpm            # the speed it was last given

Scenario switches, for the failures that matter on a real cell:

    box.answer_commands = False   answer every command with HTTP 503
    box.feed_paused = True        keep the feed's connection and send nothing
    box.error_flags = 0x008       the fault flags the feed reports
    box.warning = 32              the warning number the feed reports
    box.run_down_s = 0.8          how long the pad turns on after a stop
    box.close()                   the box drops off the network

And two things to choose when it is made:

    FakeSanderBox(feed_interval_s=0.03)   a faster feed than a real box's
                                          ten messages a second, for short
                                          waits in a test
    FakeSanderBox(device_id=2)            the sander is the box's device 2

What it has from a real box (web client 6.6.1 on Compute Box firmware 150,
Sander firmware 2.0.2):

* The two command paths, and the feed's frames and field names.
* After a stop the feed's `target_rpm` is still the speed last set. In five
  recordings of a Sander that had been set to 4000 rpm it read 4000 in
  every row: while the sander ran, at the stop and minutes after it (18 and
  19 Dec 2026).
* With a run-down, the feed says "stopped" and "not running" from the
  stop on, with neither ramping flag set, while the speed still falls:
  `motor_stopped` is the box's word that it took the stop, and no speed.
  The answers to two "off"s that met the Sander of that cell at 4000 rpm,
  with the pad in the air, read `motor_stopped` true, `motor_running`
  false and no ramping at 1939 rpm (28 Dec 2026) and at 3689 rpm (31 Dec
  2026), each 0.07 s after the request. A recording with a reading every
  0.2 s read 14 and 33 rpm 0.3 s after those stops and 0 rpm 0.5 s after
  them. In the recordings of 18 and 19 Dec, one row every 0.21 s, the
  first row that was not running had a speed of 45 to 504 rpm; one row
  later it read 0 to 3 rpm, and 0 rpm after that.

Where it is weaker than a real box, or only a choice:

* It stands at once unless `run_down_s` is set. With it, the speed falls
  in a straight line from the speed it had. How the speed of a real
  sander falls between two readings was not recorded, nor how long a pad
  turns that is pressed on work or that ran at another speed.
* It reaches a new speed at once, and never sets a ramping flag. The
  answer to an "on" on that cell read running and ramping at 0 rpm, and
  3996 to 4001 rpm eleven seconds later (28 Dec 2026). How long a real
  sander takes to run up was not recorded.
* It takes any whole number as a speed. What the real box does with one
  outside 1000 to 10000 rpm is not known, and the gateway never sends one.
* It answers a command with the body `ok`, and with 404 a path it does not
  know and a command for another device than its own. None of the three
  was recorded from a real box. The gateway reads only the status.
* Its feed sends the sander alone and never pings, and the temperature,
  power and vibration in it are fixed numbers.
* `warning` is 0 until a test sets it. A real Sander read 32 there while
  it was off, with no fault flag set.

It needs the `websockets` package, which `uvicorn[standard]` installs. And
it has no `start()` or `stop()` of its own, because those are the sander's
words: it serves from the moment it is made until `close()`.
"""
from __future__ import annotations

import http
import json
import re
import threading
import time
from typing import Any

_START = re.compile(r"/api/dc/sdr/start/(\d+)/(\d+)\Z")
_STOP = re.compile(r"/api/dc/sdr/stop/(\d+)\Z")


class FakeSanderBox:
    def __init__(self, host: str = "127.0.0.1", *, device_id: int = 0,
                 feed_interval_s: float = 0.1):
        try:
            from websockets.exceptions import WebSocketException
            from websockets.sync.server import serve
        except ImportError as e:                 # pragma: no cover
            raise RuntimeError(
                "FakeSanderBox needs the websockets package: "
                "pip install 'uvicorn[standard]'") from e
        self._feed_ends = (WebSocketException, OSError, TimeoutError)
        self.host = host
        self.device_id = int(device_id)
        #: Seconds between two messages of the feed. A real box sends about
        #: ten a second.
        self.feed_interval_s = feed_interval_s
        self.calls: list[str] = []
        self.set_rpm = 0
        self.error_flags = 0
        self.warning = 0
        self.answer_commands = True
        self.feed_paused = False
        self.run_down_s = 0.0
        self._lock = threading.Lock()
        self._running = False
        self._stopped_at: float | None = None
        self._rpm_at_stop = 0
        self._closed = threading.Event()
        self._server = serve(self._feed, host, 0, process_request=self._http)
        self.port: int = self._server.socket.getsockname()[1]
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="fake-sander-box",
            daemon=True)
        self._thread.start()

    # ------------------------------------------------------------ lifecycle
    def close(self) -> None:
        """Off the network: no command is answered, and the feed ends."""
        if self._closed.is_set():
            return
        self._closed.set()
        self._server.shutdown()
        self._thread.join(timeout=2.0)

    def __enter__(self) -> FakeSanderBox:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------ the sander
    @property
    def running(self) -> bool:
        """Whether the sander is switched on."""
        return self._now()[0]

    @property
    def rpm(self) -> int:
        """The speed the pad turns at now; 0 when it stands."""
        return self._now()[1]

    def _now(self) -> tuple[bool, int]:
        with self._lock:
            if self._running:
                return True, self.set_rpm
            if self._stopped_at is None or self.run_down_s <= 0:
                return False, 0
            since = time.monotonic() - self._stopped_at
            left = 1.0 - since / self.run_down_s
            return False, (int(self._rpm_at_stop * left) if left > 0 else 0)

    def _start(self, rpm: int) -> None:
        with self._lock:
            self.set_rpm = rpm
            self._running = True

    def _stop(self) -> None:
        with self._lock:
            if self._running:
                self._rpm_at_stop = self.set_rpm
                self._stopped_at = time.monotonic()
            self._running = False

    def message(self) -> dict[str, Any]:
        """One message of the feed, as it would be sent now."""
        running, rpm = self._now()
        return {"devices": [{
            "deviceId": self.device_id, "deviceType": 16,
            "constants": {"serialNumber": "1000000000",
                          "firmwareVersion": "2.0.2"},
            "variable": {
                "status": 1, "warning": self.warning,
                "error_flags": self.error_flags,
                "current_rpm": rpm, "target_rpm": self.set_rpm,
                "current_temp_c": 31.5, "motor_power_w": 8 if running else 0,
                "vibration_g": 0.0,
                # What the box was seen to say after a stop, while the
                # speed still read 1939 and 3689 rpm: stopped, not
                # running, and neither ramping flag.
                "motor_stopped": not running,
                "motor_running": running, "motor_ramping_up": False,
                "motor_ramping_down": False,
                "button_pressed": False}}]}

    # ------------------------------------------------------------- the wire
    def _http(self, connection, request):
        path = request.path
        if path.startswith("/socket.io/"):
            return None                              # the feed: upgrade
        if not path.startswith("/api/"):
            return connection.respond(http.HTTPStatus.NOT_FOUND, "")
        self.calls.append(path)
        if not self.answer_commands:
            return connection.respond(http.HTTPStatus.SERVICE_UNAVAILABLE, "")
        start, stop = _START.match(path), _STOP.match(path)
        if start and int(start.group(1)) == self.device_id:
            self._start(int(start.group(2)))
        elif stop and int(stop.group(1)) == self.device_id:
            self._stop()
        else:
            return connection.respond(http.HTTPStatus.NOT_FOUND, "")
        return connection.respond(http.HTTPStatus.OK, "ok")

    def _feed(self, ws) -> None:
        try:
            ws.send('0{"sid":"x","pingInterval":25000}')
            ws.recv(timeout=2)                       # the client's "40"
            ws.send('40{"sid":"y"}')
            # Until the box is closed: a paused feed sends nothing, so it
            # would never learn from a send that its connection is gone.
            while not self._closed.is_set():
                if not self.feed_paused:
                    ws.send("42" + json.dumps(["message", self.message()]))
                self._closed.wait(self.feed_interval_s)
        except self._feed_ends:
            return
