// Forward kinematics for drawing the arm, plus a check that the drawing is
// telling the truth.
//
// FWS never hardcodes robot constants it can measure instead — and the FR5
// model below is measured, not copied from a datasheet. It was fitted against
// the controller's own GetForwardKin: 59 joint configurations sampled across
// the joint space, lengths solved by least squares, convention found by
// enumeration. Residual: 0.0000 mm RMS. The chain (UR-style, all lengths mm):
//
//   Rz(q1)·Tz(152)·Rx(-90°) · Rz(-q2)·Tx(-425) · Rz(-q3)·Tx(-395)
//   · Rz(-q4)·Tz(-102)·Rx(-90°) · Rz(q5)·Tz(102)·Rx(-90°) · Rz(q6)·Tz(100)
//
// agreement() still compares the model's TCP against the controller's
// reported TCP on every frame — the badge is the proof, not the pedigree.
//
// The 'sim' model reproduces fws/testing/kinematics.py exactly; it is what
// `fws --simulator` really computes and is deliberately not an FR5.

const RAD = Math.PI / 180;

// --- tiny 3x3 helpers ----------------------------------------------------

const I3 = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];

function rz(a) {
  const c = Math.cos(a), s = Math.sin(a);
  return [[c, -s, 0], [s, c, 0], [0, 0, 1]];
}
function rx(a) {
  const c = Math.cos(a), s = Math.sin(a);
  return [[1, 0, 0], [0, c, -s], [0, s, c]];
}
function mul(A, B) {
  const R = [[0, 0, 0], [0, 0, 0], [0, 0, 0]];
  for (let i = 0; i < 3; i++) {
    for (let j = 0; j < 3; j++) {
      R[i][j] = A[i][0] * B[0][j] + A[i][1] * B[1][j] + A[i][2] * B[2][j];
    }
  }
  return R;
}
function apply(A, v) {
  return [
    A[0][0] * v[0] + A[0][1] * v[1] + A[0][2] * v[2],
    A[1][0] * v[0] + A[1][1] * v[1] + A[1][2] * v[2],
    A[2][0] * v[0] + A[2][1] * v[1] + A[2][2] * v[2],
  ];
}

/**
 * A model maps joint angles (degrees) to the 3D origin of each link, in mm,
 * z up, base at the origin. The last point is the TCP. `toolOffset` is the
 * active tool frame's [x,y,z,...] offset in the flange frame, if known.
 */
export const MODELS = {
  sim: {
    id: 'sim',
    label: 'FWS simulator',
    provenance: 'exact',
    note: 'Simulator kinematics — schematic display, not an FR5 model.',
    reach: 920,
    points(joints) {
      const [j1, j2, j3] = joints.slice(0, 3).map((d) => d * RAD);
      const D1 = 152, A2 = 425, A3 = 395, D6 = 100;

      const c1 = Math.cos(j1), s1 = Math.sin(j1);
      const r2 = A2 * Math.cos(j2);
      const z2 = D1 + A2 * Math.sin(j2);
      const r3 = r2 + A3 * Math.cos(j2 + j3);
      const z3 = z2 + A3 * Math.sin(j2 + j3);
      const r4 = r3 + D6;

      return [
        [0, 0, 0],                    // base
        [0, 0, D1],                   // shoulder
        [r2 * c1, r2 * s1, z2],       // elbow
        [r3 * c1, r3 * s1, z3],       // wrist
        [r4 * c1, r4 * s1, z3],       // TCP
      ];
    },
  },

  fr5: {
    id: 'fr5',
    label: 'FR5 (measured)',
    provenance: 'exact',
    note: 'Fitted to this controller’s own GetForwardKin: '
        + '0.00 mm RMS over 59 sampled poses.',
    reach: 922,
    meshUrl: 'models/fr5.json',
    // Link names in fr5.json, in frame order (base + one per joint). The
    // meshes come from FAIR-INNOVATION's frcobot_description (Apache 2.0),
    // modelled directly in these link frames.
    meshLinks: ['base_link', 'j1_Link', 'j2_Link', 'j3_Link',
                'j4_Link', 'j5_Link', 'j6_Link'],

    // One chain drives everything: the mesh frames, the fallback skeleton
    // and the agreement badge. Structure follows the vendor URDF (fr5v6);
    // lengths are the controller's own (verified 0.000035 mm worst-case
    // against 59 GetForwardKin samples — the URDF's rounded 395.01/102.1
    // are measurably WORSE, so do not "correct" these to match it).
    // Per joint: translate xyz in parent frame, twist about x, then Rz(q).
    chain: [
      { xyz: [0, 0, 0],      twist: 0 },
      { xyz: [0, 0, 152],    twist: Math.PI / 2 },
      { xyz: [-425, 0, 0],   twist: 0 },
      { xyz: [-395, 0, 0],   twist: 0 },
      { xyz: [0, 0, 102],    twist: Math.PI / 2 },
      { xyz: [0, 0, 102],    twist: -Math.PI / 2 },
    ],
    flange: [0, 0, 100],

    /** World transform {R, p} of every link frame: base, j1..j6. */
    frames(joints) {
      const out = [{ R: I3, p: [0, 0, 0] }];
      let R = I3, p = [0, 0, 0];
      for (let i = 0; i < 6; i++) {
        const step = this.chain[i];
        const t = apply(R, step.xyz);
        p = [p[0] + t[0], p[1] + t[1], p[2] + t[2]];
        if (step.twist) R = mul(R, rx(step.twist));
        R = mul(R, rz(joints[i] * RAD));
        out.push({ R, p });
      }
      return out;
    },

    points(joints, toolOffset, precomputedFrames) {
      const fr = precomputedFrames || this.frames(joints);
      const pts = fr.map((f) => f.p);
      const last = fr[fr.length - 1];
      let tip = apply(last.R, this.flange);
      tip = [last.p[0] + tip[0], last.p[1] + tip[1], last.p[2] + tip[2]];
      pts.push(tip);                                 // flange
      if (toolOffset && (toolOffset[0] || toolOffset[1] || toolOffset[2])) {
        const t = apply(last.R, toolOffset.slice(0, 3));
        pts.push([tip[0] + t[0], tip[1] + t[1], tip[2] + t[2]]);  // TCP
      }
      return pts;
    },
  },
};

