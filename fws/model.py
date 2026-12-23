"""The robot's kinematic model, as measured from this controller.

WHY THIS EXISTS. No URDF matched to this firmware is published anywhere. The
vendor ships one for a different software version whose rounded lengths
(395.01, 102.1) are measurably WORSE than the controller's own, and every
tool a robot developer reaches for -- RViz, Foxglove, three.js, a digital
shadow, a reachability study -- wants a URDF. Serving one from the gateway
means those tools work straight off `/ws/state` with nothing else installed.

PROVENANCE. Fitted against this controller's own `GetForwardKin` over 59
sampled joint configurations: 0.0000 mm RMS, 0.000035 mm worst case. The
structure follows the vendor's fr5v6 URDF; the lengths are the controller's.
Do NOT "correct" these toward the published URDF -- that makes the model
worse, and the residual above is the evidence.

WHAT IT IS NOT. The visual geometry here is a set of primitives derived from
the link lengths so a viewer shows a recognisable arm. It is a stand-in, not
the real shell: the console (fws_console, in this package) draws that from
FAIRINO's own meshes. `?visuals=none` omits the primitives entirely, which
is what you want for anything that computes rather than draws.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any
from xml.sax.saxutils import escape

MM = 1000.0                       # URDF is metres; this model is millimetres


@dataclass(frozen=True)
class Link:
    """One joint's fixed transform, applied BEFORE its rotation.

    Each frame is: translate `xyz` in the parent frame, twist about x by
    `twist_rad`, then rotate about z by the joint angle. That is exactly a
    URDF joint origin plus a z axis, which is why this maps across without
    reinterpretation.
    """

    name: str
    xyz_mm: tuple[float, float, float]
    twist_rad: float


# Measured. See the module docstring before changing a number here.
FR5_CHAIN: tuple[Link, ...] = (
    Link("j1", (0.0, 0.0, 0.0), 0.0),
    Link("j2", (0.0, 0.0, 152.0), 1.5707963267948966),
    Link("j3", (-425.0, 0.0, 0.0), 0.0),
    Link("j4", (-395.0, 0.0, 0.0), 0.0),
    Link("j5", (0.0, 0.0, 102.0), 1.5707963267948966),
    Link("j6", (0.0, 0.0, 102.0), -1.5707963267948966),
)
FLANGE_MM: tuple[float, float, float] = (0.0, 0.0, 100.0)
REACH_MM = 922.0

# FR20, fitted the same way against an FR20's own GetForwardKin (robot
# software v3.8.1.1): 63 joint configurations, 0.00003 mm RMS, 0.00008 mm
# worst case. Same structure as the FR5, its own lengths.
FR20_CHAIN: tuple[Link, ...] = (
    Link("j1", (0.0, 0.0, 0.0), 0.0),
    Link("j2", (0.0, 0.0, 215.0), 1.5707963267948966),
    Link("j3", (-1000.0, 0.0, 0.0), 0.0),
    Link("j4", (-716.0, 0.0, 0.0), 0.0),
    Link("j5", (0.0, 0.0, 166.0), 1.5707963267948966),
    Link("j6", (0.0, 0.0, 138.0), -1.5707963267948966),
)
FR20_FLANGE_MM: tuple[float, float, float] = (0.0, 0.0, 120.0)


@dataclass(frozen=True)
class Arm:
    """One arm's measured chain, by the name the rest of the gateway uses."""

    name: str
    chain: tuple[Link, ...]
    flange_mm: tuple[float, float, float]
    reach_mm: float
    # How the lengths were obtained, said in every answer that uses them.
    samples: int = 0
    rms_mm: float | None = None
    provenance: str = "built in, fitted to this model's own GetForwardKin"
    # False for a chain taken from the vendor's published numbers and never
    # compared with a controller (fws/arm_reference.py). Such a chain is for
    # drawing and planning without a robot; it is never put in ARMS.
    measured: bool = True


#: The chains measured on the arms this project runs. Never changed at run
#: time, unlike ARMS.
BUILT_IN: dict[str, Arm] = {
    "fr5": Arm("fr5", FR5_CHAIN, FLANGE_MM, REACH_MM, samples=59,
               rms_mm=0.0),
    "fr20": Arm("fr20", FR20_CHAIN, FR20_FLANGE_MM, 1854.0, samples=63,
                rms_mm=0.00003),
}

#: What the zone check and the served model use. The built-in chains until
#: the connected controller has been asked; after that, per arm, the chain
#: that reproduces that controller's own GetForwardKin: the built-in one, one
#: fitted to it, or none (learn_arm).
ARMS: dict[str, Arm] = dict(BUILT_IN)


