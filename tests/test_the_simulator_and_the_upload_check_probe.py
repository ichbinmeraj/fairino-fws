"""The simulator of v3.8.5.1, held to the upload-check probe of v3.8.5.1.

fws/protocol/lua_firmware.py has what that robot software's own upload
check answered for 282 Lua names: 173 compiled at the documented argument
count, 21 are there and were refused for that count, 37 are there and
answered "failed to query the database" (the name they were given is not
taught), and 51 are not on it. The gateway serves that table at
`GET /api/v1/lua/firmware`.

The simulator kept a table of sixteen calls of its own and answered "a nil
value" for every other name: for 162 that the probe saw compile, for 34
that failed the lookup, and for 19 that were refused for their count. A
program with `Pause(1)` was refused by the simulator of the robot software
that compiles it.

Now a simulator answers a name it does not keep by hand as the probe
measured it. The sixteen stay as they were, and two of them differ from
the probe (TestTheCallsKeptByHand).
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
from fws.protocol.lua_firmware import LUA_FIRMWARE
from fws.testing.fake_controller import LUA_BUILTINS, FakeController

PROBE = LUA_FIRMWARE["v3.8.5.1"]


def _call(name: str, count: int) -> bytes:
    return f"{name}({', '.join('0' for _ in range(count))})\n".encode()


def _kind(verdict: str) -> str:
    """A verdict of the simulator, in the probe's own words."""
    if verdict == "success":
        return "ok"
    if "(a nil value)" in verdict:
        return "absent"
    if "(Error number of parameters)" in verdict:
        return "wrong_arity"
    if "failed to query the database" in verdict:
        return "present_other"
    return verdict


def _count(name: str) -> int:
    """The argument count the probe gave a name."""
    a = PROBE[name]
    return a.probed_arity if a.probed_arity is not None else 0


def _measured(status: str):
    """Every name with this answer in the probe that the simulator does
    not keep by hand."""
    return [name for name, a in sorted(PROBE.items())
            if a.status == status and name not in LUA_BUILTINS]


@pytest.fixture(scope="module")
def v3851():
    """A simulator of v3.8.5.1 that is not started: its upload check needs
    no connection."""
    fake = FakeController.for_release("v3.8.5.1")
    yield fake
    fake.stop()


@pytest.fixture
def release():
    """A simulator of one release, not started. Its ports are closed after
    the test."""
    made: list[FakeController] = []

    def make(software_version: str) -> FakeController:
        made.append(FakeController.for_release(software_version))
        return made[-1]

    yield make
    for fake in made:
        fake.stop()


class TestWhatTheProbeMeasured:
    @pytest.mark.parametrize("name", _measured("ok"))
    def test_a_call_that_compiled_compiles(self, v3851, name):
        assert v3851.compile_lua(
            "one.lua", _call(name, _count(name))) == "success"

    @pytest.mark.parametrize("name", _measured("wrong_arity"))
    def test_a_call_refused_for_its_count_is_refused_for_its_count(
            self, v3851, name):
        verdict = v3851.compile_lua("one.lua", _call(name, _count(name)))
        assert f"to {name} (Error number of parameters)" in verdict

    @pytest.mark.parametrize("name", _measured("present_other"))
    def test_a_call_that_failed_its_point_lookup_fails_it(self, v3851, name):
        verdict = v3851.compile_lua("one.lua", _call(name, _count(name)))
        assert "failed to query the database" in verdict

    @pytest.mark.parametrize("name", _measured("absent"))
    def test_a_name_that_is_not_there_is_a_nil_value(self, v3851, name):
        verdict = v3851.compile_lua("one.lua", _call(name, _count(name)))
        assert f"attempt to call global {name} (a nil value)" in verdict

    def test_every_name_of_the_probe_is_in_one_of_the_four(self):
        # So a fifth answer in a later probe does not pass unseen.
        assert {a.status for a in PROBE.values()} == {
            "ok", "wrong_arity", "present_other", "absent"}
        assert len(_measured("ok")) == 162
        assert len(_measured("wrong_arity")) == 19
        assert len(_measured("present_other")) == 34
        assert len(_measured("absent")) == 51
        # The simulator keeps a name that is there at the count the probe
        # gave it, so each has one.
        assert all(a.probed_arity is not None
                   for a in PROBE.values() if a.present)


