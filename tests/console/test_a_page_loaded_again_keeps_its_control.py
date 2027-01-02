"""A console page that is loaded again keeps the control it had.

A page in control holds a lease and renews it every ten seconds. The
lease is the dead-man of what the page drives: when nobody renews it, it
lapses after thirty seconds and the gateway runs its stop (fws/control.py,
`_on_lease_lapse` in fws/app.py). That is right for a page that is gone.

A page that was loaded again is not gone, and it was treated as if it
were. The token of its lease lived in the page's memory and nowhere else,
and every load made itself a new name. So the new page knew of no control,
the card read "Held by another client" with the name of the page it had
just been, Take control was refused with 423, and up to thirty seconds
later the lease of the old page lapsed and the gateway stopped the arm.
Seen on the simulator, in Chromium, on 1 Jan 2027; not on an arm.

Now a tab keeps its lease where the browser keeps things for one tab over
a reload (`sessionStorage`), and a page that finds one there asks the
gateway once whether that lease still stands, with the heartbeat it would
have sent anyway. Here, with the gateway and the tab's store made of
lists, by node: what `Lease` in api.js keeps, what it asks, and what it
takes for an answer. What is held:

- the lease is kept with the gateway it is for, and a tab has one name
  for all its loads;
- a page that goes says so in what the tab keeps, and only after that
  word is anything taken up: a copy of a tab whose page is still there,
  and a tab whose page died without a word, are strangers with a name of
  their own;
- a page loaded again asks once, with the kept token, and is in control
  when the gateway says that the lease stands, without a second request
  for control;
- an answer other than that is not control: a lease the gateway no longer
  has, a gateway that cannot be reached, an answer that is no lease;
- nothing is asked after control was given back or lost, for another
  gateway, or when what the tab kept cannot be read;
- a press on Take control while the question is open has the last word;
- a page that is given no store, or one that refuses, is as it was.

What a person sees of it is in
tests/console/browser/test_a_page_loaded_again_page.py.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from fws_console import WEB

JS = WEB / "js"

GATEWAY = "http://gateway.test"
KEY = "fws-control"
BEAT = "/api/v1/control/heartbeat?ttl_s=30"
T1 = "token-of-the-first-lease"
T2 = "token-of-the-second-lease"
#: In an answer: the name of the page that asks. A gateway answers a
#: request for control, and a heartbeat, with the name of the client whose
#: lease it is.
ITS_OWN = "$its-own"


def granted(token=T1, name=ITS_OWN):
    """What the gateway answers to a request for control."""
    return {"status": 201, "body": {
        "client_id": name, "domains": ["motion", "program", "config"],
        "acquired_at": 1000.0, "expires_at": 1030.0, "renewals": 0,
        "expires_in_s": 30.0, "token": token}}


def renewed(name=ITS_OWN, renewals=1):
    """What it answers to a heartbeat of a lease that stands."""
    return {"status": 200, "body": {
        "client_id": name, "domains": ["motion", "program", "config"],
        "acquired_at": 1000.0, "expires_at": 1040.0, "renewals": renewals,
        "expires_in_s": 30.0}}


GONE = {"status": 404,
        "body": {"detail": "no lease for that token; it may have lapsed"}}
BROKEN = {"status": 500, "body": {"detail": "Internal Server Error"}}
UNREACHABLE = {"unreachable": True}
GIVEN_BACK = {"status": 204}

HARNESS = r"""
const { Api, Lease } = await import('./api.js');
const job = JSON.parse(process.argv[2]);

// What a browser keeps for one tab: sessionStorage, here an object.
function storeOf(kind, kept) {
  if (kind === 'none') return null;
  const data = { ...(kept || {}) };
  const refuse = () => { throw new Error('The operation is insecure.'); };
  if (kind === 'refuses') {
    return { data, getItem: refuse, setItem: refuse, removeItem: refuse };
  }
  return {
    data,
    getItem: (k) => (Object.hasOwn(data, k) ? data[k] : null),
    setItem: (k, v) => { data[k] = String(v); },
    removeItem: (k) => { delete data[k]; },
  };
}
const first = storeOf(job.store || 'tab', job.kept);

