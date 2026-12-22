"""`fws --check-urdf`: somebody else's URDF of an FR arm, held against the
reference.

FAIRINO's own files, and the forks of them, describe the right robot with the
wrong inertials: each link's centre of mass is the manual's number, which is
in the link's DH frame, written into the URDF link frame without conversion.
This check finds that in any file, and says by how much.

The fixtures are FWS's own document, edited the way FAIRINO's files are
wrong. No vendor file is in the repository.
"""
from __future__ import annotations

import struct
import xml.etree.ElementTree as ET

import pytest

from fws import arm_dynamics as dyn
from fws import arm_reference as ref
from fws import cli, urdf_check


def _own(aid="fr5") -> ET.Element:
    return ET.fromstring(ref.urdf(aid, visuals="none", dynamics="published"))


def _paste_in_the_manuals_numbers(root: ET.Element, aid="fr5") -> None:
    """What FAIRINO's files do: the DH-frame centre of mass, as printed,
    in the link frame."""
    links = {ln.get("name"): ln for ln in root.findall("link")}
    for i, link in enumerate(dyn.DYNAMICS[aid].links):
        x, y, z = (v / 1000.0 for v in link.com_dh_mm)
        links[f"j{i + 1}_link"].find("inertial").find("origin").set(
            "xyz", f"{x:.6f} {y:.6f} {z:.6f}")


def _write(tmp_path, root: ET.Element, name="arm.urdf"):
    d = tmp_path / "pkg" / "urdf"
    d.mkdir(parents=True, exist_ok=True)
    path = d / name
    path.write_text(ET.tostring(root, encoding="unicode"))
    return path


def _box_stl(path, lo_mm, hi_mm) -> None:
    """A binary STL of an axis-aligned box, in metres as ROS meshes are."""
    (x0, y0, z0), (x1, y1, z1) = ([v / 1000.0 for v in lo_mm],
                                  [v / 1000.0 for v in hi_mm])
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5),
             (0, 5, 4), (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6),
             (3, 0, 4), (3, 4, 7)]
    data = bytearray(b"\0" * 80) + struct.pack("<I", len(faces))
    for a, b, c in faces:
        data += struct.pack("<12fH", 0, 0, 0, *v[a], *v[b], *v[c], 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(data))


def _give_the_upper_arm_a_mesh(tmp_path, root: ET.Element) -> None:
    """The FR5's upper arm runs from the shoulder to the elbow, 425 mm
    along -x, and stands 60 to 203 mm off along its joint axis."""
    _box_stl(tmp_path / "pkg" / "meshes" / "j2.STL",
             (-483, -58, 60), (58, 58, 203))
    link = next(ln for ln in root.findall("link")
                if ln.get("name") == "j2_link")
    col = ET.SubElement(link, "collision")
    geo = ET.SubElement(col, "geometry")
    ET.SubElement(geo, "mesh", filename="package://pkg/meshes/j2.STL")


class TestAGoodFile:
    def test_fws_own_document_has_nothing_to_report(self, tmp_path):
        rep = urdf_check.check(_write(tmp_path, _own()), "fr5")
        assert rep.problems() == 0
        assert rep.lengths == []
        assert len(rep.inertials) == 6
        assert all(f.off_by_mm < 0.01 for f in rep.inertials)
        assert not any(f.is_unconverted_dh for f in rep.inertials)

    @pytest.mark.parametrize("aid", ["fr3", "fr10", "fr20", "fr30"])
    def test_for_every_size(self, tmp_path, aid):
        rep = urdf_check.check(_write(tmp_path, _own(aid)), aid)
        assert rep.problems() == 0


class TestWhereTheArmStands:
    def test_an_arm_bolted_somewhere_in_a_world_is_the_same_arm(
            self, tmp_path):
        """FAIRINO's Gazebo files hang the base on a `world` link. Someone
        else's cell has it a metre along and turned to face the other way.
        Neither is the arm's business."""
        root = _own()
        ET.SubElement(root, "link", name="world")
        j = ET.SubElement(root, "joint", name="bolted", type="fixed")
        ET.SubElement(j, "parent", link="world")
        ET.SubElement(j, "child", link="base_link")
        ET.SubElement(j, "origin", xyz="1.0 -0.5 0.75", rpy="0 0 3.14159265")
        rep = urdf_check.check(_write(tmp_path, root), "fr5")
        assert rep.fits is True
        assert rep.problems() == 0
        assert rep.lengths == []


