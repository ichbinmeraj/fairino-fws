// Secondary panels, built lazily on first visit. Each entry renders into its
// <section> and gets the shared Api instance and activity logger.
//
// Response shapes here are bound to what the gateway actually returns (probed
// against fws --simulator and a live FR5, v0.1.0a1), not to what one might
// wish it returned.

import { ApiError } from './api.js';
import { commission } from './commission.js';
import { attentionRows, controllerRows, modelAnswer } from './controller.js';
import { drives } from './drives.js';
import { powerUpRows, updateRows } from './updates.js';
import { currentFault, faultHtml } from './faultinfo.js';
import { forceLog, forcePlot } from './forceplot.js';
import { faultLogDetailHtml, faultLogNotes, faultLogsHtml } from './faultlogs.js';
import { lastRead } from './readings.js';
import { ioNamesCard, releaseCard } from './release.js';
import { notCoveredHtml, safetyHtml } from './safety.js';
import {
  noticeOf, runLoaded, showNotice, startedLine,
} from './startnotice.js';
import { afterProgramStop, programStopNotThrough } from './stopsaid.js';
import { block, confirmGateway, dialog, skeleton } from './ui.js';
import { forPeople } from './words.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function card(title, bodyHtml, extra = '') {
  return `<div class="card"><h2>${esc(title)}${extra}</h2>${bodyHtml}</div>`;
}

function fail(log, toast, msg) {
  log(`failed: ${msg}`, 'err');
  if (toast) toast(msg, 'err');
}

function empty(icon, text) {
  return `<div class="empty">
    <svg viewBox="0 0 17 17"><use href="#${icon}"/></svg>${esc(text)}</div>`;
}

// Hand the browser a file to save. The console is served by the gateway (a
// real page, not a sandboxed frame), so an object-URL download works. Used
// for program text the gateway returns as JSON, which a plain <a download>
// cannot save directly.
function saveText(name, text) {
  saveBlob(name, new Blob([text], { type: 'text/plain' }));
}

