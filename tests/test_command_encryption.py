"""Robot software 4.0 encrypts the command protocol (8080, UDP 20007) when
asked. FWS uses neither, so it only reports the state; these tests pin that
it reads it on 4.0, never asks an older release, and never fails the
firmware report over it."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.testing import FakeController


def _client(fake, tmp_path):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    return TestClient(app_mod.app)


@pytest.mark.parametrize("enabled", [False, True])
def test_40_reports_the_state(tmp_path, enabled):
    with FakeController.for_release("v4.0.2") as fake:
        fake.tls_enabled = enabled
        time.sleep(0.1)
        with _client(fake, tmp_path) as c:
            enc = c.get("/api/v1/system/firmware").json()["command_encryption"]
    assert enc["applies"] is True
    assert enc["enabled"] is enabled
    assert "20003" in enc["note"]


def test_older_releases_are_not_asked(tmp_path):
    with FakeController.for_release("v3.9.8") as fake:
        time.sleep(0.1)
        with _client(fake, tmp_path) as c:
            enc = c.get("/api/v1/system/firmware").json()["command_encryption"]
        assert "GetTLSEnableState" not in [m for m, _ in fake.calls]
    assert enc == {"applies": False, "enabled": False,
                   "note": "this release predates command encryption (4.0.0)"}


def test_a_failed_read_is_reported_not_raised(tmp_path):
    with FakeController.for_release("v4.0.2") as fake:
        fake.fail_once("GetTLSEnableState")
        time.sleep(0.1)
        with _client(fake, tmp_path) as c:
            r = c.get("/api/v1/system/firmware")
    assert r.status_code == 200
    enc = r.json()["command_encryption"]
    assert enc["enabled"] is None and enc["error"]
