"""Faster live data: /ws/state ?hz= and the recorder rate."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.recorder import FlightRecorder


def _settings(fake, tmp_path, **extra):
    return config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        **extra,
    })


def _rate(c, query: str, n: int = 20) -> float:
    with c.websocket_connect("/ws/state" + query) as ws:
        ws.receive_text()
        t0 = time.monotonic()
        for _ in range(n):
            ws.receive_text()
        return n / (time.monotonic() - t0)


def test_the_state_stream_pushes_at_the_rate_asked_up_to_the_cap(
        fake, tmp_path):
    app_mod.create_app(_settings(fake, tmp_path,
                                 **{"server.state_stream_max_hz": 40}))
    with TestClient(app_mod.app) as c:
        assert _rate(c, "", 10) < 13            # 10 Hz unless asked
        assert _rate(c, "?hz=30", 30) > 22
        assert _rate(c, "?hz=500", 40) < 48     # capped at 40
        assert _rate(c, "?hz=abc", 10) < 13     # nonsense means the default


def test_the_recorder_buffer_holds_a_minute_at_its_rate(tmp_path):
    r = FlightRecorder(tmp_path, sample_hz=100)
    assert r._ring.maxlen == 6000
    assert r.health()["sample_hz"] == 100
    assert FlightRecorder(tmp_path)._ring.maxlen == 600


def test_the_bounds_reach_the_fastest_cnde_rate():
    from pydantic import ValidationError

    from fws.config import ServerSettings
    s = ServerSettings(state_stream_max_hz=125, recorder_hz=125)
    assert s.state_stream_max_hz == 125 and s.recorder_hz == 125
    with pytest.raises(ValidationError):
        ServerSettings(state_stream_max_hz=126)
