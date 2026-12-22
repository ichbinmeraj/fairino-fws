"""Link masses, centres of mass and inertia for the FR arms.

FAIRINO's manual prints, per link, a mass and a centre of mass in the link's
DH frame. That frame sits at the FAR end of the link. A URDF wants the centre
of mass in the link frame, which sits at the NEAR end, on the joint the link
turns about. FAIRINO's own URDF files paste the manual's numbers in without
that step, so they place each centre of mass outside the link it belongs to.

These tests pin the conversion with numbers worked out by hand from the
manual's tables, and pin the things a simulator needs to be true of the
result.
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import arm_dynamics as dyn
from fws import arm_reference as ref
from fws import config as config_mod


def _client(fake):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
    }))
    return TestClient(app_mod.app)


def _rx(t, v):
    c, s = math.cos(t), math.sin(t)
    return (v[0], c * v[1] - s * v[2], s * v[1] + c * v[2])


def _centres_of_mass_at_zero(root) -> dict[str, tuple[float, ...]]:
    """Each link's centre of mass in the base frame, millimetres, with every
    joint at zero, read from a parsed URDF. Every joint origin in an FWS
    document is a translation and a twist about x, so the orientation of a
    link at zero is one accumulated angle about x."""
    links = {ln.get("name"): ln for ln in root.findall("link")}
    out, at, twist, parent = {}, (0.0, 0.0, 0.0), 0.0, "base_link"
    for j in root.findall("joint"):
        assert j.find("parent").get("link") == parent
        xyz = [float(v) for v in j.find("origin").get("xyz").split()]
        roll, pitch, yaw = (float(v) for v in
                            j.find("origin").get("rpy").split())
        assert pitch == 0 and yaw == 0
        step = _rx(twist, xyz)
        at = tuple(a + b for a, b in zip(at, step, strict=True))
        twist += roll
        parent = j.find("child").get("link")
        ine = links[parent].find("inertial")
        if ine is not None:
            c = [float(v) for v in ine.find("origin").get("xyz").split()]
            out[parent] = tuple(
                1000.0 * (a + b)
                for a, b in zip(at, _rx(twist, c), strict=True))
    return out


class TestTheManualsNumbers:
    def test_the_fr5_as_the_manual_prints_it(self):
        """Table 2.4-5: masses in kg, centres of mass in mm, DH frames."""
        d = dyn.DYNAMICS["fr5"]
        assert [k.mass_kg for k in d.links] == [4.64, 10.08, 2.71, 1.56,
                                                1.56, 0.36]
        assert d.links[1].com_dh_mm == (212.47, 0.0, 121.2)
        assert d.links[5].com_dh_mm == (0.93, 0.81, -20.05)

    def test_every_model_in_the_manual_has_six_links(self):
        assert set(dyn.DYNAMICS) == {
            "fr3", "fr3-c", "fr3-wms", "fr3-wml", "fr5", "fr5-c", "fr5-wml",
            "fr10", "fr16", "fr20", "fr30"}
        for d in dyn.DYNAMICS.values():
            assert len(d.links) == 6
            assert all(k.mass_kg > 0 for k in d.links)

    def test_the_fr3_mt_has_none_and_says_so(self):
        """Only FAIRINO's URDF describes it, and that file gives it the
        FR3-C's numbers. Nothing to publish."""
        assert "fr3-mt" not in dyn.DYNAMICS
        assert dyn.describe("fr3-mt") is None


