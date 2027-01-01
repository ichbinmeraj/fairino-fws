"""Faster live data: /ws/state ?hz= and the recorder rate."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.recorder import FlightRecorder

#: What a measured rate has to beat to be more than the default of 10 Hz,
#: and what the default has to stay under.
#:
#: A rate is measured over half a second or a second, so a moment in which
#: the machine stands still is in it whole. The floors were 30 for the cap
#: of 40 and 22 for 30 Hz, which left room for 0.14 s of that. A shared
#: runner took more: 29.92 for the cap (GitHub, Python 3.12, 1 Jan 2027).
#: What these tests are for is that a rate that was asked for is not the
#: default; the exact pause for each is held without a clock, in
#: test_the_pause_between_two_frames_is_always_a_time.
MORE_THAN_THE_DEFAULT = 13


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
        # 10 Hz unless asked
        assert _rate(c, "", 10) < MORE_THAN_THE_DEFAULT
        assert _rate(c, "?hz=30", 30) > MORE_THAN_THE_DEFAULT
        assert _rate(c, "?hz=500", 40) < 48     # capped at 40
        # nonsense means the default
        assert _rate(c, "?hz=abc", 10) < MORE_THAN_THE_DEFAULT


@pytest.mark.parametrize("asked", ["nan", "NaN", "-nan", "+NaN"])
def test_a_rate_that_is_not_a_number_is_the_default(fake, tmp_path, asked):
    """`?hz=NaN` is what a page writes for 0/0. NaN is neither under the
    floor nor over the cap, so clamping hands it on as it came, and the
    pause between two frames is NaN seconds. uvloop refuses such a pause,
    and so does asyncio from Python 3.13: the stream ends after its first
    frame. asyncio before 3.13 takes it and ends the pause when any other
    timer of the loop is due, so on those this test passes with or without
    the reading it is about; the one under it does not."""
    app_mod.create_app(_settings(fake, tmp_path,
                                 **{"server.state_stream_max_hz": 40}))
    with TestClient(app_mod.app) as c:
        assert _rate(c, f"?hz={asked}", 10) < MORE_THAN_THE_DEFAULT


@pytest.mark.parametrize("asked, hz", [
    (None, 10.0), ("", 10.0), ("abc", 10.0), ("1e", 10.0),
    ("nan", 10.0), ("NaN", 10.0), ("-nan", 10.0), (" nan ", 10.0),
    ("30", 30.0), ("12.5", 12.5), ("40", 40.0), ("41", 40.0), ("500", 40.0),
    ("inf", 40.0), ("Infinity", 40.0), ("1e999", 40.0),
    ("1", 1.0), ("0.5", 1.0), ("0", 1.0), ("-3", 1.0), ("-inf", 1.0),
])
def test_the_pause_between_two_frames_is_always_a_time(asked, hz):
    period = app_mod._stream_period_s(asked, 40.0)
    assert period == pytest.approx(1.0 / hz)
    assert 1.0 / 40.0 <= period <= 1.0


@pytest.mark.parametrize("asked, floor, top", [
    ("inf", MORE_THAN_THE_DEFAULT, 48),                         # the cap
    ("Infinity", MORE_THAN_THE_DEFAULT, 48),
    ("1e999", MORE_THAN_THE_DEFAULT, 48),
    ("-inf", 0.5, 1.6), ("-1e999", 0.5, 1.6), ("0", 0.5, 1.6),  # the floor
])
def test_a_rate_beyond_every_number_is_clamped_like_any_other(
        fake, tmp_path, asked, floor, top):
    """An infinity has a side, so the clamp reads it right: more than the
    cap is the cap, less than the floor is the floor, 1 Hz."""
    app_mod.create_app(_settings(fake, tmp_path,
                                 **{"server.state_stream_max_hz": 40}))
    with TestClient(app_mod.app) as c:
        n = 20 if top > 2 else 2
        assert floor < _rate(c, f"?hz={asked}", n) < top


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
