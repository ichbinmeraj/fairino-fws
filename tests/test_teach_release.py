"""Teaching and the release flow.

The properties pinned here are the ones that keep a person or a part from
being hurt by this layer being wrong:

  * a generated program has the argument counts the firmware compiles, and
    says so when the firmware has not been measured;
  * a release belongs to exact bytes, and a changed program is a draft again;
  * in enforce mode an unreleased version does not start;
  * a program written by a model never starts on advice alone;
  * free-drive can always be left, and is entered only with a lease and a
    confirmation that shows the payload;
  * a go-to is off until switched on, refuses in manual or unknown mode, and
    records what it is about to send before it sends it;
  * a hazard output is forced by hand only with a reason.

Everything runs against the simulated controller. Nothing here moves a robot.
"""
from __future__ import annotations

import contextlib
import json
import math
import re
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import release, sequences
from fws.driver import RobotError
from fws.poses import Pose, PoseError
from fws.poses_api import _movej
from fws.release import ReleaseError, ReleaseStore
from fws.sequences import SequenceError, SequenceStore
from fws.signals import Signal, SignalStore

API = "/api/v1"
SAFE_LUA = "-- no motion\nlocal x = 1\n"


def _settings(fake, tmp_path, **extra):
    return config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        **extra,
    })


@contextlib.contextmanager
def _running(fake, tmp_path, **extra):
    """The gateway on the simulator, with a first status frame in."""
    app_mod.create_app(_settings(fake, tmp_path, **extra))
    with TestClient(app_mod.app) as c:
        app_mod.capabilities.probe()
        app_mod.control._leases.clear()
        deadline = time.time() + 3
        while time.time() < deadline and not c.get(
                f"{API}/state").json().get("joints"):
            time.sleep(0.05)
        yield c
        app_mod.control._leases.clear()


@pytest.fixture
def client(fake, tmp_path):
    with _running(fake, tmp_path) as c:
        yield c


def _pose(name, joints=(10, -80, 90, -100, -90, 0)):
    return Pose(name, list(joints), [300.0, 100.0, 400.0, 180.0, 0.0, 0.0])


def _poses(*names):
    table = {n: _pose(n) for n in names}

    def get(name):
        try:
            return table[name]
        except KeyError:
            raise PoseError(f"no pose named {name!r}") from None
    return get


def _seq(steps, **kw):
    return {"name": "s", "revision": 1, "speed": 20.0,
            "steps": sequences.validate_steps(steps), **kw}


# ---------------------------------------------------------------- generator
class TestGeneratedLua:
    def test_movej_matches_the_layout_already_in_production(self):
        """One MoveJ writer too many is how two layouts drift apart."""
        p = _pose("a")
        assert sequences.movej(p, 20) == _movej(p, 20)

    def test_argument_counts_are_the_ones_the_firmware_compiles(self):
        a, b = _pose("a"), _pose("b")
        assert sequences.movej(a, 20, 50).count(",") + 1 == 29
        assert sequences.movel(a, 20, 5).count(",") + 1 == 33
        assert sequences.movec(a, b, 20).count(",") + 1 == 56

    def test_linear_and_arc_are_refused_while_the_switch_is_off(self):
        for step in ({"kind": "move", "pose": "a", "motion": "linear"},
                     {"kind": "arc", "via": "a", "to": "b"}):
            with pytest.raises(SequenceError, match="enable_movel"):
                sequences.generate(_seq([step]), _poses("a", "b"),
                                   allow_linear=False)

    def test_an_unmeasured_firmware_is_said_out_loud(self):
        out = sequences.generate(
            _seq([{"kind": "move", "pose": "a"}]), _poses("a"),
            allow_linear=False, software="V3.8.1.1")
        assert any("has not been measured on firmware v3.8.1.1" in w
                   for w in out["warnings"])
        clean = sequences.generate(
            _seq([{"kind": "move", "pose": "a"}]), _poses("a"),
            allow_linear=False, software="v3.8.5.1")
        assert not any("measured" in w for w in clean["warnings"])

    def test_loops_counters_waits_and_outputs(self):
        out = sequences.generate(_seq([
            {"kind": "counter", "name": "parts", "op": "set", "value": 0},
            {"kind": "repeat", "count": 3},
            {"kind": "move", "pose": "a", "blend": 50},
            {"kind": "wait_input", "index": 2, "value": 1,
             "timeout_ms": 5000},
            {"kind": "output", "index": 3, "value": 1},
            {"kind": "counter", "name": "parts"},
            {"kind": "end"},
        ]), _poses("a"), allow_linear=False, software="v3.8.5.1",
            io_names={("box", 3): "gripper"})
        src = out["source"]
        assert "for fws_i1 = 1, 3 do" in src and "\nend\n" in src
        assert "WaitDI(2, 1, 5000, 0)" in src
        assert "SetDO(3, 1, 0, 0)  -- gripper" in src
        assert "parts = parts + 1" in src
        assert out["counters"] == ["parts"]

    def test_step_mode_holds_after_every_move(self):
        out = sequences.generate(
            _seq([{"kind": "move", "pose": "a"},
                  {"kind": "move", "pose": "b"}]),
            _poses("a", "b"), allow_linear=False, step_mode=True)
        assert out["source"].count("Pause(0)") == 2

    def test_a_missing_pose_names_the_step(self):
        with pytest.raises(SequenceError, match="step 1"):
            sequences.generate(_seq([{"kind": "move", "pose": "gone"}]),
                               _poses(), allow_linear=False)

    @pytest.mark.parametrize("steps, why", [
        ([{"kind": "end"}], "end without"),
        ([{"kind": "repeat", "count": 2}], "no end"),
        ([{"kind": "wait_input", "index": 1, "value": 1}], "timeout"),
        ([{"kind": "output", "index": 16, "value": 1}], "index"),
        ([{"kind": "counter", "name": "end"}], "counter name"),
        ([{"kind": "counter", "name": "x; os.exit()"}], "counter name"),
        ([{"kind": "move", "pose": "a b"}], "pose name"),
        ([{"kind": "fly"}], "kind must be"),
    ])
    def test_bad_steps_are_refused(self, steps, why):
        with pytest.raises(SequenceError, match=why):
            sequences.validate_steps(steps)

    def test_a_comment_cannot_smuggle_a_second_line(self):
        out = sequences.generate(
            _seq([{"kind": "comment", "text": "hi\nMoveJ(1)"}]), _poses(),
            allow_linear=False)
        assert "\nMoveJ(1)" not in out["source"]

    def test_stepped_copy_counts_what_it_could_not_step(self):
        out = sequences.stepped(
            "MoveJ(1, 2)\nfor i = 1, 2 do\n  MoveL(1,\n    2)\nend\n")
        assert out["pauses_inserted"] == 1
        assert out["motion_calls_not_stepped"] == 1
        assert out["source"].startswith("MoveJ(1, 2)\nPause(0)\n")