def _fixed(root, name, parent, child, xyz="0 0 0"):
    if not any(ln.get("name") == child for ln in root.findall("link")):
        ET.SubElement(root, "link", name=child)
    j = ET.SubElement(root, "joint", name=name, type="fixed")
    ET.SubElement(j, "parent", link=parent)
    ET.SubElement(j, "child", link=child)
    ET.SubElement(j, "origin", xyz=xyz, rpy="0 0 0")


class TestACellAroundTheArm:
    """An integrator's file has more in it than the arm."""

    def test_a_table_beside_the_arm_is_not_the_arm(self, tmp_path):
        root = _own()
        ET.SubElement(root, "link", name="world")
        _fixed(root, "stands_on", "world", "base_link", "0 0 0.8")
        _fixed(root, "table_top", "world", "table", "0.5 0 0.8")
        rep = urdf_check.check(_write(tmp_path, root), "fr5")
        assert rep.problems() == 0 and rep.lengths == []

    def test_a_tool_tip_further_out_is_not_taken_for_the_flange(
            self, tmp_path):
        """The FR5's flange is 100 mm from the last joint. A tool tip
        200 mm beyond it does not make that 300."""
        root = _own()
        _fixed(root, "tip", "flange_link", "tcp", "0 0 0.2")
        rep = urdf_check.check(_write(tmp_path, root), "fr5")
        assert rep.lengths == []
        assert rep.problems() == 0

    def test_a_gripper_with_two_fingers_is_not_a_seventh_joint(
            self, tmp_path):
        root = _own()
        _fixed(root, "mount", "flange_link", "gripper", "0 0 0.01")
        for side in ("left", "right"):
            ET.SubElement(root, "link", name=f"{side}_finger")
            j = ET.SubElement(root, "joint", name=f"{side}_joint",
                              type="revolute")
            ET.SubElement(j, "parent", link="gripper")
            ET.SubElement(j, "child", link=f"{side}_finger")
            ET.SubElement(j, "origin", xyz="0 0.02 0.05", rpy="0 0 0")
            ET.SubElement(j, "axis", xyz="1 0 0")
        rep = urdf_check.check(_write(tmp_path, root), "fr5")
        assert rep.problems() == 0 and rep.lengths == []
        assert len(rep.inertials) == 6

    def test_two_arms_in_one_file_are_not_guessed_between(self, tmp_path):
        root = _own()
        other = _own()
        ET.SubElement(root, "link", name="world")
        _fixed(root, "left_stand", "world", "base_link")
        for el in list(other):
            if el.tag == "link":
                el.set("name", "b_" + el.get("name"))
            elif el.tag == "joint":
                el.set("name", "b_" + el.get("name"))
                for end in ("parent", "child"):
                    el.find(end).set("link", "b_" + el.find(end).get("link"))
            root.append(el)
        _fixed(root, "right_stand", "world", "b_base_link", "1 0 0")
        with pytest.raises(ValueError, match="2 chains of six"):
            urdf_check.check(_write(tmp_path, root), "fr5")


class TestTheManualsNumbersPastedIn:
    def test_every_link_is_found(self, tmp_path):
        root = _own()
        _paste_in_the_manuals_numbers(root)
        rep = urdf_check.check(_write(tmp_path, root), "fr5")
        assert rep.problems() == 6
        assert all(f.is_unconverted_dh for f in rep.inertials)

    def test_the_upper_arm_is_a_whole_link_length_out(self, tmp_path):
        """By hand: the manual says 212.47 mm, measured from the elbow end.
        Written into the frame at the shoulder it lands 212.47 mm on the
        wrong side; the right place is 212.53 mm on the other. 425 mm
        apart, which is the length of the link."""
        root = _own()
        _paste_in_the_manuals_numbers(root)
        f = urdf_check.check(_write(tmp_path, root), "fr5").inertials[1]
        assert f.link == 2 and f.name == "j2_link"
        assert f.written_mm == pytest.approx((212.47, 0.0, 121.2), abs=1e-3)
        assert f.expected_mm == pytest.approx((-212.53, 0.0, 121.2), abs=1e-3)
        assert f.off_by_mm == pytest.approx(425.0, abs=1e-3)

    def test_the_last_link_is_out_by_the_flange_distance(self, tmp_path):
        root = _own()
        _paste_in_the_manuals_numbers(root)
        f = urdf_check.check(_write(tmp_path, root), "fr5").inertials[5]
        assert f.off_by_mm == pytest.approx(100.0, abs=1e-3)

    def test_the_report_says_it_in_one_line(self, tmp_path):
        root = _own()
        _paste_in_the_manuals_numbers(root)
        text = urdf_check.check(_write(tmp_path, root), "fr5").text()
        assert "6 of 6" in text
        assert "DH frame" in text
        assert "425.0 mm" in text


