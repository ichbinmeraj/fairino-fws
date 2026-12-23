// The Teach panel: points, frames and work objects — the teaching loop as
// this gateway actually supports it, with its limits stated rather than
// papered over.
//
// What IS possible on this firmware (v3.8.5.1-class):
//   * capture the live pose into the GATEWAY's pose store (/api/v1/poses).
//     The gateway reads the frame, so the joint and Cartesian halves cannot
//     disagree and a stale frame is refused rather than recorded. Points
//     used to live in this browser's localStorage, where production data
//     died with a profile; anything still there is migrated on first load,
//   * generate a program from those poses (/api/v1/poses/program), which
//     owns the MoveJ prototype and asserts its probed arity — literal poses
//     are what keep the gateway's path pre-flight working,
//   * read a named point from the controller's own teaching database
//     (GetRobotTeachingPoint, hardware-verified; error 143 = no such point),
//   * move whole point tables: download / restore (readback-verified) /
//     switch,
//   * define tool frames (1-15) and work object frames (0-14).
//
// What is NOT possible, per the gateway's own evidence: writing a single
// named point into the controller's database (no RPC exists; the Lua
// SetPointToDatabase is a confirmed silent no-op), listing tables or points,
// deleting a table. The panel never pretends otherwise.

import { ApiError } from './api.js';
import { handGuideCard } from './handguide.js';
import { pathRecordCard } from './pathrecord.js';
import { changePolicy, goTo, sequenceCard } from './release.js';
import { confirmGateway, dialog, skeleton } from './ui.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

const LS_POINTS = 'fws-teach-points';
const LS_TABLES = 'fws-seen-point-tables';

// Points live on the GATEWAY now (/api/v1/poses), not in this browser.
// A taught point is production data: in localStorage it died with a profile,
// could not be reviewed or backed up, and no API client or CI job could see
// it. These read localStorage only to migrate what is already there.
const loadLegacyPoints = () => {
  try { return JSON.parse(localStorage.getItem(LS_POINTS)) || []; }
  catch { return []; }
};

/** Move any browser-held points to the gateway, once. Returns how many. */
async function migrateLegacyPoints(api, log) {
  const legacy = loadLegacyPoints();
  if (!legacy.length) return 0;
  let moved = 0;
  for (const p of legacy) {
    try {
      await api.put(`/api/v1/poses/${encodeURIComponent(p.name)}`, {
        joints: p.joints, tcp: p.tcp, tool: p.tool ?? 0, wobj: p.wobj ?? 0,
        note: 'migrated from this browser', overwrite: false,
      });
      moved += 1;
    } catch (e) {
      // A name already on the gateway is not an error worth stopping for:
      // the gateway's copy is the one that matters.
      if (!(e instanceof ApiError && e.status === 409)) throw e;
    }
  }
  // Only clear the browser copy once every point is safely elsewhere.
  localStorage.removeItem(LS_POINTS);
  log(`moved ${moved} taught point${moved === 1 ? '' : 's'} to the gateway`,
      'ok');
  return moved;
}

const fmt = (v, d = 2) => (typeof v === 'number' ? v.toFixed(d) : '—');

// Literal-pose move lines. Prototypes from the controller's own manual
// catalogue (GET /api/v1/lua/functions/MoveJ|MoveL), arity accepted by this
// firmware. Conservative defaults; the header comment in the generated
// program tells the developer what to review.
function moveJ(p, speed) {
  const j = p.joints.map((v) => v.toFixed(3)).join(', ');
  const c = p.tcp.map((v) => v.toFixed(3)).join(', ');
  return `MoveJ(${j}, ${c}, ${p.tool ?? 0}, ${p.wobj ?? 0}, ${speed}, 100, 100, 0, 0, 0, 0, -1, 0, 0, 0, 0, 0, 0, 0)`;
}
function moveL(p, speed) {
  const j = p.joints.map((v) => v.toFixed(3)).join(', ');
  const c = p.tcp.map((v) => v.toFixed(3)).join(', ');
  return `MoveL(${j}, ${c}, ${p.tool ?? 0}, ${p.wobj ?? 0}, ${speed}, 100, 100, -1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 100, 0)`;
}

// Whole-program generation moved to the gateway (POST /api/v1/poses/program),
// which owns the prototype and asserts MoveJ's probed arity. moveJ/moveL
// above remain only for the single-point "lua" preview, which shows both the
// joint-space and straight-line forms for one pose.