def arm_for(model_string: str | None) -> Arm | None:
    """The measured arm matching a controller's model string, or None.

    None is an answer, not a default: a caller that needs geometry (the zone
    check) must refuse rather than borrow another arm's lengths.
    """
    # The exact arm id, so an FR30 is never read as an FR3 and an FR3-WML
    # (922 mm) never borrows the FR3's 622 mm lengths.
    from .arms import arm_id
    aid = arm_id(model_string)
    return ARMS.get(aid) if aid else None


Mat3 = tuple[tuple[float, float, float], ...]
Vec3 = tuple[float, float, float]
_I3: Mat3 = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def mat_mul(a: Mat3, b: Mat3) -> Mat3:
    return tuple(
        tuple(a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j]
              for j in range(3))
        for i in range(3))


def mat_vec(a: Mat3, v: Vec3) -> Vec3:
    return (a[0][0] * v[0] + a[0][1] * v[1] + a[0][2] * v[2],
            a[1][0] * v[0] + a[1][1] * v[1] + a[1][2] * v[2],
            a[2][0] * v[0] + a[2][1] * v[1] + a[2][2] * v[2])


def _rot_x(a: float) -> Mat3:
    import math
    c, s = math.cos(a), math.sin(a)
    return ((1.0, 0.0, 0.0), (0.0, c, -s), (0.0, s, c))


def _rot_z(a: float) -> Mat3:
    import math
    c, s = math.cos(a), math.sin(a)
    return ((c, -s, 0.0), (s, c, 0.0), (0.0, 0.0, 1.0))


def frames(arm: Arm, joints_deg: list[float]) -> list[tuple[Mat3, Vec3]]:
    """World transform (R, p) of every link frame: base, then j1..j6.

    Millimetres, base frame, z up. This is the same recipe the console draws
    from, so a zone checked here and an arm drawn there cannot disagree.
    """
    import math
    out: list[tuple[Mat3, Vec3]] = [(_I3, (0.0, 0.0, 0.0))]
    r, p = _I3, (0.0, 0.0, 0.0)
    for link, q in zip(arm.chain, joints_deg, strict=True):
        t = mat_vec(r, link.xyz_mm)
        p = (p[0] + t[0], p[1] + t[1], p[2] + t[2])
        if link.twist_rad:
            r = mat_mul(r, _rot_x(link.twist_rad))
        r = mat_mul(r, _rot_z(math.radians(q)))
        out.append((r, p))
    return out


def flange_point(arm: Arm, fr: list[tuple[Mat3, Vec3]]) -> Vec3:
    r, p = fr[-1]
    t = mat_vec(r, arm.flange_mm)
    return (p[0] + t[0], p[1] + t[1], p[2] + t[2])

#: How each built-in chain was checked on the arm it was measured on.
_CHECKED_ON: dict[str, str] = {
    "fr5": ("the console renders from these same numbers and "
            "compares its forward kinematics against the "
            "controller-reported TCP on every frame, holding 0.00 mm on "
            "that arm"),
    "fr20": ("it was fitted to that controller's GetForwardKin over 63 "
             "poses (0.00008 mm worst case), and the flange pose the arm "
             "reported matched it to 0.01 mm"),
}


def built_in_words(aid: str) -> dict[str, str]:
    """What GET /model says of a built-in chain: which arm it was measured
    on and how it was checked there. That arm need not be the one
    connected, so both point at `fit` for the connected controller."""
    label = aid.upper()
    return {
        "fitted_against": (
            f"the GetForwardKin of the {label} this project runs; `fit` "
            "says how the connected controller compares"),
        "verification": (
            f"The CHAIN is hardware-verified on the {label} this project "
            f"runs: {_CHECKED_ON[aid]}. Whether the controller connected "
            "now agrees with the chain is what `fit` reports. This URDF is "
            "a transcription of that chain, and the transcription is pinned "
            "by test (tests/test_model.py). What has NOT been done is an "
            "end-to-end check of this document in a URDF consumer against "
            "the live arm -- treat the rendering as unverified until it "
            "has."),
    }


MODEL_INFO: dict[str, Any] = {
    "model": "fr5",
    "provenance": "measured",
    "samples": 59,
    "rms_mm": 0.0,
    "worst_case_mm": 0.000035,
    "reach_mm": REACH_MM,
    "units": "the model is millimetres; the URDF is metres, as URDF requires",
    "note": ("Structure follows the vendor's fr5v6 URDF; the lengths are the "
             "controller's own and are measurably better than the published "
             "ones. Visual geometry in the URDF is a primitive stand-in, not "
             "the real shell -- the console draws that from FAIRINO's "
             "meshes."),
    **built_in_words("fr5"),
}


def _m(v: float) -> str:
    """Millimetres to metres, printed without exponent noise."""
    return f"{v / MM:.6f}"


