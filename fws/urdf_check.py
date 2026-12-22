"""Check someone else's URDF of an FR arm against the reference.

    fws --check-urdf fairino5_v6.urdf --arm fr5

WHY. FAIRINO's own URDF files, and the forks of them that integrators keep,
describe the right robot with the wrong inertials. Each link's centre of
mass is the number FAIRINO's manual prints, written into the URDF link
frame as it stands. That puts it outside the link, which no body's centre
of mass can be. Read in the link's DH frame and converted, the same number
lands inside the link (see fws/arm_dynamics.py). This module finds that in
any file and says by how much, so the claim can be checked by anyone with a
clone, and a fork can be checked before it is simulated.

WHAT IT COMPARES, none of it dependent on the link names or link frames
the file's author chose, or on where the arm stands in the file's world, as
long as the base link's own frame and the joint zeros are the reference's:

1. Lengths. The file's chain is run through forward kinematics at the joint
   sets the gateway uses to fit a controller, and the FR link lengths are
   fitted to the result.
2. Centres of mass. Each link's inertial origin is carried to the base frame
   with every joint at zero, and compared with where the reference puts the
   same link's centre of mass.
3. The link's own shape, when its mesh can be read. Is the inertial origin
   inside the bounding box of the link's mesh? Is it inside once it is read
   as a DH-frame value and converted? This needs no manual, only the file.
4. Inertia tensors. On the links whose DH frame is turned from the link
   frame (1, 4 and 5 of an FR arm), is the tensor the one in FAIRINO's own
   URDF, unchanged? And, with a mesh, does the order of its three moments
   agree with a uniform solid of that shape as written, or only when it is
   read in the DH frame?

WHAT IT DOES NOT DO. It does not weigh anything. A file whose masses or
tensors are its author's own is shown next to the reference, not called
wrong.

UNTRUSTED INPUT. The file and its meshes are somebody else's. A document
with a DOCTYPE or an ENTITY is not parsed, a mesh path that leaves the
package directory is not opened, only binary STL is read, and sizes are
capped. Nothing in the file is executed or fetched.

Stdlib only.
"""
from __future__ import annotations

import math
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from . import arm_dynamics as dyn
from . import arm_reference as ref
from . import model as model_mod
from .model import Mat3, Vec3, mat_mul, mat_vec

MAX_URDF_BYTES = 20 * 1024 * 1024
MAX_STL_BYTES = 50 * 1024 * 1024
#: A length that differs by less than this is the same length.
LENGTH_NOTE_MM = 0.005
#: A fit that leaves more than this at the flange is worth a note.
NEARLY_MM = 0.01
#: A centre of mass further than this from the reference's is a problem.
COM_PROBLEM_MM = 5.0
#: The manual prints two decimals: closer than this is the same number.
SAME_NUMBER_MM = 0.02
#: Slack on the bounding-box test.
MESH_SLACK_MM = 0.5
#: Two tensors closer than this, as a fraction of their size, are the same.
TENSOR_SAME = 0.01
#: A mesh with more triangles than this gets a bounding box and no moments.
MAX_MOMENT_TRIANGLES = 300_000
#: Open area over total area above which a mesh is not a closed solid.
MESH_OPEN = 0.001
#: Two moments of a mesh closer than this fraction of the largest are a tie.
MOMENT_TIE = 0.02

_NAMES = ("d1", "a2", "a3", "d4", "d5", "d6")
_MOVING = ("revolute", "continuous")


@dataclass(frozen=True)
class LengthFinding:
    name: str
    urdf_mm: float
    reference_mm: float

    @property
    def is_problem(self) -> bool:
        return (abs(self.urdf_mm - self.reference_mm)
                > model_mod.FIT_TOLERANCE_MM)


