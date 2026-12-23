"""The gateway against a fake of robot software 3.9.8, the FR20's upgrade
target. Everything here is from Fairino's documents, not measured on an arm:
the 657-byte status frame of the V3.9.0 manual, ProgramLoad by name only
from 3.9.7, and the comms-loss stop from 3.9.4. When the upgraded arm is
measured, these tests are what changes first."""
from __future__ import annotations

import time
import traceback

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import driver as driver_mod
from fws.testing import FakeController

LUA = "-- fws test program, no motion\nlocal x = 1\n"


@pytest.fixture
def fake():
    with FakeController.for_release(
            "v3.9.8", jog_start_latency_s=0.05,
            transfer_port_delay_s=0.05) as controller:
        time.sleep(0.15)
        yield controller


@pytest.fixture
def client(fake, tmp_path):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    with TestClient(app_mod.app) as c:
        app_mod.capabilities.probe()
        app_mod.control._leases.clear()
        yield c
        app_mod.control._leases.clear()


def _confirm_joints(c):
    """Three cross-checks of the frame against GetActualJointPosDegree, as
    the gateway's own checker does every few seconds."""
    deadline = time.monotonic() + 3.0
    while not app_mod.telemetry.snapshot().get("fresh"):
        assert time.monotonic() < deadline, "no frame"
        time.sleep(0.05)
    compared, deadline = 0, time.monotonic() + 8.0
    while compared < 3:
        out = app_mod._cross_check_once()
        if out.startswith("compared"):
            compared += 1
        else:                     # busy or moving: the checker waits too
            assert time.monotonic() < deadline, out
            time.sleep(0.1)
    # The next frame carries the new trust level.
    deadline = time.monotonic() + 2.0
    while (app_mod.telemetry.snapshot().get("trust") or {}).get(
            "joints") != "confirmed":
        assert time.monotonic() < deadline, "joints never confirmed"
        time.sleep(0.05)


def _profile(c):
    deadline = time.monotonic() + 3.0
    while True:
        p = c.get("/api/v1/system/profile").json()
        if p["status_frame"]["length"] or time.monotonic() > deadline:
            return p
        time.sleep(0.1)


class TestTheFake:
    def test_it_sends_the_657_byte_frame(self, fake):
        assert fake.frame_len == 657
        assert FakeController.for_release("v3.8.1.1").frame_len == 429
        assert FakeController.for_release("v3.8.5.1").frame_len == 433


class TestPrograms:
    def _loaded(self, client):
        r = client.put("/api/v1/programs/run.lua", json={"content": LUA})
        assert r.status_code == 200, r.text
        r = client.post("/api/v1/programs/run.lua/load")
        assert r.status_code == 200, r.text

    def test_load_sends_the_name_only(self, client, fake):
        self._loaded(client)
        loads = [c[1] for c in fake.calls if c[0] == "ProgramLoad"]
        assert loads == [("run.lua",)]

    def test_nothing_runs_until_the_new_frame_is_confirmed(
            self, client, fake):
        """657 bytes is the manual's layout, never seen on site: the arm's
        position from it is unknown until the controller agrees."""
        self._loaded(client)
        r = client.post("/api/v1/execution/run", json={"confirm": True})
        assert r.status_code == 409, r.text
        assert "documented" in r.json()["detail"]
        assert "ProgramRun" not in [c[0] for c in fake.calls]

    def test_a_program_loaded_by_name_runs(self, client, fake):
        _confirm_joints(client)
        self._loaded(client)
        r = client.post("/api/v1/execution/run", json={"confirm": True})
        assert r.status_code == 200, r.text
        assert r.json()["seen_running"] is True
        assert fake.state.program_state == 2

    def test_a_controller_that_reports_the_path_is_the_same_program(
            self, client, fake):
        """Whether 3.9.8 reports the name or the path back is not known."""
        fake.program_load_keeps = "/fruser/run.lua"
        self._loaded(client)


