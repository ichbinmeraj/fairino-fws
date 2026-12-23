// The controller's own safety settings, read-only (GET /api/v1/safety/settings).
// Three states stay apart on the page as they do in the answer: what the
// controller reported, what it does not report (with where to look), and
// what could not be read this time. Nothing here sends a write.

const esc = (s) => String(s ?? '').replace(/[&<>"]/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

const deg = (n) => `${Number(n).toFixed(1).replace(/\.0$/, '')}°`;

const sentence = (t) => (t ? `${t[0].toUpperCase()}${t.slice(1)}${/[.!?]$/.test(t) ? '' : '.'}` : '');

/** The value of a reported item, in words. `lines` is a longer list that
 * belongs under the row (one line per joint or per input). */
function reported(item) {
  const v = item.value;
  if (item.key === 'joint_soft_limits' && Array.isArray(v)) {
    return { value: `${v.length} joints`,
      lines: v.map((r) => `J${r.joint}  ${deg(r.min_deg)} to ${deg(r.max_deg)}`) };
  }
  if (item.key === 'mounting' && v) {
    return { value: v.upright ? 'upright'
      : `tilt ${deg(v.tilt_deg)}, rotation ${deg(v.rotation_deg)}`,
    lines: v.upright ? ['tilt 0°, rotation 0°'] : [] };
  }
  if (item.key === 'safety_inputs' && Array.isArray(v)) {
    return { value: v.length ? `${v.length} set` : 'none set',
      lines: v.map((r) => `${r.input}  ${r.function}`) };
  }
  if (item.key === 'comms_loss_stop' && v) {
    return { value: v.enabled ? `on, after ${v.confirm_ms} ms` : 'off',
      tone: v.enabled ? 'ok' : 'warn', lines: [] };
  }
  return { value: typeof v === 'string' ? v : JSON.stringify(v), lines: [] };
}

/** One row per item: label, the tag's text and tone, and what stands under
 * the label. Pure, so a test can read it without a page. */
export function safetyRows(doc) {
  return (doc?.items || []).map((item) => {
    if (item.state === 'reported') {
      const r = reported(item);
      return { key: item.key, label: item.label, state: item.state,
        value: r.value, tone: r.tone || 'ok', lines: r.lines,
        detail: item.note || '', source: item.read_with || '' };
    }
    if (item.state === 'not_reported') {
      return { key: item.key, label: item.label, state: item.state,
        value: 'not reported', tone: '', lines: [],
        detail: sentence(item.why) + (item.where ? ` Look in ${item.where}.` : ''),
        source: item.read_with || '' };
    }
    return { key: item.key, label: item.label, state: item.state,
      value: 'could not read', tone: 'warn', lines: [],
      detail: sentence(item.why), source: item.read_with || '' };
  });
}

/** The card's body. `words` turns a route in a sentence into the name of
 * the control (words.js). */
export function safetyHtml(doc, words = (t) => t) {
  const rows = safetyRows(doc);
  const n = doc?.counts || {};
  return `<p class="small dim" id="safety-sum">Read from the controller, never written here.
      ${esc(n.reported ?? 0)} reported · ${esc(n.not_reported ?? 0)} not reported
      · ${esc(n.could_not_read ?? 0)} could not be read</p>
    <table class="cap-table ctl-table"><tbody>${rows.map((r) => `
      <tr data-safety="${esc(r.key)}" data-state="${esc(r.state)}">
        <td style="text-align:left">${esc(r.label)}
          ${r.lines.length ? `<div class="small mono">${r.lines.map(esc).join('<br>')}</div>` : ''}
          ${r.detail ? `<div class="small faint">${esc(words(r.detail))}</div>` : ''}
          ${r.source ? `<div class="small faint mono">${esc(r.source)}</div>` : ''}</td>
        <td style="text-align:right"><span class="tag ${r.tone}">${esc(r.value)}</span></td>
      </tr>`).join('')}</tbody></table>
    <p class="small faint">${esc(doc?.note || '')}</p>`;
}

/** What this gateway does not handle, for the Capabilities page. */
export function notCoveredHtml(list) {
  if (!Array.isArray(list) || !list.length) return '';
  return `<p class="small dim">Things a Fairino controller can do that this gateway has
      no route, no page and no test for. Nothing below was probed.</p>
    <table class="cap-table ctl-table"><tbody>${list.map((e) => `
      <tr data-not-covered="${esc(e.area)}">
        <td style="text-align:left">${esc(e.area)}
          <div class="small faint">${esc(e.what)}</div>
          <div class="small faint">${esc(e.through_the_command_route)}</div></td>
        <td style="text-align:right"><span class="tag">not covered</span></td>
      </tr>`).join('')}</tbody></table>`;
}