def _joint_limits(soft_limits: list[tuple[float, float]] | None,
                  i: int) -> tuple[float, float]:
    """Radians. Falls back to a full turn when the controller did not say.

    A fabricated tight limit would be worse than a loose one: a planner that
    trusts it would refuse reachable poses.
    """
    import math
    if soft_limits and i < len(soft_limits):
        lo, hi = soft_limits[i]
        return math.radians(lo), math.radians(hi)
    return -math.pi * 2, math.pi * 2


def _attr(text: str) -> str:
    """Text for the inside of a double-quoted XML attribute. `escape` alone
    leaves a quote as it is, which would end the attribute early."""
    return escape(text, {'"': "&quot;"})


def _inertial(part: dict[str, Any]) -> list[str]:
    """One <inertial> block. `part` holds mass (kg), xyz (m, the centre of
    mass in the link frame) and inertia (ixx, ixy, ixz, iyy, iyz, izz in
    kg m^2 about that point, in the link frame's axes)."""
    x, y, z = (v + 0.0 for v in part["xyz"])        # no "-0.000000"
    names = ("ixx", "ixy", "ixz", "iyy", "iyz", "izz")
    tensor = " ".join(f'{n}="{v:.10g}"'
                      for n, v in zip(names, part["inertia"], strict=True))
    return ["    <inertial>",
            f'      <origin xyz="{x:.6f} {y:.6f} {z:.6f}" rpy="0 0 0"/>',
            f'      <mass value="{part["mass"]:.10g}"/>',
            f"      <inertia {tensor}/>",
            "    </inertial>"]


def urdf(*, name: str = "fr5", visuals: str = "primitives",
         soft_limits: list[tuple[float, float]] | None = None,
         arm: Arm | None = None,
         joint_speed_deg_s: tuple[float, ...] | None = None,
         limits_from: str | None = None,
         inertials: dict[str, Any] | None = None) -> str:
    """Render a chain as URDF.

    `arm` is the arm to render; the FR5 when none is given, which is what
    this function always rendered before it took one.

    `soft_limits` are the controller's own, in degrees, when the caller has
    them -- so the served model refuses the same poses the real arm does.
    `joint_speed_deg_s` are the catalogue's joint speeds when the model has
    them; `limits_from` says in the document where both came from.

    `inertials` adds what a simulator needs: a mass, centre of mass and
    inertia tensor for the base and for each moving link, an effort limit
    per joint, and a comment naming their source. fws.arm_dynamics.for_urdf
    builds it. Without it the document has no <inertial> and effort 0.
    """
    if visuals not in ("primitives", "none"):
        raise ValueError("visuals must be 'primitives' or 'none'")
    arm = arm or BUILT_IN["fr5"]
    chain, flange = arm.chain, arm.flange_mm

    if arm.measured:
        origin = (f"<!-- Generated by FWS from a model of {escape(arm.name)} "
                  f"MEASURED against the controller "
                  f"({escape(arm.provenance)}): {arm.samples} GetForwardKin "
                  f"samples, {arm.rms_mm} mm RMS. -->")
    else:
        origin = (f"<!-- Generated by FWS from the vendor's PUBLISHED "
                  f"lengths for {escape(arm.name)} "
                  f"({escape(arm.provenance)}). NOT measured on a "
                  f"controller: connect one and FWS serves the chain fitted "
                  f"to it instead. -->")
    out: list[str] = [
        '<?xml version="1.0"?>',
        origin,
        "<!-- Visual geometry is a primitive stand-in derived from the link "
        "lengths, NOT the real shell. -->",
        "<!-- The console (fws-console) draws the real shell from "
        "FAIRINO's meshes. Use visuals=none for pure kinematics. -->",
    ]
    if limits_from:
        out.append(f"<!-- Joint limits: {escape(limits_from)} -->")
    if inertials:
        out.append(f"<!-- {escape(inertials['comment'])} -->")
    out.append(f'<robot name="{_attr(name)}">')
    if inertials:
        out += ['  <link name="base_link">',
                *_inertial(inertials["base"]), "  </link>"]
    else:
        out.append('  <link name="base_link"/>')

    parent = "base_link"
    for i, link in enumerate(chain):
        child = f"{link.name}_link"
        lo, hi = _joint_limits(soft_limits, i)
        out.append(f'  <joint name="{link.name}" type="revolute">')
        out.append(f'    <parent link="{parent}"/>')
        out.append(f'    <child link="{child}"/>')
        out.append(f'    <origin xyz="{_m(link.xyz_mm[0])} '
                   f'{_m(link.xyz_mm[1])} {_m(link.xyz_mm[2])}" '
                   f'rpy="{link.twist_rad:.10f} 0 0"/>')
        out.append('    <axis xyz="0 0 1"/>')
        speed = (f"{math.radians(joint_speed_deg_s[i]):.6f}"
                 if joint_speed_deg_s and i < len(joint_speed_deg_s)
                 else "3.14")
        effort = (f"{inertials['effort'][i]:.10g}" if inertials else "0")
        out.append(f'    <limit lower="{lo:.6f}" upper="{hi:.6f}" '
                   f'effort="{effort}" velocity="{speed}"/>')
        out.append("  </joint>")

        out.append(f'  <link name="{child}">')
        if inertials:
            out += _inertial(inertials["links"][i])
        if visuals == "primitives":
            # A capsule-ish cylinder spanning to the NEXT frame, so the arm
            # reads as an arm. Length comes from the following link's offset;
            # the last one uses the flange.
            nxt = (chain[i + 1].xyz_mm if i + 1 < len(chain)
                   else flange)
            span = max(abs(nxt[0]), abs(nxt[1]), abs(nxt[2]))
            if span > 1.0:
                axis = max(range(3), key=lambda k: abs(nxt[k]))
                half = nxt[axis] / 2.0
                xyz = [0.0, 0.0, 0.0]
                xyz[axis] = half
                rpy = {0: "0 1.5707963 0", 1: "1.5707963 0 0",
                       2: "0 0 0"}[axis]
                out.append("    <visual>")
                out.append(f'      <origin xyz="{_m(xyz[0])} {_m(xyz[1])} '
                           f'{_m(xyz[2])}" rpy="{rpy}"/>')
                out.append("      <geometry>")
                out.append(f'        <cylinder radius="0.04" '
                           f'length="{_m(abs(nxt[axis]))}"/>')
                out.append("      </geometry>")
                out.append("    </visual>")
        out.append("  </link>")
        parent = child

    # The flange, and the TCP frame every pose in the API is expressed in.
    out.append('  <joint name="flange" type="fixed">')
    out.append(f'    <parent link="{parent}"/>')
    out.append('    <child link="flange_link"/>')
    out.append(f'    <origin xyz="{_m(flange[0])} {_m(flange[1])} '
               f'{_m(flange[2])}" rpy="0 0 0"/>')
    out.append("  </joint>")
    out.append('  <link name="flange_link"/>')
    out.append("</robot>")
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ fitting
#
# Every FR arm has the same chain STRUCTURE -- the twists and the axis each
# offset lies along -- and differs only in the lengths. For fixed joint
# angles the flange position is LINEAR in those lengths, so a handful of the
# controller's own GetForwardKin answers determine them exactly by linear
# least squares. That is how an FR3, FR10, FR16 or FR30 gets a model it can
# be drawn and zone-checked with, without anyone typing in a number.

