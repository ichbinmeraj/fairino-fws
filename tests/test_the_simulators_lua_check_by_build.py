"""The simulator's check of an uploaded program, by robot software build.

The check knew one table of calls, measured on the upload check of
v3.8.5.1, and a simulator of any other build answered from it. A program
that an FR20 on robot software 3.9.8 loaded and ran (25 Dec 2026) was
refused by a simulator of 3.9.8: FT_FindSurface was "a nil value". Its
other calls, written as statements of their own, were refused as well:
MoveL has 30 arguments there, where v3.8.5.1 takes 32 or 33, and Pause
and the reads of pose and kinematics were "a nil value" too.

Now a simulator of a build whose calls were measured on an arm
(fws/support_matrix.py, LUA_CALLS) takes those calls at the counts the
arm accepted. What was not measured on that build it still answers as
v3.8.5.1 does, and it still reads only a call that is a statement of its
own.

The same program was refused once more, on any build: it defines a
function after other words on a line (`if MODE == 9 then local function
job()`), and the check knew a definition only at the start of a line, so
the call to it was "a nil value" too.
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fws import config as config_mod
from fws import files_api, support_matrix
from fws.control import ControlLock
from fws.driver import RobotDriver
from fws.events import AuditLog
from fws.testing.fake_controller import LUA_BUILTINS, FakeController

# The robot calls of a program that an FR20 on 3.9.8 loaded and ran from
# start to end on 25 Dec 2026, with the argument counts at its call sites.
RAN_ON_AN_FR20_ON_398 = {
    "MoveL": 30, "MoveJ": 29, "GetActualTCPPose": 1, "GetForwardKin": 6,
    "GetInverseKinRef": 3, "GetInverseKinHasSolution": 3, "FT_Control": 24,
    "FT_Guard": 26, "FT_FindSurface": 7, "WaitMs": 1, "Pause": 1,
}


def _call(name: str, count: int) -> str:
    return f"{name}({', '.join('0' for _ in range(count))})\n"


def _fake(build: str) -> FakeController:
    return FakeController.for_release(
        "v" + build, jog_start_latency_s=0.05, transfer_port_delay_s=0.05)


@pytest.fixture
def fake_of():
    """A simulator of one build that is not started: its upload check
    needs no connection. Its ports are closed after the test."""
    made: list[FakeController] = []

    def make(build: str) -> FakeController:
        made.append(_fake(build))
        return made[-1]

    yield make
    for fake in made:
        fake.stop()


def _measured():
    """(build, call, count, whether the arm accepted it), for every count
    that fws/support_matrix.py records."""
    for build, table in support_matrix.LUA_CALLS.items():
        for name, call in table.items():
            for n in call.accepted:
                yield pytest.param(build, name, n, True,
                                   id=f"{build} {name} {n}")
            for n in call.refused:
                yield pytest.param(build, name, n, False,
                                   id=f"{build} {name} {n} refused")


class TestTheCheckOfABuildThatWasMeasured:
    def test_takes_the_program_that_ran_on_an_fr20_on_398(self):
        job = "".join(_call(name, n)
                      for name, n in RAN_ON_AN_FR20_ON_398.items())
        with _fake("3.9.8") as fake:
            assert fake.compile_lua("job.lua", job.encode()) == "success"

    @pytest.mark.parametrize("build, name, count, accepted",
                             list(_measured()))
    def test_answers_each_count_as_the_arm_did(self, build, name, count,
                                               accepted):
        with _fake(build) as fake:
            verdict = fake.compile_lua("one.lua", _call(name, count).encode())
        if accepted:
            assert verdict == "success"
        else:
            assert "Error number of parameters" in verdict
            assert f"to {name}" in verdict

    def test_refuses_a_count_that_nobody_gave_the_arm(self):
        """MoveL with 33 was never given to 3.9.8, so nothing is known
        about it there. The simulator has to answer, and it refuses: a
        program that passes here is then one with counts that were
        measured."""
        assert 33 not in support_matrix.LUA_CALLS["3.9.8"]["MoveL"].accepted
        assert 33 not in support_matrix.LUA_CALLS["3.9.8"]["MoveL"].refused
        with _fake("3.9.8") as fake:
            verdict = fake.compile_lua("one.lua", _call("MoveL", 33).encode())
        assert "Error number of parameters" in verdict

    def test_answers_what_was_not_measured_there_as_v3851_does(self):
        assert "SetDO" not in support_matrix.LUA_CALLS["3.9.8"]
        with _fake("3.9.8") as fake:
            assert fake.compile_lua(
                "one.lua", _call("SetDO", 2).encode()) == "success"
            assert "a nil value" in fake.compile_lua(
                "one.lua", _call("NoSuchFunctionXYZ", 1).encode())
            assert "failed to query the database" in fake.compile_lua(
                "one.lua", _call("Lin", 11).encode())

    def test_every_measured_count_fits_the_range_the_simulator_keeps(self):
        """The simulator keeps a lowest and a highest count for each call.
        Counts that an arm accepted with one it refused, or never got, in
        between would not fit that, and this fails then."""
        for build, table in support_matrix.LUA_CALLS.items():
            for name, call in table.items():
                lo, hi = min(call.accepted), max(call.accepted)
                assert set(range(lo, hi + 1)) == set(call.accepted), (
                    build, name)


class TestAFunctionTheProgramDefines:
    """A call to a function that the uploaded file defines is the
    program's own, wherever on its line the definition stands."""

    @pytest.mark.parametrize("source", [
        "if MODE == 9 then local function job()\n  WaitMs(1)\nend\n"
        "job()\nend\n",
        "if MODE == 9 then job = function()\n  WaitMs(1)\nend\n"
        "job()\nend\n",
        "do local job = function() WaitMs(1) end\njob()\nend\n",
    ], ids=["local function, after a then", "name = function, after a then",
            "local name = function, after a do"])
    def test_defined_after_other_words_on_its_line(self, fake_of, source):
        assert fake_of("3.8.5.1").compile_lua(
            "job.lua", source.encode()) == "success"

    @pytest.mark.parametrize("source", [
        "local function job()\n  WaitMs(1)\nend\njob()\n",
        "function job()\n  WaitMs(1)\nend\njob()\n",
        "job = function()\n  WaitMs(1)\nend\njob()\n",
        "local job = function()\n  WaitMs(1)\nend\njob()\n",
    ], ids=["local function", "function", "name = function",
            "local name = function"])
    def test_defined_at_the_start_of_a_line_as_before(self, fake_of,
                                                      source):
        assert fake_of("3.8.5.1").compile_lua(
            "job.lua", source.encode()) == "success"

    def test_a_field_of_a_table_does_not_define_the_bare_name(self, fake_of):
        verdict = fake_of("3.8.5.1").compile_lua(
            "job.lua", b"RB = {}\nif A then RB.job = function() end end\n"
                       b"job()\n")
        assert "attempt to call global job (a nil value)" in verdict

    def test_words_in_a_comment_define_nothing(self, fake_of):
        verdict = fake_of("3.8.5.1").compile_lua(
            "job.lua", b"x = 1 -- local function job() comes later\n"
                       b"job()\n")
        assert "attempt to call global job (a nil value)" in verdict

    def test_a_name_nothing_defines_is_still_refused(self, fake_of):
        verdict = fake_of("3.8.5.1").compile_lua(
            "job.lua", b"if MODE == 9 then local function job()\nend\n"
                       b"other()\nend\n")
        assert "attempt to call global other (a nil value)" in verdict


