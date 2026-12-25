"""The CNDE status channel (TCP 20005), against the fake's CNDE server.

The protocol is the vendor's (manual RobotCommunication/cnde_*.html, and the
CNDE clients in the vendor's 4.0.2 SDKs). The fake follows them; it has not
been compared with a real 20005 feed yet, which is why 8083 stays the
default source until it has (docs/cnde.md)."""
from __future__ import annotations

import socket
import struct
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import cnde, frames
from fws import config as config_mod
from fws.testing import FakeController


def _wait(pred, timeout=3.0, what="condition"):
    deadline = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.02)


# ----------------------------------------------------------------- framing
class TestFraming:
    def test_pack_matches_the_manual(self):
        f = cnde.pack(cnde.T_OUTPUT_CONFIG, b"\x32\x00ab", count=7)
        assert f[:2] == b"\x5a\x5a" and f[-2:] == b"\xa5\xa5"
        assert f[2] == 7 and f[3] == 1
        assert struct.unpack_from("<H", f, 4)[0] == 4

    def test_the_splitter_reassembles_frames_cut_anywhere(self):
        frames_in = [cnde.pack(cnde.T_DATA, bytes([i]) * (i + 1))
                     for i in range(5)]
        stream = b"junk" + b"".join(frames_in)
        sp, got = cnde.Splitter(), []
        for i in range(0, len(stream), 3):
            got += sp.feed(stream[i:i + 3])
        assert [d for _c, _t, d in got] == [bytes([i]) * (i + 1)
                                            for i in range(5)]

    def test_a_frame_with_a_bad_tail_is_dropped_and_counted(self):
        good = cnde.pack(cnde.T_DATA, b"abc")
        bad = good[:-1] + b"\x00"
        sp = cnde.Splitter()
        got = sp.feed(bad + good)
        assert [d for _c, _t, d in got] == [b"abc"]
        assert sp.bad == 1

    @pytest.mark.parametrize("wire,size", [
        ("UINT8", 1), ("INT32", 4), ("DOUBLE_6", 48), ("UINT8_256", 256),
        ("DOUBLE,DOUBLE", 16), ("FLOAT", 4), ("UINT16_8", 16)])
    def test_type_sizes(self, wire, size):
        assert cnde.type_size(wire) == size

    def test_an_unknown_type_cannot_be_sized(self):
        assert cnde.type_size("STRUCT") is None
        with pytest.raises(ValueError):
            cnde.Decoder((cnde.Field("x", "STRUCT", "x"),))


class TestDecoding:
    FIELDS = (cnde.Field("program_state", "UINT8", "program_state"),
              cnde.Field("actual_joint_pos", "DOUBLE_6", "joints"),
              cnde.Field("cur_lua_file_name", "UINT8_256", "program_file"))

    def _data(self):
        name = b"/fruser/sand.lua"
        return (bytes([2]) + struct.pack("<6d", 1, 2, 3, 4, 5, 6)
                + name + bytes(256 - len(name)))

    def test_fields_come_out_in_the_configured_order(self):
        d = cnde.Decoder(self.FIELDS).decode(self._data())
        assert d == {"program_state": 2,
                     "joints": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
                     "program_file": "/fruser/sand.lua",
                     "program_file_cut": False}

    def test_a_name_that_fills_its_field_may_be_cut(self):
        """The FR20 (3.9.8) sent cur_lua_file_name 20 bytes wide, with no
        terminator: "/fruser/miss_test7.l"."""
        fields = (cnde.Field("cur_lua_file_name", "UINT8_20", "program_file"),)
        d = cnde.Decoder(fields).decode(b"/fruser/miss_test7.lua"[:20])
        assert d == {"program_file": "/fruser/miss_test7.l",
                     "program_file_cut": True}

    @pytest.mark.parametrize("cut", [-1, 1])
    def test_a_frame_of_the_wrong_size_is_not_read(self, cut):
        data = self._data()
        data = data[:cut] if cut < 0 else data + b"\x00"
        assert cnde.Decoder(self.FIELDS).decode(data) is None

    def test_the_controllers_types_win_over_the_table(self):
        fields, notes = cnde.reconcile(self.FIELDS, "UINT8,DOUBLE_6,UINT8_256")
        assert fields == self.FIELDS and notes == []
        fields, notes = cnde.reconcile(self.FIELDS, "INT32,DOUBLE_6,UINT8_256")
        assert fields[0].wire == "INT32"
        assert "program_state" in notes[0]

    def test_a_reply_that_does_not_line_up_leaves_the_table(self):
        fields, notes = cnde.reconcile(self.FIELDS, "UINT8,DOUBLE")
        assert fields == self.FIELDS and notes

    def test_refused_names_are_found_as_whole_words(self):
        text = "NOT_FOUND:line_number"
        f = (cnde.Field("line_number", "INT32", "a"),
             cnde.Field("number", "INT32", "b"))
        assert cnde.refused_names(text, f) == {"line_number"}


