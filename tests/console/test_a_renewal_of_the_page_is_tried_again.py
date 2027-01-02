"""A renewal of the console page's control that fails is tried again.

A page in control holds a lease of thirty seconds and renews it every ten,
"so two consecutive failures still leave a whole interval of headroom"
(api.js). It never used that room. The first renewal that failed, for
whatever reason, ended the renewing: the page dropped its token and read
"Control LOST", and twenty seconds later the lease ran out and the gateway
ran its stop, over one request that did not arrive. Seen on the simulator,
in Chromium, on 2 Jan 2027, with a program running and the gateway there
all along; not on an arm.

Now a renewal that fails is tried again, soon, for as long as the lease
stands: until the time the gateway last gave it (`expires_in_s`), counted
from the moment that request was sent. Here, with the gateway made of a
list of answers and the page's clock moved by the test, by node: what
`Lease` in api.js sends, when, and what it takes for the end of a lease.
What is held:

- a renewal that fails is tried again after a fifteenth of the lease's
  time, whatever the failure was, and the page is told each time, with
  the time the lease still stands;
- one that gets through puts everything back, and the next is a whole
  period after it was sent;
- only 404, the gateway's word that it has no such lease, ends a lease
  before its time is over;
- when that time is over and no renewal got through, the lease is lost,
  and nothing more is sent;
- the time is what the gateway answered, at the grant and at each
  renewal, counted from when the request was sent;
- a renewal waits for its answer no longer than a period and no longer
  than the lease has left, and one renewal is on its way at a time;
- control that is given back while a renewal is tried again is given
  back to the gateway;
- a page that takes a lease up after a reload renews it the same way;
- a page that was not running is told so, as before.

What a person sees of it is in
tests/console/browser/test_a_renewal_that_fails_page.py.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from fws_console import WEB

JS = WEB / "js"

KEY = "fws-control"
BEAT = "/api/v1/control/heartbeat?ttl_s=30"
T1 = "token-of-the-first-lease"
T2 = "token-of-the-second-lease"
#: In an answer: the name of the page that asks.
ITS_OWN = "$its-own"

#: A lease of 30 s: a renewal every 10 s, and one that failed is tried
#: again after 2 s. The page's time, in milliseconds.
TTL = 30_000
PERIOD = 10_000
AGAIN = 2_000


def granted(token=T1, expires_in_s=30.0, after=0):
    """What the gateway answers to a request for control, `after`
    milliseconds of the page's time."""
    return {"status": 201, "after": after, "body": {
        "client_id": ITS_OWN, "domains": ["motion", "program", "config"],
        "acquired_at": 1000.0, "expires_at": 1030.0, "renewals": 0,
        "expires_in_s": expires_in_s, "token": token}}


def renewed(expires_in_s=30.0, after=0):
    """What it answers to a heartbeat of a lease that stands, `after`
    milliseconds of the page's time."""
    return {"status": 200, "after": after, "body": {
        "client_id": ITS_OWN, "domains": ["motion", "program", "config"],
        "acquired_at": 1000.0, "expires_at": 1040.0, "renewals": 1,
        "expires_in_s": expires_in_s}}


def refused(status):
    """An error answer that says nothing about the lease."""
    return {"status": status, "body": {"detail": "the gateway is not there"}}


GONE = {"status": 404,
        "body": {"detail": "no lease for that token; it may have lapsed"}}
#: The request does not arrive.
UNREACHABLE = {"unreachable": True}
#: The request arrives and no answer comes, until the page gives it up.
HANGS = {"hangs": True}
GIVEN_BACK = {"status": 204}

