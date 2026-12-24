"""Tool, frame and payload setup through the gateway, and the cell model.

The teaching tests drive the simulator the way a person drives the arm: put
the tool tip on a fixed pointer from several directions, capture each time.
Nothing here sends a motion command; the simulator's joints are placed
directly, which is the test's stand-in for someone jogging.
"""
from __future__ import annotations

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import setup_math as sm
from fws.cell import CellError, CellStore, arm_from_hardware
from fws.testing import kinematics

TOOL = [10.0, -20.0, 120.0]
PIN = [450.0, 120.0, 300.0]
SPREAD = ([0, 0, 0], [45, 15, 20], [-40, 35, -40], [20, -45, 60])
MOTION = {"StartJOG", "MoveJ", "MoveL", "MoveC", "ServoJ", "ProgramRun",
          "ResumeMotion", "ProgramResume"}


def _client(fake, tmp_path, **over):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        **over,
    }))
    return TestClient(app_mod.app)


@pytest.fixture
def client(fake, tmp_path):
    # The control lock is module state and outlives a test client; a lease
    # left by one test would lock the next one out.
    app_mod.control.break_lock("config")
    with _client(fake, tmp_path) as c:
        # What the gateway can read back depends on what the startup probe
        # found, and the probe runs on its own thread.
        deadline = time.monotonic() + 5.0
        while (app_mod.capabilities.probed_at is None
               and time.monotonic() < deadline):
            time.sleep(0.02)
        yield c
    app_mod.control.break_lock("config")


def _lease(c, client_id="engineer"):
    token = c.post("/api/v1/control", json={
        "client_id": client_id, "domains": ["config"]}).json()["token"]
    return {"X-FWS-Control-Token": token}


def _place(fake, flange):
    """Stand-in for jogging: put the simulated arm where its flange pose is
    `flange`, and wait for the status stream to show it. A hand jogging in
    joint space can change configuration, so when the current one has no
    joint set in range there, another configuration's is taken."""
    fr5 = kinematics.arm("fr5")
    seeds = [fake.state.joints, *fr5.solutions(list(flange))]
    for seed in seeds:
        try:
            joints = fr5.inverse(list(flange), seed)
            break
        except kinematics.OutsideJointRanges:
            continue
    else:
        raise AssertionError(f"no FR5 joint set in range reaches {flange}")
    with fake._lock:
        fake.state.joints = list(joints)
    time.sleep(0.25)


def _touch(fake, c, angles, tool=TOOL, pin=PIN):
    r = sm.rot_from_euler(*angles)
    _place(fake, [*sm.sub(pin, sm.mat_vec(r, tool)), *angles])
    out = c.get("/api/v1/setup/flange")
    assert out.status_code == 200, out.text
    return out.json()["flange"]


def _sent(fake, name):
    return [args for n, args in fake.calls if n == name]


