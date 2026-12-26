"""Hand-guided paths: the controller records, the gateway keeps a copy, and
a replay is checked before it runs.

Everything runs against the simulated controller. Nothing here moves a robot.
"""
from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import pathrecord as pr
from fws.global_speed import GlobalSpeed
from fws.testing import FakeController

API = "/api/v1"
REC = f"{API}/handguide/recordings"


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
        app_mod.control._leases.clear()
        deadline = time.time() + 3
        while time.time() < deadline and not c.get(
                f"{API}/state").json().get("joints"):
            time.sleep(0.05)
        yield c
        app_mod.control._leases.clear()


def _lease(c):
    tok = c.post(f"{API}/control", json={
        "client_id": "alex", "domains": ["motion", "config", "program"],
    }).json()["token"]
    return {"X-FWS-Control-Token": tok}


def _mode(c, h, mode):
    r = c.put(f"{API}/robot/mode", headers=h,
              json={"mode": mode, "confirm": True})
    assert r.status_code == 200, r.text
    if mode == "auto":
        # A replay is refused until the global speed is known.
        r = c.put(f"{API}/robot/speed", headers=h, json={"percent": 100})
        assert r.status_code == 200, r.text


def _speed(c, h, percent=100):
    r = c.put(f"{API}/robot/speed", headers=h, json={"percent": percent})
    assert r.status_code == 200, r.text


def _guide(c, h):
    _mode(c, h, "manual")
    r = c.post(f"{API}/handguide/enter", headers=h, json={"confirm": True})
    assert r.status_code == 200, r.text


def _names(fake, method):
    return [tuple(c[1]) for c in fake.calls if c[0] == method]


def _wait(pred, timeout=4.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.05)
    return False


def _record(c, fake, h, name="demo", move=True):
    """Guide, record, move the simulated joints, stop, leave."""
    _guide(c, h)
    r = c.post(REC, headers=h, json={"name": name})
    assert r.status_code == 201, r.text
    if move:
        start = list(fake.state.joints)
        for k in range(1, 6):
            fake.state.joints = [start[0] + 2.0 * k, *start[1:]]
            time.sleep(0.15)
    r = c.post(f"{REC}/finish")
    assert r.status_code == 200, r.text
    assert c.post(f"{API}/handguide/exit").status_code == 200
    return r.json()["saved"]


