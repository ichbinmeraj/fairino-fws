"""An end effector as one record, its shape in the zone check, the library,
and the step that mounts it.

Everything here runs against the simulator. The mount step has not been run
on a real arm; what these tests hold is its order, its gates, and that it
says how far it got.
"""
from __future__ import annotations

import math
import random
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import end_effector_library as library
from fws import end_effectors as ee
from fws import end_effectors_api as ee_api
from fws import model as model_mod
from fws import zones as Z
from fws.cell import CellError, CellStore

HOME = [0.0, -90.0, 90.0, -90.0, -90.0, 0.0]
MOTION = {"StartJOG", "MoveJ", "MoveL", "MoveC", "ServoJ", "ProgramRun",
          "ResumeMotion", "ProgramResume"}
SIGNALS = [
    {"name": "jaw_close", "kind": "tool_do", "index": 0, "writable": True},
    {"name": "jaw_open", "kind": "tool_do", "index": 1, "writable": True},
    {"name": "part_seen", "kind": "tool_di", "index": 0},
]
WIDE_PLATE = [{"type": "box", "center": [0, 0, 60], "size": [400, 60, 20]}]


# ------------------------------------------------------------------ shape
class TestAShape:
    def test_a_capsule_and_a_box_are_read(self):
        shape = ee.parse_shape([
            {"type": "capsule", "a": [0, 0, 0], "b": [0, 0, 300],
             "radius": 20, "label": "lance"},
            {"type": "box", "center": [0, 0, 50], "size": [100, 60, 40]}])
        assert [p.type for p in shape] == ["capsule", "box"]
        assert shape[1].rpy_deg == (0.0, 0.0, 0.0)
        assert shape[0].as_dict()["label"] == "lance"

    @pytest.mark.parametrize("bad, word", [
        ([{"type": "ball", "radius": 5}], "capsule"),
        ([{"type": "capsule", "a": [0, 0, 0], "b": [0, 0, 1]}], "radius"),
        ([{"type": "capsule", "a": [0, 0, 0], "b": [0, 0, 1],
           "radius": 0}], "radius"),
        ([{"type": "capsule", "a": [0, 0], "b": [0, 0, 1],
           "radius": 5}], "three"),
        ([{"type": "box", "center": [0, 0, 0], "size": [10, 0, 10]}],
         "above 0"),
        ([{"type": "box", "center": [0, 0, 9000], "size": [1, 1, 1]}],
         "units"),
        ([{"type": "capsule", "a": [0, 0, float("nan")], "b": [0, 0, 1],
           "radius": 5}], "finite"),
        ("a box", "list"),
        ([{"type": "capsule", "a": [0, 0, 0], "b": [0, 0, 1],
           "radius": 5}] * 9, "at most"),
    ])
    def test_a_malformed_shape_is_refused_with_the_reason(self, bad, word):
        with pytest.raises(ee.EndEffectorError, match=word):
            ee.parse_shape(bad)

    def test_no_shape_is_no_shape(self):
        assert ee.parse_shape(None) == [] and ee.parse_shape([]) == []

    @pytest.mark.parametrize("size, rpy", [
        ((400, 60, 20), (0, 0, 0)), ((20, 400, 60), (30, -20, 75)),
        ((100, 100, 100), (10, 20, 30)), ((300, 290, 5), (0, 90, 0)),
        ((50, 900, 10), (45, 45, 45)),
    ])
    def test_the_capsules_of_a_box_contain_the_whole_box(self, size, rpy):
        """The zone check sees a box only through these capsules, so a point
        of the box outside all of them would be a part of the tool that no
        zone can stop."""
        box = ee.parse_shape([{"type": "box", "center": [15, -20, 80],
                               "size": list(size), "rpy_deg": list(rpy)}])[0]
        caps = ee.box_cover(box)
        corners = ee.box_corners(box)
        rng = random.Random(7)
        points = list(corners)
        for _ in range(400):
            # A random point of the box: a random mix of its corners along
            # each of its three sides.
            u, v, w = rng.random(), rng.random(), rng.random()
            p = [0.0, 0.0, 0.0]
            for i, c in enumerate(corners):
                weight = ((u if i & 1 else 1 - u) * (v if i & 2 else 1 - v)
                          * (w if i & 4 else 1 - w))
                p = [p[k] + weight * c[k] for k in range(3)]
            points.append(tuple(p))
        for p in points:
            assert min(ee._segment_distance(p, a, b) - r
                       for a, b, r in caps) <= 1e-6, p

    def test_the_overshoot_of_a_box_is_said_and_is_bounded(self):
        box = ee.parse_shape(WIDE_PLATE)[0]
        over = ee.cover_overshoot_mm(box)
        # Three slabs of 20 x 20: half the diagonal of a 20 mm square.
        assert over == pytest.approx(math.hypot(20, 20) / 2)
        assert len(ee.box_cover(box)) == 3
        notes = ee.shape_notes([box], [0, 0, 70, 0, 0, 0])
        assert any("14 mm past the box" in n for n in notes)

    def test_a_tool_point_far_outside_the_shape_is_said(self):
        shape = ee.parse_shape([{"type": "capsule", "a": [0, 0, 0],
                                 "b": [0, 0, 100], "radius": 30}])
        assert ee.outside_by_mm(shape, (0, 0, 300)) == pytest.approx(170)
        assert any("170 mm outside" in n
                   for n in ee.shape_notes(shape, [0, 0, 300, 0, 0, 0]))
        assert ee.shape_notes(shape, [0, 0, 120, 0, 0, 0]) == []


