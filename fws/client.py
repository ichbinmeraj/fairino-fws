"""A Python client for FWS.

The gateway's pitch is "drive the robot from any language, no vendor SDK".
That is true of the wire protocol and was a half-truth in practice: every
integrator had to reimplement the same control-lease state machine -- acquire,
heartbeat on a timer, notice a failed renewal, release -- and get the same
423/428 distinctions right. Three copies of that logic already existed in this
project alone (the examples, the test harness, the console). This is the one
worth keeping.

    from fws.client import FwsClient

    with FwsClient("http://localhost:8000") as fws:
        print(fws.state()["joints"])

        with fws.control("motion"):          # acquires, heartbeats, releases
            fws.enable()
            fws.jog(joint=1, direction=1, step=5)
        # lease released here, cleanly -- no watchdog stop

DEPENDENCY-FREE, on purpose. urllib, not requests: this ships inside the
gateway package, and a client library that drags a dependency tree into a
cell controller has missed the point. If you would rather generate one, the
OpenAPI spec is served at /openapi.json and committed to this repo.

THE LEASE IS THE PART THAT MATTERS. `control()` runs a heartbeat thread at a
third of the TTL, so two renewals in a row can fail and the next still comes
before the gateway's watchdog stops the arm. A renewal that fails is tried
again until the lease's time is over. When that time is over without one,
or the gateway says that it no longer has the lease, the next call raises
rather than letting you keep commanding a robot you no longer hold --
silence there would be the worst possible failure, because the arm is being
stopped underneath you and nothing said so. A lease that was lost is not
given back on the way out of the block: it runs out, and the gateway stops
what the block drove.
"""
from __future__ import annotations

import contextlib
import json as _json
import math
import re as _re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator, Sequence
from typing import Any

DEFAULT_TIMEOUT = 15.0
#: Anything touching the controller's file transfer or services is slow.
SLOW_TIMEOUT = 120.0
#: What a client can call itself (the header X-FWS-Client). The gateway
#: holds the same rule and counts a client whose name does not fit as
#: unnamed (fws/clients_seen.py).
_NAME = _re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


class FwsError(Exception):
    """Any failure talking to the gateway."""


class Refused(FwsError):
    """The gateway refused, and said why.

    FWS says a great deal through its refusals -- which bound was exceeded,
    which lease is missing, what the consequence of the command would be. That
    text is the most useful thing in the response, so it is the exception's
    message rather than a status code you have to look up.
    """

    def __init__(self, status: int, detail: Any, path: str) -> None:
        self.status = status
        self.detail = detail
        self.path = path
        text = detail if isinstance(detail, str) else _json.dumps(detail)
        super().__init__(f"{status} on {path}: {text}")


class NeedsLease(Refused):
    """428 -- acquire the control lock first. See `FwsClient.control`.

    The gateway's text names the HTTP steps (POST /api/v1/control and the
    token header), which this client does for you; the message ends with
    the one line that does it here."""

    def __init__(self, status: int, detail: Any, path: str) -> None:
        super().__init__(status, detail, path)
        text = detail if isinstance(detail, str) else _json.dumps(detail)
        m = _re.search(r"hold the '(\w+)' control lock", text)
        domain = m.group(1) if m else "motion"
        self.args = (f"{self.args[0]} With this client: wrap the call in "
                     f"`with client.control(\"{domain}\"):`, where `client` "
                     "is your FWS object.",)


class HeldByAnother(Refused):
    """423 -- someone else holds this domain."""


class NeedsConfirm(Refused):
    """400 with a consequence stated. Re-send with confirm=true if you mean it."""


class OvertakenByStop(Refused):
    """409 with `detail.code` "overtaken_by_stop" -- the command was not
    sent: a stop is running, or one has run since this request reached the
    gateway. What was asked for before a stop is not carried out after it.

    Nothing is wrong with the request or the controller. Decide again
    whether it is still wanted, and send it again if it is: this client
    never does that by itself. `call` is the command that was not sent.

    One command can have gone out all the same: the start of a sander that
    is switched over the network, when a stop began before the sander's
    box had answered. The gateway has then told the box to stop again, and
    `detail["stopped_again"]` says whether the box took that."""

    def __init__(self, status: int, detail: Any, path: str) -> None:
        super().__init__(status, detail, path)
        self.call = detail.get("call")
        if isinstance(detail.get("message"), str):
            self.args = (f"{status} on {path}: {detail['message']}",)


