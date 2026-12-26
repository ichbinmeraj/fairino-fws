// Global speed: what the gateway knows of it, beside the buttons that set it.
//
// The global speed scales every motion of the arm, a program's too. The
// gateway cannot read it back, so what it vouches for is the value last set
// through it, and only while it has kept the controller in view since.
// GET /api/v1/robot/speed says which it is, and costs the controller no
// call.
//
// This is the one control for it, in the Master card on Operate and in the
// Run column on Programs. It shows the gateway's answer and nothing of its
// own: a button reads as pressed while the gateway vouches for that speed,
// never because it was pressed here. The buttons on Programs used to show
// the last press for as long as the page stayed open, also on a gateway
// that had been restarted since and vouched for no speed.
//
// On Operate it is one row, as high as its buttons. The Master card shares
// its column with the jog pad, which stays whole on screen beside the arm,
// and a laptop screen 720 px high has no room for more. So the name stands
// over the state, and the sentence that goes with the state is under the
// buttons on Programs only; on Operate it is the state's tooltip, what a
// screen reader is given with the buttons, and one line in the activity
// list while no speed is vouched for.

/** The speeds that have a button. Any other is set from the replay card on
 * Teach or through the API, and is shown here all the same. */
export const CHOICES = [5, 10, 25, 50, 100];

const say = (e) => {
  const d = e && e.body && e.body.detail;
  if (d && typeof d === 'object' && d.message) return d.message;
  return (e && e.message) || String(e);
};

const number = (v) => typeof v === 'number' && Number.isFinite(v);

/** A speed as the gateway gives it, or null for anything that is not one. */
const percentage = (v) => (number(v) && v > 0 && v <= 100 ? v : null);

// The answer right after a press is a tenth of a second old.
const ago = (s) => (!number(s) ? '' : s < 5 ? 'just now' : s < 120
  ? `${Math.round(s)} s ago` : s < 7200
    ? `${Math.round(s / 60)} min ago`
    : `${Math.round(s / 3600)} h ago`);

/** What the control shows for an answer of GET /robot/speed (`gs`), or for
 * none: before the first answer, and after a read that failed (`failed`
 * holds why).
 *
 * `text` is the state beside the label and `pressed` the speed whose button
 * reads as pressed. Both are a speed only where the gateway vouches for
 * one: what was set once is given in `line`, in words, and never on a
 * button. `unknown` marks the control the way the mode switch is marked
 * while the mode is not known. `title` holds the gateway's own reason, for
 * whoever wants all of it. `activity` is the one line for the activity
 * list while the gateway has answered and vouches for no speed: it holds
 * no age, so that it is the same line for as long as that lasts. */
export function speedState(gs, failed = null) {
  const none = { text: 'Checking…', unknown: false, pressed: null,
                 line: '', title: '', activity: null };
  if (!gs) {
    return failed == null ? none : {
      ...none, text: 'Not read', unknown: true,
      line: `The gateway did not say what the speed is: ${failed}.` };
  }
  const rep = gs.reported || null;
  if (gs.known) {
    const pct = percentage(gs.percent);
    if (pct === null) {
      return { ...none, text: 'Not read', unknown: true,
               line: "The gateway's answer about the speed holds no number." };
    }
    const age = ago(gs.age_s);
    const set = age ? `Set ${age}. ` : '';
    if (rep && rep.agrees === true) {
      return { ...none, text: `${pct}%`, pressed: pct,
               line: `${set}The controller's status agrees.` };
    }
    const title = [gs.note, rep && rep.not_compared
      ? `Not compared with the controller's status: ${rep.not_compared}`
      : null].filter((t) => typeof t === 'string' && t)
      .map((t) => `${t}.`).join(' ');
    return { ...none, text: `${pct}%`, pressed: pct,
             line: `${set}The pendant can change it unseen.`, title };
  }
  const title = typeof gs.why === 'string' ? gs.why : '';
  const last = gs.last_set && percentage(gs.last_set.percent) !== null
    ? gs.last_set : null;
  if (!last) {
    return { text: 'Not set', unknown: true, pressed: null,
             line: 'Not set through the gateway yet, so not known. Set it '
               + 'before a run.',
             title,
             activity: 'Global speed not set yet: choose it in the Master '
               + 'card before a run.' };
  }
  // The one case where the controller said something: its status carries
  // another speed than the one that was set. Both are given, as numbers.
  // "Unknown" is the Master card's word for arm power and for the mode
  // while the gateway cannot say.
  if (rep && rep.agrees === false && number(rep.speed_scale_auto)) {
    const both = `he controller's status reads ${
      +(rep.speed_scale_auto * 100).toFixed(1)}%, and ${
      last.percent}% was set through the gateway. Set it again.`;
    return { text: 'Unknown', unknown: true, pressed: null,
             line: `T${both}`, title,
             activity: `Global speed unknown: t${both}` };
  }
  const age = ago(last.age_s);
  const then = 'gateway does not vouch for that now. Set it again before a '
    + 'run.';
  return { text: 'Unknown', unknown: true, pressed: null,
           line: `Last set: ${last.percent}%${age ? ` (${age})` : ''}. The ${
             then}`,
           title,
           activity: `Global speed unknown: ${last.percent}% was last set, `
             + `and the ${then}` };
}

/* ------------------------------------------------------------ the answer */

// One answer for every control of a page: the gateway is asked once, and
// what one control shows another shows too.
const stores = new WeakMap();

