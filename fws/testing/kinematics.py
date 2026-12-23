"""Kinematics for the fake controller.

Two arms live here for now. `arm(aid)` (SimArm, below) moves a real FR arm:
the gateway's own chain from fws/model.py, the flange and the active tool,
with error 112 outside reach or joint ranges. `forward`/`inverse` just
below are the older schematic arm (not an accurate FR5), which the fake
still uses until it is switched over to SimArm.

The schematic arm:

Forward and inverse are exact inverses of each other; reachability, joint
limits and singular configurations are real, so the fake can return error 112
the way the controller does.
"""
from __future__ import annotations

import math

D1 = 152.0      # base to shoulder
A2 = 425.0      # upper arm
A3 = 395.0      # forearm
D6 = 100.0      # wrist to TCP

REACH = A2 + A3 + D6


def forward(joints: list[float]) -> list[float]:
    """Joint angles (degrees) -> TCP pose [x, y, z, rx, ry, rz]."""
    j1, j2, j3, j4, j5, j6 = (math.radians(j) for j in joints)

    r = A2 * math.cos(j2) + A3 * math.cos(j2 + j3) + D6
    z = D1 + A2 * math.sin(j2) + A3 * math.sin(j2 + j3)

    x = r * math.cos(j1)
    y = r * math.sin(j1)

    # Orientation is a deliberately simple, invertible map. It is not a real
    # spherical wrist; it exists so that IK can recover the joints exactly.
    rx = math.degrees(j4)
    ry = math.degrees(j5)
    rz = math.degrees(j6)
    return [round(v, 4) for v in (x, y, z, rx, ry, rz)]


class Unreachable(ValueError):
    """No inverse solution exists -- the controller reports error 112."""


def inverse(pose: list[float], reference: list[float] | None = None
            ) -> list[float]:
    """TCP pose -> joint angles (degrees). Raises Unreachable when outside."""
    x, y, z, rx, ry, rz = pose

    j1 = math.atan2(y, x)

    # Distance from the shoulder to the wrist, in the arm plane.
    r = math.hypot(x, y) - D6
    zz = z - D1
    planar = math.hypot(r, zz)

    # The overall envelope, checked FIRST and in Cartesian terms. The planar
    # test below subtracts the tool length before measuring, so without this a
    # pose beyond the envelope could parse as reachable. A fake more permissive
    # than the robot is the dangerous direction: a path validates here and the
    # arm refuses it there.
    envelope = math.sqrt(x * x + y * y + z * z)
    if envelope > REACH:
        raise Unreachable(
            f"target {envelope:.1f} mm from the base, beyond the "
            f"{REACH:.1f} mm envelope"
        )

    if planar > (A2 + A3) or planar < abs(A2 - A3):
        raise Unreachable(
            f"target {planar:.1f} mm from shoulder, workspace is "
            f"{abs(A2 - A3):.1f}..{A2 + A3:.1f} mm"
        )

    cos_j3 = (r * r + zz * zz - A2 * A2 - A3 * A3) / (2 * A2 * A3)
    cos_j3 = max(-1.0, min(1.0, cos_j3))
    sin_j3 = math.sqrt(max(0.0, 1.0 - cos_j3 * cos_j3))

    # Elbow branch: prefer the one nearer the reference pose, mirroring
    # GetInverseKin(config=-1), which solves from the current joint position.
    if reference is not None and reference[2] < 0:
        sin_j3 = -sin_j3
    j3 = math.atan2(sin_j3, cos_j3)
    j2 = math.atan2(zz, r) - math.atan2(A3 * math.sin(j3), A2 + A3 * math.cos(j3))

    return [round(v, 4) for v in (
        math.degrees(j1), math.degrees(j2), math.degrees(j3),
        rx, ry, rz,
    )]


