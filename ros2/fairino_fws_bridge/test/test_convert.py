import math

import pytest
from fairino_fws_bridge import convert
from fairino_fws_bridge.convert import (
    ERROR,
    OK,
    STALE,
    WARN,
    BridgeConfig,
    build_diagnostics,
    convert_state,
)

CFG = BridgeConfig()
NOW = 1000.0


def state(**over):
    """A /ws/state message as the FWS simulator sends it (trimmed)."""
    m = {
        "source": "8083", "connected": True, "frames": 84, "bad_checksum": 0,
        "joints": [0.0, -90.0, 90.0, -90.0, -90.0, 180.0],
        "tcp": [495.0, 0.0, -273.0, -90.0, -90.0, 0.0],
        "joint_torque": [-0.021, -0.529, -0.213, -0.0298, -0.0013, -0.007],
        "ft": [1.0, 2.0, 3.0, 0.1, 0.2, 0.3], "ft_unconfirmed": None,
        "force": [1.0, 2.0, 3.0, 0.1, 0.2, 0.3],
        "program_state": 1, "frame_len": 433, "layout": "v3.8.5.1",
        "frame_hz": 10.0, "dropped_frames": 0, "fresh": True,
        "error_main": 0, "error_sub": 0, "limits": None,
        "ts": 1797959245.53, "age_s": 0.02,
    }
    m.update(over)
    return m


# --- units -----------------------------------------------------------------

def test_joints_go_out_in_radians_with_the_urdf_names():
    out = convert_state(state(), CFG, NOW)
    assert out.joints.names == ("j1", "j2", "j3", "j4", "j5", "j6")
    assert out.joints.positions_rad == pytest.approx(
        [0, -math.pi / 2, math.pi / 2, -math.pi / 2, -math.pi / 2, math.pi])
    assert out.joints.efforts_nm == pytest.approx(
        [-0.021, -0.529, -0.213, -0.0298, -0.0013, -0.007])


def test_pose_goes_out_in_metres_from_the_base_frame():
    out = convert_state(state(), CFG, NOW)
    assert out.pose.position_m == pytest.approx((0.495, 0.0, -0.273))
    assert out.pose.frame_id == "base_link"
    assert out.pose.child_frame_id == "fws_tcp"
    assert math.fsum(v * v for v in out.pose.orientation_xyzw) == \
        pytest.approx(1.0)


def test_frame_prefix_applies_to_every_frame():
    out = convert_state(state(), BridgeConfig(frame_prefix="fr20/"), NOW)
    assert out.pose.frame_id == "fr20/base_link"
    assert out.pose.child_frame_id == "fr20/fws_tcp"
    assert out.wrench.frame_id == "fr20/fws_tcp"


def _quat_to_matrix(q):
    x, y, z, w = q
    return [
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ]


@pytest.mark.parametrize("rpy", [
    (0, 0, 0), (90, 0, 0), (0, 90, 0), (0, 0, 90), (-90, -90, 0),
    (10, 20, 30), (179, -45, -120), (-33.3, 89.9, 12.5),
])
def test_quaternion_is_the_rotation_fws_itself_uses(rpy):
    """FWS's own matrix for rx, ry, rz (R = Rz.Ry.Rx), the convention it
    checks against a controller's forward kinematics."""
    setup_math = pytest.importorskip("fws.setup_math")
    want = setup_math.rot_from_euler(*rpy)
    got = _quat_to_matrix(convert.quaternion_from_rpy_deg(*rpy))
    for r in range(3):
        assert got[r] == pytest.approx(want[r], abs=1e-9)


def test_quaternion_known_values():
    # 90 degrees about Z: x axis goes to y.
    assert convert.quaternion_from_rpy_deg(0, 0, 90) == pytest.approx(
        (0, 0, math.sqrt(0.5), math.sqrt(0.5)))
    assert convert.quaternion_from_rpy_deg(180, 0, 0) == pytest.approx(
        (1, 0, 0, 0), abs=1e-12)


# --- trust: nothing invented ----------------------------------------------