class TestRecording:
    def test_it_needs_a_hand_guide_session(self, client, fake):
        h = _lease(client)
        r = client.post(REC, headers=h, json={"name": "demo"})
        assert r.status_code == 409
        assert "hand-guide" in r.json()["detail"]
        assert _names(fake, "SetTPDStart") == []

    def test_only_the_client_that_is_guiding_may_record(self, client, fake):
        h = _lease(client)
        _guide(client, h)
        r = client.post(REC, json={"name": "demo"})        # no token
        assert r.status_code in (423, 428)
        assert _names(fake, "SetTPDStart") == []

    def test_the_controller_records_and_the_gateway_keeps_a_copy(
            self, client, fake):
        h = _lease(client)
        saved = _record(client, fake, h)
        assert _names(fake, "SetTPDParam") == [(1, "demo", 4, 0, 0)]
        assert _names(fake, "SetTPDStart") == [(1, "demo", 4, 0, 0)]
        assert _names(fake, "SetWebTPDStop") == [()]
        assert saved["ok"] and saved["samples"] >= 3
        assert saved["start_pose_saved"] is True

        one = client.get(f"{REC}/demo").json()
        assert one["samples"][0][1:] == pytest.approx(one["start_joints"])
        assert one["end_joints"][0] - one["start_joints"][0] == \
            pytest.approx(10.0, abs=0.01)
        assert client.get(f"{API}/poses/demo_start").status_code == 200
        items = client.get(REC).json()["items"]
        assert [i["name"] for i in items] == ["demo"]
        assert isinstance(items[0]["samples"], int)

    def test_a_bad_name_never_reaches_the_controller(self, client, fake):
        h = _lease(client)
        _guide(client, h)
        r = client.post(REC, headers=h, json={"name": 'x"); os.exit('})
        assert r.status_code == 422
        assert _names(fake, "SetTPDStart") == []

    def test_nor_does_a_name_that_ends_in_a_line_break(self, client, fake):
        """`$` in the name check also matched before a line break at the
        end, so the controller was asked to record under `demo` and a line
        break (the simulator, 23 Dec 2026)."""
        h = _lease(client)
        _guide(client, h)
        r = client.post(REC, headers=h, json={"name": "demo\n"})
        assert r.status_code == 422
        assert _names(fake, "SetTPDParam") == []
        assert _names(fake, "SetTPDStart") == []

    def test_an_existing_path_is_not_recorded_over_by_accident(
            self, client, fake):
        h = _lease(client)
        _record(client, fake, h, move=False)
        _guide(client, h)
        assert client.post(REC, headers=h,
                           json={"name": "demo"}).status_code == 409
        assert client.post(REC, headers=h, json={
            "name": "demo", "overwrite": True}).status_code == 201

    def test_stopping_is_never_gated(self, client, fake):
        h = _lease(client)
        _guide(client, h)
        assert client.post(REC, headers=h,
                           json={"name": "demo"}).status_code == 201
        r = client.post(f"{REC}/finish")            # no token
        assert r.status_code == 200
        assert r.json()["saved"]["name"] == "demo"
        assert client.post(f"{REC}/finish").json()["saved"] is None

    def test_it_ends_when_hand_guiding_ends(self, client, fake):
        h = _lease(client)
        _guide(client, h)
        client.post(REC, headers=h, json={"name": "demo"})
        assert client.post(f"{API}/handguide/exit").status_code == 200
        assert _wait(lambda: client.get(REC).json()["recording"] is None)
        assert _names(fake, "SetWebTPDStop") == [()]
        assert client.get(REC).json()["last"]["stopped_because"] == \
            "hand-guiding ended"

    def test_a_stop_ends_it(self, client, fake):
        h = _lease(client)
        _guide(client, h)
        client.post(REC, headers=h, json={"name": "demo"})
        assert client.post(f"{API}/motion/stop").status_code == 200
        assert client.get(REC).json()["recording"] is None
        assert _names(fake, "SetWebTPDStop") == [()]

    def test_delete_forgets_it_everywhere(self, client, fake):
        h = _lease(client)
        _record(client, fake, h, move=False)
        r = client.delete(f"{REC}/demo", headers=h)
        assert r.status_code == 200, r.text
        assert _names(fake, "SetTPDDelete") == [("demo",)]
        assert client.get(f"{REC}/demo").status_code == 404
        assert client.get(f"{API}/poses/demo_start").status_code == 404


class TestARecordingStoredUnderANameNoLongerTaken:
    """A name was taken with a line break at its end, and a script that
    reads its names from a file line by line sends exactly that. Such a
    recording must not be left where nobody can look at it or remove it."""

    @pytest.fixture
    def stored(self, client, tmp_path):
        folder = tmp_path / "handguide_paths"
        folder.mkdir(exist_ok=True)
        (folder / "demo\n.json").write_text(json.dumps({
            "name": "demo\n", "recorded_at": 1.0, "duration_s": 2.0,
            "period_ms": 4, "tool": 1, "wobj": 0, "ok": True,
            "samples": [[0.0, 10, -80, 90, -100, -90, 0]]}))
        return folder / "demo\n.json"

    def test_it_is_listed_and_can_be_read(self, client, stored):
        names = [r["name"] for r in client.get(REC).json()["items"]]
        assert names == ["demo\n"]
        r = client.get(f"{REC}/demo%0A")
        assert r.status_code == 200, r.text
        assert r.json()["name"] == "demo\n"

    def test_it_can_be_deleted_on_the_gateway_and_the_controller(
            self, client, fake, stored):
        h = _lease(client)
        r = client.delete(f"{REC}/demo%0A", headers=h)
        assert r.status_code == 200, r.text
        assert not stored.exists()
        assert _names(fake, "SetTPDDelete") == [("demo\n",)]

    def test_it_is_not_replayed(self, client, fake, stored):
        """The name stands inside quotes in the replay program, and a line
        break there is no program."""
        h = _lease(client)
        r = client.put(f"{API}/workflow/policy", headers=h,
                       json={"goto_enabled": True, "by": "a test",
                             "reason": "supervised test", "confirm": True})
        assert r.status_code == 200, r.text
        _mode(client, h, "auto")
        r = client.post(f"{REC}/demo%0A/replay", headers=h,
                        json={"confirm": True})
        assert r.status_code == 422, r.text
        assert "invalid path name" in r.json()["detail"]
        assert not any(c[0] in ("FileUpload", "ProgramLoad", "ProgramRun",
                                "LoadTPD", "MoveTPD") for c in fake.calls)

    def test_a_name_that_is_not_stored_is_answered_as_before(self, client,
                                                             stored):
        assert client.get(f"{REC}/x%0A").status_code == 422
        assert client.get(f"{REC}/..%2Fpolicy").status_code in (404, 422)
        assert client.get(f"{REC}/nothing").status_code == 404


