"""Status that can be trusted, and a stop that says what it achieved.

Covers, on a simulated controller sending the FR5 frame (433 bytes) and the
FR20 frame (429 bytes):

- the layout table: offsets computed from the vendor field list, never typed;
- trust: a field is used by a guard only once evidence confirms where it is,
  and is dropped again when the controller disagrees;
- the status document: stale is unknown, unconfirmed is labelled;
- the motion guard: stale frames, unknown layouts, an active E-stop
  and a mode changed at the pendant all refuse a jog, and none refuses a stop;
- the stop: safe outputs are read back, and "cannot tell" is never "off";
- losing the gateway: a clean shutdown stops the cell, and the controller's
  own watchdog stops it when the gateway just vanishes.
"""
from __future__ import annotations

import struct
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import frames
from fws.status import motion_refusal, robot_status
from fws.telemetry import (
    FT_OFF,
    JOINTS_OFF,
    PROGRAM_OFF,
    TCP_OFF,
    TORQUE_OFF,
    Telemetry,
)
from fws.testing import FakeController
from fws.trust import FieldTrust

SANDER = [{"kind": "digital", "index": 3, "safe_value": 0, "name": "sander"}]
STATUS = "/api/v1/robot/status"
JOG = "/api/v1/motion/jog"
A_JOG = {"joint": 1, "direction": 1, "step": 1.0, "vel": 5.0}


def _settings(fake, **extra):
    return config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "safety.safe_outputs": SANDER,
        **extra,
    })


def _first_command(robot):
    """The first thing sent that was not a read. The startup probe and the
    position cross-check run on their own threads and may get a read in
    first; they are not part of the stop."""
    return next(c for c in robot.calls if not c[0].startswith("Get"))