class TestAgainstTheLinksOwnShape:
    def test_pasted_in_it_is_outside_the_link(self, tmp_path):
        root = _own()
        _paste_in_the_manuals_numbers(root)
        _give_the_upper_arm_a_mesh(tmp_path, root)
        f = urdf_check.check(_write(tmp_path, root), "fr5").inertials[1]
        assert f.inside_own_mesh is False
        assert f.expected_inside_own_mesh is True

    def test_converted_it_is_inside(self, tmp_path):
        root = _own()
        _give_the_upper_arm_a_mesh(tmp_path, root)
        f = urdf_check.check(_write(tmp_path, root), "fr5").inertials[1]
        assert f.inside_own_mesh is True

    def test_a_link_with_no_readable_mesh_says_unknown(self, tmp_path):
        f = urdf_check.check(_write(tmp_path, _own()), "fr5").inertials[1]
        assert f.inside_own_mesh is None

    def test_a_mesh_path_that_climbs_out_of_the_package_is_not_opened(
            self, tmp_path):
        """The file names come from a URDF someone else wrote."""
        root = _own()
        _give_the_upper_arm_a_mesh(tmp_path, root)
        (tmp_path / "secret.STL").write_bytes(b"x" * 200)
        mesh = next(root.iter("mesh"))
        mesh.set("filename", "package://pkg/../../secret.STL")
        f = urdf_check.check(_write(tmp_path, root), "fr5").inertials[1]
        assert f.inside_own_mesh is None


class TestANumberThatIsNearlyTheManuals:
    """fairino16_v6.urdf has 360.4 mm for the upper arm where the manual
    prints 364.4. One of the two is a typing slip; either way it is a
    DH-frame number in a link frame."""

    def _file(self, tmp_path):
        assert dyn.DYNAMICS["fr16"].links[1].com_dh_mm[0] == 364.4
        root = _own("fr16")
        _paste_in_the_manuals_numbers(root, "fr16")
        links = {ln.get("name"): ln for ln in root.findall("link")}
        o = links["j2_link"].find("inertial").find("origin")
        _, y, z = o.get("xyz").split()
        o.set("xyz", f"0.360400 {y} {z}")
        return urdf_check.check(_write(tmp_path, root), "fr16")

    def test_it_is_not_called_the_manuals_number(self, tmp_path):
        f = self._file(tmp_path).inertials[1]
        assert f.is_unconverted_dh is False
        assert f.manual_gap_mm == pytest.approx(4.0, abs=1e-3)

    def test_the_report_counts_it_apart(self, tmp_path):
        text = self._file(tmp_path).text()
        assert "5 of 6 are the manual's numbers" in text
        assert "4.0 mm from the manual's number" in text

    def test_a_converted_value_is_nowhere_near_the_manuals(self, tmp_path):
        """By hand, FR5 upper arm: the manual's 212.47 and the converted
        -212.53 are 425 mm apart."""
        f = urdf_check.check(_write(tmp_path, _own()), "fr5").inertials[1]
        assert f.manual_gap_mm == pytest.approx(425.0, abs=1e-3)


