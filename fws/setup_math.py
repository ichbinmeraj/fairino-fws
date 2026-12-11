"""The arithmetic behind tool, work-frame and payload setup.

WHY THIS IS HERE AND NOT ON THE CONTROLLER. Fairino controllers have their
own point-teaching calls (SetTcp4RefPoint / ComputeTcp4 and friends), but
they differ between firmware versions, they keep hidden state on the
controller between calls, and none of them has been proven on the firmware
this project runs. Everything below needs only one thing from the robot --
where the flange is -- so the same code serves every firmware, can be tested
without an arm, and reports how good its answer is instead of a bare number.

Nothing in this module talks to a robot or imports outside the standard
library.

CONVENTIONS. Millimetres and degrees. A pose is [x, y, z, rx, ry, rz] with
fixed-axis X-Y-Z angles, i.e. R = Rz(rz) . Ry(ry) . Rx(rx). That is the
Fairino convention as far as it is known; `check_euler_convention` tests it
against a controller's own forward kinematics without moving anything.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import Any

Vec = list[float]
Mat = list[list[float]]

EULER_CONVENTION = "fixed-axis XYZ, R = Rz(rz) * Ry(ry) * Rx(rx), degrees"

# -- thresholds ---------------------------------------------------------------
# Tool point. A fixed pointer touched by hand with a jogged arm lands within
# a fraction of a millimetre when done carefully; several millimetres of
# disagreement means a point was mis-touched or the tool moved in its clamp.
TCP_MIN_POINTS = 4
TCP_MAX_POINTS = 12
TCP_GOOD_MM = 1.0
TCP_REFUSE_MM = 3.0
# How well the set of orientations pins the tool point down. 0 means some
# direction of the tool offset is invisible to the measurement (every pose
# was a rotation about one axis); about 1 is four poses spread 60 degrees
# apart. Error in the answer is roughly touch error divided by this.
TCP_SPREAD_GOOD = 0.5
TCP_SPREAD_REFUSE = 0.2

# Direction points (tool axes, frame axes): how far the arm must travel for a
# direction to mean anything, and how much the orientation may drift while it
# is supposed to be held.
DIR_MIN_TRAVEL_MM = 20.0
DIR_GOOD_TRAVEL_MM = 50.0
DIR_MAX_ROT_DEG = 2.0
# Two directions that are supposed to span a plane must not be near parallel.
PLANE_MIN_ANGLE_DEG = 20.0


class SetupError(ValueError):
    """A refusal with a reason a person at the cell can act on."""


# -- small linear algebra -----------------------------------------------------
def _six(label: str, values: Any) -> Vec:
    try:
        out = [float(v) for v in values]
    except (TypeError, ValueError) as e:
        raise SetupError(f"{label} must be six numbers") from e
    if len(out) != 6 or not all(math.isfinite(v) for v in out):
        raise SetupError(f"{label} must be six finite numbers")
    return out


def _three(label: str, values: Any) -> Vec:
    try:
        out = [float(v) for v in values]
    except (TypeError, ValueError) as e:
        raise SetupError(f"{label} must be three numbers") from e
    if len(out) != 3 or not all(math.isfinite(v) for v in out):
        raise SetupError(f"{label} must be three finite numbers")
    return out


def mat_mul(a: Mat, b: Mat) -> Mat:
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)]
            for i in range(3)]


def mat_vec(a: Mat, v: Sequence[float]) -> Vec:
    return [sum(a[i][k] * v[k] for k in range(3)) for i in range(3)]


def transpose(a: Mat) -> Mat:
    return [[a[j][i] for j in range(3)] for i in range(3)]


def sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return [a[i] - b[i] for i in range(3)]


def add(a: Sequence[float], b: Sequence[float]) -> Vec:
    return [a[i] + b[i] for i in range(3)]


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(a[i] * b[i] for i in range(3))


def cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return [a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0]]


def norm(a: Sequence[float]) -> float:
    return math.sqrt(dot(a, a))


def unit(a: Sequence[float]) -> Vec:
    n = norm(a)
    if n < 1e-12:
        raise SetupError("two points are in the same place")
    return [v / n for v in a]


def rot_from_euler(rx: float, ry: float, rz: float) -> Mat:
    """Degrees to a rotation matrix, R = Rz . Ry . Rx."""
    a, b, c = (math.radians(v) for v in (rx, ry, rz))
    ca, sa, cb, sb, cc, sc = (math.cos(a), math.sin(a), math.cos(b),
                              math.sin(b), math.cos(c), math.sin(c))
    return [
        [cc * cb, cc * sb * sa - sc * ca, cc * sb * ca + sc * sa],
        [sc * cb, sc * sb * sa + cc * ca, sc * sb * ca - cc * sa],
        [-sb, cb * sa, cb * ca],
    ]


def euler_from_rot(r: Mat) -> Vec:
    """The inverse of rot_from_euler. At ry = +-90 the split between rx and
    rz is arbitrary; rz is set to 0 there, which still reproduces R."""
    sb = max(-1.0, min(1.0, -r[2][0]))
    if abs(sb) < 1.0 - 1e-9:
        ry = math.asin(sb)
        rx = math.atan2(r[2][1], r[2][2])
        rz = math.atan2(r[1][0], r[0][0])
    else:
        ry = math.copysign(math.pi / 2, sb)
        rz = 0.0
        rx = math.atan2(-r[1][2], r[1][1])
    return [math.degrees(rx), math.degrees(ry), math.degrees(rz)]


def rotation_angle_deg(r: Mat) -> float:
    """How far a rotation matrix turns, whatever its axis."""
    c = (r[0][0] + r[1][1] + r[2][2] - 1.0) / 2.0
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def pose_parts(pose: Sequence[float]) -> tuple[Mat, Vec]:
    return rot_from_euler(pose[3], pose[4], pose[5]), list(pose[:3])


def compose(a: Sequence[float], b: Sequence[float]) -> Vec:
    """Pose a followed by pose b expressed in a's frame."""
    ra, pa = pose_parts(a)
    rb, pb = pose_parts(b)
    return add(pa, mat_vec(ra, pb)) + euler_from_rot(mat_mul(ra, rb))