def _wait(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


@pytest.fixture(params=[433, 429], ids=["fr5-433", "fr20-429"])
def robot(request):
    """A controller sending one of the two frames seen on site."""
    with FakeController(jog_start_latency_s=0.05, transfer_port_delay_s=0.05,
                        frame_len=request.param) as c:
        time.sleep(0.15)
        yield c


@pytest.fixture
def client(robot):
    app_mod.create_app(_settings(robot))
    app_mod.control._leases.clear()
    with TestClient(app_mod.app) as c:
        # The reader backs off 2 s after a failed or refused connection, so
        # one bad first attempt on a busy machine needs more than 3 s.
        assert _wait(lambda: app_mod.telemetry.snapshot()["fresh"],
                     timeout=10.0), app_mod.telemetry.snapshot().get("error")
        assert c.post("/api/v1/robot/enable",
                      json={"enable": True, "confirm": True}).status_code == 200
        yield c
    app_mod.control._leases.clear()


def _cross_check():
    """The comparison skips a turn when the driver is busy; ask until it
    has actually compared (or says why it will not)."""
    out = ""
    for _ in range(40):
        out = app_mod._cross_check_once()
        if out.startswith("compared") or "moving" in out:
            break
        time.sleep(0.05)
    return out


def _confirm_mode(client):
    """What a normal session does anyway: manual, then auto, then manual."""
    lay = app_mod.telemetry
    for mode in ("manual", "auto", "manual"):
        assert client.put("/api/v1/robot/mode",
                          json={"mode": mode, "confirm": True}).status_code == 200
        want = 1 if mode == "manual" else 0
        assert _wait(lambda w=want: lay.snapshot()["status"]["robot_mode"] == w)
        time.sleep(0.15)
    assert _wait(lambda: lay.snapshot()["trust"]["robot_mode"] == "confirmed")


def _confirm_outputs(client):
    for v in (True, False):
        assert client.put("/api/v1/io/digital/outputs/5",
                          json={"value": int(v), "confirm": True}
                          ).status_code == 200
        time.sleep(0.3)
    assert _wait(lambda: app_mod.telemetry.snapshot()["trust"]["digital_out"]
                 == "confirmed")


# ------------------------------------------------------------------ layouts
class TestTheLayoutTable:
    def test_computed_offsets_match_the_ones_checked_on_site(self):
        assert (JOINTS_OFF, TCP_OFF, TORQUE_OFF, PROGRAM_OFF, FT_OFF) == (
            8, 56, 108, 156, 184)

    def test_each_layout_adds_up_to_its_length(self):
        assert frames.known_lengths() == [429, 433, 657]
        for n in frames.known_lengths():
            lay = frames.layout_for(n)
            last = list(lay.fields.values())[-1]
            assert last.offset + last.size + 2 == n

    def test_a_layout_that_does_not_add_up_is_refused(self):
        with pytest.raises(ValueError, match="would be 433 bytes"):
            frames.Layout(431, "wrong", "smart_tool_state")

    def test_the_fr20_frame_is_the_fr5_frame_without_its_last_field(self):
        a, b = frames.layout_for(433), frames.layout_for(429)
        assert set(a.fields) - set(b.fields) == {"smart_tool_state"}
        assert all(a.fields[k].offset == b.fields[k].offset for k in b.fields)

    def test_nothing_past_the_positions_is_trusted_from_the_manual_alone(self):
        for n in (433, 429, 657):
            t = frames.base_trust(n)
            assert t["robot_mode"] == t["estop"] == t["digital_out"] == "documented"
        assert frames.base_trust(657)["joints"] == "documented"
        assert frames.base_trust(429)["joint_torque"] == "contradicted"
        assert frames.base_trust(500) == {}


# -------------------------------------------------------------------- trust
class TestEvidence:
    def test_a_commanded_field_needs_two_different_values(self):
        t = FieldTrust()
        for _ in range(5):
            t.expect("robot_mode", 0)
            t.on_frame(433, {"robot_mode": 0}, time.time() + 0.1)
        assert t.level(433, "robot_mode") == "documented", (
            "a byte stuck at 0 follows every 'set to 0' and proves nothing")
        t.expect("robot_mode", 1)
        t.on_frame(433, {"robot_mode": 1}, time.time() + 0.1)
        assert t.level(433, "robot_mode") == "confirmed"

    def test_a_field_that_ignores_commands_is_contradicted(self):
        t = FieldTrust()
        for _ in range(3):
            t.expect("robot_mode", 1, within_s=0.01)
            t.on_frame(433, {"robot_mode": 0}, time.time() + 1.0)
        assert t.level(433, "robot_mode") == "contradicted"

    def test_a_newer_command_replaces_an_unresolved_one(self):
        t = FieldTrust()
        for _ in range(5):
            t.expect("robot_mode", 1, within_s=0.01)
            t.expect("robot_mode", 0)
            t.on_frame(433, {"robot_mode": 0}, time.time() + 1.0)
        assert t.level(433, "robot_mode") == "documented"

    def test_an_output_bit_is_read_at_its_index(self):
        t = FieldTrust()
        t.observe_command("SetDO", (3, 1, 0, 0), 0)
        t.on_frame(429, {"digital_out": 0b1000}, time.time() + 0.1)
        t.observe_command("SetDO", (3, 0, 0, 0), 0)
        t.on_frame(429, {"digital_out": 0}, time.time() + 0.1)
        assert t.level(429, "digital_out") == "confirmed"

    def test_a_refused_command_is_not_evidence(self):
        t = FieldTrust()
        t.observe_command("Mode", (1,), 14)
        assert not t._pending

    def test_rpc_matches_confirm_and_mismatches_override_a_site_check(self):
        t = FieldTrust()
        assert t.level(433, "joints") == "checked"
        for _ in range(3):
            t.compare(433, "joints", False, detail="3 deg apart")
        assert t.level(433, "joints") == "contradicted", (
            "a firmware update that moves the joints must not be read with "
            "a clear conscience because the old firmware was checked")
        t.compare(433, "joints", True)
        assert t.level(433, "joints") == "checked"

    def test_zero_matching_zero_is_not_information(self):
        t = FieldTrust()
        for _ in range(10):
            t.compare(433, "error_codes", True, informative=False)
        assert t.level(433, "error_codes") == "documented"
        for _ in range(3):
            t.compare(433, "error_codes", True)
        assert t.level(433, "error_codes") == "confirmed"

    def test_evidence_survives_a_restart_but_not_a_firmware_change(
            self, tmp_path):
        path = tmp_path / "trust.json"
        t = FieldTrust(path)
        t.set_software(429, "v3.8.1.1")
        t.attest(429, "estop", "Alex", "pressed the button, display followed")
        assert FieldTrust(path).level(429, "estop") == "confirmed"
        again = FieldTrust(path)
        again.set_software(429, "v3.8.9")
        assert again.level(429, "estop") == "documented"

    def test_an_unknown_length_or_field_has_no_trust_at_all(self):
        t = FieldTrust()
        assert t.level(500, "joints") is None
        assert t.level(429, "smart_tool_state") is None
        assert not t.trusted(None, "joints")


# ------------------------------------------------------------------- reader
def _frame(total: int, counter: int = 0, **put) -> bytes:
    f = bytearray(total)
    f[0:2] = b"\x5a\x5a"
    f[2] = counter
    struct.pack_into("<H", f, 3, total - 7)
    struct.pack_into("<6d", f, JOINTS_OFF, 1, 2, 3, 4, 5, 6)
    for off, val in put.items():
        f[int(off[1:])] = val
    struct.pack_into("<H", f, total - 2, sum(f[:total - 2]) & 0xFFFF)
    return bytes(f)


class TestLevelsAndLevelAgree:
    """levels() gives each key of a layout the level that level() gives it,
    and never None: every key it asks for is one of that layout's own. Both
    read the same evidence through one helper, and this holds them together."""

    @pytest.mark.parametrize("frame_len", sorted(frames.LAYOUTS))
    def test_with_no_evidence(self, frame_len):
        t = FieldTrust()
        keys = frames.layout_for(frame_len).trust_keys()
        got = t.levels(frame_len)
        assert list(got) == keys
        assert got == {k: t.level(frame_len, k) for k in keys}
        assert got == frames.base_trust(frame_len)
        assert None not in got.values()

    @pytest.mark.parametrize("frame_len", sorted(frames.LAYOUTS))
    def test_with_evidence_of_every_kind(self, frame_len):
        t = FieldTrust()
        keys = frames.layout_for(frame_len).trust_keys()
        for i, key in enumerate(keys):
            kind = i % 5
            if kind == 1:
                for _ in range(3):
                    t.compare(frame_len, key, True)
            elif kind == 2:
                for _ in range(3):
                    t.compare(frame_len, key, False)
            elif kind == 3:
                t.attest(frame_len, key, "someone at the cell", "saw it")
            elif kind == 4:
                for value in (1, 0):
                    t.expect(key, value)
                    t.on_frame(frame_len, {key: value}, now=time.time() + 1)
        got = t.levels(frame_len)
        assert got == {k: t.level(frame_len, k) for k in keys}
        assert None not in got.values()
        # The evidence did move levels, so the two were not compared on
        # nothing but the layout's own starting values.
        assert got != frames.base_trust(frame_len)
        assert {"confirmed", "contradicted"} <= set(got.values())

    def test_a_length_with_no_layout_has_no_levels(self):
        t = FieldTrust()
        assert t.levels(None) == {}
        assert t.levels(0) == {}
        assert t.levels(12345) == {}
        assert t.level(12345, "joints") is None
        assert t.level(433, "no such key") is None


class TestTheReader:
    def test_mode_estop_and_outputs_are_read_where_the_manual_puts_them(self):
        t = Telemetry()
        t._parse(_frame(429, b7=1, b233=1, b178=0x01, b179=0x08))
        st = t.snapshot()["status"]
        assert (st["robot_mode"], st["estop"]) == (1, 1)
        assert st["digital_out"] == 0x0108

    def test_a_contradicted_position_is_not_reported(self):
        t = Telemetry()
        for _ in range(3):
            t.trust.compare(433, "joints", False)
        t._parse(_frame(433))
        s = t.snapshot()
        assert s["joints"] is None and s["raw_joints"] == [1, 2, 3, 4, 5, 6]
        assert "joints" in s["unverified_fields"]

    def test_the_manual_only_layout_reports_no_position_until_confirmed(self):
        t = Telemetry()
        t._parse(_frame(657))
        assert t.snapshot()["joints"] is None
        for _ in range(3):
            t.trust.compare(657, "joints", True)
        t._parse(_frame(657, counter=1))
        assert t.snapshot()["joints"] == [1, 2, 3, 4, 5, 6]

    def test_dropped_frames_are_counted_across_the_rollover(self):
        t = Telemetry()
        for c in range(230, 256):
            t._parse(_frame(433, counter=c))
        assert t.snapshot()["counter_step"] == 1
        assert t.snapshot()["dropped_frames"] == 0
        for c in (0, 3):
            t._parse(_frame(433, counter=c))
        assert t.snapshot()["dropped_frames"] == 2

    def test_nothing_is_called_dropped_before_the_step_is_known(self):
        t = Telemetry()
        for c in (1, 2, 9):
            t._parse(_frame(433, counter=c))
        s = t.snapshot()
        assert s["dropped_frames"] is None and s["counter_step"] is None

    @pytest.mark.parametrize("step", [2, 5])
    def test_a_counter_that_does_not_count_by_one_is_not_frame_loss(
            self, step):
        """Seen on the FR20 (v3.8.1.1): health reported about one frame
        dropped for every frame received, with the stream healthy. The
        reader had assumed the counter goes up by one per frame."""
        t = Telemetry()
        c = 0
        for _ in range(300):               # across the rollover several times
            t._parse(_frame(429, counter=c % 256))
            c += step
        s = t.snapshot()
        assert s["counter_step"] == step and s["dropped_frames"] == 0
        t._parse(_frame(429, counter=(c + 2 * step) % 256))   # two missing
        assert t.snapshot()["dropped_frames"] == 2

    def test_the_fr20_counter_as_captured_on_site_loses_nothing(self):
        """11 Dec 2026, v3.8.1.1: frames every ~102 ms, counter +2 on 57 of
        59 steps and +1 on two. It is a clock tick, not a sequence number."""
        t = Telemetry()
        c = 0x34
        for i in range(60):
            t._parse(_frame(429, counter=c % 256))
            c += 1 if i in (21, 47) else 2
        s = t.snapshot()
        assert s["counter_step"] == 2 and s["dropped_frames"] == 0
        t._parse(_frame(429, counter=(c + 2) % 256))     # one frame missing
        assert t.snapshot()["dropped_frames"] == 1

    def test_health_shows_the_step_and_the_rate_from_a_live_stream(self):
        with FakeController(frame_len=429, counter_step=2,
                            stream_hz=50.0) as robot:
            t = Telemetry(robot.host, port=robot.stream_port)
            t.start()
            try:
                assert _wait(lambda: t.snapshot().get("counter_step") == 2)
                s = t.snapshot()
                assert s["dropped_frames"] == 0 and s["frame_hz"] > 5
            finally:
                t.close()

    def test_a_counter_that_never_moves_says_nothing_about_loss(self):
        t = Telemetry()
        for _ in range(40):
            t._parse(_frame(433, counter=7))
        s = t.snapshot()
        assert s["counter_step"] == 0 and s["dropped_frames"] is None

    def test_a_counter_with_no_pattern_is_reported_as_unknown(self):
        t = Telemetry()
        for c in (0, 1, 5, 6, 40, 41, 90, 93, 94, 150, 151, 200, 207, 208,
                  3, 4, 60, 61, 120, 121, 180, 185, 186, 240, 250):
            t._parse(_frame(433, counter=c))
        s = t.snapshot()
        assert s["counter_step"] is None and s["dropped_frames"] is None

    def test_a_snapshot_knows_its_age(self):
        t = Telemetry(fresh_s=0.2)
        assert t.snapshot()["fresh"] is False and t.snapshot()["age_s"] is None
        t._parse(_frame(433))
        t._set(connected=True)
        assert t.snapshot()["fresh"] is True
        time.sleep(0.3)
        s = t.snapshot()
        assert s["fresh"] is False and s["age_s"] >= 0.3

    def test_raw_frames_are_kept_for_an_unknown_layout(self):
        t = Telemetry()
        t._parse(_frame(500))
        (raw,) = t.raw_frames()
        assert raw["len"] == 500 and raw["hex"].startswith("5a5a")
        assert t.snapshot()["joints"] is None


# ------------------------------------------------------------------- status
class TestTheStatusDocument:
    def test_stale_is_unknown_for_every_value(self):
        snap = {"connected": True, "fresh": False, "age_s": 4.0,
                "frame_len": 429, "trust": frames.base_trust(429),
                "status": {"robot_mode": 1, "estop": 0, "digital_out": 8,
                           "main_errcode": 0, "sub_errcode": 0,
                           "motion_done": 1},
                "joints": [0] * 6, "tcp": [0] * 6, "program_state": 1}
        d = robot_status(snap, last_set_mode="manual")
        for k in ("mode", "estop", "program_state", "fault",
                  "moving", "digital_outputs"):
            assert d[k]["value"] is None, k
        assert d["position"]["joints"] is None

    def test_unconfirmed_fields_are_shown_and_labelled(self, client, robot):
        d = client.get(STATUS).json()
        assert d["fresh"] is True and d["frame_len"] == robot.frame_len
        assert d["mode"]["value"] == "manual"
        assert d["mode"]["trust"] == "documented"
        assert "not yet confirmed" in d["mode"]["why"]
        assert d["estop"]["value"] is False
        assert d["position"]["trust"] == "checked"
        assert d["enabled"]["value"] is None and d["enabled"]["why"]
        assert d["safety_inputs"]["value"] is None

    def test_the_mode_is_confirmed_by_ordinary_use(self, client):
        _confirm_mode(client)
        d = client.get("/api/v1/robot/mode").json()
        assert (d["mode"], d["source"]) == ("manual", "telemetry-8083")
        s = client.get(STATUS).json()["mode"]
        assert s["trust"] == "confirmed" and s["agrees"] is True

    def test_the_safe_output_is_listed_with_its_live_value(self, client, robot):
        robot.state.do[3] = 1
        assert _wait(lambda: client.get(STATUS).json()
                     ["safe_outputs"][0]["value"] == 1)
        row = client.get(STATUS).json()["safe_outputs"][0]
        assert row["name"] == "sander" and row["safe"] is False

    def test_the_layout_route_shows_offsets_trust_and_evidence(self, client):
        _confirm_mode(client)
        d = client.get("/api/v1/telemetry/layout").json()
        mode = next(f for f in d["fields"] if f["field"] == "robot_mode")
        assert mode["offset"] == 7
        assert d["trust"]["robot_mode"] == "confirmed"
        assert set(d["evidence"]["keys"]["robot_mode"]["followed"]) == {"0", "1"}

    def test_raw_frames_are_served(self, client, robot):
        assert _wait(lambda: app_mod.telemetry.snapshot()["frames"] >= 2)
        d = client.get("/api/v1/telemetry/raw?n=2").json()
        assert [f["len"] for f in d["frames"]] == [robot.frame_len] * 2


class TestAFirmwareWhoseModeByteNeverMoves:
    def test_it_is_never_taken_for_automatic(self):
        with FakeController(frame_len=429, report_mode=False) as fake:
            time.sleep(0.15)
            app_mod.create_app(_settings(fake))
            with TestClient(app_mod.app) as c:
                for _ in range(3):
                    c.put("/api/v1/robot/mode", json={"mode": "manual"})
                    time.sleep(1.8)
                d = c.get(STATUS).json()["mode"]
                assert d["trust"] == "contradicted" and d["value"] is None
                m = c.get("/api/v1/robot/mode").json()
                assert (m["mode"], m["source"]) == (
                    "manual", "last-set-by-gateway")
                # And it does not get in the way of a jog.
                c.post("/api/v1/robot/enable",
                       json={"enable": True, "confirm": True})
                assert c.post(JOG, json=A_JOG).status_code == 200


# -------------------------------------------------------------- motion guard
class TestTheMotionGuard:
    def test_a_jog_passes_on_a_healthy_stream(self, client):
        assert client.post(JOG, json=A_JOG).status_code == 200

    def test_a_frozen_stream_refuses_a_jog_but_never_a_stop(self, client, robot):
        robot.stream_period = 30.0
        assert _wait(lambda: not app_mod.telemetry.snapshot()["fresh"])
        r = client.post(JOG, json=A_JOG)
        assert r.status_code == 409 and "position is unknown" in r.json()["detail"]
        r = client.post("/api/v1/motion/jog/linear",
                        json={"axis": 3, "direction": 1, "step": 5, "vel": 5})
        assert r.status_code == 409
        robot.calls.clear()
        s = client.post("/api/v1/motion/stop")
        assert s.status_code == 200 and s.json()["confirmed"] is None
        assert "StopMotion" in [n for n, _ in robot.calls]

    def test_a_mode_changed_at_the_pendant_refuses_until_taken_back(
            self, client, robot):
        _confirm_mode(client)
        assert client.post(JOG, json=A_JOG).status_code == 200
        time.sleep(1.1)
        robot.state.manual_mode = False          # someone at the pendant
        assert _wait(lambda: app_mod.telemetry.snapshot()
                     ["status"]["robot_mode"] == 0)
        r = client.post(JOG, json=A_JOG)
        assert r.status_code == 409 and "pendant" in r.json()["detail"]
        assert client.post("/api/v1/motion/stop").status_code == 200
        client.put("/api/v1/robot/mode", json={"mode": "manual"})
        assert _wait(lambda: app_mod.telemetry.snapshot()
                     ["status"]["robot_mode"] == 1)
        assert client.post(JOG, json=A_JOG).status_code == 200

    def test_an_unconfirmed_mode_byte_refuses_nothing(self, client, robot):
        client.put("/api/v1/robot/mode", json={"mode": "manual"})
        time.sleep(1.2)
        robot.state.manual_mode = False
        time.sleep(0.3)
        assert client.post(JOG, json=A_JOG).status_code == 200

    def test_an_attested_estop_refuses_a_jog(self, client, robot):
        url = "/api/v1/telemetry/trust/estop/attest"
        body = {"who": "Alex", "note": "pressed it, the display followed"}
        assert client.post(url, json=body).status_code == 400
        r = client.post(url, json={**body, "confirm": True})
        assert r.json() == {"key": "estop", "trust": "confirmed"}
        assert client.post(JOG, json=A_JOG).status_code == 200
        robot.state.estop = True
        assert _wait(lambda: app_mod.telemetry.snapshot()["status"]["estop"])
        r = client.post(JOG, json=A_JOG)
        assert r.status_code == 409 and "E-stop" in r.json()["detail"]
        assert "never resets" in r.json()["detail"]
        assert client.get(STATUS).json()["estop"]["value"] is True

    def test_drag_mode_refuses(self):
        snap = {"connected": True, "fresh": True, "joints": [0] * 6,
                "trust": {"robot_mode": "confirmed"},
                "status": {"robot_mode": 2}, "ts": time.time()}
        assert "drag" in motion_refusal(snap, last_set_mode=None)

    def test_the_frame_catching_up_after_a_mode_change_is_not_a_person(self):
        now = time.time()
        snap = {"connected": True, "fresh": True, "joints": [0] * 6,
                "trust": {"robot_mode": "confirmed"},
                "status": {"robot_mode": 0}, "ts": now}
        assert motion_refusal(snap, last_set_mode="manual",
                              last_set_mode_at=now - 0.1) is None
        assert "pendant" in motion_refusal(snap, last_set_mode="manual",
                                           last_set_mode_at=now - 5)

    def test_a_frame_with_no_layout_refuses_and_health_says_why(self):
        with FakeController(frame_len=421) as fake:
            time.sleep(0.15)
            app_mod.create_app(_settings(fake))
            with TestClient(app_mod.app) as c:
                assert _wait(lambda: app_mod.telemetry.snapshot()
                             .get("frame_len") == 421)
                assert c.post(JOG, json=A_JOG).status_code == 409
                w = " ".join(c.get("/api/v1/system/health").json()["warnings"])
                assert "421-byte status frame that has no layout" in w


class TestTheCrossCheck:
    def test_matching_positions_are_recorded(self, client, robot):
        assert _cross_check().startswith("compared")
        ev = app_mod.telemetry.trust.evidence(robot.frame_len)
        # At least one: the gateway's own periodic comparison may have run
        # in the same moment.
        assert ev["keys"]["joints"]["matches"] >= 1

    def test_three_disagreements_make_the_position_unknown(
            self, client, robot, monkeypatch):
        real = app_mod.driver._call

        def shifted(method, *a, **kw):
            r = real(method, *a, **kw)
            if method == "GetActualJointPosDegree":
                r = [r[0], *[v + 3.0 for v in r[1:]]]
            return r

        monkeypatch.setattr(app_mod.driver, "_call", shifted)
        for _ in range(3):
            assert _cross_check().startswith("compared")
        assert _wait(lambda: app_mod.telemetry.snapshot()["joints"] is None)
        r = client.post(JOG, json=A_JOG)
        assert r.status_code == 409 and "contradicted" in r.json()["detail"]
        w = " ".join(client.get("/api/v1/system/health").json()["warnings"])
        assert "did NOT agree" in w and "joints" in w

    def test_a_moving_arm_is_not_compared(self, client, robot):
        client.post(JOG, json={**A_JOG, "step": 10.0, "vel": 5.0})
        assert _wait(lambda: robot.state.moving)
        assert "moving" in _cross_check()

    def test_an_arm_that_starts_to_move_while_it_is_asked_is_not_compared(
            self, client, robot, monkeypatch):
        """The frame after the answers must have come in after them. One
        that came in while the controller was still answering shows the arm
        as it stood before, and an arm that started to move in between
        would count against the frame. The stream and the controller are
        scripted here, frame by frame, so that the order is the test's."""
        base = app_mod.telemetry.snapshot()
        n, still = base["frames"], list(base["raw_joints"])
        moved = [still[0] + 3.0, *still[1:]]
        shows = [{"frames": n, "raw_joints": still},
                 {"frames": n + 1, "raw_joints": still},
                 {"frames": n + 2, "raw_joints": moved}]
        at = {"frame": 0}

        def snapshot():
            shown = {**base, "fresh": True, **shows[at["frame"]]}
            if at["frame"] == 1:
                at["frame"] = 2     # whoever looks again sees the next one
            return shown

        def call(method, *a, **kw):
            at["frame"] = 1         # it comes in while the controller works
            if method == "GetActualJointPosDegree":
                return [0, *moved]
            assert method == "GetActualTCPPose", method
            return [0, *base["raw_tcp"]]

        def counted():
            keys = app_mod.telemetry.trust.evidence(
                robot.frame_len).get("keys", {})
            return {k: (keys.get(k, {}).get("matches", 0),
                        keys.get(k, {}).get("mismatches", 0))
                    for k in ("joints", "tcp")}

        was = counted()
        monkeypatch.setattr(app_mod.telemetry, "snapshot", snapshot)
        monkeypatch.setattr(app_mod.driver, "_call", call)
        monkeypatch.setattr(app_mod.driver, "busy", lambda: False)
        assert app_mod._cross_check_once() == "skipped: the arm is moving"
        assert counted() == was


# --------------------------------------------------------------------- stop
class TestTheStopSaysWhetherTheSanderIsOff:
    def test_sander_off_goes_out_before_anything_else(self, client, robot):
        robot.state.do[3] = 1
        robot.calls.clear()
        client.post("/api/v1/motion/stop")
        names = [n for n, _ in robot.calls if not n.startswith("Get")]
        assert _first_command(robot) == ("SetDO", (3, 0))
        assert names.index("SetDO") < names.index("StopMotion")
        assert robot.state.do[3] == 0

    def test_unconfirmed_readback_is_unknown_not_off(self, client, robot):
        robot.state.do[3] = 1
        d = client.post("/api/v1/motion/stop").json()
        assert d["outputs_confirmed"] is None
        (row,) = d["outputs"]
        assert row["read"] == 0 and row["confirmed"] is None
        assert "proves nothing yet" in row["why"]

    def test_a_value_from_before_the_command_is_not_the_readback(self):
        """A frame that left the controller before the output command can
        arrive after the stop was asked for. Reading it as the result
        reported an output that had just been switched off as still on,
        and it did so only now and then."""
        from fws import frames
        from fws.config import SafeOutput
        from fws.stopping import confirm_outputs

        class Stream:
            def __init__(self, level):
                self.n, self.level = 0, level

            def snapshot(self):
                self.n += 1
                return {"fresh": True, "ts": time.time() + 1,
                        "trust": {"digital_out": self.level},
                        "status": {"digital_out": 8 if self.n < 3 else 0}}

        out = SafeOutput(kind="digital", index=3, safe_value=0)
        untrusted = "not-" + frames.TRUSTED[0]
        d = confirm_outputs(Stream(untrusted), [out], time.time())
        assert d["outputs"][0]["read"] == 0
        assert d["outputs"][0]["confirmed"] is None and d["confirmed"] is None
        assert "_safe" not in d["outputs"][0]
        trusted = frames.TRUSTED[0]
        d = confirm_outputs(Stream(trusted), [out], time.time())
        assert d["outputs"][0]["read"] == 0 and d["confirmed"] is True

    def test_confirmed_readback_confirms_off(self, client, robot):
        _confirm_outputs(client)
        robot.state.do[3] = 1
        for url in ("/api/v1/motion/stop", "/api/v1/safety/stop"):
            d = client.post(url).json()
            assert d["outputs_confirmed"] is True, url
            assert d["outputs"][0]["read"] == 0

    def test_an_output_that_stays_on_is_reported_as_still_on(
            self, client, robot):
        _confirm_outputs(client)
        robot.state.do[3] = 1
        robot.fail_once("SetDO", times=2)
        d = client.post("/api/v1/motion/stop").json()
        assert d["ok"] is False
        assert d["outputs_confirmed"] is False
        assert d["outputs"][0]["read"] == 1

    def test_a_frozen_stream_confirms_nothing(self, client, robot):
        _confirm_outputs(client)
        robot.stream_period = 30.0
        assert _wait(lambda: not app_mod.telemetry.snapshot()["fresh"])
        d = client.post("/api/v1/motion/stop").json()
        assert d["outputs_confirmed"] is None and d["confirmed"] is None

    def test_the_watchdog_records_what_it_read_back(self, client, robot):
        _confirm_outputs(client)
        robot.state.do[3] = 1
        lease = app_mod.control.acquire("panel", ["motion"])
        robot.calls.clear()
        app_mod._on_lease_lapse("lease expired without renewal", lease)
        assert _first_command(robot) == ("SetDO", (3, 0))
        ev = next(e for e in client.get("/api/v1/events").json()["events"]
                  if e["action"] == "watchdog.stop")
        assert ev["outputs_confirmed"] is True


class TestASanderOnTheToolFlange:
    def test_a_tool_output_is_switched_first_and_read_back(self):
        tool = [{"kind": "tool_digital", "index": 1, "safe_value": 0,
                 "name": "sander"}]
        with FakeController(frame_len=429) as fake:
            time.sleep(0.15)
            app_mod.create_app(_settings(fake, **{"safety.safe_outputs": tool}))
            with TestClient(app_mod.app) as c:
                assert _wait(lambda: app_mod.telemetry.snapshot()["fresh"])
                trust = app_mod.telemetry.trust
                for v in (1, 0):
                    trust.observe_command("SetToolDO", (1, v, 0, 0), 0)
                    fake.state.tool_do[1] = v
                    time.sleep(0.3)
                assert trust.level(429, "tool_do") == "confirmed"
                fake.state.tool_do[1] = 1
                fake.calls.clear()
                d = c.post("/api/v1/motion/stop").json()
                assert _first_command(fake) == ("SetToolDO", (1, 0))
                assert d["outputs_confirmed"] is True
                row = c.get(STATUS).json()["safe_outputs"][0]
                assert (row["kind"], row["value"], row["safe"]) == (
                    "tool_digital", 0, True)


class TestTheGatewayGoingAway:
    def test_a_clean_shutdown_with_a_lease_stops_the_cell(self, robot):
        app_mod.create_app(_settings(robot))
        app_mod.control._leases.clear()
        with TestClient(app_mod.app):
            app_mod.control.acquire("panel", ["motion"])
            robot.state.do[3] = 1
            assert _wait(lambda: app_mod.capabilities.probed_at is not None)
            robot.calls.clear()
        names = [n for n, _ in robot.calls]
        assert _first_command(robot) == ("SetDO", (3, 0))
        assert "StopMotion" in names and robot.state.do[3] == 0
        app_mod.control._leases.clear()

    def test_a_clean_shutdown_with_nobody_driving_stops_nothing(self, robot):
        app_mod.create_app(_settings(robot))
        app_mod.control._leases.clear()
        with TestClient(app_mod.app):
            robot.calls.clear()
        assert "StopMotion" not in [n for n, _ in robot.calls]

    def test_the_controller_watchdog_is_off_until_someone_sets_it(
            self, client):
        d = client.get("/api/v1/safety/controller-watchdog").json()
        assert d["supported"] is True and d["enabled"] is False
        w = " ".join(client.get("/api/v1/system/health").json()["warnings"])
        assert "stop on lost communication is OFF" in w

    def test_setting_it_needs_a_reason_and_disabling_needs_a_confirm(
            self, client, robot):
        url = "/api/v1/safety/controller-watchdog"
        assert client.put(url, json={"enable": True}).status_code == 422
        r = client.put(url, json={"enable": True, "confirm_ms": 300,
                                  "reason": "supervised test"})
        assert r.json()["now"]["enabled"] is True
        assert ("SetRobotStopOnComDisc", (1, 1, 300)) in robot.calls
        r = client.put(url, json={"enable": False, "reason": "end of test"})
        assert r.status_code == 400
        w = " ".join(client.get("/api/v1/system/health").json()["warnings"])
        assert "lost communication" not in w

    def test_a_vanished_gateway_is_stopped_by_the_controller(self, robot):
        """The gateway dies without a word: no shutdown hook, no lease
        lapse. Only the controller is left to act."""
        app_mod.create_app(_settings(robot, **{"safety.stop_on_shutdown": False}))
        app_mod.control._leases.clear()
        with TestClient(app_mod.app) as c:
            c.put("/api/v1/safety/controller-watchdog",
                  json={"enable": True, "confirm_ms": 200, "reason": "bench test"})
            c.put("/api/v1/safety/output-reset",
                  json={"reset": True, "reason": "bench test"})
            robot.state.do[3] = 1
            robot.state.program_state = 2
            robot.calls.clear()
            app_mod.telemetry.close()            # the stream just ends
            assert _wait(lambda: robot.comms_loss_stops == 1)
            assert robot.state.program_state == 1
            assert robot.state.do[3] == 0, "the sander must go off with it"
            assert "SetDO" not in [n for n, _ in robot.calls], (
                "nothing from the gateway did this")

    def test_without_output_reset_the_controller_stop_leaves_the_sander_on(
            self, robot):
        app_mod.create_app(_settings(robot, **{"safety.stop_on_shutdown": False}))
        with TestClient(app_mod.app) as c:
            c.put("/api/v1/safety/controller-watchdog",
                  json={"enable": True, "confirm_ms": 200, "reason": "bench test"})
            robot.state.do[3] = 1
            app_mod.telemetry.close()
            assert _wait(lambda: robot.comms_loss_stops == 1)
            assert robot.state.do[3] == 1

    def test_a_reconnect_inside_the_confirm_time_stops_nothing(self, robot):
        app_mod.create_app(_settings(robot, **{"safety.stop_on_shutdown": False}))
        with TestClient(app_mod.app) as c:
            c.put("/api/v1/safety/controller-watchdog",
                  json={"enable": True, "confirm_ms": 1500, "reason": "bench test"})
            app_mod.telemetry.close()
            time.sleep(0.3)
            again = Telemetry(robot.host, port=robot.stream_port)
            again.start()
            time.sleep(1.6)
            again.close()
            assert robot.comms_loss_stops == 0

    def test_a_firmware_without_the_watchdog_says_so(self):
        with FakeController(frame_len=429, has_comms_watchdog=False) as fake:
            time.sleep(0.15)
            app_mod.create_app(_settings(fake))
            with TestClient(app_mod.app) as c:
                d = c.get("/api/v1/safety/controller-watchdog").json()
                assert d["supported"] is False
                r = c.put("/api/v1/safety/controller-watchdog",
                          json={"enable": True, "reason": "supervised test"})
                assert r.status_code == 501
                w = " ".join(c.get("/api/v1/system/health").json()["warnings"])
                assert "no controller-side stop" in w


class TestTheCrossCheckStaysOffTheWireDuringARun:
    """Its two controller calls held the connection during runs; the result
    was thrown away anyway because a running program moves the arm."""

    def test_a_running_program_is_not_cross_checked(self, client, robot,
                                                     monkeypatch):
        sent = []
        real = app_mod.driver._call

        def spy(method, *a, **kw):
            sent.append(method)
            return real(method, *a, **kw)

        with robot._lock:
            robot.state.program_state = 2
        try:
            assert _wait(lambda: app_mod.telemetry.snapshot()
                         .get("program_state") == 2)
            monkeypatch.setattr(app_mod.driver, "_call", spy)
            assert _cross_check() == "skipped: a program is running"
            assert "GetActualJointPosDegree" not in sent
        finally:
            with robot._lock:
                robot.state.program_state = 1
