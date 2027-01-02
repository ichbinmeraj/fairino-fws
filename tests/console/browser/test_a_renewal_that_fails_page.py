"""A renewal of the page's control that fails, in a browser.

A page in control holds a lease and renews it every ten seconds. A lease
that nobody renews lapses after thirty, and the gateway then runs its
stop. Until this, the first renewal that failed ended the renewing: the
card read "Control LOST", two seconds later "Observing, no control held"
over a lease that still stood, and twenty seconds after that the gateway
stopped the program that ran. Seen on the simulator, in Chromium, on
2 Jan 2027; not on an arm.

The page tries a failed renewal again now (tests/console/
test_a_renewal_of_the_page_is_tried_again.py has when, how often and for
how long, by node). Here: what a person at the console sees of it, and
what the gateway has on record, with the gateway started as a person who
installed the package starts it. What is held:

- after a renewal that failed the page is still in control, its controls
  stay usable, and its card says that the renewal is tried again and for
  how long control still stands;
- it is tried again two seconds later, and once one gets through the
  card reads as before and the gateway has the renewal on record;
- one failure raises no card over the page, a second in a row does;
- control is lost when the gateway says that it has no such lease, or
  when its time is over and no renewal got through, and the page then
  says which, and of the arm only what it knows;
- a page that was not running says that;
- a page that is not in control while the gateway still has a lease under
  its name says that this lease runs out and when, and Take control keeps
  it;
- the page takes no control by itself;
- what the page says stays inside the window.

The page's clock is moved by the test (Playwright's clock), so that no
test waits the ten or the thirty seconds. The gateway's clock is not: a
lease that ran out by the page's clock still stands at the gateway here,
and each such test ends it with its own token, which stops nothing. What
the gateway does when a lease runs out is in tests/test_control_lock.py
and tests/test_lease_required.py, and nothing of it has changed.

Needs Playwright with Chromium, like test_boot.py.
"""
from __future__ import annotations

import json
import os
import re
import sys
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

RENEWS = "renews automatically · 30s"
GATEWAY_SILENT = "no answer from the gateway"
TWICE = ("2 renewals of this page's control failed in a row. They are "
         "tried again. Unless one succeeds within 18 s, this page is no "
         "longer in control, and the gateway runs its stop when control "
         "runs out. Check the connection to the gateway.")
# What the page knows: none of its renewals succeeded for as long as the
# gateway last said the lease stands. Not that the lease has run out: a
# renewal whose answer was lost has renewed it at the gateway.
LATE = ("No renewal of this page's control succeeded for 30 s, as long as "
        "it was last said to stand, so this page is no longer in control. "
        "A gateway that is running runs its stop when control runs out; "
        "this page cannot tell whether it has. Check the arm, then take "
        "control again to continue.")
GONE = ("The gateway no longer has this page's control: it ran out or was "
        "ended, or the gateway was restarted. Where it ran out, the gateway "
        "ran its stop. Check the arm, then take control again to continue.")
SLEPT = ("This page was not running for 45 s (hidden tab, locked screen or "
         "sleeping computer), so its control ran out and the gateway ran "
         "its stop. Keep this page in front while you are in control, then "
         "take control again.")
SLEPT_AND_SILENT = (
    "This page was not running for 45 s (hidden tab, locked screen or "
    "sleeping computer), so its control has run out, and the gateway does "
    "not answer now. A gateway that was running ran its stop then. Check "
    "the arm. Keep this page in front while you are in control, then take "
    "control again.")
RUNNING_OUT = "Control running out"
RUNS_OUT_IN = re.compile(
    r"^the gateway runs its stop in (\d+) s · take control to keep it$")
NOT_ASKED = ("This page was in control before it was loaded again, and the "
             "gateway did not say whether it still is. If that control "
             "still stands, it runs out within 30 s and the gateway then "
             "stops the arm. Take control again to keep it.")