class TestTheCallsKeptByHand:
    def test_they_are_as_they_were(self, v3851):
        for name, counts in LUA_BUILTINS.items():
            assert v3851.lua_builtins[name] == counts, name
        assert v3851.lua_needs_a_taught_point >= {"Lin", "ARC", "Circle"}
        assert "PTP" not in v3851.lua_needs_a_taught_point

    def test_two_of_them_differ_from_the_probe(self, v3851):
        """PTP compiles here with 1 to 20 arguments; in the probe its
        point name was not taught and the lookup failed. Circle with the
        51 arguments of the manual compiled in the probe; here Circle
        takes up to 40 and waits for a taught point."""
        differ = {
            name: (PROBE[name].status, _kind(v3851.compile_lua(
                "one.lua", _call(name, _count(name)))))
            for name in LUA_BUILTINS}
        differ = {name: pair for name, pair in differ.items()
                  if pair[0] != pair[1]}
        assert differ == {"PTP": ("present_other", "ok"),
                          "Circle": ("ok", "wrong_arity")}


class TestWhatNobodyMeasured:
    def test_another_count_of_a_call_that_compiled_is_refused(self, v3851):
        assert PROBE["Pause"].probed_arity == 1
        for count in (0, 2):
            verdict = v3851.compile_lua("one.lua", _call("Pause", count))
            assert "to Pause (Error number of parameters)" in verdict

    def test_a_call_refused_for_its_count_passes_at_no_count(self, v3851):
        assert PROBE["NewSpiral"].status == "wrong_arity"
        for count in range(0, 60):
            verdict = v3851.compile_lua("one.lua", _call("NewSpiral", count))
            assert "to NewSpiral (Error number of parameters)" in verdict

    def test_another_count_of_a_call_that_failed_its_lookup_is_refused(
            self, v3851):
        assert PROBE["DMP"].probed_arity == 2
        verdict = v3851.compile_lua("one.lua", _call("DMP", 3))
        assert "to DMP (Error number of parameters)" in verdict

    def test_a_name_the_probe_never_asked_is_a_nil_value(self, v3851):
        assert "GetForwardKin" not in PROBE
        verdict = v3851.compile_lua("one.lua", _call("GetForwardKin", 6))
        assert "attempt to call global GetForwardKin (a nil value)" in verdict


class TestTheOtherReleases:
    def test_what_an_arm_measured_stays_on_top(self, release):
        fake = release("v3.9.8")
        # The probe of v3.8.5.1 compiled MoveL with 33; an FR20 on 3.9.8
        # took 30.
        assert fake.compile_lua("one.lua", _call("MoveL", 30)) == "success"
        assert "Error number of parameters" in fake.compile_lua(
            "one.lua", _call("MoveL", 33))

    def test_a_call_that_an_arm_took_does_not_wait_for_a_taught_point(
            self, release, monkeypatch):
        """In the probe DMP failed its point lookup. Where an arm of
        another release took it, the simulator of that release takes it."""
        assert PROBE["DMP"].status == "present_other"
        monkeypatch.setitem(support_matrix.LUA_CALLS, "9.9.9", {
            "DMP": support_matrix.LuaCall((2,), (), "a test")})
        assert release("v9.9.9").compile_lua(
            "one.lua", _call("DMP", 2)) == "success"
        assert "failed to query the database" in release(
            "v3.9.8").compile_lua("one.lua", _call("DMP", 2))

    def test_what_no_arm_measured_there_is_answered_from_the_probe(
            self, release):
        assert "ActGripper" not in support_matrix.LUA_CALLS["3.9.8"]
        assert PROBE["ActGripper"].status == "ok"
        fake = release("v3.9.8")
        assert fake.compile_lua(
            "one.lua", _call("ActGripper", _count("ActGripper"))) == "success"


class TestThroughTheGateway:
    @pytest.fixture
    def client(self, tmp_path):
        with FakeController(jog_start_latency_s=0.05,
                            transfer_port_delay_s=0.05) as fake:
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

    def test_a_program_the_robot_software_compiles_is_uploaded(self, client):
        r = client.put("/api/v1/files/lua/wait.lua",
                       json={"content": "Pause(1)\nFT_FindSurface("
                                        "1, 2, 3, 5, 0, 30, 10)\n"})
        assert r.status_code == 200, r.text
        assert r.json()["compiled"] is True

    def test_a_call_that_is_there_is_not_called_unknown(self, client):
        r = client.put("/api/v1/files/lua/spiral.lua",
                       json={"content": _call("NewSpiral", 17).decode()})
        assert r.status_code == 422, r.text
        verdict = r.json()["detail"]["verdict"]
        assert verdict["outcome"] == "wrong_argument_count"
        assert verdict["function"] == "NewSpiral"