def test_wrench_only_when_fws_trusts_the_force():
    out = convert_state(state(), CFG, NOW)
    assert out.wrench.force_n == (1.0, 2.0, 3.0)
    assert out.wrench.torque_nm == (0.1, 0.2, 0.3)


def test_no_wrench_when_force_is_not_trusted():
    """On a layout where the force block is unconfirmed FWS sends force
    null and the raw bytes under ft_unconfirmed. Those are never used."""
    m = state(force=None, ft=None, ft_unconfirmed=[9, 9, 9, 9, 9, 9])
    out = convert_state(m, CFG, NOW)
    assert out.wrench is None
    assert out.joints is not None and out.pose is not None
    assert "force not trusted on this firmware" in out.notes


def test_untrusted_joints_or_pose_are_left_out_not_zeroed():
    out = convert_state(state(joints=None, tcp=None), CFG, NOW)
    assert out.joints is None and out.pose is None
    assert out.wrench is not None


def test_untrusted_torque_leaves_effort_empty():
    out = convert_state(state(joint_torque=None), CFG, NOW)
    assert out.joints.efforts_nm == ()


@pytest.mark.parametrize("bad", [
    [1, 2, 3], "nope", [1, 2, 3, 4, 5, float("nan")],
    [1, 2, 3, 4, 5, None],
])
def test_malformed_values_are_not_published(bad):
    out = convert_state(state(joints=bad), CFG, NOW)
    assert out.joints is None


# --- stale is unknown ------------------------------------------------------

@pytest.mark.parametrize("over,why", [
    ({"connected": False}, "no link"),
    ({"ts": None, "age_s": None}, "no frame"),
    ({"age_s": 0.8}, "0.80 s old"),
    ({"fresh": False}, "not fresh"),
])
def test_stale_state_publishes_nothing(over, why):
    out = convert_state(state(**over), CFG, NOW)
    assert not out.fresh
    assert out.joints is None and out.pose is None and out.wrench is None
    assert why in out.reason


def test_stamp_is_receive_time_minus_the_frames_age():
    out = convert_state(state(age_s=0.03), CFG, NOW)
    assert out.joints.stamp_s == pytest.approx(NOW - 0.03)
    assert out.pose.stamp_s == out.joints.stamp_s == out.wrench.stamp_s


def test_stamp_can_be_the_gateways_own_clock():
    out = convert_state(state(), BridgeConfig(stamp="frame"), NOW)
    assert out.joints.stamp_s == pytest.approx(1797959245.53)


# --- the URDF --------------------------------------------------------------

URDF = """<?xml version="1.0"?>
<robot name="fr20">
  <link name="base_link"/>
  {joints}
  <joint name="flange" type="fixed"><parent link="a"/><child link="b"/></joint>
</robot>"""


def _urdf(names):
    return URDF.format(joints="\n".join(
        f'<joint name="{n}" type="revolute"/>' for n in names))


def test_joint_names_come_from_the_urdf_without_the_fixed_flange():
    names = ("a1", "a2", "a3", "a4", "a5", "a6")
    assert convert.joint_names_from_urdf(_urdf(names)) == names
    assert convert.robot_name_from_urdf(_urdf(names)) == "fr20"


@pytest.mark.parametrize("text", ["", "<robot", _urdf(("a", "b"))])
def test_a_urdf_that_does_not_fit_falls_back_to_j1_j6(text):
    assert convert.joint_names_from_urdf(text) == convert.DEFAULT_JOINT_NAMES


# --- diagnostics -----------------------------------------------------------

def diag(msg, rx=NOW, errors=None, now=NOW, sock=""):
    out = build_diagnostics(msg, rx, errors, CFG, now, sock)
    return {s.name: s for s in out}


def test_diagnostics_ok():
    d = diag(state())
    assert [d[n].level for n in ("fws: telemetry", "fws: fault",
                                 "fws: force")] == [OK, OK, OK]
    assert ("layout", "v3.8.5.1") in d["fws: telemetry"].values


