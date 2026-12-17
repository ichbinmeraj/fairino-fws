"""The tool table against the active tool. Measured on the FR20 after its
upgrade to 3.9.8: the slots read zero by number while the active tool kept
its offset, and inverse kinematics solved 128 mm low."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import tool_table
from fws.testing import FakeController

API = "/api/v1"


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


@pytest.fixture
def fake398():
    with FakeController.for_release("v3.9.8") as controller:
        time.sleep(0.15)
        yield controller


class TestCheck:
    def test_agrees_when_the_slot_matches(self, fake398, tmp_path):
        with _client(fake398, tmp_path) as c:
            r = c.get(f"{API}/frames/tool-table").json()
        assert r["agrees"] is True and r["active"] == 1

    def test_a_reset_table_disagrees_and_says_why(self, fake398, tmp_path):
        fake398.tool_table_reset = True
        with _client(fake398, tmp_path) as c:
            r = c.get(f"{API}/frames/tool-table").json()
        assert r["agrees"] is False
        assert "inverse kinematics use the slot" in r["detail"]
        assert r["slot_value"] == [0.0] * 6

    def test_older_firmware_is_not_checked(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            r = c.get(f"{API}/frames/tool-table").json()
            slot = c.get(f"{API}/frames/tools/1")
        assert r["agrees"] is None and "3.8.6" in r["detail"]
        assert slot.status_code == 501

    def test_only_a_disagreement_refuses(self):
        def call(method, *a):
            return {"GetActualTCPNum": [0, 1],
                    "GetTCPOffset": [0, 0, 0, 128, 0, 0, 0],
                    "GetToolCoordWithID": [0, 0, 0, 0, 0, 0, 0]}[method]
        assert "128.0 mm" in tool_table.refusal(call)

        def unread(method, *a):
            raise OSError("no answer")
        assert tool_table.refusal(unread) is None


class TestSlotByNumber:
    def test_reads_one_slot(self, fake398, tmp_path):
        with _client(fake398, tmp_path) as c:
            r = c.get(f"{API}/frames/tools/1").json()
            bad = c.get(f"{API}/frames/tools/15")
        assert r["value"][2] == 50.0 and r["active"] is True
        assert bad.status_code == 422

    def test_it_is_read_only(self, fake398, tmp_path):
        with _client(fake398, tmp_path) as c:
            before = len(fake398.calls)
            c.get(f"{API}/frames/tool-table")
            c.get(f"{API}/frames/tools/2")
        writes = [n for n, *_ in fake398.calls[before:]
                  if n.startswith(("Set", "Move", "Program", "File"))]
        assert writes == []


class TestSandingRefuses:
    def test_readiness_names_the_reset_table(self, fake398, tmp_path):
        fake398.tool_table_reset = True
        with _client(fake398, tmp_path) as c:
            items = c.get(f"{API}/sanding/readiness").json()["items"]
        tt = next(i for i in items if i["id"] == "tool_table")
        assert tt["state"] == "blocked"
