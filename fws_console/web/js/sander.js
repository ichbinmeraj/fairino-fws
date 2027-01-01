// Sander: the card beside the jog pad on the Operate tab.
//
// The gateway owns the sander: it starts it only while its status feed
// answers, and every gateway stop switches it off. This card shows the
// gateway's own answers and never guesses. A state that cannot be read is
// shown as unknown, and Stop works without control, for anybody.

import { block, confirmGateway } from './ui.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

const say = (e) => {
  const d = e && e.body && e.body.detail;
  if (d && typeof d === 'object' && d.message) return d.message;
  return (e && e.message) || String(e);
};

const rpm = (n) => `${Math.round(n).toLocaleString('en-US')} rpm`;

/** What the card says of the sander's warning: the number as the box sends
 * it, so that it can be written down and looked up. When the gateway offers
 * one, also what the number would mean if the box used its fault flags for
 * warnings. Nobody has established that it does, so that line is a guess
 * and reads as one. */
export function warningLines(live) {
  const w = live && live.warning;
  if (!w) return [];
  if (w === true) return ['The sander reports a warning.'];
  if (typeof w !== 'number') return [`The sander reports a warning: ${w}.`];
  const out = [`The sander reports warning ${w}.`];
  const guess = (live.warning_guess || []).filter(Boolean);
  if (guess.length) {
    out.push(`If the box uses its fault flags for warnings, ${w} is: ${
      guess.join(', ')}. Whether it does is not known.`);
  }
  return out;
}

/** The tag of a sander on a controller output, which cannot be read back:
 * what the gateway last commanded. Only the record "off" is shown as off.
 * An "off (failed)" was not carried out, so the sander may be running, and
 * a record this card does not know says nothing it could take for an
 * "off". */
export function commandedTag(command) {
  if (command == null) return { cls: 'tag', text: 'no record — unknown' };
  if (command === 'on') {
    return { cls: 'tag warn', text: 'commanded on — not read back' };
  }
  if (command === 'off') {
    return { cls: 'tag', text: 'commanded off — not read back' };
  }
  return { cls: 'tag bad', text: 'state UNKNOWN' };
}

/** The line for a sander that cannot be seen (a feed that does not answer,
 * an output that cannot be read back) and that the gateway has not switched
 * off. Empty where the last command was an "off" that went through, or
 * where there is none. The card puts it into the page through esc(). */
export function mayRunLine(command) {
  if (command === 'on') {
    return 'It was last commanded ON. It may still be spinning: check '
      + 'it by eye before anyone goes near it.';
  }
  if (command === 'off (failed)') {
    return 'The last "off" was not carried out. It may still be spinning: '
      + 'check it by eye before anyone goes near it, and press Stop again.';
  }
  if (command == null || command === 'off') return '';
  return `The gateway's record of the sander reads "${command}", which `
    + 'this page does not know. It may be spinning: check it by eye before '
    + 'anyone goes near it.';
}

/** The line for a record that reads "on" by "a gateway stop": the sander
 * is on a digital output of the controller, and the latest stop left that
 * output at 1 (GET /api/v1/sanding/sander). The tag says "commanded on",
 * and nobody has commanded it. Empty for every other record. The card puts
 * it into the page through esc(). */
export function startedByAStopLine(lastCommand) {
  const c = lastCommand || {};
  if (c.commanded !== 'on' || c.by !== 'a gateway stop') return '';
  return 'A gateway stop left its output at 1, which starts it. It may be '
    + 'spinning: check it by eye before anyone goes near it, and press Stop.';
}

/** Speeds offered for a range: every 1000, plus both ends. */
export function speedChoices(range) {
  const [lo, hi] = range || [];
  if (!(lo > 0 && hi >= lo)) return [];
  const out = new Set([lo, hi]);
  for (let v = Math.ceil(lo / 1000) * 1000; v <= hi; v += 1000) out.add(v);
  return [...out].sort((a, b) => a - b);
}

