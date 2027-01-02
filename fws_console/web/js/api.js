// REST client for an FWS gateway.
//
// Two things here are not incidental and should not be "simplified" away:
//
//   1. The control lease expires. FWS holds a 30 s lease and its watchdog
//      STOPS THE ROBOT when one lapses (fws/app.py, [watchdog]). A console
//      that forgets to renew does not merely lose permission -- it halts
//      motion mid-move. Lease.start() renews at a third of the TTL so two
//      consecutive failures still leave a whole interval of headroom.
//
//   2. Errors carry meaning. 423 means someone else holds the lock and the
//      body names them; 422 is a rejected argument with the bound that was
//      violated. Both are useful to a human, so ApiError keeps the parsed
//      body rather than flattening everything to a status code.

import { forPeople } from './words.js';

/**
 * What this page calls itself to the gateway: in the header X-FWS-Client on
 * every request, and in the subprotocol fws.client.<name> on its two
 * streams, where a browser has no header to set (stream.js, which has the
 * name once more and imports nothing).
 *
 * The gateway lists who asked it what, each client under its name
 * (GET /api/v1/system/clients). A program of a cell that has to know
 * whether a console page is open finds this one there for as long as it is
 * open. It is a label: the gateway allows and refuses nothing for it.
 */
export const CLIENT_NAME = 'fws-console';

export class ApiError extends Error {
  constructor(status, body, path) {
    super(forPeople(ApiError.describe(status, body, path)));
    this.status = status;
    this.body = body;
    this.path = path;
  }

  static describe(status, body, path) {
    const d = body && body.detail;

    // FastAPI validation errors: a list of per-field failures. The bound that
    // was violated is the interesting part -- "step must be <= 15", not
    // "422 Unprocessable Entity".
    if (Array.isArray(d)) {
      return d.map((e) => {
        const field = (e.loc || []).slice(1).join('.') || 'body';
        const ctx = e.ctx ? ` (${Object.entries(e.ctx).map(([k, v]) => `${k}=${v}`).join(', ')})` : '';
        return `${field}: ${e.msg}${ctx}`;
      }).join('; ');
    }
    if (d && typeof d === 'object') {
      const holder = d.holder ? ` (held by ${d.holder.client_id})` : '';
      // What became of the file is the part a person acts on: a rejected
      // upload has still replaced the program that had this name.
      const state = typeof d.file_state === 'string' && d.message
        ? `. What happened to the file: ${d.file_state}.` : '';
      return `${d.message || JSON.stringify(d)}${holder}${state}`;
    }
    if (typeof d === 'string') return d;
    return `HTTP ${status} from ${path}`;
  }

  /** True when this is the control lock refusing us, not a bad request. */
  get isLocked() { return this.status === 423; }
}

export class Api {
  /**
   * @param {string} base  gateway origin, or '' for same-origin (dev proxy)
   */
  constructor(base = '') {
    this.base = base.replace(/\/$/, '');
    this.apiKey = null;
    this.token = null;      // control lease token, set by Lease
  }

  get root() { return this.base || location.origin; }

  /** ws:// or wss:// origin for the telemetry stream. */
  get wsOrigin() {
    const u = new URL(this.base || location.origin);
    u.protocol = u.protocol === 'https:' ? 'wss:' : 'ws:';
    return u.origin;
  }

  /** What goes with every request: this page's name, and its key. */
  headers() {
    const headers = { 'X-FWS-Client': CLIENT_NAME };
    if (this.apiKey) headers['X-API-Key'] = this.apiKey;
    return headers;
  }

