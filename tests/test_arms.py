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


class TestTheServedModelIsThisArm:
    def test_the_urdf_follows_the_arm_it_is_given(self):
        body = model_mod.urdf(arm=model_mod.ARMS["fr20"])
        assert 'xyz="-1.000000' in body or "-1.0" in body
        assert "fr20" in body

    def test_the_fr5_stays_the_default(self):
        assert model_mod.urdf() == model_mod.urdf(arm=model_mod.ARMS["fr5"])