function storeFor(api, log) {
  let s = stores.get(api);
  if (s) return s;
  // controls: {host, paint, ask} of each control that was made.
  // told: the line the activity list was given last.
  s = { gs: null, failed: null, controls: new Set(), asking: null,
        again: false, told: null };
  /** Say in the activity list that no speed is vouched for: once for as
   * long as that lasts, and again the next time. A read that failed is no
   * answer, and says nothing new. */
  const tell = () => {
    if (!s.gs) return;
    const { activity } = speedState(s.gs);
    if (activity && activity !== s.told) log(activity);
    s.told = activity;
  };
  /** Ask the gateway and repaint. A call that comes while one is under way
   * has the gateway asked once more after it: an answer from before a
   * speed was set is never the last one shown. */
  s.refresh = () => {
    if (s.asking) { s.again = true; return s.asking; }
    s.asking = (async () => {
      do {
        s.again = false;
        try {
          s.gs = await api.get('/api/v1/robot/speed');
          s.failed = null;
        } catch (e) {
          // No answer is no speed: what was read before is not kept on
          // screen as if it still held.
          s.gs = null;
          s.failed = say(e);
        }
      } while (s.again);
      s.asking = null;
      tell();
      for (const c of s.controls) c.paint();
    })();
    return s.asking;
  };
  /** Whether a speed may be sent: every control's `ask` says yes, asked
   * one after the other. */
  s.allows = async (pct) => {
    for (const c of s.controls) {
      if (c.ask && !(await c.ask(pct))) return false;
    }
    return true;
  };
  const shown = () => [...s.controls].some(
    (c) => !(c.host.closest('section') || {}).hidden);
  // Every three seconds while a control is on screen, and at once when one
  // comes back on screen: the speed may have been set meanwhile, from
  // another page or another client.
  let n = 0;
  let seen = false;
  setInterval(() => {
    if (document.hidden || !shown()) { seen = false; return; }
    n += 1;
    if (!seen || n % 3 === 0) s.refresh();
    seen = true;
  }, 1000);
  stores.set(api, s);
  return s;
}

/* ----------------------------------------------------------- the control */

let made = 0;

/** Put the control into `host`: one row, the name over the state and the
 * buttons beside them, as in the Master card, or with `heading: true` a
 * card heading, the buttons and the sentence that goes with the state, as
 * on Programs.
 * `beforeSet(percent)`, when given, is asked before a speed is sent and a
 * false answer keeps it from being sent: from this control and from every
 * other one of the page, because a press is the same press wherever the
 * button is. Returns {refresh}. */
export function globalSpeedControl(host, api, log, toast,
                                   { heading = false, beforeSet = null } = {}) {
  made += 1;
  const legend = `gs-legend-${made}`;
  const sentence = `gs-line-${made}`;
  const about = 'Scales every motion of the arm, a program\'s too. The '
    + 'speed of a jog step is the slider in the jog pad.';
  // In the row the buttons carry the number alone, for the room; what each
  // is called has the unit.
  const buttons = `<span class="seg${heading ? ' prog-speed' : ''}"
        data-gs="buttons" role="group" aria-labelledby="${legend}"
        aria-describedby="${sentence}">${CHOICES.map((v) =>
    `<button data-cmd="1" data-speed="${v}" aria-label="${v}%"
        aria-pressed="false">${v}${heading ? '%' : ''}</button>`).join('')}</span>`;
  // In a heading the state keeps its own case: a card heading is set in
  // capitals, and "NOT SET" would read as a second heading.
  host.innerHTML = heading
    ? `<h2 style="margin-top:16px"><span id="${legend}" data-gs="label"
          title="${about}">Global speed</span>
        <span class="spacer"></span><b class="small" data-gs="state"
          style="text-transform:none;letter-spacing:0;color:var(--text)"></b></h2>
      ${buttons}
      <div class="small faint" id="${sentence}" data-gs="line"
           style="margin-top:6px"></div>`
    : `<div class="field-row gs-row">
        <span class="gs-name">
          <label id="${legend}" data-gs="label" title="${about}">Global speed</label>
          <b class="small" data-gs="state"></b>
        </span>
        ${buttons}
        <span class="sr-only" id="${sentence}" data-gs="line"></span>
      </div>`;
  const $ = (s) => host.querySelector(`[data-gs="${s}"]`);
  const store = storeFor(api, log);

  const paint = () => {
    const shown = speedState(store.gs, store.failed);
    $('state').textContent = shown.text;
    $('line').textContent = shown.line;
    if (!heading) $('state').title = shown.line;
    $('buttons').classList.toggle('unknown', shown.unknown);
    $('buttons').title = shown.title;
    for (const b of host.querySelectorAll('button[data-speed]')) {
      b.setAttribute('aria-pressed',
        String(shown.pressed === Number(b.dataset.speed)));
    }
  };

  let busy = false;
  for (const b of host.querySelectorAll('button[data-speed]')) {
    b.onclick = async () => {
      if (busy) return;               // one press, one write
      busy = true;
      try {
        const pct = Number(b.dataset.speed);
        if (!(await store.allows(pct))) return;
        try {
          await api.put('/api/v1/robot/speed', { percent: pct });
          log(`global speed set to ${pct}%`, 'ok');
        } catch (e) {
          toast(say(e), 'err');
          log(`global speed: ${say(e)}`, 'err');
        }
        // Asked again either way: what the button did is what the gateway
        // says of the speed now.
        await store.refresh();
      } finally {
        busy = false;
      }
    };
  }

  store.controls.add({ host, paint, ask: beforeSet });
  paint();
  store.refresh();
  return { refresh: store.refresh };
}