class TestTheSameNumberReadInTheDhFrame:
    """Needs no manual: only the file and its own mesh."""

    def test_pasted_in_it_is_inside_once_converted(self, tmp_path):
        root = _own()
        _paste_in_the_manuals_numbers(root)
        _give_the_upper_arm_a_mesh(tmp_path, root)
        f = urdf_check.check(_write(tmp_path, root), "fr5").inertials[1]
        assert f.inside_own_mesh is False
        assert f.as_dh_inside_own_mesh is True

    def test_a_right_value_converted_again_leaves_the_link(self, tmp_path):
        """By hand: -212.53 read from the elbow end is 637.53 mm from the
        shoulder, and the link ends at 483."""
        root = _own()
        _give_the_upper_arm_a_mesh(tmp_path, root)
        f = urdf_check.check(_write(tmp_path, root), "fr5").inertials[1]
        assert f.inside_own_mesh is True
        assert f.as_dh_inside_own_mesh is False

    def test_the_report_says_both(self, tmp_path):
        root = _own()
        _paste_in_the_manuals_numbers(root)
        _give_the_upper_arm_a_mesh(tmp_path, root)
        text = urdf_check.check(_write(tmp_path, root), "fr5").text()
        assert "As written, 1 of 1" in text
        assert "Read as DH-frame values and converted, 1 of 1" in text

    def test_a_file_that_is_right_is_not_told_about_the_other_reading(
            self, tmp_path):
        """Every centre of mass is inside its link as written, so there is
        nothing for the DH-frame reading to explain."""
        root = _own()
        _give_the_upper_arm_a_mesh(tmp_path, root)
        text = urdf_check.check(_write(tmp_path, root), "fr5").text()
        assert "As written, 0 of 1 are outside" in text
        assert "Read as DH-frame values" not in text


def _set_tensor(root, link, ixx, iyy, izz, ixy=0.0, ixz=0.0, iyz=0.0):
    el = next(ln for ln in root.findall("link")
              if ln.get("name") == link).find("inertial").find("inertia")
    for k, v in (("ixx", ixx), ("ixy", ixy), ("ixz", ixz), ("iyy", iyy),
                 ("iyz", iyz), ("izz", izz)):
        el.set(k, f"{v:.10g}")


def _paste_in_the_published_tensors(root, aid="fr5"):
    """What FAIRINO's files do: the tensor as printed, about the DH frame's
    axes, in a link frame whose axes are turned a quarter from them."""
    for i, link in enumerate(dyn.DYNAMICS[aid].links):
        ixx, ixy, ixz, iyy, iyz, izz = link.inertia_dh
        _set_tensor(root, f"j{i + 1}_link", ixx, iyy, izz, ixy, ixz, iyz)


