// A notice on the start of the loaded program.
//
// A client that has plans for a program leaves a short text on its start
// (PUT /api/v1/programs/{name}/start-notice): its own checks are not on
// yet, or the run is to be started from another page. The gateway gives the
// notice with GET /api/v1/execution while that program is the loaded one,
// and refuses a start with it (409, code start_notice) unless the start
// names that notice as seen (start_notice_seen, the notice's id).
//
// Seen at a cell with an FR20 (26 Dec 2026, gateway 0.1.0a25): a client had
// loaded a program and given control back, so that the arm could be moved
// by hand before the run. The program was started from this console, and
// the checks that client makes last before a start were skipped. Nothing on
// the page said that anybody had plans for the loaded program.
//
// So the notice stands over Run on Programs and under the loaded program on
// Develop, and both Run buttons go through the one flow below, which asks
// about the notice first. It is a notice and no lock: "Start anyway"
// starts. The start names the notice that the person was shown, so another
// one that took its place in the meantime is shown too. The question
// whether the cell is clear stays the last one before a start that the
// gateway carries out.

import { confirmGateway, dialog, esc } from './ui.js';

const RUN = '/api/v1/execution/run';

const number = (v) => typeof v === 'number' && Number.isFinite(v);

/** The notice in an answer of the gateway, or null for anything that is not
 * one: a notice has a text, and an id that a start names it by. */
export function noticeOf(n) {
  return n && typeof n === 'object' && typeof n.id === 'string' && n.id !== ''
    && typeof n.text === 'string' && n.text.trim() !== '' ? n : null;
}

/** A time from now in words, for how long a notice still stands. */
export function howLong(s) {
  if (!number(s) || s < 0) return '';
  if (s < 60) return 'less than a minute';
  return s < 7200 ? `${Math.round(s / 60)} min` : `${Math.round(s / 3600)} h`;
}

/** What a page says of the notice `n`: its text, who left it, and for how
 * long it still stands. Null for no notice. */
export function noticeWords(n) {
  const notice = noticeOf(n);
  if (!notice) return null;
  const by = typeof notice.by === 'string' ? notice.by.trim() : '';
  const left = howLong(notice.expires_in_s);
  return {
    text: notice.text.trim(),
    from: by && by !== 'anonymous'
      ? `Left by ${by}.` : 'Left by a client that gave no name.',
    lapses: left ? `It lapses in ${left}.` : '',
  };
}

/** The notice as it stands on a page, '' for none. The text and the name
 * come from a client, so both go through esc(). */
export function noticeHtml(n) {
  const w = noticeWords(n);
  if (!w) return '';
  const line = `${w.from} ${w.lapses}`.trim();
  return '<b>Notice on the start of this program</b>'
    + `<p class="start-notice-text">${esc(w.text)}</p>`
    + `<span class="small dim">${esc(line)} Run asks about it first.</span>`;
}

// What each element shows now, so that a poll every two seconds writes
// only when the notice changed.
const shown = new WeakMap();

/** Put the notice of the last answer of GET /execution into `el`, and take
 * it out when there is none. */
export function showNotice(el, n) {
  if (!el) return;
  const html = noticeHtml(n);
  if (shown.get(el) === html) return;
  shown.set(el, html);
  el.innerHTML = html;
  el.hidden = html === '';
}

/** Ask about a notice. Resolves true when the person wants the start all
 * the same. The notice is there to be read, so the keyboard stands on "Not
 * now": Enter pressed out of habit starts nothing. */
export function askNotice(n) {
  const w = noticeWords(n) || { text: '', from: '', lapses: '' };
  const line = `${w.from} ${w.lapses}`.trim();
  return dialog({
    title: 'A notice stands on this program',
    body: `<p class="dlg-quote">${esc(w.text)}</p>`
      + `<p class="dlg-after">${esc(line)} It is a notice and no lock: you `
      + 'can start all the same, and the gateway then asks whether the cell '
      + 'is clear.</p>',
    confirmLabel: 'Start anyway', cancelLabel: 'Not now', danger: true,
    focus: 'cancel',
  });
}