function saveBlob(name, blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// --- Faults --------------------------------------------------------------

async function faults(root, api, log, toast) {
  root.innerHTML = `
    <div class="grid" style="grid-template-columns:minmax(280px,1fr) minmax(0,2fr)">
      <div>
      ${card('Current fault', `<div id="fault-now">${skeleton(3)}</div>`)}
      ${card("Controller's own log", `<div id="fault-logs">${skeleton(2)}</div>
        <div id="fault-log-detail"></div>`,
        `<span class="spacer"></span>
         <button class="btn btn-sm" id="fault-log-fetch"
           title="Fetch the controller log now. A read: nothing on the robot changes.">Fetch now</button>`)}
      </div>
      <div class="card">
        <h2>Look up a code
          <span class="seg" id="code-src" style="margin-left:10px">
            <button data-src="faults" aria-pressed="true"
              title="What the controller is in: the main/sub pair it reports">Controller faults</button>
            <button data-src="codes" aria-pressed="false"
              title="What an SDK call answers when it fails">Call return codes</button>
          </span>
          <span class="spacer"></span>
          <span class="small dim" id="code-count"></span></h2>
        <input id="code-q" type="search" placeholder="Search a code (1/117) or words (collision, force)…"
               style="width:100%;margin-bottom:10px">
        <div class="scroll" style="max-height:430px"><table>
          <thead id="code-head"></thead>
          <tbody id="code-rows"></tbody>
        </table></div>
        <div class="small faint" id="code-caveat" style="margin-top:8px"></div>
      </div>
    </div>`;

  const now = root.querySelector('#fault-now');
  const refreshNow = async () => {
    try {
      now.innerHTML = faultHtml(await currentFault(api));
    } catch (err) { now.textContent = err.message; }
  };
  const logsEl = root.querySelector('#fault-logs');
  const detailEl = root.querySelector('#fault-log-detail');
  const refreshLogs = async () => {
    let r = null;
    try { r = await api.faultLogs(); } catch (err) {
      if (err.status !== 404) { logsEl.textContent = err.message; return; }
    }
    logsEl.innerHTML = faultLogsHtml(r);
    for (const tr of logsEl.querySelectorAll('tr[data-log]')) {
      tr.onclick = async () => {
        const id = tr.dataset.log;
        try {
          detailEl.innerHTML = faultLogDetailHtml(await api.faultLog(id))
            + '<button class="btn btn-sm" id="fault-log-save">Save the whole archive</button>';
          detailEl.querySelector('#fault-log-save').onclick = async () => {
            try {
              saveBlob(`${id}_rblog.tar.gz`, await api.getBlob(
                `/api/v1/errors/logs/${encodeURIComponent(id)}/archive`));
            } catch (err) { fail(log, toast, err.message); }
          };
        } catch (err) { fail(log, toast, err.message); }
      };
    }
  };
  root.querySelector('#fault-log-fetch').onclick = async () => {
    const reason = await dialog({
      title: "Fetch the controller's log",
      body: '<p>A read: nothing on the robot changes. It takes the '
        + "controller's one file-transfer slot for a few seconds.</p>",
      confirmLabel: 'Fetch',
      input: { value: '', placeholder: 'why (for the audit log)' },
    });
    if (reason === false) return;
    if (!reason || reason.length < 3) { fail(log, toast, 'Write why, for the audit log'); return; }
    try {
      const r = await api.fetchFaultLog(reason);
      log(`controller log kept: ${r.id}`, 'ok');
      if (toast) toast('Controller log fetched', 'ok');
    } catch (err) { fail(log, toast, err.message); }
    refreshLogs();
  };
  await refreshNow();
  await refreshLogs();
  faults.refresh = async () => { await refreshNow(); await refreshLogs(); };

  // Two tables with two numberings. Controller faults are main/sub PAIRS;
  // return codes are single numbers an SDK call answers with. Showing the
  // second under "error codes" once made 7/7 read as a TPD file error.
  const tables = { faults: null, codes: null };
  let src = 'faults';
  const load = async (which) => {
    if (tables[which]) return tables[which];
    if (which === 'faults') {
      try {
        const r = await api.get('/api/v1/errors/faults');
        tables.faults = { rows: r.faults || [], caveat: `${r.source}. ${r.caveat}` };
      } catch (err) {
        tables.faults = { rows: [], caveat: err.status === 404
          ? 'This gateway does not serve the controller fault table yet. '
            + 'Update fairino-fws to see what a main/sub code means.'
          : err.message };
      }
    } else {
      try {
        const r = await api.get('/api/v1/errors/codes?limit=300');
        tables.codes = { rows: r.codes || [], caveat: r.caveat || '' };
      } catch (err) {
        tables.codes = { rows: [], caveat: err.message };
        log(`return-code table: ${err.message}`, 'err');
      }
    }
    return tables[which];
  };

  const rows = root.querySelector('#code-rows');
  const head = root.querySelector('#code-head');
  const count = root.querySelector('#code-count');
  const render = async () => {
    const t = await load(src);
    const needle = root.querySelector('#code-q').value.trim().toLowerCase();
    root.querySelector('#code-caveat').textContent = t.caveat;
    let hit = t.rows;
    if (src === 'faults') {
      head.innerHTML = `<tr><th>Code</th><th style="text-align:left">Meaning</th>
        <th style="text-align:left">Reset</th><th style="text-align:left">What to do</th></tr>`;
      if (needle) {
        hit = hit.filter((f) => f.code === needle || String(f.main) === needle
          || `${f.group} ${f.description} ${f.what_to_do || ''}`
            .toLowerCase().includes(needle));
      }
      rows.innerHTML = hit.map((f) => `
        <tr><td class="mono">${esc(f.code)}</td>
        <td style="text-align:left">${esc(f.description)}
          <div class="small faint">${esc(f.group)}${f.observed ? ' · seen on our robots' : ''}</div></td>
        <td style="text-align:left" class="small">${f.resettable === true ? 'yes'
          : f.resettable === false ? '<b>no</b>' : '?'}</td>
        <td style="text-align:left" class="small dim">${f.what_to_do ? esc(f.what_to_do)
    : '<span class="faint">no advice written for this code yet: note the code and the program line</span>'}</td></tr>`).join('')
        || `<tr><td colspan="4">${empty('i-inbox', 'nothing matches')}</td></tr>`;
    } else {
      head.innerHTML = `<tr><th>Code</th><th style="text-align:left">Meaning</th>
        <th style="text-align:left">What to do</th></tr>`;
      if (needle) {
        hit = hit.filter((c) => String(c.code).includes(needle)
          || (c.description || '').toLowerCase().includes(needle));
      }
      rows.innerHTML = hit.slice(0, 200).map((c) => `
        <tr><td>${c.code}</td>
        <td style="text-align:left">${esc(c.description)}</td>
        <td style="text-align:left" class="small dim">${esc(c.process || '')}</td></tr>`).join('')
        || `<tr><td colspan="3">${empty('i-inbox', 'nothing matches')}</td></tr>`;
    }
    count.textContent = `${hit.length} of ${t.rows.length}`;
  };
  await render();
  root.querySelector('#code-q').oninput = () => render();
  for (const b of root.querySelectorAll('#code-src button')) {
    b.onclick = () => {
      if (src === b.dataset.src) return;
      src = b.dataset.src;
      for (const x of b.parentElement.children) {
        x.setAttribute('aria-pressed', String(x === b));
      }
      render();
    };
  }
}

// --- Programs ------------------------------------------------------------

async function programs(root, api, log, toast) {
  root.innerHTML = `
    <div class="prog-page">
      <div class="card prog-list">
        <h2>Programs
          <span class="seg" id="prog-src" style="margin-left:10px">
            <button data-src="controller" aria-pressed="true">On controller</button>
            <button data-src="gateway" aria-pressed="false">Uploaded here</button>
          </span>
          <span class="spacer"></span>
          <label class="btn btn-sm">
            <svg viewBox="0 0 17 17"><use href="#i-upload"/></svg>Upload .lua
            <input type="file" id="prog-file" accept=".lua" class="sr-only"
                   data-cmd="1">
          </label></h2>
        <div class="scroll"><table>
          <thead><tr><th style="text-align:left">Name</th><th>Bytes</th>
          <th style="text-align:right"></th></tr></thead>
          <tbody id="prog-rows"></tbody></table></div>
        <div class="small faint" id="prog-note" style="margin-top:10px"></div>
        <div id="prog-validate" style="margin-top:10px"></div>
      </div>
      <div class="prog-detail" id="prog-release"></div>
      <div class="card prog-run">
        <h2>Run</h2>
        <dl class="kv" id="exec-state" style="margin-bottom:12px"></dl>
        <div class="start-notice" id="exec-notice" role="note"
             aria-label="Notice on the start of the loaded program" hidden></div>
        <button class="btn btn-primary prog-run-main" id="ex-run" data-cmd="1">
          <svg viewBox="0 0 17 17"><use href="#i-run"/></svg>Run</button>
        <div class="prog-run-row">
          <button class="btn" id="ex-pause" data-cmd="1">
            <svg viewBox="0 0 17 17"><use href="#i-pause"/></svg>Pause</button>
          <button class="btn" id="ex-resume" data-cmd="1">Resume</button>
          <button class="btn btn-danger" id="ex-stop">
            <svg viewBox="0 0 17 17"><use href="#i-stop"/></svg>Stop</button>
        </div>
        <p class="small dim" style="margin:12px 0 0">A program commands motion
          the gateway does not bound — jog limits and IK pre-flight do not
          apply. Clear the cell; the gateway will ask for confirmation.</p>
        <div id="prog-runparts"></div>
      </div>
    </div>`;

  // The release record and run monitor (release.js): what was checked and
  // approved for the exact bytes on the controller.
  const rel = releaseCard(root.querySelector('#prog-release'), api, log, toast,
    { run: root.querySelector('#prog-runparts') });
  // The row of the program whose checks and source are on screen.
  const markShown = (name) => {
    for (const tr of root.querySelectorAll('tr[data-row]')) {
      tr.classList.toggle('is-shown', !!name && tr.dataset.row === name);
    }
  };
  // The notice a client left on the start of the loaded program, as of the
  // last look at the program state (startnotice.js). Run asks about it.
  let startNotice = null;
  const showExecution = async () => {
    const x = await api.get('/api/v1/execution');
    root.querySelector('#exec-state').innerHTML = `
      <dt>State</dt><dd><span class="tag ${x.state === 'running' ? 'ok' : ''}">${esc(x.state ?? 'unknown')}</span></dd>
      <dt>Loaded</dt><dd class="mono">${esc(x.loaded || '—')}</dd>
      <dt>Line</dt><dd>${esc(x.current_line ?? '—')}</dd>`;
    startNotice = noticeOf(x.start_notice);
    showNotice(root.querySelector('#exec-notice'), startNotice);
    rel.onExecution(x);
    markShown(root.querySelector('#rl-name').value);
    // Mark the loaded program in the list. The controller may report a
    // path (/fruser/name.lua); the list holds bare names.
    const loadedName = String(x.loaded || '').split('/').pop();
    for (const tr of root.querySelectorAll('tr[data-row]')) {
      tr.classList.toggle('is-loaded', !!loadedName && tr.dataset.row === loadedName);
    }
    // The buttons follow the state the gateway just reported. An unknown
    // state blocks nothing: the gateway's own answer then decides.
    const s = x.state;
    const known = s === 'running' || s === 'paused' || s === 'stopped';
    const q = (id) => root.querySelector(id);
    const changed = [
      block(q('#ex-run'), s === 'running' || s === 'paused'
        ? `A program is already ${s}.`
        : s === 'stopped' && x.loaded === '' ? 'Load a program first.' : ''),
      block(q('#ex-pause'), known && s !== 'running'
        ? 'No program is running.' : ''),
      block(q('#ex-resume'), known && s !== 'paused'
        ? 'No program is paused.' : ''),
    ].some(Boolean);
    if (changed) document.dispatchEvent(new CustomEvent('fws-sync'));
    return x;
  };
  // Follow a running program line by line, only while this tab is showing.
  setInterval(() => {
    if (!root.hidden && !document.hidden) showExecution().catch(() => {});
  }, 2000);

  // Two listings: what is actually ON the controller (the real directory,
  // read over FTP -- the controller's own GetLuaList RPC is quarantined
  // because it can wedge the channel) versus the gateway's own upload index.
  // Default to the controller, because that is what an operator came to see.
  let source = 'controller';

  const refresh = async () => {
    const rows = root.querySelector('#prog-rows');
    rows.innerHTML = '<tr><td colspan="3"><span class="small dim">loading…</span></td></tr>';
    try {
      let list = [];
      let note = '';
      if (source === 'controller') {
        const r = await api.get('/api/v1/files/lua?source=controller',
          { timeout: 120000 });
        list = r.files || [];
        note = r.note || '';
      } else {
        const r = await api.get('/api/v1/programs');
        list = r.programs || [];
        note = r.note || '';
      }
      root.querySelector('#prog-note').textContent = note;
      rows.innerHTML = list.map((p) => {
        return `
        <tr data-row="${esc(p.name)}" class="clickable"${p.md5
    ? ` title="md5 ${esc(p.md5)}"` : ''}>
        <td style="text-align:left" class="mono"><button class="prog-name"
            data-rel="${esc(p.name)}"
            title="${esc(p.name)}: show its checks and source">${esc(p.name)}</button>
          <span class="tag ok loaded-tag">loaded</span></td>
        <td>${p.bytes ?? '?'}</td>
        <td class="prog-actions">
          <button class="btn btn-sm" data-cmd="1" data-load="${esc(p.name)}"
            title="Load it on the controller. Nothing moves until Run.">load</button>
          <button class="btn btn-sm btn-ghost" data-dl="${esc(p.name)}">download</button>
          ${source === 'gateway' ? `
          <button class="btn btn-sm btn-ghost" data-val="${esc(p.name)}">validate</button>
          <button class="btn btn-sm btn-ghost" data-cmd="1" data-del="${esc(p.name)}">delete</button>`
            : ''}
        </td></tr>`;
      }).join('')
        || `<tr><td colspan="3"><div class="empty-stack">${empty('i-inbox', source === 'controller'
            ? 'nothing listed from the controller: it has no .lua files, or its FTP is off'
            : 'none uploaded through this gateway yet')}<div id="prog-elsewhere"
            class="small"></div></div></td></tr>`;
      // An empty controller listing is often FTP being off, not an empty
      // controller. A program just uploaded here is then only under
      // "Uploaded here", and the page said "no .lua files" beside the
      // notice that it had arrived.
      if (source === 'controller' && !list.length) {
        api.get('/api/v1/programs').then((g) => {
          const n = (g.programs || []).length;
          const slot = root.querySelector('#prog-elsewhere');
          if (!n || !slot || source !== 'controller') return;
          slot.innerHTML = `${n} program${n === 1 ? '' : 's'} uploaded through this
            gateway. <button class="btn btn-sm" id="prog-show-gateway">Show
            Uploaded here</button>`;
          slot.querySelector('#prog-show-gateway').onclick = () =>
            root.querySelector('#prog-src button[data-src="gateway"]').click();
        }).catch(() => {});
      }

      for (const b of root.querySelectorAll('[data-dl]')) {
        b.onclick = async () => {
          const name = b.dataset.dl;
          b.disabled = true;
          try {
            const r = await api.get(`/api/v1/files/lua/${encodeURIComponent(name)}`,
              { timeout: 120000 });
            saveText(name, r.content ?? '');
            log(`downloaded ${name} (${r.bytes ?? (r.content || '').length} bytes)`, 'ok');
          } catch (e) { fail(log, toast, `download ${name}: ${e.message}`); }
          finally { b.disabled = false; }
        };
      }
      for (const b of root.querySelectorAll('[data-rel]')) {
        b.onclick = () => { rel.show(b.dataset.rel); markShown(b.dataset.rel); };
      }
      markShown(root.querySelector('#rl-name').value);
      // The whole row shows the program, as its pointer cursor says.
      for (const tr of root.querySelectorAll('tr[data-row]')) {
        tr.onclick = (e) => {
          if (e.target.closest('button, a, input, label, .prog-actions')) return;
          tr.querySelector('[data-rel]')?.click();
        };
      }
      for (const b of root.querySelectorAll('[data-load]')) {
        b.onclick = () => api.post(`/api/v1/programs/${encodeURIComponent(b.dataset.load)}/load`, {})
          .then(() => { log(`loaded ${b.dataset.load}`, 'ok'); refresh(); },
                (e) => fail(log, toast, e.message));
      }
      for (const b of root.querySelectorAll('[data-val]')) {
        b.onclick = async () => {
          const out = root.querySelector('#prog-validate');
          out.innerHTML = '<div class="small dim">validating against the controller\u2019s own Lua compiler…</div>';
          try {
            const r = await api.post(
              `/api/v1/programs/${encodeURIComponent(b.dataset.val)}/validate`, {});
            out.innerHTML = `<span class="tag ${r.ok === false ? 'bad' : 'ok'}">`
              + `${esc(b.dataset.val)}</span><pre class="jsonview">${
                esc(JSON.stringify(r, null, 2))}</pre>`;
          } catch (e) {
            out.innerHTML = `<div class="banner warn"><span class="small">${esc(e.message)}</span></div>`;
          }
        };
      }
      for (const b of root.querySelectorAll('[data-del]')) {
        b.onclick = async () => {
          const name = b.dataset.del;
          if (!(await confirmGateway(
            `This removes ${name} from the gateway's uploaded programs. `
            + 'It cannot be brought back from here.', {
              title: 'Delete this program?', confirmLabel: 'Delete' }))) return;
          api.del(`/api/v1/programs/${encodeURIComponent(name)}`)
            .then(() => { log(`deleted ${name}`, 'ok'); refresh(); },
                  (e) => fail(log, toast, e.message));
        };
      }
      document.dispatchEvent(new CustomEvent('fws-sync'));
    } catch (e) {
      rows.innerHTML = `<tr><td colspan="3"><div class="banner warn">`
        + `<span class="small">${esc(e.message)}</span></div></td></tr>`;
      log(`programs: ${e.message}`, 'err');
    }

    try {
      await showExecution();
    } catch (e) {
      root.querySelector('#exec-state').innerHTML = `<dt>State</dt><dd>${esc(e.message)}</dd>`;
    }
  };

  // The listing toggle: the controller's real directory vs the gateway index.
  for (const b of root.querySelectorAll('#prog-src button')) {
    b.onclick = () => {
      if (source === b.dataset.src) return;
      source = b.dataset.src;
      for (const x of b.parentElement.children) {
        x.setAttribute('aria-pressed', String(x === b));
      }
      root.querySelector('#prog-validate').innerHTML = '';
      refresh();
    };
  }

  root.querySelector('#prog-file').onchange = async (ev) => {
    const f = ev.target.files[0];
    if (!f) return;
    try {
      const text = await f.text();
      const put = (overwrite) => api.put(
        `/api/v1/programs/${encodeURIComponent(f.name)}`,
        overwrite ? { content: text, overwrite: true } : { content: text });
      try {
        await put(false);
      } catch (e) {
        const clash = e instanceof ApiError && e.status === 409;
        if (!clash || !(await confirmGateway(e.message, {
          title: 'Overwrite this program?', confirmLabel: 'Overwrite',
        }))) throw e;
        await put(true);
      }
      log(`uploaded ${f.name} (${f.size} bytes)`, 'ok');
      refresh();
    } catch (e) { fail(log, toast, `upload ${f.name}: ${e.message}`); }
    ev.target.value = '';
  };

  // After run, pause, resume and stop only the execution state changed.
  // Reading the controller's file list again goes over FTP and is slow.
  const afterExec = () => showExecution().catch(() => {});
  const refused = (label, e) => {
    const d = e && e.body && e.body.detail;
    fail(log, toast, `${label}: ${d && d.message
      ? `${d.message}${d.missing ? ` — ${d.missing.join('; ')}` : ''}`
      : e.message}`);
  };
  const exec = (label, path, body = {}) => async () => {
    try {
      await api.post(path, body);
      log(label, 'ok');
      afterExec();
    } catch (e) { refused(label, e); }
  };
  // Run goes through the one flow in startnotice.js. A notice that a client
  // left on the loaded program is asked about first. The gateway refuses a
  // start once without confirm, by design: its own wording is shown, and
  // that question is the last click before the arm moves.
  root.querySelector('#ex-run').onclick = async () => {
    try {
      const done = await runLoaded(api, startNotice);
      if (done.started) {
        log(startedLine(done), 'ok');
        afterExec();
      } else if (done.declined === 'confirmation') {
        fail(log, toast, `run: ${done.message}`);
      } else {
        log('run: not started, the notice on its start stands');
      }
    } catch (e) { refused('run', e); }
  };
  root.querySelector('#ex-pause').onclick = exec('pause', '/api/v1/execution/pause');
  root.querySelector('#ex-resume').onclick = exec('resume', '/api/v1/execution/resume');
  // Stopping is never gated: #ex-stop carries no data-cmd, because the
  // gateway's program stop needs no control. Its answer is read, not
  // assumed: the route answers 200 whatever became of its two calls, and a
  // stop that the controller did not take, or that got no answer, is a
  // card that stays (stopsaid.js has the words).
  root.querySelector('#ex-stop').onclick = async () => {
    let said;
    try {
      said = afterProgramStop(await api.post('/api/v1/execution/stop', {}));
    } catch (e) {
      said = programStopNotThrough(e.message);
    }
    if (said.toast && toast) toast(said.msg, said.kind, said.sticky);
    log(said.msg, said.kind);
    afterExec();
  };

  refresh();
  programs.refresh = refresh;
}

// --- I/O -----------------------------------------------------------------

async function io(root, api, log, toast) {
  const N = 8;   // panel width; the gateway validates real board bounds
  root.innerHTML = `
    <div class="grid cols-3">
      <div class="card">
        <h2>Digital inputs
          <span class="spacer"></span>
          <button class="btn btn-sm btn-ghost" id="di-refresh">
            <svg viewBox="0 0 17 17"><use href="#i-reset"/></svg>refresh</button></h2>
        <div style="display:flex;gap:6px;flex-wrap:wrap" id="di"></div>
        <div class="small faint" style="margin-top:10px">
          read on demand — live telemetry does not include I/O</div>
        <h2 style="margin-top:14px">Tool digital inputs</h2>
        <div style="display:flex;gap:6px;flex-wrap:wrap" id="tdi"></div>
      </div>
      ${card('Digital outputs', '<div id="do"></div>')}
      ${card('Analog', `
        <div class="field-row" style="margin-top:0">
          <label>AI index</label>
          <input id="ai-idx" type="number" value="0" min="0" style="width:70px">
          <button class="btn btn-sm" id="ai-read">read</button>
          <b class="num" id="ai-val">—</b>
        </div>
        <div class="field-row">
          <label>AO index</label>
          <input id="ao-idx" type="number" value="0" min="0" style="width:70px">
          <label>value</label>
          <input id="ao-val" type="number" value="0" step="0.1" style="width:84px">
          <button class="btn btn-sm" id="ao-write" data-cmd="1">write</button>
        </div>`)}
    </div>
    <div id="io-names"></div>`;
  ioNamesCard(root.querySelector('#io-names'), api, log, toast);

  // A whole read family can be unavailable for two different reasons, and the
  // panel must not paint N identical red "?" tags — a wall of red reads as a
  // hardware fault. The two cases:
  //   1. the firmware genuinely lacks it (capabilities says 'absent'), or
  //   2. the controller returns the same error for every channel right now —
  //      e.g. GetDI answers "error 14" for all of them while the controller is
  //      faulted, even though the reads work once the fault clears.
  // Both collapse to ONE line stating the reason, not eight red tags.
  let ioCaps = {};
  try { ioCaps = (await api.capabilities())?.groups?.io || {}; } catch { /* probe anyway */ }
  const absent = (f) => (ioCaps[f] && ioCaps[f].state === 'absent') ? ioCaps[f] : null;
  const oneLine = (msg) => `<span class="small faint">${esc(msg)}</span>`;

  // Read `count` channels together; render one tag each, but if EVERY channel
  // fails the same way, show a single reason instead of a row of red tags.
  const readFamily = async (el, feat, label, count, path) => {
    const gone = absent(feat);
    if (gone) {
      el.innerHTML = oneLine(`not on this firmware — ${gone.method}: ${gone.detail || 'absent'}`);
      return;
    }
    el.innerHTML = '<span class="small dim">reading…</span>';
    const res = await Promise.all(Array.from({ length: count }, (_, i) =>
      api.get(path(i)).then(
        (r) => ({ i, ok: true, v: r.value }),
        (e) => ({ i, ok: false, msg: e.message }))));
    if (res.every((r) => !r.ok)) {
      el.innerHTML = oneLine(`unavailable — ${res[0].msg}`);
      return;
    }
    el.innerHTML = res.map((r) => r.ok
      ? `<span class="tag ${r.v ? 'ok' : ''}">${label}${r.i} ${r.v}</span>`
      : `<span class="tag bad">${label}${r.i} ?</span>`).join(' ');
  };

  const di = root.querySelector('#di');
  const tdi = root.querySelector('#tdi');
  const readInputs = () => readFamily(di, 'digital_in', 'DI', N,
    (i) => `/api/v1/io/digital/inputs/${i}`);
  // The tool flange has two digital inputs, 0 and 1 (vendor SDK range).
  // Indices 2 and 3 were read too; on the FR20 a read of index 3 answered
  // error 75 in the second the controller raised a 7/7 fault.
  const readTool = () => readFamily(tdi, 'tool_digital_in', 'TDI', 2,
    (i) => `/api/v1/io/tool/digital/inputs/${i}`);

  root.querySelector('#di-refresh').onclick = () => { readInputs(); readTool(); };
  readInputs();
  readTool();

  // Outputs carry confirm=true: the gateway requires it because an output
  // can actuate a gripper or a tool, and here the operator's click on a
  // button labelled with that exact output IS the confirmation.
  const doDiv = root.querySelector('#do');
  doDiv.innerHTML = Array.from({ length: N }, (_, i) => `
    <div class="jog-row" style="grid-template-columns:44px 1fr auto">
      <span class="axis">DO${i}</span><span></span>
      <span class="seg">
        <button data-cmd="1" data-do="${i}" data-v="1" aria-pressed="false">on</button>
        <button data-cmd="1" data-do="${i}" data-v="0" aria-pressed="false">off</button>
      </span>
    </div>`).join('')
    + `<div class="small faint" style="margin-top:8px">shows the last command
       from this console — the controller does not report output state</div>`;
  for (const b of doDiv.querySelectorAll('[data-do]')) {
    b.onclick = () => api.put(`/api/v1/io/digital/outputs/${b.dataset.do}`,
      { value: Number(b.dataset.v), confirm: true })
      .then(() => {
        log(`DO${b.dataset.do} ← ${b.dataset.v}`, 'ok');
        for (const x of b.parentElement.children) {
          x.setAttribute('aria-pressed', String(x === b));
        }
      }, (e) => fail(log, toast, `DO${b.dataset.do}: ${e.message}`));
  }

  root.querySelector('#ai-read').onclick = async () => {
    const val = root.querySelector('#ai-val');
    const gone = absent('analog_in');
    if (gone) {
      val.textContent = 'n/a';
      log(`analog in (${gone.method}): not on this firmware`, 'warn');
      return;
    }
    const i = root.querySelector('#ai-idx').value;
    try {
      const r = await api.get(`/api/v1/io/analog/inputs/${i}`);
      val.textContent = r.value ?? JSON.stringify(r);
    } catch (e) { val.textContent = 'n/a'; log(`AI${i}: ${e.message}`, 'err'); }
  };
  root.querySelector('#ao-write').onclick = () => {
    const i = root.querySelector('#ao-idx').value;
    const v = parseFloat(root.querySelector('#ao-val').value);
    api.put(`/api/v1/io/analog/outputs/${i}`, { value: v, confirm: true })
      .then(() => log(`AO${i} ← ${v}`, 'ok'), (e) => fail(log, toast, `AO${i}: ${e.message}`));
  };
}

// --- Force ---------------------------------------------------------------

async function force(root, api, log, toast) {
  root.innerHTML = `
    <div class="grid cols-3">
      <div class="card" style="grid-column:1/-1">
        <h2>Commission the sensor
          <span class="spacer"></span>
          <span class="small faint">five steps, in this order</span></h2>
        <div id="f-commission">${skeleton(5)}</div>
      </div>
      <div class="card" style="grid-column:1/-1">
        <h2>Force over time
          <span class="spacer"></span>
          <span class="small faint">the last ten minutes, as this page received them</span></h2>
        <div id="f-plot"></div>
      </div>
      ${card('Wrist force / torque', `<table><tbody id="f-now"></tbody></table>
        <div class="small faint" id="f-what" style="margin-top:10px"></div>`)}
      ${card('Sensor', `<div class="mono" id="f-cfg">loading…</div>
        <div class="row" style="margin-top:12px">
          <button class="btn" id="f-zero" data-cmd="1">Zero sensor</button>
          <button class="btn btn-sm" id="f-on" data-cmd="1">Activate</button>
          <button class="btn btn-sm" id="f-off" data-cmd="1">Deactivate</button>
        </div>
        <div class="small faint" style="margin-top:10px">
          Zeroing takes the current load as the new reference. Do it with the
          tool unloaded, or the reading will lie by exactly that much.</div>`)}
      ${card('Payload', `<div id="f-pay"></div>`)}
      <div class="card" style="grid-column:1/-1" id="f-frame-card">
        <h2>Sensor frame
          <span class="spacer"></span>
          <span class="small faint">where the sensor sits, and which axes its numbers use</span></h2>
        <div id="f-frame">${skeleton(3)}</div>
      </div>
      <div class="card" style="grid-column:1/-1">
        <h2>Force strategies
          <span class="spacer"></span>
          <span class="small faint">why these have no endpoint</span></h2>
        <div id="f-strat" class="small dim">${skeleton(3)}</div>
      </div>
    </div>`;

  const refreshFt = async () => {
    try {
      const s = await api.get('/api/v1/sensors/force');
      const f = s.force_n, t = s.torque_nm;
      root.querySelector('#f-now').innerHTML = `
        <tr><td class="dim">force N</td><td>${f.fx.toFixed(2)}</td><td>${f.fy.toFixed(2)}</td><td>${f.fz.toFixed(2)}</td></tr>
        <tr><td class="dim">torque Nm</td><td>${t.tx.toFixed(2)}</td><td>${t.ty.toFixed(2)}</td><td>${t.tz.toFixed(2)}</td></tr>
        <tr><td class="dim">|F|</td><td colspan="3">${s.magnitude_n.toFixed(2)} N</td></tr>
        <tr><td class="dim">as of</td><td colspan="3">${new Date().toLocaleTimeString()}</td></tr>`;
      root.querySelector('#f-what').textContent = (s.trust === 'documented'
        ? 'Unconfirmed on this robot software: read from where the manual puts the force block, and no safety check uses it. '
        : '') + (s.what_this_is || '');
    } catch (e) { root.querySelector('#f-now').innerHTML = `<tr><td>${esc(e.message)}</td></tr>`; }
  };
  await refreshFt();

  const plot = forcePlot(root.querySelector('#f-plot'), { log, saveBlob });
  // The step's own controls are on the Sensor frame card: bring it into
  // view with the part asked for in front.
  const goTo = (id) => {
    const cardEl = root.querySelector('#f-frame-card');
    const target = id === 'mount' ? cardEl.querySelector('details') : null;
    if (target) target.open = true;
    cardEl.scrollIntoView({ block: 'start' });
    const first = cardEl.querySelector(id === 'mount' ? '#ff-slot' : '#ff-ref button');
    if (first) first.focus({ preventScroll: true });
  };
  const refreshSteps = () => commission(root.querySelector('#f-commission'), api, log, toast,
    { plotLog: forceLog, goTo, changed: refreshFt });
  await refreshSteps();
  force.refresh = () => { refreshFt(); plot.draw(); };

  try {
    const c = await api.get('/api/v1/force/config');
    root.querySelector('#f-cfg').innerHTML = sensorConfigHtml(c);
  } catch (e) { root.querySelector('#f-cfg').textContent = e.message; }

  await sensorFrame(root.querySelector('#f-frame'), api, log, toast, refreshSteps);

  try {
    const p = await api.get('/api/v1/force/payload');
    // The mismatch object and the notes are prose, not numbers: render them as
    // wrapped text, not a single JSON.stringify line that runs off the card.
    const kg = (x) => (typeof x === 'number' ? `${x.toFixed(3)} kg` : esc(String(x ?? '—')));
    const m = p.mismatch || {};
    const big = Math.abs(m.difference_kg || 0) > 0.05;
    root.querySelector('#f-pay').innerHTML = `
      <dl class="kv">
        <dt>sensor</dt><dd>${kg(p.sensor_payload_kg)}</dd>
        <dt>sensor CoG</dt><dd>${(p.sensor_payload_cog_mm || []).join(', ') || '—'} mm</dd>
        <dt>robot</dt><dd>${kg(p.robot_payload_kg)}${p.robot_payload_not_read
    ? ` <span class="small faint" id="f-pay-earlier">· ${
      esc(lastRead(p.robot_payload_not_read, p.robot_payload_age_s))}</span>` : ''}</dd>
      </dl>
      ${p.mismatch_not_checked ? `<div class="small dim" id="f-pay-unchecked">Not compared now: ${
    esc(p.mismatch_not_checked)}.</div>` : ''}
      ${m.difference_kg !== undefined ? `
        <div class="pay-mismatch">
          <div class="small">sensor − robot =
            <span class="tag ${big ? 'warn' : 'ok'}">${kg(m.difference_kg)}</span></div>
          ${m.consequence ? `<div class="small dim" style="margin-top:6px">${esc(m.consequence)}</div>` : ''}
          ${m.how_to_fix ? `<div class="small faint" style="margin-top:6px"><b>fix:</b> ${esc(m.how_to_fix)}</div>` : ''}
        </div>` : ''}
      ${p.note ? `<div class="small faint" style="margin-top:10px">${esc(p.note)}</div>` : ''}`;
  } catch (e) { root.querySelector('#f-pay').innerHTML = `<div class="small">${esc(e.message)}</div>`; }

  try {
    const st = await api.get('/api/v1/force/strategies');
    root.querySelector('#f-strat').innerHTML = strategiesHtml(st);
  } catch (e) { root.querySelector('#f-strat').textContent = e.message; }

  // The gateway takes {state: 0|1}; this used to send {enable}, which the
  // gateway refused every time, so the buttons never worked.
  const activate = async (on) => {
    if (!on && !await dialog({
      title: 'Deactivate the force sensor?',
      body: '<p>Force guards, constant-force control and compliance stop '
        + 'working while the sensor is off. Programs that rely on them will '
        + 'not notice.</p>',
      confirmLabel: 'Deactivate', danger: true,
    })) return;
    api.post('/api/v1/force/activate', { state: on ? 1 : 0, confirm: true })
      .then(() => { log(`force sensor ${on ? 'activated' : 'deactivated'}`, 'ok'); refreshFt(); },
            (e) => fail(log, toast, `activate: ${e.message}`));
  };
  root.querySelector('#f-on').onclick = () => activate(true);
  root.querySelector('#f-off').onclick = () => activate(false);

  // Zero needs confirm=true; sending {} was refused every time.
  root.querySelector('#f-zero').onclick = async () => {
    if (!await dialog({
      title: 'Zero the force sensor?',
      body: '<p>The current reading becomes zero. Do it with the tool hanging '
        + 'free, nothing touching it, and the arm still. Anything pressing on '
        + 'the tool now is baked into every later reading.</p>',
      confirmLabel: 'Zero now',
    })) return;
    api.post('/api/v1/force/zero', { confirm: true })
      .then(() => { log('force sensor zeroed', 'ok'); refreshFt(); },
            (e) => fail(log, toast, e.message));
  };
}

// Manufacturer codes from the Fairino SDK manual (FT_SetConfig).
const FT_MAKERS = {
  17: 'Kunwei', 19: 'Aerospace 11th Academy', 20: 'ATI', 21: 'Zhongke MiDot',
  22: 'Weihang Minxin', 23: 'NBIT', 24: 'XJC', 26: 'NSR',
};

const SENSOR_FIELD_WORDS = {
  company: 'Maker code', device: 'Device code',
  softversion: 'Software version code', bus: 'Bus code',
};

function sensorConfigHtml(c) {
  const v = Array.isArray(c.sensor) ? c.sensor : null;
  if (!v) return `<span class="small">${esc(c.sensor?.unavailable || 'not reported')}</span>`;
  // Label with the gateway's own field list. The manual documents a leading
  // sensor number as well; when it is there, drop it.
  const fields = c.sensor_fields || ['company', 'device', 'softversion', 'bus'];
  const vals = v.length === fields.length + 1 ? v.slice(1) : v;
  const rows = fields.map((k, i) => {
    let extra = '';
    if (k === 'company' && FT_MAKERS[vals[i]]) {
      extra = ` <span class="faint">${esc(FT_MAKERS[vals[i]])}, per the SDK manual's list</span>`;
    }
    return `<dt title="${esc(k)}">${esc(SENSOR_FIELD_WORDS[k] || k)}</dt><dd>${esc(vals[i] ?? '—')}${extra}</dd>`;
  }).join('');
  return `<dl class="kv">${rows}</dl>`;
}

/** The sensor's mounting frame and the frame its numbers are expressed in.
 *
 * Two settings that are easy to mix up, and neither can be read back from
 * the controller, so this shows what the gateway itself last wrote. With no
 * teach pendant at the cell this card is the only place to set them. */
async function sensorFrame(host, api, log, toast, changed) {
  let f;
  try {
    f = await api.get('/api/v1/force/frame');
  } catch (e) {
    host.innerHTML = `<div class="small">${e.status === 404
      ? 'This gateway is too old for the sensor frame page (needs GET /force/frame).'
      : esc(e.message)}</div>`;
    return;
  }
  const ref = f.reference || {};
  const when = (ts) => (ts ? new Date(ts * 1000).toLocaleString() : '');
  const sensors = f.sensor_frames || [];
  const used = new Set(sensors.map((r) => r.slot));
  const firstFree = [10, 11, 12, 13, 14, 15, 9, 8].find((n) => !used.has(n) && n !== f.active_tool) || 10;
  host.innerHTML = `
    <div class="grid cols-2">
      <div>
        <h3 class="sub">Reference frame <span class="faint small">FT_SetRCS</span></h3>
        <p class="small dim">Which axes force readings and force control (FT_Control,
          FT_Guard, FT_FindSurface) use. <b>Tool</b>: the axes turn with the tool, so
          "press along Z" always means along the tool. <b>Base</b>: the axes stay
          fixed to the robot base.</p>
        <div class="row">
          <div class="seg" id="ff-ref" role="group" aria-label="Reference frame">
            <button data-ref="tool" aria-pressed="${ref.frame === 'tool'}" data-cmd="1">Tool</button>
            <button data-ref="base" aria-pressed="${ref.frame === 'base'}" data-cmd="1">Base</button>
          </div>
          <span class="small ${ref.known ? '' : 'warn-text'}">${ref.known
            ? `set to <b>${esc(ref.frame)}</b> by ${esc(ref.set_by || '?')}, ${esc(when(ref.set_at))}`
            : 'unknown: the controller cannot report it'}</span>
        </div>
        ${ref.known ? '' : `<div class="small faint" style="margin-top:6px">${esc(ref.why || '')}</div>`}
      </div>
      <div>
        <h3 class="sub">Sensor mounting <span class="faint small">a tool slot of type "sensor"</span></h3>
        <p class="small dim">Where the sensor's measuring point sits relative to the flange,
          and how far it is turned about the flange axis. Payload identification
          is told which slot this is.</p>
        ${sensors.length ? `<table class="ff-table"><thead><tr>
            <th>slot</th><th>offset mm</th><th>turned</th><th>mounted</th><th>written</th></tr></thead>
          <tbody>${sensors.map((r) => `<tr>
            <td>${r.slot}${r.slot === f.active_tool ? ' <span class="tag warn">active tool</span>' : ''}</td>
            <td class="mono">${r.offset.slice(0, 3).map((v) => Number(v).toFixed(1)).join(', ')}</td>
            <td class="mono">${Number(r.mount_angle_deg ?? 0).toFixed(1)}°</td>
            <td>${esc(r.install)}</td>
            <td class="small faint">${esc(r.written_by || '')} ${esc(when(r.written_at))}</td></tr>`).join('')}
          </tbody></table>`
          : '<div class="small faint">No sensor frame written through this gateway yet. '
            + 'One set on a teach pendant or the web app does not show here.</div>'}
        <details style="margin-top:10px"><summary class="small">Write a sensor frame</summary>
          <div class="form-grid" style="margin-top:8px">
            <label>Slot <input id="ff-slot" type="number" min="1" max="15" value="${firstFree}"></label>
            <label>Height above flange, mm <input id="ff-z" type="number" step="0.1" value="0"></label>
            <label>Turned about the flange axis, ° <input id="ff-rz" type="number" step="0.5" value="0"></label>
            <label>Mounted <select id="ff-install">
              <option value="0">on the robot end</option><option value="1">outside the robot</option></select></label>
          </div>
          <div class="small warn-text" style="margin:8px 0">Writing a tool slot can make it the
            ACTIVE tool (seen on the FR20): jogging then works around the sensor, not your
            tool. The console offers to put your tool back afterwards.</div>
          <button class="btn btn-sm" id="ff-write" data-cmd="1">Write sensor frame</button>
        </details>
      </div>
    </div>`;

  host.querySelectorAll('#ff-ref button').forEach((b) => {
    b.onclick = async () => {
      const frame = b.dataset.ref;
      if (ref.known && ref.frame === frame) return;
      if (!await dialog({
        title: `Use the ${frame} frame for force?`,
        body: `<p>Force readings and every force-control command will use the
          <b>${frame}</b> frame's axes. A force program written for the other
          frame would push along a different direction.</p>`,
        confirmLabel: `Use ${frame} frame`, danger: true,
      })) return;
      try {
        await api.put('/api/v1/force/reference', { frame, confirm: true });
        log(`force reference frame: ${frame}`, 'ok');
        sensorFrame(host, api, log, toast, changed);
        if (changed) changed();
      } catch (e) { fail(log, toast, `reference frame: ${e.message}`); }
    };
  });

  host.querySelector('#ff-write').onclick = async () => {
    const slot = parseInt(host.querySelector('#ff-slot').value, 10);
    const z = parseFloat(host.querySelector('#ff-z').value) || 0;
    const rz = parseFloat(host.querySelector('#ff-rz').value) || 0;
    const install = parseInt(host.querySelector('#ff-install').value, 10);
    if (!(slot >= 1 && slot <= 15)) { toast('Slot must be 1 to 15', 'err'); return; }
    // Remember the working tool so it can be put back if the write
    // makes the sensor slot active.
    let before = null;
    try { before = await api.get('/api/v1/frames/tool'); } catch { /* best effort */ }
    if (before && before.active === slot) {
      toast(`Tool ${slot} is your active tool. Pick another slot for the sensor.`, 'err', true);
      return;
    }
    if (!await dialog({
      title: `Write sensor frame to slot ${slot}?`,
      body: `<p>Slot ${slot} becomes a <b>sensor</b> frame: ${z} mm above the flange,
        turned ${rz}°. Whatever slot ${slot} held is replaced.</p>`,
      confirmLabel: 'Write', danger: true,
    })) return;
    let r;
    try {
      r = await api.put(`/api/v1/frames/tool/${slot}`, {
        offset: [0, 0, z, 0, 0, rz], frame_type: 1, install, confirm: true,
      });
    } catch (e) { fail(log, toast, `sensor frame: ${e.message}`); return; }
    log(`sensor frame written to slot ${slot}`, 'ok');
    const nowActive = r.active_tool_after;
    if (before && before.offset && nowActive === slot && before.active !== slot) {
      const keep = await dialog({
        title: `Slot ${slot} is now the active tool`,
        body: `<p>The write made the sensor frame the active tool, so jogging now
          works around the sensor. Put tool ${before.active}
          (${before.offset.map((v) => Number(v).toFixed(1)).join(', ')}) back as
          the active tool by writing it again?</p>`,
        confirmLabel: `Put tool ${before.active} back`,
      });
      if (keep) {
        try {
          await api.put(`/api/v1/frames/tool/${before.active}`, {
            offset: before.offset.map(Number), frame_type: 0, install: 0, confirm: true,
          });
          log(`tool ${before.active} is the active tool again`, 'ok');
        } catch (e) { fail(log, toast, `put tool back: ${e.message}`); }
      } else {
        toast(`Slot ${slot} (sensor) is the active tool`, 'warn', true);
      }
    }
    sensorFrame(host, api, log, toast, changed);
    if (changed) changed();
  };
}

// --- Capabilities --------------------------------------------------------

async function capabilities(root, api, log, toast) {
  root.innerHTML = card('Controller capabilities',
    '<div id="cap-body" class="dim">probing…</div>',
    '<span class="spacer"></span><span class="small dim" id="cap-sum"></span>'
    + '<button class="btn btn-sm btn-ghost" id="cap-refresh" data-cmd="1">re-probe</button>');
  try {
    const c = await api.capabilities();
    root.querySelector('#cap-sum').textContent =
      `${c.available}/${c.total} available · ${c.absent} absent · ${c.unknown} unknown`;
    const body = root.querySelector('#cap-body');
    body.className = 'grid cols-3';
    body.innerHTML = Object.entries(c.groups).map(([group, feats]) => card(group,
      `<table class="cap-table"><tbody>${Object.entries(feats).map(([name, f]) => {
        const cls = f.state === 'available' ? 'ok' : f.state === 'absent' ? 'bad' : 'warn';
        return `<tr><td style="text-align:left">${esc(name)}</td>
          <td class="small faint mono" style="text-align:left">${esc(f.method || '')}</td>
          <td><span class="tag ${cls}">${f.state}</span></td></tr>`;
      }).join('')}</tbody></table>`)).join('');

    // The gateway's own vocabulary for the three states is worth repeating
    // verbatim: 'unknown' is NOT evidence a feature is missing.
    const note = document.createElement('div');
    note.className = 'banner warn';
    note.style.marginTop = '14px';
    note.innerHTML = `<svg viewBox="0 0 17 17"><use href="#i-caps"/></svg><span class="small">`
      + Object.entries(c.states)
        .map(([k, v]) => `<b>${esc(k)}</b> — ${esc(v)}`).join('<br>') + '</span>';
    root.append(note);
    if (c.not_covered?.length) {
      const box = document.createElement('div');
      box.style.marginTop = '14px';
      box.innerHTML = card('Not covered by this gateway', notCoveredHtml(c.not_covered));
      root.append(box);
    }
    root.querySelector('#cap-refresh').onclick = async () => {
      try {
        await api.post('/api/v1/capabilities/refresh', {});
        log('capabilities re-probed', 'ok');
        capabilities(root, api, log, toast);
      } catch (e) { fail(log, toast, `re-probe: ${e.message}`); }
    };
    document.dispatchEvent(new CustomEvent('fws-sync'));
  } catch (e) {
    root.querySelector('#cap-body').textContent = e.message;
    log(`capabilities: ${e.message}`, 'err');
  }
}

// --- Controller ----------------------------------------------------------

/** Every reading of the Controller page, as rows. The Diagnose overview
 * reads through this too, so it cannot call a reading fine that it never
 * asked for. `powerUpQuery` is the Controller page's own slow read of the
 * power-up setting; without it the report is the quick one. */
async function controllerPageRows(api, powerUpQuery = '') {
  const get = (path) => api.get(path).catch(() => null);
  const [firmware, health, heartbeat, force, watchdog, powerUp, updates,
    packages, install, model] = await Promise.all([
    get('/api/v1/system/firmware'), get('/api/v1/system/health'),
    get('/api/v1/safety/heartbeat'), get('/api/v1/force/control'),
    get('/api/v1/safety/controller-watchdog'),
    get(`/api/v1/robot/power-up${powerUpQuery}`),
    get('/api/v1/system/updates'), get('/api/v1/system/updates/packages'),
    get('/api/v1/system/updates/install'),
    // A refused model is an answer too: the 404 says why (modelAnswer).
    api.get('/api/v1/model').catch(modelAnswer)]);
  return controllerRows({ firmware, health, heartbeat, force, watchdog, model })
    .concat(powerUpRows(powerUp), updateRows(updates, packages, install));
}

async function controller(root, api, log) {
  root.innerHTML = card('Controller',
    '<div id="ctl-body" class="dim">reading…</div>',
    '<span class="spacer"></span>'
    + '<button class="btn btn-sm btn-ghost" id="ctl-bundle" '
    + 'title="One zip for a bug report: health, firmware, status, faults, the '
    + 'configuration with secrets struck out, and the last audit lines">'
    + 'support bundle</button>'
    + '<button class="btn btn-sm btn-ghost" id="ctl-powerup" '
    + 'title="Reads whether the controller loads a program at power-up. It '
    + 'downloads the controller\'s user data package, about 15 s. Read-only; '
    + 'refused while a program runs.">read power-up setting</button>'
    + '<button class="btn btn-sm btn-ghost" id="ctl-refresh">'
    + '<svg viewBox="0 0 17 17"><use href="#i-reset"/></svg>refresh</button>')
    + card('Safety settings on the controller',
      '<div id="ctl-safety" class="dim">reading…</div>',
      '<span class="spacer"></span><span class="tag">read-only</span>');
  const safety = async () => {
    const host = root.querySelector('#ctl-safety');
    try {
      host.innerHTML = safetyHtml(await api.get('/api/v1/safety/settings'), forPeople);
      host.className = '';
    } catch (e) {
      host.className = 'dim';
      host.textContent = `The safety settings could not be read: ${e.message}`;
    }
  };
  const refresh = async (powerUpQuery = '') => {
    safety();
    const rows = await controllerPageRows(api, powerUpQuery);
    const groups = [...new Set(rows.map((r) => r.group))];
    const body = root.querySelector('#ctl-body');
    body.className = 'grid cols-3';
    body.innerHTML = groups.map((g) => card(g, `<table class="cap-table ctl-table"><tbody>${
      rows.filter((r) => r.group === g).map((r) => `<tr>
        <td style="text-align:left">${esc(r.label)}
          ${r.detail ? moreHtml(r, esc(forPeople(r.detail)), 'small faint') : ''}</td>
        <td style="text-align:right"><span class="tag ${r.tone}">${esc(r.value)}</span></td>
      </tr>`).join('')}</tbody></table>`)).join('');
    log('controller card read', 'ok');
  };
  root.querySelector('#ctl-refresh').onclick = () => refresh();
  const pu = root.querySelector('#ctl-powerup');
  pu.onclick = async () => {
    pu.disabled = true;
    pu.textContent = 'reading… (about 15 s)';
    try { await refresh('?read_settings=true'); } finally {
      pu.disabled = false;
      pu.textContent = 'read power-up setting';
    }
  };
  const bundle = root.querySelector('#ctl-bundle');
  bundle.onclick = async () => {
    bundle.disabled = true;
    bundle.textContent = 'collecting…';
    try {
      const stamp = new Date().toISOString().slice(0, 19).replace(/[-:T]/g, '');
      saveBlob(`fws-support-${stamp}.zip`,
        await api.getBlob('/api/v1/system/support-bundle'));
      log('support bundle saved', 'ok');
    } catch (err) {
      log(err.status === 404
        ? 'support bundle: this gateway is older than the bundle (fairino-fws #62)'
        : `support bundle: ${err.message}`, 'err');
    } finally {
      bundle.disabled = false;
      bundle.textContent = 'support bundle';
    }
  };
  refresh();
  controller.refresh = refresh;
}

// --- Diagnose overview ---------------------------------------------------

/** A row's detail, with its long list (`more`) one tap away. It was a
 * hover title, and a touch pendant has no hover. */
function moreHtml(r, inner, cls) {
  if (!r.more) return `<div class="${cls}">${inner}</div>`;
  return `<details class="${cls} more-list"><summary>${inner}</summary>
    <div class="mono">${esc(r.more)}</div></details>`;
}

/** Readings that stop the arm when nothing else does: a link that drops
 * mid-move is the case they exist for. */
const ACTION_NOW = new Map([
  ['Controller comms-loss stop', 'Decide whether the controller should stop '
    + 'the arm by itself when the gateway link drops, and test it on the robot.'],
  ['Program heartbeat', 'Decide whether running programs should stop when '
    + 'the gateway goes quiet, and test it on the robot.'],
]);
/** Readings to look at once per cell, then they hold. */
const CHECK_ONCE = new Set(['Loads a program at power-up',
  'Inputs that can start the arm', 'Robot software', 'Arm model']);

/** The force strategies as a person reads them: what each one is for and
 * the Lua call that does it. The gateway's own answer stays one tap away.
 * Pure. */
export function strategiesHtml(st) {
  const words = (k) => k.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());
  const rows = Object.entries(st.strategies_in_lua || {});
  const sentence = (t) => (t ? `${t[0].toUpperCase()}${t.slice(1)}${/[.!?]$/.test(t) ? '' : '.'}` : '');
  return `
    <p style="margin:0 0 8px">${esc(sentence(st.principle))} So there is no
      button for them here: write the call into a program, and set the sensor
      up with the cards above.</p>
    ${rows.length ? `<div class="scroll"><table>
      <thead><tr><th style="text-align:left">To do this</th>
        <th style="text-align:left">Call this in the program</th></tr></thead>
      <tbody>${rows.map(([k, v]) => `<tr><td style="text-align:left">${esc(words(k))}</td>
        <td style="text-align:left" class="mono">${esc(v)}</td></tr>`).join('')}</tbody>
    </table></div>` : ''}
    ${Object.entries(st.argument_order_conflicts || {}).map(([fn, c]) => `
      <div class="banner warn small" style="margin-top:8px"><span><b>${esc(fn)}</b> takes
        ${esc((c.swapped || []).join(' and '))} in a different order in a program
        than over the SDK. In a program: <span class="mono">${esc(fn)}(${
  esc((c.lua_order || []).join(', '))})</span>. ${esc(c.consequence || '')}</span></div>`).join('')}
    <details class="small" style="margin-top:8px"><summary>The gateway's full
      answer</summary><pre class="jsonview">${esc(JSON.stringify(st, null, 2))}</pre></details>`;
}