  async request(method, path, body, { signal, timeout = 15000 } = {}) {
    const headers = this.headers();
    if (body !== undefined) headers['content-type'] = 'application/json';
    if (this.token) headers['X-FWS-Control-Token'] = this.token;
    // When this console last asked the robot to do something. The idle
    // release reads it; heartbeats are bookkeeping, not work.
    if (method !== 'GET' && !path.includes('/control/heartbeat')) {
      this.lastWriteAt = Date.now();
    }

    // A gateway on the far side of a tunnel can hang rather than refuse.
    // Without this the UI has no way back to a usable state. Track WHY we
    // aborted so the error can tell a slow-but-reachable gateway apart from an
    // unreachable one -- conflating them once made a 45 s FTP probe read as
    // "cannot reach gateway", which is both wrong and alarming.
    const ctl = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; ctl.abort(); }, timeout);
    if (signal) signal.addEventListener('abort', () => ctl.abort(), { once: true });

    let res, text;
    try {
      res = await fetch(this.base + path, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: ctl.signal,
      });
      if (res.status === 204) return null;
      // The body read is inside the try on purpose: a connection reset
      // mid-body throws here too, and it must surface as an ApiError with a
      // status-shaped body, not a raw TypeError that every `e.status` and
      // `e.isLocked` check downstream would mishandle.
      text = await res.text();
    } catch (e) {
      if (timedOut) {
        const secs = Math.round(timeout / 1000);
        throw new ApiError(0, { detail:
          `the gateway did not answer within ${secs}s. The controller-side `
          + `call may still be running — a slow FTP transfer or service probe `
          + `can take longer than that. Retry, or raise the request timeout.`,
        }, path);
      }
      if (signal && signal.aborted) {
        // The caller cancelled (navigated away, or a newer request supersedes
        // this one). Not a failure worth surfacing as a red banner.
        throw new ApiError(0, { detail: 'request cancelled' }, path);
      }
      throw new ApiError(0, { detail: `cannot reach gateway: ${e.message}` }, path);
    } finally {
      clearTimeout(timer);
    }

    let parsed = null;
    if (text) {
      try { parsed = JSON.parse(text); } catch { parsed = { detail: text }; }
    }
    if (!res.ok) throw new ApiError(res.status, parsed, path);
    return parsed;
  }

  get(p, o) { return this.request('GET', p, undefined, o); }
  post(p, b, o) { return this.request('POST', p, b, o); }
  put(p, b, o) { return this.request('PUT', p, b, o); }
  del(p, o) { return this.request('DELETE', p, undefined, o); }

  // --- read-only surfaces -------------------------------------------------

  state()        { return this.get('/api/v1/state'); }
  robot()        { return this.get('/api/v1/robot'); }
  limits()       { return this.get('/api/v1/robot/limits'); }
  capabilities() { return this.get('/api/v1/capabilities'); }
  health()       { return this.get('/api/v1/system/health'); }
  errors()       { return this.get('/api/v1/errors'); }
  events(limit = 100) { return this.get(`/api/v1/events?limit=${limit}`); }
  controlStatus(){ return this.get('/api/v1/control'); }
  mode()         { return this.get('/api/v1/robot/mode'); }

  // --- commanding ---------------------------------------------------------

  enable(on)     { return this.post('/api/v1/robot/enable', { enable: on, confirm: true }); }
  // confirm rides along like enable's: auto mode arms remote program starts,
  // and the gateway refuses it without an explicit confirm.
  setMode(mode)  { return this.put('/api/v1/robot/mode', { mode, confirm: true }); }
  resetErrors()  { return this.post('/api/v1/errors/reset', {}); }
  // Force control the controller may still have on (fairino-fws #37).
  forceControl() { return this.get('/api/v1/force/control'); }
  /** A binary download (an archive) with this console's key. */
  async getBlob(path) {
    const res = await fetch(this.base + path, { headers: this.headers() });
    if (!res.ok) throw new ApiError(res.status, { detail: await res.text() }, path);
    return res.blob();
  }
  faultLogs() { return this.get('/api/v1/errors/logs'); }
  faultLog(id) { return this.get(`/api/v1/errors/logs/${encodeURIComponent(id)}`); }
  fetchFaultLog(reason) {
    return this.request('POST', '/api/v1/errors/logs', { reason }, { timeout: 180000 });
  }
  forceControlOff() { return this.post('/api/v1/force/control/off', { confirm: true }); }
  forceControlRestarted(note) {
    return this.post('/api/v1/force/control/restarted', { confirm: true, note });
  }
  forceAllowOnce(program, reason) {
    return this.post('/api/v1/force/control/allow-once', { confirm: true, program, reason });
  }
  forceVerified(note) {
    return this.post('/api/v1/force/control/verified', { confirm: true, note });
  }
  forceDrift() { return this.get('/api/v1/force/drift'); }
  stop()         { return this.post('/api/v1/motion/stop', {}); }

  jog(joint, direction, step, vel) {
    return this.post('/api/v1/motion/jog', { joint, direction, step, vel });
  }

  jogLinear(axis, direction, step, vel) {
    return this.post('/api/v1/motion/jog/linear', { axis, direction, step, vel });
  }
}

/** Under this name a tab keeps its lease (see Lease). */
const KEPT = 'fws-control';