/** Whether the pad stands, as far as the sander's feed says: the gateway's
 * `at_rest`, which is true where a fresh feed says stopped and reads
 * 0 rpm, false where it reads a speed, and null where that cannot be told.
 *
 * A gateway before 0.1.0a30 gives no `at_rest`. This module is a plain
 * file, so a page can carry it and talk to such a gateway, and a browser
 * can keep a page open across a step back to one. Its answer still has the
 * two values that `at_rest` is made of, `stopped` and `current_rpm`. The
 * card then works it out by the gateway's own rule, so that a sander
 * which stands does not read "off, speed not read" there.
 *
 * A gateway that gives `at_rest`, null included, is taken at its word. */
export function atRest(live) {
  if (!live || typeof live !== 'object') return null;
  if (live.at_rest !== undefined) {
    return typeof live.at_rest === 'boolean' ? live.at_rest : null;
  }
  if (!live.fresh) return null;
  if (!live.stopped) return false;
  const n = live.current_rpm;
  return typeof n === 'number' && Number.isFinite(n) ? n === 0 : null;
}

/** The tag of a sander on the network whose feed is fresh and reports no
 * fault. "stopped" is shown only for a pad that stands (atRest above).
 * The box says stopped as soon as it has taken the stop, while the pad
 * still turns (1939 and 3689 rpm in two answers on one cell). So that flag
 * alone is shown as a sander that is switched off and still turns, or
 * whose speed was not read. */
export function feedTag(live) {
  if (!live.stopped) {
    return { cls: 'tag warn', text: `${live.ramping ? 'RAMPING' : 'RUNNING'} ${
      rpm(live.current_rpm ?? 0)}` };
  }
  const rest = atRest(live);
  if (rest === true) return { cls: 'tag ok', text: 'stopped' };
  if (rest === false) {
    return { cls: 'tag warn',
      text: `OFF, STILL TURNING ${rpm(live.current_rpm ?? 0)}` };
  }
  return { cls: 'tag', text: 'off, speed not read' };
}

/** Whether the card asks the gateway each second: while the sander runs,
 * and after an "off" for as long as its pad still turns. */
export function stillTurns(live) {
  return !!(live && live.fresh && (!live.stopped || atRest(live) === false));
}

/** What the card says after an "off", from the gateway's answer: a toast,
 * a line for the log, and the kind of both. Only a pad that the sander's
 * feed read at rest is said to be stopped. A sander on an output has no
 * `live` in its answer: no speed is read from it, so its "off" is said as
 * what it is, a command that was taken, with what is left to do. */
export function offSaid(r) {
  const unsure = !!(r && ((r.live && r.confirmed === false)
    || (r.result && r.result !== 'ok')));
  if (unsure) {
    return { kind: 'err', log: 'sander stop sent, not confirmed',
      toast: 'Stop was sent, but the sander has not confirmed it. Check the sander.' };
  }
  const live = r && r.live;
  const rest = live ? atRest(live) : null;
  if (rest === true) {
    return { kind: 'ok', log: 'sander stopped', toast: 'Sander is stopped.' };
  }
  if (rest === false) {
    const speed = rpm(live.current_rpm ?? 0);
    return { kind: 'warn',
      log: `sander switched off, still turning at ${speed}`,
      toast: `Sander is switched off. Its pad still turns at ${speed}: `
        + 'wait until the card reads stopped.' };
  }
  if (live) {
    return { kind: 'warn', log: 'sander switched off, speed not read',
      toast: 'Sander is switched off. Its speed was not read: wait until '
        + 'the pad stands.' };
  }
  return { kind: 'ok', log: 'sander switched off',
    toast: 'Sander is switched off. Its speed is not read on this cell: '
      + 'wait until the pad stands.' };
}

/** What the card says after an "on". A confirmed "on" is the box's word
 * that it took the start at that speed, and no pad that turns at it: on
 * one cell the feed read 0 rpm and ramping in that answer. The tag shows
 * the speed as the feed reads it. */
export function onSaid(r, speed) {
  return {
    toast: r.confirmed ? `Sander is on, set to ${rpm(speed)}.`
      : 'Start was sent, but the sander has not confirmed it.',
    log: `sander started at ${rpm(speed)}${
      r.confirmed ? '' : ' (not confirmed by the sander)'}`,
  };
}