class TestReplay:
    def _allow(self, c, h):
        r = c.put(f"{API}/workflow/policy", headers=h,
                  json={"goto_enabled": True, "by": "alex",
                        "reason": "supervised test", "confirm": True})
        assert r.status_code == 200, r.text

    def _replay(self, c, h, **body):
        return c.post(f"{REC}/demo/replay", headers=h,
                      json={"confirm": True, **body})

    def test_it_is_off_until_moves_from_here_are_allowed(self, client, fake):
        h = _lease(client)
        _record(client, fake, h)
        r = self._replay(client, h)
        assert r.status_code == 403
        assert _names(fake, "ProgramRun") == []

    def test_it_refuses_away_from_the_start(self, client, fake):
        h = _lease(client)
        _record(client, fake, h)
        self._allow(client, h)
        _mode(client, h, "auto")
        time.sleep(0.3)
        r = self._replay(client, h)
        assert r.status_code == 409, r.text
        d = r.json()["detail"]
        assert d["code"] == "not_at_start" and d["start_pose"] == "demo_start"
        assert d["error_deg"] == pytest.approx(10.0, abs=0.05)
        assert _names(fake, "ProgramRun") == []

    def test_it_runs_from_the_start_after_a_confirmation(self, client, fake):
        h = _lease(client)
        saved = _record(client, fake, h)
        self._allow(client, h)
        _mode(client, h, "auto")
        fake.state.joints = list(saved["start_joints"])
        time.sleep(0.3)
        r = client.post(f"{REC}/demo/replay", headers=h, json={})
        assert r.status_code == 400
        assert "confirm=true" in r.json()["detail"]["message"]
        assert _names(fake, "ProgramRun") == []

        r = self._replay(client, h, speed=20)
        assert r.status_code == 200, r.text
        assert r.json()["fault_watch_s"] == pr.FAULT_WATCH_S
        assert r.json()["loaded_program"] == "fws_replay.lua"
        assert _names(fake, "ProgramLoad") == [("/fruser/fws_replay.lua",)]
        assert _names(fake, "ProgramRun") == [()]

    def test_a_notice_on_the_start_of_a_program_does_not_hold_it(
            self, client, fake):
        """A replay loads a program of its own and starts that. A notice
        that a client left on the program that was loaded before is about
        that program's start, and stands for when it is loaded again
        (docs/motion.md, "A notice on the start")."""
        h = _lease(client)
        saved = _record(client, fake, h)
        self._allow(client, h)
        _mode(client, h, "auto")
        fake.state.loaded_program = "/fruser/job.lua"
        r = client.put(f"{API}/programs/job.lua/start-notice", headers=h,
                       json={"text": "not yet"})
        assert r.status_code == 200, r.text
        assert client.get(f"{API}/execution").json()[
            "start_notice"]["text"] == "not yet"
        fake.state.joints = list(saved["start_joints"])
        time.sleep(0.3)
        r = self._replay(client, h, speed=20)
        assert r.status_code == 200, r.text
        assert _names(fake, "ProgramRun") == [()]
        got = client.get(f"{API}/programs/job.lua/start-notice").json()
        assert got["start_notice"]["text"] == "not yet"

    def test_it_refuses_in_manual_mode_and_while_guiding(self, client, fake):
        h = _lease(client)
        saved = _record(client, fake, h)
        self._allow(client, h)
        fake.state.joints = list(saved["start_joints"])
        time.sleep(0.3)
        r = self._replay(client, h)                 # still manual
        assert r.status_code == 409 and "AUTO" in r.json()["detail"]
        _guide(client, h)
        r = self._replay(client, h)
        assert r.status_code == 409 and "hand-guide" in r.json()["detail"]
        assert _names(fake, "ProgramRun") == []

    def test_a_sample_outside_the_joint_limits_blocks_it(self, client, fake):
        h = _lease(client)
        saved = _record(client, fake, h)
        self._allow(client, h)
        _mode(client, h, "auto")
        rec = app_mod.path_store.get("demo")
        rec["samples"][2][1] = 9999.0
        app_mod.path_store.save(rec)
        fake.state.joints = list(saved["start_joints"])
        time.sleep(0.3)
        r = self._replay(client, h)
        assert r.status_code == 409 and "J1" in r.json()["detail"]
        assert _names(fake, "ProgramRun") == []


