"""Build models/<arm>.json for every FR arm from FAIRINO's own meshes.

    pip install numpy scipy pyfqmr    # tool-only; nothing ships but the JSON
    git clone https://github.com/FAIR-INNOVATION/fairino_gazebo /tmp/fg
    git -C /tmp/fg checkout 4dd54d3
    python tools/make_arm_meshes.py /tmp/fg            # writes + reports
    python tools/make_arm_meshes.py /tmp/fg --check    # report only

SOURCE. fairino_gazebo has one package per arm. Each URDF names two meshes
per link, modelled in that link's URDF frame: a visual one (COLLADA, the
arm as it looks, with its material colour) and a collision one (STL, a
coarser hull). This tool uses the visual one; --kind collision takes the
other. The console
draws every link in ITS OWN frame: the chain FWS serves (fws/model.py and
fws/arm_reference.py), which follows the manual's lengths and the
controller's own GetForwardKin, not the URDF's. The two frames are not always
the same, so this tool never trusts the URDF's numbers. For every link it:

  1. runs both chains forward over many joint sets and takes the transform
     from the console's link frame to the URDF's link frame;
  2. checks that transform is CONSTANT (a mesh carried by it then moves
     exactly as the URDF would move it), reporting the worst wander of any
     mesh vertex in millimetres -- a stray offset beside a joint axis shows
     up here;
  3. bakes the transform into the vertices, so the JSON is in the console's
     frames and the viewer needs no per-arm case.

Known URDF quirks this absorbs: fr3c puts the last link's frame on the
flange face (100 mm along joint 6), fr5l carries 45 mm of d4 on joint 3 and
turns the wrist frames 180 degrees about their axes, and FR3WML, FR3WMS and
fr3c add sub-millimetre stray offsets. A link whose vertices would wander by
more than LIMIT_MM fails the run.

The meshes are welded and decimated with pyfqmr towards FACES triangles a
link, stopping where the surface would start to move (see decimate()): an
arm comes out at 21 000 to 47 000 triangles. Then rounded to whole
millimetres and renamed base_link, j1_Link .. j6_Link. Each link carries
`c`, the RGB of the material covering most of it, which the viewer shades
it with.
"""
from __future__ import annotations

import argparse
import json
import math
import struct
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

COMMIT = "4dd54d3"

# arm id -> (package, (d1, a2, a3, d4, d5, d6) mm). Lengths are the ones
# FWS serves (fws/arm_reference.py): measured for fr5 and fr20, FAIRINO's
# manual and URDF for the rest.
ARMS: dict[str, tuple[str, tuple[float, ...]]] = {
    "fr3":     ("fr3v6",  (140, 280, 240, 102, 102, 100)),
    "fr3-wms": ("fr3wms", (140, 280, 240, 102, 102, 100)),
    "fr3-wml": ("fr3wml", (140, 425, 395, 102, 102, 100)),
    "fr3-c":   ("fr3c",   (140, 280, 240, 102, 102, 100)),
    "fr5":     ("fr5v6",  (152, 425, 395, 102, 102, 100)),
    "fr5-c":   ("fr5c",   (140, 425, 395, 102, 102, 100)),
    "fr5-wml": ("fr5l",   (180, 970, 816, 159, 114, 106)),
    "fr10":    ("fr10v6", (180, 700, 586, 159, 114, 106)),
    "fr16":    ("fr16v6", (180, 520, 400, 159, 114, 106)),
    "fr20":    ("fr20v6", (215, 1000, 716, 166, 138, 120)),
    "fr30":    ("fr30v6", (215, 700, 536, 166, 138, 120)),
}
# Arms left out of a run with no --arms (none: every body is built here).
DEFAULT_SKIP: set[str] = set()

NAMES = ["base_link"] + [f"j{i}_Link" for i in range(1, 7)]
FACES = 2500
LIMIT_MM = 3.0
TWISTS = (0.0, math.pi / 2, 0.0, 0.0, math.pi / 2, -math.pi / 2)


# --- transforms --------------------------------------------------------------

