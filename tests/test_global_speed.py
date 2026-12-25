"""The global speed: what the gateway says it knows, and until when.

FWS knows no command that reads the global speed back, so the gateway can
only say what was set through it. It said so for good. After a
cell's computer and its controller had both restarted, the gateway answered
"100, known" from a value it had stored the day before (an FR20 cell, 24 Dec
2026). Whether a controller keeps its global speed over a
restart is not known here.

The gateway now vouches for the value only while it has kept the controller
in view since the value was set: this process set it, and the status
connection the gateway had to the controller then is the one it has now. A
controller that restarts cannot keep a connection.

Everything runs against the simulated controller.
"""
from __future__ import annotations

import contextlib
import json
import socket
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import cnde
from fws import config as config_mod
from fws.global_speed import GlobalSpeed
from fws.telemetry import Telemetry
from fws.testing import FakeController

API = "/api/v1"
SPEED = f"{API}/robot/speed"


def _wait(pred, timeout=6.0, what="condition"):
    deadline = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.02)


@contextlib.contextmanager
def _gateway(fake, data_dir, with_status=True, **over):
    """A gateway on this controller that keeps its files in `data_dir`.
    Starting one again on the same folder is a restart of the gateway."""
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "server.data_dir": str(data_dir), **over}))
    with TestClient(app_mod.app) as c:
        app_mod.control._leases.clear()
        if with_status:
            _wait(lambda: app_mod.telemetry.snapshot()["fresh"],
                  what="status from the controller")
        yield c
        app_mod.control._leases.clear()
    # 8083 serves one client: the next gateway on this controller gets
    # frames only once this one has let go.
    _wait(lambda: not fake._stream_client_connected,
          what="the gateway to let go of 8083")


@pytest.fixture
def client(fake, tmp_path):
    with _gateway(fake, tmp_path) as c:
        yield c


def _lease(c):
    tok = c.post(f"{API}/control", json={
        "client_id": "a test", "domains": ["motion"]}).json()["token"]
    return {"X-FWS-Control-Token": tok}


def _set(c, percent):
    r = c.put(SPEED, headers=_lease(c), json={"percent": percent})
    assert r.status_code == 200, r.text


def _the_controller_restarts(fake):
    """Every status connection ends, and the gateway's reader has made a
    new one that carries fresh status."""
    before = app_mod.telemetry.links
    assert fake.drop_status_clients() >= 1
    _wait(lambda: app_mod.telemetry.links > before
          and app_mod.telemetry.snapshot()["fresh"],
          what="the reader to connect again")


class TestWhatIsKnown:
    def test_nothing_until_it_is_set_from_here(self, client):
        got = client.get(SPEED).json()
        assert got["known"] is False and got["percent"] is None
        assert got["last_set"] is None
        assert "has not been set through this gateway" in got["why"]

    def test_the_value_set_from_here(self, client):
        _set(client, 40)
        got = client.get(SPEED).json()
        assert got["known"] is True and got["percent"] == 40
        assert got["why"] is None
        assert got["age_s"] < 5 and got["set_at"] == pytest.approx(
            time.time(), abs=5)
        assert got["last_set"]["percent"] == 40

    def test_it_still_says_that_the_pendant_can_change_it(self, client):
        _set(client, 40)
        assert "pendant" in client.get(SPEED).json()["note"]


class TestAControllerThatMayHaveRestarted:
    def test_the_gateway_does_not_vouch_for_the_speed_it_set_before(
            self, client, fake):
        _set(client, 100)
        _the_controller_restarts(fake)
        got = client.get(SPEED).json()
        assert got["known"] is False
        # Not under the key a start check reads: "is it 100" must fail.
        assert got["percent"] is None and got["set_at"] is None
        assert got["age_s"] is None
        assert "status connection" in got["why"]
        assert "restart" in got["why"]

    def test_what_was_last_set_is_still_shown(self, client, fake):
        _set(client, 100)
        _the_controller_restarts(fake)
        last = client.get(SPEED).json()["last_set"]
        assert last["percent"] == 100 and last["age_s"] < 30
        assert last["set_at"] == pytest.approx(time.time(), abs=30)

    def test_not_while_the_connection_is_down_either(self, client, fake):
        _set(client, 100)
        fake.drop_status_clients()
        _wait(lambda: not app_mod.telemetry.snapshot()["connected"],
              what="the reader to see its connection end")
        assert client.get(SPEED).json()["known"] is False

    def test_setting_it_again_makes_it_known(self, client, fake):
        _set(client, 100)
        _the_controller_restarts(fake)
        _set(client, 60)
        got = client.get(SPEED).json()
        assert got["known"] is True and got["percent"] == 60
        assert got["why"] is None

    def test_late_frames_are_not_a_restart(self, client, fake):
        """Status that is late on a connection that holds says nothing
        about a restart: a controller that had restarted would not be on
        the other end of it."""
        _set(client, 100)
        fake.stream_period = 1.5
        _wait(lambda: not app_mod.telemetry.snapshot()["fresh"],
              what="the status to go stale")
        assert app_mod.telemetry.snapshot()["connected"]
        got = client.get(SPEED).json()
        assert got["known"] is True and got["percent"] == 100


