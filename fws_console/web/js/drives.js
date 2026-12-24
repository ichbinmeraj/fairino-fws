// The Drives page: what each joint's drive is doing.
//
// Over CNDE the gateway asks the controller for joint speed, motor current
// and drive temperature, and every status frame carries them under
// `dynamics` (fairino-fws docs/cnde.md). Nothing in the gateway decides on
// them. This page shows them per joint, with joint torque beside them under
// the label it has on the Operate page.
//
// A column with nothing to show says why, and the reasons are the
// gateway's own: a name the controller refused is in the frame's
// `refused_fields`, a reading that was not a number is in `not_finite`,
// and the 8083 source has no `dynamics` at all.
//
// A unit stands over a column only where something supports it. A torque
// nobody has confirmed has none (readings.js). And an FR20 on robot
// software 3.9.8 sent the same six numbers as current and as torque: where
// a controller does that the page says so, and puts no "A" over a number
// that is also called a torque (fairino-fws docs/joint-torque.md).
import { fixed, robotSeen, torqueShown } from './readings.js';
import { MAX_FRAME_AGE_S } from './stream.js';
import { withheldIn } from './withheld.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

/** The readings from `dynamics`, in reading order. `cnde` is the name the
 * gateway asks the controller for. The units are the vendor SDK's (Python
 * SDK, RobotStatePkg): it gives deg/s and A, and none for the temperature. */
const DRIVE = [
  { key: 'joint_vel', cnde: 'actual_joint_vel', label: 'Speed', unit: '°/s',
    digits: 2,
    about: 'Joint speed, as the controller reports it. The vendor\'s SDK '
      + 'gives the unit as deg/s.' },
  { key: 'joint_current', cnde: 'actual_joint_current', label: 'Current',
    unit: 'A', digits: 3,
    about: 'Motor current, as the controller reports it. The vendor\'s SDK '
      + 'gives the unit as A. On an FR20 with robot software 3.9.8 the '
      + 'controller sent the same numbers as current and as torque. Where '
      + 'it does, the page shows them without a unit.' },
  { key: 'joint_temp', cnde: 'actual_joint_temp', label: 'Temperature',
    unit: '°C', digits: 1,
    about: 'Drive temperature, as the controller reports it. The vendor\'s '
      + 'SDK names no unit. On an FR20 with robot software 3.9.8 it read 41 '
      + 'to 55 with the arm at rest, which fits °C.' },
];
/** Joint torque has no unit of its own here: it takes the one
 * torqueShown() gives, which is none until a person has confirmed what the
 * reading measures. Three decimals, as for the current: as the controller
 * reports them, an FR20's joint 4 read 0.078. */
const TORQUE = {
  key: 'joint_torque', label: 'Torque', unit: '', digits: 3,
  about: 'Joint torque, the reading of the Operate page, as the controller '
    + 'reports it. The vendor\'s documents give N·m. Until a person has '
    + 'confirmed that on this robot software it is marked unconfirmed and '
    + 'shown without a unit, and nothing relies on it. On an FR20 with '
    + 'robot software 3.9.8 one unit of it was about 140 N·m at the joint.' };

/** Said when current and torque are one reading. */
const SAME_READING = 'Current and torque are the same numbers: this robot '
  + 'software sends one reading under both names. One number cannot be '
  + 'both amperes and N·m, so the current column has no unit.';

/** No frame from the gateway for this long: the numbers are not live. */
const SILENT_MS = 1500;

const six = (v) => (Array.isArray(v) && v.length >= 6 ? v.slice(0, 6) : null);

/** "Speed", "Current and temperature", "Speed, current and temperature". */
function named(labels) {
  const low = labels.map((l, i) => (i ? l.toLowerCase() : l));
  return low.length > 1
    ? `${low.slice(0, -1).join(', ')} and ${low[low.length - 1]}` : low[0];
}

const and = (words) => (words.length > 1
  ? `${words.slice(0, -1).join(', ')} and ${words[words.length - 1]}`
  : words[0]);

/** Why the columns named have nothing to show, as one sentence. */
const WHY = {
  source: (cols) => `${named(cols.map((c) => c.label))}: the gateway reads `
    + `${cols.length > 1 ? 'these' : 'this'} from the controller's CNDE `
    + 'channel, which robot software 3.9.5 and newer has. This gateway is '
    + 'reading the status frame on port 8083.',
  refused: (cols) => `${named(cols.map((c) => c.label))}: this robot software `
    + `does not send ${cols.length > 1 ? 'them' : 'it'} (the controller `
    + `refused the name${cols.length > 1 ? 's' : ''} `
    + `${and(cols.map((c) => c.cnde))}).`,
  withheld: (cols) => `${named(cols.map((c) => c.label))}: withheld, because `
    + 'the robot sent values that are not numbers (NaN or infinity). Shown '
    + 'again with the next good frame.',
  missing: (cols) => `${named(cols.map((c) => c.label))}: not in the robot's `
    + 'status data.',
};

