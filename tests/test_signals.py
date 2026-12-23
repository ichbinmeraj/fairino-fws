"""Named signals: one name per input or output, readings that say how far
they can be believed, and writes that go by name or not at all.

The properties pinned here are the ones a wiring mistake would otherwise
find first: two names on one address, a write to something never marked
writable, a value outside its bounds, a stale frame reported as a value, and
a Modbus host the API was able to choose.
"""
from __future__ import annotations

import json
import math
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.signals import Signal, SignalError, SignalStore, validate_signals
from fws.testing.fake_modbus import FakeModbusDevice

MAP = [
    {"name": "door_closed", "kind": "di", "index": 3, "group": "machine"},
    {"name": "part_present", "kind": "tool_di", "index": 1, "invert": True},
    {"name": "clamp", "kind": "do", "index": 5, "writable": True},
    {"name": "lamp", "kind": "do", "index": 6},
    {"name": "tool_valve", "kind": "tool_do", "index": 0, "writable": True,
     "safe_value": 0},
    {"name": "air_pressure", "kind": "ai", "index": 0, "scale": 0.1,
     "unit": "bar"},
    {"name": "spindle_speed", "kind": "ao", "index": 1, "writable": True,
     "scale": 30, "unit": "rpm", "min": 0, "max": 2400},
    {"name": "machine_ready", "source": "machine", "kind": "discrete_input",
     "index": 2},
    {"name": "machine_start", "source": "machine", "kind": "coil",
     "index": 0, "writable": True, "safe_value": 0},
    {"name": "torque_set", "source": "machine", "kind": "holding_register",
     "index": 10, "writable": True, "scale": 0.01, "unit": "Nm",
     "min": 0, "max": 5},
    {"name": "torque_result", "source": "machine", "kind": "input_register",
     "index": 4, "scale": 0.01, "signed": True, "unit": "Nm"},
    {"name": "cycle_done", "source": "machine", "kind": "input_register",
     "index": 5, "bit": 3},
]


@pytest.fixture
def machine():
    with FakeModbusDevice() as d:
        yield d


def _client(fake, tmp_path, machine=None, read_only=False, **over):
    devices = [] if machine is None else [{
        "name": "machine", "host": machine.host, "port": machine.port,
        "timeout_s": 0.5, "read_only": read_only}]
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": tmp_path,
        "modbus.devices": devices,
        **over,
    }))
    return TestClient(app_mod.app)


def _lease(c, domains=("motion", "config")):
    app_mod.control._leases.clear()
    tok = c.post("/api/v1/control", json={
        "client_id": "t", "domains": list(domains)}).json()["token"]
    return {"X-FWS-Control-Token": tok}


def _put_map(c, h, signals=MAP, **extra):
    return c.put("/api/v1/io/signals", headers=h, json={
        "signals": signals, "reason": "test wiring", "confirm": True,
        **extra})


def _wait_fresh(c):
    deadline = time.time() + 3
    while time.time() < deadline:
        if c.get("/api/v1/io").json()["fresh"]:
            return
        time.sleep(0.05)
    raise AssertionError("telemetry never became fresh")


# ------------------------------------------------------------ the map itself
class TestTheMapRefusesAMixUp:
    def test_two_names_on_one_address(self):
        with pytest.raises(SignalError, match="One input or output has one"):
            validate_signals([
                {"name": "a", "kind": "di", "index": 3},
                {"name": "b", "kind": "di", "index": 3}])

    def test_one_name_twice(self):
        with pytest.raises(SignalError, match="two signals are named"):
            validate_signals([
                {"name": "a", "kind": "di", "index": 3},
                {"name": "a", "kind": "di", "index": 4}])

    @pytest.mark.parametrize("bad, why", [
        ({"name": "x", "kind": "di", "index": 16}, "0..15"),
        ({"name": "x", "kind": "tool_do", "index": 2}, "0..1"),
        ({"name": "x", "kind": "di", "index": 0, "writable": True},
         "is an input"),
        ({"name": "x", "kind": "coil", "index": 0}, "Modbus table"),
        ({"name": "x", "source": "plc", "kind": "do", "index": 0},
         "controller I/O"),
        ({"name": "x", "kind": "do", "index": 0, "safe_value": 0},
         "safe_value needs a writable"),
        ({"name": "x", "kind": "do", "index": 0, "writable": True,
          "safe_value": 2}, "0 or 1"),
        ({"name": "x", "kind": "ao", "index": 0, "scale": 0}, "scale"),
        ({"name": "x", "kind": "ao", "index": 0, "invert": True}, "invert"),
        ({"name": "x", "source": "plc", "kind": "holding_register",
          "index": 0, "bit": 1, "writable": True}, "one bit of a register"),
        ({"name": "Bad Name", "kind": "di", "index": 0}, "name"),
        ({"name": "x", "kind": "di", "index": 0, "hazard": True},
         "hazard marks an output"),
        ({"name": "x", "kind": "di", "index": 0, "colour": "red"}, "colour"),
    ])
    def test_a_signal_that_cannot_mean_what_it_says(self, bad, why):
        with pytest.raises(SignalError, match=why):
            validate_signals([bad])

    def test_a_modbus_signal_needs_a_configured_device(self):
        with pytest.raises(SignalError, match="no Modbus device named"):
            validate_signals(
                [{"name": "x", "source": "plc", "kind": "coil", "index": 0}],
                devices=["machine"])

    def test_a_read_only_device_cannot_carry_a_writable_signal(self):
        with pytest.raises(SignalError, match="read-only"):
            validate_signals(
                [{"name": "x", "source": "plc", "kind": "coil", "index": 0,
                  "writable": True}],
                devices=["plc"], read_only=lambda name: True)


