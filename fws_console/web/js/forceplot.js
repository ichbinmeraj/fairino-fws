// Wrist force over time: a record of the readings the page receives, a
// plot of one of them, and a CSV of all of them.
//
// The Operate page draws sixty seconds of each axis as a small tile. That
// shows that the sensor lives. Setting a sensor up asks more: what the
// reading did while a weight went on, how long it took to settle, how far
// it wandered in ten minutes. So the page keeps ten minutes, draws them
// with an axis that has numbers on it, and hands them out as a file.
//
// The record is the page's own. It starts when the page is opened and ends
// when it is closed; the gateway keeps no force history for it. The numbers
// are the gateway's force reading as it is: the tool's weight is in them.
import { fixed } from './readings.js';
import { esc } from './ui.js';

/** How long the record reaches back. */
export const KEEP_S = 600;
/** Readings closer together than this are not all kept: at 125 frames a
 * second ten minutes would be 75,000 rows, and a plot 600 px wide cannot
 * show them. 20 a second keeps a step's shape. */
export const MIN_GAP_MS = 50;

export const SERIES = [
  { key: 'fx', label: 'Fx', unit: 'N', digits: 2 },
  { key: 'fy', label: 'Fy', unit: 'N', digits: 2 },
  { key: 'fz', label: 'Fz', unit: 'N', digits: 2 },
  { key: 'f', label: '|F|', unit: 'N', digits: 2 },
  { key: 'tx', label: 'Tx', unit: 'N·m', digits: 3 },
  { key: 'ty', label: 'Ty', unit: 'N·m', digits: 3 },
  { key: 'tz', label: 'Tz', unit: 'N·m', digits: 3 },
];
const AXES = ['fx', 'fy', 'fz', 'tx', 'ty', 'tz'];

const finite6 = (v) => Array.isArray(v) && v.length >= 6
  && v.slice(0, 6).every((x) => typeof x === 'number' && Number.isFinite(x));

/** The force readings of the last ten minutes, oldest first. */
export class ForceLog {
  constructor() {
    this.rows = [];      // {t, fx, fy, fz, tx, ty, tz, f, confirmed}
    this.marks = [];     // {t, label}
  }

  /** Take one status frame at wall-clock time `t` (ms). True if kept. */
  add(frame, t) {
    const trusted = frame && frame.ft;
    const v = trusted || (frame && frame.ft_unconfirmed);
    if (!finite6(v)) return false;
    const last = this.rows[this.rows.length - 1];
    if (last && t - last.t < MIN_GAP_MS) return false;
    const row = { t, confirmed: Boolean(trusted) };
    AXES.forEach((k, i) => { row[k] = v[i]; });
    row.f = Math.hypot(v[0], v[1], v[2]);
    this.rows.push(row);
    this._trim(t);
    return true;
  }

  /** Note something that happened ("zeroed"), to show on the plot and in
   * the file. */
  mark(label, t) {
    this.marks.push({ t, label: String(label) });
  }

  _trim(now) {
    const cut = now - KEEP_S * 1000;
    let i = 0;
    while (i < this.rows.length && this.rows[i].t < cut) i++;
    if (i) this.rows.splice(0, i);
    this.marks = this.marks.filter((m) => m.t >= cut);
  }

  /** The rows of the last `seconds` before `now`. */
  window(seconds, now) {
    const from = now - seconds * 1000;
    let i = this.rows.length;
    while (i > 0 && this.rows[i - 1].t >= from) i--;
    return this.rows.slice(i);
  }

  /** The mean [fx, fy, fz] of the last `seconds`, and how many readings
   * and how much spread it rests on. Null with no reading in that time. */
  mean(seconds, now) {
    const rows = this.window(seconds, now);
    if (!rows.length) return null;
    const m = ['fx', 'fy', 'fz'].map(
      (k) => rows.reduce((s, r) => s + r[k], 0) / rows.length);
    const spread = Math.max(...['fx', 'fy', 'fz'].map((k) => {
      const vals = rows.map((r) => r[k]);
      return Math.max(...vals) - Math.min(...vals);
    }));
    return { force: m, samples: rows.length, spread_n: spread };
  }

