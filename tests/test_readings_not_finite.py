"""A reading that is not a number.

A status frame can carry NaN where a number belongs. The FR20's did, in its
force block, at a fault (robot software 3.8.1.1, 16 Dec 2026, on five
occasions that evening, 1 to 13 frames each). Two things follow from letting
such a value travel on:

- JSON has no NaN and no infinity. An answer that holds one is either
  refused by the server (a 500) or written with a token that a strict
  parser, a browser's among them, does not read.
- Every comparison with NaN is false. "Above the limit", "moved", "inside
  the zone" and "differs from the controller" all answer no.

So the readers report a reading with a number that is not finite as unknown
(None), as they do for a reading they do not trust, and name it in
`not_finite`. What sits downstream already knows what to do with None.
"""
from __future__ import annotations

import json
import struct
import time
from types import MappingProxyType

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import cnde, finite, force_zero, frames
from fws import config as config_mod
from fws.status import motion_refusal
from fws.telemetry import Telemetry
from fws.testing import FakeController

NAN, INF = float("nan"), float("inf")
BAD = pytest.mark.parametrize("bad", [NAN, INF, -INF],
                              ids=["nan", "inf", "-inf"])
#: The four measured readings both sources carry, six numbers each.
READINGS = ("joints", "tcp", "joint_torque", "ft")
A_FORCE = [1.5, -2.5, 30.0, 0.1, 0.2, 0.3]


# ------------------------------------------------------------ status frame
def put(frame: bytes, reading: str, value: float, at: int = 0) -> bytes:
    """The same status frame with one number of one reading replaced, and
    its checksum made right again: what the reader sees when the controller
    itself sends that number."""
    lay = frames.layout_for(len(frame))
    buf = bytearray(frame)
    struct.pack_into("<d", buf, lay.fields[reading].offset + 8 * at, value)
    declared = struct.unpack_from("<H", buf, 3)[0]
    end = frames.DATA_OFF + declared
    struct.pack_into("<H", buf, end, sum(buf[:end]) & 0xFFFF)
    assert frames.checksum_ok(bytes(buf))
    return bytes(buf)


#: Robot software for each frame length seen on site: 429, 433, 657 bytes.
RELEASES = ("v3.8.1.1", "v3.8.5.1", "v3.9.8")
#: Every reading a reader can come to show. The 429-byte frame's joint
#: torque is not among them: those bytes are known to be something else.
SHOWN = [(release, reading) for release in RELEASES for reading in READINGS
         if (release, reading) != ("v3.8.1.1", "joint_torque")]


def good_frame(release: str) -> bytes:
    """One good frame, as the simulator sends it for that robot software.
    Nothing is started and nothing listens."""
    fake = FakeController.for_release(release)
    fake.state.ft = list(A_FORCE)
    return fake.build_frame()


@pytest.fixture(params=RELEASES, ids=["429", "433", "657"])
def a_frame(request):
    return good_frame(request.param)


def read(*sent: bytes, trusting: tuple[str, ...] = READINGS) -> dict:
    """What a reader reports after these frames, in order. It trusts the
    readings named, as it would once someone at the cell had confirmed
    them. The reader is never started: no socket, no thread."""
    reader = Telemetry("127.0.0.1", 9)
    for frame in sent:
        n = len(frame)
        for key in trusting:
            if reader.trust.level(n, key) not in frames.TRUSTED:
                reader.trust.attest(n, key, "a test", "trusted for the test")
        reader._parse(frame)
    return reader.snapshot()