class TestSequenceStore:
    def test_survives_a_restart_and_counts_revisions(self, tmp_path):
        s = SequenceStore(tmp_path / "sequences.json")
        s.save("pick", [{"kind": "move", "pose": "a"}])
        s.save("pick", [{"kind": "move", "pose": "b"}], expect_revision=1)
        again = SequenceStore(tmp_path / "sequences.json")
        assert again.get("pick")["revision"] == 2
        assert again.using_pose("b") == ["pick"]

    def test_a_stale_edit_does_not_undo_a_newer_one(self, tmp_path):
        s = SequenceStore(tmp_path / "sequences.json")
        s.save("pick", [])
        s.save("pick", [])
        with pytest.raises(SequenceError, match="changed since"):
            s.save("pick", [], expect_revision=1)


# ------------------------------------------------------------ release store
LINT_OK = {"ok": True, "errors": 0}
PATH_OK = {"failed": 0, "complete": True, "unchecked": 0}


class TestReleaseStore:
    def _checked(self, tmp_path, path=PATH_OK):
        s = ReleaseStore(tmp_path / "releases.json")
        s.record_checks("p.lua", "a" * 64, lint=LINT_OK, path=path, size=10)
        return s

    def test_nothing_is_approved_before_the_checks_and_preview(self, tmp_path):
        s = ReleaseStore(tmp_path / "releases.json")
        with pytest.raises(ReleaseError, match="run the checks first"):
            s.approve("p.lua", "a" * 64, by="Alex", key=None, note="",
                      speed_cap_pct=None, accept_unchecked=False)
        s = self._checked(tmp_path)
        with pytest.raises(ReleaseError, match="preview"):
            s.approve("p.lua", "a" * 64, by="Alex", key=None, note="",
                      speed_cap_pct=None, accept_unchecked=False)

    def test_the_full_flow_releases_exactly_one_hash(self, tmp_path):
        s = self._checked(tmp_path)
        s.record_preview("p.lua", "a" * 64, by="Alex", key=None)
        rec = s.approve("p.lua", "a" * 64, by="Alex", key=None, note="ok",
                        speed_cap_pct=25, accept_unchecked=False)
        assert release.status_of(rec, require_approval=True) == "released"
        assert s.get("p.lua", "b" * 64) is None

    def test_unchecked_motion_needs_a_person_to_accept_it_in_writing(
            self, tmp_path):
        s = self._checked(tmp_path, {"failed": 0, "complete": False,
                                     "unchecked": 2})
        s.record_preview("p.lua", "a" * 64, by="Alex", key=None)
        kw = dict(by="Alex", key=None, speed_cap_pct=None)
        with pytest.raises(ReleaseError, match="could not be checked"):
            s.approve("p.lua", "a" * 64, note="", accept_unchecked=False, **kw)
        with pytest.raises(ReleaseError, match="needs a note"):
            s.approve("p.lua", "a" * 64, note="", accept_unchecked=True, **kw)
        s.approve("p.lua", "a" * 64, note="arcs watched in the preview",
                  accept_unchecked=True, **kw)

    def test_a_failed_path_check_cannot_be_approved(self, tmp_path):
        s = self._checked(tmp_path, {"failed": 1, "complete": True,
                                     "unchecked": 0})
        s.record_preview("p.lua", "a" * 64, by="Alex", key=None)
        with pytest.raises(ReleaseError, match="path check failed"):
            s.approve("p.lua", "a" * 64, by="Alex", key=None, note="x",
                      speed_cap_pct=None, accept_unchecked=True)

    def test_a_new_check_run_clears_the_old_approval(self, tmp_path):
        s = self._checked(tmp_path)
        s.record_preview("p.lua", "a" * 64, by="Alex", key=None)
        s.approve("p.lua", "a" * 64, by="Alex", key=None, note="",
                  speed_cap_pct=None, accept_unchecked=False)
        rec = s.record_checks("p.lua", "a" * 64, lint=LINT_OK, path=PATH_OK,
                              size=10)
        assert rec["approval"] is None

    def test_revoked_stays_revoked_even_without_required_approval(
            self, tmp_path):
        s = self._checked(tmp_path)
        s.record_preview("p.lua", "a" * 64, by="Alex", key=None)
        rec = s.revoke("p.lua", "a" * 64, by="Alex", reason="hit the jig")
        assert release.missing(rec, require_approval=False)
        assert release.status_of(rec, require_approval=False) == "revoked"

    def test_a_generated_program_needs_approval_by_another_key(self, tmp_path):
        s = self._checked(tmp_path)
        s.register_origin("p.lua", "a" * 64, origin="generated", ref="d1",
                          key="agent")
        s.record_preview("p.lua", "a" * 64, by="Alex", key="alex")
        rec = s.get("p.lua", "a" * 64)
        assert release.missing(rec, require_approval=False) == [
            "it has not been approved"]
        with pytest.raises(ReleaseError, match="same API key"):
            s.approve("p.lua", "a" * 64, by="bot", key="agent", note="",
                      speed_cap_pct=None, accept_unchecked=False)
        s.approve("p.lua", "a" * 64, by="Alex", key="alex", note="",
                  speed_cap_pct=None, accept_unchecked=False)
        with pytest.raises(ReleaseError, match="that mark stays"):
            s.register_origin("p.lua", "a" * 64, origin="manual")

    def test_preview_waypoints_read_literal_joints_only(self):
        src = ("MoveJ(1, 2, 3, 4, 5, 6, 0, 0, 0, 0, 0, 0, 0)\n"
               "-- MoveJ(9, 9, 9, 9, 9, 9, 0)\n"
               "MoveL(p.j1, 2, 3, 4, 5, 6, 0)\n")
        assert release.preview_waypoints(src) == [[1, 2, 3, 4, 5, 6]]


    def test_a_joint_that_is_no_finite_number_is_not_drawn(self):
        """`1e400` is a number to Lua, infinity, and so are 400 digits in a
        row. Neither is a place for a joint, and JSON has no word for it."""
        src = ("MoveJ(1e400, 2, 3, 4, 5, 6, 0)\n"
               f"MoveJ({'9' * 400}, 2, 3, 4, 5, 6, 0)\n"
               "MoveL(1, 2, 3, 4, 5, -1e999, 0)\n"
               "MoveJ(1, 2, 3, 4, 5, 6, 0)\n")
        assert release.preview_waypoints(src) == [[1, 2, 3, 4, 5, 6]]