def invert(a: Sequence[float]) -> Vec:
    ra, pa = pose_parts(a)
    rt = transpose(ra)
    return [-v for v in mat_vec(rt, pa)] + euler_from_rot(rt)


def tool_point(flange: Sequence[float], tool_offset: Sequence[float]) -> Vec:
    """Where the tool point is in the base frame, given the flange pose."""
    r, p = pose_parts(flange)
    return add(p, mat_vec(r, tool_offset[:3]))


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting, for a small square system."""
    n = len(b)
    m = [[*row, b[i]] for i, row in enumerate(a)]
    scale = max((abs(v) for row in a for v in row), default=0.0) or 1.0
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-9 * scale:
            raise SetupError(
                "the points do not determine an answer: the tool was not "
                "tilted in enough different directions")
        m[col], m[piv] = m[piv], m[col]
        for r in range(col + 1, n):
            f = m[r][col] / m[col][col]
            for c in range(col, n + 1):
                m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        x[i] = (m[i][n] - sum(m[i][j] * x[j] for j in range(i + 1, n))) / m[i][i]
    return x


def _sym_eigenvalues(a: Mat) -> Vec:
    """Eigenvalues of a symmetric 3x3 by Jacobi rotations, ascending."""
    m = [row[:] for row in a]
    for _ in range(50):
        off = abs(m[0][1]) + abs(m[0][2]) + abs(m[1][2])
        if off < 1e-14:
            break
        for p, q in ((0, 1), (0, 2), (1, 2)):
            if abs(m[p][q]) < 1e-18:
                continue
            theta = (m[q][q] - m[p][p]) / (2.0 * m[p][q])
            t = math.copysign(1.0, theta) / (abs(theta)
                                             + math.sqrt(theta * theta + 1.0))
            c = 1.0 / math.sqrt(t * t + 1.0)
            s = t * c
            for k in range(3):
                mkp, mkq = m[k][p], m[k][q]
                m[k][p], m[k][q] = c * mkp - s * mkq, s * mkp + c * mkq
            for k in range(3):
                mpk, mqk = m[p][k], m[q][k]
                m[p][k], m[q][k] = c * mpk - s * mqk, s * mpk + c * mqk
    return sorted(m[i][i] for i in range(3))


# -- tool point ---------------------------------------------------------------
def solve_tcp(flanges: Sequence[Sequence[float]]) -> dict[str, Any]:
    """Tool point from flange poses that all touch one fixed point.

    Each pose says: flange position + flange rotation x tool offset = the
    fixed point. Tool offset and fixed point are the six unknowns; four poses
    give twelve equations, so the leftover disagreement is a real measure of
    how well the points were touched. Returns the answer AND that measure;
    `ok` is False when the answer should not be trusted.
    """
    if len(flanges) < TCP_MIN_POINTS:
        raise SetupError(
            f"need at least {TCP_MIN_POINTS} points touching the same fixed "
            f"point, got {len(flanges)}")
    if len(flanges) > TCP_MAX_POINTS:
        raise SetupError(f"at most {TCP_MAX_POINTS} points")
    poses = [_six(f"point {i + 1}", f) for i, f in enumerate(flanges)]
    parts = [pose_parts(p) for p in poses]

    # Normal equations of  [R_i  -I] [t; c] = -p_i.
    ata = [[0.0] * 6 for _ in range(6)]
    atb = [0.0] * 6
    for r, p in parts:
        rows = [[r[i][0], r[i][1], r[i][2],
                 -1.0 if i == 0 else 0.0,
                 -1.0 if i == 1 else 0.0,
                 -1.0 if i == 2 else 0.0] for i in range(3)]
        for i, row in enumerate(rows):
            for a in range(6):
                atb[a] += row[a] * -p[i]
                for b in range(6):
                    ata[a][b] += row[a] * row[b]
    x = _solve(ata, atb)
    t, c = x[:3], x[3:]

    residuals = [norm(sub(add(p, mat_vec(r, t)), c)) for r, p in parts]
    rms = math.sqrt(sum(v * v for v in residuals) / len(residuals))
    worst = max(residuals)

    # How much the orientations differ, as seen by the tool offset: the
    # smallest singular value of the stacked (R_i - R_mean).
    mean = [[sum(r[i][j] for r, _ in parts) / len(parts) for j in range(3)]
            for i in range(3)]
    spread_m = [[0.0] * 3 for _ in range(3)]
    for r, _ in parts:
        d = [[r[i][j] - mean[i][j] for j in range(3)] for i in range(3)]
        dtd = mat_mul(transpose(d), d)
        for i in range(3):
            for j in range(3):
                spread_m[i][j] += dtd[i][j]
    spread = math.sqrt(max(0.0, _sym_eigenvalues(spread_m)[0]))

    angles = [rotation_angle_deg(mat_mul(transpose(parts[i][0]), parts[j][0]))
              for i in range(len(parts)) for j in range(i + 1, len(parts))]

    problems: list[str] = []
    advice: list[str] = []
    if spread < TCP_SPREAD_REFUSE:
        problems.append(
            "the tool was tilted too little, or only around one axis, so "
            "part of the tool offset cannot be measured from these points")
        advice.append("touch the point again from clearly different "
                      "directions: aim for 30 degrees or more between "
                      "points, tilting both left/right and forward/back")
    elif spread < TCP_SPREAD_GOOD:
        advice.append("usable, but more tilt between the points would make "
                      "the result firmer")
    if worst > TCP_REFUSE_MM:
        bad = max(range(len(residuals)), key=lambda i: residuals[i])
        problems.append(
            f"the points disagree by up to {worst:.1f} mm; point {bad + 1} "
            f"fits worst")
        advice.append(f"re-touch point {bad + 1}. If it stays this bad, the "
                      f"tool may be loose or the pointer may have moved")
    elif worst > TCP_GOOD_MM:
        advice.append(f"points agree within {worst:.1f} mm; under "
                      f"{TCP_GOOD_MM:.0f} mm is the target for a careful touch")

    if problems:
        quality = "poor"
    elif spread >= TCP_SPREAD_GOOD and worst <= TCP_GOOD_MM:
        quality = "good"
    else:
        quality = "fair"
    return {
        "ok": not problems,
        "quality": quality,
        "position_mm": [round(v, 3) for v in t],
        "fixed_point_mm": [round(v, 3) for v in c],
        "residuals_mm": [round(v, 3) for v in residuals],
        "rms_mm": round(rms, 3),
        "worst_mm": round(worst, 3),
        "spread": round(spread, 3),
        "min_angle_between_points_deg": round(min(angles), 1),
        "max_angle_between_points_deg": round(max(angles), 1),
        "points": len(poses),
        "problems": problems,
        "advice": advice,
    }


def _held_direction(label: str, start: Sequence[float],
                    end: Sequence[float]) -> tuple[Vec, float, list[str]]:
    """Unit direction of a straight flange move made with the orientation
    held, in the base frame, with its length and any remarks."""
    a = _six(f"{label} start", start)
    b = _six(f"{label} end", end)
    ra, pa = pose_parts(a)
    rb, pb = pose_parts(b)
    turned = rotation_angle_deg(mat_mul(transpose(ra), rb))
    if turned > DIR_MAX_ROT_DEG:
        raise SetupError(
            f"{label}: the tool turned {turned:.1f} degrees during the move. "
            f"Keep the orientation fixed and move in a straight line "
            f"(X/Y/Z jog only)")
    d = sub(pb, pa)
    travel = norm(d)
    if travel < DIR_MIN_TRAVEL_MM:
        raise SetupError(
            f"{label}: the move was only {travel:.1f} mm; at least "
            f"{DIR_MIN_TRAVEL_MM:.0f} mm is needed for a direction to be "
            f"measurable")
    notes = []
    if travel < DIR_GOOD_TRAVEL_MM:
        notes.append(f"{label}: {travel:.0f} mm of travel works, "
                     f"{DIR_GOOD_TRAVEL_MM:.0f} mm or more is more accurate")
    return unit(d), travel, notes


def solve_tool_orientation(reference: Sequence[float],
                           z_point: Sequence[float],
                           x_point: Sequence[float] | None = None
                           ) -> dict[str, Any]:
    """Tool axes from one or two straight moves away from the fixed point.

    Start with the tool tip on the fixed point (`reference`). Keeping the
    orientation, back the tool straight off along its working direction and
    capture `z_point`: the fixed point then lies on tool +Z, so tool +Z is the
    direction the tool works in (spray axis, sanding normal). Optionally,
    from the reference again, move so the fixed point ends up on the tool's
    +X side and capture `x_point`. Without it X is chosen as close to the
    flange X as the new Z allows.
    """
    ref = _six("reference point", reference)
    r_ref, _ = pose_parts(ref)
    back, travel_z, notes = _held_direction("Z point", ref, z_point)
    z_base = [-v for v in back]                 # tool +Z points at the pointer

    if x_point is not None:
        side, travel_x, more = _held_direction("X point", ref, x_point)
        notes += more
        x_raw = [-v for v in side]
        angle = math.degrees(math.acos(max(-1.0, min(1.0, dot(z_base, x_raw)))))
        if not PLANE_MIN_ANGLE_DEG <= angle <= 180.0 - PLANE_MIN_ANGLE_DEG:
            raise SetupError(
                f"the X move is almost along the Z move ({angle:.0f} degrees "
                f"apart). Move sideways, roughly square to the tool axis")
        if abs(angle - 90.0) > 15.0:
            notes.append(f"the X move was {angle:.0f} degrees from the Z "
                         f"move; it is squared up, so only its side matters")
    else:
        travel_x = None
        x_raw = [r_ref[0][0], r_ref[1][0], r_ref[2][0]]       # flange X
        if abs(dot(x_raw, z_base)) > 0.95:                     # Z along flange X
            x_raw = [r_ref[0][1], r_ref[1][1], r_ref[2][1]]

    y_base = unit(cross(z_base, x_raw))
    x_base = cross(y_base, z_base)
    r_tool_base = [[x_base[i], y_base[i], z_base[i]] for i in range(3)]
    r_tool = mat_mul(transpose(r_ref), r_tool_base)           # in the flange
    return {
        "rotation_deg": [round(v, 3) + 0.0 for v in euler_from_rot(r_tool)],
        "z_travel_mm": round(travel_z, 1),
        "x_travel_mm": None if travel_x is None else round(travel_x, 1),
        "x_axis": "taught" if x_point is not None else "nearest to flange X",
        "advice": notes,
    }


# -- work frame ---------------------------------------------------------------
def solve_frame(origin: Sequence[float], x_point: Sequence[float],
                xy_point: Sequence[float]) -> dict[str, Any]:
    """A work frame from three tool-point positions in the base frame.

    `origin` is the frame origin, `x_point` is anywhere along +X, `xy_point`
    is anywhere on the +Y side of the XY plane. Z follows by the right-hand
    rule, so for a table taught left-to-right then away from you, Z is up.
    """
    o = _three("origin", origin)
    px = _three("X point", x_point)
    pxy = _three("XY point", xy_point)

    vx = sub(px, o)
    vy = sub(pxy, o)
    lx, ly = norm(vx), norm(vy)
    for label, length in (("origin to X point", lx), ("origin to XY point", ly)):
        if length < DIR_MIN_TRAVEL_MM:
            raise SetupError(
                f"{label} is only {length:.1f} mm; at least "
                f"{DIR_MIN_TRAVEL_MM:.0f} mm is needed, and the further "
                f"apart the points the more accurate the frame")
    angle = math.degrees(math.acos(
        max(-1.0, min(1.0, dot(vx, vy) / (lx * ly)))))
    if not PLANE_MIN_ANGLE_DEG <= angle <= 180.0 - PLANE_MIN_ANGLE_DEG:
        raise SetupError(
            f"the three points are almost in a line ({angle:.0f} degrees at "
            f"the origin). Put the third point well off the X axis")

    x = unit(vx)
    z = unit(cross(x, vy))
    y = cross(z, x)
    r = [[x[i], y[i], z[i]] for i in range(3)]

    advice = []
    if min(lx, ly) < 100.0:
        advice.append("points under 100 mm apart make the frame's angles "
                      "sensitive to touch error; spread them as far as the "
                      "part allows")
    # 1 mm of touch error over the shorter arm, as an angle.
    sensitivity = math.degrees(math.atan2(1.0, min(lx, ly)))
    return {
        # "+ 0.0" turns a rounded -0.0 into 0.0: nobody should read a sign
        # into a zero.
        "pose": [round(v, 3) + 0.0 for v in (*o, *euler_from_rot(r))],
        "x_length_mm": round(lx, 1),
        "xy_length_mm": round(ly, 1),
        "angle_at_origin_deg": round(angle, 1),
        "deg_per_mm_of_touch_error": round(sensitivity, 3),
        "advice": advice,
    }


# -- payload ------------------------------------------------------------------
def combine_payload(parts: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Total mass and centre of gravity of everything bolted to the flange.

    Each part is {"name", "mass_kg", "cog_mm": [x, y, z]} with the centre of
    gravity measured from the flange centre, in the flange frame.
    """
    if not parts:
        raise SetupError("list at least one part")
    total = 0.0
    moment = [0.0, 0.0, 0.0]
    clean = []
    for i, part in enumerate(parts):
        name = str(part.get("name") or f"part {i + 1}")[:64]
        try:
            mass = float(part.get("mass_kg"))
        except (TypeError, ValueError) as e:
            raise SetupError(f"{name}: mass_kg must be a number") from e
        if not math.isfinite(mass) or mass <= 0:
            raise SetupError(f"{name}: mass must be above 0 kg")
        cog = _three(f"{name} centre of gravity",
                     part.get("cog_mm", [0.0, 0.0, 0.0]))
        total += mass
        for k in range(3):
            moment[k] += mass * cog[k]
        clean.append({"name": name, "mass_kg": mass, "cog_mm": cog})
    return {
        "mass_kg": round(total, 4),
        "cog_mm": [round(v / total, 2) for v in moment],
        "parts": clean,
    }