class TestTheStatusFrameReader:
    def test_a_good_frame_names_nothing(self, a_frame):
        s = read(a_frame)
        assert s["not_finite"] == []
        assert s["not_finite_frames"] == 0
        assert s["ft"] == pytest.approx(A_FORCE)

    def test_the_keys_are_there_before_the_first_frame(self):
        s = Telemetry("127.0.0.1", 9).snapshot()
        assert s["not_finite"] == []
        assert s["not_finite_frames"] == 0

    @BAD
    @pytest.mark.parametrize("release,reading", SHOWN)
    @pytest.mark.parametrize("at", [0, 3, 5])
    def test_one_bad_number_makes_the_whole_reading_unknown(
            self, release, reading, at, bad):
        """Six numbers are one reading. Five good ones next to a NaN are
        not a pose, and not a force."""
        s = read(put(good_frame(release), reading, bad, at))
        assert s[reading] is None
        assert s["not_finite"] == [reading]
        assert s["not_finite_frames"] == 1

    @BAD
    @pytest.mark.parametrize("release,reading", SHOWN)
    def test_the_other_readings_of_that_frame_stand(self, release, reading,
                                                     bad):
        good = read(good_frame(release))
        s = read(put(good_frame(release), reading, bad))
        for other in READINGS:
            if other != reading:
                assert s[other] == good[other], other
        assert s["status"] == good["status"]
        assert s["program_state"] == good["program_state"]

    @BAD
    def test_the_position_as_read_goes_with_it(self, a_frame, bad):
        """raw_joints and raw_tcp are what the position cross-check
        compares with the controller's answer. A NaN is nothing to compare."""
        s = read(put(a_frame, "joints", bad, 2))
        assert s["raw_joints"] is None
        assert s["raw_tcp"] is not None
        s = read(put(a_frame, "tcp", bad, 1))
        assert s["raw_tcp"] is None
        assert s["raw_joints"] is not None

    @BAD
    def test_a_force_reading_shown_as_unconfirmed_is_not_shown_either(
            self, bad):
        """The FR20's 429-byte frame: the force block is where the manual
        puts it and nobody has confirmed it, so it is shown under its own
        name. That is the frame the NaN was seen in."""
        frame = good_frame("v3.8.1.1")
        shown = read(frame, trusting=())
        assert shown["ft"] is None
        assert shown["ft_unconfirmed"] == pytest.approx(A_FORCE)
        s = read(put(frame, "ft", bad, 2), trusting=())
        assert s["ft"] is None and s["ft_unconfirmed"] is None
        assert s["not_finite"] == ["ft"]
        assert s["not_finite_frames"] == 1

    @BAD
    def test_bytes_known_not_to_be_the_reading_are_not_named(self, bad):
        """In the 429-byte frame the bytes where the manual puts joint
        torque are something else (measured on the FR20), and the reader
        never shows them. Whatever they decode to, no torque went missing.
        Naming it would be an alarm on every frame, for nothing."""
        s = read(put(good_frame("v3.8.1.1"), "joint_torque", bad))
        assert s["joint_torque"] is None
        assert s["not_finite"] == []
        assert s["not_finite_frames"] == 0

    @BAD
    @pytest.mark.parametrize("reading", ["joints", "tcp"])
    def test_a_reading_not_shown_yet_is_not_named_either(self, reading, bad):
        """3.9.8's 657-byte frame: the positions sit where the manual puts
        them and are not shown until the controller has confirmed them. If
        the manual is wrong for a firmware, those bytes are not the reading,
        and bytes that are not a number at all read as NaN every time."""
        s = read(put(good_frame("v3.9.8"), reading, bad), trusting=())
        assert s[reading] is None
        assert s["not_finite"] == []
        assert s["not_finite_frames"] == 0

    @BAD
    def test_a_torque_reading_shown_as_unconfirmed_is_not_shown_either(
            self, bad):
        """The same frame's joint torque is shown, under
        joint_torque_unconfirmed, until something confirms it. What is shown
        is named when it is withheld: a card that drew it a moment ago has
        to be able to say why it is empty. The force block's rule."""
        shown = read(good_frame("v3.9.8"), trusting=())
        assert shown["joint_torque"] is None
        assert shown["joint_torque_unconfirmed"] is not None
        s = read(put(good_frame("v3.9.8"), "joint_torque", bad), trusting=())
        assert s["joint_torque"] is None
        assert s["joint_torque_unconfirmed"] is None
        assert s["not_finite"] == ["joint_torque"]
        assert s["not_finite_frames"] == 1

    @BAD
    def test_a_force_block_that_was_contradicted_is_not_named(self, a_frame,
                                                              bad):
        """Once the comparisons with the controller have said that the
        bytes are not the force, they are shown under neither name. The
        same rule then: not shown, not named."""
        reader = Telemetry("127.0.0.1", 9)
        for _ in range(3):
            reader.trust.compare(len(a_frame), "ft", False)
        assert reader.trust.level(len(a_frame), "ft") == frames.CONTRADICTED
        reader._parse(put(a_frame, "ft", bad))
        s = reader.snapshot()
        assert s["ft"] is None and s["ft_unconfirmed"] is None
        assert s["not_finite"] == []
        assert s["not_finite_frames"] == 0

    @BAD
    def test_the_cross_check_still_gets_nothing_to_compare(self, bad):
        """Shown or not, a position that is not a number is not handed on
        as read."""
        frame = good_frame("v3.9.8")
        assert read(put(frame, "joints", bad),
                    trusting=())["raw_joints"] is None
        assert read(put(frame, "tcp", bad), trusting=())["raw_tcp"] is None

    def test_several_bad_readings_are_named_in_order(self, a_frame):
        frame = put(put(put(a_frame, "tcp", INF), "ft", NAN), "joints", NAN)
        s = read(frame)
        assert s["not_finite"] == ["ft", "joints", "tcp"]
        assert s["not_finite_frames"] == 1

    def test_the_reading_is_back_with_the_next_good_frame(self, a_frame):
        """`not_finite` is about the newest frame. The count stays, so a
        reader that looks ten times a second still learns that a frame
        between two looks was bad."""
        s = read(put(a_frame, "ft", NAN), a_frame)
        assert s["ft"] == pytest.approx(A_FORCE)
        assert s["not_finite"] == []
        assert s["not_finite_frames"] == 1

    def test_every_bad_frame_is_counted_once(self, a_frame):
        bad = put(put(a_frame, "ft", NAN), "tcp", NAN)
        assert read(bad, a_frame, bad, bad)["not_finite_frames"] == 3

    def test_a_large_number_is_still_a_number(self, a_frame):
        """Only NaN and the two infinities are refused. What is far too
        large to be a force is still a number, and other checks judge it."""
        s = read(put(a_frame, "ft", 1e300))
        assert s["ft"][0] == 1e300
        assert s["not_finite"] == []


#: Two rows a watcher logged from the FR20's raw status frame (robot software
#: 3.8.1.1, 16 Dec 2026, 18:11:52 UTC): the last good one and the first with
#: NaN. Program state, TCP pose (mm, deg), force and torque (N, N·m).
LAST_GOOD = (2, [1126.717, 967.876, 56.997, 179.709, 0.607, -88.371],
             [0.0, 0.1, -0.5, -0.02, 0.0, -0.02])
FIRST_NAN = (1, [1127.622, 967.127, 56.889, -179.99, 0.308, -88.344],
             [NAN] * 6)


class TestTheRowsOf16December:
    """The numbers are the logged ones. The frame around them is the
    simulator's 429-byte frame: no raw frame of that moment was kept."""

    @staticmethod
    def frame(row) -> bytes:
        program_state, tcp, ft = row
        fake = FakeController.for_release("v3.8.1.1")
        fake.state.program_state = program_state
        fake.state.ft = list(ft)
        frame = fake.build_frame()
        for i, v in enumerate(tcp):
            frame = put(frame, "tcp", v, i)
        return frame

    def test_the_last_good_row_reads_as_logged(self):
        s = read(self.frame(LAST_GOOD), trusting=())
        assert s["ft_unconfirmed"] == LAST_GOOD[2]
        assert s["tcp"] == LAST_GOOD[1]
        assert s["raw_program_state"] == 2
        assert s["not_finite"] == []

    def test_the_first_row_with_nan(self):
        """Force gone, pose still there, and the reader says which."""
        s = read(self.frame(LAST_GOOD), self.frame(FIRST_NAN), trusting=())
        assert s["ft"] is None and s["ft_unconfirmed"] is None
        assert s["not_finite"] == ["ft"]
        assert s["not_finite_frames"] == 1
        assert s["tcp"] == FIRST_NAN[1]
        assert s["raw_program_state"] == 1


# -------------------------------------------------------------------- CNDE
CNDE_FIELDS = (
    cnde.Field("program_state", "UINT8", "program_state"),
    cnde.Field("actual_joint_pos", "DOUBLE_6", "joints"),
    cnde.Field("actual_TCP_pos", "DOUBLE_6", "tcp"),
    cnde.Field("actual_joint_torque", "DOUBLE_6", "joint_torque"),
    cnde.Field("ft_sensor_data", "DOUBLE_6", "ft"),
    cnde.Field("speed_scaling_auto", "DOUBLE", "speed_scale_auto"),
    cnde.Field("speed_scaling_man", "DOUBLE", "speed_scale_manual"),
    cnde.Field("actual_joint_vel", "DOUBLE_6", "joint_vel"),
    cnde.Field("actual_TCP_force", "DOUBLE_6", "tcp_force"),
)
CNDE_GOOD = {
    "program_state": 1,
    "joints": [0.0, -90.0, 90.0, -90.0, -90.0, 0.0],
    "tcp": [700.0, 0.0, 600.0, 180.0, 0.0, 0.0],
    "joint_torque": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
    "ft": list(A_FORCE),
    "speed_scale_auto": 100.0,
    "speed_scale_manual": 30.0,
    "joint_vel": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6],
    "tcp_force": [6.0, 5.0, 4.0, 3.0, 2.0, 1.0],
}


