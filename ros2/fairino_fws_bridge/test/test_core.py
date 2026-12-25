import itertools

import pytest
from fairino_fws_bridge import convert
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


# --- stamps in order --------------------------------------------------------
#
# The stamp is the receive time minus the frame's age. A bridge that was held
# up handles the frames that waited for it within a millisecond of each other,
# and a frame can have waited longer at the gateway than the one before it.

def test_two_frames_handled_in_one_burst_keep_their_order():
    core = BridgeCore(BridgeConfig())
    a = core.on_message(state(frames=1, ts=10.0, age_s=0.002), 100.000)
    b = core.on_message(state(frames=2, ts=10.1, age_s=0.007), 100.001)
    assert b.joints.stamp_s > a.joints.stamp_s
    # just after it, not somewhere ahead
    assert b.joints.stamp_s - a.joints.stamp_s < 1e-4
    # and every part of the message carries the one stamp
    assert b.stamp_s == b.joints.stamp_s == b.pose.stamp_s == b.wrench.stamp_s


def test_two_frames_with_one_stamp_get_two():
    """Newer, not the same: a clock that reads the same twice gives two
    frames of one age one stamp."""
    core = BridgeCore(BridgeConfig())
    a = core.on_message(state(frames=1, ts=10.0, age_s=0.002), 100.0)
    b = core.on_message(state(frames=2, ts=10.1, age_s=0.002), 100.0)
    assert b.joints.stamp_s > a.joints.stamp_s


def test_a_whole_burst_keeps_its_order():
    core = BridgeCore(BridgeConfig())
    ages = [0.001, 0.005, 0.002, 0.007, 0.007, 0.003]
    outs = [core.on_message(state(frames=i, ts=10.0 + i / 10, age_s=age),
                            100.0 + i * 1e-4)
            for i, age in enumerate(ages)]
    stamps = [o.joints.stamp_s for o in outs]
    assert all(b > a for a, b in itertools.pairwise(stamps)), stamps
    assert stamps[-1] - stamps[0] < 1e-3


def test_the_oldest_frame_that_is_still_fresh_keeps_its_order_too():
    """Two fresh frames cannot be further the wrong way round than
    `stale_after_s`: an age of nothing, then one at the limit, at the same
    instant."""
    core = BridgeCore(BridgeConfig(stale_after_s=0.5))
    a = core.on_message(state(frames=1, ts=10.0, age_s=0.0), 100.0)
    b = core.on_message(state(frames=2, ts=10.1, age_s=0.5), 100.0)
    assert 0 < b.joints.stamp_s - a.joints.stamp_s < 1e-4


def test_a_stamp_that_is_in_order_is_left_as_it_is():
    core = BridgeCore(BridgeConfig())
    core.on_message(state(frames=1, ts=10.0, age_s=0.02), 100.0)
    b = core.on_message(state(frames=2, ts=10.1, age_s=0.03), 100.1)
    assert b.joints.stamp_s == pytest.approx(100.1 - 0.03, abs=1e-12)
    assert core.stamps_moved == 0


def test_a_clock_that_was_set_back_is_followed():
    """A step back larger than two fresh frames can produce is the clock's
    own. The stamps go with the clock; holding them at the old time would
    stamp everything since with one instant."""
    core = BridgeCore(BridgeConfig())
    core.on_message(state(frames=1, ts=10.0, age_s=0.02), 100.0)
    b = core.on_message(state(frames=2, ts=10.1, age_s=0.02), 40.0)
    assert b.joints.stamp_s == pytest.approx(40.0 - 0.02, abs=1e-12)
    # and from there on in order again
    c = core.on_message(state(frames=3, ts=10.2, age_s=0.03), 40.001)
    assert c.joints.stamp_s > b.joints.stamp_s


def test_a_frame_that_publishes_nothing_does_not_hold_a_stamp():
    """A stale message in between has no stamp; the frames around it are
    still in order."""
    core = BridgeCore(BridgeConfig())
    a = core.on_message(state(frames=1, ts=10.0, age_s=0.002), 100.000)
    assert core.on_message(state(frames=2, connected=False), 100.0005) is None
    b = core.on_message(state(frames=3, ts=10.2, age_s=0.007), 100.001)
    assert b.joints.stamp_s > a.joints.stamp_s


def test_the_gateways_own_stamps_are_passed_on_unchanged():
    """`stamp: frame` asks for the gateway's timestamp. It is not the
    bridge's to alter, also when the gateway's clock steps back."""
    core = BridgeCore(BridgeConfig(stamp="frame"))
    core.on_message(state(frames=1, ts=10.10, age_s=0.002), 100.000)
    b = core.on_message(state(frames=2, ts=10.05, age_s=0.007), 100.001)
    assert b.joints.stamp_s == 10.05
    assert core.stamps_moved == 0


def test_moved_stamps_are_counted_for_the_diagnostics():
    core = BridgeCore(BridgeConfig())
    core.on_message(state(frames=1, ts=10.0, age_s=0.002), 100.000)
    core.on_message(state(frames=2, ts=10.1, age_s=0.007), 100.001)
    assert core.stamps_moved == 1
    assert ("stamps_put_in_order", "1") in core.diagnostics(100.01)[0].values


# --- seconds and nanoseconds ------------------------------------------------

def test_a_stamp_splits_into_seconds_and_nanoseconds():
    assert convert.sec_nanosec(12.25) == (12, 250_000_000)
    assert convert.sec_nanosec(0.0) == (0, 0)
    # never a full second of nanoseconds
    assert convert.sec_nanosec(0.9999999999999999) == (0, 999_999_999)


@pytest.mark.parametrize("t", [12.5, 1797959245.53, 4102444800.123456])
def test_a_stamp_put_in_order_is_a_later_ros_time(t):
    """A double holds today's date to about a quarter of a microsecond.
    The step between two stamps has to survive that and the split."""
    moved = convert.stamp_in_order(t - 0.004, t, BridgeConfig())
    assert moved > t
    assert convert.sec_nanosec(moved) > convert.sec_nanosec(t)