class TestFromTheFarEndOfTheLinkToTheNear:
    """Worked by hand for the FR5 (d1 152, a2 425, a3 395, d4 102, d5 102,
    d6 100): p_link = (a, 0, d) + Rx(alpha) p_dh."""

    @pytest.mark.parametrize("link, want", [
        # alpha = +90 deg turns (x, y, z) into (x, -z, y); then up by d1.
        (1, (-0.19, -2.26, 152 - 18.28)),
        # alpha = 0; back along the upper arm by a2.
        (2, (212.47 - 425, 0.0, 121.2)),
        (3, (122.62 - 395, 0.17, 12.59)),
        (4, (0.05, -14.68, 102 - 2.33)),
        # alpha = -90 deg turns (x, y, z) into (x, z, -y); then up by d5.
        (5, (-0.05, 14.68, 102 - 2.33)),
        (6, (0.93, 0.81, 100 - 20.05)),
    ])
    def test_the_fr5(self, link, want):
        got = dyn.com_link_mm("fr5")[link - 1]
        assert got == pytest.approx(want, abs=1e-9)

    def test_the_fr20s_upper_arm(self):
        """42.84 kg on a 1000 mm link. The manual says 605.25 mm from the
        elbow end, so 394.75 mm from the shoulder, towards the elbow."""
        x, y, z = dyn.com_link_mm("fr20")[1]
        assert (x, y, z) == pytest.approx((-394.75, 0.06, 202.94), abs=1e-9)

    @pytest.mark.parametrize("aid", sorted(
        ["fr3", "fr3-c", "fr3-wms", "fr3-wml", "fr5", "fr5-c", "fr5-wml",
         "fr10", "fr16", "fr20", "fr30"]))
    def test_each_long_link_balances_between_its_two_joints(self, aid):
        """What FAIRINO's own URDF gets wrong: there the upper arm's centre
        of mass is at +x, on the far side of the shoulder from the elbow.
        The upper arm runs from x = 0 to x = -a2 in its own frame, and the
        forearm from 0 to -a3; a centre of mass must lie along that run."""
        _, a2, a3, *_ = ref.REFERENCE[aid].lengths_mm
        com = dyn.com_link_mm(aid)
        assert -a2 < com[1][0] < 0
        assert -a3 < com[2][0] < 0

    @pytest.mark.parametrize("aid", ["fr5", "fr10", "fr20", "fr30"])
    def test_pasted_in_unconverted_it_lands_beyond_the_shoulder(self, aid):
        """The same check on the numbers as FAIRINO's URDF uses them."""
        assert dyn.DYNAMICS[aid].links[1].com_dh_mm[0] > 0


class TestTheInertiaTensorTurnsWithIt:
    """I_link = Rx(alpha) I_dh Rx(alpha)^T. Tensors are (ixx, ixy, ixz, iyy,
    iyz, izz) in kg m^2 about the centre of mass."""

    def test_a_quarter_turn_swaps_y_and_z(self):
        """FR5 link 1, alpha = +90 deg. By hand: iyy and izz change places,
        ixy becomes -ixz, ixz becomes ixy, iyz changes sign."""
        assert dyn.DYNAMICS["fr5"].links[0].inertia_dh == (
            0.00938391, -0.00005883, -0.00003305,
            0.0077422, 0.00022287, 0.00932449)
        assert dyn.inertia_link("fr5")[0] == pytest.approx((
            0.00938391, 0.00003305, -0.00005883,
            0.00932449, -0.00022287, 0.0077422), abs=1e-12)

    def test_a_quarter_turn_the_other_way(self):
        """FR5 link 5, alpha = -90 deg: ixy becomes ixz, ixz becomes -ixy."""
        assert dyn.DYNAMICS["fr5"].links[4].inertia_dh == (
            0.00162595, -0.00000285, 0.00000347,
            0.0015802, -0.00006131, 0.00125526)
        assert dyn.inertia_link("fr5")[4] == pytest.approx((
            0.00162595, 0.00000347, 0.00000285,
            0.00125526, 0.00006131, 0.0015802), abs=1e-12)

    def test_a_link_with_no_twist_keeps_its_tensor(self):
        d = dyn.DYNAMICS["fr5"]
        assert dyn.inertia_link("fr5")[1] == pytest.approx(
            d.links[1].inertia_dh, abs=1e-15)

    @pytest.mark.parametrize("aid", sorted(
        ["fr3", "fr3-c", "fr3-wms", "fr3-wml", "fr5", "fr5-c", "fr5-wml",
         "fr10", "fr16", "fr20", "fr30"]))
    def test_every_tensor_is_one_a_rigid_body_can_have(self, aid):
        """A simulator rejects a link whose principal moments are not
        positive, or break the triangle rule (no moment larger than the
        other two together)."""
        for ixx, ixy, ixz, iyy, iyz, izz in dyn.inertia_link(aid):
            assert ixx > 0 and iyy > 0 and izz > 0
            assert ixx + iyy >= izz and iyy + izz >= ixx and izz + ixx >= iyy
            # positive definite: leading minors
            assert ixx * iyy - ixy * ixy > 0
            det = (ixx * (iyy * izz - iyz * iyz)
                   - ixy * (ixy * izz - iyz * ixz)
                   + ixz * (ixy * iyz - iyy * ixz))
            assert det > 0