def cnde_data(**changed) -> bytes:
    """One CNDE data frame for CNDE_FIELDS, with some values replaced."""
    vals = {**CNDE_GOOD, **changed}
    data = b""
    for f in CNDE_FIELDS:
        v = vals[f.key]
        fmt = "<" + cnde.type_format(f.wire)
        data += struct.pack(fmt, *v) if isinstance(v, list) \
            else struct.pack(fmt, v)
    return data


def with_bad(key: str, bad: float, at: int = 0):
    v = CNDE_GOOD[key]
    if not isinstance(v, list):
        return {key: bad}
    out = list(v)
    out[at] = bad
    return {key: out}


def read_cnde(*sent: bytes, trusting: tuple[str, ...] = ("ft", "joint_torque")
              ) -> dict:
    reader = cnde.CndeTelemetry("127.0.0.1", 9, fields=CNDE_FIELDS)
    for key in trusting:
        reader.trust.attest(None, key, "a test", "trusted for the test")
    decoder = cnde.Decoder(CNDE_FIELDS)
    for data in sent:
        reader._on_data(decoder, data)
    return reader.snapshot()


class TestTheCndeReader:
    def test_a_good_frame_names_nothing(self):
        s = read_cnde(cnde_data())
        assert s["not_finite"] == []
        assert s["not_finite_frames"] == 0
        assert s["ft"] == pytest.approx(A_FORCE)
        assert s["dynamics"]["joint_vel"] == pytest.approx(
            CNDE_GOOD["joint_vel"])
        assert s["status"]["speed_scale_auto"] == 100.0

    def test_the_keys_are_there_before_the_first_frame(self):
        s = cnde.CndeTelemetry("127.0.0.1", 9).snapshot()
        assert s["not_finite"] == []
        assert s["not_finite_frames"] == 0

    @BAD
    @pytest.mark.parametrize("reading", READINGS)
    @pytest.mark.parametrize("at", [0, 5])
    def test_one_bad_number_makes_the_whole_reading_unknown(
            self, reading, at, bad):
        s = read_cnde(cnde_data(**with_bad(reading, bad, at)))
        assert s[reading] is None
        assert s["not_finite"] == [reading]
        assert s["not_finite_frames"] == 1
        good = read_cnde(cnde_data())
        for other in READINGS:
            if other != reading:
                assert s[other] == good[other], other

    @BAD
    def test_the_position_as_read_goes_with_it(self, bad):
        s = read_cnde(cnde_data(**with_bad("joints", bad, 4)))
        assert s["raw_joints"] is None and s["raw_tcp"] is not None
        s = read_cnde(cnde_data(**with_bad("tcp", bad, 2)))
        assert s["raw_tcp"] is None and s["raw_joints"] is not None

    @BAD
    def test_a_force_reading_shown_as_unconfirmed_is_not_shown_either(
            self, bad):
        shown = read_cnde(cnde_data(), trusting=())
        assert shown["ft"] is None
        assert shown["ft_unconfirmed"] == pytest.approx(A_FORCE)
        s = read_cnde(cnde_data(**with_bad("ft", bad, 2)), trusting=())
        assert s["ft_unconfirmed"] is None
        assert s["not_finite"] == ["ft"]

    @BAD
    def test_a_torque_reading_shown_as_unconfirmed_is_not_shown_either(
            self, bad):
        """Joint torque by CNDE is shown under joint_torque_unconfirmed
        until something confirms it, as the force block is. One with a
        number that is not one is withheld there too, and named."""
        shown = read_cnde(cnde_data(), trusting=())
        assert shown["joint_torque"] is None
        assert shown["joint_torque_unconfirmed"] == pytest.approx(
            CNDE_GOOD["joint_torque"])
        s = read_cnde(cnde_data(**with_bad("joint_torque", bad)),
                      trusting=())
        assert s["joint_torque"] is None
        assert s["joint_torque_unconfirmed"] is None
        assert s["not_finite"] == ["joint_torque"]
        assert s["not_finite_frames"] == 1

    @BAD
    def test_a_torque_reading_that_was_contradicted_is_not_named(self, bad):
        """Once comparisons have said that the numbers are not the torque,
        they are shown under neither name, and then nothing is withheld."""
        reader = cnde.CndeTelemetry("127.0.0.1", 9, fields=CNDE_FIELDS)
        for _ in range(3):
            reader.trust.compare(None, "joint_torque", False)
        assert reader.trust.level(None, "joint_torque") == frames.CONTRADICTED
        reader._on_data(cnde.Decoder(CNDE_FIELDS),
                        cnde_data(**with_bad("joint_torque", bad)))
        s = reader.snapshot()
        assert s["joint_torque"] is None
        assert s["joint_torque_unconfirmed"] is None
        assert s["not_finite"] == []

    @BAD
    @pytest.mark.parametrize("key", ["joint_vel", "tcp_force"])
    def test_the_measured_extras_too(self, key, bad):
        """Joint speed, current, temperature and the like: no guard reads
        them, and a client that draws them still needs JSON it can read."""
        s = read_cnde(cnde_data(**with_bad(key, bad, 3)))
        assert s["dynamics"][key] is None
        assert s["not_finite"] == [f"dynamics.{key}"]
        other = "tcp_force" if key == "joint_vel" else "joint_vel"
        assert s["dynamics"][other] == pytest.approx(CNDE_GOOD[other])
        assert s["joints"] is not None

    @BAD
    @pytest.mark.parametrize("key", ["speed_scale_auto", "speed_scale_manual"])
    def test_a_single_number_in_the_status_block(self, key, bad):
        s = read_cnde(cnde_data(**{key: bad}))
        assert s["status"][key] is None
        assert s["not_finite"] == [f"status.{key}"]

    def test_the_reading_is_back_with_the_next_good_frame(self):
        s = read_cnde(cnde_data(**with_bad("ft", NAN)), cnde_data())
        assert s["ft"] == pytest.approx(A_FORCE)
        assert s["not_finite"] == []
        assert s["not_finite_frames"] == 1