class TestTheCellModelFile:
    def test_it_survives_a_restart_and_counts_its_writes(self, tmp_path):
        a = CellStore(tmp_path / "cell.json")
        a.put("tools", "gun", {"offset": [0, 0, 100, 0, 0, 0],
                               "method": "entered", "slot": 1})
        b = CellStore(tmp_path / "cell.json")
        assert b.get("tools", "gun")["offset"][2] == 100
        assert b.document()["revision"] == 1
        assert not list(tmp_path.glob(".cell-*.tmp"))

    def test_two_names_cannot_claim_one_controller_slot(self, tmp_path):
        s = CellStore(tmp_path / "cell.json")
        s.put("tools", "gun", {"offset": [0] * 6, "method": "entered",
                               "slot": 2})
        with pytest.raises(CellError, match="already used by 'gun'"):
            s.put("tools", "sander", {"offset": [0] * 6,
                                      "method": "entered", "slot": 2})

    def test_tool_0_and_frame_0_are_never_claimed(self, tmp_path):
        s = CellStore(tmp_path / "cell.json")
        for section in ("tools", "frames"):
            with pytest.raises(CellError, match="1-14"):
                s.put(section, "x", {"slot": 0})

    def test_a_corrupt_file_is_reported_and_never_overwritten(self, tmp_path):
        path = tmp_path / "cell.json"
        path.write_text("{not json")
        s = CellStore(path)
        assert s.load_error
        with pytest.raises(CellError, match="will not be overwritten"):
            s.put("tools", "gun", {"offset": [0] * 6, "method": "entered"})
        assert path.read_text() == "{not json"

    def test_sections_it_does_not_know_are_kept(self, tmp_path):
        """Another module, or a newer gateway, may own a key in this file."""
        path = tmp_path / "cell.json"
        path.write_text(json.dumps({"schema_version": 1,
                                    "cameras": {"overhead": {"ip": "x"}}}))
        s = CellStore(path)
        s.put("payloads", "sander", {"mass_kg": 2, "cog_mm": [0, 0, 80],
                                     "method": "entered"})
        assert json.loads(path.read_text())["cameras"]["overhead"]["ip"] == "x"

    def test_zones_and_io_are_read_from_their_own_files(self, tmp_path):
        """Each has its own store and owner; a reader still gets one
        document, and each part says which file it came from."""
        (tmp_path / "zones.json").write_text(json.dumps({
            "version": 1, "zones": [{"name": "table", "shape": "box"}]}))
        (tmp_path / "io.json").write_text(json.dumps({
            "version": 1, "signals": [{"name": "sander", "kind": "do",
                                       "index": 3}]}))
        doc = CellStore(tmp_path / "cell.json").document()
        assert doc["zones"]["source"] == "zones.json"
        assert doc["zones"]["zones"][0]["name"] == "table"
        assert doc["io"]["source"] == "io.json"
        assert doc["io"]["signals"][0]["index"] == 3

    def test_a_missing_linked_file_is_just_empty(self, tmp_path):
        doc = CellStore(tmp_path / "cell.json").document()
        assert "zones" not in doc and doc["io"] == {}

    def test_a_payload_in_use_cannot_be_deleted(self, tmp_path):
        s = CellStore(tmp_path / "cell.json")
        s.put("payloads", "sander", {"mass_kg": 2, "cog_mm": [0, 0, 80],
                                     "method": "entered"})
        s.put("tools", "disc", {"offset": [0] * 6, "method": "entered",
                                "payload": "sander"})
        with pytest.raises(CellError, match="used by tool"):
            s.delete("payloads", "sander")

    def test_the_arm_is_recognised_from_its_hardware_string(self):
        assert arm_from_hardware("FR5-V1-002(V6.0)") == "fr5"
        assert arm_from_hardware("FR20-V1-001") == "fr20"
        assert arm_from_hardware("") is None


