from fairino_fws_bridge.convert import ERROR, BridgeConfig
from fairino_fws_bridge.core import BridgeCore
from test_convert import state


def test_a_repeated_frame_is_published_once():
    """/ws/state sends on a timer; at 125 Hz against a 10 Hz frame most
    messages repeat the frame before. Each frame goes out once."""
    core = BridgeCore(BridgeConfig())
    first = core.on_message(state(frames=1, ts=10.0), 100.0)
    again = core.on_message(state(frames=1, ts=10.0, age_s=0.03), 100.01)
    nxt = core.on_message(state(frames=2, ts=10.1), 100.1)
    assert first is not None and again is None and nxt is not None
    assert (core.received, core.repeats, core.published) == (3, 1, 2)


def test_a_repeat_still_counts_as_hearing_from_fws():
    core = BridgeCore(BridgeConfig())
    core.on_message(state(frames=1, ts=10.0), 100.0)
    core.on_message(state(frames=1, ts=10.0, age_s=0.2), 100.2)
    assert core.diagnostics(100.3)[0].message == "fresh"
    # but once the frame itself is old, the repeat says so
    core.on_message(state(frames=1, ts=10.0, age_s=0.9), 100.9)
    assert "0.90 s old" in core.diagnostics(100.9)[0].message


def test_stale_messages_publish_nothing():
    core = BridgeCore(BridgeConfig())
    assert core.on_message(state(connected=False), 100.0) is None
    assert core.published == 0


def test_fault_text_is_asked_for_once_per_code():
    core = BridgeCore(BridgeConfig())
    core.on_message(state(), 100.0)
    assert not core.errors_wanted()
    core.on_message(state(frames=2, error_main=1, error_sub=117), 100.1)
    assert core.errors_wanted()
    core.set_errors({"fault": {"main": 1, "sub": 117, "description": "x"}})
    assert not core.errors_wanted()
    fault = core.diagnostics(100.1)[1]
    assert fault.level == ERROR and fault.message == "fault 1/117: x"
    core.on_message(state(frames=3, error_main=2, error_sub=1), 100.2)
    assert core.errors_wanted()


def test_urdf_names_are_used_once_known():
    core = BridgeCore(BridgeConfig())
    core.joint_names = ("a", "b", "c", "d", "e", "f")
    assert core.on_message(state(), 100.0).joints.names == core.joint_names


URDF_A = '<robot name="fr20">' + "".join(
    f'<joint name="j{i}" type="revolute"/>' for i in range(1, 7)) + "</robot>"
URDF_B = URDF_A.replace('name="j', 'name="q')


def test_a_changed_urdf_is_noticed_and_its_joint_names_used():
    """The gateway asks the controller after its own start and can then
    serve a corrected model."""
    core = BridgeCore(BridgeConfig())
    assert core.set_urdf(URDF_A) == "first"
    assert core.set_urdf(URDF_A) == "same"
    assert core.set_urdf(URDF_B) == "changed"
    assert core.joint_names == ("q1", "q2", "q3", "q4", "q5", "q6")
    assert core.set_urdf(URDF_B) == "same"
    assert core.on_message(state(), 100.0).joints.names[0] == "q1"
