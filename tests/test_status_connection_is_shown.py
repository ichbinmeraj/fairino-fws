"""Which status connection the gateway has, in health and in the metrics.

A controller that restarts cannot keep its status connection, so the gateway
counts the connections it makes: the speed answer goes by that count
(fws/global_speed.py). Until now only that answer's `why` let a person see
it. Health and the metrics say it too: the source live status is read from,
and the number of the connection the gateway has now, counted from 1 since
the gateway started. A number that has gone up is a stream that was made
again.
"""
from __future__ import annotations

import contextlib
import socket
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod

HEALTH = "/api/v1/system/health"
METRICS = "/api/v1/metrics"


def _wait(pred, timeout=6.0, what="condition"):
    deadline = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.02)


def _numbers(text):
    """name{labels} -> value, of the exposition's lines that are not
    comments."""
    out = {}
    for line in text.splitlines():
        if line and not line.startswith("#"):
            name, _, value = line.rpartition(" ")
            out[name.strip()] = float(value)
    return out


@contextlib.contextmanager
def _gateway(fake, data_dir, with_status=True, **over):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "server.data_dir": str(data_dir), **over}))
    with TestClient(app_mod.app) as c:
        if with_status:
            _wait(lambda: app_mod.telemetry.snapshot()["fresh"],
                  what="status from the controller")
        yield c
    # 8083 serves one client: the next gateway on this controller gets
    # frames only once this one has let go.
    _wait(lambda: not fake._stream_client_connected,
          what="the gateway to let go of 8083")


@pytest.fixture
def client(fake, tmp_path):
    with _gateway(fake, tmp_path) as c:
        yield c


@pytest.fixture
def without_status(fake, tmp_path):
    """A gateway whose controller answers commands and sends no status: the
    status port it is given is closed."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    closed = s.getsockname()[1]
    s.close()
    with _gateway(fake, tmp_path, with_status=False,
                  **{"robot.telemetry_port": closed}) as c:
        yield c


def _the_controller_restarts(fake):
    """Every status connection ends, and the gateway's reader has made a
    new one that carries fresh status."""
    before = app_mod.telemetry.links
    assert fake.drop_status_clients() >= 1
    _wait(lambda: app_mod.telemetry.links > before
          and app_mod.telemetry.snapshot()["fresh"],
          what="the reader to connect again")


class TestHealth:
    def test_it_names_the_connection_it_has(self, client):
        assert client.get(HEALTH).json()["status_connection"] == {
            "source": "8083", "number": 1}

    def test_the_number_goes_up_when_the_stream_is_made_again(
            self, client, fake):
        _the_controller_restarts(fake)
        assert client.get(HEALTH).json()["status_connection"] == {
            "source": "8083", "number": 2}

    def test_without_a_connection_it_names_none(self, without_status):
        got = without_status.get(HEALTH).json()
        assert got["stream_connected"] is False
        assert got["status_connection"] is None


class TestMetrics:
    def test_they_name_the_source_and_the_connection(self, client):
        got = _numbers(client.get(METRICS).text)
        assert got['fws_telemetry_source{source="8083"}'] == 1.0
        assert got['fws_telemetry_connection_number{source="8083"}'] == 1.0

    def test_the_number_goes_up_when_the_stream_is_made_again(
            self, client, fake):
        _the_controller_restarts(fake)
        got = _numbers(client.get(METRICS).text)
        assert got['fws_telemetry_connection_number{source="8083"}'] == 2.0

    def test_without_a_connection_there_is_no_number(self, without_status):
        got = _numbers(without_status.get(METRICS).text)
        assert got["fws_telemetry_connected"] == 0.0
        assert not [k for k in got
                    if k.startswith("fws_telemetry_connection_number")]

    def test_they_carry_the_counts_health_has(self, client):
        """The same numbers, read at the same moment or later: none of them
        can go down."""
        health = client.get(HEALTH).json()
        got = _numbers(client.get(METRICS).text)
        assert (got["fws_event_loop_stalls_total"]
                >= health["event_loop_stalls"]["count"])
        assert (got["fws_controller_slow_calls_total"]
                >= health["slow_controller_calls"]["count"])
        assert (got["fws_controller_connect_stalls_total"]
                >= health["controller_connect_stalls"]["count"])
