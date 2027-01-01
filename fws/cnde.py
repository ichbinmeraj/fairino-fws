"""CNDE status reader (TCP 20005): the controller's status, asked for by name.

The 8083 frame is a fixed run of bytes whose layout moves between releases
(fws/frames.py), so every field there has to earn trust by evidence
(fws/trust.py). CNDE, the vendor's own status channel since robot software
3.9.5, works the other way round: the client names the fields it wants, the
controller answers with their types, then sends exactly those fields, in
that order, at the period asked for. A name the controller does not know is
refused, not silently read from the wrong place.

Sources:
  * the CNDE manual, RobotCommunication/cnde_*.html (frame, types, messages)
  * the vendor SDKs' CNDE clients (field names and wire types)

Frame:   5A 5A | count u8 | type u8 | len u16 LE | data | A5 A5
Message: first data byte 0 success, 1 info, 2 warning, 3 error, 4 fault;
         then text (on a config success, the field types, comma separated).

What a consumer may rely on is the same as for fws/telemetry.py: values are
None until a frame has been read; `fresh` and `age_s` say how old a snapshot
is. The extra guarantee here is integrity: a data frame whose length is not
exactly the sum of the configured field sizes is dropped and counted, never
read. Fields are reported with the trust level NAMED, except the force block
and joint torque, whose units wait for a person (see UNPROVEN).

This module only reads. The output config, start and stop frames
configure this connection's own feed. They change nothing on the
controller, and the feed ends when the connection closes.
"""
from __future__ import annotations

import collections
import contextlib
import json
import logging
import os
import re
import socket
import struct
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import frames
from .finite import Withheld
from .status_loss import FeedLoss
from .trust import (
    AGREED,
    MATCHES_TO_CONFIRM,
    MISSES_TO_CONTRADICT,
    kept_count,
)

log = logging.getLogger(__name__)

PORT = 20005
HEAD = b"\x5a\x5a"
TAIL = b"\xa5\xa5"
MAX_PKG = 4096
#: How long the reader waits before it tries again, after an attempt that
#: failed and after a connection that ended before it had lasted this long.
RETRY_S = 2.0

T_OUTPUT_CONFIG = 0x01
T_START = 0x02
T_STOP = 0x03
T_DATA = 0x04
T_MESSAGE = 0x06
T_GET_VERSION = 0x08

MSG_SUCCESS = 0x00
MSG_NAMES = {0: "success", 1: "information", 2: "warning", 3: "error",
             4: "fault"}

#: A field asked for by name, which the controller confirmed by name.
NAMED = frames.NAMED

_SIZES = {"UINT8": 1, "INT8": 1, "UINT16": 2, "INT16": 2, "UINT32": 4,
          "INT32": 4, "FLOAT": 4, "DOUBLE": 8}
_FMT = {"UINT8": "B", "INT8": "b", "UINT16": "H", "INT16": "h",
        "UINT32": "I", "INT32": "i", "FLOAT": "f", "DOUBLE": "d"}


def type_format(wire: str) -> str | None:
    """struct format (no byte order) for a CNDE wire type such as UINT8,
    DOUBLE_6 or DOUBLE,DOUBLE. None for a type this reader cannot size."""
    out = []
    for part in wire.split(","):
        part = part.strip().upper()
        m = re.fullmatch(r"([A-Z]+[0-9]*)_(\d+)", part)
        base, count = (m.group(1), int(m.group(2))) if m else (part, 1)
        if base not in _FMT or count < 1:
            return None
        out.append(f"{count}{_FMT[base]}" if count > 1 else _FMT[base])
    return "".join(out)


def type_size(wire: str) -> int | None:
    fmt = type_format(wire)
    return None if fmt is None else struct.calcsize("<" + fmt)


@dataclass(frozen=True)
class Field:
    """One CNDE field: the controller's name for it, its wire type, and the
    key FWS reports it under."""
    cnde: str
    wire: str
    key: str