HARNESS = r"""
const { Api, Lease } = await import('./api.js');
const job = JSON.parse(process.argv[2]);

// The page's clock and its timers. Only the steps move them, so a minute
// of the page's time takes no time here.
const T0 = 1_800_000_000_000;
let now = T0;
const turn = globalThis.setImmediate;
const timers = new Map();
let ids = 0;
Date.now = () => now;
globalThis.setTimeout = (fn, ms) => {
  const id = ++ids;
  timers.set(id, { at: now + Math.max(0, Number(ms) || 0), fn, every: null });
  return id;
};
globalThis.setInterval = (fn, ms) => {
  const id = ++ids;
  timers.set(id, { at: now + Number(ms), fn, every: Number(ms) });
  return id;
};
globalThis.clearTimeout = (id) => { timers.delete(id); };
globalThis.clearInterval = globalThis.clearTimeout;

// What waits for an answer or for a promise gets its turn.
async function settle() {
  for (let i = 0; i < 8; i++) await new Promise((r) => turn(r));
}
// The page's time passes: each timer that comes due fires, in its order.
async function pass(ms) {
  const end = now + ms;
  for (;;) {
    let next = null;
    for (const [id, t] of timers) {
      if (t.at <= end && (next === null || t.at < next.t.at)) next = { id, t };
    }
    if (next === null) break;
    now = Math.max(now, next.t.at);
    if (next.t.every === null) timers.delete(next.id);
    else next.t.at = now + next.t.every;
    next.t.fn();
    await settle();
  }
  now = end;
  await settle();
}

// What a browser keeps for one tab.
const data = {};
const store = {
  data,
  getItem: (k) => (Object.hasOwn(data, k) ? data[k] : null),
  setItem: (k, v) => { data[k] = String(v); },
  removeItem: (k) => { delete data[k]; },
};

// The gateway: it answers each request with the next answer of the list,
// and with `then` when the list is used up.
const seen = [];
const answers = [...(job.answers || [])];
let page = null;
globalThis.fetch = async (url, init) => {
  const u = new URL(url);
  const a = answers.shift() || job.then
    || { status: 500, body: { detail: 'the test has no answer for this' } };
  const row = {
    method: init.method, path: u.pathname + u.search,
    token: init.headers['X-FWS-Control-Token'] ?? null, at: now - T0,
  };
  seen.push(row);
  const body = a.body && a.body.client_id === '$its-own'
    ? { ...a.body, client_id: page.lease.clientId } : a.body;
  if (a.hangs) {
    await new Promise((_, no) => {
      init.signal.addEventListener('abort', () => {
        row.givenUpAfter = now - T0 - row.at;
        no(new DOMException('The operation was aborted.', 'AbortError'));
      }, { once: true });
    });
  }
  if (a.after) await new Promise((r) => setTimeout(r, a.after));
  if (a.unreachable) throw new TypeError('fetch failed');
  const text = a.status === 204 ? '' : JSON.stringify(body ?? null);
  return {
    status: a.status, ok: a.status >= 200 && a.status < 300,
    text: async () => text,
  };
};

// Each load of the console is a page of its own, with nothing of the page
// before it but what its tab keeps. The page before it goes, and says so.
const told = [];
function load(options) {
  if (page) {
    page.lease.leaving();
    timers.clear();
  }
  const api = new Api('http://gateway.test');
  const lease = new Lease(api, { ...(options || {}), keep: store });
  const note = (state, info) => told.push({
    state, at: now - T0,
    status: info && info.status !== undefined ? info.status : null,
    ended: (info && info.ended) || null,
    tries: info && info.tries !== undefined ? info.tries : null,
    slept: info && info.pageSlept !== undefined ? info.pageSlept : null,
    silent: info && info.silentFor !== undefined ? info.silentFor : null,
    left: info && info.until !== undefined ? info.until - now : null,
  });
  lease.onChange = note;
  if (job.hears) lease.onDoubt = (info) => note('doubt', info);
  page = { api, lease };
}

const results = [];
async function does(step) {
  const [verb, arg] = step;
  if (verb === 'load') return load(arg);
  if (verb === 'pass') return pass(arg);
  // The page did not run: its clock moved, and no timer of it fired.
  if (verb === 'sleep') { now += arg; return settle(); }
  // Started and not waited for, as a renewal that the page's return to
  // view sets off.
  if (verb === 'start') {
    page.lease[arg]().then(
      (v) => results.push([arg, v === undefined ? null : 'done']),
      (e) => results.push([arg, { thrown: e.status ?? null }]));
    return settle();
  }
  try {
    const v = await page.lease[verb]();
    results.push([verb, v === undefined || v === null ? null
      : (v.token ? { token: v.token } : v)]);
  } catch (e) {
    results.push([verb, { thrown: e.status ?? null }]);
  }
  return settle();
}

let failed = null;
try {
  for (const step of job.steps) await does(step);
} catch (e) {
  failed = String(e && e.stack ? e.stack : e);
}
console.log(JSON.stringify({
  failed, results, seen, told,
  held: page.lease.held, token: page.api.token,
  waiting: [...timers.values()].map((t) => t.at - now).sort((a, b) => a - b),
  kept: Object.hasOwn(data, 'fws-control')
    ? JSON.parse(data['fws-control']) : null,
}));
"""