class TestAGatewayThatWasRestarted:
    """It was not running, so it cannot say what the controller did
    meanwhile. A power cut takes both."""

    def test_it_does_not_vouch_for_what_it_stored(self, fake, tmp_path):
        with _gateway(fake, tmp_path) as c:
            _set(c, 100)
            assert c.get(SPEED).json()["known"] is True
        with _gateway(fake, tmp_path) as c:
            got = c.get(SPEED).json()
        assert got["known"] is False and got["percent"] is None
        assert "restarted" in got["why"]
        assert got["last_set"]["percent"] == 100

    def test_the_stored_value_is_kept_on_disk(self, fake, tmp_path):
        with _gateway(fake, tmp_path) as c:
            _set(c, 70)
        stored = json.loads((tmp_path / "robot_speed.json").read_text())
        assert stored["percent"] == 70 and stored["set_at"] > 0

    def test_setting_it_from_the_new_gateway_makes_it_known(
            self, fake, tmp_path):
        with _gateway(fake, tmp_path) as c:
            _set(c, 100)
        with _gateway(fake, tmp_path) as c:
            _set(c, 80)
            got = c.get(SPEED).json()
        assert got["known"] is True and got["percent"] == 80


class TestWithoutAStatusConnection:
    def test_a_speed_set_then_is_not_vouched_for(self, fake, tmp_path):
        """The controller took the value, and the gateway has nothing to
        tell it by whether the controller restarts afterwards."""
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
        s.close()
        with _gateway(fake, tmp_path, with_status=False,
                      **{"robot.telemetry_port": closed}) as c:
            _set(c, 50)
            assert ("SetSpeed", [50]) in [
                (name, list(args)) for name, args, *_ in fake.calls]
            got = c.get(SPEED).json()
        assert got["known"] is False and got["percent"] is None
        assert "no status connection" in got["why"]
        assert got["last_set"]["percent"] == 50


class TestWhenCndeIsTakenLater:
    """`robot.telemetry_source: auto`: the 8083 frame stands in until the
    controller accepts CNDE. The status connection is another one after
    that, so the gateway does not carry its word over the switch."""

    def test_a_speed_set_while_8083_stood_in_has_to_be_set_again(
            self, tmp_path, monkeypatch):
        monkeypatch.setattr(cnde.AutoTelemetry, "DECIDE_S", 0.5)
        monkeypatch.setattr(cnde.AutoTelemetry, "ASK_AGAIN_S", 0.3)
        with (FakeController.for_release("v3.9.8", has_cnde=False) as c,
              _gateway(c, tmp_path, **{
                  "robot.telemetry_source": "auto",
                  "robot.cnde_port": c.cnde_port,
                  "robot.cnde_period_ms": 20}) as client):
            _wait(lambda: app_mod.telemetry.decision == "8083"
                  and app_mod.telemetry.snapshot()["fresh"],
                  timeout=8.0, what="the 8083 frame standing in")
            _set(client, 100)
            assert client.get(SPEED).json()["known"] is True
            c.has_cnde = True
            _wait(lambda: app_mod.telemetry.snapshot()["source"] == "cnde",
                  timeout=8.0, what="CNDE to be taken")
            got = client.get(SPEED).json()
            assert got["known"] is False and got["percent"] is None
            assert "status connection" in got["why"]
            assert got["last_set"]["percent"] == 100
            _set(client, 100)
            assert client.get(SPEED).json()["known"] is True