class TestAReplayThatFaults:
    """On the FR20 (2026-12-12) every Play was seen running and faulted
    1/12 "The contents of the tpd file are inconsistent" within a second.
    The gateway answered "moving" four times for an arm that never moved,
    twice at 100%."""

    def _ready(self, c, fake, h):
        saved = _record(c, fake, h)
        r = c.put(f"{API}/workflow/policy", headers=h,
                  json={"goto_enabled": True, "by": "alex",
                        "reason": "supervised test", "confirm": True})
        assert r.status_code == 200, r.text
        _mode(c, h, "auto")
        fake.state.joints = list(saved["start_joints"])
        time.sleep(0.3)
        return saved

    def _replay(self, c, h, **body):
        return c.post(f"{REC}/demo/replay", headers=h,
                      json={"confirm": True, **body})

    def test_a_fault_right_after_the_start_is_not_moving(self, client, fake):
        h = _lease(client)
        self._ready(client, fake, h)
        fake.program_run_faults = (1, 12)
        r = self._replay(client, h)
        assert r.status_code == 502, r.text
        d = r.json()["detail"]
        assert d["code"] == "replay_faulted"
        assert d["fault"]["code"] == "1/12"
        assert "start point deviation" in d["message"]
        assert app_mod.audit.recent(5, "handguide.replay.faulted")

    def test_a_first_replay_is_slow(self, client, fake):
        h = _lease(client)
        self._ready(client, fake, h)
        r = self._replay(client, h, speed=100)
        assert r.status_code == 409, r.text
        d = r.json()["detail"]
        assert d["code"] == "unproven_speed"
        assert d["max_speed"] == pr.UNPROVEN_MAX_PCT
        assert _names(fake, "ProgramRun") == []

    def test_a_faulted_replay_proves_nothing(self, client, fake):
        h = _lease(client)
        self._ready(client, fake, h)
        fake.program_run_faults = (1, 12)
        assert self._replay(client, h).status_code == 502
        assert not app_mod.path_store.get("demo").get("replayed")

    def test_a_completed_replay_opens_full_speed(self, client, fake):
        h = _lease(client)
        saved = self._ready(client, fake, h)
        assert self._replay(client, h).status_code == 200
        fake.state.joints = list(saved["end_joints"])    # the arm arrives
        time.sleep(0.3)
        fake.state.program_state = 1                     # the program ends
        assert _wait(lambda: app_mod.path_store.get("demo").get("replayed"))
        fake.state.joints = list(saved["start_joints"])
        time.sleep(0.3)
        r = self._replay(client, h, speed=100)
        assert r.status_code == 200, r.text

    def test_a_replay_that_ends_somewhere_else_proves_nothing(
            self, client, fake):
        h = _lease(client)
        self._ready(client, fake, h)
        assert self._replay(client, h).status_code == 200
        fake.state.program_state = 1         # ended; the arm never moved
        assert _wait(lambda: app_mod.audit.recent(
            5, "handguide.replay.ended"))
        assert not app_mod.path_store.get("demo").get("replayed")

    def test_a_running_replay_is_listed_until_it_ends(self, client, fake):
        h = _lease(client)
        self._ready(client, fake, h)
        r = client.post(f"{REC}/demo/replay", headers=h, json={})
        d = r.json()["detail"]
        assert r.status_code == 400 and d["no_remote_stop"] is True
        assert "E-stop or the pendant" in d["message"]
        assert "global speed" in d["message"]
        assert self._replay(client, h).status_code == 200
        now = client.get(REC).json()["replaying"]
        assert now["name"] == "demo" and now["stop_asked"] is False
        r = self._replay(client, h)
        assert r.status_code == 409 and "being replayed" in r.json()["detail"]
        fake.state.program_state = 1
        assert _wait(lambda: client.get(REC).json()["replaying"] is None)

    def test_a_stop_that_ended_nothing_leaves_it_listed(self, client, fake):
        """MEASURED on the FR20: stops timed out and the replay ran on."""
        h = _lease(client)
        self._ready(client, fake, h)
        assert self._replay(client, h).status_code == 200
        app_mod.path_recorder.stop("a stop was issued")   # reached nothing
        time.sleep(1.5)
        now = client.get(REC).json()["replaying"]
        assert now and now["stop_asked"] is True

    def test_a_stop_proves_nothing(self, client, fake):
        h = _lease(client)
        saved = self._ready(client, fake, h)
        assert self._replay(client, h).status_code == 200
        fake.state.joints = list(saved["end_joints"])
        assert client.post(f"{API}/motion/stop").status_code == 200
        time.sleep(1.5)
        assert not app_mod.path_store.get("demo").get("replayed")