/**
 * Mount the card into `host` (a .panel). It stays hidden until the gateway
 * says a sander is set up. Returns {refresh}.
 */
/** What the card says, and holds Start with, where a stop would not switch
 * this sander off: `safe_value` in the gateway's answer is what every stop
 * sets the sander's output to, and it is not 0. The gateway refuses the
 * start then. Only a 1 on a digital output is the gateway's own "on"; of
 * any other value it is not known here what it does to a sander. Nothing
 * for a sander on the network, which is stopped through its box, and
 * nothing for a gateway whose answer has no such value. */
export function stopStartsLine(s) {
  if (!s || s.link || !s.output) return '';
  const v = s.safe_value;
  if (v == null || v === 0) return '';
  const analog = s.output.kind === 'analog';
  return `Every gateway stop sets output ${s.output.index} to ${v}${
    analog ? ' %' : ''}, ${!analog && v === 1
    ? 'which would start this sander.'
    : 'which does not switch this sander off and may start it.'
  } Start is refused until a stop sets that output to 0.`;
}

export function sanderCard(host, api, log, toast) {
  host.hidden = true;
  host.innerHTML = `
    <h2>Sander
      <span class="tag" id="sd-tag">checking…</span>
      <span class="spacer"></span>
      <span class="small faint" id="sd-sub"></span></h2>
    <div class="field-row" style="margin-top:0">
      <label for="sd-speed">Speed</label>
      <select id="sd-speed" style="flex:1;min-width:0"></select>
      <button class="btn btn-primary" id="sd-on" data-cmd="1">Start</button>
      <button class="btn btn-danger" id="sd-off">Stop</button>
    </div>
    <div id="sd-why" class="small"></div>
    <div class="small faint" style="margin-top:6px"
      title="Every gateway stop also stops the sander. That is not a safety function, and the E-stop does not cut the sander's own power supply.">The
      E-stop does not cut the sander's power.</div>`;
  const $ = (s) => host.querySelector(s);
  let last = null;
  let busy = false;
  let choices = '';

  const paint = (s) => {
    last = s;
    const live = s.live;
    const set = !!(s.link || s.output);
    host.hidden = !set;
    if (!set) return;

    const opts = s.speeds_rpm && s.speeds_rpm.length
      ? s.speeds_rpm : speedChoices(s.speed_range_rpm);
    const key = opts.join(',');
    if (key !== choices) {
      choices = key;
      const keep = $('#sd-speed').value;
      $('#sd-speed').innerHTML = opts.map((v) =>
        `<option value="${esc(v)}">${esc(rpm(v))}</option>`).join('');
      if (opts.map(String).includes(keep)) $('#sd-speed').value = keep;
    }
    $('#sd-speed').disabled = !opts.length;

    const tag = $('#sd-tag');
    const bits = [];
    const why = [];
    if (live && live.fresh) {
      if (live.error_flags) {
        tag.className = 'tag bad'; tag.textContent = 'FAULT';
        why.push(`The sander reports: ${
          (live.errors || []).join(', ') || `error ${live.error_flags}`}.`);
      } else {
        const shown = feedTag(live);
        tag.className = shown.cls; tag.textContent = shown.text;
        if (!live.stopped && live.target_rpm) {
          bits.push(`set ${rpm(live.target_rpm)}`);
        }
      }
      if (live.temperature_c != null) bits.push(`${live.temperature_c} °C`);
      why.push(...warningLines(live));
    } else if (live) {
      tag.className = 'tag bad'; tag.textContent = 'state UNKNOWN';
      why.push(`The sander's status feed is not answering${
        live.feed ? ` (${live.feed})` : ''}. Start is refused until it does.`);
      // A lost link is never "off": say what was last commanded.
      const line = mayRunLine((s.state && s.state.last_command)
        ?? (s.last_command || {}).commanded);
      if (line) why.push(line);
    } else {
      // A sander on a controller output cannot be read back.
      const c = s.last_command || {};
      const shown = commandedTag(c.commanded);
      tag.className = shown.cls;
      tag.textContent = shown.text;
      // An "on" is in the tag. What is neither "on" nor "off" gets a line.
      if (c.commanded !== 'on') {
        const line = mayRunLine(c.commanded);
        if (line) why.push(line);
      }
      // And so does an "on" that nobody asked for.
      const byAStop = startedByAStopLine(c);
      if (byAStop) why.push(byAStop);
      if (s.state && s.state.source && /restart/.test(s.state.source)) {
        why.push('Recorded before the gateway last restarted.');
      }
    }
    const onAStop = stopStartsLine(s);
    if (onAStop) why.push(onAStop);
    const ext = s.extraction;
    if (ext && ext.state !== 'unmapped' && ext.running !== true) {
      why.push('Dust extraction is not proven running. Start is refused.');
    }
    // Start follows what the gateway will answer: it refuses while the feed
    // is down, while the sander reports a fault, where a stop would not
    // switch the sander off, and without extraction.
    const extOff = ext && ext.state !== 'unmapped' && ext.running !== true;
    // A running sander is not blocked: Start then sets a new speed.
    const blockedNow = block($('#sd-on'),
      live && !live.fresh ? "The sander's status feed is not answering."
        : live && live.error_flags ? 'The sander reports a fault.'
          : onAStop || (extOff
            ? 'Dust extraction is not proven running.' : ''));
    $('#sd-sub').textContent = bits.join(' · ');
    $('#sd-why').innerHTML = why.map((w) =>
      `<div style="margin-top:6px">${esc(w)}</div>`).join('');
    if (blockedNow) document.dispatchEvent(new CustomEvent('fws-sync'));
  };

  const refresh = async () => {
    if (busy) return;
    try {
      paint(await api.get('/api/v1/sanding/sander'));
    } catch (e) {
      // A gateway without the sanding routes has no sander to show.
      if (e && e.status === 404) { host.hidden = true; return; }
      if (host.hidden) return;
      $('#sd-tag').className = 'tag';
      $('#sd-tag').textContent = 'state unknown';
      $('#sd-sub').textContent = '';
      $('#sd-why').textContent = say(e);
    }
  };

  $('#sd-on').onclick = async () => {
    if (busy) return;
    const speed = Number($('#sd-speed').value);
    if (!speed) { toast('Choose a speed first.', 'warn'); return; }
    if (!(await confirmGateway(
      `This starts the sander at ${rpm(speed)}. The disc spins at once. `
      + 'Keep people and loose items clear. Every gateway stop also stops '
      + 'the sander, but that is not a safety function, and the E-stop does '
      + 'not cut the sander\'s own power supply.', {
        title: 'Start the sander?', confirmLabel: `Start at ${rpm(speed)}` }))) return;
    busy = true;
    try {
      const r = await api.post('/api/v1/sanding/sander/on',
        { speed_rpm: speed, confirm: true });
      const said = onSaid(r, speed);
      log(said.log, 'warn');
      toast(said.toast, 'warn');
    } catch (e) {
      toast(say(e), 'err'); log(`sander start: ${say(e)}`, 'err');
    } finally { busy = false; refresh(); }
  };

  // Stopping is never gated, so this button carries no data-cmd: it works
  // without control and for anybody.
  $('#sd-off').onclick = async () => {
    try {
      const r = await api.post('/api/v1/sanding/sander/off', {});
      const said = offSaid(r);
      log(said.log, said.kind);
      toast(said.toast, said.kind);
    } catch (e) {
      toast(`Sander stop failed: ${say(e)}`, 'err');
      log(`sander stop: ${say(e)}`, 'err');
    }
    refresh();
  };

  // Once a second while it turns, also after an "off" until its pad
  // stands. Every three otherwise.
  let n = 0;
  const timer = setInterval(() => {
    if (host.closest('section')?.hidden || document.hidden) return;
    n += 1;
    if (stillTurns(last && last.live) || n % 3 === 0) refresh();
  }, 1000);
  void timer;
  refresh();
  return { refresh };
}