def rot_x(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


def rot_z(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def rpy(r, p, y):
    cr, sr, cp, sp = math.cos(r), math.sin(r), math.cos(p), math.sin(p)
    rx = np.array([[1, 0, 0], [0, cr, -sr], [0, sr, cr]])
    ry = np.array([[cp, 0, sp], [0, 1, 0], [-sp, 0, cp]])
    return rot_z(y) @ ry @ rx


def hom(R, p):
    T = np.eye(4)
    T[:3, :3] = R
    T[:3, 3] = p
    return T


def console_chain(lengths):
    """(xyz mm, twist) per joint: kin.js's recipe."""
    d1, a2, a3, d4, d5, _ = lengths
    xyz = [(0, 0, 0), (0, 0, d1), (-a2, 0, 0), (-a3, 0, 0), (0, 0, d4), (0, 0, d5)]
    return [(np.array(x, float), TWISTS[i]) for i, x in enumerate(xyz)]


def console_frames(chain, q):
    out, T = [np.eye(4)], np.eye(4)
    for (xyz, tw), qi in zip(chain, q, strict=True):
        T = T @ hom(rot_x(tw), xyz) @ hom(rot_z(qi), np.zeros(3))
        out.append(T)
    return out


def urdf_frames(joints, q):
    out, T = [np.eye(4)], np.eye(4)
    for (Tm, axis), qi in zip(joints, q, strict=True):
        if not np.allclose(axis, (0, 0, 1)):
            raise SystemExit(f"joint axis {axis} is not +z; extend the tool")
        T = T @ Tm @ hom(rot_z(qi), np.zeros(3))
        out.append(T)
    return out


# --- URDF and STL --------------------------------------------------------

def floats(s, n=3):
    v = [float(x) for x in (s or "").split()]
    return v if len(v) == n else [0.0] * n


def read_urdf(path: Path, kind: str = "visual"):
    """Revolute joints in chain order and the mesh per link: the `visual`
    one (COLLADA, the arm as it looks) or the `collision` one (STL)."""
    root = ET.parse(path).getroot()
    meshes = {}
    for link in root.findall("link"):
        c = link.find(kind)
        if c is None:
            continue
        o = c.find("origin")
        m = c.find("geometry/mesh")
        if m is None:
            continue
        Tm = hom(rpy(*floats(o.get("rpy") if o is not None else "")),
                np.array(floats(o.get("xyz") if o is not None else "")) * 1000)
        meshes[link.get("name")] = (m.get("filename"), Tm, m.get("scale"))
    by_parent = {}
    for j in root.findall("joint"):
        by_parent[j.find("parent").get("link")] = j
    link, joints, links = "base_link", [], ["base_link"]
    while link in by_parent and len(joints) < 6:
        j = by_parent[link]
        o = j.find("origin")
        Tm = hom(rpy(*floats(o.get("rpy"))), np.array(floats(o.get("xyz"))) * 1000)
        if j.get("type") != "revolute":
            raise SystemExit(f"{path}: joint {j.get('name')} is {j.get('type')}")
        axis = np.array(floats(j.find("axis").get("xyz")))
        joints.append((Tm, axis))
        link = j.find("child").get("link")
        links.append(link)
    if len(joints) != 6:
        raise SystemExit(f"{path}: found {len(joints)} revolute joints, not 6")
    return joints, links, meshes


def read_stl(path: Path) -> np.ndarray:
    """Triangles (n, 3, 3) in the file's units. Binary or ASCII."""
    data = path.read_bytes()
    if len(data) >= 84:
        n = struct.unpack_from("<I", data, 80)[0]
        if 84 + 50 * n == len(data):
            rec = np.frombuffer(data, dtype=np.dtype([
                ("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]),
                count=n, offset=84)
            return rec["v"].astype(np.float64)
    text = data.decode("ascii", "replace").splitlines()
    pts = [list(map(float, ln.split()[1:4])) for ln in text
           if ln.strip().startswith("vertex")]
    return np.array(pts, float).reshape(-1, 3, 3)


_C = "{http://www.collada.org/2005/11/COLLADASchema}"


def read_dae(path: Path):
    """Triangles (n, 3, 3) in metres and one RGB per triangle, from a
    COLLADA file: every <triangles> of every geometry the scene places,
    with the scene's node transforms and the file's unit applied."""
    root = ET.parse(path).getroot()
    unit = root.find(f"{_C}asset/{_C}unit")
    scale = float(unit.get("meter", "1")) if unit is not None else 1.0
    up = root.find(f"{_C}asset/{_C}up_axis")
    if up is not None and up.text.strip() != "Z_UP":
        raise SystemExit(f"{path}: up axis {up.text}; extend the tool")

    colour = {}                                   # material id -> rgb
    effects = {}
    for e in root.iter(f"{_C}effect"):
        for c in e.iter(f"{_C}color"):
            if c.get("sid") == "diffuse":
                effects[e.get("id")] = [float(x) for x in c.text.split()[:3]]
    for m in root.iter(f"{_C}material"):
        ie = m.find(f"{_C}instance_effect")
        if ie is not None:
            colour[m.get("id")] = effects.get(ie.get("url", "")[1:])

    geoms = {}
    for g in root.iter(f"{_C}geometry"):
        mesh = g.find(f"{_C}mesh")
        if mesh is None:
            continue
        src = {}
        for sc in mesh.findall(f"{_C}source"):
            fa = sc.find(f"{_C}float_array")
            acc = sc.find(f"{_C}technique_common/{_C}accessor")
            stride = int(acc.get("stride", "3")) if acc is not None else 3
            src[sc.get("id")] = np.array(fa.text.split(), float).reshape(-1, stride)
        verts = {}
        for v in mesh.findall(f"{_C}vertices"):
            for i in v.findall(f"{_C}input"):
                if i.get("semantic") == "POSITION":
                    verts[v.get("id")] = src[i.get("source")[1:]]
        parts = []
        for kind in ("polylist", "polygons", "tristrips", "trifans"):
            if mesh.find(f"{_C}{kind}") is not None:
                raise SystemExit(f"{path}: <{kind}> not handled; extend the tool")
        for tr in mesh.findall(f"{_C}triangles"):
            ins = tr.findall(f"{_C}input")
            stride = max(int(i.get("offset")) for i in ins) + 1
            vin = next(i for i in ins if i.get("semantic") == "VERTEX")
            pos = verts[vin.get("source")[1:]][:, :3]
            idx = np.array(tr.find(f"{_C}p").text.split(), int)
            idx = idx.reshape(-1, stride)[:, int(vin.get("offset"))]
            parts.append((pos[idx].reshape(-1, 3, 3), tr.get("material")))
        geoms[g.get("id")] = parts

    tris, cols = [], []

    def walk(node, T):
        for c in node:
            tag = c.tag.replace(_C, "")
            if tag == "matrix":
                T = T @ np.array(c.text.split(), float).reshape(4, 4)
            elif tag in ("translate", "rotate", "scale"):
                raise SystemExit(f"{path}: <{tag}> not handled; extend the tool")
        for ig in node.findall(f"{_C}instance_geometry"):
            bind = {im.get("symbol"): im.get("target")[1:]
                    for im in ig.iter(f"{_C}instance_material")}
            for t, mat in geoms.get(ig.get("url")[1:], []):
                w = t @ T[:3, :3].T + T[:3, 3]
                if np.linalg.det(T[:3, :3]) < 0:
                    w = w[:, ::-1]                # keep the winding outward
                tris.append(w * scale)
                rgb = colour.get(bind.get(mat, mat)) or [0.8, 0.8, 0.8]
                cols.append(np.tile(rgb, (len(w), 1)))
        for child in node.findall(f"{_C}node"):
            walk(child, T)

    for scene in root.iter(f"{_C}visual_scene"):
        for node in scene.findall(f"{_C}node"):
            walk(node, np.eye(4))
    if not tris:
        raise SystemExit(f"{path}: the scene places no triangles")
    return np.concatenate(tris), np.concatenate(cols)


def main_colour(tris, cols):
    """The colour covering the most surface, as 0-255 RGB."""
    area = np.linalg.norm(np.cross(tris[:, 1] - tris[:, 0],
                                   tris[:, 2] - tris[:, 0]), axis=1)
    key = np.round(cols * 255).astype(int)
    uniq, inv = np.unique(key, axis=0, return_inverse=True)
    return [int(c) for c in uniq[np.argmax(np.bincount(inv.ravel(), area))]]


def resolve(pkg_root: Path, filename: str) -> Path:
    if filename.startswith("package://"):
        rel = filename[len("package://"):].split("/", 1)[1]
    else:
        rel = filename
    p = (pkg_root / rel).resolve()
    if pkg_root.resolve() not in p.parents:
        raise SystemExit(f"mesh path leaves its package: {filename}")
    return p


def weld(tris: np.ndarray):
    pts = tris.reshape(-1, 3)
    key = np.round(pts / 0.01).astype(np.int64)       # 0.01 mm
    uniq, inv = np.unique(key, axis=0, return_inverse=True)
    verts = np.zeros((len(uniq), 3))
    np.add.at(verts, inv.ravel(), pts)
    verts /= np.bincount(inv.ravel())[:, None]
    faces = inv.reshape(-1, 3)
    a, b, c = faces[:, 0], faces[:, 1], faces[:, 2]
    keep = (a != b) & (b != c) & (a != c)
    return verts, faces[keep]


def _surface(v, f, n, rng):
    """n points spread evenly over a triangle mesh's surface."""
    t = v[f]
    area = np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1)
    idx = rng.choice(len(f), n, p=area / area.sum())
    r1, r2 = rng.random((2, n))
    s = np.sqrt(r1)
    w = np.c_[1 - s, s * (1 - r2), s * r2]
    return (t[idx] * w[:, :, None]).sum(1)


def deviation(v0, f0, v1, f1):
    """How far apart two surfaces are, mm: the 99.5th percentile of the
    distance from points on either one to the nearest of many points on the
    other, both ways. The sampling itself reads about a millimetre."""
    from scipy.spatial import cKDTree
    rng = np.random.default_rng(1)
    worst = 0.0
    for (va, fa), (vb, fb) in (((v0, f0), (v1, f1)), ((v1, f1), (v0, f0))):
        q = _surface(va, fa, 20000, rng)
        ref = _surface(vb, fb, 400000, rng)
        worst = max(worst, float(np.percentile(cKDTree(ref).query(q)[0], 99.5)))
    return worst


def decimate(verts, faces, target):
    """Towards `target` triangles, stopping where the surface would start
    to move. pyfqmr at aggressiveness 5 stops by itself on FAIRINO's visual
    meshes (many shells, screw holes) well before it damages them; pushing
    past that point folds housings by tens of millimetres, so a link whose
    shape leaves tolerance() is tried again more gently and, failing that,
    kept whole."""
    import pyfqmr
    tol = tolerance(verts)
    if len(faces) <= target:
        return verts, faces, 0.0
    for agg in (5, 4, 3):
        s = pyfqmr.Simplify()
        s.setMesh(verts, faces)
        s.simplify_mesh(target_count=target, aggressiveness=agg,
                        preserve_border=True, verbose=False)
        v, f, _ = s.getMesh()
        dev = deviation(verts, faces, v, f)
        if dev <= tol:
            return v, f, dev
    return verts, faces, 0.0


def tolerance(verts):
    """3 mm, or 0.4 % of the link's diagonal on a long link."""
    return max(3.0, 0.004 * float(np.linalg.norm(np.ptp(verts, axis=0))))


# --- the check and the build ---------------------------------------------

def link_offsets(joints, lengths, rng):
    """Per link: the fixed console->URDF transform, and the joint sets used
    to prove it is fixed."""
    chain = console_chain(lengths)
    zero = [0.0] * 6
    cz, uz = console_frames(chain, zero), urdf_frames(joints, zero)
    deltas = [np.linalg.inv(c) @ u for c, u in zip(cz, uz, strict=True)]
    samples = [rng.uniform(-math.pi, math.pi, 6) for _ in range(64)]
    return chain, deltas, samples


def wander(chain, joints, deltas, samples, i, verts):
    """Worst distance, mm, between a vertex carried by the fixed transform
    and the same vertex carried by the URDF, over all joint sets."""
    P = np.c_[verts, np.ones(len(verts))].T
    worst = 0.0
    for q in samples:
        c = console_frames(chain, q)[i] @ deltas[i]
        u = urdf_frames(joints, q)[i]
        worst = max(worst, float(np.max(np.linalg.norm((c @ P - u @ P)[:3], axis=0))))
    return worst


def build(src: Path, aid: str, faces_per_link: int, rng, kind: str = "visual"):
    pkg_name, lengths = ARMS[aid]
    pkg = src / f"{pkg_name}_ros2_control"
    urdfs = sorted((pkg / "urdf").glob("*.urdf"))
    if len(urdfs) != 1:
        raise SystemExit(f"{pkg}: expected one URDF, found {len(urdfs)}")
    joints, links, meshes = read_urdf(urdfs[0], kind)
    chain, deltas, samples = link_offsets(joints, lengths, rng)
    out, report = {}, []
    for i, (link, name) in enumerate(zip(links, NAMES, strict=True)):
        fn, Tm, scale = meshes[link]
        s = np.array(floats(scale)) if scale else np.ones(3)
        path = resolve(pkg, fn)
        if path.suffix.lower() == ".dae":
            tris, cols = read_dae(path)
            rgb = main_colour(tris, cols)
        else:
            tris, rgb = read_stl(path), None
        tris = tris * s * 1000.0                                # m -> mm
        verts, faces = weld(tris)
        verts = (Tm[:3, :3] @ verts.T).T + Tm[:3, 3]              # URDF link frame
        w = wander(chain, joints, deltas, samples, i, verts)
        D = deltas[i]                                           # -> console frame
        verts = (D[:3, :3] @ verts.T).T + D[:3, 3]
        dv, df, dev = decimate(verts, faces, faces_per_link)
        out[name] = {"v": [[round(float(c)) for c in p] for p in dv],
                     "f": [[int(a) for a in tri] for tri in df]}
        if rgb is not None:
            out[name]["c"] = rgb
        dp = deltas[i][:3, 3]
        cos = (np.trace(deltas[i][:3, :3]) - 1) / 2
        ang = math.degrees(math.acos(max(-1.0, min(1.0, cos))))
        report.append((name, link, len(faces), len(df), dp, ang, w, dev, rgb))
    return out, report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("src", type=Path, help="fairino_gazebo checkout at " + COMMIT)
    ap.add_argument("--out", type=Path,
                    default=(Path(__file__).resolve().parent.parent
                             / "fws_console/web/models"))
    ap.add_argument("--arms", nargs="*", help="arm ids (default: all)")
    ap.add_argument("--faces", type=int, default=FACES)
    ap.add_argument("--kind", choices=("visual", "collision"), default="visual",
                    help="which of the URDF's meshes to use")
    ap.add_argument("--check", action="store_true", help="report only, write nothing")
    a = ap.parse_args(argv)
    rng = np.random.default_rng(7)
    ids = a.arms or [k for k in ARMS if k not in DEFAULT_SKIP]
    failed = False
    for aid in ids:
        data, report = build(a.src, aid, a.faces, rng, a.kind)
        print(f"{aid}  ({ARMS[aid][0]})")
        for name, link, nf0, nf, dp, ang, w, dev, rgb in report:
            flag = "FAIL" if w > LIMIT_MM else "ok"
            print(f"  {name:9s} {link:15s} {nf0:6d} -> {nf:5d} tris  "
                  f"frame offset ({dp[0]:7.2f} {dp[1]:7.2f} {dp[2]:7.2f}) mm "
                  f"{ang:5.1f} deg  wander {w:5.2f} mm  shape {dev:4.1f} mm  "
                  f"rgb {rgb}  {flag}")
            failed |= w > LIMIT_MM
        if not a.check:
            path = a.out / f"{aid}.json"
            path.write_text(json.dumps(data, separators=(",", ":")))
            print(f"  wrote {path.name}  {path.stat().st_size / 1024:.0f} KB")
    if failed:
        print(f"a link's mesh wanders more than {LIMIT_MM} mm from where the "
              "URDF puts it: its frame needs a look", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
