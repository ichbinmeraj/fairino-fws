// What the console says after a stop.
//
// Three places tell a person at the console about a stop: the answer to
// the page's own STOP, the card for a stop that the gateway ran by itself
// because a client's control ran out (the event audit.watchdog.stop), and
// the answer to the stop of a program (the Stop of the Programs page and
// of the Develop workbench). The words for all of them are made here, from
// what the gateway reported, so that they can be run without a page.
//
// The gateway reports the same with both (fws/stopping.py):
//
//   ok, failed          the steps that the controller or a device did not
//                       take: ProgramStop, StopMotion, a safe output's
//                       write, a tool on its own network.
//   outputs_confirmed   false when a status frame from after the stop
//                       shows a safe output away from its safe value, null
//                       when that cannot be told. `outputs` has one row
//                       for each output.
//
// The page read ok and failed from the answer to its own STOP, and nothing
// of the kind from the event: its red card read "Watchdog STOPPED the arm"
// whatever the stop had done. With a controller that refused the stop's
// calls (the simulator, 2 Jan 2027) the record named the three, the
// program ran on with nobody in control, and the card said that the arm
// was stopped. outputs_confirmed was read in neither place.
//
// The stop of a program (POST /execution/stop) sends ProgramStop and
// StopMotion and answers 200 with what became of each, in `results`. Both
// buttons wrote "stop" for any answer: with a controller that refused both
// calls (the simulator, the same day) the activity list read "stop", there
// was no card, and the program ran on.
//
// A gateway from before a field says nothing of it, and nothing is made
// of what is not there. None of this is a safety function: the stop is a
// request over a network to a controller that has to be listening.
//
// Plain text: what comes from the gateway is shown through textContent.

const CHECK = 'Check the robot; use the pendant or the E-stop if it still moves.';

/** The names in `failed`, whatever else the report put there. */
function stepsThatFailed(r) {
  return Array.isArray(r.failed)
    ? r.failed.filter((name) => name !== null && name !== undefined).map(String)
    : [];
}

/** The outputs that a frame from after the stop shows away from their
 * safe value, each with what it reads where the row says so. */
function outputsAway(r) {
  const rows = Array.isArray(r.outputs) ? r.outputs : [];
  return rows
    .filter((o) => o && typeof o === 'object' && o.confirmed === false)
    .map((o) => {
      const name = o.output === null || o.output === undefined
        ? '' : String(o.output);
      const read = o.read !== null && o.read !== undefined
        && o.expected !== null && o.expected !== undefined;
      return name && read
        ? `${name} reads ${o.read}, safe value ${o.expected}` : name;
    });
}

/** The part of a sentence that says what a stop left undone, by the
 * gateway's report of it: "part of it failed (StopMotion)", "an output is
 * not at its safe value after it (spray gun reads 1, safe value 0)", or
 * both. '' for a stop that left nothing, and for a report that does not
 * say. An output that could not be read (null) is neither safe nor
 * unsafe, and is not named here. */
export function stopFellShort(r) {
  const said = [];
  const failed = stepsThatFailed(r);
  if (r.ok === false || failed.length) {
    said.push(`part of it failed${failed.length ? ` (${failed.join(', ')})` : ''}`);
  }
  const rows = outputsAway(r);
  if (r.outputs_confirmed === false || rows.length) {
    const named = rows.filter(Boolean);
    const several = named.length > 1;
    said.push(`${several ? 'outputs are' : 'an output is'} not at `
      + `${several ? 'their safe values' : 'its safe value'} after it`
      + `${named.length ? ` (${named.join('; ')})` : ''}`);
  }
  return said.join(', and ');
}

/** What the page says after its own STOP was answered.
 *
 * `r` is the answer to POST /motion/stop. Returns the message, its kind
 * ('err', 'warn' or 'ok'), whether it is shown as a card over the page
 * (`toast`) and whether that card stays until it is clicked (`sticky`).
 * The message goes to the activity list in every case.
 *
 * An output away from its safe value is said whatever the arm does:
 * "standstill confirmed" is true of the arm, and says nothing of a tool
 * that is still on.
 */
export function afterOwnStop(label, r, { jointsUnknown = false } = {}) {
  const short = stopFellShort(r);
  if (short) {
    return {
      msg: `${label} was sent, but ${short}. ${CHECK}`,
      kind: 'err', toast: true, sticky: true,
    };
  }
  if (r.confirmed !== true) {
    return {
      msg: `${label} was sent. Fresh telemetry has not confirmed `
        + 'standstill, so check the robot.'
        + (jointsUnknown ? ' The joint positions are withheld (the robot sent '
          + 'values that are not numbers), so the gateway cannot tell.' : ''),
      kind: 'warn', toast: true, sticky: false,
    };
  }
  return {
    msg: `${label}: standstill confirmed by telemetry`,
    kind: 'ok', toast: false, sticky: false,
  };
}