# ------------------------------------------------------------- the gateway
def wait(pred, timeout=4.0, what="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def strict(text: str):
    """Parse as a browser's JSON.parse does: NaN and Infinity are errors."""
    def refuse(token):
        raise ValueError(f"{token} is not JSON")
    return json.loads(text, parse_constant=refuse)


@pytest.fixture
def sends(fake, monkeypatch):
    """Replace numbers in the status frames the simulator sends from now
    on: sends[("joints", 2)] = NAN. What it answers to commands is not
    touched, so the frame and the controller's answers can disagree."""
    plan: dict[tuple[str, int], float] = {}
    build = fake.build_frame

    def build_frame() -> bytes:
        frame = build()
        for (reading, at), value in list(plan.items()):
            frame = put(frame, reading, value, at)
        return frame

    monkeypatch.setattr(fake, "build_frame", build_frame)
    return plan


def _gateway(fake, tmp_path, **extra):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        # The position cross-check runs when a test calls it, not between.
        "safety.cross_check_s": 0,
        **extra,
    }))
    # A 500 is to be seen as the 500 a client would get, not raised here.
    return TestClient(app_mod.app, raise_server_exceptions=False)


@pytest.fixture
def gateway(fake, tmp_path):
    """The gateway on the status frame (port 8083), 433 bytes: all four
    readings are trusted from the start."""
    with _gateway(fake, tmp_path) as c:
        wait(lambda: app_mod.telemetry.snapshot()["fresh"],
             what="a fresh frame")
        yield c


def withheld(name: str) -> None:
    wait(lambda: name in app_mod.telemetry.snapshot()["not_finite"],
         what=f"{name} to be withheld")


class TestWhatTheGatewayAnswers:
    def test_robot_state_answers_and_says_why_force_is_null(
            self, gateway, fake):
        """This read answered 500 for as long as the force was NaN."""
        fake.state.ft = [NAN, 1.5, INF, 0.0, 0.0, 0.0]
        withheld("ft")
        r = gateway.get("/api/v1/robot/state")
        assert r.status_code == 200, r.text
        s = strict(r.text)
        assert s["force_torque"] is None
        assert s["force_torque_unconfirmed"] is None
        assert s["not_finite"] == ["ft"]
        assert s["telemetry"]["not_finite_frames"] >= 1
        assert s["joints_deg"] is not None and s["tcp_pose"] is not None

    def test_robot_state_when_all_is_well(self, gateway):
        s = gateway.get("/api/v1/robot/state").json()
        assert s["not_finite"] == []
        assert s["telemetry"]["not_finite_frames"] == 0

    def test_robot_state_when_the_position_is_not_a_number(
            self, gateway, sends):
        sends[("joints", 1)] = NAN
        withheld("joints")
        r = gateway.get("/api/v1/robot/state")
        assert r.status_code == 200, r.text
        s = strict(r.text)
        assert s["joints_deg"] is None
        assert s["tcp_pose"] is not None
        assert s["not_finite"] == ["joints"]

    def test_the_short_state_route(self, gateway, fake):
        fake.state.ft = [NAN] * 6
        withheld("ft")
        r = gateway.get("/api/v1/state")
        assert r.status_code == 200, r.text
        s = strict(r.text)
        assert s["force"] is None
        assert s["not_finite"] == ["ft"]

    def test_the_status_document(self, gateway, sends):
        """Its position block says the joints are trusted, so a bare null
        there would have no reason anybody could read."""
        sends[("joints", 0)] = INF
        withheld("joints")
        r = gateway.get("/api/v1/robot/status")
        assert r.status_code == 200, r.text
        s = strict(r.text)
        assert s["position"]["joints"] is None
        assert s["not_finite"] == ["joints"]
        assert s["not_finite_frames"] >= 1

    def test_the_force_route_has_nothing_and_says_why(self, gateway, fake):
        """503 as whenever there is no usable force: a reader that computes
        with force_n would otherwise meet a null."""
        fake.state.ft = [0.0, 0.0, NAN, 0.0, 0.0, 0.0]
        withheld("ft")
        r = gateway.get("/api/v1/sensors/force")
        assert r.status_code == 503
        body = strict(r.text)
        assert "not a finite number" in body["detail"]
        assert body["not_finite"] == ["ft"]

    def test_the_force_route_without_a_force_field_is_as_before(
            self, gateway, monkeypatch):
        snap = {**app_mod.telemetry.snapshot(), "ft": None,
                "ft_unconfirmed": None}
        monkeypatch.setattr(app_mod.telemetry, "snapshot", lambda: snap)
        r = gateway.get("/api/v1/sensors/force")
        assert r.status_code == 503
        assert r.json() == {"detail": "no force data in the telemetry stream"}

    def test_the_joint_torque_route_says_why_too(self, gateway, sends):
        sends[("joint_torque", 3)] = NAN
        withheld("joint_torque")
        r = gateway.get("/api/v1/sensors/joint_torques")
        assert r.status_code == 503
        body = strict(r.text)
        assert "not a finite number" in body["detail"]
        assert body["not_finite"] == ["joint_torque"]

    def test_the_joint_torque_route_without_the_reading_is_as_before(
            self, gateway, monkeypatch):
        snap = {**app_mod.telemetry.snapshot(), "joint_torque": None,
                "joint_torque_unconfirmed": None}
        monkeypatch.setattr(app_mod.telemetry, "snapshot", lambda: snap)
        r = gateway.get("/api/v1/sensors/joint_torques")
        assert r.status_code == 503
        assert r.json() == {"detail": "no torque data in the telemetry stream"}

    def test_a_stream_frame_is_json_that_any_parser_reads(self, gateway,
                                                          fake):
        """Python reads the token NaN. A browser does not, and neither does
        a parser told to be strict: the frame was lost whole."""
        fake.state.ft = [NAN, NAN, NAN, NAN, NAN, NAN]
        withheld("ft")
        with gateway.websocket_connect("/ws/state") as ws:
            frame = strict(ws.receive_text())
        assert frame["ft"] is None and frame["ft_unconfirmed"] is None
        assert frame["force"] is None
        assert frame["not_finite"] == ["ft"]
        assert frame["not_finite_frames"] >= 1
        assert frame["joints"] is not None

    def test_a_stream_frame_with_a_nan_from_elsewhere(self, gateway,
                                                      monkeypatch):
        """The readers are not the only source of what the stream carries
        (the frame rate and the ages are worked out). Whatever gets a NaN
        into the snapshot, the frame stays JSON."""
        snap = {**app_mod.telemetry.snapshot(), "frame_hz": NAN,
                "worked_out": [1.0, INF]}
        monkeypatch.setattr(app_mod.telemetry, "snapshot", lambda: snap)
        with gateway.websocket_connect("/ws/state") as ws:
            frame = strict(ws.receive_text())
        assert frame["frame_hz"] is None
        assert frame["worked_out"] == [1.0, None]
        assert frame["joints"] == snap["joints"]

    def test_the_count_is_a_metric(self, gateway, fake):
        name = "fws_telemetry_not_finite_frames_total"
        before = gateway.get("/api/v1/metrics").text
        assert f"{name} 0" in before.splitlines()
        fake.state.ft = [NAN] * 6
        withheld("ft")
        line = next(ln for ln in gateway.get("/api/v1/metrics").text
                    .splitlines() if ln.startswith(name + " "))
        assert int(line.split()[1]) >= 1

    def test_health_carries_the_count(self, gateway, fake):
        fake.state.ft = [NAN] * 6
        withheld("ft")
        h = gateway.get("/api/v1/system/health").json()
        assert h["not_finite_frames"] >= 1


