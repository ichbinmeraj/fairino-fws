"""GET /system/profile: one versioned document with what a generator or an
agent must know about this controller (knowledge base 14 sec. 11)."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.testing import FakeController


def _client(fake):
    settings = config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
    })
    app_mod.create_app(settings)
    return TestClient(app_mod.app)


def _profile(c):
    deadline = time.monotonic() + 3.0
    while True:
        p = c.get("/api/v1/system/profile").json()
        if p["status_frame"]["length"] or time.monotonic() > deadline:
            return p
        time.sleep(0.1)


class TestProfile:
    def test_the_fr5_simulator(self, fake):
        with _client(fake) as c:
            p = _profile(c)
        assert p["profile_version"] == 1
        assert p["firmware"]["software"] == "v3.8.5.1"
        assert p["status_frame"]["length"] == 433
        assert p["status_frame"]["layout"] == "v3.8.5.1"
        assert p["lua"]["measured_on"] == "v3.8.5.1"
        assert p["lua"]["argument_counts"]["MoveL"]["accepted"] == [33]
        assert "NewAuxThread" in p["lua"]["present"]
        assert "GetSysVarvalue" in p["lua"]["absent"]
        assert p["faults"]["applies"].startswith("uncertain")
        assert "GetLuaList" in p["refused_calls"]
        assert any("listMethods" in s for s in p["never_do"])
        assert p["force_control"]["off_call_measured"] is False
        assert p["stops_without_the_gateway"]["program_heartbeat"]["proven"] is False

    @pytest.fixture
    def fr20(self):
        with FakeController(software_version="v3.8.1.1",
                            transfer_port_delay_s=0.05) as controller:
            time.sleep(0.15)
            yield controller

    def test_the_fr20_firmware(self, fr20):
        with _client(fr20) as c:
            p = _profile(c)
        assert p["firmware"]["software"] == "v3.8.1.1"
        assert p["faults"]["not_in_this_firmwares_manual"] == ["1/149"]
        assert p["force_control"]["off_call_measured"] is True
        # No Lua table was measured on 3.8.1.1: say so, do not borrow 3.8.5.1's.
        assert p["lua"]["measured_on"] is None
        assert "unproven" in p["lua"]["note"]
        # The argument counts that were measured on it are its own.
        counts = p["lua"]["argument_counts"]
        assert counts["MoveL"] == {
            "accepted": [30], "refused": [33],
            "known_by": counts["MoveL"]["known_by"]}
        assert "FR20" in counts["MoveL"]["known_by"]

    def test_it_is_read_only(self, fake):
        with _client(fake) as c:
            before = len(fake.calls)
            c.get("/api/v1/system/profile")
            writes = [n for n, *_ in fake.calls[before:]
                      if n.startswith(("Set", "Move", "Program", "File"))]
        assert writes == []