@dataclass(frozen=True)
class InertialFinding:
    link: int                       # 1 to 6
    name: str                       # the file's own name for the link
    written_mm: Vec3                # the inertial origin, as written
    expected_mm: Vec3               # the reference's, in the file's frame
    off_by_mm: float
    manual_gap_mm: float            # written, from the manual's DH number
    mass_kg: float | None
    reference_mass_kg: float
    # Against the link's own mesh. None: no mesh was read.
    inside_own_mesh: bool | None = None
    expected_inside_own_mesh: bool | None = None
    as_dh_inside_own_mesh: bool | None = None
    # Is the tensor the one in FAIRINO's URDF, not turned into the link
    # frame? None: the DH frame has the link frame's axes on this link, so
    # there is nothing to turn; or the file has no tensor.
    tensor_is_unrotated_dh: bool | None = None
    # None: no closed mesh, or turning the tensor does not change the order
    # of its moments, or the mesh's own moments are too close to call.
    tensor_matches_mesh_as_written: bool | None = None
    tensor_matches_mesh_as_dh: bool | None = None

    @property
    def is_unconverted_dh(self) -> bool:
        """The manual's DH-frame number, to the digits it prints."""
        return self.manual_gap_mm < SAME_NUMBER_MM

    @property
    def com_is_problem(self) -> bool:
        return self.off_by_mm > COM_PROBLEM_MM

    @property
    def is_problem(self) -> bool:
        return self.com_is_problem or self.tensor_is_unrotated_dh is True


