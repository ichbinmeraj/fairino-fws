"""Zones: the geometry, the path check, the store.

Nothing here talks to a robot. The arm is placed by forward kinematics and
tested against shapes; that is all a zone check ever is.
"""
from __future__ import annotations

import json
import math

import pytest

from fws import model as model_mod
from fws import zones as Z

HOME = [0.0, -90.0, 90.0, -90.0, -90.0, 0.0]


def zone(**kw):
    return Z.Zone.from_dict(kw)


def fr20(**kw):
    return Z.body_for("FR20-V1", **kw)


TABLE = dict(name="table", shape="box", center=[-1100, 0, 300],
             size=[800, 1200, 600])
COLUMN = dict(name="column", shape="cylinder", base=[-600, 900, 0],
              radius=150, height=2500)


class TestTheMeasuredChains:
    def test_fr20_zero_pose_is_the_arm_stretched_along_minus_x(self):
        fr = model_mod.frames(model_mod.ARMS["fr20"], [0] * 6)
        assert fr[3][1] == pytest.approx((-1000, 0, 215), abs=1e-6)
        assert fr[4][1] == pytest.approx((-1716, 0, 215), abs=1e-6)
        flange = model_mod.flange_point(model_mod.ARMS["fr20"], fr)
        assert flange == pytest.approx((-1716, -286, 77), abs=1e-6)

    def test_fr5_zero_pose_matches_its_lengths(self):
        fr = model_mod.frames(model_mod.ARMS["fr5"], [0] * 6)
        flange = model_mod.flange_point(model_mod.ARMS["fr5"], fr)
        assert flange == pytest.approx((-820, -202, 50), abs=1e-6)

    def test_j1_turns_the_whole_arm_about_the_base_axis(self):
        a = model_mod.flange_point(
            model_mod.ARMS["fr20"],
            model_mod.frames(model_mod.ARMS["fr20"], HOME))
        j = [90.0, *HOME[1:]]
        b = model_mod.flange_point(
            model_mod.ARMS["fr20"],
            model_mod.frames(model_mod.ARMS["fr20"], j))
        assert b == pytest.approx((-a[1], a[0], a[2]), abs=1e-6)

    def test_an_fr20_is_never_mistaken_for_another_arm(self):
        assert model_mod.arm_for("FR20-V1-001").name == "fr20"
        assert model_mod.arm_for("FR5-V1-002(V6.0)").name == "fr5"
        assert model_mod.arm_for("FR30") is None
        assert model_mod.arm_for(None) is None


