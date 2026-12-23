"""The 8083 frame length differs between firmwares (433 on the FR5's v3.8.5.1,
429 on the FR20's v3.8.1.1). The reader must take the length from the frame and
never report a field whose offset was not checked on that firmware."""
import struct

from fws.telemetry import FRAME_OVERHEAD, JOINTS_OFF, Telemetry


def _frame(total: int) -> bytes:
    declared = total - FRAME_OVERHEAD
    f = bytearray(total)
    f[0:2] = b"\x5a\x5a"
    struct.pack_into("<H", f, 3, declared)
    struct.pack_into("<6d", f, JOINTS_OFF, 1, 2, 3, 4, 5, 6)
    struct.pack_into("<H", f, 5 + declared, sum(f[:5 + declared]) & 0xFFFF)
    return bytes(f)


def test_fr5_layout_reports_every_field():
    """Every field of the 433-byte frame was compared with the controller's
    own calls on site. For joint torque that shows where the number comes
    from and not what it measures, so it is handed on labelled
    (docs/joint-torque.md)."""
    t = Telemetry()
    t._parse(_frame(433))
    s = t.snapshot()
    assert s["joints"] == [1, 2, 3, 4, 5, 6]
    assert s["ft"] is not None
    assert s["joint_torque"] is None
    assert s["joint_torque_unconfirmed"] is not None
    assert s["unverified_fields"] == ["joint_torque"]


def test_fr20_layout_reports_positions_but_not_unchecked_fields():
    t = Telemetry()
    t._parse(_frame(429))
    s = t.snapshot()
    assert s["frame_len"] == 429 and s["joints"] == [1, 2, 3, 4, 5, 6]
    assert s["joint_torque"] is None and s["ft"] is None
    assert s["unverified_fields"] == ["ft", "joint_torque"]


def test_unknown_layout_reports_nothing():
    t = Telemetry()
    t._parse(_frame(500))
    s = t.snapshot()
    assert s["joints"] is None and s["unknown_layout"] == 1
    assert "unknown telemetry layout" in s["error"]
