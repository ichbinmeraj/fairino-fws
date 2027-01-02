"""A console page that is loaded again while it is in control, in a browser.

A page in control holds a lease and renews it every ten seconds. When
nobody renews it, it lapses after thirty seconds and the gateway runs its
stop: the lease is the dead-man of what the page drives. A page that was
loaded again knew nothing of the lease it had held. Its card read "Held by
another client" with the name the page had just had, and up to thirty
seconds later that lease ran out and the gateway stopped the arm. Seen on
the simulator, in Chromium, on 1 Jan 2027; not on an arm.

The tab keeps the lease now, and the page that comes next asks the gateway
once whether it still stands (tests/console/
test_a_page_loaded_again_keeps_its_control.py has what is kept, asked and
taken for an answer, by node). Here: what a person at the console sees of
it, and what the gateway has on record, with the gateway started as a
person who installed the package starts it. What is held:

- a page that is loaded again while it is in control is in control, with
  no press, under the same name and with the same lease, which the gateway
  has on record as taken once;
- it renews that lease from then on, and what needs its token works;
- a page that gave control back, or never had it, asks nothing and takes
  none;
- where the gateway no longer has the lease, the page says so, takes no
  control by itself, and Take control works;
- where the question got no answer, the page says what follows from
  that, and Take control then puts a new lease in the place of the old
  one, with no stop;
- the lease is kept for the tab, and a second tab of the same browser is
  not in control;
- neither is a copy of the tab, which a browser gives a copy of what the
  first tab keeps: only the page that comes after one that went takes
  anything up;
- what the page says stays inside the window.

Not here: the thirty seconds it takes a lease to run out. That a lease
nobody renews lapses, and what the gateway does then, is in
tests/test_control_lock.py and tests/test_lease_required.py, and nothing
of it has changed.

Needs Playwright with Chromium, like test_boot.py.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import pytest

REQUIRED = bool(os.environ.get("FWS_BROWSER_REQUIRED"))

try:
    import playwright.sync_api as pw
except ImportError:
    if REQUIRED:
        raise
    pytest.skip("Playwright is not installed", allow_module_level=True)

SIMULATOR = [sys.executable, "-m", "fws_console.cli", "--simulator"]
API = "/api/v1"
KEY = "fws-control"
BEAT = f"{API}/control/heartbeat"

KEPT_IT = "still in control: this page was loaded again and kept it"
GONE = ("This page was in control before it was loaded again, and the "
        "gateway no longer has that control: it ran out or was ended, or "
        "the gateway was restarted. Where it ran out, the gateway has "
        "stopped the arm. Take control again to continue.")
NOT_ASKED = ("This page was in control before it was loaded again, and the "
             "gateway did not say whether it still is. If that control "
             "still stands, it runs out within 30 s and the gateway then "
             "stops the arm. Take control again to keep it.")

# A desktop, a small laptop and a phone.
SIZES = [(1440, 900), (1280, 720), (390, 844)]


def named(size):
    return f"{size[0]}x{size[1]}"


def _api(url, method, path, body=None, token=None):
    req = urllib.request.Request(
        f"{url}{API}{path}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 **({"X-FWS-Control-Token": token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, json.loads(raw) if raw else None


def holder(url):
    """The lease that holds motion, as the gateway gives it, or None."""
    status, got = _api(url, "GET", "/control")
    assert status == 200, got
    return got["holders"].get("motion")


def on_record(url, action, actor=None):
    """The gateway's record of `action`, oldest first."""
    status, got = _api(url, "GET", f"/events?limit=1000&action={action}")
    assert status == 200, got
    rows = [e for e in got["events"] if e["action"] == action
            and (actor is None or e["actor"] == actor)]
    return rows[::-1]


def kept(page):
    """What the tab keeps of its lease."""
    raw = page.evaluate(f"() => sessionStorage.getItem('{KEY}')")
    return None if raw is None else json.loads(raw)


def title(page):
    return page.text_content("#lease-title")


def wait_title(page, text, timeout=10000):
    page.wait_for_function(
        "t => document.getElementById('lease-title').textContent === t",
        arg=text, timeout=timeout)


