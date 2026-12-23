// The Templates panel: one checked program per job type, filled in by a form.
//
// Nothing about a template lives in this file. The gateway describes each
// one (GET /api/v1/templates: fields, groups, units, limits, help), builds
// the program, and runs every check; this panel draws the form it is told
// to draw and shows the answer. A template added to the gateway appears here
// without a console change.
//
// Two rules this panel keeps:
//   * It never sends program text. "Send to robot" posts the FORM VALUES to
//     /deploy, and the gateway builds from them again, so what lands on the
//     controller is what the checks saw.
//   * It never loads or runs anything. A deployed program is started from
//     the Programs tab, with that tab's own confirmation.

import { ApiError } from './api.js';
import { confirmGateway, esc, skeleton } from './ui.js';

const LS = 'fws-template-form';

const loadSaved = () => {
  try { return JSON.parse(localStorage.getItem(LS)) || {}; }
  catch { return {}; }
};
const save = (all) => {
  try { localStorage.setItem(LS, JSON.stringify(all)); } catch { /* full */ }
};

const SEVERITY = { error: ['bad', 'Stops it'], warning: ['warn', 'Read this'],
                   info: ['ok', 'Passed'] };

function fieldHtml(f, value, poses) {
  const id = `tpl-f-${f.name}`;
  const unit = f.unit ? ` <span class="faint">${esc(f.unit)}</span>` : '';
  const opt = f.required ? '' : ' <span class="faint">(optional)</span>';
  const v = value ?? f.default ?? '';
  let input;
  if (f.kind === 'pose') {
    const names = poses.map((p) => p.name);
    const options = ['<option value="">choose a stored pose…</option>']
      .concat(names.map((n) =>
        `<option value="${esc(n)}"${n === v ? ' selected' : ''}>${esc(n)}</option>`));
    if (v && !names.includes(v)) {
      options.push(`<option value="${esc(v)}" selected>${esc(v)} (not stored)</option>`);
    }
    input = `<select id="${id}" data-field="${esc(f.name)}">${options.join('')}</select>`;
    // A pose is made on Teach; with none chosen, say where.
    if (!v) input += ` <a class="small" href="#teach">${names.length
      ? 'or teach a new one' : 'Teach a pose first'}</a>`;
  } else if (f.kind === 'choice') {
    input = `<select id="${id}" data-field="${esc(f.name)}">${
      f.choices.map((c) =>
        `<option value="${esc(c)}"${c === String(v) ? ' selected' : ''}>${esc(c)}</option>`,
      ).join('')}</select>`;
  } else if (f.kind === 'bool') {
    input = `<input type="checkbox" id="${id}" data-field="${esc(f.name)}"${
      v === true ? ' checked' : ''}>`;
  } else if (f.kind === 'text') {
    input = `<input type="text" id="${id}" data-field="${esc(f.name)}"
      value="${esc(v)}" maxlength="200" style="flex:1;min-width:0">`;
  } else {
    const range = [f.min, f.max].every((x) => x !== undefined)
      ? ` title="${esc(f.min)} to ${esc(f.max)}"` : '';
    input = `<input type="number" id="${id}" data-field="${esc(f.name)}"
      value="${esc(v)}" step="${f.kind === 'integer' ? 1 : 'any'}"
      ${f.min !== undefined ? `min="${esc(f.min)}"` : ''}
      ${f.max !== undefined ? `max="${esc(f.max)}"` : ''}${range}
      style="width:110px">`;
  }
  return `
    <div class="field-row" style="flex-wrap:wrap;margin:8px 0">
      <label for="${id}" style="flex:1;min-width:180px;white-space:normal">
        ${esc(f.label)}${unit}${opt}</label>
      ${input}
      <div class="small bad" data-problem="${esc(f.name)}"
           style="flex-basis:100%;color:var(--danger)" hidden></div>
      ${f.help ? `<div class="small faint" style="flex-basis:100%">${esc(f.help)}</div>` : ''}
    </div>`;
}