# A desktop, a small laptop and a phone.
SIZES = [(1440, 900), (1280, 720), (390, 844)]


def named(size):
    return f"{size[0]}x{size[1]}"


def failed(tries, left):
    """The card's second line while a renewal is tried again."""
    what = "renewal failed" if tries == 1 else f"{tries} renewals failed"
    return f"{what} · trying again · {left} s left"


def not_renewed(why, left):
    """The activity list's line for the first renewal that failed."""
    return (f"control was not renewed ({why}): trying again, it stands "
            f"for {left} s more by the gateway's last word")


def renewed_again(tries):
    what = ("1 renewal that failed" if tries == 1
            else f"{tries} renewals that failed")
    return f"control is renewed again, after {what}"


def said_renewed_again(page):
    return [line for line in log_lines(page)
            if line.startswith("control is renewed again")]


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


def end(url, record):
    """End a lease with its own token, as its holder gives it back. The
    gateway stops nothing for that."""
    status, _ = _api(url, "DELETE", "/control", token=record["token"])
    assert status == 204


def kept(page):
    """What the tab keeps of its lease."""
    raw = page.evaluate(f"() => sessionStorage.getItem('{KEY}')")
    return None if raw is None else json.loads(raw)


def title(page):
    return page.text_content("#lease-title")


def sub(page):
    return page.text_content("#lease-sub")


def wait_title(page, text, timeout=10000):
    page.wait_for_function(
        "t => document.getElementById('lease-title').textContent === t",
        arg=text, timeout=timeout)


def wait_sub(page, text, timeout=10000):
    try:
        page.wait_for_function(
            "t => document.getElementById('lease-sub').textContent === t",
            arg=text, timeout=timeout)
    except pw.TimeoutError:
        raise AssertionError(
            f"the card's second line is {sub(page)!r}, not {text!r}, "
            f"under {title(page)!r}") from None


def wait_live(page):
    page.wait_for_function(
        "() => { const e = document.getElementById('sc-stream-text');"
        " return Boolean(e) && e.textContent === 'live'; }",
        timeout=15000)


def status_cell(page):
    """The header's cell for control: its word and its level."""
    level = [c for c in page.get_attribute("#sc-lease", "class").split()
             if c.startswith("is-")]
    return page.text_content("#sc-lease-text"), level


def log_lines(page):
    return page.eval_on_selector_all(
        "#log > div > span", "els => els.map((e) => e.textContent)")


def toasts(page):
    return page.eval_on_selector_all(
        "#toasts > .toast", "els => els.map((e) => e.textContent)")


def ring_is(page, colour):
    """Until the ring is drawn in the page's `colour` (a CSS variable)."""
    page.wait_for_function(
        "name => { const probe = document.createElement('i');"
        " probe.style.color = `var(${name})`;"
        " document.body.append(probe);"
        " const want = getComputedStyle(probe).color; probe.remove();"
        " return getComputedStyle(document.getElementById('lease-arc'))"
        ".stroke === want; }", arg=colour, timeout=5000)


def runs_out_in(page):
    """The seconds on the card of a lease that runs out."""
    said = RUNS_OUT_IN.match(sub(page))
    assert said, (title(page), sub(page))
    return int(said[1])


def hold(page):
    """Stop the page's clock where it stands. From here it moves only with
    `ahead`.

    Playwright reads a number as seconds here and as milliseconds where
    the clock is moved on. Given milliseconds, it stopped the clock tens
    of thousands of years ahead and ran everything that was due until
    then once: a page in control sent a renewal at that moment, long
    after its lease's time. So the step is held to what it is meant to
    be.

    The moment to stop at has to lie ahead of the page's clock when the
    call gets there, and on a busy machine 50 ms between the read and the
    call were not always enough ("Cannot fast-forward to the past"). So a
    moment that has passed is tried again with more room."""
    for room_s in (0.05, 0.2, 0.5):
        before = page.evaluate("() => Date.now()")
        try:
            page.clock.pause_at(before / 1000 + room_s)
        except pw.Error as e:
            if "to the past" not in str(e):
                raise
            continue
        break
    else:
        before = page.evaluate("() => Date.now()")
        page.clock.pause_at(before / 1000 + 1.0)
    moved = page.evaluate("() => Date.now()") - before
    assert 0 <= moved <= 1000, moved