/** Two numbers are one when they differ by no more than the gateway's
 * rounding of the torque (five decimals) and a thousandth of the largest. */
const ROUNDING = 1e-5;
const SAME_SHARE = 1e-3;

/**
 * Whether this frame's current and torque are the same six numbers.
 * @returns {boolean|null} null when the frame cannot say: one of the two
 *   is not there, or all of them are zero, and zero is zero in any unit.
 */
export function oneReading(f) {
  const current = six(f && f.dynamics && f.dynamics.joint_current);
  const torque = six(torqueShown(f).values);
  if (!current || !torque) return null;
  const largest = Math.max(...current.map(Math.abs), ...torque.map(Math.abs));
  if (!(largest > 0)) return null;
  const within = ROUNDING + SAME_SHARE * largest;
  return current.every((c, i) => Math.abs(c - torque[i]) <= within);
}

/** Draws in a row that must say the other thing before the page changes
 * what it holds: two seconds at four draws a second. */
export const HOLD_DRAWS = 8;
/** What the page holds before any frame could say. */
export const HELD_NOTHING = Object.freeze({ value: null, against: 0 });

/**
 * The page's verdict on current and torque being one reading, after one
 * more draw. The controller samples the two a moment apart: of 7171 frames
 * from an FR20, 25 differed. One such frame must not take the note away
 * and put a unit back for a quarter of a second.
 * @param {{value: boolean|null, against: number}} state  what is held
 * @param {boolean|null} now  what this draw's frame says (oneReading)
 */
export function heldVerdict(state, now) {
  if (now === null) return state;
  if (state.value === null || now === state.value) {
    return { value: now, against: 0 };
  }
  const against = state.against + 1;
  return against >= HOLD_DRAWS ? { value: now, against: 0 }
    : { value: state.value, against };
}

/**
 * What the page shows for one frame of /ws/state.
 * @param {object|null} f  the frame
 * @param {boolean|null} [same]  the page's held verdict on current and
 *   torque being one reading; without it the frame's own numbers decide
 * @returns {{waiting: boolean, columns: object[], notes: string[]}}
 *   waiting  true until a status frame has been read from the robot
 *   columns  the four columns; `values` is six numbers or null, `unit` is
 *            '' where nothing supports one, and `unconfirmed` is true for
 *            a torque nothing has confirmed
 *   notes    one sentence for each reason a column has nothing to show,
 *            and one when current and torque are one reading
 */
export function drivesShown(f, same) {
  const blank = (c) => ({ ...c, values: null, unconfirmed: false });
  if (!robotSeen(f)) {
    return { waiting: true, columns: [...DRIVE, TORQUE].map(blank),
             notes: ['Waiting for the robot.'] };
  }
  const dyn = f.dynamics || null;
  const withheld = withheldIn(f);
  const refused = Array.isArray(f.refused_fields) ? f.refused_fields : [];
  const reasons = new Map();   // reason -> its columns, in reading order
  const columns = DRIVE.map((c) => {
    const values = six(dyn && dyn[c.key]);
    if (!values) {
      const reason = !dyn && f.source !== 'cnde' ? 'source'
        : withheld.includes(`dynamics.${c.key}`) ? 'withheld'
          : refused.includes(c.cnde) ? 'refused' : 'missing';
      reasons.set(reason, [...(reasons.get(reason) || []), c]);
    }
    return { ...c, values, unconfirmed: false };
  });
  const notes = [...reasons].map(([reason, cols]) => WHY[reason](cols));
  const tq = torqueShown(f);
  columns.push({ ...TORQUE, unit: tq.unit, values: tq.values,
                 unconfirmed: tq.unconfirmed });
  if (!tq.values) notes.push(tq.note);
  const current = columns.find((c) => c.key === 'joint_current');
  const one = (same === undefined || same === null ? oneReading(f) : same);
  if (one === true && current.values && tq.values) {
    current.unit = '';
    notes.push(SAME_READING);
  }
  return { waiting: false, columns, notes };
}

/** A sentence when the numbers on the page are not live, else ''. The
 * gateway sends frames whether or not the robot does, and says how old the
 * robot's own frame was (`age_s`); `silentMs` is how long ago the gateway
 * itself was last heard. */