// The gateway: it answers each request with the next answer of the list.
const seen = [];
const answers = [...(job.answers || [])];
const gates = {};
function gate(name) {
  if (!gates[name]) {
    let open;
    const opened = new Promise((r) => { open = r; });
    gates[name] = { opened, open };
  }
  return gates[name];
}
globalThis.fetch = async (url, init) => {
  const u = new URL(url);
  const a = answers.shift()
    || { status: 500, body: { detail: 'the test has no answer for this' } };
  seen.push({
    method: init.method, path: u.pathname + u.search, to: u.origin,
    token: init.headers['X-FWS-Control-Token'] ?? null,
    body: init.body ? JSON.parse(init.body) : null,
  });
  // Whose lease it is: the page that asks, at the moment it asks.
  const body = a.body && a.body.client_id === '$its-own'
    ? { ...a.body, client_id: pages[pages.length - 1].lease.clientId }
    : a.body;
  if (a.wait) await gate(a.wait).opened;
  if (a.unreachable) throw new TypeError('fetch failed');
  const text = a.status === 204 ? '' : JSON.stringify(body ?? null);
  return {
    status: a.status, ok: a.status >= 200 && a.status < 300,
    text: async () => text,
  };
};

// Each load of the console is a page of its own: a new Api and a new
// Lease, with nothing of the page before it but what its tab keeps.
const pages = [];
function comes(options, store) {
  const api = new Api(job.base || 'http://gateway.test');
  const given = { ...(options || {}) };
  if (store) given.keep = store;
  const lease = new Lease(api, given);
  const told = [];
  lease.onChange = (state, info) => told.push(
    [state, info && info.client_id ? info.client_id
      : info && info.status !== undefined ? info.status : null]);
  pages.push({ api, lease, told, store });
}
// The page is loaded again: the page before it goes, which a browser lets
// a page say (pagehide), and the next one comes in the same tab.
function load(options) {
  const before = pages[pages.length - 1];
  if (before && before.lease.leaving) before.lease.leaving();
  comes(options, before ? before.store : first);
}
// The page of the tab died without a word, and the tab is loaded again.
function reopen(options) {
  comes(options, pages[pages.length - 1].store);
}
// The tab is duplicated: the copy gets a copy of what the first tab keeps
// as it is at that moment, and the first page stays.
function copy(options) {
  const from = pages[pages.length - 1].store;
  comes(options, from ? storeOf(job.store || 'tab', from.data) : null);
}

const results = [];
const started = [];
async function does(step) {
  const [verb, arg] = step;
  const page = pages[pages.length - 1];
  if (verb === 'load') return load(arg);
  if (verb === 'reopen') return reopen(arg);
  if (verb === 'copy') return copy(arg);
  if (verb === 'leaving' || verb === 'back') return page.lease[verb]();
  if (verb === 'open') return gate(arg).open();
  if (verb === 'sleep') return new Promise((r) => setTimeout(r, arg));
  if (verb === 'settle') return Promise.all(started.splice(0));
  if (verb === 'start') {
    const lease = page.lease;
    const run = lease[arg]().then(
      (v) => results.push([arg, v === undefined ? null : v]),
      (e) => results.push([arg, { thrown: e.status ?? null }]));
    started.push(run);
    // Let it get as far as its request.
    return new Promise((r) => setTimeout(r, 5));
  }
  try {
    const v = await page.lease[verb === 'beat' ? '_beat' : verb]();
    results.push([verb, v === undefined ? null
      : (v && v.token ? { token: v.token } : v)]);
  } catch (e) {
    results.push([verb, { thrown: e.status ?? null }]);
  }
}

