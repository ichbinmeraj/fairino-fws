"""Every FR arm: the catalogue, the model-string match, and a kinematic
model fitted from the controller's own GetForwardKin when none is built in."""
from __future__ import annotations

import pytest

from fws import arms
from fws import model as model_mod


class TestMatchingAModelString:
    @pytest.mark.parametrize("hw,aid", [
        ("FR20-V1-002(V6.0)", "fr20"),
        ("FR5-V1-002(V6.0)", "fr5"),
        ("FR30-V1-001", "fr30"),
        ("FR3-V1-001", "fr3"),
        ("FR3-WML-V1", "fr3-wml"),
        ("FR5WML", "fr5-wml"),
        ("FR10-WMX", "fr10"),
        ("FR5C-V1-001", "fr5-c"),
        ("FR5-C", "fr5-c"),
        ("FR3C", "fr3-c"),
        ("FR3MT-V1", "fr3-mt"),
        ("FR5-Cobot", "fr5"),
        ("", None),
        (None, None),
        ("UR5e", None),
    ])
    def test_the_arm_id(self, hw, aid):
        assert arms.arm_id(hw) == aid

    def test_an_fr30_never_borrows_the_fr3_model(self):
        """Substring matching found 'FR3' inside 'FR30'."""
        model_mod.ARMS.pop("fr3", None)
        saved = dict(model_mod.ARMS)
        try:
            model_mod.ARMS["fr3"] = model_mod.ARMS["fr5"]
            assert model_mod.arm_for("FR30-V1-001") is None
        finally:
            model_mod.ARMS.clear()
            model_mod.ARMS.update(saved)

    def test_a_compact_fr5_never_borrows_the_fr5_chain(self):
        """The FR5-C stands 140 mm to its shoulder, the FR5 152 mm. Read as
        a plain FR5 it would be zone-checked against the wrong arm."""
        assert model_mod.arm_for("FR5C-V1-001") is None
        assert model_mod.arm_for("FR5-V1-002(V6.0)") is model_mod.ARMS["fr5"]


class TestTheCatalogue:
    def test_every_model_has_six_joints_and_sane_numbers(self):
        for s in arms.SPECS.values():
            assert len(s.joint_range_deg) == 6 == len(s.joint_speed_deg_s)
            assert 0 < s.rated_payload_kg <= s.max_payload_kg
            assert 500 < s.reach_mm < 2000

    def test_the_two_arms_we_run_match_what_we_measured(self):
        for aid in ("fr5", "fr20"):
            assert arms.SPECS[aid].reach_mm == model_mod.ARMS[aid].reach_mm

    def test_the_cell_payload_ceiling_covers_every_model(self):
        from fws.cell import ARMS as CELL_ARMS
        assert set(CELL_ARMS) == set(arms.SPECS)
        assert CELL_ARMS["fr30"]["rated_payload_kg"] == 30.0

    def test_an_unknown_arm_says_so(self):
        d = arms.describe("FR7-V1")
        assert d["known"] is False and d["arm"] == "fr7"
        assert "not in the catalogue" in d["note"]


def _fk_of(arm):
    def fk(joints):
        fr = model_mod.frames(arm, joints)
        return [*model_mod.flange_point(arm, fr), 0.0, 0.0, 0.0]
    return fk