class TestOnCnde:
    """The FR20 today: robot software 3.9.8, live status by CNDE, and a
    force block nobody has attested yet, so it is shown as unconfirmed."""

    @pytest.fixture
    def fake(self):
        with FakeController.for_release("v3.9.8", jog_start_latency_s=0.05,
                                        transfer_port_delay_s=0.05) as c:
            yield c

    @pytest.fixture
    def gateway(self, fake, tmp_path):
        with _gateway(fake, tmp_path, **{
                "robot.cnde_port": fake.cnde_port,
                "robot.telemetry_source": "cnde"}) as c:
            wait(lambda: app_mod.telemetry.snapshot()["fresh"],
                 what="a fresh CNDE frame")
            yield c

    def test_an_unconfirmed_force_that_is_not_a_number_is_named(
            self, gateway, fake):
        fake.state.ft = [1.0, 2.0, 3.0, 0.1, 0.2, 0.3]
        wait(lambda: app_mod.telemetry.snapshot()["ft_unconfirmed"]
             == [1.0, 2.0, 3.0, 0.1, 0.2, 0.3], what="the force, unconfirmed")
        fake.state.ft = [NAN] * 6
        withheld("ft")
        with gateway.websocket_connect("/ws/state") as ws:
            frame = strict(ws.receive_text())
        assert frame["source"] == "cnde"
        assert frame["ft"] is None and frame["ft_unconfirmed"] is None
        # The simulator derives the raw sensor reading and the force at the
        # TCP from the same six numbers, so they are withheld with it.
        # Whether a real controller does is not known.
        assert "ft" in frame["not_finite"]
        assert set(frame["not_finite"]) <= {
            "ft", "dynamics.ft_raw", "dynamics.tcp_force"}
        assert frame["raw_joints"] is not None and frame["raw_tcp"] is not None
        r = gateway.get("/api/v1/robot/state")
        assert r.status_code == 200, r.text
        s = strict(r.text)
        assert s["force_torque"] is None
        assert s["force_torque_unconfirmed"] is None
        assert s["force_torque_trust"] == "documented"
        assert "ft" in s["not_finite"]

    def test_it_is_back_when_the_sensor_is(self, gateway, fake):
        fake.state.ft = [NAN] * 6
        withheld("ft")
        fake.state.ft = [1.0, 2.0, 3.0, 0.1, 0.2, 0.3]
        wait(lambda: app_mod.telemetry.snapshot()["ft_unconfirmed"]
             is not None, what="the force to come back")
        s = gateway.get("/api/v1/robot/state").json()
        assert s["force_torque_unconfirmed"] == [1.0, 2.0, 3.0, 0.1, 0.2, 0.3]
        assert s["not_finite"] == []
        assert s["telemetry"]["not_finite_frames"] >= 1


# ---------------------------------------------- what must not read it as good
A_JOG = {"joint": 1, "direction": 1, "step": 1.0, "vel": 5.0}
REFUSAL = ("the joint positions in the last status frame are not finite "
           "numbers (NaN or infinity), so the arm's position is unknown")


def _fresh(**over) -> dict:
    return {"connected": True, "fresh": True, "age_s": 0.01, "frame_len": 433,
            "joints": [0.0, -90.0, 90.0, -90.0, -90.0, 0.0],
            "trust": {"joints": frames.CHECKED}, "status": {},
            "not_finite": [], **over}


class TestTheMotionGuard:
    def test_it_says_what_is_wrong_with_the_position(self):
        why = motion_refusal(_fresh(joints=None, not_finite=["joints"]),
                             last_set_mode=None)
        assert why == REFUSAL

    def test_a_position_that_is_simply_not_trusted_reads_as_before(self):
        why = motion_refusal(
            _fresh(joints=None, trust={"joints": frames.DOCUMENTED}),
            last_set_mode=None)
        assert "are documented, so the arm's position is unknown" in why

    @pytest.mark.parametrize("other", ["ft", "tcp", "joint_torque",
                                       "dynamics.joint_vel"])
    def test_another_reading_does_not_refuse_a_move(self, other):
        """Whether a force that is not a number should hold back a job is
        for the job to say. The guard is about where the arm is."""
        assert motion_refusal(_fresh(not_finite=[other]),
                              last_set_mode=None, check_mode=False) is None

    def test_a_jog_is_refused_and_nothing_is_sent(self, gateway, sends,
                                                  asked):
        """The jog went out (on the simulator, before this change): the
        guard saw a list where it looks for None, and the soft-limit check
        compared NaN with the limits, which is never out of range."""
        sends[("joints", 0)] = NAN
        withheld("joints")
        del asked[:]
        r = gateway.post("/api/v1/motion/jog", json=A_JOG)
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == f"refused: {REFUSAL}"
        assert "StartJOG" not in asked

    @pytest.mark.parametrize("path, body", [
        ("/api/v1/motion/jog", A_JOG),
        ("/api/v1/motion/jog/linear",
         {"axis": 3, "direction": 1, "step": 1.0, "vel": 5.0}),
        ("/api/v1/motion/move",
         {"pose": [-497.0, -102.0, 437.0, 180.0, 0.0, 90.0],
          "confirm": True}),
        ("/api/v1/execution/run", {"confirm": True}),
    ], ids=["jog", "linear jog", "move", "program start"])
    def test_every_route_that_moves_refuses(self, fake, tmp_path, sends,
                                            asked, path, body):
        """One guard stands before all four. Each is held to it here, with
        the control lock held and a program loaded, so that the guard is
        what answers."""
        with _gateway(fake, tmp_path,
                      **{"features.enable_movel": True}) as c:
            wait(lambda: app_mod.telemetry.snapshot()["fresh"],
                 what="a fresh frame")
            c.put("/api/v1/programs/run.lua",
                  json={"content": "WaitMs(10)\n"})
            assert c.post("/api/v1/programs/run.lua/load").status_code == 200
            app_mod.control._leases.clear()
            token = c.post("/api/v1/control",
                           json={"client_id": "a test"}).json()["token"]
            sends[("joints", 0)] = NAN
            withheld("joints")
            del asked[:]
            r = c.post(path, json=body,
                       headers={"X-FWS-Control-Token": token})
            assert r.status_code == 409, r.text
            assert r.json()["detail"] == f"refused: {REFUSAL}"
            assert not [n for n in asked
                        if n in ("StartJOG", "MoveL", "MoveJ", "MoveCart",
                                 "ProgramRun")]


    def test_the_limits_route_answers_with_no_current_position(
            self, gateway, sends):
        sends[("joints", 0)] = NAN
        withheld("joints")
        r = gateway.get("/api/v1/robot/limits")
        assert r.status_code == 200, r.text
        rows = strict(r.text)["limits"]
        assert [row["current"] for row in rows] == [None] * 6
        assert [row["headroom_pos"] for row in rows] == [None] * 6