export async function teach(root, api, log, toast) {
  root.innerHTML = `
    <div class="teach-page">
      <div class="card teach-points">
        <h2>Taught points
          <span class="spacer"></span>
          <span class="small faint">stored by the gateway — the controller
            has no per-point write</span></h2>
        <div class="field-row" style="margin-top:0">
          <input id="tp-name" placeholder="point name" style="flex:1;min-width:0" class="mono">
          <button class="btn btn-primary btn-sm" id="tp-capture" data-cmd="1">Capture pose</button>
        </div>
        <div class="small dim mono teach-live" id="tp-live">waiting for telemetry…</div>
        <div class="scroll teach-list"><table>
          <thead><tr><th style="text-align:left">Name · X Y Z mm</th></tr></thead>
          <tbody id="tp-rows"></tbody></table></div>
        <div class="field-row" style="margin-top:10px">
          <label>speed %</label>
          <input id="tp-speed" type="number" value="25" min="1" max="100" style="width:70px">
          <button class="btn btn-sm btn-primary" id="tp-sim">Sim run</button>
          <button class="btn btn-sm" id="tp-gen">Generate program</button>
          <span class="small faint">Sim run animates a ghost through the
            points in the 3D view — the robot does not move</span>
        </div>
        <div class="field-row">
          <label>go-to speed %</label>
          <input id="tp-goto-speed" type="number" value="5" min="1" max="30" style="width:64px">
          <button class="btn btn-sm" id="tp-home" data-cmd="1">Return home</button>
          <span class="small dim" id="tp-goto-state"></span>
          <button class="btn btn-sm btn-ghost" id="tp-goto-switch" data-cmd="1">change</button>
        </div>
        <div class="small faint">A go-to is ONE joint move from where the arm
          is to the point. It does not go around anything, and it replaces
          the loaded program. Someone must be at the E-stop.</div>
      </div>

      <div class="teach-mid">
        <div class="card teach-map">
          <h2>Path
            <span class="spacer"></span>
            <span class="small faint" id="tp-map-note"></span></h2>
          <div id="tp-map"></div>
          <p class="small faint" id="tp-map-says" style="margin:8px 0 0"></p>
        </div>
        <div class="card" id="tp-sequences"></div>
      </div>

      <div class="teach-side">
        <div class="card" id="tp-handguide"></div>
        <div class="card" id="tp-pathrecord"></div>
      </div>
    </div>

    <div class="grid cols-3 teach-more">

      <div class="card">
        <h2>Controller point lookup</h2>
        <div class="field-row" style="margin-top:0">
          <input id="cp-name" placeholder="name on the pendant" class="mono" style="flex:1">
          <button class="btn btn-sm" id="cp-read">Read</button>
        </div>
        <div id="cp-out" class="small" style="margin-top:8px"></div>
        <div class="small faint" style="margin-top:8px">
          Reads the controller's own teaching database
          (<span class="mono">GetRobotTeachingPoint</span>, verified on this
          hardware). There is no list call — only names you know.</div>
      </div>

      <div class="card">
        <h2>Tool frame</h2>
        <div id="tf-now" class="small dim">${skeleton(2)}</div>
        <div class="field-row" style="margin-top:10px">
          <label>id</label>
          <input id="tf-id" type="number" value="1" min="1" max="15" style="width:60px">
        </div>
        <div class="teach-vec" id="tf-vec"></div>
        <button class="btn btn-sm" id="tf-set" data-cmd="1" style="margin-top:8px">
          Define tool frame</button>
        <div class="small faint" style="margin-top:8px">
          Offset of the tool point from the FLANGE, mm and degrees. Tool ids
          are 1–15; work objects 0–14 — the ranges differ.</div>
      </div>

      <div class="card">
        <h2>Work object frame</h2>
        <div id="wf-now" class="small dim">${skeleton(2)}</div>
        <div class="field-row" style="margin-top:10px">
          <label>id</label>
          <input id="wf-id" type="number" value="0" min="0" max="14" style="width:60px">
          <label>ref</label>
          <input id="wf-ref" type="number" value="0" min="0" max="14" style="width:60px">
          <button class="btn btn-sm btn-ghost" id="wf-fill">use current TCP</button>
        </div>
        <div class="teach-vec" id="wf-vec"></div>
        <button class="btn btn-sm" id="wf-set" data-cmd="1" style="margin-top:8px">
          Define work object</button>
        <button class="btn btn-sm btn-ghost" id="wf-reset" data-cmd="1"
                style="margin-top:8px">Reset to base</button>
        <div class="small faint" style="margin-top:8px">
          Teach a workpiece origin: jog the TCP to it, "use current TCP",
          define. Every position expressed in this frame moves with it.
          Reset makes the frame coincide with base again (all zeros, ref 0).</div>
      </div>

      <div class="card">
        <h2>Point tables <span class="small faint">(whole .db files)</span></h2>
        <div class="field-row" style="margin-top:0">
          <input id="pt-name" placeholder="table.db" class="mono" style="flex:1">
          <button class="btn btn-sm" id="pt-dl">Download</button>
          <button class="btn btn-sm" id="pt-switch" data-cmd="1">Switch to</button>
        </div>
        <div class="field-row">
          <label class="btn btn-sm">Restore…
            <input type="file" id="pt-file" accept=".db" class="sr-only" data-cmd="1">
          </label>
          <button class="btn btn-sm btn-ghost" id="pt-off" data-cmd="1"
                  title="Deactivate the active table">deactivate</button>
        </div>
        <div id="pt-out" class="small" style="margin-top:8px"></div>
        <div class="small faint" style="margin-top:8px">
          Tables move whole — there is no list, no delete, no per-point edit.
          A 404 means the controller declined (probably absent); a 502 means
          the table EXISTS but the copy failed — never restore over that.
          Restore is unverified on real hardware; the readback verdict is
          shown after every restore.</div>
        <div class="small dim" id="pt-seen" style="margin-top:6px"></div>
      </div>

    </div>`;

  const $id = (s) => root.querySelector(s);

  // --- live pose from the telemetry stream --------------------------------
  let live = null;          // {joints:[6], tcp:[6]}
  let poseWithheld = false; // the newest frame's pose was not numbers
  let activeTool = 0, activeWobj = 0;
  const liveEl = $id('#tp-live');
  const onFrame = (ev) => {
    if (root.closest('section')?.hidden) return;
    const f = ev.detail;
    if (f.joints && f.tcp) {
      live = { joints: f.joints.slice(0, 6), tcp: f.tcp.slice(0, 6) };
      poseWithheld = false;
      liveEl.textContent =
        `J ${live.joints.map((v) => v.toFixed(1)).join(' ')}\n`
        + `TCP ${live.tcp.slice(0, 3).map((v) => v.toFixed(1)).join(' ')}`;
      drawMapSoon();
    } else {
      // No pose in this frame. Withheld by the gateway (not numbers) is
      // said as such; absent for another reason (not trusted on this robot
      // software) is not blamed on NaN. Either way the last good pose is
      // not where the arm is, so nothing is offered from it.
      const held = (Array.isArray(f.not_finite) ? f.not_finite : [])
        .filter((k) => k === 'joints' || k === 'tcp');
      live = null;
      poseWithheld = held.length > 0;
      if (poseWithheld) {
        liveEl.textContent = `position withheld (${held.map((k) => (k === 'tcp' ? 'TCP' : 'joints')).join(', ')}): `
          + 'the robot sent values that are not numbers';
      }
    }
  };
  document.addEventListener('fws-frame', onFrame);
  api.get('/api/v1/robot/frames/active').then((r) => {
    activeTool = r.tool ?? 0;
    activeWobj = r.work ?? r.wobj ?? 0;
  }).catch(() => { /* capability-gated; defaults stand */ });

  // --- taught points ------------------------------------------------------
  // The gateway owns these. `points` is a cache of its answer, refreshed
  // after every change, so the table always shows what is actually stored
  // rather than what this tab believes.
  let points = [];

  // Go-to and return home: off until someone switches them on in the
  // gateway's workflow policy, with a name and a reason.
  let homePose = null;
  let gotoOn = false;
  const gotoSpeed = () => Number($id('#tp-goto-speed').value) || 5;
  const applyPolicy = (p) => {
    homePose = p.home_pose;
    gotoOn = !!p.goto_enabled;
    $id('#tp-goto-state').innerHTML = gotoOn
      ? `go-to is <b>on</b>, up to ${p.goto_max_speed_pct}% · home: ${
        esc(homePose || 'not set')}`
      : `go-to is <b>off</b> · home: ${esc(homePose || 'not set')}`;
  };
  api.get('/api/v1/workflow/policy').then((p) => { applyPolicy(p); renderPoints(); })
    .catch(() => { $id('#tp-goto-state').textContent = 'go-to: not on this gateway'; });
  $id('#tp-home').onclick = () => goTo(api, log, toast, null, gotoSpeed());
  const switchGoto = async () => {
    const p = await changePolicy(api, log, toast,
      gotoOn ? 'Switch go-to off?' : 'Switch go-to on?',
      { goto_enabled: !gotoOn }, gotoOn ? '' :
        'Go-to sends the arm to an absolute target in one move. Switch it on '
        + 'only when someone can watch the arm with a hand on the E-stop, '
        + 'and make the first move small and slow.');
    if (p) applyPolicy(p);
  };
  $id('#tp-goto-switch').onclick = switchGoto;
  let seqSteps = [];
  let shown = null;         // the point whose actions are open
  // The sequence card draws once while it is being made, so what drawMap
  // reads is declared before it.
  let mapDrawn = null;      // the drawing on the page now
  const seq = sequenceCard($id('#tp-sequences'), api, log, toast,
    () => points.map((p) => p.name),
    (steps) => { seqSteps = steps; drawMap(); });

  /* The path, drawn flat: from above (X right, Y up) and from the side
   * (X right, Z up), both to one scale, in the base frame. Every taught
   * point is a dot; the sequence on screen is the line through its moves,
   * numbered in the order the arm takes them; the ring is the tool now.
   * It is a drawing of the numbers, not a check, and the card says so on
   * the page: the line is straight strokes between targets, which is not
   * how a joint move or an arc travels, and nothing here knows the cell. */
  let mapQueued = false;
  const drawMapSoon = () => {
    if (mapQueued) return;
    mapQueued = true;
    setTimeout(() => { mapQueued = false; drawMap(); }, 400);
  };
  function drawMap() {
    const host = $id('#tp-map');
    if (!host) return;
    const byName = new Map(points.map((p) => [p.name, p]));
    const route = [];
    for (const s of seqSteps) {
      const names = s.kind === 'move' ? [s.pose]
        : s.kind === 'arc' ? [s.via, s.to] : [];
      for (const n of names) { const p = byName.get(n); if (p) route.push(p); }
    }
    const all = points.map((p) => p.tcp);
    if (live) all.push(live.tcp);
    // Targets, not moves: an arc is one move through two of them.
    $id('#tp-map-note').textContent = route.length
      ? `${route.length} target${route.length === 1 ? '' : 's'} of the sequence on screen`
      : (points.length ? 'no sequence on screen: points only' : '');
    $id('#tp-map-says').textContent = !points.length ? ''
      : route.length > 1
        ? 'The line joins the targets in order with straight strokes. It is '
          + 'not the path the tool takes (a joint move or an arc curves), '
          + 'and nothing here knows what is in the way.'
        : 'A drawing of the taught numbers: nothing here knows what is in the way.';
    // The same drawing is not put on the page again. Every dot carries its
    // point's name for the pointer, and a dot replaced under the pointer
    // several times a second never shows it.
    const put = (html) => {
      if (html === mapDrawn) return;
      mapDrawn = html;
      host.innerHTML = html;
    };
    if (!all.length) {
      put('<div class="small faint teach-map-empty">Capture a '
        + 'point and it is drawn here, from above and from the side.</div>');
      return;
    }
    const W = 640, H = 300, PAD = 26, GAP = 28;
    const paneW = (W - GAP) / 2, paneH = H - PAD - 8;
    const ext = (i) => {
      let lo = Math.min(0, ...all.map((t) => t[i]));
      let hi = Math.max(0, ...all.map((t) => t[i]));
      if (hi - lo < 200) { const m = (hi + lo) / 2; lo = m - 100; hi = m + 100; }
      return [lo, hi];
    };
    const [x0, x1] = ext(0), [y0, y1] = ext(1), [z0, z1] = ext(2);
    const scale = Math.min((paneW - 2 * PAD) / (x1 - x0),
      (paneH - 2 * PAD) / Math.max(y1 - y0, z1 - z0));
    const pane = (ox, lo, hi, vi, label) => {
      const cx = ox + paneW / 2, cy = 8 + paneH / 2;
      const X = (t) => cx + (t[0] - (x0 + x1) / 2) * scale;
      const Y = (t) => cy - (t[vi] - (lo + hi) / 2) * scale;
      const o = [0, 0, 0];
      let g = `<rect class="tm-pane" x="${ox}" y="8" width="${paneW}" height="${paneH}" rx="6"/>`
        + `<text class="tm-label" x="${ox + 10}" y="26">${label}</text>`
        + `<path class="tm-base" d="M${X(o) - 6} ${Y(o)}h12M${X(o)} ${Y(o) - 6}v12"/>`;
      if (route.length > 1) {
        g += `<polyline class="tm-route" points="${route.map((p) =>
          `${X(p.tcp).toFixed(1)},${Y(p.tcp).toFixed(1)}`).join(' ')}"/>`;
      }
      const order = new Map();
      route.forEach((p, i) => { if (!order.has(p.name)) order.set(p.name, i + 1); });
      for (const p of points) {
        const on = order.has(p.name), sel = p.name === shown;
        g += `<circle class="tm-pt${on ? ' on' : ''}${sel ? ' sel' : ''}" cx="${X(p.tcp).toFixed(1)}" cy="${Y(p.tcp).toFixed(1)}" r="${sel ? 5 : 3.5}"><title>${esc(p.name)}</title></circle>`;
        if ((on && points.length <= 40) || sel) {
          const left = X(p.tcp) > ox + paneW * 0.6;   // keep the label in its pane
          // Under the dot when the dot is near the top, clear of the pane title.
          const ly = Y(p.tcp) - 7 < 44 ? Y(p.tcp) + 16 : Y(p.tcp) - 7;
          g += `<text class="tm-n${sel ? ' sel' : ''}" ${left ? 'text-anchor="end" ' : ''}x="${(X(p.tcp) + (left ? -8 : 8)).toFixed(1)}" y="${ly.toFixed(1)}">${sel ? esc(p.name.length > 26 ? `${p.name.slice(0, 25)}…` : p.name) : order.get(p.name)}</text>`;
        }
      }
      if (live) g += `<circle class="tm-live" cx="${X(live.tcp).toFixed(1)}" cy="${Y(live.tcp).toFixed(1)}" r="7"/>`;
      return g;
    };
    const nice = [10, 20, 50, 100, 200, 500, 1000].find((v) => v * scale >= 40) || 1000;
    put(`<svg viewBox="0 0 ${W} ${H}" role="img"
        aria-label="Taught points and the sequence, from above and from the side">
      ${pane(0, y0, y1, 1, 'From above · X right, Y up')}
      ${pane(paneW + GAP, z0, z1, 2, 'From the side · X right, Z up')}
      <path class="tm-scale" d="M2 ${H - 8}h${(nice * scale).toFixed(1)}"/>
      <text class="tm-label" x="${(nice * scale + 10).toFixed(1)}" y="${H - 4}">${nice} mm · + is the base · ring is the tool now</text>
    </svg>`);
  }

  // The list is read again under whoever is looking at it: a script writes
  // a point, and every row below it moves down. The open row carries go to
  // and delete, and a row that slides under the pointer takes a press
  // meant for something else. So a read holds one row still: the open one
  // if it is in view, else the first in view. Where it cannot (the list is
  // shorter than its box, or that row is gone), a press on a row's buttons
  // is not taken for a moment (below).
  const SHIFT_GUARD_MS = 600;
  let shiftedAt = -Infinity;
  const rowInView = () => {
    const box = root.querySelector('.teach-list').getBoundingClientRect();
    const seen = (r) => {
      const b = r.getBoundingClientRect();
      return b.bottom > box.top && b.top < box.bottom;
    };
    const rows = [...root.querySelectorAll('#tp-rows tr[data-pt]')];
    return rows.find((r) => r.dataset.pt === shown && seen(r))
      || rows.find(seen) || null;
  };
  const pointNames = () => points.map((p) => p.name).join('\n');

  // Events start reads too, so two can be on their way at once and answer
  // in the wrong order: a slow one from before a point was written, after a
  // quick one from after it. Only the newest read writes the list.
  let pointsRead = 0;
  // Why the last read of the points failed, or null when it did not. A
  // read that fails is not "no points yet", and the list says which it is.
  let pointsUnread = null;
  const refreshPoints = async () => {
    const mine = ++pointsRead;
    let got = [];
    let failed = null;
    try {
      got = (await api.get('/api/v1/poses')).poses || [];
    } catch (e) {
      failed = e.message;
      if (mine === pointsRead) log(`could not read poses: ${e.message}`, 'err');
    }
    if (mine !== pointsRead) return;
    pointsUnread = failed;
    const row = rowInView();
    const held = row && { name: row.dataset.pt, top: row.getBoundingClientRect().top };
    const before = pointNames();
    points = got;
    renderPoints();
    if (!held || before === pointNames()) return;  // no row to move, or none did
    const now = [...root.querySelectorAll('#tp-rows tr[data-pt]')]
      .find((r) => r.dataset.pt === held.name);
    if (now) {
      root.querySelector('.teach-list').scrollTop
        += now.getBoundingClientRect().top - held.top;
    }
    if (!now || Math.abs(now.getBoundingClientRect().top - held.top) > 2) {
      shiftedAt = performance.now();
    }
  };

  const renderPoints = () => {
    const pts = points;
    if (shown && !pts.some((p) => p.name === shown)) shown = null;
    $id('#tp-rows').innerHTML = pts.map((p, i) => `
      <tr data-pt="${esc(p.name)}" class="clickable${p.name === shown ? ' is-shown' : ''}">
      <td style="text-align:left" class="mono"><button class="prog-name"
        data-show="${esc(p.name)}" title="${esc(p.name)}: show its numbers and actions">${esc(p.name)}</button>${
        p.name === homePose ? ' <span class="tag">home</span>' : ''}
        <span class="mono small dim teach-xyz">${p.tcp.slice(0, 3).map((v) => v.toFixed(1)).join('  ')}</span></td>
      <td class="teach-pt-more">
        <div class="mono small dim">J ${p.joints.map((v) => v.toFixed(1)).join(' ')}</div>
        <div class="mono small dim">TCP ${p.tcp.map((v) => v.toFixed(1)).join(' ')}</div>
        <div class="teach-pt-actions">
        <button class="btn btn-sm" data-cmd="1" data-goto="${esc(p.name)}">go to</button>
        <button class="btn btn-sm btn-ghost" data-cmd="1" data-sethome="${esc(p.name)}">${
          p.name === homePose ? 'home ✓' : 'set home'}</button>
        <button class="btn btn-sm btn-ghost" data-lua="${i}">lua</button>
        <button class="btn btn-sm btn-ghost" data-cmd="1" data-del="${esc(p.name)}">delete</button>
        </div>
      </td></tr>`).join('')
      || (pointsUnread === null
        ? '<tr><td ><span class="small faint">no points yet — jog the arm, name the pose, capture</span></td></tr>'
        : `<tr><td><span class="small warn-text">the points could not be read: ${
          esc(pointsUnread)}</span>
          <button class="btn btn-sm btn-ghost" data-reread="1">read again</button></td></tr>`);
    for (const b of root.querySelectorAll('[data-reread]')) {
      b.onclick = () => refreshPoints();
    }
    for (const b of root.querySelectorAll('[data-show]')) {
      b.onclick = () => {
        shown = shown === b.dataset.show ? null : b.dataset.show;
        renderPoints();
      };
    }
    // The whole row opens the point, as its pointer cursor says. A press on
    // the open part (numbers, go to, delete) is not a press on the row.
    for (const tr of root.querySelectorAll('tr[data-pt]')) {
      tr.onclick = (e) => {
        if (e.target.closest('button, a, input, .teach-pt-more')) return;
        tr.querySelector('[data-show]').click();
      };
    }
    drawMap();

    for (const b of root.querySelectorAll('[data-goto]')) {
      b.onclick = () => goTo(api, log, toast, b.dataset.goto, gotoSpeed());
    }
    for (const b of root.querySelectorAll('[data-sethome]')) {
      b.onclick = async () => {
        const p = await changePolicy(api, log, toast,
          `Make ${b.dataset.sethome} the home point?`,
          { home_pose: b.dataset.sethome },
          'Return home will move the arm to this point.');
        if (p) { applyPolicy(p); renderPoints(); }
      };
    }
    document.dispatchEvent(new CustomEvent('fws-sync'));
    for (const b of root.querySelectorAll('[data-del]')) {
      b.onclick = async () => {
        try {
          const use = await api.get(
            `/api/v1/poses/${encodeURIComponent(b.dataset.del)}/usage`);
          if ((use.sequences.length || use.home) && !(await confirmGateway(
            `${b.dataset.del} is used by `
            + [...use.sequences, ...(use.home ? ['the home point'] : [])].join(', ')
            + '. Those will stop generating until it is taught again.',
            { title: `Delete ${b.dataset.del}?`, confirmLabel: 'Delete' }))) return;
          await api.del(`/api/v1/poses/${encodeURIComponent(b.dataset.del)}`);
          log(`deleted ${b.dataset.del}`, 'ok');
        } catch (e) { toast(e.message, 'err'); }
        await refreshPoints();
      };
    }
    for (const b of root.querySelectorAll('[data-lua]')) {
      b.onclick = async () => {
        const p = points[Number(b.dataset.lua)];
        if (!p) return;
        const speed = Number($id('#tp-speed').value) || 25;
        await dialog({
          title: `${p.name} as Lua`,
          body: `<pre class="jsonview" style="user-select:all">${esc(
            `-- joint-space:\n${moveJ(p, speed)}\n-- straight-line:\n${moveL(p, speed)}`)}</pre>
            <p class="small faint">Select and copy. Literal poses keep the
            gateway's path pre-flight working.</p>`,
          confirmLabel: 'Close',
        });
      };
    }
  };
  // A press in the first moments after the rows moved was aimed at what
  // stood there before. Go to moves the arm, and delete asks nothing for a
  // point that is not used. The press is not taken, and says so.
  $id('#tp-rows').addEventListener('click', (e) => {
    if (performance.now() - shiftedAt >= SHIFT_GUARD_MS) return;
    if (!e.target.closest('.teach-pt-actions button')) return;
    e.stopPropagation();
    e.preventDefault();
    toast('The list changed as you pressed, so nothing was done. Press again.',
          'warn');
  }, true);

  // Move anything this browser still holds, then show what the gateway has.
  migrateLegacyPoints(api, log)
    .catch((e) => log(`could not migrate browser points: ${e.message}`, 'err'))
    .finally(refreshPoints);

  $id('#tp-capture').onclick = async () => {
    // The GATEWAY reads the pose, not this page: it takes one telemetry
    // frame (so the joint and Cartesian halves cannot disagree) and refuses
    // a stale one rather than recording where the arm used to be.
    const raw = $id('#tp-name').value.trim() || `P${points.length + 1}`;
    const name = raw.replace(/[^\w.-]/g, '_').replace(/^([^A-Za-z])/, 'P$1');
    try {
      await api.post(`/api/v1/poses/${encodeURIComponent(name)}/capture`, {
        tool: activeTool, wobj: activeWobj,
      });
      $id('#tp-name').value = '';
      log(`taught ${name}`, 'ok');
    } catch (e) {
      if (e instanceof ApiError && e.status === 409
          && await confirmGateway(e.message,
                                  { title: `Replace ${name}?`,
                                    confirmLabel: 'Replace it' })) {
        try {
          await api.post(`/api/v1/poses/${encodeURIComponent(name)}/capture`,
                         { tool: activeTool, wobj: activeWobj,
                           overwrite: true });
          $id('#tp-name').value = '';
          log(`retaught ${name}`, 'ok');
        } catch (e2) { toast(e2.message, 'err'); }
      } else {
        toast(e.message, 'err');
      }
    }
    await refreshPoints();
  };

  $id('#tp-sim').onclick = () => {
    const pts = points;
    if (!pts.length) { toast('capture at least one point first', 'warn'); return; }
    document.dispatchEvent(new CustomEvent('fws-sim-run', {
      detail: {
        waypoints: pts.map((p) => p.joints),
        speed: Number($id('#tp-speed').value) || 25,
      },
    }));
  };

  $id('#tp-gen').onclick = async () => {
    const pts = points;
    if (!pts.length) { toast('capture at least one point first', 'warn'); return; }
    const speed = Math.min(100, Math.max(1, Number($id('#tp-speed').value) || 25));
    // Generated by the GATEWAY, which owns the MoveJ prototype and asserts
    // its probed 29-argument arity. Generating never uploads or runs.
    let source;
    try {
      source = (await api.post('/api/v1/poses/program', {
        poses: pts.map((p) => p.name), speed,
      })).source;
    } catch (e) { toast(e.message, 'err'); return; }
    await dialog({
      title: `Program from ${pts.length} point${pts.length > 1 ? 's' : ''}`,
      body: `<pre class="jsonview" style="user-select:all;max-height:300px">${esc(source)}</pre>
        <p class="small faint">Select, copy, paste into Develop, save — the
        gateway validates and pre-flights it before any run.</p>`,
      confirmLabel: 'Close',
    });
  };

  // --- controller point lookup -------------------------------------------
  $id('#cp-read').onclick = async () => {
    const name = $id('#cp-name').value.trim();
    const out = $id('#cp-out');
    if (!name) return;
    out.innerHTML = '<span class="small dim">asking the controller…</span>';
    try {
      const r = await api.post(
        `/api/v1/invoke/${encodeURIComponent('GetRobotTeachingPoint')}`,
        { args: [name] });
      out.innerHTML = `<pre class="jsonview">${esc(JSON.stringify(r, null, 2))}</pre>`;
    } catch (e) {
      const is143 = /\b143\b/.test(e.message || '');
      out.innerHTML = `<span class="tag ${is143 ? '' : 'bad'}">${
        is143 ? 'no such point' : 'failed'}</span> <span class="small dim">${esc(e.message)}</span>`;
    }
  };

  // --- frames -------------------------------------------------------------
  const vecInputs = (host, labels) => {
    host.innerHTML = labels.map((l) =>
      `<label class="small dim">${l}<input data-vec="${l}" type="number"
        step="0.01" value="0" class="mono"></label>`).join('');
  };
  vecInputs($id('#tf-vec'), ['x', 'y', 'z', 'rx', 'ry', 'rz']);
  vecInputs($id('#wf-vec'), ['x', 'y', 'z', 'rx', 'ry', 'rz']);
  const readVec = (host) =>
    [...host.querySelectorAll('[data-vec]')].map((i) => parseFloat(i.value) || 0);

  const showFrames = async () => {
    try {
      const t = await api.get('/api/v1/frames/tool');
      $id('#tf-now').innerHTML =
        `active <b>${t.active}</b>${t.offset ? ` · offset <span class="mono">${
          t.offset.slice(1, 7).map((v) => fmt(v, 1)).join(', ')}</span>` : ''}`;
    } catch (e) { $id('#tf-now').textContent = e.message; }
    try {
      const w = await api.get('/api/v1/frames/work');
      $id('#wf-now').innerHTML =
        `active <b>${w.active}</b>${w.offset ? ` · offset <span class="mono">${
          w.offset.slice(1, 7).map((v) => fmt(v, 1)).join(', ')}</span>` : ''}`;
    } catch (e) { $id('#wf-now').textContent = e.message; }
  };
  showFrames();

  const putFrame = async (path, body, label,
                          dialog = { title: 'Define this frame?',
                                     confirmLabel: 'Define it' }) => {
    try {
      await api.put(path, body);
      log(label, 'ok');
      showFrames();
    } catch (e) {
      // The gateway refuses once without confirm, stating the consequence in
      // its own words; surface that text, then resend confirmed.
      if (e instanceof ApiError && e.status === 400
          && await confirmGateway(e.message, dialog)) {
        try {
          await api.put(path, { ...body, confirm: true });
          log(`${label} (confirmed)`, 'ok');
          showFrames();
          return;
        } catch (e2) { log(`${label}: ${e2.message}`, 'err'); toast(e2.message, 'err'); return; }
      }
      log(`${label}: ${e.message}`, 'err');
      toast(e.message, 'err');
    }
  };

  $id('#tf-set').onclick = () => {
    const id = Number($id('#tf-id').value);
    putFrame(`/api/v1/frames/tool/${id}`,
      { offset: readVec($id('#tf-vec')) }, `tool frame ${id} defined`);
  };
  $id('#wf-fill').onclick = () => {
    if (!live) {
      toast(poseWithheld
        ? 'The pose is withheld: the robot sent values that are not numbers. Try again once it is back.'
        : 'no telemetry yet', 'warn');
      return;
    }
    [...$id('#wf-vec').querySelectorAll('[data-vec]')].forEach((inp, i) => {
      inp.value = live.tcp[i].toFixed(2);
    });
  };
  $id('#wf-set').onclick = () => {
    const id = Number($id('#wf-id').value);
    putFrame(`/api/v1/frames/work/${id}`,
      { offset: readVec($id('#wf-vec')), ref_frame: Number($id('#wf-ref').value) },
      `work object ${id} defined`);
  };
  $id('#wf-reset').onclick = () => {
    // Reset = an ordinary define with the identity frame. Deliberately not a
    // separate gateway call: the wire has no "unset", only SetWObjCoord, and
    // pretending otherwise would hide what is actually sent.
    const id = Number($id('#wf-id').value);
    putFrame(`/api/v1/frames/work/${id}`,
      { offset: [0, 0, 0, 0, 0, 0], ref_frame: 0 },
      `work object ${id} reset to base`,
      { title: 'Reset this work object?', confirmLabel: 'Reset it' });
  };

  // --- point tables -------------------------------------------------------
  const seen = () => {
    try { return JSON.parse(localStorage.getItem(LS_TABLES)) || []; }
    catch { return []; }
  };
  const remember = (n) => {
    const s = seen();
    if (!s.includes(n)) { s.push(n); localStorage.setItem(LS_TABLES, JSON.stringify(s)); }
    renderSeen();
  };
  const renderSeen = () => {
    $id('#pt-seen').textContent =
      seen().length ? `seen here: ${seen().join(', ')}` : '';
  };
  renderSeen();

  const ptOut = $id('#pt-out');
  const tableName = () => {
    let n = $id('#pt-name').value.trim();
    if (n && !n.endsWith('.db')) n += '.db';
    return n;
  };

  $id('#pt-dl').onclick = async () => {
    const n = tableName();
    if (!n) return;
    ptOut.innerHTML = '<span class="small dim">downloading…</span>';
    try {
      const r = await api.get(`/api/v1/points/tables/${encodeURIComponent(n)}`,
        { timeout: 60000 });
      const bytes = Uint8Array.from(atob(r.content_base64), (c) => c.charCodeAt(0));
      const url = URL.createObjectURL(new Blob([bytes]));
      const a = document.createElement('a');
      a.href = url; a.download = n;
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      ptOut.innerHTML = `<span class="tag ok">saved</span> ${esc(n)} · ${r.bytes} B · md5 ${esc((r.md5 || '').slice(0, 8))}`;
      remember(n);
    } catch (e) {
      const gone = e instanceof ApiError && e.status === 404;
      ptOut.innerHTML = `<span class="tag ${gone ? '' : 'bad'}">${gone ? 'declined' : 'failed'}</span> `
        + `<span class="small dim">${esc(e.message)}</span>`;
    }
  };

  $id('#pt-file').onchange = async (ev) => {
    const f = ev.target.files[0];
    ev.target.value = '';
    if (!f) return;
    const n = f.name.endsWith('.db') ? f.name : `${f.name}.db`;
    if (!(await confirmGateway(
      `Restoring ${n} OVERWRITES every taught position in that table on the `
      + 'controller. This transfer path is unverified on real hardware; the '
      + 'readback verdict will be shown after the write.', {
        title: 'Restore point table?', confirmLabel: 'Restore', danger: true,
      }))) return;
    ptOut.innerHTML = '<span class="small dim">restoring…</span>';
    try {
      const buf = new Uint8Array(await f.arrayBuffer());
      let bin = '';
      for (let i = 0; i < buf.length; i += 0x8000) {
        bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
      }
      const r = await api.put(`/api/v1/points/tables/${encodeURIComponent(n)}`,
        { content_base64: btoa(bin), confirm: true }, { timeout: 60000 });
      ptOut.innerHTML = `<span class="tag ${r.readback === 'confirmed' ? 'ok' : 'warn'}">`
        + `readback: ${esc(r.readback || 'unknown')}</span>`;
      remember(n);
      log(`restored point table ${n} (readback ${r.readback})`, 'warn');
    } catch (e) {
      ptOut.innerHTML = `<span class="tag bad">restore failed</span> <span class="small dim">${esc(e.message)}</span>`;
    }
  };

  const switchTo = async (n, label) => {
    ptOut.innerHTML = '<span class="small dim">switching…</span>';
    try {
      const r = await api.post(
        `/api/v1/points/tables/${encodeURIComponent(n)}/switch`, {});
      ptOut.innerHTML = `<span class="tag ok">active: ${esc(String(r.active ?? 'none'))}</span>`;
      if (n !== '-') remember(n);
      log(label, 'ok');
    } catch (e) {
      ptOut.innerHTML = `<span class="tag bad">switch failed</span> <span class="small dim">${esc(e.message)}</span>`;
    }
  };
  $id('#pt-switch').onclick = () => { const n = tableName(); if (n) switchTo(n, `switched point table to ${n}`); };
  $id('#pt-off').onclick = () => switchTo('-', 'point table deactivated');

  // --- hand-guide ---------------------------------------------------------
  // The gateway's guarded routes. A recorded point lands in the pose list
  // and, when a sequence is named, in the sequence card.
  const guide = handGuideCard($id('#tp-handguide'), api, log, toast, {
    onPoint: () => { refreshPoints(); seq.refresh(); },
  });
  // Record the whole hand-guided path on the controller and play it back.
  const paths = pathRecordCard($id('#tp-pathrecord'), api, log, toast, {
    onGuide: () => guide.refresh(),
    goToStart: (pose, speed) => goTo(api, log, toast, pose, speed),
    onSaved: () => refreshPoints(),
    switchGoto: () => switchGoto(),
  });
  // Opening the page again reads the points too: a script or another
  // console may have written one while this page showed another section.
  teach.refresh = () => {
    refreshPoints(); showFrames(); guide.refresh(); paths.refresh(); seq.refresh();
  };
  // The points alone, for a change that arrives while this page is open.
  teach.refreshPoints = refreshPoints;
}

export const TEACH_PANELS = { teach };