# ------------------------------------------------------------- the real arm
#
# The functions above move a schematic arm. What follows moves the arm the
# gateway itself believes in: the chain in fws/model.py (measured on an FR5
# and an FR20, the vendor's published lengths for every other FR model), the
# flange, and the active tool, with angles in fws/setup_math's convention.
# A point the simulator reports is therefore the point the gateway's model,
# the console and the URDF put the same joints at.

from dataclasses import dataclass  # noqa: E402

from .. import arms as _arms  # noqa: E402
from .. import model as _model  # noqa: E402
from .. import setup_math as _sm  # noqa: E402

# What GetJointSoftLimitDeg answers on the FR5 the fake models (robot
# software v3.8.5.1): the catalogue's ranges with J6 at +-360, the option
# the catalogue names.
FR5_SOFT_LIMITS: tuple[tuple[float, float], ...] = (
    (-175.0, 175.0), (-265.0, 85.0), (-160.0, 160.0),
    (-265.0, 85.0), (-175.0, 175.0), (-360.0, 360.0),
)

# How close a candidate must land to count as reaching the target. Poses
# come in rounded to 4 decimals, as the controller's answers do.
_SOLVED_MM = 0.01
_SOLVED_DEG = 0.01
# |sin J5| below this is the wrist singularity: J4 and J6 share one axis.
_WRIST_SINGULAR = 1e-4
_EPS = 1e-9


class OutsideJointRanges(Unreachable):
    """The pose is within reach, but every solution leaves a joint range.
    The controller answers error 112 for this too."""


def _limits_for(aid: str) -> tuple[tuple[tuple[float, float], ...], str]:
    """Joint ranges for an arm id, and where they came from.

    The FR5 keeps the soft limits the fake has always reported. Every other
    arm takes the catalogue's ranges; a variant the catalogue does not list
    takes its base model's. Never a full turn: a simulator looser than the
    arm passes a path the arm refuses."""
    if aid == "fr5":
        return FR5_SOFT_LIMITS, "the FR5's soft limits on v3.8.5.1"
    spec = _arms.SPECS.get(aid) or _arms.SPECS.get(aid.split("-")[0])
    if spec is None:
        raise ValueError(f"no joint ranges catalogued for {aid!r}")
    src = ("the catalogue's ranges for " + spec.label
           + ("" if spec.id == aid else f", the base model of {aid.upper()}"))
    return tuple(spec.joint_range_deg), src


def _dh(theta: float, d: float, a: float, alpha: float) -> list[list[float]]:
    """One standard Denavit-Hartenberg transform, 4 x 4."""
    ct, st = math.cos(theta), math.sin(theta)
    ca, sa = math.cos(alpha), math.sin(alpha)
    return [[ct, -st * ca, st * sa, a * ct],
            [st, ct * ca, -ct * sa, a * st],
            [0.0, sa, ca, d],
            [0.0, 0.0, 0.0, 1.0]]


def _mul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)]
            for i in range(4)]


def _inv(t: list[list[float]]) -> list[list[float]]:
    """Inverse of a rigid 4 x 4 transform."""
    r = [[t[j][i] for j in range(3)] for i in range(3)]
    p = [-sum(r[i][k] * t[k][3] for k in range(3)) for i in range(3)]
    return [r[0] + [p[0]], r[1] + [p[1]], r[2] + [p[2]],
            [0.0, 0.0, 0.0, 1.0]]


def _pose_to_t(pose) -> list[list[float]]:
    r, p = _sm.pose_parts(pose)
    return [[*list(r[0]), p[0]], [*list(r[1]), p[1]],
            [*list(r[2]), p[2]], [0.0, 0.0, 0.0, 1.0]]


def _wrap(a: float) -> float:
    """Radians into (-pi, pi]."""
    a = math.fmod(a + math.pi, 2 * math.pi)
    if a <= 0.0:
        a += 2 * math.pi
    return a - math.pi