class TestActionsAndForceSensor:
    def test_actions_are_named_lists_of_signal_writes(self):
        out = ee.parse_actions({"close": [{"signal": "v", "value": 1}]})
        assert out == {"close": [{"signal": "v", "value": 1.0}]}

    @pytest.mark.parametrize("bad", [
        {"Close!": [{"signal": "v", "value": 1}]},
        {"close": []},
        {"close": [{"signal": "v"}]},
        {"close": [{"signal": "v", "value": True}]},
        {"close\n": [{"signal": "v", "value": 1}]},
        ["close"],
    ])
    def test_a_malformed_action_is_refused(self, bad):
        with pytest.raises(ee.EndEffectorError):
            ee.parse_actions(bad)

    def test_force_sensor_settings_need_something_to_set(self):
        with pytest.raises(ee.EndEffectorError, match="Leave it out"):
            ee.parse_force_sensor({})
        with pytest.raises(ee.EndEffectorError, match="needs payload_kg"):
            ee.parse_force_sensor({"payload_cog_mm": [0, 0, 1]})
        with pytest.raises(ee.EndEffectorError, match=r"tool.*base"):
            ee.parse_force_sensor({"reference": "world"})
        assert ee.parse_force_sensor({"payload_kg": 1.2}) == {
            "payload_kg": 1.2, "payload_cog_mm": None}


# ---------------------------------------------------------- the zone check
def _fr5(shape=None, tcp=(0.0, 0.0, 70.0), **kw):
    body = Z.body_for("FR5-V1-002(V6.0)", **kw)
    if shape is None:
        return body
    import dataclasses
    prims = ee.parse_shape(shape)
    return dataclasses.replace(body, tool_shape=ee.ToolShape(
        "plate", tuple(ee.shape_capsules(prims)), tuple(prims), tcp))


def _flange(body, joints):
    fr = body.frames(joints)
    return model_mod.flange_point(body.arm, fr), fr[-1][0]


class TestTheShapeInTheZoneCheck:
    """The reason the record has a shape: a wide tool is not a ball."""

    def _wall_beside_the_plate(self, joints, gap_mm):
        """A wall `gap_mm` past the end of the 400 mm plate's long side.
        It is a zone for the tool only, so the arm's own links, which
        stand on both sides of it, do not decide the answer."""
        plain = _fr5()
        flange, rot = _flange(plain, joints)
        side = Z.mat_vec(rot, (1.0, 0.0, 0.0))        # the plate's long side
        end = Z._add(flange, Z.mat_vec(rot, (200.0 + gap_mm, 0.0, 60.0)))
        return Z.Zone.from_dict({
            "name": "wall", "shape": "plane", "scope": "tool",
            "point": list(end),
            "normal": [-side[0], -side[1], -side[2]]})

    def test_a_wide_plate_is_stopped_where_the_plain_capsule_is_not(self):
        wall = self._wall_beside_the_plate(HOME, gap_mm=-50.0)   # 50 mm in
        tcp = (0.0, 0.0, 70.0)
        plain = Z.PathChecker([wall], _fr5(tool_radius_mm=60.0))
        shaped = Z.PathChecker([wall], _fr5(WIDE_PLATE, tool_radius_mm=60.0))
        assert plain.check_point(HOME, tcp).allowed
        v = shaped.check_point(HOME, tcp)
        assert not v.allowed and v.link == "tool" and v.zone == "wall"
        # 50 mm of plate through the wall. The capsules reach 14 mm past
        # the box, toward the wall and never away from it.
        assert -65.0 <= v.min_clearance_mm <= -50.0

    def test_a_plate_clear_of_the_wall_is_allowed(self):
        wall = self._wall_beside_the_plate(HOME, gap_mm=40.0)
        v = Z.PathChecker([wall], _fr5(WIDE_PLATE)).check_point(
            HOME, (0.0, 0.0, 70.0))
        assert v.allowed and 25.0 <= v.min_clearance_mm <= 40.0

    def test_the_shape_turns_with_the_flange(self):
        """Joint 6 turned by 90 degrees swings the plate's long side away
        from the wall."""
        wall = self._wall_beside_the_plate(HOME, gap_mm=-50.0)
        turned = [*HOME[:5], 90.0]
        v = Z.PathChecker([wall], _fr5(WIDE_PLATE)).check_point(
            turned, (0.0, 0.0, 70.0))
        assert v.allowed

    def test_another_active_tool_adds_the_plain_capsule_back(self):
        """The shape belongs to the mounted record. When the controller's
        active tool point is another one, the tool on the flange may be
        another tool, so both are checked."""
        body = _fr5(WIDE_PLATE, tcp=(0.0, 0.0, 70.0), tool_radius_mm=60.0)
        same = body.capsules(HOME, (0.0, 0.0, 70.0))
        other = body.capsules(HOME, (0.0, 0.0, 300.0))
        none = body.capsules(HOME, None)
        tools = [sum(1 for c in caps if c.link == "tool")
                 for caps in (same, other, none)]
        assert tools == [3, 4, 4]
        long_one = [c for c in other if c.link == "tool"][-1]
        assert math.dist(long_one.a, long_one.b) == pytest.approx(300.0)
        assert long_one.r == 60.0

    def test_a_record_with_no_tool_point_to_compare_gets_both(self):
        """Unknown is not "the same tool": when the record's tool point
        cannot be compared with the live one, both are checked."""
        body = _fr5(WIDE_PLATE, tcp=None, tool_radius_mm=60.0)
        for live in ((0.0, 0.0, 70.0), None):
            caps = body.capsules(HOME, live)
            assert sum(1 for c in caps if c.link == "tool") == 4

    def test_without_a_shape_nothing_changes(self):
        body = _fr5(tool_radius_mm=45.0)
        tools = [c for c in body.capsules(HOME, (0.0, 0.0, 120.0))
                 if c.link == "tool"]
        assert len(tools) == 1 and tools[0].r == 45.0
        assert body.describe()["tool_shape"] is None
        assert body.tool_drawing(HOME) == []

    def test_a_path_is_checked_with_the_shape_too(self):
        wall = self._wall_beside_the_plate(HOME, gap_mm=40.0)
        turned = [*HOME[:5], 90.0]
        # From turned away (clear) to square on, the wall 40 mm off: clear.
        ok = Z.PathChecker([wall], _fr5(WIDE_PLATE)).check(
            turned, HOME, tool_offset=(0.0, 0.0, 70.0))
        assert ok.allowed
        near = self._wall_beside_the_plate(HOME, gap_mm=-50.0)
        v = Z.PathChecker([near], _fr5(WIDE_PLATE)).check(
            turned, HOME, tool_offset=(0.0, 0.0, 70.0))
        assert not v.allowed and v.code == "enters_zone" and v.link == "tool"

    def test_the_drawing_is_in_the_base_frame(self):
        body = _fr5([*WIDE_PLATE, {"type": "capsule", "a": [0, 0, 0],
                                   "b": [0, 0, 100], "radius": 30}])
        flange, rot = _flange(body, HOME)
        box, cap = body.tool_drawing(HOME)
        assert box["type"] == "box" and len(box["corners"]) == 8
        centre = [sum(c[k] for c in box["corners"]) / 8 for k in range(3)]
        want = Z._add(flange, Z.mat_vec(rot, (0.0, 0.0, 60.0)))
        assert centre == pytest.approx(list(want), abs=0.2)
        assert cap["a"] == pytest.approx(list(flange), abs=0.1)


