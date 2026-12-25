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

The controller's own status carries a value for the global speed in
automatic mode. On an FR20 on 3.9.8, at rest in automatic mode, it followed
the speed set (0.5 at 50, 1.0 at 100; 25 Dec 2026). There, and only there,
the gateway compares that value with the speed it set and stops vouching
when the two differ. The value never stands in for a speed that was set.

Everything runs against the simulated controller, or against a stand-in for
its status reader where a test needs a state the simulator has no switch
for.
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
from fws import firmware as fw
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
    they come, beside what it vouches for, and takes neither as the speed
    (docs/field-notes.md)."""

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

    def test_they_are_marked_as_not_the_speed(self, on_cnde):
        client, _c = on_cnde
        rep = client.get(SPEED).json()["reported"]
        assert rep["confirmed"] is False
        assert "never takes either as the speed" in rep["note"]

    def test_they_do_not_make_the_speed_known(self, on_cnde):
        """Nothing was set from here: what the controller reports is
        shown, and the speed stays unknown."""
        client, _c = on_cnde
        got = client.get(SPEED).json()
        assert got["reported"]["speed_scale_auto"] == 1.0
        assert got["known"] is False and got["percent"] is None
        assert got["reported"]["agrees"] is None
        assert "vouches for no speed" in got["reported"]["not_compared"]

    def test_the_automatic_mode_value_follows_the_speed_that_is_set(
            self, on_cnde):
        """As an FR20 on 3.9.8 did at 50 and at 100. The manual-mode value
        stayed 0.2 there, at 5, 50 and 100."""
        client, _c = on_cnde
        for percent, fraction in ((40, 0.4), (100, 1.0), (5, 0.05)):
            _set(client, percent)
            _wait(lambda f=fraction: client.get(SPEED).json()["reported"][
                "speed_scale_auto"] == pytest.approx(f),
                what=f"the status to carry {fraction}")
            assert client.get(SPEED).json()["reported"][
                "speed_scale_manual"] == 0.2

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


class _Status:
    """As much of a status reader as the comparison reads: one CNDE
    connection that holds, and a snapshot a test fills in. An arm at rest
    in automatic mode with its global speed at 100, unless a test says
    otherwise."""

    def __init__(self, **over):
        self.auto, self.manual = 1.0, 0.2
        self.mode, self.mode_trust = 0, "named"
        self.program_state = 1
        self.fresh, self.age_s = True, 0.0
        self.__dict__.update(over)

    def link(self):
        return ("cnde", 1)

    def snapshot(self):
        return {"connected": True, "source": "cnde", "fresh": self.fresh,
                "age_s": self.age_s, "program_state": self.program_state,
                "status": {"robot_mode": self.mode,
                           "speed_scale_auto": self.auto,
                           "speed_scale_manual": self.manual},
                "trust": {"robot_mode": self.mode_trust}}


def _speed(tmp_path, status, software="v3.9.8", settle_s=0.0):
    """A gateway's word on the speed, over this status, on a controller of
    this robot software. No settling time unless a test asks for one."""
    speed = GlobalSpeed(tmp_path, lambda: status,
                        lambda: fw.FirmwareVersion.parse(software))
    speed.SETTLE_S = settle_s
    return speed


class TestTheControllerSaysTheSpeedThatWasSet:
    def test_the_gateway_goes_on_vouching_for_it(self, tmp_path):
        status = _Status(auto=1.0)
        speed = _speed(tmp_path, status)
        speed.remember(40)
        status.auto = 0.4
        got = speed.read()
        assert got["known"] is True and got["percent"] == 40
        assert got["why"] is None
        assert got["reported"]["agrees"] is True
        assert got["reported"]["not_compared"] is None

    @pytest.mark.parametrize("percent, fraction", [
        (100, 1.0), (50, 0.5), (37, 0.37), (1, 0.01),
        # A controller that sends a float a hair off the fraction.
        (30, 0.30000000000000004), (40, 0.4049), (40, 0.3951),
    ])
    def test_within_half_a_percent(self, tmp_path, percent, fraction):
        speed = _speed(tmp_path, _Status(auto=fraction))
        speed.remember(percent)
        got = speed.read()
        assert got["known"] is True and got["reported"]["agrees"] is True


class TestTheControllerSaysAnotherSpeed:
    """Set to 100 from here, and the controller's status says 30: someone
    changed it somewhere else, or the controller did not keep it. Which, the
    gateway cannot tell; it stops vouching for 100."""

    @pytest.fixture
    def differs(self, tmp_path):
        status = _Status(auto=1.0)
        speed = _speed(tmp_path, status)
        speed.remember(100)
        assert speed.read()["known"] is True
        status.auto = 0.3
        return speed, status

    def test_the_gateway_stops_vouching(self, differs):
        speed, _status = differs
        got = speed.read()
        assert got["known"] is False
        # Not under the keys a start check reads: "is it 100" must fail.
        assert got["percent"] is None and got["set_at"] is None
        assert got["age_s"] is None
        assert got["reported"]["agrees"] is False
        assert got["reported"]["not_compared"] is None

    def test_why_names_both_values_each_as_what_it_is(self, differs):
        speed, _status = differs
        assert speed.read()["why"] == (
            "The controller's status carries 30% as the global speed in "
            "automatic mode, and 100% was last set through this gateway. "
            "The gateway does not vouch for a speed that the controller's "
            "own status contradicts.")

    def test_what_was_last_set_is_still_shown(self, differs):
        speed, _status = differs
        last = speed.read()["last_set"]
        assert last["percent"] == 100 and last["age_s"] < 5

    def test_it_vouches_again_once_the_controller_says_the_set_value(
            self, differs):
        """It is read anew for every answer, and nothing is held against
        a value that agrees now."""
        speed, status = differs
        status.auto = 1.0
        got = speed.read()
        assert got["known"] is True and got["percent"] == 100
        assert got["reported"]["agrees"] is True

    def test_setting_it_again_makes_it_known(self, differs):
        speed, status = differs
        speed.remember(60)
        status.auto = 0.6
        got = speed.read()
        assert got["known"] is True and got["percent"] == 60

    @pytest.mark.parametrize("percent, fraction", [
        (40, 0.41), (40, 0.39), (100, 0.99), (1, 0.02), (50, 1.0),
        (100, 0.0),
    ])
    def test_from_one_percent_off(self, tmp_path, percent, fraction):
        speed = _speed(tmp_path, _Status(auto=fraction))
        speed.remember(percent)
        got = speed.read()
        assert got["known"] is False and got["reported"]["agrees"] is False


class TestItIsComparedOnlyWhereItWasMeasured:
    """An FR20 on robot software 3.9.8, in automatic mode, with no program
    running. Anywhere else the automatic-mode value is shown and nothing is
    concluded from it: the gateway vouches as it did before, and says why
    it did not compare."""

    def _not_compared(self, tmp_path, said, software="v3.9.8", **status):
        speed = _speed(tmp_path, _Status(auto=1.0), software=software)
        speed.remember(100)
        # The status now says 30, where 100 was set.
        speed._get_telemetry = lambda: _Status(**{"auto": 0.3, **status})
        got = speed.read()
        assert got["known"] is True and got["percent"] == 100
        assert got["why"] is None
        assert got["reported"]["agrees"] is None
        assert said in got["reported"]["not_compared"]
        return got

    @pytest.mark.parametrize("mode", [1, 2, 7, None])
    def test_not_in_another_mode(self, tmp_path, mode):
        self._not_compared(tmp_path, "automatic mode", mode=mode)

    @pytest.mark.parametrize("mode", [False, 0.0, "0"])
    def test_not_with_a_mode_that_is_no_mode_number(self, tmp_path, mode):
        """Automatic mode is the whole number 0. A value that only
        compares equal to it is not a mode the status gave."""
        self._not_compared(tmp_path, "automatic mode", mode=mode)

    def test_not_while_the_mode_is_not_a_trusted_reading(self, tmp_path):
        self._not_compared(tmp_path, "automatic mode",
                           mode_trust="documented")

    @pytest.mark.parametrize("state", [2, 3, 4, None])
    def test_not_while_a_program_runs_or_is_paused(self, tmp_path, state):
        self._not_compared(tmp_path, "no program running",
                           program_state=state)

    @pytest.mark.parametrize("state", [True, 1.0, "1"])
    def test_not_with_a_program_state_that_is_no_state_number(
            self, tmp_path, state):
        self._not_compared(tmp_path, "no program running",
                           program_state=state)

    @pytest.mark.parametrize("software", [
        "v3.9.6", "v3.9.7", "v3.8.5.1", "v4.0.2"])
    def test_not_on_another_robot_software(self, tmp_path, software):
        got = self._not_compared(tmp_path, "3.9.8", software=software)
        assert software.lstrip("v") in got["reported"]["not_compared"]

    def test_a_build_of_that_release_is_that_release(self, tmp_path):
        speed = _speed(tmp_path, _Status(auto=0.3), software="v3.9.8.2")
        speed.remember(100)
        assert speed.read()["reported"]["agrees"] is False

    def test_not_while_the_robot_software_is_not_known(self, tmp_path):
        status = _Status(auto=0.3)
        for get_firmware in (None, lambda: None):
            speed = GlobalSpeed(tmp_path, lambda: status, get_firmware)
            speed.SETTLE_S = 0.0
            speed.remember(100)
            got = speed.read()
            assert got["known"] is True
            assert got["reported"]["agrees"] is None
            assert "not known" in got["reported"]["not_compared"]

    def test_not_from_status_that_is_not_fresh(self, tmp_path):
        self._not_compared(tmp_path, "not fresh", fresh=False, age_s=4.2)

    def test_not_without_the_automatic_mode_value(self, tmp_path):
        """A controller that refused the field, or sent one that is not a
        number: the reader hands on None for both."""
        self._not_compared(tmp_path, "no value for automatic mode",
                           auto=None)

    def test_not_with_a_value_that_is_no_fraction(self, tmp_path):
        for odd in (True, "0.3", float("nan"), float("inf")):
            self._not_compared(tmp_path, "no value for automatic mode",
                               auto=odd)


class TestRightAfterTheSpeedWasSet:
    """The status follows a moment later (within a second on the FR20). A
    frame from before the set, or from the moment of it, says nothing about
    the value that was set."""

    def test_status_from_before_it_settled_is_not_compared(self, tmp_path):
        status = _Status(auto=1.0)
        speed = _speed(tmp_path, status, settle_s=30.0)
        speed.remember(40)
        got = speed.read()
        assert got["known"] is True and got["percent"] == 40
        assert got["reported"]["agrees"] is None
        assert "30 s" in got["reported"]["not_compared"]

    def test_the_age_of_the_status_counts(self, tmp_path):
        """Set 0.3 s ago, and the newest status is 0.25 s old: it arrived
        0.05 s after the set, which is inside a settling time of 0.2 s."""
        status = _Status(auto=1.0, age_s=0.25)
        speed = _speed(tmp_path, status, settle_s=0.2)
        speed.remember(40)
        time.sleep(0.3)
        got = speed.read()
        assert got["known"] is True
        assert got["reported"]["agrees"] is None
        status.age_s = 0.0
        assert speed.read()["reported"]["agrees"] is False

    def test_the_settling_time_is_longer_than_the_fr20_took(self):
        assert GlobalSpeed.SETTLE_S >= 2.0


class TestWhatItReportsNeverStandsInForASetSpeed:
    """What the value does after a controller restart is not measured, and
    a gateway that was not running did not see who set what. So a value
    that happens to equal the one last set makes nothing known."""

    def test_not_when_nothing_was_set_from_here(self, tmp_path):
        got = _speed(tmp_path, _Status(auto=1.0)).read()
        assert got["known"] is False and got["percent"] is None
        assert got["reported"]["agrees"] is None
        assert "vouches for no speed" in got["reported"]["not_compared"]

    def test_not_after_the_gateway_was_restarted(self, tmp_path):
        status = _Status(auto=1.0)
        _speed(tmp_path, status).remember(100)
        got = _speed(tmp_path, status).read()        # a new process
        assert got["known"] is False and got["percent"] is None
        assert "restarted" in got["why"]
        assert got["last_set"]["percent"] == 100
        assert got["reported"]["agrees"] is None

    def test_not_after_the_status_connection_ended(self, tmp_path):
        status = _Status(auto=1.0)
        speed = _speed(tmp_path, status)
        speed.remember(100)
        status.link = lambda: ("cnde", 2)
        got = speed.read()
        assert got["known"] is False
        assert "status connection" in got["why"]
        assert got["reported"]["agrees"] is None


class TestOnASimulatedCellInAutomaticMode:
    """The whole way: the simulated controller of 3.9.8 read over CNDE, in
    automatic mode, and the gateway's own route."""

    @pytest.fixture
    def cell(self, tmp_path, monkeypatch):
        monkeypatch.setattr(GlobalSpeed, "SETTLE_S", 0.3)
        with FakeController.for_release("v3.9.8") as c:
            c.state.manual_mode = False
            with _gateway(c, tmp_path, **{
                    "robot.telemetry_source": "cnde",
                    "robot.cnde_port": c.cnde_port,
                    "robot.cnde_period_ms": 20}) as client:
                _wait(lambda: app_mod.driver.firmware is not None,
                      what="the robot software version")
                yield client, c

    def _answer(self, client, agrees):
        _wait(lambda: client.get(SPEED).json()["reported"]["agrees"]
              is agrees, what=f"the comparison to say {agrees}")
        return client.get(SPEED).json()

    def test_a_speed_set_from_here_agrees(self, cell):
        client, _c = cell
        _set(client, 40)
        got = self._answer(client, True)
        assert got["known"] is True and got["percent"] == 40

    def test_a_change_made_somewhere_else_is_seen(self, cell):
        """The pendant, the controller's own web page, a program: the
        simulator's speed is changed without the gateway."""
        client, c = cell
        _set(client, 100)
        self._answer(client, True)
        c.state.global_speed_pct = 30
        got = self._answer(client, False)
        assert got["known"] is False and got["percent"] is None
        assert "30%" in got["why"] and "100%" in got["why"]
        assert got["last_set"]["percent"] == 100

    def test_setting_it_again_from_here_makes_it_known(self, cell):
        client, c = cell
        _set(client, 100)
        c.state.global_speed_pct = 30
        self._answer(client, False)
        _set(client, 60)
        got = self._answer(client, True)
        assert got["known"] is True and got["percent"] == 60

    def test_the_controller_is_asked_nothing_for_it(self, cell):
        """The robot software version is the one the gateway read at its
        start, and the values come with the status it already receives."""
        client, c = cell
        _set(client, 100)
        self._answer(client, True)
        before = [name for name, *_ in c.calls]
        for _ in range(5):
            client.get(SPEED)
        self._answer(client, True)
        assert [name for name, *_ in c.calls] == before

    def test_in_manual_mode_it_is_not_compared(self, cell):
        client, c = cell
        _set(client, 100)
        self._answer(client, True)
        c.state.manual_mode = True
        c.state.global_speed_pct = 30
        _wait(lambda: client.get(SPEED).json()["reported"][
            "speed_scale_auto"] == pytest.approx(0.3),
            what="the status to carry 0.3")
        got = self._answer(client, None)
        assert got["known"] is True and got["percent"] == 100
        assert "automatic mode" in got["reported"]["not_compared"]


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