class TestShapes:
    def test_box_distance_outside_and_depth_inside(self):
        b = zone(name="b", shape="box", center=[0, 0, 0], size=[200, 200, 200])
        assert b.sdf((300, 0, 0)) == pytest.approx(200)
        assert b.sdf((0, 0, 0)) == pytest.approx(-100)
        assert b.sdf((200, 200, 0)) == pytest.approx(math.hypot(100, 100))

    def test_a_turned_box_is_turned(self):
        b = zone(name="b", shape="box", center=[0, 0, 0],
                 size=[1000, 100, 100], yaw_deg=90)
        assert b.sdf((0, 400, 0)) < 0          # along its long side now
        assert b.sdf((400, 0, 0)) == pytest.approx(350)

    def test_cylinder_side_and_cap(self):
        c = zone(name="c", shape="cylinder", base=[0, 0, 0], radius=100,
                 height=1000)
        assert c.sdf((300, 0, 500)) == pytest.approx(200)
        assert c.sdf((0, 0, 1200)) == pytest.approx(200)
        assert c.sdf((0, 0, 500)) == pytest.approx(-100)

    def test_plane_allows_the_side_its_normal_points_to(self):
        p = zone(name="floor", shape="plane", point=[0, 0, 0],
                 normal=[0, 0, 5])
        assert p.clearance((0, 0, 300), (500, 0, 100), 40) == pytest.approx(60)
        assert p.clearance((0, 0, 300), (500, 0, -10), 40) == pytest.approx(-50)

    def test_a_passing_capsule_is_measured_at_its_closest_point(self):
        b = zone(name="b", shape="box", center=[0, 0, 0], size=[200, 200, 200])
        # Both ends are far away; the middle passes 50 mm from the +x face.
        c = b.clearance((150, -1000, 0), (150, 1000, 0), 20, exact=True)
        assert c == pytest.approx(30, abs=0.05)

    def test_the_far_bound_never_overstates_the_room(self):
        b = zone(name="b", shape="box", center=[0, 0, 0], size=[200, 200, 200])
        a, e = (900, -300, 50), (700, 400, 80)
        assert (b.clearance(a, e, 10)
                <= b.clearance(a, e, 10, exact=True) + 1e-6)

    def test_keep_in_measures_the_room_left_inside(self):
        k = zone(name="cell", shape="box", kind="keep_in", center=[0, 0, 500],
                 size=[2000, 2000, 1000])
        assert k.clearance((0, 0, 500), (900, 0, 500), 50) == pytest.approx(50)
        assert k.clearance((0, 0, 500), (1100, 0, 500), 50) < 0

    @pytest.mark.parametrize("bad, word", [
        (dict(name="1x", shape="box", center=[0, 0, 0], size=[1, 1, 1]), "name"),
        (dict(name="x", shape="blob"), "shape"),
        (dict(name="x", shape="box", center=[0, 0, 0], size=[1, 0, 1]), "size"),
        (dict(name="x", shape="box", center=[0, 0], size=[1, 1, 1]), "center"),
        (dict(name="x", shape="cylinder", base=[0, 0, 0], radius=-1,
              height=5), "radius"),
        (dict(name="x", shape="plane", point=[0, 0, 0], normal=[0, 0, 0]),
         "normal"),
        (dict(name="x", shape="plane", kind="keep_in", point=[0, 0, 0],
              normal=[0, 0, 1]), "plane"),
        (dict(name="x", shape="box", center=[0, 0, 0], size=[1, 1, 1],
              ignore_links=["elbow"]), "link"),
        (dict(name="x", shape="box", center=[0, 0, float("nan")],
              size=[1, 1, 1]), "center"),
    ])
    def test_a_malformed_zone_is_refused_by_name(self, bad, word):
        with pytest.raises(Z.ZoneError, match=word):
            Z.Zone.from_dict(bad)


class TestTheBody:
    def test_an_unknown_arm_has_no_body_rather_than_a_borrowed_one(self):
        assert Z.body_for("FR30-V1") is None

    def test_the_estimated_fr20_body_is_padded_and_says_so(self):
        b = fr20()
        assert b.provenance == "estimated"
        assert b.padding_mm == Z.ESTIMATED_PADDING_MM
        assert "ESTIMATED" in b.note

    def test_the_fitted_fr5_body_is_not_padded(self):
        assert Z.body_for("FR5-V1").padding_mm == 0

    def test_tool_offset_is_recovered_from_one_frame(self):
        b = fr20()
        fr = b.frames(HOME)
        flange = model_mod.flange_point(b.arm, fr)
        tip = Z._add(flange, model_mod.mat_vec(fr[-1][0], (0, 30, 180)))
        off = b.tool_offset(HOME, [*tip, 0, 0, 0])
        assert off == pytest.approx((0, 30, 180), abs=1e-6)
        tool = b.capsules(HOME, off)[-1]
        assert tool.link == "tool"
        assert tool.b == pytest.approx(tip, abs=1e-6)

    def test_every_capsule_belongs_to_a_named_link(self):
        for cap in fr20().capsules(HOME):
            assert cap.link in Z.LINK_NAMES