class TestStandstill:
    def test_a_position_that_is_not_a_number_is_not_standstill(
            self, gateway, sends):
        """NaN minus anything is NaN, and NaN is never at or above the
        tolerance: every frame read as "has not moved"."""
        assert app_mod._confirm_standstill(window_s=1.0) is True
        sends[("joints", 3)] = NAN
        withheld("joints")
        assert app_mod._confirm_standstill(window_s=1.0) is None


NO_POSITION = ("skipped: the position in the status frame is not a finite "
               "number")
#: Verdicts that are about the moment, not about the readings: the
#: gateway's own start-up reads hold the one connection for a while.
IN_THE_WAY = ("skipped: driver busy", "skipped: no new frame",
              "skipped: the controller did not answer")
POSITION_READS = ("GetActualJointPosDegree", "GetActualTCPPose")


def cross_check() -> str:
    """The position cross-check's verdict, once nothing is in its way."""
    deadline = time.monotonic() + 5.0
    while True:
        out = app_mod._cross_check_once()
        if out not in IN_THE_WAY or time.monotonic() > deadline:
            return out
        time.sleep(0.05)


class TestThePositionCrossCheck:
    def evidence(self):
        """What has been counted for or against the frame. Not the robot
        software the store ties the frame to: the gateway finds that out
        by itself a moment after it starts."""
        n = app_mod.telemetry.snapshot()["frame_len"]
        return json.dumps(app_mod.telemetry.trust.evidence(n).get("keys", {}),
                          sort_keys=True)

    def test_it_compares_when_all_is_well(self, gateway):
        before = self.evidence()
        assert cross_check().startswith("compared")
        assert self.evidence() != before

    @pytest.mark.parametrize("reading", ["joints", "tcp"])
    def test_a_frame_with_no_position_is_nothing_to_compare(
            self, gateway, sends, asked, reading):
        """And the controller is not asked: its answer would have nothing
        to be held against."""
        sends[(reading, 2)] = NAN
        withheld(reading)
        before = self.evidence()
        del asked[:]
        assert cross_check() == NO_POSITION
        assert self.evidence() == before
        assert not [name for name in asked if name in POSITION_READS]

    @pytest.mark.parametrize("reading", ["raw_joints", "raw_tcp"])
    def test_a_frame_that_turns_bad_during_the_check(
            self, gateway, asked, monkeypatch, reading):
        """Good when the check began, withheld in the frame that came after
        the controller's answers."""
        good = app_mod.telemetry.snapshot()
        bad = {**good, "frames": good["frames"] + 1, reading: None}
        del asked[:]
        looks = []

        def snapshot():
            if "GetActualTCPPose" not in asked:
                return good
            # The answers are in. The first look still finds the frame
            # from before; the bad one comes in after that.
            looks.append(1)
            return good if len(looks) == 1 else bad

        def turn():
            del asked[:], looks[:]
            return app_mod._cross_check_once()

        before = self.evidence()
        monkeypatch.setattr(app_mod.telemetry, "snapshot", snapshot)
        out, deadline = turn(), time.monotonic() + 5.0
        while out in IN_THE_WAY and time.monotonic() < deadline:
            time.sleep(0.05)
            out = turn()
        assert out == NO_POSITION
        assert self.evidence() == before

    @pytest.mark.parametrize("command,at", [
        ("GetActualJointPosDegree", 1), ("GetActualJointPosDegree", 3),
        ("GetActualTCPPose", 1), ("GetActualTCPPose", 2)])
    @pytest.mark.parametrize("bad", [NAN, INF], ids=["nan", "inf"])
    def test_an_answer_that_is_not_a_number_is_no_evidence(
            self, gateway, fake, monkeypatch, command, at, bad):
        """max() keeps its first value when the next is NaN. With NaN
        first the difference was NaN, "not within tolerance", and counted
        against the frame; with NaN later it was skipped and the rest
        counted as agreement."""
        inner = fake._rpc._dispatch

        def dispatch(method, params):
            out = inner(method, params)
            if method == command:
                out = list(out)
                out[at] = bad
            return out

        monkeypatch.setattr(fake._rpc, "_dispatch", dispatch)
        before = self.evidence()
        assert cross_check() == (
            "skipped: the controller's answer is not a finite number")
        assert self.evidence() == before


class TestForceDrift:
    ZERO_JOINTS = (0.0, -90.0, 90.0, -90.0, -90.0, 0.0)

    def test_a_reading_that_is_not_a_number_is_not_ok(self):
        """NaN is not at or above the warning level either, so the drift
        read "ok"."""
        zero = {"at": time.time(), "joints": list(self.ZERO_JOINTS),
                "reading": [0.0] * 6}
        out = force_zero.drift(zero, list(self.ZERO_JOINTS),
                               [0.0, NAN, 0.0, 0.0, 0.0, 0.0], True,
                               "confirmed")
        assert out["state"] == "unknown"
        assert "not a finite number" in out["detail"]
        strict(json.dumps(out, allow_nan=False))

    def test_a_pose_that_is_not_a_number_is_not_the_zero_pose(self):
        zero = {"at": time.time(), "joints": list(self.ZERO_JOINTS),
                "reading": [0.0] * 6}
        out = force_zero.drift(zero, [0.0, NAN, 90.0, -90.0, -90.0, 0.0],
                               [0.0] * 6, True, "confirmed")
        assert out["state"] == "unknown"

    def test_the_route(self, gateway, fake, tmp_path):
        force_zero.record(tmp_path, list(fake.state.joints), [0.0] * 6,
                          "confirmed")
        assert gateway.get("/api/v1/force/drift").json()["state"] == "ok"
        fake.state.ft = [NAN] * 6
        withheld("ft")
        r = gateway.get("/api/v1/force/drift")
        assert r.status_code == 200, r.text
        assert strict(r.text)["state"] == "unknown"


