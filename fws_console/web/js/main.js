// Console shell: theme, navigation, status, control lease, jogging, charts.

import { Api, ApiError, Lease, tabStore } from './api.js';
import { forPeople } from './words.js';
import { Events, Stream } from './stream.js';
import { View3D } from './view3d.js';
import {
  MODELS, agreement, armId, modelFromGateway, modelFromReference, primitiveShell,
  toolMesh, verdict,
} from './kin.js';
import { initZones } from './zones.js';
import { PANELS } from './panels.js';
import { DEV_PANELS } from './devpanels.js';
import { WB_PANELS } from './workbench.js';
import { TEACH_PANELS } from './teach.js';
import { TEMPLATE_PANELS } from './templates.js';
import { SETUP_PANELS } from './setup.js';
import { EE_PANELS } from './endeffectors.js';
import { pushCard } from './push.js';
import { sanderCard } from './sander.js';
import { globalSpeedControl } from './globalspeed.js';
import { initCallouts } from './callouts.js';
import { currentFault } from './faultinfo.js';
import {
  backMessage, jointsWithheld, withheldIn, withheldMessage,
} from './withheld.js';
import {
  ALLOW_CONFIRM, driftLine, forceBanner, OFF_CONFIRM, RESTART_CONFIRM, VERIFIED_CONFIRM,
} from './forcectl.js';
import { invalidateChartTheme, SharedScale, Spark } from './charts.js';
import { fixed, robotSeen, torqueBeside, torqueShown } from './readings.js';
import { noticeEventLine } from './startnotice.js';
import {
  closePalette, dialog, esc, nameFields, openPalette, paletteOpen, registerPalette,
  shortcutsSheet,
} from './ui.js';

const api = new Api('');            // same origin: the gateway serves this page
// The tab keeps the lease, so that a page that is loaded again is still
// the one in control (resumeControl below).
const lease = new Lease(api, { keep: tabStore() });
const stream = new Stream(api.wsOrigin, () => api.apiKey);
const events = new Events(api.wsOrigin, () => api.apiKey);
const $ = (id) => document.getElementById(id);

let model = MODELS.sim;
// Before gateway 0.1.0a17 the simulator reported the same identity string as
// real hardware while moving another chain, so the model cannot be picked by
// name alone. Instead every candidate is scored against the controller's own
// reported TCP for the first second of frames and the one that measures best
// wins — the same honesty machinery as the badge.
let candidates = null;              // [{model, sum, n}] while unlocked
// From gateway 0.1.0a17 the simulator moves a real FR arm on the gateway's own
// chain, so the page looks like a real cell. It reports this name as its
// controller's OS (fws.model.SIMULATOR_QNX); the header then says SIMULATOR,
// the badge says "matches simulator" and the note beside it says what that
// is worth. Exactly this name and nothing like it: the mark must never show
// over a real controller.
const SIMULATOR_OS = 'FWS-SIMULATOR';
// Short: the note has one line, and this one has to stand whole down to a
// 1160 px screen. It reads on from the badge.
const SIMULATOR_NOTE = 'Proves nothing about a real arm.';
const SIMULATOR_WHY = 'The gateway’s own simulator moves this same chain, so '
  + 'agreeing with it proves nothing about a real arm.';
let simulated = false;

function showModelNote() {
  const el = $('model-note');
  // The older simulator's own model ('sim') has no chain, and its note
  // already says what it is.
  const sim = simulated && Boolean(model.chain);
  el.textContent = sim ? SIMULATOR_NOTE : model.note;
  // One line, cut short on a narrow stage: whole on hover.
  el.title = sim ? SIMULATOR_WHY : model.note;
}
let commanding = false;             // one command in flight at a time, on purpose
let lastLimits = null;
let readOnly = false;
let toolOffset = null;
let toolKnown = false;      // false => the drawn tip omits the tool transform
let enabledState = null;            // null = unknown until first command
let modeState = null;               // 'auto' | 'manual' | null = unknown
let modeSource = '';                // where GET /robot/mode said its answer came from
let programRunning = null;          // from the frame; null until first seen
let programState = 0;               // wire value: 1 stopped, 2 running, 3 paused
let lastMoveAt = 0;                 // when the joints last moved, ms
let lastJoints = null;
let leaseAcquiredAt = 0;            // ms, so a fresh lease is never "idle"
let leaseTtl = 30;

/* ---------------------------------------------------------------- theme */

const THEMES = ['dark', 'light', 'system'];

function applyTheme(pref) {
  const resolved = pref === 'system'
    ? (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark')
    : pref;
  document.documentElement.dataset.theme = resolved;
  try { localStorage.setItem('fws-theme', pref); } catch { /* private mode */ }
  invalidateChartTheme();
  view.invalidateTheme();
  view.syncTheme?.();
  const label = $('theme-label');
  if (label) label.textContent = pref;
}

function themePref() {
  try { return localStorage.getItem('fws-theme') || 'dark'; } catch { return 'dark'; }
}

matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => {
  if (themePref() === 'system') applyTheme('system');
});

/* ---------------------------------------------------------------- auth */

// The key lives in this browser only. It is sent as X-API-Key on every
// request by Api.request(); the gateway serves /console itself unauthenticated
// so this page can load in order to ask for it.
function setApiKey(key) {
  api.apiKey = key || null;
  try {
    if (key) localStorage.setItem('fws-api-key', key);
    else localStorage.removeItem('fws-api-key');
  } catch { /* private mode: key lives for this page only */ }
  const label = $('key-label');
  if (label) label.textContent = key ? 'key set' : 'no key';
  // Reconnect the event socket: a WebSocket carries its key in the URL, so
  // an already-open one is still using the old value (or none).
  try { events.close(); events.connect(); } catch { /* not up yet */ }
}

try { api.apiKey = localStorage.getItem('fws-api-key') || null; } catch { /* ignore */ }

/* ---------------------------------------------------------------- toasts */

function toast(msg, kind = '', sticky = false) {
  const host = $('toasts');
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = forPeople(msg);
  el.onclick = () => el.remove();
  host.append(el);
  while (host.childElementCount > 5) host.firstElementChild.remove();
  if (!sticky) setTimeout(() => el.remove(), 6000);
}

/** A toast that asks for a choice. Stays until a button is pressed or the
 * caller removes it; clicking the body does not dismiss it, so a stray
 * click cannot answer the question. */
function askCard(title, body, actions, kind = 'warn') {
  const host = $('toasts');
  const el = document.createElement('div');
  el.className = `toast ask ${kind}`;
  const text = document.createElement('div');
  text.className = 'ask-text';
  const t = document.createElement('strong');
  t.textContent = title;
  const b = document.createElement('span');
  b.className = 'ask-body';
  b.textContent = body;
  const row = document.createElement('div');
  row.className = 'ask-actions';
  for (const [label, fn, primary] of actions) {
    const btn = document.createElement('button');
    btn.className = primary ? 'btn btn-primary btn-sm' : 'btn btn-sm';
    btn.textContent = label;
    btn.onclick = async (ev) => { ev.stopPropagation(); el.remove(); await fn(); };
    row.append(btn);
  }
  text.append(t, b, row);
  el.append(text);
  el.setBody = (msg) => { b.textContent = msg; };
  host.append(el);
  return el;
}

/* A program just arrived on the controller from somewhere else (an agent,
 * a script, another console). Before this the person at the cell had to
 * notice it, open Programs, wait for the FTP listing and pick it by hand.
 * One card per name: a second upload of the same file replaces the card. */
const offers = new Map();
function offerProgram(name, actor) {
  // Take the old card out of the map too: a stale entry would count
  // toward the two-card limit and evict another program's offer.
  offers.get(name)?.remove();
  offers.delete(name);
  const host = $('toasts');
  const el = document.createElement('div');
  el.className = 'toast offer';
  const text = document.createElement('div');
  text.innerHTML = `<b>New program on the robot</b><br><span class="mono">${esc(name)}</span>`
    + (actor && actor !== 'anonymous' ? ` <span class="faint">from ${esc(actor)}</span>` : '');
  const row = document.createElement('div');
  row.className = 'toast-actions';
  const load = document.createElement('button');
  load.className = 'btn btn-sm btn-primary';
  load.textContent = lease.held ? 'Load it' : 'Take control and load';
  load.title = 'Loads it on the controller. Nothing moves until you press Run.';
  load.disabled = readOnly;
  const later = document.createElement('button');
  later.className = 'btn btn-sm btn-ghost';
  later.textContent = 'Not now';
  row.append(load, later);
  el.append(text, row);
  const close = () => { el.remove(); if (offers.get(name) === el) offers.delete(name); };
  // Two offers at most: a script that uploads ten files must not bury the
  // page under ten cards. The older ones are still in the Programs list.
  while (offers.size >= 2) {
    const oldest = offers.keys().next().value;
    offers.get(oldest).remove();
    offers.delete(oldest);
  }
  later.onclick = close;
  load.onclick = async () => {
    load.disabled = true;
    const r = await run(`loaded ${name}`, async () => {
      if (!lease.held) await lease.acquire();
      await api.post(`/api/v1/programs/${encodeURIComponent(name)}/load`, {});
    });
    if (r === RUN_FAILED) { load.disabled = false; return; }
    close();
    for (const id of ['programs', 'develop']) {
      if (ALL_PANELS[id] && ALL_PANELS[id].refresh) ALL_PANELS[id].refresh();
    }
  };
  offers.set(name, el);
  host.append(el);
  while (host.childElementCount > 5) host.firstElementChild.remove();
}

/* ---------------------------------------------------------------- log */

function log(msg, kind = '') {
  const el = $('log');
  const line = document.createElement('div');
  const t = document.createElement('time');
  t.textContent = new Date().toLocaleTimeString();
  const body = document.createElement('span');
  body.className = kind;
  body.textContent = forPeople(msg);
  line.append(t, body);
  el.prepend(line);
  while (el.childElementCount > 300) el.lastElementChild.remove();
}

/** A log that keeps its lines until `release()`, and passes them on from
 * then. The newest line is on top, so what is read while the console
 * starts would lie under every line of the start. */
function heldLog() {
  let held = [];
  return {
    log: (msg, kind) => { if (held) held.push([msg, kind]); else log(msg, kind); },
    release: () => {
      const lines = held || [];
      held = null;
      for (const l of lines) log(...l);
    },
  };
}

/** Every command goes through here so no failure is ever silent.
 *
 * Returns RUN_FAILED on any failure instead of rethrowing, so callers that
 * ignore the result do not shower the console with unhandled rejections.
 * `priority` bypasses the single-flight gate: Stop must NEVER be a no-op
 * while a slow jog is still in flight.
 */
const RUN_FAILED = Symbol('run-failed');

async function run(label, fn, { quiet = false, priority = false } = {}) {
  if (commanding && !priority) {
    jogNote('busy — previous command still in flight', 'warn');
    return RUN_FAILED;
  }
  if (!priority) { commanding = true; syncControls(); }
  try {
    const out = await fn();
    log(label);
    return out;
  } catch (e) {
    const kind = e instanceof ApiError && e.isLocked ? 'warn' : 'err';
    log(`failed: ${label} — ${e.message}`, kind);
    // The controller's refusal is a bare code ("StartJOG returned error
    // 14"). When arm power is not known to be on, say so: it is the usual
    // reason, and the switch is one card up.
    if (quiet) {
      const bare = /returned error/.test(e.message) && enabledState !== true;
      jogNote(bare
        ? `${e.message}. ${enabledState === false
          ? 'Arm power is off: switch it on in the Master card.'
          : 'Arm power is not known to be on: check the switch in the Master card.'}`
        : e.message, kind);
    }
    else toast(`${label} failed: ${e.message}`, kind === 'warn' ? 'warn' : 'err');
    return RUN_FAILED;
  } finally {
    if (!priority) { commanding = false; syncControls(); }
  }
}

/** Inline status line under the jog pad: errors where the operator's eyes
 * are, not only in the distant activity log. */
let jogNoteTimer = 0;
function jogNote(msg, kind = 'warn') {
  const el = $('jog-note');
  if (!el) return;
  el.textContent = msg;
  el.className = `small ${kind === 'err' ? 'dim' : 'dim'}`;
  el.style.color = kind === 'err' ? 'var(--danger)' : 'var(--warn)';
  clearTimeout(jogNoteTimer);
  jogNoteTimer = setTimeout(() => { el.textContent = ''; }, 8000);
}

/* ---------------------------------------------------------------- lease */

const ARC_LEN = 2 * Math.PI * 19;
$('lease-arc').style.strokeDasharray = String(ARC_LEN);
$('lease-arc').style.strokeDashoffset = String(ARC_LEN);