class TestARecordingTheControllerFaultedOn:
    """7/7 "The tpd file creation failed" was raised on the FR20 around
    recordings whose calls had all answered 0."""

    def test_a_fault_at_the_start_is_not_a_recording(self, client, fake):
        h = _lease(client)
        _guide(client, h)
        fake.tpd_start_faults = (7, 7)
        r = client.post(REC, headers=h, json={"name": "demo"})
        assert r.status_code == 502, r.text
        assert "7/7" in r.json()["detail"]
        assert not app_mod.path_recorder.active

    def test_a_fault_at_the_finish_marks_it_bad(self, client, fake):
        h = _lease(client)
        _guide(client, h)
        assert client.post(REC, headers=h,
                           json={"name": "demo"}).status_code == 201
        time.sleep(0.3)
        fake.tpd_stop_faults = (3, 6)
        r = client.post(f"{REC}/finish")
        assert r.status_code == 502, r.text
        rec = app_mod.path_store.get("demo")
        assert rec["controller_fault"] == [3, 6]

    def test_a_bad_recording_is_not_replayed(self, client, fake):
        h = _lease(client)
        _guide(client, h)
        assert client.post(REC, headers=h,
                           json={"name": "demo"}).status_code == 201
        time.sleep(0.3)
        fake.tpd_stop_faults = (3, 6)
        client.post(f"{REC}/finish")
        fake.clear_fault()
        client.post(f"{API}/handguide/exit")
        r = client.put(f"{API}/workflow/policy", headers=h,
                       json={"goto_enabled": True, "by": "alex",
                             "reason": "supervised test", "confirm": True})
        assert r.status_code == 200, r.text
        r = client.post(f"{REC}/demo/replay", headers=h,
                        json={"confirm": True})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "bad_recording"
        assert _names(fake, "ProgramRun") == []


class TestTheStartIsTheControllersFirstPoint:
    """Measured on the FR20 (2026-12-12): the arm stood exactly on the
    gateway's first sample and MoveTPD refused with 1/12, because the
    recording's own first point was 15.6 mm away."""

    def test_the_saved_start_is_what_the_controller_recorded(
            self, client, fake):
        h = _lease(client)
        fake.tpd_start_shift_deg = 1.5
        first = list(fake.state.joints)
        saved = _record(client, fake, h)
        assert saved["start_source"] == "controller"
        assert saved["start_joints"][0] == pytest.approx(first[0] - 1.5,
                                                         abs=0.05)
        assert saved["start_moved_mm"] > 1.0
        pose = app_mod.poses.get("demo_start")
        assert pose.joints[0] == pytest.approx(first[0] - 1.5, abs=0.05)

    def test_standing_on_the_gateways_first_sample_is_not_at_start(
            self, client, fake):
        h = _lease(client)
        fake.tpd_start_shift_deg = 1.5
        first = list(fake.state.joints)
        _record(client, fake, h)
        fake.state.joints = first
        time.sleep(0.3)
        now = client.get(f"{REC}/demo").json()["now"]
        assert now["at_start"] is False
        assert now["error_deg"] == pytest.approx(1.5, abs=0.05)

    def test_a_controller_that_cannot_say_keeps_the_sample_and_says_so(
            self, client, fake):
        h = _lease(client)
        _guide(client, h)
        assert client.post(REC, headers=h,
                           json={"name": "demo"}).status_code == 201
        time.sleep(0.3)
        fake.tpd_starts.clear()
        saved = client.post(f"{REC}/finish").json()["saved"]
        assert saved["start_source"] == "gateway sample"
        assert "GetTPDStartPose" in saved["start_unknown_because"]

    def test_an_older_recording_is_corrected_at_its_next_replay(
            self, client, fake):
        h = _lease(client)
        fake.tpd_start_shift_deg = 1.5
        first = list(fake.state.joints)
        _record(client, fake, h)
        rec = app_mod.path_store.get("demo")
        for k in ("start_source", "start_moved_mm"):
            rec.pop(k, None)
        rec["start_joints"] = rec["samples"][0][1:]
        app_mod.path_store.save(rec)
        r = client.put(f"{API}/workflow/policy", headers=h,
                       json={"goto_enabled": True, "by": "alex",
                             "reason": "supervised test", "confirm": True})
        assert r.status_code == 200, r.text
        _mode(client, h, "auto")
        fake.state.joints = first
        time.sleep(0.3)
        r = client.post(f"{REC}/demo/replay", headers=h,
                        json={"confirm": True})
        assert r.status_code == 409, r.text
        d = r.json()["detail"]
        assert d["code"] == "not_at_start" and d["start_corrected"] is True
        assert _names(fake, "ProgramRun") == []
        assert app_mod.path_store.get("demo")["start_source"] == "controller"