let failed = null;
try {
  for (const step of job.steps) await does(step);
} catch (e) {
  failed = String(e && e.stack ? e.stack : e);
}
for (const p of pages) clearInterval(p.lease.timer);
console.log(JSON.stringify({
  failed, results, seen,
  kept: pages.length && pages[pages.length - 1].store
    ? pages[pages.length - 1].store.data : null,
  pages: pages.map((p) => ({
    kept: p.store ? p.store.data : null,
    name: p.lease.clientId, held: p.lease.held, token: p.api.token,
    told: p.told, renewing: Boolean(p.lease.timer && p.lease.held),
    confirmedAt: p.lease.lastOk,
  })),
}));
"""


def node(tmp_path, steps, answers=(), store="tab", kept=None,
         base=GATEWAY):
    exe = shutil.which("node")
    if not exe:
        pytest.skip("node is not installed")
    for name in ("api.js", "words.js"):
        shutil.copy(JS / name, tmp_path / name)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.mjs").write_text(HARNESS)
    job = {"steps": [list(s) for s in steps], "answers": list(answers),
           "store": store, "kept": kept, "base": base}
    done = subprocess.run([exe, "run.mjs", json.dumps(job)], cwd=tmp_path,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)
    assert got["failed"] is None, got["failed"]
    return got


def what_is_kept(got, page=None):
    """What the tab keeps of its lease, read as the page reads it: the
    tab of the last page, or of page number `page`."""
    kept = got["kept"] if page is None else got["pages"][page]["kept"]
    raw = (kept or {}).get(KEY)
    return None if raw is None else json.loads(raw)


#: Not in a record: the field is taken out.
NOT_THERE = object()


def a_record(**changed):
    """What a tab keeps when a page in control has gone, as a text, with
    `changed` put in its place."""
    record = {"clientId": "console-abc123", "root": GATEWAY, "token": T1,
              "left": True}
    for field, value in changed.items():
        if value is NOT_THERE:
            del record[field]
        else:
            record[field] = value
    return json.dumps(record)


def a_kept_lease(**changed):
    """The store of a tab whose page had control and has gone."""
    return {KEY: a_record(**changed)}


LOAD = ("load",)
REOPEN = ("reopen",)
COPY = ("copy",)
GOES = ("leaving",)
COMES_BACK = ("back",)
TAKE = ("acquire",)
RESUME = ("resume",)
GIVE_BACK = ("release",)


# ------------------------------------------------------------ what is kept
class TestATabKeepsItsLease:
    def test_taking_control_keeps_the_token_in_the_tab(self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE], [granted()])
        page = got["pages"][0]
        assert page["held"] is True and page["token"] == T1
        assert what_is_kept(got) == {"clientId": page["name"],
                                     "root": GATEWAY, "token": T1}

    def test_it_asks_for_control_under_the_name_it_keeps(self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE], [granted()])
        asked = got["seen"][0]
        assert (asked["method"], asked["path"]) == ("POST", "/api/v1/control")
        assert asked["body"]["client_id"] == got["pages"][0]["name"]
        assert what_is_kept(got)["clientId"] == asked["body"]["client_id"]

    def test_a_tab_has_one_name_for_all_its_loads(self, tmp_path):
        """The gateway lets a client that asks again take the place of
        its own lease (fws/control.py). A page that made itself a new name
        at every load was no such client: it was refused by the lease of
        the page it had just been."""
        got = node(tmp_path, [LOAD, LOAD, LOAD])
        names = [p["name"] for p in got["pages"]]
        assert names[0].startswith("console-") and len(set(names)) == 1
        assert got["seen"] == []

    def test_the_name_is_kept_before_control_is_ever_taken(self, tmp_path):
        got = node(tmp_path, [LOAD])
        assert what_is_kept(got) == {"clientId": got["pages"][0]["name"],
                                     "root": GATEWAY}

    def test_giving_control_back_forgets_the_token_and_keeps_the_name(
            self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE, GIVE_BACK],
                   [granted(), GIVEN_BACK])
        assert what_is_kept(got) == {"clientId": got["pages"][0]["name"],
                                     "root": GATEWAY}

    def test_losing_control_forgets_the_token(self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE, ("beat",)], [granted(), GONE])
        page = got["pages"][0]
        assert page["held"] is False and page["told"][-1] == ["lost", 404]
        assert "token" not in what_is_kept(got)

    def test_a_name_the_page_was_given_is_the_name(self, tmp_path):
        got = node(tmp_path, [("load", {"clientId": "cell-screen"}), TAKE],
                   [granted(name="cell-screen")])
        assert got["pages"][0]["name"] == "cell-screen"
        assert got["seen"][0]["body"]["client_id"] == "cell-screen"
        assert what_is_kept(got)["clientId"] == "cell-screen"


# --------------------------------------------------- a page loaded again
class TestAPageLoadedAgain:
    STEPS = (LOAD, TAKE, LOAD, RESUME)

    def test_it_asks_once_with_the_kept_token(self, tmp_path):
        got = node(tmp_path, self.STEPS, [granted(), renewed()])
        assert [(r["method"], r["path"], r["token"]) for r in got["seen"]] == [
            ("POST", "/api/v1/control", None),
            ("POST", BEAT, T1)]

    def test_it_is_in_control_when_the_gateway_says_the_lease_stands(
            self, tmp_path):
        got = node(tmp_path, self.STEPS, [granted(), renewed()])
        before, after = got["pages"]
        assert got["results"][-1] == ["resume", "held"]
        assert after["held"] is True and after["token"] == T1
        assert after["name"] == before["name"]
        assert after["told"] == [["held", after["name"]]]
        # From when the page counts how long it has gone without the
        # gateway's yes: it says "this page was not running" by that.
        assert after["confirmedAt"] > 0

    def test_it_asks_for_no_second_lease(self, tmp_path):
        """A second request for control would be a new lease under a new
        token, and the gateway's record would show control taken twice."""
        got = node(tmp_path, self.STEPS, [granted(), renewed()])
        asked = [r for r in got["seen"] if r["path"] == "/api/v1/control"]
        assert len(asked) == 1

    def test_it_goes_on_renewing(self, tmp_path):
        """With a lease of 0.06 s a page renews every 0.02 s."""
        quick = ("load", {"ttl": 0.06})
        got = node(tmp_path, [quick, TAKE, quick, RESUME, ("sleep", 110)],
                   [granted()] + [renewed()] * 40)
        beats = [r for r in got["seen"] if "/heartbeat" in r["path"]]
        assert got["pages"][1]["renewing"] is True
        assert len(beats) >= 3 and {r["token"] for r in beats} == {T1}

    def test_what_is_kept_stays_as_it_was(self, tmp_path):
        got = node(tmp_path, self.STEPS, [granted(), renewed()])
        assert what_is_kept(got) == {"clientId": got["pages"][0]["name"],
                                     "root": GATEWAY, "token": T1}

    def test_the_page_after_that_one_is_in_control_as_well(self, tmp_path):
        got = node(tmp_path, [*self.STEPS, LOAD, RESUME],
                   [granted(), renewed(), renewed(renewals=2)])
        assert [r[1] for r in got["results"] if r[0] == "resume"] == [
            "held", "held"]
        assert got["pages"][2]["held"] is True