# ------------------------------------------------------------ the library
class TestTheLibrary:
    def test_every_number_names_a_document_that_is_listed(self):
        for e in library.LIBRARY:
            for key in ("mass_kg", "cog_mm", "tcp_mm"):
                field = e[key]
                if field["value"] is not None:
                    assert field["source"] in e["sources"], (e["id"], key)
                    assert e["sources"][field["source"]]["url"].startswith(
                        "https://")
                else:
                    assert field["source"] is None, (e["id"], key)

    def test_a_value_no_data_sheet_gave_is_none_and_is_named(self):
        for e in library.LIBRARY:
            missing = [label for label, key in (
                ("centre of gravity", "cog_mm"), ("tool point", "tcp_mm"))
                if e[key]["value"] is None]
            assert e["not_in_data_sheet"] == missing, e["id"]
        by = library.BY_ID
        assert by["onrobot-sander"]["not_in_data_sheet"] == [
            "centre of gravity", "tool point"]
        assert by["onrobot-rg2"]["not_in_data_sheet"] == []

    def test_a_shape_is_marked_as_derived(self):
        for e in library.LIBRARY:
            assert e["shape"]["source"] is None
            assert "not from a data sheet" in e["shape"]["note"]
            ee.parse_shape(e["shape"]["value"])        # and it is usable

    def test_ids_are_unique_and_plain(self):
        ids = [e["id"] for e in library.LIBRARY]
        assert len(ids) == len(set(ids)) == len(library.BY_ID)
        assert all(i == i.lower() and " " not in i for i in ids)

    def test_it_says_how_the_numbers_were_read(self):
        assert "not compared with the printed page" in library.HOW_READ
        assert all(e["how_read"] == library.HOW_READ
                   for e in library.LIBRARY)


# --------------------------------------------------------- the cell model
class TestTheRecordInTheCellModel:
    def _store(self, tmp_path):
        s = CellStore(tmp_path / "cell.json")
        s.put("payloads", "sander", {"mass_kg": 2.0, "cog_mm": [0, 0, 50],
                                     "method": "entered", "slot": 1})
        s.put("tools", "sander", {"offset": [0, 0, 120, 0, 0, 0],
                                  "method": "entered", "slot": 1,
                                  "payload": "sander"})
        s.put("end_effectors", "sander", {"tool": "sander",
                                          "payload": "sander"})
        return s

    def test_its_tool_point_and_payload_cannot_be_deleted_under_it(
            self, tmp_path):
        s = self._store(tmp_path)
        with pytest.raises(CellError, match="used by end effector"):
            s.delete("tools", "sander")
        s.put("payloads", "spare", {"mass_kg": 1.0, "cog_mm": [0, 0, 0],
                                    "method": "entered", "slot": 2})
        s.update("end_effectors", "sander", payload="spare")
        s.update("tools", "sander", payload=None)
        with pytest.raises(CellError, match="used by end effector"):
            s.delete("payloads", "spare")

    def test_the_mounted_one_cannot_be_deleted_and_survives_a_restart(
            self, tmp_path):
        s = self._store(tmp_path)
        s.set_mounted({"name": "sander", "at": 1.0})
        again = CellStore(tmp_path / "cell.json")
        assert again.mounted()["name"] == "sander"
        with pytest.raises(CellError, match="the one mounted"):
            again.delete("end_effectors", "sander")
        again.set_mounted(None)
        again.delete("end_effectors", "sander")
        assert again.mounted() is None

    def test_only_a_saved_record_can_be_the_mounted_one(self, tmp_path):
        s = self._store(tmp_path)
        with pytest.raises(CellError, match="no entry named 'gun'"):
            s.set_mounted({"name": "gun"})

    def test_a_file_written_before_there_were_end_effectors_loads(
            self, tmp_path):
        import json
        (tmp_path / "cell.json").write_text(json.dumps({
            "schema_version": 1, "revision": 4,
            "tools": {"gun": {"offset": [0] * 6, "method": "entered"}},
            "frames": {}, "payloads": {}}))
        s = CellStore(tmp_path / "cell.json")
        assert s.entries("end_effectors") == {} and s.mounted() is None
        assert s.get("tools", "gun")["method"] == "entered"


