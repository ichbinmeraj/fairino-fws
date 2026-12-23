// Joint callouts: each joint's angle and its room to the nearer limit,
// drawn at the joint in the 3D view. The Joints deck under the view carries
// the same numbers for a screen reader, so this layer is aria-hidden.
//
// It only reads: positions come from the view's own projection, numbers from
// the newest frame. Nothing here talks to the gateway.

const REACH = 74;          // px from the joint to its box
const BOX_W = 124;
const BOX_H = 40;
const GAP = 6;

// The same thresholds as the Joints deck bars: one rule, two places.
export function headroomLevel(head) {
  return head < 5 ? 'bad' : head < 20 ? 'warn' : '';
}

export function initCallouts({ view, host, visible, clearTop }) {
  // Parsed, not createElementNS: no file here may carry a URL, and the SVG
  // namespace is one.
  host.innerHTML = '<svg class="callout-lines"></svg>';
  const svg = host.firstElementChild;
  const boxes = [];
  const lines = [];
  let joints = null;
  let limits = null;
  let on = true;
  let last = '';

  function ensure(n) {
    while (boxes.length < n) {
      const i = boxes.length;
      const box = document.createElement('div');
      box.className = 'callout';
      box.innerHTML = `<label>J${i + 1}</label><b></b><span></span>`;
      host.append(box);
      boxes.push(box);
      svg.insertAdjacentHTML('beforeend', '<line/>');
      lines.push(svg.lastElementChild);
    }
  }

  function place() {
    const show = on && visible() && joints && view.points && view.w > 0;
    host.hidden = !show;
    if (!show) return;
    const n = Math.min(joints.length, view.points.length - 1);
    ensure(n);
    // A model with fewer drawn joints than the frame has (the simulator's
    // schematic arm) gets a box only where a joint is drawn.
    boxes.forEach((b, i) => { b.hidden = i >= n; lines[i].style.display = i >= n ? 'none' : ''; });
    const anchors = [];
    for (let i = 0; i < n; i++) {
      const [x, y] = view.project(view.points[i + 1]);
      anchors.push([x, y]);
    }
    const key = anchors.map(([x, y]) => `${x.toFixed(0)},${y.toFixed(0)}`).join(';')
      + `|${view.w},${view.h},${clearTop ? clearTop() : 0}`;
    if (key === last) return;
    last = key;
    const cx = anchors.reduce((a, p) => a + p[0], 0) / n;
    const cy = anchors.reduce((a, p) => a + p[1], 0) / n;
    // Each box leaves its joint away from the middle of the arm, so boxes
    // fan outwards instead of sitting on the links.
    // The arm's outline on screen, as the box round its joints. The wrist
    // joints sit close together, so a box set off from its own joint alone
    // landed on the wrist and the tool; it now goes past the outline.
    const minX = Math.min(...anchors.map((p) => p[0]));
    const maxX = Math.max(...anchors.map((p) => p[0]));
    const rects = anchors.map(([x, y], i) => {
      let dx = x - cx, dy = y - cy;
      const len = Math.hypot(dx, dy);
      if (len < 1) { dx = i % 2 ? 1 : -1; dy = -0.4; } else { dx /= len; dy /= len; }
      // Mostly sideways: a box above or below a joint hides the next link.
      const sx = dx >= 0 ? 1 : -1;
      const bx = sx > 0 ? Math.max(x + REACH, maxX + REACH / 2)
        : Math.min(x - REACH - BOX_W, minX - REACH / 2 - BOX_W);
      const by = y + dy * REACH * 0.6 - BOX_H / 2;
      return { i, x: bx, y: by, side: sx };
    });
    // Keep clear of the tool row above and the TCP readout below, and no
    // box may cover another: walk down pushing boxes apart, then walk back
    // up from the bottom edge for any that were pushed off the stage.
    // The tool row wraps to two lines on a narrow stage; ask how tall it is.
    const top = clearTop ? clearTop() : 60;
    const bottom = Math.max(top, view.h - BOX_H - 96);
    for (const r of rects) {
      r.x = Math.max(8, Math.min(view.w - BOX_W - 8, r.x));
      r.y = Math.max(top, Math.min(bottom, r.y));
    }
    const beside = (a, b) => Math.abs(a.x - b.x) >= BOX_W + GAP;
    const down = [...rects].sort((a, b) => a.y - b.y);
    for (let k = 1; k < down.length; k++) {
      for (let m = 0; m < k; m++) {
        if (!beside(down[k], down[m]) && down[k].y < down[m].y + BOX_H + GAP) {
          down[k].y = down[m].y + BOX_H + GAP;
        }
      }
    }
    const up = [...rects].sort((a, b) => b.y - a.y);
    for (let k = 0; k < up.length; k++) {
      if (up[k].y > bottom) up[k].y = bottom;
      for (let m = 0; m < k; m++) {
        if (!beside(up[k], up[m]) && up[k].y > up[m].y - BOX_H - GAP) {
          up[k].y = up[m].y - BOX_H - GAP;
        }
      }
    }
    for (const r of rects) {
      const box = boxes[r.i];
      box.style.transform = `translate(${r.x.toFixed(0)}px, ${r.y.toFixed(0)}px)`;
      const [ax, ay] = anchors[r.i];
      const line = lines[r.i];
      line.setAttribute('x1', ax.toFixed(0));
      line.setAttribute('y1', ay.toFixed(0));
      line.setAttribute('x2', (r.side > 0 ? r.x : r.x + BOX_W).toFixed(0));
      line.setAttribute('y2', (r.y + BOX_H / 2).toFixed(0));
    }
  }

  function loop() {
    place();
    requestAnimationFrame(loop);
  }
  requestAnimationFrame(loop);

  return {
    /** The newest frame's joints (deg) and the limits ([min, max] per joint). */
    update(j, lim) {
      joints = j && j.length ? j : null;
      limits = lim || null;
      if (!joints) return;
      ensure(joints.length);
      joints.forEach((angle, i) => {
        const box = boxes[i];
        box.children[1].textContent = `${angle.toFixed(1)}°`;
        const l = limits && limits[i];
        if (l) {
          const head = Math.min(angle - l[0], l[1] - angle);
          box.children[2].textContent = `${head.toFixed(1)}° to limit`;
          const level = headroomLevel(head);
          box.className = `callout${level ? ` ${level}` : ''}`;
          lines[i].setAttribute('class', level);
        } else {
          // No limit read: say so, never show a joint as having room.
          box.children[2].textContent = 'limit unknown';
          box.className = 'callout';
          lines[i].setAttribute('class', '');
        }
      });
    },
    /** No live joints: the boxes go, they never keep an old angle. */
    clear() { joints = null; },
    set(show) { on = show; last = ''; },
    get shown() { return on; },
  };
}
