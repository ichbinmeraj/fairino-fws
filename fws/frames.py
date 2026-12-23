"""Layouts of the 8083 status frame, one per total frame length.

The field order comes from the vendor's "Robot 8083 Port Status Feedback User
Manual" (V3.9.0). A frame is

    0x5A5A | count u8 | data length u16 | data ... | checksum u16

and the data is the fields of SPEC, in order, packed, little-endian. Older
firmware sends a shorter frame that simply ends earlier in the same list:

    433 bytes (v3.8.5.1, the FR5)   ends after smart_tool_state
    429 bytes (v3.8.1.1, the FR20)  ends after welding_state
    657 bytes (the V3.9.0 manual)   the whole list

Offsets are never typed by hand. They are computed from SPEC, and a layout
whose fields do not add up to its declared length is refused at import.

A manual is not a measurement, so every field carries a trust level:

    checked       compared with the controller's own RPC answers on that
                  firmware, on site
    documented    position taken from the manual, not checked on that firmware
    contradicted  compared on that firmware and found NOT to match

fws/trust.py raises or lowers these at run time from evidence. Nothing that
guards motion may use a field that is only documented.

Joint torque is the one field for which the RPC is no yardstick
(RPC_IS_NOT_PROOF below): compared on site or not, it starts as documented.

To add a firmware: add one Layout to LAYOUTS. If it is the same field list cut
at a different place, that is one line.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any

HEADER = b"\x5a\x5a"
DATA_OFF = 5             # header 2 + count 1 + data length 2
# Total frame = 5 header bytes + declared data length + 2 checksum bytes.
FRAME_OVERHEAD = 7

CHECKED = "checked"
CONFIRMED = "confirmed"      # set at run time only, by fws/trust.py
DOCUMENTED = "documented"
CONTRADICTED = "contradicted"
# Not a level of this module: fields of the CNDE status channel
# (fws/cnde.py), asked for by name and accepted by name by the controller.
NAMED = "named"
TRUSTED = (CHECKED, CONFIRMED, NAMED)

#: Keys for which agreeing with the controller's own RPC answer is not
#: enough to be trusted. GetJointTorques answers the number the status data
#: carries, and on the one arm where that number was compared with the
#: arm's own weight (an FR20, robot software 3.9.8) it was not the torque
#: at the joint in N·m: one unit of it was about 140 N·m on joints 2, 3
#: and 4 (docs/joint-torque.md). So neither a comparison on site nor the
#: gateway's own makes the reading trusted. That shows where the number
#: comes from. What it measures is for a person who compared it with a
#: known torque to say (POST /api/v1/telemetry/trust/joint_torque/attest).
RPC_IS_NOT_PROOF = frozenset({"joint_torque"})

# (name, struct format). Order is the wire order.
SPEC: tuple[tuple[str, str], ...] = (
    ("program_state", "B"),       # 1 stopped, 2 running, 3 paused, 4 drag
    ("error_code", "B"),
    ("robot_mode", "B"),          # 0 automatic, 1 manual, 2 drag
    ("joints", "6d"),             # degrees
    ("tcp", "6d"),                # mm, degrees
    ("tool_num", "i"),
    ("joint_torque", "6d"),
    ("program_name", "20s"),
    ("prog_total_line", "B"),
    ("prog_cur_line", "B"),
    ("do_high", "B"),             # control box DO 15..8
    ("do_low", "B"),              # control box DO 7..0
    ("tool_do", "B"),             # bits 0..1
    ("di_high", "B"),             # control box DI 15..8
    ("di_low", "B"),              # control box DI 7..0
    ("tool_di", "B"),             # bits 0..1
    ("ft", "6d"),                 # N, N·m
    ("ft_active", "B"),
    ("estop", "B"),               # 1 = the physical E-stop is active
    ("motion_done", "i"),         # 1 = in position
    ("gripper_motion_done", "B"),
    ("servo_id", "B"),
    ("servo_errcode", "i"),
    ("servo_state", "i"),
    ("servo_pos", "d"),
    ("servo_speed", "f"),
    ("servo_torque", "f"),
    ("exaxis_out_slimit_error", "B"),
    ("exaxis_status", "116s"),
    ("exaxis_active", "B"),
    ("exaxis_motion_status", "B"),
    ("analog_in", "2H"),          # control box AI, 0..4095
    ("tool_analog_in", "H"),
    ("analog_out", "2H"),         # control box AO, 0..4095
    ("tool_analog_out", "H"),
    ("gripper_fault_id", "B"),
    ("gripper_fault", "H"),
    ("gripper_active", "H"),
    ("gripper_position", "B"),
    ("gripper_speed", "b"),
    ("gripper_current", "b"),
    ("gripper_temp", "i"),
    ("gripper_voltage", "i"),
    ("gripper_rot_num", "f"),
    ("gripper_rot_speed", "B"),
    ("gripper_rot_torque", "B"),
    ("main_errcode", "i"),
    ("sub_errcode", "i"),
    ("welding_state", "2B"),
    ("smart_tool_state", "i"),
    ("tool_coord", "6d"),
    ("wobj_coord", "6d"),
    ("ex_tool_coord", "6d"),
    ("ex_axis_coord", "6d"),
    ("load", "d"),
    ("load_cog", "3d"),
)

# Trust is tracked per key, and one key may cover several wire fields that
# can only be right or wrong together.
TRUST_KEY: dict[str, str] = {
    "do_high": "digital_out", "do_low": "digital_out",
    "di_high": "digital_in", "di_low": "digital_in",
    "main_errcode": "error_codes", "sub_errcode": "error_codes",
}


def trust_key(field_name: str) -> str:
    return TRUST_KEY.get(field_name, field_name)


@dataclass(frozen=True)
class FieldAt:
    name: str
    offset: int          # from the start of the frame
    fmt: str             # struct format, without byte order
    size: int

    def read(self, frame: bytes) -> Any:
        v = struct.unpack_from("<" + self.fmt, frame, self.offset)
        if self.fmt.endswith("s"):
            return v[0]
        return v[0] if len(v) == 1 else list(v)


@dataclass(frozen=True)
class Layout:
    total_len: int
    label: str                       # the firmware it was seen on
    last_field: str
    checked: frozenset[str] = frozenset()
    contradicted: frozenset[str] = frozenset()
    note: str = ""
    fields: dict[str, FieldAt] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        names = [n for n, _ in SPEC]
        if self.last_field not in names:
            raise ValueError(f"unknown field {self.last_field!r}")
        off = DATA_OFF
        fields: dict[str, FieldAt] = {}
        for name, fmt in SPEC:
            size = struct.calcsize("<" + fmt)
            fields[name] = FieldAt(name, off, fmt, size)
            off += size
            if name == self.last_field:
                break
        if off + 2 != self.total_len:
            raise ValueError(
                f"layout {self.label!r}: fields end at byte {off}, so the "
                f"frame would be {off + 2} bytes, not {self.total_len}")
        unknown = (self.checked | self.contradicted) - {
            trust_key(n) for n in fields}
        if unknown:
            raise ValueError(f"layout {self.label!r}: {sorted(unknown)} are "
                             f"not trust keys of this layout")
        object.__setattr__(self, "fields", fields)

    def has(self, name: str) -> bool:
        return name in self.fields

    def read(self, frame: bytes, name: str) -> Any:
        """The field's value, or None when this layout does not carry it."""
        f = self.fields.get(name)
        return None if f is None else f.read(frame)

    def base_trust(self, key: str) -> str:
        """The trust a key starts with, before any run-time evidence."""
        if key in self.contradicted:
            return CONTRADICTED
        if key in self.checked:
            # Compared with the RPC on site. For most fields that settles
            # what the bytes are; for RPC_IS_NOT_PROOF only where they
            # come from.
            return DOCUMENTED if key in RPC_IS_NOT_PROOF else CHECKED
        return DOCUMENTED

    def trust_keys(self) -> list[str]:
        seen: list[str] = []
        for name in self.fields:
            k = trust_key(name)
            if k not in seen:
                seen.append(k)
        return seen

    def describe(self) -> list[dict[str, Any]]:
        return [{"field": f.name, "offset": f.offset, "format": f.fmt,
                 "size": f.size, "trust_key": trust_key(f.name)}
                for f in self.fields.values()]


