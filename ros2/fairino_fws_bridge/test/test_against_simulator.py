"""The FWS side of the bridge against a real FWS gateway on the simulated
controller (fws.testing). No ROS. Skipped when fairino-fws or websockets is
not installed."""
import itertools
import math
import threading
import time

import pytest

pytest.importorskip("fws.testing")
pytest.importorskip("websockets")

from fairino_fws_bridge import convert, stream
from fairino_fws_bridge.convert import ERROR, OK, BridgeConfig
from fairino_fws_bridge.core import BridgeCore

from fws.testing import gateway


@pytest.fixture(scope="module")
def gw():
    with gateway() as g:
        assert g.wait_for_telemetry()
        yield g


class Collected:
    def __init__(self, core):
        self.core = core
        self.outs = []
        self.raw = []
        self.event = threading.Event()

    def __call__(self, msg):
        self.raw.append(msg)
        out = self.core.on_message(msg, time.time())
        if out is not None:
            self.outs.append(out)
            self.event.set()

    def wait_for(self, pred, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            if any(pred(o) for o in list(self.outs)):
                return True
            time.sleep(0.02)
        return False


@pytest.fixture
def running(gw):
    core = BridgeCore(BridgeConfig())
    got = Collected(core)
    s = stream.StateStream(gw.url, hz=50, on_message=got,
                           on_status=core.on_socket_status).start()
    assert got.event.wait(5.0), "no state from the simulator"
    yield gw, core, got
    s.stop()


def test_urdf_from_fws_names_six_joints(gw):
    urdf = stream.fetch_urdf(gw.url)
    assert convert.joint_names_from_urdf(urdf) == (
        "j1", "j2", "j3", "j4", "j5", "j6")
    assert convert.robot_name_from_urdf(urdf)
    assert "base_link" in urdf


def test_joints_and_pose_follow_the_simulated_arm(running):
    gw, _core, got = running
    target = [10.0, -80.0, 95.0, -100.0, -85.0, 20.0]
    gw.controller.set_joints(target)
    want = [math.radians(v) for v in target]
    assert got.wait_for(lambda o: o.joints is not None and all(
        abs(a - b) < 1e-6 for a, b in zip(o.joints.positions_rad, want, strict=True)))
    last = got.outs[-1]
    rest = gw.get("/api/v1/state").json()
    assert last.pose.position_m == pytest.approx(
        [v / 1000.0 for v in rest["tcp"][:3]], abs=1e-6)


def test_the_bridge_says_who_it_is(running):
    """FWS lists who asked it what (GET /api/v1/system/clients). The
    bridge's stream and its two reads carry the node's name, so a site
    finds the bridge there, and not a client without a name."""
    gw, _core, _got = running
    stream.fetch_urdf(gw.url)
    stream.fetch_errors(gw.url)
    told = gw.get("/api/v1/system/clients").json()
    assert stream.CLIENT_NAME == "fairino_fws_bridge"
    [bridge] = [c for c in told["clients"]
                if c["name"] == stream.CLIENT_NAME]
    assert {a["path"] for a in bridge["asked"]} >= {
        "/ws/state", "/api/v1/model/urdf", "/api/v1/errors"}
    assert "/ws/state" in {o["path"] for o in bridge["open"]}


def test_each_frame_is_published_once(running):
    _gw, core, got = running
    time.sleep(1.0)
    # asked for 50 Hz from a 10 Hz frame: most messages are repeats
    assert core.repeats > core.published
    stamps = [o.joints.stamp_s for o in got.outs if o.joints]
    assert len(stamps) >= 5
    keys = {convert.frame_key(m) for m in got.raw}
    assert core.published == len(keys)


def test_a_bridge_that_is_held_up_still_stamps_in_order(gw):
    """A busy machine holds the stream thread up, and the frames that
    waited for it are then handled within a millisecond of each other. On
    this simulator that used to put about every second such frame's stamp
    a few milliseconds before the stamp of the frame before it."""
    core = BridgeCore(BridgeConfig())
    stamps = []

    def on_message(msg):
        out = core.on_message(msg, time.time())
        if out is not None and out.joints is not None:
            stamps.append(out.joints.stamp_s)
            if len(stamps) % 4 == 0:
                time.sleep(0.35)

    s = stream.StateStream(gw.url, hz=125, on_message=on_message,
                           on_status=core.on_socket_status).start()
    try:
        end = time.time() + 15.0
        while len(stamps) < 24 and time.time() < end:
            time.sleep(0.05)
    finally:
        s.stop()
    assert len(stamps) >= 24
    back = [a - b for a, b in itertools.pairwise(stamps) if b <= a]
    assert not back, (f"{len(back)} of {len(stamps) - 1} stamps are not "
                      f"newer than the one before, by up to "
                      f"{max(back) * 1000:.3f} ms")


def test_force_from_the_simulated_sensor(running):
    gw, _core, got = running
    gw.controller.set_force([1.5, -2.5, 12.0, 0.1, 0.2, 0.3])
    assert got.wait_for(lambda o: o.wrench is not None
                        and abs(o.wrench.force_n[2] - 12.0) < 1e-3)


def test_fault_shows_in_diagnostics_with_fws_text(running):
    gw, core, _got = running
    gw.controller.trip_fault()
    try:
        end = time.time() + 5.0
        while core.fault_code() is None and time.time() < end:
            time.sleep(0.05)
        assert core.fault_code() is not None
        assert core.errors_wanted()
        core.set_errors(stream.fetch_errors(gw.url))
        fault = core.diagnostics(time.time())[1]
        assert fault.level == ERROR
        main, sub = core.fault_code()
        assert fault.message.startswith(f"fault {main}/{sub}")
    finally:
        gw.controller.clear_fault()
    end = time.time() + 5.0
    while core.fault_code() is not None and time.time() < end:
        time.sleep(0.05)
    assert core.diagnostics(time.time())[1].level == OK


def test_goes_stale_with_the_reason_when_fws_goes_away():
    core = BridgeCore(BridgeConfig())
    got = Collected(core)
    with gateway() as g:
        s = stream.StateStream(g.url, hz=20, on_message=got,
                               on_status=core.on_socket_status).start()
        assert got.event.wait(5.0)
    try:
        time.sleep(1.5)
        first = core.diagnostics(time.time())[0]
        assert first.level == convert.STALE
        assert first.message != "stale: no message from FWS"   # says why
    finally:
        s.stop()


# --- a simulated controller on robot software 3.9.8, like the FR20 --------

def _gateway_398(**settings):
    from fws.testing.fake_controller import FakeController
    fake = FakeController.for_release("3.9.8")
    fake.start()
    time.sleep(0.2)
    return gateway(controller=fake, **{
        "robot.cnde_port": fake.cnde_port,
        "server.state_stream_max_hz": 125, **settings})


def _collect(url, seconds, hz=125):
    core = BridgeCore(BridgeConfig())
    got = Collected(core)
    s = stream.StateStream(url, hz=hz, on_message=got,
                           on_status=core.on_socket_status).start()
    try:
        assert_within = time.time() + 5.0
        while not got.raw and time.time() < assert_within:
            time.sleep(0.02)
        assert got.raw, "no state from the simulator"
        start, n0 = time.time(), core.published
        time.sleep(seconds)
        rate = (core.published - n0) / (time.time() - start)
    finally:
        s.stop()
    return core, got, rate


def test_cnde_at_125hz_gives_every_frame_once_and_no_untrusted_wrench():
    """CNDE at an 8 ms period, as measured on the FR20. The force block is
    'documented', not confirmed, on this source: FWS sends force null, so
    no wrench goes out, and the diagnostics say why."""
    with _gateway_398(**{"robot.telemetry_source": "cnde",
                         "robot.cnde_period_ms": 8}) as g:
        core, got, rate = _collect(g.url, 2.0)
        assert 90 < rate < 135, rate
        stamps = [o.joints.stamp_s for o in got.outs]
        assert len(stamps) > 150
        assert all(o.wrench is None for o in got.outs)
        assert got.raw[-1]["ft_unconfirmed"] is not None   # and still unused
        force = core.diagnostics(time.time())[2]
        assert force.level == convert.WARN


def test_a_frame_layout_fws_has_not_confirmed_publishes_no_joints():
    """The 657-byte 8083 frame of 3.9.x before FWS has cross-checked it:
    joints and TCP arrive as null. Nothing is published in their place."""
    with _gateway_398(**{"robot.telemetry_source": "8083",
                         "safety.cross_check_s": 0}) as g:
        _core, got, _ = _collect(g.url, 0.5)
        fresh = [m for m in got.raw if m.get("fresh")]
        assert fresh and all(m["joints"] is None for m in fresh)
        assert all(o.joints is None and o.pose is None for o in got.outs)


def test_a_work_frame_on_the_simulated_controller_withholds_the_pose():
    with _gateway_398(**{"robot.telemetry_source": "cnde",
                         "robot.cnde_period_ms": 8}) as g:
        _core, got, _ = _collect(g.url, 0.5)
        assert got.raw[-1]["status"]["wobj_num"] == 0
        assert got.outs[-1].pose is not None
        g.controller.state.wobj_num = 3
        core, got, _ = _collect(g.url, 0.5)
        late = got.outs[-20:]
        assert late and all(o.pose is None and o.joints is not None
                            for o in late)
        pose = core.diagnostics(time.time())[3]
        assert pose.level == convert.WARN and "work frame 3" in pose.message
