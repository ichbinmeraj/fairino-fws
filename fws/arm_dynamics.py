"""Link masses, centres of mass and inertia for the FR arms.

WHY. fws/arm_reference.py says where every joint of every FR arm is. A
simulator, a gravity model or a payload check also needs to know what each
link weighs and where that weight sits. FAIRINO publishes both, in two
places that share one mistake.

WHAT FAIRINO PUBLISHES. The user manual prints, per link, a mass and a
centre of mass, in the same table as the link's DH parameters. The URDF
files in FAIRINO's Gazebo package repeat those numbers and add an inertia
tensor per link.

THE FRAME. The manual does not say which frame its centres of mass are in.
This module reads them in each link's DH frame, because that is the one
reading that puts every centre of mass inside the link it belongs to. With
the manual's convention (standard, distal DH) frame i is fixed to link i and
sits at the FAR end of it, on the axis of joint i + 1. A URDF link frame is
fixed to the same link and sits at the NEAR end, on the axis of joint i. So
a number from the manual has to be carried from one frame to the other:

    p_link = (a_i, 0, d_i) + Rx(alpha_i) p_dh
    I_link = Rx(alpha_i) I_dh Rx(alpha_i)^T

FAIRINO's URDF files do not do this. They place the manual's numbers in
the link frame as they are. For the upper arm of an FR5 that is +212 mm
along x, when the link itself runs from 0 to -425 mm: the centre of mass
ends up outside the link, on the far side of the shoulder. docs/arms.md has
the evidence (each number tested against the link's own mesh) and
`fws --check-urdf` (fws/urdf_check.py) repeats it on a clone of FAIRINO's
files.

TRUST. Nothing here was measured by this project. PUBLISHED means the
manual and the Gazebo package give the same masses and, to a few
millimetres, the same centres of mass. CONFLICT means they do not; both
are shown and no inertials are written for that model.

Stdlib only.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from . import arm_reference as ref
from . import arms

GAZEBO_REPO = "https://github.com/FAIR-INNOVATION/fairino_gazebo"
GAZEBO_COMMIT = "4dd54d3"
GAZEBO_DATE = "2026-08-25"
GAZEBO_LICENCE = ("Each package manifest in that repository states "
                  "Apache-2.0; the repository has no licence file "
                  "(read 2026-12-22).")

Vec3 = tuple[float, float, float]
Tensor = tuple[float, float, float, float, float, float]


def _manual(table: str) -> str:
    return (f"FAIRINO Collaborative Robot User Manual 4.0.2, 'Robot brief "
            f"introduction', table {table} ({ref.MANUAL_URL}, read "
            f"{ref.MANUAL_READ}): link masses and centres of mass")


def _gazebo(path: str) -> str:
    return (f"FAIRINO's Gazebo package, {path} ({GAZEBO_REPO} at commit "
            f"{GAZEBO_COMMIT} of {GAZEBO_DATE}): inertia tensors, base link "
            f"and effort limits")


@dataclass(frozen=True)
class LinkDynamics:
    mass_kg: float          # the manual's
    com_dh_mm: Vec3         # the manual's, in the link's DH frame
    # (ixx, ixy, ixz, iyy, iyz, izz) in kg m^2 about the centre of mass, as
    # FAIRINO's Gazebo URDF prints them: in the DH frame's axes.
    inertia_dh: Tensor


@dataclass(frozen=True)
class BaseLink:
    """The fixed base. Only the Gazebo URDF describes it; its numbers are
    already in the base frame, which is the same in both conventions."""

    mass_kg: float
    com_mm: Vec3
    inertia: Tensor


@dataclass(frozen=True)
class ArmDynamics:
    id: str
    links: tuple[LinkDynamics, ...]
    base: BaseLink
    # What FAIRINO's Gazebo URDF allows each joint, N m. The package does
    # not say what the figure stands for; it is not a rating.
    effort_nm: tuple[float, ...]
    trust: str
    sources: tuple[str, ...]
    notes: tuple[str, ...] = ()
    conflicts: tuple[ref.Conflict, ...] = ()


_NOTES: dict[str, tuple[str, ...]] = {
    "fr3": ("Link 2's centre of mass: the manual prints 139.49 mm along x, "
            "the Gazebo URDF 139.39. The manual's is used.",),
    "fr3-c": ("Link 6's centre of mass: the manual prints (1.48, 1.54) mm "
              "in x and y, the Gazebo URDF (-1.48, -1.54). The manual's is "
              "used.",),
    "fr16": ("Link 2's centre of mass: the manual prints 364.4 mm along x, "
             "the Gazebo URDF 360.4. The manual's is used.",),
    "fr20": ("The links and base add up to 92.6 kg; the catalogue says "
             "85 kg.",),
}

_CONFLICTS: dict[str, tuple[ref.Conflict, ...]] = {
    "fr3-wml": (ref.Conflict(
        "mass of links 1 and 2, kg", (1.54, 3.49), (1.66, 3.74),
        "FAIRINO's Gazebo package, fr3wml_ros2_control/urdf/FR3WML.urdf",
        "The Gazebo URDF gives link 1 the FR3-WMS's mass and a centre of "
        "mass of (13.58, -0.06, 1.68) mm where the manual prints (-0.01, "
        "-14.27, 1.37). Four more centres of mass differ by a digit or a "
        "sign. With the manual's masses the arm adds up to 11.2 kg, and the "
        "catalogue says 11.25 kg, so the manual's are shown. The tensors "
        "below are the Gazebo URDF's and belong to its masses."),),
    "fr5-c": (ref.Conflict(
        "mass of links 1 to 5, kg", (1.76, 3.98, 2.08, 1.33, 1.33),
        (2.19, 5.05, 2.29, 1.53, 1.53),
        "FAIRINO's Gazebo package, fr5c_ros2_control/urdf/fr5c.urdf",
        "The two sources describe arms of 11.4 kg and 13.5 kg. Every "
        "centre of mass differs too. Nothing here says which is the FR5-C "
        "as built; the manual's are shown. The tensors below are the Gazebo "
        "URDF's and belong to its masses."),),
}


def _arm(aid: str, table: str, gazebo: str, *, base: tuple[Any, ...],
         effort: tuple[float, ...],
         links: tuple[tuple[Any, ...], ...]) -> ArmDynamics:
    conflicts = _CONFLICTS.get(aid, ())
    return ArmDynamics(
        aid,
        tuple(LinkDynamics(float(m), tuple(float(v) for v in com),
                           tuple(float(v) for v in tensor))
              for m, com, tensor in links),
        BaseLink(float(base[0]), tuple(float(v) for v in base[1]),
                 tuple(float(v) for v in base[2])),
        tuple(float(v) for v in effort),
        ref.CONFLICT if conflicts else ref.PUBLISHED,
        (_manual(table), _gazebo(gazebo)),
        _NOTES.get(aid, ()), conflicts)


# Generated once from the manual's tables and the Gazebo URDFs, then checked
# by hand against both. Masses in kg, centres of mass in mm, tensors in
# kg m^2.
DYNAMICS: dict[str, ArmDynamics] = {d.id: d for d in (
    _arm("fr3", "2.4-1", "fr3v6_ros2_control/urdf/fr3v6.urdf",
         base=(0.78393, (-0.4903, -0.4509, 32.527),
               (0.0013854, 1.1455e-05, -1.0642e-05,
                0.0013849, -9.7435e-06, 0.001977)),
         effort=(110.0, 110.0, 110.0, 63.0, 63.0, 63.0),
         links=(
             (2.24, (-0.05, -15.92, 2.26),
              (0.00303904, -3.46e-06, -1.029e-05,
               0.00223536, 8.62e-05, 0.00296223)),
             (4.94, (139.49, 0.0, 99.54),
              (0.0068126, 6.06e-06, -3.661e-05,
               0.09321437, 2.4e-07, 0.09150689)),
             (2.29, (58.99, 0.08, 12.99),
              (0.00263873, 2.077e-05, -0.00014132,
               0.02074603, -1.86e-06, 0.02039086)),
             (1.56, (0.05, -2.33, 14.67),
              (0.00162646, -2.85e-06, -3.48e-06,
               0.00158068, 6.122e-05, 0.00125531)),
             (1.56, (-0.05, 2.33, 14.67),
              (0.00162646, -2.85e-06, 3.48e-06,
               0.00158068, -6.122e-05, 0.00125531)),
             (0.36, (-0.55, -1.11, -20.05),
              (0.00023024, 2.3e-07, -5.8e-07,
               0.00023033, -1.16e-06, 0.0003593)),
         )),
    _arm("fr3-c", "2.4-4", "fr3c_ros2_control/urdf/fr3c.urdf",
         base=(0.60007, (-0.0154, 5.0006, 35.726),
               (0.00077666, 5.901e-07, 4.3886e-07,
                0.00066312, -1.924e-05, 0.00080686)),
         effort=(110.0, 110.0, 110.0, 63.0, 63.0, 63.0),
         links=(
             (1.69, (-0.16, -13.99, 1.53),
              (0.00230233, 7.96e-06, 9.88e-06,
               0.00172232, 3.216e-05, 0.00230714)),
             (3.73, (140.0, 0.0, 101.34),
              (0.00529686, 5.608e-05, 1.3e-07,
               0.07120429, 5e-08, 0.06998187)),
             (1.84, (63.24, 0.08, 11.04),
              (0.00224646, 2.55e-06, 7.65e-06,
               0.01764629, 7.5e-07, 0.01732032)),
             (1.2, (0.1, -2.03, 12.55),
              (0.00131806, -2.58e-06, -2.47e-06,
               0.00130342, -2.666e-05, 0.0009916)),
             (1.2, (-0.1, 2.03, 12.55),
              (0.00131806, -2.58e-06, 2.47e-06,
               0.00130342, 2.666e-05, 0.0009916)),
             (0.53, (1.48, 1.54, -17.9),
              (0.00033622, 1.16e-06, 5.1e-07,
               0.00033508, 8.9e-07, 0.00053494)),
         )),
    _arm("fr3-wms", "2.4-2", "fr3wms_ros2_control/urdf/FR3WMS.urdf",
         base=(1.9336, (0.4922, 0.4093, 32.944),
               (0.002444, 9.4101e-06, -8.0414e-06,
                0.0024444, -7.414e-06, 0.0030906)),
         effort=(110.0, 110.0, 110.0, 63.0, 63.0, 63.0),
         links=(
             (1.66, (-0.06, -13.58, 1.68),
              (0.00230485, 6.26e-06, -5.5e-06,
               0.00168404, 3.817e-05, 0.00229517)),
             (3.68, (140.11, 0.0, 101.71),
              (0.0052653, 1.585e-05, 5.1e-06,
               0.07015542, 0.0, 0.06885537)),
             (1.81, (63.49, 0.1, 10.94),
              (0.00221986, 1.642e-05, -4.24e-06,
               0.01731964, -1.44e-06, 0.01698749)),
             (1.18, (0.07, -2.18, 12.48),
              (0.00130393, -5.91e-06, -3.74e-06,
               0.0012786, 2.265e-05, 0.00096854)),
             (1.18, (-0.07, 2.18, 12.48),
              (0.00130393, -5.91e-06, 3.74e-06,
               0.0012786, -2.265e-05, 0.00096854)),
             (0.28, (1.81, 1.33, -20.41),
              (0.00018275, -6e-08, 7.3e-07,
               0.00018174, 1.24e-06, 0.00028661)),
         )),
    _arm("fr3-wml", "2.4-3", "fr3wml_ros2_control/urdf/FR3WML.urdf",
         base=(1.5602, (-0.0354, 1.8522, 36.159),
               (0.0019224, 9.1835e-06, 4.1178e-07,
                0.0017389, -5.5244e-05, 0.0020474)),
         effort=(110.0, 110.0, 110.0, 63.0, 63.0, 63.0),
         links=(
             (1.54, (-0.01, -14.27, 1.37),
              (0.00168404, -6.26e-06, -3.817e-05,
               0.00230485, -5.5e-06, 0.00229517)),
             (3.49, (212.5, 0.0, 101.43),
              (0.00540212, 2.992e-05, 0.0,
               0.1591512, 0.0, 0.1578415)),
             (2.0, (114.17, 0.08, 9.92),
              (0.00252748, 2.078e-05, -0.00020886,
               0.05042229, -1.34e-06, 0.05006986)),
             (1.17, (0.07, -2.18, 12.48),
              (0.00130367, -5.91e-06, -3.75e-06,
               0.00127834, 2.266e-05, 0.00096817)),
             (1.17, (-0.07, 2.18, 12.48),
              (0.00130367, -5.91e-06, 3.75e-06,
               0.00127834, -2.266e-05, 0.00096817)),
             (0.28, (1.9, 1.6, -20.08),
              (0.00018275, -6e-08, -7.3e-07,
               0.00018174, -1.24e-06, 0.00028661)),
         )),
    _arm("fr5", "2.4-5", "fr5v6_ros2_control/urdf/fr5v6.urdf",
         base=(1.6185, (-0.319, -0.2967, 42.463),
               (0.0030836, 1.5354e-05, -1.9315e-05,
                0.0030825, -1.7918e-05, 0.0045209)),
         effort=(332.0, 332.0, 332.0, 63.0, 63.0, 63.0),
         links=(
             (4.64, (-0.19, -18.28, 2.26),
              (0.00938391, -5.883e-05, -3.305e-05,
               0.0077422, 0.00022287, 0.00932449)),
             (10.08, (212.47, 0.0, 121.2),
              (0.02060496, 0.00028019, 2.62e-06,
               0.43899432, -2.68e-06, 0.435456)),
             (2.71, (122.62, 0.17, 12.59),
              (0.00357541, 9.57e-05, 0.00022485,
               0.07148285, 3.43e-06, 0.07111915)),
             (1.56, (0.05, -2.33, 14.68),
              (0.00162595, -2.85e-06, -3.47e-06,
               0.0015802, 6.131e-05, 0.00125526)),
             (1.56, (-0.05, 2.33, 14.68),
              (0.00162595, -2.85e-06, 3.47e-06,
               0.0015802, -6.131e-05, 0.00125526)),
             (0.36, (0.93, 0.81, -20.05),
              (0.00023009, 1.3e-07, 9.8e-07,
               0.00023049, 8.5e-07, 0.0003593)),
         )),
    _arm("fr5-c", "2.4-6", "fr5c_ros2_control/urdf/fr5c.urdf",
         base=(0.60007, (-0.0148, 5.0006, 35.726),
               (0.00077666, 5.7733e-07, 4.3669e-07,
                0.00066312, -1.924e-05, 0.00080686)),
         effort=(110.0, 110.0, 110.0, 63.0, 63.0, 63.0),
         links=(
             (1.76, (-0.09, -15.66, 1.53),
              (0.00294352, -8.875e-06, -9.853e-06,
               0.002215866, 8.9447e-05, 0.00286359)),
             (3.98, (211.32, 0.0, 101.13),
              (0.006911284, -4.1404e-05, 0.000111781,
               0.208120899, -1.3566e-05, 0.206546032)),
             (2.08, (102.62, 0.12, 11.26),
              (0.002743383, 2.0033e-05, -0.000534788,
               0.052363139, -1.27e-06, 0.051970681)),
             (1.33, (0.09, -1.86, 13.76),
              (0.001616969, -3.589e-06, -3.911e-06,
               0.001573425, 5.7278e-05, 0.001249457)),
             (1.33, (-0.09, 1.86, 13.76),
              (0.001616969, -3.589e-06, 3.911e-06,
               0.001573425, -5.7278e-05, 0.001249457)),
             (0.28, (-0.26, 1.75, -20.5),
              (0.000201687, 6.02e-07, 9.49e-07,
               0.000202819, -1.5e-08, 0.000306138)),
         )),
    _arm("fr5-wml", "2.4-7", "fr5l_ros2_control/urdf/fr5l.urdf",
         base=(4.3824, (-0.1717, -0.1608, 41.272),
               (0.010669, 2.9786e-05, -2.7211e-05,
                0.010667, -2.5402e-05, 0.017207)),
         effort=(635.0, 635.0, 635.0, 110.0, 110.0, 110.0),
         links=(
             (11.49, (-0.16, -28.51, 4.16),
              (0.04363659, -8.398e-05, -0.00010772,
               0.03443223, 0.00135296, 0.0422736)),
             (21.3, (642.59, 0.04, 165.62),
              (0.06998418, 0.00107245, -0.05317001,
               3.59685655, 1.22e-05, 3.58314098)),
             (4.61, (321.39, 0.16, 52.76),
              (0.00791545, 9.431e-05, -2.323e-05,
               0.45358577, 6.81e-06, 0.45292129)),
             (1.66, (0.21, -3.06, 13.07),
              (0.0023974, -1.136e-05, -9.25e-06,
               0.00231599, 7.71e-05, 0.00179732)),
             (1.66, (-0.21, 3.06, 13.07),
              (0.0023974, -1.136e-05, 9.25e-06,
               0.00231599, -7.71e-05, 0.00179732)),
             (0.36, (1.45, 1.09, -19.98),
              (0.00023004, 1.09e-06, -7e-08,
               0.0002307, 1.8e-07, 0.00036173)),
         )),
    _arm("fr10", "2.4-8", "fr10v6_ros2_control/urdf/fr10v6.urdf",
         base=(0.73775, (-0.3778, -0.3537, 35.825),
               (0.0026263, 1.1085e-05, -8.5601e-06,
                0.0026258, -7.9868e-06, 0.0044466)),
         effort=(635.0, 635.0, 332.0, 110.0, 110.0, 110.0),
         links=(
             (11.97, (-0.1, -26.12, 4.04),
              (0.04607471, -1.041e-05, -9.371e-05,
               0.03493881, 0.00133107, 0.04467851)),
             (19.59, (480.27, 0.01, 164.68),
              (0.0649166, 0.00054242, -0.02821532,
               1.81964752, -5.779e-05, 1.80524518)),
             (3.7, (211.22, 0.11, 54.21),
              (0.00642901, 4.731e-05, 0.00070041,
               0.20273064, 7.74e-06, 0.20206759)),
             (1.69, (0.12, -3.0, 12.18),
              (0.00248058, 1.495e-05, 2.165e-05,
               0.00239729, -7.228e-05, 0.00180628)),
             (1.69, (-0.12, 3.0, 12.18),
              (0.00248058, 1.495e-05, -2.165e-05,
               0.00239729, 7.228e-05, 0.00180628)),
             (0.35, (1.24, 0.85, -20.34),
              (0.00023661, -8.5e-07, 9.2e-07,
               0.00023501, -1.54e-06, 0.00036972)),
         )),
    _arm("fr16", "2.4-9", "fr16v6_ros2_control/urdf/fr16v6.urdf",
         base=(1.6231, (-0.1717, -0.1608, 41.272),
               (0.0039513, 1.1032e-05, -1.0078e-05,
                0.0039509, -9.408e-06, 0.0063729)),
         effort=(635.0, 635.0, 332.0, 110.0, 110.0, 110.0),
         links=(
             (11.97, (-0.1, -26.12, 4.04),
              (0.04607471, -1.041e-05, -9.371e-05,
               0.03493881, 0.00133107, 0.04467851)),
             (18.18, (364.4, 0.01, 163.09),
              (0.06025003, 0.00036953, -0.01793051,
               0.97964166, -5.647e-05, 0.96595344)),
             (3.22, (135.03, 0.12, 55.58),
              (0.00548752, 4.221e-05, 0.00077648,
               0.08650512, 7.2e-06, 0.08588861)),
             (1.69, (0.12, -3.0, 12.18),
              (0.00248058, 1.495e-05, 2.165e-05,
               0.00239729, -7.228e-05, 0.00180628)),
             (1.69, (-0.12, 3.0, 12.18),
              (0.00248058, 1.495e-05, -2.165e-05,
               0.00239729, 7.228e-05, 0.00180628)),
             (0.35, (1.24, 0.85, -20.34),
              (0.00023661, -8.5e-07, 9.2e-07,
               0.00023501, -1.54e-06, 0.00036972)),
         )),
    _arm("fr20", "2.4-10", "fr20v6_ros2_control/urdf/fr20v6.urdf",
         base=(9.2502, (-0.0217, -0.0606, 43.457),
               (0.034499, 1.6641e-05, -7.478e-06,
                0.034518, -2.0849e-05, 0.05496)),
         effort=(1400.0, 1400.0, 635.0, 332.0, 332.0, 332.0),
         links=(
             (20.79, (-0.19, -36.57, 5.68),
              (0.11681303, 1.0684e-05, 0.00015198,
               0.09147711, 0.00458985, 0.11321598)),
             (42.84, (605.25, 0.06, 202.94),
              (0.21509702, 0.00193218, 0.11070934,
               8.34192406, 5.317e-05, 8.29611691)),
             (9.88, (262.84, 0.22, 43.08),
              (0.03036772, 0.00023857, 0.00627398,
               0.86016899, 7.77e-06, 0.85782697)),
             (4.64, (0.23, -2.28, 18.42),
              (0.00933772, 3.325e-05, 5.007e-05,
               0.00926897, 0.00021949, 0.00774545)),
             (4.64, (-0.23, 2.28, 18.42),
              (0.00933772, 3.325e-05, -5.007e-05,
               0.00926897, -0.00021949, 0.00774545)),
             (0.6, (-2.11, -1.96, -20.38),
              (0.00071709, 1.75e-06, 5.55e-06,
               0.00071408, 5.31e-06, 0.00127558)),
         )),
    _arm("fr30", "2.4-11", "fr30v6_ros2_control/urdf/fr30v6.urdf",
         base=(9.2502, (-0.0216, -0.0605, 43.457),
               (0.034499, 1.668e-05, -7.4694e-06,
                0.034518, -2.0864e-05, 0.05496)),
         effort=(1400.0, 1400.0, 635.0, 332.0, 332.0, 332.0),
         links=(
             (20.64, (-0.22, -37.39, 5.59),
              (0.11481499, -0.00018622, -0.00016442,
               0.09113206, 0.00434134, 0.1110047)),
             (36.37, (440.73, 0.05, 198.7),
              (0.18277474, 0.00190545, -0.0706475,
               3.78519224, 8.997e-05, 3.74631603)),
             (8.41, (185.64, 0.25, 45.82),
              (0.02573737, 0.00019482, 0.00617393,
               0.44349764, 1.18e-06, 0.4416692)),
             (4.64, (0.23, -2.29, 18.6),
              (0.00931779, -3.338e-05, -5.091e-05,
               0.00924867, 0.00022263, 0.00776467)),
             (4.64, (-0.23, 2.29, 18.6),
              (0.00931779, -3.338e-05, 5.091e-05,
               0.00924867, -0.00022263, 0.00776467)),
             (0.6, (-2.11, -1.96, -20.38),
              (0.00071709, -1.75e-06, 5.55e-06,
               0.00071408, 5.31e-06, 0.00127558)),
         )),
)}


def _rx(alpha: float, v: Vec3) -> Vec3:
    c, s = math.cos(alpha), math.sin(alpha)
    x, y, z = v
    return (x, c * y - s * z, s * y + c * z)


def _dh(aid: str) -> list[tuple[float, float, float]]:
    """(a, d, alpha) per joint, millimetres and radians."""
    return [(row["a_mm"], row["d_mm"], row["alpha_rad"])
            for row in ref.dh_rows(ref.REFERENCE[aid])]


def com_link_mm(aid: str) -> list[Vec3]:
    """Each link's centre of mass in its URDF link frame, millimetres."""
    out = []
    for (a, d, alpha), link in zip(_dh(aid), DYNAMICS[aid].links,
                                   strict=True):
        x, y, z = _rx(alpha, link.com_dh_mm)
        out.append((a + x, y, d + z))
    return out