#: The fields FWS asks for, with the wire types the vendor's SDKs decode
#: them with (fairino-python-sdk 2.3.2 CNDE_STATE_CONFIG, fourth column;
#: fairino-cpp-sdk 4.0.2 FRCNDEClient.cpp). CORE fields exist in every CNDE
#: release; EXTRA ones are newer and are dropped if the controller refuses
#: them.
CORE: tuple[Field, ...] = (
    Field("program_state", "UINT8", "program_state"),
    Field("robot_state", "UINT8", "robot_state"),
    Field("main_code", "INT32", "main_errcode"),
    Field("sub_code", "INT32", "sub_errcode"),
    Field("robot_mode", "UINT8", "robot_mode"),
    Field("actual_joint_pos", "DOUBLE_6", "joints"),
    Field("actual_TCP_pos", "DOUBLE_6", "tcp"),
    Field("actual_joint_torque", "DOUBLE_6", "joint_torque"),
    Field("tool_id", "INT32", "tool_num"),
    Field("wobj_id", "INT32", "wobj_num"),
    Field("cfg_DO_box", "UINT8", "do_high"),
    Field("std_DO_box", "UINT8", "do_low"),
    Field("cfg_DO_tool", "UINT8", "tool_do"),
    Field("cfg_DI_box", "UINT8", "di_high"),
    Field("std_DI_box", "UINT8", "di_low"),
    Field("cfg_DI_tool", "UINT8", "tool_di"),
    Field("ft_sensor_data", "DOUBLE_6", "ft"),
    Field("ft_sensor_active", "UINT8", "ft_active"),
    # The controller's name for the physical E-stop button state it reports.
    Field("emergency_stop", "UINT8", "estop"),
    Field("motion_done", "INT32", "motion_done"),
)
EXTRA: tuple[Field, ...] = (
    Field("motion_queue_len", "INT32", "motion_queue_len"),
    Field("collision_state", "UINT8", "collision_state"),
    Field("safety_stop0_state", "UINT8", "safety_stop0"),
    Field("safety_stop1_state", "UINT8", "safety_stop1"),
    Field("rbt_enable_state", "INT32", "enabled"),
    Field("tool_coord", "DOUBLE_6", "tool_coord"),
    Field("payload", "DOUBLE", "load"),
    Field("speed_scaling_auto", "DOUBLE", "speed_scale_auto"),
    Field("speed_scaling_man", "DOUBLE", "speed_scale_manual"),
    Field("line_number", "INT32", "prog_cur_line"),
    Field("abnormal_stop", "UINT8", "abnormal_stop"),
    Field("force_sensor_err_state", "UINT8", "ft_error"),
    Field("cur_lua_file_name", "UINT8_256", "program_file"),
    # 0 idle or receiving, 1-100 percent done, negative a failure (C++ SDK
    # 4.0.2 FRCNDEClient.cpp; Python SDK GetSoftwareUpgradeState).
    Field("software_upgrade_state", "INT32", "software_upgrade_state"),
)
#: What the arm is doing, beyond where it is: speeds, currents,
#: temperatures, the controller's computed tool force and its targets.
#: Names and types from the vendor SDKs (C++ 4.0.2 FRCNDEClient.cpp,
#: Python Robot.py RobotState); every one is DOUBLE_6. Units are the SDK's
#: and not yet compared on a real arm, so they are reported under
#: `dynamics`, read by no guard. A release without a name refuses it, and
#: configure() drops it.
DYNAMICS: tuple[Field, ...] = (
    Field("actual_joint_vel", "DOUBLE_6", "joint_vel"),
    Field("actual_joint_acc", "DOUBLE_6", "joint_acc"),
    Field("actual_joint_current", "DOUBLE_6", "joint_current"),
    Field("actual_joint_temp", "DOUBLE_6", "joint_temp"),
    Field("joint_driver_torque", "DOUBLE_6", "joint_driver_torque"),
    Field("actual_TCP_vel", "DOUBLE_6", "tcp_vel"),
    Field("actual_TCP_force", "DOUBLE_6", "tcp_force"),
    Field("ft_sensor_raw_data", "DOUBLE_6", "ft_raw"),
    Field("target_joint_pos", "DOUBLE_6", "target_joints"),
    Field("target_joint_vel", "DOUBLE_6", "target_joint_vel"),
    Field("target_joint_torque", "DOUBLE_6", "target_joint_torque"),
    Field("target_TCP_pos", "DOUBLE_6", "target_tcp"),
)
DYNAMICS_KEYS = tuple(f.key for f in DYNAMICS)
#: Each with the name it has in the snapshot's `not_finite`.
_DYNAMICS_NAMED = tuple((k, f"dynamics.{k}") for k in DYNAMICS_KEYS)
DEFAULT_FIELDS: tuple[Field, ...] = CORE + EXTRA + DYNAMICS

#: Keys passed through in `status`, as fws/telemetry.py does for 8083.
_STATUS_KEYS = ("robot_mode", "robot_state", "tool_num", "wobj_num",
                "prog_cur_line", "tool_do", "tool_di", "ft_active", "estop",
                "motion_done", "main_errcode", "sub_errcode",
                "motion_queue_len", "collision_state", "safety_stop0",
                "safety_stop1", "enabled", "abnormal_stop", "ft_error",
                "speed_scale_auto", "speed_scale_manual",
                "software_upgrade_state")
#: Each with the name it has in the snapshot's `not_finite`, made once and
#: not for every frame.
_STATUS_NAMED = tuple((k, f"status.{k}") for k in _STATUS_KEYS)
#: Trust keys, so consumers that look up snap["trust"][key] find them.
_TRUST_KEYS = ("program_state", "error_code", "robot_mode", "joints", "tcp",
               "tool_num", "joint_torque", "digital_out", "digital_in",
               "tool_do", "tool_di", "ft", "ft_active", "estop",
               "motion_done", "error_codes", "enabled", "safety_inputs",
               "collision_state", "prog_cur_line")


class CndeRefused(Exception):
    """The controller answered a config, start or stop with a non-success
    message."""

    def __init__(self, kind: int, text: str):
        super().__init__(f"{MSG_NAMES.get(kind, kind)}: {text}")
        self.kind, self.text = kind, text