class TestWhatTheGatewayReports:
    def test_the_frame_is_read_with_the_manuals_layout(self, client):
        p = _profile(client)
        assert p["status_frame"]["length"] == 657
        assert p["status_frame"]["layout"] == "V3.9.0 manual"

    def test_support_names_it_the_upgrade_target(self, client):
        s = client.get("/api/v1/system/support").json()["this_controller"]
        assert s["status"] == "upgrade_target"
        assert s["comms_loss_stop"] is True
        assert s["facts"]["program_load"]["value"] == "name_only"

    def test_joints_are_confirmed_by_the_cross_check(self, client, fake):
        fake.state.joints = [10.0, -80.0, 85.0, -95.0, -90.0, 5.0]
        _confirm_joints(client)
        snap = app_mod.telemetry.snapshot()
        assert snap["raw_joints"][0] == pytest.approx(10.0)


def _movel(count: int) -> str:
    return "MoveL(" + ", ".join(["0"] * count) + ")\n"


class TestTheLuaCheck:
    """The FR20's programs call MoveL with 30 arguments: that is what its
    3.9.8 compiled and ran on 17 Dec 2026. The check used to hold every
    robot software to the FR5's 33 and refused all of them.

    Unlike the rest of this file, these counts are measured on the arm
    (fws.support_matrix.LUA_CALLS). The fake's own Lua compiler is still the
    FR5's on every release it plays, so nothing here uploads a program."""

    def _check(self, client, fake, source: str) -> dict:
        fake.files["job.lua"] = source.encode()
        r = client.post("/api/v1/release/programs/job.lua/check")
        assert r.status_code == 200, r.text
        return r.json()["record"]["lint"]

    def test_the_30_argument_movel_passes_the_release_check(
            self, client, fake):
        lint = self._check(client, fake, _movel(30))
        assert lint["firmware"] == "v3.9.8"
        assert lint["ok"] is True, lint["findings"]
        assert lint["argument_counts"] == "measured on this robot software"

    def test_a_miscounted_movel_fails_it(self, client, fake):
        lint = self._check(client, fake, _movel(29))
        assert lint["ok"] is False
        assert [f["rule"] for f in lint["findings"]] == ["MoveL arity"]
        assert "takes 30 on robot software 3.9.8" in (
            lint["findings"][0]["detail"])

    def test_the_lint_route_checks_against_this_controller(self, client):
        body = client.post("/api/v1/lua/lint",
                           json={"source": _movel(30)}).json()
        assert body["firmware"] == "v3.9.8"
        assert body["firmware_from"] == "controller"
        # No function table was measured on 3.9.8, and the FR5's is not
        # borrowed: unknown names are not flagged, and the answer says so.
        assert body["function_table"].startswith("not measured")
        assert body["ok"] is True, body["findings"]
        assert body["argument_counts"] == "measured on this robot software"

    def test_the_caller_can_check_for_another_software(self, client):
        """A program for the FR5, written at a desk connected to this arm."""
        body = client.post("/api/v1/lua/lint", json={
            "source": _movel(30), "firmware": "3.8.5.1"}).json()
        assert body["firmware"] == "v3.8.5.1"
        assert body["firmware_from"] == "request"
        assert body["ok"] is False
        assert "takes 33" in body["findings"][0]["detail"]

    def test_the_lint_route_asks_the_controller_nothing(
            self, client, monkeypatch):
        """The lint route stays static: it uses the software version the
        gateway already remembers. The gateway's own threads ask the
        controller things all the time (its startup thread asks for the
        version too), so this counts only the calls made from inside the
        route."""
        from_the_route = []
        real = driver_mod.RobotDriver._call

        def spy(self, method, *args, **kwargs):
            if any(f.name == "lint_lua" for f in traceback.extract_stack()):
                from_the_route.append(method)
            return real(self, method, *args, **kwargs)

        monkeypatch.setattr(driver_mod.RobotDriver, "_call", spy)
        r = client.post("/api/v1/lua/lint", json={"source": _movel(30)})
        assert r.json()["firmware"] == "v3.9.8"
        assert from_the_route == []

    def test_the_counts_are_in_the_profile_and_the_function_page(
            self, client):
        p = _profile(client)
        mine = p["lua"]["argument_counts"]
        assert mine["MoveL"]["accepted"] == [30]
        assert mine["FT_FindSurface"]["refused"] == [8]
        f = client.get("/api/v1/lua/functions/MoveL").json()
        assert f["argument_counts"]["3.9.8"]["accepted"] == [30]
        assert f["argument_counts"]["3.8.5.1"]["accepted"] == [33]
        assert f["argument_counts"]["3.8.1.1"]["refused"] == [33]
