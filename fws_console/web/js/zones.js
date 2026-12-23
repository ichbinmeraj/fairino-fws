// The zone editor: describe the cell, see it in the 3D view, and watch the
// live arm against it.
//
// Everything a zone IS lives in the gateway (GET/PUT/DELETE /api/v1/zones).
// This file only edits that data and draws it; the check itself runs in the
// gateway before a jog or a move is transmitted, so a zone protects every
// client and not just this page.
//
// What the page must never do is suggest more than is true. The header of
// the drawer says, in words, that this is the gateway's operational check
// and not a safety function, and names the controller-side layer beside it.

import { dialog, esc } from './ui.js';

const POLL_MS = 500;

/** Shapes offered in the "Add" menu, as the words a cell is described in. */
const PRESETS = {
  table: {
    label: 'Table',
    make: (tcp) => ({
      shape: 'box', kind: 'keep_out', scope: 'arm',
      center: [round(tcp[0]), round(tcp[1]), round(tcp[2] - 400)],
      size: [1200, 800, 700], yaw_deg: 0,
    }),
  },
  column: {
    label: 'Column',
    make: (tcp) => ({
      shape: 'cylinder', kind: 'keep_out', scope: 'arm',
      base: [round(tcp[0]), round(tcp[1]), 0], radius: 200, height: 2500,
    }),
  },
  wall: {
    label: 'Wall',
    make: (tcp) => {
      // Stand the wall just beyond the TCP, facing back at the robot.
      const r = Math.hypot(tcp[0], tcp[1]) || 1;
      const n = [-tcp[0] / r, -tcp[1] / r, 0];
      return {
        shape: 'plane', kind: 'keep_out', scope: 'arm',
        point: [round(tcp[0] - n[0] * 300), round(tcp[1] - n[1] * 300), 0],
        normal: n.map((v) => Math.round(v * 1000) / 1000),
      };
    },
  },
  floor: {
    label: 'Floor',
    make: () => ({
      shape: 'plane', kind: 'keep_out', scope: 'arm',
      point: [0, 0, 0], normal: [0, 0, 1],
    }),
  },
  box: {
    label: 'Box',
    make: (tcp) => ({
      shape: 'box', kind: 'keep_out', scope: 'arm',
      center: [round(tcp[0]), round(tcp[1]), round(tcp[2] - 300)],
      size: [300, 300, 300], yaw_deg: 0,
    }),
  },
  cell: {
    label: 'Stay-inside box',
    make: () => ({
      shape: 'box', kind: 'keep_in', scope: 'arm',
      center: [0, 0, 1000], size: [3000, 3000, 2400], yaw_deg: 0,
      ignore_links: ['shoulder'],
    }),
  },
};

function round(v) { return Math.round(v); }

const num = (v, fallback = 0) => {
  const n = Number(v);
  return Number.isFinite(n) ? n : fallback;
};

/**
 * @param {object} o
 * @param {Api} o.api
 * @param {View3D} o.view
 * @param {() => number[]|null} o.tcp      live TCP [x, y, z, ...] or null
 * @param {() => string|null} [o.tcpWhy]  why there is no live TCP, when known
 * @param {(msg: string, kind?: string) => void} o.toast
 * @param {(msg: string, kind?: string) => void} o.log
 * @param {() => boolean} o.canEdit        false on a read-only gateway
 */
