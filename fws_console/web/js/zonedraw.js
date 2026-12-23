// Drawing zones and the arm's collision body on a 2D canvas.
//
// Shared by the render worker and the main-thread fallback, so both paint
// the same picture. Everything here is in the robot base frame, millimetres,
// exactly as the gateway stores it; `project` and `clipped` are the caller's
// camera.
//
// The picture is a description of what the GATEWAY will refuse, nothing
// more. It is drawn translucent on purpose: a zone must never hide the arm.

const RAD = Math.PI / 180;

/** The eight corners of a box zone, bottom ring then top ring. */
export function boxCorners(z) {
  const [cx, cy, cz] = z.center;
  const [sx, sy, sz] = z.size.map((v) => v / 2);
  const c = Math.cos((z.yaw_deg || 0) * RAD), s = Math.sin((z.yaw_deg || 0) * RAD);
  const out = [];
  for (const dz of [-sz, sz]) {
    for (const [dx, dy] of [[-sx, -sy], [sx, -sy], [sx, sy], [-sx, sy]]) {
      out.push([cx + c * dx - s * dy, cy + s * dx + c * dy, cz + dz]);
    }
  }
  return out;
}

/** Two unit vectors spanning the plane with this normal. */
function planeBasis(n) {
  const ref = Math.abs(n[2]) < 0.9 ? [0, 0, 1] : [1, 0, 0];
  let u = [n[1] * ref[2] - n[2] * ref[1], n[2] * ref[0] - n[0] * ref[2],
           n[0] * ref[1] - n[1] * ref[0]];
  const ul = Math.hypot(...u) || 1;
  u = u.map((v) => v / ul);
  const v = [n[1] * u[2] - n[2] * u[1], n[2] * u[0] - n[0] * u[2],
             n[0] * u[1] - n[1] * u[0]];
  return [u, v];
}

function colours(theme, zone, state) {
  if (state === 'inside') return theme.danger || '#e9504d';
  if (state === 'draft') return theme.accent;
  if (!zone.enabled) return theme.dim;
  if (zone.kind === 'keep_in') return theme.ok || '#43c07a';
  return theme.warn || '#e0af3b';
}

function poly(g, pts, clipped, close = true) {
  if (pts.some(clipped)) return false;
  g.beginPath();
  pts.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1])));
  if (close) g.closePath();
  return true;
}

function label(g, at, text, colour, theme) {
  g.font = '11px ui-monospace, monospace';
  const w = g.measureText(text).width + 10;
  g.globalAlpha = 0.85;
  g.fillStyle = theme.surface || 'rgba(19,25,31,0.9)';
  g.fillRect(at[0] - w / 2, at[1] - 16, w, 16);
  g.globalAlpha = 1;
  g.fillStyle = colour;
  g.textAlign = 'center';
  g.fillText(text, at[0], at[1] - 4);
  g.textAlign = 'start';
}

function drawBox(g, z, project, clipped, colour, fill) {
  const c = boxCorners(z).map(project);
  const faces = [[0, 1, 2, 3], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5],
                 [2, 3, 7, 6], [3, 0, 4, 7]];
  g.fillStyle = colour;
  g.globalAlpha = fill;
  for (const f of faces) {
    if (poly(g, f.map((i) => c[i]), clipped)) g.fill();
  }
  g.globalAlpha = 0.9;
  for (const f of faces) {
    if (poly(g, f.map((i) => c[i]), clipped)) g.stroke();
  }
  return project([z.center[0], z.center[1], z.center[2] + z.size[2] / 2]);
}

function drawCylinder(g, z, project, clipped, colour, fill) {
  const ring = (h) => {
    const out = [];
    for (let a = 0; a < 360; a += 12) {
      out.push(project([z.base[0] + z.radius * Math.cos(a * RAD),
                        z.base[1] + z.radius * Math.sin(a * RAD),
                        z.base[2] + h]));
    }
    return out;
  };
  const lo = ring(0), hi = ring(z.height);
  g.fillStyle = colour;
  g.globalAlpha = fill;
  for (let i = 0; i < lo.length; i++) {
    const j = (i + 1) % lo.length;
    if (poly(g, [lo[i], lo[j], hi[j], hi[i]], clipped)) g.fill();
  }
  if (poly(g, hi, clipped)) g.fill();
  g.globalAlpha = 0.9;
  if (poly(g, lo, clipped)) g.stroke();
  if (poly(g, hi, clipped)) g.stroke();
  for (let i = 0; i < lo.length; i += 5) {
    if (poly(g, [lo[i], hi[i]], clipped, false)) g.stroke();
  }
  return project([z.base[0], z.base[1], z.base[2] + z.height]);
}

