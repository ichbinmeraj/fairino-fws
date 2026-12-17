// Force control the controller may still have switched on.
//
// FT_Control stays on inside the controller until FT_Control(0, ...) runs,
// and robot software 3.8 cannot read it back. After a force-group fault the
// gateway marks it "may_be_on" (GET /api/v1/force/control, fairino-fws #37)
// and can switch it off with a one-line program that has no motion in it.
//
// Whether a mode left on caused the FR20's 1/149 faults on 16 Dec 2026 is
// NOT settled, so this card never says it did: it says what is known.

/** What the card shows for one GET /force/control answer. Pure, so it can
 * be tested without a browser. `null` (older gateway, or not readable)
 * shows nothing. */
export function forceBanner(s) {
  const motion = forceMotion(s);
  if (!s || (s.state !== 'may_be_on' && !motion.blocked)) return { show: false };
  const why = s.fault ? `after fault ${s.fault}` : 'after a force fault';
  const modeText = s.state === 'may_be_on'
    ? `Force control may still be on in the controller (${why}). `
      + 'The controller cannot report it, and a program that ended early '
      + 'never reached its off line. Switch it off before the next force '
      + 'program, or make sure that program switches it off first.'
    : '';
  return {
    show: true,
    text: [motion.text, modeText].filter(Boolean).join(' '),
    blocked: motion.blocked,
    restartTitle: motion.blocked
      ? 'Only after the controller itself was power-cycled. '
        + 'Sends nothing to the controller; it is recorded in the audit log.'
      : '',
    offEnabled: Boolean(s.off_available),
    offTitle: s.off_available
      ? 'Runs one FT_Control(0, ...) line on the controller. No motion.'
      : 'No measured off command for this robot software '
        + `(measured: ${(s.off_measured_on || []).join(', ') || 'none'}). `
        + 'Put FT_Control(0, ...) at the start of your program instead.',
  };
}

/** The force-motion block (fairino-fws #42). After a force-limit fault the
 * FR20's planner gave every move made with force control on a wrong first
 * target until the controller was restarted, so the gateway refuses such
 * programs until a person states the controller was restarted. */
export function forceMotion(s) {
  const m = s && s.force_motion;
  if (!m || !m.blocked) return { blocked: false, text: '' };
  const since = m.fault === 'set by hand' ? ' (set by hand)'
    : m.fault ? ` since fault ${m.fault}` : '';
  return {
    blocked: true,
    text: `Programs that move with force control on are blocked${since}. `
      + 'After a force-limit fault the controller may plan a wrong first '
      + 'target for such moves until it is restarted; switching force '
      + 'control off does not clear it. Restart the controller and confirm '
      + 'it here, or prove it in the air: allow one small verify move, run '
      + 'it, and if no force fault follows, mark it verified. Programs '
      + 'without force control still run.',
  };
}

/** One line for GET /force/drift (fairino-fws #50), shown under the wrist
 * F/T card. Drift is only measured at the pose the sensor was zeroed in,
 * because the tool's weight turns with the wrist. `null` shows nothing. */
export function driftLine(d) {
  if (!d || !d.state) return { show: false };
  const cls = { ok: 'ok', warn: 'warn', rezero: 'err' }[d.state] || 'dim';
  const head = {
    ok: 'Drift', warn: 'Drift', rezero: 'Zero again',
    no_zero: 'Drift', not_comparable: 'Drift', unknown: 'Drift',
  }[d.state] || 'Drift';
  return { show: true, cls, text: `${head}: ${d.detail || d.state}` };
}

/** The confirmation text for "allow one verify run". */
export const ALLOW_CONFIRM = '<p>This lets <b>one</b> named program that '
  + 'moves under force control start once while the block stands. Use a '
  + 'small move <b>in the air</b>, slow, with the cell clear: the controller '
  + 'may still plan a wrong first target.</p>'
  + '<p>It expires in 10 minutes. Every other check still applies. Write the '
  + 'program name as it is on the controller.</p>';

/** The confirmation text for "verify passed". */
export const VERIFIED_CONFIRM = '<p>Confirm only if the verify program ran '
  + 'to its end and the arm moved where it should. The gateway also checks '
  + 'that no force fault latched since the run started.</p>'
  + '<p>Write what you saw; it goes in the audit log.</p>';

/** The confirmation text for "controller was restarted". */
export const RESTART_CONFIRM = '<p>Confirm only if the <b>controller '
  + 'itself</b> was power-cycled since the fault. A gateway or Pi restart, '
  + 'or switching force control off, does not count.</p>'
  + '<p>Write who restarted it and when; it goes in the audit log.</p>';

/** The confirmation text for the off button. */
export const OFF_CONFIRM = '<p>This replaces the loaded program with '
  + '<code>fws_ft_off.lua</code> — one <code>FT_Control(0, ...)</code> line, '
  + 'no motion — and runs it. Load your program again afterwards.</p>'
  + '<p>It does not fix a fault whose cause still holds.</p>';