def node(tmp_path, steps, answers=(), then=None, hears=True):
    exe = shutil.which("node")
    if not exe:
        pytest.skip("node is not installed")
    for name in ("api.js", "words.js"):
        shutil.copy(JS / name, tmp_path / name)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.mjs").write_text(HARNESS)
    job = {"steps": [list(s) for s in steps], "answers": list(answers),
           "then": then, "hears": hears}
    done = subprocess.run([exe, "run.mjs", json.dumps(job)], cwd=tmp_path,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)
    assert got["failed"] is None, got["failed"]
    return got


LOAD = ("load",)
TAKE = ("acquire",)
RESUME = ("resume",)
GIVE_BACK = ("release",)


def passes(ms):
    return ("pass", ms)


def beats(got):
    """When the page sent its renewals, in its own time."""
    return [r["at"] for r in got["seen"] if r["path"] == BEAT]


def said(got):
    """What the page was told of its lease, in order."""
    return [t["state"] for t in got["told"]]


def last(got):
    return got["told"][-1]


# ----------------------------------------------------- a renewal that fails
class TestARenewalThatFails:
    def test_it_is_tried_again_soon(self, tmp_path):
        """Not a whole period later: the lease's time is running."""
        got = node(tmp_path, [LOAD, TAKE, passes(PERIOD), passes(AGAIN)],
                   [granted(), UNREACHABLE], then=renewed())
        assert beats(got) == [PERIOD, PERIOD + AGAIN]
        assert said(got) == ["held", "doubt", "held"]
        assert got["held"] is True and got["token"] == T1
        assert got["kept"]["token"] == T1

    @pytest.mark.parametrize("status", [503, 500, 502, 401, 403])
    def test_an_error_answer_is_tried_again_as_well(self, tmp_path, status):
        """Only 404 on a renewal is the gateway's word that the lease is
        gone. Any other error answer says nothing about the lease."""
        got = node(tmp_path, [LOAD, TAKE, passes(PERIOD), passes(AGAIN)],
                   [granted(), refused(status)], then=renewed())
        assert beats(got) == [PERIOD, PERIOD + AGAIN]
        assert said(got) == ["held", "doubt", "held"]
        assert got["told"][1]["status"] == status
        assert got["held"] is True

    def test_one_that_got_through_puts_the_next_a_whole_period_later(
            self, tmp_path):
        got = node(tmp_path,
                   [LOAD, TAKE, passes(PERIOD), passes(AGAIN),
                    passes(PERIOD)],
                   [granted(), UNREACHABLE], then=renewed())
        assert beats(got) == [PERIOD, PERIOD + AGAIN, 2 * PERIOD + AGAIN]
        assert said(got) == ["held", "doubt", "held", "held"]

    def test_two_in_a_row_leave_the_lease_standing(self, tmp_path):
        """What a renewal every third of the lease's time is for. And the
        page is told each time, with the time the lease still stands."""
        got = node(tmp_path, [LOAD, TAKE, passes(PERIOD + 2 * AGAIN)],
                   [granted(), UNREACHABLE, UNREACHABLE], then=renewed())
        assert beats(got) == [PERIOD, PERIOD + AGAIN, PERIOD + 2 * AGAIN]
        assert said(got) == ["held", "doubt", "doubt", "held"]
        first, second = got["told"][1], got["told"][2]
        assert (first["tries"], first["left"]) == (1, TTL - PERIOD)
        assert (second["tries"], second["left"]) == (2, TTL - PERIOD - AGAIN)
        assert got["held"] is True

    def test_none_that_gets_through_ends_it_when_the_time_is_over(
            self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE, passes(TTL + 1000), passes(60_000)],
                   [granted()], then=UNREACHABLE)
        # At 10 s, then every 2 s until the 30 s are over, and none after.
        assert beats(got) == list(range(PERIOD, TTL + 1, AGAIN))
        end = last(got)
        assert (end["state"], end["ended"], end["at"]) == ("lost", "late", TTL)
        assert end["tries"] == 11 and end["status"] == 0
        # How long the page went without an answer, in seconds.
        assert end["silent"] == 30.0
        assert got["held"] is False and got["token"] is None
        assert "token" not in got["kept"]
        assert got["waiting"] == []

    def test_a_try_a_moment_before_the_time_is_over_ends_nothing(
            self, tmp_path):
        """The lease is lost at its time and not before, and the last try
        is made at that time, not later."""
        got = node(tmp_path, [LOAD, TAKE, passes(40_000)],
                   [granted(expires_in_s=28.6)], then=UNREACHABLE)
        assert beats(got) == [*range(PERIOD, 28_001, AGAIN), 28_600]
        end = last(got)
        assert (end["state"], end["ended"], end["at"]) == (
            "lost", "late", 28_600)
        assert end["tries"] == 11

    def test_the_time_is_counted_from_the_last_one_that_got_through(
            self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE, passes(50_000)],
                   [granted(), UNREACHABLE, renewed()], then=UNREACHABLE)
        renewed_at = PERIOD + AGAIN
        end = last(got)
        assert (end["state"], end["ended"]) == ("lost", "late")
        assert end["at"] == renewed_at + TTL
        # Those that failed in a row, and not the one before them.
        assert end["tries"] == 11

    def test_the_time_counts_from_when_a_renewal_was_sent(self, tmp_path):
        """Not from when its answer came. The gateway renewed the lease
        somewhere in between, so only the earlier of the two is a time
        that the lease is sure to stand from. And the next renewal is a
        period after this one was sent."""
        got = node(tmp_path, [LOAD, TAKE, passes(50_000)],
                   [granted(), renewed(after=3000)], then=UNREACHABLE)
        assert beats(got)[:2] == [PERIOD, 2 * PERIOD]
        end = last(got)
        assert (end["state"], end["ended"]) == ("lost", "late")
        assert end["at"] == PERIOD + TTL

    def test_the_grant_counts_from_when_it_was_asked_for(self, tmp_path):
        """The gateway granted the lease somewhere between the request
        and its answer, three seconds here."""
        got = node(tmp_path,
                   [LOAD, ("start", "acquire"), passes(3000),
                    passes(50_000)],
                   [granted(after=3000)], then=UNREACHABLE)
        assert got["results"][0] == ["acquire", "done"]
        assert beats(got)[0] == PERIOD
        end = last(got)
        assert (end["state"], end["ended"], end["at"]) == ("lost", "late", TTL)

    def test_the_grant_says_how_long_the_lease_stands(self, tmp_path):
        """A gateway can give less time than was asked for, and says so
        in `expires_in_s`."""
        got = node(tmp_path, [LOAD, TAKE, passes(20_000)],
                   [granted(expires_in_s=12.0)], then=UNREACHABLE)
        assert beats(got) == [PERIOD, 12_000]
        end = last(got)
        assert (end["state"], end["ended"], end["at"]) == (
            "lost", "late", 12_000)

    def test_and_so_does_each_renewal(self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE, passes(30_000)],
                   [granted(), renewed(expires_in_s=12.0)], then=UNREACHABLE)
        assert beats(got) == [PERIOD, 2 * PERIOD, PERIOD + 12_000]
        end = last(got)
        assert (end["state"], end["ended"], end["at"]) == (
            "lost", "late", PERIOD + 12_000)

    @pytest.mark.parametrize("answer", [None, "soon", -5, 0, True])
    def test_an_answer_that_does_not_say_is_the_time_asked_for(
            self, tmp_path, answer):
        got = node(tmp_path, [LOAD, TAKE, passes(TTL + 1000)],
                   [granted(expires_in_s=answer)], then=UNREACHABLE)
        end = last(got)
        assert (end["state"], end["ended"], end["at"]) == ("lost", "late", TTL)

    def test_the_gateways_word_that_it_is_gone_ends_it_at_once(
            self, tmp_path):
        """404 is the gateway's answer that it has no such lease, and
        nothing is tried again against that."""
        got = node(tmp_path, [LOAD, TAKE, passes(2 * PERIOD)],
                   [granted(), GONE], then=renewed())
        assert beats(got) == [PERIOD]
        end = last(got)
        assert (end["state"], end["ended"], end["status"]) == (
            "lost", "gone", 404)
        assert end["at"] == PERIOD
        assert got["held"] is False and got["token"] is None
        assert "token" not in got["kept"]
        assert got["waiting"] == []