# -- orientation convention ---------------------------------------------------
_CHECK_JOINTS: tuple[tuple[float, ...], ...] = (
    (10.0, -70.0, 80.0, -100.0, -60.0, 20.0),
    (-40.0, -100.0, 110.0, -60.0, 70.0, -30.0),
)
_CHECK_STEP_DEG = 25.0
_CHECK_TOL_DEG = 0.1
_CHECK_TOL_MM = 0.5


def check_euler_convention(forward_kin: Callable[[list[float]], Sequence[float]]
                           ) -> dict[str, Any]:
    """Test the angle convention against a controller's forward kinematics.

    Pure calculation on the controller, no motion. Two facts hold for any
    six-axis arm, whatever its link lengths: turning joint 1 turns the whole
    pose about the base Z axis by that angle, and turning joint 6 turns the
    tool by that angle. If the three reported angles are read with the wrong
    convention, the first fails at any tilted pose.
    """
    worst_deg = 0.0
    worst_mm = 0.0
    for q in _CHECK_JOINTS:
        base = _six("forward kinematics", forward_kin(list(q)))
        r0, p0 = pose_parts(base)

        q1 = list(q)
        q1[0] += _CHECK_STEP_DEG
        r1, p1 = pose_parts(_six("forward kinematics", forward_kin(q1)))
        rz = rot_from_euler(0.0, 0.0, _CHECK_STEP_DEG)
        err = rotation_angle_deg(mat_mul(transpose(mat_mul(rz, r0)), r1))
        worst_deg = max(worst_deg, err)
        worst_mm = max(worst_mm, norm(sub(mat_vec(rz, p0), p1)))

        q6 = list(q)
        q6[5] += _CHECK_STEP_DEG
        r6, _ = pose_parts(_six("forward kinematics", forward_kin(q6)))
        turned = rotation_angle_deg(mat_mul(transpose(r0), r6))
        worst_deg = max(worst_deg, abs(turned - _CHECK_STEP_DEG))

    ok = worst_deg <= _CHECK_TOL_DEG and worst_mm <= _CHECK_TOL_MM
    return {
        "status": "verified" if ok else "mismatch",
        "convention": EULER_CONVENTION,
        "worst_angle_error_deg": round(worst_deg, 4),
        "worst_position_error_mm": round(worst_mm, 3),
        "samples": len(_CHECK_JOINTS),
        "note": ("the controller's own forward kinematics agree with this "
                 "angle convention" if ok else
                 "the controller's forward kinematics do NOT behave as this "
                 "angle convention predicts. Tool points taught by touching "
                 "are still checked by their own fit, but taught tool "
                 "ROTATIONS and work-frame ANGLES must not be trusted until "
                 "this is resolved"),
    }