class TestTheGlobalSpeedIsPartOfAReplay:
    """MEASURED on the FR20 (2026-12-14): 25% on the card times a global
    speed of 5% made a 20.8 s path take 22 min 40 s."""

    def _ready(self, c, fake, h):
        saved = _record(c, fake, h)
        r = c.put(f"{API}/workflow/policy", headers=h,
                  json={"goto_enabled": True, "by": "alex",
                        "reason": "supervised test", "confirm": True})
        assert r.status_code == 200, r.text
        r = c.put(f"{API}/robot/mode", headers=h,
                  json={"mode": "auto", "confirm": True})
        assert r.status_code == 200, r.text
        fake.state.joints = list(saved["start_joints"])
        time.sleep(0.3)

    def test_it_is_unknown_until_set_from_here(self, client, fake):
        assert client.get(f"{API}/robot/speed").json()["known"] is False
        h = _lease(client)
        _speed(client, h, 40)
        got = client.get(f"{API}/robot/speed").json()
        assert got["percent"] == 40 and got["known"] and got["age_s"] < 5

    def test_a_replay_is_refused_while_it_is_unknown(self, client, fake):
        h = _lease(client)
        self._ready(client, fake, h)
        r = client.post(f"{REC}/demo/replay", headers=h,
                        json={"confirm": True})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "global_speed_unknown"
        assert _names(fake, "ProgramRun") == []

    def _the_controller_restarts(self, fake):
        """Every status connection ends, and the gateway's reader has made
        a new one that carries fresh status."""
        before = app_mod.telemetry.links
        assert fake.drop_status_clients() >= 1
        assert _wait(lambda: app_mod.telemetry.links > before
                     and app_mod.telemetry.snapshot()["fresh"], timeout=8.0)

    def test_a_replay_is_refused_after_the_controller_may_have_restarted(
            self, client, fake):
        """The gateway set 100 and then lost sight of the controller: what
        the controller's global speed is now, nobody has said."""
        h = _lease(client)
        self._ready(client, fake, h)
        _speed(client, h, 100)
        self._the_controller_restarts(fake)
        fake.state.joints = list(
            app_mod.path_store.get("demo")["start_joints"])
        time.sleep(0.3)
        sent = len(_names(fake, "SetSpeed"))
        r = client.post(f"{REC}/demo/replay", headers=h,
                        json={"confirm": True})
        assert r.status_code == 409, r.text
        d = r.json()["detail"]
        assert d["code"] == "global_speed_unknown"
        assert "status connection" in d["why"] and d["why"] in d["message"]
        assert d["last_set"]["percent"] == 100
        assert d["message"].endswith(
            "Set it first with PUT /api/v1/robot/speed.")
        # Nothing was started, and the old value was not sent again.
        assert _names(fake, "ProgramRun") == []
        assert len(_names(fake, "SetSpeed")) == sent

    def test_and_runs_once_the_speed_has_been_set_again(self, client, fake):
        h = _lease(client)
        self._ready(client, fake, h)
        _speed(client, h, 100)
        self._the_controller_restarts(fake)
        fake.state.joints = list(
            app_mod.path_store.get("demo")["start_joints"])
        time.sleep(0.3)
        _speed(client, h, 100)
        r = client.post(f"{REC}/demo/replay", headers=h,
                        json={"confirm": True})
        assert r.status_code == 200, r.text
        assert _names(fake, "ProgramRun") != []

    def test_the_question_says_that_the_pendant_can_have_changed_it(
            self, client, fake):
        """Over the 8083 frame the status carries no speed, so the gateway
        compared nothing: the question before a replay says where its
        number comes from and that it can be stale."""
        h = _lease(client)
        self._ready(client, fake, h)
        _speed(client, h, 100)
        r = client.post(f"{REC}/demo/replay", headers=h, json={})
        assert r.status_code == 400, r.text
        msg = r.json()["detail"]["message"]
        assert "That was last set from here to 100% (0 min ago; the " \
               "pendant can have changed it since), so the arm moves" in msg
        assert "status says the same" not in msg

    def test_the_confirmation_says_how_long_it_will_take(self, client, fake):
        h = _lease(client)
        self._ready(client, fake, h)
        _speed(client, h, 10)
        r = client.post(f"{REC}/demo/replay", headers=h, json={"speed": 25})
        d = r.json()["detail"]
        assert r.status_code == 400 and d["global_speed"] == 10
        dur = app_mod.path_store.get("demo")["duration_s"]
        assert d["expected_s"] == pytest.approx(dur * 4 * 10, rel=0.01)
        assert "2.5% of the recorded speed" in d["message"]

    def test_a_very_low_global_speed_is_refused(self, client, fake):
        h = _lease(client)
        self._ready(client, fake, h)
        _speed(client, h, 5)
        r = client.post(f"{REC}/demo/replay", headers=h,
                        json={"confirm": True})
        assert r.status_code == 409, r.text
        d = r.json()["detail"]
        assert d["code"] == "global_speed_too_low" and d["min_global_speed"] == 10
        assert _names(fake, "ProgramRun") == []

    def test_the_global_speed_is_sent_again_right_before_the_start(
            self, client, fake):
        h = _lease(client)
        self._ready(client, fake, h)
        _speed(client, h, 40)
        n = len(_names(fake, "SetSpeed"))
        r = client.post(f"{REC}/demo/replay", headers=h,
                        json={"confirm": True})
        assert r.status_code == 200, r.text
        names = [c[0] for c in fake.calls]
        assert _names(fake, "SetSpeed")[n:] == [(40,)]
        last_set = max(i for i, m in enumerate(names) if m == "SetSpeed")
        assert last_set < names.index("ProgramRun")