# ------------------------------------------------ how long a renewal waits
class TestHowLongARenewalWaits:
    def test_no_longer_than_a_period(self, tmp_path):
        """A page waits 15 s for an answer unless it is told otherwise.
        The next renewal was due after 10 s, and went out beside one that
        was still waiting."""
        got = node(tmp_path, [LOAD, TAKE, passes(2 * PERIOD + 1000)],
                   [granted(), HANGS], then=renewed())
        assert got["seen"][1]["givenUpAfter"] == PERIOD
        assert beats(got) == [PERIOD]
        assert said(got) == ["held", "doubt"]
        assert last(got)["left"] == TTL - 2 * PERIOD

    def test_nor_longer_than_the_lease_has_left(self, tmp_path):
        failing = [UNREACHABLE] * 9            # at 10 s, 12 s ... 26 s
        got = node(tmp_path, [LOAD, TAKE, passes(TTL + 1000)],
                   [granted(), *failing, HANGS], then=renewed())
        assert got["seen"][-1]["at"] == 28_000
        assert got["seen"][-1]["givenUpAfter"] == 2000
        end = last(got)
        assert (end["state"], end["ended"], end["at"]) == ("lost", "late", TTL)

    def test_and_no_shorter_than_half_a_second(self, tmp_path):
        failing = [UNREACHABLE] * 10           # at 10 s, 12 s ... 28 s
        got = node(tmp_path, [LOAD, TAKE, passes(TTL + 1000)],
                   [granted(), *failing, HANGS], then=renewed())
        assert got["seen"][-1]["at"] == TTL
        assert got["seen"][-1]["givenUpAfter"] == 500
        end = last(got)
        assert (end["state"], end["ended"]) == ("lost", "late")
        assert end["at"] == TTL + 500

    def test_one_renewal_is_on_its_way_at_a_time(self, tmp_path):
        """A page that comes back into view renews at once. While a
        renewal waits for its answer, that sends nothing."""
        got = node(tmp_path,
                   [LOAD, TAKE, passes(PERIOD), ("start", "_beat"),
                    ("start", "_beat"), passes(1000)],
                   [granted(), HANGS], then=renewed())
        assert beats(got) == [PERIOD]

    def test_a_renewal_of_the_lease_before_does_not_hold_back_the_next_one(
            self, tmp_path):
        """Control is given back and taken again while a renewal of the
        first lease still waits. The new lease is renewed on its own."""
        got = node(tmp_path,
                   [LOAD, TAKE, passes(PERIOD), GIVE_BACK, TAKE,
                    ("start", "_beat"), passes(1000)],
                   [granted(), HANGS, GIVEN_BACK, granted(T2)],
                   then=renewed())
        sent = [(r["at"], r["token"]) for r in got["seen"]
                if r["path"] == BEAT]
        assert sent == [(PERIOD, T1), (PERIOD, T2)]
        assert got["held"] is True and got["token"] == T2


