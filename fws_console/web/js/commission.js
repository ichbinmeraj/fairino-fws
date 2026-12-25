// Commission the sensor: the five steps of a force sensor's setup, in the
// order they have to be done, on one card.
//
// Every part was on the Force page already (the sensor frame, the reference
// frame, the payload, the zero), each as a card of its own with nothing to
// say which comes first or whether it was done. A zero taken before the
// payload was set is a zero of the wrong thing, and the page let it stand.
//
// The gateway keeps the record (GET /api/v1/force/commissioning) and this
// card draws it. A step that was done before an earlier one was done again
// reads "do again". The last step hangs a known weight on the tool and
// compares the change in the reading with it: the one check against
// something outside the sensor.
import { fixed, lastRead } from './readings.js';
import { block, dialog, esc } from './ui.js';

/** How long a reading is averaged for the weight check, and how much the
 * axes may move in that time for the tool to count as hanging still. */
export const AVERAGE_S = 1.0;
export const STILL_N = 0.5;

const STATE_WORDS = { done: 'done', todo: 'to do', redo: 'do again', failed: 'did not pass' };
const STATE_ROW = { done: 'ok', todo: 'note', redo: 'warn', failed: 'bad' };

const when = (ts) => (ts ? new Date(ts * 1000).toLocaleString() : '');
const nums = (v, d = 1) => (v || []).map((x) => fixed(Number(x), d)).join(', ');

/** What is on record for a step, as one line. */
function proof(id, sensor) {
  const s = sensor || {};
  if (id === 'mount' && s.mount) {
    return `slot ${s.mount.slot}, ${nums((s.mount.offset || []).slice(0, 3))} mm, `
      + `turned ${fixed(Number(s.mount.mount_angle_deg ?? 0), 1)}°`;
  }
  if (id === 'frame' && s.reference_frame) return `${s.reference_frame} frame`;
  if (id === 'payload' && s.payload_kg != null) {
    return `${fixed(Number(s.payload_kg), 3)} kg`
      + (s.payload_cog_mm ? `, centre ${nums(s.payload_cog_mm)} mm` : '');
  }
  if (id === 'zero' && s.zero) return `zeroed ${when(s.zero.at)}`;
  if (id === 'verify' && s.verify) {
    return `${fixed(Number(s.verify.known_mass_kg), 3)} kg read as `
      + `${fixed(Number(s.verify.measured_n), 2)} N of ${fixed(Number(s.verify.expected_n), 2)} N`;
  }
  return '';
}

/**
 * What the controller holds for the two payloads, for the line under the
 * payload step's form: text for markup, with the gateway's values escaped.
 * `pay` is GET /force/payload. While a program runs or is paused the
 * robot's is an earlier answer, and the line says so.
 */
