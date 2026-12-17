// The Controller card: what this controller is and how far to trust it.
//
// There is no teach pendant on the FR20, so the console is the only window
// onto the controller. This card gathers in one place what the gateway
// already knows (knowledge base 14, gap G9): robot software and how well it
// is proven, the status frame and how fresh it is, calls whose shape does
// not fit this firmware, the stops that work without the gateway, and calls
// that held the controller up.
//
// Every source is optional: an older gateway lacks some routes, and a
// missing answer shows as "not reported", never as fine.

const NOT = 'not reported';

/** Rows for the card. Pure, so it can be tested without a browser.
 * Each row: { group, label, value, tone: ok|warn|bad|'' , detail } */
export function controllerRows({ firmware, health, heartbeat, force,
  watchdog } = {}) {
  const rows = [];
  const add = (group, label, value, tone = '', detail = '', more = '') =>
    rows.push({ group, label, value: value ?? NOT, tone: value == null ? 'warn' : tone,
      detail, more });

  // --- Identity
  const fw = firmware || {};
  add('Controller', 'Robot software', fw.software,
    fw.level === 'verified' ? 'ok' : 'warn',
    fw.meaning || '');
  if (fw.verified_on) add('Controller', 'Proven on', fw.verified_on, 'ok');
  const calls = Array.isArray(fw.calls) ? fw.calls : null;
  if (calls) {
    const misfit = calls.filter((c) => c.verdict === 'does not fit');
    const unknown = calls.filter((c) => c.verdict !== 'fits'
      && c.verdict !== 'does not fit');
    add('Controller', 'Call shapes',
      misfit.length ? `${misfit.length} do not fit` : `${calls.length - unknown.length} of ${calls.length} fit`,
      misfit.length ? 'bad' : unknown.length ? 'warn' : 'ok',
      [misfit.length ? `Do not fit: ${misfit.map((c) => c.method).join(', ')}.` : '',
        unknown.length ? `${unknown.length} not known for this firmware `
          + '(hover for the list).' : '',
      ].filter(Boolean).join(' '),
      unknown.map((c) => c.method).join(', '));
  } else {
    add('Controller', 'Call shapes', null);
  }

  // --- Status frame
  const h = health || null;
  if (h && h.telemetry_source === 'cnde') {
    // CNDE: the controller names every field, so there is no layout to
    // guess and no frame length to check.
    const refused = Array.isArray(h.cnde_refused_fields) ? h.cnde_refused_fields : [];
    add('Status frame', 'Source', 'CNDE · fields by name', 'ok',
      'Read from the controller\'s own status channel (TCP 20005): every '
      + 'field is asked for and accepted by name.'
      + (refused.length ? ` Not on this firmware: ${refused.join(', ')}.` : ''));
    add('Status frame', 'Rate',
      typeof h.frame_hz === 'number' ? `${h.frame_hz} Hz` : null,
      h.stream_fresh ? 'ok' : 'bad',
      h.stream_fresh ? '' : `Stale: last frame ${h.stream_age_s ?? '?'} s old. Values are unknown.`);
    if (h.cnde_bad_frames) {
      add('Status frame', 'Frames dropped', String(h.cnde_bad_frames), 'warn',
        'Frames of the wrong size are dropped, never read.');
    }
  } else if (h) {
    if (h.telemetry_source) {
      add('Status frame', 'Source', '8083 · fixed frame', '',
        h.telemetry_source_decision === '8083'
          ? 'This controller does not offer CNDE (robot software before 3.9.5).'
          : 'Fields are found by position and earn trust by evidence.');
    }
    add('Status frame', 'Layout',
      h.frame_len ? `${h.frame_len} bytes · ${h.frame_layout || 'unknown layout'}` : null,
      h.frame_layout ? 'ok' : 'bad',
      h.frame_layout ? '' : 'An unknown frame length means unknown fields: nothing from it is shown.');
    add('Status frame', 'Rate',
      typeof h.frame_hz === 'number' ? `${h.frame_hz} Hz` : null,
      h.stream_fresh ? 'ok' : 'bad',
      h.stream_fresh ? '' : `Stale: last frame ${h.stream_age_s ?? '?'} s old. Values are unknown.`);
    add('Status frame', 'Fields not yet confirmed',
      Array.isArray(h.status_fields_unconfirmed)
        ? String(h.status_fields_unconfirmed.length) : null,
      h.status_fields_unconfirmed && h.status_fields_unconfirmed.length ? 'warn' : 'ok',
      (h.status_fields_unconfirmed || []).join(', '));
  } else {
    add('Status frame', 'Layout', null);
  }

  // --- Stops that do not need the gateway
  const wd = watchdog || null;
  add('Stops without the gateway', 'Controller comms-loss stop',
    wd ? (wd.supported === false ? 'not on this firmware'
      : wd.enabled ? `on (${wd.confirm_ms} ms)` : 'off') : null,
    wd && wd.enabled ? 'ok' : 'warn',
    wd && wd.supported === false
      ? 'Robot software before 3.9.4 has no SetRobotStopOnComDisc.'
      : wd ? 'The controller stops the arm if the gateway link drops. Test it '
        + 'on the robot before relying on it.' : '',
      wd?.means || '');
  const hb = heartbeat || null;
  add('Stops without the gateway', 'Program heartbeat',
    hb ? (hb.enabled ? (hb.writer && hb.writer.ok === false ? 'on, writes FAILING' : 'on')
      : 'off') : null,
    !hb ? 'warn' : hb.enabled ? (hb.writer && hb.writer.ok === false ? 'bad'
      : (hb.proven ? 'ok' : 'warn')) : 'warn',
    hb ? (hb.proven ? '' : 'Not yet bench-tested on this robot software.') : '');

  // --- Force control
  const f = force || null;
  add('Force control', 'Mode in the controller',
    f ? ({ may_be_on: 'may still be ON', off_sent: 'switched off', unknown: 'unknown' }[f.state]
      || f.state) : null,
    f && f.state === 'may_be_on' ? 'bad' : '',
    f ? (f.reason || '') : '');
  const fm = f && f.force_motion;
  add('Force control', 'Moves with force control on',
    fm ? (fm.blocked ? `BLOCKED since ${fm.fault || 'a force fault'}` : 'allowed') : null,
    fm ? (fm.blocked ? 'bad' : 'ok') : 'warn',
    fm && fm.blocked ? (fm.what_to_do || '') : '');

  // --- What held the controller up
  if (h && h.slow_controller_calls) {
    const s = h.slow_controller_calls;
    const by = Object.entries(s.by_method || {})
      .map(([m, n]) => `${m} ${typeof n === 'object' ? n.count ?? '' : n}`.trim()).join(', ');
    add('Stalls', 'Slow controller calls', String(s.count),
      s.count ? 'warn' : 'ok',
      s.count ? `Worst ${s.worst_s} s (over ${s.threshold_s} s). ${by}` : '');
  }
  if (h && h.event_loop_stalls) {
    const s = h.event_loop_stalls;
    add('Stalls', 'Gateway stalls', String(s.count), s.count ? 'warn' : 'ok',
      s.count ? `Worst ${s.worst_s} s.` : '');
  }
  return rows;
}