# ----------------------------------------------- the word that a page goes
class TestOnlyAfterThePageSaidThatItGoes:
    """What a tab keeps is not only read by the page that comes next in
    it. A browser gives a tab that is duplicated a copy of it, with the
    token of a page that is still there, and it stays when a page dies
    without a word. Seen on the simulator, in Chromium, before a page
    said that it goes: a copy of a tab in control was in control as well,
    under the same name and with the same lease, and when one of the two
    gave control back the other read "Control LOST" over an arm that
    nothing had stopped.

    So a page that goes says so in what its tab keeps, and only after
    that word does the next page take anything up. Without it the page is
    a stranger: a name of its own, and nothing to ask."""

    def test_a_page_that_goes_says_so_in_what_the_tab_keeps(self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE, GOES], [granted()])
        assert what_is_kept(got) == {
            "clientId": got["pages"][0]["name"], "root": GATEWAY,
            "token": T1, "left": True}

    def test_a_page_that_is_not_in_control_says_so_as_well(self, tmp_path):
        """Its name is all there is to keep: see the page whose question
        got no answer."""
        got = node(tmp_path, [LOAD, GOES])
        assert what_is_kept(got) == {
            "clientId": got["pages"][0]["name"], "root": GATEWAY,
            "left": True}

    def test_the_page_that_comes_next_takes_the_word_off(self, tmp_path):
        """It is there now, so a copy of this tab is a copy of a page
        that has not gone."""
        got = node(tmp_path, [LOAD, TAKE, LOAD], [granted()])
        assert what_is_kept(got) == {
            "clientId": got["pages"][0]["name"], "root": GATEWAY,
            "token": T1}

    def test_a_page_that_comes_back_as_it_was_takes_its_word_back(
            self, tmp_path):
        """A browser can keep a page whole while its tab shows another,
        and bring it back as it was (pageshow, persisted)."""
        got = node(tmp_path, [LOAD, TAKE, GOES, COMES_BACK], [granted()])
        page = got["pages"][0]
        assert what_is_kept(got) == {"clientId": page["name"],
                                     "root": GATEWAY, "token": T1}
        assert page["held"] is True and page["token"] == T1

    def test_a_copy_of_a_tab_in_control_is_a_stranger(self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE, COPY, RESUME],
                   [granted(), renewed()])
        first, copy = got["pages"]
        assert got["results"][-1] == ["resume", "none"]
        assert [r["path"] for r in got["seen"]] == ["/api/v1/control"]
        assert copy["name"].startswith("console-")
        assert copy["name"] != first["name"]
        assert copy["held"] is False and copy["token"] is None
        assert what_is_kept(got, 1) == {"clientId": copy["name"],
                                        "root": GATEWAY}

    def test_a_copy_asks_for_control_under_its_own_name(self, tmp_path):
        """Under the name of the page it was copied from, the gateway
        would put its lease in the place of that page's lease."""
        refused = {"status": 423, "body": {"detail": {
            "message": "'motion' is already held",
            "holder": {"client_id": "the-first-page"}}}}
        got = node(tmp_path, [LOAD, TAKE, COPY, TAKE], [granted(), refused])
        first, copy = got["pages"]
        asked = got["seen"][1]
        assert asked["body"]["client_id"] == copy["name"] != first["name"]
        assert asked["token"] is None
        assert copy["held"] is False

    def test_a_copy_of_a_page_that_was_loaded_again_is_a_stranger(
            self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE, LOAD, RESUME, COPY, RESUME],
                   [granted(), renewed(), renewed()])
        assert [r[1] for r in got["results"] if r[0] == "resume"] == [
            "held", "none"]
        assert len(got["seen"]) == 2
        assert got["pages"][2]["name"] != got["pages"][1]["name"]
        assert got["pages"][2]["held"] is False

    def test_a_tab_whose_page_went_without_a_word_is_a_stranger(
            self, tmp_path):
        """A page that crashed said nothing. Its lease runs out, and the
        gateway stops what it drove, as it did before anything was kept."""
        got = node(tmp_path, [LOAD, TAKE, REOPEN, RESUME],
                   [granted(), renewed()])
        before, after = got["pages"]
        assert got["results"][-1] == ["resume", "none"]
        assert len(got["seen"]) == 1
        assert after["name"] != before["name"] and after["held"] is False
        assert what_is_kept(got) == {"clientId": after["name"],
                                     "root": GATEWAY}

    def test_a_page_that_goes_while_its_question_is_open_keeps_the_token(
            self, tmp_path):
        """The page after it asks again. Forgetting the token there would
        let a lease run out that two quick reloads had not ended."""
        got = node(
            tmp_path,
            [LOAD, ("start", "resume"), LOAD, RESUME, ("open", "late"),
             ("settle",)],
            [{**UNREACHABLE, "wait": "late"}, renewed()],
            kept=a_kept_lease())
        after = got["pages"][1]
        assert ["resume", "held"] in got["results"]
        assert [(r["path"], r["token"]) for r in got["seen"]] == [
            (BEAT, T1), (BEAT, T1)]
        assert after["held"] is True and after["name"] == "console-abc123"

    @pytest.mark.parametrize("store", ["none", "refuses"])
    def test_a_page_with_nothing_to_keep_it_in_goes_and_comes_back(
            self, tmp_path, store):
        got = node(tmp_path, [LOAD, TAKE, GOES, COMES_BACK, ("beat",)],
                   [granted(), renewed()], store=store)
        page = got["pages"][0]
        assert page["held"] is True and page["token"] == T1


