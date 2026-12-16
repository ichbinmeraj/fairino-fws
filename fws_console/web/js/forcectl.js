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
  const since = m.fault ? ` since fault ${m.fault}` : '';
  return {
    blocked: true,
    text: `Programs that move with force control on are blocked${since}. `
      + 'After a force-limit fault the controller may plan a wrong first '
      + 'target for such moves until it is restarted; switching force '
      + 'control off does not clear it. Restart the controller, then '
      + 'confirm it here. Programs without force control still run.',
  };
}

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
