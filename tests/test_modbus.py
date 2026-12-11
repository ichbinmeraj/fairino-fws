"""The Modbus TCP client, against the fake device.

What these pin: the six functions a handshake needs, a refusal that names the
device's exception, a device that goes quiet costing one timeout and no more,
and a dropped idle connection being reopened without the caller noticing.
"""
from __future__ import annotations

import time

import pytest

from fws.modbus import ModbusClient, ModbusError
from fws.testing.fake_modbus import FakeModbusDevice


@pytest.fixture
def device():
    with FakeModbusDevice() as d:
        yield d


@pytest.fixture
def client(device):
    c = ModbusClient(device.host, device.port, timeout=0.5)
    yield c
    c.close()


class TestReads:
    def test_bits_come_back_in_address_order(self, device, client):
        device.discrete_inputs[3] = 1
        device.discrete_inputs[10] = 1
        got = client.read("discrete_input", 0, 12)
        assert got == [0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 0]

    def test_coils_and_both_register_tables(self, device, client):
        device.coils[7] = 1
        device.holding_registers[100] = 1200
        device.input_registers[2] = 65535
        assert client.read("coil", 7, 1) == [1]
        assert client.read("holding_register", 100, 2) == [1200, 0]
        assert client.read("input_register", 2, 1) == [65535]

    def test_an_unknown_table_is_refused_before_the_wire(self, device, client):
        with pytest.raises(ModbusError, match="unknown table"):
            client.read("register", 0, 1)
        assert device.requests == 0


class TestWrites:
    def test_a_coil_and_a_register(self, device, client):
        client.write("coil", 4, 1)
        client.write("holding_register", 9, 4321)
        assert device.coils[4] == 1
        assert device.holding_registers[9] == 4321
        assert device.writes == [("coil", 4, 1), ("holding_register", 9, 4321)]

    @pytest.mark.parametrize("table", ["discrete_input", "input_register"])
    def test_an_input_table_cannot_be_written(self, device, client, table):
        with pytest.raises(ModbusError, match="cannot be written"):
            client.write(table, 0, 1)
        assert device.requests == 0

    def test_a_register_value_must_fit(self, device, client):
        with pytest.raises(ModbusError, match=r"0\.\.65535"):
            client.write("holding_register", 0, 70000)


class TestWhenTheDeviceMisbehaves:
    def test_an_exception_answer_names_its_meaning(self, device, client):
        device.max_address = 10
        with pytest.raises(ModbusError, match="illegal data address") as e:
            client.read("holding_register", 50, 1)
        assert e.value.code == 2

    def test_a_silent_device_costs_one_timeout(self, device, client):
        device.silent = True
        t0 = time.monotonic()
        with pytest.raises(ModbusError, match="did not answer") as e:
            client.read("coil", 0, 1)
        assert time.monotonic() - t0 < 1.2, "one timeout, not a retry of it"
        assert e.value.code is None
        assert client.last_error

    def test_a_dropped_idle_connection_is_reopened(self, device, client):
        assert client.read("coil", 0, 1) == [0]
        device.drop_next = True
        device.coils[0] = 1
        assert client.read("coil", 0, 1) == [1]

    def test_nothing_listening_is_an_error_not_a_hang(self):
        with FakeModbusDevice() as d:
            port = d.port
        c = ModbusClient("127.0.0.1", port, timeout=0.5)
        with pytest.raises(ModbusError, match="did not answer"):
            c.read("coil", 0, 1)