/* How many renewals in a row have failed and are tried again
 * (Lease.onDoubt), or 0. The page is in control all the while. */
let renewalsFailed = 0;

/** The card of a page that is in control: how long its control stands, as
 * a ring that drains and in seconds. That time is the lease's own
 * (Lease.until): counted on this page's clock from when the renewal the
 * gateway last answered was sent. A gateway on a cell without a network
 * has a wall clock of its own, and its expires_at is on that one. */
function showHeld() {
  const left = Math.max(0, (lease.until - Date.now()) / 1000);
  const frac = Math.min(1, left / leaseTtl);
  $('lease-arc').style.strokeDashoffset = String(ARC_LEN * (1 - frac));
  const secs = left.toFixed(0);
  if (!renewalsFailed) {
    $('lease-sub').textContent = `renews automatically · ${secs}s`;
    return;
  }
  const what = renewalsFailed === 1
    ? 'renewal failed' : `${renewalsFailed} renewals failed`;
  $('lease-sub').textContent = `${what} · trying again · ${secs} s left`;
}

// Local 1 Hz countdown between heartbeats, so the ring visibly drains
// instead of jumping every renewal.
setInterval(() => { if (lease.held) showHeld(); }, 1000);

/** Why a renewal failed, in a few words. The error of a request that got
 * no answer speaks of a call that may still run at the controller, which
 * a renewal is not. */
function whyNotRenewed(e) {
  return e && e.status
    ? `the gateway answered ${e.status}` : 'no answer from the gateway';
}

/* One renewal that fails ends nothing. The lease stands for as long as the
 * gateway last said, and the page tries again (Lease._beat). The page is
 * still in control and its controls work, so the card stays "In control"
 * and says for how long that control still stands. The activity list has
 * the first failure. A second in a row is a card over the page: whoever
 * drives from here has that long to look at the connection before control
 * runs out and the gateway runs its stop.
 *
 * Until this the first renewal that failed was "Control LOST", and the
 * page renewed nothing from then on. */
lease.onDoubt = (e) => {
  renewalsFailed = e.tries;
  const left = Math.max(0, Math.round((e.until - Date.now()) / 1000));
  $('lease-ring').classList.add('doubt');
  setStatus('sc-lease', 'warn', 'retrying');
  showHeld();
  if (e.tries === 1) {
    log(`control was not renewed (${whyNotRenewed(e)}): trying again, it `
        + `stands for ${left} s more by the gateway's last word`, 'warn');
  } else if (e.tries === 2) {
    const msg = "2 renewals of this page's control failed in a row. They "
      + `are tried again. Unless one succeeds within ${left} s, this page `
      + 'is no longer in control, and the gateway runs its stop when '
      + 'control runs out. Check the connection to the gateway.';
    toast(msg, 'warn');
    log(msg, 'warn');
  }
};

/* What the page says when its control is lost: why, as far as it can be
 * told, and of the arm only what the page knows. The gateway runs its stop
 * when a lease runs out. A page whose renewals did not succeed does not
 * know that the gateway is running, and one that is down stops nothing.
 * Nor does it know that the lease has run out: a renewal whose answer was
 * lost on the way back has renewed it at the gateway. So the words say
 * neither. Until this the card read "the gateway watchdog stops motion"
 * for every loss. */
function lostWords(info) {
  const secs = Math.round(info.silentFor || 0);
  const late = info.ended === 'late';
  // A page that was hidden or behind a locked screen sends no heartbeats;
  // the operator sees a stopped arm on return and needs to know it was
  // this, not a fault.
  if (info.pageSlept) {
    const slept = `This page was not running for ${secs} s (hidden tab, `
      + 'locked screen or sleeping computer), so its control ';
    const keep = 'Keep this page in front while you are in control, then '
      + 'take control again.';
    return [late
      ? `${slept}has run out, and the gateway does not answer now. A `
        + `gateway that was running ran its stop then. Check the arm. ${keep}`
      : `${slept}ran out and the gateway ran its stop. ${keep}`,
    'page was asleep — take control again'];
  }
  if (late) {
    return [`No renewal of this page's control succeeded for ${secs} s, as `
      + 'long as it was last said to stand, so this page is no longer in '
      + 'control. A gateway that is running runs its stop when control '
      + 'runs out; this page cannot tell whether it has. Check the arm, '
      + 'then take control again to continue.',
    'it could not be renewed'];
  }
  return ["The gateway no longer has this page's control: it ran out or "
    + 'was ended, or the gateway was restarted. Where it ran out, the '
    + 'gateway ran its stop. Check the arm, then take control again to '
    + 'continue.',
  'the gateway no longer has it'];
}

lease.onChange = (state, info) => {
  const ring = $('lease-ring');
  if (state === 'held') {
    if (info) leaseTtl = Math.max(5, info.expires_in_s || 30);
    if (renewalsFailed) {
      const n = renewalsFailed;
      log('control is renewed again, after '
          + `${n === 1 ? '1 renewal' : `${n} renewals`} that failed`, 'ok');
    }
    renewalsFailed = 0;
    // What the card knew of who holds control is from before this page
    // did, and is not what it reads when the page gives control back.
    otherHolder = null;
    ownLeft = null;
    $('btn-lease').title = '';
    ring.classList.remove('lost', 'doubt');
    if (!leaseAcquiredAt) leaseAcquiredAt = Date.now();
    $('lease-title').textContent = 'In control';
    setStatus('sc-lease', 'ok', 'held');
    showHeld();
  } else if (state === 'lost') {
    renewalsFailed = 0;
    leaseAcquiredAt = 0;
    dropIdleCard();
    ring.classList.remove('doubt');
    ring.classList.add('lost');
    $('lease-arc').style.strokeDashoffset = String(ARC_LEN);
    $('lease-title').textContent = 'Control LOST';
    setStatus('sc-lease', 'bad', 'LOST');
    // Say why, when it can be told (info.pageSlept, info.ended).
    const [msg, short] = lostWords(info || {});
    $('lease-sub').textContent = short;
    toast(msg, 'err', true);
    log(msg, 'err');
  } else {
    renewalsFailed = 0;
    leaseAcquiredAt = 0;
    dropIdleCard();
    ring.classList.remove('lost', 'doubt');
    $('lease-arc').style.strokeDashoffset = String(ARC_LEN);
    reflectHolder();
  }
  syncControls();
};

/* Who holds control when this console does not. Without it the card said
 * "no control held" over a lease that a closed tab still held for up to its
 * TTL, and Take control answered with "'motion' is already held (held by
 * console-x1y2z3)". */
let otherHolder = null;     // { client_id, expires_in_s, at } or null

/* A lease under this page's own name that the page does not hold. The page
 * was loaded again and its question got no answer (resumeControl), the
 * answers to its renewals were lost on the way back, or what it sent to
 * give control back did not arrive. Nobody renews that lease: it runs out,
 * and the gateway then runs its stop, under a card that read "Observing,
 * no control held". So the card says that it runs out and when, by the
 * gateway's own word. The page takes nothing by itself: a press on Take
 * control puts a new lease in the place of that one, which stops nothing. */
let ownLeft = null;         // { expires_in_s, at } or null

function reflectHolder() {
  if (lease.held) return;
  const btn = $('btn-lease');
  // Less than a second is nothing that a press could keep: a lease that
  // is just running out is not on the card.
  const mine = ownLeft ? Math.max(0, Math.round(ownLeft.expires_in_s
    - (Date.now() - ownLeft.at) / 1000)) : 0;
  if (mine > 0) {
    $('lease-title').textContent = 'Control running out';
    $('lease-sub').textContent = `the gateway runs its stop in ${mine} s · `
      + 'take control to keep it';
    setStatus('sc-lease', 'warn', 'ending');
    if (btn.lastChild.textContent !== 'Take control') btn.lastChild.textContent = 'Take control';
    btn.title = "The gateway still has control under this page's name, and "
      + 'nobody renews it. Take control puts new control in its place, '
      + 'which stops nothing.';
  } else if (otherHolder) {
    const left = Math.max(0, Math.round(otherHolder.expires_in_s
      - (Date.now() - otherHolder.at) / 1000));
    $('lease-title').textContent = 'Held by another client';
    $('lease-sub').textContent = `${otherHolder.client_id} · free in ${left} s `
      + 'unless it renews';
    setStatus('sc-lease', 'warn', 'other');
    if (btn.lastChild.textContent !== 'Ask for control') btn.lastChild.textContent = 'Ask for control';
    btn.title = 'Asks the client in control to release it. If that page was '
      + 'closed, control frees by itself when the countdown ends.';
  } else {
    $('lease-title').textContent = 'Observing';
    $('lease-sub').textContent = 'no control held';
    setStatus('sc-lease', '', 'observe');
    if (btn.lastChild.textContent !== 'Take control') btn.lastChild.textContent = 'Take control';
    btn.title = '';
  }
}

async function loadHolder() {
  if (lease.held) { otherHolder = null; ownLeft = null; return; }
  try {
    const c = await api.get('/api/v1/control');
    // Control that was taken while the question was on its way has the
    // last word: the answer is from before it.
    if (lease.held) { otherHolder = null; ownLeft = null; return; }
    const h = c && c.holders ? Object.values(c.holders).find(Boolean) : null;
    const own = Boolean(h) && h.client_id === lease.clientId;
    const seen = h ? { expires_in_s: h.expires_in_s ?? 0, at: Date.now() } : null;
    otherHolder = h && !own ? { client_id: h.client_id, ...seen } : null;
    ownLeft = own ? seen : null;
  } catch {
    // A question that got no answer says nothing of this page's own
    // lease: what the gateway last said of it stands, and the card has it
    // until its time is over (reflectHolder).
    otherHolder = null;
  }
  reflectHolder();
}
setInterval(() => { if (!lease.held) loadHolder(); }, 3000);
setInterval(() => { if (!lease.held && (otherHolder || ownLeft)) reflectHolder(); }, 1000);

$('btn-lease').onclick = async () => {
  if (lease.held) {
    await run('released control', () => lease.release());
    return;
  }
  try {
    await lease.acquire();
    log('took control');
  } catch (e) {
    await loadHolder();
    const msg = otherHolder
      ? `${otherHolder.client_id} has control. If it is another console, it `
        + 'now shows that you asked. If that page was closed, control frees '
        + 'by itself in '
        + `${Math.max(0, Math.round(otherHolder.expires_in_s))} s.`
      : `Could not take control: ${e.message}`;
    log(msg, 'warn');
    toast(msg, 'warn');
  }
};

/* A page that was loaded again while it was in control. The lease is the
 * dead-man of what the page drives, and a reload did not renew it: the new
 * page knew of no control, and up to 30 s later the old page's lease ran
 * out and the gateway stopped the arm. Now the tab keeps the lease, and the
 * page asks the gateway once whether it still stands (Lease.resume).
 *
 * It takes no control that the page before it did not have. Where that
 * lease is gone, the gateway ran its stop when it ran out, and Take
 * control is a person's press. */
const CONTROL_GONE = 'This page was in control before it was loaded again, '
  + 'and the gateway no longer has that control: it ran out or was ended, '
  + 'or the gateway was restarted. Where it ran out, the gateway has '
  + 'stopped the arm. Take control again to continue.';

function controlNotAsked(ttl) {
  return 'This page was in control before it was loaded again, and the '
    + 'gateway did not say whether it still is. If that control still '
    + `stands, it runs out within ${ttl} s and the gateway then stops the `
    + 'arm. Take control again to keep it.';
}

async function resumeControl() {
  const how = await lease.resume();
  if (how === 'held') {
    log('still in control: this page was loaded again and kept it', 'ok');
  } else if (how === 'lapsed' || how === 'unknown') {
    const msg = how === 'lapsed' ? CONTROL_GONE : controlNotAsked(lease.ttl);
    toast(msg, 'warn', true);
    log(msg, 'warn');
    // Whether that lease still stands is the card's to say, as soon as
    // the gateway answers (ownLeft).
    if (how === 'unknown') loadHolder();
  }
}

/* What the tab keeps is not only read by the page that comes next in it: a
 * browser gives a tab that is duplicated a copy of it, and it stays when a
 * page dies without a word. A copy that took it up was in control under
 * this page's name, and when one of the two gave control back the other
 * read "Control LOST" over an arm that nothing had stopped. So the page
 * says there when it goes, and only the page after that word takes its
 * lease up (Lease.leaving).
 *
 * A page that is shown is there, so it takes the word back: a browser can
 * keep a page whole while its tab shows another, and bring it back as it
 * was. pageshow also ends every load, where this changes nothing. */