# ------------------------------------------------------------- release API
def _upload(client, name="job.lua", content=SAFE_LUA):
    r = client.put(f"{API}/programs/{name}",
                   json={"content": content, "overwrite": True})
    assert r.status_code == 200, r.text


def _policy(client, **changes):
    r = client.put(f"{API}/workflow/policy", json={
        **changes, "by": "Alex", "reason": "test setup", "confirm": True})
    assert r.status_code == 200, r.text
    return r.json()


def _release(client, name="job.lua"):
    view = client.post(f"{API}/release/programs/{name}/check").json()
    sha = view["sha256"]
    client.post(f"{API}/release/programs/{name}/preview",
                json={"sha256": sha, "by": "Alex"})
    r = client.post(f"{API}/release/programs/{name}/approve",
                    json={"sha256": sha, "by": "Alex"})
    assert r.status_code == 200, r.text
    return r.json()


class TestReleaseFlow:
    def test_policy_defaults_are_the_cautious_ones(self, client):
        p = client.get(f"{API}/workflow/policy").json()
        assert p["release_mode"] == "advise"
        assert p["goto_enabled"] is False
        assert p["require_approval"] is True

    def test_a_policy_change_needs_confirm_and_is_logged(self, client):
        r = client.put(f"{API}/workflow/policy", json={
            "release_mode": "enforce", "by": "Alex", "reason": "go live"})
        assert r.status_code == 400
        _policy(client, release_mode="enforce")
        p = client.get(f"{API}/workflow/policy").json()
        assert p["recent_changes"][-1]["to"] == {"release_mode": "enforce"}
        assert any(e["action"] == "workflow.policy"
                   for e in client.get(f"{API}/events").json()["events"])

    def test_check_preview_approve(self, client):
        _upload(client)
        view = client.post(f"{API}/release/programs/job.lua/check").json()
        assert view["status"] == "draft"
        assert "preview" in " ".join(view["missing"])
        out = _release(client)
        assert out["released"] is True and out["status"] == "released"

    def test_the_check_keeps_what_is_written_and_not_run(self, client):
        """A waypoint that is commented out is not part of the path the
        record holds, nor of the preview a person is shown. The record says
        that it is there."""
        def movej(j1):
            # 29 arguments, as the simulator's compiler takes MoveJ.
            return (f"MoveJ({j1}, -80, 90, -100, -90, 0, "
                    + ", ".join(["0"] * 23) + ")\n")

        _upload(client, content=movej(10) + "--[[\n" + movej(40) + "]]\n")
        view = client.post(f"{API}/release/programs/job.lua/check").json()
        path = view["record"]["path"]
        assert path["motion_calls_found"] == 1
        assert path["written_not_run"]["count"] == 1
        assert path["written_not_run"]["calls"] == [
            {"line": 3, "call": "MoveJ", "inside": "block comment"}]
        assert view["preview_waypoints"] == [[10, -80, 90, -100, -90, 0]]

    def test_the_check_answers_for_a_joint_written_as_infinity(self, client):
        _upload(client, content=(
            "MoveJ(1e400, -80, 90, -100, -90, 0, "
            + ", ".join(["0"] * 23) + ")\n"))
        r = client.post(f"{API}/release/programs/job.lua/check")
        assert r.status_code == 200, r.text
        assert r.json()["preview_waypoints"] == []

    def test_approving_bytes_that_changed_is_refused(self, client):
        _upload(client)
        sha = client.post(
            f"{API}/release/programs/job.lua/check").json()["sha256"]
        _upload(client, content=SAFE_LUA + "local y = 2\n")
        r = client.post(f"{API}/release/programs/job.lua/preview",
                        json={"sha256": sha, "by": "Alex"})
        assert r.status_code == 409 and "changed since" in r.json()["detail"]

    def test_lint_errors_block_the_release(self, client, fake):
        fake.files["bad.lua"] = b"local n = #t\n"
        view = client.post(f"{API}/release/programs/bad.lua/check").json()
        assert view["record"]["lint"]["ok"] is False
        assert any("lint found" in m for m in view["missing"])

    def test_advise_mode_runs_and_reports(self, client):
        _upload(client)
        client.post(f"{API}/programs/job.lua/load")
        r = client.post(f"{API}/execution/run", json={"confirm": True})
        assert r.status_code == 200
        assert r.json()["release"]["status"] == "draft"
        assert r.json()["release"]["mode"] == "advise"

    def test_enforce_mode_refuses_an_unreleased_version(self, client, fake):
        _upload(client)
        client.post(f"{API}/programs/job.lua/load")
        _policy(client, release_mode="enforce")
        r = client.post(f"{API}/execution/run", json={"confirm": True})
        assert r.status_code == 409
        assert "NOT started" in r.json()["detail"]["message"]
        assert not any(c[0] == "ProgramRun" for c in fake.calls)

        _release(client)
        r = client.post(f"{API}/execution/run", json={"confirm": True})
        assert r.status_code == 200
        assert r.json()["release"]["approved_by"] == "Alex"
        run = [e for e in client.get(f"{API}/events").json()["events"]
               if e["action"] == "execution.run"][-1]
        assert len(run["release"]["sha256"]) == 64     # the hash of the job

    def test_an_edit_after_release_is_a_draft_again(self, client):
        _upload(client)
        client.post(f"{API}/programs/job.lua/load")
        _policy(client, release_mode="enforce")
        _release(client)
        _upload(client, content=SAFE_LUA + "local y = 2\n")
        r = client.post(f"{API}/execution/run", json={"confirm": True})
        assert r.status_code == 409

    def test_skip_validation_does_not_skip_the_release(self, client):
        _upload(client)
        client.post(f"{API}/programs/job.lua/load")
        _policy(client, release_mode="enforce")
        r = client.post(f"{API}/execution/run", json={
            "confirm": True, "skip_validation": True,
            "validation_note": "trust me"})
        assert r.status_code == 409

    def test_select_and_start_goes_through_the_same_gate(self, client):
        _upload(client)
        _policy(client, release_mode="enforce")
        r = client.post(f"{API}/programs/job.lua/select",
                        json={"start": True, "confirm": True})
        assert r.status_code == 409

    def test_a_generated_program_never_runs_on_advice_alone(
            self, client, tmp_path):
        _upload(client)
        client.post(f"{API}/programs/job.lua/load")
        sha = client.post(
            f"{API}/release/programs/job.lua/check").json()["sha256"]
        release.register_origin(tmp_path, "job.lua", sha, origin="generated",
                                ref="draft-1")
        assert client.get(f"{API}/workflow/policy").json()[
            "release_mode"] == "advise"
        r = client.post(f"{API}/execution/run", json={"confirm": True})
        assert r.status_code == 409

    def test_only_listed_keys_approve_when_a_list_is_set(self, client):
        _upload(client)
        sha = client.post(
            f"{API}/release/programs/job.lua/check").json()["sha256"]
        client.post(f"{API}/release/programs/job.lua/preview",
                    json={"sha256": sha, "by": "Alex"})
        _policy(client, approvers=["engineer"])
        r = client.post(f"{API}/release/programs/job.lua/approve",
                        json={"sha256": sha, "by": "Someone"})
        assert r.status_code == 403

    def test_revoke_needs_no_lease_and_blocks_the_next_run(self, client):
        _upload(client)
        client.post(f"{API}/programs/job.lua/load")
        _policy(client, release_mode="enforce")
        sha = _release(client)["sha256"]
        app_mod.control.acquire("someone-else", ["program", "motion"])
        r = client.post(f"{API}/release/programs/job.lua/revoke", json={
            "sha256": sha, "by": "Alex", "reason": "clipped the fixture"})
        assert r.status_code == 200 and r.json()["status"] == "revoked"


