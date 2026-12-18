"""GET /robot/power-up: what the controller can do by itself."""
from __future__ import annotations

from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.powerup_api import ci_rows, report

API = "/api/v1"


def test_inputs_that_can_start_are_named():
    rows = ci_rows([0, 6, 7, 15, 0, 32, 0, 99])
    assert [r["input"] for r in rows if r["can_start"]] == ["CI1", "CI3", "CI5"]
    assert rows[2]["function"] == "stop"
    assert "not in the SDK list" in rows[7]["function"]


def test_a_loaded_program_with_a_start_input_warns_about_both():
    r = report("/fruser/force_test.lua", 1, [0, 6, 0, 0, 0, 0, 0, 0])
    assert r["program_state"] == "stopped"
    assert r["inputs_that_can_start"] == ["CI1"]
    assert "force_test.lua" in r["warnings"][0]
    assert "CI1 (start)" in r["warnings"][0]
    assert r["auto_load"]["known"] is False


def test_nothing_loaded_and_no_start_inputs_is_quiet():
    r = report(None, 1, [0] * 8)
    assert r["warnings"] == []


def test_the_gateway_reports_it(tmp_path):
    from fws.testing.fake_controller import FakeController
    fake = FakeController.for_release("v3.9.8")
    fake.start()
    try:
        _the_gateway_reports_it(fake, tmp_path)
    finally:
        fake.stop()


def test_without_the_input_read_it_says_so(fake, tmp_path):
    """3.8.5.1 has no GetDIConfig (capability probe on a real unit)."""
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
        d = c.get(f"{API}/robot/power-up").json()
        assert d["configurable_inputs"] is None
        assert "GetDIConfig" in d["configurable_inputs_note"]


def _the_gateway_reports_it(fake, tmp_path):
    fake.state.loaded_program = "/fruser/force_test.lua"
    fake.state.ci_config = [0, 0, 9, 0, 0, 0, 0, 0]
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
        r = c.get(f"{API}/robot/power-up")
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["loaded_program"] == "/fruser/force_test.lua"
        assert d["inputs_that_can_start"] == ["CI2"]
        assert d["configurable_inputs"][2]["function"] == "start/stop"
        assert d["warnings"]


def test_the_auto_load_keys_are_read_from_the_fr20_file():
    from fws.powerup_api import parse_ex_device
    text = ("[OTHER]\nTM_AUTO_LOAD_PROG_FLAG = 1\n[TM_INIT]\n"
            "TM_AUTO_LOAD_PROG_FLAG = 0\n"
            "TM_AUTO_LOAD_PROG_NAME = /root/robot/test.lua\n"
            "TM_LAST_PROG_NAME = /fruser/test.lua\nPOWER_ON_DO_LEVEL = 0\n")
    got = parse_ex_device(text)
    assert got == {"known": True, "enabled": False,
                   "program": "/root/robot/test.lua",
                   "last_program": "/fruser/test.lua",
                   "power_on_do_level": "0"}
    assert parse_ex_device("[TM_INIT]\n")["known"] is False


def test_an_enabled_auto_load_is_read_from_the_controller(fake, tmp_path):
    fake.state.auto_load = (1, "/fruser/force_test.lua")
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
        assert c.get(f"{API}/robot/power-up").json()["auto_load"][
            "known"] is False
        d = c.get(f"{API}/robot/power-up",
                  params={"read_settings": "true"}).json()
        assert d["auto_load"]["enabled"] is True
        assert d["auto_load"]["program"] == "/fruser/force_test.lua"
        assert "by itself at power-up" in d["warnings"][0]
        # Kept, so a plain read afterwards still shows it.
        assert c.get(f"{API}/robot/power-up").json()["auto_load"]["known"]
