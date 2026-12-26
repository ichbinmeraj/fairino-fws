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
        s.note_off("Alex")
        d = s.as_dict()
        assert d["state"] == "off_sent" and "Alex" in d["reason"]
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


def _settled(timeout_s: float = 3.0) -> None:
    """Wait for the poller's first healthy reading: a fault latched before
    it is not an edge (and the edge detector is one per process)."""
    t0 = time.monotonic()
    while app_mod.edges._faulted is not False and \
            time.monotonic() - t0 < timeout_s:
        time.sleep(0.05)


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
            _settled()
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

    def test_off_is_not_held_by_a_notice_on_the_start_of_a_program(self,
                                                                    fr20):
        """Switching force control off loads a program of its own and
        starts that: it is what a person needs after a fault. A notice
        that a client left on the program loaded before is about that
        program's start, and stands for when it is loaded again
        (docs/motion.md, "A notice on the start")."""
        with _client_for(fr20) as c:
            fr20.state.loaded_program = "/fruser/job.lua"
            r = c.put(f"{API}/programs/job.lua/start-notice",
                      json={"text": "not yet"})
            assert r.status_code == 200, r.text
            assert c.get(f"{API}/execution").json()[
                "start_notice"]["text"] == "not yet"
            _end_off_program_when_run(fr20)
            r = c.post(f"{API}/force/control/off", json={"confirm": True})
            assert r.status_code == 200, r.text
            assert r.json()["off"] is True
            got = c.get(f"{API}/programs/job.lua/start-notice").json()
            assert got["start_notice"]["text"] == "not yet"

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


# ------------------------------------------------- force motion after a fault
from fws.force_control import moves_under_force  # noqa: E402

MOVE = "MoveJ(0,0,0,0,0,0, 0,0,0,0,0,0, 1,0,10,100,100, 0,0,0,0, -1, 0, 0,0,0,0,0,0)"


class TestMovesUnderForce:
    def test_move_with_force_on_is_found(self):
        assert moves_under_force(f"{OFF}\n{ON}\n{MOVE}\n{OFF}\n") == 3

    def test_standing_still_under_force_passes(self):
        """Force control on while standing still worked after the fault."""
        assert moves_under_force(f"{OFF}\n{ON}\nWaitMs(1000)\n{OFF}\n") is None

    def test_moves_without_force_pass(self):
        assert moves_under_force(f"{OFF}\n{MOVE}\n") is None

    def test_a_variable_flag_counts_as_on(self):
        src = f"local f = 1\nFT_Control(f, 1, 0, 0, 1, 0, 0, 0, {_TAIL}\n{MOVE}\n"
        assert moves_under_force(src) == 3

    def test_helpers_count(self):
        src = (f"local function press()\n  {ON}\nend\n"
               f"press()\n{MOVE}\n")
        assert moves_under_force(src) == 5


class TestSuspectState:
    def test_a_force_fault_blocks_and_survives_a_gateway_restart(self, tmp_path):
        path = tmp_path / "force_control.json"
        s = ForceControlState(path)
        assert not s.force_motion_blocked
        s.note_fault(1, 115)
        assert s.force_motion_blocked
        again = ForceControlState(path)
        assert again.force_motion_blocked
        assert again.suspect_dict()["fault"] == "1/115"

    def test_off_does_not_clear_it(self, tmp_path):
        s = ForceControlState(tmp_path / "f.json")
        s.note_fault(1, 116)
        s.note_off("op")
        assert s.force_motion_blocked

    def test_a_stated_restart_clears_it(self, tmp_path):
        path = tmp_path / "f.json"
        s = ForceControlState(path)
        s.note_fault(1, 115)
        was = s.note_restarted("op", "power-cycled 09:00")
        assert was["fault"] == "1/115" and was["cleared_by"] == "op"
        assert not s.force_motion_blocked
        assert not ForceControlState(path).force_motion_blocked

    def test_the_first_fault_is_kept(self, tmp_path):
        s = ForceControlState(tmp_path / "f.json")
        s.note_fault(1, 115)
        s.note_fault(1, 149)
        assert s.suspect_dict()["fault"] == "1/115"

    def test_an_unreadable_file_fails_closed(self, tmp_path):
        path = tmp_path / "f.json"
        path.write_text("{not json")
        assert ForceControlState(path).force_motion_blocked

    def test_other_faults_do_not_block(self, tmp_path):
        s = ForceControlState(tmp_path / "f.json")
        s.note_fault(4, 1)
        assert not s.force_motion_blocked