def ahead(page, seconds):
    """Move the page's clock on, a second at a time: what is due in a
    second runs once, as in a page that runs."""
    for _ in range(seconds):
        page.clock.fast_forward(1000)


def take_control(page):
    assert page.text_content("#btn-lease").strip() == "Take control"
    page.click("#btn-lease")
    wait_title(page, "In control")


def in_control(tab, size=(1440, 900)):
    """A page in control whose clock stands still at the moment it took
    control: its lease stands for thirty seconds from here, and the first
    renewal is due in ten."""
    page = tab(size)
    hold(page)
    take_control(page)
    return page


def fail(page, status=None):
    """From here no renewal of this page reaches the gateway: the request
    is dropped, or answered with `status` in the gateway's place."""
    if status is None:
        page.route(f"**{BEAT}**", lambda route: route.abort())
    else:
        page.route(f"**{BEAT}**", lambda route: route.fulfill(
            status=status, content_type="application/json",
            body=json.dumps({"detail": "not now"})))


def mend(page):
    page.unroute(f"**{BEAT}**")


def wait_beats(page, count):
    """Until the page has sent `count` renewals."""
    for _ in range(100):
        if len(page.beats) >= count:
            break
        page.wait_for_timeout(50)
    assert len(page.beats) == count, len(page.beats)


def inside(page, selector, size):
    """`selector` is within the window's width and holds its text."""
    box = page.eval_on_selector(
        selector,
        "e => { const r = e.getBoundingClientRect(); return {"
        " left: r.left, right: r.right, top: r.top, bottom: r.bottom,"
        " over: e.scrollWidth - e.clientWidth }; }")
    assert box["left"] >= 0 and box["right"] <= size[0], (selector, box)
    assert box["over"] <= 0, (selector, box)
    return box


@pytest.fixture(scope="module")
def gateway(tmp_path_factory, start_gateway):
    with start_gateway(SIMULATOR, tmp_path_factory.mktemp("renew")) as url:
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
    """Open the console in a tab of its own, with a clock the test can
    hold. `page.beats` is every renewal the page sent and `page.asked`
    every request about control that was no read. Every tab is closed
    after the test, and nobody is left in control: a lease in
    `page.ends` is ended with its token."""
    pages = []

    def open_in(size=(1440, 900)):
        page = browser.new_page(
            viewport={"width": size[0], "height": size[1]})
        pages.append(page)
        page.script_errors = []
        page.on("pageerror", lambda e: page.script_errors.append(str(e)))
        page.beats = []
        page.asked = []
        page.ends = []

        def note(request):
            path = urlsplit(request.url).path
            if path.startswith(f"{API}/control") and request.method != "GET":
                page.asked.append((request.method, path))
                if path == BEAT:
                    page.beats.append(request)

        page.on("request", note)
        page.clock.install()
        page.goto(f"{gateway}/console/#operate")
        wait_live(page)
        return page

    yield open_in
    errors = []
    for page in pages:
        if not page.is_closed():
            record = kept(page) if page.url.startswith(gateway) else None
            for r in [record, *page.ends]:
                if r and r.get("token"):
                    _api(gateway, "DELETE", "/control", token=r["token"])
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


# --------------------------------------------------- one renewal fails