window.addEventListener('pagehide', () => lease.leaving());
window.addEventListener('pageshow', () => lease.back());

/* ---------------------------------------------------------------- status */

function setStatus(id, level, text) {
  for (const cell of [$(id), $(`strip-${id}`)]) {
    if (!cell) continue;
    cell.classList.remove('is-ok', 'is-warn', 'is-bad');
    if (level) cell.classList.add(`is-${level}`);
    const t = cell.querySelector('span, b');
    if (text !== undefined && t) t.textContent = text;
  }
}

/** The narrow layout hides the header cluster; mirror it into the strip so
 * a tablet operator is never blind to stream/lease/power state. */
function buildStatusStrip() {
  $('status-strip').innerHTML = ['sc-stream', 'sc-lease', 'sc-enable', 'sc-mode']
    .map((id) => {
      const src = $(id);
      const clone = src.cloneNode(true);
      clone.id = `strip-${id}`;
      for (const child of clone.querySelectorAll('[id]')) child.removeAttribute('id');
      return clone.outerHTML;
    }).join('');
}

/* ---------------------------------------------------------------- commands */

const enableSwitch = $('switch-enable');

enableSwitch.onclick = () => {
  const next = enableSwitch.getAttribute('aria-checked') !== 'true';
  const modeBefore = modeState;
  run(next ? 'enabled arm' : 'disabled arm', () => api.enable(next))
    .then((r) => {
      // The gateway's enable path sends Mode(manual) BEFORE RobotEnable, so
      // even a failed command may already have switched the mode — re-read
      // it either way rather than keep showing a mode the robot left.
      loadMode({ quiet: true, settle: true });
      if (r === RUN_FAILED) return;
      enabledState = next;
      reflectEnable();
      // Said out loud: an operator who picked AUTO, then switched power on,
      // was left in MANUAL with no word, and the controller ignores a
      // program start in MANUAL without an error.
      if (modeBefore === 'auto' && r && r.mode === 'manual') {
        const msg = `Arm power ${next ? 'on' : 'off'}: the controller is in `
          + 'MANUAL now (the gateway switches power through manual). Choose '
          + 'AUTO again before you run a program.';
        log(msg, 'warn');
        toast(msg, 'warn');
      }
    });
};

function reflectEnable() {
  // The gateway reports no arm-power field on any endpoint, so until the
  // operator commands enable/disable the state is genuinely UNKNOWN. Render
  // that as a distinct third position (not a confident "off"), so nobody
  // toggles a switch believing it reflects the arm.
  enableSwitch.setAttribute('aria-checked', String(enabledState === true));
  enableSwitch.classList.toggle('unknown', enabledState === null);
  enableSwitch.title = enabledState === null
    ? 'The gateway does not report arm power; take control and toggle to set it.'
    : '';
  $('enable-label').textContent =
    enabledState === null ? 'Unknown' : enabledState ? 'Enabled' : 'Disabled';
  setStatus('sc-enable',
    enabledState ? 'ok' : enabledState === null ? 'warn' : '',
    enabledState === null ? 'unknown' : enabledState ? 'on' : 'off');
}

// ---- Auto / Manual mode --------------------------------------------------
// The controller SILENTLY ignores program starts in manual mode — nothing
// fails, nothing runs (found on live hardware). So the mode must be visible,
// and honestly so: it is not in the telemetry frame, so it comes from
// GET /api/v1/robot/mode — at boot, after every mode set, and after enable
// (whose gateway path forces manual on the wire). A gateway that cannot
// observe it answers null, rendered as a third UNKNOWN state, not a default.

const modeSeg = $('seg-mode');

for (const b of modeSeg.querySelectorAll('button')) {
  b.onclick = () => {
    const next = b.dataset.mode;               // 'auto' | 'manual'
    if (next === modeState) return;            // already there — nothing to send
    run(`switched to ${next.toUpperCase()} mode`, () => api.setMode(next))
      .then((r) => {
        if (r === RUN_FAILED) return;
        modeState = next;                      // optimistic; the re-read confirms
        reflectMode();
        loadMode({ quiet: true, settle: true });
      });
  };
}

function reflectMode() {
  for (const b of modeSeg.querySelectorAll('button')) {
    b.setAttribute('aria-pressed', String(modeState === b.dataset.mode));
  }
  modeSeg.classList.toggle('unknown', modeState === null);
  modeSeg.title = programRunning === true
    ? 'The mode cannot change while a program is running.'
    : modeState === null
      ? `Mode unknown${modeSource ? ` — ${modeSource}` : ''}`
      : modeState === 'manual'
        ? 'Manual mode: the controller silently ignores program starts.'
        : '';
  $('mode-label').textContent =
    modeState === null ? 'Unknown' : modeState === 'auto' ? 'Auto' : 'Manual';
  setStatus('sc-mode',
    modeState === 'auto' ? 'ok' : modeState === null ? 'warn' : '',
    modeState === null ? 'unknown' : modeState);
}

/** Reset, then say what happened. The gateway waits up to a few seconds
 * for the controller (an FR20 force-control fault took that long to clear,
 * and an answer read at once sent the operator back to the button six
 * times). A fault that comes straight back is the cause still holding:
 * pressing again will not help, so say what will. */
async function resetFaults() {
  const btns = [$('btn-reset'), $('fault-banner-reset')];
  const labels = btns.map((b) => b.innerHTML);
  btns.forEach((b) => { b.textContent = 'Resetting…'; });
  let r;
  try {
    r = await run('reset faults', () => api.resetErrors());
  } finally {
    btns.forEach((b, i) => { b.innerHTML = labels[i]; });
  }
  if (r === RUN_FAILED || !r) return;
  refreshForceControl();
  if (r.cleared) {
    toast('Fault cleared', 'ok');
    log(`fault ${r.before ? `${r.before.main}/${r.before.sub} ` : ''}cleared`, 'ok');
    return;
  }
  const code = `${r.error_main}/${r.error_sub}`;
  if (r.relatched === undefined) {
    // An older gateway reads the code at once and cannot tell.
    toast(`Fault ${code} still shows. The controller can take a few seconds `
      + 'to clear it: wait for the banner before pressing again.', 'warn', true);
    return;
  }
  const head = r.relatched
    ? `Fault ${code} came straight back: its cause still holds, so pressing `
      + 'reset again will not help.'
    : `Fault ${code} is still latched: ${r.why || ''}`;
  const msg = `${head} ${r.what_to_do || ''}`.trim();
  toast(msg, 'err', true);
  log(msg, 'err');
}
/* Force control the controller may still have on. An older gateway has
 * no such route: the card stays hidden. */
async function refreshForceControl() {
  let s = null;
  try { s = await api.forceControl(); } catch { s = null; }
  const b = forceBanner(s);
  $('force-banner').classList.toggle('show', b.show);
  if (!b.show) return;
  $('force-banner-text').textContent = b.text;
  const btn = $('force-banner-off');
  btn.hidden = s.state !== 'may_be_on';
  btn.disabled = !b.offEnabled;
  btn.title = b.offTitle;
  const rb = $('force-banner-restarted');
  rb.hidden = !b.blocked;
  rb.title = b.restartTitle;
  $('force-banner-allow').hidden = !b.blocked;
  $('force-banner-verified').hidden = !b.blocked;
}

/* Sensor drift since the gateway's last zero. Older gateways have no
 * route: the line stays hidden. */
async function refreshDrift() {
  let d = null;
  try { d = await api.forceDrift(); } catch { d = null; }
  const line = driftLine(d);
  const el = $('ft-drift');
  el.hidden = !line.show;
  if (!line.show) return;
  el.textContent = line.text;
  el.className = `small deck-note ${line.cls === 'dim' ? 'dim' : `${line.cls}-text`}`;
}

$('force-banner-allow').onclick = async () => {
  const program = await dialog({
    title: 'Allow one verify run', body: ALLOW_CONFIRM,
    confirmLabel: 'Allow once',
    input: { value: 'ft_verify_movel.lua', placeholder: 'program name on the controller' },
  });
  if (program === false || !program) return;
  const reason = await dialog({
    title: 'Why', body: '<p>Who is at the robot, and why now; it goes in the audit log.</p>',
    confirmLabel: 'Allow',
    input: { value: '', placeholder: 'who, and why' },
  });
  if (reason === false) return;
  if (!reason || reason.length < 3) { toast('Write who is at the robot and why', 'err'); return; }
  const r = await run('allow one verify run', () => api.forceAllowOnce(program, reason));
  if (r === RUN_FAILED || !r) return;
  toast(`${r.allowed} may start once in the next ${Math.round(r.expires_in_s / 60)} min`, 'ok');
  log(`verify run allowed once: ${r.allowed} (${reason})`, 'ok');
};

$('force-banner-verified').onclick = async () => {
  const note = await dialog({
    title: 'Verify passed', body: VERIFIED_CONFIRM,
    confirmLabel: 'Mark verified',
    input: { value: '', placeholder: 'what you saw' },
  });
  if (note === false) return;
  if (!note || note.length < 3) { toast('Write what you saw', 'err'); return; }
  const r = await run('mark verify passed', () => api.forceVerified(note));
  if (r === RUN_FAILED || !r) { refreshForceControl(); return; }
  toast('Force motion unblocked by a verified run', 'ok');
  log(`force motion verified in the air by ${r.verify && r.verify.program}: ${note}`, 'ok');
  refreshForceControl();
};

$('force-banner-restarted').onclick = async () => {
  const note = await dialog({
    title: 'Controller was restarted', body: RESTART_CONFIRM,
    confirmLabel: 'Confirm restart',
    input: { value: '', placeholder: 'who restarted it, and when' },
  });
  if (note === false) return;
  if (!note || note.length < 3) { toast('Write who restarted it and when', 'err'); return; }
  const r = await run('confirm controller restart', () => api.forceControlRestarted(note));
  if (r === RUN_FAILED || !r) { refreshForceControl(); return; }
  toast(r.cleared ? 'Force motion unblocked' : 'Nothing was blocked', 'ok');
  log(`controller restart confirmed: ${note}`, 'ok');
  refreshForceControl();
};

$('force-banner-off').onclick = async () => {
  const ok = await dialog({
    title: 'Switch force control off', body: OFF_CONFIRM,
    confirmLabel: 'Switch off',
  });
  if (ok === false) return;
  const r = await run('switch force control off', () => api.forceControlOff());
  if (r === RUN_FAILED || !r) { refreshForceControl(); return; }
  toast('Force control switched off', 'ok');
  log(`force control switched off (${r.loaded_program} is now loaded)`, 'ok');
  refreshForceControl();
};

$('btn-reset').onclick = resetFaults;
$('fault-banner-reset').onclick = resetFaults;
$('btn-stop').onclick = () => doStop('STOP');

/** Stop, from the header button or Esc.
 *
 * The gateway's stop needs no control lease and no key, so this never waits
 * for one and never goes through the single-flight gate. The answer is read,
 * not assumed: a stop that partly failed, or that fresh telemetry has not
 * confirmed, is said out loud. This is a functional stop, not a safety
 * function.
 */
async function doStop(label) {
  try {
    const r = (await api.stop()) || {};
    const failed = Array.isArray(r.failed) ? r.failed : [];
    if (r.ok === false || failed.length) {
      const msg = `${label} was sent, but part of it failed`
        + `${failed.length ? ` (${failed.join(', ')})` : ''}. `
        + 'Check the robot; use the pendant or the E-stop if it still moves.';
      toast(msg, 'err', true);
      log(msg, 'err');
    } else if (r.confirmed !== true) {
      const msg = `${label} was sent. Fresh telemetry has not confirmed `
        + 'standstill, so check the robot.'
        + (jointsUnknown ? ' The joint positions are withheld (the robot sent '
          + 'values that are not numbers), so the gateway cannot tell.' : '');
      toast(msg, 'warn');
      log(msg, 'warn');
    } else {
      log(`${label}: standstill confirmed by telemetry`, 'ok');
    }
    if (r.warning) log(`stop: ${r.warning}`, 'warn');
  } catch (e) {
    const msg = `${label} did not get through: ${e.message}. `
      + 'Use the pendant or the E-stop.';
    toast(msg, 'err', true);
    log(msg, 'err');
  }
}
$('btn-trail').onclick = () => view.clearTrail();