def _run(c, name, source):
    r = c.put(f"{API}/programs/{name}", json={"content": source, "overwrite": True})
    assert r.status_code in (200, 201), r.text
    assert c.post(f"{API}/programs/{name}/load").status_code == 200
    return c.post(f"{API}/execution/run", json={
        "confirm": True, "skip_validation": True,
        "validation_note": "test: path check not under test"})


class TestForceMotionApi:
    def _block(self, c, fr20):
        fr20.latch_fault(1, 115)
        c.post(f"{API}/errors/reset")
        assert c.get(f"{API}/force/control").json()["force_motion"]["blocked"]

    def test_a_program_moving_under_force_is_refused(self, fr20):
        with _client_for(fr20) as c:
            self._block(c, fr20)
            r = _run(c, "press.lua", f"{OFF}\n{ON}\n{MOVE}\n{OFF}\n")
            assert r.status_code == 409, r.text
            d = r.json()["detail"]
            assert "NOT started" in d["message"] and d["line"] == 3
            assert "force/control/restarted" in d["message"]
            assert fr20.state.program_state != 2

    def test_programs_without_force_motion_still_run(self, fr20):
        with _client_for(fr20) as c:
            self._block(c, fr20)
            r = _run(c, "hover.lua", f"{OFF}\n{MOVE}\n")
            assert r.status_code == 200, r.text

    def test_nothing_is_refused_without_a_force_fault(self, fr20):
        with _client_for(fr20) as c:
            r = _run(c, "press.lua", f"{OFF}\n{ON}\n{MOVE}\n{OFF}\n")
            assert r.status_code == 200, r.text

    def test_restarted_needs_confirm_and_clears(self, fr20):
        with _client_for(fr20) as c:
            self._block(c, fr20)
            r = c.post(f"{API}/force/control/restarted",
                       json={"note": "power-cycled by Alex"})
            assert r.status_code == 422
            r = c.post(f"{API}/force/control/restarted",
                       json={"confirm": True, "note": "power-cycled by Alex"})
            assert r.status_code == 200 and r.json()["cleared"] is True
            assert not c.get(f"{API}/force/control").json()["force_motion"]["blocked"]
            assert _run(c, "press.lua",
                        f"{OFF}\n{ON}\n{MOVE}\n{OFF}\n").status_code == 200
            actions = [e["action"] for e in
                       c.get(f"{API}/events").json()["events"]]
            assert "force.motion_unblocked" in actions
class TestForceArguments:
    GUARD_OK = ("FT_Guard(1, 1, 0, 0, 1, 0, 0, 0,  0, 0, -30, 0, 0, 0,  "
                "0, 0, 10, 0, 0, 0,  0, 0, 10, 0, 0, 0)")

    def _rules(self, src):
        return {f.rule: f for f in lint_text(src)}

    def test_positive_guard_margins_pass(self):
        assert "FT_Guard margin negative" not in self._rules(self.GUARD_OK)

    def test_a_negative_guard_margin_is_refused(self):
        bad = self.GUARD_OK.replace("0, 0, 10, 0, 0, 0)", "0, 0, -5, 0, 0, 0)")
        f = self._rules(bad)["FT_Guard margin negative"]
        assert f.severity == "error" and "-5" in f.detail and "1/149" in f.detail

    def test_guard_off_is_not_checked(self):
        off = self.GUARD_OK.replace("FT_Guard(1,", "FT_Guard(0,").replace(
            "0, 0, 10, 0, 0, 0)", "0, 0, -5, 0, 0, 0)")
        assert "FT_Guard margin negative" not in self._rules(off)

    def test_a_positive_fz_target_warns(self):
        pull = ON.replace("-30", "30")
        f = self._rules(pull)["FT_Control pulls instead of pressing"]
        assert f.severity == "warning" and "+30" in f.detail

    def test_pressing_and_off_say_nothing(self):
        rules = self._rules(f"{OFF}\n{ON}\n{OFF}\n")
        assert "FT_Control pulls instead of pressing" not in rules

    def test_other_argument_counts_are_left_alone(self):
        assert "FT_Guard margin negative" not in self._rules("FT_Guard(1, 1, -5)")