class TestConversion:
    def test_invert_flips_both_ways(self):
        s = Signal(name="x", kind="do", index=0, writable=True, invert=True)
        assert s.to_value(0) == 1
        assert s.to_raw(1) == 0

    def test_analog_scale_and_bounds(self):
        s = Signal(name="x", kind="ao", index=0, writable=True, scale=30,
                   min=0, max=2400, unit="rpm")
        assert s.to_value(50) == 1500
        assert s.to_raw(1500) == 50
        with pytest.raises(SignalError, match="above its maximum 2400"):
            s.to_raw(2401)

    def test_a_digital_signal_takes_only_0_or_1(self):
        s = Signal(name="x", kind="do", index=0, writable=True)
        with pytest.raises(SignalError, match="0 or 1"):
            s.to_raw(2)

    @pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
    def test_a_value_that_is_not_finite_is_inside_no_bounds(self, value):
        """NaN is neither below a minimum nor above a maximum, so the two
        checks for "outside" pass it, and a signal without bounds passes an
        infinity."""
        bounded = Signal(name="x", kind="ao", index=0, writable=True,
                         scale=30, min=0, max=2400)
        without = Signal(name="y", kind="ao", index=1, writable=True)
        digital = Signal(name="z", kind="do", index=0, writable=True)
        for s in (bounded, without):
            with pytest.raises(SignalError,
                               match="is not a finite number") as e:
                s.to_raw(value)
            assert e.value.status == 422
        with pytest.raises(SignalError, match="0 or 1"):
            digital.to_raw(value)

    def test_the_lua_hint_is_the_controller_call(self):
        assert Signal(name="x", kind="di", index=3).lua() == {
            "read": "GetDI(3,0)"}
        assert Signal(name="x", kind="tool_do", index=1).lua() == {
            "write": "SetToolDO(1,{value},0,0)"}
        assert Signal(name="x", source="plc", kind="coil",
                      index=0).lua() is None


class TestTheStore:
    def test_it_survives_a_restart(self, tmp_path):
        path = tmp_path / "io.json"
        store = SignalStore(path)
        store.replace(validate_signals(MAP[:3]))
        again = SignalStore(path)
        assert [s.name for s in again.all()] == [
            "door_closed", "part_present", "clamp"]
        assert again.revision == 1

    def test_a_stale_revision_is_refused(self, tmp_path):
        store = SignalStore(tmp_path / "io.json")
        store.replace(validate_signals(MAP[:1]))
        with pytest.raises(SignalError, match="revision 1, not 0") as e:
            store.replace(validate_signals(MAP[:2]), expected_revision=0)
        assert e.value.status == 409

    def test_a_file_that_cannot_be_read_names_nothing(self, tmp_path):
        path = tmp_path / "io.json"
        path.write_text("{ not json")
        store = SignalStore(path)
        assert store.all() == []
        assert store.load_error

    def test_a_hand_edited_mix_up_is_not_loaded(self, tmp_path):
        """The file is the source of truth, so it gets the same checks as
        the API: a duplicate address typed in by hand names nothing."""
        path = tmp_path / "io.json"
        path.write_text(json.dumps({"signals": [
            {"name": "a", "kind": "di", "index": 1},
            {"name": "b", "kind": "di", "index": 1}]}))
        store = SignalStore(path)
        assert store.all() == []
        assert "one name" in store.load_error

    def test_other_sections_are_kept(self, tmp_path):
        path = tmp_path / "io.json"
        store = SignalStore(path)
        store.put_section("gripper", {"type": "none"})
        store.replace(validate_signals(MAP[:1]))
        assert SignalStore(path).section("gripper") == {"type": "none"}

    def test_names_for_the_program_generator(self, tmp_path):
        store = SignalStore(tmp_path / "io.json")
        store.replace(validate_signals(MAP[:6]))
        assert store.io_names() == {
            ("box_in", 3): "door_closed", ("tool_in", 1): "part_present",
            ("box", 5): "clamp", ("box", 6): "lamp", ("tool", 0): "tool_valve"}

    def test_which_outputs_a_stop_drives(self, tmp_path):
        store = SignalStore(tmp_path / "io.json")
        store.replace(validate_signals(MAP[:5]))
        assert store.drives_safe("tool_do", 0)
        assert not store.drives_safe("do", 5)