// ---- Sim run: dry-run motion in the 3D view, robot untouched -------------
// Panels dispatch 'fws-sim-run' with {waypoints: [[j1..j6],...], speed} and
// the shell animates a translucent SIM ghost through them using the SAME
// measured kinematic model the live arm is drawn with. No robot command is
// ever sent; the live arm stays live underneath.
let simCancel = null;
function simStop() {
  if (simCancel) simCancel();
  view.setGhost(null);
}
function simRun(waypoints, speedPct) {
  simStop();
  if (!waypoints || waypoints.length === 0 || !model.points) return;
  selectTab('operate');                    // the ghost lives on the stage
  const speed = Math.min(100, Math.max(1, speedPct || 25));
  const DEG_S = 90 * (speed / 100);        // nominal joint speed at 100%
  // Segment list: from the CURRENT arm pose into waypoint 0, then onward.
  const start = pendingFrame && pendingFrame.joints
    ? pendingFrame.joints.slice(0, 6) : waypoints[0];
  const path = [start, ...waypoints];
  let seg = 0;
  let t0 = performance.now();
  let segDur = 0;
  const segTime = (a, b) => {
    let worst = 0;
    for (let i = 0; i < 6; i++) worst = Math.max(worst, Math.abs(b[i] - a[i]));
    return Math.max(250, (worst / DEG_S) * 1000);
  };
  segDur = segTime(path[0], path[1]);
  let raf = 0;
  let done = false;
  simCancel = () => { cancelAnimationFrame(raf); simCancel = null; };
  log(`sim run: ${waypoints.length} waypoint${waypoints.length > 1 ? 's' : ''} at ${speed}% — ghost only, robot untouched`, 'ok');
  const tick = (now) => {
    let u = (now - t0) / segDur;
    while (u >= 1 && seg < path.length - 2) {
      seg++;
      t0 += segDur;
      segDur = segTime(path[seg], path[seg + 1]);
      u = (now - t0) / segDur;
    }
    if (u >= 1 && seg >= path.length - 2) { u = 1; done = true; }
    const e = u < 0 ? 0 : u > 1 ? 1 : (1 - Math.cos(Math.PI * u)) / 2;  // ease
    const a = path[seg], b = path[seg + 1];
    const j = a.map((v, i) => v + (b[i] - v) * e);
    const fr = model.frames ? model.frames(j) : null;
    view.setGhost(model.points(j, toolOffset, fr));
    if (!done) { raf = requestAnimationFrame(tick); return; }
    simCancel = null;
    log('sim run complete', 'ok');
    setTimeout(() => { if (!simCancel) view.setGhost(null); }, 1500);
  };
  raf = requestAnimationFrame(tick);
}
document.addEventListener('fws-sim-run', (e) => {
  const d = e.detail || {};
  simRun(d.waypoints, d.speed);
});
document.addEventListener('fws-sim-stop', simStop);

// The corners icon promises FULLSCREEN, so that is what it does. (It used
// to call view.fit(), which re-frames an already-framed arm — a visible
// no-op that read as "button broken".) The stage zone goes fullscreen; the
// canvases are inset:0 so they follow, the ResizeObserver reaches the
// worker, and a re-fit after the size settles keeps the arm centred.
const stageZone = document.querySelector('.stage-zone');
$('btn-view-fit').onclick = () => {
  if (document.fullscreenElement) document.exitFullscreen();
  else if (stageZone.requestFullscreen) {
    // Rejected when embedding disallows it (iframe without allow="fullscreen")
    // — degrade to a visible re-frame rather than a dead-feeling button.
    stageZone.requestFullscreen().catch(() => view.fit());
  } else view.fit();                     // no Fullscreen API (iPadOS): re-frame
};
document.addEventListener('fullscreenchange', () => {
  const on = document.fullscreenElement === stageZone;
  const b = $('btn-view-fit');
  b.setAttribute('aria-pressed', String(on));
  b.title = on ? 'Exit fullscreen (Esc)' : 'Fullscreen 3D view';
  b.querySelector('use').setAttribute('href', on ? '#i-fit-exit' : '#i-fit');
  // No re-fit here: the projection centres itself at any size, the
  // ResizeObserver resizes the buffers, and a forced fit() would discard
  // the operator's chosen orbit on every toggle.
});

// Esc = stop. The one keyboard shortcut, because reaching for a pointing
// device mid-surprise is the slow path. Jogging has no keys, deliberately.
const SHORTCUTS = [
  ['⌘+K', 'Command palette — jump to any panel, endpoint or wire command'],
  ['Ctrl+K', 'Same, on Windows and Linux'],
  ['Esc', 'STOP the robot (works without control) · close the palette'],
  ['g then 1…6', 'Go to the nth section'],
  ['?', 'This sheet'],
  ['Drag', '3D view: orbit around the pivot'],
  ['Right-drag', '3D view: pan (also middle-drag, Shift+drag, two-finger drag)'],
  ['Wheel', '3D view: zoom toward the point under the cursor (also pinch)'],
  ['Double-click', '3D view: pivot on the arm point under the cursor; on empty space, re-frame the arm'],
];

let goPrefix = false;

window.addEventListener('keydown', (e) => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)
    || e.target.isContentEditable;

  // Palette: the one chord every developer tool has.
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    paletteOpen() ? closePalette() : openPalette();
    return;
  }

  if (e.key === 'Escape') {
    if (paletteOpen()) { closePalette(); return; }
    // A modal owns Escape: it must cancel the dialog, never fall through to
    // STOP. Letting it through both blocked <dialog>'s native close (we call
    // preventDefault below) and fired a robot command from a keypress the
    // operator meant as "no".
    if (document.querySelector('dialog[open]')) return;
    // Fullscreen owns Escape too: the browser overlay says "press Esc to
    // exit full screen", and an operator obeying it must never fire STOP.
    // At keydown time fullscreenElement is still set — the exit (and our
    // fullscreenchange handler) land after this event, so the guard holds.
    if (document.fullscreenElement) return;
    if (typing) return;                    // let fields clear themselves
    e.preventDefault();
    // No lease check: the gateway's stop is open to everybody.
    if (!readOnly) doStop('STOP (Esc)');
    return;
  }

  if (typing || e.metaKey || e.ctrlKey || e.altKey) return;

  if (e.key === '?') { e.preventDefault(); shortcutsSheet(SHORTCUTS); return; }

  // vim-ish "g then n" jump, the pattern developer tools settled on.
  if (e.key === 'g') { goPrefix = true; setTimeout(() => { goPrefix = false; }, 900); return; }
  if (goPrefix && /^[1-6]$/.test(e.key)) {
    goPrefix = false;
    const sec = SECTIONS[Number(e.key) - 1];
    if (sec) { e.preventDefault(); selectTab(lastInSection[sec[0]]); }
  }
});

/* ---------------------------------------------------------------- jog */

let step = 1;
const STEPS = [0.5, 1, 5, 10];

function buildStepSeg() {
  const seg = $('seg-step');
  for (const s of STEPS) {
    const b = document.createElement('button');
    b.textContent = String(s);
    b.setAttribute('aria-pressed', String(s === step));
    b.onclick = () => {
      step = s;
      for (const x of seg.children) {
        x.setAttribute('aria-pressed', String(x === b));
      }
    };
    seg.append(b);
  }
}

$('in-vel').oninput = () => { $('vel-label').textContent = `${$('in-vel').value}%`; };

function vel() { return parseFloat($('in-vel').value) || 10; }

function jogRow(host, axisLabel, valId, onMinus, onPlus, joint) {
  const row = document.createElement('div');
  row.className = 'jog-row';
  row.innerHTML = `
    <span class="axis">${axisLabel}</span>
    <span class="val num" id="${valId}">—</span>
    <span class="jog-pair">
      <button class="btn" data-cmd="1" aria-label="${axisLabel} minus">−</button>
      <button class="btn" data-cmd="1" aria-label="${axisLabel} plus">+</button>
    </span>`;
  const [minus, plus] = row.querySelectorAll('button');
  minus.onclick = onMinus;
  plus.onclick = onPlus;
  if (joint !== undefined) {
    // Point at the joint this row drives: hovering (or focusing) the row
    // rings that joint in the 3D view, so "which joint is J4?" never needs
    // a mental model of the kinematic chain.
    row.addEventListener('pointerenter', () => view.highlightJoint(joint));
    row.addEventListener('pointerleave', () => view.highlightJoint(-1));
    row.addEventListener('focusin', () => view.highlightJoint(joint));
    row.addEventListener('focusout', () => view.highlightJoint(-1));
  }
  host.append(row);
}

function buildJogPads() {
  const pad = $('jogpad');
  pad.innerHTML = '';
  for (let j = 1; j <= 6; j++) {
    // Gateway direction contract is 0/1 (Fairino wire convention), NOT ±1.
    jogRow(pad, `J${j}`, `jog-val-${j}`,
      () => run(`jog J${j} −${step}°`, () => api.jog(j, 0, step, vel()), { quiet: true }),
      () => run(`jog J${j} +${step}°`, () => api.jog(j, 1, step, vel()), { quiet: true }),
      j);   // pose point j is the joint J_j position (0 is the base)
  }
  const lin = $('jogpad-lin');
  lin.innerHTML = '';
  ['X', 'Y', 'Z', 'RX', 'RY', 'RZ'].forEach((axis, i) => {
    jogRow(lin, axis, `lin-val-${i}`,
      () => run(`jog ${axis} −${step}`, () => api.jogLinear(i + 1, 0, step, vel()), { quiet: true }),
      () => run(`jog ${axis} +${step}`, () => api.jogLinear(i + 1, 1, step, vel()), { quiet: true }));
  });
}

// One jog pad at a time: joint or Cartesian. Step and speed are shared, so
// switching keeps both. Stacked, the two pads ran off a laptop screen.
for (const b of document.querySelectorAll('#seg-jog button')) {
  b.onclick = () => {
    const lin = b.dataset.jog === 'lin';
    for (const o of document.querySelectorAll('#seg-jog button')) {
      o.setAttribute('aria-pressed', String(o === b));
    }
    $('jogpad').hidden = lin;
    $('jogpad-lin').hidden = !lin;
    $('step-unit').textContent = lin ? 'mm or deg' : 'deg';
  };
}

/**
 * A control that cannot work must look like it cannot work. Without the
 * lease every command 423s, so grey them out rather than let the operator
 * discover it one failed press at a time.
 */
function syncControls() {
  const ready = !readOnly && lease.held && !commanding;
  // A panel that knows a button cannot work right now (nothing loaded,
  // nothing running, the sander's feed is down) marks it data-blocked="1"
  // with the reason in its title. Control alone must not switch it on.
  for (const b of document.querySelectorAll('[data-cmd]')) {
    b.disabled = !ready || b.dataset.blocked === '1';
  }
  // A mode change under a running program strands or kills it; while the
  // frame says one is running, the toggle stays off even with control held.
  for (const b of modeSeg.querySelectorAll('button')) {
    b.disabled = !ready || programRunning === true;
  }
  enableSwitch.disabled = !ready;
  $('btn-reset').disabled = !ready;
  $('fault-banner-reset').disabled = !ready;
  // Stop needs no control: the gateway's stop route is open to everybody.
  $('btn-stop').disabled = readOnly;
  $('btn-lease').disabled = readOnly || commanding;
  const hint = $('jog-hint');
  if (hint) hint.hidden = ready || readOnly;
  // Rebuilt only on change: this runs after every panel refresh, and
  // replacing the button's content under a finger can swallow the press.
  const leaseBtn = $('btn-lease');
  const want = lease.held ? 'held' : 'free';
  if (leaseBtn.dataset.state !== want) {
    leaseBtn.dataset.state = want;
    leaseBtn.innerHTML = lease.held
      ? 'Release'
      : '<svg viewBox="0 0 17 17"><use href="#i-key"/></svg>Take control';
  }
}

/* ---------------------------------------------------------------- stage */

const view = new View3D($('view'));

// Zones: the cell's tables, columns and walls, drawn in the stage and edited
// from its drawer. The gateway enforces them; this only shows and edits.
let liveTcp = null;
let tcpWithheld = false;            // the newest frame's TCP was not numbers
const zonesUi = initZones({
  api, view, toast, log,
  tcp: () => liveTcp,
  tcpWhy: () => (tcpWithheld ? 'No live TCP position: the gateway withheld it '
    + 'because the robot sent values that are not numbers.' : null),
  canEdit: () => !readOnly,
});