# ------------------------------------------------------------ against fake
@pytest.fixture
def fake():
    with FakeController.for_release("v3.9.8", jog_start_latency_s=0.05,
                                    transfer_port_delay_s=0.05) as c:
        yield c


@pytest.fixture
def reader(fake):
    r = cnde.CndeTelemetry(fake.host, fake.cnde_port, period_ms=20)
    r.start()
    _wait(lambda: r.snapshot()["fresh"], what="a fresh CNDE frame")
    yield r
    r.close()


class TestTheReader:
    def test_releases_from_395_offer_cnde(self):
        assert FakeController.for_release("v3.9.5").has_cnde
        assert not FakeController.for_release("v3.9.4").has_cnde

    def test_it_asks_for_every_field_by_name(self, reader, fake):
        period, names = fake.cnde_configs[-1]
        assert period == 20
        assert names == [f.cnde for f in cnde.DEFAULT_FIELDS]

    def test_values_follow_the_controller(self, reader, fake):
        fake.state.joints = [10.0, -80.0, 85.0, -95.0, -90.0, 5.0]
        fake.state.program_state = 2
        fake.state.do = {0: 1, 9: 1}
        fake.state.current_line = 42
        _wait(lambda: reader.snapshot()["program_state"] == 2)
        s = reader.snapshot()
        assert s["joints"][0] == pytest.approx(10.0)
        assert s["status"]["digital_out"] == (1 << 9) | 1
        assert s["status"]["prog_cur_line"] == 42
        assert s["raw_program_state"] == 2  # the cross-check skips on it
        assert s["source"] == "cnde"

    def test_named_fields_are_trusted_from_the_first_frame(self, reader):
        t = reader.snapshot()["trust"]
        for key in ("joints", "tcp", "program_state", "estop", "robot_mode",
                    "digital_out", "error_codes"):
            assert t[key] == frames.NAMED, key
        assert frames.NAMED in frames.TRUSTED

    def test_force_and_torque_wait_for_a_person(self, reader, fake):
        """Their units have not been compared on a real arm yet."""
        fake.state.ft = [1.0, 2.0, 3.0, 0.1, 0.2, 0.3]
        _wait(lambda: (reader.snapshot().get("ft_unconfirmed") or [0])[0]
              == 1.0)
        s = reader.snapshot()
        assert s["trust"]["ft"] == frames.DOCUMENTED
        assert s["ft"] is None and s["joint_torque"] is None
        reader.trust.attest(None, "ft", "Alex", "pushed the tool")
        _wait(lambda: reader.snapshot()["ft"] is not None)
        assert reader.snapshot()["trust"]["ft"] == frames.CONFIRMED
        assert reader.snapshot()["ft_unconfirmed"] is None

    def test_an_attestation_survives_a_restart(self, fake, tmp_path):
        path = tmp_path / "cnde_trust.json"
        cnde.CndeTrust(path).attest(None, "ft", "Alex", "pushed the tool")
        assert cnde.CndeTrust(path).level(None, "ft") == frames.CONFIRMED
        t = cnde.CndeTrust(path)
        t.forget(None, "ft")
        assert cnde.CndeTrust(path).level(None, "ft") == frames.DOCUMENTED

    def test_the_program_file_name_is_whole(self, reader, fake):
        fake.state.loaded_program = "/fruser/" + "x" * 40 + ".lua"
        _wait(lambda: (reader.snapshot().get("program_file") or "")
              .endswith(".lua"))
        assert len(reader.snapshot()["program_file"]) == 52

    def test_newer_fields_the_controller_refuses_are_dropped(self, fake):
        fake.cnde_unknown = {"line_number", "cur_lua_file_name"}
        r = cnde.CndeTelemetry(fake.host, fake.cnde_port, period_ms=20)
        r.start()
        try:
            _wait(lambda: r.snapshot()["fresh"])
            s = r.snapshot()
            assert s["refused_fields"] == ["cur_lua_file_name", "line_number"]
            assert s["joints"] is not None
            assert s["status"]["prog_cur_line"] is None
        finally:
            r.close()

    def test_a_short_data_frame_is_dropped_not_read(self, reader, fake):
        before = reader.snapshot()["bad_frames"]
        # A frame of the wrong size, straight into the reader.
        dec = cnde.Decoder(cnde.DEFAULT_FIELDS)
        reader._on_data(dec, b"\x02" * (dec.size - 1))
        s = reader.snapshot()
        assert s["bad_frames"] == before + 1
        assert "dropped" in s["error"]

    def test_it_reconnects_after_the_controller_drops_it(self, reader, fake):
        sock = reader._sock
        assert sock is not None
        sock.shutdown(socket.SHUT_RDWR)
        _wait(lambda: not reader.snapshot()["connected"], what="disconnect")
        _wait(lambda: reader.snapshot()["fresh"], timeout=6.0,
              what="reconnect")

    def test_several_clients_may_read_at_once(self, reader, fake):
        out = cnde.probe(fake.host, fake.cnde_port)
        assert out["available"] is True
        assert reader.snapshot()["fresh"]

    def test_a_mismatch_streak_contradicts_a_field(self, reader):
        for _ in range(3):
            reader.trust.compare(None, "joints", False, detail="test")
        _wait(lambda: reader.snapshot()["trust"]["joints"]
              == frames.CONTRADICTED)
        assert reader.snapshot()["joints"] is None


