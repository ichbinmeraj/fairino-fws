"""GET /api/v1/safety/settings: the controller's own safety settings, read
and never written, with "not reported" kept apart from "could not read"."""
from __future__ import annotations

import re
import time

import pytest
from fastapi.testclient import TestClient

import fws.app as app_mod
from fws import config as config_mod
from fws import firmware as fw
from fws import safety_settings as ss
from fws.driver import TransportError
from fws.firmware_api import GATEWAY_SENDS
from fws.protocol.commands import COMMANDS
from fws.protocol.firmware_wire import HISTORY
from fws.protocol.recovered_rpcs import RECOVERED
from fws.testing.fake_controller import SOFT_LIMITS, FakeController

URL = "/api/v1/safety/settings"
READS = {"GetJointSoftLimitDeg", "GetRobotInstallAngle", "GetDIConfig",
         "GetRobotStopOnComDisc"}


def _client(fake):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port}))
    app_mod.control._leases.clear()
    return TestClient(app_mod.app)


def _items(client) -> dict:
    r = client.get(URL)
    assert r.status_code == 200, r.text
    return {it["key"]: it for it in r.json()["items"]}


@pytest.fixture
def old():
    """Robot software 3.8.5.1, the simulator's own."""
    with FakeController(jog_start_latency_s=0.05) as c:
        time.sleep(0.15)
        yield c


@pytest.fixture
def new():
    with FakeController(jog_start_latency_s=0.05,
                        software_version="v3.9.8") as c:
        time.sleep(0.15)
        yield c


class TestWhatTheControllerReports:
    def test_soft_limits_and_mounting_are_the_controllers_answers(self, old):
        with _client(old) as c:
            items = _items(c)
        lim = items["joint_soft_limits"]
        assert lim["state"] == "reported"
        assert lim["read_with"] == "GetJointSoftLimitDeg"
        assert [(r["min_deg"], r["max_deg"]) for r in lim["value"]] == [
            tuple(map(float, pair)) for pair in SOFT_LIMITS]
        assert [r["joint"] for r in lim["value"]] == [1, 2, 3, 4, 5, 6]
        assert lim["read_at"] == pytest.approx(time.time(), abs=30)
        mount = items["mounting"]
        assert mount["state"] == "reported"
        assert mount["value"] == {"tilt_deg": 0.0, "rotation_deg": 0.0,
                                  "upright": True}

    def test_the_stop_on_lost_communication_is_read_not_assumed(self, old):
        with _client(old) as c:
            w = _items(c)["comms_loss_stop"]
        assert w["state"] == "reported"
        assert w["value"] == {"port": 8083, "enabled": False, "confirm_ms": 0}

    def test_inputs_set_to_a_reduced_mode_are_named(self, new):
        new.state.ci_config = [22, 0, 6, 20, 0, 0, 36, 0]
        with _client(new) as c:
            got = _items(c)["safety_inputs"]
        assert got["state"] == "reported"
        assert [(r["input"], r["function"]) for r in got["value"]] == [
            ("CI0", "reduced mode level 1"),
            ("CI3", "external E-stop input 1"),
            ("CI6", "safe speed movement")]

    def test_no_input_set_is_an_empty_list_that_says_what_it_does_not_mean(
            self, new):
        new.state.ci_config = [0, 0, 6, 0, 0, 0, 0, 0]
        with _client(new) as c:
            got = _items(c)["safety_inputs"]
        assert got["state"] == "reported" and got["value"] == []
        assert "says nothing about the dedicated safety inputs" in got["note"]