/** The attention rows in three levels, worst first: what needs an action,
 * what to check once, and what is for information. A bad reading is always
 * an action. Pure. */
export function rankAttention(rows) {
  const now = [], once = [], info = [];
  for (const r of rows) {
    const todo = ACTION_NOW.get(r.label);
    if (r.tone === 'bad' || todo) now.push(todo ? { ...r, todo } : r);
    else if (CHECK_ONCE.has(r.label) || CHECK_ONCE.has(r.group)) once.push(r);
    else info.push(r);
  }
  return [['Needs action', now], ['Check once', once], ['For information', info]];
}

/** What needs attention, in one list: the current fault, then every reading
 * of the Controller page that is bad, a warning, or not reported. It reads
 * what the Controller page reads and decides nothing itself. */
async function overview(root, api, log) {
  root.innerHTML = `
    <div class="grid cols-2" style="align-items:start">
      ${card('Needs attention', '<div id="ov-list" class="dim">reading…</div>',
    '<span class="spacer"></span><span class="small faint" id="ov-when"></span>'
    + '<button class="btn btn-sm btn-ghost" id="ov-refresh">'
    + '<svg viewBox="0 0 17 17"><use href="#i-reset"/></svg>refresh</button>')}
      <div class="grid">
      ${card('Current fault', '<div id="ov-fault" class="dim">reading…</div>',
    '<span class="spacer"></span><a class="small" href="#faults">Faults and the code table</a>')}
    <div class="card">
      <h2>Recent faults
        <span class="spacer"></span>
        <span class="small faint">the faults a controller log was kept
          for, newest first</span></h2>
      <div id="ov-recent" class="dim">reading…</div>
    </div>
      </div>
    </div>`;
  // What a main/sub code means, read once. A code the table does not hold
  // is shown without a meaning, never with a guessed one.
  let meanings = null;
  const meaningOf = async () => {
    if (meanings) return meanings;
    try {
      const r = await api.get('/api/v1/errors/faults');
      meanings = new Map((r.faults || []).map((f) => [f.code, f]));
    } catch { meanings = new Map(); }
    return meanings;
  };
  const ago = (t) => {
    const s = Date.now() / 1000 - t;
    if (!(s >= 0)) return '';
    if (s < 90) return `${Math.round(s)} s ago`;
    if (s < 5400) return `${Math.round(s / 60)} min ago`;
    if (s < 129600) return `${Math.round(s / 3600)} h ago`;
    return `${Math.round(s / 86400)} days ago`;
  };
  const recent = async () => {
    const el = root.querySelector('#ov-recent');
    let r = null;
    try { r = await api.faultLogs(); } catch (err) {
      if (err.status !== 404) {
        el.className = '';
        el.innerHTML = `<span class="tag warn">not reported</span>
          <span class="small dim">${esc(err.message)}</span>`;
        return;
      }
    }
    el.className = '';
    const logs = (r && r.logs) || [];
    if (!r || !logs.length) { el.innerHTML = faultLogsHtml(r); return; }
    const known = await meaningOf();
    // A fault whose log is still waiting has no row. Said first, or the
    // first row reads as the newest fault.
    el.innerHTML = `${faultLogNotes(r)}<div class="scroll ov-recent"><table>
      <thead><tr><th style="text-align:left">Fault</th>
        <th style="text-align:left">Meaning</th>
        <th style="text-align:left">When</th><th>Log</th></tr></thead>
      <tbody>${logs.map((l) => {
    const f = known.get(l.fault);
    return `<tr class="clickable" data-open-faults="1" title="Open Faults to read the kept log">
        <td style="text-align:left" class="mono">${esc(l.fault || 'manual')}</td>
        <td style="text-align:left">${f ? esc(f.description)
    : l.fault ? '<span class="faint">not in the fault table</span>'
      : '<span class="faint">fetched by hand</span>'}
          ${l.reason ? `<div class="small faint">${esc(l.reason)}</div>` : ''}</td>
        <td style="text-align:left;white-space:nowrap" class="small">${
    l.fault_at ? `${esc(new Date(l.fault_at * 1000).toLocaleString())}
          <div class="faint">${esc(ago(l.fault_at))}</div>` : '<span class="faint">time not kept</span>'}</td>
        <td class="small num" style="white-space:nowrap">${Number(l.lines) || 0} line${l.lines === 1 ? '' : 's'}</td>
      </tr>`;
  }).join('')}</tbody></table></div>`;
    for (const tr of el.querySelectorAll('[data-open-faults]')) {
      tr.onclick = () => { location.hash = '#faults'; };
    }
  };
  const refresh = async () => {
    const [all, fault] = await Promise.all([
      controllerPageRows(api), currentFault(api).catch(() => null)]);
    const rows = attentionRows(all);
    const list = root.querySelector('#ov-list');
    list.className = '';
    const row = (r, level) => `<div class="check-row ${r.tone} ov-${level}">
            <i class="check-mark" aria-hidden="true"></i>
            <b>${esc(r.label)}</b>
            <span class="check-proof">${esc(r.value)}</span></div>
          ${r.todo ? `<div class="small check-sub"><b>${esc(r.todo)}</b></div>` : ''}
          ${r.detail ? moreHtml(r, `${esc(r.group)}: ${esc(forPeople(r.detail))}`, 'small dim check-sub')
    : `<div class="small faint check-sub">${esc(r.group)}</div>`}`;
    const levels = rankAttention(rows);
    list.innerHTML = rows.length
      ? `<p class="small dim" style="margin:0 0 8px">${rows.length === 1
        ? '1 reading' : `${rows.length} readings`} on the
           <a href="#controller">Controller page</a> ${rows.length === 1 ? 'is' : 'are'}
           not as ${rows.length === 1 ? 'it' : 'they'} should be, or did not arrive.
           ${levels[0][1].length} need${levels[0][1].length === 1 ? 's' : ''} an action.</p>`
        + levels.filter(([, rs]) => rs.length).map(([title, rs]) => {
          const level = ['now', 'once', 'info'][levels.findIndex(([t]) => t === title)];
          return `<h3 class="ov-level">${esc(title)}</h3>${
            rs.map((r) => row(r, level)).join('')}`;
        }).join('')
      : '<p class="small dim" style="margin:0">Every reading of the Controller '
        + 'page arrived and none is a warning. This list covers those readings '
        + 'only, not the cell.</p>';
    const f = root.querySelector('#ov-fault');
    f.className = '';
    f.innerHTML = fault === null
      ? '<span class="tag warn">not reported</span> <span class="small dim">The '
        + 'gateway did not answer for the fault state, so it is unknown.</span>'
      : fault.faulted ? faultHtml(fault)
        : '<span class="tag">no fault</span>';
    root.querySelector('#ov-when').textContent =
      `read ${new Date().toLocaleTimeString()}`;
    await recent();
    log('diagnose overview read', 'ok');
  };
  root.querySelector('#ov-refresh').onclick = refresh;
  refresh();
  overview.refresh = refresh;
}

