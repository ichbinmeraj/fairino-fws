// The Setup panel: tool point, work frame and payload, taught at the cell
// and saved to the gateway's cell model (/api/v1/cell).
//
// Three rules shape everything here:
//
//   1. THIS PANEL NEVER MOVES THE ARM. Teaching means jogging the arm (from
//      Operate or the pendant) and pressing Capture; Capture only asks the
//      gateway where the flange is. The gateway refuses a capture from an
//      arm that is still moving.
//
//   2. THE GATEWAY DOES THE ARITHMETIC. Points go to the gateway, which
//      solves them, says how well they agree, and refuses to save a result
//      built on points that disagree. The numbers shown here are its answer,
//      never something this page computed.
//
//   3. SAVING IS NOT WRITING TO THE ROBOT. "Save" stores an entry in the
//      cell model. "Write to robot" is a separate, confirmed step with a
//      reason, and its result says honestly whether the controller could be
//      read back -- on firmware with no lookup by number it often cannot.
//
// Points in progress are kept in sessionStorage so a reload half-way through
// a calibration does not lose them. Saved data lives on the gateway only.

import { lastRead } from './readings.js';
import { dialog, esc, skeleton } from './ui.js';

const SS_KEY = 'fws-setup-draft';
const fmt = (v, d = 1) => (typeof v === 'number' && Number.isFinite(v)
  ? v.toFixed(d) : '—');
const vec = (a, d = 1) => (Array.isArray(a)
  ? a.map((v) => fmt(v, d)).join('  ') : '—');
const when = (ts) => (ts ? new Date(ts * 1000).toLocaleString() : '—');

const blankDraft = () => ({
  tool: { points: [], z: null, x: null },
  frame: { origin: null, x_point: null, xy_point: null },
  parts: [{ name: '', mass_kg: '', cog: ['0', '0', '0'] }],
});

function loadDraft() {
  try {
    return { ...blankDraft(), ...JSON.parse(sessionStorage.getItem(SS_KEY)) };
  } catch { return blankDraft(); }
}

const SLOT_HINT = {
  tools: 'tool number on the robot, 1–14',
  frames: 'work frame number on the robot, 1–14',
  payloads: 'payload number on the robot, 0–14',
};

/** How an entry stands with the controller, as a tag. */
function controllerTag(entry, key) {
  const c = entry.controller;
  if (!c) return '<span class="tag">not on robot</span>';
  const same = JSON.stringify(c.written) === JSON.stringify(
    key === 'payload' ? { mass_kg: entry.mass_kg, cog_mm: entry.cog_mm }
      : entry[key]);
  if (!same) {
    return '<span class="tag warn" title="changed in the cell model since '
      + 'it was written to the robot">robot has an older value</span>';
  }
  if (c.verified === true) return '<span class="tag ok">on robot, read back</span>';
  if (c.verified === false) return '<span class="tag bad">written, read-back differs</span>';
  return '<span class="tag info" title="this firmware could not be asked '
    + 'what the slot holds">on robot, not readable</span>';
}

