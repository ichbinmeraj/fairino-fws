// What a card shows of a measured reading: the value, a label, or a reason.
//
// The gateway hands a reading on under its own name once something has
// confirmed it on this robot software. While it is only documented (sent
// where the manual puts it on 8083, or under its own name over CNDE, and
// compared with nothing yet) it comes under <name>_unconfirmed instead, and
// nothing in the gateway relies on it. A card draws either and labels the
// second. With neither it says why: an empty card reads like "this robot
// has no such sensor".
//
// An FR20 read over CNDE showed an empty Joint torque chart and no word
// (robot software 3.9.8, 23 Dec 2026). The gateway sent no labelled copy
// then, and the card's note asked for `frame_len`, which only 8083 has.
//
// A labelled reading has no unit. For joint torque the gateway confirms
// nothing by itself: on that FR20 the number agreed with the controller's
// own call, and one unit of it was about 140 N·m at the joint
// (fairino-fws docs/joint-torque.md). A unit is shown once a person has
// confirmed what the reading measures.
import { withheldIn } from './withheld.js';

/** A number with `digits` decimals. A reading that rounds to zero is
 * shown as zero: `(-0.004).toFixed(2)` is "-0.00", which reads like a small
 * push the other way. What is not a finite number is a dash. */
export function fixed(v, digits) {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—';
  const s = v.toFixed(digits);
  return Number(s) === 0 ? s.replace('-', '') : s;
}

/**
 * Beside a value the gateway did not read now: how long ago it was read,
 * and why not now. Plain text; '' for a value that was read now.
 *
 * The gateway does not ask the controller for the arm's payload while a
 * program runs or is paused, and answers with the controller's last answer
 * instead (fairino-fws docs/control-and-safety.md). `notRead` is its
 * reason and `ageS` the age of that answer in seconds. What the reason
 * holds in brackets is left out here, where one line has to do. With no
 * age there is no earlier answer, and the reason stands alone.
 */
export function lastRead(notRead, ageS) {
  if (!notRead) return '';
  const why = String(notRead).split(' (')[0];
  if (typeof ageS !== 'number' || !Number.isFinite(ageS)) return why;
  const ago = ageS < 90 ? `${Math.max(1, Math.round(ageS))} s`
    : ageS < 5400 ? `${Math.round(ageS / 60)} min`
      : `${Math.round(ageS / 3600)} h`;
  return `read ${ago} ago; ${why}`;
}

/** True once a status frame has been read from the robot, on either
 * source. 8083 names the frame's length; CNDE has no length and names its
 * layout from the first frame on. */
export function robotSeen(f) {
  return Boolean(f && (f.frame_len || f.layout === 'cnde'));
}

/**
 * What to show of joint torque.
 * @returns {{values: number[]|null, unconfirmed: boolean, unit: string,
 *            note: string}}
 *   values       six numbers to draw, or null
 *   unconfirmed  true when they are the labelled reading
 *   unit         'N·m' for a confirmed reading, else '': the labelled
 *                numbers are the controller's and have no unit here
 *   note         the sentence for a card with nothing to draw, else ''
 */
export function torqueShown(f) {
  const trusted = (f && f.joint_torque) || null;
  const values = trusted || (f && f.joint_torque_unconfirmed) || null;
  if (values) {
    return { values, unconfirmed: !trusted, unit: trusted ? 'N·m' : '',
             note: '' };
  }
  return { values: null, unconfirmed: false, unit: '', note: torqueNote(f) };
}

/** What stands beside the Joint torque card's title: the unit, or that
 * there is none, and the time the chart spans. `shown` is torqueShown()'s
 * answer. */
export function torqueBeside(shown) {
  if (!shown.values) return '60 s';
  return `${shown.unit ? 'Nm' : 'no unit'} · 60 s`;
}

function torqueNote(f) {
  if (!robotSeen(f)) return 'Waiting for the robot.';
  if (withheldIn(f).includes('joint_torque')) {
    return 'Withheld: the robot sent joint torques that are not numbers (NaN or infinity). Shown again with the next good frame.';
  }
  if (f.trust && f.trust.joint_torque === 'contradicted') {
    return 'Not shown: on this robot software the joint torque in the status data does not match what the controller reports, so it cannot be trusted.';
  }
  return 'No joint torque in this robot\'s status data.';
}