class TestTheOtherBuilds:
    def test_v3851_goes_by_its_own_upload_check(self, fake_of):
        """Not by LUA_CALLS, which has MoveL at 33 only for that build:
        its upload check passes 32 as well, and the simulator is that
        check. The Lua lint is the stricter one."""
        fake = fake_of("3.8.5.1")
        for name, counts in LUA_BUILTINS.items():
            assert fake.lua_builtins[name] == counts, name
        for n, ok in ((30, False), (32, True), (33, True), (34, False)):
            verdict = fake.compile_lua("one.lua", _call("MoveL", n).encode())
            assert (verdict == "success") is ok, (n, verdict)

    def test_a_build_nobody_measured_checks_as_v3851(self, fake_of):
        assert "3.9.0" not in support_matrix.LUA_CALLS
        unmeasured, v3851 = fake_of("3.9.0"), fake_of("3.8.5.1")
        assert unmeasured.lua_builtins == v3851.lua_builtins
        assert (unmeasured.lua_needs_a_taught_point
                == v3851.lua_needs_a_taught_point)

    def test_a_script_can_still_add_a_call_of_its_own(self):
        with _fake("3.9.8") as fake:
            fake.lua_builtins["SetSysNumber"] = (2, 2)
            assert fake.compile_lua(
                "one.lua", _call("SetSysNumber", 2).encode()) == "success"


class TestThroughTheGateway:
    @pytest.fixture
    def client(self, tmp_path):
        with _fake("3.9.8") as fake:
            driver = RobotDriver(fake.host, timeout=3.0, port=fake.rpc_port,
                                 upload_port=fake.upload_port,
                                 download_port=fake.download_port)
            settings = config_mod.load(**{
                "robot.ip": fake.host,
                "robot.rpc_port": fake.rpc_port,
                "server.data_dir": str(tmp_path),
            })
            control = ControlLock(require_lease=False)
            audit = AuditLog()
            app = FastAPI()
            app.include_router(files_api.build(
                lambda: driver, lambda: settings, lambda: control,
                lambda action, **kw: audit.record(action, **kw)))
            with TestClient(app) as c:
                yield c

    def test_an_upload_of_the_program_that_ran_compiles(self, client):
        job = "".join(_call(name, n)
                      for name, n in RAN_ON_AN_FR20_ON_398.items())
        r = client.put("/api/v1/files/lua/job.lua", json={"content": job})
        assert r.status_code == 200, r.text
        assert r.json()["compiled"] is True

    def test_a_count_the_arm_refused_is_refused_with_its_reason(self, client):
        r = client.put("/api/v1/files/lua/find.lua",
                       json={"content": _call("FT_FindSurface", 8)})
        assert r.status_code == 422, r.text
        verdict = r.json()["detail"]["verdict"]
        assert verdict["outcome"] == "wrong_argument_count"
        assert verdict["function"] == "FT_FindSurface"
