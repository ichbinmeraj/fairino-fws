// The controller's own log, kept by the gateway for each fault
// (GET /api/v1/errors/logs, fairino-fws: fault evidence).
//
// On 16 Dec 2026 the cause of the FR20's 1/149 faults was found only in
// this log (FATAL overJointVel, statusWord), by hand and hours later. The
// gateway now fetches it a few seconds after every fault; this card shows
// what it kept, so the answer is one click from the fault.

const esc = (s) => String(s ?? '').replace(/[&<>"]/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);

const when = (t) => (t ? new Date(t * 1000).toLocaleString() : '?');

/** What no row of kept logs can say: a log that is still waiting to be
 * fetched, and fetching switched off. `r` is GET /errors/logs or null. A
 * page that draws a table of its own puts this above it, or its first row
 * reads as the newest fault when a newer one has no log yet. Pure. */
export function faultLogNotes(r) {
  if (!r) return '';
  const p = r.fetch && r.fetch.pending;
  const pending = p
    ? `<div class="small warn-text">Log for fault ${esc(p.fault)} not fetched yet: `
      + `waiting for ${esc(p.waiting_for)}.${p.last_refusal
        ? ` Last try: ${esc(p.last_refusal)}` : ''}</div>`
    : '';
  const off = r.fetch && r.fetch.enabled === false
    ? '<div class="small faint">Fetching after a fault is switched off '
      + '([fault_logs] fetch_on_fault).</div>'
    : '';
  return pending + off;
}

/** The list of kept logs. `r` is GET /errors/logs, or null when this
 * gateway does not serve it. Pure, for tests. */
export function faultLogsHtml(r) {
  if (!r) {
    return '<div class="small faint">This gateway does not keep the '
      + "controller's log yet. Update fairino-fws.</div>";
  }
  const notes = faultLogNotes(r);
  const logs = r.logs || [];
  if (!logs.length) {
    return `${notes}<div class="small faint">No controller log kept yet. `
      + 'One is fetched a few seconds after each fault.</div>';
  }
  return notes + '<table><tbody>' + logs.map((l) => `
    <tr data-log="${esc(l.id)}" class="clickable" title="Show the lines">
      <td class="mono">${esc(l.fault || 'manual')}</td>
      <td style="text-align:left" class="small">${esc(when(l.fault_at))}
        ${l.reason ? `<div class="faint">${esc(l.reason)}</div>` : ''}</td>
      <td class="small">${l.lines} line${l.lines === 1 ? '' : 's'}</td>
    </tr>`).join('') + '</tbody></table>';
}

/** One kept log's lines, per log file. Pure, for tests. */
export function faultLogDetailHtml(d) {
  const files = Object.entries(d.lines || {});
  const body = files.length
    ? files.map(([name, lines]) => `
      <div class="small faint mono" style="margin-top:6px">${esc(name)}</div>
      <pre class="mono small" style="white-space:pre-wrap;overflow-wrap:anywhere;margin:2px 0">${
        lines.map(esc).join('\n')}</pre>`).join('')
    : `<div class="small faint">${esc(d.unreadable
      || 'No line in this log names a fault or an error.')}</div>`;
  const rec = d.recording
    ? `<div class="small dim">Flight recording: <span class="mono">${esc(d.recording)}</span></div>`
    : '';
  return `<div class="small dim">${d.fault ? `Fault ${esc(d.fault)}, ` : ''}`
    + `fetched ${esc(when(d.fetched_at))}. ${esc(cap(d.note || ''))}</div>${rec}${body}`;
}