# ------------------------------------------------ control that did not last
class TestControlThatDidNotLast:
    """Only the gateway's word that the lease stands is control. Anything
    else leaves the page as one that never took control, with the token
    forgotten: a page that took a failure for control would show "In
    control" over an arm that nobody's page renews a lease for."""

    @pytest.mark.parametrize("answer, says", [
        (GONE, "lapsed"),
        (UNREACHABLE, "unknown"),
        (BROKEN, "unknown"),
        ({"status": 401, "body": {"detail": "an API key is required"}},
         "unknown"),
        ({"status": 200, "body": {"detail": "<html>Sign in</html>"}},
         "unknown"),
        ({"status": 200, "body": None}, "unknown"),
        (renewed(name="another-client"), "unknown"),
    ], ids=["the gateway no longer has the lease",
            "the gateway cannot be reached", "the gateway fails",
            "the gateway wants a key", "an answer that is no lease",
            "an empty answer", "the lease of another client"])
    def test_it_is_not_in_control(self, tmp_path, answer, says):
        got = node(tmp_path, [LOAD, RESUME], [answer], kept=a_kept_lease())
        page = got["pages"][0]
        assert got["results"] == [["resume", says]]
        assert page["held"] is False and page["token"] is None
        assert page["renewing"] is False
        assert "token" not in what_is_kept(got)

    @pytest.mark.parametrize("answer", [GONE, UNREACHABLE, BROKEN],
                             ids=["gone", "unreachable", "fails"])
    def test_the_page_is_not_told_that_control_was_lost(
            self, tmp_path, answer):
        """"Control LOST" is for control that this page had. The page says
        what it found in words of its own (main.js)."""
        got = node(tmp_path, [LOAD, RESUME], [answer], kept=a_kept_lease())
        assert got["pages"][0]["told"] == []

    def test_it_keeps_its_name_so_that_it_can_take_its_own_place(
            self, tmp_path):
        """Where the old lease still stands and only the question failed,
        Take control is then the same client asking again, which the
        gateway lets take the place of its own lease, with no stop."""
        got = node(tmp_path, [LOAD, RESUME, TAKE],
                   [UNREACHABLE, granted(T2)], kept=a_kept_lease())
        page = got["pages"][0]
        assert page["name"] == "console-abc123"
        assert got["seen"][1]["body"]["client_id"] == "console-abc123"
        assert page["held"] is True and page["token"] == T2
        assert what_is_kept(got)["token"] == T2

    def test_the_next_load_asks_nothing(self, tmp_path):
        got = node(tmp_path, [LOAD, RESUME, LOAD, RESUME], [GONE],
                   kept=a_kept_lease())
        assert [r[1] for r in got["results"]] == ["lapsed", "none"]
        assert len(got["seen"]) == 1

    @pytest.mark.parametrize("answer, says", [
        (GONE, "lapsed"), (UNREACHABLE, "unknown"), (renewed(), "held")],
        ids=["gone", "unreachable", "stands"])
    def test_a_page_asks_once_however_often_it_is_told_to(
            self, tmp_path, answer, says):
        got = node(tmp_path, [LOAD, RESUME, RESUME, RESUME],
                   [answer, renewed(), renewed()], kept=a_kept_lease())
        assert [r[1] for r in got["results"]] == [says, "none", "none"]
        assert len(got["seen"]) == 1