class TestTheSandingForce:
    def test_it_is_not_usable_and_says_why(self, gateway, fake):
        """Its readiness check maps "absent" to blocked. The words used to
        blame the firmware."""
        fake.state.ft = [0.0, 0.0, NAN, 0.0, 0.0, 0.0]
        withheld("ft")
        r = gateway.get("/api/v1/sanding/force")
        assert r.status_code == 200, r.text
        s = strict(r.text)
        assert s["usable"] is False
        assert s["normal_force_n"] is None and s["ft"] is None
        assert s["signal"]["state"] == "absent"
        assert "not a finite number" in s["signal"]["detail"]
        assert s["not_finite"] == ["ft"]

    def test_without_a_force_field_the_words_are_as_before(self, gateway,
                                                           monkeypatch):
        snap = {**app_mod.telemetry.snapshot(), "ft": None}
        monkeypatch.setattr(app_mod.telemetry, "snapshot", lambda: snap)
        s = gateway.get("/api/v1/sanding/force").json()
        assert s["signal"]["state"] == "absent"
        assert "no trusted force field" in s["signal"]["detail"]
        assert s["not_finite"] == []


# ------------------------------------- whatever else an answer is made from
class TestWhatCountsAsFinite:
    """The readers ask this of every reading of every frame, so it takes a
    short way for a plain list of numbers. The short way must not change
    the answer."""

    @pytest.mark.parametrize("value", [
        0.0, -1.5, 1e300, 7, True, None, "NaN", b"\x00",
        [], [0.0] * 6, (1.0, 2.0), [1, 2.5, 3],
        # Finite numbers whose sum is not: the sum is only the short way.
        [1e308, 1e308], [-1e308, -1e308, 5.0],
        # An integer too large to be a float is still an integer.
        [10 ** 400, 1.0],
        [1.0, None, "text"], [[1.0, 2.0], [3.0]],
    ], ids=repr)
    def test_finite(self, value):
        assert finite.finite(value) is True

    @pytest.mark.parametrize("value", [
        NAN, INF, -INF,
        [NAN], [0.0, 0.0, NAN, 0.0, 0.0, 0.0], (1.0, INF), [-INF, 1.0],
        [INF, -INF], [1e308, 1e308, NAN], [1, 2, INF],
        [1.0, None, NAN], [[1.0, 2.0], [NAN]], [10 ** 400, NAN],
    ], ids=repr)
    def test_not_finite(self, value):
        assert finite.finite(value) is False


class TestWhatJsonCannotCarryIsNotWritten:
    """The readers are one way a NaN gets in. A controller's answer to a
    read is another, and a number worked out from either is a third. Where
    the gateway writes JSON, such a number is written as null, as a
    browser's JSON.stringify does, and never as the token NaN."""

    def test_only_what_is_not_finite_is_replaced(self):
        value = {"a": [1.0, NAN, {"b": (INF, -INF, 2)}], "c": "NaN",
                 "d": None, "e": True, "f": 1e300}
        assert finite.without_non_finite(value) == {
            "a": [1.0, None, {"b": [None, None, 2]}], "c": "NaN",
            "d": None, "e": True, "f": 1e300}

    def test_what_was_given_is_left_as_it_was(self):
        value = {"a": [NAN]}
        finite.without_non_finite(value)
        assert value["a"][0] != value["a"][0]          # still NaN

    @pytest.mark.parametrize("value", [
        {"ft": [NAN, 1.0]}, [INF], {"deep": {"er": [[-INF]]}}, NAN])
    def test_dumps_writes_null(self, value):
        text = finite.dumps(value)
        assert strict(text) == finite.without_non_finite(value)

    def test_dumps_writes_everything_else_as_json_dumps_does(self):
        value = {"a": [1.5, 2, "x", None, True], "b": {"c": 1e-9}}
        assert finite.dumps(value) == json.dumps(value)
        assert finite.dumps(value, indent=1, sort_keys=True) == json.dumps(
            value, indent=1, sort_keys=True)

    def test_dumps_keeps_the_callers_default(self):
        class Thing:
            def __str__(self):
                return "a thing"
        assert strict(finite.dumps({"x": Thing(), "y": NAN}, default=str)) \
            == {"x": "a thing", "y": None}

    def test_dumps_still_refuses_what_it_cannot_write(self):
        with pytest.raises(TypeError):
            finite.dumps({"x": object()})
        loop: list = []
        loop.append(loop)
        with pytest.raises(ValueError):
            finite.dumps(loop)

    def test_an_answer_made_from_a_controllers_nan(self, gateway, fake,
                                                   monkeypatch):
        """A raw read whose answer holds NaN was a 500 with no reason."""
        inner = fake._rpc._dispatch

        def dispatch(method, params):
            out = inner(method, params)
            if method == "GetActualJointPosDegree":
                out = list(out)
                out[2], out[4] = NAN, INF
            return out

        monkeypatch.setattr(fake._rpc, "_dispatch", dispatch)
        r = gateway.post("/api/v1/invoke/GetActualJointPosDegree",
                         json={"args": [0]})
        assert r.status_code == 200, r.text
        result = strict(r.text)["result"]
        assert result[2] is None and result[4] is None
        assert result[0] == 0 and result[1] == 0.0 and result[3] == 90.0

    def test_an_ordinary_answer_is_not_touched(self, gateway):
        r = gateway.post("/api/v1/invoke/GetActualJointPosDegree",
                         json={"args": [0]})
        assert r.status_code == 200, r.text
        assert r.json()["result"] == [0, 0.0, -90.0, 90.0, -90.0, -90.0, 0.0]
        assert r.headers["content-type"] == "application/json"

    def test_an_event_on_the_socket(self, gateway):
        with gateway.websocket_connect("/ws/events?topics=test") as ws:
            app_mod.bus.publish("test.reading", value=NAN, more=[INF, 1.0])
            event = strict(ws.receive_text())
            while event.get("kind") != "test.reading":
                event = strict(ws.receive_text())
        assert event["value"] is None and event["more"] == [None, 1.0]

    def test_an_event_on_the_event_stream(self, gateway):
        """Checked on what the generator hands out: the test client waits
        for a streamed answer to end, and this one does not."""
        import asyncio

        async def one() -> str:
            stream = await app_mod.events_stream(topics="test")
            chunks = stream.body_iterator
            try:
                assert (await chunks.__anext__()).startswith(":")
                app_mod.bus.publish("test.reading", value=NAN)
                while True:
                    chunk = await chunks.__anext__()
                    if chunk.startswith("event: test.reading"):
                        return chunk
            finally:
                await chunks.aclose()

        chunk = asyncio.run(one())
        data = chunk.split("data: ", 1)[1].strip()
        assert strict(data)["value"] is None

    def test_a_line_of_the_audit_trail(self, tmp_path):
        from fws.events import AuditLog
        log = AuditLog(path=tmp_path / "audit.jsonl")
        log.record("test.reading", value=NAN, more=[INF, 1.0])
        line = (tmp_path / "audit.jsonl").read_text().splitlines()[-1]
        assert strict(line)["value"] is None
        assert strict(line)["more"] == [None, 1.0]

    def test_a_row_of_a_recording(self, tmp_path):
        from fws.recorder import FlightRecorder
        rec = FlightRecorder(tmp_path, seconds=2.0, sample_hz=10.0)
        rec.feed({"joints": [0.0] * 6, "ft": [NAN] * 6, "ts": 1.0})
        name = rec.dump("a test")
        rows = [strict(line) for line in
                (rec.dir / name).read_text().splitlines()]
        assert rows[-1]["ft"] == [None] * 6
        assert rows[-1]["joints"] == [0.0] * 6