def wait_live(page):
    """Until the page shows its stream as live. A page that another page
    opened has no document of the console yet when it is first seen."""
    page.wait_for_function(
        "() => { const e = document.getElementById('sc-stream-text');"
        " return Boolean(e) && e.textContent === 'live'; }",
        timeout=15000)


def take_control(page):
    assert page.text_content("#btn-lease").strip() == "Take control"
    page.click("#btn-lease")
    wait_title(page, "In control")


def load_again(page):
    page.reload()
    wait_live(page)


def log_lines(page):
    return page.eval_on_selector_all(
        "#log > div > span", "els => els.map((e) => e.textContent)")


def toasts(page):
    return page.eval_on_selector_all(
        "#toasts > .toast", "els => els.map((e) => e.textContent)")


@pytest.fixture(scope="module")
def gateway(tmp_path_factory, start_gateway):
    with start_gateway(SIMULATOR, tmp_path_factory.mktemp("reload")) as url:
        yield url


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch(
                executable_path=os.environ.get("FWS_CHROMIUM") or None)
        except pw.Error as e:
            if REQUIRED:
                raise
            pytest.skip(f"no Chromium to launch: {e}")
        yield b
        b.close()


@pytest.fixture
def tab(browser, gateway):
    """Open the console in a tab of its own, as a person does. Every tab is
    closed after the test, and nobody is left in control."""
    pages = []

    def watched(page):
        pages.append(page)
        page.script_errors = []
        page.on("pageerror", lambda e: page.script_errors.append(str(e)))
        page.asked = []
        return page

    def asks_for_control(request):
        path = urlsplit(request.url).path
        return path.startswith(f"{API}/control") and request.method != "GET"

    def open_in(size=(1440, 900), context=None, copy_of=None):
        if copy_of is not None:
            return copy(copy_of)
        page = watched(context.new_page() if context else browser.new_page(
            viewport={"width": size[0], "height": size[1]}))

        def note(request):
            if asks_for_control(request):
                page.asked.append((request.method,
                                   urlsplit(request.url).path))

        page.on("request", note)
        page.goto(f"{gateway}/console/#operate")
        wait_live(page)
        return page

    def copy(first):
        """A page that `first` opens itself. Chromium gives it a copy of
        what the first tab keeps, as it gives a tab that is duplicated.
        Its requests are noted from before it exists."""
        first.evaluate("() => sessionStorage.setItem('copied', 'yes')")
        seen = []
        first.context.on("request", lambda request: seen.append(request))
        with first.context.expect_page() as opened:
            first.evaluate("() => { window.open(location.href); }")
        page = watched(opened.value)
        wait_live(page)
        assert page.evaluate(
            "() => sessionStorage.getItem('copied')") == "yes", (
            "this browser gave the page no copy of what the first tab "
            "keeps, so nothing here is a copy of a tab")

        def asked():
            return [(r.method, urlsplit(r.url).path) for r in seen
                    if asks_for_control(r) and r.frame.page is page]

        page.asked_since_it_was_opened = asked
        return page

    yield open_in
    errors = []
    for page in pages:
        if not page.is_closed():
            record = kept(page) if page.url.startswith(gateway) else None
            if record and record.get("token"):
                _api(gateway, "DELETE", "/control", token=record["token"])
            errors += page.script_errors
            page.close()
    left = holder(gateway)
    if left:
        # A test that failed in control: its lease would refuse every test
        # after it. An administrator's break runs the stop, on a simulator.
        for domain in ("motion", "program", "config"):
            _api(gateway, "DELETE", f"/control/{domain}")
    assert errors == []
    assert left is None, left