class TestOneRenewalFails:
    """The renewal that is due ten seconds after control was taken does
    not reach the gateway."""

    def once(self, tab, size=(1440, 900), status=None):
        page = in_control(tab, size)
        fail(page, status)
        ahead(page, 10)
        wait_sub(page, failed(1, 20))
        return page

    def test_the_page_is_still_in_control_and_says_that_it_tries_again(
            self, tab, gateway):
        page = self.once(tab)
        assert title(page) == "In control"
        assert status_cell(page) == ("retrying", ["is-warn"])
        ring_is(page, "--warn")
        assert page.text_content("#btn-lease").strip() == "Release"
        assert len(page.beats) == 1
        assert holder(gateway)["renewals"] == 0

    def test_its_controls_stay_usable(self, tab):
        page = self.once(tab)
        assert page.is_enabled("#switch-enable")
        assert page.is_enabled("#btn-reset")
        assert page.is_enabled("#btn-stop")
        assert page.is_hidden("#jog-hint")

    def test_it_is_tried_again_two_seconds_later(self, tab, gateway):
        page = self.once(tab)
        mend(page)
        ahead(page, 1)
        page.wait_for_timeout(300)
        assert len(page.beats) == 1
        ahead(page, 1)
        wait_sub(page, RENEWS)
        assert len(page.beats) == 2
        assert holder(gateway)["renewals"] == 1

    def test_the_card_reads_as_before_once_one_got_through(
            self, tab, gateway):
        page = self.once(tab)
        mend(page)
        ahead(page, 2)
        wait_sub(page, RENEWS)
        assert title(page) == "In control"
        assert status_cell(page) == ("held", ["is-ok"])
        ring_is(page, "--text")
        assert page.text_content("#btn-lease").strip() == "Release"

    def test_the_next_renewal_is_then_a_whole_period_later(
            self, tab, gateway):
        page = self.once(tab)
        mend(page)
        ahead(page, 2)
        wait_sub(page, RENEWS)
        ahead(page, 9)
        page.wait_for_timeout(300)
        assert len(page.beats) == 2
        ahead(page, 1)
        wait_beats(page, 3)

    def test_the_activity_list_has_the_failure_and_the_renewal(self, tab):
        page = self.once(tab)
        assert not_renewed(GATEWAY_SILENT, 20) in log_lines(page)
        mend(page)
        ahead(page, 2)
        wait_sub(page, RENEWS)
        assert renewed_again(1) in log_lines(page)

    def test_an_answer_that_is_an_error_is_tried_again_as_well(self, tab):
        page = self.once(tab, status=503)
        assert title(page) == "In control"
        assert (not_renewed("the gateway answered 503", 20)
                in log_lines(page))

    def test_one_failure_raises_no_card_over_the_page(self, tab):
        page = self.once(tab)
        assert toasts(page) == []

    def test_control_given_back_meanwhile_is_given_back(self, tab, gateway):
        """Giving control back goes to the gateway as ever, and control
        that is taken after it starts anew: nothing of the renewal that
        failed is on the card or in the activity list."""
        page = self.once(tab)
        page.click("#btn-lease")
        wait_title(page, "Observing")
        assert holder(gateway) is None
        assert status_cell(page) == ("observe", [])
        mend(page)
        page.click("#btn-lease")
        wait_title(page, "In control")
        wait_sub(page, RENEWS)
        assert status_cell(page) == ("held", ["is-ok"])
        ring_is(page, "--text")
        assert said_renewed_again(page) == []

    @pytest.mark.parametrize("size", SIZES, ids=named)
    def test_what_the_card_says_stays_inside_the_window(self, tab, size):
        page = self.once(tab, size)
        inside(page, "#lease-sub", size)
        inside(page, ".lease-card", size)