class TestFaultBursts:
    def test_a_force_fault_after_another_fault_still_marks_and_is_published(
            self, fr20):
        """16 Dec: 1/20 Cartesian overspeed first, then 1/149."""
        with _client_for(fr20) as c:
            _settled()
            sub = app_mod.bus.subscribe(["fault"])
            fr20.latch_fault(1, 20)
            time.sleep(1.2)
            assert not c.get(f"{API}/force/control").json()["force_motion"]["blocked"]
            fr20.latch_fault(1, 149)
            deadline = time.monotonic() + 3.0
            d = {}
            while time.monotonic() < deadline:
                d = c.get(f"{API}/force/control").json()
                if d["force_motion"]["blocked"]:
                    break
                time.sleep(0.1)
            assert d["force_motion"]["blocked"] and d["fault"] == "1/149"
            seen = []
            while (e := sub.get(timeout=0.2)) is not None:
                seen.append(e)
            sub.close()
            followed = [e for e in seen if e["kind"] == "fault.followed"]
            assert followed and followed[0]["after"] == "1/20"
class TestBlockByHandAndVerify:
    """The way back on a cell: the controller was not restarted since
    17:39, and a restart is not a production fix. Set the block by hand,
    let one small in-air verify move through, and clear only if no force
    fault follows it."""

    VERIFY = f"{OFF}\n{ON}\n{MOVE}\n{OFF}\n"

    def test_block_by_hand(self, fr20):
        with _client_for(fr20) as c:
            assert c.post(f"{API}/force/control/block",
                          json={"note": "x"}).status_code == 422
            r = c.post(f"{API}/force/control/block",
                       json={"confirm": True, "note": "fault at 23:06"})
            assert r.status_code == 200
            fm = c.get(f"{API}/force/control").json()["force_motion"]
            assert fm["blocked"] and fm["fault"] == "set by hand"
            assert _run(c, "press.lua", self.VERIFY).status_code == 409

    def test_one_verify_run_then_verified_clears(self, fr20):
        with _client_for(fr20) as c:
            c.post(f"{API}/force/control/block",
                   json={"confirm": True, "note": "fault at 23:06"})
            # not before a verify run went through
            assert c.post(f"{API}/force/control/verified", json={
                "confirm": True, "note": "no verify yet"}).status_code == 409
            assert c.post(f"{API}/force/control/allow-once", json={
                "program": "ft_verify.lua", "confirm": True,
                "reason": "2 mm in the air"}).status_code == 200
            # another program is still refused, and so is a second run
            assert _run(c, "press.lua", self.VERIFY).status_code == 409
            r = _run(c, "ft_verify.lua", self.VERIFY)
            assert r.status_code == 200, r.text
            fr20.state.program_state = 1          # the verify move ended
            assert _run(c, "ft_verify.lua", self.VERIFY).status_code == 409
            time.sleep(2.1)
            r = c.post(f"{API}/force/control/verified",
                       json={"confirm": True, "note": "clean, no fault"})
            assert r.status_code == 200, r.text
            assert "verified in the air" in r.json()["was"]["how"]
            assert not c.get(f"{API}/force/control").json()["force_motion"]["blocked"]

    def test_a_force_fault_after_the_verify_keeps_the_block(self, fr20):
        with _client_for(fr20) as c:
            t0 = time.monotonic()
            while app_mod.edges._faulted is not False and \
                    time.monotonic() - t0 < 3:
                time.sleep(0.05)
            c.post(f"{API}/force/control/block",
                   json={"confirm": True, "note": "fault at 23:06"})
            c.post(f"{API}/force/control/allow-once", json={
                "program": "ft_verify.lua", "confirm": True,
                "reason": "2 mm in the air"})
            r = _run(c, "ft_verify.lua", self.VERIFY)
            assert r.status_code == 200, r.text
            fr20.latch_fault(1, 149)
            time.sleep(2.2)
            r = c.post(f"{API}/force/control/verified",
                       json={"confirm": True, "note": "after the verify"})
            assert r.status_code == 409 and "still there" in r.json()["detail"]
