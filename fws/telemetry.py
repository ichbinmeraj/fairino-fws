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
import socket
import struct
import threading
import time
from typing import Any

from . import frames
from .frames import FRAME_OVERHEAD, HEADER, MAX_FRAME_LEN, MIN_FRAME_LEN
from .trust import FieldTrust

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

# The frame reports joint torque in milli-N·m; GetJointTorques reports N·m.
TORQUE_SCALE = 1000.0
# A snapshot older than this is not the present. Frames arrive every 0.1 s by
# default, so this allows a few to go missing before values count as unknown.
FRESH_S = 0.5
RAW_KEEP = 64            # raw frames kept for GET /telemetry/raw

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
    """Background reader; receive-only (socket shut down for writing after connect)."""

    def __init__(self, ip: str = "192.168.57.2", port: int = 8083,
                 trust: FieldTrust | None = None, fresh_s: float = FRESH_S):
        self.ip, self.port = ip, port
        self.trust = trust if trust is not None else FieldTrust()
        self.fresh_s = fresh_s
        self._lock = threading.Lock()
        # The value keys exist from the start, as None: a consumer that reads
        # before the first frame gets "unknown", not a missing key.
        self._state: dict[str, Any] = {
            "connected": False, "frames": 0, "bad_checksum": 0,
            "joints": None, "tcp": None, "joint_torque": None, "ft": None,
            "program_state": None, "ts": None}
        self._raw: collections.deque[tuple[float, bytes]] = collections.deque(
            maxlen=RAW_KEEP)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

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
    def _set(self, **kw: Any) -> None:
        with self._lock:
            self._state.update(kw)

    def _run(self) -> None:
        buf = b""
        sock = None
        while not self._stop.is_set():
            try:
                if sock is None:
                    sock = socket.socket()
                    sock.settimeout(5)
                    sock.connect((self.ip, self.port))
                    sock.shutdown(socket.SHUT_WR)   # receive-only, enforced
                    buf = b""
                    self._set(connected=True, error=None)

                chunk = sock.recv(4096)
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

        raw_joints = lay.read(frame, "joints")
        raw_tcp = lay.read(frame, "tcp")
        torque = ([round(v / TORQUE_SCALE, 5)
                   for v in lay.read(frame, "joint_torque")]
                  if ok("joint_torque") else None)
        # Loaded program path, 20-byte fixed field: truncates, so it only
        # signals that the loaded program changed, not the full name.
        program = (lay.read(frame, "program_name").split(b"\x00")[0]
                   .decode("ascii", "replace") or None)
        ft = ([round(v, 4) for v in lay.read(frame, "ft")]
              if ok("ft") else None)

        status: dict[str, Any] = {k: lay.read(frame, k) for k in _STATUS}
        for name, hi, lo in (("digital_out", "do_high", "do_low"),
                             ("digital_in", "di_high", "di_low")):
            status[name] = ((lay.read(frame, hi) << 8) | lay.read(frame, lo)
                            if lay.has(hi) and lay.has(lo) else None)

        counter = frame[2]
        with self._lock:
            prev = self._state.get("counter")
            dropped = self._state.get("dropped_frames", 0)
            if prev is not None and self._state.get("frame_len") == n:
                # The counter rolls over at 255. A gap is frames the gateway
                # never saw; a repeat is the controller resending.
                dropped += (counter - prev - 1) % 256
            self._state.update(
                connected=True,
                error=None,
                frames=self._state.get("frames", 0) + 1,
                counter=counter,
                dropped_frames=dropped,
                program_state=(lay.read(frame, "program_state")
                               if ok("program_state") else None),
                joints=([round(j, 4) for j in raw_joints]
                        if ok("joints") else None),
                tcp=[round(t, 3) for t in raw_tcp] if ok("tcp") else None,
                # As read, whatever the trust: the cross-check against the
                # RPC needs them to decide whether to trust them.
                raw_joints=[round(j, 4) for j in raw_joints],
                raw_tcp=[round(t, 3) for t in raw_tcp],
                joint_torque=torque,
                loaded_program_truncated=program,
                ft=ft,
                status=status,
                trust=levels,
                frame_len=n,
                layout=lay.label,
                unverified_fields=sorted(
                    name for name, key in _LEGACY if not ok(key)),
                ts=now,
            )
        with contextlib.suppress(Exception):
            # Evidence gathering must never be able to break the reader.
            self.trust.on_frame(n, status, now)