class TestInertiaTensors:
    """Links 1, 4 and 5 of an FR arm have a DH frame turned a quarter about
    x from the link frame. On links 2, 3 and 6 the two have the same axes,
    and there is nothing to turn."""

    def test_fws_own_tensors_are_in_the_link_frame(self, tmp_path):
        rep = urdf_check.check(_write(tmp_path, _own()), "fr5")
        assert [f.tensor_is_unrotated_dh for f in rep.inertials] == [
            False, None, None, False, False, None]
        assert rep.problems() == 0

    def test_the_published_tensor_as_printed_is_found(self, tmp_path):
        root = _own()
        _paste_in_the_published_tensors(root)
        rep = urdf_check.check(_write(tmp_path, root), "fr5")
        assert [f.tensor_is_unrotated_dh for f in rep.inertials] == [
            True, None, None, True, True, None]
        assert rep.problems() == 3
        assert "3 of 3" in rep.text()

    def test_a_tensor_of_the_files_own_is_not_called_wrong(self, tmp_path):
        """Someone who weighed their own links is not told off for it."""
        root = _own()
        _set_tensor(root, "j4_link", 0.02, 0.03, 0.04)
        rep = urdf_check.check(_write(tmp_path, root), "fr5")
        assert rep.inertials[3].tensor_is_unrotated_dh is False
        assert rep.problems() == 0

    # A uniform box of 40 x 60 x 100 mm, by hand:
    #   ixx : iyy : izz = 60^2+100^2 : 40^2+100^2 : 40^2+60^2
    #                   = 13600 : 11600 : 5200
    # so the moments rise z, y, x. A quarter turn about x swaps y and z.
    def _wrist_with_a_box(self, tmp_path, root):
        _box_stl(tmp_path / "pkg" / "meshes" / "j4.STL",
                 (-20, -30, 50), (20, 30, 150))
        link = next(ln for ln in root.findall("link")
                    if ln.get("name") == "j4_link")
        col = ET.SubElement(link, "collision")
        geo = ET.SubElement(col, "geometry")
        ET.SubElement(geo, "mesh", filename="package://pkg/meshes/j4.STL")

    def test_a_tensor_in_the_link_frame_agrees_with_the_links_shape(
            self, tmp_path):
        root = _own()
        self._wrist_with_a_box(tmp_path, root)
        _set_tensor(root, "j4_link", 13600e-7, 11600e-7, 5200e-7)
        f = urdf_check.check(_write(tmp_path, root), "fr5").inertials[3]
        assert f.tensor_matches_mesh_as_written is True
        assert f.tensor_matches_mesh_as_dh is False

    def test_a_tensor_in_the_dh_frame_agrees_only_once_turned(
            self, tmp_path):
        root = _own()
        self._wrist_with_a_box(tmp_path, root)
        _set_tensor(root, "j4_link", 13600e-7, 5200e-7, 11600e-7)
        rep = urdf_check.check(_write(tmp_path, root), "fr5")
        f = rep.inertials[3]
        assert f.tensor_matches_mesh_as_written is False
        assert f.tensor_matches_mesh_as_dh is True
        assert "0 of 1 as written and on 1 of 1 read in the DH frame" \
            in rep.text()

    def test_a_tensor_written_in_a_turned_inertial_frame_is_turned_back(
            self, tmp_path):
        """URDF lets the inertial have its own orientation. The same box,
        with the inertial frame a quarter turn about x from the link: the
        y and z moments change places in what is written, and the body is
        still the same body."""
        root = _own()
        self._wrist_with_a_box(tmp_path, root)
        _set_tensor(root, "j4_link", 13600e-7, 5200e-7, 11600e-7)
        ine = next(ln for ln in root.findall("link")
                   if ln.get("name") == "j4_link").find("inertial")
        ine.find("origin").set("rpy", "1.5707963268 0 0")
        f = urdf_check.check(_write(tmp_path, root), "fr5").inertials[3]
        assert f.tensor_matches_mesh_as_written is True
        assert f.tensor_matches_mesh_as_dh is False

    def test_where_the_two_frames_share_axes_the_shape_says_nothing(
            self, tmp_path):
        root = _own()
        _give_the_upper_arm_a_mesh(tmp_path, root)
        f = urdf_check.check(_write(tmp_path, root), "fr5").inertials[1]
        assert f.tensor_matches_mesh_as_written is None
        assert f.tensor_matches_mesh_as_dh is None

    def test_a_mesh_that_is_not_a_closed_solid_says_nothing(self, tmp_path):
        root = _own()
        self._wrist_with_a_box(tmp_path, root)
        path = tmp_path / "pkg" / "meshes" / "j4.STL"
        data = bytearray(path.read_bytes())
        # One wall of the box removed: 10 triangles left of 12.
        data[80:84] = struct.pack("<I", 10)
        path.write_bytes(bytes(data[:84 + 50 * 10]))
        f = urdf_check.check(_write(tmp_path, root), "fr5").inertials[3]
        assert f.tensor_matches_mesh_as_written is None


class TestTheReportReadsWell:
    def test_a_fitted_length_is_shown_to_a_hundredth(self, tmp_path):
        """FAIRINO writes a right angle as 1.5708. The fit takes that up in
        the third decimal of a length, which the report does not print."""
        root = _own()
        for j in root.findall("joint"):
            o = j.find("origin")
            if o is not None and o.get("rpy"):
                o.set("rpy", " ".join(f"{float(v):.4f}"
                                      for v in o.get("rpy").split()))
        o = next(j for j in root.findall("joint")
                 if j.get("name") == "j5").find("origin")
        x, y, _ = o.get("xyz").split()
        o.set("xyz", f"{x} {y} 0.102100")
        text = urdf_check.check(_write(tmp_path, root), "fr5").text()
        assert "d4  102.1 fitted from the file, 102 in the reference" in text

    def test_with_no_centres_of_mass_compared_it_does_not_say_they_agree(
            self, tmp_path):
        root = ET.fromstring(ref.urdf("fr3-mt", visuals="none"))
        text = urdf_check.check(_write(tmp_path, root), "fr3-mt").text()
        assert "nothing to report: lengths agree with the reference" in text
        assert "centres of mass agree" not in text

    def test_a_mass_that_differs_from_the_manuals_is_shown(self, tmp_path):
        root = _own()
        link = next(ln for ln in root.findall("link")
                    if ln.get("name") == "j1_link")
        assert dyn.DYNAMICS["fr5"].links[0].mass_kg == 4.64
        link.find("inertial").find("mass").set("value", "5.0")
        rep = urdf_check.check(_write(tmp_path, root), "fr5")
        assert "mass 5 kg, manual 4.64 kg" in rep.text()
        assert rep.problems() == 0