function readForm(root, template) {
  const params = {};
  for (const f of template.fields) {
    const el = root.querySelector(`[data-field="${f.name}"]`);
    if (!el) continue;
    if (f.kind === 'bool') { params[f.name] = el.checked; continue; }
    const raw = el.value.trim();
    if (raw === '') { params[f.name] = null; continue; }
    params[f.name] = (f.kind === 'number' || f.kind === 'integer')
      ? Number(raw) : raw;
  }
  return params;
}

function checksHtml(result) {
  const order = { error: 0, warning: 1, info: 2 };
  const rows = [...result.checks]
    .sort((a, b) => order[a.severity] - order[b.severity])
    .map((c) => {
      const [cls, word] = SEVERITY[c.severity] || SEVERITY.info;
      return `<tr>
        <td style="width:1%;white-space:nowrap">
          <span class="tag ${cls}">${word}</span></td>
        <td style="text-align:left;white-space:normal">${esc(c.text)}</td>
      </tr>`;
    });
  return `<div class="scroll" style="max-height:340px"><table>
    <tbody>${rows.join('')}</tbody></table></div>`;
}

function factsHtml(facts) {
  const rows = Object.entries(facts || {}).map(([k, v]) =>
    `<dt>${esc(k.replaceAll('_', ' '))}</dt>
     <dd>${esc(Array.isArray(v) ? v.join(' × ') : v)}</dd>`);
  return rows.length ? `<dl class="kv">${rows.join('')}</dl>` : '';
}