# ---------------------------------------------------------------- framing
def pack(ftype: int, data: bytes = b"", count: int = 0) -> bytes:
    if len(data) > 0xFFFF:
        raise ValueError("CNDE data too long")
    return (HEAD + bytes([count & 0xFF, ftype & 0xFF])
            + struct.pack("<H", len(data)) + data + TAIL)


class Splitter:
    """Cuts a TCP byte stream into CNDE frames. Garbage before a header is
    skipped; a frame whose tail is wrong is dropped and counted."""

    def __init__(self) -> None:
        self.buf = b""
        self.bad = 0

    def feed(self, chunk: bytes) -> list[tuple[int, int, bytes]]:
        """(count, type, data) for every complete frame now in the buffer."""
        self.buf += chunk
        out: list[tuple[int, int, bytes]] = []
        while True:
            i = self.buf.find(HEAD)
            if i < 0:
                self.buf = self.buf[-1:]        # keep a lone 5A
                return out
            if len(self.buf) - i < 6:
                self.buf = self.buf[i:]
                return out
            n = struct.unpack_from("<H", self.buf, i + 4)[0]
            if n > MAX_PKG:
                self.bad += 1
                self.buf = self.buf[i + 2:]
                continue
            end = i + 6 + n
            if len(self.buf) < end + 2:
                self.buf = self.buf[i:]
                return out
            if self.buf[end:end + 2] != TAIL:
                self.bad += 1
                self.buf = self.buf[i + 2:]
                continue
            out.append((self.buf[i + 2], self.buf[i + 3],
                        self.buf[i + 6:end]))
            self.buf = self.buf[end + 2:]


def config_payload(period_ms: int, fields: tuple[Field, ...]) -> bytes:
    return struct.pack("<H", int(period_ms)) + ",".join(
        f.cnde for f in fields).encode()


def parse_message(data: bytes) -> tuple[int, str]:
    if not data:
        return (-1, "")
    return data[0], data[1:].split(b"\x00")[0].decode("utf-8", "replace")


@dataclass
class Decoder:
    """Decodes data frames for one accepted configuration."""
    fields: tuple[Field, ...]

    def __post_init__(self) -> None:
        fmts = []
        for f in self.fields:
            fmt = type_format(f.wire)
            if fmt is None:
                raise ValueError(f"cannot size CNDE type {f.wire!r} "
                                 f"of {f.cnde}")
            fmts.append(fmt)
        self._fmts = fmts
        self.size = struct.calcsize("<" + "".join(fmts))

    def decode(self, data: bytes) -> dict[str, Any] | None:
        """{key: value}, or None when the frame is not exactly the
        configured size, which means it is not the configured content."""
        if len(data) != self.size:
            return None
        out: dict[str, Any] = {}
        off = 0
        for f, fmt in zip(self.fields, self._fmts, strict=True):
            v = struct.unpack_from("<" + fmt, data, off)
            off += struct.calcsize("<" + fmt)
            if f.wire.upper().startswith("UINT8_") and f.key == "program_file":
                raw = bytes(v)
                out[f.key] = (raw.split(b"\x00")[0]
                              .decode("utf-8", "replace") or None)
                # No terminator: the name filled the field the controller
                # chose (20 bytes on the FR20, 3.9.8), so it may be cut.
                out["program_file_cut"] = bool(raw) and b"\x00" not in raw
            else:
                out[f.key] = v[0] if len(v) == 1 else list(v)
        return out


def reconcile(fields: tuple[Field, ...], reply_text: str
              ) -> tuple[tuple[Field, ...], list[str]]:
    """Use the types the controller says it will send. A success reply
    lists one type per field; where it names a type for a field that this
    reader can size, that type wins over the table. Returns the fields to
    decode with and a list of the disagreements, for the record."""
    parts = [p.strip() for p in reply_text.split(",") if p.strip()]
    # Types such as "DOUBLE,DOUBLE" for one field would make the count
    # differ; then the reply cannot be lined up and the table stands.
    if len(parts) != len(fields):
        return fields, ([f"reply lists {len(parts)} types for "
                         f"{len(fields)} fields; using the SDK table"]
                        if parts else [])
    out, notes = [], []
    for f, t in zip(fields, parts, strict=True):
        if t.upper() != f.wire.upper() and type_size(t) is not None:
            notes.append(f"{f.cnde}: controller says {t}, table says {f.wire}")
            out.append(Field(f.cnde, t.upper(), f.key))
        else:
            out.append(f)
    return tuple(out), notes


def refused_names(text: str, fields: tuple[Field, ...]) -> set[str]:
    """Field names the controller's refusal mentions."""
    return {f.cnde for f in fields
            if re.search(rf"(?<![A-Za-z0-9_]){re.escape(f.cnde)}"
                         rf"(?![A-Za-z0-9_])", text)}


# ----------------------------------------------------------------- reader
#: Named, but their units have not been compared with the controller's RPC
#: answers on a real arm: the force block and joint torque. They start as
#: DOCUMENTED (shown, labelled, used by no guard) until a person attests
#: them, exactly like an unconfirmed 8083 field. Joints, TCP and program
#: state were compared on the FR20, 3.9.8, 17 Dec 2026: joints within
#: 0.0007 deg and TCP within 0.01 mm of the gateway's 8083 values.
UNPROVEN = frozenset({"ft", "joint_torque", "enabled", "safety_inputs",
                      "collision_state"})

