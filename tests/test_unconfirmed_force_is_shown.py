"""The FR20's force reading is shown, labelled, before anyone confirms it.

On the FR20 (v3.8.1.1, 429-byte frame) the force block sits where the
manual puts it, but nothing had confirmed it, so the gateway dropped it:
the console's Wrist F/T card and GET /sensors/force stayed empty all day
while the cell's recorders read the same bytes from /telemetry/raw.

A person may see a documented reading as long as it is labelled. A guard
may not use it: guards read `ft`, which stays trusted-only.
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.testing import FakeController


def _wait(pred, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


@pytest.fixture(params=[433, 429], ids=["fr5-433", "fr20-429"])
def robot(request):
    with FakeController(jog_start_latency_s=0.05, transfer_port_delay_s=0.05,
                        frame_len=request.param) as c:
        time.sleep(0.15)
        yield c


@pytest.fixture
def client(robot, tmp_path):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": robot.host,
        "robot.rpc_port": robot.rpc_port,
        "robot.telemetry_port": robot.stream_port,
        "robot.upload_port": robot.upload_port,
        "robot.download_port": robot.download_port,
        "server.data_dir": str(tmp_path),
    }))
    with TestClient(app_mod.app) as c:
        assert _wait(lambda: app_mod.telemetry.snapshot().get("fresh"))
        yield c


def test_the_reading_reaches_the_snapshot_under_the_right_name(client, robot):
    snap = app_mod.telemetry.snapshot()
    if robot.frame_len == 433:
        # Checked on site: trusted, and nothing extra.
        assert snap["ft"] is not None and len(snap["ft"]) == 6
        assert snap["ft_unconfirmed"] is None
    else:
        # Documented only: the guards' key stays empty...
        assert snap["ft"] is None
        # ...and a person still sees the value.
        assert snap["ft_unconfirmed"] is not None
        assert len(snap["ft_unconfirmed"]) == 6


def test_sensors_force_answers_and_says_how_far_to_trust_it(client, robot):
    r = client.get("/api/v1/sensors/force")
    assert r.status_code == 200
    d = r.json()
    assert d["source"] == "telemetry-8083 offset 184"
    if robot.frame_len == 433:
        assert d["trust"] == "confirmed" and d["trust_note"] is None
    else:
        assert d["trust"] == "documented"
        assert "no guard uses it" in d["trust_note"]


def test_the_state_stream_carries_it(client, robot):
    with client.websocket_connect("/ws/state") as ws:
        f = ws.receive_json()
        for _ in range(10):
            if f.get("frame_len"):
                break
            f = ws.receive_json()
    if robot.frame_len == 429:
        assert f["ft"] is None
        assert f["ft_unconfirmed"] is not None


def test_an_attested_field_moves_to_ft(client, robot):
    if robot.frame_len != 429:
        pytest.skip("only the FR20 frame starts unconfirmed")
    r = client.post("/api/v1/telemetry/trust/ft/attest",
                    json={"who": "test", "note": "pushed the tool, Fz followed",
                          "confirm": True})
    assert r.status_code in (200, 423), r.text
    if r.status_code == 423:
        pytest.skip("attesting needs the config lease here")
    assert _wait(lambda: app_mod.telemetry.snapshot()["ft"] is not None)
    assert app_mod.telemetry.snapshot()["ft_unconfirmed"] is None
