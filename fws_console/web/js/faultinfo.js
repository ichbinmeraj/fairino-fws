// What a controller fault means, in words a person at the cell can act on.
//
// The controller reports a fault as two numbers, main/sub. The gateway
// (fairino-fws >= the release with /errors/faults) decodes the PAIR against
// Fairino's fault table and adds whether a reset clears it and what to do
// next. An older gateway has no `fault` object in /errors; then this says so
// and shows the numbers, rather than guessing a meaning.

import { esc } from './ui.js';

/** The decoded current fault, or null when the gateway cannot say. */
export async function currentFault(api) {
  const e = await api.errors();
  if (e && e.fault) return e.fault;
  if (!e || !e.faulted) return { faulted: false };
  return { faulted: true, code: `${e.raw.main}/${e.raw.sub}`,
           main: e.raw.main, sub: e.raw.sub, known: false, legacy: true };
}

/** One short line, for a toast or the banner. */
export function faultLine(f) {
  if (!f || !f.faulted) return 'no fault';
  const what = f.description
    || (f.table_3_9_2_says ? `${f.group || ''} (meaning unknown on this firmware)`.trim()
      : f.group);
  return what ? `${f.code} ${what}` : `${f.code} (not in the fault table)`;
}

/** How far the meaning can be trusted on this robot software
 * (fairino-fws #39). An older gateway sends no certainty: nothing shown. */
function certaintyTag(f) {
  const sw = f.software ? ` on ${esc(f.software)}` : '';
  switch (f.certainty) {
    case 'observed':
      return '<span class="tag ok">seen on our robots</span>';
    case 'documented':
      return `<span class="tag">documented${sw}</span>`;
    case 'uncertain':
      return `<span class="tag warn" title="Fairino's 3.9.2 table; this `
        + `robot software may number its faults differently">3.9.2 meaning, `
        + `uncertain${sw}</span>`;
    case 'unknown':
      return `<span class="tag warn">meaning unknown${sw}</span>`;
    default:
      return '';
  }
}

function resetTag(r) {
  if (r === true) return '<span class="tag ok">reset clears it</span>';
  if (r === false) return '<span class="tag bad">reset does not clear it</span>';
  return '<span class="tag">reset: not documented</span>';
}

/** The full explanation, for the Faults page. */
export function faultHtml(f) {
  if (!f || !f.faulted) {
    return '<span class="tag ok">no fault</span>';
  }
  if (f.legacy) {
    return `<span class="tag bad">FAULTED — ${esc(f.code)}</span>
      <p class="small dim" style="margin-top:8px">This gateway does not decode
      controller faults yet. Update fairino-fws to see what the code means.</p>`;
  }
  return `
    <div class="fault-head">
      <span class="tag bad mono">${esc(f.code)}</span>
      <span class="small dim">${esc(f.group || 'unknown group')}</span>
    </div>
    <p class="fault-desc">${esc(f.description
      || f.note || 'This code is not in the fault table.')}</p>
    <div style="margin:6px 0 10px">${resetTag(f.resettable)}
      ${f.certainty ? certaintyTag(f) : (f.observed ? '<span class="tag ok" title="'
        + esc(f.observed) + '">seen on our robots</span>' : '')}</div>
    ${f.seen_on_this_firmware ? `<div class="fault-todo"><b>Seen on this
      firmware</b><p>${esc(f.seen_on_this_firmware)}</p></div>` : ''}
    ${f.table_3_9_2_says ? `<p class="small faint">Fairino's 3.9.2 table
      calls this “${esc(f.table_3_9_2_says)}”. That manual is for another
      firmware, so it is not used as the meaning here.</p>` : ''}
    ${f.what_to_do ? `<div class="fault-todo"><b>What to do</b>
      <p>${esc(f.what_to_do)}</p></div>` : ''}
    ${f.observed ? `<p class="small faint">${esc(f.observed)}</p>` : ''}`;
}