class OvertakenByOff(Refused):
    """409 with `detail.code` "overtaken_by_off" -- an "on" for the sander
    that was not carried out: the sander is being switched off, or has
    been since this request reached the gateway (POST
    /api/v1/sanding/sander/off). For the sander its "off" has the last
    word.

    Nothing is wrong with the request. Decide again whether the sander is
    still wanted, and send the "on" again if it is: this client never does
    that by itself. `call` is "SanderStart".

    The "on" can have gone out all the same, when the "off" came before
    it had been answered. The gateway has then switched the sander off
    once more, and `detail["stopped_again"]` says whether that was taken:
    "ok", or the error, and then the sander may be running."""

    def __init__(self, status: int, detail: Any, path: str) -> None:
        super().__init__(status, detail, path)
        self.call = detail.get("call")
        if isinstance(detail.get("message"), str):
            self.args = (f"{status} on {path}: {detail['message']}",)


class StartNotice(Refused):
    """409 with `detail.code` "start_notice" -- the program was not
    started: a client left a notice on its start, and this start did not
    name that notice as seen.

    `notice` is that notice: its `id`, its `text`, who left it (`by`) and
    when it lapses (`expires_at`, `expires_in_s`). Nothing is wrong with
    the request or the controller. Show the text to whoever asked for the
    start. If they want the start all the same, send it again with
    `run_program(name, start_notice_seen=notice["id"])`: this client never
    does that by itself.

    It is a notice and no lock: see `FwsClient.set_start_notice`."""

    def __init__(self, status: int, detail: Any, path: str) -> None:
        super().__init__(status, detail, path)
        self.notice = detail.get("notice")
        if isinstance(detail.get("message"), str):
            self.args = (f"{status} on {path}: {detail['message']}",)


class LeaseLost(FwsError):
    """The control lease is gone: the gateway said that it no longer has it,
    or it could not be renewed before its time was over. One renewal that
    fails is not this, it is tried again.

    Raised by the next command, which is not sent. The lease is not given
    back, so that it runs out: a gateway that is running then stops what
    this client drove, by its watchdog.
    """