class TestTrustIsStated:
    def test_where_the_two_sources_agree_it_is_published(self):
        for aid in ("fr5", "fr10", "fr20", "fr30", "fr3-wms", "fr5-wml"):
            d = dyn.DYNAMICS[aid]
            assert d.trust == ref.PUBLISHED
            assert d.conflicts == ()

    def test_a_differing_digit_is_noted_not_hidden(self):
        """Manual 364.4 mm, FAIRINO's URDF 360.4 mm for the FR16's upper
        arm. The manual's is taken; the other is shown."""
        d = dyn.DYNAMICS["fr16"]
        assert d.links[1].com_dh_mm[0] == 364.4
        assert d.trust == ref.PUBLISHED
        assert any("360.4" in n for n in d.notes)

    @pytest.mark.parametrize("aid", ["fr3-wml", "fr5-c"])
    def test_where_the_masses_differ_it_is_a_conflict(self, aid):
        d = dyn.DYNAMICS[aid]
        assert d.trust == ref.CONFLICT
        assert d.conflicts, "both sets of numbers must be shown"

    def test_nothing_here_was_measured_by_this_project(self):
        assert all(d.trust != ref.MEASURED for d in dyn.DYNAMICS.values())


class TestTheWholeArm:
    @pytest.mark.parametrize("aid, links_kg, with_base_kg, catalogue_kg", [
        ("fr5", 20.91, 22.53, 22),
        ("fr10", 38.99, 39.73, 40),
        ("fr20", 83.39, 92.64, 85),
        ("fr30", 75.30, 84.55, 85),
    ])
    def test_the_links_add_up_to_about_the_catalogue_weight(
            self, aid, links_kg, with_base_kg, catalogue_kg):
        """Not exact, and the FR20 is 9 % over. Close enough to show the
        masses are each model's own and not placeholders."""
        t = dyn.describe(aid)["totals"]
        assert t["links_kg"] == pytest.approx(links_kg, abs=0.005)
        assert t["with_base_kg"] == pytest.approx(with_base_kg, abs=0.005)
        assert t["catalogue_weight_kg"] == catalogue_kg
        assert abs(t["with_base_kg"] - catalogue_kg) / catalogue_kg < 0.10

    def test_a_total_keeps_every_printed_digit(self):
        """The FR5's links weigh 20.91 kg and its base 1.6185 kg, so the
        arm weighs 22.5285 kg. Rounded to three decimals that is a tie, and
        it came out as 22.528 on Python 3.11 and 22.529 on 3.12, whose
        sum() adds floats another way. The data file was stale on one of
        them."""
        t = dyn.totals("fr5")
        assert t["links_kg"] == 20.91
        assert t["with_base_kg"] == 22.5285

    def test_a_base_printed_to_five_decimals_is_not_cut_short(self):
        """FR10: 11.97 + 19.59 + 3.7 + 1.69 + 1.69 + 0.35 = 38.99 kg of
        links on a 0.73775 kg base."""
        assert dyn.totals("fr10")["with_base_kg"] == 39.72775


