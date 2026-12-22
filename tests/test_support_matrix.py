"""The firmware support matrix (fws/support_matrix.py) and
GET /system/support."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import firmware as fw
from fws import support_matrix as sm
from fws.protocol.firmware_wire import RELEASES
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


class TestMatrix:
    def test_every_release_in_the_call_table_is_described(self):
        # Regenerating firmware_wire.py after a Fairino release must come
        # with a decision here; this is what forces it.
        assert sm.unlisted_in_matrix() == []

    def test_releases_are_in_order_and_known_to_the_call_table(self):
        versions = [r["version"] for r in sm.report(None, None)["releases"]]
        assert versions == sorted(versions, key=sm._key)
        table = {r[0] for r in RELEASES}
        assert set(versions) <= table

    def test_the_target_has_the_comms_loss_stop(self):
        assert sm._at_least(sm.UPGRADE_TARGET, sm.COMMS_LOSS_STOP_FROM)
        assert sm.UPGRADE_TARGET in sm.MATRIX

    @pytest.mark.parametrize("text, status, stop", [
        ("v3.8.1.1", sm.VERIFIED, False),
        ("v3.8.5.1", sm.VERIFIED, False),
        ("V3.9.8", sm.TARGET, True),
        ("3.9.4", sm.DOCUMENTED, True),
        ("3.8.7", sm.DOCUMENTED, False),
        ("9.0.0", sm.UNLISTED, True),
    ])
    def test_status(self, text, status, stop):
        v = fw.FirmwareVersion.parse(text)
        assert sm.status_of(v) == status
        assert sm.summary(text, v)["comms_loss_stop"] is stop

    @pytest.mark.parametrize("text, form", [
        ("v3.8.1.1", "full_path"), ("v3.8.5.1", "full_path"),
        ("3.9.6", "full_path"), ("3.9.7", "name_only"),
        ("V3.9.8", "name_only"), ("4.0.2", "name_only"),
    ])
    def test_program_load_form(self, text, form):
        v = fw.FirmwareVersion.parse(text)
        assert sm.program_load_form(v) == form
        assert sm.facts(v)["program_load"]["value"] == form

    def test_unknown_version(self):
        s = sm.summary(None, None)
        assert s["status"] == sm.UNKNOWN
        assert s["comms_loss_stop"] is None
        assert s["program_load"] is None

    def test_newer_releases_are_listed_for_an_old_arm(self):
        v = fw.FirmwareVersion.parse("3.8.1.1")
        newer = sm.summary("v3.8.1.1", v)["newer_releases"]
        assert newer[0] == "3.8.2" and "3.9.8" in newer


class TestRoute:
    @pytest.fixture
    def fr20(self):
        with FakeController(software_version="v3.8.1.1",
                            transfer_port_delay_s=0.05) as controller:
            time.sleep(0.15)
            yield controller

    def test_fr20(self, fr20):
        with _client(fr20) as c:
            r = c.get("/api/v1/system/support").json()
            p = c.get("/api/v1/system/profile").json()
        me = r["this_controller"]
        assert me["status"] == sm.VERIFIED
        assert me["arm_on_site"] == "FR20"
        assert me["comms_loss_stop"] is False
        assert me["release"]["version"] == "3.8.1"
        assert r["upgrade_target"] == sm.UPGRADE_TARGET
        assert p["support"]["status"] == sm.VERIFIED
        assert p["support"]["upgrade_target"] == sm.UPGRADE_TARGET

    def test_it_is_read_only(self, fake):
        with _client(fake) as c:
            before = len(fake.calls)
            c.get("/api/v1/system/support")
            writes = [n for n, *_ in fake.calls[before:]
                      if n.startswith(("Set", "Move", "Program", "File"))]
        assert writes == []


def test_the_published_table_matches_the_matrix():
    """docs/firmware-support.md's per-release table is generated; a firmware
    fact added to the matrix must reach the page people read."""
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    r = subprocess.run(
        [sys.executable, str(root / "tools" / "gen_firmware_table.py"),
         "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    page = (root / "docs" / "firmware-support.md").read_text()
    for release in ("3.7.6", "3.8.5", "3.9.8", "4.0.2"):
        assert f"| {release} |" in page


def test_the_published_data_file_matches_the_tables():
    """docs/data/fairino-firmware.json is what other projects read. It is
    generated, so a fact added to the tables must reach it."""
    import json
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    r = subprocess.run(
        [sys.executable, str(root / "tools" / "gen_firmware_data.py"),
         "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    data = json.loads(
        (root / "docs" / "data" / "fairino-firmware.json").read_text())
    assert data["schema"] == 1
    assert [r["version"] for r in data["releases"]] == list(sm.MATRIX)
    # Nothing about one site's network belongs in a public file.
    text = json.dumps(data)
    for private in ("192.168.", "10.10."):
        assert private not in text, private
    # Every layout's fields end exactly at its declared length.
    for lay in data["status_frame_layouts"]:
        last = lay["fields"][-1]
        assert last["offset"] + last["size"] + 2 == lay["bytes"]


def test_the_doc_example_for_other_projects_is_true():
    v = fw.FirmwareVersion.parse("V3.9.8")
    assert fw.expect("MoveL", v).shapes == ("[31]", "[33]", "[34]")
    assert fw.frame_check(v, 657)["verdict"] == "match"
    assert fw.frame_check(v, 429)["verdict"] == "mismatch"