# ------------------------------------------------------ what the page does
class TestWhileARenewalIsTriedAgain:
    def test_control_that_is_given_back_is_given_back_to_the_gateway(
            self, tmp_path):
        """The page is still in control, so its goodbye is one. A page
        that had dropped its lease at the first failure said nothing, and
        the lease ran out under a person who had given it back."""
        got = node(tmp_path,
                   [LOAD, TAKE, passes(PERIOD), GIVE_BACK, passes(60_000)],
                   [granted(), UNREACHABLE, GIVEN_BACK], then=renewed())
        asked = got["seen"][-1]
        assert (asked["method"], asked["path"], asked["token"]) == (
            "DELETE", "/api/v1/control", T1)
        assert said(got) == ["held", "doubt", "released"]
        assert beats(got) == [PERIOD]
        assert got["held"] is False and got["waiting"] == []

    def test_a_renewal_that_fails_after_control_was_given_back_says_nothing(
            self, tmp_path):
        got = node(tmp_path,
                   [LOAD, TAKE, passes(PERIOD), GIVE_BACK, passes(60_000)],
                   [granted(), HANGS, GIVEN_BACK], then=renewed())
        assert said(got) == ["held", "released"]
        assert beats(got) == [PERIOD]
        assert got["waiting"] == []

    def test_control_taken_again_after_it_was_lost_starts_anew(
            self, tmp_path):
        got = node(tmp_path,
                   [LOAD, TAKE, passes(PERIOD), TAKE, passes(TTL + 5000)],
                   [granted(), GONE, granted(T2)], then=UNREACHABLE)
        assert said(got)[:3] == ["held", "lost", "held"]
        end = last(got)
        # From the second grant, at 10 s, and not from the first.
        assert (end["state"], end["ended"], end["at"]) == (
            "lost", "late", PERIOD + TTL)
        assert end["tries"] == 11

    def test_a_page_that_asks_for_no_word_of_it_is_told_as_ever(
            self, tmp_path):
        """`onChange` keeps its three words. A page that was built from
        the console's modules and knows nothing of this reads "held" until
        the lease is lost."""
        got = node(tmp_path, [LOAD, TAKE, passes(PERIOD + AGAIN)],
                   [granted(), UNREACHABLE], then=renewed(), hears=False)
        assert said(got) == ["held", "held"]
        assert got["held"] is True