class TestWhatTheReportOwnsUpTo:
    def test_with_no_mesh_to_read_it_says_the_shape_was_not_used(
            self, tmp_path):
        text = urdf_check.check(_write(tmp_path, _own()), "fr5").text()
        assert "no mesh could be read" in text

    def test_with_a_mesh_it_does_not(self, tmp_path):
        root = _own()
        _give_the_upper_arm_a_mesh(tmp_path, root)
        text = urdf_check.check(_write(tmp_path, root), "fr5").text()
        assert "no mesh could be read" not in text

    def test_a_chain_that_is_nearly_an_fr_arm_says_how_nearly(
            self, tmp_path):
        """FR3WMS.urdf sets the second joint 0.65 mm off the first one's
        axis. No FR length takes that up; the fit says what is left."""
        root = _own()
        o = next(j for j in root.findall("joint")
                 if j.get("name") == "j2").find("origin")
        _, y, z = o.get("xyz").split()
        o.set("xyz", f"0.000650 {y} {z}")
        rep = urdf_check.check(_write(tmp_path, root), "fr5")
        assert rep.fits is True
        assert 0.05 < rep.fit_rms_mm < 0.65
        assert "is not exactly an FR chain" in rep.text()

    def test_an_exact_chain_does_not(self, tmp_path):
        text = urdf_check.check(_write(tmp_path, _own()), "fr5").text()
        assert "is not exactly an FR chain" not in text


class TestLengths:
    def _stretch(self, root, joint, axis, metres):
        o = next(j for j in root.findall("joint")
                 if j.get("name") == joint).find("origin")
        xyz = o.get("xyz").split()
        xyz[axis] = f"{metres:.6f}"
        o.set("xyz", " ".join(xyz))

    def test_a_rounded_length_is_shown_but_is_not_a_problem(self, tmp_path):
        """FAIRINO's fairino5_v6.urdf: 395.01 for the forearm and 102.1 for
        the first wrist offset."""
        root = _own()
        self._stretch(root, "j4", 0, -0.39501)
        self._stretch(root, "j5", 2, 0.1021)
        rep = urdf_check.check(_write(tmp_path, root), "fr5")
        got = {f.name: (f.urdf_mm, f.reference_mm) for f in rep.lengths}
        assert got == {"a3": (395.01, 395.0), "d4": (102.1, 102.0)}
        assert rep.length_problems() == 0

    def test_three_millimetres_at_the_shoulder_is_a_problem(self, tmp_path):
        """An FR5 of an earlier generation stands 155 mm to its shoulder."""
        root = _own()
        self._stretch(root, "j2", 2, 0.155)
        rep = urdf_check.check(_write(tmp_path, root), "fr5")
        assert [(f.name, f.urdf_mm) for f in rep.lengths] == [("d1", 155.0)]
        assert rep.length_problems() == 1

    def test_a_file_that_is_not_this_kind_of_arm_says_so(self, tmp_path):
        """A twist of the wrong sign: no set of lengths fits it."""
        root = _own()
        o = next(j for j in root.findall("joint")
                 if j.get("name") == "j5").find("origin")
        o.set("rpy", "-1.5707963268 0 0")
        rep = urdf_check.check(_write(tmp_path, root), "fr5")
        assert rep.fits is False
        assert rep.problems() >= 1
        assert "does not fit" in rep.text()