export function initZones({ api, view, tcp, tcpWhy, toast, log, canEdit }) {
  const drawer = document.getElementById('zones-drawer');
  const button = document.getElementById('btn-zones');
  const chip = document.getElementById('zones-chip');
  if (!drawer || !button) return null;

  let doc = null;            // last GET /zones
  let status = null;         // last GET /zones/status
  let draft = null;          // the zone being edited, not yet saved
  let draftIsNew = false;
  let selected = null;
  let showBody = false;
  let cornerA = null;
  let timer = null;
  let failing = false;

  /* ----------------------------------------------------------- drawing */

  function paint() {
    const zones = doc ? doc.zones : [];
    // The mounted end effector's shape is drawn whether or not there are
    // zones: it is what the zone check takes the tool to be.
    const tool = status && status.tool ? status.tool : null;
    const hasAnything = zones.length || draft || showBody || tool;
    if (!hasAnything) { view.setZones(null); return; }
    view.setZones({
      // The saved shape of the zone under edit is replaced by the draft, so
      // the operator sees one outline, not two.
      zones: zones.filter((z) => !(draft && !draftIsNew && z.name === draft.name)),
      inside: status ? status.inside || [] : [],
      selected,
      draft: draft ? cleanDraft() : null,
      capsules: showBody && status ? status.capsules : null,
      tool,
    });
  }

  function cleanDraft() {
    const d = { ...draft };
    for (const k of ['center', 'size', 'base', 'point', 'normal']) {
      if (Array.isArray(d[k])) d[k] = d[k].map((v) => num(v));
    }
    for (const k of ['radius', 'height', 'yaw_deg', 'margin_mm']) {
      if (k in d) d[k] = num(d[k]);
    }
    return d;
  }

  /* ----------------------------------------------------------- loading */

  async function load() {
    try {
      doc = await api.get('/api/v1/zones');
      failing = false;
    } catch (e) {
      if (!failing) log(`zones: ${e.message}`, 'err');
      failing = true;
      doc = null;
    }
    renderHeader();
    renderList();
    paint();
    schedule();
  }

  // The End effectors page says when a tool was mounted or taken off: the
  // shape to draw comes with GET /zones/status, which is only polled while
  // there is something to show.
  window.addEventListener('fws:tool-changed', () => { load(); });

  async function poll() {
    timer = null;
    if (document.hidden) { schedule(); return; }
    try {
      status = await api.get('/api/v1/zones/status');
      if (doc && status.revision !== doc.revision) { await load(); return; }
    } catch { status = null; }
    renderChip();
    renderClearances();
    paint();
    schedule();
  }

  function schedule() {
    if (timer) return;
    // Worth polling only while there is something to compare against, or
    // the drawer is open to show the answer.
    const needed = !drawer.hidden || (doc && (
      doc.zones.some((z) => z.enabled) || (doc.body && doc.body.tool_shape)));
    if (needed) timer = setTimeout(poll, POLL_MS);
  }

  /* --------------------------------------------------------- rendering */

  function renderChip() {
    if (!chip) return;
    const enabled = doc ? doc.zones.filter((z) => z.enabled).length : 0;
    if (doc && doc.blocked) {
      chip.hidden = false;
      chip.className = 'tag bad';
      chip.textContent = 'zones: file unreadable, motion refused';
      return;
    }
    if (!enabled) { chip.hidden = true; return; }
    chip.hidden = false;
    const inside = status ? status.inside || [] : [];
    if (!status || !status.fresh || !status.readings) {
      chip.className = 'tag warn';
      chip.textContent = `zones: ${enabled}, clearance unknown`;
      chip.title = (status && status.why_unknown) || 'no answer from the gateway';
    } else if (inside.length) {
      chip.className = 'tag bad';
      chip.textContent = `inside zone: ${inside.join(', ')}`;
      chip.title = 'Only moves that back out are allowed.';
    } else {
      const least = Math.min(...status.readings.map((r) => r.clearance_mm));
      chip.className = least < 50 ? 'tag warn' : 'tag ok';
      chip.textContent = `zones: ${enabled} · ${least.toFixed(0)} mm clear`;
      chip.title = 'Smallest distance between the arm and a zone, after the margin.';
    }
  }

  function renderHeader() {
    const el = drawer.querySelector('[data-z="head"]');
    if (!doc) {
      el.innerHTML = '<p class="z-note bad">The gateway did not answer '
        + '<code>/api/v1/zones</code>. It may be an older gateway without '
        + 'zones.</p>';
      return;
    }
    const body = doc.body;
    const s = doc.settings;
    const controller = (doc.enforcement || []).find((e) => e.layer === 'controller');
    el.innerHTML = `
      <p class="z-note"><b>Gateway check, operational.</b> The gateway refuses
        a jog, a move or a program target that would bring the arm within
        ${esc(s.margin_mm)} mm of a zone. It is <b>not a safety function</b>
        and it does not see the pendant, a running program or other clients.</p>
      ${doc.blocked ? `<p class="z-note bad">${esc(doc.blocked)}</p>` : ''}
      ${doc.full_access ? '<p class="z-note bad">Full access is on: zones are '
        + 'shown but <b>not enforced</b>.</p>' : ''}
      ${!s.enabled ? '<p class="z-note bad">Zone checking is switched off in '
        + 'the gateway configuration.</p>' : ''}
      ${body ? `<p class="z-note ${body.provenance === 'estimated' ? 'warn' : ''}">
          Body: <b>${esc(body.model)}</b>, ${esc(body.provenance)}.
          ${esc(body.note)} Tool radius ${esc(body.tool_radius_mm)} mm.</p>`
        : `<p class="z-note bad">${esc(doc.body_missing || 'No body geometry.')}</p>`}
      <details class="z-details"><summary>Controller-side layer</summary>
        <p class="z-note">${esc(controller ? controller.nature : '')}</p>
        <ul class="z-ul">${(controller ? controller.configure_on_the_controller : [])
          .map((t) => `<li>${esc(t)}</li>`).join('')}</ul>
      </details>`;
  }

  function renderList() {
    const el = drawer.querySelector('[data-z="list"]');
    const zones = doc ? doc.zones : [];
    if (!zones.length) {
      el.innerHTML = '<p class="z-empty">No zones yet. Add the table, the '
        + 'column and the walls of this cell; the arm will then refuse to '
        + 'jog into them.</p>';
      renderChip();
      return;
    }
    el.innerHTML = zones.map((z) => `
      <div class="z-row ${z.name === selected ? 'sel' : ''}" data-name="${esc(z.name)}">
        <button class="z-pick" data-act="edit" title="Edit ${esc(z.name)}">
          <b>${esc(z.name)}</b>
          <span>${esc(describe(z))}</span>
        </button>
        <span class="tag" data-clear="${esc(z.name)}">…</span>
        <label class="z-switch" title="Enabled">
          <input type="checkbox" data-act="toggle" ${z.enabled ? 'checked' : ''}
                 ${canEdit() ? '' : 'disabled'}>
        </label>
      </div>`).join('');
    renderClearances();
    renderChip();
  }

  function describe(z) {
    const kind = z.kind === 'keep_in' ? 'stay inside' : 'keep out';
    const who = z.scope === 'tool' ? ', tool only' : '';
    if (z.shape === 'box') return `box ${z.size.join(' × ')} mm, ${kind}${who}`;
    if (z.shape === 'cylinder') {
      return `cylinder r ${z.radius} × h ${z.height} mm, ${kind}${who}`;
    }
    return `plane, boundary${who}`;
  }

  function renderClearances() {
    for (const tag of drawer.querySelectorAll('[data-clear]')) {
      const name = tag.dataset.clear;
      const zone = doc && doc.zones.find((z) => z.name === name);
      const r = status && status.readings
        ? status.readings.find((x) => x.zone === name) : null;
      if (zone && !zone.enabled) {
        tag.className = 'tag'; tag.textContent = 'off';
      } else if (!r) {
        tag.className = 'tag warn'; tag.textContent = 'unknown';
      } else if (r.clearance_mm < 0) {
        tag.className = 'tag bad';
        tag.textContent = `${r.link} in ${(-r.clearance_mm).toFixed(0)} mm`;
      } else {
        tag.className = r.clearance_mm < 50 ? 'tag warn' : 'tag ok';
        tag.textContent = `${r.clearance_mm.toFixed(0)} mm (${r.link})`;
      }
    }
  }

  /* ------------------------------------------------------------ editor */

  const vec = (key, labels) => `
    <div class="z-vec" data-vec="${key}">
      ${labels.map((l, i) => `<label>${l}
        <input type="number" step="any" data-k="${key}" data-i="${i}"
               value="${esc(draft[key][i])}"></label>`).join('')}
    </div>`;

  const one = (key, text, attrs = '') => `
    <label class="z-one">${text}
      <input type="number" step="any" data-k="${key}" value="${esc(draft[key])}" ${attrs}>
    </label>`;

  function renderEditor() {
    const el = drawer.querySelector('[data-z="editor"]');
    if (!draft) { el.innerHTML = ''; el.hidden = true; return; }
    el.hidden = false;
    const links = (doc && doc.body ? doc.body.link_names : [])
      .filter((l) => l !== 'tool');
    let geometry = '';
    if (draft.shape === 'box') {
      geometry = `
        <h4>Centre, mm</h4>${vec('center', ['X', 'Y', 'Z'])}
        <h4>Size, mm</h4>${vec('size', ['along X', 'along Y', 'height'])}
        ${one('yaw_deg', 'Turned about Z, deg')}
        <div class="z-teach">
          <button class="btn btn-sm" data-act="tcp-center"
                  title="Put the centre at the TCP">Centre at TCP</button>
          <button class="btn btn-sm" data-act="corner-a"
                  title="Jog the TCP to one corner and press">Corner A at TCP</button>
          <button class="btn btn-sm" data-act="corner-b" ${cornerA ? '' : 'disabled'}
                  title="Jog the TCP to the opposite corner and press">Corner B at TCP</button>
        </div>`;
    } else if (draft.shape === 'cylinder') {
      geometry = `
        <h4>Centre of the bottom, mm</h4>${vec('base', ['X', 'Y', 'Z'])}
        ${one('radius', 'Radius, mm', 'min="1"')}
        ${one('height', 'Height, mm', 'min="1"')}
        <div class="z-teach">
          <button class="btn btn-sm" data-act="tcp-base"
                  title="Put the axis at the TCP">Axis at TCP</button>
          <button class="btn btn-sm" data-act="tcp-radius"
                  title="Touch the surface with the TCP and press">Surface at TCP</button>
        </div>`;
    } else {
      geometry = `
        <h4>A point on the plane, mm</h4>${vec('point', ['X', 'Y', 'Z'])}
        <h4>Normal (points to the side the arm may be on)</h4>
        ${vec('normal', ['X', 'Y', 'Z'])}
        <div class="z-teach">
          <button class="btn btn-sm" data-act="tcp-point"
                  title="Move the plane to pass through the TCP">Through TCP</button>
          <button class="btn btn-sm" data-act="flip">Flip side</button>
        </div>`;
    }
    el.innerHTML = `
      <h3>${draftIsNew ? 'New zone' : `Edit ${esc(draft.name)}`}</h3>
      <label class="z-one wide">Name
        <input type="text" data-k="name" value="${esc(draft.name)}"
               ${draftIsNew ? '' : 'disabled'} maxlength="64"
               placeholder="table" spellcheck="false"></label>
      ${geometry}
      <h4>What it means</h4>
      <div class="z-vec">
        ${draft.shape === 'plane' ? '' : `<label>Rule
          <select data-k="kind">
            <option value="keep_out" ${draft.kind === 'keep_out' ? 'selected' : ''}>keep out</option>
            <option value="keep_in" ${draft.kind === 'keep_in' ? 'selected' : ''}>stay inside</option>
          </select></label>`}
        <label>Applies to
          <select data-k="scope">
            <option value="arm" ${draft.scope === 'arm' ? 'selected' : ''}>whole arm and tool</option>
            <option value="tool" ${draft.scope === 'tool' ? 'selected' : ''}>tool only</option>
          </select></label>
      </div>
      ${one('margin_mm', 'Extra margin for this zone, mm', 'min="0"')}
      <details class="z-details"><summary>Links to leave out of this zone</summary>
        <div class="z-links">${links.map((l) => `<label>
          <input type="checkbox" data-link="${l}"
                 ${(draft.ignore_links || []).includes(l) ? 'checked' : ''}> ${l}
        </label>`).join('')}</div>
        <p class="z-note">Use this when a link sits beside the shape by design,
          for example the shoulder above a pedestal.</p>
      </details>
      <label class="z-one wide">Note
        <input type="text" data-k="note" value="${esc(draft.note || '')}"
               maxlength="500" placeholder="what this is in the cell"></label>
      <div class="z-actions">
        <button class="btn btn-primary btn-sm" data-act="save"
                ${canEdit() ? '' : 'disabled'}>Save</button>
        <button class="btn btn-sm" data-act="cancel">Cancel</button>
        <span class="spacer"></span>
        ${draftIsNew ? '' : `<button class="btn btn-danger btn-sm" data-act="delete"
                ${canEdit() ? '' : 'disabled'}>Delete</button>`}
      </div>`;
  }

  function startDraft(zone, isNew) {
    draft = JSON.parse(JSON.stringify(zone));
    draft.margin_mm = draft.margin_mm || 0;
    draft.ignore_links = draft.ignore_links || [];
    draft.enabled = draft.enabled !== false;
    draftIsNew = isNew;
    selected = isNew ? null : zone.name;
    cornerA = null;
    renderEditor();
    renderList();
    paint();
  }

  function endDraft() {
    draft = null; cornerA = null; selected = null;
    renderEditor();
    renderList();
    paint();
  }

  function freshName(base) {
    const taken = new Set((doc ? doc.zones : []).map((z) => z.name));
    if (!taken.has(base)) return base;
    for (let i = 2; i < 99; i++) if (!taken.has(`${base}${i}`)) return `${base}${i}`;
    return `${base}-new`;
  }

  function liveTcp() {
    const t = tcp();
    if (!t) toast((tcpWhy && tcpWhy()) || 'No live TCP position yet.', 'warn');
    return t;
  }

  /* ------------------------------------------------------------- saving */

  async function askReason(title, text) {
    const reason = await dialog({
      title,
      body: `<p>${esc(text)}</p><p class="dlg-quote">The reason is written `
        + 'to the audit trail with the old and new shapes.</p>',
      confirmLabel: 'Continue',
      input: { placeholder: 'why (required)' },
    });
    if (reason === false) return null;
    if (String(reason).trim().length < 3) {
      toast('A reason of at least three characters is required.', 'warn');
      return null;
    }
    return String(reason).trim();
  }

  async function save() {
    const z = cleanDraft();
    const name = String(z.name || '').trim();
    if (!name) { toast('Give the zone a name.', 'warn'); return; }
    const body = { ...z };
    delete body.name; delete body.updated_at;
    if (!draftIsNew) {
      const reason = await askReason(`Change zone "${name}"`,
        'Changing a zone can remove protection.');
      if (!reason) return;
      body.overwrite = true;
      body.reason = reason;
    }
    try {
      await api.put(`/api/v1/zones/${encodeURIComponent(name)}`, body);
      log(`zone ${name} saved`);
      toast(`Zone "${name}" saved. The gateway enforces it from now on.`);
      draft = null; cornerA = null; selected = name;
      renderEditor();
      await load();
    } catch (e) {
      toast(`Zone not saved: ${e.message}`, 'err');
    }
  }

  async function remove() {
    const name = draft.name;
    const reason = await askReason(`Delete zone "${name}"`,
      'Deleting a zone removes its protection.');
    if (!reason) return;
    try {
      await api.request('DELETE',
        `/api/v1/zones/${encodeURIComponent(name)}?confirm=true`
        + `&reason=${encodeURIComponent(reason)}`);
      log(`zone ${name} deleted`);
      endDraft();
      await load();
    } catch (e) {
      toast(`Zone not deleted: ${e.message}`, 'err');
    }
  }

  async function toggle(name, on, box) {
    const z = doc.zones.find((x) => x.name === name);
    if (!z) return;
    const reason = on ? 'enabled from the console'
      : await askReason(`Switch off zone "${name}"`,
        'While it is off the arm may be moved into it.');
    if (!reason) { box.checked = !on; return; }
    const body = { ...z, enabled: on, overwrite: true, reason };
    delete body.name; delete body.updated_at;
    try {
      await api.put(`/api/v1/zones/${encodeURIComponent(name)}`, body);
      log(`zone ${name} ${on ? 'enabled' : 'disabled'}`);
      await load();
    } catch (e) {
      box.checked = !on;
      toast(`Zone not changed: ${e.message}`, 'err');
    }
  }

  /* -------------------------------------------------------------- events */

  drawer.addEventListener('input', (e) => {
    const t = e.target;
    if (!draft) return;
    if (t.dataset.link) {
      const set = new Set(draft.ignore_links || []);
      t.checked ? set.add(t.dataset.link) : set.delete(t.dataset.link);
      draft.ignore_links = [...set];
    } else if (t.dataset.k) {
      const k = t.dataset.k;
      if (t.dataset.i !== undefined) draft[k][Number(t.dataset.i)] = t.value;
      else draft[k] = t.value;
    } else return;
    paint();
  });

  drawer.addEventListener('change', (e) => {
    const t = e.target;
    if (t.dataset.act === 'toggle') {
      toggle(t.closest('[data-name]').dataset.name, t.checked, t);
    }
  });

  drawer.addEventListener('click', (e) => {
    const b = e.target.closest('[data-act]');
    if (!b || b.tagName === 'INPUT') return;
    const act = b.dataset.act;
    if (act === 'close') { setOpen(false); return; }
    if (act === 'body') {
      showBody = !showBody;
      b.setAttribute('aria-pressed', String(showBody));
      paint();
      return;
    }
    if (act === 'add') {
      const preset = PRESETS[b.dataset.preset];
      const t = tcp() || [600, 0, 600];
      startDraft({ name: freshName(b.dataset.preset), enabled: true,
                   note: '', ...preset.make(t) }, true);
      return;
    }
    if (act === 'edit') {
      const z = doc.zones.find((x) => x.name === b.closest('[data-name]').dataset.name);
      if (z) startDraft(z, false);
      return;
    }
    if (!draft) return;
    if (act === 'cancel') { endDraft(); return; }
    if (act === 'save') { save(); return; }
    if (act === 'delete') { remove(); return; }
    if (act === 'flip') {
      draft.normal = draft.normal.map((v) => -num(v));
    } else {
      const t = liveTcp();
      if (!t) return;
      const p = [round(t[0]), round(t[1]), round(t[2])];
      if (act === 'tcp-center') draft.center = p;
      else if (act === 'tcp-base') draft.base = [p[0], p[1], num(draft.base[2])];
      else if (act === 'tcp-point') draft.point = p;
      else if (act === 'tcp-radius') {
        draft.radius = Math.max(1, round(Math.hypot(
          p[0] - num(draft.base[0]), p[1] - num(draft.base[1]))));
      } else if (act === 'corner-a') {
        cornerA = p;
        toast('Corner A taken. Jog the TCP to the opposite corner, then press Corner B.');
      } else if (act === 'corner-b' && cornerA) {
        draft.center = [0, 1, 2].map((i) => (cornerA[i] + p[i]) / 2);
        draft.size = [0, 1, 2].map((i) => Math.max(1, Math.abs(cornerA[i] - p[i])));
        draft.yaw_deg = 0;
        cornerA = null;
      }
    }
    renderEditor();
    paint();
  });

  function setOpen(open) {
    drawer.hidden = !open;
    button.setAttribute('aria-pressed', String(open));
    if (open) load();
    else if (draft) endDraft();
  }
  button.addEventListener('click', () => setOpen(drawer.hidden));

  load();
  return { reload: load, open: () => setOpen(true) };
}