# ------------------------------------------- a page that was loaded again
class TestAPageThatTookItsLeaseUpAgain:
    def test_it_renews_that_lease_the_same_way(self, tmp_path):
        got = node(tmp_path,
                   [LOAD, TAKE, passes(4000), LOAD, RESUME, passes(PERIOD),
                    passes(AGAIN)],
                   [granted(), renewed(), UNREACHABLE], then=renewed())
        assert got["results"][-1] == ["resume", "held"]
        assert beats(got) == [4000, 4000 + PERIOD, 4000 + PERIOD + AGAIN]
        assert said(got)[-3:] == ["held", "doubt", "held"]
        assert got["held"] is True

    def test_its_time_counts_from_the_question_it_asked(self, tmp_path):
        got = node(tmp_path,
                   [LOAD, TAKE, passes(4000), LOAD, RESUME, passes(40_000)],
                   [granted(), renewed()], then=UNREACHABLE)
        end = last(got)
        assert (end["state"], end["ended"], end["at"]) == (
            "lost", "late", 4000 + TTL)

    def test_and_not_from_the_answer_to_it(self, tmp_path):
        """The answer comes three seconds after the question."""
        got = node(tmp_path,
                   [LOAD, TAKE, passes(4000), LOAD, ("start", "resume"),
                    passes(3000), passes(50_000)],
                   [granted(), renewed(after=3000)], then=UNREACHABLE)
        assert got["results"][-1] == ["resume", "done"]
        assert beats(got)[:2] == [4000, 4000 + PERIOD]
        end = last(got)
        assert (end["state"], end["ended"], end["at"]) == (
            "lost", "late", 4000 + TTL)


