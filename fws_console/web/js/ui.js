import { forPeople } from './words.js';
// Shared UI primitives: modal dialogs, the command palette, skeletons.
//
// Why these exist rather than the browser's own:
//
//   window.confirm/prompt block the event loop (the telemetry socket keeps
//   buffering but nothing renders), cannot be styled, cannot carry a
//   destructive-action treatment, are suppressible by the browser after
//   repeated use — "prevent this page from creating additional dialogs"
//   would silently disable a robot confirmation — and on a tablet they are
//   a system sheet with no relation to the console. A robot console asking
//   "run this program?" must own that moment.

const $ = (id) => document.getElementById(id);

/** HTML-escape. ui.js builds innerHTML from server strings (command names,
 * OpenAPI paths) just like the panels do, so it needs the same guard. */
export const esc = (s) => String(s ?? '').replace(/[&<>"]/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

/** Mark a commanding control as not usable right now, with the reason as
 * its tooltip, or clear the mark with a falsy reason. The shell's
 * syncControls keeps a blocked control disabled even with control held.
 * Returns true when the mark changed, so callers raise 'fws-sync' only then. */
export function block(el, reason) {
  if (!el) return false;
  const was = el.dataset.blocked === '1' ? el.title : '';
  const now = reason || '';
  if (was === now) return false;
  if (now) { el.dataset.blocked = '1'; el.title = now; }
  else { delete el.dataset.blocked; el.title = ''; }
  return true;
}

/* ---------------------------------------------------------------- dialog */

let dlg = null;

function ensureDialog() {
  if (dlg) return dlg;
  dlg = document.createElement('dialog');
  dlg.className = 'dlg';
  // #dlg-ok is FIRST so implicit form submission (Enter) confirms rather
  // than cancels; the visual order is reversed in CSS. Both buttons are
  // type=submit inside method="dialog", so each sets returnValue to its
  // own value.
  dlg.innerHTML = `
    <form method="dialog">
      <h3 id="dlg-title"></h3>
      <div id="dlg-body"></div>
      <label id="dlg-input-wrap" hidden>
        <input id="dlg-input" autocomplete="off" spellcheck="false">
      </label>
      <div class="dlg-actions">
        <button value="ok" class="btn btn-primary" id="dlg-ok">OK</button>
        <button value="cancel" class="btn" id="dlg-cancel">Cancel</button>
      </div>
    </form>`;
  document.body.append(dlg);
  return dlg;
}

/**
 * Promise-based replacement for confirm()/prompt().
 * Resolves to false on cancel; true (or the typed string) on confirm.
 * <dialog>.showModal() gives a real focus trap, Esc handling and inert
 * background for free — no hand-rolled focus management to get wrong.
 * `cancelLabel: null` leaves one button, for a dialog that asks nothing.
 * `focus: 'cancel'` puts the keyboard on the way out, for a dialog whose
 * words are to be read before anything goes on: Enter then cancels.
 */
export function dialog({
  title, body = '', confirmLabel = 'Confirm', cancelLabel = 'Cancel',
  danger = false, input = null, focus = 'ok',
} = {}) {
  const d = ensureDialog();
  // If a dialog is already open (e.g. the `?` sheet fired while a confirm
  // was up), settle its promise as a cancel FIRST. Without this, reusing the
  // shared element re-opens it (InvalidStateError in the executor → unhandled
  // rejection) and stacks a second close listener whose stale returnValue
  // could confirm a destructive action.
  if (d.open) d.close('cancel');
  // Reset the shared element's returnValue: closing via Escape leaves it at
  // whatever the PREVIOUS dialog set, so an Escape-to-cancel could otherwise
  // read as the last dialog's "ok" and fire a shutdown/reboot/run.
  d.returnValue = '';
  $('dlg-title').textContent = title;
  $('dlg-body').innerHTML = body;
  const ok = $('dlg-ok');
  ok.textContent = confirmLabel;
  ok.className = `btn ${danger ? 'btn-danger' : 'btn-primary'}`;
  // Set on every use: the element is shared, and a dialog that asks nothing
  // must not leave the next confirmation without its way out.
  $('dlg-cancel').hidden = cancelLabel === null;
  $('dlg-cancel').textContent = cancelLabel ?? '';

  const wrap = $('dlg-input-wrap');
  const field = $('dlg-input');
  wrap.hidden = input === null;
  if (input !== null) {
    field.value = input.value ?? '';
    field.placeholder = input.placeholder ?? '';
    field.type = input.type ?? 'text';
  }

  return new Promise((resolve) => {
    const done = () => {
      d.removeEventListener('close', done);
      const confirmed = d.returnValue === 'ok';
      resolve(confirmed ? (input !== null ? field.value.trim() : true) : false);
    };
    d.addEventListener('close', done);
    d.showModal();
    const out = focus === 'cancel' && cancelLabel !== null;
    (input !== null ? field : out ? $('dlg-cancel') : ok).focus();
    if (input !== null) field.select();
  });
}

/** Confirm shaped for the gateway's own refusal text. */
export function confirmGateway(message, { title = 'Confirm', danger = true,
                                          confirmLabel = 'Send anyway' } = {}) {
  return dialog({
    title,
    body: `<p class="dlg-quote">${esc(forPeople(message))}</p>`,
    confirmLabel, danger,
  });
}

/** The gateway's own words for something it did not do, shown until the
 * dialog is closed. For an answer that takes longer to read than a toast
 * stays, or that says what to do next. Nothing is asked. */
export function notice(message, { title = 'Not done' } = {}) {
  return dialog({
    title,
    body: `<p class="dlg-quote">${esc(forPeople(message))}</p>`,
    confirmLabel: 'Close', cancelLabel: null,
  });
}

/* ------------------------------------------------------------- skeletons */

/** Loading placeholder that occupies the shape the content will take, so
 * the panel does not jump when data lands. */
export function skeleton(rows = 3, { width = '100%' } = {}) {
  return `<div class="skel" aria-busy="true" aria-live="polite">${
    Array.from({ length: rows }, (_, i) =>
      `<div class="skel-row" style="width:${
        i === rows - 1 ? '60%' : width}"></div>`).join('')
  }</div>`;
}

/* --------------------------------------------------------------- palette */

let paletteEl = null;
let providers = [];
let items = [];
let active = 0;

/**
 * Register a source of palette entries.
 * @param {() => Promise<Array<{group,label,hint,run}>>|Array} fn
 */
export function registerPalette(fn) { providers.push(fn); }

function buildPalette() {
  if (paletteEl) return paletteEl;
  paletteEl = document.createElement('div');
  paletteEl.className = 'palette';
  paletteEl.hidden = true;
  paletteEl.innerHTML = `
    <div class="palette-scrim"></div>
    <div class="palette-box" role="dialog" aria-modal="true" aria-label="Command palette">
      <input id="pal-input" placeholder="Find a page, a control, an endpoint or a command…"
             autocomplete="off" spellcheck="false" aria-controls="pal-list"
             aria-expanded="true" role="combobox">
      <div id="pal-list" role="listbox"></div>
      <div class="palette-foot">
        <span><kbd>↑</kbd><kbd>↓</kbd> navigate</span>
        <span><kbd>↵</kbd> run</span>
        <span><kbd>esc</kbd> close</span>
      </div>
    </div>`;
  document.body.append(paletteEl);
  paletteEl.querySelector('.palette-scrim').onclick = closePalette;
  const input = paletteEl.querySelector('#pal-input');
  input.oninput = renderPalette;
  input.onkeydown = (e) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); move(1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); move(-1); }
    else if (e.key === 'Enter') { e.preventDefault(); runActive(); }
    else if (e.key === 'Escape') { e.preventDefault(); closePalette(); }
  };
  return paletteEl;
}

function move(d) {
  const rows = paletteEl.querySelectorAll('.pal-item');
  if (!rows.length) return;
  active = (active + d + rows.length) % rows.length;
  rows.forEach((r, i) => {
    r.classList.toggle('sel', i === active);
    r.setAttribute('aria-selected', String(i === active));
  });
  rows[active].scrollIntoView({ block: 'nearest' });
}

function runActive() {
  const rows = paletteEl.querySelectorAll('.pal-item');
  const row = rows[active];
  if (!row) return;
  const item = items[Number(row.dataset.i)];
  closePalette();
  item.run();
}

/** Rank: exact prefix beats word-start beats substring; ties by shortness. */
function score(label, q) {
  const l = label.toLowerCase();
  const i = l.indexOf(q);
  if (i < 0) return -1;
  if (i === 0) return 1000 - label.length;
  if (/[\s/._-]/.test(l[i - 1])) return 500 - label.length;
  return 100 - i;
}

/**
 * A place in the console ranks above an endpoint or a wire command with the
 * same word in it: someone who types "payload" wants the Payload card, not
 * seven routes. `words` are other names people use for the same thing.
 */
export function rank(it, q) {
  let s = score(`${it.group} ${it.label}`, q);
  if (s < 0 && it.words && it.words.toLowerCase().includes(q)) s = 50;
  if (s >= 0 && it.place) s += 2000;
  return s;
}

function renderPalette() {
  const q = paletteEl.querySelector('#pal-input').value.trim().toLowerCase();
  const list = paletteEl.querySelector('#pal-list');
  const ranked = (q
    ? items.map((it, i) => ({ it, i, s: rank(it, q) }))
        .filter((r) => r.s >= 0).sort((a, b) => b.s - a.s)
    : items.map((it, i) => ({ it, i, s: 0 }))
  ).slice(0, 60);

  active = 0;
  list.innerHTML = ranked.map((r, n) => `
    <div class="pal-item${n === 0 ? ' sel' : ''}" role="option"
         aria-selected="${n === 0}" data-i="${r.i}">
      <span class="pal-group">${esc(r.it.group)}</span>
      <span class="pal-label">${esc(r.it.label)}</span>
      ${r.it.hint ? `<span class="pal-hint">${esc(r.it.hint)}</span>` : ''}
    </div>`).join('')
    || '<div class="empty">nothing matches</div>';

  for (const row of list.querySelectorAll('.pal-item')) {
    row.onclick = () => {
      active = [...list.querySelectorAll('.pal-item')].indexOf(row);
      runActive();
    };
  }
}

let paletteGen = 0;

export async function openPalette() {
  const el = buildPalette();
  el.hidden = false;
  const input = el.querySelector('#pal-input');
  input.value = '';
  items = [];                 // never rank last session's entries during a wait
  input.focus();

  const gen = ++paletteGen;   // a re-open supersedes a slow in-flight gather
  // Providers can be arrays (instant: panels, actions) or async (network:
  // endpoints, commands). Render the instant ones NOW so Cmd-K is never
  // blank while a fetch runs, then merge each async batch as it lands.
  const instant = [];
  const pending = [];
  for (const p of providers) {
    if (typeof p !== 'function') { instant.push(...p); continue; }
    let out;
    try { out = p(); } catch { continue; }
    if (out && typeof out.then === 'function') pending.push(out);
    else if (Array.isArray(out)) instant.push(...out);
  }
  items = instant;
  renderPalette();

  for (const promise of pending) {
    promise.then((batch) => {
      if (gen !== paletteGen || el.hidden) return;   // superseded or closed
      if (Array.isArray(batch) && batch.length) {
        items = items.concat(batch);
        renderPalette();
      }
    }).catch(() => { /* a provider failed; its rows simply do not appear */ });
  }
}

export function closePalette() {
  if (paletteEl) paletteEl.hidden = true;
}

export function paletteOpen() {
  return paletteEl && !paletteEl.hidden;
}

/* ------------------------------------------------------------- shortcuts */

export function shortcutsSheet(rows) {
  return dialog({
    title: 'Keyboard shortcuts',
    body: `<table class="shortcuts">${rows.map(([k, d]) =>
      `<tr><td>${k.split('+').map((x) => `<kbd>${x}</kbd>`).join('')}</td>
       <td>${d}</td></tr>`).join('')}</table>`,
    confirmLabel: 'Close',
    cancelLabel: '',
  });
}


/* ------------------------------------------------------- field names */

/**
 * Give every field a name a screen reader, a voice control or a test can
 * use. The pages write `<label>speed %</label><input>` side by side, which
 * looks labelled and is not: the label is tied to nothing. A field with no
 * name of its own takes the label just before it, or the heading of its
 * table column. A field that already has a name is left alone.
 */
export function nameFields(root = document) {
  let named = 0;
  for (const el of root.querySelectorAll('input, select, textarea')) {
    if (el.type === 'hidden' || el.getAttribute('aria-label')
        || el.getAttribute('aria-labelledby') || el.title
        || (el.labels && el.labels.length)) continue;
    let text = '';
    const before = el.previousElementSibling;
    if (before && before.tagName === 'LABEL' && !before.htmlFor && !before.control) {
      text = before.textContent;
      // A label tied to a toggle becomes a second place to press it. On a
      // pendant that is a new way to switch something by accident, so a
      // checkbox or a radio gets the name and the label stays inert.
      const toggle = el.type === 'checkbox' || el.type === 'radio';
      if (el.id && !toggle) before.htmlFor = el.id;
    }
    const cell = !text && el.closest('td');
    if (cell) {
      const head = cell.closest('table')?.querySelectorAll('thead th')[cell.cellIndex];
      text = head ? head.textContent : '';
    }
    if (!text && el.placeholder) continue;      // the placeholder names it
    if (!text && el.tagName === 'SELECT' && el.options.length) {
      text = el.options[0].textContent;         // "any danger", "new…"
    }
    text = text.replace(/\s+/g, ' ').trim();
    if (!text) continue;
    if (!(el.labels && el.labels.length)) el.setAttribute('aria-label', text);
    named += 1;
  }
  return named;
}