/** What this page read of the arm when the gateway's own stop came, as a
 * sentence for the card of a stop that fell short. */
const SAW = {
  still: 'The arm read as still here.',
  moving: 'The arm was moving or a program was running.',
  unseen: 'This console had no live data from the robot, so it cannot tell '
    + 'whether the arm was moving.',
};

/** What the page says when the gateway ran its stop by itself.
 *
 * `e` is the event audit.watchdog.stop. `saw` is what this page read of
 * the arm when the event came: 'still' (live data, the arm at rest and no
 * program running), 'moving' (live data, and one of the two was not so) or
 * 'unseen' (no live data, so the page cannot tell).
 *
 * Returns the card's message, its kind, whether it stays until it is
 * clicked, and the line for the activity list.
 *
 * A stop that fell short is a red card that stays, also with the arm at
 * rest: what failed may be the output that keeps a tool on. It is not
 * called a stop of the arm. The gateway sends its stop once; nothing here
 * says that it is sent again.
 */
export function afterWatchdogStop(e, saw) {
  const who = e.actor || 'a client';
  const line = `watchdog stop (${e.actor || 'unknown'}: ${e.reason || 'lapsed'})`;
  const short = stopFellShort(e);
  if (short) {
    return {
      msg: `Control held by ${who} ran out. The gateway ran its stop, but `
        + `${short}. ${SAW[saw] || SAW.unseen} ${CHECK}`,
      kind: 'err', sticky: true, line: `${line}: ${short}`,
    };
  }
  if (saw === 'still') {
    return {
      msg: `Control held by ${who} ran out. The gateway `
        + 'ran its stop routine; the arm was already still.',
      kind: 'warn', sticky: false, line,
    };
  }
  if (saw === 'unseen') {
    return {
      msg: `Control held by ${who} ran out and the `
        + 'gateway ran its stop routine. This console had no live data '
        + 'from the robot, so it cannot tell whether the arm was moving. '
        + 'Check the arm.',
      kind: 'err', sticky: true, line,
    };
  }
  return {
    msg: `Watchdog STOPPED the arm — ${who} stopped renewing its lease`,
    kind: 'err', sticky: true, line,
  };
}

/** The steps that failed, read from `results` by the gateway's own rule
 * (fws/stopping.py): a result that starts with "error" or has "FAILED" in
 * it. Its "not running", for a program step that it did not have to send,
 * is neither. */
function failedIn(results) {
  return Object.entries(results)
    .filter(([, said]) => typeof said === 'string'
      && (said.startsWith('error') || said.includes('FAILED')))
    .map(([step]) => step);
}

/**
 * What to show after the stop of a program, from the answer to
 * POST /execution/stop.
 *
 * That answer has the two calls in `results` and no ok or failed of its
 * own; one that has them is believed. The route answers 200 whatever
 * became of its calls, so an answer alone is not a stop: one that does
 * not say what came of them is said as that.
 */
export function afterProgramStop(r) {
  const answer = r && typeof r === 'object' ? r : {};
  const results = answer.results && typeof answer.results === 'object'
    && !Array.isArray(answer.results) ? answer.results : {};
  const named = stepsThatFailed(answer);
  const failed = named.length ? named : failedIn(results);
  if (answer.ok === false || failed.length) {
    return {
      msg: `Program stop was sent, but part of it failed${
        failed.length ? ` (${failed.join(', ')})` : ''}. ${CHECK}`,
      kind: 'err', toast: true, sticky: true,
    };
  }
  if (answer.ok !== true && !Object.keys(results).length) {
    return {
      msg: "Program stop was sent. The gateway's answer does not say what "
        + 'came of it, so check the robot.',
      kind: 'warn', toast: true, sticky: false,
    };
  }
  return { msg: 'stop', kind: 'ok', toast: false, sticky: false };
}

/** What to show when the stop of a program was not answered by the
 * gateway at all: nothing says that the controller ever had it. */
export function programStopNotThrough(message) {
  return {
    msg: `Program stop did not get through: ${message}. `
      + 'Use the pendant or the E-stop.',
    kind: 'err', toast: true, sticky: true,
  };
}