class TestWhatTheControllerReports:
    """The CNDE status carries two values the vendor's SDK names as the
    global speed percentage, one for automatic and one for manual mode
    (`speed_scaling_auto`, `speed_scaling_man`). The gateway shows them as
    they come, beside what it vouches for, and goes by neither: they are
    not confirmed as the speed `SetSpeed` sets (docs/field-notes.md)."""

    @pytest.fixture
    def on_cnde(self, tmp_path):
        with (FakeController.for_release("v3.9.8") as c,
              _gateway(c, tmp_path, **{
                  "robot.telemetry_source": "cnde",
                  "robot.cnde_port": c.cnde_port,
                  "robot.cnde_period_ms": 20}) as client):
            yield client, c

    def test_the_two_values_are_shown_as_they_come(self, on_cnde):
        """The simulator sends what an FR20 on 3.9.8 sent with its global
        speed at 100."""
        client, _c = on_cnde
        rep = client.get(SPEED).json()["reported"]
        assert rep["speed_scale_auto"] == 1.0
        assert rep["speed_scale_manual"] == 0.2
        assert rep["fresh"] is True and rep["age_s"] < 2

    def test_they_are_marked_as_not_confirmed(self, on_cnde):
        client, _c = on_cnde
        rep = client.get(SPEED).json()["reported"]
        assert rep["confirmed"] is False
        assert "Not confirmed" in rep["note"]
        assert "nothing in the gateway goes by them" in rep["note"]

    def test_they_do_not_make_the_speed_known(self, on_cnde):
        client, _c = on_cnde
        got = client.get(SPEED).json()
        assert got["reported"] is not None
        assert got["known"] is False and got["percent"] is None

    def test_a_speed_set_from_here_is_still_what_is_vouched_for(
            self, on_cnde):
        """The simulator does not tie its two values to SetSpeed, so the
        two answers differ here, and `percent` is the one set."""
        client, _c = on_cnde
        _set(client, 40)
        got = client.get(SPEED).json()
        assert got["known"] is True and got["percent"] == 40
        assert got["reported"]["speed_scale_auto"] == 1.0

    def test_one_value_the_controller_refused_is_null(self, tmp_path):
        with FakeController.for_release("v3.9.8") as c:
            c.cnde_unknown = {"speed_scaling_man"}
            with _gateway(c, tmp_path, **{
                    "robot.telemetry_source": "cnde",
                    "robot.cnde_port": c.cnde_port,
                    "robot.cnde_period_ms": 20}) as client:
                rep = client.get(SPEED).json()["reported"]
        assert rep["speed_scale_auto"] == 1.0
        assert rep["speed_scale_manual"] is None

    def test_nothing_is_reported_when_it_refused_both(self, tmp_path):
        with FakeController.for_release("v3.9.8") as c:
            c.cnde_unknown = {"speed_scaling_auto", "speed_scaling_man"}
            with _gateway(c, tmp_path, **{
                    "robot.telemetry_source": "cnde",
                    "robot.cnde_port": c.cnde_port,
                    "robot.cnde_period_ms": 20}) as client:
                assert client.get(SPEED).json()["reported"] is None

    def test_nothing_is_reported_on_the_8083_frame(self, client):
        """That frame has no such values in any layout FWS knows."""
        assert client.get(SPEED).json()["reported"] is None


