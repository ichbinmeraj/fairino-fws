// Hand-guide mode: the card on the Teach tab.
//
// A person takes the arm by hand. The gateway decides whether that may
// start (manual mode, no program, no fault, fresh status, the payload
// shown) and ends it on every stop, on lost control and on stale status.
// This card shows the gateway's own answers and never guesses: the state
// line is the controller's reply, and "unknown" is shown as unknown.

import { ApiError } from './api.js';
import { lastRead } from './readings.js';
import { confirmGateway } from './ui.js';
import { forPeople } from './words.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

const say = (e) => {
  const d = e && e.body && e.body.detail;
  if (d && typeof d === 'object' && d.message) return d.message;
  return (e && e.message) || String(e);
};

/**
 * The payload in the line under the card's state. `payload` is the
 * gateway's: `mass_kg`, and `not_read` with `age_s` when it is an earlier
 * answer. While a program runs or is paused the gateway does not ask for
 * it, so the number says how old it is, and one that was not asked for is
 * not called unreadable.
 */
export function payloadSaid(payload) {
  const mass = payload.mass_kg;
  const earlier = lastRead(payload.not_read, payload.age_s);
  return `payload ${mass == null
    ? (earlier ? 'not read' : 'not readable') : `${mass} kg`}${
    earlier ? ` (${earlier})` : ''}`;
}