class TestAUrdfASimulatorCanUse:
    def test_without_asking_there_are_no_inertials(self):
        assert "<inertial>" not in ref.urdf("fr5")

    def test_each_moving_link_gets_mass_centre_and_tensor(self):
        root = ET.fromstring(ref.urdf("fr5", dynamics="published"))
        links = {ln.get("name"): ln for ln in root.findall("link")}
        ine = links["j2_link"].find("inertial")
        assert float(ine.find("mass").get("value")) == 10.08
        # -212.53 mm, 0, 121.2 mm, in metres
        assert ine.find("origin").get("xyz") == "-0.212530 0.000000 0.121200"
        assert ine.find("origin").get("rpy") == "0 0 0"
        it = ine.find("inertia")
        assert float(it.get("ixx")) == pytest.approx(0.02060496)
        assert float(it.get("iyy")) == pytest.approx(0.43899432)
        for n in range(1, 7):
            assert links[f"j{n}_link"].find("inertial") is not None

    def test_the_wrist_tensor_is_the_turned_one(self):
        root = ET.fromstring(ref.urdf("fr5", dynamics="published"))
        ine = next(ln for ln in root.findall("link")
                   if ln.get("name") == "j1_link").find("inertial")
        it = ine.find("inertia")
        assert float(it.get("iyy")) == pytest.approx(0.00932449)
        assert float(it.get("izz")) == pytest.approx(0.0077422)

    def test_effort_limits_are_fairinos_simulation_values(self):
        """332 N m on the three big joints of an FR5 and 63 N m on the
        wrist, from FAIRINO's Gazebo package. Without them a simulator reads
        effort 0 as 'no torque allowed'."""
        root = ET.fromstring(ref.urdf("fr5", dynamics="published"))
        eff = [float(j.find("limit").get("effort"))
               for j in root.findall("joint") if j.get("type") == "revolute"]
        assert eff == [332.0, 332.0, 332.0, 63.0, 63.0, 63.0]

    def test_the_document_says_where_the_dynamics_come_from(self):
        body = ref.urdf("fr5", dynamics="published")
        head = body.split("<robot")[0]
        assert "table 2.4-5" in head
        assert "fairino_gazebo" in head
        assert "NOT measured" in head

    def test_a_model_whose_sources_disagree_is_refused(self):
        with pytest.raises(ValueError, match="disagree"):
            ref.urdf("fr5-c", dynamics="published")

    def test_a_model_with_no_published_dynamics_is_refused(self):
        with pytest.raises(ValueError, match="FR3-MT"):
            ref.urdf("fr3-mt", dynamics="published")

    def test_an_unknown_mode_is_refused(self):
        with pytest.raises(ValueError, match="dynamics"):
            ref.urdf("fr5", dynamics="guessed")

    def test_in_the_base_frame_each_centre_of_mass_is_inside_the_arm(self):
        """End to end through the document itself: the joint origins and the
        inertial origins have to agree with each other, not only each be
        right alone. All joints at zero, the FR5 lies stretched along -x.

        By hand. Twists add up about x: +90 deg after joint 2, 180 deg after
        joint 5, back to +90 deg after joint 6. Joint 2 sits at (0, 0, 152),
        joint 6 at (-820, -102, 50), the flange at (-820, -202, 50).

        Upper arm: (-212.53, 0, 121.2) turned +90 deg about x is
        (-212.53, -121.2, 0); from joint 2 that is (-212.53, -121.2, 152).
        Last link: (0.93, 0.81, 79.95) turned +90 deg is (0.93, -79.95,
        0.81); from joint 6 that is (-819.07, -181.95, 50.81), which is
        20 mm behind the flange face, inside the flange."""
        root = ET.fromstring(ref.urdf("fr5", dynamics="published"))
        com_mm = _centres_of_mass_at_zero(root)
        assert com_mm["j2_link"] == pytest.approx((-212.53, -121.2, 152.0),
                                                  abs=1e-3)
        assert com_mm["j6_link"] == pytest.approx((-819.07, -181.95, 50.81),
                                                  abs=1e-3)
        # The arm runs from x = 0 to x = -820 and its housings are about
        # 50 mm in radius, so no link can balance further out than that.
        # Unconverted, the upper arm would sit at x = +212.
        for x, _, _ in com_mm.values():
            assert -880.0 <= x <= 60.0

    def test_the_gravity_torque_at_the_shoulder_has_the_right_sign(self):
        """The arm stretched out level along -x (all joints zero), base
        upright. The upper arm, the forearm and the wrist are then all on
        the -x side of the shoulder axis, so their weight turns the shoulder
        one way. With FAIRINO's unconverted numbers the 10 kg upper arm sits
        on the +x side and pulls the other way.

        Moment about the shoulder axis (y of the base, through z = d1) is
        the sum of m g x. By hand for the upper arm alone, converted:
        10.08 kg * 9.81 * -0.21253 m = -21.02 N m."""
        root = ET.fromstring(ref.urdf("fr5", dynamics="published"))
        ine = next(ln for ln in root.findall("link")
                   if ln.get("name") == "j2_link").find("inertial")
        x = float(ine.find("origin").get("xyz").split()[0])
        m = float(ine.find("mass").get("value"))
        assert m * 9.81 * x == pytest.approx(-21.02, abs=0.01)

    @staticmethod
    def _shoulder_load_nm(root) -> float:
        """Sum of m g x over the links the shoulder carries, arm level."""
        com_mm = _centres_of_mass_at_zero(root)
        mass = {ln.get("name"): float(ln.find("inertial").find("mass")
                                      .get("value"))
                for ln in root.findall("link")
                if ln.find("inertial") is not None}
        return sum(mass[f"j{i}_link"] * 9.81 * com_mm[f"j{i}_link"][0] / 1e3
                   for i in range(2, 7))

    def test_what_the_shoulder_holds_with_the_arm_stretched_out(self):
        """docs/arms.md quotes these two numbers. FR5, all joints zero, by
        hand, mass times distance from the shoulder axis along x, in kg mm:

            link 2   10.08 * -212.53            = -2142.30
            link 3    2.71 * (-425 - 272.38)    = -1889.90
            link 4    1.56 * (-820 + 0.05)      = -1279.12
            link 5    1.56 * (-820 - 0.05)      = -1279.28
            link 6    0.36 * (-820 + 0.93)      =  -294.87
                                                  --------
                                                  -6885.47  -> -67.55 N m

        With the manual's numbers left in the link frames, links 2 and 3
        change: 10.08 * 212.47 = +2141.70 and 2.71 * (-425 + 122.62) =
        -819.45. The sum is -1531.02 kg mm -> -15.02 N m."""
        root = ET.fromstring(ref.urdf("fr5", dynamics="published"))
        assert self._shoulder_load_nm(root) == pytest.approx(-67.55, abs=0.01)
        links = {ln.get("name"): ln for ln in root.findall("link")}
        for i, link in enumerate(dyn.DYNAMICS["fr5"].links):
            x, y, z = (v / 1000.0 for v in link.com_dh_mm)
            links[f"j{i + 1}_link"].find("inertial").find("origin").set(
                "xyz", f"{x:.6f} {y:.6f} {z:.6f}")
        assert self._shoulder_load_nm(root) == pytest.approx(-15.02, abs=0.01)