/** A name the gateway takes for a client: 1 to 120 characters, one line. */
function isName(v) {
  return typeof v === 'string' && v.length > 0 && [...v].length <= 120
    && !/[\u0000-\u001f\u007f]/.test(v);
}

/** What a tab may have kept as a token: what goes into a header as it is. */
function isToken(v) {
  return typeof v === 'string' && /^[A-Za-z0-9_-]{16,256}$/.test(v);
}

/**
 * What this browser keeps for one tab, also over a reload of its page, or
 * null where it keeps nothing for this page (a browser can refuse).
 */
export function tabStore() {
  try {
    return typeof window !== 'undefined' ? window.sessionStorage : null;
  } catch {
    return null;
  }
}

/**
 * A held control lease, kept alive.
 *
 * onChange(state) fires with 'held' | 'lost' | 'released' so the UI can grey
 * out every commanding control the moment the lease is in doubt -- before the
 * user presses something that will fail.
 *
 * A page that is loaded again is still the same person at the same tab, and
 * the lease is the dead-man of what that page drives. With `keep` (a tab's
 * store, see tabStore) the lease outlives a reload of its page: the tab
 * keeps its name and the token, and the page that comes next asks the
 * gateway once whether that lease still stands (resume). Without it every
 * load made itself a new name and knew of no token, so the old page's
 * lease lapsed up to a TTL later and the gateway ran its stop, under a page
 * that read "Held by another client" with the name it had just had.
 *
 * What a tab keeps is not only read by the page that comes next in it. A
 * browser gives a tab that is duplicated a copy of it, with the token of a
 * page that is still there, and it stays when a page dies without a word.
 * So a page that goes says so there (leaving, which the page calls on
 * pagehide), and only after that word is anything taken up. A page that
 * finds no such word is a stranger to what it finds: it makes itself a
 * name and asks nothing.
 *
 * Nothing here gives control back when a page goes away. A tab that is
 * closed, or a page that does not come back, renews nothing, and its
 * lease lapses as before.
 */