async function templates(root, api, log, toast) {
  root.innerHTML = `
    <div class="grid" style="grid-template-columns:minmax(0,1fr) minmax(0,1.2fr)">
      <div class="card">
        <h2>Program templates
          <span class="spacer"></span>
          <button class="btn btn-sm" id="tpl-poses">Reload poses</button></h2>
        <div id="tpl-pick" style="margin-bottom:10px">${skeleton(1)}</div>
        <div class="small dim" id="tpl-summary"></div>
        <form id="tpl-form" autocomplete="off">${skeleton(6)}</form>
      </div>
      <div class="card">
        <h2>Checks and program</h2>
        <div class="field-row" style="margin-top:0;flex-wrap:wrap">
          <label for="tpl-dry">Dry run</label>
          <button class="switch" role="switch" aria-checked="true"
                  id="tpl-dry"></button>
          <span class="small faint" style="flex:1;min-width:200px">
            Tool outputs are not switched and speed is capped at 10 %.
            Use it for the first run of a new program.</span>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
          <button class="btn btn-primary" id="tpl-build">Check and preview</button>
          <span class="spacer"></span>
          <input type="text" id="tpl-name" placeholder="program_name.lua"
                 aria-label="Program name on the robot" style="width:190px">
          <button class="btn" id="tpl-deploy" disabled>
            <svg viewBox="0 0 17 17"><use href="#i-upload"/></svg>Send to robot</button>
        </div>
        <div class="small faint" style="margin-top:6px">
          Checking moves nothing. Sending uploads the file and does not load
          or run it; start it from Programs.</div>
        <div id="tpl-verdict" style="margin-top:12px"></div>
        <div id="tpl-checks"></div>
        <div id="tpl-facts" style="margin-top:12px"></div>
        <div id="tpl-first" style="margin-top:12px"></div>
        <details id="tpl-source" style="margin-top:12px" hidden>
          <summary class="small dim">Program text</summary>
          <pre class="jsonview" id="tpl-lua" style="max-height:360px"></pre>
        </details>
      </div>
    </div>`;

  const $ = (id) => root.querySelector(`#${id}`);
  const saved = loadSaved();
  let list = [];
  let poses = [];
  let current = null;
  let lastOk = null;       // JSON of the params + dry flag that last passed

  const dry = () => $('tpl-dry').getAttribute('aria-checked') === 'true';
  const stamp = () => JSON.stringify([current.id, readForm(root, current), dry()]);

  // "Send to robot" is deliberately not a [data-cmd] button: main.js
  // enables those whenever control is held, and this one must also wait
  // for a passed check of exactly what is on screen.
  const invalidate = () => {
    lastOk = null;
    $('tpl-deploy').disabled = true;
    $('tpl-deploy').title = 'Check and preview first';
  };

  const loadPoses = async () => {
    try {
      poses = (await api.get('/api/v1/poses')).poses || [];
    } catch (e) {
      poses = [];
      log(`templates: stored poses could not be read: ${e.message}`, 'err');
    }
  };

  const drawForm = () => {
    const values = saved[current.id] || {};
    const groups = [];
    for (const f of current.fields) {
      let g = groups.find((x) => x.name === f.group);
      if (!g) groups.push(g = { name: f.group, fields: [] });
      g.fields.push(f);
    }
    $('tpl-summary').textContent = current.summary;
    $('tpl-form').innerHTML = groups.map((g) => `
      <fieldset style="border:0;padding:0;margin:14px 0 0">
        <legend class="small" style="font-weight:600;padding:0">${esc(g.name)}</legend>
        ${g.fields.map((f) => fieldHtml(f, values[f.name], poses)).join('')}
      </fieldset>`).join('');
    $('tpl-name').value = (saved.names || {})[current.id] || `${current.id}.lua`;
    for (const el of $('tpl-form').querySelectorAll('[data-field]')) {
      el.oninput = el.onchange = () => {
        saved[current.id] = readForm(root, current);
        save(saved);
        invalidate();
      };
    }
    for (const id of ['tpl-verdict', 'tpl-checks', 'tpl-facts', 'tpl-first']) {
      $(id).innerHTML = '';
    }
    $('tpl-source').hidden = true;
    invalidate();
  };

  const drawPicker = () => {
    $('tpl-pick').innerHTML = `<span class="seg" role="group"
        aria-label="Job type">${list.map((t) =>
      `<button type="button" data-tpl="${esc(t.id)}"
               aria-pressed="${t.id === current.id}">${esc(t.title)}</button>`,
    ).join('')}</span>`;
    for (const b of $('tpl-pick').querySelectorAll('button')) {
      b.onclick = () => {
        current = list.find((t) => t.id === b.dataset.tpl);
        saved.last = current.id;
        save(saved);
        drawPicker();
        drawForm();
      };
    }
  };

  const showResult = (r) => {
    for (const el of root.querySelectorAll('[data-problem]')) el.hidden = true;
    for (const c of r.checks) {
      if (c.ok || !c.name.startsWith('field.')) continue;
      const el = root.querySelector(`[data-problem="${c.name.slice(6)}"]`);
      if (el) { el.textContent = c.text; el.hidden = false; }
    }
    const tone = r.ok ? (r.warnings ? 'warn' : 'ok') : 'bad';
    const words = r.ok
      ? (r.warnings
        ? `The program was written, with ${r.warnings} warning(s) to read.`
        : 'Every check passed.')
      : `${r.errors} check(s) failed, so no program was written.`;
    $('tpl-verdict').innerHTML = `<span class="tag ${tone}">${
      r.ok ? (r.dry_run ? 'Dry run ready' : 'Ready') : 'Not ready'}</span>
      <span class="small" style="margin-left:8px">${esc(words)}</span>`;
    $('tpl-checks').innerHTML = checksHtml(r);
    $('tpl-facts').innerHTML = factsHtml(r.facts);
    const first = (r.before_first_run || []).map((t) => `<li>${esc(t)}</li>`);
    const unproven = (r.not_proven || []).map((t) => `<li>${esc(t)}</li>`);
    $('tpl-first').innerHTML = r.ok ? `
      <details><summary class="small dim">Before the first run on this cell</summary>
        <ul class="small">${first.join('')}</ul></details>
      <details><summary class="small dim">What these checks do not prove</summary>
        <ul class="small">${unproven.join('')}</ul></details>` : '';
    $('tpl-source').hidden = !r.lua;
    $('tpl-lua').textContent = r.lua || '';
  };

  $('tpl-dry').onclick = () => {
    const b = $('tpl-dry');
    b.setAttribute('aria-checked', String(b.getAttribute('aria-checked') !== 'true'));
    invalidate();
  };

  $('tpl-poses').onclick = async () => {
    saved[current.id] = readForm(root, current);
    await loadPoses();
    drawForm();
    toast(`${poses.length} stored pose(s)`);
  };

  $('tpl-build').onclick = async () => {
    const b = $('tpl-build');
    b.disabled = true;
    try {
      const r = await api.post(
        `/api/v1/templates/${encodeURIComponent(current.id)}/build`,
        { params: readForm(root, current), dry_run: dry() },
        { timeout: 60000 });
      showResult(r);
      if (r.ok) {
        lastOk = stamp();
        $('tpl-deploy').disabled = false;
        $('tpl-deploy').title = '';
      } else {
        invalidate();
      }
    } catch (e) {
      $('tpl-verdict').innerHTML = `<span class="tag bad">No answer</span>
        <span class="small" style="margin-left:8px">${esc(e.message)}</span>`;
      log(`templates: ${e.message}`, 'err');
    } finally {
      b.disabled = false;
    }
  };

  $('tpl-deploy').onclick = async () => {
    if (lastOk !== stamp()) { invalidate(); return; }
    if (!api.token) {
      toast('Take control on Operate first, then send.', 'err');
      return;
    }
    const name = $('tpl-name').value.trim();
    if (!/^[A-Za-z0-9_.-]+\.lua$/.test(name)) {
      toast('Give the program a name ending in .lua', 'err');
      return;
    }
    saved.names = { ...(saved.names || {}), [current.id]: name };
    save(saved);
    const body = { params: readForm(root, current), dry_run: dry(), name };
    const send = (extra) => api.post(
      `/api/v1/templates/${encodeURIComponent(current.id)}/deploy`,
      { ...body, ...extra }, { timeout: 60000 });
    const extra = {};
    // A 409 is a question for a person: an existing name, or warnings to
    // accept. Each is asked once, in the gateway's own words.
    for (let i = 0; i < 3; i += 1) {
      try {
        const r = await send(extra);
        toast(`${r.uploaded} is on the robot. Nothing was run.`);
        log(`templates: uploaded ${r.uploaded} (${r.bytes} bytes, sha256 ${
          r.sha256.slice(0, 12)}…)${r.dry_run ? ', dry run' : ''}`);
        return;
      } catch (e) {
        if (!(e instanceof ApiError) || e.status !== 409) {
          toast(e.message, 'err');
          log(`templates: ${e.message}`, 'err');
          return;
        }
        const warn = /warning/.test(e.message);
        const exists = /already exists/.test(e.message);
        if (!warn && !exists) { toast(e.message, 'err'); return; }
        const list = ((e.body.detail || {}).checks || [])
          .map((c) => c.text).join(' ');
        const ok = await confirmGateway(warn ? (list || e.message) : e.message, {
          title: warn ? 'Send with these warnings?' : 'Replace this program?',
          confirmLabel: warn ? 'I have read them, send' : 'Replace',
        });
        if (!ok) return;
        if (warn) extra.accept_warnings = true;
        else extra.overwrite = true;
      }
    }
  };

  try {
    const [t] = await Promise.all([api.get('/api/v1/templates'), loadPoses()]);
    list = t.templates;
    if (!list.length) throw new Error('this gateway has no templates');
    current = list.find((x) => x.id === saved.last) || list[0];
    drawPicker();
    drawForm();
    if (!t.straight_moves_enabled) {
      $('tpl-summary').insertAdjacentHTML('afterend', `
        <div class="banner warn" style="margin:10px 0 0">
          <svg viewBox="0 0 17 17"><use href="#i-fault"/></svg>
          <span class="small">Straight moves are switched off on this gateway,
          so templates that use them will not pass their checks yet. They are
          off by default because MoveL once made an unintended 300 mm move on
          robot software 3.8.5.1. To turn them on, set
          <code>enable_movel = true</code> under <code>[features]</code> in
          fws.toml (or <code>FWS_FEATURES__ENABLE_MOVEL=true</code>), restart
          the gateway, and try the program on the simulator first. The FWS
          docs, Motion page, section Absolute moves, say more.</span></div>`);
    }
  } catch (e) {
    const missing = e instanceof ApiError && e.status === 404;
    $('tpl-pick').innerHTML = '';
    $('tpl-form').innerHTML = `<div class="empty">${esc(missing
      ? 'This gateway does not have program templates yet. Update the gateway.'
      : e.message)}</div>`;
    $('tpl-build').disabled = true;
  }
}

export const TEMPLATE_PANELS = { templates };