# ------------------------------------------------------ loaded again
class TestAPageInControlIsLoadedAgain:
    def test_it_is_in_control_with_no_press(self, tab, gateway):
        page = tab()
        take_control(page)
        load_again(page)
        wait_title(page, "In control")
        assert page.text_content("#btn-lease").strip() == "Release"

    def test_it_is_the_same_lease_under_the_same_name(self, tab, gateway):
        page = tab()
        take_control(page)
        before = holder(gateway)
        load_again(page)
        wait_title(page, "In control")
        after = holder(gateway)
        assert after["client_id"] == before["client_id"]
        assert after["acquired_at"] == before["acquired_at"]
        assert after["renewals"] > before["renewals"]

    def test_the_gateway_has_control_on_record_as_taken_once(
            self, tab, gateway):
        page = tab()
        take_control(page)
        name = holder(gateway)["client_id"]
        load_again(page)
        wait_title(page, "In control")
        load_again(page)
        wait_title(page, "In control")
        assert len(on_record(gateway, "control.acquire", name)) == 1
        assert on_record(gateway, "watchdog.stop", name) == []
        # Since each load: one heartbeat, and no request for control.
        assert page.asked == [("POST", f"{API}/control"), ("POST", BEAT),
                              ("POST", BEAT)]

    def test_it_says_so_in_its_log_and_nowhere_else(self, tab, gateway):
        page = tab()
        take_control(page)
        load_again(page)
        wait_title(page, "In control")
        assert KEPT_IT in log_lines(page)
        assert toasts(page) == []

    def test_it_goes_on_renewing(self, tab, gateway):
        """A page renews every ten seconds. The question at the load is
        one renewal, and the next one comes from the page's own clock."""
        page = tab()
        take_control(page)
        load_again(page)
        wait_title(page, "In control")
        asked_at_load = holder(gateway)["renewals"]
        deadline = time.monotonic() + 15
        while holder(gateway)["renewals"] <= asked_at_load:
            assert time.monotonic() < deadline, holder(gateway)
            time.sleep(0.25)
        assert title(page) == "In control"

    def test_what_needs_its_token_works(self, tab, gateway):
        """Giving control back needs the token of the lease."""
        page = tab()
        take_control(page)
        name = holder(gateway)["client_id"]
        load_again(page)
        wait_title(page, "In control")
        page.click("#btn-lease")
        wait_title(page, "Observing")
        assert holder(gateway) is None
        assert len(on_record(gateway, "control.release", name)) == 1
        assert "token" not in kept(page)

    def test_the_tab_keeps_the_lease_with_the_gateway_it_is_for(
            self, tab, gateway):
        page = tab()
        take_control(page)
        record = kept(page)
        assert record["clientId"] == holder(gateway)["client_id"]
        assert record["root"] == gateway
        status, lease = _api(gateway, "POST", "/control/heartbeat",
                             token=record["token"])
        assert status == 200 and lease["client_id"] == record["clientId"]

    def test_the_word_that_the_page_went_is_gone_with_the_next_page(
            self, tab, gateway):
        """The page that went said so in what the tab keeps, or the next
        one would not be in control. That one is there now: a copy of
        this tab must not find the word of a page that has gone."""
        page = tab()
        take_control(page)
        before = kept(page)
        load_again(page)
        wait_title(page, "In control")
        assert kept(page) == before
        assert set(before) == {"clientId", "root", "token"}


# ------------------------------------------------- nothing to take up
class TestAPageThatIsNotInControl:
    def test_one_that_gave_control_back_takes_none(self, tab, gateway):
        page = tab()
        take_control(page)
        page.click("#btn-lease")
        wait_title(page, "Observing")
        page.asked.clear()
        load_again(page)
        page.wait_for_timeout(1500)
        assert title(page) == "Observing"
        assert page.asked == [] and holder(gateway) is None
        assert toasts(page) == [] and KEPT_IT not in log_lines(page)

    def test_one_that_never_had_control_asks_nothing(self, tab, gateway):
        page = tab()
        name = kept(page)["clientId"]
        load_again(page)
        page.wait_for_timeout(1500)
        assert title(page) == "Observing" and page.asked == []
        assert kept(page) == {"clientId": name, "root": gateway}
        assert on_record(gateway, "control.acquire", name) == []