const clock = (s) => {
  const n = Math.max(0, Math.round(s));
  return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, '0')}`;
};

/**
 * Ask the gateway to make the arm compliant, showing its own confirmation
 * text. Returns the gateway's answer, or null when the person said no.
 * Throws the gateway's refusal.
 */
export async function enterGuide(api) {
  try { return await api.post('/api/v1/handguide/enter', {}); } catch (e) {
    if (!(e instanceof ApiError && e.status === 400)) throw e;
    const d = (e.body && e.body.detail) || {};
    const extra = (d.warnings || []).map((w) => `\n\nWARNING: ${w}`).join('');
    if (!(await confirmGateway(say(e) + extra, {
      title: 'Start hand-guiding?',
      confirmLabel: 'My hand is on the arm — start' }))) return null;
    return api.post('/api/v1/handguide/enter', { confirm: true });
  }
}

/**
 * Mount the card. `onPoint` is called after a point is recorded, so the
 * page can reload its lists. Returns {refresh}.
 */
export function handGuideCard(host, api, log, toast, { onPoint } = {}) {
  host.innerHTML = `
    <h2>Hand-guide
      <span class="tag" id="hg-tag">checking…</span>
      <span class="spacer"></span>
      <span class="small faint" id="hg-sub"></span></h2>
    <div class="field-row" style="margin-top:0;align-items:center">
      <button class="btn btn-primary" id="hg-enter" data-cmd="1">Start hand-guiding</button>
      <button class="btn btn-danger" id="hg-exit" hidden>Stop hand-guiding</button>
      <button class="btn" id="hg-point" data-cmd="1" hidden>Record point</button>
      <label class="small dim" id="hg-seq-wrap" hidden>add to sequence
        <input id="hg-seq" class="mono" placeholder="none" style="width:130px"></label>
      <span class="small dim" id="hg-points"></span>
    </div>
    <div id="hg-why" style="margin-top:10px"></div>
    <div class="small faint" style="margin-top:8px" id="hg-foot">The arm goes
      compliant and follows your hand. It holds itself up with the payload
      set on the controller. Hand-guiding ends by itself on any stop, when
      control is released or lost, and when the status goes stale. It is not
      a safety function: keep the E-stop within reach.</div>`;
  const $ = (s) => host.querySelector(s);
  let last = null;
  let busy = false;

  const banner = (kind, text) => `
    <div class="banner ${kind}" style="margin-bottom:6px">
      <svg viewBox="0 0 17 17"><use href="#i-fault"/></svg>
      <span class="small">${esc(forPeople(text))}</span></div>`;

  const paint = (s) => {
    last = s;
    const on = !!s.session;
    const tag = $('#hg-tag');
    if (on) {
      // The session is the gateway's record; `active` is the controller's
      // own word. Say so when the controller has not confirmed it.
      tag.className = 'tag warn';
      tag.textContent = s.active === true ? 'ARM IS COMPLIANT'
        : 'ON — not confirmed by the controller';
    } else if (s.active === true) {
      tag.className = 'tag warn';
      tag.textContent = 'COMPLIANT — started elsewhere';
    } else if (s.active === false) {
      tag.className = 'tag ok'; tag.textContent = 'off — arm holds position';
    } else {
      tag.className = 'tag'; tag.textContent = 'state unknown';
    }
    $('#hg-enter').hidden = on;
    $('#hg-exit').hidden = !(on || s.active === true);
    $('#hg-point').hidden = !on;
    $('#hg-seq-wrap').hidden = !on;
    const mass = s.payload ? s.payload.mass_kg : undefined;
    const bits = [];
    if (on) {
      bits.push(`for ${clock(s.session.for_s)}`);
      if (s.session.by) bits.push(`by ${s.session.by}`);
    }
    if (s.mode) bits.push(`mode ${s.mode}`);
    if (mass !== undefined) bits.push(payloadSaid(s.payload));
    if (s.status_age_s != null) bits.push(`status ${s.status_age_s}s old`);
    $('#hg-sub').textContent = bits.join(' · ');
    const pts = on ? s.session.points : [];
    $('#hg-points').textContent = pts.length
      ? `${pts.length} recorded, last ${pts[pts.length - 1]}` : '';

    const why = [];
    if (!on) {
      for (const b of s.blockers || []) why.push(banner('warn', b.message));
      if (!(s.blockers || []).length) {
        for (const w of s.warnings || []) why.push(banner('warn', w));
      }
      const x = s.last_exit;
      if (x && x.had_session) {
        why.push(banner(x.ok ? 'warn' : 'danger',
          `Last session ended: ${x.reason}.`
          + (x.ok ? '' : ` The exit command failed (${x.result}); check the arm.`)));
      }
    }
    $('#hg-why').innerHTML = why.join('');
    // The button stays live so a press shows the gateway's own refusal; the
    // page applies the lease gate (data-cmd) on top.
    $('#hg-enter').title = s.can_enter === false && (s.blockers || []).length
      ? forPeople(s.blockers[0].message) : '';
    document.dispatchEvent(new CustomEvent('fws-sync'));
  };

  const refresh = async (detail = true) => {
    if (busy) return;
    try {
      const s = await api.get(`/api/v1/handguide${detail ? '' : '?detail=false'}`);
      // A light poll carries no payload, mode or blockers: keep the last
      // full answer for those and only move what the light one knows.
      paint(detail || !last ? s : { ...last, session: s.session,
        last_exit: s.last_exit, status_age_s: s.status_age_s,
        active: s.session ? (s.active ?? last.active) : last.active });
      if (!detail && last && !s.session && $('#hg-point').hidden === false) {
        refresh(true);
      }
    } catch (e) {
      $('#hg-tag').className = 'tag';
      $('#hg-tag').textContent = 'state unknown';
      $('#hg-sub').textContent = say(e);
    }
  };

  $('#hg-enter').onclick = async () => {
    if (busy) return;
    busy = true;
    try {
      const r = await enterGuide(api);
      if (!r) return;
      log(`hand-guide started${r.adopted ? ' (already on at the controller)' : ''}`, 'warn');
      toast('Hand-guide is on. The arm follows your hand.', 'warn');
    } catch (e) {
      toast(say(e), 'err'); log(`hand-guide: ${say(e)}`, 'err');
    } finally { busy = false; refresh(true); }
  };

  // Leaving is never gated, so this button carries no data-cmd: it works
  // without control and for anybody.
  $('#hg-exit').onclick = async () => {
    try {
      await api.post('/api/v1/handguide/exit', {});
      log('hand-guide stopped', 'ok');
      toast('Hand-guide is off. The arm holds its position.', 'ok');
    } catch (e) {
      toast(say(e), 'err'); log(`hand-guide exit: ${say(e)}`, 'err');
    }
    refresh(true);
  };

  $('#hg-point').onclick = async () => {
    const sequence = $('#hg-seq').value.trim();
    try {
      const r = await api.post('/api/v1/handguide/points',
        sequence ? { sequence } : {});
      log(`recorded ${r.pose.name}${r.appended
        ? ` → ${r.appended.sequence} (step ${r.appended.steps})` : ''}`, 'ok');
      toast(`Recorded ${r.pose.name}`, 'ok');
      if (onPoint) onPoint(r);
    } catch (e) {
      toast(say(e), 'err'); log(`record point: ${say(e)}`, 'err');
    }
    refresh(false);
  };

  // Once a second while someone is guiding (light), every five otherwise.
  let n = 0;
  const timer = setInterval(() => {
    if (host.closest('section')?.hidden) return;
    n += 1;
    if (last && last.session) refresh(false);
    else if (n % 5 === 0) refresh(true);
  }, 1000);
  void timer;
  refresh(true);
  return { refresh: () => refresh(true) };
}
