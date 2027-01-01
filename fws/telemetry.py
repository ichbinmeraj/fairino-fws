"""8083 status stream reader (receive-only).

The frame layout is firmware-specific and does NOT match the SDK's
RobotStatePkg (2673 bytes, firmware V3.9.x); parsing with the SDK struct
misreads every field. The frame length is read from the frame's own header,
never assumed, and a length with no layout in fws/frames.py is not parsed.

What a consumer may rely on:

* `joints`, `tcp`, `joint_torque`, `ft`, `program_state` are reported only
  when their position in the frame is trusted on this firmware (checked on
  site or confirmed at run time, see fws/trust.py). Otherwise they are None.
  Never a guess.
* `status` holds the other documented fields (mode, E-stop state, I/O,
  fault codes) as read, and `trust` says how far each can be believed. A
  guard must look at `trust` before it uses a value from `status`.
* `age_s` and `fresh` are computed at the moment of the snapshot. A value in
  a snapshot that is not fresh is the past, not the present.
"""
from __future__ import annotations

import collections
import contextlib
import logging
import socket
import struct
import threading
import time
from typing import Any

from . import frames
from .finite import Withheld
from .frames import FRAME_OVERHEAD, HEADER, MAX_FRAME_LEN, MIN_FRAME_LEN
from .status_loss import FeedLoss
from .trust import FieldTrust

log = logging.getLogger(__name__)

FRAME_LEN = 433          # v3.8.5.1; kept for the fake controller and tests
_L433 = frames.LAYOUTS[FRAME_LEN]
JOINTS_OFF = _L433.fields["joints"].offset
TCP_OFF = _L433.fields["tcp"].offset
TORQUE_OFF = _L433.fields["joint_torque"].offset
PROGRAM_OFF = _L433.fields["program_name"].offset   # 20-byte fixed field
PROGRAM_LEN = _L433.fields["program_name"].size
FT_OFF = _L433.fields["ft"].offset
# Kept for callers that ask which legacy fields a length carries.
KNOWN_LAYOUTS: dict[int, frozenset[str]] = {
    n: frozenset(k for k in ("joints", "tcp", "joint_torque", "program", "ft")
                 if lay.base_trust("program_name" if k == "program" else k)
                 in frames.TRUSTED)
    for n, lay in frames.LAYOUTS.items()
}

# The frame's joint torque is 1000 times the number GetJointTorques answers
# (compared on an FR5, robot software 3.8.5.1). That relates two numbers of
# the controller. It does not say what either measures: the vendor's
# documents give N·m, and docs/joint-torque.md has what was measured.
TORQUE_SCALE = 1000.0
# A snapshot older than this is not the present. Frames arrive every 0.1 s by
# default, so this allows a few to go missing before values count as unknown.
FRESH_S = 0.5
# A stream with no data for this long is taken as ended. Also how long a
# connect may take.
QUIET_S = 5.0
RAW_KEEP = 64            # raw frames kept for GET /telemetry/raw
# The counter's step is taken from this many consecutive frames, once this
# share of them agree.
STEP_SAMPLES = 20
STEP_AGREE = 0.8
RATE_SAMPLES = 50

_LEGACY = (("joints", "joints"), ("tcp", "tcp"),
           ("joint_torque", "joint_torque"), ("program", "program_name"),
           ("ft", "ft"))
# Documented fields passed through in `status`, by name in the frame.
_STATUS = ("error_code", "robot_mode", "tool_num", "prog_total_line",
           "prog_cur_line", "tool_do", "tool_di", "ft_active", "estop",
           "motion_done", "analog_in", "analog_out", "main_errcode",
           "sub_errcode", "tool_analog_in", "tool_analog_out",
           "gripper_motion_done", "gripper_fault", "gripper_active",
           "gripper_position")