# ------------------------------------------- control that did not last
class TestTheGatewayNoLongerHasTheLease:
    """The lease is ended here with its own token, which stops nothing. A
    lease that ran out is answered the same way: the gateway knows no
    lease for that token."""

    def gone(self, tab, gateway, size=(1440, 900)):
        page = tab(size)
        take_control(page)
        record = kept(page)
        page.goto("about:blank")
        status, _ = _api(gateway, "DELETE", "/control",
                         token=record["token"])
        assert status == 204
        page.asked.clear()
        page.go_back()
        wait_live(page)
        page.wait_for_function(
            "document.querySelectorAll('#toasts > .toast').length > 0",
            timeout=10000)
        return page, record

    def test_the_page_says_so_and_is_not_in_control(self, tab, gateway):
        page, _ = self.gone(tab, gateway)
        assert toasts(page) == [GONE]
        assert GONE in log_lines(page)
        assert title(page) == "Observing"
        assert page.text_content("#btn-lease").strip() == "Take control"

    def test_it_takes_no_control_by_itself(self, tab, gateway):
        page, record = self.gone(tab, gateway)
        page.wait_for_timeout(1500)
        assert page.asked == [("POST", BEAT)]
        assert holder(gateway) is None
        assert len(on_record(gateway, "control.acquire",
                             record["clientId"])) == 1
        assert "token" not in kept(page)

    def test_take_control_works(self, tab, gateway):
        page, record = self.gone(tab, gateway)
        take_control(page)
        now = holder(gateway)
        assert now["client_id"] == record["clientId"]
        assert kept(page)["token"] != record["token"]
        assert len(on_record(gateway, "control.acquire",
                             record["clientId"])) == 2

    @pytest.mark.parametrize("size", SIZES, ids=named)
    def test_what_it_says_stays_inside_the_window(self, tab, gateway, size):
        page, _ = self.gone(tab, gateway, size)
        box = page.eval_on_selector(
            "#toasts > .toast",
            "e => { const r = e.getBoundingClientRect(); return {"
            " left: r.left, right: r.right, top: r.top, bottom: r.bottom,"
            " over: e.scrollWidth - e.clientWidth }; }")
        assert box["left"] >= 0 and box["right"] <= size[0], box
        assert box["top"] >= 0 and box["bottom"] <= size[1], box
        assert box["over"] <= 0, box


class TestTheQuestionGotNoAnswer:
    """The page is loaded again and its question does not reach the
    gateway, while the lease still stands there."""

    def unanswered(self, tab, gateway):
        page = tab()
        take_control(page)
        before = holder(gateway)
        record = kept(page)
        page.route(f"**{BEAT}**", lambda route: route.abort())
        page.reload()
        wait_live(page)
        page.wait_for_function(
            "document.querySelectorAll('#toasts > .toast').length > 0",
            timeout=10000)
        page.unroute(f"**{BEAT}**")
        return page, before, record

    def test_the_page_says_what_follows_from_that(self, tab, gateway):
        page, before, record = self.unanswered(tab, gateway)
        assert toasts(page) == [NOT_ASKED]
        assert NOT_ASKED in log_lines(page)
        assert title(page) != "In control"
        assert "token" not in kept(page)
        # What the page says is so: the lease still stands, and nobody
        # renews it. The test ends it here, which stops nothing.
        assert holder(gateway)["acquired_at"] == before["acquired_at"]
        status, _ = _api(gateway, "DELETE", "/control",
                         token=record["token"])
        assert status == 204

    def test_take_control_puts_a_new_lease_in_the_place_of_the_old_one(
            self, tab, gateway):
        """The same client asking again takes the place of its own lease
        (fws/control.py): no lease runs out, and nothing is stopped."""
        page, before, record = self.unanswered(tab, gateway)
        assert holder(gateway)["acquired_at"] == before["acquired_at"]
        page.click("#btn-lease")
        wait_title(page, "In control")
        now = holder(gateway)
        assert now["client_id"] == before["client_id"]
        assert now["acquired_at"] > before["acquired_at"]
        status, _ = _api(gateway, "POST", "/control/heartbeat",
                         token=record["token"])
        assert status == 404
        assert on_record(gateway, "watchdog.stop", before["client_id"]) == []
        assert len(on_record(gateway, "control.acquire",
                             before["client_id"])) == 2