  /** Everything kept, as CSV text. One row a reading; a mark stands in the
   * `event` column of the first reading at or after it. */
  csv() {
    const head = 'time_utc,seconds,fx_n,fy_n,fz_n,tx_nm,ty_nm,tz_nm,'
      + 'force_n,confirmed,event';
    if (!this.rows.length) return `${head}\n`;
    const t0 = this.rows[0].t;
    const marks = [...this.marks].sort((a, b) => a.t - b.t);
    let mi = 0;
    while (mi < marks.length && marks[mi].t < t0) mi++;
    const lines = this.rows.map((r) => {
      const events = [];
      while (mi < marks.length && marks[mi].t <= r.t) events.push(marks[mi++].label);
      return [
        new Date(r.t).toISOString(), ((r.t - t0) / 1000).toFixed(3),
        ...AXES.map((k) => r[k].toFixed(4)), r.f.toFixed(4),
        r.confirmed ? 'yes' : 'no', csvText(events.join('; ')),
      ].join(',');
    });
    return `${head}\n${lines.join('\n')}\n`;
  }
}

/** A cell of text for a CSV: quoted when it has to be, and never a formula
 * to a spreadsheet. */
export function csvText(s) {
  let t = String(s);
  if (/^[=+\-@\t\r]/.test(t)) t = `'${t}`;
  return /[",\n\r]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
}

/** Round numbers for an axis: about `count` steps that cover lo..hi. */
export function ticks(lo, hi, count = 4) {
  if (!(hi > lo)) { lo -= 0.5; hi += 0.5; }
  const raw = (hi - lo) / count;
  const pow = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((m) => m * pow).find((s) => s >= raw);
  const first = Math.floor(lo / step) * step;
  const out = [];
  for (let v = first; v < hi + step * 0.999; v += step) {
    out.push(Number(v.toFixed(10)));
  }
  return out;
}

/** The record every page of the console shares. It fills from the frames
 * the page receives, whichever page is in front. */
export const forceLog = new ForceLog();
if (typeof document !== 'undefined') {
  document.addEventListener('fws-frame', (e) => forceLog.add(e.detail, Date.now()));
}

const WINDOWS = [[60, '1 min'], [300, '5 min'], [600, '10 min']];
const REDRAW_MS = 250;

function css(name, fallback) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

/** The card's inside: one series at a time, in the one data colour. */
export function forcePlot(root, { log, saveBlob }) {
  root.innerHTML = `
    <div class="row fp-bar">
      <div class="seg" id="fp-series" role="group" aria-label="Reading to plot">
        ${SERIES.map((s, i) => `<button data-series="${esc(s.key)}"
          aria-pressed="${i === 2}">${esc(s.label)}</button>`).join('')}
      </div>
      <div class="seg" id="fp-window" role="group" aria-label="Time shown">
        ${WINDOWS.map(([s, label], i) => `<button data-window="${esc(s)}"
          aria-pressed="${i === 0}">${esc(label)}</button>`).join('')}
      </div>
      <span class="spacer"></span>
      <span class="tag warn" id="fp-unconfirmed" hidden
        title="Read from where Fairino's manual puts the force block. Not yet confirmed on this robot software.">unconfirmed</span>
      <button class="btn btn-sm" id="fp-pause" aria-pressed="false">Pause</button>
      <button class="btn btn-sm" id="fp-export">Export CSV</button>
    </div>
    <div class="fp-plot">
      <canvas id="fp-canvas" role="img" aria-label="Force over time"></canvas>
    </div>
    <p class="small fp-read" id="fp-read" role="status"></p>
    <p class="small faint fp-about">The gateway's force reading as it comes,
      in the sensor's reference frame. The tool's weight is in it and turns
      with the wrist. This page keeps the last ten minutes, from the moment
      it was opened; the file holds all of them, every axis.</p>`;
  const canvas = root.querySelector('#fp-canvas');
  const g = canvas.getContext('2d');
  const readEl = root.querySelector('#fp-read');
  const tag = root.querySelector('#fp-unconfirmed');
  let series = SERIES[2], seconds = 60, frozenAt = null, hover = null;
  let w = 0, h = 0, drawnAt = 0;

  const resize = () => {
    const r = canvas.getBoundingClientRect();
    if (!r.width) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(r.width * dpr);
    canvas.height = Math.round(r.height * dpr);
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    w = r.width; h = r.height;
    draw();
  };

  const draw = () => {
    drawnAt = performance.now();
    if (!w) return;
    const now = frozenAt ?? Date.now();
    const rows = forceLog.window(seconds, now);
    const pal = { data: css('--data', '#a2a2a6'), line: css('--line', '#262628'),
                  faint: css('--faint', '#85858a'), text: css('--text', '#edece8'),
                  surface: css('--surface', '#141415') };
    g.clearRect(0, 0, w, h);
    g.font = `11px ${css('--mono', 'monospace')}`;
    const R = 10, T = 10, B = 22;
    const vals = rows.map((r) => r[series.key]);
    let lo = Math.min(0, ...vals), hi = Math.max(0, ...vals);
    if (hi - lo < 1e-6) { lo -= 0.5; hi += 0.5; }
    const pad = (hi - lo) * 0.08;
    const tk = ticks(lo - pad, hi + pad);
    lo = tk[0]; hi = tk[tk.length - 1];
    const tickText = tk.map((v) => fixed(v, Math.abs(tk[1] - tk[0]) < 1 ? 2 : 0));
    // Room for the widest number and for the axis' name beside it.
    const L = 34 + Math.max(...tickText.map((t) => g.measureText(t).width));
    const pw = w - L - R, ph = h - T - B;
    const X = (t) => L + ((t - (now - seconds * 1000)) / (seconds * 1000)) * pw;
    const Y = (v) => T + (1 - (v - lo) / (hi - lo)) * ph;

    // grid and the numbers on it
    g.lineWidth = 1;
    g.textBaseline = 'middle';
    g.textAlign = 'right';
    tk.forEach((v, i) => {
      g.strokeStyle = pal.line;
      g.globalAlpha = v === 0 ? 1 : 0.6;
      g.beginPath(); g.moveTo(L, Y(v) + 0.5); g.lineTo(w - R, Y(v) + 0.5); g.stroke();
      g.globalAlpha = 1;
      g.fillStyle = pal.faint;
      g.fillText(tickText[i], L - 8, Y(v));
    });
    g.textBaseline = 'top';
    for (let i = 0; i <= 4; i++) {
      const back = seconds * (1 - i / 4);
      g.textAlign = i === 0 ? 'left' : i === 4 ? 'right' : 'center';
      g.fillText(back ? `-${back >= 120 ? `${back / 60} min` : `${back} s`}`
        : (frozenAt ? 'paused' : 'now'), L + (pw * i) / 4, h - B + 7);
    }
    g.save();
    g.translate(11, T + ph / 2); g.rotate(-Math.PI / 2);
    g.textAlign = 'center'; g.textBaseline = 'middle';
    g.fillText(`${series.label}, ${series.unit}`, 0, 0);
    g.restore();

    // what happened, as a line with its word
    // Marks close together would write over one another: each word takes
    // the first of three lines that is free at its place.
    g.textAlign = 'left'; g.textBaseline = 'top';
    const lineEnd = [-Infinity, -Infinity, -Infinity];
    for (const m of [...forceLog.marks].sort((a, b) => a.t - b.t)) {
      const x = X(m.t);
      if (x < L || x > w - R) continue;
      g.strokeStyle = pal.faint; g.setLineDash([3, 3]);
      g.beginPath(); g.moveTo(x + 0.5, T); g.lineTo(x + 0.5, T + ph); g.stroke();
      g.setLineDash([]);
      const width = g.measureText(m.label).width;
      const at = Math.min(x + 4, w - R - width);
      const row = lineEnd.findIndex((end) => end < at - 6);
      if (row < 0) continue;
      lineEnd[row] = at + width;
      g.fillStyle = pal.faint;
      g.fillText(m.label, at, T + 2 + row * 13);
    }

    tag.hidden = !rows.some((r) => !r.confirmed);
    if (rows.length < 2) {
      readEl.textContent = rows.length ? 'One reading so far.'
        : 'No force reading in this time. The Operate page says why when the robot sends none.';
      return;
    }
    // A gap in the readings is a gap in the line, not a straight stroke
    // across the time nothing was read.
    g.strokeStyle = pal.data; g.lineWidth = 2; g.lineJoin = 'round';
    g.beginPath();
    rows.forEach((r, i) => {
      const gap = i && r.t - rows[i - 1].t > 1000;
      if (!i || gap) g.moveTo(X(r.t), Y(r[series.key]));
      else g.lineTo(X(r.t), Y(r[series.key]));
    });
    g.stroke();

    let shown = rows[rows.length - 1];
    if (hover !== null) {
      const tx = now - seconds * 1000 + ((hover - L) / pw) * seconds * 1000;
      shown = rows.reduce((a, r) => (Math.abs(r.t - tx) < Math.abs(a.t - tx) ? r : a));
      const hx = X(shown.t), hy = Y(shown[series.key]);
      g.strokeStyle = pal.faint; g.lineWidth = 1;
      g.beginPath(); g.moveTo(hx + 0.5, T); g.lineTo(hx + 0.5, T + ph); g.stroke();
      g.fillStyle = pal.text; g.strokeStyle = pal.surface; g.lineWidth = 2;
      g.beginPath(); g.arc(hx, hy, 3.5, 0, Math.PI * 2); g.fill(); g.stroke();
    }
    const lowest = Math.min(...vals), highest = Math.max(...vals);
    const ago = (now - shown.t) / 1000;
    readEl.textContent = `${series.label} ${fixed(shown[series.key], series.digits)} ${series.unit}`
      + (hover !== null ? `, ${fixed(ago, 1)} s before ${frozenAt ? 'the pause' : 'now'}` : '')
      + `. In this time: ${fixed(lowest, series.digits)} to ${fixed(highest, series.digits)} ${series.unit}`
      + `, ${rows.length} readings.`;
  };

  const press = (sel, attr, set) => {
    root.querySelectorAll(`${sel} button`).forEach((b) => {
      b.onclick = () => {
        root.querySelectorAll(`${sel} button`).forEach(
          (o) => o.setAttribute('aria-pressed', String(o === b)));
        set(b.dataset[attr]);
        draw();
      };
    });
  };
  press('#fp-series', 'series', (k) => { series = SERIES.find((s) => s.key === k); });
  press('#fp-window', 'window', (s) => { seconds = Number(s); });

  const pause = root.querySelector('#fp-pause');
  pause.onclick = () => {
    frozenAt = frozenAt ? null : Date.now();
    pause.setAttribute('aria-pressed', String(Boolean(frozenAt)));
    pause.textContent = frozenAt ? 'Resume' : 'Pause';
    draw();
  };
  root.querySelector('#fp-export').onclick = () => {
    if (!forceLog.rows.length) { log('no force readings to export yet', 'warn'); return; }
    const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-');
    saveBlob(`force-${stamp}.csv`, new Blob([forceLog.csv()], { type: 'text/csv' }));
    log(`exported ${forceLog.rows.length} force readings`, 'ok');
  };
  canvas.addEventListener('pointermove', (e) => {
    hover = e.clientX - canvas.getBoundingClientRect().left;
    draw();
  });
  canvas.addEventListener('pointerleave', () => { hover = null; draw(); });
  new ResizeObserver(resize).observe(canvas);
  document.addEventListener('fws-frame', () => {
    if (root.hidden || root.closest('[hidden]') || frozenAt) return;
    if (performance.now() - drawnAt >= REDRAW_MS) draw();
  });
  resize();
  return { draw };
}