/** The gateway's own words for the confirmation of a start. */
export function askClear(message) {
  return confirmGateway(message, {
    title: 'Run the loaded program?', confirmLabel: 'Clear — run it',
  });
}

/** Start the loaded program, the way both Run buttons do.
 *
 * `post(body)` sends POST /execution/run and throws what the gateway
 * refuses with (`status`, `body.detail`, `message`). `known` is the notice
 * in the last answer of GET /execution, or nothing. `ask(notice)` shows a
 * notice and resolves true for "start anyway"; `clear(message)` shows the
 * gateway's words for its confirmation and resolves true for "the cell is
 * clear, run it".
 *
 * Resolves `{ started: true, confirmed, noticeSeen }`, or
 * `{ started: false, declined }` when the person said no: `declined` is
 * "notice", or "confirmation" with the gateway's `message`. Any other
 * refusal of the gateway is thrown as it came.
 *
 * In what order it asks:
 * - a notice the page knows of comes first, before anything is sent;
 * - then the gateway is asked, and it answers with its confirmation;
 * - a notice the person has not been shown comes when the gateway refuses
 *   with it: one left since the page last looked, or one that took the
 *   place of the notice they said yes to. The confirmation is asked for
 *   again after it, so that "is the cell clear" is the last question
 *   before the arm moves;
 * - no question is put twice for the same answer: a gateway that asks
 *   again for what it was just given is shown as the refusal it is.
 *
 * The start names the notice the person said yes to, by its id. `noticeSeen`
 * says that they said yes to one.
 */
export async function startLoaded({
  post, known = null, ask = askNotice, clear = askClear,
} = {}) {
  let seen = null;          // the notice the person said "start anyway" to
  let confirmed = false;
  const first = noticeOf(known);
  if (first) {
    if (!(await ask(first))) return { started: false, declined: 'notice' };
    seen = first.id;
  }
  for (;;) {
    const body = {};
    if (confirmed) body.confirm = true;
    if (seen) body.start_notice_seen = seen;
    try {
      await post(body);
      return { started: true, confirmed, noticeSeen: seen !== null };
    } catch (e) {
      const d = e && e.body && e.body.detail;
      const held = e && e.status === 409 && d && d.code === 'start_notice'
        ? noticeOf(d.notice) : null;
      if (e && e.status === 400 && !confirmed) {
        if (!(await clear(e.message))) {
          return { started: false, declined: 'confirmation',
                   message: e.message };
        }
        confirmed = true;
      } else if (held && held.id !== seen) {
        if (!(await ask(held))) return { started: false, declined: 'notice' };
        seen = held.id;
        confirmed = false;
      } else {
        throw e;
      }
    }
  }
}

/** Run on Programs and on Develop: start the loaded program through `api`,
 * with the notice of the page's last look at GET /execution. */
export function runLoaded(api, known = null) {
  return startLoaded({ post: (body) => api.post(RUN, body), known });
}

/** One line for the activity list about a start that was carried out. */
export function startedLine(done) {
  const how = [done.confirmed ? 'confirmed' : '',
               done.noticeSeen ? 'notice seen' : ''].filter(Boolean);
  return how.length ? `run (${how.join(', ')})` : 'run';
}

/** One line for the activity list about what the gateway says on its event
 * stream of a notice: that one was left (audit.program.start_notice) or
 * taken off (audit.program.start_notice_cleared), and by whom. '' where
 * there is nothing to say: a client that leaves its notice again while it
 * stands has renewed it, which the gateway marks, and a clear that found no
 * notice took nothing off. */
export function noticeEventLine(e) {
  if (!e || typeof e !== 'object') return '';
  const who = typeof e.actor === 'string' && e.actor.trim()
    && e.actor !== 'anonymous' ? e.actor.trim() : 'a client';
  if (e.kind === 'audit.program.start_notice') {
    return e.renewed
      ? '' : `${who} left a notice on the start of ${e.name}: ${e.text}`;
  }
  if (e.kind === 'audit.program.start_notice_cleared') {
    return e.text ? `${who} took the notice off the start of ${e.name}` : '';
  }
  return '';
}