export async function setup(root, api, log, toast) {
  const draft = loadDraft();
  const keep = () => sessionStorage.setItem(SS_KEY, JSON.stringify(draft));
  let cell = { tools: {}, frames: {}, payloads: {}, robot: {} };

  root.innerHTML = `
    <div class="setup-page">
    <div class="setup-nav" id="su-steps" role="tablist"
         aria-label="What the arm carries, in the order to set it up">
      <h2>What the arm carries</h2>
      <button role="tab" data-step="payload" aria-selected="true"><i>1</i>
        <span><b>Payload</b><small>what hangs on the flange</small></span></button>
      <button role="tab" data-step="tool" aria-selected="false"><i>2</i>
        <span><b>Tool point</b><small>where the tool tip is</small></span></button>
      <button role="tab" data-step="frame" aria-selected="false"><i>3</i>
        <span><b>Work frame</b><small>table, fixture, part</small></span></button>
      <p class="small faint">Set them up in this order: the tool point
        is measured with the payload on, and a work frame is touched with the
        tool.</p>
    </div>

    <div class="setup-stage">
      <div class="card" data-step="payload">
        <h2>1 · Payload <span class="spacer"></span>
          <span class="small faint">what hangs on the flange</span></h2>
        <div class="field-row" style="margin-top:0">
          <input type="text" id="pl-name" placeholder="name, e.g. sander" class="mono" style="flex:1">
          <label for="pl-slot">slot on the robot</label>
          <input type="number" id="pl-slot" value="0" min="0" max="14" style="width:64px" title="${SLOT_HINT.payloads}">
        </div>
        <div class="small faint" id="pl-slot-hint">${SLOT_HINT.payloads}.</div>
        <div class="small faint">List every part bolted to the flange: tool,
          bracket, and the share of hose the wrist carries. Centre of gravity
          is measured from the flange centre, in mm.</div>
        <table style="margin-top:8px"><thead><tr>
          <th>Part</th><th>kg</th><th>X</th><th>Y</th><th>Z</th><th></th>
        </tr></thead><tbody id="pl-rows"></tbody></table>
        <div class="field-row">
          <button class="btn btn-sm btn-ghost" id="pl-add">+ part</button>
          <span class="spacer" style="flex:1"></span>
          <span id="pl-total" class="small"></span>
        </div>
        <div id="pl-warn" class="small"></div>
        <div class="field-row">
          <input type="text" id="pl-reason" placeholder="reason, e.g. new sander fitted" style="flex:1">
          <button class="btn btn-sm btn-primary" id="pl-save" data-cmd="1">Save</button>
        </div>
      </div>

      <div class="card" data-step="tool" hidden>
        <h2>2 · Tool point <span class="spacer"></span>
          <span class="small faint">where the tool tip is</span></h2>
        <div class="field-row" style="margin-top:0">
          <input type="text" id="tl-name" placeholder="name, e.g. sander_disc" class="mono" style="flex:1">
          <label for="tl-slot">slot on the robot</label>
          <input type="number" id="tl-slot" value="1" min="1" max="14" style="width:64px" title="${SLOT_HINT.tools}">
        </div>
        <div class="small faint" id="tl-slot-hint">${SLOT_HINT.tools}.</div>
        <div class="field-row">
          <label>carries</label>
          <select id="tl-payload" style="flex:1"></select>
        </div>
        <div class="seg" id="tl-mode" role="group" aria-label="How to set the tool point">
          <button type="button" data-mode="teach" aria-pressed="true">Teach by touching</button>
          <button type="button" data-mode="enter" aria-pressed="false">Enter numbers</button>
        </div>

        <div id="tl-teach">
          <ol class="small dim setup-steps">
            <li>Fix a sharp pointer firmly in the cell.</li>
            <li>Jog the tool tip onto the pointer and press Capture.</li>
            <li>Tilt the tool a clearly different way (30° or more), touch
              the pointer again, capture. Do this four times or more, tilting
              both sideways and forward/back.</li>
          </ol>
          <div class="field-row">
            <button class="btn btn-sm btn-primary" id="tl-capture">Capture point</button>
            <button class="btn btn-sm btn-ghost" id="tl-clear">Start over</button>
            <span class="small dim" id="tl-count"></span>
          </div>
          <div class="field-row" style="margin-top:0">
            <button class="btn btn-sm btn-ghost" id="tl-pin"
              title="Shows a Capture button on Operate, where the jog controls are">
              Capture while jogging →</button>
          </div>
          <table><thead><tr><th>#</th><th>Flange X Y Z</th><th>Fit mm</th><th></th>
          </tr></thead><tbody id="tl-rows"></tbody></table>
          <div id="tl-fit" class="setup-fit"></div>

          <details class="small" style="margin-top:8px">
            <summary>Tool direction (optional)</summary>
            <p class="dim">Leave the tip on the pointer after the last
              point. Using straight X/Y/Z jog only, back the tool off at
              least 50 mm along the direction it works in (spray axis,
              sanding axis) and capture the Z point. That direction becomes
              tool +Z. For a full orientation, return to the pointer, move
              so the pointer is on the tool's +X side, and capture the X
              point.</p>
            <div class="field-row">
              <button class="btn btn-sm" id="tl-z">Capture Z point</button>
              <button class="btn btn-sm" id="tl-x">Capture X point</button>
              <span class="small dim" id="tl-dir"></span>
            </div>
          </details>
        </div>

        <div id="tl-enter" hidden>
          <div class="small faint" style="margin-top:8px">Tool point from the
            flange centre, mm and degrees.</div>
          <div class="teach-vec" id="tl-vec"></div>
        </div>

        <div class="field-row">
          <input type="text" id="tl-reason" placeholder="reason, e.g. tool changed" style="flex:1">
          <button class="btn btn-sm btn-primary" id="tl-save" data-cmd="1">Save</button>
        </div>
      </div>

      <div class="card" data-step="frame" hidden>
        <h2>3 · Work frame <span class="spacer"></span>
          <span class="small faint">table, fixture, part</span></h2>
        <div class="field-row" style="margin-top:0">
          <input type="text" id="fr-name" placeholder="name, e.g. table" class="mono" style="flex:1">
          <label for="fr-slot">slot on the robot</label>
          <input type="number" id="fr-slot" value="1" min="1" max="14" style="width:64px" title="${SLOT_HINT.frames}">
        </div>
        <div class="small faint" id="fr-slot-hint">${SLOT_HINT.frames}.</div>
        <div class="field-row">
          <label>touching with</label>
          <select id="fr-tool" style="flex:1"></select>
        </div>
        <div class="seg" id="fr-mode" role="group" aria-label="How to set the work frame">
          <button type="button" data-mode="teach" aria-pressed="true">Teach 3 points</button>
          <button type="button" data-mode="enter" aria-pressed="false">Enter numbers</button>
        </div>

        <div id="fr-teach">
          <ol class="small dim setup-steps">
            <li>Touch the corner that will be the origin.</li>
            <li>Touch a point along the edge that will be +X, as far from
              the origin as the part allows.</li>
            <li>Touch any point on the surface on the +Y side. Z then
              points up from a table taught left-to-right, then away.</li>
          </ol>
          <table><tbody id="fr-rows"></tbody></table>
          <div id="fr-fit" class="setup-fit"></div>
          <div class="field-row">
            <button class="btn btn-sm btn-ghost" id="fr-clear">Start over</button>
            <button class="btn btn-sm btn-ghost" id="fr-pin"
              title="Shows a Capture button on Operate, where the jog controls are">
              Capture while jogging →</button>
          </div>
        </div>

        <div id="fr-enter" hidden>
          <div class="small faint" style="margin-top:8px">Frame in the robot
            base frame, mm and degrees.</div>
          <div class="teach-vec" id="fr-vec"></div>
        </div>

        <div class="field-row">
          <input type="text" id="fr-reason" placeholder="reason, e.g. table bolted down" style="flex:1">
          <button class="btn btn-sm btn-primary" id="fr-save" data-cmd="1">Save</button>
        </div>
      </div>
    </div>

    <div class="card setup-now">
      <h2>On the controller now
        <span class="spacer"></span>
        <button class="btn btn-sm btn-ghost" id="su-refresh">Refresh</button></h2>
      <div id="su-status">${skeleton(2)}</div>
    </div>
    </div>

    <div class="card" style="margin-top:14px">
      <h2>Cell model
        <span class="spacer"></span>
        <span class="small faint">one file on the gateway — what the robot
          carries and where things are</span></h2>
      <div id="su-lib">${skeleton(4)}</div>
      <div class="small faint" style="margin-top:10px">
        "Write to robot" sends one entry to its numbered slot on the
        controller. It needs control, a confirmation and a reason, and is
        refused while a program runs. Deleting an entry here never changes
        the controller.</div>
    </div>`;

  const $ = (s) => root.querySelector(s);
  const vecInputs = (el, labels) => {
    el.innerHTML = labels.map((l, i) => `<label class="small dim">${l}
      <input type="number" step="any" value="0" data-i="${i}"></label>`).join('');
  };
  vecInputs($('#tl-vec'), ['X', 'Y', 'Z', 'RX', 'RY', 'RZ']);
  vecInputs($('#fr-vec'), ['X', 'Y', 'Z', 'RX', 'RY', 'RZ']);
  const readVec = (el) => [...el.querySelectorAll('input')]
    .map((i) => Number(i.value));

  const modes = { tl: 'teach', fr: 'teach' };
  for (const key of ['tl', 'fr']) {
    for (const b of $(`#${key}-mode`).querySelectorAll('button')) {
      b.onclick = () => {
        modes[key] = b.dataset.mode;
        for (const o of $(`#${key}-mode`).querySelectorAll('button')) {
          o.setAttribute('aria-pressed', String(o === b));
        }
        $(`#${key}-teach`).hidden = modes[key] !== 'teach';
        $(`#${key}-enter`).hidden = modes[key] !== 'enter';
      };
    }
  }

  const fail = (e) => {
    const d = e.body && e.body.detail;
    toast((d && d.message) || e.message, 'err');
  };

  /** Ask the gateway where the flange is. Null (and a toast) on refusal. */
  const capture = async () => {
    try {
      const r = await api.get('/api/v1/setup/flange');
      return r.flange;
    } catch (e) { fail(e); return null; }
  };

  // ------------------------------------------------------------- status
  const renderStatus = async () => {
    let st;
    try { st = await api.get('/api/v1/setup/status'); }
    catch (e) {
      $('#su-status').innerHTML =
        `<span class="small dim">${esc(e.message)}</span>`;
      return;
    }
    const a = st.active;
    const r = st.robot;
    const can = st.firmware_can;
    const rc = st.rotation_check || {};
    const rcTag = rc.status === 'verified'
      ? '<span class="tag ok">angles verified</span>'
      : rc.status === 'mismatch'
        ? '<span class="tag bad">angle check failed</span>'
        : '<span class="tag">angles not checked</span>';
    const named = (kind, n) => (st.active_names[kind]
      ? ` <span class="mono">${esc(st.active_names[kind])}</span>` : '')
      + (n === null ? '' : ` <span class="faint">(#${esc(n)})</span>`);
    $('#su-status').innerHTML = `
      <div class="kv">
        <span class="dim">Arm</span>
        <span>${esc((r.model || 'unknown model').toUpperCase())}
          ${r.name ? `· ${esc(r.name)}` : ''}
          <span class="faint">· firmware ${esc(r.firmware || 'unknown')}</span>
          ${r.rated_payload_kg ? `<span class="faint">· rated ${esc(r.rated_payload_kg)} kg</span>` : ''}
          ${r.model ? '' : '<button class="btn btn-sm btn-ghost" id="su-model">set model</button>'}</span>
        <span class="dim">Active tool</span>
        <span>${named('tool', a.tool)} <span class="mono small dim">${vec(a.tool_offset)}</span></span>
        <span class="dim">Active frame</span>
        <span>${named('frame', a.frame)} <span class="mono small dim">${vec(a.frame_pose)}</span></span>
        <span class="dim">Active payload</span>
        <span>${a.payload_kg === null ? '—' : `${fmt(a.payload_kg, 3)} kg`}
          <span class="mono small dim">${a.payload_cog_mm ? `at ${vec(a.payload_cog_mm)}` : ''}</span>
          ${a.payload_not_read ? `<span class="small faint" id="su-payload-earlier"
            >· ${esc(lastRead(a.payload_not_read, a.payload_age_s))}</span>` : ''}</span>
        <span class="dim">This firmware</span>
        <span class="small">
          ${can.look_up_tool_by_number ? 'can' : 'cannot'} look up a tool by number ·
          ${can.report_flange_pose ? 'reports' : 'does not report'} the flange pose
          ${rcTag}
          <button class="btn btn-sm btn-ghost" id="su-rot"
            title="A calculation on the controller. Nothing moves.">check angles</button></span>
      </div>
      ${st.drift.map((d) => `<div class="banner warn" style="margin:10px 0 0">
        <svg viewBox="0 0 17 17"><use href="#i-fault"/></svg>
        <span class="small">${esc(d.note)}. Robot: <span class="mono">${
          esc(Array.isArray(d.controller) ? vec(d.controller) : d.controller)}</span>,
          cell model: <span class="mono">${
          esc(Array.isArray(d.cell_model) ? vec(d.cell_model) : d.cell_model)}</span>.</span>
      </div>`).join('')}
      ${rc.status === 'mismatch' ? `<div class="banner warn" style="margin:10px 0 0">
        <svg viewBox="0 0 17 17"><use href="#i-fault"/></svg>
        <span class="small">${esc(rc.note)}</span></div>` : ''}`;

    $('#su-rot').onclick = async () => {
      try {
        const out = await api.post('/api/v1/setup/rotation-check', {});
        log(`angle convention: ${out.status}`,
            out.status === 'verified' ? 'ok' : 'warn');
      } catch (e) { fail(e); }
      renderStatus();
    };
    const setModel = $('#su-model');
    if (setModel) {
      setModel.onclick = async () => {
        const model = await dialog({
          title: 'Which arm is this?',
          body: '<p class="small">The controller did not say. The model '
            + 'sets the payload limit. Type it as fr5, fr20, …</p>',
          input: { placeholder: 'fr20' }, confirmLabel: 'Set',
        });
        if (!model) return;
        try {
          await api.put('/api/v1/cell/robot', {
            model: model.toLowerCase(), reason: 'set from the console' });
        } catch (e) { fail(e); }
        refresh();
      };
    }
  };

  // ------------------------------------------------------------ library
  const writeToRobot = async (section, name, entry) => {
    const what = { tools: 'tool', frames: 'work frame', payloads: 'payload' }[section];
    const values = section === 'payloads'
      ? `${fmt(entry.mass_kg, 3)} kg at ${vec(entry.cog_mm)}`
      : vec(section === 'tools' ? entry.offset : entry.pose, 2);
    const reason = await dialog({
      title: `Write ${what} “${name}” to the robot?`,
      body: `<p>This sends <span class="mono">${esc(values)}</span> to
        ${esc(what)} number <b>${esc(entry.slot)}</b> on the controller.</p>
        <p class="small dim">${section === 'tools'
          ? 'Every later move with this tool number, and every point taught with it, shifts with the new value.'
          : section === 'frames'
            ? 'Every position expressed in this work frame moves with it.'
            : 'The payload feeds collision detection. A wrong value makes the arm stop falsely or hit harder.'}
        Refused while a program runs. Give the reason for the record.</p>`,
      input: { placeholder: 'reason, e.g. commissioning the sander' },
      confirmLabel: 'Write to robot', danger: true,
    });
    if (reason === false) return;
    if (String(reason).length < 3) { toast('a reason is required', 'warn'); return; }
    try {
      const out = await api.post(
        `/api/v1/cell/${section}/${encodeURIComponent(name)}/apply`,
        { confirm: true, reason });
      const c = out.controller;
      log(`${what} ${name} written to slot ${c.slot}: ${c.detail}`,
          c.verified === false ? 'err' : 'ok');
      toast(c.verified === true ? `${name} written and read back`
        : c.verified === false ? `${name}: ${c.detail}`
          : `${name} written. ${c.detail}`,
            c.verified === false ? 'err' : c.verified ? 'ok' : 'warn');
    } catch (e) { fail(e); }
    refresh();
  };

  const table = (section, title, cols, rowOf) => {
    const entries = Object.entries(cell[section] || {});
    return `<h3 class="small dim" style="margin:14px 0 4px">${title}</h3>
      <div class="scroll"><table><thead><tr><th>Name</th><th>Slot</th>${
        cols.map((c) => `<th style="text-align:left">${c}</th>`).join('')
      }<th style="text-align:left">Robot</th><th></th></tr></thead><tbody>${
        entries.map(([name, e]) => `<tr>
          <td class="mono">${esc(name)}</td>
          <td>${e.slot === null || e.slot === undefined ? '—' : esc(e.slot)}</td>
          ${rowOf(e).map((c) => `<td style="text-align:left">${c}</td>`).join('')}
          <td style="text-align:left">${controllerTag(e,
            section === 'tools' ? 'offset' : section === 'frames' ? 'pose' : 'payload')}</td>
          <td style="white-space:nowrap">
            <button class="btn btn-sm" data-apply="${section}:${esc(name)}"
              ${e.slot === null || e.slot === undefined ? 'disabled title="no slot assigned"' : ''}>Write to robot</button>
            <button class="btn btn-sm btn-ghost" data-del="${section}:${esc(name)}">delete</button>
          </td></tr>`).join('')
        || `<tr><td colspan="${cols.length + 4}"><span class="small faint">none yet</span></td></tr>`
      }</tbody></table></div>`;
  };

  const how = (e) => {
    const q = e.quality || {};
    if (e.method === 'entered') return '<span class="tag">entered</span>';
    if (e.method === 'parts') return `<span class="tag info">${(e.parts || []).length} parts</span>`;
    if (e.method === '3-point') return '<span class="tag info">3-point</span>';
    return `<span class="tag ${q.quality === 'good' ? 'ok' : 'warn'}">${
      esc(e.method)} · fit ${fmt(q.worst_mm, 2)} mm</span>`;
  };

  // Which slot numbers this cell model already uses, beside each slot
  // field: "slot" alone said nothing about what one is or which are taken.
  const showUsedSlots = () => {
    for (const [section, sid] of [['payloads', 'pl'], ['tools', 'tl'], ['frames', 'fr']]) {
      const used = Object.entries(cell[section] || {})
        .filter(([, e]) => e.slot !== null && e.slot !== undefined)
        .map(([n, e]) => `${e.slot} (${n})`);
      const el = $(`#${sid}-slot-hint`);
      if (el) el.textContent = `${SLOT_HINT[section]}. ${used.length
        ? `Used in this cell model: ${used.join(', ')}.` : 'None used in this cell model yet.'}`;
    }
  };

  const renderLibrary = () => {
    showUsedSlots();
    $('#su-lib').innerHTML =
      table('payloads', 'Payloads', ['Mass', 'Centre of gravity mm', 'How', 'Changed'],
        (e) => [`${fmt(e.mass_kg, 3)} kg`,
                `<span class="mono small">${vec(e.cog_mm)}</span>`, how(e),
                `<span class="small dim" title="${esc(e.reason)}">${esc(when(e.updated_at))}</span>`])
      + table('tools', 'Tools', ['Tool point from flange, mm · °', 'Carries', 'How', 'Changed'],
        (e) => [`<span class="mono small">${vec(e.offset, 2)}</span>`,
                e.payload ? `<span class="mono small">${esc(e.payload)}</span>` : '—',
                how(e),
                `<span class="small dim" title="${esc(e.reason)}">${esc(when(e.updated_at))}</span>`])
      + table('frames', 'Work frames', ['Pose in base, mm · °', 'Taught with', 'How', 'Changed'],
        (e) => [`<span class="mono small">${vec(e.pose, 2)}</span>`,
                e.taught_with_tool ? `<span class="mono small">${esc(e.taught_with_tool)}</span>` : '—',
                how(e),
                `<span class="small dim" title="${esc(e.reason)}">${esc(when(e.updated_at))}</span>`]);

    for (const b of root.querySelectorAll('[data-apply]')) {
      b.onclick = () => {
        const [section, name] = b.dataset.apply.split(':');
        writeToRobot(section, name, cell[section][name]);
      };
    }
    for (const b of root.querySelectorAll('[data-del]')) {
      b.onclick = async () => {
        const [section, name] = b.dataset.del.split(':');
        const ok = await dialog({
          title: `Delete “${name}” from the cell model?`,
          body: '<p class="small">The controller is not changed: a slot that '
            + 'was written keeps its values.</p>',
          confirmLabel: 'Delete', danger: true,
        });
        if (!ok) return;
        try {
          await api.delete(`/api/v1/cell/${section}/${encodeURIComponent(name)}`);
          log(`deleted ${name} from ${section}`, 'ok');
        } catch (e) { fail(e); }
        refresh();
      };
    }

    const options = (section, none) => `<option value="">${none}</option>`
      + Object.keys(cell[section] || {}).map(
        (n) => `<option value="${esc(n)}">${esc(n)}</option>`).join('');
    const keepValue = (el, html) => {
      const v = el.value; el.innerHTML = html; el.value = v;
      if (el.value !== v) el.value = '';
    };
    keepValue($('#tl-payload'), options('payloads', 'no payload linked'));
    keepValue($('#fr-tool'), options('tools', 'bare flange centre (no tool)'));
  };

  const refresh = async () => {
    try { cell = await api.get('/api/v1/cell'); }
    catch (e) {
      // An older gateway has no setup routes at all. Say that, rather than
      // show three wizards whose every button fails.
      $('#su-lib').innerHTML = `<div class="banner warn"><span class="small">${
        e.status === 404
          ? 'This gateway has no setup routes. Update fairino-fws to a version with /api/v1/cell.'
          : esc(e.message)}</span></div>`;
      log(`could not read the cell model: ${e.message}`, 'err');
      renderStatus();
      return;
    }
    renderLibrary();
    renderStatus();
  };

  /** Save, offering to replace when the name exists. */
  const save = async (section, name, body) => {
    if (!/^[A-Za-z][\w.-]{0,63}$/.test(name)) {
      toast('give it a name: a letter first, then letters, digits, _ . -', 'warn');
      return false;
    }
    if (String(body.reason || '').trim().length < 3) {
      toast('say why in the reason box; it is kept with the entry', 'warn');
      return false;
    }
    const path = `/api/v1/cell/${section}/${encodeURIComponent(name)}`;
    try {
      await api.put(path, body);
    } catch (e) {
      if (e.status !== 409 || !/already exists/.test(e.message)) { fail(e); return false; }
      const ok = await dialog({
        title: `Replace “${name}”?`,
        body: `<p class="dlg-quote">${esc(e.message)}</p>`,
        confirmLabel: 'Replace it', danger: true,
      });
      if (!ok) return false;
      try { await api.put(path, { ...body, overwrite: true }); }
      catch (e2) { fail(e2); return false; }
    }
    log(`saved ${name} to ${section}`, 'ok');
    toast(`${name} saved to the cell model`, 'ok');
    await refresh();
    return true;
  };
  const slotOf = (el) => (el.value === '' ? null : Number(el.value));

  // ------------------------------------------------------------ payload
  const renderParts = () => {
    $('#pl-rows').innerHTML = draft.parts.map((p, i) => `<tr>
      <td><input type="text" value="${esc(p.name)}" data-p="${i}:name" placeholder="part" style="width:100%;min-width:96px"></td>
      <td><input type="number" step="any" min="0" value="${esc(p.mass_kg)}" data-p="${i}:mass_kg" style="width:58px"></td>
      ${[0, 1, 2].map((k) => `<td><input type="number" step="any" value="${esc(p.cog[k])}" data-p="${i}:cog:${k}" style="width:52px"></td>`).join('')}
      <td><button class="btn btn-sm btn-ghost" data-rm="${i}" aria-label="remove part">×</button></td>
    </tr>`).join('');
    for (const inp of $('#pl-rows').querySelectorAll('input')) {
      inp.oninput = () => {
        const [i, key, k] = inp.dataset.p.split(':');
        if (key === 'cog') draft.parts[i].cog[k] = inp.value;
        else draft.parts[i][key] = inp.value;
        keep();
        totalParts();
      };
    }
    for (const b of $('#pl-rows').querySelectorAll('[data-rm]')) {
      b.onclick = () => {
        draft.parts.splice(Number(b.dataset.rm), 1);
        if (!draft.parts.length) draft.parts = blankDraft().parts;
        keep(); renderParts(); totalParts();
      };
    }
  };
  const partsBody = () => draft.parts
    .filter((p) => Number(p.mass_kg) > 0)
    .map((p, i) => ({ name: p.name || `part ${i + 1}`,
                      mass_kg: Number(p.mass_kg),
                      cog_mm: p.cog.map(Number) }));
  let totalSeq = 0;
  const totalParts = async () => {
    const parts = partsBody();
    const seq = ++totalSeq;
    if (!parts.length) { $('#pl-total').textContent = ''; $('#pl-warn').textContent = ''; return; }
    try {
      const t = await api.post('/api/v1/setup/payload/combine', { parts });
      if (seq !== totalSeq) return;
      $('#pl-total').innerHTML = `total <b>${fmt(t.mass_kg, 3)} kg</b>
        at <span class="mono">${vec(t.cog_mm)}</span>`;
      $('#pl-warn').innerHTML = t.warnings.map(
        (w) => `<div class="dim">• ${esc(w)}</div>`).join('');
    } catch (e) {
      if (seq === totalSeq) $('#pl-warn').textContent = e.message;
    }
  };
  $('#pl-add').onclick = () => {
    draft.parts.push(blankDraft().parts[0]); keep(); renderParts();
  };
  $('#pl-save').onclick = async () => {
    const parts = partsBody();
    if (!parts.length) { toast('enter at least one part with a mass', 'warn'); return; }
    if (await save('payloads', $('#pl-name').value.trim(), {
      slot: slotOf($('#pl-slot')), parts, reason: $('#pl-reason').value })) {
      draft.parts = blankDraft().parts; keep(); renderParts(); totalParts();
    }
  };

  // --------------------------------------------------------------- tool
  let toolSeq = 0;
  const toolBody = () => ({
    points: draft.tool.points,
    ...(draft.tool.z ? { z_point: draft.tool.z } : {}),
    ...(draft.tool.z && draft.tool.x ? { x_point: draft.tool.x } : {}),
  });
  const renderTool = async () => {
    const pts = draft.tool.points;
    $('#tl-count').textContent = pts.length < 4
      ? `${pts.length} of at least 4` : `${pts.length} points`;
    $('#tl-dir').textContent = [draft.tool.z ? 'Z captured' : '',
                                draft.tool.x ? 'X captured' : '']
      .filter(Boolean).join(' · ');
    const rows = (fit) => pts.map((p, i) => `<tr><td>${i + 1}</td>
      <td class="mono small">${vec(p.slice(0, 3))}</td>
      <td>${fit ? fmt(fit.residuals_mm[i], 2) : '—'}</td>
      <td><button class="btn btn-sm btn-ghost" data-rmpt="${i}" aria-label="remove point ${i + 1}">×</button></td>
    </tr>`).join('') || '<tr><td colspan="4"><span class="small faint">no points yet</span></td></tr>';
    const bind = () => {
      for (const b of $('#tl-rows').querySelectorAll('[data-rmpt]')) {
        b.onclick = () => {
          pts.splice(Number(b.dataset.rmpt), 1);
          draft.tool.z = null; draft.tool.x = null;
          keep(); renderTool();
        };
      }
    };
    $('#tl-rows').innerHTML = rows(null); bind();
    const box = $('#tl-fit');
    if (pts.length < 4) { box.innerHTML = ''; return; }
    const seq = ++toolSeq;
    let fit;
    try { fit = await api.post('/api/v1/setup/tool/solve', toolBody()); }
    catch (e) {
      if (seq === toolSeq) {
        box.innerHTML = `<div class="banner warn"><span class="small">${esc(
          (e.body && e.body.detail && e.body.detail.message) || e.message)}</span></div>`;
      }
      return;
    }
    if (seq !== toolSeq) return;
    $('#tl-rows').innerHTML = rows(fit); bind();
    const tag = { good: 'ok', fair: 'warn', poor: 'bad' }[fit.quality];
    box.innerHTML = `
      <div class="kv">
        <span class="dim">Tool point</span>
        <span class="mono">${vec(fit.offset.slice(0, 3), 2)} mm
          <span class="tag ${tag}">${esc(fit.quality)}</span></span>
        <span class="dim">Rotation</span>
        <span class="mono">${vec(fit.offset.slice(3), 2)} °
          <span class="faint small">${fit.orientation ? 'taught' : 'same as flange'}</span></span>
        <span class="dim">Points agree within</span>
        <span>${fmt(fit.worst_mm, 2)} mm
          <span class="faint small">· tilt between points ${fmt(fit.min_angle_between_points_deg, 0)}–${fmt(fit.max_angle_between_points_deg, 0)}°</span></span>
      </div>
      ${[...fit.problems, ...fit.advice].map(
        (a) => `<div class="small dim">• ${esc(a)}</div>`).join('')}`;
  };
  $('#tl-capture').onclick = async () => {
    const f = await capture();
    if (!f) return;
    draft.tool.points.push(f);
    draft.tool.z = null; draft.tool.x = null;   // they start from the last point
    keep(); renderTool();
    log(`tool point ${draft.tool.points.length} captured`, 'ok');
  };
  $('#tl-clear').onclick = () => {
    draft.tool = blankDraft().tool; keep(); renderTool();
  };
  for (const [id, key] of [['#tl-z', 'z'], ['#tl-x', 'x']]) {
    $(id).onclick = async () => {
      if (draft.tool.points.length < 4) {
        toast('capture the four touch points first', 'warn'); return;
      }
      if (key === 'x' && !draft.tool.z) {
        toast('capture the Z point first', 'warn'); return;
      }
      const f = await capture();
      if (!f) return;
      draft.tool[key] = f; keep(); renderTool();
    };
  }
  $('#tl-save').onclick = async () => {
    const body = { slot: slotOf($('#tl-slot')),
                   payload: $('#tl-payload').value || null,
                   reason: $('#tl-reason').value };
    if (modes.tl === 'teach') {
      if (draft.tool.points.length < 4) {
        toast('capture at least four points first', 'warn'); return;
      }
      body.teach = toolBody();
    } else {
      body.offset = readVec($('#tl-vec'));
    }
    if (await save('tools', $('#tl-name').value.trim(), body)
        && modes.tl === 'teach') {
      draft.tool = blankDraft().tool; keep(); renderTool();
    }
  };

  // -------------------------------------------------------------- frame
  const FRAME_POINTS = [['origin', 'Origin'], ['x_point', 'Along +X'],
                        ['xy_point', '+Y side']];
  let frameSeq = 0;
  const renderFrame = async () => {
    $('#fr-rows').innerHTML = FRAME_POINTS.map(([key, label]) => `<tr>
      <td>${label}</td>
      <td class="mono small" style="text-align:left">${
        draft.frame[key] ? vec(draft.frame[key].slice(0, 3)) : '<span class="faint">not captured</span>'}</td>
      <td><button class="btn btn-sm ${draft.frame[key] ? '' : 'btn-primary'}" data-fp="${key}">${
        draft.frame[key] ? 'Recapture' : 'Capture'}</button></td></tr>`).join('');
    for (const b of $('#fr-rows').querySelectorAll('[data-fp]')) {
      b.onclick = async () => {
        const f = await capture();
        if (!f) return;
        draft.frame[b.dataset.fp] = f; keep(); renderFrame();
      };
    }
    const box = $('#fr-fit');
    if (!FRAME_POINTS.every(([k]) => draft.frame[k])) { box.innerHTML = ''; return; }
    const seq = ++frameSeq;
    try {
      const fit = await api.post('/api/v1/setup/frame/solve', {
        ...draft.frame, tool: $('#fr-tool').value || null });
      if (seq !== frameSeq) return;
      box.innerHTML = `<div class="kv">
          <span class="dim">Frame</span>
          <span class="mono">${vec(fit.pose, 2)}</span>
          <span class="dim">Point spacing</span>
          <span>${fmt(fit.x_length_mm, 0)} mm and ${fmt(fit.xy_length_mm, 0)} mm
            <span class="faint small">· 1 mm of touch error tilts it ${fmt(fit.deg_per_mm_of_touch_error, 2)}°</span></span>
        </div>
        ${fit.advice.map((a) => `<div class="small dim">• ${esc(a)}</div>`).join('')}`;
    } catch (e) {
      if (seq === frameSeq) {
        box.innerHTML = `<div class="banner warn"><span class="small">${esc(e.message)}</span></div>`;
      }
    }
  };
  $('#fr-tool').onchange = renderFrame;
  $('#fr-clear').onclick = () => {
    draft.frame = blankDraft().frame; keep(); renderFrame();
  };
  $('#fr-save').onclick = async () => {
    const body = { slot: slotOf($('#fr-slot')), reason: $('#fr-reason').value };
    if (modes.fr === 'teach') {
      if (!FRAME_POINTS.every(([k]) => draft.frame[k])) {
        toast('capture all three points first', 'warn'); return;
      }
      body.teach = { ...draft.frame, tool: $('#fr-tool').value || null };
    } else {
      body.pose = readVec($('#fr-vec'));
    }
    if (await save('frames', $('#fr-name').value.trim(), body)
        && modes.fr === 'teach') {
      draft.frame = blankDraft().frame; keep(); renderFrame();
    }
  };

  // -------------------------------------------------------- capture bar
  // Jogging lives on the Operate tab. Rather than a tab switch per point,
  // a pinned wizard puts its next Capture button over whatever tab is open.
  const bar = document.createElement('div');
  bar.className = 'setup-bar';
  bar.hidden = true;
  bar.innerHTML = `<span id="sb-label"></span>
    <button class="btn btn-sm btn-primary" id="sb-capture">Capture</button>
    <button class="btn btn-sm btn-ghost" id="sb-done">Back to Setup</button>`;
  document.body.append(bar);
  let pinned = null;                       // 'tool' | 'frame' | null
  const nextFramePoint = () => FRAME_POINTS.find(([k]) => !draft.frame[k]);
  const renderBar = () => {
    const away = root.hidden;
    if (pinned === 'frame' && !nextFramePoint()) pinned = null;
    bar.hidden = !(pinned && away);
    if (bar.hidden) return;
    bar.querySelector('#sb-label').textContent = pinned === 'tool'
      ? `Tool point ${draft.tool.points.length + 1}: tip on the pointer?`
      : `Work frame, ${nextFramePoint()[1]}: tip on the point?`;
  };
  bar.querySelector('#sb-capture').onclick = async () => {
    const f = await capture();
    if (!f) return;
    if (pinned === 'tool') {
      draft.tool.points.push(f);
      draft.tool.z = null; draft.tool.x = null;
      keep(); renderTool();
      toast(`tool point ${draft.tool.points.length} captured`, 'ok');
    } else {
      const [key, label] = nextFramePoint();
      draft.frame[key] = f; keep(); renderFrame();
      toast(`${label} captured`, 'ok');
    }
    renderBar();
  };
  bar.querySelector('#sb-done').onclick = () => {
    pinned = null; location.hash = 'setup'; renderBar();
  };
  for (const [id, kind] of [['#tl-pin', 'tool'], ['#fr-pin', 'frame']]) {
    $(id).onclick = () => {
      if (kind === 'frame' && !nextFramePoint()) {
        toast('all three points are captured; use Recapture or Start over', 'warn');
        return;
      }
      pinned = kind; location.hash = 'operate';
    };
  }
  window.addEventListener('hashchange', () => setTimeout(renderBar, 0));

  $('#su-refresh').onclick = refresh;

  // One step on screen at a time. The step is kept with the draft, so a
  // capture made on Operate comes back to the step it belongs to.
  const showStep = (step) => {
    for (const b of root.querySelectorAll('#su-steps [data-step]')) {
      b.setAttribute('aria-selected', b.dataset.step === step ? 'true' : 'false');
    }
    for (const c of root.querySelectorAll('.setup-stage > [data-step]')) {
      c.hidden = c.dataset.step !== step;
    }
    draft.step = step; keep();
  };
  for (const b of root.querySelectorAll('#su-steps [data-step]')) {
    b.onclick = () => showStep(b.dataset.step);
  }
  showStep(['payload', 'tool', 'frame'].includes(draft.step) ? draft.step : 'payload');
  setup.refresh = refresh;

  renderParts();
  totalParts();
  await refresh();
  renderTool();
  renderFrame();
}

export const SETUP_PANELS = { setup };