class TestNotReportedIsNotCouldNotRead:
    def test_a_call_this_robot_software_lacks_is_not_reported(self, old):
        with _client(old) as c:
            got = _items(c)["safety_inputs"]
        assert got["state"] == "not_reported" and got["value"] is None
        assert "does not answer GetDIConfig" in got["why"]
        assert "web interface" in got["where"]

    def test_a_controller_without_the_watchdog_setting_says_so(self):
        with FakeController(jog_start_latency_s=0.05,
                            has_comms_watchdog=False) as fake:
            time.sleep(0.15)
            with _client(fake) as c:
                got = _items(c)["comms_loss_stop"]
        assert got["state"] == "not_reported"

    def test_a_call_that_did_not_get_through_is_could_not_read(
            self, old, monkeypatch):
        with _client(old) as c:
            real = app_mod.driver._call

            def cut(method, *a, **kw):
                if method in READS:
                    raise TransportError("timed out")
                return real(method, *a, **kw)
            monkeypatch.setattr(app_mod.driver, "_call", cut)
            body = c.get(URL).json()
        got = {it["key"]: it for it in body["items"]}
        for key in ("joint_soft_limits", "mounting", "safety_inputs",
                    "comms_loss_stop"):
            assert got[key]["state"] == "could_not_read", key
            assert got[key]["value"] is None
            assert "where" not in got[key]
        assert body["counts"]["could_not_read"] == 4
        # What the controller never reports is still said.
        assert got["collision_level"]["state"] == "not_reported"

    @pytest.mark.parametrize("answer", [
        [0, 1.0, 2.0], [0], [0, "a"] + [0.0] * 11, [14], 14, None])
    def test_an_answer_of_the_wrong_shape_is_not_shown_as_limits(
            self, answer):
        got = ss._read("joint_soft_limits", "Joint soft limits",
                       "GetJointSoftLimitDeg", lambda: answer, ss._limits)
        assert got["state"] == "could_not_read" and got["value"] is None


class TestWhatTheControllerDoesNotReport:
    KEYS = ("collision_level", "collision_strategy", "reduced_mode_speeds",
            "stop_types", "safety_walls", "safe_output_states",
            "safety_parameter_checksum")

    def test_each_is_listed_with_why_and_where_to_look(self, old):
        with _client(old) as c:
            items = _items(c)
        for key in self.KEYS:
            it = items[key]
            assert it["state"] == "not_reported" and it["value"] is None
            assert it["why"] and it["read_with"] is None, key
            # Nobody here has seen where the checksum is shown.
            assert ("where" in it) == (key != "safety_parameter_checksum")

    def test_the_setters_exist_and_no_release_has_a_read_for_them(self):
        """The reason given for the collision rows, held against the
        firmware table: a call that sets, none that reads."""
        named = {s["set_with"] for s in ss.NOT_REPORTED_SETTINGS
                 if s["set_with"]}
        assert named == {"SetAnticollision", "SetCollisionStrategy",
                         "SetVelReducePara"}
        assert named <= set(HISTORY)
        assert fw.introduced_in("SetVelReducePara") == "3.9.4"
        assert not [m for m in HISTORY if re.search(
            r"\AGet.*(Collision|Anticollision|Reduce)", m)]
        for word in ("Wall", "StopType", "Interfere"):
            assert not [m for m in HISTORY if word in m], word

    def test_the_checksum_read_is_one_the_gateway_does_not_send(self):
        assert fw.introduced_in("GetSafetyParamsCheckSum") == "3.9.9"
        assert "GetSafetyParamsCheckSum" not in GATEWAY_SENDS


class TestReadsOnly:
    def test_the_route_sends_four_reads_and_nothing_else(
            self, new, monkeypatch):
        with _client(new) as c:
            assert _wait_probed()
            time.sleep(0.3)
            sent: list[str] = []
            inner = new._rpc._dispatch

            def dispatch(method, params):
                sent.append(method)
                return inner(method, params)
            monkeypatch.setattr(new._rpc, "_dispatch", dispatch)
            assert c.get(URL).json()["read_only"] is True
            monkeypatch.setattr(new._rpc, "_dispatch", inner)
        assert set(sent) >= READS
        # Background loops share the link; whatever went out is a read.
        assert not [n for n in sent if n not in RECOVERED
                    and COMMANDS[n].danger != "read"], sent

    def test_every_read_is_one_the_gateway_already_sent(self):
        assert set(GATEWAY_SENDS) >= READS

    def test_the_module_names_no_call_that_writes(self):
        import pathlib
        code = pathlib.Path(ss.__file__).read_text()
        called = set(re.findall(r'_call\(\s*"(\w+)"', code))
        assert called == READS - {"GetRobotStopOnComDisc"}

    def test_there_is_no_way_to_write_through_it(self, old):
        with _client(old) as c:
            for verb in (c.put, c.post, c.patch, c.delete):
                assert verb(URL).status_code == 405

    def test_the_answer_says_what_it_is_not(self, old):
        with _client(old) as c:
            body = c.get(URL).json()
        assert "None of it is a safety function" in body["note"]
        assert set(body["states"]) == {"reported", "not_reported",
                                       "could_not_read"}
        assert sum(body["counts"].values()) == len(body["items"]) == 11


def _wait_probed(timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if app_mod.capabilities.probed_at is not None:
            return True
        time.sleep(0.05)
    return False