function drawPlane(g, z, project, clipped, colour, fill) {
  const n = z.normal;
  const [u, v] = planeBasis(n);
  const half = 900;
  const at = (a, b, c = 0) => project([
    z.point[0] + u[0] * a + v[0] * b + n[0] * c,
    z.point[1] + u[1] * a + v[1] * b + n[1] * c,
    z.point[2] + u[2] * a + v[2] * b + n[2] * c]);
  const quad = [at(-half, -half), at(half, -half), at(half, half), at(-half, half)];
  g.fillStyle = colour;
  g.globalAlpha = fill;
  if (poly(g, quad, clipped)) g.fill();
  g.globalAlpha = 0.9;
  if (poly(g, quad, clipped)) g.stroke();
  // Hatch, so a plane reads as a surface and not as an empty square.
  g.globalAlpha = 0.35;
  for (let k = -half + 300; k < half; k += 300) {
    if (poly(g, [at(k, -half), at(k, half)], clipped, false)) g.stroke();
  }
  // The arrow points to the side the arm may be on.
  g.globalAlpha = 0.9;
  const tail = at(0, 0), tip = at(0, 0, 220);
  if (poly(g, [tail, tip], clipped, false)) {
    g.stroke();
    g.beginPath();
    g.arc(tip[0], tip[1], 3.5, 0, Math.PI * 2);
    g.fillStyle = colour;
    g.fill();
  }
  return tip;
}

// Box edges as pairs of corner indices; corner i has its x, y, z side in
// bits 0, 1, 2 of i (fws/end_effectors.py, box_corners).
const BOX_EDGES = [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6],
  [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]];
const BOX_FACES = [[0, 1, 3, 2], [4, 5, 7, 6], [0, 1, 5, 4], [2, 3, 7, 6],
  [0, 2, 6, 4], [1, 3, 7, 5]];

/**
 * The mounted end effector's shape, as the gateway placed it in the base
 * frame: a box as its eight corners, a capsule as two ends and a radius.
 * Dashed when the robot's active tool is not the mounted record's.
 */
function drawTool(g, tool, project, clipped, theme, scaleAt) {
  if (!tool || !Array.isArray(tool.shape) || !tool.shape.length) return;
  const colour = tool.matches_active_tool === false
    ? (theme.warn || '#e0af3b') : theme.accent;
  g.strokeStyle = colour;
  g.fillStyle = colour;
  g.lineJoin = 'round';
  g.setLineDash(tool.matches_active_tool === false ? [5, 4] : []);
  for (const p of tool.shape) {
    if (p.type === 'box' && Array.isArray(p.corners) && p.corners.length === 8) {
      const c = p.corners.map(project);
      if (c.some(clipped)) continue;
      g.globalAlpha = 0.07;
      for (const f of BOX_FACES) {
        g.beginPath();
        f.forEach((i, k) => (k ? g.lineTo(c[i][0], c[i][1]) : g.moveTo(c[i][0], c[i][1])));
        g.closePath();
        g.fill();
      }
      g.globalAlpha = 0.9;
      g.lineWidth = 1.2;
      g.beginPath();
      for (const [i, j] of BOX_EDGES) {
        g.moveTo(c[i][0], c[i][1]);
        g.lineTo(c[j][0], c[j][1]);
      }
      g.stroke();
    } else if (p.type === 'capsule' && p.a && p.b && scaleAt) {
      const a = project(p.a), b = project(p.b);
      if (clipped(a) || clipped(b)) continue;
      const w = Math.max(2, p.radius * (scaleAt(a) + scaleAt(b)));
      g.lineCap = 'round';
      // A translucent body with a thin outline: a fat stroke, then a
      // slightly thinner one in the background colour would hide the arm,
      // so the outline is two passes of the same path at two alphas.
      g.globalAlpha = 0.18;
      g.lineWidth = w;
      g.beginPath();
      g.moveTo(a[0], a[1]);
      g.lineTo(b[0] + 0.01, b[1] + 0.01);
      g.stroke();
      g.globalAlpha = 0.9;
      g.lineWidth = 1.2;
      g.beginPath();
      g.moveTo(a[0], a[1]);
      g.lineTo(b[0], b[1]);
      g.stroke();
      g.lineCap = 'butt';
    }
  }
  g.setLineDash([]);
  g.globalAlpha = 1;
  g.lineWidth = 1;
}