# ----------------------------------------------------------- sequences API
class TestSequencesApi:
    def test_build_generate_and_release_a_sequence(self, client):
        for name in ("approach", "pick"):
            assert client.post(f"{API}/poses/{name}/capture",
                               json={}).status_code == 201
        r = client.put(f"{API}/sequences/cycle", json={"steps": [
            {"kind": "move", "pose": "approach"},
            {"kind": "move", "pose": "pick", "speed": 10},
            {"kind": "output", "index": 3, "value": 1},
            {"kind": "wait", "ms": 200},
            {"kind": "move", "pose": "approach"}]})
        assert r.status_code == 200 and r.json()["revision"] == 1
        out = client.post(f"{API}/sequences/cycle/program", json={}).json()
        assert out["moves"] == 3 and out["lint_errors"] == []
        assert client.get(f"{API}/poses/pick/usage").json()[
            "sequences"] == ["cycle"]

        _upload(client, "cycle.lua", out["source"])
        view = client.post(f"{API}/release/programs/cycle.lua/check").json()
        assert view["record"]["path"]["checked"] == 3
        assert view["record"]["path"]["failed"] == 0
        assert len(view["preview_waypoints"]) == 3

    def test_a_pose_taught_with_another_tool_needs_a_person_to_accept_it(
            self, client, fake):
        """Its line is not failed and not passed, so the release waits for
        someone to accept it in writing, as it does for a computed pose."""
        here = client.get(f"{API}/state").json()["joints"]
        tcp = fake.state.tcp(here)
        tcp[2] += 50.0
        r = client.put(f"{API}/poses/longer", json={"joints": here,
                                                    "tcp": tcp})
        assert r.status_code in (200, 201), r.text
        client.put(f"{API}/sequences/one", json={"steps": [
            {"kind": "move", "pose": "longer"}]})
        out = client.post(f"{API}/sequences/one/program", json={}).json()
        _upload(client, "one.lua", out["source"])
        view = client.post(f"{API}/release/programs/one.lua/check").json()
        path = view["record"]["path"]
        assert (path["failed"], path["unchecked"], path["complete"]) \
            == (0, 1, False), path
        sha = view["sha256"]
        r = client.post(f"{API}/release/programs/one.lua/preview",
                        json={"sha256": sha, "by": "the one who watched"})
        assert r.status_code == 200, r.text
        r = client.post(f"{API}/release/programs/one.lua/approve",
                        json={"sha256": sha, "by": "the one who releases"})
        assert r.status_code == 409, r.text
        assert "1 motion call(s) could not be checked" in r.json()["detail"]
        r = client.post(f"{API}/release/programs/one.lua/approve", json={
            "sha256": sha, "by": "the one who releases",
            "accept_unchecked": True,
            "note": "taught with the long tool, checked by hand"})
        assert r.status_code == 200, r.text

    def test_linear_needs_the_switch(self, client):
        client.post(f"{API}/poses/a/capture", json={})
        client.put(f"{API}/sequences/line", json={"steps": [
            {"kind": "move", "pose": "a", "motion": "linear"}]})
        r = client.post(f"{API}/sequences/line/program", json={})
        assert r.status_code == 422 and "enable_movel" in r.json()["detail"]

    def test_generating_sends_nothing_to_the_robot(self, client, fake):
        client.post(f"{API}/poses/a/capture", json={})
        client.put(f"{API}/sequences/one", json={"steps": [
            {"kind": "move", "pose": "a"}]})
        before = len(fake.calls)
        client.post(f"{API}/sequences/one/program", json={"step_mode": True})
        assert not any(c[0] in ("ProgramRun", "ProgramLoad", "FileUpload")
                       for c in fake.calls[before:])


# --------------------------------------------------------------------- goto
def _ready_for_goto(client, speed_cap=10):
    assert client.post(f"{API}/poses/home/capture",
                       json={}).status_code == 201
    _policy(client, goto_enabled=True, goto_max_speed_pct=speed_cap,
            home_pose="home")
    r = client.put(f"{API}/robot/mode", json={"mode": "auto",
                                              "confirm": True})
    assert r.status_code == 200, r.text


def _longer(client, fake, **more):
    """Save `longer`: joints 20 degrees of J1 from here, with a tool pose
    50 mm above where the active tool is at those joints, as if the pose
    had been taught with a longer tool."""
    here = client.get(f"{API}/state").json()["joints"]
    there = [here[0] + 20, *here[1:]]
    tcp = fake.state.tcp(there)
    tcp[2] += 50.0
    r = client.put(f"{API}/poses/longer",
                   json={"joints": there, "tcp": tcp, **more})
    assert r.status_code in (200, 201), r.text