class TestTeachingATool:
    def test_four_touches_become_a_saved_tool(self, fake, client):
        points = [_touch(fake, client, e) for e in SPREAD]

        trial = client.post("/api/v1/setup/tool/solve",
                            json={"points": points}).json()
        assert trial["ok"] and trial["method"] == "4-point"
        assert trial["position_mm"] == pytest.approx(TOOL, abs=0.05)

        r = client.put("/api/v1/cell/tools/sander_disc", json={
            "slot": 1, "teach": {"points": points},
            "reason": "new sander fitted"})
        assert r.status_code == 200, r.text
        saved = client.get("/api/v1/cell").json()["tools"]["sander_disc"]
        assert saved["offset"][:3] == pytest.approx(TOOL, abs=0.05)
        assert saved["method"] == "4-point"
        assert saved["quality"]["quality"] == "good"
        assert len(saved["points"]["points"]) == 4      # provenance kept
        assert saved["reason"] == "new sander fitted"
        assert "controller" not in saved               # not written yet

    def test_teaching_sends_nothing_that_moves_or_configures(self, fake,
                                                             client):
        points = [_touch(fake, client, e) for e in SPREAD]
        client.post("/api/v1/setup/tool/solve", json={"points": points})
        client.put("/api/v1/cell/tools/t", json={
            "slot": 1, "teach": {"points": points}, "reason": "test"})
        names = {n for n, _ in fake.calls}
        assert not names & MOTION
        assert not {n for n in names if n.startswith("Set")}

    def test_points_that_disagree_are_not_saved(self, fake, client):
        points = [_touch(fake, client, e) for e in SPREAD]
        points[1][2] += 12.0
        r = client.put("/api/v1/cell/tools/bad", json={
            "slot": 1, "teach": {"points": points}, "reason": "test"})
        assert r.status_code == 422
        assert "not good enough" in r.json()["detail"]["message"]
        assert "bad" not in client.get("/api/v1/cell").json()["tools"]

    def test_the_tool_axis_can_be_taught_too(self, fake, client):
        points = [_touch(fake, client, e) for e in SPREAD]
        ref = points[-1]
        r_ref, p_ref = sm.pose_parts(ref)
        z = [r_ref[i][2] for i in range(3)]
        back = [*(p_ref[i] - 60 * z[i] for i in range(3)), *ref[3:]]
        out = client.post("/api/v1/setup/tool/solve", json={
            "points": points, "z_point": back}).json()
        assert out["method"] == "6-point"
        # Backed straight off along the flange axis: tool Z is flange Z.
        assert out["offset"][3:] == pytest.approx([0, 0, 0], abs=0.01)

    def test_a_tool_can_also_be_entered(self, client):
        r = client.put("/api/v1/cell/tools/gun", json={
            "slot": 3, "offset": [0, 0, 215.5, 0, 0, 0],
            "reason": "from the bracket drawing"})
        assert r.status_code == 200
        assert r.json()["method"] == "entered"

    def test_a_change_needs_a_reason(self, client):
        r = client.put("/api/v1/cell/tools/gun", json={
            "slot": 3, "offset": [0, 0, 215.5, 0, 0, 0]})
        assert r.status_code == 422

    def test_an_existing_tool_is_not_replaced_by_accident(self, client):
        body = {"slot": 3, "offset": [0, 0, 215.5, 0, 0, 0], "reason": "x y"}
        assert client.put("/api/v1/cell/tools/gun", json=body).status_code == 200
        assert client.put("/api/v1/cell/tools/gun", json=body).status_code == 409
        body["overwrite"] = True
        assert client.put("/api/v1/cell/tools/gun", json=body).status_code == 200


class TestCapture:
    def test_it_falls_back_to_the_status_stream(self, fake, client):
        """Firmware without the flange getter: the flange is the reported
        tool pose with the active tool offset taken back off."""
        _place(fake, [400, 50, 300, 20, -10, 30])
        direct = client.get("/api/v1/setup/flange").json()
        assert direct["source"] == "controller flange pose"

        fake.fail_once("GetActualToolFlangePose", times=1000)
        out = client.get("/api/v1/setup/flange").json()
        assert "status stream" in out["source"]
        # Tool 1 (0, 0, 50) is active: the stream's pose is 50 mm out along
        # the flange's z, and taking the tool back off finds the flange the
        # controller reported.
        tcp = client.get("/api/v1/robot/state").json()["tcp_pose"]
        assert tcp == pytest.approx(
            sm.compose(direct["flange"], [0, 0, 50, 0, 0, 0]), abs=0.01)
        assert out["flange"] == pytest.approx(direct["flange"], abs=0.01)

    def test_a_moving_arm_is_not_captured(self, fake, client):
        _place(fake, [400, 50, 300, 0, 0, 0])
        stop = threading.Event()

        def drift():
            while not stop.is_set():
                with fake._lock:
                    fake.state.joints[0] += 0.2
                time.sleep(0.01)

        t = threading.Thread(target=drift, daemon=True)
        t.start()
        try:
            r = client.get("/api/v1/setup/flange")
        finally:
            stop.set()
            t.join()
        assert r.status_code == 409 and "still moving" in r.json()["detail"]

    def test_no_pose_at_all_is_a_refusal_not_a_guess(self, fake, client):
        fake.fail_once("GetActualToolFlangePose", times=1000)
        fake.fail_once("GetTCPOffset", times=1000)
        fake.fail_once("GetActualTCPNum", times=1000)
        r = client.get("/api/v1/setup/flange")
        assert r.status_code == 503
        assert "tool 0" in r.json()["detail"]