class TestWhatItWillNotRead:
    def test_a_document_with_a_doctype(self, tmp_path):
        path = tmp_path / "x.urdf"
        path.write_text('<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "b">]>'
                        '<robot name="x"/>')
        with pytest.raises(ValueError, match="DOCTYPE"):
            urdf_check.check(path, "fr5")

    def test_a_doctype_hidden_in_another_encoding(self, tmp_path):
        """The parser would read UTF-16; a search of the bytes for
        "<!DOCTYPE" would not."""
        path = tmp_path / "x.urdf"
        path.write_bytes(
            ('<?xml version="1.0" encoding="utf-16"?>'
             '<!DOCTYPE r [<!ENTITY a "b">]><robot name="x"/>'
             ).encode("utf-16"))
        with pytest.raises(ValueError, match="UTF-8"):
            urdf_check.check(path, "fr5")

    def test_a_declared_encoding_cannot_hide_one_either(self, tmp_path):
        """Bytes that are valid UTF-8 and say they are something else."""
        path = tmp_path / "x.urdf"
        path.write_bytes(b'<?xml version="1.0" encoding="cp037"?>'
                         b'<robot name="x"/>')
        with pytest.raises(ValueError, match="six revolute"):
            urdf_check.check(path, "fr5")

    def test_a_number_that_is_not_one(self, tmp_path):
        root = _own()
        next(j for j in root.findall("joint")
             if j.get("name") == "j3").find("origin").set("xyz", "nan 0 0")
        with pytest.raises(ValueError, match="nan"):
            urdf_check.check(_write(tmp_path, root), "fr5")

    def test_a_mass_that_is_not_a_number(self, tmp_path):
        root = _own()
        next(ln for ln in root.findall("link") if ln.get("name") == "j1_link"
             ).find("inertial").find("mass").set("value", "heavy")
        with pytest.raises(ValueError, match="heavy"):
            urdf_check.check(_write(tmp_path, root), "fr5")

    def test_an_unknown_model(self, tmp_path):
        with pytest.raises(KeyError):
            urdf_check.check(_write(tmp_path, _own()), "fr99")

    def test_a_model_with_no_published_dynamics_gets_lengths_only(
            self, tmp_path):
        root = ET.fromstring(ref.urdf("fr3-mt", visuals="none"))
        rep = urdf_check.check(_write(tmp_path, root), "fr3-mt")
        assert rep.inertials == []
        assert rep.problems() == 0
        assert "no published dynamics" in rep.text()


class TestFromTheCommandLine:
    @pytest.fixture(autouse=True)
    def _no_gateway(self, monkeypatch):
        import uvicorn

        def never(*a, **k):
            raise AssertionError("the gateway was started")
        monkeypatch.setattr(uvicorn, "run", never)

    def test_a_clean_file_exits_0(self, tmp_path, capsys):
        path = _write(tmp_path, _own())
        assert cli.main(["--check-urdf", str(path), "--arm", "fr5"]) == 0
        assert "nothing to report" in capsys.readouterr().out

    def test_findings_exit_1_and_are_printed(self, tmp_path, capsys):
        root = _own()
        _paste_in_the_manuals_numbers(root)
        path = _write(tmp_path, root)
        assert cli.main(["--check-urdf", str(path), "--arm", "fr5"]) == 1
        assert "6 of 6" in capsys.readouterr().out

    def test_it_needs_to_be_told_which_arm(self, tmp_path, capsys):
        path = _write(tmp_path, _own())
        assert cli.main(["--check-urdf", str(path)]) == 2
        assert "--arm" in capsys.readouterr().err

    def test_an_unknown_arm_exits_2_with_the_known_ones(
            self, tmp_path, capsys):
        path = _write(tmp_path, _own())
        assert cli.main(["--check-urdf", str(path), "--arm", "fr99"]) == 2
        err = capsys.readouterr().err
        assert "fr99" in err and "fr5-wml" in err

    def test_a_file_it_will_not_read_exits_2_with_the_reason(
            self, tmp_path, capsys):
        path = tmp_path / "x.urdf"
        path.write_text('<!DOCTYPE r [<!ENTITY a "b">]><robot name="x"/>')
        assert cli.main(["--check-urdf", str(path), "--arm", "fr5"]) == 2
        assert "DOCTYPE" in capsys.readouterr().err

    def test_a_missing_file_exits_2(self, tmp_path, capsys):
        assert cli.main(["--check-urdf", str(tmp_path / "no.urdf"),
                         "--arm", "fr5"]) == 2
        assert "no.urdf" in capsys.readouterr().err