_TWISTS = (0.0, math.pi / 2, 0.0, 0.0, math.pi / 2, -math.pi / 2)
# Which length each link's offset is, and along which axis of its parent:
# (unknown index or None, unit vector).
_OFFSETS = ((None, (0.0, 0.0, 0.0)), (0, (0.0, 0.0, 1.0)),
            (1, (-1.0, 0.0, 0.0)), (2, (-1.0, 0.0, 0.0)),
            (3, (0.0, 0.0, 1.0)), (4, (0.0, 0.0, 1.0)))
_N = 8          # d1, a2, a3, d4, d5, then the end point (x, y, z) in frame 6

# Joint sets for the fit: varied enough to separate every length, mild
# enough to stay clear of the singular stretched pose. Only ever passed to
# GetForwardKin, a calculation -- the arm does not move.
FIT_POSES: tuple[tuple[float, ...], ...] = (
    (0, -90, 90, -90, -90, 0), (20, -70, 60, -80, -70, 15),
    (-30, -110, 100, -60, -100, 40), (45, -60, 45, -120, -45, -30),
    (-60, -120, 70, -45, -120, 60), (10, -45, 30, -100, -80, -60),
    (90, -100, 110, -70, -60, 90), (-90, -80, 50, -110, -110, -90),
    (30, -130, 120, -40, -30, 10), (-15, -55, 80, -150, -135, 120),
    (70, -95, 40, -85, -95, -120), (-45, -65, 115, -95, -50, 150),
)


def chain_from_lengths(d1: float, a2: float, a3: float, d4: float,
                       d5: float) -> tuple[Link, ...]:
    """The FR chain for five lengths in millimetres: shoulder height,
    upper arm, forearm, and the two wrist offsets. Every FR arm is this
    structure; only the lengths differ."""
    return (
        Link("j1", (0.0, 0.0, 0.0), _TWISTS[0]),
        Link("j2", (0.0, 0.0, d1), _TWISTS[1]),
        Link("j3", (-a2, 0.0, 0.0), _TWISTS[2]),
        Link("j4", (-a3, 0.0, 0.0), _TWISTS[3]),
        Link("j5", (0.0, 0.0, d4), _TWISTS[4]),
        Link("j6", (0.0, 0.0, d5), _TWISTS[5]),
    )


