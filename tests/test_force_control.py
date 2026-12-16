"""Force control the controller may still have switched on.

FT_Control stays on until FT_Control(0, ...) runs, and robot software 3.8
cannot read it back. The gateway marks the risk after a force fault, offers
a no-motion off command, and the linter asks programs to switch force
control off before switching it on. (Whether a leftover mode caused the
1/149 faults on the FR20 on 16 Dec 2026 is not settled.)
"""
from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.force_control import (
    OFF_PROGRAM,
    ForceControlState,
    force_off_first,
    off_source,
)
from fws.lua_lint import fatal, lint_text
from fws.testing import FakeController

API = "/api/v1"
_TAIL = "0, 0, 0, 0.0005, 0, 0, 0, 0, 0, 0, 0, 15, 0)"
ON = "FT_Control(1, 1, 0, 0, 1, 0, 0, 0, 0, 0, -30, " + _TAIL
OFF = "FT_Control(0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, " + _TAIL


def _rule(source: str) -> list:
    return [f for f in lint_text(source)
            if f.rule == "force control not switched off first"]


class TestLint:
    def test_off_first_passes(self):
        assert _rule(f"{OFF}\nWaitMs(10)\n{ON}\n{OFF}\n") == []

    def test_on_without_any_off_is_flagged(self):
        found = _rule(f"WaitMs(10)\n{ON}\n")
        assert len(found) == 1
        assert "never off" in found[0].detail
        assert found[0].line == 2

    def test_on_before_off_is_flagged(self):
        found = _rule(f"{ON}\nWaitMs(10)\n{OFF}\n")
        assert len(found) == 1 and "before switching it off" in found[0].detail

    def test_it_is_a_warning_not_a_refusal(self):
        assert fatal(_rule(f"{ON}\n")) == []

    def test_helpers_are_followed(self):
        src = (f"local function force_on()\n  {ON}\nend\n"
               f"local function force_off()\n  {OFF}\nend\n"
               "force_off()\nfor i = 1, 2 do\n  force_on()\n  force_off()\nend\n")
        assert _rule(src) == []
        bad = src.replace("force_off()\nfor", "for", 1)
        found = _rule(bad)
        assert len(found) == 1 and "force_on()" in found[0].text

    def test_calls_inside_loops_count_as_main_body(self):
        src = f"for i = 1, 2 do\n  if i then\n    {ON}\n  end\nend\n"
        assert len(_rule(src)) == 1

    def test_programs_without_force_control_say_nothing(self):
        assert force_off_first("MoveJ(1)\nWaitMs(5)\n") is None

    def test_the_site_template_shape_passes(self):
        """The sanding template switches force control off as its first
        statement; the rule must agree with it."""
        src = (f"local function force_on(f)\n  {ON}\nend\n"
               f"local function force_off()\n  {OFF}\nend\n"
               "------------------------------------------------ PROGRAM\n"
               "force_off()   -- never inherit force control\n"
               "for pass = 1, 2 do\n  force_on(35)\n  force_off()\nend\n")
        assert _rule(src) == []


class TestState:
    def test_force_faults_mark_it(self):
        s = ForceControlState()
        assert s.as_dict()["state"] == "unknown"
        assert s.note_fault(1, 115) is True
        d = s.as_dict("v3.8.1.1")
        assert d["state"] == "may_be_on" and d["fault"] == "1/115"
        assert "force/control/off" in d["what_to_do"]
        assert d["off_available"] is True
        assert d["readable"] is False

    def test_1_149_marks_it(self):
        s = ForceControlState()
        assert s.note_fault(1, 149) is True and s.may_be_on

    def test_other_faults_do_not(self):
        s = ForceControlState()
        for code in ((4, 1), (1, 12), (3, 2), (1, 112), (1, 119)):
            assert s.note_fault(*code) is False
        assert not s.may_be_on

    def test_off_clears_it(self):
        s = ForceControlState()
        s.note_fault(1, 116)
        s.note_off("Meri")
        d = s.as_dict()
        assert d["state"] == "off_sent" and "Meri" in d["reason"]
        assert "what_to_do" not in d

    def test_off_source_only_where_measured(self):
        assert off_source("v3.8.5.1") is None
        assert off_source(None) is None
        for name in ("3.8.1.1", "v3.8.1.1", "V3.8.1.1-QX"):
            src = off_source(name)
            assert src is not None and "FT_Control(0," in src
            assert fatal(lint_text(src)) == []
            assert "MoveL" not in src and "MoveJ" not in src


