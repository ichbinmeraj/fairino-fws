// Hand-guided paths: the card on the Teach tab, under Hand-guide.
//
// One button starts hand-guiding and tells the controller to record the
// path the hand takes. The controller keeps the recording; the gateway
// keeps a coarser copy that it shows here and checks before a replay.
// Play runs the controller's own recording from its start.
//
// Every refusal and every confirmation text on this card is the gateway's.
// Stopping a recording is never gated, so that button carries no data-cmd.

import { ApiError } from './api.js';
import { enterGuide } from './handguide.js';
import { block, confirmGateway, esc } from './ui.js';

const say = (e) => {
  const d = e && e.body && e.body.detail;
  if (d && typeof d === 'object' && d.message) return d.message;
  return (e && e.message) || String(e);
};

const clock = (s) => {
  const n = Math.max(0, Math.round(s));
  return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, '0')}`;
};

/** At most `max` joint rows from the gateway's samples ([t, j1..j6]). */
export function previewPoints(samples, max = 60) {
  const rows = samples || [];
  if (!rows.length) return [];
  const step = Math.max(1, Math.ceil(rows.length / max));
  const out = [];
  for (let i = 0; i < rows.length; i += step) out.push(rows[i].slice(1, 7));
  const last = rows[rows.length - 1].slice(1, 7);
  if (out[out.length - 1].join() !== last.join()) out.push(last);
  return out;
}

/**
 * What stands between a recorded path and Play, in the order a person would
 * fix it, from the gateway's own answers: the workflow policy, the
 * hand-guide state (for the mode) and the path's `now`. Each entry is
 * {code, message}. An answer that is missing is not reported as a blocker:
 * the gateway still decides when Play is pressed.
 */
/** The banner shown while the gateway follows a replay. Measured on the
 * FR20: the controller answered no command, stops included, until the
 * replay ended. So this never says that Stop works. */
export function replayBanner(r) {
  if (!r) return '';
  const silent = r.controller_answers === false;
  const text = `REPLAYING ${r.name} for ${clock(r.for_s)}. `
    + (silent ? 'The controller is NOT answering commands: Stop from this '
      + 'panel does not reach it. ' : 'Stop from this panel may not reach '
      + 'the controller. ')
    + 'Use the E-stop or the pendant to stop the arm.'
    + (r.stop_asked ? ' A stop was sent and the program has not been seen '
      + 'to end.' : '');
  return `<div class="banner ${silent || r.stop_asked ? 'danger' : 'warn'}">
      <svg viewBox="0 0 17 17"><use href="#i-fault"/></svg>
      <span class="small">${esc(text)}</span></div>`;
}

const ago = (s) => (s == null ? '' : s < 120
  ? `${Math.round(s)} s ago` : s < 7200
    ? `${Math.round(s / 60)} min ago`
    : `${Math.round(s / 3600)} h ago`);

/** What the controller's own status carries as the global speed, in words
 * (gs.reported), and what the gateway made of it. It is said beside the
 * speed and no sum is done with it: the gateway never takes it as the
 * speed. Where it was measured to follow the speed that is set, the gateway
 * compares the two (reported.agrees), and says why when it did not
 * (reported.not_compared). */
function reportedLine(gs) {
  const rep = gs && gs.reported;
  if (!rep) return '';
  const said = (v) => (v == null ? 'nothing' : String(+Number(v).toFixed(3)));
  const stale = rep.fresh ? ''
    : ` in status that is ${rep.age_s == null ? 'not fresh'
      : `${Math.round(rep.age_s)} s old`}`;
  let made;
  if (rep.agrees === true) {
    made = '; the automatic-mode value agrees with the speed set.';
  } else if (rep.agrees === false) {
    made = '.';                     // gs.why names both values already
  } else if (rep.agrees === undefined && rep.not_compared === undefined) {
    // A gateway from before the comparison.
    made = '; whether that is the global speed is not confirmed.';
  } else if (gs.known && rep.not_compared) {
    made = `; not compared with the speed set: ${rep.not_compared}.`;
  } else {
    made = '; the gateway does not take that as the speed.';
  }
  return ` The controller's status reads ${said(rep.speed_scale_auto)} for `
    + `automatic mode and ${said(rep.speed_scale_manual)} for manual mode`
    + `${stale}${made}`;
}