class TestTeachingAFrame:
    FRAME = (350.0, -100.0, 150.0, 0.0, 0.0, 30.0)

    def _touch_at(self, fake, client, local, tool):
        r, p = sm.pose_parts(self.FRAME)
        return _touch(fake, client, [0, 0, 0], tool=tool,
                      pin=sm.add(p, sm.mat_vec(r, local)))

    def test_three_touches_with_a_saved_tool_become_a_frame(self, fake,
                                                            client):
        client.put("/api/v1/cell/tools/pointer", json={
            "slot": 2, "offset": [*TOOL, 0, 0, 0], "reason": "pointer tool"})
        body = {"teach": {
            "origin": self._touch_at(fake, client, [0, 0, 0], TOOL),
            "x_point": self._touch_at(fake, client, [200, 0, 0], TOOL),
            "xy_point": self._touch_at(fake, client, [50, 150, 0], TOOL),
            "tool": "pointer"}, "slot": 1, "reason": "table bolted down"}
        r = client.put("/api/v1/cell/frames/table", json=body)
        assert r.status_code == 200, r.text
        saved = r.json()
        assert saved["pose"] == pytest.approx(list(self.FRAME), abs=0.05)
        assert saved["taught_with_tool"] == "pointer"

    def test_the_wrong_tool_would_shift_the_frame(self, fake, client):
        """Why the tool is part of the request: the same three flange poses
        mean a different frame with a different tool."""
        pts = {"origin": self._touch_at(fake, client, [0, 0, 0], TOOL),
               "x_point": self._touch_at(fake, client, [200, 0, 0], TOOL),
               "xy_point": self._touch_at(fake, client, [50, 150, 0], TOOL)}
        bare = client.post("/api/v1/setup/frame/solve", json=pts).json()
        assert abs(bare["pose"][2] - self.FRAME[2]) > 100

    def test_an_unknown_tool_is_refused(self, client):
        r = client.post("/api/v1/setup/frame/solve", json={
            "origin": [0] * 6, "x_point": [200, 0, 0, 0, 0, 0],
            "xy_point": [0, 200, 0, 0, 0, 0], "tool": "nope"})
        assert r.status_code == 404


class TestPayload:
    def test_parts_are_added_up_and_saved(self, client):
        r = client.put("/api/v1/cell/payloads/sander", json={
            "slot": 1, "reason": "weighed on the bench", "parts": [
                {"name": "sander", "mass_kg": 2.4, "cog_mm": [0, 0, 90]},
                {"name": "bracket", "mass_kg": 0.6, "cog_mm": [0, 20, 15]}]})
        assert r.status_code == 200, r.text
        assert r.json()["mass_kg"] == pytest.approx(3.0)
        assert r.json()["cog_mm"] == pytest.approx([0, 4, 75])
        assert len(r.json()["parts"]) == 2

    def test_more_than_the_arm_can_carry_is_refused(self, client):
        client.put("/api/v1/cell/robot", json={"model": "fr5",
                                               "reason": "it is an FR5"})
        r = client.put("/api/v1/cell/payloads/heavy", json={
            "slot": 1, "mass_kg": 9.0, "reason": "test"})
        assert r.status_code == 422 and "maximum payload" in r.json()["detail"]

    def test_above_rated_is_allowed_with_a_warning(self, client):
        client.put("/api/v1/cell/robot", json={"model": "fr5",
                                               "reason": "it is an FR5"})
        r = client.put("/api/v1/cell/payloads/big", json={
            "slot": 1, "mass_kg": 6.0, "reason": "test"})
        assert r.status_code == 200
        assert "above the rated payload" in r.json()["warnings"][0]

    def test_the_fr20_has_its_own_ceiling(self, client):
        client.put("/api/v1/cell/robot", json={"model": "fr20",
                                               "reason": "it is an FR20"})
        r = client.put("/api/v1/cell/payloads/big", json={
            "slot": 1, "mass_kg": 18.0, "reason": "test"})
        assert r.status_code == 200 and r.json()["warnings"] == []