class TestOverHttp:
    def test_one_arm_carries_its_dynamics(self, fake):
        with _client(fake) as c:
            d = c.get("/api/v1/arms/fr5").json()["dynamics"]
            assert d["trust"] == "published"
            assert d["links"][1]["mass_kg"] == 10.08
            assert d["links"][1]["com_dh_mm"] == [212.47, 0.0, 121.2]
            assert d["links"][1]["com_link_mm"] == pytest.approx(
                [-212.53, 0.0, 121.2])
            assert d["effort_nm"] == [332.0, 332.0, 332.0, 63.0, 63.0, 63.0]

    def test_an_arm_without_dynamics_says_none(self, fake):
        with _client(fake) as c:
            assert c.get("/api/v1/arms/fr3-mt").json()["dynamics"] is None

    def test_the_urdf_route_takes_dynamics(self, fake):
        with _client(fake) as c:
            r = c.get("/api/v1/arms/fr10/urdf?dynamics=published")
            assert r.status_code == 200
            assert r.text.count("<inertial>") == 7      # base and six links
            assert "<inertial>" not in c.get("/api/v1/arms/fr10/urdf").text

    def test_a_refusal_is_422_with_the_reason(self, fake):
        with _client(fake) as c:
            r = c.get("/api/v1/arms/fr5-c/urdf?dynamics=published")
            assert r.status_code == 422
            assert "disagree" in r.json()["detail"]
            assert c.get("/api/v1/arms/fr5/urdf?dynamics=x").status_code == 422


class TestThePublishedDataFile:
    """docs/data/fairino-arms.json, read the way another project would:
    with json and nothing from fws."""

    @staticmethod
    def _arms():
        import json
        import pathlib
        path = (pathlib.Path(__file__).resolve().parent.parent
                / "docs" / "data" / "fairino-arms.json")
        return {a["arm"]: a for a in json.loads(path.read_text())["arms"]}

    def test_it_carries_both_frames_for_every_link(self):
        link = self._arms()["fr5"]["dynamics"]["links"][1]
        assert link["mass_kg"] == 10.08
        assert link["com_dh_mm"] == [212.47, 0.0, 121.2]
        assert link["com_link_mm"] == [-212.53, 0.0, 121.2]

    def test_a_model_without_dynamics_is_null_not_missing(self):
        arms_ = self._arms()
        assert "dynamics" in arms_["fr3-mt"]
        assert arms_["fr3-mt"]["dynamics"] is None

    @pytest.mark.parametrize("aid", ["fr3", "fr10", "fr20", "fr5-wml"])
    def test_a_reader_can_do_the_conversion_from_the_file_alone(self, aid):
        """The rule the file states, applied to the file's own numbers:
        p_link = (a, 0, d) + Rx(alpha) p_dh, with a, d and alpha from the
        same arm's kinematics.dh rows."""
        arm = self._arms()[aid]
        for row, link in zip(arm["kinematics"]["dh"],
                             arm["dynamics"]["links"], strict=True):
            x, y, z = _rx(row["alpha_rad"], link["com_dh_mm"])
            want = (row["a_mm"] + x, y, row["d_mm"] + z)
            assert link["com_link_mm"] == pytest.approx(want, abs=1e-3)

    def test_the_units_are_stated(self):
        import json
        import pathlib
        path = (pathlib.Path(__file__).resolve().parent.parent
                / "docs" / "data" / "fairino-arms.json")
        units = json.loads(path.read_text())["units"]
        assert units["mass"] == "kg"
        assert units["centre_of_mass"] == "mm"
        assert units["inertia"] == "kg m^2"
        assert units["effort"] == "N m"