class TestGoto:
    def test_off_by_default(self, client, fake):
        client.post(f"{API}/poses/home/capture", json={})
        r = client.post(f"{API}/teach/goto",
                        json={"pose": "home", "confirm": True})
        assert r.status_code == 403 and "switched off" in r.json()["detail"]
        assert not any(c[0] == "ProgramRun" for c in fake.calls)

    def test_refused_when_the_mode_is_unknown_or_manual(self, client, fake):
        client.post(f"{API}/poses/home/capture", json={})
        _policy(client, goto_enabled=True)
        r = client.post(f"{API}/teach/goto",
                        json={"pose": "home", "confirm": True})
        assert r.status_code == 409 and "AUTO" in r.json()["detail"]
        client.put(f"{API}/robot/mode", json={"mode": "manual"})
        r = client.post(f"{API}/teach/goto",
                        json={"pose": "home", "confirm": True})
        assert r.status_code == 409 and "MANUAL" in r.json()["detail"]
        assert not any(c[0] == "ProgramRun" for c in fake.calls)

    def test_without_confirm_it_says_how_far_each_joint_travels(
            self, client, fake):
        _ready_for_goto(client)
        r = client.post(f"{API}/teach/goto", json={"pose": "home"})
        assert r.status_code == 400
        assert len(r.json()["detail"]["joint_travel_deg"]) == 6
        assert not any(c[0] in ("ProgramRun", "FileUpload")
                       for c in fake.calls)

    def test_the_program_is_loaded_by_its_full_path(self, client, fake):
        """Observed in the FR20 log: a bare file name is accepted and then runs
        nothing."""
        _ready_for_goto(client)
        fake.state.joints = [j + (20.0 if i == 0 else 0.0)
                             for i, j in enumerate(fake.state.joints)]
        time.sleep(0.3)
        r = client.post(f"{API}/teach/goto",
                        json={"pose": "home", "confirm": True})
        assert r.status_code == 200, r.text
        loads = [c[1] for c in fake.calls if c[0] == "ProgramLoad"]
        assert loads == [("/fruser/fws_goto.lua",)]
        assert fake.state.program_state == 2

    def test_a_notice_on_the_start_of_a_program_does_not_hold_it(
            self, client, fake):
        """Go-to loads a program of its own and starts that. A notice that
        a client left on the program that was loaded before is about that
        program's start, and stands for when it is loaded again
        (docs/motion.md, "A notice on the start")."""
        _ready_for_goto(client)
        fake.state.loaded_program = "/fruser/job.lua"
        r = client.put(f"{API}/programs/job.lua/start-notice",
                       json={"text": "not yet"})
        assert r.status_code == 200, r.text
        assert client.get(f"{API}/execution").json()[
            "start_notice"]["text"] == "not yet"
        fake.state.joints = [j + (20.0 if i == 0 else 0.0)
                             for i, j in enumerate(fake.state.joints)]
        time.sleep(0.3)
        r = client.post(f"{API}/teach/goto",
                        json={"pose": "home", "confirm": True})
        assert r.status_code == 200, r.text
        assert fake.state.program_state == 2
        got = client.get(f"{API}/programs/job.lua/start-notice").json()
        assert got["start_notice"]["text"] == "not yet"

    def test_accepted_but_not_running_is_an_error_not_moving(
            self, client, fake, monkeypatch):
        from fws import programs_api
        monkeypatch.setattr(programs_api, "RUN_CONFIRM_S", 0.3)
        _ready_for_goto(client)
        fake.state.joints = [j + (20.0 if i == 0 else 0.0)
                             for i, j in enumerate(fake.state.joints)]
        time.sleep(0.3)
        fake.program_run_does_nothing = True
        r = client.post(f"{API}/teach/goto",
                        json={"pose": "home", "confirm": True})
        assert r.status_code == 502, r.text
        assert "not seen running" in r.json()["detail"]

    def test_a_load_the_controller_did_not_take_starts_nothing(
            self, client, fake):
        _ready_for_goto(client)
        fake.program_load_keeps = "/fruser/other.lua"
        r = client.post(f"{API}/teach/goto",
                        json={"pose": "home", "confirm": True})
        assert r.status_code == 502, r.text
        assert "reports /fruser/other.lua as loaded" in r.json()["detail"]
        assert not any(c[0] == "ProgramRun" for c in fake.calls)

    def test_speed_cap(self, client):
        _ready_for_goto(client, speed_cap=10)
        r = client.post(f"{API}/teach/goto", json={
            "pose": "home", "speed": 25, "confirm": True})
        assert r.status_code == 422 and "cap" in r.json()["detail"]

    def test_not_while_a_program_runs_or_on_a_fault(self, client, fake):
        _ready_for_goto(client)
        fake.state.program_state = 2
        r = client.post(f"{API}/teach/goto",
                        json={"pose": "home", "confirm": True})
        assert r.status_code == 409 and "running" in r.json()["detail"]
        fake.state.program_state = 1
        fake.trip_fault()
        r = client.post(f"{API}/teach/goto",
                        json={"pose": "home", "confirm": True})
        assert r.status_code == 409
        assert not any(c[0] == "ProgramRun" for c in fake.calls)

    def test_a_target_outside_the_soft_limits_is_blocked(self, client, fake):
        _ready_for_goto(client)
        client.put(f"{API}/poses/far", json={
            "joints": [400, 0, 0, 0, 0, 0], "tcp": [0, 0, 0, 0, 0, 0]})
        r = client.post(f"{API}/teach/goto",
                        json={"pose": "far", "confirm": True})
        assert r.status_code == 409 and "J1" in r.json()["detail"]
        assert not any(c[0] == "ProgramRun" for c in fake.calls)

    def test_a_target_through_a_keep_out_zone_is_refused(self, client, fake):
        _ready_for_goto(client)
        here = client.get(f"{API}/state").json()["joints"]
        there = [here[0] + 20, *here[1:]]
        tcp = fake.state.tcp(there)
        client.put(f"{API}/poses/side", json={"joints": there, "tcp": tcp})
        x, y, z = tcp[:3]
        r = client.put(f"{API}/zones/wall", json={
            "shape": "box", "center": [x, y, z], "size": [40, 40, 400]})
        assert r.status_code in (200, 201), r.text
        r = client.post(f"{API}/teach/goto", json={"pose": "side"})
        assert r.status_code == 409 and "wall" in r.json()["detail"]
        assert "fws_goto.lua" not in fake.files
        assert not any(c[0] == "ProgramRun" for c in fake.calls)
        # Staying where it is does not cross the wall.
        r = client.post(f"{API}/teach/goto",
                        json={"pose": "home", "confirm": True})
        assert r.status_code == 200, r.text
        assert r.json()["zones"]["allowed"]

    def test_a_pose_whose_joints_are_not_at_its_tool_pose_is_not_sent(
            self, client, fake):
        """A pose taught with another tool reads this way: for the tool that
        is active now its joints are one place and the pose saved with them
        is another. The move is a MoveJ that carries both, and which of the
        two a controller goes to is not established."""
        _ready_for_goto(client)
        _longer(client, fake)
        r = client.post(f"{API}/teach/goto",
                        json={"pose": "longer", "confirm": True})
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert "blocked by the path check" in detail["message"]
        assert detail["failures"] == []
        (line,) = detail["unchecked"]
        assert "not the same place" in line["why"]
        assert "50.0 mm" in line["why"]
        assert not any(c[0] in ("ProgramLoad", "ProgramRun")
                       for c in fake.calls)

    def test_a_move_that_would_be_refused_is_refused_before_it_is_confirmed(
            self, client, fake):
        """Nobody is invited to confirm a move that is then refused."""
        _ready_for_goto(client)
        _longer(client, fake)
        r = client.post(f"{API}/teach/goto", json={"pose": "longer"})
        assert r.status_code == 409, r.text
        assert "blocked by the path check" in r.json()["detail"]["message"]

    def test_a_refused_move_writes_nothing_to_the_controller(
            self, client, fake, asked):
        """The path check reads the text of the move before it is sent. A
        move it does not pass is never uploaded, confirmed or not."""
        _ready_for_goto(client)
        _longer(client, fake)
        del asked[:]
        for body in ({"pose": "longer"}, {"pose": "longer", "confirm": True}):
            r = client.post(f"{API}/teach/goto", json=body)
            assert r.status_code == 409, r.text
            assert r.json()["detail"]["program_written"] is False
            assert "Nothing was written to the controller" in (
                r.json()["detail"]["message"])
        assert "fws_goto.lua" not in fake.files
        assert [name for name in asked if not name.startswith("Get")] == []

    def test_the_refusal_says_how_far_apart_and_under_which_tool(
            self, client, fake):
        """The message is what a person is shown, so the reason and the two
        ways out are in it: the pose's own tool and work frame, and the ones
        that are active."""
        _ready_for_goto(client)
        _longer(client, fake)           # written by hand: tool 0, frame 0
        detail = client.post(f"{API}/teach/goto",
                             json={"pose": "longer"}).json()["detail"]
        message = detail["message"]
        assert "longer" in message
        assert "50.0 mm" in message
        assert "saved with tool 0 and work frame 0" in message
        assert "active now are tool 1 and work frame 0" in message
        assert detail["frames"] == {"saved_with": {"tool": 0, "work": 0},
                                    "active": {"tool": 1, "work": 0}}
        (line,) = detail["unchecked"]
        assert line["joints_from_pose"] == {"mm": 50.0, "deg": 0.0}

    def test_a_pose_taught_with_another_tool_names_both_tools(
            self, client, fake):
        """The everyday way to get there: a pose is taught, and a longer
        tool is mounted and made the active one afterwards."""
        _ready_for_goto(client)
        assert client.post(f"{API}/poses/taught/capture",
                           json={}).status_code == 201
        fake.state.tool_frames[2] = [0.0, 0.0, 250.0, 0.0, 0.0, 0.0]
        fake.state.tool_num = 2
        r = client.post(f"{API}/teach/goto", json={"pose": "taught"})
        assert r.status_code == 409, r.text
        message = r.json()["detail"]["message"]
        assert "200.0 mm" in message
        assert "saved with tool 1 and work frame 0" in message
        assert "active now are tool 2 and work frame 0" in message
        assert "fws_goto.lua" not in fake.files

    def test_the_same_numbers_mean_the_values_have_changed(
            self, client, fake):
        """Tool 1 then and tool 1 now, and still two places: the number says
        nothing about the values behind it."""
        _ready_for_goto(client)
        _longer(client, fake, tool=1)
        message = client.post(f"{API}/teach/goto", json={
            "pose": "longer"}).json()["detail"]["message"]
        assert "saved with tool 1 and work frame 0" in message
        assert "the numbers that are active now" in message
        assert "active now are" not in message

    def test_the_tools_are_left_out_when_the_controller_does_not_say(
            self, client, fake, monkeypatch):
        _ready_for_goto(client)
        _longer(client, fake)
        real = app_mod.driver._call

        def no_numbers(method, *args, **kw):
            if method in ("GetActualTCPNum", "GetActualWObjNum"):
                raise RobotError(f"{method}: no answer")
            return real(method, *args, **kw)

        monkeypatch.setattr(app_mod.driver, "_call", no_numbers)
        detail = client.post(f"{API}/teach/goto",
                             json={"pose": "longer"}).json()["detail"]
        assert "saved with tool 0 and work frame 0" in detail["message"]
        assert "could not be read" in detail["message"]
        assert detail["frames"]["active"] == {"tool": None, "work": None}

    def test_a_target_the_path_check_fails_is_refused_with_its_reason(
            self, fake, tmp_path):
        """A failed line and a line in doubt are refused the same way: before
        the confirmation, with the reason where a person reads it."""
        with _running(fake, tmp_path,
                      **{"limits.z_floor_mm": 100000.0}) as client:
            _ready_for_goto(client)
            r = client.post(f"{API}/teach/goto", json={"pose": "home"})
            assert r.status_code == 409, r.text
            detail = r.json()["detail"]
            assert "blocked by the path check" in detail["message"]
            assert "home" in detail["message"]
            assert "below the configured floor" in detail["message"]
            assert detail["program_written"] is False
            assert "frames" not in detail
            assert "fws_goto.lua" not in fake.files

    def test_what_the_controller_holds_is_checked_again_after_the_upload(
            self, client, fake):
        """The check before the confirmation reads the text that is about to
        be sent. What is loaded and started is the text the controller gives
        back, and that is checked as well."""
        _ready_for_goto(client)

        class StoresAnotherLine(dict):
            def __setitem__(self, name, body):
                if name == "fws_goto.lua":
                    body = re.sub(
                        rb"MoveJ\((-?[\d.]+)",
                        lambda m: b"MoveJ(%.4f" % (float(m.group(1)) + 30),
                        body)
                super().__setitem__(name, body)

        fake.files = StoresAnotherLine(fake.files)
        r = client.post(f"{API}/teach/goto",
                        json={"pose": "home", "confirm": True})
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert "blocked by the path check" in detail["message"]
        assert detail["program_written"] is True
        assert ("fws_goto.lua was written to the controller and is not "
                "loaded") in detail["message"]
        assert "fws_goto.lua" in fake.files
        assert not any(c[0] in ("ProgramLoad", "ProgramRun")
                       for c in fake.calls)

    def test_a_move_that_passes_is_still_confirmed_first(
            self, client, fake, asked):
        """The check before the confirmation asks the controller for
        calculations and reads only, and the answer to a move that passes is
        the invitation it always was."""
        _ready_for_goto(client)
        del asked[:]
        r = client.post(f"{API}/teach/goto", json={"pose": "home"})
        assert r.status_code == 400, r.text
        assert "confirm=true" in r.json()["detail"]["message"]
        assert "GetForwardKin" in asked
        assert [name for name in asked if not name.startswith("Get")] == []
        assert "fws_goto.lua" not in fake.files

    def test_the_move_is_a_checked_one_line_program(self, client, fake):
        _ready_for_goto(client)
        r = client.post(f"{API}/teach/goto",
                        json={"pose": "home", "speed": 5, "confirm": True})
        assert r.status_code == 200, r.text
        assert r.json()["loaded_program"] == "fws_goto.lua"
        src = fake.files["fws_goto.lua"].decode()
        assert src.count("MoveJ(") == 1 and ", 5, 100, 100," in src
        names = [c[0] for c in fake.calls]
        assert names.index("ProgramLoad") < names.index("ProgramRun")
        actions = [e["action"]
                   for e in client.get(f"{API}/events").json()["events"]]
        assert "teach.goto" in actions

    def test_return_home_uses_the_home_pose(self, client, fake):
        _ready_for_goto(client)
        r = client.post(f"{API}/teach/return-home", json={"confirm": True})
        assert r.status_code == 200 and r.json()["pose"] == "home"

    def test_return_home_without_a_home_pose(self, client):
        r = client.post(f"{API}/teach/return-home", json={"confirm": True})
        assert r.status_code == 409 and "no home pose" in r.json()["detail"]