def inertia_link(aid: str) -> list[Tensor]:
    """Each link's inertia tensor about its centre of mass, in the axes of
    its URDF link frame: (ixx, ixy, ixz, iyy, iyz, izz), kg m^2."""
    out = []
    for (_, _, alpha), link in zip(_dh(aid), DYNAMICS[aid].links,
                                   strict=True):
        ixx, ixy, ixz, iyy, iyz, izz = link.inertia_dh
        cols = [_rx(alpha, col) for col in ((ixx, ixy, ixz),
                                            (ixy, iyy, iyz),
                                            (ixz, iyz, izz))]
        # R I, column by column; then (R I) R^T, row by row.
        ri = [(cols[0][r], cols[1][r], cols[2][r]) for r in range(3)]
        m = [_rx(alpha, row) for row in ri]
        out.append((m[0][0], m[0][1], m[0][2], m[1][1], m[1][2], m[2][2]))
    return out


def _exact_sum(values: Iterable[float]) -> float:
    """The sum of numbers that were printed as decimals, exact to their
    last digit.

    Not sum() and round(): sum() adds floats one way up to Python 3.11 and
    another way from 3.12, and the FR5's 22.5285 kg is a tie at three
    decimals, so the same data gave 22.528 on one and 22.529 on the other.
    """
    return float(sum((Decimal(repr(v)) for v in values), Decimal(0)))