class TestAReplayWhenTheControllerSaysAnotherSpeed:
    """On robot software 3.9.8 the status carries the controller's own
    global speed in automatic mode. Set to 100 from here and changed to 30
    somewhere else: the replay is refused, and the gateway does not put 100
    back by itself. Whoever made it 30 may have meant it."""

    @pytest.fixture
    def cell(self, tmp_path, monkeypatch):
        monkeypatch.setattr(GlobalSpeed, "SETTLE_S", 0.3)
        with FakeController.for_release("v3.9.8") as fake:
            app_mod.create_app(config_mod.load(**{
                "robot.ip": fake.host,
                "robot.rpc_port": fake.rpc_port,
                "robot.telemetry_port": fake.stream_port,
                "robot.upload_port": fake.upload_port,
                "robot.download_port": fake.download_port,
                "robot.telemetry_source": "cnde",
                "robot.cnde_port": fake.cnde_port,
                "robot.cnde_period_ms": 20,
                "server.data_dir": str(tmp_path),
            }))
            with TestClient(app_mod.app) as c:
                app_mod.control._leases.clear()
                assert _wait(lambda: c.get(f"{API}/state").json().get(
                    "joints"))
                h = _lease(c)
                saved = _record(c, fake, h)
                r = c.put(f"{API}/workflow/policy", headers=h,
                          json={"goto_enabled": True, "by": "alex",
                                "reason": "supervised test",
                                "confirm": True})
                assert r.status_code == 200, r.text
                r = c.put(f"{API}/robot/mode", headers=h,
                          json={"mode": "auto", "confirm": True})
                assert r.status_code == 200, r.text
                fake.state.joints = list(saved["start_joints"])
                _speed(c, h, 100)
                assert self._compared(c, True)
                yield c, fake, h
                app_mod.control._leases.clear()

    @staticmethod
    def _compared(c, agrees):
        return _wait(lambda: (c.get(f"{API}/robot/speed").json()[
            "reported"] or {}).get("agrees") is agrees)

    def test_the_cell_is_the_case_this_is_about(self, cell):
        """Automatic mode, no program running, and the two agree: if that
        stops being so, the tests below prove nothing."""
        c, fake, _h = cell
        got = c.get(f"{API}/robot/speed").json()
        assert got["known"] is True and got["percent"] == 100
        assert got["reported"]["agrees"] is True
        assert fake.state.manual_mode is False

    def test_a_replay_runs_while_the_two_agree(self, cell):
        c, fake, h = cell
        r = c.post(f"{REC}/demo/replay", headers=h, json={"confirm": True})
        assert r.status_code == 200, r.text
        assert _names(fake, "ProgramRun") != []

    def test_the_question_before_it_says_that_the_status_agrees(self, cell):
        """Asked without confirm, the answer names the speed its numbers
        were worked out from. Here the controller's own status says that
        speed too, so the answer says so, and not that the pendant can
        have changed it."""
        c, fake, h = cell
        r = c.post(f"{REC}/demo/replay", headers=h, json={})
        assert r.status_code == 400, r.text
        msg = r.json()["detail"]["message"]
        assert "That was last set from here to 100% (0 min ago; the " \
               "controller's status says the same now), so the arm " \
               "moves" in msg
        assert "the pendant can have changed it" not in msg
        assert _names(fake, "ProgramRun") == []

    def test_it_is_refused_when_they_differ(self, cell):
        c, fake, h = cell
        fake.state.global_speed_pct = 30
        assert self._compared(c, False)
        sent = len(_names(fake, "SetSpeed"))
        r = c.post(f"{REC}/demo/replay", headers=h, json={"confirm": True})
        assert r.status_code == 409, r.text
        d = r.json()["detail"]
        assert d["code"] == "global_speed_unknown"
        assert "30%" in d["why"] and "100%" in d["why"]
        assert d["why"] in d["message"]
        assert d["last_set"]["percent"] == 100
        assert d["message"].endswith(
            "Set it first with PUT /api/v1/robot/speed.")
        # Nothing was started, and 100 was not sent again.
        assert _names(fake, "ProgramRun") == []
        assert len(_names(fake, "SetSpeed")) == sent
        assert fake.state.global_speed_pct == 30

    def test_and_runs_once_a_person_has_set_the_speed_again(self, cell):
        c, fake, h = cell
        fake.state.global_speed_pct = 30
        assert self._compared(c, False)
        _speed(c, h, 100)
        r = c.post(f"{REC}/demo/replay", headers=h, json={"confirm": True})
        assert r.status_code == 200, r.text
        assert _names(fake, "ProgramRun") != []