@dataclass
class Report:
    path: str
    arm: str
    fits: bool = True
    fit_rms_mm: float = 0.0
    lengths: list[LengthFinding] = field(default_factory=list)
    inertials: list[InertialFinding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def length_problems(self) -> int:
        return sum(1 for f in self.lengths if f.is_problem)

    def problems(self) -> int:
        return ((0 if self.fits else 1) + self.length_problems()
                + sum(1 for f in self.inertials if f.is_problem))

    def text(self) -> str:
        label = ref.REFERENCE[self.arm].label
        out = [f"{Path(self.path).name} against the {label} reference", ""]
        if not self.fits:
            out.append(
                f"The chain does not fit an FR arm in the reference's base "
                f"frame and joint zeros (residual {self.fit_rms_mm:g} mm). "
                f"Lengths and centres of mass were not compared.")
            out += [f"note: {n}" for n in self.notes]
            return "\n".join(out) + "\n"
        out.append("Lengths, mm, fitted to where the file's chain puts the "
                   "flange")
        if not self.lengths:
            out.append("  agree with the reference")
        for f in self.lengths:
            out.append(
                f"  {f.name}  {_mm(f.urdf_mm)} fitted from the file, "
                f"{_mm(f.reference_mm)} in the reference"
                + ("" if f.is_problem else "  (a rounding, not a problem)"))
        if self.inertials:
            out += ["", "Centres of mass, mm, each in the file's own link "
                        "frame"]
            out += self._com_table()
            out += self._com_summary()
        tensors = self._tensor_summary()
        if tensors:
            out += ["", "Inertia tensors", *tensors]
        if self.problems() == 0:
            out += ["", "nothing to report: "
                    + ("lengths and centres of mass agree"
                       if self.inertials else "lengths agree")
                    + " with the reference"]
        if self.notes:
            out.append("")
        out += [f"note: {n}" for n in self.notes]
        return "\n".join(out) + "\n"

    def _com_table(self) -> list[str]:
        rows = [("link", "name", "written", "reference", "apart", "")]
        for f in self.inertials:
            marks = []
            if f.com_is_problem and f.is_unconverted_dh:
                marks.append("the manual's number")
            elif f.com_is_problem and f.manual_gap_mm <= COM_PROBLEM_MM:
                marks.append(f"{f.manual_gap_mm:.1f} mm from the manual's "
                             "number")
            if f.inside_own_mesh is not None:
                marks.append("inside its mesh" if f.inside_own_mesh
                             else "outside its mesh")
            if (f.mass_kg is not None
                    and abs(f.mass_kg - f.reference_mass_kg) > 0.005):
                marks.append(f"mass {f.mass_kg:g} kg, manual "
                             f"{f.reference_mass_kg:g} kg")
            rows.append((str(f.link), f.name, _fmt(f.written_mm),
                         _fmt(f.expected_mm), f"{f.off_by_mm:.1f} mm",
                         "; ".join(marks)))
        widths = [max(len(r[k]) for r in rows) for k in range(5)]
        return ["  " + "  ".join(
            [r[k].ljust(widths[k]) for k in range(5)] + [r[5]]).rstrip()
            for r in rows]

    def _com_summary(self) -> list[str]:
        out = []
        wrong = [f for f in self.inertials if f.com_is_problem]
        n = len(self.inertials)
        exact = sum(1 for f in wrong if f.is_unconverted_dh)
        if exact:
            out.append(
                f"  {exact} of {n} {_are(exact)} the manual's numbers as "
                f"printed, placed in the URDF link frame. The manual does "
                f"not name their frame. The reference reads them in each "
                f"link's DH frame and converts them.")
        checked = [f for f in self.inertials if f.inside_own_mesh is not None]
        if checked:
            m = len(checked)
            outside = sum(1 for f in checked if not f.inside_own_mesh)
            as_dh = sum(1 for f in checked if f.as_dh_inside_own_mesh)
            out.append(
                f"  As written, {outside} of {m} {_are(outside)} outside "
                f"the bounding box of the link's own mesh.")
            if outside:
                out.append(
                    f"  Read as DH-frame values and converted, {as_dh} of "
                    f"{m} {_are(as_dh)} inside it.")
        return ["", *out] if out else out

    def _tensor_summary(self) -> list[str]:
        out = []
        turned = [f for f in self.inertials
                  if f.tensor_is_unrotated_dh is not None]
        pasted = [f for f in turned if f.tensor_is_unrotated_dh]
        if pasted:
            out.append(
                f"  {len(pasted)} of {len(turned)} links whose DH frame is "
                f"turned from the link frame "
                f"({', '.join(str(f.link) for f in turned)}) "
                f"{'has' if len(pasted) == 1 else 'have'} the tensor of "
                f"FAIRINO's own URDF unchanged. The reference reads it in "
                f"the DH frame and turns it into the link frame.")
        shaped = [f for f in self.inertials
                  if f.tensor_matches_mesh_as_written is not None]
        if shaped:
            m = len(shaped)
            written = sum(1 for f in shaped
                          if f.tensor_matches_mesh_as_written)
            as_dh = sum(1 for f in shaped if f.tensor_matches_mesh_as_dh)
            out.append(
                f"  Against a uniform solid of the link's own mesh, the "
                f"order of the three moments agrees on {written} of {m} as "
                f"written and on {as_dh} of {m} read in the DH frame.")
        return out


def _are(n: int) -> str:
    return "is" if n == 1 else "are"


def _mm(v: float) -> str:
    return f"{round(v, 2) + 0.0:g}"


def _fmt(v: Vec3) -> str:
    return "(" + ", ".join(f"{x + 0.0:.2f}" for x in v) + ")"


# ----------------------------------------------------------------- reading

def _parse(path: Path) -> ET.Element:
    if path.stat().st_size > MAX_URDF_BYTES:
        raise ValueError(f"{path.name} is larger than a URDF has any reason "
                         "to be; not read")
    # Decoded here, and handed to the parser as text, so that what is
    # searched for a DOCTYPE is exactly what the parser reads: an encoding
    # named in the file cannot put one out of sight.
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{path.name} is not UTF-8 text; not read") from None
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError(f"{path.name} has a DOCTYPE or ENTITY declaration; "
                         "not read")
    try:
        return ET.fromstring(text)
    except ET.ParseError as e:
        raise ValueError(f"{path.name} is not well-formed XML: {e}") from e


def _num(text: str | None, what: str) -> float:
    try:
        v = float(text) if text is not None else math.nan
    except ValueError:
        v = math.nan
    if not math.isfinite(v):
        raise ValueError(f"{what} is not a number: {text!r}")
    return v


def _nums(text: str | None, default: Vec3, what: str = "a value") -> Vec3:
    if not text:
        return default
    parts = text.split()
    if len(parts) != 3:
        raise ValueError(f"{what}: expected three numbers, got {text!r}")
    return (_num(parts[0], what), _num(parts[1], what), _num(parts[2], what))


def _rpy(roll: float, pitch: float, yaw: float) -> Mat3:
    """URDF's fixed-axis roll, pitch, yaw: R = Rz(yaw) Ry(pitch) Rx(roll)."""
    cr, sr = math.cos(roll), math.sin(roll)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cy, sy = math.cos(yaw), math.sin(yaw)
    return ((cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr),
            (sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr),
            (-sp, cp * sr, cp * cr))


def _about(axis: Vec3, q: float) -> Mat3:
    x, y, z = axis
    n = math.sqrt(x * x + y * y + z * z)
    if n < 1e-9:
        raise ValueError("a joint axis of zero length")
    x, y, z = x / n, y / n, z / n
    c, s, t = math.cos(q), math.sin(q), 1.0 - math.cos(q)
    return ((t * x * x + c, t * x * y - s * z, t * x * z + s * y),
            (t * x * y + s * z, t * y * y + c, t * y * z - s * x),
            (t * x * z - s * y, t * y * z + s * x, t * z * z + c))


def _transpose(m: Mat3) -> Mat3:
    return ((m[0][0], m[1][0], m[2][0]), (m[0][1], m[1][1], m[2][1]),
            (m[0][2], m[1][2], m[2][2]))


def _add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _chain(root: ET.Element) -> list[ET.Element]:
    """The arm inside the file: the joints from its first revolute joint to
    its sixth, in order, and the one fixed joint beyond when there is
    exactly one (the flange). A world under the arm, a table beside it and a
    gripper on it are not part of it."""
    above: dict[str, ET.Element] = {}           # a link -> the joint it hangs on
    below: dict[str, list[ET.Element]] = {}     # a link -> the joints on it
    for j in root.findall("joint"):
        parent, child = j.find("parent"), j.find("child")
        if (parent is None or child is None or not parent.get("link")
                or not child.get("link")):
            raise ValueError(f"joint {j.get('name')!r} has no parent or child")
        if child.get("link") in above:
            raise ValueError(f"link {child.get('link')!r} hangs on two joints")
        above[child.get("link")] = j
        below.setdefault(parent.get("link"), []).append(j)

    def from_the_root(j: ET.Element) -> list[ET.Element]:
        path = [j]
        while True:
            up = above.get(path[-1].find("parent").get("link"))
            if up is None:
                return path[::-1]
            if any(up is k for k in path):
                raise ValueError("the joints form a loop")
            path.append(up)

    arms = []
    for j in root.findall("joint"):
        if j.get("type") in _MOVING:
            path = from_the_root(j)
            if sum(1 for k in path if k.get("type") in _MOVING) == 6:
                arms.append(path)
    if not arms:
        raise ValueError("expected a chain of six revolute joints, found "
                         "none: not a six-axis arm")
    if len(arms) > 1:
        raise ValueError(f"found {len(arms)} chains of six revolute joints "
                         "in the file; it can check one arm at a time")
    path = arms[0]
    first = next(i for i, j in enumerate(path) if j.get("type") in _MOVING)
    chain = path[first:]
    beyond = [j for j in below.get(chain[-1].find("child").get("link"), [])
              if j.get("type") == "fixed"]
    if len(beyond) == 1:
        chain.append(beyond[0])
    return chain


def _frames(chain: list[ET.Element],
            joints_deg: tuple[float, ...]) -> tuple[list[tuple[Mat3, Vec3]],
                                                    Vec3]:
    """(R, p), millimetres, of the link each moving joint carries; and the
    origin of the last frame in the chain. All in the frame of the link the
    first joint hangs from, the arm's own base: where that base stands in
    somebody's world is not the arm's business."""
    r: Mat3 = model_mod._I3
    p: Vec3 = (0.0, 0.0, 0.0)
    out, k = [], 0
    for j in chain:
        o = j.find("origin")
        what = f"joint {j.get('name')!r}"
        xyz = _nums(o.get("xyz") if o is not None else None,
                    (0.0, 0.0, 0.0), what + " origin xyz")
        rpy = _nums(o.get("rpy") if o is not None else None,
                    (0.0, 0.0, 0.0), what + " origin rpy")
        p = _add(p, mat_vec(r, (xyz[0] * 1000.0, xyz[1] * 1000.0,
                                xyz[2] * 1000.0)))
        r = mat_mul(r, _rpy(*rpy))
        if j.get("type") in _MOVING:
            ax = j.find("axis")
            axis = _nums(ax.get("xyz") if ax is not None else None,
                         (1.0, 0.0, 0.0), what + " axis")
            r = mat_mul(r, _about(axis, math.radians(joints_deg[k])))
            k += 1
            out.append((r, p))
    return out, p


# ------------------------------------------------------------------ meshes

@dataclass(frozen=True)
class _Mesh:
    lo: Vec3                    # bounding box in the link frame, mm
    hi: Vec3
    #: (ixx, iyy, izz) of a uniform solid of this shape about its centroid,
    #: in the link frame's axes, in arbitrary units. None unless the mesh is
    #: a closed solid of a size this module will integrate.
    moments: Vec3 | None


def _link_mesh(link: ET.Element, urdf: Path,
               package_root: Path) -> _Mesh | None:
    """The link's mesh, or None when there is no binary STL this module is
    willing to open."""
    for kind in ("collision", "visual"):
        for el in link.findall(kind):
            mesh = el.find("geometry/mesh")
            if mesh is None or not mesh.get("filename"):
                continue
            o = el.find("origin")
            what = f"link {link.get('name')!r} {kind}"
            if o is not None and any(abs(v) > 1e-9 for v in _nums(
                    o.get("rpy"), (0.0, 0.0, 0.0), what + " origin rpy")):
                continue                # a turned mesh: not handled here
            shift = _nums(o.get("xyz") if o is not None else None,
                          (0.0, 0.0, 0.0), what + " origin xyz")
            scale = _nums(mesh.get("scale"), (1.0, 1.0, 1.0),
                          what + " mesh scale")
            path = _resolve(mesh.get("filename"), urdf, package_root)
            found = _read_stl(path, scale, shift) if path else None
            if found is not None:
                return found
    return None


def _resolve(filename: str, urdf: Path, package_root: Path) -> Path | None:
    """A mesh path from the file, confined to the package directory."""
    if filename.startswith("package://"):
        rest = filename[len("package://"):]
        _, _, rel = rest.partition("/")
        candidate = package_root / rel
    elif filename.startswith("file://"):
        candidate = Path(filename[len("file://"):])
    else:
        candidate = urdf.parent / filename
    try:
        resolved = candidate.resolve()
        resolved.relative_to(package_root.resolve())
    except (OSError, ValueError):
        return None
    if resolved.suffix.lower() != ".stl" or not resolved.is_file():
        return None
    return resolved


def _read_stl(path: Path, scale: Vec3, shift: Vec3) -> _Mesh | None:
    """A binary STL placed in the link frame: v * scale + shift, in metres
    as ROS meshes are, reported in millimetres."""
    size = path.stat().st_size
    if size < 84 or size > MAX_STL_BYTES:
        return None
    data = path.read_bytes()
    (count,) = struct.unpack_from("<I", data, 80)
    if count == 0 or 84 + 50 * count != len(data):
        return None                     # ASCII STL or damaged: not read
    integrate = count <= MAX_MOMENT_TRIANGLES
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    vol = 0.0
    first = [0.0, 0.0, 0.0]             # sum of det/24 * (a + b + c)
    second = [0.0, 0.0, 0.0]            # sum of det/120 * (...), diagonal
    area = [0.0, 0.0, 0.0]
    area_abs = 0.0
    for tri in struct.iter_unpack("<12fH", memoryview(data)[84:]):
        v = [tri[k] * scale[k % 3] + shift[k % 3] for k in range(3, 12)]
        for k in range(9):
            if not math.isfinite(v[k]):
                return None
            i = k % 3
            if v[k] < lo[i]:
                lo[i] = v[k]
            if v[k] > hi[i]:
                hi[i] = v[k]
        if not integrate:
            continue
        ax, ay, az, bx, by, bz, cx, cy, cz = v
        det = (ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx)
               + az * (bx * cy - by * cx))
        vol += det / 6.0
        for i, (a, b, c) in enumerate(((ax, bx, cx), (ay, by, cy),
                                       (az, bz, cz))):
            t = a + b + c
            first[i] += det / 24.0 * t
            second[i] += det / 120.0 * (a * a + b * b + c * c + t * t)
        nx = (by - ay) * (cz - az) - (bz - az) * (cy - ay)
        ny = (bz - az) * (cx - ax) - (bx - ax) * (cz - az)
        nz = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        area[0] += nx
        area[1] += ny
        area[2] += nz
        area_abs += math.sqrt(nx * nx + ny * ny + nz * nz)
    box = (tuple(x * 1000.0 for x in lo), tuple(x * 1000.0 for x in hi))
    moments = None
    if integrate and area_abs > 0.0 and abs(vol) > 0.0:
        open_part = math.sqrt(sum(x * x for x in area)) / area_abs
        if open_part <= MESH_OPEN:
            # About the centroid: C_ii = sum x_i^2 dV - V c_i^2.
            c2 = [second[i] / vol - (first[i] / vol) ** 2 for i in range(3)]
            if all(x > 0.0 for x in c2):
                moments = (c2[1] + c2[2], c2[0] + c2[2], c2[0] + c2[1])
    return _Mesh(box[0], box[1], moments)