# ------------------------------------------------------------- the routes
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
    app_mod.control._leases.clear()
    with _client(fake, tmp_path) as c:
        deadline = time.monotonic() + 5.0
        while (app_mod.capabilities.probed_at is None
               and time.monotonic() < deadline):
            time.sleep(0.02)
        yield c
    app_mod.control._leases.clear()


def _lease(c, *domains):
    token = c.post("/api/v1/control", json={
        "client_id": "engineer",
        "domains": list(domains or ("config",))}).json()["token"]
    return {"X-FWS-Control-Token": token}


def _sent(fake, name):
    return [args for n, args in fake.calls if n == name]


EE = "/api/v1/cell/end-effectors"
SANDER = {"tcp": [0, 0, 128, 0, 0, 0], "tool_slot": 2, "mass_kg": 2.4,
          "cog_mm": [0, 5, 60], "payload_slot": 2, "kind": "sander",
          "shape": WIDE_PLATE, "reason": "sander fitted"}


class TestSavingOne:
    def test_one_call_saves_the_whole_tool(self, client):
        h = _lease(client)
        r = client.put(f"{EE}/sander", headers=h, json=SANDER)
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["tool_point"] == {
            "name": "sander", "offset": [0, 0, 128, 0, 0, 0], "slot": 2,
            "method": "entered", "controller": None}
        assert out["load"]["mass_kg"] == 2.4 and out["load"]["slot"] == 2
        assert out["can_mount"] and not out["mounted"]
        assert len(out["checked_as_capsules"]) == 3
        assert [s["step"] for s in out["mount_plan"]] == ["payload", "tool"]
        # One copy of each: the tool point and the payload live in their
        # own sections, and the tool carries the payload's name.
        cell = client.get("/api/v1/cell").json()
        assert cell["tools"]["sander"]["payload"] == "sander"
        assert cell["payloads"]["sander"]["cog_mm"] == [0, 5, 60]
        assert cell["end_effectors"]["sander"]["tool"] == "sander"
        assert "offset" not in cell["end_effectors"]["sander"]

    def test_it_needs_a_payload_and_a_tool_point(self, client):
        h = _lease(client)
        r = client.put(f"{EE}/x", headers=h, json={
            "tcp": [0, 0, 100, 0, 0, 0], "tool_slot": 1, "reason": "try"})
        assert r.status_code == 422 and "needs a payload" in r.text
        r = client.put(f"{EE}/x", headers=h, json={
            "mass_kg": 1, "cog_mm": [0, 0, 0], "payload_slot": 1,
            "reason": "try"})
        assert r.status_code == 422 and "needs a tool point" in r.text
        assert client.get("/api/v1/cell").json()["payloads"] == {}

    def test_a_taught_tool_is_used_by_name_and_kept(self, client):
        h = _lease(client)
        client.put("/api/v1/cell/tools/tip", headers=h, json={
            "offset": [1, 2, 150, 0, 0, 0], "slot": 5, "reason": "taught"})
        r = client.put(f"{EE}/gun", headers=h, json={
            "tool": "tip", "mass_kg": 0.8, "cog_mm": [0, 0, 40],
            "payload_slot": 3, "reason": "spray gun"})
        assert r.status_code == 200, r.text
        assert r.json()["tool_point"]["offset"] == [1, 2, 150, 0, 0, 0]
        cell = client.get("/api/v1/cell").json()
        assert set(cell["tools"]) == {"tip"}
        assert cell["tools"]["tip"]["payload"] == "gun"
        r = client.put(f"{EE}/gun2", headers=h, json={
            "tool": "nope", "mass_kg": 1, "cog_mm": [0, 0, 0],
            "payload_slot": 4, "reason": "x y z"})
        assert r.status_code == 404

    def test_replacing_needs_overwrite_and_keeps_what_was_left_out(
            self, client):
        h = _lease(client)
        client.put(f"{EE}/sander", headers=h, json=SANDER)
        r = client.put(f"{EE}/sander", headers=h, json=SANDER)
        assert r.status_code == 409 and "overwrite=true" in r.text
        r = client.put(f"{EE}/sander", headers=h, json={
            "mass_kg": 2.9, "overwrite": True, "reason": "heavier pad"})
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["load"]["mass_kg"] == 2.9
        assert out["load"]["cog_mm"] == [0, 5, 60]
        assert out["tool_point"]["offset"][2] == 128
        assert len(out["shape"]) == 1 and out["kind"] == "sander"

    def test_a_bad_shape_or_name_saves_nothing(self, client):
        h = _lease(client)
        r = client.put(f"{EE}/sander", headers=h, json={
            **SANDER, "shape": [{"type": "box", "center": [0, 0, 0],
                                 "size": [1, -1, 1]}]})
        assert r.status_code == 422 and "above 0" in r.text
        for name in ("library", "unmount"):
            assert client.put(f"{EE}/{name}", headers=h,
                              json=SANDER).status_code == 422
        cell = client.get("/api/v1/cell").json()
        assert cell["tools"] == {} == cell["end_effectors"]

    def test_a_payload_above_the_arms_maximum_is_refused(self, client):
        h = _lease(client)
        r = client.put(f"{EE}/anvil", headers=h, json={
            **SANDER, "mass_kg": 40})
        assert r.status_code == 422 and "maximum payload" in r.text

    def test_saving_is_refused_while_another_holds_the_config_lease(
            self, client):
        _lease(client)
        r = client.put(f"{EE}/sander", json=SANDER,
                       headers={"X-FWS-Control-Token": "someone-else"})
        assert r.status_code in (403, 423), r.text
        assert client.get(EE).json()["end_effectors"] == {}

    def test_saving_sends_nothing_to_the_controller(self, client, asked):
        h = _lease(client)
        del asked[:]
        client.put(f"{EE}/sander", headers=h, json=SANDER)
        assert not {n for n in asked if n.startswith(("Set", "FT_"))}


