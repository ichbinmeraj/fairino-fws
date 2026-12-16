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
  const what = f.description || f.group;
  return what ? `${f.code} ${what}` : `${f.code} (not in the fault table)`;
}

function resetTag(r) {
  if (r === true) return '<span class="tag ok">reset clears it</span>';
  if (r === false) return '<span class="tag bad">reset does not clear it</span>';
  return '<span class="tag">reset: not documented</span>';
}

/** The full explanation, for the Faults tab. */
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
      ${f.observed ? '<span class="tag ok" title="'
        + esc(f.observed) + '">seen on our robots</span>' : ''}</div>
    ${f.what_to_do ? `<div class="fault-todo"><b>What to do</b>
      <p>${esc(f.what_to_do)}</p></div>` : ''}
    ${f.observed ? `<p class="small faint">${esc(f.observed)}</p>` : ''}`;
}