# ------------------------------------------------- a number in a step
#: One step for each field that holds a number, with "__n__" where the
#: number goes. The first two take any number, the rest a whole one.
NUMBERED = {
    "speed": {"kind": "move", "pose": "a", "speed": "__n__"},
    "blend": {"kind": "move", "pose": "a", "blend": "__n__"},
    "ms": {"kind": "wait", "ms": "__n__"},
    "index": {"kind": "output", "index": "__n__", "value": 1},
    "value": {"kind": "output", "index": 1, "value": "__n__"},
    "timeout_ms": {"kind": "wait_input", "index": 1, "value": 1,
                   "timeout_ms": "__n__"},
    "count": {"kind": "repeat", "count": "__n__"},
    "counter": {"kind": "counter", "name": "parts", "value": "__n__"},
}
WHOLE = [f for f in NUMBERED if f not in ("speed", "blend")]


def _steps(field, number):
    """The steps of a sequence with `number` in that field."""
    step = {k: (number if v == "__n__" else v)
            for k, v in NUMBERED[field].items()}
    return [step, {"kind": "end"}] if step["kind"] == "repeat" else [step]


def _key(field):
    return "value" if field == "counter" else field


class TestANumberInAStep:
    """A step is free-form data, so no model reads its numbers: the check of
    the steps does. What it cannot read as the number the field needs, it
    refuses with the step and the field named. It used to hand them to
    int() and float(), which answered a fraction by cutting it and the rest
    with an error nobody caught: the route said 500."""

    @pytest.mark.parametrize("number", [
        math.nan, math.inf, -math.inf, "nan", "inf", "-Infinity"])
    @pytest.mark.parametrize("field", NUMBERED)
    def test_one_that_is_not_finite_is_refused(self, field, number):
        with pytest.raises(SequenceError,
                           match=rf"^step 1: {_key(field)} must be a "):
            sequences.validate_steps(_steps(field, number))

    @pytest.mark.parametrize("number", ["abc", "", [1], {"a": 1}])
    @pytest.mark.parametrize("field", NUMBERED)
    def test_what_is_no_number_is_refused(self, field, number):
        with pytest.raises(SequenceError,
                           match=rf"^step 1: {_key(field)} must be a "):
            sequences.validate_steps(_steps(field, number))

    @pytest.mark.parametrize("field", WHOLE)
    def test_nothing_where_a_whole_number_belongs_is_refused(self, field):
        with pytest.raises(SequenceError,
                           match=rf"^step 1: {_key(field)} must be a whole "
                                 rf"number, not null$"):
            sequences.validate_steps(_steps(field, None))

    @pytest.mark.parametrize("field", ["speed", "blend"])
    def test_nothing_for_a_speed_or_a_blend_is_none_of_its_own(self, field):
        (step,) = sequences.validate_steps(_steps(field, None))
        assert field not in step

    @pytest.mark.parametrize("field", ["speed", "blend"])
    def test_true_is_no_speed_and_no_blend(self, field):
        with pytest.raises(SequenceError,
                           match=rf"^step 1: {field} must be a number, "
                                 rf"not true$"):
            sequences.validate_steps(_steps(field, True))

    @pytest.mark.parametrize("number", [1.5, 0.9, -0.5, "1.5", 0.25])
    @pytest.mark.parametrize("field", WHOLE)
    def test_a_fraction_is_not_cut_to_a_whole_number(self, field, number):
        with pytest.raises(SequenceError,
                           match=rf"^step 1: {_key(field)} must be a whole "
                                 rf"number, not "):
            sequences.validate_steps(_steps(field, number))

    @pytest.mark.parametrize("written", [1, 1.0, "1", " 1 ", True])
    @pytest.mark.parametrize("field", WHOLE)
    def test_a_whole_number_is_read_however_it_is_written(self, field,
                                                          written):
        step = sequences.validate_steps(_steps(field, written))[0]
        assert step[_key(field)] == 1 and type(step[_key(field)]) is int

    @pytest.mark.parametrize("written", [12.5, "12.5", 12])
    @pytest.mark.parametrize("field", ["speed", "blend"])
    def test_a_speed_and_a_blend_take_a_fraction(self, field, written):
        (step,) = sequences.validate_steps(_steps(field, written))
        assert step[field] == float(written)

    def test_a_counter_holds_what_lua_counts_in_ones(self):
        top = sequences.COUNTER_TOP
        assert top == 2 ** 53
        for value in (top, -top):
            (step,) = sequences.validate_steps(_steps("counter", value))
            assert step["value"] == value
        for value in (top + 1, -top - 1, 10 ** 400, "9" * 5000):
            with pytest.raises(SequenceError, match=r"^step 1: value must "):
                sequences.validate_steps(_steps("counter", value))

    @pytest.mark.parametrize("field", NUMBERED)
    def test_a_whole_number_too_large_for_a_double_is_refused(self, field):
        with pytest.raises(SequenceError, match=r"^step 1: "):
            sequences.validate_steps(_steps(field, 10 ** 400))

    def test_the_step_is_named_by_its_place(self):
        steps = [{"kind": "pause"}, {"kind": "wait", "ms": math.nan}]
        with pytest.raises(SequenceError,
                           match=r"^step 2: ms must be a whole number, "
                                 r"not nan$"):
            sequences.validate_steps(steps)

    def test_a_long_value_is_shown_cut(self):
        with pytest.raises(SequenceError) as e:
            sequences.validate_steps(_steps("ms", "x" * 500))
        assert len(str(e.value)) < 120

    # ---- through the route. Named in tests/test_numbers_from_outside.py.
    @pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity",
                                       "1e999", '"nan"', '"inf"', "1.5e400"])
    @pytest.mark.parametrize("field", NUMBERED)
    def test_one_that_is_not_finite_is_refused_by_the_route(
            self, client, field, token):
        body = json.dumps({"steps": _steps(field, "__n__")}).replace(
            '"__n__"', token)
        r = client.put(f"{API}/sequences/cycle", content=body,
                       headers={"content-type": "application/json"})
        assert r.status_code == 422, r.text
        assert r.json()["detail"].startswith(
            f"step 1: {_key(field)} must be a "), r.text
        assert client.get(f"{API}/sequences/cycle").status_code == 404

    @pytest.mark.parametrize("field", NUMBERED)
    def test_a_whole_number_of_401_digits_is_refused_by_the_route(
            self, client, field):
        body = json.dumps({"steps": _steps(field, "__n__")}).replace(
            '"__n__"', "1" + "0" * 400)
        r = client.put(f"{API}/sequences/cycle", content=body,
                       headers={"content-type": "application/json"})
        assert r.status_code == 422, r.text
        assert r.json()["detail"].startswith("step 1: "), r.text
        assert client.get(f"{API}/sequences/cycle").status_code == 404

    @pytest.mark.parametrize("token", ["null", '"abc"', "[1]", "1.5"])
    @pytest.mark.parametrize("field", WHOLE)
    def test_what_is_no_whole_number_is_refused_by_the_route(
            self, client, field, token):
        body = json.dumps({"steps": _steps(field, "__n__")}).replace(
            '"__n__"', token)
        r = client.put(f"{API}/sequences/cycle", content=body,
                       headers={"content-type": "application/json"})
        assert r.status_code == 422, r.text
        assert client.get(f"{API}/sequences/cycle").status_code == 404

    def test_the_route_stores_the_steps_without_it(self, client):
        steps = [s for f in NUMBERED for s in _steps(f, 1)]
        r = client.put(f"{API}/sequences/cycle", json={"steps": steps})
        assert r.status_code == 200, r.text
        assert len(client.get(f"{API}/sequences/cycle").json()["steps"]) == 9