# ------------------------------------------------------- nothing to ask
class TestNothingIsAsked:
    def test_when_the_tab_kept_nothing(self, tmp_path):
        got = node(tmp_path, [LOAD, RESUME])
        assert got["results"] == [["resume", "none"]]
        assert got["seen"] == [] and got["pages"][0]["held"] is False

    def test_after_control_was_given_back(self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE, GIVE_BACK, LOAD, RESUME],
                   [granted(), GIVEN_BACK])
        assert got["results"][-1] == ["resume", "none"]
        assert [r["path"] for r in got["seen"]] == ["/api/v1/control"] * 2

    def test_after_control_was_lost(self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE, ("beat",), LOAD, RESUME],
                   [granted(), GONE])
        assert got["results"][-1] == ["resume", "none"]
        assert len(got["seen"]) == 2

    def test_of_another_gateway(self, tmp_path):
        """A console can be pointed at a gateway that did not serve it. A
        token is for the gateway that gave it and goes to no other."""
        got = node(tmp_path, [LOAD, RESUME], [renewed()],
                   kept=a_kept_lease(root="http://another-gateway.test"))
        page = got["pages"][0]
        assert got["results"] == [["resume", "none"]] and got["seen"] == []
        assert page["held"] is False and page["name"] != "console-abc123"
        assert what_is_kept(got) == {"clientId": page["name"],
                                     "root": GATEWAY}

    def test_under_another_name_than_the_kept_one(self, tmp_path):
        got = node(tmp_path, [("load", {"clientId": "cell-screen"}), RESUME],
                   [renewed()], kept=a_kept_lease())
        assert got["results"] == [["resume", "none"]] and got["seen"] == []
        assert "token" not in what_is_kept(got)

    @pytest.mark.parametrize("kept", [
        "", "not json", "null", "7", "[]", '"a text"', "{}",
        a_record(token=7),
        a_record(token=""),
        a_record(clientId=7),
        a_record(clientId=""),
        a_record(root=NOT_THERE),
        a_record(clientId="x" * 121),
        a_record(token="t" * 513),
        a_record(clientId="a\nname"),
        a_record(left=NOT_THERE),
        a_record(left=False),
        a_record(left="true"),
        a_record(left=1),
    ], ids=["empty", "no json", "null", "a number", "a list", "a text",
            "an empty object", "a token that is a number",
            "an empty token", "a name that is a number", "an empty name",
            "no gateway", "a name longer than the gateway takes",
            "a token longer than any the gateway gives",
            "a name with a line feed", "no word that the page went",
            "a page that did not go", "a word that is a text",
            "a word that is a number"])
    def test_when_what_the_tab_kept_cannot_be_used(self, tmp_path, kept):
        """Anything on the page's own origin can write there. What is
        kept is read as what it must be, and is otherwise nothing."""
        got = node(tmp_path, [LOAD, RESUME, TAKE], [granted(T2)],
                   kept={KEY: kept})
        page = got["pages"][0]
        assert got["results"][0] == ["resume", "none"]
        assert [r["path"] for r in got["seen"]] == ["/api/v1/control"]
        assert page["name"].startswith("console-")
        assert page["name"] != "console-abc123"
        assert page["held"] is True and page["token"] == T2


