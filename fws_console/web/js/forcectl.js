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
  if (!s || s.state !== 'may_be_on') return { show: false };
  const why = s.fault ? `after fault ${s.fault}` : 'after a force fault';
  return {
    show: true,
    text: `Force control may still be on in the controller (${why}). `
      + 'The controller cannot report it, and a program that ended early '
      + 'never reached its off line. Switch it off before the next force '
      + 'program, or make sure that program switches it off first.',
    offEnabled: Boolean(s.off_available),
    offTitle: s.off_available
      ? 'Runs one FT_Control(0, ...) line on the controller. No motion.'
      : 'No measured off command for this robot software '
        + `(measured: ${(s.off_measured_on || []).join(', ') || 'none'}). `
        + 'Put FT_Control(0, ...) at the start of your program instead.',
  };
}

/** The confirmation text for the off button. */
export const OFF_CONFIRM = '<p>This replaces the loaded program with '
  + '<code>fws_ft_off.lua</code> — one <code>FT_Control(0, ...)</code> line, '
  + 'no motion — and runs it. Load your program again afterwards.</p>'
  + '<p>It does not fix a fault whose cause still holds.</p>';