class TestProbe:
    def test_an_older_release_has_no_cnde(self):
        with FakeController.for_release("v3.9.4") as old:
            out = cnde.probe(old.host, old.cnde_port, timeout_s=1.0)
        assert out["available"] is False and out["error"]

    def test_nothing_listening(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        out = cnde.probe("127.0.0.1", port, timeout_s=0.5)
        assert out["available"] is False


class TestAuto:
    def _auto(self, c, decide_s=2.0, **kw):
        from fws.telemetry import Telemetry
        a = cnde.AutoTelemetry(
            cnde.CndeTelemetry(c.host, c.cnde_port, period_ms=20,
                               connect_timeout_s=0.5),
            lambda: Telemetry(c.host, port=c.stream_port), decide_s=decide_s,
            **kw)
        a.start()
        return a

    def test_it_uses_cnde_when_offered(self, fake):
        a = self._auto(fake)
        try:
            _wait(lambda: a.decision == "cnde")
            _wait(lambda: a.snapshot()["fresh"])
            assert a.snapshot()["source"] == "cnde"
        finally:
            a.close()

    def test_a_closed_port_falls_back_without_waiting(self):
        """Nothing listening is an answer; the 6 s window is for a
        controller that is slow to reply, not for one that refuses."""
        from fws.telemetry import Telemetry
        with FakeController.for_release("v3.8.5.1") as old:
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            closed = s.getsockname()[1]
            s.close()
            a = cnde.AutoTelemetry(
                cnde.CndeTelemetry(old.host, closed, connect_timeout_s=0.5),
                lambda: Telemetry(old.host, port=old.stream_port),
                decide_s=30.0)
            a.start()
            try:
                t0 = time.monotonic()
                _wait(lambda: a.decision == "8083", timeout=8.0)
                assert time.monotonic() - t0 < 6.0
            finally:
                a.close()

    def test_it_falls_back_to_8083_without_cnde(self):
        with FakeController.for_release("v3.8.5.1") as old:
            a = self._auto(old, decide_s=1.0)
            try:
                _wait(lambda: a.decision == "8083", timeout=4.0)
                _wait(lambda: a.snapshot()["fresh"], timeout=4.0)
                s = a.snapshot()
                assert s["source"] == "8083" and s["frame_len"] == 433
            finally:
                a.close()


class TestAutoWhenTheControllerComesLater:
    """The choice is not made on a controller that is not there.

    A gateway that starts before its controller answers (a power cut that
    took both, a cable, a controller still starting) used to settle on the
    8083 frame after 6 s, for the life of the process: about 10 Hz where the
    controller offers 125, until somebody restarted the gateway. Seen on an
    FR20 cell on 24 Dec 2026."""

    def _auto(self, c, **kw):
        from fws.telemetry import Telemetry
        kw.setdefault("decide_s", 0.5)
        kw.setdefault("ask_again_s", 0.2)
        a = cnde.AutoTelemetry(
            cnde.CndeTelemetry(c.host, c.cnde_port, period_ms=20,
                               connect_timeout_s=0.5),
            lambda: Telemetry(c.host, port=c.stream_port), **kw)
        a.start()
        return a

    def _standing_in(self, a):
        _wait(lambda: a.decision == "8083", timeout=6.0,
              what="the 8083 frame standing in")
        _wait(lambda: a.snapshot()["fresh"], timeout=6.0,
              what="a fresh 8083 frame")

    def test_cnde_is_taken_when_the_controller_offers_it_later(self):
        with FakeController.for_release("v3.9.8", has_cnde=False) as c:
            a = self._auto(c)
            try:
                self._standing_in(a)
                assert a.snapshot()["source"] == "8083"
                c.has_cnde = True
                _wait(lambda: a.decision == "cnde", timeout=6.0,
                      what="CNDE to be taken")
                s = a.snapshot()
                assert s["source"] == "cnde" and s["fresh"]
                assert s["joints"] is not None
            finally:
                a.close()

    def test_status_never_goes_stale_at_the_switch(self):
        """CNDE becomes the source once it has a fresh frame, not before:
        a client of /ws/state sees no hole where the two meet."""
        with FakeController.for_release("v3.9.8", has_cnde=False) as c:
            a = self._auto(c)
            try:
                self._standing_in(a)
                c.has_cnde = True
                stale = []
                deadline = time.monotonic() + 6.0
                while a.decision != "cnde":
                    assert time.monotonic() < deadline, "CNDE was not taken"
                    s = a.snapshot()
                    if not s["fresh"]:
                        stale.append((s["source"], s.get("age_s")))
                    time.sleep(0.005)
                assert a.snapshot()["fresh"]
                assert stale == []
            finally:
                a.close()

    def test_cnde_is_not_the_source_before_its_first_fresh_frame(self):
        """Accepted is not yet read. Between the two the CNDE reader has
        nothing to show, and the 8083 frame goes on being the source."""

        class Reader:
            def __init__(self, source):
                self.source, self.fresh, self.closed = source, False, False
                self.ever_configured, self.refused, self.port = False, 0, 1
                self.retry_s = 0.25

            def start(self):
                pass

            def close(self):
                self.closed = True

            def snapshot(self):
                return {"fresh": self.fresh, "error": None}

        asked, frame = Reader("cnde"), Reader("8083")
        frame.fresh = True
        a = cnde.AutoTelemetry(asked, lambda: frame, decide_s=0.1,
                               ask_again_s=0.1)
        a.start()
        try:
            _wait(lambda: a.decision == "8083", what="8083 standing in")
            asked.ever_configured = True          # accepted, no frame yet
            time.sleep(0.4)
            s = a.snapshot()
            assert (a.decision, s["source"], s["fresh"]) == ("8083", "8083", True)
            assert not frame.closed
            asked.fresh = True                    # its first frame
            _wait(lambda: a.decision == "cnde", what="CNDE to be taken")
            assert a.snapshot()["source"] == "cnde"
            _wait(lambda: frame.closed, what="the 8083 reader to be closed")
        finally:
            a.close()

    def test_the_8083_connection_is_given_back(self):
        """8083 serves one client. Once CNDE is the source the gateway
        holds no 8083 connection, so the port is free for another reader."""
        with FakeController.for_release("v3.9.8", has_cnde=False) as c:
            a = self._auto(c)
            try:
                self._standing_in(a)
                assert c._stream_client_connected
                c.has_cnde = True
                _wait(lambda: a.decision == "cnde", timeout=6.0)
                _wait(lambda: not c._stream_client_connected, timeout=8.0,
                      what="the 8083 connection to be closed")
            finally:
                a.close()

    def test_a_closed_port_is_asked_again(self):
        """Nothing listening is an answer for now, not for good: the port
        of a controller that is still starting is closed too."""
        from fws.telemetry import Telemetry
        with FakeController.for_release("v3.9.8") as c:
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            closed = s.getsockname()[1]
            s.close()
            reader = cnde.CndeTelemetry(c.host, closed, period_ms=20,
                                        connect_timeout_s=0.5)
            a = cnde.AutoTelemetry(
                reader, lambda: Telemetry(c.host, port=c.stream_port),
                decide_s=30.0, ask_again_s=0.2)
            a.start()
            try:
                self._standing_in(a)
                reader.port = c.cnde_port     # the CNDE service is up now
                _wait(lambda: a.decision == "cnde", timeout=6.0,
                      what="CNDE to be taken")
                assert a.snapshot()["source"] == "cnde"
            finally:
                a.close()

    def test_it_asks_again_at_its_own_pace(self):
        """Four tries a second are for the first seconds of a start. A
        controller without CNDE is asked again every `ask_again_s`."""
        with FakeController.for_release("v3.9.8", has_cnde=False) as c:
            a = self._auto(c, decide_s=0.3, ask_again_s=1.0)
            try:
                self._standing_in(a)
                time.sleep(0.3)               # a try in flight ends
                before = a._cnde.attempts
                time.sleep(1.5)
                assert 1 <= a._cnde.attempts - before <= 2
            finally:
                a.close()

    def test_it_says_why_cnde_is_not_the_source(self):
        with FakeController.for_release("v3.9.8", has_cnde=False) as c:
            a = self._auto(c, ask_again_s=0.5)
            try:
                self._standing_in(a)
                note = a.snapshot()["source_note"]
                assert "CNDE" in note and "0.5 s" in note
                c.has_cnde = True
                _wait(lambda: a.decision == "cnde", timeout=6.0)
                assert a.snapshot()["source_note"] is None
            finally:
                a.close()

    def test_cnde_once_taken_is_never_left(self, fake):
        """A controller that offered CNDE and then stops is a fault to
        show. The gateway does not go to a second channel mid-run."""
        a = self._auto(fake)
        try:
            _wait(lambda: a.decision == "cnde")
            _wait(lambda: a.snapshot()["fresh"])
            fake.has_cnde = False
            a._cnde._sock.shutdown(socket.SHUT_RDWR)
            _wait(lambda: not a.snapshot()["fresh"], what="CNDE gone")
            time.sleep(1.2)
            s = a.snapshot()
            assert s["source"] == "cnde" and a.decision == "cnde"
            assert not s["fresh"]
            assert not fake._stream_client_connected
        finally:
            a.close()


# -------------------------------------------------------------- the gateway
@pytest.fixture
def client(fake, tmp_path):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.cnde_port": fake.cnde_port,
        "robot.telemetry_source": "cnde",
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    with TestClient(app_mod.app) as c:
        app_mod.capabilities.probe()
        app_mod.control._leases.clear()
        _wait(lambda: app_mod.telemetry.snapshot()["fresh"])
        yield c
        app_mod.control._leases.clear()


class TestTheGatewayOnCnde:
    LUA = "-- fws test program, no motion\nlocal x = 1\n"

    def test_a_program_runs_with_no_waiting_for_evidence(self, client, fake):
        """On 8083 the 657-byte frame's positions are only documented until
        three cross-checks agree. CNDE names them, so the run is allowed at
        once."""
        assert client.put("/api/v1/programs/run.lua",
                          json={"content": self.LUA}).status_code == 200
        assert client.post("/api/v1/programs/run.lua/load").status_code == 200
        r = client.post("/api/v1/execution/run", json={"confirm": True})
        assert r.status_code == 200, r.text
        assert r.json()["seen_running"] is True

    def test_the_cross_check_stays_off_the_wire_during_a_run(
            self, client, fake):
        """The 657 frame has no program state; CNDE always has it. This is
        the freeze on the FR20: a position check during runs."""
        fake.state.program_state = 2
        _wait(lambda: app_mod.telemetry.snapshot()["program_state"] == 2)
        n = len(fake.calls)
        assert app_mod._cross_check_once() == "skipped: a program is running"
        assert not [c for c in fake.calls[n:]
                    if c[0] == "GetActualJointPosDegree"]

    def test_the_cross_check_still_compares_when_still(self, client, fake):
        deadline = time.monotonic() + 5.0
        out = app_mod._cross_check_once()
        while not out.startswith("compared"):
            assert time.monotonic() < deadline, out
            time.sleep(0.1)
            out = app_mod._cross_check_once()

    def test_the_layout_route_reports_the_source(self, client):
        s = client.get("/api/v1/telemetry/layout").json()
        assert s["source"] == "cnde"
        assert "actual_joint_pos" in s["cnde"]["fields"]
        assert s["trust"]["joints"] == "named"
        assert s["trust"]["ft"] == "documented"

    def test_robot_state_says_why_force_is_null(self, client, fake):
        """Until a person attests the force block, /robot/state carries it
        as force_torque_unconfirmed and says so, rather than a bare null
        (a recorder on a cell read the null as 'no force', 21 Dec 2026)."""
        fake.state.ft = [1.0, 2.0, -90.0, 0.1, 0.2, 0.3]
        _wait(lambda: (client.get("/api/v1/robot/state").json()
                       .get("force_torque_unconfirmed") or [0])[0] == 1.0)
        s = client.get("/api/v1/robot/state").json()
        assert s["force_torque"] is None
        assert s["force_torque_trust"] == "documented"


@pytest.fixture
def late(tmp_path, monkeypatch):
    """A gateway on `auto` whose controller does not offer CNDE yet, and
    the controller."""
    monkeypatch.setattr(cnde.AutoTelemetry, "DECIDE_S", 0.5)
    monkeypatch.setattr(cnde.AutoTelemetry, "ASK_AGAIN_S", 0.3)
    with FakeController.for_release("v3.9.8", has_cnde=False,
                                    jog_start_latency_s=0.05,
                                    transfer_port_delay_s=0.05) as c:
        app_mod.create_app(config_mod.load(**{
            "robot.ip": c.host,
            "robot.rpc_port": c.rpc_port,
            "robot.telemetry_port": c.stream_port,
            "robot.cnde_port": c.cnde_port,
            "robot.telemetry_source": "auto",
            "robot.cnde_period_ms": 20,
            "robot.upload_port": c.upload_port,
            "robot.download_port": c.download_port,
            "server.data_dir": str(tmp_path),
        }))
        with TestClient(app_mod.app) as client:
            app_mod.control._leases.clear()
            _wait(lambda: app_mod.telemetry.snapshot()["fresh"]
                  and app_mod.telemetry.decision == "8083", timeout=8.0,
                  what="the 8083 frame standing in")
            yield client, c
            app_mod.control._leases.clear()


class TestTheGatewayWhenCndeComesLater:
    """`auto`, and the controller accepts CNDE only after the gateway has
    started: it was not reachable, or still starting."""

    def _health(self, client):
        return client.get("/api/v1/system/health").json()

    def test_health_says_that_8083_stands_in_and_why(self, late):
        client, _ = late
        h = self._health(client)
        assert h["telemetry_source"] == "8083"
        assert h["telemetry_source_decision"] == "8083"
        assert "asked again every 0.3 s" in h["telemetry_source_note"]

    def test_the_gateway_takes_cnde_without_a_restart(self, late):
        client, c = late
        c.has_cnde = True
        _wait(lambda: self._health(client)["telemetry_source"] == "cnde",
              timeout=8.0, what="CNDE to be taken")
        h = self._health(client)
        assert h["telemetry_source_decision"] == "cnde"
        assert h["telemetry_source_note"] is None
        assert h["stream_fresh"]
        _wait(lambda: (self._health(client)["frame_hz"] or 0) > 20,
              timeout=6.0, what="the CNDE rate")

    def test_an_open_stream_goes_on_through_the_switch(self, late):
        client, c = late
        with client.websocket_connect("/ws/state") as ws:
            seen = ws.receive_json()
            assert seen["source"] == "8083" and seen["source_note"]
            c.has_cnde = True
            deadline = time.monotonic() + 8.0
            while seen["source"] != "cnde":
                assert time.monotonic() < deadline, "CNDE was not taken"
                seen = ws.receive_json()
                assert seen["fresh"], seen["source"]
            assert seen["source_note"] is None
            assert seen["joints"] is not None

    def test_a_plain_source_has_no_note(self, client):
        h = client.get("/api/v1/system/health").json()
        assert h["telemetry_source"] == "cnde"
        assert h["telemetry_source_note"] is None


class TestTheStatusDocument:
    def test_cnde_fills_what_8083_cannot(self, client, fake):
        fake.state.enabled = True
        fake.state.current_line = 7
        fake.state.loaded_program = "/fruser/sand_mini.lua"
        _wait(lambda: client.get("/api/v1/robot/status").json()
              ["program"]["line"] == 7)
        s = client.get("/api/v1/robot/status").json()
        assert s["program"]["file"] == "/fruser/sand_mini.lua"
        # Shown, but waiting for a person: no guard relies on them yet.
        assert s["enabled"]["value"] is True
        assert s["enabled"]["trust"] == "documented"
        assert s["safety_inputs"]["value"] == {"si0": 0, "si1": 0}
        assert s["collision"]["value"] is False
        assert s["mode"]["trust"] == "named"
        assert s["program_state"]["value"] == "stopped"

    def test_8083_still_says_it_does_not_carry_them(self, fake, tmp_path):
        app_mod.create_app(config_mod.load(**{
            "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "server.data_dir": str(tmp_path)}))
        with TestClient(app_mod.app) as c:
            _wait(lambda: app_mod.telemetry.snapshot()["fresh"])
            s = c.get("/api/v1/robot/status").json()
        assert s["enabled"]["value"] is None and "does not carry" in \
            s["enabled"]["why"]
        assert s["collision"]["value"] is None


def test_dynamics_are_streamed_and_a_missing_name_is_dropped():
    """Speeds, currents, temperatures, tool force and targets arrive under
    `dynamics`; a release that lacks a name refuses it and the rest stay."""
    f = FakeController.for_release("v3.9.8")
    f.cnde_unknown = {"actual_joint_temp"}
    f.start()
    try:
        t = cnde.CndeTelemetry("127.0.0.1", f.cnde_port, period_ms=20)
        t.start()
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not (
                    t.snapshot().get("dynamics") or {}).get("joint_vel"):
                time.sleep(0.05)
            snap = t.snapshot()
            dyn = snap["dynamics"]
            assert dyn["joint_vel"] == [0.0] * 6
            assert dyn["target_joints"] == pytest.approx(snap["joints"], abs=1e-3)
            assert dyn["joint_temp"] is None
            assert "actual_joint_temp" in snap["refused_fields"]
        finally:
            t.close()
    finally:
        f.stop()


def test_the_fake_sends_one_torque_reading_under_three_names():
    """An FR20 on robot software 3.9.8 sent the same six numbers as
    actual_joint_torque, actual_joint_current and joint_driver_torque: over
    60 s at rest, 7171 frames, all but 25 of them alike to the last digit.
    The fake does what that controller did, so that a page built on it
    shows what a page on the arm shows (docs/joint-torque.md)."""
    f = FakeController.for_release("v3.9.8")
    f.state.joint_torque = [0.0, 2.4048, 0.5358, 0.078, -0.003, 0.013]
    sent = f.cnde_values()
    for name in ("actual_joint_torque", "actual_joint_current",
                 "joint_driver_torque"):
        assert sent[name] == ("DOUBLE_6", f.state.joint_torque), name