class TestThePage:
    """docs/arms.md: the tables a person reads. Written by
    tools/gen_arm_data.py from the same module the gateway serves."""

    @staticmethod
    def _page():
        import pathlib
        return (pathlib.Path(__file__).resolve().parent.parent
                / "docs" / "arms.md").read_text()

    def _block(self, name):
        page = self._page()
        a = page.index(f"<!-- {name}:begin")
        return page[a:page.index(f"<!-- {name}:end -->")]

    def test_the_masses_add_up_in_the_table(self):
        """FR5 by hand: 4.64 + 10.08 + 2.71 + 1.56 + 1.56 + 0.36 = 20.91,
        and 22.53 with the 1.6185 kg base. The catalogue says 22, and
        22.53 / 22 = 1.024."""
        assert ("| FR5 | 1.6185 | 4.64 | 10.08 | 2.71 | 1.56 | 1.56 | 0.36 "
                "| 20.91 | 22.53 | 22 | +2.4 % | published |"
                ) in self._block("arms-masses")

    def test_the_heaviest_arm_too(self):
        """FR20 by hand: 20.79 + 42.84 + 9.88 + 4.64 + 4.64 + 0.6 = 83.39,
        and 92.64 with the 9.2502 kg base. 92.64 / 85 = 1.090."""
        assert ("| FR20 | 9.2502 | 20.79 | 42.84 | 9.88 | 4.64 | 4.64 | 0.6 "
                "| 83.39 | 92.64 | 85 | +9.0 % | published |"
                ) in self._block("arms-masses")

    def test_an_arm_lighter_than_its_catalogue_weight_shows_a_minus(self):
        """FR3 by hand, from the row as printed: 13.73 / 15 = 0.9153."""
        row = next(line for line in self._block("arms-masses").splitlines()
                   if line.startswith("| FR3 |"))
        assert row.split("|")[12].strip() == "-8.5 %"

    def test_a_model_the_catalogue_does_not_weigh_says_so(self):
        row = next(line for line in self._block("arms-masses").splitlines()
                   if line.startswith("| FR3-C |"))
        assert row.split("|")[11].strip() == "not catalogued"
        assert row.split("|")[12].strip() == ""

    def test_a_model_with_no_table_in_the_manual_has_no_row(self):
        assert "| FR3-MT |" not in self._block("arms-masses")

    def test_the_fr5_shows_both_frames_side_by_side(self):
        block = self._block("arms-frames")
        assert ("| 2 | (212.47, 0, 121.2) | (-212.53, 0, 121.2) | 425 mm |"
                ) in block
        assert ("| 4 | (0.05, -2.33, 14.68) | (0.05, -14.68, 99.67) "
                "| 85.9 mm |") in block
        assert ("| 6 | (0.93, 0.81, -20.05) | (0.93, 0.81, 79.95) | 100 mm |"
                ) in block

    def test_the_effort_limits_are_listed_per_model(self):
        block = self._block("arms-effort")
        assert "| FR20 | 1400 | 1400 | 635 | 332 | 332 | 332 |" in block
        assert "| FR5 | 332 | 332 | 332 | 63 | 63 | 63 |" in block

    def test_a_conflict_is_spelt_out_with_both_sets(self):
        block = self._block("arms-dynamics-open")
        assert "**FR5-C**" in block
        assert "1.76, 3.98, 2.08, 1.33, 1.33" in block
        assert "2.19, 5.05, 2.29, 1.53, 1.53" in block

    def test_a_weight_that_does_not_add_up_is_said(self):
        assert "92.6 kg; the catalogue says 85 kg" in self._block(
            "arms-dynamics-open")