#: The UNPROVEN fields the gateway compares with the controller's own
#: answer. Joint torque only, with GetJointTorques while the arm is still
#: (fws/torque_check.py). Matches are kept as agreement (agrees()) and
#: confirm nothing: the call answers the same number, and what that number
#: measures is the open question (frames.RPC_IS_NOT_PROOF). The force block
#: follows a push on the tool and the E-stop a button, and no comparison
#: the gateway makes stands in for that, so a match reported for the others
#: is not counted at all.
COMPARED = frozenset({"joint_torque"})


class CndeTrust:
    """The trust store for the CNDE source, with the interface of
    fws/trust.FieldTrust. Named fields are trusted from the first frame;
    UNPROVEN ones wait for a person. A comparison that fails is kept and
    shown, and three in a row mark the field contradicted, as for 8083.
    Three that match are agreement with the controller's own call
    (agrees()), which is not trust. Attestations, and what the comparisons
    of a COMPARED field have shown, are kept on disk when a path is given;
    the comparisons are kept for one robot software only."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self._mismatch: dict[str, int] = collections.defaultdict(int)
        self._matches: dict[str, int] = collections.defaultdict(int)
        self._last: dict[str, Any] = {}
        self._attested: dict[str, Any] = {}
        self._software: str | None = None
        if path is not None:
            with contextlib.suppress(OSError, ValueError, TypeError,
                                     AttributeError):
                data = json.loads(path.read_text())
                if isinstance(data, dict):
                    self._attested = dict(data.get("attested") or {})
                    # Absent in a file from before comparisons were kept.
                    kept = data.get("compared") or {}
                    self._software = kept.get("software") or None
                    for key, rec in (kept.get("keys") or {}).items():
                        if key in COMPARED:
                            self._matches[key] = kept_count(
                                rec, AGREED, "matches")
                            self._mismatch[key] = kept_count(
                                rec, "mismatches")

    def _save(self) -> None:
        if self.path is None:
            return
        with contextlib.suppress(OSError):
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "attested": self._attested,
                "compared": {
                    "software": self._software,
                    "keys": {k: {AGREED: self._matches[k],
                                 "mismatches": self._mismatch[k]}
                             for k in sorted(COMPARED)
                             if self._matches[k] or self._mismatch[k]}},
            }, indent=1, sort_keys=True))
            os.replace(tmp, self.path)

    def level(self, _n: Any, key: str) -> str | None:
        if key not in _TRUST_KEYS:
            return None
        if self._mismatch[key] >= MISSES_TO_CONTRADICT:
            return frames.CONTRADICTED
        if key in UNPROVEN:
            if key in self._attested:
                return frames.CONFIRMED
            return frames.DOCUMENTED
        return NAMED

    def agrees(self, _n: Any, key: str) -> bool:
        """Whether the stream's `key` holds what the controller's own call
        answers, by the gateway's comparisons. Not the same as trusted."""
        return (key in COMPARED
                and self._mismatch[key] < MISSES_TO_CONTRADICT
                and self._matches[key] >= MATCHES_TO_CONFIRM)

    def levels(self, _n: Any = None) -> dict[str, str]:
        return {k: self.level(None, k) for k in _TRUST_KEYS}  # type: ignore[misc]

    def trusted(self, n: Any, key: str) -> bool:
        return self.level(n, key) in frames.TRUSTED

    def compare(self, _n: Any, key: str, matched: bool, *,
                informative: bool = True, detail: str = "") -> None:
        if matched and not informative:
            return
        def taken_for() -> tuple[str | None, bool]:
            return self.level(None, key), self.agrees(None, key)

        before = taken_for()
        self._mismatch[key] = 0 if matched else self._mismatch[key] + 1
        if matched and key in COMPARED:
            self._matches[key] += 1
        self._last[key] = {"at": round(time.time(), 1), "matched": matched,
                           "detail": detail}
        # Kept when it changes what the field is taken for, so a restart
        # neither asks the controller again nor shows again what three
        # comparisons contradicted.
        if key in COMPARED and taken_for() != before:
            self._save()

    def attest(self, _n: Any, key: str, who: str, note: str) -> None:
        """A person at the cell saw the value follow the real thing."""
        self._attested[key] = {"by": who, "note": note,
                               "at": round(time.time(), 1)}
        self._mismatch.pop(key, None)
        self._save()

    def forget(self, _n: Any = None, key: str | None = None,
               **_k: Any) -> None:
        if key is None:
            self._mismatch.clear()
            self._matches.clear()
            self._attested.clear()
        else:
            self._mismatch.pop(key, None)
            self._matches.pop(key, None)
            self._attested.pop(key, None)
        self._save()

    def evidence(self, _n: Any = None) -> dict[str, Any]:
        return {"software": self._software, "source": "cnde",
                "keys": dict(self._last), "attested": dict(self._attested),
                "compared": {k: {"matches": self._matches[k],
                                 "mismatches": self._mismatch[k],
                                 "agrees_at": MATCHES_TO_CONFIRM}
                             for k in sorted(COMPARED)},
                "unproven": sorted(UNPROVEN)}

    def set_software(self, _n: Any = None, software: str | None = None,
                     **_k: Any) -> None:
        """Tie what the comparisons have shown to a robot software. Another
        one starts from nothing: a named field keeps its name through an
        update, and its unit need not."""
        if not software:
            return
        if self._software not in (None, software):
            for key in COMPARED:
                self._matches.pop(key, None)
                self._mismatch.pop(key, None)
        if self._software != software:
            self._software = software
            self._save()

    # The 8083 store learns from commands and frames; a named field has
    # nothing to learn from them.
    def observe_command(self, *_a: Any, **_k: Any) -> None:
        return None

    def on_frame(self, *_a: Any, **_k: Any) -> None:
        return None

    def expect(self, *_a: Any, **_k: Any) -> None:
        return None


