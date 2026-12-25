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

/** What GET /api/v1/model answered, for controllerRows. Use it as the
 * catch of that request: the gateway refuses with 404 when it holds no
 * chain checked against this controller, and the refusal says why. Any
 * other failure is no answer. */
export function modelAnswer(err) {
  const d = err && err.status === 404 && err.body && err.body.detail;
  return d && typeof d === 'object' ? { no_model: true, ...d } : null;
}

/** The text with a full stop at its end. */
const closed = (text) => {
  const t = String(text || '').trim();
  return t && !/[.!?]$/.test(t) ? `${t}.` : t;
};

/** The gateway's own words as a sentence: capital first, full stop last. */
const sentence = (text) => {
  const t = closed(text);
  return t ? t[0].toUpperCase() + t.slice(1) : '';
};

const mm = (v) => `${Number(v)} mm`;

/** Whether this robot software has the CNDE status channel: true from
 * 3.9.5, false before it, null when the version cannot be read. */
export function offersCnde(software) {
  const m = /(\d+)\.(\d+)\.(\d+)/.exec(String(software || ''));
  if (!m) return null;
  const [a, b, c] = m.slice(1).map(Number);
  return a !== 3 ? a > 3 : b !== 9 ? b > 9 : c >= 5;
}

/** The two "Arm model" rows: whether the link lengths in use were compared
 * with this controller, and where the flange distance comes from. */
function modelRows(model, add) {
  const G = 'Arm model';
  if (!model) { add(G, 'Link lengths', null); return; }
  const fit = model.fit || null;
  if (model.no_model) {
    add(G, 'Link lengths', 'NO MODEL', 'bad',
      sentence(model.message || (fit && fit.verdict)
        || 'The gateway holds no chain checked against this controller'));
    return;
  }
  if (!fit) {
    add(G, 'Link lengths', 'not compared yet', 'warn',
      'The gateway has not compared the chain with this controller. Until '
      + 'it has, the built-in chain is used unchecked. Gateways before '
      + '0.1.0a16 never compare a built-in chain.');
    return;
  }
  const said = sentence(fit.verdict);
  if (fit.built_in === 'agrees') {
    add(G, 'Link lengths', 'agree with this controller', 'ok', said);
  } else if (fit.built_in === 'replaced') {
    add(G, 'Link lengths', "this controller's own", 'warn', said);
  } else if (fit.built_in === 'simulator') {
    add(G, 'Link lengths', 'simulator, not compared', '', said);
  } else {
    add(G, 'Link lengths', 'fitted to this controller',
      fit.published && fit.published.agrees === false ? 'warn' : 'ok', said);
  }
  const fl = fit.flange;
  if (!fl) return;
  const tool = Array.isArray(fl.tool_offset_mm) ? fl.tool_offset_mm : [];
  const from = {
    controller: tool.some((v) => v)
      ? `The controller's end point less the active tool (${tool.map(Number).join(', ')} mm).`
      : "The controller's end point; no tool was active.",
    built_in: `Built in, not compared: ${closed(fl.why)}`,
    published: `The published distance for this model: ${closed(fl.why)}`,
    end_point: 'The fitted end point, which includes any active tool: '
      + closed(fl.why),
  }[fl.from] || '';
  add(G, 'Flange', mm(fl.mm), fl.from === 'controller' ? 'ok' : 'warn',
    from + (fit.work_frame === 'not read'
      ? ' The active work frame could not be read.' : ''));
}

/** Rows for the card. Pure, so it can be tested without a browser.
 * Each row: { group, label, value, tone: ok|warn|bad|'' , detail } */
export function controllerRows({ firmware, health, heartbeat, force,
  watchdog, model } = {}) {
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
          + '(tap for the list).' : '',
      ].filter(Boolean).join(' '),
      unknown.map((c) => c.method).join(', '));
  } else {
    add('Controller', 'Call shapes', null);
  }

  // --- Arm model
  modelRows(model, add);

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
    const note = typeof h.telemetry_source_note === 'string'
      ? h.telemetry_source_note : '';
    if (h.telemetry_source && note) {
      // robot.telemetry_source auto, and the controller has not accepted
      // CNDE: the 8083 frame stands in, about 10 Hz. That is slow data to
      // warn about only where the robot software has CNDE.
      const has = offersCnde(fw.software);
      add('Status frame', 'Source', '8083 · standing in for CNDE',
        has ? 'warn' : '',
        note + (has === false
          ? ' This robot software is from before 3.9.5, which brought '
            + 'CNDE: set robot.telemetry_source to 8083 and the gateway '
            + 'stops asking.'
          : ''));
    } else if (h.telemetry_source) {
      add('Status frame', 'Source', '8083 · fixed frame', '',
        'Fields are found by position and earn trust by evidence.');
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

/** The rows that need attention, worst first: bad, then warnings. A reading
 * that did not arrive is a warning row already (controllerRows), so it is
 * listed here and never counted as fine. Pure. */
export function attentionRows(rows) {
  const rank = { bad: 0, warn: 1 };
  return rows.filter((r) => r.tone in rank)
    .sort((a, b) => rank[a.tone] - rank[b.tone]);
}
