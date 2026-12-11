"""Open, close, part held, part lost: the same for every kind of gripper.

No gripper is fitted on these cells yet, so what is pinned here is the
contract a program can rely on whichever one arrives:

  * a close that was sent is not a part that is held -- "confirmed" comes
    from a sensor or not at all
  * a gripper may only write signals the map marks writable
  * a part that goes missing while the gripper is closed is latched and
    announced once
  * a stop does not open the gripper, and does drive the outputs that carry
    a safe value, without waiting on a Modbus device that has gone quiet
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.testing.fake_modbus import FakeModbusDevice

SIGNALS = [
    {"name": "vacuum_on", "kind": "tool_do", "index": 0, "writable": True},
    {"name": "blow_off", "kind": "tool_do", "index": 1, "writable": True},
    {"name": "vacuum_ok", "kind": "tool_di", "index": 0},
    {"name": "lamp", "kind": "do", "index": 6},
    {"name": "sander_run", "kind": "do", "index": 2, "writable": True,
     "safe_value": 0},
    {"name": "tool_air", "kind": "tool_ao", "index": 0, "writable": True,
     "safe_value": 0},
    {"name": "machine_start", "source": "machine", "kind": "coil",
     "index": 0, "writable": True, "safe_value": 0},
    {"name": "jaw_closed", "source": "machine", "kind": "discrete_input",
     "index": 1},
]
VACUUM = {
    "type": "signals", "name": "vacuum cup", "settle_ms": 0,
    "close": [{"signal": "blow_off", "value": 0},
              {"signal": "vacuum_on", "value": 1}],
    "open": [{"signal": "vacuum_on", "value": 0},
             {"signal": "blow_off", "value": 1}],
    "gripped_when": {"signal": "vacuum_ok", "value": 1},
}
FAIRINO = {"type": "fairino", "name": "two finger", "settle_ms": 0,
           "closed_position": 100, "open_position": 0, "force": 30,
           "gripped_band": [10, 90]}
GO = {"confirm": True}


@pytest.fixture
def machine():
    with FakeModbusDevice() as d:
        yield d


def _client(fake, tmp_path, machine, **over):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": tmp_path,
        "modbus.devices": [{"name": "machine", "host": machine.host,
                            "port": machine.port, "timeout_s": 0.5,
                            "read_only": False}],
        **over,
    }))
    return TestClient(app_mod.app)


def _setup(c, gripper=None, signals=SIGNALS):
    app_mod.control._leases.clear()
    tok = c.post("/api/v1/control", json={
        "client_id": "g", "domains": ["motion", "config"]}).json()["token"]
    h = {"X-FWS-Control-Token": tok}
    r = c.put("/api/v1/io/signals", headers=h, json={
        "signals": signals, "reason": "test wiring", "confirm": True})
    assert r.status_code == 200, r.text
    if gripper is not None:
        r = c.put("/api/v1/gripper/config", headers=h, json={
            "gripper": gripper, "reason": "test gripper", "confirm": True})
        assert r.status_code == 200, r.text
    return h


def _state(c):
    return c.get("/api/v1/gripper/state").json()


class TestDefiningAGripper:
    def test_none_is_defined_until_someone_does(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c)
            assert _state(c)["configured"] is False
            r = c.post("/api/v1/gripper/close", headers=h, json=GO)
            assert r.status_code == 409
            assert "no gripper is defined" in r.text

    def test_it_may_only_write_writable_signals(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c)
            bad = {**VACUUM, "close": [{"signal": "lamp", "value": 1}]}
            r = c.put("/api/v1/gripper/config", headers=h, json={
                "gripper": bad, "reason": "test", "confirm": True})
            assert r.status_code == 422
            assert "not marked writable" in r.text

    def test_an_unknown_signal_is_refused(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c)
            bad = {**VACUUM, "gripped_when": {"signal": "nope", "value": 1}}
            r = c.put("/api/v1/gripper/config", headers=h, json={
                "gripper": bad, "reason": "test", "confirm": True})
            assert r.status_code == 404

    @pytest.mark.parametrize("bad", [
        {"type": "signals", "close": [{"signal": "vacuum_on", "value": 1}]},
        {"type": "fairino", "open_position": 50, "closed_position": 50},
        {"type": "fairino", "gripped_band": [90, 10]},
        {"type": "fairino", "force": 0},
        {"type": "signals", **{k: VACUUM[k] for k in ("close", "open")},
         "gripped_when": {"signal": "vacuum_ok"}},
        {"type": "hydraulic"},
    ])
    def test_a_definition_that_does_not_add_up(self, fake, tmp_path, machine,
                                               bad):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c)
            r = c.put("/api/v1/gripper/config", headers=h, json={
                "gripper": bad, "reason": "test", "confirm": True})
            assert r.status_code == 422, r.text

    def test_the_map_cannot_drop_a_signal_the_gripper_uses(self, fake,
                                                           tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, VACUUM)
            r = c.put("/api/v1/io/signals", headers=h, json={
                "signals": [s for s in SIGNALS if s["name"] != "vacuum_ok"],
                "reason": "rewire", "confirm": True})
            assert r.status_code == 409
            assert "vacuum_ok" in r.text

    def test_it_survives_a_restart(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            _setup(c, VACUUM)
        with _client(fake, tmp_path, machine) as c:
            cfg = c.get("/api/v1/gripper/config").json()
            assert cfg["gripper"]["name"] == "vacuum cup"
            assert cfg["missing_signals"] == []


class TestASignalsGripper:
    def test_close_and_open_write_the_lists_in_order(self, fake, tmp_path,
                                                     machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, VACUUM)
            fake.calls.clear()
            r = c.post("/api/v1/gripper/close", headers=h, json=GO)
            assert r.status_code == 200, r.text
            sent = [x for x in fake.calls if x[0] == "SetToolDO"]
            assert sent == [("SetToolDO", (1, 0)), ("SetToolDO", (0, 1))]
            fake.calls.clear()
            c.post("/api/v1/gripper/open", headers=h, json=GO)
            sent = [x for x in fake.calls if x[0] == "SetToolDO"]
            assert sent == [("SetToolDO", (0, 0)), ("SetToolDO", (1, 1))]

    def test_closing_on_nothing_is_not_a_grip(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, VACUUM)
            st = c.post("/api/v1/gripper/close", headers=h,
                        json=GO).json()["state"]
            assert st["grip"] == "not_confirmed"
            assert st["state"] == "closed_empty"

    def test_the_sensor_confirms_the_grip(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, VACUUM)
            fake.set_input("tool_di", 0, 1)
            st = c.post("/api/v1/gripper/close", headers=h,
                        json=GO).json()["state"]
            assert st["grip"] == "confirmed"
            assert st["state"] == "gripped"

    def test_without_a_sensor_it_never_says_confirmed(self, fake, tmp_path,
                                                      machine):
        with _client(fake, tmp_path, machine) as c:
            blind = {k: v for k, v in VACUUM.items() if k != "gripped_when"}
            h = _setup(c, blind)
            st = c.post("/api/v1/gripper/close", headers=h,
                        json=GO).json()["state"]
            assert st["grip"] == "no_sensor"
            assert st["state"] == "closed"

    def test_sensors_are_not_believed_while_it_settles(self, fake, tmp_path,
                                                       machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, {**VACUUM, "settle_ms": 5000})
            st = c.post("/api/v1/gripper/close", headers=h,
                        json=GO).json()["state"]
            assert st["state"] == "moving" and st["settling"] is True

    def test_a_lost_part_is_latched_and_announced_once(self, fake, tmp_path,
                                                       machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, VACUUM)
            fake.set_input("tool_di", 0, 1)
            c.post("/api/v1/gripper/close", headers=h, json=GO)
            time.sleep(0.7)                       # the monitor sees the grip
            assert _state(c)["part_lost"] is False
            fake.set_input("tool_di", 0, 0)       # the part falls
            deadline = time.time() + 4
            while time.time() < deadline and not _state(c)["part_lost"]:
                time.sleep(0.1)
            assert _state(c)["part_lost"] is True
            time.sleep(0.8)
            ev = c.get("/api/v1/events?action=gripper.part_lost").json()
            assert len(ev["events"]) == 1
            # The next command clears the latch.
            c.post("/api/v1/gripper/open", headers=h, json=GO)
            assert _state(c)["part_lost"] is False

    def test_a_part_never_held_is_not_lost(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, VACUUM)
            c.post("/api/v1/gripper/close", headers=h, json=GO)
            time.sleep(1.0)
            assert _state(c)["part_lost"] is False

    def test_a_gripper_behind_a_modbus_device(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            cfg = {"type": "signals", "settle_ms": 0,
                   "close": [{"signal": "machine_start", "value": 1}],
                   "open": [{"signal": "machine_start", "value": 0}],
                   "gripped_when": {"signal": "jaw_closed", "value": 1}}
            h = _setup(c, cfg)
            machine.discrete_inputs[1] = 1
            st = c.post("/api/v1/gripper/close", headers=h,
                        json=GO).json()["state"]
            assert machine.coils[0] == 1
            assert st["grip"] == "confirmed"

    def test_a_failed_write_says_how_far_it_got(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, VACUUM)
            fake.fail_once("SetToolDO", code=14)
            r = c.post("/api/v1/gripper/close", headers=h, json=GO)
            assert r.status_code == 502
            assert "written before this failed" in r.text
            assert _state(c)["commanded"] is None


class TestTheGates:
    @pytest.mark.parametrize("what", ["open", "close"])
    def test_no_lease_is_a_428(self, fake, tmp_path, machine, what):
        with _client(fake, tmp_path, machine) as c:
            _setup(c, VACUUM)
            app_mod.control._leases.clear()
            r = c.post(f"/api/v1/gripper/{what}", json=GO)
            assert r.status_code == 428

    @pytest.mark.parametrize("what", ["open", "close"])
    def test_no_confirm_is_a_400(self, fake, tmp_path, machine, what):
        """Opening needs it as much as closing: it drops the part."""
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, VACUUM)
            fake.calls.clear()
            r = c.post(f"/api/v1/gripper/{what}", headers=h, json={})
            assert r.status_code == 400
            assert not [x for x in fake.calls if x[0] == "SetToolDO"]

    def test_both_are_audited(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, VACUUM)
            c.post("/api/v1/gripper/close", headers=h, json=GO)
            c.post("/api/v1/gripper/open", headers=h, json=GO)
            actions = [e["action"] for e in
                       c.get("/api/v1/events").json()["events"]]
            assert "gripper.close" in actions and "gripper.open" in actions
            assert "gripper.config" in actions


class TestAControllerDrivenGripper:
    def test_close_sends_the_documented_ten_arguments(self, fake, tmp_path,
                                                      machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, FAIRINO)
            fake.calls.clear()
            r = c.post("/api/v1/gripper/close", headers=h, json=GO)
            assert r.status_code == 200, r.text
            args = next(x for x in fake.calls if x[0] == "MoveGripper")[1]
            assert len(args) == 10
            assert args[:4] == (1, 100, 50, 30)
            assert args[5] == 0, "never blocking: a stop must get through"
            assert args[7:] == (0.0, 0, 0)

    def test_jaws_that_stop_on_a_part_confirm_the_grip(self, fake, tmp_path,
                                                       machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, FAIRINO)
            fake.hold_part(40)
            st = c.post("/api/v1/gripper/close", headers=h,
                        json=GO).json()["state"]
            assert st["position"] == 40
            assert st["grip"] == "confirmed"

    def test_jaws_that_close_fully_held_nothing(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, FAIRINO)
            st = c.post("/api/v1/gripper/close", headers=h,
                        json=GO).json()["state"]
            assert st["position"] == 100
            assert st["state"] == "closed_empty"

    def test_it_says_it_is_unverified(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            _setup(c, FAIRINO)
            st = _state(c)
            assert st["verified"] is False
            assert "not measured" in st["note"].replace("\n", " ")

    def test_a_gripper_the_controller_does_not_report_refuses(self, fake,
                                                              tmp_path,
                                                              machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, FAIRINO)
            app_mod.capabilities._map["gripper.position"] = type(
                "C", (), {"state": "absent"})()
            r = c.post("/api/v1/gripper/close", headers=h, json=GO)
            assert r.status_code == 409
            assert "no gripper is fitted" in r.text


class TestAStop:
    def test_it_drives_named_safe_values_before_it_stops_motion(
            self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, VACUUM)
            for name in ("sander_run", "machine_start"):
                c.put(f"/api/v1/signals/{name}", headers=h,
                      json={"value": 1, **GO})
            c.put("/api/v1/signals/tool_air", headers=h,
                  json={"value": 80, **GO})
            fake.calls.clear()
            r = c.post("/api/v1/motion/stop").json()
            assert r["ok"] is True, r
            names = [x[0] for x in fake.calls]
            assert names.index("SetDO") < names.index("ImmStopJOG")
            assert names.index("SetToolAO") < names.index("ImmStopJOG")
            assert fake.state.do[2] == 0
            assert fake.state.tool_ao[0] == 0
            assert machine.coils[0] == 0
            done = {o["output"]: o["result"]
                    for o in r["results"]["safe_signals"]}
            assert done == {"sander_run": "ok", "tool_air": "ok",
                            "machine_start": "ok"}
            assert "safe_signals_after_program_stop" in r["results"]

    def test_it_does_not_open_the_gripper(self, fake, tmp_path, machine):
        """Dropping the part is rarely the safe state."""
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, VACUUM)
            c.post("/api/v1/gripper/close", headers=h, json=GO)
            c.post("/api/v1/motion/stop")
            assert fake.state.tool_do[0] == 1
            assert _state(c)["commanded"] == "closed"

    def test_a_quiet_modbus_device_does_not_hold_up_the_stop(
            self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            _setup(c, VACUUM)
            machine.silent = True
            fake.calls.clear()
            t0 = time.monotonic()
            r = c.post("/api/v1/motion/stop").json()
            took = time.monotonic() - t0
            assert took < 2.0, f"stop took {took:.2f} s"
            assert r["results"]["StopMotion"] == "ok"
            assert r["ok"] is False
            assert "safe_signals: machine_start" in r["failed"]
            assert "safe_signals: sander_run" not in r["failed"]

    def test_the_lease_watchdog_drives_them_too(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _setup(c, VACUUM)
            c.put("/api/v1/signals/sander_run", headers=h,
                  json={"value": 1, **GO})
            lease = app_mod.control.held_by("motion")
            app_mod._on_lease_lapse("test", lease)
            assert fake.state.do[2] == 0
            assert machine.writes[-1] == ("coil", 0, 0)

    def test_named_safe_values_count_as_safe_outputs_for_health(
            self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            warn = " ".join(c.get("/api/v1/system/health").json()["warnings"])
            assert "no safe outputs are configured" in warn
            _setup(c)
            warn = " ".join(c.get("/api/v1/system/health").json()["warnings"])
            assert "no safe outputs are configured" not in warn

    def test_a_stop_with_no_map_is_unchanged(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            r = c.post("/api/v1/motion/stop").json()
            assert "safe_signals" not in r["results"]
            assert r["ok"] is True
