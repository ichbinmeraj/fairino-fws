"""The heartbeat inside FWS-generated programs (gap G3).

Robot software 3.8 has no controller-side comms-loss stop, so the only stop
that survives the Pi or the gateway dying is one inside the running program.
These tests pin the generated Lua and the gateway's writer. Whether the Lua
behaves on a real controller is the bench test in docs/heartbeat.md.
"""
from __future__ import annotations

import pathlib
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import heartbeat as hb
from fws.lua_lint import fatal, lint_text
from fws.poses import Pose
from fws.sequences import movej

ROOT = pathlib.Path(__file__).resolve().parents[1]
P = Pose("p", [0, -90, 90, -90, -90, 0], [400, 0, 300, 180, 0, 90])
SANDER = [hb.Output("digital", 2, 0), hb.Output("tool_digital", 1, 0)]


def _program() -> str:
    return (f"-- generated\n{movej(P, 10)}\nfor i = 1, 2 do\n"
            f"  {movej(P, 10)}\nend\n")


class TestGeneratedLua:
    def test_prelude_first_and_a_check_before_every_move(self):
        out = hb.add(_program(), SANDER)
        lines = out.splitlines()
        assert lines[0].startswith(hb.MARK)
        moves = [i for i, ln in enumerate(lines) if ln.strip().startswith("MoveJ(")]
        assert len(moves) == 2
        for i in moves:
            assert lines[i - 1].strip() == "fws_hb_check()"
            # Same indentation as the move it guards.
            assert (len(lines[i - 1]) - len(lines[i - 1].lstrip())
                    == len(lines[i]) - len(lines[i].lstrip()))

    def test_the_watcher_drives_the_safe_outputs_and_raises_the_flag(self):
        out = hb.add(_program(), SANDER, counter_var=7, lost_var=8,
                     timeout_ms=2500)
        assert "NewAuxThread(fws_hb_watch, 0)" in out
        assert "GetSysVarValue(7)" in out and "SetSysVarValue(8, 1)" in out
        assert "if quiet >= 2500 then" in out
        # The aux thread drives outputs with the thread flag, the main body
        # without it.
        assert "SetDO(2, 0, 0, 1)" in out and "SetToolDO(1, 0, 0, 1)" in out
        assert "SetDO(2, 0, 0, 0)" in out and "SetToolDO(1, 0, 0, 0)" in out

    def test_the_program_ends_by_stopping_the_watcher(self):
        out = hb.add(_program(), SANDER)
        assert out.rstrip().splitlines()[-1].startswith("SetSysVarValue(20, 2)")
        assert "while GetSysVarValue(20) ~= 2 do" in out
        # The flag starts clear, so a flag left over from the last program
        # does not end this one.
        assert "SetSysVarValue(20, 0)" in out.split("function")[0]

    def test_it_passes_the_firmware_lint(self):
        out = hb.add(_program(), SANDER)
        assert fatal(lint_text(out)) == []
        assert "%" not in out and "#" not in out
        out.encode("ascii")

    def test_it_is_added_once(self):
        once = hb.add(_program(), SANDER)
        assert hb.add(once, SANDER) == once

    def test_no_safe_outputs_still_stops(self):
        out = hb.add(_program(), [])
        assert "no safe outputs configured" in out
        assert 'error("FWS heartbeat lost' in out

    @pytest.mark.parametrize("kw", [
        {"counter_var": 0}, {"lost_var": 21}, {"counter_var": 5, "lost_var": 5},
        {"timeout_ms": 150},
    ])
    def test_bad_settings_are_refused(self, kw):
        with pytest.raises(ValueError):
            hb.prelude([], **kw)


class TestWrap:
    def teardown_method(self):
        hb._ACTIVE = None

    def test_off_by_default_changes_nothing(self):
        settings = config_mod.load()
        assert settings.heartbeat.enabled is False
        hb.configure(settings)
        assert hb.wrap(_program()) == _program()
        assert hb.wrap(b"MoveJ()") == b"MoveJ()"

    def test_on_wraps_text_and_bytes_with_the_configured_outputs(self):
        settings = config_mod.load(**{
            "heartbeat.enabled": True, "heartbeat.timeout_ms": 4000,
            "safety.safe_outputs": [{"kind": "digital", "index": 3,
                                     "safe_value": 0, "name": "sander"}]})
        hb.configure(settings)
        text = hb.wrap(_program())
        assert hb.MARK in text and "SetDO(3, 0, 0, 1)" in text
        assert "if quiet >= 4000 then" in text
        data = hb.wrap(_program().encode())
        assert isinstance(data, bytes) and hb.MARK.encode() in data

    def test_every_generated_upload_goes_through_wrap(self):
        """go-to, replay, templates and prompt builds; programs a person
        uploads are theirs and are not changed."""
        for name in ("teach_api", "pathrecord_api", "templates_api",
                     "prompt_api"):
            src = (ROOT / "fws" / f"{name}.py").read_text()
            assert "upload_lua(d, " in src
            for line in src.splitlines():
                if "upload_lua(d, " in line:
                    assert "heartbeat.wrap(" in line, (name, line)
        assert "heartbeat" not in (ROOT / "fws" / "programs_api.py").read_text()


class TestTicker:
    def test_it_changes_the_counter_on_the_controller(self, fake, driver):
        t = hb.HeartbeatTicker(lambda: driver, counter_var=19)
        seen = set()
        for _ in range(3):
            assert t.tick() is True
            seen.add(fake.state.sysvars[19])
        assert len(seen) == 3
        assert t.as_dict()["ok"] is True and t.as_dict()["writes"] == 3

    def test_a_failed_write_is_reported_not_raised(self):
        class Broken:
            def _call(self, *a):
                raise OSError("link down")
        t = hb.HeartbeatTicker(lambda: Broken())
        assert t.tick() is False
        assert t.as_dict()["ok"] is False and "link down" in t.last_error

    def test_the_counter_wraps_and_still_changes(self, fake, driver):
        t = hb.HeartbeatTicker(lambda: driver)
        t.count = 999
        t.tick()
        a = fake.state.sysvars[19]
        t.tick()
        assert fake.state.sysvars[19] != a and a == 1000.0


def _client(fake, **extra):
    settings = config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        **extra,
    })
    app_mod.create_app(settings)
    return TestClient(app_mod.app)


class TestApi:
    def teardown_method(self):
        hb._ACTIVE = None

    def test_off_by_default(self, fake):
        with _client(fake) as c:
            d = c.get("/api/v1/safety/heartbeat").json()
            assert d["enabled"] is False and d["writer"] is None
            assert d["added_to_generated_programs"] is False
            assert d["proven"] is False

    def test_enabled_writes_while_the_app_runs(self, fake):
        with _client(fake, **{"heartbeat.enabled": True,
                              "heartbeat.period_s": 0.1}) as c:
            deadline = time.monotonic() + 3.0
            values = set()
            while time.monotonic() < deadline and len(values) < 3:
                if 19 in fake.state.sysvars:
                    values.add(fake.state.sysvars[19])
                time.sleep(0.05)
            assert len(values) >= 3
            d = c.get("/api/v1/safety/heartbeat").json()
            assert d["enabled"] and d["added_to_generated_programs"]
            assert d["writer"]["running"] and d["writer"]["ok"]