const callouts = initCallouts({
  view, host: $('callouts'),
  visible: () => !operateSection.hidden,
  clearTop: () => document.querySelector('.stage-top').offsetHeight + 12,
});
// On a phone the six boxes cover the whole arm, and on a tablet the wrist
// boxes have no room beside it and sit on the tool: there they start hidden,
// one press away. The jog list beside the view carries the same angles.
if (matchMedia('(max-width: 1150px)').matches) {
  callouts.set(false);
  $('btn-callouts').setAttribute('aria-pressed', 'false');
}
$('btn-callouts').onclick = () => {
  callouts.set(!callouts.shown);
  $('btn-callouts').setAttribute('aria-pressed', String(callouts.shown));
};

for (const b of document.querySelectorAll('#seg-view button')) {
  b.onclick = () => {
    view.preset(b.dataset.view);
    for (const x of b.parentElement.children) {
      x.setAttribute('aria-pressed', String(x === b));
    }
  };
}
// A manual drag leaves no preset active: the highlight must not lie.
view.onGrab = () => {
  for (const x of document.querySelectorAll('#seg-view button')) {
    x.setAttribute('aria-pressed', 'false');
  }
};

/* ---------------------------------------------------------------- charts */

const sparks = [];
function buildSparks() {
  const host = $('sparks');
  const scale = new SharedScale();     // comparable tiles: one shared domain
  for (let j = 1; j <= 6; j++) {
    const div = document.createElement('div');
    host.append(div);
    sparks.push(new Spark(div, `J${j}`, scale));
  }
}

/* ---------------------------------------------------------------- frames */

let frames = 0;
let rateAt = performance.now();
let faultShown = false;
let pendingFrame = null;
let renderQueued = false;
const operateSection = document.querySelector('section[data-tab="operate"]');

stream.onStatus = (s) => {
  const map = {
    live: ['ok', 'live'],
    stale: ['warn', 'stale'],
    'robot-stale': ['warn', 'robot data old'],
    offline: ['bad', 'gateway offline'],
    'no-robot': ['bad', 'robot link down'],
  };
  const [level, text] = map[s] || ['', s];
  setStatus('sc-stream', level, text);
  // Frozen numbers must never pass for live ones: dim every live value and
  // scrim the stage the moment the stream is not fresh.
  document.body.dataset.stream = s;
  streamState = s;
  syncScrim();
};

/** The stage shows the last pose it was given. Cover it whenever that pose
 * is not the arm's: the stream is not fresh, or the gateway withheld the
 * joint positions of the newest frame because they were not numbers. */
let streamState = '';
let jointsUnknown = false;
function syncScrim() {
  const scrim = $('stage-scrim');
  if (!scrim) return;
  const s = streamState;
  scrim.hidden = (s === 'live' || s === '') && !jointsUnknown;
  scrim.textContent = s === 'stale' ? 'TELEMETRY STALE — values frozen'
    : s === 'robot-stale' ? 'ROBOT DATA OLD — the gateway is repeating its last frame'
    : s === 'no-robot' ? (lastJoints
      ? 'ROBOT LINK DOWN — values frozen'
      // Nothing was ever read: there is nothing frozen to warn about, and
      // the person setting up needs to know where to look.
      : 'NO ROBOT YET — the gateway cannot reach the controller. Check the '
        + 'cable and the address given with --robot-ip.')
    : s === 'offline' ? 'GATEWAY OFFLINE — values frozen'
    : jointsUnknown ? 'POSITION UNKNOWN — the robot sent joint positions that '
      + 'are not numbers; the arm drawn is its last good pose'
    : 'GATEWAY OFFLINE — values frozen';
}

/* Readings withheld by the gateway because they were not numbers. The
 * banner follows the newest frame; once they are back it says so for a few
 * seconds and goes, because such a reading can last a single frame and the
 * operator may have looked away. Each start and end goes to the log too. */
let withheldNow = [];
let withheldBackTimer = 0;
function renderWithheld(f) {
  const names = withheldIn(f);
  const key = names.join(',');
  if (key === withheldNow.join(',') && !names.length) return;
  const banner = $('reading-banner');
  const textEl = $('reading-banner-text');
  const frames = f.not_finite_frames;
  if (names.length) {
    clearTimeout(withheldBackTimer);
    if (key !== withheldNow.join(',')) {
      log(`withheld by the gateway, not numbers: ${names.join(', ')}`,
        names.includes('joints') ? 'err' : 'warn');
    }
    const m = withheldMessage(names, frames);
    textEl.textContent = m.text;
    banner.className = `banner ${m.level} show`;
    banner.dataset.state = 'withheld';
  } else {
    log(`readings back: ${withheldNow.join(', ')}`
      + (typeof frames === 'number' ? ` (${frames} frames withheld so far)` : ''), 'ok');
    textEl.textContent = backMessage(withheldNow, frames || 0, new Date());
    banner.className = 'banner warn show';
    banner.dataset.state = 'back';
    clearTimeout(withheldBackTimer);
    withheldBackTimer = setTimeout(() => {
      banner.classList.remove('show');
      delete banner.dataset.state;
    }, 6000);
  }
  withheldNow = names;
}

// Frame handling is split: the WebSocket callback does only the cheap,
// always-required work (state capture, fault detection, chart history,
// model scoring), and everything that paints runs in ONE rAF pass. rAF
// does not fire in hidden browser tabs, so a backgrounded console costs
// nearly nothing; when another panel is selected, the heavy Operate
// rendering is skipped while annunciators and the fault banner stay live.
stream.onFrame = (f) => {
  if (f && f.tcp) liveTcp = f.tcp;
  // A TCP the gateway withheld is not where the tool is: zones must not
  // keep judging the last good one as if it were live.
  else if (f && withheldIn(f).includes('tcp')) liveTcp = null;
  tcpWithheld = Boolean(f) && !f.tcp && withheldIn(f).includes('tcp');
  const unknown = jointsWithheld(f);
  if (unknown !== jointsUnknown) { jointsUnknown = unknown; syncScrim(); }
  try { renderWithheld(f); } catch (e) {
    if (!stream._withheldWarned) { stream._withheldWarned = true; log(`withheld render: ${e.message}`, 'err'); }
  }
  frames++;
  pendingFrame = f;
  if (f.limits) lastLimits = f.limits;
  // Wire program state: 1 stopped, 2 running, 3 paused. The mode toggle
  // locks while running; the edge is detected here so the (DOM-wide)
  // syncControls runs on change, not at 10 Hz.
  if (typeof f.program_state === 'number') programState = f.program_state;
  if (f.joints) {
    // Moving, by any hand: a jog, a program, or someone dragging the arm.
    if (lastJoints && f.joints.some((q, i) => Math.abs(q - lastJoints[i]) > 0.02)) {
      lastMoveAt = Date.now();
    }
    lastJoints = f.joints;
  }
  const running = f.program_state === 2;
  if (running !== programRunning) {
    programRunning = running;
    syncControls();
    reflectMode();                 // the tooltip explains the lock-out
  }
  // Panels outside this module (the Develop workbench) subscribe to frames
  // through this event rather than the render pipeline; a hidden panel
  // returns immediately, so the cost is one dispatch per frame.
  document.dispatchEvent(new CustomEvent('fws-frame', { detail: f }));
  try { renderFault(f); } catch (e) { /* never let a bad frame break the loop */
    if (!stream._faultWarned) { stream._faultWarned = true; log(`fault render: ${e.message}`, 'err'); }
  }
  if (f.joints && candidates) lockModel(f);
  // Trusted or labelled unconfirmed: the same quantity, so one history.
  const torque = torqueShown(f).values;
  if (torque) {
    for (let i = 0; i < sparks.length && i < torque.length; i++) {
      sparks[i].record(torque[i]); // history complete even off-screen
    }
  }
  if (!renderQueued) {
    renderQueued = true;
    requestAnimationFrame(renderTick);
  }
};

function renderTick() {
  renderQueued = false;
  const f = pendingFrame;
  if (!f) return;
  try {
    renderTickInner(f);
  } catch (e) {
    // A malformed frame must not freeze the display under a "live" badge —
    // that is the one failure this console exists to prevent. Degrade the
    // stream indicator and say so, once.
    if (!renderTick._broke) {
      renderTick._broke = true;
      log(`render error: ${e.message}`, 'err');
      setStatus('sc-stream', 'bad', 'render error');
      const scrim = $('stage-scrim');
      if (scrim) { scrim.hidden = false; scrim.textContent = 'RENDER ERROR — values may be stale'; }
    }
  }
}

function renderTickInner(f) {

  const now = performance.now();
  if (now - rateAt > 1000) {
    // The rate of robot frames: with the link down the gateway still sends
    // its status at 10 Hz, and "10.0 Hz" over "0 frames" read as a live arm.
    $('stream-rate').textContent = f.connected === false ? '— Hz'
      : `${(frames * 1000 / (now - rateAt)).toFixed(1)} Hz`;
    frames = 0; rateAt = now;
  }

  if (operateSection.hidden) return;       // another panel is on screen

  renderJoints(f);
  renderTcp(f);
  renderStreamHealth(f);
  for (const sp of sparks) sp.draw();

  if (f.joints) {
    // One FK per frame: frames() feeds the meshes, the skeleton points and
    // the badge comparison alike.
    const fr = model.frames ? model.frames(f.joints) : null;
    const pts = model.points(f.joints, toolOffset, fr);
    view.setPose(pts, model, fr);
    let err = null;
    if (f.tcp) {
      const tip = pts[pts.length - 1];
      err = Math.hypot(tip[0] - f.tcp[0], tip[1] - f.tcp[1], tip[2] - f.tcp[2]);
    }
    if (toolKnown && err !== null && err >= 1.0) rereadToolFrame();
    const v = err === null && tcpWithheld
      ? { level: 'warn', text: 'no comparison: TCP withheld' }
      : toolKnown || err === null || err < 1.0
      ? verdict(err, simulated ? 'simulator' : 'controller')
      : { level: 'warn',
          text: `tool offset unknown — tip drawn to the flange (${err.toFixed(0)} mm)` };
    const badge = $('model-badge');
    badge.textContent = v.text;
    badge.title = toolKnown ? ''
      : 'The controller refused the tool-frame getter, so the drawn tip omits '
      + 'the tool transform that the reported TCP includes. Clearing the '
      + 'fault usually restores it.';
    badge.className = `tag ${v.level === 'ok' ? 'ok' : v.level === 'warn' ? 'warn' : v.level === 'bad' ? 'bad' : ''}`;
  }
}

let lockAttempts = 0;
function lockModel(f) {
  for (const c of candidates) {
    const e = agreement(c.model, f.joints, f.tcp, toolOffset);
    if (e !== null) { c.sum += e; c.n++; }
  }
  // Frames without a TCP can never score; after ~5 s stop waiting and go
  // with the model the controller named, meshes included.
  if (++lockAttempts > 50 && !candidates.some((c) => c.n > 0)) {
    candidates = null;
    showModelNote();
    loadMeshes(model);
    return;
  }
  if (!candidates.some((c) => c.n >= 12)) return;
  const best = candidates.reduce((a, b) =>
    (a.sum / (a.n || 1)) <= (b.sum / (b.n || 1)) ? a : b);
  candidates = null;
  if (best.model !== model) {
    model = best.model;
    view.clearTrail();
    log(`kinematic model: ${model.label} (measured best fit)`);
  }
  showModelNote();
  loadMeshes(model);
  // The default camera is a guess; once the model is known and a pose is
  // on screen, frame the arm properly.
  setTimeout(() => view.fit(), 150);
}

let meshData = null;        // the arm's own link meshes, as fetched
let meshModel = null;

function loadMeshes(m) {
  // The 'sim' model (the simulator of a gateway older than 0.1.0a17) has no
  // chain: it stays a skeleton, on purpose.
  if (!m.chain) return;
  const plain = () => {
    meshData = primitiveShell(m); meshModel = m; applyMeshes(); view.fit();
  };
  if (!m.meshUrl) { plain(); return; }
  fetch(m.meshUrl).then((res) => (res.ok ? res.json() : null))
    .then((data) => {
      if (data) { meshData = data; meshModel = m; applyMeshes(); view.fit(); } else plain();
    })
    .catch(plain);
}

/** Hand the view the arm's meshes plus a body for the active tool. The tool
 * body is built from the tool frame's offset, so it is rebuilt whenever
 * that offset changes; with no offset known, no tool is drawn. */
function applyMeshes() {
  if (!meshData || !meshModel) return;
  const tool = toolKnown ? toolMesh(meshModel.flange, toolOffset) : null;
  if (!tool) { view.setMeshes(meshData, meshModel.meshLinks); return; }
  view.setMeshes({ ...meshData, tool }, [...meshModel.meshLinks, 'tool']);
}

let faultCode = '';