/**
 * Paint zones, the mounted tool's shape, then (optionally) the collision
 * body.
 *
 * state: {zones: [...], inside: [names], selected: name|null,
 *         draft: zone|null, capsules: [{a, b, radius, link}]|null,
 *         closest: {zone: link}}
 */
export function drawZones(g, state, project, clipped, theme, scaleAt) {
  if (!state) return;
  const inside = new Set(state.inside || []);
  const all = [...(state.zones || [])];
  if (state.draft) all.push({ ...state.draft, __draft: true });

  g.lineJoin = 'round';
  for (const z of all) {
    const st = z.__draft ? 'draft' : inside.has(z.name) ? 'inside' : 'idle';
    const colour = colours(theme, z, st);
    const picked = z.__draft || z.name === state.selected;
    g.strokeStyle = colour;
    g.lineWidth = picked ? 2.2 : 1.2;
    g.setLineDash(z.__draft ? [6, 5] : z.enabled === false ? [2, 5] : []);
    const fill = st === 'inside' ? 0.22 : z.enabled === false ? 0.03 : 0.1;
    let at = null;
    try {
      if (z.shape === 'box' && z.center && z.size) {
        at = drawBox(g, z, project, clipped, colour, fill);
      } else if (z.shape === 'cylinder' && z.base && z.radius > 0) {
        at = drawCylinder(g, z, project, clipped, colour, fill);
      } else if (z.shape === 'plane' && z.point && z.normal) {
        at = drawPlane(g, z, project, clipped, colour, fill);
      }
    } catch { /* a half-typed draft must not break the stage */ }
    g.setLineDash([]);
    g.globalAlpha = 1;
    if (at && !clipped(at)) {
      const name = z.__draft ? `${z.name || 'new zone'} (not saved)`
        : st === 'inside' ? `${z.name}: INSIDE` : z.name;
      label(g, at, name, colour, theme);
    }
  }

  drawTool(g, state.tool, project, clipped, theme, scaleAt);

  // The body the gateway checks with: fat translucent strokes, so an
  // operator can see whether the capsules really wrap the arm.
  if (state.capsules && scaleAt) {
    g.lineCap = 'round';
    g.strokeStyle = theme.accent;
    g.globalAlpha = 0.16;
    for (const c of state.capsules) {
      const a = project(c.a), b = project(c.b);
      if (clipped(a) || clipped(b)) continue;
      g.lineWidth = Math.max(2, c.radius * (scaleAt(a) + scaleAt(b)));
      g.beginPath();
      g.moveTo(a[0], a[1]);
      // A zero-length capsule is a sphere; give the stroke something to cap.
      g.lineTo(b[0] + 0.01, b[1] + 0.01);
      g.stroke();
    }
    g.globalAlpha = 1;
    g.lineCap = 'butt';
  }
  g.lineWidth = 1;
}

/** A cheap signature of everything drawZones would paint. */
export function zonesSig(state) {
  if (!state) return 'z0';
  let n = 0;
  const walk = (v) => {
    if (typeof v === 'number') n = (n * 31 + Math.round(v * 10)) | 0;
    else if (typeof v === 'string') for (const ch of v) n = (n * 31 + ch.charCodeAt(0)) | 0;
    else if (typeof v === 'boolean') n = (n * 31 + (v ? 1 : 2)) | 0;
    else if (Array.isArray(v)) v.forEach(walk);
    else if (v && typeof v === 'object') Object.values(v).forEach(walk);
  };
  walk(state.zones); walk(state.inside); walk(state.selected || '');
  walk(state.draft); walk(state.capsules);
  return `z${n}`;
}
