// The End effectors page: one record per tool on the flange, and one step
// that mounts it (/api/v1/cell/end-effectors).
//
// A tool used to be set up in five places: tool point, payload, gripper
// signals, the zone check's tool radius and the force sensor. Here it is
// one record, and "Mount this tool" writes all of it to the controller in
// one confirmed step.
//
// The rules of the Setup page hold here too:
//
//   1. NOTHING ON THIS PAGE MOVES THE ARM. Mounting writes numbers to the
//      controller; it does not move, and it switches no signal.
//
//   2. SAVING IS NOT MOUNTING. "Save" stores the record on the gateway.
//      "Mount this tool" is the separate, confirmed step with a reason, and
//      its dialog lists what will be written, as the gateway reports it.
//
//   3. A NUMBER FROM THE LIBRARY SAYS WHERE IT CAME FROM. A value the data
//      sheet does not give is left empty for a person to fill in; this page
//      never invents one.

import { lastRead } from './readings.js';
import { dialog, esc, skeleton } from './ui.js';

const fmt = (v, d = 1) => (typeof v === 'number' && Number.isFinite(v)
  ? v.toFixed(d) : '—');
const vec = (a, d = 1) => (Array.isArray(a)
  ? a.map((v) => fmt(v, d)).join('  ') : '—');
const when = (ts) => (ts ? new Date(ts * 1000).toLocaleString() : '—');
const KINDS = [['', 'kind of tool'], ['gripper', 'gripper'],
  ['vacuum', 'vacuum gripper'], ['sander', 'sander'], ['spray', 'spray gun'],
  ['force_sensor', 'force sensor'], ['other', 'other']];
const STEP_WORDS = {
  payload: 'Payload',
  tool: 'Tool point',
  force_sensor_payload: 'Force sensor payload',
  force_sensor_reference: 'Force sensor frame',
};

const blankPiece = (type = 'capsule') => (type === 'box'
  ? { type: 'box', center: [0, 0, 50], size: [100, 60, 100], rpy_deg: [0, 0, 0] }
  : { type: 'capsule', a: [0, 0, 0], b: [0, 0, 100], radius: 40 });