class TestFromTheLibrary:
    def test_the_library_is_served_with_its_sources(self, client):
        out = client.get(f"{EE}/library").json()
        assert len(out["entries"]) == len(library.LIBRARY)
        rg2 = next(e for e in out["entries"] if e["id"] == "onrobot-rg2")
        assert rg2["mass_kg"]["value"] == 0.78
        assert rg2["sources"][rg2["mass_kg"]["source"]]["url"]
        assert "not compared with the printed page" in out["how_read"]

    def test_a_known_tool_needs_only_its_slots(self, client):
        h = _lease(client)
        r = client.put(f"{EE}/rg2", headers=h, json={
            "library": "onrobot-rg2", "tool_slot": 3, "payload_slot": 3,
            "reason": "gripper fitted"})
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["tool_point"]["offset"] == [0, 0, 200, 0, 0, 0]
        assert out["load"]["mass_kg"] == 0.78
        assert out["load"]["cog_mm"] == [0, 0, 64]
        assert out["kind"] == "gripper" and len(out["shape"]) == 1
        assert out["library"]["id"] == "onrobot-rg2"
        assert out["library"]["shape_from_library"] is True
        assert "onrobot-rg2" in out["library"]["sources"]
        note = client.get("/api/v1/cell").json()["payloads"]["rg2"]["note"]
        assert "quick changer" in note

    def test_what_the_data_sheet_does_not_give_must_be_given(self, client):
        """The sander's data sheet has no centre of gravity and no tool
        point. The record is refused until a person gives them; nothing is
        filled in for them."""
        h = _lease(client)
        base = {"library": "onrobot-sander", "tool_slot": 4,
                "payload_slot": 4, "reason": "sander fitted"}
        r = client.put(f"{EE}/sander", headers=h, json=base)
        assert r.status_code == 422
        assert "does not give" in r.text and "tcp" in r.text
        r = client.put(f"{EE}/sander", headers=h, json={
            **base, "tcp": [0, 0, 128, 0, 0, 0]})
        assert r.status_code == 422 and "cog_mm" in r.text
        assert client.get("/api/v1/cell").json()["end_effectors"] == {}
        r = client.put(f"{EE}/sander", headers=h, json={
            **base, "tcp": [0, 0, 128, 0, 0, 0], "cog_mm": [0, 0, 60]})
        assert r.status_code == 200, r.text
        assert r.json()["load"]["mass_kg"] == 1.2

    def test_an_unknown_library_id_is_refused(self, client):
        r = client.put(f"{EE}/x", headers=_lease(client), json={
            "library": "acme-9000", "tool_slot": 1, "payload_slot": 1,
            "reason": "x y z"})
        assert r.status_code == 404


