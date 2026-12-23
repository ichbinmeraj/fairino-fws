"""The fake controller's arm: a real FR arm, as the gateway models it.

`arm(aid)` moves the gateway's own chain from fws/model.py -- measured on an
FR5 and an FR20, the vendor's published lengths for every other FR model --
with the flange and the active tool, angles in fws/setup_math's convention.
A point the simulator reports is therefore the point the gateway's model,
the console and the served URDF put the same joints at.

The inverse is closed form for the FR structure and solves from the
reference joints for the active tool's point. Every answer is checked
against fws.model's forward kinematics; outside the joint ranges or the
arm's reach it raises Unreachable, which the fake answers as the
controller does (error 112, or 38 for a target beyond reach on 3.9.8 and
later). It must never be looser than the arm: a path that validates here
and is refused there is the dangerous direction.

WHAT IS MEASURED: tests/data/fr20_ikref_398.json, 67 GetInverseKinRef
answers from an FR20 on 3.9.8 with tool (0, 0, 128), all read with the arm
at one pose on 23 Dec 2026. tests/test_simulator_arm.py holds the simulator
to every row:
  * the 60 solved rows: the same joints to 0.01 degrees, from seeds up to
    217 degrees from the answer, answers in configurations 0, 4, 5 and 7;
  * the 7 refused rows, with the arm's codes: one beyond reach (38), one
    too close to the base (112), and five whose seed's configuration has
    no joint set inside the ranges while another configuration has (112).
  * The branch rule. "The seed's configuration only, refuse otherwise"
    fits 67 of 67 rows (codes, and joints within 0.01 degrees); "the
    nearest of all joint sets" fits 57. In the 10 rows where the nearest
    joint set is in another configuration, the controller kept the seed's.
    The simulator applies the first rule.
  * The ranges it refused by. The FR20's own soft limits (GetJointSoftLimitDeg
    on 3.9.8) are [-175, 175], [-265, 85], [-160, 160], [-265, 85],
    [-175, 175], [-175, 175], the catalogue's ranges the simulator uses,
    joint for joint. In the five range refusals the seed's configuration
    needs J4 at 89.3 against the reported 85.

WHAT IS NOT MEASURED (say so here when you find more):
  * Whether the controller's answer depends on where the arm stands: every
    row was read from the same arm pose.
  * An arm whose soft limits were changed from the catalogue's: the
    simulator always uses the catalogue's (the FR5's are its own table).
  * How close to a limit the controller still answers: 89.3 against 85 is
    the only distance seen.
  * A seed whose configuration cannot be told (on a shoulder, elbow or
    wrist singularity): the simulator takes the side its signs give.
  * Other tools, user and tool frames other than the base, other models
    than the FR20, other firmware.
  * A wrist singularity (J5 at 0) is solved, J6 kept at the reference. The
    controller can refuse a motion through there as a fault (group 10,
    singular pose); the simulator does not.
  * Agreeing with this arm proves nothing about a real one: it is the same
    chain the gateway checks against. fws.model says so in its verdict.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .. import arms as _arms
from .. import model as _model
from .. import setup_math as _sm


class Unreachable(ValueError):
    """No inverse solution exists -- the controller reports error 112
    (38 for BeyondReach on 3.9.8 and later; see FakeController)."""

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


class BeyondReach(Unreachable):
    """The target is farther from the base than the arm reaches."""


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
        solution inside the ranges the answer is OutsideJointRanges (error
        112), even when another configuration has one: the FR20 refused
        rather than switch (see the module docstring), so a Cartesian jog
        stops at the range instead of jumping branch. Raises Unreachable
        (error 112, or BeyondReach) when no joint set reaches the pose.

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
            raise (BeyondReach if dist > self.reach_mm else Unreachable)(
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
        if not same:
            raise OutsideJointRanges(
                f"the {self.label} reaches that pose, but not in the "
                f"reference's configuration ({mine}) inside its joint ranges "
                f"({self.limits_from}); the controller refuses rather than "
                f"switch configuration")

        def far(q):
            return sum((a - b) ** 2 for a, b in zip(q, ref, strict=True))
        best = min(same, key=far)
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