def totals(aid: str) -> dict[str, Any]:
    d = DYNAMICS[aid]
    masses = [k.mass_kg for k in d.links]
    spec = arms.SPECS.get(aid)
    return {"links_kg": _exact_sum(masses),
            "base_kg": d.base.mass_kg,
            "with_base_kg": _exact_sum([*masses, d.base.mass_kg]),
            "catalogue_weight_kg": spec.weight_kg if spec else None}


def describe(aid: str) -> dict[str, Any] | None:
    """Everything known about one model's dynamics, or None."""
    d = DYNAMICS.get(aid)
    if d is None:
        return None
    com = com_link_mm(aid)
    tensors = inertia_link(aid)
    return {
        "trust": d.trust,
        "trust_meaning": TRUST_MEANING[d.trust],
        "frame": FRAME_NOTE,
        "links": [{
            "link": i + 1,
            "mass_kg": k.mass_kg,
            "com_dh_mm": list(k.com_dh_mm),
            "com_link_mm": [round(v, 4) for v in com[i]],
            "inertia_dh": list(k.inertia_dh),
            "inertia_link": list(tensors[i]),
        } for i, k in enumerate(d.links)],
        "base": {"mass_kg": d.base.mass_kg, "com_mm": list(d.base.com_mm),
                 "inertia": list(d.base.inertia)},
        "effort_nm": list(d.effort_nm),
        "effort_note": EFFORT_NOTE,
        "totals": totals(aid),
        "sources": list(d.sources),
        "notes": list(d.notes),
        "conflicts": [c.as_dict() for c in d.conflicts],
    }