export function payloadsHeld(pay) {
  if (!pay) return '';
  return `The controller holds ${esc(fixed(Number(pay.sensor_payload_kg), 3))} kg
      for the sensor${pay.robot_payload_kg != null
    ? ` and ${esc(fixed(Number(pay.robot_payload_kg), 3))} kg for the robot` : ''}${
    pay.robot_payload_not_read
      ? ` (the robot's: ${esc(lastRead(pay.robot_payload_not_read, pay.robot_payload_age_s))})` : ''}.`;
}

/**
 * What the card shows for one answer of GET /force/commissioning. Pure, so
 * it runs without a browser.
 * @returns {{head: string, rows: object[], open: string|null}}
 *   rows  one a step: {id, n, title, word, cls, proof, detail, open}
 *   open  the step whose controls are shown: the first not done
 */
export function stepsShown(c) {
  const steps = (c && c.steps) || [];
  const open = (c && c.next) || null;
  const rows = steps.map((s, i) => ({
    id: s.id, n: i + 1, title: s.title,
    word: STATE_WORDS[s.state] || s.state,
    cls: STATE_ROW[s.state] || 'note',
    proof: s.state === 'todo' ? '' : proof(s.id, c.sensor),
    detail: s.detail || '',
    open: s.id === open,
  }));
  const left = rows.filter((r) => r.cls !== 'ok').length;
  const head = !steps.length ? ''
    : c.complete ? 'All five steps are done. The sensor is ready for force work.'
      : `${left} of ${rows.length} steps left. Next: ${rows.find((r) => r.open).title.toLowerCase()}.`;
  return { head, rows, open };
}

/** Whether a mean reading is good enough to use, and why not. */
export function readingUsable(m) {
  if (!m || m.samples < 3) {
    return { ok: false, why: 'No force reading in the last second. The robot has to send one.' };
  }
  if (m.spread_n > STILL_N) {
    return { ok: false,
             why: `The reading moved by ${fixed(m.spread_n, 2)} N in the last second. `
               + 'Wait until the tool hangs still.' };
  }
  return { ok: true, why: '' };
}

const BODY = {
  mount: () => `
    <p class="small dim">A tool slot written as a sensor: where its measuring point
      sits above the flange, and how far it is turned about the flange axis. It is
      written on the card "Sensor frame" below.</p>
    <button class="btn btn-sm" data-go="mount">Go to sensor mounting</button>`,
  frame: () => `
    <p class="small dim">Whether "press along Z" means along the tool or along the
      robot base. Force programs take their axes from it. It is chosen on the card
      "Sensor frame" below.</p>
    <button class="btn btn-sm" data-go="frame">Go to reference frame</button>`,
  payload: (c, pay) => `
    <p class="small dim">Everything fixed <b>below</b> the sensor: the tool, its
      bracket, its cable up to the first clamp. The controller uses it to take the
      tool's weight out of its force control. It is not the robot's payload, which
      also counts what sits above the sensor.</p>
    <div class="form-grid cm-form">
      <label>Mass, kg <input id="cm-mass" type="number" min="0" max="50" step="0.001"
        value="${esc(pay?.sensor_payload_kg ?? '')}"></label>
      <label>Centre X, mm <input id="cm-cx" type="number" step="0.1"
        value="${esc(pay?.sensor_payload_cog_mm?.[0] ?? 0)}"></label>
      <label>Centre Y, mm <input id="cm-cy" type="number" step="0.1"
        value="${esc(pay?.sensor_payload_cog_mm?.[1] ?? 0)}"></label>
      <label>Centre Z, mm <input id="cm-cz" type="number" step="0.1"
        value="${esc(pay?.sensor_payload_cog_mm?.[2] ?? 0)}"></label>
    </div>
    ${pay ? `<p class="small faint">${payloadsHeld(pay)}</p>` : ''}
    <button class="btn btn-sm" id="cm-pay" data-cmd="1">Set sensor payload</button>`,
  zero: () => `
    <p class="small dim">With the tool mounted, hanging free, nothing touching it
      and the arm still. Whatever presses on the tool now is taken out of every
      later reading.</p>
    <button class="btn btn-sm" id="cm-zero" data-cmd="1">Zero the sensor</button>`,
  verify: () => `
    <p class="small dim">Hang a weight you have weighed on the tool and see whether
      the reading changes by that weight. Keep the arm where it is for both
      readings.</p>
    <div class="form-grid cm-form">
      <label>Mass of the weight, kg <input id="cm-known" type="number" min="0.001"
        max="50" step="0.001"></label>
    </div>
    <ol class="cm-verify small">
      <li><button class="btn btn-sm" id="cm-before">Take the reading without the weight</button>
        <span id="cm-before-val" class="mono"></span></li>
      <li>Hang the weight and wait until it hangs still.</li>
      <li><button class="btn btn-sm" id="cm-check" data-cmd="1" data-blocked="1"
        title="Take the reading without the weight first.">Check the reading with the weight</button></li>
    </ol>
    <p class="small" id="cm-msg" role="status"></p>`,
};

/** The card's inside. `plotLog` is the page's force record (forceplot.js);
 * `goTo(id)` brings a card of the Force page into view; `changed()` is
 * called after a step was done here. */
export async function commission(root, api, log, toast, { plotLog, goTo, changed }) {
  let c, pay = null;
  try {
    c = await api.get('/api/v1/force/commissioning');
  } catch (e) {
    root.innerHTML = `<div class="small">${e.status === 404
      ? 'This gateway is too old for the guided setup (needs GET /force/commissioning).'
      : esc(e.message)}</div>`;
    return;
  }
  const shown = stepsShown(c);
  if (shown.open === 'payload') {
    try { pay = await api.get('/api/v1/force/payload'); } catch { /* the form starts empty */ }
  }
  root.innerHTML = `
    <p class="cm-head" id="cm-head">${esc(shown.head)}</p>
    <ol class="cm-steps" id="cm-steps">${shown.rows.map((r) => `
      <li class="cm-step ${esc(r.cls)}${r.open ? ' open' : ''}" data-step="${esc(r.id)}"
        ${r.open ? 'aria-current="step"' : ''}>
        <div class="check-row ${esc(r.cls)}">
          <span class="check-mark"></span>
          <span><span class="faint">${esc(r.n)}.</span> <b>${esc(r.title)}</b>
            <span class="tag ${r.cls === 'warn' ? 'warn' : r.cls === 'bad' ? 'bad' : ''}"
              data-state>${esc(r.word)}</span></span>
          <span class="check-proof">${esc(r.proof)}${!r.open && r.cls !== 'note'
    ? ` <button class="btn btn-sm btn-ghost cm-again" data-again="${esc(r.id)}"
        aria-label="Do step ${esc(r.n)} again">Again</button>` : ''}</span>
        </div>
        ${r.detail ? `<p class="small dim cm-detail">${esc(r.detail)}</p>` : ''}
        ${r.open ? `<div class="cm-body">${BODY[r.id](c, pay)}</div>` : ''}
      </li>`).join('')}</ol>
    <p class="small faint">${esc(c.note || '')}</p>`;
  document.dispatchEvent(new CustomEvent('fws-sync'));

  const again = () => commission(root, api, log, toast, { plotLog, goTo, changed });
  const done = (text, mark) => {
    log(text, 'ok');
    if (mark) plotLog.mark(mark, Date.now());
    if (changed) changed();
    return again();
  };
  const fail = (what, e) => { log(`failed: ${what}: ${e.message}`, 'err'); toast(e.message, 'err'); };
  const bind = (sel, fn) => { const el = root.querySelector(sel); if (el) el.onclick = fn; };

  root.querySelectorAll('[data-go]').forEach((b) => { b.onclick = () => goTo(b.dataset.go); });
  // A step that is done can be done again: its controls open in place.
  root.querySelectorAll('[data-again]').forEach((b) => {
    b.onclick = async () => {
      const id = b.dataset.again;
      if (id === 'mount' || id === 'frame') { goTo(id); return; }
      let p = null;
      if (id === 'payload') {
        try { p = await api.get('/api/v1/force/payload'); } catch { /* empty form */ }
      }
      const div = document.createElement('div');
      div.className = 'cm-body';
      div.innerHTML = BODY[id](c, p);
      b.closest('.cm-step').append(div);
      b.remove();
      document.dispatchEvent(new CustomEvent('fws-sync'));
      wire();
    };
  });

  const wire = () => {
    bind('#cm-pay', async () => {
      const mass = parseFloat(root.querySelector('#cm-mass').value);
      const cog = ['#cm-cx', '#cm-cy', '#cm-cz'].map(
        (s) => parseFloat(root.querySelector(s).value) || 0);
      if (!(mass >= 0 && mass <= 50)) { toast('Mass must be 0 to 50 kg', 'err'); return; }
      if (!await dialog({
        title: `Set the sensor payload to ${fixed(mass, 3)} kg?`,
        body: `<p>The controller will take <b>${esc(fixed(mass, 3))} kg</b>, centred at
          ${esc(nums(cog))} mm, out of its force control. A wrong value makes a
          force-guarded move stop at the wrong force.</p><p>The sensor has to be
          zeroed again afterwards.</p>`,
        confirmLabel: 'Set payload', danger: true,
      })) return;
      try {
        await api.put('/api/v1/force/payload', { mass_kg: mass, cog_mm: cog, confirm: true });
      } catch (e) { fail('sensor payload', e); return; }
      await done(`sensor payload set to ${fixed(mass, 3)} kg`, 'payload set');
    });

    bind('#cm-zero', async () => {
      if (!await dialog({
        title: 'Zero the force sensor?',
        body: '<p>The current reading becomes zero. Do it with the tool hanging '
          + 'free, nothing touching it, and the arm still. Anything pressing on '
          + 'the tool now is baked into every later reading.</p>',
        confirmLabel: 'Zero now',
      })) return;
      try {
        await api.post('/api/v1/force/zero', { confirm: true });
      } catch (e) { fail('zero', e); return; }
      await done('force sensor zeroed', 'zeroed');
    });

    let before = null;
    const msg = root.querySelector('#cm-msg');
    bind('#cm-before', () => {
      const m = plotLog.mean(AVERAGE_S, Date.now());
      const use = readingUsable(m);
      if (!use.ok) { msg.textContent = use.why; return; }
      before = m.force;
      plotLog.mark('without weight', Date.now());
      root.querySelector('#cm-before-val').textContent = `${nums(before, 2)} N`;
      block(root.querySelector('#cm-check'), '');
      msg.textContent = 'Now hang the weight.';
      document.dispatchEvent(new CustomEvent('fws-sync'));
    });
    bind('#cm-check', async () => {
      const known = parseFloat(root.querySelector('#cm-known').value);
      if (!(known > 0 && known <= 50)) { msg.textContent = 'Write the mass of the weight first, in kg.'; return; }
      const m = plotLog.mean(AVERAGE_S, Date.now());
      const use = readingUsable(m);
      if (!use.ok) { msg.textContent = use.why; return; }
      let r;
      try {
        r = await api.post('/api/v1/force/commissioning/verify',
          { known_mass_kg: known, before, after: m.force });
      } catch (e) { fail('weight check', e); return; }
      plotLog.mark(r.verdict === 'pass' ? 'weight checked' : 'weight check failed', Date.now());
      log(`weight check: ${r.detail}`, r.verdict === 'pass' ? 'ok' : 'warn');
      if (changed) changed();
      await again();
      const out = root.querySelector('#cm-msg') || root.querySelector('#cm-head');
      if (r.verdict !== 'pass' && out) out.textContent = `Did not pass: it ${r.tolerance_note}.`;
    });
  };
  wire();
}