// FR20: same structure as the FR5 (the frames/points code is shared), its own
// lengths. Fitted the same way, against an FR20's own GetForwardKin (software
// v3.8.1.1): 63 joint configurations, 0.00003 mm RMS, 0.00008 mm worst case.
//   d1 215 · a2 1000 · a3 716 · d4 166 · d5 138 · flange 120   (mm)
// The body shipped here (models/fr20.json) is NOT the vendor's shell: it is
// plain cylinders generated from this chain by tools/make_primitive_shell.py.
// The vendor publishes FR20 meshes (frcobot_ros2, fairino20_v6) in these same
// link frames, but with no licence declared, so they are not redistributed;
// a site may drop a converted copy over models/fr20.json.
MODELS.fr20 = {
  ...MODELS.fr5,
  id: 'fr20',
  label: 'FR20 (measured)',
  note: 'Fitted to this controller’s own GetForwardKin: '
      + '0.00 mm RMS over 63 sampled poses.',
  reach: 1854,
  meshUrl: 'models/fr20.json',
  chain: [
    { xyz: [0, 0, 0],      twist: 0 },
    { xyz: [0, 0, 215],    twist: Math.PI / 2 },
    { xyz: [-1000, 0, 0],  twist: 0 },
    { xyz: [-716, 0, 0],   twist: 0 },
    { xyz: [0, 0, 166],    twist: Math.PI / 2 },
    { xyz: [0, 0, 138],    twist: -Math.PI / 2 },
  ],
  flange: [0, 0, 120],
};

/**
 * A stand-in body for the active tool, as a mesh {v, f} in the last link's
 * frame (mm), or null when the tool frame has no length to draw.
 *
 * It is drawn from the tool frame's offset alone: a mounting block on the
 * flange, a body along the straight line to the TCP, and a disc whose outer
 * face sits on the TCP. The length and direction are the controller's; the
 * widths are not measured from any real tool.
 */
