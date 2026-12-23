// Readings the gateway withholds because they are not numbers.
//
// A status frame can carry NaN or an infinity where a number belongs; an
// FR20's force block did, at a fault (robot software 3.8.1.1, 16 Dec 2026).
// From fairino-fws 0.1.0a17 the gateway hands such a reading on as null under
// every name and names it in the frame's `not_finite`. A null alone reads
// like "this robot has no such sensor"; this module says what really
// happened, and what follows from it, in the operator's words.
//
// What follows is the gateway's rule, not ours (fairino-fws
// docs/control-and-safety.md, "A reading that is not a number"): while the
// joint positions are withheld, jog, move and program start answer 409.
// Stop is never refused. No other withheld reading holds motion back.

/** Operator names for the readings the gateway can name. */
const NAMES = {
  joints: 'joint positions',
  tcp: 'TCP pose',
  joint_torque: 'joint torque',
  ft: 'wrist force/torque',
};

/** The name an operator reads for one entry of `not_finite`. CNDE adds
 * single entries such as `status.speed_scale` and `dynamics.joint_vel`. */
export function readingName(key) {
  if (NAMES[key]) return NAMES[key];
  const dot = key.indexOf('.');
  return (dot >= 0 ? key.slice(dot + 1) : key).replace(/_/g, ' ');
}

/** The names withheld in this frame, [] when all is well or when the
 * gateway is older than the field. */
export function withheldIn(f) {
  return f && Array.isArray(f.not_finite) ? f.not_finite : [];
}

/** True when this frame's joint positions were withheld, as opposed to
 * absent because this robot software's frame is not trusted for them. */
export function jointsWithheld(f) {
  return withheldIn(f).includes('joints');
}

/** What the banner says for a list of withheld readings. Plain text: the
 * names come from the gateway and are shown through textContent. */
export function withheldMessage(names, frames) {
  const list = names.map(readingName);
  const what = list.length > 1
    ? `${list.slice(0, -1).join(', ')} and ${list[list.length - 1]}`
    : list[0];
  const head = `${what[0].toUpperCase()}${what.slice(1)} withheld: the robot `
    + 'sent values that are not numbers (NaN or infinity), so the gateway '
    + 'shows none until a good status frame comes.';
  const follows = names.includes('joints')
    ? ' The arm\'s position is unknown: jog, move and program start are '
      + 'refused until the joint positions are back. Stop still works.'
    : ' Motion is not held back for this.';
  const count = typeof frames === 'number' && frames > 0
    ? ` ${frames} frame${frames === 1 ? '' : 's'} withheld so far.` : '';
  return { level: names.includes('joints') ? 'danger' : 'warn',
           text: head + follows + count };
}

/** What the banner says once the readings are back. */
export function backMessage(names, frames, at) {
  const list = names.map(readingName).join(', ');
  return `Readings back (${list}) since ${at.toLocaleTimeString()}. `
    + `${frames} frame${frames === 1 ? '' : 's'} withheld so far: the `
    + 'Activity log has when.';
}