export class Lease {
  // All three domains: jogging and enable need 'motion'; program
  // load/select/run checks 'program'; frame definitions and point-table
  // writes (the Teach panel) check 'config'. Holding a subset makes part of
  // the console fail with 423s that look like bugs.
  constructor(api, { clientId = null,
                     domains = ['motion', 'program', 'config'], ttl = 30,
                     keep = null } = {}) {
    this.api = api;
    this.keep = keep;
    // One name for the loads of a tab that follow each other: the gateway
    // lets a client that asks again take the place of its own lease, and
    // it tells clients apart by this name.
    const kept = this._kept();
    this.clientId = clientId || (kept && kept.clientId)
      || `console-${Math.random().toString(36).slice(2, 8)}`;
    // The token of the page before this one, until resume() has asked.
    this._before = kept && kept.clientId === this.clientId ? kept.token : null;
    this._keep(this._before);
    this.domains = domains;
    this.ttl = ttl;
    this.timer = null;
    this.held = false;
    this.onChange = () => {};
    this.lastError = null;
    this.gen = 0;      // bumped on acquire/release so stale heartbeats no-op
    this.lastOk = 0;   // when the gateway last confirmed the lease, ms
    // A page that was hidden, frozen or behind a locked screen runs no
    // timers. When it comes back, ask the gateway at once whether the lease
    // survived, so the operator is not shown "In control" for up to
    // another ten seconds over a lease that lapsed while the page slept.
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible' && this.held) this._beat();
      });
    }
  }

  /**
   * What the page before this one left in the tab for this gateway:
   * { clientId, token or null }, or null. Anything on this page's origin
   * can write there, so it is read as what it must be and is otherwise
   * nothing.
   */
  _kept() {
    if (!this.keep) return null;
    let v;
    try { v = JSON.parse(this.keep.getItem(KEPT)); } catch { return null; }
    if (!v || typeof v !== 'object' || Array.isArray(v)) return null;
    // Without the word that its page went, it is a copy of what a page
    // that is still there keeps, or what a page that died left behind.
    if (v.left !== true) return null;
    // A token is for the gateway that gave it and goes to no other.
    if (v.root !== this.api.root || !isName(v.clientId)) return null;
    if (v.token !== undefined && !isToken(v.token)) return null;
    return { clientId: v.clientId, token: v.token || null };
  }

  /**
   * Keep this tab's name, and `token` while the page holds its lease or
   * has still to ask about it. `left` is the word that the page goes.
   */
  _keep(token, left = false) {
    this._token = token || null;
    if (!this.keep) return;
    const v = { clientId: this.clientId, root: this.api.root };
    if (token) v.token = token;
    if (left) v.left = true;
    try { this.keep.setItem(KEPT, JSON.stringify(v)); } catch { /* refused: nothing is kept */ }
  }

  /**
   * The page goes (pagehide). Only with this word in what the tab keeps
   * does the page that comes next take up this page's name and lease.
   */
  leaving() { this._keep(this._token, true); }

  /** The page is back as it was: the browser had kept it whole (pageshow). */
  back() { this._keep(this._token); }

  /** Seconds since the gateway last confirmed the lease. */
  get silentFor() {
    return this.lastOk ? (Date.now() - this.lastOk) / 1000 : 0;
  }

  async acquire() {
    this.gen++;
    // A page that asks for control has no token until it is granted one:
    // the token of a question that is still open (resume) is not its own.
    if (!this.held) this.api.token = null;
    const lease = await this.api.post('/api/v1/control', {
      client_id: this.clientId, domains: this.domains, ttl_s: this.ttl,
    });
    this.api.token = lease.token;
    this.held = true;
    this.lastOk = Date.now();
    this.lastError = null;
    this._keep(lease.token);
    this._schedule();
    this.onChange('held', lease);
    return lease;
  }

  /**
   * Take up the lease that this tab's page held before it was loaded again.
   *
   * One question to the gateway, the heartbeat the old page would have sent
   * next, with the token the tab kept. Only the gateway's word that this
   * lease stands is control:
   *
   *   'held'       it stands, and this page renews it from here on
   *   'lapsed'     the gateway no longer has it (404): it ran out, another
   *                took its place, or the gateway was restarted
   *   'unknown'    the question got no answer that says either
   *   'none'       the tab kept no lease: nothing was asked
   *   'overtaken'  control was asked for while the question was open, and
   *                that has the last word
   *
   * It asks for no new lease. Where the old one has run out the gateway has
   * run its stop, and taking control again is a person's press.
   */
  async resume() {
    const token = this._before;
    this._before = null;
    if (!token || this.held) return 'none';
    const gen = this.gen;
    this.api.token = token;
    let lease = null;
    let status = null;
    try {
      lease = await this.api.post(
        `/api/v1/control/heartbeat?ttl_s=${this.ttl}`, {},
      );
    } catch (e) {
      status = e.status;
    }
    if (gen !== this.gen) return 'overtaken';
    if (lease && lease.client_id === this.clientId) {
      this.held = true;
      this.lastOk = Date.now();
      this.lastError = null;
      this._schedule();
      this.onChange('held', lease);
      return 'held';
    }
    this.api.token = null;
    this._keep(null);
    return status === 404 ? 'lapsed' : 'unknown';
  }

  _schedule() {
    clearInterval(this.timer);
    // A third of the TTL: two failures in a row and we still have ~10 s to
    // recover before the watchdog stops the arm.
    this.timer = setInterval(() => this._beat(), (this.ttl * 1000) / 3);
  }

  async _beat() {
    const gen = this.gen;
    try {
      const lease = await this.api.post(
        `/api/v1/control/heartbeat?ttl_s=${this.ttl}`, {},
      );
      // A release/acquire may have happened while this was in flight; a
      // stale success must not flip the UI back to "held".
      if (gen !== this.gen) return;
      this.lastOk = Date.now();
      this.onChange('held', lease);
    } catch (e) {
      if (gen !== this.gen) return;   // deliberate release, not a loss
      if (!this.held) return;         // a second beat after the loss
      // How long the page went without a confirmed heartbeat. Longer than
      // the lease means the page itself was not running (hidden tab, locked
      // screen, sleeping laptop): the heartbeats were never sent.
      e.silentFor = this.silentFor;
      e.pageSlept = e.silentFor > this.ttl;
      // 404 means the lease already lapsed; anything else may be transient,
      // but we cannot tell the difference from here and the consequence of
      // guessing wrong is an arm that keeps moving with nobody renewing.
      this.held = false;
      this.lastError = e;
      clearInterval(this.timer);
      this.api.token = null;
      this._keep(null);
      this.onChange('lost', e);
    }
  }

  async release() {
    this.gen++;
    clearInterval(this.timer);
    const had = this.held;
    this.held = false;
    try {
      if (had) await this.api.del('/api/v1/control');
    } finally {
      this.api.token = null;
      this._keep(null);
      this.onChange('released');
    }
  }
}