# ------------------------------------ a press while the question is open
class TestTakeControlWhileTheQuestionIsOpen:
    """A person can press Take control before the question is answered.
    The gateway then puts the new lease in the place of the old one, and
    the late answer to the question, whatever it says, is about a lease
    that is no more."""

    @pytest.mark.parametrize("late", [GONE, renewed(), UNREACHABLE],
                             ids=["gone", "stands", "unreachable"])
    def test_the_press_has_the_last_word(self, tmp_path, late):
        got = node(
            tmp_path,
            [LOAD, ("start", "resume"), TAKE, ("open", "late"),
             ("settle",)],
            [{**late, "wait": "late"}, granted(T2)], kept=a_kept_lease())
        page = got["pages"][0]
        assert page["held"] is True and page["token"] == T2
        assert what_is_kept(got)["token"] == T2
        assert dict((r[0], r[1]) for r in got["results"])["resume"] == (
            "overtaken")
        assert page["told"] == [["held", "console-abc123"]]

    def test_a_press_that_is_refused_leaves_the_page_with_no_token(
            self, tmp_path):
        """The token of the open question is not the page's own: a page
        that asked for control and was refused holds nothing."""
        refused = {"status": 423, "body": {"detail": {
            "message": "'motion' is already held",
            "holder": {"client_id": "another-client"}}}}
        got = node(
            tmp_path,
            [LOAD, ("start", "resume"), TAKE, ("open", "late"),
             ("settle",)],
            [{**GONE, "wait": "late"}, refused], kept=a_kept_lease())
        page = got["pages"][0]
        assert ["acquire", {"thrown": 423}] in got["results"]
        assert page["held"] is False and page["token"] is None
        assert got["seen"][1]["token"] is None

    def test_the_question_is_asked_with_the_kept_token(self, tmp_path):
        got = node(
            tmp_path,
            [LOAD, ("start", "resume"), TAKE, ("open", "late"),
             ("settle",)],
            [{**GONE, "wait": "late"}, granted(T2)], kept=a_kept_lease())
        assert (got["seen"][0]["path"], got["seen"][0]["token"]) == (
            BEAT, T1)


# ----------------------------------------------- a tab that keeps nothing
class TestAPageWithNoStore:
    def test_it_takes_and_gives_back_control_as_before(self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE, GIVE_BACK, RESUME],
                   [granted(), GIVEN_BACK], store="none")
        page = got["pages"][0]
        assert [r[0] for r in got["results"]] == ["acquire", "release",
                                                  "resume"]
        assert got["results"][-1] == ["resume", "none"]
        assert page["held"] is False and got["kept"] is None

    def test_every_load_has_a_name_of_its_own(self, tmp_path):
        got = node(tmp_path, [LOAD, LOAD], store="none")
        first, second = (p["name"] for p in got["pages"])
        assert first.startswith("console-") and first != second


class TestAStoreThatRefuses:
    """A browser can refuse a page its storage. Control is then as it
    was before: taken, renewed and given back, and not kept."""

    def test_control_is_taken_and_given_back(self, tmp_path):
        got = node(tmp_path, [LOAD, TAKE, ("beat",), GIVE_BACK],
                   [granted(), renewed(), GIVEN_BACK], store="refuses")
        page = got["pages"][0]
        assert [r[1] for r in got["results"]] == [{"token": T1}, None, None]
        assert page["told"][:2] == [["held", page["name"]]] * 2
        assert page["told"][-1] == ["released", None]

    def test_nothing_is_asked_at_a_load(self, tmp_path):
        got = node(tmp_path, [LOAD, RESUME], store="refuses")
        assert got["results"] == [["resume", "none"]] and got["seen"] == []