# ------------------------------------------- a page that was not running
class TestAPageThatWasNotRunning:
    """A hidden tab, a locked screen or a sleeping computer: the page's
    clock moved and no timer of it fired."""

    def test_it_is_told_so_when_the_gateway_no_longer_has_the_lease(
            self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE, ("sleep", 100_000), passes(0)],
                   [granted(), GONE], then=renewed())
        end = last(got)
        assert (end["state"], end["ended"], end["slept"]) == (
            "lost", "gone", True)
        assert beats(got) == [100_000]

    def test_and_when_no_answer_comes_the_time_is_over(self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE, ("sleep", 100_000), passes(0)],
                   [granted()], then=UNREACHABLE)
        end = last(got)
        assert (end["state"], end["ended"], end["slept"]) == (
            "lost", "late", True)
        assert beats(got) == [100_000] and end["tries"] == 1
        assert end["silent"] == 100.0
        assert got["waiting"] == []

    def test_one_that_came_back_while_its_lease_still_stood_is_not(
            self, tmp_path):
        """Its renewal went out five seconds late, half of the lease's
        time was still to come, and the gateway no longer had the lease.
        That the page did not run for a while is not why."""
        got = node(tmp_path,
                   [LOAD, TAKE, passes(PERIOD - 1000), ("sleep", 6000),
                    passes(0)],
                   [granted(), GONE], then=renewed())
        assert beats(got) == [PERIOD + 5000]
        end = last(got)
        assert (end["state"], end["ended"], end["slept"]) == (
            "lost", "gone", False)

    def test_a_page_that_ran_all_along_is_not_told_that_it_slept(
            self, tmp_path):
        """The lease's time is over by then, and the last try's failure
        comes a little after it. Taken by the time since the last good
        answer alone, every lease that ran out this way read as a page
        that had slept."""
        failing = [UNREACHABLE] * 10           # at 10 s, 12 s ... 28 s
        got = node(tmp_path, [LOAD, TAKE, passes(TTL + 1000)],
                   [granted(), *failing, HANGS], then=renewed())
        end = last(got)
        assert (end["state"], end["ended"], end["at"]) == (
            "lost", "late", TTL + 500)
        assert end["slept"] is False

    def test_nor_is_one_whose_last_renewal_came_a_second_late(
            self, tmp_path):
        """A tab that is not in front runs its timers up to a second
        late. That is not a page that was not running."""
        got = node(tmp_path,
                   [LOAD, TAKE, passes(TTL - 1000), ("sleep", 2000),
                    passes(0)],
                   [granted()], then=UNREACHABLE)
        end = last(got)
        assert (end["state"], end["ended"], end["at"]) == (
            "lost", "late", TTL + 1000)
        assert end["slept"] is False

    def test_one_whose_last_renewal_came_seconds_late_is(self, tmp_path):
        got = node(tmp_path,
                   [LOAD, TAKE, passes(TTL - 1000), ("sleep", 4000),
                    passes(0)],
                   [granted()], then=UNREACHABLE)
        end = last(got)
        assert (end["state"], end["ended"], end["at"]) == (
            "lost", "late", TTL + 3000)
        assert end["slept"] is True

    def test_a_lease_that_still_stands_after_it_is_renewed(self, tmp_path):
        """A page that comes back within the lease's time is in control."""
        got = node(tmp_path, [LOAD, TAKE, ("sleep", 25_000), passes(0)],
                   [granted()], then=renewed())
        assert said(got) == ["held", "held"]
        assert got["held"] is True