class TestTheReadersCountTheirConnections:
    """`links`: how many status connections a reader has made. It changes
    when, and only when, a new connection is made. `link()` is the
    connection a reader has now: its source with that number, or None
    without one."""

    def test_the_8083_reader(self, fake):
        t = Telemetry(fake.host, port=fake.stream_port)
        assert t.links == 0
        t.start()
        try:
            _wait(lambda: t.snapshot()["fresh"], what="8083 status")
            assert t.links == 1
            time.sleep(0.4)                 # frames arrive; nothing new
            assert t.links == 1
            fake.drop_status_clients()
            _wait(lambda: t.links == 2 and t.snapshot()["fresh"],
                  what="the 8083 reader to connect again")
        finally:
            t.close()

    def test_the_cnde_reader(self):
        with FakeController.for_release("v3.9.8") as c:
            t = cnde.CndeTelemetry(c.host, c.cnde_port, period_ms=20)
            assert t.links == 0
            t.start()
            try:
                _wait(lambda: t.snapshot()["fresh"], what="CNDE status")
                assert t.links == 1
                time.sleep(0.3)
                assert t.links == 1
                c.drop_status_clients()
                _wait(lambda: t.links == 2 and t.snapshot()["fresh"],
                      what="the CNDE reader to connect again")
            finally:
                t.close()

    def test_the_8083_reader_names_the_connection_it_has(self, fake):
        t = Telemetry(fake.host, port=fake.stream_port)
        assert t.link() is None
        t.start()
        try:
            _wait(lambda: t.snapshot()["fresh"], what="8083 status")
            assert t.link() == ("8083", 1)
            fake.drop_status_clients()
            _wait(lambda: not t.snapshot()["connected"],
                  what="the 8083 reader to see its connection end")
            assert t.link() is None
            _wait(lambda: t.snapshot()["fresh"],
                  what="the 8083 reader to connect again")
            assert t.link() == ("8083", 2)
        finally:
            t.close()

    def test_the_cnde_reader_names_the_connection_it_has(self):
        with FakeController.for_release("v3.9.8") as c:
            t = cnde.CndeTelemetry(c.host, c.cnde_port, period_ms=20)
            assert t.link() is None
            t.start()
            try:
                _wait(lambda: t.snapshot()["fresh"], what="CNDE status")
                assert t.link() == ("cnde", 1)
                c.drop_status_clients()
                _wait(lambda: not t.snapshot()["connected"],
                      what="the CNDE reader to see its connection end")
                assert t.link() is None
                _wait(lambda: t.snapshot()["fresh"],
                      what="the CNDE reader to connect again")
                assert t.link() == ("cnde", 2)
            finally:
                t.close()

    def test_a_try_that_fails_is_not_a_connection(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
        s.close()
        t = cnde.CndeTelemetry("127.0.0.1", closed, period_ms=20)
        t.start()
        try:
            _wait(lambda: t.attempts >= 2, what="two tries")
            assert t.links == 0
        finally:
            t.close()


class _Reader:
    """As much of a status reader as `auto` and the link need: connected,
    with a source and the number of its connection. `during_a_read` runs
    once, while a read of this reader is under way."""

    def __init__(self, source, links):
        self.source, self.links = source, links
        self.ever_configured = False
        self.refused = 0
        self.retry_s = 0.25
        self.port = 0
        self.during_a_read = None

    def start(self):
        pass

    def close(self):
        pass

    def _read_under_way(self):
        then, self.during_a_read = self.during_a_read, None
        if then is not None:
            then()

    def snapshot(self):
        s = {"connected": True, "fresh": True, "error": None}
        self._read_under_way()
        return s

    def link(self):
        got = (self.source, self.links)
        self._read_under_way()
        return got


@pytest.fixture
def standing_in():
    """`auto` with the 8083 reader standing in on its first connection:
    the CNDE port was closed at the start."""
    fast, slow = _Reader("cnde", 0), _Reader("8083", 1)
    fast.refused = 2
    auto = cnde.AutoTelemetry(fast, lambda: slow, decide_s=0.2,
                              ask_again_s=0.05)
    auto.start()
    try:
        _wait(lambda: auto.decision == "8083",
              what="the 8083 frame standing in")
        yield auto, fast, slow
    finally:
        auto.close()


def _cnde_is_taken(auto, fast):
    """The controller accepts CNDE on a first connection, and `auto` makes
    it the source."""
    fast.links, fast.ever_configured = 1, True
    _wait(lambda: auto.decision == "cnde", what="CNDE to be taken")


class TestTheLinkIsReadInOnePiece:
    """`robot.telemetry_source: auto` changes readers once, from the 8083
    stand-in to CNDE. A link read across that instant takes its source and
    the number of its connection from one reader, never one from each: both
    readers count from 1, so a mixed pair can be the very link a speed was
    set under."""

    def test_auto_names_the_connection_of_the_reader_it_reads_from(
            self, standing_in):
        auto, fast, _slow = standing_in
        assert auto.link() == ("8083", 1)
        _cnde_is_taken(auto, fast)
        assert auto.link() == ("cnde", 1)

    def test_a_read_at_the_switch_does_not_vouch_for_the_speed(
            self, standing_in, tmp_path):
        auto, fast, slow = standing_in
        speed = GlobalSpeed(tmp_path, lambda: auto)
        speed.remember(100)
        assert speed.read()["known"] is True
        # The controller restarts: the stand-in is on its second
        # connection. Then CNDE is accepted, on its first, while the
        # link is being read.
        slow.links = 2
        slow.during_a_read = lambda: _cnde_is_taken(auto, fast)
        got = speed.read()
        assert auto.decision == "cnde"      # the switch fell inside the read
        assert got["known"] is False and got["percent"] is None
        assert "status connection" in got["why"]