class CndeTelemetry:
    """Background CNDE reader with the same snapshot interface as
    fws.telemetry.Telemetry, so the gateway can use either.

    When a connection that carried frames ends, the reader says so: a line
    in the log with the reason, `last_loss` in the snapshot, and a second
    line when frames come again, with how long the stream stood still
    (fws/status_loss.py).

    After a connection that had lasted RETRY_S, the next attempt is made at
    once. The reader used to wait RETRY_S first, and on an FR20 that made a
    second of silence into 3.09 s without status (robot software 3.9.8,
    28 Dec 2026, docs/cnde.md). CNDE takes several clients, so there is no
    place to wait for. The attempt made at once is given up when the next
    one is due, and that one comes when it always came, RETRY_S after the
    loss: the attempt at once takes the place of a wait, and status is
    never away for longer than it was before. A connection that ends young
    is waited for as before, so a feed that keeps ending is not asked for
    in a loop."""

    source = "cnde"

    def __init__(self, ip: str = "192.168.57.2", port: int = PORT, *,
                 period_ms: int = 100, fresh_s: float = 0.5,
                 fields: tuple[Field, ...] = DEFAULT_FIELDS,
                 connect_timeout_s: float = 2.0,
                 trust_path: Path | None = None):
        self.ip, self.port = ip, port
        self.period_ms = period_ms
        self.fresh_s = fresh_s
        self.connect_timeout_s = connect_timeout_s
        self.wanted = fields
        self.trust = CndeTrust(trust_path)
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {
            "source": "cnde", "connected": False, "frames": 0,
            "bad_checksum": 0, "bad_frames": 0, "joints": None, "tcp": None,
            "joint_torque": None, "joint_torque_unconfirmed": None,
            "ft": None, "ft_unconfirmed": None,
            "not_finite": [], "not_finite_frames": 0,
            "program_state": None, "raw_program_state": None, "ts": None,
            "fields": None,
            "refused_fields": [], "type_notes": [], "error": None,
            "last_loss": None}
        self._raw: collections.deque[tuple[float, bytes]] = collections.deque(
            maxlen=64)
        self._arrivals: collections.deque[float] = collections.deque(maxlen=50)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None
        #: What became of the connection before. The reader's thread only.
        self._losses = FeedLoss("CNDE", log)
        #: Set once a configuration has been accepted at least once. Until
        #: then a failure may mean "this controller has no CNDE".
        self.ever_configured = False
        self.attempts = 0
        #: Connections refused outright (nothing listening on the port).
        self.refused = 0
        #: Seconds between tries until a configuration has been accepted.
        #: Quick, so that `auto` can tell a closed port from a slow one in
        #: well under a second; `auto` slows it once the 8083 frame stands
        #: in.
        self.retry_s = 0.25
        #: How many status connections this reader has made: it goes up
        #: when a configuration has been accepted on a new connection. A
        #: controller that restarts cannot keep one, so the same number
        #: later is the same controller run (fws/global_speed.py).
        self.links = 0

    # -- lifecycle -------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="cnde-reader")
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        sock = self._sock
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.sendall(pack(T_STOP))
            with contextlib.suppress(OSError):
                sock.close()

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
        read at once, as in the 8083 reader."""
        with self._lock:
            if not self._state.get("connected"):
                return None
            return (self.source, self.links)

    def wait_fresh(self, timeout_s: float = 0.4) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        while True:
            s = self.snapshot()
            if s["fresh"] or time.monotonic() >= deadline:
                return s
            time.sleep(0.02)

    def raw_frames(self, n: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._raw)[-n:]
        return [{"ts": ts, "len": len(b), "hex": b.hex()} for ts, b in items]

    def _set(self, **kw: Any) -> None:
        with self._lock:
            self._state.update(kw)

    # -- protocol ----------------------------------------------------------
    def _await_message(self, sock: socket.socket, split: Splitter,
                       timeout_s: float, first: list,
                       give_up_at: float | None = None) -> tuple[int, str]:
        """Wait for the controller's message reply. Data frames that arrive
        first are kept in `first` for the reader. Not past `give_up_at`."""
        deadline = time.monotonic() + timeout_s
        if give_up_at is not None:
            deadline = min(deadline, give_up_at)
        while time.monotonic() < deadline:
            sock.settimeout(max(0.05, deadline - time.monotonic()))
            try:
                chunk = sock.recv(MAX_PKG)
            except TimeoutError:
                break
            if not chunk:
                raise ConnectionError("controller closed the CNDE connection")
            for _c, ftype, data in split.feed(chunk):
                if ftype == T_MESSAGE:
                    return parse_message(data)
                if ftype == T_DATA:
                    first.append(data)
        raise TimeoutError("no reply from the controller")

    def configure(self, sock: socket.socket, split: Splitter,
                  give_up_at: float | None = None
                  ) -> tuple[Decoder, list[bytes]]:
        """Send the output config, dropping fields the controller refuses
        (newer names on an older release), then start. Returns the decoder
        for the accepted fields and any data frames already received. With
        `give_up_at` (time.monotonic()) no reply is waited for past it."""
        fields = self.wanted
        refused: list[str] = []
        early: list[bytes] = []
        count = 0
        for _ in range(3):
            sock.sendall(pack(T_OUTPUT_CONFIG,
                              config_payload(self.period_ms, fields), count))
            count += 1
            kind, text = self._await_message(sock, split, 3.0, early,
                                             give_up_at)
            if kind == MSG_SUCCESS:
                fields, notes = reconcile(fields, text)
                decoder = Decoder(fields)
                sock.sendall(pack(T_START, b"", count))
                kind, text = self._await_message(sock, split, 3.0, early,
                                                 give_up_at)
                if kind != MSG_SUCCESS:
                    raise CndeRefused(kind, text)
                self._set(fields=[f.cnde for f in fields],
                          refused_fields=refused, type_notes=notes,
                          period_ms=self.period_ms)
                return decoder, early
            named = refused_names(text, fields)
            core = {f.cnde for f in CORE}
            if not named:
                # The refusal names nothing we can drop. One retry with the
                # core set; after that it is a real refusal.
                if fields == CORE or not set(f.cnde for f in fields) - core:
                    raise CndeRefused(kind, text)
                refused += [f.cnde for f in fields if f.cnde not in core]
                fields = tuple(f for f in fields if f.cnde in core)
                continue
            refused += sorted(named)
            fields = tuple(f for f in fields if f.cnde not in named)
            if not fields:
                raise CndeRefused(kind, text)
        raise CndeRefused(3, "the controller kept refusing the field list")

    # -- reader ------------------------------------------------------------
    def _run(self) -> None:
        #: While an attempt is made at once: when the next one is due,
        #: which is when the reader would have made its first before.
        due: float | None = None
        while not self._stop.is_set():
            sock = None
            #: When this connection's configuration was accepted.
            up_at: float | None = None
            try:
                self.attempts += 1
                timeout = self.connect_timeout_s
                if due is not None:
                    timeout = max(0.05, min(timeout, due - time.monotonic()))
                sock = socket.create_connection(
                    (self.ip, self.port), timeout=timeout)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self._sock = sock
                split = Splitter()
                decoder, early = self.configure(sock, split, due)
                self.ever_configured = True
                with self._lock:
                    self.links += 1
                    self._state.update(connected=True, error=None)
                up_at = time.monotonic()
                self._losses.up(self.links)
                for data in early:
                    self._on_data(decoder, data)
                # Ten periods of silence is a dead feed.
                quiet_s = max(1.0, 10 * self.period_ms / 1000.0)
                sock.settimeout(quiet_s)
                while not self._stop.is_set():
                    try:
                        chunk = sock.recv(MAX_PKG)
                    except TimeoutError:
                        raise ConnectionError(
                            f"no data for {quiet_s:g} s") from None
                    if not chunk:
                        raise ConnectionError(
                            "controller closed the CNDE connection")
                    for _c, ftype, data in split.feed(chunk):
                        if ftype == T_DATA:
                            self._on_data(decoder, data)
                    if split.bad:
                        with self._lock:
                            self._state["bad_frames"] += split.bad
                        split.bad = 0
            except Exception as e:
                if isinstance(e, ConnectionRefusedError):
                    self.refused += 1
                self._set(connected=False, error=f"{type(e).__name__}: {e}")
                if up_at is not None and not self._stop.is_set():
                    loss = self._losses.ended(str(e) or type(e).__name__)
                    if loss is not None:
                        self._set(last_loss=loss)
            finally:
                self._sock = None
                if sock is not None:
                    with contextlib.suppress(OSError):
                        sock.close()
            now = time.monotonic()
            if up_at is not None and now - up_at >= RETRY_S:
                # A connection that had lasted: the next attempt at once.
                wait, due = 0.0, now + RETRY_S
            elif due is not None:
                # The attempt made at once is over without a connection
                # that lasted: the next one when it always came.
                wait, due = max(0.0, due - now), None
            elif self.ever_configured:
                wait = RETRY_S
            else:
                # Until a configuration has been accepted once.
                wait = self.retry_s
            if self._stop.wait(wait):
                return

    def _on_data(self, decoder: Decoder, data: bytes) -> None:
        now = time.time()
        with self._lock:
            self._raw.append((now, bytes(data)))
        vals = decoder.decode(data)
        if vals is None:
            with self._lock:
                self._state["bad_frames"] += 1
                self._state["error"] = (
                    f"a {len(data)}-byte data frame for a {decoder.size}-byte "
                    f"configuration was dropped")
            return
        levels = self.trust.levels()

        def ok(key: str) -> bool:
            return levels.get(key) in frames.TRUSTED

        # A reading with a NaN or an infinity in it is not handed on (see
        # fws/finite.py); one that would have been shown is named.
        held = Withheld()
        status: dict[str, Any] = {}
        for k, name in _STATUS_NAMED:
            v = vals.get(k)
            # Most of these are whole numbers, which are always finite.
            status[k] = v if type(v) is int else held.take(name, v)
        for name, hi, lo in (("digital_out", "do_high", "do_low"),
                             ("digital_in", "di_high", "di_low")):
            status[name] = ((vals[hi] << 8) | vals[lo]
                            if hi in vals and lo in vals else None)
        status["error_code"] = (1 if (vals.get("main_errcode") or 0) else 0)
        joints = held.take("joints", vals.get("joints"), shown=ok("joints"))
        tcp = held.take("tcp", vals.get("tcp"), shown=ok("tcp"))
        ft = held.take("ft", vals.get("ft"), shown=(
            ok("ft") or levels.get("ft") == frames.DOCUMENTED))
        torque = held.take("joint_torque", vals.get("joint_torque"), shown=(
            ok("joint_torque")
            or levels.get("joint_torque") == frames.DOCUMENTED))
        dynamics = {k: held.take(name, vals.get(k))
                    for k, name in _DYNAMICS_NAMED}
        back = self._losses.frame()
        with self._lock:
            if back is not None:
                self._state["last_loss"] = back
            self._arrivals.append(now)
            span = now - self._arrivals[0]
            self._state.update(
                connected=True, error=None,
                frames=self._state["frames"] + 1,
                frame_hz=(round((len(self._arrivals) - 1) / span, 1)
                          if span > 0 else None),
                program_state=(vals.get("program_state")
                               if ok("program_state") else None),
                # As read, for the checks that only ever skip on it (the
                # cross-check, /robot/state during runs), as 8083 does.
                raw_program_state=vals.get("program_state"),
                joints=([round(j, 4) for j in joints]
                        if joints and ok("joints") else None),
                tcp=[round(t, 3) for t in tcp] if tcp and ok("tcp") else None,
                raw_joints=[round(j, 4) for j in joints] if joints else None,
                raw_tcp=[round(t, 3) for t in tcp] if tcp else None,
                joint_torque=([round(t, 5) for t in torque]
                              if torque and ok("joint_torque") else None),
                # Shown under its own name until confirmed, as the force
                # block is below. Nothing that decides or records reads it.
                joint_torque_unconfirmed=(
                    [round(t, 5) for t in torque]
                    if torque and not ok("joint_torque")
                    and levels.get("joint_torque") == frames.DOCUMENTED
                    else None),
                ft=[round(v, 4) for v in ft] if ft and ok("ft") else None,
                # Shown under its own name until attested, as 8083 does for
                # a force block nobody has confirmed. No guard reads it.
                ft_unconfirmed=([round(v, 4) for v in ft]
                                if ft and not ok("ft")
                                and levels.get("ft") == frames.DOCUMENTED
                                else None),
                loaded_program_truncated=vals.get("program_file"),
                program_file=vals.get("program_file"),
                program_file_cut=bool(vals.get("program_file_cut")),
                status=status,
                # Measured values no guard reads; None where this release
                # did not accept the name.
                dynamics={k: (None if v is None
                              else [round(x, 4) for x in v])
                          for k, v in dynamics.items()},
                trust=levels,
                frame_len=None,
                layout="cnde",
                unverified_fields=sorted(k for k in ("joints", "tcp",
                                                     "joint_torque", "ft")
                                         if not ok(k)),
                # As fws/telemetry.py: what this frame withheld, and how
                # many frames so far withheld something.
                not_finite=sorted(held.names),
                not_finite_frames=(self._state["not_finite_frames"]
                                   + (1 if held.names else 0)),
                # 8083 cuts the program name at 20 bytes; CNDE's field is
                # 256, but 3.9.8 was seen filling only 20 (FR20, 17 Dec).
                ts=now)


def probe(ip: str, port: int = PORT, timeout_s: float = 2.0) -> dict[str, Any]:
    """One-shot check for tools and the auto mode: connect, configure the
    core fields, read one data frame, stop. Reads only."""
    t = CndeTelemetry(ip, port, fields=CORE, connect_timeout_s=timeout_s)
    out: dict[str, Any] = {"ip": ip, "port": port, "available": False}
    try:
        with socket.create_connection((ip, port), timeout=timeout_s) as s:
            split = Splitter()
            decoder, early = t.configure(s, split)
            data = early[0] if early else None
            deadline = time.monotonic() + timeout_s
            while data is None and time.monotonic() < deadline:
                s.settimeout(max(0.05, deadline - time.monotonic()))
                chunk = s.recv(MAX_PKG)
                if not chunk:
                    break
                for _c, ftype, d in split.feed(chunk):
                    if ftype == T_DATA:
                        data = d
                        break
            with contextlib.suppress(OSError):
                s.sendall(pack(T_STOP))
            out.update(available=data is not None,
                       fields=t.snapshot().get("fields"),
                       sample=decoder.decode(data) if data else None)
    except CndeRefused as e:
        out["error"] = f"refused: {e}"
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


class AutoTelemetry:
    """CNDE when the controller offers it, the 8083 frame until then.

    CNDE is asked first, alone, for `decide_s`. Once a configuration has
    been accepted CNDE is the source for the life of the process,
    reconnecting like any reader: a controller that offered CNDE once and
    then stops is a fault to show, not a reason to switch to a second
    channel mid-run.

    While no configuration has been accepted the 8083 reader stands in. It
    is started when the port is closed (two refusals) or when `decide_s`
    has passed, so that status is there whatever the controller offers.
    CNDE keeps being asked, every `ask_again_s`: a controller that was not
    reachable, was still starting or has had its robot software upgraded
    since is found that way. When it accepts and its first frame is fresh,
    CNDE becomes the source and the 8083 connection is closed, which frees
    the one client 8083 serves. That is the only switch there is, and it
    goes one way.

    Until 0.1.0a22 the choice was made once, `decide_s` after the start,
    for the life of the process, whether the controller had answered or
    not. A gateway that started before its controller was reachable stayed
    on the 8083 frame, about 10 Hz where the controller offers 125, until
    it was restarted (an FR20 cell whose computer and controller had both
    restarted, 24 Dec 2026), and its health said the controller does not
    offer CNDE.

    Everything else is delegated to whichever reader is active."""

    #: Seconds CNDE is asked alone at the start, and seconds between tries
    #: once the 8083 frame stands in.
    DECIDE_S = 6.0
    ASK_AGAIN_S = 5.0

    def __init__(self, cnde_reader: CndeTelemetry, fallback_factory,
                 decide_s: float | None = None,
                 ask_again_s: float | None = None):
        self._cnde = cnde_reader
        self._fallback_factory = fallback_factory
        self._active: Any = cnde_reader
        #: The 8083 reader while it stands in, else None.
        self._standin: Any = None
        self.decide_s = self.DECIDE_S if decide_s is None else decide_s
        self.ask_again_s = (self.ASK_AGAIN_S if ask_again_s is None
                            else ask_again_s)
        #: None while CNDE is asked alone, then "8083" (it stands in, and
        #: CNDE is asked again) or "cnde" (for good).
        self.decision: str | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    @property
    def source(self) -> str:
        return getattr(self._active, "source", "8083")

    def start(self) -> None:
        self._cnde.start()
        threading.Thread(target=self._decide, daemon=True,
                         name="telemetry-auto").start()

    def _decide(self) -> None:
        deadline = time.monotonic() + self.decide_s
        while time.monotonic() < deadline and not self._stop.is_set():
            if self._cnde.ever_configured:
                self.decision = "cnde"
                return
            # A closed port is an answer for now: no need to wait out the
            # window before status is read from 8083.
            if self._cnde.refused >= 2:
                break
            time.sleep(0.05)
        if self._cnde.ever_configured:
            self.decision = "cnde"
            return
        if self._stop.is_set():
            return
        standin = self._fallback_factory()
        with self._lock:
            if self._stop.is_set():
                return
            self._cnde.retry_s = self.ask_again_s
            standin.start()
            self._standin = standin
            self._active = standin
            self.decision = "8083"
        while not self._stop.wait(0.05):
            # Fresh, not only accepted: status has no hole at the switch.
            if (self._cnde.ever_configured
                    and self._cnde.snapshot()["fresh"]):
                with self._lock:
                    if self._stop.is_set():
                        return
                    self._active = self._cnde
                    self._standin = None
                    self.decision = "cnde"
                standin.close()
                return

    def close(self) -> None:
        with self._lock:
            self._stop.set()
            standin = self._standin
        self._cnde.close()
        if standin is not None:
            standin.close()

    def _note(self) -> str | None:
        """Why CNDE is not the source, in words, while 8083 stands in."""
        if self._standin is None or self.decision != "8083":
            return None
        last = self._cnde.snapshot().get("error")
        return (
            "The 8083 frame stands in: the controller has not accepted a "
            f"CNDE configuration on port {self._cnde.port}"
            + (f" (last try: {last})" if last else "")
            + f". It is asked again every {self.ask_again_s:g} s, and CNDE "
            "becomes the source when it accepts.")

    def snapshot(self) -> dict[str, Any]:
        active = self._active
        s = active.snapshot()
        s["source"] = getattr(active, "source", "8083")
        s["source_decision"] = self.decision or "deciding"
        s["source_note"] = self._note()
        return s

    def link(self) -> tuple[str, int] | None:
        """The status connection the gateway has now, both parts from the
        reader that is the source at this instant. Asked for one after the
        other, across the switch, the source could be the stand-in's and
        the number CNDE's: both count from 1, so that pair can be a
        connection that has ended."""
        return self._active.link()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._active, name)