class TestThePathCheck:
    def checker(self, *zones, **kw):
        return Z.PathChecker([zone(**z) for z in zones], fr20(),
                             margin_mm=30, **kw)

    def test_no_zones_means_nothing_to_check(self):
        v = self.checker().check(HOME, [10, *HOME[1:]])
        assert v.allowed and v.code == "no_zones" and v.evaluations == 0

    def test_a_disabled_zone_does_not_count(self):
        v = self.checker({**TABLE, "enabled": False}).check(
            HOME, [0, -20, 90, -90, -90, 0])
        assert v.allowed and v.code == "no_zones"

    def test_a_move_in_free_space_is_clear(self):
        v = self.checker(TABLE, COLUMN).check(HOME, [10, *HOME[1:]])
        assert v.allowed and v.code == "clear"
        assert v.min_clearance_mm > 0

    def test_lowering_onto_the_table_is_refused_by_link(self):
        v = self.checker(TABLE, COLUMN).check(HOME, [0, -20, 90, -90, -90, 0])
        assert not v.allowed and v.code == "enters_zone"
        assert v.zone == "table" and v.link in Z.LINK_NAMES
        assert "table" in v.reason

    def test_swinging_into_the_column_is_refused(self):
        v = self.checker(TABLE, COLUMN).check(HOME, [-70, *HOME[1:]])
        assert not v.allowed and v.zone == "column"

    def test_a_path_through_a_zone_is_refused_with_clear_ends(self):
        """The reason the path is checked and not just the target: a thin
        post between two clear poses."""
        post = dict(name="post", shape="cylinder", base=[-500, 620, 0],
                    radius=20, height=2500)
        c = self.checker(post)
        a, b = [-20.0, *HOME[1:]], [-80.0, *HOME[1:]]
        assert c.check_point(a).allowed and c.check_point(b).allowed
        v = c.check(a, b)
        assert not v.allowed and v.zone == "post"
        assert 0 < v.at_fraction < 1

    def test_backing_out_is_allowed_going_deeper_is_not(self):
        c = self.checker(TABLE)
        inside = [0, -55, 90, -90, -90, 0]
        assert not c.check_point(inside).allowed
        out = c.check(inside, [0, -70, 90, -90, -90, 0])
        assert out.allowed and out.code == "retreat"
        deeper = c.check(inside, [0, -45, 90, -90, -90, 0])
        assert not deeper.allowed and deeper.code == "deeper_into_zone"
        assert "back out" in deeper.reason

    def test_a_straight_line_is_followed_and_checked(self):
        c = self.checker(TABLE)
        tip, rot = c._pose(HOME, None)
        q = list(HOME)
        for i in range(1, 31):                 # 300 mm toward the table side
            q = c._track(q, None, (tip[0] - 10 * i, tip[1], tip[2]), rot)
        v = c.check(HOME, q, path="linear")
        assert v.allowed and v.path == "linear"
        # and the tool really did keep its height and orientation
        end, end_rot = c._pose(q, None)
        assert end[2] == pytest.approx(tip[2], abs=0.05)
        assert Z._norm(Z._rot_log(model_mod.mat_mul(
            end_rot, Z._transpose(rot)))) < 1e-3

    def test_a_line_into_the_table_is_refused_part_way(self):
        c = self.checker(TABLE)
        tip, rot = c._pose(HOME, None)
        q = list(HOME)
        for i in range(1, 71):
            q = c._track(q, None, (tip[0] - 4 * i, tip[1], tip[2] - 10 * i),
                         rot)
        v = c.check(HOME, q, path="linear")
        assert not v.allowed and v.zone == "table"
        assert 0 < v.at_fraction < 1

    def test_a_line_onto_another_branch_is_refused(self):
        c = self.checker(TABLE)
        flipped = [HOME[0], HOME[1], HOME[2], HOME[3] + 180, -HOME[4],
                   HOME[5] + 180]
        v = c.check(HOME, flipped, path="linear")
        assert not v.allowed and v.code == "unverifiable"

    def test_running_out_of_budget_refuses_instead_of_guessing(self):
        c = self.checker(TABLE, max_evaluations=3)
        v = c.check([0, -58, 90, -90, -90, 0], [120, -58, 90, -90, -90, 0])
        assert not v.allowed and v.code == "unverifiable"

    def test_tool_scope_looks_only_at_the_tool(self):
        low = dict(name="low", shape="plane", point=[0, 0, 400],
                   normal=[0, 0, 1])
        arm = self.checker(low).check_point(HOME)
        tool = self.checker({**low, "scope": "tool"}).check_point(HOME)
        assert not arm.allowed            # the shoulder is below 400
        assert tool.allowed

    def test_ignore_links_takes_a_link_out_of_one_zone(self):
        floor = dict(name="floor", shape="plane", point=[0, 0, 70],
                     normal=[0, 0, 1])
        assert not self.checker(floor).check_point(HOME).allowed
        assert self.checker(
            {**floor, "ignore_links": ["shoulder", "upper_arm"]}
        ).check_point(HOME).allowed

    def test_a_floor_at_the_mount_does_not_trip_on_the_base(self):
        """The commonest zone of all must work with no special handling."""
        floor = dict(name="floor", shape="plane", point=[0, 0, 0],
                     normal=[0, 0, 1])
        assert self.checker(floor).check_point(HOME).allowed
        fr5 = Z.PathChecker([zone(**floor)], Z.body_for("FR5"), margin_mm=30)
        assert fr5.check_point(HOME).min_clearance_mm > 0

    def test_the_margin_is_part_of_the_answer(self):
        near = dict(name="near", shape="plane", point=[0, 0, 0],
                    normal=[0, 0, 1], ignore_links=["shoulder"])
        loose = Z.PathChecker([zone(**near)], fr20(), margin_mm=0)
        tight = Z.PathChecker([zone(**near)], fr20(), margin_mm=100)
        a = loose.check_point(HOME).min_clearance_mm
        b = tight.check_point(HOME).min_clearance_mm
        assert a - b == pytest.approx(100)

    def test_a_keep_in_box_refuses_reaching_out_of_it(self):
        cell = dict(name="cell", shape="box", kind="keep_in",
                    center=[0, 0, 1000], size=[3000, 3000, 2400],
                    ignore_links=["shoulder"])
        c = self.checker(cell)
        assert c.check(HOME, [30, *HOME[1:]]).allowed
        v = c.check(HOME, [0, 0, 0, -90, -90, 0])     # stretched out flat
        assert not v.allowed and v.zone == "cell"