def test_fault_is_an_error_with_fws_description():
    errors = {"fault": {"main": 1, "sub": 117, "description": "Joint limit",
                        "resettable": True, "what_to_do": "Jog back"},
              "caveat": "documented for 3.9.2"}
    d = diag(state(error_main=1, error_sub=117), errors=errors)
    f = d["fws: fault"]
    assert f.level == ERROR
    assert f.message == "fault 1/117: Joint limit"
    assert ("what_to_do", "Jog back") in f.values
    assert ("caveat", "documented for 3.9.2") in f.values


def test_a_description_for_another_code_is_not_shown():
    errors = {"fault": {"main": 2, "sub": 5, "description": "Other"}}
    f = diag(state(error_main=1, error_sub=117), errors=errors)["fws: fault"]
    assert f.level == ERROR and f.message == "fault 1/117"


def test_unknown_fault_code_is_not_reported_as_no_fault():
    f = diag(state(error_main=None, error_sub=None))["fws: fault"]
    assert f.level == STALE and "unknown" in f.message


def test_untrusted_force_is_a_warning():
    f = diag(state(force=None))["fws: force"]
    assert f.level == WARN and "no wrench published" in f.message


def test_silence_makes_everything_stale():
    d = diag(state(), rx=NOW - 2.0, sock="ConnectionRefusedError: refused")
    assert all(s.level == STALE for s in d.values())
    assert "ConnectionRefusedError" in d["fws: telemetry"].message
    assert all(s.level == STALE for s in diag(None, rx=None).values())


def test_robot_link_down_is_an_error_and_the_fault_is_unknown():
    """A latched fault code in a message sent while the robot link is down
    is the past; it is not repeated as the present."""
    d = diag(state(connected=False, error_main=1, error_sub=117))
    assert d["fws: telemetry"].level == ERROR
    assert d["fws: fault"].level == STALE
    assert d["fws: force"].level == STALE


# --- small things ----------------------------------------------------------

def test_backoff_is_500ms_doubling_to_10s():
    seq, b = [], None
    for _ in range(7):
        b = convert.next_backoff(b)
        seq.append(b)
    assert seq == [0.5, 1.0, 2.0, 4.0, 8.0, 10.0, 10.0]


@pytest.mark.parametrize("base,want", [
    ("http://127.0.0.1:8000", "ws://127.0.0.1:8000/ws/state?hz=125"),
    ("http://host:8000/", "ws://host:8000/ws/state?hz=125"),
    ("https://host", "wss://host/ws/state?hz=125"),
])
def test_ws_url(base, want):
    assert convert.state_ws_url(base, 125.0) == want


# --- the work frame --------------------------------------------------------

@pytest.mark.parametrize("status", [None, {}, {"tool_num": 1},
                                    {"wobj_num": 0}])
def test_pose_is_published_under_work_frame_0_or_when_it_is_not_named(status):
    """8083 does not carry the work frame number; CNDE does."""
    m = state() if status is None else state(status=status)
    out = convert_state(m, CFG, NOW)
    assert out.pose is not None
    p = diag(m)["fws: tool pose"]
    assert p.level == OK and p.message == "publishing pose and TF"


@pytest.mark.parametrize("wobj", [1, 14, -1, "3"])
def test_no_pose_or_tf_under_another_work_frame(wobj):
    """Whether the reported pose is then in the base frame or in the work
    frame is not established, so it is not stamped base_link."""
    m = state(status={"wobj_num": wobj})
    out = convert_state(m, CFG, NOW)
    assert out.pose is None
    assert out.joints is not None and out.wrench is not None
    assert any(f"work frame {wobj} is active" in n for n in out.notes)
    p = diag(m)["fws: tool pose"]
    assert p.level == WARN
    assert f"work frame {wobj} is active" in p.message
    assert ("work_frame", str(wobj)) in p.values


def test_untrusted_pose_is_a_warning_in_the_diagnostics():
    p = diag(state(tcp=None))["fws: tool pose"]
    assert p.level == WARN and "not trusted" in p.message


def test_diagnostics_name_four_things():
    assert list(diag(state())) == ["fws: telemetry", "fws: fault",
                                   "fws: force", "fws: tool pose"]
    assert len(diag(None, rx=None)) == 4
    assert len(diag(state(connected=False))) == 4