class TestMounting:
    def _saved(self, client, **more):
        h = _lease(client)
        r = client.put(f"{EE}/sander", headers=h, json={**SANDER, **more})
        assert r.status_code == 200, r.text
        return h

    def test_it_asks_before_it_writes_and_says_what(self, client, fake):
        h = self._saved(client)
        r = client.post(f"{EE}/sander/mount", headers=h,
                        json={"reason": "first fit"})
        assert r.status_code == 400
        detail = r.json()["detail"]
        assert "confirm=true" in detail["message"]
        assert [s["step"] for s in detail["plan"]] == ["payload", "tool"]
        assert not _sent(fake, "SetToolCoord")
        assert not _sent(fake, "SetLoadWeight")

    def test_it_needs_the_config_lease_held(self, client, fake):
        self._saved(client)
        app_mod.control._leases.clear()
        r = client.post(f"{EE}/sander/mount",
                        json={"confirm": True, "reason": "first fit"})
        assert r.status_code == 428
        assert not _sent(fake, "SetToolCoord")

    def test_payload_first_then_the_tool_point_and_nothing_moves(
            self, client, fake, asked):
        h = self._saved(client)
        del asked[:]
        r = client.post(f"{EE}/sander/mount", headers=h,
                        json={"confirm": True, "reason": "first fit"})
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["complete"] and out["mounted"] == "sander"
        assert [d["step"] for d in out["done"]] == ["payload", "tool"]
        assert out["moved"] is False and "simulator only" in out["tested_on"]
        writes = [n for n in asked if n.startswith("Set")]
        assert writes == ["SetLoadWeight", "SetLoadCoord", "SetToolCoord"]
        assert not MOTION & set(asked)
        assert _sent(fake, "SetLoadWeight")[-1] == (2, 2.4)
        tool = _sent(fake, "SetToolCoord")[-1]
        # (slot, offset, type, install, toolID, loadNum): the tool write
        # carries the payload's slot.
        assert tool[0] == 2 and tool[1] == (0, 0, 128, 0, 0, 0)
        assert tool[5] == 2
        assert fake.state.tool_num == 2

    def test_the_cell_model_records_it(self, client):
        h = self._saved(client)
        client.post(f"{EE}/sander/mount", headers=h,
                    json={"confirm": True, "reason": "first fit"})
        doc = client.get(EE).json()
        assert doc["mounted"]["name"] == "sander"
        assert doc["mounted"]["tool_slot"] == 2
        assert doc["mounted"]["reason"] == "first fit"
        one = doc["end_effectors"]["sander"]
        assert one["mounted"] and one["last_mount"]["complete"]
        assert one["tool_point"]["controller"]["verified"] is True
        events = client.get("/api/v1/events", params={
            "action": "setup.end_effectors.mount"}).json()["events"]
        assert events and events[0]["complete"] is True
        assert events[0]["done"] == ["payload", "tool"]

    def test_it_is_refused_while_a_program_runs(self, client, fake):
        h = self._saved(client)
        with fake._lock:
            fake.state.program_state = 2
        time.sleep(0.3)
        r = client.post(f"{EE}/sander/mount", headers=h,
                        json={"confirm": True, "reason": "first fit"})
        assert r.status_code == 409 and "program is running" in r.text
        assert not _sent(fake, "SetLoadWeight")

    def test_it_is_refused_while_a_program_is_paused(self, client, fake):
        """A paused program goes on from the line it stopped at, with the
        tool and the payload it finds then."""
        h = self._saved(client)
        with fake._lock:
            fake.state.program_state = 3
        time.sleep(0.3)
        r = client.post(f"{EE}/sander/mount", headers=h,
                        json={"confirm": True, "reason": "first fit"})
        assert r.status_code == 409 and "program is paused" in r.text
        assert not _sent(fake, "SetLoadWeight")
        assert not _sent(fake, "SetToolCoord")

    def test_a_tool_without_a_slot_cannot_be_mounted(self, client, fake):
        h = _lease(client)
        client.put("/api/v1/cell/tools/tip", headers=h, json={
            "offset": [0, 0, 150, 0, 0, 0], "reason": "taught"})
        client.put(f"{EE}/gun", headers=h, json={
            "tool": "tip", "mass_kg": 0.8, "cog_mm": [0, 0, 40],
            "payload_slot": 3, "reason": "spray gun"})
        assert client.get(f"{EE}/gun").json()["can_mount"] is False
        r = client.post(f"{EE}/gun/mount", headers=h,
                        json={"confirm": True, "reason": "fit it"})
        assert r.status_code == 422 and "no controller slot" in r.text
        assert not _sent(fake, "SetLoadWeight")

    def test_a_failure_half_way_says_what_the_controller_already_took(
            self, client, fake):
        """Half a tool on the controller must not look like a whole one, or
        like none."""
        h = self._saved(client)
        fake.fail_once("SetToolCoord", code=14, times=1)
        r = client.post(f"{EE}/sander/mount", headers=h,
                        json={"confirm": True, "reason": "first fit"})
        assert r.status_code == 502
        detail = r.json()["detail"]
        assert "stopped at the tool step" in detail["message"]
        assert "already took: payload" in detail["message"]
        assert [d["step"] for d in detail["done"]] == ["payload"]
        assert detail["failed"]["step"] == "tool"
        doc = client.get(EE).json()
        assert doc["mounted"] is None
        last = doc["end_effectors"]["sander"]["last_mount"]
        assert last["complete"] is False and last["failed"]["step"] == "tool"
        # And the next try goes through whole.
        r = client.post(f"{EE}/sander/mount", headers=h,
                        json={"confirm": True, "reason": "second try"})
        assert r.status_code == 200 and r.json()["complete"]

    def test_a_failed_payload_write_stops_before_the_tool_point(
            self, client, fake):
        h = self._saved(client)
        fake.fail_once("SetLoadWeight", code=14, times=1)
        r = client.post(f"{EE}/sander/mount", headers=h,
                        json={"confirm": True, "reason": "first fit"})
        assert r.status_code == 502
        assert "already took: nothing" in r.json()["detail"]["message"]
        assert not _sent(fake, "SetToolCoord")

    def test_the_force_sensor_settings_follow_and_the_sensor_is_not_zeroed(
            self, client, fake, asked):
        h = self._saved(client, force_sensor={
            "payload_kg": 1.9, "payload_cog_mm": [0, 0, 45],
            "reference": "tool"})
        del asked[:]
        r = client.post(f"{EE}/sander/mount", headers=h,
                        json={"confirm": True, "reason": "first fit"})
        assert r.status_code == 200, r.text
        out = r.json()
        assert [d["step"] for d in out["done"]] == [
            "payload", "tool", "force_sensor_payload",
            "force_sensor_reference"]
        writes = [n for n in asked if n.startswith(("Set", "FT_Set"))]
        assert writes == ["SetLoadWeight", "SetLoadCoord", "SetToolCoord",
                          "SetForceSensorPayload",
                          "SetForceSensorPayloadCog", "FT_SetRCS"]
        assert "FT_SetZero" not in asked
        assert any("not zeroed" in w for w in out["warnings"])
        # The force routes learn the frame from the same record.
        frame = client.get("/api/v1/force/frame").json()["reference"]
        assert frame["frame"] == "tool" and frame["known"]

    def test_the_zone_check_takes_the_mounted_shape(self, client):
        h = self._saved(client)
        assert client.get("/api/v1/zones").json()["body"]["tool_shape"] \
            is None
        client.post(f"{EE}/sander/mount", headers=h,
                    json={"confirm": True, "reason": "first fit"})
        body = client.get("/api/v1/zones").json()["body"]
        assert body["tool_shape"]["end_effector"] == "sander"
        assert len(body["tool_shape"]["checked_as_capsules"]) == 3
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            st = client.get("/api/v1/zones/status").json()
            if st["tool"] and st["tool"]["matches_active_tool"]:
                break
            time.sleep(0.1)
        assert st["tool"]["end_effector"] == "sander"
        assert st["tool"]["matches_active_tool"] is True
        assert st["tool"]["shape"][0]["type"] == "box"
        assert sum(1 for c in st["capsules"] if c["link"] == "tool") == 3

    def test_nothing_mounted_puts_the_plain_capsule_back(self, client):
        h = self._saved(client)
        client.post(f"{EE}/sander/mount", headers=h,
                    json={"confirm": True, "reason": "first fit"})
        r = client.post(f"{EE}/unmount", headers=h,
                        json={"reason": "taken off for service"})
        assert r.status_code == 200 and r.json()["was"]["name"] == "sander"
        assert "not changed" in r.json()["note"]
        assert client.get(EE).json()["mounted"] is None
        assert client.get("/api/v1/zones").json()["body"]["tool_shape"] \
            is None

    def test_the_mounted_one_and_its_parts_cannot_be_deleted(self, client):
        h = self._saved(client)
        client.post(f"{EE}/sander/mount", headers=h,
                    json={"confirm": True, "reason": "first fit"})
        assert client.delete(f"{EE}/sander", headers=h).status_code == 409
        assert client.delete("/api/v1/cell/tools/sander",
                             headers=h).status_code == 409
        assert client.delete("/api/v1/cell/payloads/sander",
                             headers=h).status_code == 409
        client.post(f"{EE}/unmount", headers=h, json={"reason": "off now"})
        r = client.delete(f"{EE}/sander", headers=h)
        assert r.status_code == 200 and "not changed" in r.json()["note"]
        assert client.get(f"{EE}/sander").status_code == 404
        # Its parts stay, and are free again.
        assert client.delete("/api/v1/cell/tools/sander",
                             headers=h).status_code == 200