// --- Audit ---------------------------------------------------------------

async function audit(root, api, log, toast) {
  root.innerHTML = card('Audit trail',
    `<div class="scroll" style="max-height:540px"><table>
      <thead><tr><th style="text-align:left">Time</th><th style="text-align:left">Action</th>
      <th style="text-align:left">Detail</th></tr></thead>
      <tbody id="audit-rows"></tbody></table></div>`,
    `<span class="spacer"></span><button class="btn btn-sm btn-ghost" id="audit-refresh">
      <svg viewBox="0 0 17 17"><use href="#i-reset"/></svg>refresh</button>`);

  const refresh = async () => {
    try {
      const r = await api.events(200);
      root.querySelector('#audit-rows').innerHTML = (r.events || []).map((e) => {
        // Events are flat: {seq, ts, action, actor, ...detail}. Show the
        // detail keys only; the envelope has its own columns.
        const { seq, ts, action, actor, ...detail } = e;
        return `
        <tr><td class="mono small">${esc(ts ? new Date(ts * 1000).toLocaleString() : '—')}</td>
        <td class="mono small">${esc(action || '')}<div class="faint">${esc(actor || '')}</div></td>
        <td class="small dim mono">${esc(JSON.stringify(detail))}</td></tr>`;
      }).join('')
        || `<tr><td colspan="3">${empty('i-inbox', 'no events recorded yet')}</td></tr>`;
    } catch (e) { log(`audit: ${e.message}`, 'err'); }
  };
  root.querySelector('#audit-refresh').onclick = refresh;
  refresh();
  audit.refresh = refresh;
}

export const PANELS = {
  overview, faults, programs, io, force, drives, capabilities, controller,
  audit,
};