def _inside(p: Vec3, mesh: _Mesh) -> bool:
    return all(mesh.lo[i] - MESH_SLACK_MM <= p[i] <= mesh.hi[i] + MESH_SLACK_MM
               for i in range(3))


# ----------------------------------------------------------------- tensors

def _tensor(el: ET.Element | None, what: str) -> Mat3 | None:
    if el is None:
        return None
    ixx, ixy, ixz, iyy, iyz, izz = (
        _num(el.get(k, "0"), f"{what} {k}")
        for k in ("ixx", "ixy", "ixz", "iyy", "iyz", "izz"))
    return ((ixx, ixy, ixz), (ixy, iyy, iyz), (ixz, iyz, izz))


def _turn(q: Mat3, t: Mat3) -> Mat3:
    return mat_mul(mat_mul(q, t), _transpose(q))


def _apart(a: Mat3, b: Mat3) -> float:
    """|a - b| over |b|, Frobenius."""
    num = math.sqrt(sum((a[i][j] - b[i][j]) ** 2
                        for i in range(3) for j in range(3)))
    den = math.sqrt(sum(b[i][j] ** 2 for i in range(3) for j in range(3)))
    return num / den if den > 0.0 else math.inf


def _order(moments: Vec3) -> tuple[int, ...]:
    return tuple(sorted(range(3), key=lambda k: moments[k]))