class TestTheStore:
    def test_zones_survive_a_restart(self, tmp_path):
        s = Z.ZoneStore(tmp_path / "zones.json")
        s.put(zone(**TABLE))
        s.put(zone(**COLUMN))
        s.delete("column")
        again = Z.ZoneStore(tmp_path / "zones.json")
        assert [z.name for z in again.list()] == ["table"]
        assert again.revision == 3
        assert again.get("table").size == (800, 1200, 600)

    def test_an_unreadable_file_blocks(self, tmp_path):
        f = tmp_path / "zones.json"
        f.write_text("{ not json")
        s = Z.ZoneStore(f)
        assert s.list() == [] and s.blocked and "could not be read" in s.blocked
        with pytest.raises(Z.ZoneError):
            s.put(zone(**TABLE))
        assert f.read_text() == "{ not json"       # evidence left alone

    def test_one_bad_zone_blocks_the_whole_file(self, tmp_path):
        f = tmp_path / "zones.json"
        f.write_text(json.dumps({"version": 1, "revision": 4, "zones": [
            TABLE, {"name": "x", "shape": "box", "center": [0, 0, 0],
                    "size": [0, 1, 1]}]}))
        s = Z.ZoneStore(f)
        assert s.blocked and s.list() == []

    def test_the_file_says_its_frame_and_units(self, tmp_path):
        s = Z.ZoneStore(tmp_path / "zones.json")
        s.put(zone(**TABLE))
        raw = json.loads((tmp_path / "zones.json").read_text())
        assert raw["frame"] == "robot base" and "mm" in raw["units"]