LAYOUTS: dict[int, Layout] = {
    lay.total_len: lay for lay in (
        Layout(433, "v3.8.5.1", "smart_tool_state",
               checked=frozenset({"joints", "tcp", "joint_torque",
                                  "program_name", "program_state", "ft"}),
               note="FR5. Positions, torque, program and force were compared "
                    "with the Get* RPCs on site. For joint torque that shows "
                    "that the frame holds the controller's own number, not "
                    "what the number measures, so it is handed on labelled "
                    "and nothing relies on it (docs/joint-torque.md)."),
        Layout(429, "v3.8.1.1", "welding_state",
               checked=frozenset({"joints", "tcp", "program_name",
                                  "program_state"}),
               contradicted=frozenset({"joint_torque"}),
               note="FR20. Joints, TCP and program matched the RPCs. Joint "
                    "torque did not match GetJointTorques, and no force "
                    "sensor was fitted to compare. That the missing 4 bytes "
                    "are the trailing smart_tool_state is a working guess: "
                    "every field after program_name is documented only."),
        Layout(657, "V3.9.0 manual", "load_cog",
               note="The full list from the vendor manual. Not seen on site, "
                    "so nothing is checked and nothing is used for guards "
                    "until run-time evidence confirms it."),
    )
}

MIN_FRAME_LEN = 64
MAX_FRAME_LEN = 4096


def known_lengths() -> list[int]:
    """Total frame lengths that have a layout."""
    return sorted(LAYOUTS)


def layout_for(total_len: int) -> Layout | None:
    return LAYOUTS.get(total_len)


def base_trust(total_len: int) -> dict[str, str]:
    """Per-key trust for a frame length, before run-time evidence. Empty when
    the length has no layout."""
    lay = LAYOUTS.get(total_len)
    return {} if lay is None else {k: lay.base_trust(k)
                                   for k in lay.trust_keys()}


def checksum_ok(frame: bytes) -> bool:
    declared = struct.unpack_from("<H", frame, 3)[0]
    chk: int = struct.unpack_from("<H", frame, DATA_OFF + declared)[0]
    return chk == sum(frame[:DATA_OFF + declared]) & 0xFFFF