class TestMountingAHandEditedRecord:
    """cell.json can be edited by hand. What is stored is checked again
    before the first write."""

    def _saved(self, client):
        h = _lease(client)
        r = client.put(f"{EE}/sander", headers=h, json={
            **SANDER, "force_sensor": {"payload_kg": 1.0,
                                       "reference": "tool"}})
        assert r.status_code == 200, r.text
        return h

    @pytest.mark.parametrize("bad", [
        {"reference": "world"},
        {"payload_kg": "heavy"},
        {"payload_kg": 1.0, "payload_cog_mm": [0, 0]},
    ])
    def test_bad_stored_sensor_settings_are_refused_with_nothing_written(
            self, client, fake, bad):
        h = self._saved(client)
        with app_mod.cell._lock:
            app_mod.cell._doc["end_effectors"]["sander"]["force_sensor"] = bad
        del fake.calls[:]
        r = client.post(f"{EE}/sander/mount", headers=h,
                        json={"confirm": True, "reason": "first fit"})
        assert r.status_code == 422, r.text
        assert "Nothing was written" in r.text
        for call in ("SetLoadWeight", "SetToolCoord",
                     "SetForceSensorPayload", "FT_SetRCS"):
            assert not _sent(fake, call)
        assert client.get(EE).json()["mounted"] is None

    def test_a_step_that_breaks_in_any_way_is_recorded_as_failed(
            self, client, fake, monkeypatch):
        """Not only the failures the route expects: whatever a step
        raises, the answer and the record say what was already written."""
        h = self._saved(client)
        monkeypatch.setattr(ee_api, "REFERENCE_CODES", _Raises())
        r = client.post(f"{EE}/sander/mount", headers=h,
                        json={"confirm": True, "reason": "first fit"})
        assert r.status_code == 502, r.text
        detail = r.json()["detail"]
        assert detail["failed"]["step"] == "force_sensor_reference"
        assert "KeyError" in detail["failed"]["detail"]
        assert [d["step"] for d in detail["done"]] == [
            "payload", "tool", "force_sensor_payload"]
        assert client.get(EE).json()["mounted"] is None
        last = client.get(f"{EE}/sander").json()["last_mount"]
        assert last["complete"] is False
        events = client.get("/api/v1/events", params={
            "action": "setup.end_effectors.mount"}).json()["events"]
        assert events and events[0]["complete"] is False
        assert events[0]["failed"] == "force_sensor_reference"


class _Raises(dict):
    def __getitem__(self, key):
        raise KeyError(key)