/** What the card says about the global speed and the replay it gives.
 * MEASURED on the FR20: Play's percentage multiplies the global speed, and
 * the gateway only knows the value last set through it, and that only
 * while it has kept the controller in view since and the controller's own
 * status does not say another speed (gs.why says when not). */
export function speedLine(gs, playPct, durationS) {
  const reported = reportedLine(gs);
  if (!gs || !gs.known) {
    const last = gs && gs.last_set;
    if (last && last.percent != null) {
      // Set from here once, and not vouched for now: no sums with it.
      return `unknown. ${gs.why || ''} It was last set from here to `
        + `${last.percent}% (${ago(last.age_s)}). Set it again before `
        + `Play: the replay percentage multiplies it.${reported}`;
    }
    return 'not set from here yet, so unknown. Set it before Play: the '
      + `replay percentage multiplies it.${reported}`;
  }
  const age = ago(gs.age_s);
  // The caution holds wherever the controller's status was not compared.
  const agreed = !!(gs.reported && gs.reported.agrees === true);
  let out = `last set from here: ${gs.percent}% (${age})`
    + (agreed ? '.' : '; the pendant can have changed it.');
  if (playPct && durationS) {
    const eff = playPct * gs.percent / 100;
    const took = durationS * 100 / playPct * 100 / gs.percent;
    out += ` Play at ${playPct}% moves the arm at ${+eff.toFixed(2)}% of the `
      + `recorded speed and takes about ${clock(took)}.`;
  }
  return out + reported;
}

export function playBlockers(policy, guide, now) {
  const out = [];
  if (policy && policy.goto_enabled === false) {
    out.push({ code: 'goto', message: 'Go-to is switched off on the gateway, '
      + 'so Play and Go to start are refused. Switch it on first.' });
  }
  if (guide && guide.session) {
    out.push({ code: 'guiding', message: 'The arm is in hand-guide mode. '
      + 'Stop hand-guiding first.' });
  }
  if (guide && 'mode' in guide && guide.mode !== 'auto') {
    out.push({ code: 'mode', message: 'Play and Go to start need AUTO mode, '
      + `and the mode is ${guide.mode === 'manual' ? 'MANUAL' : 'not known'}. `
      + 'Switch to AUTO on Operate once the cell is clear.' });
  }
  if (now && now.known && !now.at_start) {
    out.push({ code: 'start', message: `The arm is ${now.error_deg}° from the `
      + 'start of this path. Press Go to start; it is one joint move and '
      + 'does not go around anything.' });
  }
  return out;
}

/**
 * Mount the card. `onGuide` is called when hand-guiding was switched by
 * this card, `goToStart(pose, speed)` runs the page's go-to move, and
 * `onSaved` is called after a path (and its start pose) was saved.
 */