/* The stream carries only the two numbers; the gateway knows what they
 * mean. Ask once per new fault, and drop the answer if the fault changed
 * while the request was out. */
async function explainBanner(code) {
  let f;
  try { f = await currentFault(api); } catch { return; }
  if (code !== faultCode || !f || !f.faulted || f.code !== code) return;
  $('fault-banner-text').innerHTML =
    `<b class="fault-code">Fault ${esc(f.code)}</b> ${esc(f.description || f.group
      || 'not in the fault table')}. `
    + '<a href="#faults" style="color:inherit">Details</a>';
  const todo = [];
  if (f.resettable === false) todo.push('A reset does not clear this fault.');
  if (f.what_to_do) todo.push(f.what_to_do);
  $('fault-banner-todo').textContent = todo.join(' ');
  $('fault-banner-reset').title = f.resettable === false
    ? 'The manual says a reset does not clear this fault' : '';
}

function renderFault(f) {
  const faulted = Boolean(f.error_main || f.error_sub);
  const code = `${f.error_main}/${f.error_sub}`;
  if (faulted && (!faultShown || code !== faultCode)) {
    faultCode = code;
    $('fault-banner-text').innerHTML =
      `<b class="fault-code">Fault ${code}</b> ` +
      `<a href="#faults" style="color:inherit">Open the Faults page</a>`;
    $('fault-banner-todo').textContent = '';
    $('fault-banner').classList.add('show');
    explainBanner(code);
    setStatus('sc-fault', 'bad', code);
    $('section-diagnose').dataset.mark = 'bad';   // the rail points at where it is explained
    faultShown = true;
  } else if (!faulted && faultShown) {
    $('fault-banner').classList.remove('show');
    setStatus('sc-fault', '', 'none');
    delete $('section-diagnose').dataset.mark;
    faultShown = false;
    log('fault cleared', 'ok');
    if (!toolKnown) loadToolFrame();      // getters refuse while faulted
  }
}

function renderJoints(f) {
  const body = $('deck-joints');
  if (!f.joints && jointsWithheld(f)) {
    // Withheld, not absent: keep the rows and blank every value, so no
    // number from an earlier frame passes for the arm's position.
    for (let i = 0; i < body.childElementCount; i++) {
      $(`jt-a-${i}`).textContent = '—';
      $(`jt-h-${i}`).textContent = '—';
      const bar = $(`jt-b-${i}`);
      bar.className = 'bar';
      bar.firstElementChild.style.width = '0%';
    }
    for (let i = 1; i <= 6; i++) {
      const v = $(`jog-val-${i}`);
      if (v) v.textContent = '—';
    }
    callouts.clear();
    return;
  }
  const j = f.joints || [];
  if (body.childElementCount !== j.length) {
    body.innerHTML = j.map((_, i) => `
      <div class="deck-row">
        <label>J${i + 1}</label>
        <b id="jt-a-${i}">—</b>
        <div class="bar" id="jt-b-${i}"><i></i></div>
        <span id="jt-h-${i}">—</span>
      </div>`).join('');
  }
  callouts.update(j, lastLimits);
  j.forEach((angle, i) => {
    $(`jt-a-${i}`).textContent = fixed(angle, 2);
    const v = $(`jog-val-${i + 1}`);
    if (v) v.textContent = fixed(angle, 2);

    const lim = lastLimits && lastLimits[i];
    if (lim) {
      const [mn, mx] = lim;
      const head = Math.min(angle - mn, mx - angle);
      const span = (mx - mn) / 2;
      $(`jt-h-${i}`).textContent = `${head.toFixed(0)}°`;
      const bar = $(`jt-b-${i}`);
      bar.className = `bar ${head < 5 ? 'bad' : head < 20 ? 'warn' : ''}`;
      bar.firstElementChild.style.width =
        `${Math.max(2, Math.min(100, (head / span) * 100))}%`;
    }
  });
}

const FT_NAMES = ['Fx', 'Fy', 'Fz', 'Tx', 'Ty', 'Tz'];
function renderTcp(f) {
  if (f.tcp) {
    const [x, y, z, rx, ry, rz] = f.tcp;
    $('ro-tcp-pos').textContent =
      `X ${fixed(x, 1).padStart(7)}  Y ${fixed(y, 1).padStart(7)}  Z ${fixed(z, 1).padStart(7)}`;
    $('ro-tcp-rot').textContent =
      `R ${fixed(rx, 1).padStart(7)}  P ${fixed(ry, 1).padStart(7)}  W ${fixed(rz, 1).padStart(7)}`;
    f.tcp.forEach((p, i) => {
      const lv = $(`lin-val-${i}`);
      if (lv) lv.textContent = fixed(p, 1);
    });
  } else if (withheldIn(f).includes('tcp')) {
    $('ro-tcp-pos').textContent = 'X —  Y —  Z —  (withheld: not numbers)';
    $('ro-tcp-rot').textContent = 'R —  P —  W —';
    for (let i = 0; i < 6; i++) {
      const lv = $(`lin-val-${i}`);
      if (lv) lv.textContent = '—';
    }
  }
  const body = $('deck-ft');
  // A trusted reading, else the documented one with its label, else say
  // why there is nothing rather than leave an empty card.
  const ft = f.ft || f.ft_unconfirmed;
  $('ft-trust').hidden = Boolean(f.ft) || !ft;
  const ftNone = $('ft-none');
  ftNone.hidden = Boolean(ft);
  if (!ft) {
    body.innerHTML = '';
    const lvl = f.trust && f.trust.ft;
    ftNone.textContent = withheldIn(f).includes('ft')
      ? 'Withheld: the robot sent force values that are not numbers (NaN or infinity). Shown again with the next good frame.'
      : lvl === 'contradicted'
      ? 'Hidden: this robot software\'s status frame disagreed with the controller about force.'
      : robotSeen(f) ? 'No force sensor data in this robot\'s status data.' : 'Waiting for the robot.';
  }
  // The chart, with a label while the reading is unconfirmed, or the
  // reason there is none (readings.js). Never an empty card.
  const tq = torqueShown(f);
  $('sparks').hidden = !tq.values;
  $('torque-trust').hidden = !tq.unconfirmed;
  $('torque-beside').textContent = torqueBeside(tq);
  const tqNone = $('torque-none');
  tqNone.hidden = Boolean(tq.values);
  if (!tq.values) tqNone.textContent = tq.note;
  if (ft) {
    if (body.childElementCount !== 6) {
      body.innerHTML = FT_NAMES.map((n, i) => `
        <div class="deck-row ft">
          <label>${n}</label>
          <b id="ft-${i}">—</b>
        </div>`).join('');
    }
    ft.forEach((q, i) => { $(`ft-${i}`).textContent = fixed(q, 2); });
  }
}

function renderStreamHealth(f) {
  const el = $('kv-stream-line');
  el.textContent =
    `${f.frames} frames · ${f.bad_checksum} bad · prog ${f.program_state ?? '—'}`;
  el.style.color = f.bad_checksum > 0 ? 'var(--danger)' : '';
}

/** The tool transform is part of the reported TCP, so the drawn tip needs
 * it to be comparable. A faulted controller refuses the getter (error 14),
 * which is why this is retried when a fault clears rather than fetched once. */
async function loadToolFrame() {
  try {
    const t = await api.get('/api/v1/frames/tool');
    if (t && t.offset) {
      const was = toolKnown ? JSON.stringify(toolOffset) : null;
      toolOffset = t.offset;
      toolKnown = true;
      if (JSON.stringify(toolOffset) !== was) {
        log(`active tool ${t.active}: offset [${t.offset.slice(0, 3).join(', ')}] mm`);
        applyMeshes();
      }
    }
  } catch (e) {
    toolKnown = false;
    log(`tool frame unavailable: ${e.message}`, 'warn');
  }
}

/** The drawn tip and the reported TCP part ways when the active tool or its
 * offset changed since it was read: read it again, at most every 5 s. */
let toolRereadAt = 0;
function rereadToolFrame() {
  const now = Date.now();
  if (now - toolRereadAt < 5000) return;
  toolRereadAt = now;
  loadToolFrame();
}

/** Refresh the auto/manual mode from the gateway. A gateway that cannot
 * observe the controller's mode answers {mode: null, source: …}; an older
 * gateway without the endpoint 404s. Both land in the same honest Unknown —
 * the toggle never invents a default. */
async function loadMode({ quiet = false, settle = false } = {}) {
  try {
    let m = await api.mode();
    // Right after a mode change the status frame can still carry the old
    // mode for a frame or two, and the gateway says so with agrees: false.
    // Read again before believing it: shown at once, the old value put the
    // switch back on MANUAL over an arm in AUTO, and a press on MANUAL was
    // then skipped as "already there".
    for (let i = 0; settle && m && m.agrees === false && i < 8; i++) {
      await new Promise((r) => setTimeout(r, 250));
      m = await api.mode();
    }
    modeState = m && (m.mode === 'auto' || m.mode === 'manual') ? m.mode : null;
    modeSource = (m && m.source) || '';
    if (!quiet) {
      // The first line a person reads. The gateway's reason why the mode is
      // not known runs to forty words; it stays on the switch's tooltip.
      log(modeState
        ? `robot mode: ${modeState} (${modeSource || 'gateway'})`
        : 'Mode not known yet: choose AUTO or MANUAL in the Master card.');
    }
  } catch (e) {
    const noEndpoint = e instanceof ApiError && e.status === 404;
    if (!quiet) {
      log(`robot mode unavailable: ${noEndpoint
        ? 'this gateway has no /robot/mode endpoint'
        : e.message}`, 'warn');
    }
    // Keep what we knew: a failed refresh must not erase a known mode,
    // and at boot there is nothing to erase.
  }
  reflectMode();
}

/* ---------------------------------------------------------------- tabs */

// The pages sit in six sections. The rail shows the sections; the pages of
// the current one are the tabs above the page. Every page keeps its own id,
// hash and panel, so a link to #audit still opens Audit.
const SECTIONS = [
  ['operate', 'Operate', 'i-operate', [['operate', 'Operate']]],
  ['programs', 'Programs', 'i-program', [
    ['programs', 'Programs'], ['templates', 'Templates']]],
  ['teach', 'Teach', 'i-teach', [['teach', 'Teach']]],
  ['setup', 'Setup', 'i-setup', [
    ['setup', 'Setup'], ['endeffectors', 'End effectors'],
    ['config', 'Config']]],
  ['diagnose', 'Diagnose', 'i-diagnose', [
    ['overview', 'Overview'], ['faults', 'Faults'], ['io', 'I/O'],
    ['force', 'Force'], ['drives', 'Drives'],
    ['controller', 'Controller'], ['capabilities', 'Capabilities'],
    ['audit', 'Audit']]],
  ['developer', 'Developer', 'i-develop', [
    ['develop', 'Develop'], ['commands', 'Commands'], ['lua', 'Lua'],
    ['api', 'API'], ['files', 'Files'], ['system', 'System']]],
];

// [id, label, section id], in rail order.
const TABS = SECTIONS.flatMap(([sid, , , pages]) =>
  pages.map(([id, label]) => [id, label, sid]));

// The page each section opens on: the one last seen there.
const lastInSection = Object.fromEntries(
  SECTIONS.map(([sid, , , pages]) => [sid, pages[0][0]]));

const ALL_PANELS = {
  ...PANELS, ...DEV_PANELS, ...WB_PANELS, ...TEACH_PANELS, ...SETUP_PANELS,
  ...TEMPLATE_PANELS, ...EE_PANELS,
};

const loaded = new Set(['operate']);
let currentTab = null;