export function notLive(f, silentMs) {
  if (!f) return '';
  const whole = (s) => Math.max(1, Math.round(s));
  if (silentMs > SILENT_MS) {
    return `Not live: nothing from the gateway for ${whole(silentMs / 1000)} s. `
      + 'The numbers are the last ones received.';
  }
  if (typeof f.age_s === 'number' && f.age_s > MAX_FRAME_AGE_S) {
    return `Not live: the robot's last status data is ${whole(f.age_s)} s old. `
      + 'The numbers are the last ones it sent.';
  }
  return '';
}

/** The numbers change at the stream's rate; a table redrawn that fast
 * cannot be read. Four times a second can. */
const REDRAW_MS = 250;

/** Diagnose > Drives. Reads the frames the page already receives; it asks
 * the gateway for nothing. */
export function drives(root) {
  const cols = drivesShown(null).columns;
  const head = cols.map((c) => `<th title="${esc(c.about)}">${esc(c.label)}
    <span class="dim dr-unit" data-dr-unit="${esc(c.key)}">${esc(c.unit)}</span>${c.key === 'joint_torque'
    ? ' <span class="tag warn" id="dr-unconfirmed" hidden>unconfirmed</span>'
    : ''}</th>`).join('');
  const rows = [1, 2, 3, 4, 5, 6].map((j) => `<tr><td>J${esc(j)}</td>${
    cols.map((c) => `<td class="num" data-dr="${esc(c.key)}">—</td>`).join('')
  }</tr>`).join('');
  // What a column's name says when a pointer rests on it, for a screen
  // with no pointer: a pendant or a phone.
  const known = cols.map((c) =>
    `<p><b>${esc(c.label)}:</b> ${esc(c.about)}</p>`).join('');
  root.innerHTML = `
    <div class="card drives">
      <h2>Joint drives
        <span class="spacer"></span>
        <span class="small faint">from the robot's status data</span></h2>
      <p class="small dr-stale" id="dr-stale" role="status" hidden></p>
      <div class="scroll"><table id="dr-table">
        <thead><tr><th>Joint</th>${head}</tr></thead>
        <tbody>${rows}</tbody></table></div>
      <div id="dr-notes" class="small dim dr-notes"></div>
      <p class="small faint dr-about">Speed, current and temperature are
        shown as the controller sends them. Their units are the vendor's
        SDK's and have not been checked against a second source on a real
        arm; where the page has a reason to doubt one, it shows none and
        says why. Nothing in the gateway decides on these readings.</p>
      <details class="small faint more-list dr-known" id="dr-known">
        <summary>What is known about each column</summary>
        ${known}
      </details>
    </div>`;
  const cells = Object.fromEntries(cols.map((c) => [c.key,
    [...root.querySelectorAll(`td[data-dr="${c.key}"]`)]]));
  const units = Object.fromEntries(cols.map((c) => [c.key,
    root.querySelector(`[data-dr-unit="${c.key}"]`)]));
  const table = root.querySelector('#dr-table');
  const notesEl = root.querySelector('#dr-notes');
  const staleEl = root.querySelector('#dr-stale');
  const tag = root.querySelector('#dr-unconfirmed');
  let last = null, lastAt = 0, drawnAt = 0, notesShown = null;
  let held = HELD_NOTHING;

  const draw = () => {
    drawnAt = performance.now();
    held = heldVerdict(held, oneReading(last));
    const out = drivesShown(last, held.value);
    for (const c of out.columns) {
      units[c.key].textContent = c.unit;
      cells[c.key].forEach((td, i) => {
        td.textContent = c.values ? fixed(c.values[i], c.digits) : '—';
      });
    }
    tag.hidden = !out.columns.some((c) => c.unconfirmed);
    const text = out.notes.join('\n');
    if (text !== notesShown) {
      notesShown = text;
      notesEl.replaceChildren(...out.notes.map((n) => {
        const p = document.createElement('p');
        p.textContent = n;          // may name what the controller refused
        return p;
      }));
    }
    const stale = notLive(last, last ? performance.now() - lastAt : 0);
    staleEl.hidden = !stale;
    staleEl.textContent = stale;
    table.classList.toggle('dr-old', Boolean(stale));
  };

  document.addEventListener('fws-frame', (e) => {
    last = e.detail;
    lastAt = performance.now();
    // A hidden page costs one comparison a frame.
    if (root.hidden || lastAt - drawnAt < REDRAW_MS) return;
    draw();
  });
  // With the gateway silent no frame comes to say so.
  setInterval(() => { if (!root.hidden) draw(); }, 1000);
  drives.refresh = draw;
  draw();
}