class TestWritingToTheController:
    def _tool(self, client, slot=1):
        client.put("/api/v1/cell/tools/gun", json={
            "slot": slot, "offset": [1, 2, 215.5, 0, 10, 0],
            "reason": "bracket drawing"})

    def test_it_needs_a_held_lease_even_where_leases_are_optional(self,
                                                                  client):
        self._tool(client)
        r = client.post("/api/v1/cell/tools/gun/apply",
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 428

    def test_it_needs_confirm_and_a_reason(self, fake, client):
        self._tool(client)
        h = _lease(client)
        r = client.post("/api/v1/cell/tools/gun/apply", headers=h,
                        json={"reason": "commissioning"})
        assert r.status_code == 400 and "confirm=true" in r.json()["detail"]
        r = client.post("/api/v1/cell/tools/gun/apply", headers=h,
                        json={"confirm": True})
        assert r.status_code == 422
        assert not _sent(fake, "SetToolCoord")

    def test_another_clients_lease_blocks_it(self, client):
        self._tool(client)
        _lease(client, "someone-else")
        r = client.post("/api/v1/cell/tools/gun/apply",
                        headers={"X-FWS-Control-Token": "wrong"},
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 423

    def test_the_active_tool_is_written_and_read_back(self, fake, client):
        self._tool(client, slot=1)              # the simulator's active tool
        r = client.post("/api/v1/cell/tools/gun/apply", headers=_lease(client),
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 200, r.text
        ctl = r.json()["controller"]
        assert _sent(fake, "SetToolCoord")[-1][:2] == (1, (1, 2, 215.5, 0, 10, 0))
        assert ctl["verified"] is True
        assert ctl["before"] == [0, 0, 50, 0, 0, 0]
        assert ctl["by"] == "engineer"
        saved = client.get("/api/v1/cell").json()["tools"]["gun"]
        assert saved["controller"]["reason"] == "commissioning"

    def test_without_lookup_by_number_it_says_unconfirmed(self, fake, client):
        """The FR20's v3.8.1.1 and the FR5's v3.8.5.1 both lack
        GetToolCoordWithID. A slot that is not the active tool cannot be read
        back, and the answer must say so rather than claim success."""
        fake.tool_write_activates = False
        self._tool(client, slot=5)
        r = client.post("/api/v1/cell/tools/gun/apply", headers=_lease(client),
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 200, r.text
        ctl = r.json()["controller"]
        assert ctl["verified"] is None
        assert "no lookup by number" in ctl["detail"]
        assert fake.state.tool_frames[5] == [1, 2, 215.5, 0, 10, 0]

    def test_a_write_that_activates_the_slot_says_so(self, fake, client):
        """On the FR20 the write made the slot the active tool. The answer
        reads it back from the active tool and warns that it changed."""
        self._tool(client, slot=5)
        r = client.post("/api/v1/cell/tools/gun/apply", headers=_lease(client),
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 200, r.text
        ctl = r.json()["controller"]
        assert ctl["active_tool_before"] == 1
        assert ctl["active_tool_after"] == 5
        assert "changed from 1 to 5" in ctl["warning"]
        assert ctl["verified"] is True
        assert "active tool" in ctl["detail"]

    def test_a_write_that_leaves_the_active_tool_has_no_warning(
            self, fake, client):
        fake.tool_write_activates = False
        self._tool(client, slot=5)
        r = client.post("/api/v1/cell/tools/gun/apply", headers=_lease(client),
                        json={"confirm": True, "reason": "commissioning"})
        ctl = r.json()["controller"]
        assert ctl["active_tool_before"] == ctl["active_tool_after"] == 1
        assert "warning" not in ctl

    def test_a_running_program_blocks_it(self, fake, client):
        self._tool(client)
        with fake._lock:
            fake.state.program_state = 2
        time.sleep(0.25)
        r = client.post("/api/v1/cell/tools/gun/apply", headers=_lease(client),
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 409 and "program is running" in r.json()["detail"]
        assert not _sent(fake, "SetToolCoord")

    def test_a_paused_program_blocks_it_too(self, fake, client):
        """A paused program goes on from the line it stopped at. A tool
        changed in between is the tool of its next move, mid-path."""
        self._tool(client)
        with fake._lock:
            fake.state.program_state = 3
        time.sleep(0.25)
        r = client.post("/api/v1/cell/tools/gun/apply", headers=_lease(client),
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 409 and "program is paused" in r.json()["detail"]
        assert not _sent(fake, "SetToolCoord")

    def test_a_paused_program_blocks_a_payload_as_well(self, fake, client):
        client.put("/api/v1/cell/payloads/sander", json={
            "slot": 0, "mass_kg": 3.0, "cog_mm": [0, 4, 75],
            "reason": "weighed"})
        with fake._lock:
            fake.state.program_state = 3
        time.sleep(0.25)
        r = client.post("/api/v1/cell/payloads/sander/apply",
                        headers=_lease(client),
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 409 and "program is paused" in r.json()["detail"]
        assert not _sent(fake, "SetLoadWeight")
        assert not _sent(fake, "SetLoadCoord")

    def test_a_stopped_program_does_not_block_it(self, fake, client):
        self._tool(client)
        with fake._lock:
            fake.state.program_state = 1
        time.sleep(0.25)
        r = client.post("/api/v1/cell/tools/gun/apply", headers=_lease(client),
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 200, r.text

    def test_the_status_says_running_only_of_a_program_that_runs(
            self, fake, client):
        """A paused program is in the way of a write, and it is not
        running. The status keeps the two apart."""
        with fake._lock:
            fake.state.program_state = 3
        time.sleep(0.25)
        status = client.get("/api/v1/setup/status").json()
        assert status["program_running"] is False
        assert status["program_paused"] is True

    def test_an_entry_without_a_slot_cannot_be_written(self, client):
        client.put("/api/v1/cell/tools/idea", json={
            "offset": [0, 0, 100, 0, 0, 0], "reason": "not assigned yet"})
        r = client.post("/api/v1/cell/tools/idea/apply", headers=_lease(client),
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 422 and "no controller slot" in r.json()["detail"]

    def test_a_frame_is_written_to_its_slot(self, fake, client):
        client.put("/api/v1/cell/frames/table", json={
            "slot": 2, "pose": [350, -100, 150, 0, 0, 30],
            "reason": "table bolted down"})
        r = client.post("/api/v1/cell/frames/table/apply",
                        headers=_lease(client),
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 200, r.text
        assert _sent(fake, "SetWObjCoord")[-1] == (
            2, (350, -100, 150, 0, 0, 30), 0)
        assert r.json()["controller"]["verified"] is None

    def test_a_payload_writes_mass_then_centre_of_gravity(self, fake, client):
        client.put("/api/v1/cell/payloads/sander", json={
            "slot": 0, "mass_kg": 3.0, "cog_mm": [0, 4, 75],
            "reason": "weighed"})
        r = client.post("/api/v1/cell/payloads/sander/apply",
                        headers=_lease(client),
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 200, r.text
        order = [n for n, _ in fake.calls
                 if n in ("SetLoadWeight", "SetLoadCoord")]
        assert order == ["SetLoadWeight", "SetLoadCoord"]
        # The simulated controller reports v3.8.5.1, which takes the centre
        # of gravity without a slot number; 3.8.6 and later take four.
        assert _sent(fake, "SetLoadCoord")[-1] == (0, 4, 75)
        assert r.json()["controller"]["verified"] is True

    def test_half_a_payload_is_reported_as_half(self, fake, client):
        client.put("/api/v1/cell/payloads/sander", json={
            "slot": 0, "mass_kg": 3.0, "cog_mm": [0, 4, 75],
            "reason": "weighed"})
        fake.fail_once("SetLoadCoord")
        r = client.post("/api/v1/cell/payloads/sander/apply",
                        headers=_lease(client),
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 200
        ctl = r.json()["controller"]
        assert ctl["verified"] is False
        assert "MASS was written" in ctl["detail"]

    def test_every_write_is_in_the_audit_trail(self, client):
        self._tool(client)
        client.post("/api/v1/cell/tools/gun/apply", headers=_lease(client),
                    json={"confirm": True, "reason": "commissioning"})
        events = client.get("/api/v1/events").json()["events"]
        apply = [e for e in events if e["action"] == "setup.tools.apply"]
        assert apply and apply[-1]["reason"] == "commissioning"
        assert apply[-1]["before"] == [0, 0, 50, 0, 0, 0]


class TestStatus:
    def test_drift_between_controller_and_model_is_reported(self, client):
        client.put("/api/v1/cell/tools/gun", json={
            "slot": 1, "offset": [0, 0, 215.5, 0, 0, 0], "reason": "drawing"})
        out = client.get("/api/v1/setup/status").json()
        assert out["active"]["tool"] == 1
        assert out["active_names"]["tool"] == "gun"
        assert out["drift"][0]["kind"] == "tool"
        assert out["drift"][0]["controller"] == [0, 0, 50, 0, 0, 0]

        client.post("/api/v1/cell/tools/gun/apply", headers=_lease(client),
                    json={"confirm": True, "reason": "commissioning"})
        assert client.get("/api/v1/setup/status").json()["drift"] == []

    def test_it_says_what_this_firmware_can_and_cannot_do(self, client):
        can = client.get("/api/v1/setup/status").json()["firmware_can"]
        assert can["look_up_tool_by_number"] is False
        assert can["report_flange_pose"] is True

    def test_the_simulator_passes_the_angle_check(self, client):
        """The simulator moves the FR5's chain with fws.setup_math's angles,
        so it passes. That proves the two agree, nothing about an arm."""
        out = client.post("/api/v1/setup/rotation-check").json()
        assert out["status"] == "verified"
        assert client.get("/api/v1/setup/status").json()[
            "rotation_check"]["status"] == "verified"

    def test_angles_in_another_order_fail_the_angle_check(
            self, client, monkeypatch):
        """A controller whose three angles mean something else: the check
        is strong enough to notice."""
        real = app_mod.driver.forward_kin

        def swapped(joints):
            x, y, z, rx, ry, rz = real(joints)
            return [x, y, z, rz, ry, rx]
        monkeypatch.setattr(app_mod.driver, "forward_kin", swapped)
        out = client.post("/api/v1/setup/rotation-check").json()
        assert out["status"] == "mismatch"

    def test_the_schema_is_served(self, client):
        schema = client.get("/api/v1/cell/schema").json()
        assert schema["properties"]["schema_version"]["const"] == 1


class TestTheSlotOverview:
    """Which tool and work frame numbers are taken. Asked in live use: the
    console showed only the active tool, there is no teach pendant on site,
    so nobody could see which numbers were free."""

    def test_every_slot_is_listed_with_the_active_one_read(self, client):
        d = client.get("/api/v1/frames/slots").json()
        assert [r["slot"] for r in d["tools"]["slots"]] == list(range(15))
        assert [r["slot"] for r in d["frames"]["slots"]] == list(range(15))
        active = d["tools"]["active"]
        row = d["tools"]["slots"][active]
        assert row["active"] is True
        assert row["source"] == "the controller (active)"

    def test_without_lookup_by_number_it_says_why(self, client):
        d = client.get("/api/v1/frames/slots").json()
        assert d["lookup_by_number"] is False
        assert "3.8.6" in d["note"]
        others = [r for r in d["tools"]["slots"] if not r["active"]]
        assert all(r["value"] is None for r in others)

    def test_a_slot_this_gateway_wrote_shows_who_and_what(self, fake, client):
        client.put("/api/v1/cell/tools/gun", json={
            "slot": 5, "offset": [1, 2, 215.5, 0, 10, 0],
            "reason": "measured"})
        r = client.post("/api/v1/cell/tools/gun/apply", headers=_lease(client),
                        json={"confirm": True, "reason": "commissioning"})
        assert r.status_code == 200, r.text
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            d = client.get("/api/v1/frames/slots").json()
            row = d["tools"]["slots"][5]
            if row["last_written_here"]:
                break
            time.sleep(0.05)
        assert row["cell_name"] == "gun"
        assert row["last_written_here"]["by"] == "engineer"
        assert row["last_written_here"]["value"] == [1, 2, 215.5, 0, 10, 0]