# ------------------------------------------------------------- over the API
class TestChangingTheMap:
    def test_it_needs_confirm_and_a_reason(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _lease(c)
            r = c.put("/api/v1/io/signals", headers=h, json={
                "signals": MAP, "reason": "test wiring"})
            assert r.status_code == 400
            r = c.put("/api/v1/io/signals", headers=h, json={
                "signals": MAP, "confirm": True})
            assert r.status_code == 422

    def test_a_good_map_is_stored_served_and_audited(self, fake, tmp_path,
                                                     machine):
        with _client(fake, tmp_path, machine) as c:
            h = _lease(c)
            r = _put_map(c, h)
            assert r.status_code == 200, r.text
            doc = c.get("/api/v1/io/signals").json()
            assert doc["revision"] == 1
            assert doc["modbus_devices"] == ["machine"]
            door = next(s for s in doc["signals"] if s["name"] == "door_closed")
            assert door["direction"] == "in"
            assert door["type"] == "digital"
            assert door["lua"] == {"read": "GetDI(3,0)"}
            ev = c.get("/api/v1/events?action=io.signals").json()["events"][0]
            assert ev["reason"] == "test wiring"
            assert "door_closed" in ev["added"]
            assert json.loads((tmp_path / "io.json").read_text())["signals"]

    def test_a_mix_up_is_a_422_and_changes_nothing(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            h = _lease(c)
            r = _put_map(c, h, [
                {"name": "a", "kind": "do", "index": 1},
                {"name": "b", "kind": "do", "index": 1}])
            assert r.status_code == 422
            assert "one name" in r.text
            assert c.get("/api/v1/io/signals").json()["signals"] == []

    def test_a_device_the_config_does_not_name_is_refused(self, fake,
                                                          tmp_path):
        """The API maps signals onto devices. It cannot add a host."""
        with _client(fake, tmp_path) as c:
            h = _lease(c)
            r = _put_map(c, h, [{"name": "x", "source": "elsewhere",
                                 "kind": "coil", "index": 0}])
            assert r.status_code == 422
            assert "fws.toml" in r.text


class TestReading:
    def test_an_untrusted_frame_field_is_asked_over_rpc(self, fake, tmp_path):
        """Digital inputs are only `documented` in the v3.8.5.1 frame, so one
        input is read from the controller itself."""
        with _client(fake, tmp_path) as c:
            _put_map(c, _lease(c), MAP[:7])
            fake.set_input("di", 3, 1)
            r = c.get("/api/v1/signals/door_closed").json()
            assert r["value"] == 1
            assert r["source"] == "rpc"
            assert r["trusted"] is True

    def test_invert_and_scale_apply_to_readings(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            _put_map(c, _lease(c), MAP[:7])
            fake.set_input("tool_di", 1, 0)
            fake.set_input("ai", 0, 62.0)
            assert c.get("/api/v1/signals/part_present").json()["value"] == 1
            air = c.get("/api/v1/signals/air_pressure").json()
            assert air["value"] == pytest.approx(6.2)
            assert air["unit"] == "bar"

    def test_the_list_reads_the_frame_and_labels_its_trust(self, fake,
                                                           tmp_path):
        with _client(fake, tmp_path) as c:
            _put_map(c, _lease(c), MAP[:7])
            fake.set_input("di", 3, 1)
            _wait_fresh(c)
            time.sleep(0.25)
            rows = {s["name"]: s
                    for s in c.get("/api/v1/signals").json()["signals"]}
            door = rows["door_closed"]
            assert door["value"] == 1
            assert door["source"] == "frame"
            assert door["trust"] == "documented"
            assert door["trusted"] is False, (
                "a documented-only field must not read as trusted")

    def test_an_output_shows_what_the_gateway_last_wrote(self, fake,
                                                         tmp_path):
        with _client(fake, tmp_path) as c:
            h = _lease(c)
            _put_map(c, h, MAP[:7])
            c.put("/api/v1/signals/clamp", headers=h,
                  json={"value": 1, "confirm": True})
            _wait_fresh(c)
            time.sleep(0.25)
            r = c.get("/api/v1/signals/clamp").json()
            assert r["commanded"]["value"] == 1
            assert r["value"] == 1 and r["source"] == "frame"

    def test_a_stale_stream_is_unknown_not_a_value(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            _put_map(c, _lease(c), MAP[:7])
            _wait_fresh(c)
            app_mod.telemetry.fresh_s = 0.0      # every frame is now old
            r = c.get("/api/v1/signals/clamp").json()
            assert r["value"] is None
            assert "not fresh" in r["error"]

    def test_an_unknown_name_is_a_404(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            assert c.get("/api/v1/signals/nope").status_code == 404

    def test_modbus_signals(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            _put_map(c, _lease(c))
            machine.discrete_inputs[2] = 1
            machine.input_registers[4] = 0x10000 - 150      # -1.50 Nm
            machine.input_registers[5] = 0b1000
            get = lambda n: c.get(f"/api/v1/signals/{n}").json()  # noqa: E731
            assert get("machine_ready")["value"] == 1
            assert get("machine_ready")["source"] == "modbus"
            assert get("torque_result")["value"] == pytest.approx(-1.5)
            assert get("cycle_done")["value"] == 1

    def test_a_device_that_does_not_answer_is_unknown(self, fake, tmp_path,
                                                      machine):
        with _client(fake, tmp_path, machine) as c:
            _put_map(c, _lease(c))
            machine.silent = True
            r = c.get("/api/v1/signals/machine_ready").json()
            assert r["value"] is None
            assert "did not answer" in r["error"]


class TestTheIOView:
    def test_it_lists_every_point_with_its_name(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            _put_map(c, _lease(c), MAP[:7])
            fake.set_input("di", 3, 1)
            _wait_fresh(c)
            time.sleep(0.25)
            v = c.get("/api/v1/io").json()
            assert len(v["di"]) == 16 and len(v["do"]) == 16
            assert len(v["tool_di"]) == 2 and len(v["ai"]) == 2
            assert v["di"][3] == {"index": 3, "name": "door_closed",
                                  "raw": 1, "value": 1}
            assert v["di"][4]["name"] is None
            assert v["trust"]["di"] == "documented"

    def test_verify_compares_the_frame_with_the_controller(self, fake,
                                                           tmp_path):
        with _client(fake, tmp_path) as c:
            fake.set_input("di", 3, 1)
            _wait_fresh(c)
            time.sleep(0.25)
            v = c.get("/api/v1/io?verify=true").json()
            assert v["di"][3]["rpc"] == 1
            assert v["checked_against_rpc"] == {"mismatches": []}


class TestWriting:
    def test_a_named_output_reaches_the_controller(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            h = _lease(c)
            _put_map(c, h, MAP[:7])
            fake.calls.clear()
            r = c.put("/api/v1/signals/clamp", headers=h,
                      json={"value": 1, "confirm": True})
            assert r.status_code == 200, r.text
            assert ("SetDO", (5, 1)) in fake.calls
            r = c.put("/api/v1/signals/tool_valve", headers=h,
                      json={"value": 1, "confirm": True})
            assert r.status_code == 200, r.text
            assert fake.state.tool_do[0] == 1
            ev = c.get("/api/v1/events?action=signal.write").json()["events"]
            # The audit log is shared by the whole test run: look for these
            # two, not for these two only.
            assert {"clamp", "tool_valve"} <= {e["name"] for e in ev}

    def test_an_analog_output_is_scaled_to_the_dac(self, fake, tmp_path):
        """1500 rpm at 30 rpm per percent is 50 %, which is 2047.5 counts."""
        with _client(fake, tmp_path) as c:
            h = _lease(c)
            _put_map(c, h, MAP[:7])
            r = c.put("/api/v1/signals/spindle_speed", headers=h,
                      json={"value": 1500, "confirm": True})
            assert r.status_code == 200, r.text
            assert fake.state.ao[1] == pytest.approx(2047.5)

    def test_out_of_bounds_is_refused_before_the_wire(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            h = _lease(c)
            _put_map(c, h, MAP[:7])
            fake.calls.clear()
            r = c.put("/api/v1/signals/spindle_speed", headers=h,
                      json={"value": 2500, "confirm": True})
            assert r.status_code == 422
            assert not [x for x in fake.calls if x[0] == "SetAO"]

    def test_an_output_not_marked_writable_is_refused(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            h = _lease(c)
            _put_map(c, h, MAP[:7])
            fake.calls.clear()
            r = c.put("/api/v1/signals/lamp", headers=h,
                      json={"value": 1, "confirm": True})
            assert r.status_code == 403
            assert not [x for x in fake.calls if x[0] == "SetDO"]

    def test_no_confirm_is_a_400(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            h = _lease(c)
            _put_map(c, h, MAP[:7])
            r = c.put("/api/v1/signals/clamp", headers=h, json={"value": 1})
            assert r.status_code == 400

    def test_a_write_needs_the_lease_by_default(self, fake, tmp_path):
        with _client(fake, tmp_path, **{
                "safety.require_lease_for_writes": True}) as c:
            h = _lease(c)
            _put_map(c, h, MAP[:7])
            app_mod.control._leases.clear()
            r = c.put("/api/v1/signals/clamp",
                      json={"value": 1, "confirm": True})
            assert r.status_code == 428

    def test_a_hazard_output_needs_a_reason_to_leave_its_safe_value(
            self, fake, tmp_path):
        gun = {"name": "spray_gun", "kind": "do", "index": 0,
               "writable": True, "hazard": True, "safe_value": 0}
        with _client(fake, tmp_path) as c:
            h = _lease(c)
            _put_map(c, h, [gun])
            fake.calls.clear()
            r = c.put("/api/v1/signals/spray_gun", headers=h,
                      json={"value": 1, "confirm": True})
            assert r.status_code == 400 and "reason" in r.text
            assert not [x for x in fake.calls if x[0] == "SetDO"]
            r = c.put("/api/v1/signals/spray_gun", headers=h, json={
                "value": 1, "confirm": True, "reason": "nozzle test"})
            assert r.status_code == 200, r.text
            ev = c.get("/api/v1/events?action=signal.write").json()
            assert ev["events"][0]["reason"] == "nozzle test"
            # Back to safe never needs one.
            r = c.put("/api/v1/signals/spray_gun", headers=h,
                      json={"value": 0, "confirm": True})
            assert r.status_code == 200, r.text

    def test_modbus_writes(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _lease(c)
            _put_map(c, h)
            assert c.put("/api/v1/signals/machine_start", headers=h, json={
                "value": 1, "confirm": True}).status_code == 200
            assert c.put("/api/v1/signals/torque_set", headers=h, json={
                "value": 1.25, "confirm": True}).status_code == 200
            assert machine.writes == [("coil", 0, 1),
                                      ("holding_register", 10, 125)]

    def test_a_refusing_device_is_a_502_a_silent_one_a_503(self, fake,
                                                           tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            h = _lease(c)
            _put_map(c, h)
            body = {"value": 1, "confirm": True}
            machine.exception = 4
            assert c.put("/api/v1/signals/machine_start", headers=h,
                         json=body).status_code == 502
            machine.exception, machine.silent = None, True
            assert c.put("/api/v1/signals/machine_start", headers=h,
                         json=body).status_code == 503


class TestModbusDevices:
    def test_a_read_only_device_takes_no_writable_signal(self, fake, tmp_path,
                                                         machine):
        with _client(fake, tmp_path, machine, read_only=True) as c:
            r = _put_map(c, _lease(c))
            assert r.status_code == 422
            assert "read-only" in r.text

    def test_the_device_list_and_a_table_read(self, fake, tmp_path, machine):
        with _client(fake, tmp_path, machine) as c:
            machine.holding_registers[10] = 7
            d = c.get("/api/v1/modbus/devices").json()["devices"][0]
            assert d["name"] == "machine" and d["read_only"] is False
            r = c.get("/api/v1/modbus/devices/machine/read", params={
                "table": "holding_register", "address": 10, "count": 2})
            assert r.json()["values"] == [7, 0]
            assert c.get("/api/v1/modbus/devices/nope/read", params={
                "table": "coil", "address": 0}).status_code == 404

    def test_there_is_no_route_that_writes_by_address(self):
        """A machine's start coil is reached by its name or not at all."""
        from fws.contract import snapshot
        paths = snapshot(app_mod.app)["paths"]
        for path, methods in paths.items():
            if "/modbus/" in path:
                assert set(methods) == {"get"}, path

    def test_a_device_at_the_controller_address_refuses_to_start(self):
        s = config_mod.load(**{"robot.ip": "192.168.57.2", "modbus.devices": [
            {"name": "plc", "host": "192.168.57.2"}]})
        assert any("robot controller" in p for p in s.check_safe_to_start())

    @pytest.mark.parametrize("device", [
        {"name": "controller", "host": "10.0.0.5"},
        {"name": "plc", "host": "machine.local"},
    ])
    def test_a_bad_device_is_a_config_error(self, device):
        with pytest.raises(ValueError):
            config_mod.load(**{"modbus.devices": [device]})

    def test_device_names_are_unique(self):
        with pytest.raises(ValueError, match="unique"):
            config_mod.load(**{"modbus.devices": [
                {"name": "plc", "host": "10.0.0.5"},
                {"name": "plc", "host": "10.0.0.6"}]})


# ------------------------------------------------- a number that is not one
ANALOG = {"name": "spindle_speed", "kind": "ao", "index": 1, "writable": True,
          "scale": 30, "offset": 0, "unit": "rpm", "min": 0, "max": 2400,
          "safe_value": 0}
NUMBERS = ("scale", "offset", "min", "max", "safe_value")


class TestANumberThatIsNotFinite:
    """A signal reaches the route as free-form data, so the route's own
    model does not read its numbers; the signal's model does. NaN there is
    not harmless: as `min` or `max` it bounds nothing, as `scale` it makes
    every reading NaN, and as `safe_value` it is what a stop would write.
    The route test is named in tests/test_numbers_from_outside.py."""

    @pytest.mark.parametrize("number", [math.nan, math.inf, -math.inf,
                                        "nan", "inf"])
    @pytest.mark.parametrize("field", NUMBERS)
    def test_in_a_signal(self, field, number):
        with pytest.raises(SignalError, match=rf"invalid signal: {field}: "
                                              rf".*finite") as e:
            validate_signals([{**ANALOG, field: number}])
        assert e.value.status == 422

    @pytest.mark.parametrize("token", (
        "NaN", "Infinity", "-Infinity", "1e999", '"nan"', '"inf"',
        "1" + "0" * 400))     # a whole number too large for a double
    @pytest.mark.parametrize("field", NUMBERS)
    def test_the_route_refuses_it_and_keeps_the_map(self, fake, tmp_path,
                                                    field, token):
        with _client(fake, tmp_path) as c:
            h = _lease(c)
            assert _put_map(c, h, MAP[:3]).status_code == 200
            body = json.dumps({
                "signals": [*MAP[:3], {**ANALOG, field: "__n__"}],
                "reason": "test wiring", "confirm": True,
            }).replace('"__n__"', token)
            r = c.put("/api/v1/io/signals", content=body,
                      headers={**h, "content-type": "application/json"})
            assert r.status_code == 422, r.text
            assert f"invalid signal: {field}: " in r.json()["detail"]
            now = c.get("/api/v1/io/signals").json()
            assert now["revision"] == 1
            assert [s["name"] for s in now["signals"]] == [
                "door_closed", "part_present", "clamp"]

    def test_the_route_takes_the_signal_without_it(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            r = _put_map(c, _lease(c), [*MAP[:3], ANALOG])
            assert r.status_code == 200, r.text

    def test_a_stored_map_that_holds_one_is_not_loaded(self, tmp_path):
        """Python writes NaN into a JSON file and reads it back, so a map
        stored by a gateway that still took it, or edited by hand, can hold
        one. It gets what any map that fails its checks gets: nothing is
        named, and the reason is kept for health."""
        path = tmp_path / "io.json"
        path.write_text(json.dumps({"revision": 3, "signals": [
            {**ANALOG, "safe_value": math.nan}]}))
        store = SignalStore(path)
        assert store.all() == []
        assert "safe_value" in store.load_error
        assert "finite" in store.load_error