class TestItsActions:
    def _gripper(self, client):
        h = _lease(client, "config", "motion")
        r = client.put("/api/v1/io/signals", headers=h, json={
            "signals": SIGNALS, "reason": "test wiring", "confirm": True})
        assert r.status_code == 200, r.text
        r = client.put(f"{EE}/gripper", headers=h, json={
            "tcp": [0, 0, 150, 0, 0, 0], "tool_slot": 1, "mass_kg": 0.9,
            "cog_mm": [0, 0, 50], "payload_slot": 1,
            "signals": ["part_seen"],
            "actions": {"close": [{"signal": "jaw_open", "value": 0},
                                  {"signal": "jaw_close", "value": 1}],
                        "open": [{"signal": "jaw_close", "value": 0},
                                 {"signal": "jaw_open", "value": 1}]},
            "reason": "gripper fitted"})
        assert r.status_code == 200, r.text
        return h

    def test_an_action_writes_only_signals_the_map_lets_it(self, client):
        h = self._gripper(client)
        for actions, word in (
                ({"close": [{"signal": "part_seen", "value": 1}]},
                 "not marked writable"),
                ({"close": [{"signal": "ghost", "value": 1}]}, "I/O page"),
                ({"close": [{"signal": "jaw_close", "value": 7}]}, "")):
            r = client.put(f"{EE}/gripper", headers=h, json={
                "actions": actions, "overwrite": True, "reason": "x y z"})
            assert r.status_code in (400, 422), r.text
            assert word in r.text
        assert set(client.get(f"{EE}/gripper").json()["actions"]) == {
            "close", "open"}

    def test_it_runs_only_on_the_mounted_tool(self, client, fake):
        h = self._gripper(client)
        r = client.post(f"{EE}/gripper/actions/close", headers=h,
                        json={"confirm": True})
        assert r.status_code == 409 and "not the mounted" in r.text
        assert not _sent(fake, "SetToolDO")

    def test_it_asks_then_writes_its_signals_in_order(self, client, fake):
        h = self._gripper(client)
        client.post(f"{EE}/gripper/mount", headers=h,
                    json={"confirm": True, "reason": "fit it"})
        assert not _sent(fake, "SetToolDO")       # mounting switches nothing
        r = client.post(f"{EE}/gripper/actions/close", headers=h, json={})
        assert r.status_code == 400 and "confirm=true" in r.text
        r = client.post(f"{EE}/gripper/actions/close", headers=h,
                        json={"confirm": True})
        assert r.status_code == 200, r.text
        assert [s["signal"] for s in r.json()["sent"]] == [
            "jaw_open", "jaw_close"]
        assert [(a[0], a[1]) for a in _sent(fake, "SetToolDO")] == [
            (1, 0), (0, 1)]
        r = client.post(f"{EE}/gripper/actions/spin", headers=h,
                        json={"confirm": True})
        assert r.status_code == 404 and "close, open" in r.text

    def test_it_needs_the_motion_lease(self, client, fake):
        self._gripper(client)
        app_mod.control._leases.clear()
        h = _lease(client, "config")
        client.post(f"{EE}/gripper/mount", headers=h,
                    json={"confirm": True, "reason": "fit it"})
        r = client.post(f"{EE}/gripper/actions/close", headers=h,
                        json={"confirm": True})
        assert r.status_code == 428 and "motion" in r.text
        assert not _sent(fake, "SetToolDO")

    def test_every_signal_is_checked_before_the_first_write(
            self, client, fake):
        """A refusal never follows a write: the second signal is no longer
        writable, so the first is not written either."""
        h = self._gripper(client)
        client.post(f"{EE}/gripper/mount", headers=h,
                    json={"confirm": True, "reason": "fit it"})
        r = client.put("/api/v1/io/signals", headers=h, json={
            "signals": [SIGNALS[0], {**SIGNALS[1], "writable": False},
                        SIGNALS[2]],
            "reason": "rewired", "confirm": True})
        assert r.status_code == 200, r.text
        r = client.post(f"{EE}/gripper/actions/open", headers=h,
                        json={"confirm": True})
        assert r.status_code == 403, r.text
        assert "not writable" in r.text and "Nothing was written" in r.text
        assert not _sent(fake, "SetToolDO")

    def _hazard(self, client):
        h = self._gripper(client)
        r = client.put("/api/v1/io/signals", headers=h, json={
            "signals": [{**SIGNALS[0], "hazard": True, "safe_value": 0},
                        SIGNALS[1], SIGNALS[2]],
            "reason": "the jaw can crush", "confirm": True})
        assert r.status_code == 200, r.text
        client.post(f"{EE}/gripper/mount", headers=h,
                    json={"confirm": True, "reason": "fit it"})
        return h

    def test_a_hazard_output_leaving_its_safe_value_needs_a_reason(
            self, client, fake):
        """The rule PUT /signals/{name} has: an action is not a way
        round it."""
        h = self._hazard(client)
        assert client.get(f"{EE}/gripper").json()[
            "actions_needing_reason"] == ["close"]
        for body in ({"confirm": True}, {"confirm": True, "reason": "  "}):
            r = client.post(f"{EE}/gripper/actions/close", headers=h,
                            json=body)
            assert r.status_code == 400, r.text
            assert "jaw_close" in r.text and "reason" in r.text
        assert not _sent(fake, "SetToolDO")       # not even the first one
        r = client.post(f"{EE}/gripper/actions/close", headers=h,
                        json={"confirm": True, "reason": "clamp test part"})
        assert r.status_code == 200, r.text
        assert [(a[0], a[1]) for a in _sent(fake, "SetToolDO")] == [
            (1, 0), (0, 1)]
        ev = client.get("/api/v1/events", params={
            "action": "end_effector.action"}).json()["events"][0]
        assert ev["reason"] == "clamp test part"
        assert ev["hazard"] == ["jaw_close"]
        assert ev["values"] == [{"signal": "jaw_open", "value": 0.0},
                                {"signal": "jaw_close", "value": 1.0}]

    def test_back_to_the_safe_value_needs_no_reason(self, client, fake):
        h = self._hazard(client)
        r = client.post(f"{EE}/gripper/actions/open", headers=h,
                        json={"confirm": True})
        assert r.status_code == 200, r.text
        ev = client.get("/api/v1/events", params={
            "action": "end_effector.action"}).json()["events"][0]
        assert ev["hazard"] == [] and ev["reason"] is None