# ------------------------------------------------- names on the signal map
def _sig(name, kind, index, **kw):
    return Signal(name=name, kind=kind, index=index, **kw)


def _lease_headers(client):
    tok = client.post(f"{API}/control", json={
        "client_id": "t", "domains": ["motion", "config", "program"],
    }).json()["token"]
    return {"X-FWS-Control-Token": tok}


class TestSignalNames:
    def test_a_hazard_no_stop_makes_safe_is_reported(self, tmp_path):
        store = SignalStore(tmp_path / "io.json")
        store.replace([
            _sig("spray_valve", "do", 3, writable=True, hazard=True),
            _sig("sander", "tool_do", 0, writable=True, hazard=True),
            _sig("clamp", "do", 5, writable=True, hazard=True, safe_value=0),
            _sig("lamp", "do", 6, writable=True),
        ])
        assert {g["name"] for g in store.stop_gaps(())} == {
            "spray_valve", "sander"}
        listed = (config_mod.SafeOutput(kind="digital", index=3,
                                        safe_value=0),
                  config_mod.SafeOutput(kind="tool_digital", index=0,
                                        safe_value=0))
        assert store.stop_gaps(listed) == []

    def test_two_safe_values_that_disagree_are_reported(self, tmp_path):
        store = SignalStore(tmp_path / "io.json")
        store.replace([_sig("clamp", "do", 5, writable=True, hazard=True,
                            safe_value=0)])
        listed = (config_mod.SafeOutput(kind="digital", index=5,
                                        safe_value=1),)
        gaps = store.stop_gaps(listed)
        assert gaps[0]["name"] == "clamp" and "wire" in gaps[0]["problem"]

    def test_the_map_answers_with_its_stop_gaps(self, client):
        h = _lease_headers(client)
        r = client.put(f"{API}/io/signals", headers=h, json={
            "signals": [{"name": "spray_valve", "kind": "do", "index": 3,
                         "writable": True, "hazard": True}],
            "reason": "opens the paint gun", "confirm": True})
        assert r.status_code == 200, r.text
        assert r.json()["stop_gaps"][0]["name"] == "spray_valve"
        assert client.get(f"{API}/io/signals").json()["stop_gaps"][0][
            "kind"] == "do"

    def test_a_generated_program_carries_the_signal_names(self, client):
        h = _lease_headers(client)
        client.put(f"{API}/io/signals", headers=h, json={
            "signals": [{"name": "spray_valve", "kind": "do", "index": 3,
                         "writable": True}],
            "reason": "paint gun", "confirm": True})
        assert client.post(f"{API}/poses/p1/capture", headers=h,
                           json={}).status_code == 201
        r = client.put(f"{API}/sequences/cycle", headers=h, json={"steps": [
            {"kind": "move", "pose": "p1", "speed": 10},
            {"kind": "output", "target": "box", "index": 3, "value": 1}]})
        assert r.status_code in (200, 201), r.text
        r = client.post(f"{API}/sequences/cycle/program", headers=h, json={})
        assert r.status_code == 200, r.text
        assert "spray_valve" in r.json()["source"]