class TestTwoRenewalsInARowFail:
    def twice(self, tab, size=(1440, 900)):
        page = in_control(tab, size)
        fail(page)
        ahead(page, 10)
        wait_sub(page, failed(1, 20))
        ahead(page, 2)
        wait_sub(page, failed(2, 18))
        return page

    def test_the_page_says_so_on_a_card_and_is_still_in_control(self, tab):
        page = self.twice(tab)
        assert toasts(page) == [TWICE]
        assert title(page) == "In control"
        assert page.is_enabled("#switch-enable")

    def test_a_third_raises_no_second_card(self, tab):
        page = self.twice(tab)
        ahead(page, 2)
        wait_sub(page, failed(3, 16))
        assert toasts(page) == [TWICE]

    def test_one_that_gets_through_ends_it(self, tab, gateway):
        page = self.twice(tab)
        mend(page)
        ahead(page, 2)
        wait_sub(page, RENEWS)
        assert renewed_again(2) in log_lines(page)
        assert status_cell(page) == ("held", ["is-ok"])
        assert holder(gateway)["renewals"] == 1

    @pytest.mark.parametrize("size", SIZES, ids=named)
    def test_what_the_page_says_stays_inside_the_window(self, tab, size):
        page = self.twice(tab, size)
        box = inside(page, "#toasts > .toast", size)
        assert box["top"] >= 0 and box["bottom"] <= size[1], box
        inside(page, "#lease-sub", size)
        inside(page, ".lease-card", size)


# ------------------------------------------------- no renewal gets through

class TestNoRenewalGetsThrough:
    """Every renewal fails. The lease stands for thirty seconds from when
    control was taken, and that long the page tries."""

    def late(self, tab, size=(1440, 900)):
        page = in_control(tab, size)
        page.ends.append(kept(page))
        fail(page)
        ahead(page, 10)
        wait_sub(page, failed(1, 20))
        for tries in range(2, 11):
            ahead(page, 2)
            wait_sub(page, failed(tries, 22 - 2 * tries))
        assert title(page) == "In control"
        ahead(page, 2)
        wait_title(page, "Control LOST")
        return page

    def test_control_is_lost_when_its_time_is_over_and_not_before(self, tab):
        page = self.late(tab)
        assert len(page.beats) == 11
        assert status_cell(page) == ("LOST", ["is-bad"])
        ring_is(page, "--danger")
        assert page.text_content("#btn-lease").strip() == "Take control"
        assert not page.is_enabled("#switch-enable")

    def test_the_page_says_what_it_knows_and_what_it_cannot_tell(self, tab):
        page = self.late(tab)
        assert toasts(page) == [LATE]
        assert LATE in log_lines(page)
        assert sub(page) == "it could not be renewed"

    def test_it_takes_no_control_by_itself(self, tab, gateway):
        page = self.late(tab)
        ahead(page, 12)
        page.wait_for_timeout(300)
        assert page.asked == [("POST", f"{API}/control")] + [("POST", BEAT)] * 11
        assert "token" not in kept(page)

    def test_take_control_works_and_is_renewed_again(self, tab, gateway):
        page = self.late(tab)
        mend(page)
        page.click("#btn-lease")
        wait_title(page, "In control")
        wait_sub(page, RENEWS)
        assert status_cell(page) == ("held", ["is-ok"])
        assert "lost" not in page.get_attribute("#lease-ring", "class")
        assert said_renewed_again(page) == []
        ahead(page, 10)
        wait_beats(page, 12)
        wait_sub(page, RENEWS)
        assert holder(gateway)["renewals"] == 1
        assert said_renewed_again(page) == []

    @pytest.mark.parametrize("size", SIZES, ids=named)
    def test_what_the_page_says_stays_inside_the_window(self, tab, size):
        page = self.late(tab, size)
        box = inside(page, "#toasts > .toast", size)
        assert box["top"] >= 0 and box["bottom"] <= size[1], box
        inside(page, "#lease-sub", size)
        inside(page, ".lease-card", size)


# ---------------------------------- the gateway no longer has the lease