class FwsClient:
    """One connection's worth of state: the base URL, a key, maybe a lease.

    `name` is what this program calls itself. It goes with every request
    (the header X-FWS-Client), and `GET /api/v1/system/clients` lists each
    client under its name, so that a site can tell its own programs from
    anything else that asks the gateway. It is a label: the gateway allows
    and refuses nothing for it. 1 to 64 of A-Z a-z 0-9 . _ -, beginning
    with a letter or a digit.
    """

    def __init__(self, url: str = "http://localhost:8000", *,
                 api_key: str | None = None,
                 timeout: float = DEFAULT_TIMEOUT,
                 name: str | None = None) -> None:
        if name is not None and not _NAME.match(name):
            raise ValueError(
                "a name (X-FWS-Client) is 1 to 64 of A-Z a-z 0-9 . _ - and "
                f"begins with a letter or a digit: {name!r}")
        self.url = url.rstrip("/")
        self.api_key = api_key
        self.name = name
        self.timeout = timeout
        self.token: str | None = None
        self._hb: threading.Thread | None = None
        self._hb_stop = threading.Event()
        self._lease_error: BaseException | None = None
        #: How the lease ended: "gone" by the gateway's word, "late" when
        #: its time was over with no renewal, and how many renewals in a
        #: row had failed by then.
        self._lease_ended: str | None = None
        self._lease_tries = 0

    # -- plumbing ----------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        """What goes with every request: the key, and this client's name."""
        headers = {}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        if self.name:
            headers["X-FWS-Client"] = self.name
        return headers

    def request(self, method: str, path: str, body: Any = None, *,
                timeout: float | None = None) -> Any:
        headers = self._headers()
        data = None
        if body is not None:
            data = _json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["X-FWS-Control-Token"] = self.token
        req = urllib.request.Request(self.url + path, data=data,
                                     headers=headers, method=method)
        try:
            with urllib.request.urlopen(
                    req, timeout=timeout or self.timeout) as r:
                raw = r.read()
                return _json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read()
            detail = None
            with contextlib.suppress(Exception):
                detail = _json.loads(raw).get("detail")
            if detail is None:
                detail = raw.decode("utf-8", "replace")
            raise _refusal(e.code, detail, path) from None
        except urllib.error.URLError as e:
            raise FwsError(f"could not reach {self.url}{path}: {e}") from e

    def get(self, path: str, **kw) -> Any:
        return self.request("GET", path, **kw)

    def post(self, path: str, body: Any = None, **kw) -> Any:
        return self.request("POST", path, body, **kw)

    def put(self, path: str, body: Any = None, **kw) -> Any:
        return self.request("PUT", path, body, **kw)

    def delete(self, path: str, **kw) -> Any:
        return self.request("DELETE", path, **kw)

    # -- reading -----------------------------------------------------------
    def state(self) -> dict:
        """Joints, TCP, force, faults, stream freshness -- one call."""
        return self.get("/api/v1/state")

    def health(self) -> dict:
        return self.get("/api/v1/system/health")

    def capabilities(self) -> dict:
        """What this controller actually answers to. `unknown` is not
        `absent`: it means FWS could not ask."""
        return self.get("/api/v1/capabilities")

    def safety_settings(self) -> dict:
        """The controller's own safety settings, read-only. An item is
        `reported`, `not_reported` (the controller has no read for it) or
        `could_not_read` (ask again). None of it is a safety function."""
        return self.get("/api/v1/safety/settings")

    def errors(self) -> dict:
        return self.get("/api/v1/errors")

    def clients(self, window_s: float = 60.0) -> dict:
        """Who asked the gateway what in the last `window_s` seconds (300
        at most), and what is open now: each client by its address, the
        label of its key and the name it gave itself, this one included.

        Read "nobody else asked" only where `complete` is true: after a
        start of the gateway an answer reaches back no further than that
        start (`reaches_back_s`)."""
        return self.get(f"/api/v1/system/clients?window_s={window_s:g}")

    def _text(self, path: str) -> str:
        """GET a document that is not JSON. Refusals carry their reason,
        like every other call."""
        req = urllib.request.Request(self.url + path,
                                     headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.read().decode()
        except urllib.error.HTTPError as e:
            raw = e.read()
            detail = None
            with contextlib.suppress(Exception):
                detail = _json.loads(raw).get("detail")
            if detail is None:
                detail = raw.decode("utf-8", "replace")
            raise _refusal(e.code, detail, path) from None
        except urllib.error.URLError as e:
            raise FwsError(f"could not reach {self.url}{path}: {e}") from e

    def model_urdf(self, visuals: str = "primitives") -> str:
        """The measured kinematic model. Feed it to RViz or Foxglove."""
        return self._text(f"/api/v1/model/urdf?visuals={visuals}")

    def arms(self) -> dict:
        """Every FR model the gateway knows: catalogue numbers, link
        lengths and how far to trust them. Needs no robot."""
        return self.get("/api/v1/arms")

    def arm(self, arm: str) -> dict:
        """One FR model ('fr10', 'fr5-wml', ...) with the source of
        every number. It need not be the arm the gateway is connected to."""
        return self.get(f"/api/v1/arms/{urllib.parse.quote(arm)}")

    def arm_urdf(self, arm: str, visuals: str = "primitives",
                 dynamics: str = "none") -> str:
        """A URDF for any FR model, made without a robot. With
        dynamics="published" each link carries a mass, a centre of mass and
        an inertia tensor, for a simulator."""
        query = urllib.parse.urlencode({"visuals": visuals,
                                        "dynamics": dynamics})
        return self._text(f"/api/v1/arms/{urllib.parse.quote(arm)}/urdf"
                          f"?{query}")

    # -- the lease ---------------------------------------------------------
    @contextlib.contextmanager
    def control(self, *domains: str, client_id: str = "fws-client",
                ttl_s: float = 30.0) -> Iterator[FwsClient]:
        """Hold the control lock for the duration of the block.

        Acquires, heartbeats in the background, and releases on the way out.
        An explicit release matters: a lease that merely lapses fires the
        watchdog, and the watchdog stops the arm. Saying goodbye does not.

        A renewal that fails is tried again, sooner than the next one was
        due, for as long as the lease stands. The lease is lost when the
        gateway says that it has no such lease, or when its time is over
        and no renewal got through. Then the next command raises
        `LeaseLost`, and the lease is not released on the way out: a
        release is a goodbye, after which the gateway stops nothing. Left
        alone the lease runs out, and the gateway stops what the block
        drove.

        Take every domain the block needs. Holding a subset makes half of it
        fail with 423s that look like bugs.
        """
        wanted = list(domains) or ["motion"]
        asked = time.monotonic()
        got = self.post("/api/v1/control",
                        {"client_id": client_id, "domains": wanted,
                         "ttl_s": ttl_s})
        self.token = got["token"]
        self._lease_error = None
        self._lease_ended = None
        self._lease_tries = 0
        self._hb_stop.clear()
        granted_until = _stands_until(asked, got, ttl_s)

        def beat():
            # A third of the TTL, so that two renewals in a row can fail and
            # the next still comes before the lease has run out.
            period = max(1.0, ttl_s / 3.0)
            # How soon a renewal that failed is tried again.
            again = max(0.5, min(period, ttl_s / 15.0))
            until = granted_until
            wait = period
            failed = 0
            while not self._hb_stop.wait(wait):
                sent = time.monotonic()
                try:
                    # Renew to the SAME ttl we acquired with. The heartbeat
                    # route defaults to 30 s, so without this a control(ttl_s)
                    # above ~90 s would renew to 30 s and lapse between beats
                    # (period ttl_s/3 > 30) -- and a lapsed motion lease stops
                    # the arm.
                    #
                    # The answer is waited for no longer than a period, and
                    # no longer than the lease has left: with the client's
                    # own timeout, 15 s, one renewal that hangs outlasted a
                    # lease of 5 s, and nothing was said until it gave up.
                    got = self.post(
                        f"/api/v1/control/heartbeat?ttl_s={ttl_s}",
                        timeout=max(0.5, min(self.timeout, period,
                                             until - sent)))
                except BaseException as e:
                    failed += 1
                    left = until - time.monotonic()
                    # One renewal that fails ends nothing: the lease stands
                    # for as long as the gateway last said, and the next try
                    # may get through. Only the gateway's word that it has
                    # no such lease ends it before that time is over.
                    gone = isinstance(e, Refused) and e.status == 404
                    if gone or left <= 0:
                        self._lease_tries = failed
                        self._lease_ended = "gone" if gone else "late"
                        self._lease_error = e
                        return
                    wait = max(0.05, min(again, left))
                    continue
                until = _stands_until(sent, got, ttl_s)
                failed = 0
                wait = period

        self._hb = threading.Thread(target=beat, daemon=True)
        self._hb.start()
        try:
            yield self
        finally:
            self._hb_stop.set()
            if self._hb is not None:
                self._hb.join(timeout=5.0)
            self._hb = None
            # A lease that was given up as lost is not given back. A release
            # is a goodbye, and the gateway stops nothing after a goodbye:
            # `LeaseLost` leaves this block, and the release that followed
            # left a program running with nobody in control. Left alone the
            # lease runs out, and the gateway stops what the block drove.
            if self._lease_error is None:
                with contextlib.suppress(FwsError):
                    self.delete("/api/v1/control")
            self.token = None

    def _check_lease(self) -> None:
        e = self._lease_error
        if e is None:
            return
        if self._lease_ended == "gone":
            raise LeaseLost(
                f"the gateway no longer has this client's control lease "
                f"({e}). It ran out or was ended, or the gateway was "
                f"restarted. Where a lease on motion or on a program ran "
                f"out or was broken, the gateway's watchdog ran its stop "
                f"routine. After a restart of the gateway this client "
                f"cannot tell whether anything was stopped. This command "
                f"was not sent.")
        if self._lease_ended == "late":
            n = self._lease_tries
            raise LeaseLost(
                f"the control lease could not be renewed before its time "
                f"was over: {n} renewal{'' if n == 1 else 's'} in a row "
                f"failed, the last with: {e}. The lease is not given back, "
                f"so a gateway that is running stops what this client "
                f"drove when the lease runs out, by its watchdog. A gateway "
                f"that is down stops nothing. This command was not sent.")
        raise LeaseLost(
            f"the control lease stopped renewing ({e}). The gateway's "
            f"watchdog stops motion when a holder goes quiet. This command "
            f"was not sent.")

    # -- commanding --------------------------------------------------------
    def enable(self, on: bool = True) -> dict:
        """Servo power. Enabling is confirmed for you -- you asked for it."""
        self._check_lease()
        return self.post("/api/v1/robot/enable", {"enable": on,
                                                  "confirm": True})

    def jog(self, joint: int, direction: int, step: float = 5.0,
            vel: float = 10.0) -> dict:
        """One bounded joint jog. direction is 1 or 0, never -1."""
        self._check_lease()
        return self.post("/api/v1/motion/jog",
                         {"joint": joint, "direction": direction,
                          "step": step, "vel": vel})

    def jog_linear(self, axis: int, direction: int, step: float = 10.0,
                   vel: float = 10.0, frame: str = "base") -> dict:
        self._check_lease()
        return self.post("/api/v1/motion/jog/linear",
                         {"axis": axis, "direction": direction, "step": step,
                          "vel": vel, "frame": frame})

    def move(self, pose: Sequence[float], *, vel: float = 20.0,
             tool: int = 0, user: int = 0) -> dict:
        """Go to an absolute pose. Needs features.enable_movel on the gateway."""
        self._check_lease()
        return self.post("/api/v1/motion/move",
                         {"pose": list(pose), "vel": vel, "tool": tool,
                          "user": user, "confirm": True})

    def stop(self) -> dict:
        """Functional stop. Never needs a lease or a key -- and NOT an
        emergency stop; that is the physical button."""
        return self.post("/api/v1/motion/stop")

    #: This controller takes >270 ms to even begin a move. Anything shorter
    #: than that and `motion_done` is still answering about the PREVIOUS move.
    START_LATENCY_S = 0.5

    def wait_until_idle(self, timeout: float = 60.0, poll: float = 0.2,
                        start_latency: float | None = None) -> bool:
        """Block until motion finishes. False on timeout rather than raising.

        WAITS OUT THE START LATENCY FIRST. This is the trap: motion does not
        begin for >270 ms, so a client that polls `motion_done` immediately
        reads `true` -- left over from before the command -- concludes the
        move already finished, reads the OLD position, and decides nothing
        happened. Waiting a beat before believing the flag is the whole
        difference between this helper working and looking broken.
        """
        grace = (self.START_LATENCY_S if start_latency is None
                 else start_latency)
        time.sleep(grace)
        deadline = time.monotonic() + max(0.0, timeout - grace)
        while time.monotonic() < deadline:
            q = self.get("/api/v1/motion/queue")
            if q and q.get("motion_done"):
                return True
            time.sleep(poll)
        return False

    # -- poses -------------------------------------------------------------
    def poses(self) -> list[dict]:
        return self.get("/api/v1/poses")["poses"]

    def capture_pose(self, name: str, *, overwrite: bool = False) -> dict:
        """Record where the arm is now, on the gateway."""
        self._check_lease()
        return self.post(f"/api/v1/poses/{urllib.parse.quote(name)}/capture",
                         {"overwrite": overwrite})

    def program_from_poses(self, names: Sequence[str], *,
                           speed: float = 20.0) -> str:
        """Generate Lua through named poses. Does not upload or run it."""
        return self.post("/api/v1/poses/program",
                         {"poses": list(names), "speed": speed})["source"]

    # -- programs ----------------------------------------------------------
    def upload_program(self, name: str, source: str, *,
                       overwrite: bool = True) -> dict:
        """Upload and compile. A rejection carries the compiler's real
        complaint, recovered from the controller log."""
        self._check_lease()
        return self.put(f"/api/v1/programs/{urllib.parse.quote(name)}",
                        {"content": source, "overwrite": overwrite,
                         "confirm": True}, timeout=SLOW_TIMEOUT)

    def validate_program(self, name: str) -> dict:
        """Solve every literal motion target backwards before running it."""
        return self.post(
            f"/api/v1/programs/{urllib.parse.quote(name)}/validate",
            timeout=SLOW_TIMEOUT)

    def run_program(self, name: str, *,
                    start_notice_seen: str | None = None) -> dict:
        """Load `name` and start it.

        Raises `StartNotice` when a client left a notice on the start of
        this program. Pass the `id` of that notice as `start_notice_seen`
        only for a person who has read it and wants the start all the
        same. A notice that took its place in the meantime raises
        `StartNotice` again, with that one.

        The answer has `start_answered: False` and a `note` when the
        controller did not answer the start itself and the program was
        seen running all the same."""
        self._check_lease()
        self.post(f"/api/v1/programs/{urllib.parse.quote(name)}/load")
        body: dict[str, Any] = {"confirm": True}
        if start_notice_seen is not None:
            body["start_notice_seen"] = start_notice_seen
        return self.post("/api/v1/execution/run", body)

    def set_start_notice(self, name: str, text: str, *,
                         ttl_s: float = 900.0) -> dict:
        """Leave a short text on the start of `name`, for `ttl_s` seconds.

        For a client that loads a program and gives control back before
        the run, so that a person can move the arm by hand: while the
        notice stands, a start of that program through the gateway is
        refused with the text (`StartNotice`) unless it names the notice
        as seen, and the console shows it at Run and asks once more.

        A notice and no lock: whoever has read it can start all the same,
        a start from the pendant or the controller's own web interface
        never meets it, and a restart of the gateway forgets it. It goes
        when the program was started through the gateway, when it is
        cleared and when its time is up. The same text again, while it
        stands, renews it: its `id` stays and its end is `ttl_s` from
        then. Needs the `program` domain."""
        self._check_lease()
        return self.put(
            f"/api/v1/programs/{urllib.parse.quote(name)}/start-notice",
            {"text": text, "ttl_s": ttl_s})

    def clear_start_notice(self, name: str) -> dict:
        """Take the notice off the start of `name`. `was` in the answer is
        the notice that stood there, or None."""
        self._check_lease()
        return self.delete(
            f"/api/v1/programs/{urllib.parse.quote(name)}/start-notice")

    def execution(self) -> dict:
        return self.get("/api/v1/execution")

    # -- events ------------------------------------------------------------
    def events(self, topics: Sequence[str] | None = None,
               timeout: float = 300.0) -> Iterator[dict]:
        """Yield pushed events as they happen: faults, commands, watchdog stops.

        topics narrows it to families ("fault", "motion", "watchdog", or
        "audit" for every command) or single kinds ("fault.latched"). A
        word that names nothing is not refused and delivers nothing.

        Server-Sent Events over the same urllib, so this adds no dependency
        and works through the SSH tunnel people actually deploy behind.
        Keepalives are swallowed; a `dropped` field on an event means this
        consumer fell behind and the gateway had to discard that many.
        """
        path = "/api/v1/events/stream"
        if topics:
            path += "?topics=" + ",".join(topics)
        req = urllib.request.Request(self.url + path,
                                     headers=self._headers())
        with urllib.request.urlopen(req, timeout=timeout) as stream:
            for raw in stream:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue            # comments are keepalives
                with contextlib.suppress(_json.JSONDecodeError):
                    yield _json.loads(line[5:].strip())

    # -- lifecycle ---------------------------------------------------------
    def __enter__(self) -> FwsClient:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._hb_stop.set()
        if self._hb is not None:
            self._hb.join(timeout=5.0)
            self._hb = None
        if self.token:
            # Nor here a lease that was given up as lost: see `control()`.
            if self._lease_error is None:
                with contextlib.suppress(FwsError):
                    self.delete("/api/v1/control")
            self.token = None


def _refusal(status: int, detail: Any, path: str) -> Refused:
    if status == 428:
        return NeedsLease(status, detail, path)
    if status == 423:
        return HeldByAnother(status, detail, path)
    if status == 400:
        return NeedsConfirm(status, detail, path)
    if isinstance(detail, dict) and detail.get("code") == "overtaken_by_stop":
        return OvertakenByStop(status, detail, path)
    if isinstance(detail, dict) and detail.get("code") == "overtaken_by_off":
        return OvertakenByOff(status, detail, path)
    if isinstance(detail, dict) and detail.get("code") == "start_notice":
        return StartNotice(status, detail, path)
    return Refused(status, detail, path)


def _stands_until(sent: float, answer: Any, ttl_s: float) -> float:
    """Until when a lease stands, on this process's monotonic clock.

    Counted from before the request was sent. The gateway granted or
    renewed the lease after that, so the lease stands at least this long.
    The answer says for how long (`expires_in_s`: the time asked for, held
    to the gateway's bounds). One that does not say is taken for the time
    asked for.
    """
    left = answer.get("expires_in_s") if isinstance(answer, dict) else None
    if (isinstance(left, bool) or not isinstance(left, (int, float))
            or not math.isfinite(left) or left <= 0):
        left = ttl_s
    return sent + float(left)