export async function endeffectors(root, api, log, toast) {
  let doc = { end_effectors: {}, mounted: null };
  let lib = { entries: [] };
  let cell = { tools: {}, payloads: {} };
  let signals = [];
  let status = null;
  let editing = null;            // name of the record in the form, or null
  let shape = [];                // the pieces in the form
  let actions = [];              // [{action, signal, value}]
  let picked = null;             // the library entry the form started from
  let lastMounted = null;        // to tell the 3D view when it changes

  root.innerHTML = `
    <div class="setup-page ee-page">
    <div class="ee-list">
      <div class="card">
        <h2>End effectors <span class="spacer"></span>
          <button class="btn btn-sm btn-ghost" id="ee-new">New</button></h2>
        <p class="small faint" style="margin-top:0">One record per tool:
          its tool point, weight, shape, signals and force sensor. Mounting
          writes all of it to the robot in one step.</p>
        <div id="ee-rows">${skeleton(3)}</div>
      </div>
    </div>

    <div class="setup-stage">
      <div class="card" id="ee-form">
        <h2 id="ee-form-title">New end effector</h2>
        <div class="field-row" style="margin-top:0">
          <label for="ee-lib">start from a known tool</label>
          <select id="ee-lib" style="flex:1"></select>
        </div>
        <div id="ee-lib-note" class="small"></div>
        <div class="field-row">
          <input type="text" id="ee-name" placeholder="name, e.g. sander" class="mono" style="flex:1" aria-label="Name">
          <select id="ee-kind" aria-label="Kind of tool">${KINDS.map(([v, l]) =>
            `<option value="${v}">${l}</option>`).join('')}</select>
        </div>

        <h3 class="ee-h">Tool point <span class="small faint">where the tool tip is, from the flange, in mm and degrees</span></h3>
        <div class="seg" id="ee-tool-mode" role="group" aria-label="How to give the tool point">
          <button type="button" data-mode="enter" aria-pressed="true">Enter numbers</button>
          <button type="button" data-mode="pick" aria-pressed="false">Use a taught tool</button>
        </div>
        <div id="ee-tool-enter">
          <div class="teach-vec" id="ee-tcp"></div>
          <div class="field-row">
            <label for="ee-tool-slot">tool number on the robot</label>
            <input type="number" id="ee-tool-slot" min="1" max="14" value="1" style="width:64px">
            <span class="small faint">1–14</span>
          </div>
        </div>
        <div id="ee-tool-pick" hidden>
          <div class="field-row"><select id="ee-tool" style="flex:1" aria-label="Taught tool"></select></div>
          <div class="small faint">Tool points are taught by touching a
            pointer on the Setup page.</div>
        </div>

        <h3 class="ee-h">Weight <span class="small faint">everything on the flange: tool, adapter, fingers, hoses</span></h3>
        <div class="field-row">
          <label for="ee-mass">mass, kg</label>
          <input type="number" id="ee-mass" step="any" min="0" style="width:90px">
          <label for="ee-load-slot">payload number on the robot</label>
          <input type="number" id="ee-load-slot" min="0" max="14" value="1" style="width:64px">
          <span class="small faint">0–14</span>
        </div>
        <div class="small faint">Centre of gravity, from the flange centre, in mm:</div>
        <div class="teach-vec" id="ee-cog"></div>

        <h3 class="ee-h">Shape <span class="small faint">for the zone check and the 3D view; from the flange centre, Z pointing out of the flange</span></h3>
        <div id="ee-shape"></div>
        <div class="field-row">
          <button class="btn btn-sm btn-ghost" id="ee-add-capsule">+ capsule</button>
          <button class="btn btn-sm btn-ghost" id="ee-add-box">+ box</button>
          <span class="small faint" id="ee-shape-hint"></span>
        </div>

        <details class="ee-more" id="ee-actions-wrap">
          <summary>Signals and actions <span class="small faint" id="ee-actions-count"></span></summary>
          <p class="small faint">An action is a list of signal writes under
            one name: open, close, on, off. Rows with the same name run in
            order. Signals are named on the I/O page.</p>
          <div id="ee-actions"></div>
          <div class="field-row"><button class="btn btn-sm btn-ghost" id="ee-add-action">+ signal write</button></div>
        </details>

        <details class="ee-more" id="ee-force-wrap">
          <summary>Force sensor <span class="small faint" id="ee-force-state"></span></summary>
          <label class="small"><input type="checkbox" id="ee-force-on">
            this tool sits on a force sensor</label>
          <div id="ee-force-fields" hidden>
            <div class="field-row">
              <label for="ee-fs-mass">mass below the sensor, kg</label>
              <input type="number" id="ee-fs-mass" step="any" min="0" style="width:90px">
              <label for="ee-fs-ref">readings use</label>
              <select id="ee-fs-ref">
                <option value="">leave as it is</option>
                <option value="tool">the tool's axes</option>
                <option value="base">the base's axes</option>
              </select>
            </div>
            <div class="small faint">Its centre of gravity, in the sensor's frame, in mm:</div>
            <div class="teach-vec" id="ee-fs-cog"></div>
            <div class="small faint">Not the arm's payload: only what hangs
              below the sensor. Mounting does not zero the sensor.</div>
          </div>
        </details>

        <div class="field-row">
          <input type="text" id="ee-note" placeholder="note (optional)" style="flex:1" aria-label="Note">
        </div>
        <div class="field-row">
          <input type="text" id="ee-reason" placeholder="reason, e.g. new sander fitted" style="flex:1" aria-label="Reason">
          <button class="btn btn-sm btn-primary" id="ee-save" data-cmd="1">Save</button>
        </div>
        <div id="ee-saved" class="small"></div>
      </div>
    </div>

    <div class="setup-now">
      <div class="card">
        <h2>On the arm now <span class="spacer"></span>
          <button class="btn btn-sm btn-ghost" id="ee-refresh">Refresh</button></h2>
        <div id="ee-now">${skeleton(4)}</div>
      </div>
    </div>
    </div>`;

  const $ = (s) => root.querySelector(s);
  const fail = (e) => {
    const d = e.body && e.body.detail;
    toast((d && d.message) || e.message, 'err');
  };
  const vecInputs = (el, labels, values) => {
    el.innerHTML = labels.map((l, i) => `<label class="small dim">${l}
      <input type="number" step="any" data-i="${i}" value="${
        values && values[i] !== null && values[i] !== undefined
          ? esc(values[i]) : ''}"></label>`).join('');
  };
  /** Numbers of a row of inputs; null when any is empty or not a number. */
  const readVec = (el) => {
    const out = [...el.querySelectorAll('input')].map((i) => (
      i.value.trim() === '' ? NaN : Number(i.value)));
    return out.every(Number.isFinite) ? out : null;
  };
  const numOrNull = (el) => (el.value.trim() === '' || !Number.isFinite(
    Number(el.value)) ? null : Number(el.value));

  let toolMode = 'enter';
  const setToolMode = (mode) => {
    toolMode = mode;
    for (const b of $('#ee-tool-mode').querySelectorAll('button')) {
      b.setAttribute('aria-pressed', String(b.dataset.mode === mode));
    }
    $('#ee-tool-enter').hidden = mode !== 'enter';
    $('#ee-tool-pick').hidden = mode !== 'pick';
  };
  for (const b of $('#ee-tool-mode').querySelectorAll('button')) {
    b.onclick = () => setToolMode(b.dataset.mode);
  }

  // -------------------------------------------------------------- shape
  const PIECE_FIELDS = {
    capsule: [['a', 'from', ['X', 'Y', 'Z']], ['b', 'to', ['X', 'Y', 'Z']]],
    box: [['center', 'centre', ['X', 'Y', 'Z']],
      ['size', 'size', ['X', 'Y', 'Z']],
      ['rpy_deg', 'turned', ['RX', 'RY', 'RZ']]],
  };
  const renderShape = () => {
    $('#ee-shape').innerHTML = shape.map((p, i) => `
      <div class="ee-piece" data-i="${i}">
        <b class="small">${i + 1} · ${p.type === 'box' ? 'box' : 'capsule'}</b>
        ${PIECE_FIELDS[p.type].map(([key, word, axes]) => `
          <span class="ee-piece-group"><span class="small dim">${word}</span>
          ${axes.map((ax, k) => `<input type="number" step="any"
            data-key="${key}" data-k="${k}" value="${esc(p[key][k])}"
            aria-label="piece ${i + 1} ${word} ${ax}" title="${ax}">`).join('')}
          </span>`).join('')}
        ${p.type === 'capsule' ? `<span class="ee-piece-group">
          <span class="small dim">radius</span>
          <input type="number" step="any" min="0" data-key="radius"
            value="${esc(p.radius)}" aria-label="piece ${i + 1} radius"></span>` : ''}
        <button class="btn btn-sm btn-ghost" data-act="drop"
          aria-label="remove piece ${i + 1}">remove</button>
      </div>`).join('');
    $('#ee-shape-hint').textContent = shape.length
      ? `${shape.length} of 8 pieces`
      : 'no shape: the zone check uses one capsule from the flange to the tool point';
    for (const row of $('#ee-shape').querySelectorAll('.ee-piece')) {
      const p = shape[Number(row.dataset.i)];
      for (const inp of row.querySelectorAll('input')) {
        inp.oninput = () => {
          const v = Number(inp.value);
          if (inp.dataset.key === 'radius') p.radius = v;
          else p[inp.dataset.key][Number(inp.dataset.k)] = v;
        };
      }
      row.querySelector('[data-act="drop"]').onclick = () => {
        shape.splice(Number(row.dataset.i), 1); renderShape();
      };
    }
  };
  const addPiece = (type) => {
    if (shape.length >= 8) { toast('a shape has at most 8 pieces', 'warn'); return; }
    shape.push(blankPiece(type)); renderShape();
  };
  $('#ee-add-capsule').onclick = () => addPiece('capsule');
  $('#ee-add-box').onclick = () => addPiece('box');

  // ------------------------------------------------------------ actions
  const writable = () => signals.filter((s) => s.writable);
  const renderActions = () => {
    const names = writable();
    $('#ee-actions').innerHTML = actions.map((a, i) => `
      <div class="field-row ee-action" data-i="${i}">
        <input type="text" class="mono" data-key="action" value="${esc(a.action)}"
          placeholder="open" style="width:110px" aria-label="action ${i + 1} name">
        <select data-key="signal" style="flex:1" aria-label="action ${i + 1} signal">
          ${a.signal && !names.some((s) => s.name === a.signal)
            ? `<option value="${esc(a.signal)}" selected>${esc(a.signal)} (not in the map)</option>` : ''}
          ${names.map((s) => `<option value="${esc(s.name)}"${
            s.name === a.signal ? ' selected' : ''}>${esc(s.name)}</option>`).join('')}
        </select>
        <input type="number" step="any" data-key="value" value="${esc(a.value)}"
          style="width:80px" aria-label="action ${i + 1} value">
        <button class="btn btn-sm btn-ghost" data-act="drop"
          aria-label="remove signal write ${i + 1}">remove</button>
      </div>`).join('')
      || (names.length ? '' : `<p class="small dim">No writable signal is
        named yet. Name the tool's outputs on the I/O page first.</p>`);
    $('#ee-actions-count').textContent = actions.length
      ? `· ${new Set(actions.map((a) => a.action)).size} set` : '';
    for (const row of $('#ee-actions').querySelectorAll('.ee-action')) {
      const a = actions[Number(row.dataset.i)];
      for (const el of row.querySelectorAll('[data-key]')) {
        el.oninput = () => {
          a[el.dataset.key] = el.dataset.key === 'value'
            ? Number(el.value) : el.value.trim();
        };
      }
      row.querySelector('[data-act="drop"]').onclick = () => {
        actions.splice(Number(row.dataset.i), 1); renderActions();
      };
    }
  };
  $('#ee-add-action').onclick = () => {
    const names = writable();
    if (!names.length) {
      toast('name a writable signal on the I/O page first', 'warn'); return;
    }
    actions.push({ action: '', signal: names[0].name, value: 1 });
    renderActions();
  };

  $('#ee-force-on').onchange = () => {
    $('#ee-force-fields').hidden = !$('#ee-force-on').checked;
  };

  // --------------------------------------------------------------- form
  /** Put a record (or nothing) into the form. */
  const fill = (name, e) => {
    editing = name;
    picked = null;
    $('#ee-lib').value = '';
    $('#ee-lib-note').innerHTML = '';
    $('#ee-saved').innerHTML = '';
    $('#ee-form-title').textContent = name
      ? `Edit “${name}”` : 'New end effector';
    $('#ee-name').value = name || '';
    $('#ee-name').disabled = !!name;
    $('#ee-kind').value = (e && e.kind) || '';
    const tp = e && e.tool_point;
    const taught = tp && tp.method && tp.method !== 'entered';
    setToolMode(taught ? 'pick' : 'enter');
    renderPickers(tp ? tp.name : '');
    vecInputs($('#ee-tcp'), ['X', 'Y', 'Z', 'RX', 'RY', 'RZ'],
      tp ? tp.offset : [null, null, null, 0, 0, 0]);
    $('#ee-tool-slot').value = tp && tp.slot !== null && tp.slot !== undefined
      ? tp.slot : freeSlot('tools', 1);
    const ld = e && e.load;
    $('#ee-mass').value = ld ? ld.mass_kg : '';
    vecInputs($('#ee-cog'), ['X', 'Y', 'Z'], ld ? ld.cog_mm : null);
    $('#ee-load-slot').value = ld && ld.slot !== null && ld.slot !== undefined
      ? ld.slot : freeSlot('payloads', 1);
    shape = e && e.shape ? JSON.parse(JSON.stringify(e.shape)) : [];
    for (const p of shape) if (p.type === 'box' && !p.rpy_deg) p.rpy_deg = [0, 0, 0];
    renderShape();
    actions = [];
    for (const [action, writes] of Object.entries((e && e.actions) || {})) {
      for (const w of writes) actions.push({ action, signal: w.signal, value: w.value });
    }
    renderActions();
    $('#ee-actions-wrap').open = actions.length > 0;
    const fs = e && e.force_sensor;
    $('#ee-force-on').checked = !!fs;
    $('#ee-force-fields').hidden = !fs;
    $('#ee-force-wrap').open = !!fs;
    $('#ee-force-state').textContent = fs ? '· set' : '';
    $('#ee-fs-mass').value = fs && fs.payload_kg !== undefined ? fs.payload_kg : '';
    vecInputs($('#ee-fs-cog'), ['X', 'Y', 'Z'], fs ? fs.payload_cog_mm : null);
    $('#ee-fs-ref').value = (fs && fs.reference) || '';
    $('#ee-note').value = (e && e.note) || '';
    $('#ee-reason').value = '';
  };

  const freeSlot = (section, lowest) => {
    const used = new Set(Object.values(cell[section] || {})
      .map((e) => e.slot).filter((s) => s !== null && s !== undefined));
    for (let n = lowest; n <= 14; n += 1) if (!used.has(n)) return n;
    return lowest;
  };

  const renderPickers = (tool) => {
    const names = Object.keys(cell.tools || {});
    $('#ee-tool').innerHTML = names.length
      ? names.map((n) => `<option value="${esc(n)}"${n === tool ? ' selected' : ''}>${
        esc(n)} · tool ${esc(cell.tools[n].slot ?? '—')} · ${esc(vec(cell.tools[n].offset))}</option>`).join('')
      : '<option value="">no tool point is saved yet</option>';
  };

  /** A library entry into the form: its numbers, and where each is from. */
  const pickLibrary = (id) => {
    const e = lib.entries.find((x) => x.id === id);
    picked = e || null;
    if (!e) { $('#ee-lib-note').innerHTML = ''; return; }
    if (!editing && !$('#ee-name').value) {
      $('#ee-name').value = e.id.replace(/-/g, '_');
    }
    $('#ee-kind').value = e.kind;
    setToolMode('enter');
    const tcp = e.tcp_mm.value;
    vecInputs($('#ee-tcp'), ['X', 'Y', 'Z', 'RX', 'RY', 'RZ'],
      tcp ? [...tcp, 0, 0, 0] : [null, null, null, 0, 0, 0]);
    $('#ee-mass').value = e.mass_kg.value;
    vecInputs($('#ee-cog'), ['X', 'Y', 'Z'], e.cog_mm.value);
    shape = JSON.parse(JSON.stringify(e.shape.value || []));
    renderShape();
    const src = (key) => (e.sources[key] ? e.sources[key].title : null);
    const line = (label, field, text) => `<li>${esc(label)}: ${
      field.value === null || field.value === undefined
        ? '<b>not in the data sheet. Fill it in.</b>'
        : `${esc(text)} <span class="faint">· ${esc(src(field.source) || 'no source')}</span>`}${
      field.note ? ` <span class="faint">(${esc(field.note)})</span>` : ''}</li>`;
    $('#ee-lib-note').innerHTML = `
      <div class="banner" style="margin:6px 0 0"><span class="small">
        <b>${esc(e.vendor)} ${esc(e.name)}</b>, from its data sheet:
        <ul class="ee-src">
          ${line('Mass', e.mass_kg, `${e.mass_kg.value} kg (${e.mass_kg.includes})`)}
          ${line('Centre of gravity', e.cog_mm, vec(e.cog_mm.value))}
          ${line('Tool point', e.tcp_mm, vec(e.tcp_mm.value))}
          <li>Shape: ${e.shape.value.length ? 'a capsule around its outer dimensions' : 'none'}
            <span class="faint">(${esc(e.shape.note)})</span></li>
          <li>Driven by: ${esc(e.drive.value)}</li>
          ${e.notes.map((n) => `<li class="faint">${esc(n)}</li>`).join('')}
        </ul>
        <span class="faint">These numbers were ${esc(e.how_read)}. Add the
          weight of the adapter, fingers and hoses, and check them against
          your own data sheet before the first mount.</span>
      </span></div>`;
  };
  $('#ee-lib').onchange = () => pickLibrary($('#ee-lib').value);

  const body = () => {
    const out = {
      kind: $('#ee-kind').value,
      note: $('#ee-note').value.trim(),
      reason: $('#ee-reason').value.trim(),
      shape,
    };
    if (picked) out.library = picked.id;
    if (toolMode === 'pick') {
      out.tool = $('#ee-tool').value;
      if (!out.tool) throw new Error('no taught tool to use: enter the tool point as numbers');
    } else {
      out.tcp = readVec($('#ee-tcp'));
      if (!out.tcp) throw new Error('fill in the tool point: six numbers');
      out.tool_slot = numOrNull($('#ee-tool-slot'));
    }
    out.mass_kg = numOrNull($('#ee-mass'));
    if (out.mass_kg === null) throw new Error('fill in the mass');
    out.cog_mm = readVec($('#ee-cog'));
    if (!out.cog_mm) throw new Error('fill in the centre of gravity: three numbers');
    out.payload_slot = numOrNull($('#ee-load-slot'));
    const grouped = {};
    for (const a of actions) {
      if (!a.action) throw new Error('give every signal write an action name, such as open');
      (grouped[a.action] = grouped[a.action] || []).push(
        { signal: a.signal, value: Number(a.value) });
    }
    out.actions = grouped;
    out.signals = [...new Set(actions.map((a) => a.signal))];
    if ($('#ee-force-on').checked) {
      const fs = {};
      const m = numOrNull($('#ee-fs-mass'));
      if (m !== null) {
        fs.payload_kg = m;
        fs.payload_cog_mm = readVec($('#ee-fs-cog'));
      }
      if ($('#ee-fs-ref').value) fs.reference = $('#ee-fs-ref').value;
      if (!Object.keys(fs).length) {
        throw new Error('give the mass below the force sensor, or the frame its readings use');
      }
      out.force_sensor = fs;
    } else {
      out.no_force_sensor = true;
    }
    return out;
  };

  $('#ee-save').onclick = async () => {
    const name = $('#ee-name').value.trim();
    if (!name) { toast('give the end effector a name', 'warn'); return; }
    let b;
    try { b = body(); } catch (e) { toast(e.message, 'warn'); return; }
    if (b.reason.length < 3) { toast('a reason is required', 'warn'); return; }
    const path = `/api/v1/cell/end-effectors/${encodeURIComponent(name)}`;
    let saved;
    try {
      saved = await api.put(path, { ...b, overwrite: !!editing });
    } catch (e) {
      if (e.status !== 409 || editing) { fail(e); return; }
      const ok = await dialog({
        title: `Replace “${name}”?`,
        body: `<p>An end effector named <b>${esc(name)}</b> is already
          saved. Replacing it does not change the robot until it is mounted
          again.</p>`,
        confirmLabel: 'Replace',
      });
      if (!ok) return;
      try { saved = await api.put(path, { ...b, overwrite: true }); }
      catch (e2) { fail(e2); return; }
    }
    log(`end effector ${name} saved`, 'ok');
    window.dispatchEvent(new Event('fws:tool-changed'));
    toast(`${name} saved. Mount it to write it to the robot.`, 'ok');
    await refresh();
    fill(name, doc.end_effectors[name] || saved);
    const warn = [...(saved.load ? saved.load.warnings : []), ...saved.shape_notes];
    $('#ee-saved').innerHTML = warn.map((w) =>
      `<div class="dim">${esc(w)}</div>`).join('');
  };

  // -------------------------------------------------------------- mount
  const mount = async (name, e) => {
    const reason = await dialog({
      title: `Mount “${name}”?`,
      body: `<p>This writes to the controller, in this order:</p>
        <ol class="small ee-plan">${e.mount_plan.map((s) => `<li>
          <b>${esc(STEP_WORDS[s.step] || s.step)}</b>${
            s.slot !== undefined && s.slot !== null ? ` number ${esc(s.slot)}` : ''}:
          <span class="mono">${esc(
            s.step === 'tool' ? vec(s.offset, 2)
              : s.step === 'force_sensor_reference' ? `${s.frame} axes`
                : `${fmt(s.mass_kg, 3)} kg${s.cog_mm ? ` at ${vec(s.cog_mm)}` : ''}`)}</span>
          <span class="dim">${esc(s.what)}</span></li>`).join('')}</ol>
        <p class="small dim">Every later move uses these values. The arm
          does not move, no signal is switched and a force sensor is not
          zeroed. Refused while a program runs. Mounting has been run on the
          simulator only so far: on a real arm, compare the pendant's tool
          and payload afterwards. Give the reason for the record.</p>`,
      input: { placeholder: 'reason, e.g. gripper fitted' },
      confirmLabel: 'Mount this tool', danger: true,
    });
    if (reason === false) return;
    if (String(reason).length < 3) { toast('a reason is required', 'warn'); return; }
    try {
      const out = await api.post(
        `/api/v1/cell/end-effectors/${encodeURIComponent(name)}/mount`,
        { confirm: true, reason });
      log(`${name} mounted: ${out.done.map((d) => d.step).join(', ')}`, 'ok');
      for (const w of out.warnings) log(`${name}: ${w}`, 'warn');
      toast(out.warnings.length
        ? `${name} mounted. ${out.warnings[0]}` : `${name} mounted`,
      out.warnings.length ? 'warn' : 'ok');
    } catch (err) {
      const d = err.body && err.body.detail;
      log(`mounting ${name} failed: ${(d && d.message) || err.message}`, 'err');
      fail(err);
    }
    refresh();
  };

  const runAction = async (name, action, writes, needsReason) => {
    const ok = await dialog({
      title: `${action} on “${name}”?`,
      body: `<p>This switches <span class="mono">${esc(writes.map((w) =>
        `${w.signal} = ${w.value}`).join(', '))}</span>.</p>
        <p class="small dim">A gripper closes on whatever is in it, and a
          tool starts where it is. Check the tool is clear.</p>${
          needsReason ? `<p class="small">The signal map marks one of these
            as a hazard output, so a reason is needed for the record.</p>` : ''}`,
      ...(needsReason ? { input: { placeholder: 'reason' } } : {}),
      confirmLabel: action, danger: true,
    });
    if (ok === false || ok === null || ok === undefined) return;
    if (needsReason && String(ok).trim().length < 3) {
      toast('a reason is required', 'warn'); return;
    }
    try {
      await api.post(`/api/v1/cell/end-effectors/${encodeURIComponent(name)}`
        + `/actions/${encodeURIComponent(action)}`,
      needsReason ? { confirm: true, reason: String(ok).trim() } : { confirm: true });
      toast(`${name}: ${action} sent`, 'ok');
    } catch (e) { fail(e); }
  };

  // ------------------------------------------------------------ the list
  const renderRows = () => {
    const entries = Object.entries(doc.end_effectors || {});
    $('#ee-rows').innerHTML = entries.length ? entries.map(([name, e]) => `
      <div class="ee-row${name === editing ? ' is-open' : ''}" data-name="${esc(name)}">
        <div class="ee-row-head">
          <b class="mono">${esc(name)}</b>
          ${e.mounted ? '<span class="tag ok">mounted</span>' : ''}
          ${e.can_mount ? '' : '<span class="tag warn">cannot be mounted yet</span>'}
        </div>
        <div class="small dim">
          ${e.tool_point ? `tool ${esc(e.tool_point.slot ?? '—')} · <span class="mono">${esc(vec(e.tool_point.offset))}</span>` : 'no tool point'}<br>
          ${e.load ? `${esc(fmt(e.load.mass_kg, 3))} kg · payload ${esc(e.load.slot ?? '—')}` : 'no payload'}
          · ${e.shape && e.shape.length ? `${e.shape.length} shape piece${e.shape.length === 1 ? '' : 's'}` : 'no shape'}
          ${e.force_sensor ? '· force sensor' : ''}
          ${e.library ? `<br><span class="faint">from ${esc(e.library.vendor)} ${esc(e.library.name)}</span>` : ''}
        </div>
        ${e.problems.map((p) => `<div class="small" style="color:var(--warn)">${esc(p)}</div>`).join('')}
        ${e.missing_signals.length ? `<div class="small" style="color:var(--warn)">signals missing from the map: ${esc(e.missing_signals.join(', '))}</div>` : ''}
        <div class="field-row">
          <button class="btn btn-sm btn-primary" data-act="mount" data-cmd="1"
            ${e.can_mount ? '' : 'disabled'}>Mount this tool</button>
          <button class="btn btn-sm btn-ghost" data-act="edit">Edit</button>
          <button class="btn btn-sm btn-ghost" data-act="delete" data-cmd="1">Delete</button>
        </div>
        ${e.mounted && Object.keys(e.actions || {}).length ? `<div class="field-row">
          ${Object.keys(e.actions).map((a) => `<button class="btn btn-sm"
            data-act="run" data-action="${esc(a)}" data-cmd="1">${esc(a)}</button>`).join('')}
        </div>` : ''}
      </div>`).join('')
      : `<p class="small dim">No end effector is saved yet. Pick a known
          tool in the form, or fill it in by hand.</p>`;
    for (const row of $('#ee-rows').querySelectorAll('.ee-row')) {
      const name = row.dataset.name;
      const e = doc.end_effectors[name];
      row.querySelector('[data-act="mount"]').onclick = () => mount(name, e);
      row.querySelector('[data-act="edit"]').onclick = () => {
        fill(name, e); renderRows();
      };
      row.querySelector('[data-act="delete"]').onclick = async () => {
        const ok = await dialog({
          title: `Delete “${name}”?`,
          body: `<p>The record is removed from the gateway. Its tool point
            and payload stay in the cell model, and the robot is not
            changed.</p>`,
          confirmLabel: 'Delete', danger: true,
        });
        if (!ok) return;
        try {
          await api.delete(`/api/v1/cell/end-effectors/${encodeURIComponent(name)}`);
          if (editing === name) fill(null, null);
          toast(`${name} deleted`, 'ok');
        } catch (err) { fail(err); }
        refresh();
      };
      for (const b of row.querySelectorAll('[data-act="run"]')) {
        b.onclick = () => runAction(name, b.dataset.action,
          e.actions[b.dataset.action],
          (e.actions_needing_reason || []).includes(b.dataset.action));
      }
    }
  };

  const renderNow = () => {
    const m = doc.mounted;
    const a = status ? status.active : null;
    $('#ee-now').innerHTML = `
      <div class="kv">
        <span class="dim">Mounted</span>
        <span>${m ? `<b class="mono">${esc(m.name)}</b>
            <span class="faint">· ${esc(when(m.at))} · by ${esc(m.by)}</span>`
          : 'nothing recorded'}</span>
        ${m ? `<span class="dim">Why</span><span>${esc(m.reason)}</span>` : ''}
        <span class="dim">Robot's active tool</span>
        <span>${a ? `#${esc(a.tool ?? '—')} <span class="mono small dim">${esc(vec(a.tool_offset))}</span>` : '—'}</span>
        <span class="dim">Robot's payload</span>
        <span>${a && a.payload_kg !== null ? `${esc(fmt(a.payload_kg, 3))} kg
          <span class="mono small dim">${a.payload_cog_mm ? `at ${esc(vec(a.payload_cog_mm))}` : ''}</span>` : '—'}
          ${a && a.payload_not_read ? `<span class="small faint" id="ee-payload-earlier"
            >· ${esc(lastRead(a.payload_not_read, a.payload_age_s))}</span>` : ''}</span>
      </div>
      ${m && a && a.tool !== null && a.tool !== m.tool_slot ? `<div class="banner warn" style="margin:10px 0 0">
        <svg viewBox="0 0 17 17"><use href="#i-fault"/></svg>
        <span class="small">The robot's active tool is number ${esc(a.tool)},
          but ${esc(m.name)} was mounted on number ${esc(m.tool_slot)}.
          Mount the tool that is on the flange.</span></div>` : ''}
      <p class="small faint">“Mounted” is what this gateway last wrote. A
        tool changed on the pendant or by hand does not show here.</p>
      ${m ? '<button class="btn btn-sm btn-ghost" id="ee-unmount" data-cmd="1">Nothing is mounted</button>' : ''}`;
    const un = $('#ee-unmount');
    if (un) {
      un.onclick = async () => {
        const reason = await dialog({
          title: 'Record that nothing is mounted?',
          body: `<p>Nothing is sent to the robot: it keeps the last tool
            point and payload until another tool is mounted. The zone check
            goes back to one plain capsule for the tool.</p>`,
          input: { placeholder: 'reason, e.g. tool taken off for service' },
          confirmLabel: 'Record it',
        });
        if (reason === false) return;
        if (String(reason).length < 3) { toast('a reason is required', 'warn'); return; }
        try {
          await api.post('/api/v1/cell/end-effectors/unmount', { reason });
          toast('recorded: nothing is mounted', 'ok');
        } catch (e) { fail(e); }
        refresh();
      };
    }
  };

  async function refresh() {
    try {
      [doc, cell] = await Promise.all([
        api.get('/api/v1/cell/end-effectors'), api.get('/api/v1/cell')]);
    } catch (e) {
      $('#ee-rows').innerHTML = `<span class="small dim">${esc(e.message)}</span>`;
      return;
    }
    try { status = await api.get('/api/v1/setup/status'); }
    catch { status = null; }
    try { signals = (await api.get('/api/v1/signals')).signals || []; }
    catch { signals = []; }
    const now = doc.mounted ? `${doc.mounted.name}@${doc.mounted.at}` : '';
    if (now !== lastMounted) {
      lastMounted = now;
      window.dispatchEvent(new Event('fws:tool-changed'));
    }
    renderRows();
    renderNow();
    renderPickers($('#ee-tool').value);
    renderActions();
  }

  $('#ee-new').onclick = () => { fill(null, null); renderRows(); };
  $('#ee-refresh').onclick = refresh;
  endeffectors.refresh = refresh;

  try {
    lib = await api.get('/api/v1/cell/end-effectors/library');
  } catch (e) { log(`end effector library: ${e.message}`, 'err'); }
  await refresh();
  fill(null, null);
  // Offered last: picking a tool fills the form, and the form is only
  // ready to be filled from here on.
  const vendors = [...new Set(lib.entries.map((e) => e.vendor))];
  $('#ee-lib').innerHTML = '<option value="">no, I will fill it in</option>'
    + vendors.map((v) => `<optgroup label="${esc(v)}">${lib.entries
      .filter((e) => e.vendor === v).map((e) =>
        `<option value="${esc(e.id)}">${esc(e.name)}</option>`).join('')}</optgroup>`).join('');
}

export const EE_PANELS = { endeffectors };