class Telemetry:
    """Background reader; receive-only: it never sends on the socket. It does
    not half-close it either, which 3.9.8 answers by closing the stream.

    When a connection that carried frames ends, the reader says so: a line
    in the log with the reason, `last_loss` in the snapshot, and a second
    line when frames come again, with how long the stream stood still
    (fws/status_loss.py). Its wait before the next connection is as it
    was: the port serves one client, and whether a controller takes a new
    one at once was not measured."""

    source = "8083"

    def __init__(self, ip: str = "192.168.57.2", port: int = 8083,
                 trust: FieldTrust | None = None, fresh_s: float = FRESH_S):
        self.ip, self.port = ip, port
        self.trust = trust if trust is not None else FieldTrust()
        self.fresh_s = fresh_s
        self._lock = threading.Lock()
        # The value keys exist from the start, as None: a consumer that reads
        # before the first frame gets "unknown", not a missing key.
        self._state: dict[str, Any] = {
            "source": "8083", "connected": False, "frames": 0,
            "bad_checksum": 0,
            "joints": None, "tcp": None, "joint_torque": None, "ft": None,
            "ft_unconfirmed": None, "joint_torque_unconfirmed": None,
            "not_finite": [], "not_finite_frames": 0,
            "program_state": None, "ts": None, "last_loss": None}
        #: What became of the connection before. The reader's thread only.
        self._losses = FeedLoss("8083", log)
        self._raw: collections.deque[tuple[float, bytes]] = collections.deque(
            maxlen=RAW_KEEP)
        # The frame counter's steps, to learn its stride; and when the last
        # frames arrived, for the rate.
        self._steps: collections.deque[int] = collections.deque(
            maxlen=STEP_SAMPLES)
        self._step: int | None = None
        self._arrivals: collections.deque[float] = collections.deque(
            maxlen=RATE_SAMPLES)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        #: How many status connections this reader has made. A controller
        #: that restarts cannot keep one, so the same number later is the
        #: same controller run (fws/global_speed.py).
        self.links = 0

    # -- lifecycle --------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            s = dict(self._state)
        ts = s.get("ts")
        age = None if ts is None else time.time() - ts
        s["age_s"] = None if age is None else round(age, 3)
        s["fresh"] = bool(s.get("connected") and age is not None
                          and age <= self.fresh_s)
        return s

    def link(self) -> tuple[str, int] | None:
        """The status connection this reader has now: its source and the
        number of the connection (`links`), or None without one. Both are
        read at once. `links` goes up only for a connection made after
        this one has ended, so a connected reader's number is its own."""
        with self._lock:
            if not self._state.get("connected"):
                return None
            return (self.source, self.links)

    def wait_fresh(self, timeout_s: float = 0.4) -> dict[str, Any]:
        """A snapshot, waiting up to timeout_s for a fresh one. The caller
        still has to read `fresh`: this rides out one late frame, it does not
        promise one arrives."""
        deadline = time.monotonic() + timeout_s
        while True:
            s = self.snapshot()
            if s["fresh"] or time.monotonic() >= deadline:
                return s
            time.sleep(0.02)

    def raw_frames(self, n: int = 10) -> list[dict[str, Any]]:
        """The last n frames as received, for working out an unknown layout."""
        with self._lock:
            items = list(self._raw)[-max(0, n):]
        return [{"ts": round(ts, 3), "len": len(f), "hex": f.hex()}
                for ts, f in items]

    # -- internals --------------------------------------------------------
    def _count_dropped(self) -> int | None:
        """Frames the gateway never saw, or None while that cannot be told.

        Byte 2 of the frame is a counter that rolls over at 255. How much it
        goes up per frame is not documented and is not the same on every
        firmware (1 on v3.8.5.1; mostly 2 on v3.8.1.1, where it is a clock
        tick), so it is learned from the stream: the step most of the recent
        frames took. The result is an estimate; `frame_hz` is the measured
        rate. Until one step clearly dominates, or when the
        counter does not move at all, nothing is called dropped. Called with
        the lock held, after the newest step has been appended.
        """
        if not self._steps:
            return self._state.get("dropped_frames")
        if self._step is None:
            if len(self._steps) < STEP_SAMPLES:
                return None
            step, seen = collections.Counter(self._steps).most_common(1)[0]
            if seen < STEP_AGREE * len(self._steps):
                self._steps.popleft()      # keep looking, on newer frames
                return None
            self._step = step
            return self._state.get("dropped_frames") or 0
        dropped = self._state.get("dropped_frames") or 0
        if self._step == 0:
            return None                    # the counter says nothing here
        # Rounded, not exact: on v3.8.1.1 the counter is a clock tick of
        # about 50 ms, not a sequence number, so a frame every 100 ms steps
        # by 2 and now and then by 1. A step of 1 is not a lost frame; a step
        # of 4 is one frame missing.
        periods = int(self._steps[-1] / self._step + 0.5)
        return dropped + max(0, periods - 1)

    def _set(self, **kw: Any) -> None:
        with self._lock:
            self._state.update(kw)

    def _run(self) -> None:
        buf = b""
        sock = None
        quiet_s = QUIET_S
        while not self._stop.is_set():
            try:
                if sock is None:
                    sock = socket.socket()
                    sock.settimeout(quiet_s)
                    sock.connect((self.ip, self.port))
                    # Receive-only by never sending: this module has no send
                    # on this socket (tests/test_telemetry_stream.py checks).
                    # NOT by a SHUT_WR half-close: robot software 3.9.8 answers a
                    # half-close by closing the stream without one frame
                    # (measured on the FR20, 17 Dec 2026).
                    buf = b""
                    # A new connection starts the counter comparison again:
                    # the gap across a reconnect is not a count of lost frames.
                    self.links += 1
                    self._set(connected=True, error=None, counter=None)
                    self._losses.up(self.links)

                try:
                    chunk = sock.recv(4096)
                except TimeoutError:
                    raise ConnectionError(
                        f"no data for {quiet_s:g} s") from None
                if not chunk:
                    raise ConnectionError("controller closed the stream")
                buf += chunk

                while True:
                    i = buf.find(HEADER)
                    if i < 0 or len(buf) - i < 5:
                        break
                    total = struct.unpack_from("<H", buf, i + 3)[0] + FRAME_OVERHEAD
                    if not MIN_FRAME_LEN <= total <= MAX_FRAME_LEN:
                        buf = buf[i + 2:]      # not a real header; resync
                        continue
                    if len(buf) - i < total:
                        break
                    frame = buf[i:i + total]
                    buf = buf[i + total:]
                    self._parse(frame)

                if len(buf) > 4 * MAX_FRAME_LEN:
                    buf = buf[-MAX_FRAME_LEN:]

            except Exception as e:
                self._set(connected=False, error=f"{type(e).__name__}: {e}")
                if not self._stop.is_set():
                    loss = self._losses.ended(str(e) or type(e).__name__)
                    if loss is not None:
                        self._set(last_loss=loss)
                if sock:
                    with contextlib.suppress(Exception):
                        sock.close()
                sock = None
                time.sleep(2.0)   # back off; do not hammer a wedged controller

        if sock:
            sock.close()

    def _parse(self, frame: bytes) -> None:
        if not frames.checksum_ok(frame):
            # Drop the frame and count it; never zero-fill and pass it on.
            with self._lock:
                self._state["bad_checksum"] = self._state.get("bad_checksum", 0) + 1
            return

        now = time.time()
        n = len(frame)
        with self._lock:
            self._raw.append((now, bytes(frame)))
        lay = frames.layout_for(n)
        if lay is None:
            # A firmware we have no layout for: say so and report nothing,
            # rather than read positions from the wrong bytes.
            with self._lock:
                self._state.update(
                    connected=True, frame_len=n, layout=None,
                    unknown_layout=self._state.get("unknown_layout", 0) + 1,
                    error=f"unknown telemetry layout ({n}-byte frame)")
            return

        levels = self.trust.levels(n)

        def ok(key: str) -> bool:
            return levels.get(key) in frames.TRUSTED

        # A reading with a NaN or an infinity in it is not handed on (see
        # fws/finite.py); one that would have been shown is named.
        held = Withheld()
        raw_joints = held.take("joints", lay.read(frame, "joints"),
                               shown=ok("joints"))
        raw_tcp = held.take("tcp", lay.read(frame, "tcp"), shown=ok("tcp"))
        # Where the manual puts joint torque but nobody has confirmed it on
        # this firmware: passed on under its own name, as the force block
        # is below, so a person sees it labelled for what it is. Nothing
        # that decides or records reads that key; `joint_torque` stays
        # trusted-only.
        torque_documented = (not ok("joint_torque")
                             and lay.has("joint_torque")
                             and levels.get("joint_torque")
                             == frames.DOCUMENTED)
        read_torque = (held.take("joint_torque",
                                 lay.read(frame, "joint_torque"))
                       if ok("joint_torque") or torque_documented else None)
        scaled = (None if read_torque is None
                  else [round(v / TORQUE_SCALE, 5) for v in read_torque])
        torque = scaled if ok("joint_torque") else None
        torque_unconfirmed = scaled if torque_documented else None
        # Loaded program path, 20-byte fixed field: truncates, so it only
        # signals that the loaded program changed, not the full name.
        program = (lay.read(frame, "program_name").split(b"\x00")[0]
                   .decode("ascii", "replace") or None)
        # Where the manual puts the force block but nobody has confirmed it
        # on this firmware (the FR20's 429 frame): pass the reading on under
        # its own name so a person can see it, labelled for what it is. No
        # guard reads this key; guards read `ft`, which stays trusted-only.
        ft_documented = (not ok("ft") and lay.has("ft")
                         and levels.get("ft") == frames.DOCUMENTED)
        read_ft = (held.take("ft", lay.read(frame, "ft"))
                   if ok("ft") or ft_documented else None)
        ft = ([round(v, 4) for v in read_ft]
              if read_ft is not None and ok("ft") else None)
        ft_unconfirmed = ([round(v, 4) for v in read_ft]
                          if read_ft is not None and ft_documented else None)

        status: dict[str, Any] = {k: lay.read(frame, k) for k in _STATUS}
        for name, hi, lo in (("digital_out", "do_high", "do_low"),
                             ("digital_in", "di_high", "di_low")):
            status[name] = ((lay.read(frame, hi) << 8) | lay.read(frame, lo)
                            if lay.has(hi) and lay.has(lo) else None)

        counter = frame[2]
        now = time.time()
        back = self._losses.frame()
        with self._lock:
            if back is not None:
                self._state["last_loss"] = back
            prev = self._state.get("counter")
            if prev is not None and self._state.get("frame_len") == n:
                self._steps.append((counter - prev) % 256)
            else:
                self._steps.clear()
                self._step = None
            dropped = self._count_dropped()
            self._arrivals.append(now)
            span = now - self._arrivals[0]
            self._state.update(
                connected=True,
                error=None,
                frames=self._state.get("frames", 0) + 1,
                counter=counter,
                counter_step=self._step,
                dropped_frames=dropped,
                frame_hz=(round((len(self._arrivals) - 1) / span, 1)
                          if span > 0 else None),
                program_state=(lay.read(frame, "program_state")
                               if ok("program_state") else None),
                # As read, whatever the trust: background controller calls
                # use it to stay off the link while a program may be running.
                raw_program_state=(lay.read(frame, "program_state")
                                   if lay.has("program_state") else None),
                joints=([round(j, 4) for j in raw_joints]
                        if raw_joints is not None and ok("joints") else None),
                tcp=([round(t, 3) for t in raw_tcp]
                     if raw_tcp is not None and ok("tcp") else None),
                # As read, whatever the trust: the cross-check against the
                # RPC needs them to decide whether to trust them. None when
                # a number in them is not finite: nothing to compare.
                raw_joints=(None if raw_joints is None
                            else [round(j, 4) for j in raw_joints]),
                raw_tcp=(None if raw_tcp is None
                         else [round(t, 3) for t in raw_tcp]),
                joint_torque=torque,
                joint_torque_unconfirmed=torque_unconfirmed,
                loaded_program_truncated=program,
                ft=ft,
                ft_unconfirmed=ft_unconfirmed,
                status=status,
                trust=levels,
                frame_len=n,
                layout=lay.label,
                unverified_fields=sorted(
                    name for name, key in _LEGACY if not ok(key)),
                # The readings of THIS frame that are withheld because a
                # number in them is not finite, and how many frames so far
                # had one: a client that looks between two frames can still
                # tell that one was bad.
                not_finite=sorted(held.names),
                not_finite_frames=(self._state.get("not_finite_frames", 0)
                                   + (1 if held.names else 0)),
                ts=now,
            )
        with contextlib.suppress(Exception):
            # Evidence gathering must never be able to break the reader.
            self.trust.on_frame(n, status, now)