export function pathRecordCard(host, api, log, toast,
  { onGuide, goToStart, onSaved, switchGoto } = {}) {
  host.innerHTML = `
    <h2>Record and replay a hand-guided path
      <span class="tag" id="pr-tag">checking…</span>
      <span class="spacer"></span>
      <span class="small faint" id="pr-sub"></span></h2>
    <div class="field-row" style="margin-top:0;align-items:center">
      <button class="btn btn-primary" id="pr-rec" data-cmd="1">Record by hand</button>
      <button class="btn btn-danger" id="pr-finish" hidden>Stop recording</button>
      <label class="small dim" id="pr-name-wrap">name
        <input id="pr-name" class="mono" placeholder="next free"
               maxlength="24" style="width:130px"></label>
    </div>
    <div class="field-row" style="align-items:center" id="pr-play-row">
      <label class="small dim">path
        <select id="pr-pick" style="min-width:190px"></select></label>
      <button class="btn btn-sm" id="pr-preview">Preview in 3D</button>
      <button class="btn btn-sm" id="pr-start" data-cmd="1">Go to start</button>
      <label class="small dim">speed
        <select id="pr-speed">
          <option value="25">25%</option>
          <option value="50">50%</option>
          <option value="100">100% (as recorded)</option>
        </select></label>
      <button class="btn btn-primary" id="pr-play" data-cmd="1">Play</button>
      <button class="btn btn-sm btn-ghost" id="pr-del" data-cmd="1">delete</button>
    </div>
    <div class="field-row" style="align-items:center;margin-top:8px">
      <label class="small dim">robot global speed %
        <input id="pr-gs" class="mono" type="number" min="1" max="100"
               step="1" style="width:70px"></label>
      <button class="btn btn-sm" id="pr-gs-set" data-cmd="1">Set</button>
      <span class="small dim" id="pr-gs-now"></span>
    </div>
    <div id="pr-replaying" style="margin-top:8px"></div>
    <div class="small dim" id="pr-now" style="margin-top:8px"></div>
    <div id="pr-why" style="margin-top:8px"></div>
    <div class="small faint" style="margin-top:8px">Record by hand makes the
      arm compliant and records until you stop; it needs MANUAL mode. Play
      runs the controller's recording by itself from the start of the path;
      it needs AUTO mode, go-to switched on, and the arm at the start. The
      preview and the checks use the gateway's copy, which is coarser than
      the recording. Play multiplies the robot's global speed. While a
      replay runs the controller may not answer Stop from this panel: only
      the E-stop or the pendant stops it.</div>`;
  const $ = (s) => host.querySelector(s);
  let state = null;
  let picked = null;       // the selected path, with samples and `now`
  let busy = false;
  let policy = null;       // the gateway's workflow policy, when readable
  let guideState = null;   // the gateway's hand-guide answer, for the mode

  const sync = () => document.dispatchEvent(new CustomEvent('fws-sync'));

  const paintNow = () => {
    const has = !!picked;
    let changed = false;
    for (const id of ['#pr-start', '#pr-play', '#pr-del']) {
      changed = block($(id), has ? '' : 'Record a path first') || changed;
    }
    $('#pr-preview').disabled = !has;
    if (!has) {
      $('#pr-now').textContent = ''; $('#pr-why').innerHTML = '';
      if (changed) sync();
      return;
    }
    const n = picked.now || {};
    const where = !n.known ? 'arm position not known'
      : n.at_start ? 'arm is at the start'
        : `arm is ${n.error_deg}° from the start — use Go to start`;
    $('#pr-now').textContent =
      `${picked.name}: ${clock(picked.duration_s)} long, `
      + `${(picked.samples || []).length} samples kept by the gateway, `
      + `recorded ${new Date(picked.recorded_at * 1000).toLocaleString()}`
      + `${picked.by ? ` by ${picked.by}` : ''} · ${where}`;
    // Said before Play is pressed. The buttons stay live, so a press still
    // shows the gateway's own refusal.
    const why = state && state.recording ? []
      : playBlockers(policy, guideState, n);
    $('#pr-why').innerHTML = why.map((b) => `
      <div class="banner warn" style="margin-bottom:6px">
        <svg viewBox="0 0 17 17"><use href="#i-fault"/></svg>
        <span class="small">${esc(b.message)}</span>${
          b.code === 'goto' && switchGoto
            ? '<span class="spacer"></span><button class="btn btn-sm" '
              + 'id="pr-goto-on" data-cmd="1">Switch go-to on</button>' : ''}
      </div>`).join('');
    const on = $('#pr-goto-on');
    if (on) {
      on.onclick = async () => { await switchGoto(); await loadPicked(); };
      changed = true;
    }
    if (changed) sync();
  };

  let globalSpeed = null;
  const paintSpeed = () => {
    $('#pr-gs-now').textContent = speedLine(globalSpeed,
      Number($('#pr-speed').value) || 25, picked && picked.duration_s);
  };
  const loadSpeed = async () => {
    try { globalSpeed = await api.get('/api/v1/robot/speed'); }
    catch { globalSpeed = null; }       // an older gateway has no such read
    const box = $('#pr-gs');
    if (globalSpeed && globalSpeed.known && document.activeElement !== box
        && !box.value) box.value = globalSpeed.percent;
    paintSpeed();
  };

  const loadGates = async () => {
    await loadSpeed();
    try { policy = await api.get('/api/v1/workflow/policy'); }
    catch { policy = null; }
    try { guideState = await api.get('/api/v1/handguide'); }
    catch { guideState = null; }
  };

  const loadPicked = async () => {
    const name = $('#pr-pick').value;
    if (!name) { picked = null; paintNow(); return; }
    await loadGates();
    try { picked = await api.get(`/api/v1/handguide/recordings/${name}`); }
    catch (e) { picked = null; $('#pr-now').textContent = say(e); }
    paintNow();
  };

  const paint = (s) => {
    state = s;
    const rec = s.recording;
    const tag = $('#pr-tag');
    if (rec) {
      tag.className = 'tag warn';
      tag.textContent = `RECORDING ${rec.name}`;
      $('#pr-sub').textContent =
        `${clock(rec.for_s)} of ${clock(rec.max_s)} · ${rec.samples} samples`;
    } else {
      tag.className = 'tag';
      tag.textContent = `${s.items.length} recorded`;
      const l = s.last;
      $('#pr-sub').textContent = l
        ? `last: ${l.name}, ended because ${l.stopped_because}`
          + (l.ok ? '' : ` (controller: ${l.controller_stop})`) : '';
    }
    $('#pr-replaying').innerHTML = replayBanner(s.replaying);
    $('#pr-rec').hidden = !!rec;
    $('#pr-name-wrap').hidden = !!rec;
    $('#pr-finish').hidden = !rec;
    const pick = $('#pr-pick');
    const names = s.items.map((i) => i.name);
    if (names.join() !== [...pick.options].map((o) => o.value).join()) {
      const keep = pick.value;
      pick.innerHTML = s.items.map((i) =>
        `<option value="${esc(i.name)}">${esc(i.name)} · ${
          clock(i.duration_s)}</option>`).join('');
      if (names.includes(keep)) pick.value = keep;
      loadPicked();
    }
  };

  const refresh = async () => {
    try {
      paint(await api.get('/api/v1/handguide/recordings'));
    } catch (e) {
      $('#pr-tag').className = 'tag';
      $('#pr-tag').textContent = e instanceof ApiError && e.status === 404
        ? 'not on this gateway' : 'state unknown';
      $('#pr-sub').textContent = e instanceof ApiError && e.status === 404
        ? 'this gateway has no path recording yet' : say(e);
    }
  };

  $('#pr-rec').onclick = async () => {
    if (busy) return;
    busy = true;
    try {
      // 1. The arm goes compliant, with the gateway's own confirmation,
      //    unless this console is already guiding it.
      const g = await api.get('/api/v1/handguide?detail=false');
      if (!g.session) {
        const r = await enterGuide(api);
        if (!r) return;
        log('hand-guide started for a recording', 'warn');
        if (onGuide) onGuide();
      }
      // 2. The controller starts recording.
      const name = $('#pr-name').value.trim();
      let r;
      try {
        r = await api.post('/api/v1/handguide/recordings', name ? { name } : {});
      } catch (e) {
        if (!(e instanceof ApiError && e.status === 409 && name
            && /exists/.test(say(e))
            && await confirmGateway(say(e), {
              title: `Record over ${name}?`, confirmLabel: 'Record over it' }))) {
          throw e;
        }
        r = await api.post('/api/v1/handguide/recordings',
          { name, overwrite: true });
      }
      $('#pr-name').value = '';
      log(`recording ${r.recording.name}`, 'warn');
      toast(`Recording ${r.recording.name}. Move the arm by hand, then press `
        + 'Stop recording.', 'warn');
    } catch (e) {
      toast(say(e), 'err'); log(`record path: ${say(e)}`, 'err');
    } finally { busy = false; refresh(); }
  };

  // Never gated: ends the recording and makes the arm hold position again.
  $('#pr-finish').onclick = async () => {
    let saved = null;
    try {
      const r = await api.post('/api/v1/handguide/recordings/finish', {});
      saved = r.saved;
    } catch (e) {
      saved = e.body && e.body.detail && e.body.detail.saved;
      toast(say(e), 'err'); log(`stop recording: ${say(e)}`, 'err');
    }
    try {
      await api.post('/api/v1/handguide/exit', {});
    } catch (e) {
      toast(say(e), 'err'); log(`hand-guide exit: ${say(e)}`, 'err');
    }
    if (saved && saved.ok) {
      log(`recorded ${saved.name}: ${clock(saved.duration_s)}`, 'ok');
      toast(`Recorded ${saved.name} (${clock(saved.duration_s)}). `
        + 'The arm holds its position.', 'ok');
    }
    if (onGuide) onGuide();
    if (onSaved) onSaved();
    await refresh();
    if (saved) { $('#pr-pick').value = saved.name; loadPicked(); }
  };

  $('#pr-pick').onchange = loadPicked;

  $('#pr-preview').onclick = () => {
    if (!picked) return;
    const waypoints = previewPoints(picked.samples);
    if (!waypoints.length) { toast('This path has no samples to show.', 'warn'); return; }
    document.dispatchEvent(new CustomEvent('fws-sim-run', {
      detail: { waypoints, speed: 50 } }));
  };

  $('#pr-start').onclick = async () => {
    if (!picked || !goToStart) return;
    await goToStart(picked.start_pose, 5);
    setTimeout(loadPicked, 1500);
  };

  $('#pr-speed').onchange = paintSpeed;
  $('#pr-gs-set').onclick = async () => {
    const pct = Math.round(Number($('#pr-gs').value));
    if (!(pct >= 1 && pct <= 100)) {
      toast('Global speed is a number from 1 to 100.', 'err'); return;
    }
    try {
      await api.put('/api/v1/robot/speed', { percent: pct });
      log(`global speed set to ${pct}%`, 'warn');
      toast(`Global speed is now ${pct}%. It applies to every motion, not `
        + 'only to Play.', 'warn');
    } catch (e) { toast(say(e), 'err'); log(`speed: ${say(e)}`, 'err'); }
    await loadSpeed();
  };

  $('#pr-play').onclick = async () => {
    if (!picked || busy) return;
    busy = true;
    const name = picked.name;
    const speed = Number($('#pr-speed').value) || 25;
    const path = `/api/v1/handguide/recordings/${name}/replay`;
    try {
      let r;
      try { r = await api.post(path, { speed }, { timeout: 60000 }); } catch (e) {
        if (!(e instanceof ApiError && e.status === 400
            && await confirmGateway(say(e), {
              title: `Play ${name}?`,
              confirmLabel: 'Cell is clear — play' }))) throw e;
        r = await api.post(path, { speed, confirm: true }, { timeout: 60000 });
      }
      log(`replaying ${r.name} at ${r.speed}%`, 'warn');
      toast(`Replaying ${r.name}. Stop it with the E-stop or the pendant.`,
        'warn');
      refresh();
    } catch (e) {
      toast(say(e), 'err'); log(`replay: ${say(e)}`, 'err');
    } finally { busy = false; loadPicked(); }
  };

  $('#pr-del').onclick = async () => {
    if (!picked) return;
    const name = picked.name;
    if (!(await confirmGateway(
      `This forgets ${name} on the gateway and on the controller, and its `
      + `start pose ${picked.start_pose}.`,
      { title: `Delete ${name}?`, confirmLabel: 'Delete' }))) return;
    try {
      const r = await api.del(`/api/v1/handguide/recordings/${name}`);
      log(`deleted path ${name} (controller: ${r.controller})`, 'ok');
      if (onSaved) onSaved();
    } catch (e) { toast(say(e), 'err'); }
    refresh();
  };

  // Once a second while recording, every five otherwise; the position
  // against the start is re-read with the slow tick. So is the line about
  // the global speed, which needs no recorded path: a picked path reads it
  // with its gates, and with none picked it is read alone.
  let n = 0;
  setInterval(() => {
    if (host.closest('section')?.hidden) return;
    n += 1;
    if (state && state.recording) refresh();
    else if (n % 5 === 0) {
      refresh();
      if (picked) loadPicked(); else loadSpeed();
    }
  }, 1000);
  paintNow();
  refresh();
  loadSpeed();
  return { refresh };
}