class TestFittingAnArmFromItsController:
    @pytest.mark.parametrize("aid", ["fr5", "fr20"])
    def test_the_fit_recovers_known_lengths_exactly(self, aid):
        arm = model_mod.ARMS[aid]
        samples = [(list(j), _fk_of(arm)(list(j))[:3])
                   for j in model_mod.FIT_POSES]
        got, ev = model_mod.fit_arm("x", samples)
        assert ev["rms_mm"] < 1e-6
        for a, b in zip(got.chain, arm.chain, strict=True):
            assert a.xyz_mm == pytest.approx(b.xyz_mm, abs=1e-3)
        assert got.flange_mm == pytest.approx(arm.flange_mm, abs=1e-3)
        assert got.reach_mm == pytest.approx(arm.reach_mm, abs=0.5)

    def test_an_arm_with_no_built_in_model_gets_one(self):
        """An FR10-sized chain: made-up lengths, the FR structure."""
        L = model_mod.Link
        fr10ish = model_mod.Arm("truth", (
            L("j1", (0, 0, 0), 0.0), L("j2", (0, 0, 180.0), 1.5707963267948966),
            L("j3", (-700.0, 0, 0), 0.0), L("j4", (-586.0, 0, 0), 0.0),
            L("j5", (0, 0, 159.0), 1.5707963267948966),
            L("j6", (0, 0, 114.0), -1.5707963267948966)), (0, 0, 107.0), 0)
        saved = dict(model_mod.ARMS)
        try:
            arm = model_mod.learn_arm("FR10-V1-001", _fk_of(fr10ish), 1400)
            assert arm is not None and arm.name == "fr10"
            assert model_mod.arm_for("FR10-V1-001") is arm
            assert arm.chain[2].xyz_mm == pytest.approx((-700.0, 0, 0))
            assert model_mod.LEARNED["fr10"]["accepted"] is True
            assert "measured at startup" in arm.provenance
        finally:
            model_mod.ARMS.clear()
            model_mod.ARMS.update(saved)
            model_mod.LEARNED.pop("fr10", None)

    def test_a_fit_is_compared_with_the_published_lengths(self):
        """The controller is the authority. When it agrees with what the
        vendor printed, the answer says so; that is how a published model
        becomes a confirmed one."""
        from fws import arm_reference as ref
        saved = dict(model_mod.ARMS)
        try:
            model_mod.learn_arm("FR10-V1-001",
                                _fk_of(ref.reference_arm("fr10")), 1400)
            pub = model_mod.LEARNED["fr10"]["published"]
            assert pub["agrees"] is True
            assert pub["max_difference_mm"] == pytest.approx(0.0, abs=1e-3)
        finally:
            model_mod.ARMS.clear()
            model_mod.ARMS.update(saved)
            model_mod.LEARNED.pop("fr10", None)

    def test_a_fit_that_differs_from_the_published_lengths_says_where(self):
        """An FR10 whose controller reports a 196 mm wrist offset where the
        published one is 159 mm; the vendor's ROS 1 package holds an
        'FR10-V5.0' description that fits about that. The fitted chain is
        what is used; the answer must say it is not the published arm, and
        in which length."""
        from fws import arm_reference as ref
        L = model_mod.Link
        older = model_mod.Arm("truth", (
            L("j1", (0, 0, 0), 0.0), L("j2", (0, 0, 180.0), 1.5707963267948966),
            L("j3", (-700.0, 0, 0), 0.0), L("j4", (-586.0, 0, 0), 0.0),
            L("j5", (0, 0, 196.0), 1.5707963267948966),
            L("j6", (0, 0, 114.0), -1.5707963267948966)), (0, 0, 106.0), 0)
        saved = dict(model_mod.ARMS)
        try:
            arm = model_mod.learn_arm("FR10-V1-001", _fk_of(older), 1400)
            assert arm.chain[4].xyz_mm == pytest.approx((0, 0, 196.0))
            pub = model_mod.LEARNED["fr10"]["published"]
            assert pub["agrees"] is False
            assert pub["max_difference_mm"] == pytest.approx(37.0, abs=1e-3)
            assert pub["differs_in"] == ["d4"]
            assert ref.REFERENCE["fr10"].lengths_mm[3] == 159.0
        finally:
            model_mod.ARMS.clear()
            model_mod.ARMS.update(saved)
            model_mod.LEARNED.pop("fr10", None)

    def test_a_model_with_nothing_published_has_nothing_to_compare(self):
        L = model_mod.Link
        odd = model_mod.Arm("truth", (
            L("j1", (0, 0, 0), 0.0), L("j2", (0, 0, 160.0), 1.5707963267948966),
            L("j3", (-500.0, 0, 0), 0.0), L("j4", (-450.0, 0, 0), 0.0),
            L("j5", (0, 0, 110.0), 1.5707963267948966),
            L("j6", (0, 0, 105.0), -1.5707963267948966)), (0, 0, 100.0), 0)
        saved = dict(model_mod.ARMS)
        try:
            assert model_mod.learn_arm("FR7-V1", _fk_of(odd)) is not None
            assert model_mod.LEARNED["fr7"]["published"] is None
        finally:
            model_mod.ARMS.clear()
            model_mod.ARMS.update(saved)
            model_mod.LEARNED.pop("fr7", None)

    def test_a_chain_that_does_not_fit_is_refused_not_served(self):
        """Wrong geometry is worse than none for a zone check."""
        def odd(joints):
            return [joints[0] * 7.0, joints[1] ** 2 / 10, 400.0, 0, 0, 0]
        saved = dict(model_mod.ARMS)
        try:
            assert model_mod.learn_arm("FR16-V1", odd) is None
            assert model_mod.arm_for("FR16-V1") is None
            assert model_mod.LEARNED["fr16"]["accepted"] is False
        finally:
            model_mod.ARMS.clear()
            model_mod.ARMS.update(saved)
            model_mod.LEARNED.pop("fr16", None)


def _active(tool=(0.0, 0.0, 0.0), work=(0.0,) * 6):
    """What a controller says is active: the tool's offset from the flange
    and the work frame's offset from the base, x y z in millimetres and
    then rx ry rz in degrees. None stands for one it cannot be asked for."""
    def read():
        return {"tool": None if tool is None else [*tool, 0.0, 0.0, 0.0],
                "work": None if work is None else list(work)}
    return read