@dataclass(frozen=True)
class SimArm:
    """One FR arm as the simulator moves it.

    `arm` is the gateway's own chain (fws.model), `limits` the joint ranges
    in degrees the inverse refuses outside of. `measured` is False for an
    arm whose chain is the vendor's published lengths: no controller of that
    model has been compared with it, so the simulator moves the arm FWS
    expects, not one anyone has seen."""

    aid: str
    arm: _model.Arm
    limits: tuple[tuple[float, float], ...]
    limits_from: str
    measured: bool

    @property
    def label(self) -> str:
        return self.aid.upper()

    @property
    def model_string(self) -> str:
        """What GetSoftwareVersion names the arm, in the controller's shape
        ('FR5-V1-002(V6.0)'). fws.arms.arm_id reads it back to `aid`."""
        return f"{self.label}-V1-002(V6.0)"

    @property
    def reach_mm(self) -> float:
        return self.arm.reach_mm

    def _lengths(self) -> tuple[float, float, float, float, float, float]:
        d1, a2, a3, d4, d5 = _model.lengths_of(self.arm)
        return d1, a2, a3, d4, d5, self.arm.flange_mm[2]

    # -- forward ----------------------------------------------------------
    def flange(self, joints) -> list[float]:
        """Joint angles (degrees) -> flange pose [x, y, z, rx, ry, rz] in the
        base frame: what GetActualToolFlangePose reports."""
        if len(joints) != 6:
            raise ValueError(f"six joint angles required, got {len(joints)}")
        fr = _model.frames(self.arm, [float(j) for j in joints])
        r, _ = fr[-1]
        p = _model.flange_point(self.arm, fr)
        return list(p) + _sm.euler_from_rot([list(row) for row in r])

    def forward(self, joints, tool=None) -> list[float]:
        """Joint angles (degrees) -> pose of the tool point, base frame.

        `tool` is the active tool's offset from the flange, six numbers
        (x, y, z, rx, ry, rz) in the flange frame, as GetTCPOffset reports
        it; None or zeros for the bare flange. This is what GetForwardKin
        and GetActualTCPPose answer on the controller: the active tool's
        point, not the flange."""
        pose = self.flange(joints)
        if tool is not None and any(tool):
            pose = _sm.compose(pose, list(tool)[:6])
        return [round(v, 4) + 0.0 for v in pose]

    # -- inverse ----------------------------------------------------------
    def solutions(self, flange_pose, j6_singular: float = 0.0
                  ) -> list[list[float]]:
        """Every joint set that puts the flange at `flange_pose`; see
        configurations()."""
        return [q for _, q in self.configurations(flange_pose, j6_singular)]

    def configuration(self, joints) -> int | None:
        """Which of the eight arm configurations (0-7: shoulder, wrist and
        elbow side, as the configurations() loops number them) a joint set
        is in. None when it is none of them (it does not land)."""
        q = [float(v) for v in joints]
        for cfg, cand in self.configurations(self.flange(q), j6_singular=q[5]):
            if all(abs((a - b + 180.0) % 360.0 - 180.0) < 1e-3
                   for a, b in zip(cand, q, strict=True)):
                return cfg
        return None

    def configurations(self, flange_pose, j6_singular: float = 0.0
                       ) -> list[tuple[int, list[float]]]:
        """Every joint set (degrees, each in (-180, 180]) that puts the
        flange at `flange_pose`, up to eight. Empty when out of reach. At
        the wrist singularity (J5 at 0) every J6 has a solution; the ones
        returned have J6 at `j6_singular`. Each comes with its
        configuration number: bit 2 the shoulder side, bit 1 the wrist
        side (the sign of J5), bit 0 the elbow side (the sign of J3).

        Closed form for the FR structure (the six-axis layout with parallel
        shoulder, elbow and wrist-1 axes), each candidate then checked
        against fws.model's own forward kinematics: an answer that does not
        land on the target is dropped, so a slip in the algebra shows as a
        refusal and never as a wrong joint set."""
        d1, a2, a3, d4, d5, d6 = self._lengths()
        a = (0.0, -a2, -a3, 0.0, 0.0, 0.0)
        d = (d1, 0.0, 0.0, d4, d5, d6)
        al = (math.pi / 2, 0.0, 0.0, math.pi / 2, -math.pi / 2, 0.0)
        t = _pose_to_t(flange_pose)
        target = [t[i][3] for i in range(3)]
        # Wrist point: back off the flange along the last axis.
        px = t[0][3] - d6 * t[0][2]
        py = t[1][3] - d6 * t[1][2]
        rho = math.hypot(px, py)
        if rho < d4 - _EPS:
            return []
        phi = math.acos(min(1.0, d4 / rho)) if rho > 0 else 0.0
        psi = math.atan2(py, px)
        out: list[tuple[int, list[float]]] = []
        for s1 in (1.0, -1.0):
            q1 = psi + s1 * phi + math.pi / 2
            c1, sn1 = math.cos(q1), math.sin(q1)
            c5 = (t[0][3] * sn1 - t[1][3] * c1 - d4) / d6
            if abs(c5) > 1.0 + 1e-9:
                continue
            c5 = max(-1.0, min(1.0, c5))
            for s5 in (1.0, -1.0):
                q5 = s5 * math.acos(c5)
                sin5 = math.sin(q5)
                if abs(sin5) < _WRIST_SINGULAR:
                    # Wrist singular: J4 and J6 share an axis and any J6
                    # has a solution. Take the one asked for; J2-J4 follow.
                    q6 = math.radians(j6_singular)
                else:
                    q6 = math.atan2((-t[0][1] * sn1 + t[1][1] * c1) / sin5,
                                    (t[0][0] * sn1 - t[1][0] * c1) / sin5)
                t14 = _mul(_mul(_inv(_dh(q1, d[0], a[0], al[0])), t),
                           _inv(_mul(_dh(q5, d[4], a[4], al[4]),
                                     _dh(q6, d[5], a[5], al[5]))))
                # Frame 1's z is J2's axis: J2, J3 and J4 turn in its x-y
                # plane, and d4 lies along that z.
                x, y = t14[0][3], t14[1][3]
                reach = math.hypot(x, y)
                c3 = (reach * reach - a2 * a2 - a3 * a3) / (2 * a2 * a3)
                if abs(c3) > 1.0 + 1e-9:
                    continue
                c3 = max(-1.0, min(1.0, c3))
                for s3 in (1.0, -1.0):
                    q3 = s3 * math.acos(c3)
                    q2 = (math.atan2(y, x)
                          - math.atan2(a[2] * math.sin(q3),
                                       a[1] + a[2] * math.cos(q3)))
                    t13 = _mul(_dh(q2, d[1], a[1], al[1]),
                               _dh(q3, d[2], a[2], al[2]))
                    t34 = _mul(_inv(t13), t14)
                    q4 = math.atan2(t34[1][0], t34[0][0])
                    q = [math.degrees(_wrap(v))
                         for v in (q1, q2, q3, q4, q5, q6)]
                    if self._lands(q, target, t):
                        cfg = ((s1 < 0) << 2) | ((s5 < 0) << 1) | (s3 < 0)
                        out.append((cfg, q))
        return out

    def _lands(self, q, target, t) -> bool:
        fr = _model.frames(self.arm, q)
        p = _model.flange_point(self.arm, fr)
        if math.dist(p, target) > _SOLVED_MM:
            return False
        r, _ = fr[-1]
        rt = [[t[i][j] for j in range(3)] for i in range(3)]
        diff = _sm.mat_mul([list(row) for row in r], _sm.transpose(rt))
        return _sm.rotation_angle_deg(diff) < _SOLVED_DEG

    def _nearest_in_range(self, q, ref) -> list[float] | None:
        """`q` with each joint moved by whole turns to the value nearest
        the reference that is inside its range; None if a joint has none."""
        out = []
        for v, r, (lo, hi) in zip(q, ref, self.limits, strict=True):
            options = [v + 360.0 * k for k in range(-2, 3)
                       if lo - 1e-9 <= v + 360.0 * k <= hi + 1e-9]
            if not options:
                return None
            out.append(min(options, key=lambda o, r=r: abs(o - r)))
        return out

    def inverse(self, pose, reference=None, tool=None) -> list[float]:
        """Tool-point pose -> joint angles (degrees): the solution in the
        same arm configuration as `reference` (all zeros when None), each
        joint moved by whole turns to the side of the reference, within the
        joint ranges.

        That is GetInverseKinRef, and GetInverseKin(config=-1), which the
        SDK describes as solving near the current joints. Keeping the
        reference's configuration is what keeps a straight line on one
        branch until it meets a singularity. When that configuration has no
        solution inside the ranges, the nearest other one (least sum of
        squared joint differences) is the answer; what the controller does
        there is not published. Raises Unreachable (error 112) when no joint
        set reaches the pose, OutsideJointRanges (also 112) when every one
        that does leaves a range.

        At a wrist singularity (J5 at 0) J4 and J6 turn about one line and
        any J6 has a solution; the simulator keeps J6 at the reference. The controller
        may refuse a motion through there (fault group 10, singular pose);
        that is a motion-time fault, not an answer of the inverse."""
        if len(pose) != 6:
            raise ValueError(f"six pose values required, got {len(pose)}")
        ref = [float(v) for v in (reference or [0.0] * 6)]
        target = [float(v) for v in pose]
        if tool is not None and any(tool):
            target = _sm.compose(target, _sm.invert(list(tool)[:6]))
        raw = self.configurations(target, j6_singular=ref[5])
        want = _pose_to_t(target)
        at = [want[0][3], want[1][3], want[2][3]]
        if not raw:
            dist = math.sqrt(sum(v * v for v in target[:3]))
            where = ("beyond its reach" if dist > self.reach_mm else
                     "too close to its base or at an orientation the "
                     "wrist cannot take there")
            raise Unreachable(
                f"no {self.label} joint set reaches that pose: the flange "
                f"would be {dist:.1f} mm from the base, {where} (reach "
                f"{self.reach_mm:.0f} mm)")
        fixed = []
        for cfg, q in raw:
            n = self._nearest_in_range(q, ref)
            if n is not None and self._lands(n, at, want):
                fixed.append((cfg, n))
        if not fixed:
            raise OutsideJointRanges(
                f"that pose is within the {self.label}'s reach, but every "
                f"joint set for it leaves a joint range ({self.limits_from})")
        mine = self.configuration(ref)
        same = [q for cfg, q in fixed if cfg == mine]

        def far(q):
            return sum((a - b) ** 2 for a, b in zip(q, ref, strict=True))
        best = min(same or [q for _, q in fixed], key=far)
        return [round(v, 4) + 0.0 for v in best]


_CACHE: dict[str, SimArm] = {}


def arm(aid: str = "fr5") -> SimArm:
    """The simulator's arm for an FR model id ('fr5', 'fr20', 'fr10', ...).

    Every model fws.arm_reference has lengths for: the measured chain for
    the FR5 and FR20, the vendor's published lengths (measured=False) for
    the rest. ValueError for any other id."""
    from .. import arm_reference as ref
    key = (aid or "").strip().lower()
    if key in _CACHE:
        return _CACHE[key]
    chain = ref.reference_arm(key)
    if chain is None:
        known = ", ".join(sorted(ref.REFERENCE))
        raise ValueError(f"no chain for arm {aid!r}; the simulator knows "
                         f"{known}")
    limits, src = _limits_for(key)
    sim = SimArm(key, chain, limits, src, chain.measured)
    _CACHE[key] = sim
    return sim


def known_arms() -> list[str]:
    """Every arm id the simulator can move."""
    from .. import arm_reference as ref
    return sorted(ref.REFERENCE)