class TestTheFlightRecorder:
    """The recorder exists for the seconds before a fault. A frame with a
    reading withheld is one of the rows it is for."""

    GOOD = MappingProxyType({
        "joints": [1.0] * 6, "tcp": [2.0] * 6, "ft": [3.0] * 6,
        "joint_torque": [4.0] * 6, "not_finite": [], "ts": 1.0})

    def recorder(self, tmp_path):
        from fws.recorder import FlightRecorder
        return FlightRecorder(tmp_path, seconds=2.0, sample_hz=10.0)

    def rows(self, rec, name):
        return [strict(line) for line in
                (rec.dir / name).read_text().splitlines()
                if "_meta" not in line]

    def test_a_row_of_a_named_recording_is_json_too(self, tmp_path):
        """The rows of a recording a person started are written one by one
        as they come, by another line of code than a fault dump's."""
        rec = self.recorder(tmp_path)
        name = rec.start("a-test")
        rec.feed({**self.GOOD, "frame_hz": NAN, "worked_out": [1.0, INF]})
        rec.stop()
        rows = self.rows(rec, name)
        assert len(rows) == 1
        assert rows[0]["frame_hz"] is None
        assert rows[0]["worked_out"] == [1.0, None]
        assert rows[0]["joints"] == [1.0] * 6

    def test_a_frame_whose_position_is_withheld_is_still_a_row(self,
                                                              tmp_path):
        rec = self.recorder(tmp_path)
        rec.feed(dict(self.GOOD))
        rec.feed({**self.GOOD, "joints": None, "not_finite": ["joints"]})
        rows = self.rows(rec, rec.dump("a test"))
        assert len(rows) == 2
        assert rows[1]["joints"] is None
        assert rows[1]["not_finite"] == ["joints"]

    def test_before_the_first_frame_there_is_still_nothing_to_record(
            self, tmp_path):
        rec = self.recorder(tmp_path)
        rec.feed({"joints": None, "tcp": None, "ft": None,
                  "joint_torque": None, "not_finite": [], "ts": None})
        assert rec.health()["buffered_frames"] == 0

    def test_the_spreadsheet_has_the_same_columns_in_every_row(self,
                                                              tmp_path):
        """The header is the first row's. A later row with a reading
        withheld had other columns, and the export failed."""
        rec = self.recorder(tmp_path)
        rec.feed(dict(self.GOOD))
        rec.feed({**self.GOOD, "ft": None, "not_finite": ["ft"]})
        rec.feed(dict(self.GOOD))
        name = rec.dump("a test")
        lines = rec.as_csv(name).splitlines()
        header = lines[0].split(",")
        assert [c for c in header if c.startswith("ft")] == [
            "ft1", "ft2", "ft3", "ft4", "ft5", "ft6"]
        assert len(lines) == 4
        withheld_row = dict(zip(header, lines[2].split(","), strict=True))
        assert [withheld_row[f"ft{i}"] for i in range(1, 7)] == [""] * 6
        assert withheld_row["j1"] == "1.0"
        assert withheld_row["not_finite"] == "ft"
        assert dict(zip(header, lines[1].split(","),
                        strict=True))["not_finite"] == ""

    def test_the_columns_do_not_depend_on_the_first_row(self, tmp_path):
        rec = self.recorder(tmp_path)
        rec.feed({**self.GOOD, "ft": None, "not_finite": ["ft"]})
        rec.feed(dict(self.GOOD))
        lines = rec.as_csv(rec.dump("a test")).splitlines()
        header = lines[0].split(",")
        assert "ft" not in header
        assert dict(zip(header, lines[2].split(","),
                        strict=True))["ft3"] == "3.0"

    def test_a_recording_from_before_this_change_still_exports(self,
                                                              tmp_path):
        """Rows written by an older gateway have no `not_finite` key."""
        rec = self.recorder(tmp_path)
        old = {k: v for k, v in self.GOOD.items() if k != "not_finite"}
        rec.feed(dict(old))
        lines = rec.as_csv(rec.dump("a test")).splitlines()
        assert dict(zip(lines[0].split(","), lines[1].split(","),
                        strict=True))["not_finite"] == ""


def _read_paths() -> list[str]:
    return sorted(p for p, ops in app_mod.app.openapi()["paths"].items()
                  if "get" in ops and "{" not in p
                  # Never ends: it is a stream of events.
                  and p != "/api/v1/events/stream")


class TestEveryReadAnswers:
    """No route that only reads may fail, or answer with something a parser
    refuses, because a reading is missing from the frame. Before the readers
    withheld such readings, eight of these routes answered 500 with NaN in
    the joint positions, and four with NaN in the force."""

    @pytest.mark.parametrize("reading", READINGS)
    def test_with_a_reading_withheld(self, gateway, sends, reading):
        for i in range(6):
            sends[(reading, i)] = NAN
        withheld(reading)
        paths = _read_paths()
        assert len(paths) > 90           # the routers are all mounted
        failed = []
        for path in paths:
            r = gateway.get(path)
            # 503 is an answer: "there is no such reading now".
            if r.status_code >= 500 and r.status_code != 503:
                failed.append(f"{path}: HTTP {r.status_code}")
            elif "json" in r.headers.get("content-type", ""):
                try:
                    strict(r.text)
                except ValueError as e:
                    failed.append(f"{path}: {e}")
        assert failed == []