class TestTheGatewayNoLongerHasTheLease:
    """The lease is ended here with its own token, which stops nothing. A
    lease that ran out is answered the same way: the gateway knows no
    lease for that token."""

    def gone(self, tab, gateway, size=(1440, 900)):
        page = in_control(tab, size)
        end(gateway, kept(page))
        ahead(page, 10)
        wait_title(page, "Control LOST")
        return page

    def test_control_is_lost_with_that_answer(self, tab, gateway):
        page = self.gone(tab, gateway)
        assert len(page.beats) == 1
        assert status_cell(page) == ("LOST", ["is-bad"])
        assert not page.is_enabled("#switch-enable")
        assert "token" not in kept(page)

    def test_the_page_says_what_it_knows(self, tab, gateway):
        page = self.gone(tab, gateway)
        assert toasts(page) == [GONE]
        assert GONE in log_lines(page)
        assert sub(page) == "the gateway no longer has it"

    def test_the_card_then_reads_what_the_gateway_has(self, tab, gateway):
        page = self.gone(tab, gateway)
        ahead(page, 3)
        wait_title(page, "Observing")
        assert sub(page) == "no control held"
        assert toasts(page) == [GONE]

    def test_take_control_works(self, tab, gateway):
        page = self.gone(tab, gateway)
        page.click("#btn-lease")
        wait_title(page, "In control")
        assert holder(gateway)["client_id"] == kept(page)["clientId"]

    @pytest.mark.parametrize("size", SIZES, ids=named)
    def test_what_the_page_says_stays_inside_the_window(
            self, tab, gateway, size):
        page = self.gone(tab, gateway, size)
        box = inside(page, "#toasts > .toast", size)
        assert box["top"] >= 0 and box["bottom"] <= size[1], box
        inside(page, "#lease-sub", size)


# ------------------------------------------- a page that was not running

class TestAPageThatWasNotRunning:
    """A page that is hidden, frozen or behind a locked screen runs no
    timers. Here the page's clock jumps 45 seconds in one step, and what
    was due in them runs once, after them."""

    def test_it_says_so_where_the_gateway_no_longer_has_the_lease(
            self, tab, gateway):
        page = in_control(tab)
        end(gateway, kept(page))
        page.clock.fast_forward(45_000)
        wait_title(page, "Control LOST")
        assert toasts(page) == [SLEPT]
        assert SLEPT in log_lines(page)
        assert sub(page) == "page was asleep — take control again"

    def test_and_where_the_gateway_does_not_answer(self, tab, gateway):
        page = in_control(tab)
        page.ends.append(kept(page))
        fail(page)
        page.clock.fast_forward(45_000)
        wait_title(page, "Control LOST")
        assert toasts(page) == [SLEPT_AND_SILENT]
        assert sub(page) == "page was asleep — take control again"

    @pytest.mark.parametrize("size", SIZES, ids=named)
    def test_what_the_page_says_stays_inside_the_window(
            self, tab, gateway, size):
        page = in_control(tab, size)
        page.ends.append(kept(page))
        fail(page)
        page.clock.fast_forward(45_000)
        wait_title(page, "Control LOST")
        box = inside(page, "#toasts > .toast", size)
        assert box["top"] >= 0 and box["bottom"] <= size[1], box
        inside(page, "#lease-sub", size)


# ------------------------- a lease of this page that nobody renews

