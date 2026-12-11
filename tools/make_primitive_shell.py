"""Build a simple solid body (capped cylinders) for an arm whose real shell
meshes we do not have, in the same {link: {v, f}} format as models/fr5.json.

Each link is modelled in its own link frame (z = that joint's axis), exactly
like the vendor meshes, so the viewer needs no special case. The shapes are a
stand-in sized from the measured chain: joints sit where the real joints sit
and links have the real lengths, but the housings are plain cylinders.

    python tools/make_primitive_shell.py > fws_console/web/models/fr20.json
"""
import json
import math
import sys

SEG = 20


def cyl(a, b, r):
    """Capped cylinder from point a to point b, radius r. Outward CCW faces."""
    ax = [b[i] - a[i] for i in range(3)]
    n = math.sqrt(sum(c * c for c in ax))
    w = [c / n for c in ax]
    ref = [1.0, 0.0, 0.0] if abs(w[0]) < 0.9 else [0.0, 1.0, 0.0]
    u = [w[1] * ref[2] - w[2] * ref[1], w[2] * ref[0] - w[0] * ref[2], w[0] * ref[1] - w[1] * ref[0]]
    un = math.sqrt(sum(c * c for c in u))
    u = [c / un for c in u]
    t = [w[1] * u[2] - w[2] * u[1], w[2] * u[0] - w[0] * u[2], w[0] * u[1] - w[1] * u[0]]
    v, f = [], []
    ring = lambda p, k: [p[i] + r * (math.cos(2 * math.pi * k / SEG) * u[i]
                                      + math.sin(2 * math.pi * k / SEG) * t[i]) for i in range(3)]
    # side (own vertices), then each cap with its own vertices so the rim stays crisp
    for k in range(SEG):
        v += [ring(a, k), ring(b, k)]
    for k in range(SEG):
        a0, b0, a1, b1 = 2 * k, 2 * k + 1, 2 * ((k + 1) % SEG), 2 * ((k + 1) % SEG) + 1
        f += [[a0, a1, b1], [a0, b1, b0]]
    for p, flip in ((a, True), (b, False)):
        c = len(v)
        v.append(list(p))
        v += [ring(p, k) for k in range(SEG)]
        for k in range(SEG):
            i0, i1 = c + 1 + k, c + 1 + (k + 1) % SEG
            f.append([c, i1, i0] if flip else [c, i0, i1])
    return v, f


def link(*parts):
    v, f = [], []
    for pv, pf in parts:
        o = len(v)
        v += [[round(c, 1) for c in p] for p in pv]
        f += [[i + o for i in tri] for tri in pf]
    return {"v": v, "f": f}


def fr20():
    # Measured chain (mm): d1 215, a2 1000, a3 716, d4 166, d5 138, flange 120.
    d1, a2, a3, d4, d5, fl = 215.0, 1000.0, 716.0, 166.0, 138.0, 120.0
    # The real arm carries its links beside the joint axes; d4 is the net of
    # those sideways steps. Upper arm out by `off`, forearm back to d4.
    off = 190.0
    return {
        "base_link": link(cyl((0, 0, 0), (0, 0, 25), 150), cyl((0, 0, 25), (0, 0, 95), 118)),
        # frame 1: z up; joint 2's axis is -y, at height d1
        "j1_Link": link(cyl((0, 0, 95), (0, 0, d1 + 60), 105),
                        cyl((0, 105, d1), (0, -110, d1), 100)),
        # frame 2: z = joint 2 axis (sideways), upper arm runs along -x
        "j2_Link": link(cyl((0, 0, 110), (0, 0, off + 75), 98),
                        cyl((0, 0, off), (-a2, 0, off), 72),
                        cyl((-a2, 0, off + 75), (-a2, 0, off - 80), 88)),
        # frame 3: at the elbow, z sideways, forearm along -x
        "j3_Link": link(cyl((0, 0, off - 80), (0, 0, d4 - 95), 82),
                        cyl((0, 0, d4 - 150), (-a3, 0, d4 - 150), 58),
                        cyl((-a3, 0, d4 - 210), (-a3, 0, d4 - 70), 66)),
        # frame 4: wrist 1, z sideways; joint 5's axis is -y at z = d4
        "j4_Link": link(cyl((0, 0, d4 - 70), (0, 0, d4 + 60), 62),
                        cyl((0, 0, d4), (0, -70, d4), 60)),
        # frame 5: wrist 2; joint 6's axis is +y at z = d5
        "j5_Link": link(cyl((0, 0, 70), (0, 0, d5 + 58), 58),
                        cyl((0, 0, d5), (0, 62, d5), 56)),
        # frame 6: z = the flange direction
        "j6_Link": link(cyl((0, 0, 62), (0, 0, fl - 12), 54),
                        cyl((0, 0, fl - 12), (0, 0, fl), 45)),
    }


if __name__ == "__main__":
    json.dump(fr20(), sys.stdout, separators=(",", ":"))
