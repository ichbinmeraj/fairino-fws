"""GET /system/updates: versions, the release path, and the checks."""
from __future__ import annotations

from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.updates_api import boards, plan


def test_from_3_8_1_the_path_steps_through_3_8_2():
    p = plan((3, 8, 1, 1), "3.9.8")
    assert p["steps"] == ["3.8.2", "3.9.8"]
    assert "3.8.2" in p["why"]
    versions = [r["version"] for r in p["changes_on_the_way"]]
    assert "3.9.8" in versions and "3.8.1" not in versions


def test_from_3_8_5_it_goes_straight_there():
    assert plan((3, 8, 5, 1), "3.9.8")["steps"] == ["3.9.8"]


def test_at_the_target_there_is_nothing_to_do():
    assert plan((3, 9, 8), "3.9.8")["steps"] == []
    assert plan(None, "3.9.8")["steps"] == []


def test_boards_are_named_and_blanks_dropped():
    got = boards(["CB1", "/", "J2", "", "J4", "J5", "J6", "END"])
    assert got["control_box"] == "CB1" and got["joint_1"] is None
    assert got["end_board"] == "END"


def test_the_gateway_reports_versions_and_a_plan(fake, tmp_path):
    settings = config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    })
    app_mod.create_app(settings)
    with TestClient(app_mod.app) as c:
        r = c.get("/api/v1/system/updates")
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["versions"]["robot_software"]
        assert d["versions"]["firmware"]["joint_6"] == "FR_SLAVE_FV1.0"
        assert d["path"]["steps"][-1] == d["target"]
        assert any("tool-table" in a["route"] for a in d["after_upgrade"])
        assert "refused" in d["installing"]["joint_drive_firmware"]
        assert c.get("/api/v1/system/updates",
                     params={"target": "x"}).status_code == 422
        assert not {m for m, *_ in fake.calls} & {
            "SoftwareUpgrade", "SetSysServoBootMode", "KernelUpgrade"}