class TestALeaseOfThisPageThatNobodyRenews:
    """The page is not in control, and the gateway still has a lease under
    its name: the page was loaded again and its question did not reach the
    gateway. That lease runs out, and the gateway then runs its stop. The
    card read "Observing, no control held" over it."""

    def left(self, tab, gateway, size=(1440, 900)):
        page = tab(size)
        take_control(page)
        before = holder(gateway)
        record = kept(page)
        page.ends.append(record)
        fail(page)
        page.reload()
        wait_live(page)
        page.wait_for_function(
            "document.querySelectorAll('#toasts > .toast').length > 0",
            timeout=10000)
        mend(page)
        page.asked.clear()
        try:
            wait_title(page, RUNNING_OUT, timeout=8000)
        except pw.TimeoutError:
            raise AssertionError(
                f"the card reads {title(page)!r}, {sub(page)!r} over a "
                f"lease that stands: {holder(gateway)}") from None
        return page, before, record

    def test_the_card_says_that_it_runs_out_and_when(self, tab, gateway):
        page, before, _ = self.left(tab, gateway)
        said = RUNS_OUT_IN.match(sub(page))
        assert said, sub(page)
        stands = holder(gateway)
        assert stands["acquired_at"] == before["acquired_at"]
        assert abs(int(said[1]) - stands["expires_in_s"]) <= 2
        assert status_cell(page) == ("ending", ["is-warn"])
        assert page.text_content("#btn-lease").strip() == "Take control"
        assert toasts(page) == [NOT_ASKED]

    def silent(self, tab, gateway):
        """The card is there, and from here the gateway gives the page no
        answer about who is in control: the page's clock is held."""
        page, _, _ = self.left(tab, gateway)
        hold(page)
        page.route(f"**{API}/control", lambda route: route.abort())
        return page, runs_out_in(page)

    def test_it_counts_down_between_the_gateways_answers(self, tab, gateway):
        """A question that got no answer says nothing of this lease: what
        the gateway last said of it stands until its time is over."""
        page, first = self.silent(tab, gateway)
        assert first >= 10
        ahead(page, 1)
        wait_sub(page, f"the gateway runs its stop in {first - 1} s · "
                       "take control to keep it")
        ahead(page, 4)
        wait_sub(page, f"the gateway runs its stop in {first - 5} s · "
                       "take control to keep it")
        assert title(page) == RUNNING_OUT

    def test_it_is_off_the_card_when_its_time_is_over(self, tab, gateway):
        page, first = self.silent(tab, gateway)
        ahead(page, first - 1)
        wait_sub(page, "the gateway runs its stop in 1 s · "
                       "take control to keep it")
        ahead(page, 1)
        wait_title(page, "Observing")
        assert sub(page) == "no control held"
        assert status_cell(page) == ("observe", [])

    def test_the_card_says_so_before_any_time_has_passed(self, tab, gateway):
        """The page's clock stands still from before it is loaded again:
        the card is there with the gateway's first answer, not with the
        next look the page takes every three seconds."""
        page = tab()
        take_control(page)
        page.ends.append(kept(page))
        fail(page)
        hold(page)
        page.reload()
        page.wait_for_function(
            "document.querySelectorAll('#toasts > .toast').length > 0",
            timeout=10000)
        wait_title(page, RUNNING_OUT, timeout=5000)
        assert toasts(page) == [NOT_ASKED]

    def test_an_answer_from_before_control_was_taken_is_not_on_the_card(
            self, tab, gateway):
        """The page asks who is in control, takes control while that
        question is on its way, and gets the answer after. That answer
        names this page, for the control it has just taken, and it is not
        what the card reads when the page gives that control back."""
        page, _, _ = self.left(tab, gateway)
        hold(page)
        waiting = []

        def later(route):
            if route.request.method == "GET":
                waiting.append(route)
            else:
                route.continue_()

        page.route(f"**{API}/control", later)
        ahead(page, 3)
        for _ in range(100):
            if waiting:
                break
            page.wait_for_timeout(50)
        assert len(waiting) == 1
        page.click("#btn-lease")
        wait_title(page, "In control")
        with page.expect_response(
                lambda r: urlsplit(r.url).path == f"{API}/control"
                and r.request.method == "GET"):
            waiting[0].continue_()
        page.wait_for_timeout(300)
        page.unroute(f"**{API}/control")
        page.click("#btn-lease")
        page.wait_for_function(
            "() => document.getElementById('btn-lease').textContent.trim()"
            " === 'Take control'", timeout=10000)
        assert holder(gateway) is None
        assert (title(page), sub(page)) == ("Observing", "no control held")

    def test_the_page_takes_no_control_by_itself(self, tab, gateway):
        page, before, _ = self.left(tab, gateway)
        page.wait_for_timeout(3500)
        assert page.asked == []
        assert holder(gateway)["acquired_at"] == before["acquired_at"]
        assert title(page) == RUNNING_OUT

    def test_take_control_keeps_it_and_stops_nothing(self, tab, gateway):
        page, before, record = self.left(tab, gateway)
        page.click("#btn-lease")
        wait_title(page, "In control")
        now = holder(gateway)
        assert now["client_id"] == before["client_id"]
        assert now["acquired_at"] > before["acquired_at"]
        status, _ = _api(gateway, "POST", "/control/heartbeat",
                         token=record["token"])
        assert status == 404
        assert on_record(gateway, "watchdog.stop", before["client_id"]) == []
        assert not page.get_attribute("#btn-lease", "title")

    def test_the_card_reads_what_the_gateway_has_once_it_is_gone(
            self, tab, gateway):
        page, _, record = self.left(tab, gateway)
        end(gateway, record)
        wait_title(page, "Observing", timeout=8000)
        assert sub(page) == "no control held"
        assert status_cell(page) == ("observe", [])

    def test_control_that_was_taken_and_given_back_leaves_no_old_word(
            self, tab, gateway):
        """What the card knew of the lease that ran out is not what it
        reads after the page gave back the control it took since."""
        page, _, _ = self.left(tab, gateway)
        page.click("#btn-lease")
        wait_title(page, "In control")
        hold(page)
        page.click("#btn-lease")
        page.wait_for_function(
            "() => document.getElementById('btn-lease').textContent.trim()"
            " === 'Take control'", timeout=10000)
        assert holder(gateway) is None
        assert (title(page), sub(page)) == ("Observing", "no control held")

    def test_so_it_is_where_control_could_not_be_given_back(
            self, tab, gateway):
        """What the page sends to give control back does not arrive. The
        page is not in control after it, and the gateway still has the
        lease: it runs out, which stops what runs, where giving it back
        stops nothing."""
        page = tab()
        take_control(page)
        before = holder(gateway)
        page.ends.append(kept(page))
        page.route(f"**{API}/control",
                   lambda route: route.abort()
                   if route.request.method == "DELETE" else route.continue_())
        page.click("#btn-lease")
        page.wait_for_function(
            "document.querySelectorAll('#toasts > .toast').length > 0",
            timeout=10000)
        page.unroute(f"**{API}/control")
        wait_title(page, RUNNING_OUT, timeout=8000)
        assert RUNS_OUT_IN.match(sub(page)), sub(page)
        page.click("#btn-lease")
        wait_title(page, "In control")
        assert holder(gateway)["acquired_at"] > before["acquired_at"]
        assert on_record(gateway, "watchdog.stop", before["client_id"]) == []

    def test_one_with_no_second_left_is_not_on_the_card(self, tab, gateway):
        """Less than a second is nothing that a press could keep, and the
        card read "in 0 s" over it. The answer is made here in the
        gateway's place, in the shape of its own."""
        page = tab()
        hold(page)
        name = kept(page)["clientId"]
        asked = []

        def answer(route):
            if route.request.method != "GET":
                return route.continue_()
            asked.append(route.request)
            return route.fulfill(
                status=200, content_type="application/json",
                body=json.dumps({"holders": {
                    "motion": {"client_id": name, "expires_in_s": 0.3,
                               "domains": ["motion", "program", "config"]},
                    "program": None, "config": None}}))

        page.route(f"**{API}/control", answer)
        ahead(page, 3)
        for _ in range(100):
            if asked:
                break
            page.wait_for_timeout(50)
        assert asked
        page.wait_for_timeout(300)
        assert (title(page), sub(page)) == ("Observing", "no control held")

    @pytest.mark.parametrize("size", SIZES, ids=named)
    def test_what_the_card_says_stays_inside_the_window(
            self, tab, gateway, size):
        page, _, _ = self.left(tab, gateway, size)
        inside(page, "#lease-sub", size)
        inside(page, ".lease-card", size)
