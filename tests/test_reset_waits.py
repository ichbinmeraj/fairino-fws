"""Reset waits to see what happened.

16 Dec 2026, FR20: after a force-control travel limit (1/115) the console's
reset answered "still faulted" because the code was read at once; the fault
cleared a moment later. The person at the cell pressed reset about six
times.
"""
from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod


@pytest.fixture
def client(fake, tmp_path):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    with TestClient(app_mod.app) as c:
        yield c


def test_a_clean_reset_says_cleared(client, fake):
    fake.latch_fault(1, 115)
    d = client.post("/api/v1/errors/reset").json()
    assert d["cleared"] is True and d["relatched"] is False
    assert d["before"] == {"main": 1, "sub": 115}


def test_a_slow_controller_is_waited_for(client, fake, monkeypatch):
    """The controller reports the fault for a moment after the reset."""
    fake.latch_fault(1, 115)
    real = app_mod.driver.reset_errors

    def slow_reset():
        real()
        fake.latch_fault(1, 115)            # still shown right after...
        threading.Timer(0.5, fake.clear_fault).start()   # ...then gone

    monkeypatch.setattr(app_mod.driver, "reset_errors", slow_reset)
    d = client.post("/api/v1/errors/reset").json()
    assert d["cleared"] is True
    assert d["waited_s"] >= 0.5


def test_a_fault_that_comes_back_says_reset_will_not_help(
        client, fake, monkeypatch):
    fake.latch_fault(1, 115)
    real = app_mod.driver.reset_errors

    def relatching_reset():
        real()                               # clears...
        threading.Timer(0.3, fake.latch_fault, (1, 115)).start()  # ...returns

    monkeypatch.setattr(app_mod.driver, "reset_errors", relatching_reset)
    d = client.post("/api/v1/errors/reset").json()
    assert d["cleared"] is False and d["relatched"] is True
    assert "will not help" in d["why"]
    assert d["what_to_do"]
    assert d["fault"]["code"] == "1/115"


def test_a_fault_that_stays_gives_up_after_the_settle_time(
        client, fake, monkeypatch):
    monkeypatch.setattr(app_mod, "RESET_SETTLE_S", 0.5)
    fake.latch_fault(1, 115)
    monkeypatch.setattr(app_mod.driver, "reset_errors", lambda: None)
    t0 = time.monotonic()
    d = client.post("/api/v1/errors/reset").json()
    assert time.monotonic() - t0 < 2.0
    assert d["cleared"] is False and d["relatched"] is False
    assert "still reported" in d["why"]
