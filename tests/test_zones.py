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


class TestTheBodyOfAnArmWithNoShapesOfItsOwn:
    """An FR10 fitted from its controller has joints and lengths, and no
    shell anyone measured. It used to get the FR20's shapes where the FR20
    has them: an upper-arm tube running 300 mm past the FR10's elbow, and
    the elbow housing out there with it. The shapes are now moved to the
    arm's own joints, and come from the built-in arm whose joint housings
    are the next size up."""

    @pytest.fixture(autouse=True)
    def _put_back(self):
        arms = dict(model_mod.ARMS)
        yield
        model_mod.ARMS.clear()
        model_mod.ARMS.update(arms)

    @staticmethod
    def body(name, d1, a2, a3, d4, d5, d6):
        """The body of a fitted arm with these lengths, as the gateway
        would hold it after asking its controller."""
        model_mod.ARMS[name] = model_mod.Arm(
            name, model_mod.chain_from_lengths(d1, a2, a3, d4, d5),
            (0.0, 0.0, d6), 0)
        return Z.body_for(f"{name.upper()}-V1-001(V6.0)")

    def fr10(self):
        return self.body("fr10", 180, 700, 586, 159, 114, 106)

    def test_the_elbow_housing_sits_on_the_fr10s_elbow(self):
        # The FR20's: frame 2, (-1000, 0, 110) to (-1000, 0, 265), r 88.
        elbow = self.fr10().links[4]
        assert (elbow.frame, elbow.r) == (2, 88)
        assert elbow.a == pytest.approx((-700, 0, 110), abs=1e-3)
        assert elbow.b == pytest.approx((-700, 0, 265), abs=1e-3)

    def test_the_upper_arm_tube_ends_at_the_elbow(self):
        tube = self.fr10().links[3]
        assert tube.a == pytest.approx((0, 0, 190), abs=1e-3)
        assert tube.b == pytest.approx((-700, 0, 190), abs=1e-3)

    def test_the_shoulder_the_wrist_and_the_flange_follow_too(self):
        links = self.fr10().links
        # Shoulder housing, 215..275 mm up a 215 mm column that is 180.
        assert links[0].a == pytest.approx((0, 0, 180), abs=1e-3)
        assert links[0].b == pytest.approx((0, 0, 240), abs=1e-3)
        # Forearm tube and the housing at the wrist: 716 mm is 586.
        assert links[6].b == pytest.approx((-586, 0, 16), abs=1e-3)
        assert links[7].a == pytest.approx((-586, 0, -44), abs=1e-3)
        # Wrist housing, 96..226 mm along a 166 mm offset that is 159:
        # 96 - 7 * 96/166, and 226 - 7.
        assert links[8].a == pytest.approx((0, 0, 91.952), abs=1e-3)
        assert links[8].b == pytest.approx((0, 0, 219), abs=1e-3)
        # The last housing, 62..120 mm along a 120 mm flange that is 106:
        # 62 - 14 * 62/120, and 106.
        assert links[12].a == pytest.approx((0, 0, 54.767), abs=1e-3)
        assert links[12].b == pytest.approx((0, 0, 106), abs=1e-3)

    def test_radii_are_kept(self):
        assert [c.r for c in self.fr10().links] == [c.r for c in Z._FR20_BODY]

    def test_placed_in_the_cell_the_elbow_housing_is_at_the_elbow(self):
        """Stretched out along -x, the FR10's elbow is 700 mm from the
        base axis and 180 mm up."""
        b = self.fr10()
        elbow = b.capsules([0.0] * 6)[4]
        assert elbow.link == "upper_arm"
        assert (elbow.a[0], elbow.a[2]) == pytest.approx((-700, 180),
                                                         abs=1e-3)

    def test_it_is_an_estimate_padded_and_says_whose_shapes_these_are(self):
        b = self.fr10()
        assert b.provenance == "estimated"
        assert b.padding_mm == Z.ESTIMATED_PADDING_MM
        assert "ESTIMATED" in b.note and "FR20" in b.note

    def test_an_fr3_gets_the_fr5s_shapes_not_the_fr20s(self):
        """The FR3's wrist offsets are the FR5's, 102 and 102 mm: joint
        housings of the FR5's size at most. The FR20's 100 mm housings on
        a 280 mm upper arm would leave no room to work in."""
        b = self.body("fr3", 140, 280, 240, 102, 102, 100)
        assert [c.r for c in b.links] == [c.r for c in Z._FR5_BODY]
        assert "FR5" in b.note
        assert b.provenance == "estimated"
        assert b.padding_mm == Z.ESTIMATED_PADDING_MM
        # The FR5's upper-arm tube, 60..365 mm along a 425 mm link that
        # is 280: 60 * 280/425 and 365 * 280/425.
        assert b.links[2].a == pytest.approx((-39.529, 0, 131), abs=1e-3)
        assert b.links[2].b == pytest.approx((-240.471, 0, 131), abs=1e-3)
        assert b.links[3].a == pytest.approx((-280, 0, 100), abs=1e-3)

    def test_an_fr30_gets_the_fr20s(self):
        """The same wrist offsets as the FR20: 166 and 138 mm."""
        b = self.body("fr30", 215, 700, 536, 166, 138, 120)
        assert [c.r for c in b.links] == [c.r for c in Z._FR20_BODY]
        assert b.links[4].a == pytest.approx((-700, 0, 110), abs=1e-3)

    def test_one_wrist_offset_over_the_fr5s_is_enough_for_the_bigger_shapes(
            self):
        b = self.body("fr16", 180, 520, 400, 159, 102, 106)
        assert [c.r for c in b.links] == [c.r for c in Z._FR20_BODY]

    def test_an_arm_a_little_over_the_biggest_still_gets_its_shapes_and_is_told(
            self):
        """An FR30 whose controller says 170 and 140 mm where 166 and 138
        are published: 2.4 % over the FR20, the same size of housing. The
        padding covers that; the note says it."""
        b = self.body("fr30", 215, 700, 536, 170, 140, 120)
        assert [c.r for c in b.links] == [c.r for c in Z._FR20_BODY]
        assert "larger" in b.note
        assert "larger" not in self.fr10().note

    def test_an_arm_well_over_the_biggest_has_no_body_rather_than_one_too_small(
            self):
        """Wrist offsets of 200 and 170 mm: housings a fifth bigger than
        the FR20's, and nothing here knows their size. Shapes known to be
        too small are worse than none: the check would pass moves that
        touch."""
        assert self.body("fr50", 260, 900, 800, 200, 170, 140) is None

    def test_the_fr20_itself_keeps_its_shapes_where_they_are(self):
        b = fr20()
        assert b.links == Z._FR20_BODY
        # They are its own, estimated on the measured chain: not borrowed.
        assert "no shapes of its own" not in b.note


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