class TestTheFlangeOfAFittedArm:
    """GetForwardKin answers for the active tool, so the end point a fit
    finds is the flange plus that tool. Taken whole for the flange
    distance, an FR10 with a 128 mm tool active got a flange 234 mm out:
    the URDF's flange at the tool tip, and nothing in the zone check
    covering the tool between the two."""

    FR10 = "FR10-V1-001(V6.0)"

    @pytest.fixture(autouse=True)
    def _put_back(self):
        arms_, learned = dict(model_mod.ARMS), dict(model_mod.LEARNED)
        yield
        model_mod.ARMS.clear()
        model_mod.ARMS.update(arms_)
        model_mod.LEARNED.clear()
        model_mod.LEARNED.update(learned)

    @staticmethod
    def fr10(end):
        """GetForwardKin of an arm with the FR10's published lengths whose
        answers end at `end` in the last joint's frame."""
        return _fk_of(model_mod.Arm(
            "truth", model_mod.chain_from_lengths(180, 700, 586, 159, 114),
            end, 0))

    def test_the_active_tool_is_taken_off(self):
        # 106 mm to the flange and a 128 mm tool straight out: 234.
        arm = model_mod.learn_arm(self.FR10, self.fr10((0.0, 0.0, 234.0)),
                                  frames=_active(tool=(0.0, 0.0, 128.0)))
        assert arm.flange_mm == pytest.approx((0.0, 0.0, 106.0), abs=1e-3)
        flange = model_mod.LEARNED["fr10"]["flange"]
        assert flange["from"] == "controller"
        assert flange["mm"] == pytest.approx(106.0, abs=1e-3)
        assert flange["tool_offset_mm"] == [0.0, 0.0, 128.0]

    def test_a_tool_off_the_axis_is_taken_off_too(self):
        """A tool tip 30 and -20 mm off the axis and 150 mm out, on a
        flange whose x and y are a quarter turn from the last joint's: the
        end point is at (20, 30, 106 + 150). How the flange frame is
        turned does not matter; the distance along the axis is the same."""
        arm = model_mod.learn_arm(self.FR10, self.fr10((20.0, 30.0, 256.0)),
                                  frames=_active(tool=(30.0, -20.0, 150.0)))
        assert arm.flange_mm == pytest.approx((0.0, 0.0, 106.0), abs=1e-3)
        assert model_mod.LEARNED["fr10"]["flange"]["from"] == "controller"

    def test_with_no_tool_active_the_end_point_is_the_flange(self):
        """107 mm where 106 is published: the controller is the authority,
        and with no tool in the way it has said where its flange is."""
        arm = model_mod.learn_arm(self.FR10, self.fr10((0.0, 0.0, 107.0)),
                                  frames=_active())
        assert arm.flange_mm == pytest.approx((0.0, 0.0, 107.0), abs=1e-3)
        assert model_mod.LEARNED["fr10"]["flange"]["from"] == "controller"

    def test_a_tool_that_does_not_account_for_the_end_point_is_not_used(
            self):
        """The end point is 40 mm off the last axis and the tool the
        controller names is on it: these answers were not given for that
        tool. Taking it off would be a guess, so the published distance is
        used and said to be that."""
        arm = model_mod.learn_arm(self.FR10, self.fr10((40.0, 0.0, 234.0)),
                                  frames=_active(tool=(0.0, 0.0, 128.0)))
        assert arm.flange_mm == (0.0, 0.0, 106.0)
        flange = model_mod.LEARNED["fr10"]["flange"]
        assert flange["from"] == "published"
        assert "does not account" in flange["why"]

    def test_a_tool_longer_than_the_end_point_is_not_used(self):
        arm = model_mod.learn_arm(self.FR10, self.fr10((0.0, 0.0, 100.0)),
                                  frames=_active(tool=(0.0, 0.0, 128.0)))
        assert arm.flange_mm == (0.0, 0.0, 106.0)
        assert model_mod.LEARNED["fr10"]["flange"]["from"] == "published"

    def test_with_no_tool_offset_to_read_the_published_distance_is_used(
            self):
        arm = model_mod.learn_arm(self.FR10, self.fr10((0.0, 0.0, 234.0)),
                                  frames=_active(tool=None))
        assert arm.flange_mm == (0.0, 0.0, 106.0)
        flange = model_mod.LEARNED["fr10"]["flange"]
        assert flange["from"] == "published"
        assert flange["mm"] == 106.0
        assert "could not be read" in flange["why"]

    def test_asked_without_what_is_active_it_is_the_same(self):
        arm = model_mod.learn_arm(self.FR10, self.fr10((0.0, 0.0, 234.0)))
        assert arm.flange_mm == (0.0, 0.0, 106.0)
        assert model_mod.LEARNED["fr10"]["flange"]["from"] == "published"

    def test_with_nothing_published_either_the_end_point_stands_and_is_flagged(
            self):
        """An FR7 is in no catalogue. Its end point is all there is, and
        the answer says it may include a tool."""
        fr7 = _fk_of(model_mod.Arm(
            "truth", model_mod.chain_from_lengths(160, 500, 450, 110, 105),
            (0.0, 0.0, 228.0), 0))
        arm = model_mod.learn_arm("FR7-V1", fr7, frames=_active(tool=None))
        assert arm.flange_mm == pytest.approx((0.0, 0.0, 228.0), abs=1e-3)
        flange = model_mod.LEARNED["fr7"]["flange"]
        assert flange["from"] == "end_point"
        assert "tool" in flange["why"]

    def test_the_end_point_is_kept_as_it_was_fitted(self):
        model_mod.learn_arm(self.FR10, self.fr10((0.0, 0.0, 234.0)),
                            frames=_active(tool=(0.0, 0.0, 128.0)))
        assert model_mod.LEARNED["fr10"]["end_point_mm"] == pytest.approx(
            [0.0, 0.0, 234.0], abs=1e-3)

    def test_where_the_flange_distance_came_from_is_in_the_provenance(self):
        arm = model_mod.learn_arm(self.FR10, self.fr10((0.0, 0.0, 234.0)),
                                  frames=_active(tool=(0.0, 0.0, 128.0)))
        assert "less the active tool" in arm.provenance
        model_mod.ARMS.pop("fr10")
        arm = model_mod.learn_arm(self.FR10, self.fr10((0.0, 0.0, 234.0)),
                                  frames=_active(tool=None))
        assert "published" in arm.provenance

    def test_a_measured_flange_is_compared_with_the_published_one(self):
        """106 mm is published for the FR10. A controller that says 111
        has another flange, and the comparison names it."""
        model_mod.learn_arm(self.FR10, self.fr10((0.0, 0.0, 239.0)),
                            frames=_active(tool=(0.0, 0.0, 128.0)))
        pub = model_mod.LEARNED["fr10"]["published"]
        assert pub["differs_in"] == ["d6"]
        assert pub["max_difference_mm"] == pytest.approx(5.0, abs=1e-3)
        assert pub["published_mm"]["d6"] == 106.0

    def test_a_flange_that_was_not_measured_is_not_compared(self):
        model_mod.learn_arm(self.FR10, self.fr10((0.0, 0.0, 239.0)),
                            frames=_active(tool=None))
        pub = model_mod.LEARNED["fr10"]["published"]
        assert pub["agrees"] is True
        assert "d6" not in pub["published_mm"]

    def test_the_urdf_ends_at_the_flange_not_at_the_tool_tip(self):
        import xml.etree.ElementTree as ET
        arm = model_mod.learn_arm(self.FR10, self.fr10((0.0, 0.0, 234.0)),
                                  frames=_active(tool=(0.0, 0.0, 128.0)))
        root = ET.fromstring(model_mod.urdf(arm=arm, visuals="none"))
        flange = next(j for j in root.findall("joint")
                      if j.get("name") == "flange")
        assert flange.find("origin").get("xyz").split() == [
            "0.000000", "0.000000", "0.106000"]

    def test_the_zone_check_covers_the_tool_from_flange_to_tip(self):
        """The body's tool shape runs from the model's flange to the live
        tool tip. With the flange at the tip it was a ball at the tip, and
        the 128 mm of tool behind it had no shape at all."""
        from fws import zones
        forward_kin = self.fr10((0.0, 0.0, 234.0))
        model_mod.learn_arm(self.FR10, forward_kin,
                            frames=_active(tool=(0.0, 0.0, 128.0)))
        body = zones.body_for(self.FR10)
        joints = [20.0, -70.0, 60.0, -80.0, -70.0, 15.0]
        tool = next(c for c in body.capsules(
            joints, body.tool_offset(joints, forward_kin(joints)))
            if c.link == "tool")
        length = sum((a - b) ** 2 for a, b in zip(tool.a, tool.b,
                                                  strict=True)) ** 0.5
        assert length == pytest.approx(128.0, abs=1e-3)


class TestTheServedModelIsThisArm:
    def test_the_urdf_follows_the_arm_it_is_given(self):
        body = model_mod.urdf(arm=model_mod.ARMS["fr20"])
        assert 'xyz="-1.000000' in body or "-1.0" in body
        assert "fr20" in body

    def test_the_fr5_stays_the_default(self):
        assert model_mod.urdf() == model_mod.urdf(arm=model_mod.ARMS["fr5"])