export function toolMesh(flange, offset) {
  if (!offset) return null;
  const d = [Number(offset[0]) || 0, Number(offset[1]) || 0, Number(offset[2]) || 0];
  const L = Math.hypot(d[0], d[1], d[2]);
  if (!(L >= 1)) return null;
  const w = d.map((c) => c / L);
  const ref = Math.abs(w[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0];
  let u = [w[1] * ref[2] - w[2] * ref[1], w[2] * ref[0] - w[0] * ref[2],
           w[0] * ref[1] - w[1] * ref[0]];
  const un = Math.hypot(u[0], u[1], u[2]);
  u = u.map((c) => c / un);
  const t = [w[1] * u[2] - w[2] * u[1], w[2] * u[0] - w[0] * u[2],
             w[0] * u[1] - w[1] * u[0]];
  const SEG = 24;
  const v = [], f = [];
  const at = (s) => [flange[0] + w[0] * s, flange[1] + w[1] * s, flange[2] + w[2] * s];
  const cyl = (s0, s1, r) => {
    if (s1 - s0 < 0.5) return;
    const a = at(s0), b = at(s1);
    const ring = (p, k) => {
      const c = Math.cos(2 * Math.PI * k / SEG) * r, s = Math.sin(2 * Math.PI * k / SEG) * r;
      return [p[0] + c * u[0] + s * t[0], p[1] + c * u[1] + s * t[1], p[2] + c * u[2] + s * t[2]];
    };
    const o = v.length;
    for (let k = 0; k < SEG; k++) v.push(ring(a, k), ring(b, k));
    for (let k = 0; k < SEG; k++) {
      const a0 = o + 2 * k, b0 = a0 + 1, a1 = o + 2 * ((k + 1) % SEG), b1 = a1 + 1;
      f.push([a0, a1, b1], [a0, b1, b0]);
    }
    for (const [p, flip] of [[a, true], [b, false]]) {
      const c = v.length;
      v.push(p);
      for (let k = 0; k < SEG; k++) v.push(ring(p, k));
      for (let k = 0; k < SEG; k++) {
        const i0 = c + 1 + k, i1 = c + 1 + (k + 1) % SEG;
        f.push(flip ? [c, i1, i0] : [c, i0, i1]);
      }
    }
  };
  const mount = Math.min(40, L * 0.3);
  const disc = Math.min(14, L * 0.15);
  cyl(0, mount, 48);
  cyl(mount, L - disc, 34);
  cyl(L - disc, L, 66);
  return { v, f };
}

/** Pick a model from the controller's reported model string. */
/** 'FR20-V1-002(V6.0)' -> 'fr20', 'FR3-WML…' -> 'fr3-wml', else null.
 * The same rule as the gateway's fws/arms.py, so both name an arm alike.
 * An exact id, never a substring: 'FR30' is not an FR3, and an FR5-WML
 * (1900 mm) must not be drawn with the FR5's 922 mm lengths. */
export function armId(robotModel) {
  const m = /FR\s*-?(\d+)(?:\s*-?\s*(WML|WMS))?/i.exec(robotModel || '');
  if (!m) return null;
  const size = `fr${Number(m[1])}`;
  return m[2] ? `${size}-${m[2].toLowerCase()}` : size;
}

export function modelFor(robotModel) {
  const id = armId(robotModel);
  return (id && MODELS[id]) || MODELS.sim;
}

/**
 * A model for any FR arm, from the gateway's GET /api/v1/model. Every FR
 * arm has the FR5's chain STRUCTURE; only the lengths differ, and a gateway
 * that has no built-in model for this arm fits them from the controller's
 * own GetForwardKin. So the FR5's frame and point code draws it exactly,
 * as a skeleton: there is no shell for these arms.
 */
export function modelFromGateway(desc) {
  if (!desc || !Array.isArray(desc.chain) || desc.chain.length !== 6) return null;
  const id = desc.model || 'arm';
  const rms = desc.rms_mm;
  return {
    ...MODELS.fr5,
    id,
    label: `${id.toUpperCase()} (${desc.measured_how && /startup/.test(desc.measured_how)
      ? 'measured on this controller' : 'measured'})`,
    note: `Fitted to this controller’s own GetForwardKin`
      + (rms != null ? `: ${Number(rms).toFixed(2)} mm RMS over ${desc.samples} poses.` : '.'),
    reach: desc.reach_mm || MODELS.fr5.reach,
    meshUrl: null,
    meshLinks: null,
    chain: desc.chain.map((l) => ({ xyz: l.xyz_mm, twist: l.twist_rad })),
    flange: desc.flange_mm,
  };
}

/**
 * How far the model's TCP is from the one the controller reports, in mm.
 * Returns null when there is nothing to compare.
 */
export function agreement(model, joints, reportedTcp, toolOffset) {
  if (!joints || !reportedTcp || joints.length < 3) return null;
  const pts = model.points(joints, toolOffset);
  const tip = pts[pts.length - 1];
  const dx = tip[0] - reportedTcp[0];
  const dy = tip[1] - reportedTcp[1];
  const dz = tip[2] - reportedTcp[2];
  return Math.hypot(dx, dy, dz);
}

/** Verdict for the badge. Thresholds are display choices, not physics. */
export function verdict(errorMm) {
  if (errorMm === null) return { level: 'unknown', text: 'no comparison yet' };
  if (errorMm < 1.0)   return { level: 'ok',      text: `matches controller (${errorMm.toFixed(2)} mm)` };
  if (errorMm < 25.0)  return { level: 'warn',    text: `${errorMm.toFixed(1)} mm from reported TCP` };
  return { level: 'bad', text: `model disagrees by ${errorMm.toFixed(0)} mm — shape only` };
}