function selectTab(id, push = true) {
  if (!TABS.some(([t]) => t === id)) id = 'operate';
  if (id === currentTab && !push) return;   // hash echo of our own push
  currentTab = id;
  const section = (TABS.find(([t]) => t === id) || [])[2];
  lastInSection[section] = id;
  let shown = 0;
  for (const [tid, , sid] of TABS) {
    const btn = document.querySelector(`nav button[data-tab="${tid}"]`);
    const sec = document.querySelector(`section[data-tab="${tid}"]`);
    const on = tid === id;
    btn.setAttribute('aria-selected', String(on));
    btn.tabIndex = on ? 0 : -1;
    btn.hidden = sid !== section;
    if (sid === section) shown += 1;
    sec.hidden = !on;
  }
  // One page in the section: its name is already on the rail, so no bar.
  $('tabs').hidden = shown < 2;
  for (const b of document.querySelectorAll('#sections button[data-section]')) {
    if (b.dataset.section === section) b.setAttribute('aria-current', 'true');
    else b.removeAttribute('aria-current');
  }
  if (push && location.hash.slice(1) !== id) location.hash = id;
  // The tab title is the browser's own label for this view — it belongs in
  // history entries and in the window switcher, not only on screen.
  const label = (TABS.find(([t]) => t === id) || [])[1];
  document.title = label ? `${label} · FWS Console` : 'FWS Console';
  // Keyboard and screen-reader users must land inside the panel they chose,
  // not stay parked on the rail.
  if (push) {
    const sec = document.querySelector(`section[data-tab="${id}"]`);
    sec.tabIndex = -1;
    sec.focus({ preventScroll: true });
  }
  if (id === 'operate' && pendingFrame && !renderQueued) {
    renderQueued = true;
    requestAnimationFrame(renderTick);
  }
  if (!loaded.has(id) && ALL_PANELS[id]) {
    loaded.add(id);
    ALL_PANELS[id](document.querySelector(`section[data-tab="${id}"]`), api, log, toast);
    syncControls();   // panel buttons carry data-cmd; gate them immediately
  } else if (ALL_PANELS[id] && ALL_PANELS[id].refresh) {
    ALL_PANELS[id].refresh();
  }
}

window.addEventListener('hashchange', () => selectTab(location.hash.slice(1), false));

function buildTabs() {
  const rail = $('sections');
  for (const [sid, label, icon] of SECTIONS) {
    if (sid === 'developer') {
      const push = document.createElement('div');
      push.className = 'rail-push';
      rail.append(push);
    }
    const b = document.createElement('button');
    b.innerHTML = `<svg viewBox="0 0 17 17"><use href="#${icon}"/></svg>${label}`;
    b.dataset.section = sid;
    b.id = `section-${sid}`;
    b.onclick = () => selectTab(lastInSection[sid]);
    rail.append(b);
  }
  const nav = $('tabs');
  for (const [id, label] of TABS) {
    const b = document.createElement('button');
    b.textContent = label;
    b.dataset.tab = id;
    b.id = `tab-${id}`;
    b.setAttribute('role', 'tab');
    b.setAttribute('aria-controls', `panel-${id}`);
    b.onclick = () => selectTab(id);
    nav.append(b);
    const sec = document.querySelector(`section[data-tab="${id}"]`);
    sec.id = `panel-${id}`;
    sec.setAttribute('role', 'tabpanel');
    sec.setAttribute('aria-labelledby', `tab-${id}`);
  }
  // Arrow keys walk the pages of the current section, as a tablist does.
  nav.addEventListener('keydown', (e) => {
    const keys = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };
    if (!(e.key in keys) && e.key !== 'Home' && e.key !== 'End') return;
    e.preventDefault();
    const here = (TABS.find(([t]) => t === currentTab) || [])[2];
    const ids = TABS.filter(([, , sid]) => sid === here).map(([t]) => t);
    let i = ids.indexOf(currentTab);
    i = e.key === 'Home' ? 0 : e.key === 'End' ? ids.length - 1
      : (i + keys[e.key] + ids.length) % ids.length;
    selectTab(ids[i]);
    document.querySelector(`nav button[data-tab="${ids[i]}"]`).focus();
  });
  $('btn-palette').onclick = () => openPalette();
  const foot = document.createElement('div');
  foot.className = 'rail-foot';
  foot.innerHTML = `
    <button class="btn btn-ghost btn-sm" id="btn-key" title="API key">
      <svg viewBox="0 0 17 17"><use href="#i-lock"/></svg>
      <span id="key-label">no key</span>
    </button>
    <button class="btn btn-ghost btn-sm" id="btn-theme" title="Theme">
      <svg viewBox="0 0 17 17"><use href="#i-theme"/></svg>
      <span id="theme-label"></span>
    </button>`;
  rail.append(foot);
  $('btn-key').onclick = async () => {
    const next = await dialog({
      title: 'API key',
      body: '<p>Sent as <code>X-API-Key</code> on every request. Needed only '
          + 'when the gateway runs with <code>auth.api_keys_file</code> set. '
          + 'Stored in this browser only — clear the field to remove it.</p>',
      input: { value: api.apiKey || '', placeholder: 'paste key', type: 'password' },
      confirmLabel: 'Save',
    });
    if (next === false) return;
    setApiKey(next);
    log(next ? 'API key set' : 'API key cleared', 'ok');
    location.reload();      // re-run boot with the new credential
  };

  $('btn-theme').onclick = () => {
    const next = THEMES[(THEMES.indexOf(themePref()) + 1) % THEMES.length];
    applyTheme(next);
  };
}

/* ---------------------------------------------------------------- boot */

async function boot() {
  // First, and not waited for: the lease of the page before this one has
  // been running out since that page went.
  resumeControl();
  buildTabs();
  setApiKey(api.apiKey);
  buildStatusStrip();
  buildStepSeg();
  buildJogPads();
  // The speed is read at once, and what the page says of it comes after
  // the mode's line: the two lines a person reads first.
  const speedSays = heldLog();
  globalSpeedControl($('master-speed'), api, speedSays.log, toast);
  sanderCard($('sander-card'), api, log, toast);
  pushCard($('push-card'), api, log, toast);
  buildSparks();
  reflectEnable();
  reflectMode();
  syncControls();
  applyTheme(themePref());

  try {
    const d = await api.get('/');
    if (d && d.read_only) {
      readOnly = true;
      const banner = document.createElement('div');
      banner.className = 'banner warn';
      banner.innerHTML = `
        <svg viewBox="0 0 17 17"><use href="#i-eye"/></svg>
        <span><b>Read-only gateway.</b> Observing a live robot; nothing can be
        commanded from here — not even stop. The physical E-stop is the only
        stop.</span>`;
      const section = document.querySelector('section[data-tab="operate"]');
      section.insertBefore(banner, section.firstChild);
      setStatus('sc-lease', 'warn', 'read-only');
      log('gateway is read-only: commanding is disabled', 'warn');
      syncControls();
    }
  } catch { /* pre-read_only gateway: descriptor lacks the field */ }

  try {
    const r = await api.robot();
    $('sc-robot-name').textContent = r.model || 'unknown robot';
    simulated = typeof r.os === 'string' && r.os.trim() === SIMULATOR_OS;
    $('sc-simulator').hidden = !simulated;
    log(simulated
      ? `connected to the gateway’s simulator: ${r.model} (${r.software}). No robot is connected.`
      : `connected to ${r.model} (${r.software})`);
    // The gateway names the arm (fws/arms.py); ask it, not a guess here.
    let aid = r.arm && r.arm.arm;
    if (!aid) {
      try { aid = (await api.get('/api/v1/arms')).this_arm.arm; } catch { /* older gateway */ }
    }
    aid = aid || armId(r.model);
    let named = (aid && MODELS[aid]) || MODELS.sim;
    if (named === MODELS.sim && aid) {
      // An FR arm this console has no built-in chain for (FR3, FR10, FR16,
      // FR30, …): the gateway serves one fitted to the controller itself,
      // or, before it has one, FAIRINO's published lengths for that model.
      try {
        const fitted = modelFromGateway(await api.get('/api/v1/model'));
        if (fitted) { MODELS[fitted.id] = fitted; named = fitted; }
      } catch (e) {
        try {
          const pub = modelFromReference(
            await api.get(`/api/v1/arms/${encodeURIComponent(aid)}`));
          if (pub) {
            MODELS[pub.id] = pub; named = pub;
            log(`${aid.toUpperCase()}: drawn from FAIRINO’s published lengths `
              + 'until the gateway has fitted this controller', 'warn');
          }
        } catch {
          log(`no kinematic model for ${r.model} yet: ${e.message}`, 'warn');
        }
      }
    }
    if (r.arm && r.arm.spec) {
      const s = r.arm.spec;
      $('sc-robot-name').title = `${s.label}: ${s.rated_payload_kg} kg rated `
        + `(${s.max_payload_kg} kg max), ${s.reach_mm} mm reach`;
    }
    const set = named === MODELS.sim ? [MODELS.sim] : [named, MODELS.sim];
    candidates = set.map((m) => ({ model: m, sum: 0, n: 0 }));
    model = named;
    $('model-note').textContent = 'identifying kinematic model…';
  } catch (e) {
    $('sc-robot-name').textContent = 'no controller';
    if (e instanceof ApiError && e.status === 401) {
      toast('This gateway requires an API key — set one in the sidebar', 'warn', true);
      log('401: gateway requires an API key (sidebar → key)', 'err');
    } else {
      log(`cannot identify controller: ${e.message}`, 'err');
    }
    showModelNote();
  }

  try {
    const l = await api.limits();
    if (l && l.limits) lastLimits = l.limits.map((x) => [x.min, x.max]);
  } catch { /* the stream carries limits too */ }

  await loadToolFrame();
  await loadMode();
  speedSays.release();
  refreshForceControl();
  refreshDrift();
  setInterval(refreshDrift, 10000);

  stream.connect();
  events.onEvent = onGatewayEvent;
  events.connect();
  selectTab(location.hash.slice(1) || 'operate', false);

  // No release-on-unload: sendBeacon cannot carry the control-token header,
  // and a closed tab simply stops heartbeating — the lease lapses within its
  // TTL, which is exactly the failure mode the gateway watchdog handles.
}

/** Teach reads its points again while it is the page on screen; a hidden
 * Teach reads them when it is opened. One read for a burst, since a script
 * may write fifty points in a second. */
let posesTimer = null;
function pointsMayHaveChanged() {
  const t = ALL_PANELS.teach;
  const sec = document.querySelector('section[data-tab="teach"]');
  if (t && t.refreshPoints && sec && !sec.hidden) {
    clearTimeout(posesTimer);
    posesTimer = setTimeout(() => t.refreshPoints(), 300);
  }
}

/** React to a pushed gateway event.
 *
 * These are edges, not samples: each one happened once, just now. The
 * watchdog stop is the one that matters most — the gateway halting the arm
 * because a client vanished mid-move previously had no way to reach a
 * person at all.
 */
function onGatewayEvent(e) {
  const kind = e.kind || '';
  // A gap is never silent: the gateway counts the events it had to drop
  // for a console that fell behind, and puts the count on the next event
  // it sends, whatever that event is. So it is read here, before any
  // handler below returns. What was dropped is not known. It may have been
  // a point, so Teach reads its points again.
  if (e.dropped) {
    log(`${e.dropped} event(s) dropped — this console fell behind`, 'warn');
    pointsMayHaveChanged();
  }
  // A taught point written, captured, renamed or deleted by anyone: a
  // script, an agent, another console.
  if (kind.startsWith('audit.poses.')) {
    pointsMayHaveChanged();
    return;
  }
  if (kind === 'audit.watchdog.stop') {
    // A closed tab's lease runs out with the arm at rest. A red card that
    // stays, saying the arm was STOPPED, then alarmed every console in the
    // room over nothing; it stays for when something was moving.
    //
    // "At rest" is what this page read, so it holds only while the page is
    // reading: lastMoveAt and the program state stand still when the stream
    // stops, the gateway repeats an old frame or the robot link is down,
    // and a joint position that was not a number moves nothing either. Then
    // the page says that it cannot tell, on the card that stays.
    const seen = streamState === 'live' && !jointsUnknown;
    const still = seen && Date.now() - lastMoveAt > 3000 && !programBusy();
    if (still) {
      toast(`Control held by ${e.actor || 'a client'} ran out. The gateway `
            + 'ran its stop routine; the arm was already still.', 'warn');
    } else if (!seen) {
      toast(`Control held by ${e.actor || 'a client'} ran out and the `
            + 'gateway ran its stop routine. This console had no live data '
            + 'from the robot, so it cannot tell whether the arm was moving. '
            + 'Check the arm.', 'err', true);
    } else {
      toast(`Watchdog STOPPED the arm — ${e.actor || 'a client'} `
            + `stopped renewing its lease`, 'err', true);
    }
    log(`watchdog stop (${e.actor || 'unknown'}: ${e.reason || 'lapsed'})`,
        'err');
    return;
  }
  if (kind === 'audit.control.refused') {
    onControlAsked(e);
    return;
  }
  if (kind === 'audit.frames.tool') {
    loadToolFrame();               // the 3D tool follows the new offset
    return;
  }
  // A notice left on the start of a program by a client that has plans for
  // it, or taken off again (startnotice.js). Programs looks at the program
  // state every two seconds; Develop is told here.
  if (kind === 'audit.program.start_notice'
      || kind === 'audit.program.start_notice_cleared') {
    const line = noticeEventLine(e);
    if (line) log(line, kind === 'audit.program.start_notice' ? 'warn' : '');
    if (ALL_PANELS.develop && ALL_PANELS.develop.look) ALL_PANELS.develop.look();
    return;
  }
  // A Lua program written to the controller, through either upload route.
  // The gateway carries a detail named kind as item_kind (fairino-fws #29);
  // before that fix these events never arrived at all.
  const lua = kind === 'audit.program.upload'
    || (kind === 'audit.file.upload' && e.item_kind === 'lua');
  if (lua && e.name) {
    log(`${e.name} uploaded to the controller by ${e.actor || 'a client'}`, 'ok');
    offerProgram(e.name, e.actor);
    if (ALL_PANELS.programs && ALL_PANELS.programs.refresh) ALL_PANELS.programs.refresh();
    return;
  }
  if (kind === 'fault.latched') {
    const text = e.text || `${e.main}/${e.sub}`;
    toast(`Fault ${text}`, 'err');
    log(`fault latched ${text}`, 'err');
    if (ALL_PANELS.faults && ALL_PANELS.faults.refresh) {
      ALL_PANELS.faults.refresh();
      // The gateway fetches the controller's own log a few seconds later.
      setTimeout(() => ALL_PANELS.faults.refresh(), 12000);
    }
    return;
  }
  if (kind === 'fault.followed') {
    const text = e.text || `${e.main}/${e.sub}`;
    log(`fault ${text} followed ${e.after}; the first is the likely cause`, 'err');
    toast(`Fault ${e.main}/${e.sub} after ${e.after} (the first is the likely cause)`, 'err');
    if (ALL_PANELS.faults && ALL_PANELS.faults.refresh) ALL_PANELS.faults.refresh();
    return;
  }
  if (kind === 'force.control_may_be_on') {
    log(`force control may still be on (fault ${e.main}/${e.sub})`, 'warn');
    refreshForceControl();
    return;
  }
  if (kind === 'fault.cleared') {
    log('fault cleared', 'ok');
    if (ALL_PANELS.faults && ALL_PANELS.faults.refresh) ALL_PANELS.faults.refresh();
    return;
  }
  if (kind === 'telemetry.down') {
    log('telemetry stream went down', 'warn');
    return;
  }
  if (kind === 'telemetry.up') {
    log('telemetry stream restored', 'ok');
    return;
  }
  if (kind === 'recording.dumped') {
    // The flight recorder wrote the seconds BEFORE the fault. Saying so is
    // the difference between that file existing and anyone knowing it does.
    toast(`Flight recorder saved ${e.file}`, '', false);
    log(`flight recorder dumped ${e.file}`, 'ok');
    return;
  }
}