def _client_for(fake):
    settings = config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
    })
    app_mod.create_app(settings)
    return TestClient(app_mod.app)


@pytest.fixture
def fr20():
    with FakeController(software_version="v3.8.1.1",
                        transfer_port_delay_s=0.05) as controller:
        time.sleep(0.15)
        yield controller


def _end_off_program_when_run(fake, timeout_s: float = 5.0) -> threading.Thread:
    """The fake interpreter runs forever; end the one-line program the way
    the controller would."""
    def watch():
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout_s:
            if (fake.state.loaded_program.endswith(OFF_PROGRAM)
                    and fake.state.program_state == 2):
                time.sleep(0.1)
                fake.state.program_state = 1
                return
            time.sleep(0.02)
    t = threading.Thread(target=watch, daemon=True)
    t.start()
    return t


class TestApi:
    def test_a_force_fault_is_marked_by_the_poller(self, fr20):
        with _client_for(fr20) as c:
            assert c.get(f"{API}/force/control").json()["state"] == "unknown"
            fr20.latch_fault(1, 117)
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                d = c.get(f"{API}/force/control").json()
                if d["state"] == "may_be_on":
                    break
                time.sleep(0.1)
            assert d["state"] == "may_be_on" and d["fault"] == "1/117"

    def test_off_needs_confirm(self, fr20):
        with _client_for(fr20) as c:
            r = c.post(f"{API}/force/control/off", json={})
            assert r.status_code == 422
            assert OFF_PROGRAM in r.json()["detail"]

    def test_off_is_refused_while_faulted(self, fr20):
        with _client_for(fr20) as c:
            fr20.latch_fault(1, 115)
            r = c.post(f"{API}/force/control/off", json={"confirm": True})
            assert r.status_code == 409
            assert "Reset first" in r.json()["detail"]

    def test_off_is_refused_without_a_measured_shape(self, fake):
        with _client_for(fake) as c:          # v3.8.5.1
            r = c.post(f"{API}/force/control/off", json={"confirm": True})
            assert r.status_code == 409
            assert "no measured Lua form" in r.json()["detail"]
            assert c.get(f"{API}/force/control").json()["off_available"] is False

    def test_off_runs_the_one_line_program(self, fr20):
        with _client_for(fr20) as c:
            fr20.state.loaded_program = "/fruser/sand.lua"
            _end_off_program_when_run(fr20)
            r = c.post(f"{API}/force/control/off", json={"confirm": True})
            assert r.status_code == 200, r.text
            d = r.json()
            assert d["off"] is True
            assert d["previous_program"] == "/fruser/sand.lua"
            assert d["force_control"]["state"] == "off_sent"
            body = fr20.files.get(OFF_PROGRAM) or fr20.open_luas.get(OFF_PROGRAM)
            assert body is not None and b"FT_Control(0," in bytes(body)

    def test_off_that_never_ends_is_not_reported_off(self, fr20, monkeypatch):
        from fws import force_api
        monkeypatch.setattr(force_api, "OFF_SETTLE_S", 0.5)
        with _client_for(fr20) as c:
            r = c.post(f"{API}/force/control/off", json={"confirm": True})
            assert r.status_code == 502
            assert "NOT known to be off" in r.json()["detail"]
            assert c.get(f"{API}/force/control").json()["state"] != "off_sent"

    def test_reset_after_a_force_fault_says_force_control_may_be_on(self, fr20):
        with _client_for(fr20) as c:
            fr20.latch_fault(1, 115)
            d = c.post(f"{API}/errors/reset").json()
            assert d["force_control"]["state"] == "may_be_on"
            assert "force/control/off" in d["force_control"]["what_to_do"]

    def test_reset_after_another_fault_says_nothing_about_force(self, fr20):
        with _client_for(fr20) as c:
            fr20.latch_fault(4, 1)
            assert "force_control" not in c.post(f"{API}/errors/reset").json()