class TestProgram:
    def test_the_replay_program_names_only_the_path(self):
        src = pr.replay_source("demo", 25)
        assert 'LoadTPD("demo")' in src and 'MoveTPD("demo", 0, 25)' in src
        assert 'MoveTPD("demo", 1, 25)' in pr.replay_source("demo", 25, True)
        with pytest.raises(pr.PathError):
            pr.replay_source('a"b', 25)

    def test_the_name_stands_inside_quotes_so_it_has_no_line_break(self):
        """The writer checks the name itself: a line break inside the quotes
        is a program the controller cannot read."""
        with pytest.raises(pr.PathError):
            pr.replay_source("demo\n", 25)
        assert pr.replay_source("demo", 25).splitlines() == [
            "-- generated by FWS: replay hand-guided path demo",
            'LoadTPD("demo")', 'MoveTPD("demo", 0, 25)']


class TestToolInputsThatDoNotExist:
    """OBSERVED on the FR20: a read of tool input 3 answered error 75 in
    the second a 7/7 fault appeared. The vendor range is 0 to 1."""

    def test_an_index_past_the_flange_never_reaches_the_controller(
            self, client, fake):
        before = len(fake.calls)
        r = client.get(f"{API}/io/tool/digital/inputs/3")
        assert r.status_code == 422, r.text
        assert "was not asked" in r.json()["detail"]
        assert not [c for c in fake.calls[before:] if c[0] == "GetToolDI"]

    def test_the_two_real_inputs_still_read(self, client, fake):
        for i in (0, 1):
            assert client.get(
                f"{API}/io/tool/digital/inputs/{i}").status_code == 200