def _row_terms(joints_deg) -> list[list[float]]:
    """3 x _N design rows: position = sum(term * unknown)."""
    rows = [[0.0] * _N for _ in range(3)]
    r = _I3
    for k in range(6):
        idx, u = _OFFSETS[k]
        if idx is not None:
            v = mat_vec(r, u)
            for i in range(3):
                rows[i][idx] += v[i]
        r = mat_mul(mat_mul(r, _rot_x(_TWISTS[k])),
                    _rot_z(math.radians(joints_deg[k])))
    for c in range(3):
        for i in range(3):
            rows[i][5 + c] += r[i][c]
    return rows


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    m = [[*row, b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda k: abs(m[k][col]))
        if abs(m[piv][col]) < 1e-9:
            raise ValueError("the poses do not separate every length")
        m[col], m[piv] = m[piv], m[col]
        for k in range(n):
            if k != col:
                f = m[k][col] / m[col][col]
                for j in range(col, n + 1):
                    m[k][j] -= f * m[col][j]
    return [m[i][n] / m[i][i] for i in range(n)]


def fit_arm(name: str, samples: list[tuple[list[float], list[float]]],
            reach_mm: float = 0.0) -> tuple[Arm, dict[str, Any]]:
    """Fit an FR chain to (joints_deg, reported_xyz_mm) samples.

    Returns the arm and the evidence: RMS and worst residual in mm. The
    caller decides whether the residual is small enough to trust."""
    ata = [[0.0] * _N for _ in range(_N)]
    atb = [0.0] * _N
    design = []
    for joints, xyz in samples:
        rows = _row_terms(joints)
        for i in range(3):
            design.append((rows[i], float(xyz[i])))
            for p in range(_N):
                atb[p] += rows[i][p] * float(xyz[i])
                for q in range(_N):
                    ata[p][q] += rows[i][p] * rows[i][q]
    x = _solve(ata, atb)
    res = [abs(sum(r[p] * x[p] for p in range(_N)) - y) for r, y in design]
    rms = math.sqrt(sum(e * e for e in res) / len(res)) if res else 0.0
    d1, a2, a3, d4, d5, ex, ey, ez = (v + 0.0 for v in x)
    chain = chain_from_lengths(round(d1, 3), round(a2, 3), round(a3, 3),
                               round(d4, 3), round(d5, 3))
    # "+ 0.0" after rounding: a -1e-7 rounds to -0.0, and that is 0.
    end = (round(ex, 3) + 0.0, round(ey, 3) + 0.0, round(ez, 3) + 0.0)
    arm = Arm(name, chain, end, reach_mm or round(abs(a2) + abs(a3) + abs(d5),
                                                  1),
              samples=len(samples), rms_mm=round(rms, 5),
              provenance="measured at startup from this controller's own "
                         "GetForwardKin")
    return arm, {"rms_mm": round(rms, 5),
                 "worst_mm": round(max(res) if res else 0.0, 5),
                 "samples": len(samples)}


#: The five lengths of an FR chain, in the order chain_from_lengths takes.
LENGTH_NAMES = ("d1", "a2", "a3", "d4", "d5")


def lengths_of(arm: Arm) -> tuple[float, float, float, float, float]:
    """d1, a2, a3, d4, d5 of an FR chain in millimetres: what
    chain_from_lengths was given to build it."""
    c = arm.chain
    return (c[1].xyz_mm[2], -c[2].xyz_mm[0], -c[3].xyz_mm[0],
            c[4].xyz_mm[2], c[5].xyz_mm[2])


def _against_published(aid: str, arm: Arm,
                       d6: float | None = None) -> dict[str, Any] | None:
    """How a fitted chain compares with the vendor's published lengths for
    the same model, or None when nothing is published for it.

    `d6` is the flange distance when the controller itself gave it
    (_flange_distance); without it the flange is left out, because the
    fitted end point includes whatever tool the controller had active. A
    difference is information, not an error -- an older hardware
    generation has other lengths -- and the fitted chain is the one used
    either way."""
    from . import arm_reference as ref
    r = ref.REFERENCE.get(aid)
    if r is None:
        return None
    names = LENGTH_NAMES + (("d6",) if d6 is not None else ())
    fitted = lengths_of(arm) + ((d6,) if d6 is not None else ())
    diffs = {n: round(f - p, 3)
             for n, f, p in zip(names, fitted, r.lengths_mm, strict=False)}
    worst = max(abs(v) for v in diffs.values())
    return {"published_mm": dict(zip(names, r.lengths_mm, strict=False)),
            "fitted_mm": dict(zip(names, fitted, strict=True)),
            "max_difference_mm": round(worst, 3),
            "agrees": worst <= FIT_TOLERANCE_MM,
            "differs_in": [n for n, v in diffs.items()
                           if abs(v) > FIT_TOLERANCE_MM],
            "published_trust": r.trust}


#: Accept a fitted chain only this close to the controller's own answers.
FIT_TOLERANCE_MM = 0.5
#: What learn_arm found per arm id: the evidence, accepted or not.
LEARNED: dict[str, dict[str, Any]] = {}


class NotSettled(RuntimeError):
    """Nothing can be concluded from the controller as it is now. Nothing
    was changed or recorded; ask again later."""


class Unsteady(NotSettled):
    """The controller's answers changed while it was being asked."""


class WorkFrameActive(NotSettled):
    """A work frame is active, and what GetForwardKin answers then is not
    known."""


def _active(frames) -> dict[str, tuple[float, ...] | None]:
    """What the controller says is active now: the tool's offset from the
    flange and the work frame's offset from the base, each six numbers
    (x y z in mm, rx ry rz in degrees), or None for one that could not be
    read. `frames` is the caller's reader; with none, neither is known."""
    got = frames() if frames is not None else {}
    return {key: (None if got.get(key) is None else
                  tuple(round(float(v), 6) for v in list(got[key])[:6]))
            for key in ("tool", "work")}


def _sample(forward_kin, frames=None) -> tuple[
        list[tuple[list[float], list[float]]],
        dict[str, tuple[float, ...] | None]]:
    """(joints, reported xyz) for every pose in FIT_POSES, and what was
    active while the controller answered (_active).

    GetForwardKin answers for the active tool, and what it answers under a
    work frame is not known. So:

    - with a work frame active nothing is asked and WorkFrameActive is
      raised: answers in a shifted or turned frame would read as another
      arm, or as none;
    - the first pose is asked once more at the end, and what is active is
      read before the questions and again after them. A program that
      switches tools in between moves the answers, or leaves answers that
      belong to another tool than the one read. Either raises Unsteady.

    Both mean nothing was learned and nothing changed: ask again later.
    """
    before = _active(frames)
    work = before["work"]
    if work is not None and any(abs(v) > 1e-6 for v in work):
        raise WorkFrameActive(
            f"a work frame is active (offset {list(work)}), and what "
            f"GetForwardKin answers under a work frame has not been "
            f"established on hardware; the arm is compared once no work "
            f"frame is active")
    samples = []
    for joints in FIT_POSES:
        pose = forward_kin(list(joints))
        samples.append((list(joints), list(pose[:3])))
    again = forward_kin(list(FIT_POSES[0]))[:3]
    moved = max(abs(a - b) for a, b in zip(again, samples[0][1], strict=True))
    if moved > FIT_TOLERANCE_MM:
        raise Unsteady(
            f"the controller's answers changed while it was being asked: "
            f"the same joint set came out {moved:.1f} mm apart, as when the "
            f"active tool or frame is switched")
    if _active(frames) != before:
        raise Unsteady(
            "the active tool or work frame changed while the controller "
            "was being asked")
    return samples, before


def _flange_distance(end: tuple[float, float, float],
                     tool: tuple[float, ...] | None
                     ) -> tuple[float | None, str]:
    """The distance from the last joint to the flange face, from a fitted
    end point and the offset of the tool that was active while the
    controller answered. (None, why) when it cannot be told.

    The end point is the flange plus that tool. The tool's offset is
    given in the flange frame, whose z is the last joint's axis; how its x
    and y are turned against the chain's last frame is not assumed. So the
    tool's z comes off the end point's z, and the two must be equally far
    off the axis, or these answers were not given for that tool."""
    if tool is None:
        return None, ("the active tool's offset could not be read from "
                      "this controller")
    off_axis = abs(math.hypot(end[0], end[1]) - math.hypot(tool[0], tool[1]))
    d6 = end[2] - tool[2]
    if off_axis > FIT_TOLERANCE_MM or d6 <= 0.0:
        return None, (f"the active tool's offset {list(tool[:3])} does not "
                      f"account for the end point {list(end)} of these "
                      f"answers")
    return round(d6, 3), ""


#: The third field of GetSoftwareVersion on the gateway's own simulator
#: (fws.testing.fake_controller), where a controller names its QNX release.
#: The simulator moves the gateway's own chain, so a fit against it agrees
#: by construction; the verdict says so (learn_arm(simulator=True)).
SIMULATOR_QNX = "FWS-SIMULATOR"


def is_simulator(qnx: str | None) -> bool:
    """True when GetSoftwareVersion's third field is the simulator's."""
    return (qnx or "").strip() == SIMULATOR_QNX


def _flange_words(record: dict[str, Any]) -> str:
    """Where the flange distance in a LEARNED record came from: compared
    with the controller, or not and why."""
    flange = record.get("flange")
    if not flange:
        return ""
    if flange["from"] == "controller":
        words = (f"flange {flange['mm']} mm, "
                 + ("the active tool taken off"
                    if any(flange["tool_offset_mm"]) else "no tool active"))
    elif flange["from"] == "built_in":
        words = f"flange not compared: {flange['why']}"
    elif flange["from"] == "published":
        words = (f"flange {flange['mm']} mm is the published one: "
                 f"{flange['why']}")
    else:
        words = f"flange not known: {flange['why']}"
    if record.get("work_frame") == "not read":
        words += "; work frame not read"
    return f"; {words}"


def _verdict(record: dict[str, Any]) -> str:
    """What a LEARNED record found, in one sentence. The gateway writes it
    to its log and serves it as `verdict` in the record, so both say the
    same about this controller."""
    if record.get("simulator"):
        built_in = record.get("built_in")
        inner = _verdict({**record, "simulator": False,
                          "built_in": ("agrees" if built_in == "simulator"
                                       else built_in)})
        return ("this is the gateway's own simulator, which moves the "
                "gateway's own chain for this model, so agreeing with it "
                "proves nothing about a real arm: " + inner)
    if not record["accepted"]:
        return f"NO MODEL -- {record['note']}"
    built_in = record.get("built_in")
    fitted = (f"{record['samples']} GetForwardKin answers, "
              f"{record['rms_mm']} mm RMS")
    flange = _flange_words(record)
    if built_in == "agrees":
        return (f"the built-in chain agrees with this controller ({fitted}; "
                f"largest difference in a length "
                f"{record['max_difference_mm']} mm{flange})")
    if built_in == "replaced":
        return (f"this controller's link lengths DIFFER from the built-in "
                f"chain in {', '.join(record['differs_in'])} by up to "
                f"{record['max_difference_mm']} mm -- its own lengths are "
                f"used ({fitted}{flange}); the zone body is now an estimate")
    pub = record.get("published")
    versus = ("" if pub is None else
              "; agrees with the published lengths" if pub["agrees"] else
              f"; DIFFERS from the published lengths in "
              f"{', '.join(pub['differs_in'])} by up to "
              f"{pub['max_difference_mm']} mm -- this controller's own "
              f"lengths are used")
    return f"fitted from {fitted}{flange}{versus}"


def _remember(aid: str, record: dict[str, Any]) -> None:
    """Keep what this controller said, with the sentence for it."""
    LEARNED[aid] = {**record, "verdict": _verdict(record)}


def _check_built_in(aid: str, built_in: Arm, forward_kin,
                    reach_mm: float, frames=None,
                    simulator: bool = False) -> Arm | None:
    """Compare a built-in chain with the connected controller's own
    GetForwardKin, and settle which chain this process uses for that arm.

    Built in means measured on the arms this project runs. A controller
    with the same model name can be another hardware generation with other
    lengths, so the name alone decides nothing:

    - the fitted lengths are the built-in ones (within FIT_TOLERANCE_MM
      each): the built-in chain is used, and LEARNED says "agrees";
    - an FR chain with other lengths reproduces the controller: that chain
      is used, and LEARNED says "replaced" and in which lengths;
    - no FR chain reproduces it: no model is served ("refused"), as for a
      model with nothing built in.

    `simulator` says the controller is the gateway's own simulator, which
    moves this very chain: it is compared like any controller, and when it
    agrees LEARNED says "simulator" instead of "agrees", because that
    agreement is no evidence about a real arm.

    GetForwardKin answers for the active tool, and a tool that points
    straight out cannot be told from a longer flange. The flange distance
    is therefore compared, and replaced like any other length, only when
    `frames` gave the active tool's offset and that offset accounts for
    the end point (_flange_distance). Otherwise it stays the built-in one,
    and the record says it was not compared and why.

    An error from `forward_kin` or `frames` is not caught: could not ask
    is not evidence, nothing is changed, and the caller decides when to
    ask again. NotSettled is raised the same way (_sample)."""
    import dataclasses
    samples, active = _sample(forward_kin, frames)
    fitted, evidence = fit_arm(aid, samples, reach_mm or built_in.reach_mm)
    sim = {"simulator": True} if simulator else {}
    if evidence["rms_mm"] > FIT_TOLERANCE_MM:
        ARMS.pop(aid, None)
        _remember(aid, {
            "accepted": False, "built_in": "refused", **evidence, **sim,
            "note": ("no FR chain of any lengths reproduces this "
                     "controller's kinematics, so the built-in chain cannot "
                     "be confirmed for it; no model is served for it")})
        return None
    d6, why = _flange_distance(fitted.flange_mm, active["tool"])
    measured = d6 is not None
    names = LENGTH_NAMES + (("d6",) if measured else ())
    was = lengths_of(built_in) + ((built_in.flange_mm[2],) if measured
                                  else ())
    now = lengths_of(fitted) + ((d6,) if measured else ())
    diffs = {n: round(f - b, 3)
             for n, f, b in zip(names, now, was, strict=True)}
    differs_in = [n for n, v in diffs.items() if abs(v) > FIT_TOLERANCE_MM]
    record = {
        "accepted": True, **evidence,
        "built_in_mm": dict(zip(names, was, strict=True)),
        "fitted_mm": dict(zip(names, now, strict=True)),
        "max_difference_mm": round(max(abs(v) for v in diffs.values()), 3),
        "differs_in": differs_in,
        # The flange plus whatever tool was active; see above.
        "end_point_mm": list(fitted.flange_mm),
        "flange": ({"mm": d6, "from": "controller",
                    "tool_offset_mm": list(active["tool"][:3])} if measured
                   else {"mm": built_in.flange_mm[2], "from": "built_in",
                         "why": why}),
        "work_frame": "none" if active["work"] is not None else "not read",
        "published": _against_published(aid, fitted, d6)}
    if not differs_in:
        ARMS[aid] = built_in
        _remember(aid, {**record, **sim,
                        "built_in": "simulator" if simulator else "agrees"})
        return built_in
    arm = dataclasses.replace(
        fitted,
        flange_mm=(0.0, 0.0, d6) if measured else built_in.flange_mm,
        provenance=("measured at startup from this controller's own "
                    "GetForwardKin; the flange distance is "
                    + ("its end point less the active tool's offset"
                       if measured else
                       "the built-in model's, which GetForwardKin cannot "
                       "tell from the active tool")))
    ARMS[aid] = arm
    _remember(aid, {**record, **sim, "built_in": "replaced"})
    return arm


def learn_arm(model_string: str | None, forward_kin,
              reach_mm: float = 0.0, frames=None,
              simulator: bool = False) -> Arm | None:
    """The arm for this controller: built in and compared with it now, or
    fitted now from its own GetForwardKin; remembered for this process.

    `forward_kin(joints) -> [x, y, z, rx, ry, rz]` is the driver's. A fit
    that does not reproduce the controller within FIT_TOLERANCE_MM is
    refused, recorded, and None is returned: no geometry beats wrong
    geometry for a zone check.

    `frames() -> {"tool": [...] | None, "work": [...] | None}` reads what
    the controller has active: the tool's offset from the flange and the
    work frame's offset from the base, six numbers each, None for one this
    controller cannot be asked for. With it the active tool is kept out of
    the flange distance, and nothing is concluded while a work frame is
    active or while either changes (NotSettled; see _sample). Without it
    neither is known, and the record says so.

    The flange distance of a fitted arm is, in this order: its end point
    less the active tool's offset; the published one for the model, when
    the tool's offset is unknown or does not account for the end point;
    the end point itself, flagged, when nothing is published either.

    `simulator` is True when the controller is the gateway's own simulator
    (is_simulator): it moves the gateway's own chain, so the record says
    `simulator: true` and the verdict says that agreeing proves nothing."""
    import dataclasses

    from .arms import arm_id
    aid = arm_id(model_string)
    if aid in BUILT_IN:
        return _check_built_in(aid, BUILT_IN[aid], forward_kin, reach_mm,
                               frames, simulator)
    known = arm_for(model_string)
    if known is not None:
        return known
    if aid is None:
        return None
    sim = {"simulator": True} if simulator else {}
    samples, active = _sample(forward_kin, frames)
    arm, evidence = fit_arm(aid, samples, reach_mm)
    if evidence["rms_mm"] > FIT_TOLERANCE_MM:
        _remember(aid, {"accepted": False, **evidence, **sim,
                        "note": ("the FR chain structure does not reproduce "
                                 "this controller's kinematics; no model is "
                                 "served for it")})
        return None
    end = arm.flange_mm
    d6, why = _flange_distance(end, active["tool"])
    if d6 is not None:
        flange = {"mm": d6, "from": "controller",
                  "tool_offset_mm": list(active["tool"][:3])}
        arm = dataclasses.replace(
            arm, flange_mm=(0.0, 0.0, d6),
            provenance=(arm.provenance + "; the flange distance is its end "
                        "point less the active tool's offset"))
    else:
        from . import arm_reference as ref
        published = ref.REFERENCE.get(aid)
        if published is not None:
            flange = {"mm": published.lengths_mm[5], "from": "published",
                      "why": why}
            arm = dataclasses.replace(
                arm, flange_mm=(0.0, 0.0, published.lengths_mm[5]),
                provenance=(arm.provenance + "; the flange distance is the "
                            "published one, because " + why))
        else:
            flange = {"mm": end[2], "from": "end_point",
                      "why": (why + ", and nothing is published for this "
                              "model: the end point stands for the flange "
                              "and includes any active tool")}
            arm = dataclasses.replace(
                arm, provenance=(arm.provenance + "; the flange distance "
                                 "is the fitted end point, which includes "
                                 "any active tool"))
    ARMS[aid] = arm
    _remember(aid, {
        "accepted": True, **evidence, **sim,
        "end_point_mm": list(end), "flange": flange,
        "work_frame": "none" if active["work"] is not None else "not read",
        "published": _against_published(aid, arm, d6)})
    return arm