# ------------------------------------------------------ a copy of the tab
class TestACopyOfTheTab:
    """A browser gives a tab that is duplicated a copy of what the first
    tab keeps for itself: the name and the token of a page that is still
    there. Seen here before a page said that it goes: the copy was in
    control as well, under the same name and with the same lease, and
    when it gave control back the first page read "Control LOST" over an
    arm that nothing had stopped.

    Playwright has no "duplicate tab". The copy here is a page that the
    first page opens itself, which gets the same copy in Chromium (the
    fixture looks that it did)."""

    def test_it_is_not_in_control_and_has_a_name_of_its_own(
            self, tab, gateway):
        first = tab()
        take_control(first)
        name = kept(first)["clientId"]
        copy = tab(copy_of=first)
        wait_title(copy, "Held by another client")
        assert name in copy.text_content("#lease-sub")
        assert kept(copy)["clientId"] != name
        assert set(kept(copy)) == {"clientId", "root"}
        assert copy.asked_since_it_was_opened() == []
        assert KEPT_IT not in log_lines(copy) and toasts(copy) == []

    def test_the_first_page_keeps_its_control(self, tab, gateway):
        first = tab()
        take_control(first)
        before, record = holder(gateway), kept(first)
        taken = len(on_record(gateway, "control.acquire"))
        copy = tab(copy_of=first)
        wait_title(copy, "Held by another client")
        copy.close()
        first.wait_for_timeout(500)
        now = holder(gateway)
        assert now["client_id"] == before["client_id"]
        assert now["acquired_at"] == before["acquired_at"]
        assert title(first) == "In control" and kept(first) == record
        assert toasts(first) == []
        assert len(on_record(gateway, "control.acquire")) == taken

    def test_a_press_in_the_copy_ends_nothing(self, tab, gateway):
        """The copy asks under its own name and is refused. Under the
        name of the first page the gateway would have put its lease in
        the place of that page's lease."""
        first = tab()
        take_control(first)
        before = holder(gateway)
        copy = tab(copy_of=first)
        wait_title(copy, "Held by another client")
        assert copy.text_content("#btn-lease").strip() == "Ask for control"
        copy.click("#btn-lease")
        copy.wait_for_function(
            "document.querySelectorAll('#toasts > .toast').length > 0",
            timeout=10000)
        assert toasts(copy)[0].startswith(
            f"{before['client_id']} has control.")
        assert copy.asked_since_it_was_opened() == [
            ("POST", f"{API}/control")]
        now = holder(gateway)
        assert now["client_id"] == before["client_id"]
        assert now["acquired_at"] == before["acquired_at"]
        assert title(first) == "In control"
        assert title(copy) == "Held by another client"


class TestAPageThatIsPutAsideAndBroughtBack:
    def test_it_takes_its_word_back(self, tab, gateway):
        """A browser can keep a page whole while its tab shows another,
        and bring it back as it was. The page said that it goes, and it
        is there again: a copy of its tab is a copy of a page that has
        not gone. Chromium keeps no page with an open stream that way,
        so the two events are made here."""
        page = tab()
        take_control(page)
        record = kept(page)
        page.evaluate("() => { window.dispatchEvent(new PageTransitionEvent("
                      "'pagehide', { persisted: true })); }")
        assert kept(page) == {**record, "left": True}
        page.evaluate("() => { window.dispatchEvent(new PageTransitionEvent("
                      "'pageshow', { persisted: true })); }")
        assert kept(page) == record
        assert title(page) == "In control"


# ------------------------------------------------------- another tab
class TestASecondTabOfTheSameBrowser:
    def test_it_is_not_in_control_and_has_a_name_of_its_own(
            self, tab, gateway, browser):
        context = browser.new_context(
            viewport={"width": 1440, "height": 900})
        try:
            first = tab(context=context)
            take_control(first)
            second = tab(context=context)
            second.wait_for_function(
                "document.getElementById('lease-title').textContent"
                " === 'Held by another client'", timeout=10000)
            assert second.asked == []
            assert kept(second)["clientId"] != kept(first)["clientId"]
            assert "token" not in kept(second)
            assert title(first) == "In control"
            first.click("#btn-lease")
            wait_title(first, "Observing")
        finally:
            context.close()
