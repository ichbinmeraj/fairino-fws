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
import { withheldIn } from './withheld.js';

/** A number with `digits` decimals. A reading that rounds to zero is
 * shown as zero: `(-0.004).toFixed(2)` is "-0.00", which reads like a small
 * push the other way. What is not a finite number is a dash. */
export function fixed(v, digits) {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—';
  const s = v.toFixed(digits);
  return Number(s) === 0 ? s.replace('-', '') : s;
}

/** True once a status frame has been read from the robot, on either
 * source. 8083 names the frame's length; CNDE has no length and names its
 * layout from the first frame on. */
export function robotSeen(f) {
  return Boolean(f && (f.frame_len || f.layout === 'cnde'));
}

/**
 * What to show of joint torque.
 * @returns {{values: number[]|null, unconfirmed: boolean, note: string}}
 *   values       six numbers to draw, or null
 *   unconfirmed  true when they are the labelled reading
 *   note         the sentence for a card with nothing to draw, else ''
 */
export function torqueShown(f) {
  const trusted = (f && f.joint_torque) || null;
  const values = trusted || (f && f.joint_torque_unconfirmed) || null;
  if (values) return { values, unconfirmed: !trusted, note: '' };
  return { values: null, unconfirmed: false, note: torqueNote(f) };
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