TRUST_MEANING: dict[str, str] = {
    ref.PUBLISHED: "FAIRINO's manual and FAIRINO's Gazebo package give the "
                   "same masses and, to a few millimetres, the same centres "
                   "of mass. Not measured by this project.",
    ref.CONFLICT: "FAIRINO's manual and FAIRINO's Gazebo package disagree. "
                  "Both are shown and no inertials are written for this "
                  "model.",
}

FRAME_NOTE = ("com_dh_mm and inertia_dh are as FAIRINO prints them. FAIRINO "
              "does not name their frame; they are read here in the link's "
              "DH frame, at the far end of the link, the one reading that "
              "puts each centre of mass inside its own link. com_link_mm "
              "and inertia_link are the same quantities in the URDF link "
              "frame at the near end: p_link = (a, 0, d) + Rx(alpha) p_dh "
              "and I_link = Rx(alpha) I_dh Rx(alpha)^T.")

EFFORT_NOTE = ("From the joint limits in FAIRINO's Gazebo URDF. The package "
               "does not say what the figure stands for. It is not a rated "
               "torque.")


def for_urdf(aid: str) -> dict[str, Any]:
    """What fws.model.urdf needs to write inertials, in URDF units (metres,
    kg, kg m^2). ValueError, with the reason, when there is nothing fit to
    write."""
    r = ref.REFERENCE.get(aid)
    d = DYNAMICS.get(aid)
    if d is None:
        label = r.label if r else aid
        raise ValueError(f"no published dynamics for {label}: FAIRINO's "
                         "manual has no table for it")
    if d.trust == ref.CONFLICT:
        raise ValueError(
            f"FAIRINO's sources disagree on the {r.label}'s link masses, so "
            f"no inertials are written for it. GET /api/v1/arms/{aid} shows "
            "both sets.")
    com = com_link_mm(aid)
    return {
        "base": {"mass": d.base.mass_kg,
                 "xyz": tuple(v / 1000.0 for v in d.base.com_mm),
                 "inertia": d.base.inertia},
        "links": [{"mass": k.mass_kg,
                   "xyz": tuple(v / 1000.0 for v in com[i]),
                   "inertia": t}
                  for i, (k, t) in enumerate(zip(d.links, inertia_link(aid),
                                                 strict=True))],
        "effort": d.effort_nm,
        "comment": ("Inertials: link masses and centres of mass from "
                    + d.sources[0] + ", read in each link's DH frame and "
                    "carried to these link frames; tensors, base link and "
                    "effort limits from " + d.sources[1] + ". NOT measured "
                    "by this project."),
    }