def _diag(t: Mat3) -> Vec3:
    return (t[0][0], t[1][1], t[2][2])


def _against_shape(written: Mat3, as_dh: Mat3,
                   mesh: _Mesh | None) -> tuple[bool | None, bool | None]:
    """Does the order of the tensor's moments agree with a uniform solid of
    the link's shape: as written, and read in the DH frame?"""
    if mesh is None or mesh.moments is None:
        return None, None
    a, b = _order(_diag(written)), _order(_diag(as_dh))
    if a == b:
        return None, None               # turning it changes nothing
    m = sorted(mesh.moments)
    if min(m[1] - m[0], m[2] - m[1]) < MOMENT_TIE * m[2]:
        return None, None               # the shape itself is too even
    want = _order(mesh.moments)
    return a == want, b == want


# -------------------------------------------------------------------- check

def check(path: str | Path, aid: str,
          package_root: str | Path | None = None) -> Report:
    """Compare the URDF at `path` with the reference for arm `aid`.

    `package_root` is the directory `package://<name>/` stands for when the
    file names its meshes; the URDF's grandparent directory when not given,
    which is right for the usual `<package>/urdf/<file>.urdf` layout.

    KeyError for an unknown arm, ValueError for a file this will not or
    cannot read."""
    r = ref.REFERENCE.get(aid)
    if r is None:
        raise KeyError(aid)
    path = Path(path)
    root_dir = (Path(package_root) if package_root is not None
                else path.resolve().parent.parent)
    root = _parse(path)
    chain = _chain(root)
    rep = Report(str(path), aid)

    samples = []
    for q in model_mod.FIT_POSES:
        _, end = _frames(chain, q)
        samples.append((list(q), list(end)))
    fitted, evidence = model_mod.fit_arm("checked", samples)
    rep.fit_rms_mm = evidence["rms_mm"]
    if evidence["rms_mm"] > model_mod.FIT_TOLERANCE_MM:
        rep.fits = False
        return rep

    if evidence["rms_mm"] > NEARLY_MM:
        rep.notes.append(
            f"the file's chain is not exactly an FR chain: the best fit "
            f"leaves {evidence['rms_mm']:.2f} mm (rms) at the flange")
    got = [fitted.chain[1].xyz_mm[2], -fitted.chain[2].xyz_mm[0],
           -fitted.chain[3].xyz_mm[0], fitted.chain[4].xyz_mm[2],
           fitted.chain[5].xyz_mm[2]]
    end = fitted.flange_mm
    if abs(end[0]) < 0.5 and abs(end[1]) < 0.5 and end[2] > 1.0:
        got.append(end[2])
    else:
        rep.notes.append("the file has no single fixed frame after joint "
                         "6, so d6 was not compared")
    for name, mine, theirs in zip(_NAMES, r.lengths_mm, got, strict=False):
        if abs(theirs - mine) >= LENGTH_NOTE_MM:
            rep.lengths.append(LengthFinding(name, round(theirs, 3), mine))

    d = dyn.DYNAMICS.get(aid)
    if d is None:
        rep.notes.append(f"no published dynamics for the {r.label}, so "
                         "centres of mass were not compared")
        return rep
    if d.trust == ref.CONFLICT:
        rep.notes.append(f"FAIRINO's manual and FAIRINO's own URDF disagree "
                         f"on the {r.label}'s masses and centres of mass; "
                         "the manual's are the reference here")
    dh = [(row["a_mm"], row["d_mm"], row["alpha_rad"])
          for row in ref.dh_rows(r)]

    links = {ln.get("name"): ln for ln in root.findall("link")}
    zero = (0.0,) * 6
    theirs_at_zero, _ = _frames(chain, zero)
    mine_at_zero = model_mod.frames(ref.reference_arm(aid), list(zero))[1:]
    expected = dyn.com_link_mm(aid)
    moving = [j for j in chain if j.get("type") in _MOVING]
    for i, j in enumerate(moving):
        name = j.find("child").get("link")
        ine = links[name].find("inertial") if name in links else None
        if ine is None:
            rep.notes.append(f"link {i + 1} ({name}) has no inertial")
            continue
        what = f"link {name!r} inertial"
        o = ine.find("origin")
        xyz = _nums(o.get("xyz") if o is not None else None,
                    (0.0, 0.0, 0.0), what + " origin")
        written = (xyz[0] * 1000.0, xyz[1] * 1000.0, xyz[2] * 1000.0)
        rot, at = theirs_at_zero[i]
        back = _transpose(rot)
        in_base = _add(at, mat_vec(rot, written))
        my_rot, my_at = mine_at_zero[i]
        want_base = _add(my_at, mat_vec(my_rot, expected[i]))
        want = mat_vec(back, _sub(want_base, at))
        # The link's DH frame, where the manual's numbers live: at the far
        # end of the link, turned by the link's twist.
        a_mm, d_mm, alpha = dh[i]
        dh_rot = mat_mul(my_rot, model_mod._rot_x(alpha))
        dh_at = _add(my_at, mat_vec(my_rot, (a_mm, 0.0, d_mm)))
        as_dh = mat_vec(back, _sub(_add(dh_at, mat_vec(dh_rot, written)), at))
        to_file = mat_mul(back, dh_rot)     # DH-frame axes to the file's

        published = d.links[i].inertia_dh
        printed: Mat3 = ((published[0], published[1], published[2]),
                         (published[1], published[3], published[4]),
                         (published[2], published[4], published[5]))
        tensor = _tensor(ine.find("inertia"), what)
        if tensor is not None and o is not None and o.get("rpy"):
            # The inertial may have its own orientation: into the link's.
            tensor = _turn(_rpy(*_nums(o.get("rpy"), (0.0, 0.0, 0.0),
                                       what + " origin rpy")), tensor)
        unrotated = None
        shape: tuple[bool | None, bool | None] = (None, None)
        mesh = _link_mesh(links[name], path, root_dir)
        if tensor is not None:
            if _apart(_turn(to_file, printed), printed) > TENSOR_SAME:
                unrotated = _apart(tensor, printed) < TENSOR_SAME
            shape = _against_shape(tensor, _turn(to_file, tensor), mesh)
        mass = ine.find("mass")
        rep.inertials.append(InertialFinding(
            link=i + 1, name=name, written_mm=written, expected_mm=want,
            off_by_mm=math.dist(in_base, want_base),
            manual_gap_mm=math.dist(written, d.links[i].com_dh_mm),
            mass_kg=(_num(mass.get("value"), what + " mass")
                     if mass is not None and mass.get("value") else None),
            reference_mass_kg=d.links[i].mass_kg,
            inside_own_mesh=_inside(written, mesh) if mesh else None,
            expected_inside_own_mesh=_inside(want, mesh) if mesh else None,
            as_dh_inside_own_mesh=_inside(as_dh, mesh) if mesh else None,
            tensor_is_unrotated_dh=unrotated,
            tensor_matches_mesh_as_written=shape[0],
            tensor_matches_mesh_as_dh=shape[1]))
    if rep.inertials and all(f.inside_own_mesh is None
                             for f in rep.inertials):
        rep.notes.append(
            "no mesh could be read (binary STL, inside the package "
            "directory), so the links' own shapes were not used")
    return rep