// Panels rebuild rows after their own fetches; they raise this when their
// commanding controls need gating against the current lease.
document.addEventListener('fws-sync', () => syncControls());

/* ------------------------------------------------------ idle release */

/* Holding control blocks everyone else: the operator panel, an agent
 * uploading a program, a second laptop. Nobody at the cell can see which
 * forgotten tab holds it, and there is no teach pendant to take it back.
 * So the console lets go by itself once it has been idle for a while.
 *
 * Idle means: no command from this page, the joints still, and no program
 * running or paused. A running program never counts as idle, because the
 * lease is that program's dead-man: releasing it would leave the program
 * with nobody whose disappearance stops it.
 *
 * Releasing on purpose does not fire the watchdog, so nothing stops. */
const IDLE_KEY = 'fws-idle-release-min';
const IDLE_WARN_S = 30;
let idleCard = null;
let idleDeadline = 0;
let keptAt = 0;

function idleMinutes() {
  try {
    const v = Number(localStorage.getItem(IDLE_KEY));
    return Number.isFinite(v) && localStorage.getItem(IDLE_KEY) !== null ? v : 5;
  } catch { return 5; }
}

function setIdleMinutes(min) {
  try { localStorage.setItem(IDLE_KEY, String(min)); } catch { /* private mode */ }
  log(min ? `control is released after ${min} min idle`
          : 'control is kept while idle', 'ok');
}

function dropIdleCard() {
  idleCard?.remove();
  idleCard = null;
  idleDeadline = 0;
}

function programBusy() {
  return programState === 2 || programState === 3;
}

/** Seconds this console has done nothing with the control it holds. */
function idleFor() {
  const last = Math.max(api.lastWriteAt || 0, lastMoveAt, leaseAcquiredAt, keptAt);
  return (Date.now() - last) / 1000;
}

function checkIdle() {
  const min = idleMinutes();
  if (!lease.held || !min || readOnly || commanding || programBusy()) {
    dropIdleCard();
    return;
  }
  const idle = idleFor();
  if (idle < min * 60) {
    dropIdleCard();                  // something happened: the card is moot
    return;
  }
  if (!idleCard) {
    idleDeadline = Date.now() + IDLE_WARN_S * 1000;
    idleCard = askCard('Releasing control',
      '', [
        ['Keep control', () => { keptAt = Date.now(); dropIdleCard(); }, true],
        ['Release now', () => releaseIdle()],
      ]);
  }
  const left = Math.max(0, Math.round((idleDeadline - Date.now()) / 1000));
  const quiet = idle < 120 ? `${Math.round(idle)} s` : `${Math.floor(idle / 60)} min`;
  idleCard.setBody(`Nothing has happened here for ${quiet}. Control is `
    + `released in ${left} s so others can take it. Nothing stops.`);
  if (left <= 0) releaseIdle();
}

async function releaseIdle() {
  dropIdleCard();
  if (!lease.held || programBusy()) return;
  await run('released control (idle)', () => lease.release());
  log(`released control after ${idleMinutes()} min idle`, 'ok');
}

setInterval(checkIdle, 1000);

/** Someone else asked for control that this console holds. */
function onControlAsked(e) {
  if (!lease.held || e.holder !== lease.clientId) return;
  const who = e.actor || 'Another client';
  const where = e.address ? ` (${e.address})` : '';
  log(`${who}${where} asked for ${e.domain || 'control'}`, 'warn');
  if (document.querySelector('.toast.ask[data-asker="' + CSS.escape(who) + '"]')) return;
  const busy = programBusy();
  const card = askCard(`${who}${where} asks for control`,
    busy
      ? 'They were turned away because this console holds control. A program '
        + 'is running, so release after it ends: until then this console is '
        + 'what stops it if the connection drops.'
      : 'They were turned away because this console holds control. '
        + 'Releasing does not stop anything.',
    busy
      ? [['OK', () => {}, true]]
      : [['Release control', () => run('released control', () => lease.release()), true],
         ['Keep it', () => { keptAt = Date.now(); }]]);
  card.dataset.asker = who;
}

/* ---------------------------------------------------------- field names */

// The pages draw themselves again and again, so the names are given after
// the page has settled, not once.
{
  let due = 0;
  const run = () => { due = 0; nameFields(document); };
  new MutationObserver(() => { if (!due) due = setTimeout(run, 250); })
    .observe(document.querySelector('main') || document.body,
      { childList: true, subtree: true });
  run();
}

/* ------------------------------------------------------- palette sources */

registerPalette(() => TABS.map(([id, label]) => ({
  group: 'Panel', label, hint: '', place: true, run: () => selectTab(id),
})));

// What is on the pages, by the name a person at the cell would type. The
// page names alone do not find "payload" or "outputs".
const PLACES = [
  ['operate', 'Jog the arm', 'move joint cartesian step'],
  ['operate', 'Take or release control', 'lease master lock'],
  ['operate', 'Arm power and mode', 'enable disable auto manual'],
  ['operate', 'Global speed', 'percent slower faster speed override program speed'],
  ['operate', 'Joint angles, torques and wrist force', 'live readings'],
  ['programs', 'Upload, load and run a program', 'lua start pause resume'],
  ['programs', 'Global speed', 'percent slower faster speed override program speed'],
  ['templates', 'Make a program from a template', 'painting pick and place palletise'],
  ['teach', 'Teach points', 'capture pose waypoint save position'],
  ['teach', 'Hand-guide the arm', 'drag free drive compliant'],
  ['teach', 'Record and replay a path', 'trajectory by hand'],
  ['setup', 'Payload: what the arm carries', 'mass weight centre of gravity load'],
  ['setup', 'Tool point (TCP)', 'tool frame offset tcp calibrate'],
  ['setup', 'Work frame', 'user frame workpiece coordinate wobj'],
  ['endeffectors', 'Mount a tool', 'end effector gripper sander tool change shape library'],
  ['config', 'Robot state and frame slots', 'velocity flange pose'],
  ['overview', 'What needs attention', 'warnings health check'],
  ['faults', 'Faults and the code table', 'error alarm code look up'],
  ['io', 'Inputs and outputs', 'digital analog di do ai ao signal'],
  ['force', 'Force sensor: set it up, and its plot over time', 'zero ft wrist torque commission setup mount payload weight verify plot graph chart export csv'],
  ['drives', 'Drives: each joint\'s motor', 'current temperature speed torque amps heat servo'],
  ['controller', 'Controller, versions and upgrade', 'firmware software update support bundle'],
  ['audit', 'Who did what', 'audit trail history log'],
];
registerPalette(() => PLACES.map(([id, label, words]) => ({
  group: 'Go to', label, words, place: true,
  hint: (TABS.find(([t]) => t === id) || [])[1] || '',
  run: () => selectTab(id),
})));

registerPalette(() => [
  { group: 'Action', label: lease.held ? 'Release control' : 'Take control',
    run: () => $('btn-lease').click() },
  { group: 'Action', label: idleMinutes()
      ? `Keep control while idle (now released after ${idleMinutes()} min)`
      : 'Release control after 5 min idle',
    run: () => setIdleMinutes(idleMinutes() ? 0 : 5) },
  { group: 'Action', label: 'STOP the robot', hint: 'Esc',
    run: () => $('btn-stop').click() },
  { group: 'Action', label: 'Reset faults', run: () => $('btn-reset').click() },
  { group: 'Action', label: 'Switch to AUTO mode',
    run: () => modeSeg.querySelector('[data-mode="auto"]')?.click() },
  { group: 'Action', label: 'Switch to MANUAL mode',
    run: () => modeSeg.querySelector('[data-mode="manual"]')?.click() },
  { group: 'Action', label: 'Fit the 3D view', run: () => view.fit() },
  { group: 'Action', label: 'Edit zones (tables, columns, walls)',
    run: () => { selectTab('operate'); zonesUi?.open(); } },
  { group: 'Action', label: 'Clear the TCP trail', run: () => view.clearTrail() },
  { group: 'Action', label: 'Cycle the theme', run: () => $('btn-theme').click() },
  { group: 'Action', label: 'Set the API key', run: () => $('btn-key').click() },
  { group: 'Action', label: 'Keyboard shortcuts', hint: '?',
    run: () => shortcutsSheet(SHORTCUTS) },
  ...['iso', 'front', 'back', 'left', 'right', 'top'].map((v) => ({
    group: 'View', label: `${v.toUpperCase()} viewpoint`,
    run: () => document.querySelector(`[data-view="${v}"]`)?.click(),
  })),
]);

// Endpoints and wire commands are fetched once, on first palette open.
let specCache = null;
registerPalette(async () => {
  specCache = specCache || await api.get('/openapi.json');
  const out = [];
  for (const [path, item] of Object.entries(specCache.paths)) {
    for (const method of Object.keys(item)) {
      if (!['get', 'post', 'put', 'delete', 'patch'].includes(method)) continue;
      out.push({
        group: 'Endpoint',
        label: `${method.toUpperCase()} ${path.replace('/api/v1', '')}`,
        hint: '', 
        run: () => {
          selectTab('api');
          // Let the panel build, then filter it down to this operation.
          setTimeout(() => {
            const q = document.getElementById('api-q');
            if (!q) return;
            q.value = path.replace('/api/v1', '');
            q.dispatchEvent(new Event('input'));
            document.querySelector('#api-list .api-op')?.click();
          }, 350);
        },
      });
    }
  }
  return out;
});

let cmdCache = null;
registerPalette(async () => {
  cmdCache = cmdCache || (await api.get('/api/v1/commands?limit=1000')).commands;
  return (cmdCache || []).map((c) => ({
    group: 'Command', label: c.name, hint: c.danger,
    run: () => {
      selectTab('commands');
      setTimeout(() => {
        const q = document.getElementById('cmd-q');
        if (!q) return;
        q.value = c.name;
        q.dispatchEvent(new Event('input'));
        document.querySelector('#cmd-list .api-op')?.click();
      }, 400);
    },
  }));
});

boot();

// Debug handle for driving the console from automation; not a public API.
window.fwsDebug = { view, lease, get model() { return model; } };
