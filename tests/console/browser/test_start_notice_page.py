"""A notice on the start of the loaded program, on the console's pages.

Seen at a cell with an FR20 on 26 Dec 2026 (gateway 0.1.0a25): a client
had loaded a program and given control back, so that the arm could be
moved by hand before the run. It meant to start the program itself, after
the checks it makes last before a start. The program was started from the
console instead, and those checks were skipped. The console was right to
offer the start: the client had given control back, and nothing told the
console that it had plans for the loaded program.

A client can now leave a short text on the start of a program
(tests/test_a_notice_on_the_start.py). Here: what a person at the console
sees of it and is asked, on the two pages that have a Run button. The
gateway is started as a person who installed the package starts it, so a
write needs control, and the cell's client is played over HTTP: it takes
control, uploads and loads a program, leaves its notice and gives control
back, as that client does.

What is held:

- the notice stands over Run on Programs and under the loaded program on
  Develop, with who left it and for how long it still stands;
- Run asks about the notice before it sends anything, and "Not now" sends
  nothing;
- "Start anyway" does not start: the gateway's question whether the cell
  is clear comes after it and is the last click before the arm moves;
- the start names the notice that the person was shown;
- a notice that was left after the page last looked is shown when the
  gateway refuses the start with it, and the cell is asked about again;
- what the gateway refuses for any other reason is shown as it was before
  there were notices, and so is a no to the question about the cell;
- the text and the name of a client are shown as text, and a text with no
  blank in it stays inside the notice and inside the question.

The simulator starts any program at once and keeps it running until it is
stopped; no arm is involved.

Needs Playwright with Chromium, like test_boot.py.
"""
from __future__ import annotations

import contextlib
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
RUN = f"{API}/execution/run"

JOB = "job.lua"
LUA = "-- a program for these tests: it moves nothing\nlocal n = 1\n"
#: A program the path check of a start refuses: one straight move to a
#: place 968 mm from the base, outside the reach the simulator has.
FAR = "far.lua"
FAR_LUA = ("MoveL(j1,j2,j3,j4,j5,j6,-802.4,-195.1,505.0,174.3,2.9,7.2"
           + ",0" * 21 + ")\n")
NOT_STARTED = f"/fruser/{FAR} was NOT started"
QUIET = "run: not started, the notice on its start stands"
TEXT = "The checks for this run are not on yet. Start it from the job page."
FROM = "Left by job-runner. It lapses in 15 min. Run asks about it first."
CLEAR = ("running a program commands motion the gateway does not bound -- "
         "FWS's jog limits and kinematics pre-flight do not apply. Clear "
         "the cell, then resend with confirm=true")

ON_PROGRAMS = "#exec-notice"
ON_DEVELOP = "#wb-exnotice"
ASKS_NOTICE = "A notice stands on this program"
ASKS_CLEAR = "Run the loaded program?"

CONFIRMED = {"confirm": True}


def seen(notice):
    """A start that names `notice` as seen, before the cell was asked about."""
    return {"start_notice_seen": notice["id"]}


def both(notice):
    return {"confirm": True, "start_notice_seen": notice["id"]}

# A desktop, two small laptops, a tablet on its side and a phone.
SIZES = [(1440, 900), (1366, 768), (1280, 720), (1024, 768), (390, 844)]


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


@contextlib.contextmanager
def as_client(url, name="job-runner"):
    """Hold the program domain as the cell's client does, and give it back."""
    status, lease = _api(url, "POST", "/control", {
        "client_id": name, "domains": ["program"], "ttl_s": 30})
    assert status == 201, lease
    try:
        yield lease["token"]
    finally:
        _api(url, "DELETE", "/control", token=lease["token"])


def leave_notice(url, text=TEXT, ttl_s=900, program=JOB, by="job-runner"):
    with as_client(url, by) as token:
        status, got = _api(url, "PUT", f"/programs/{program}/start-notice",
                           {"text": text, "ttl_s": ttl_s}, token)
        assert status == 200, got
        return got


def take_notice_off(url, program=JOB, by="job-runner"):
    with as_client(url, by) as token:
        status, got = _api(url, "DELETE",
                           f"/programs/{program}/start-notice", token=token)
        assert status == 200, got
        return got


def load_job(url, notice=None, program=JOB, source=LUA, **how):
    """What the cell's client does before a run: upload the program, load
    it, leave its notice, and give control back. Returns the notice."""
    with as_client(url) as token:
        status, got = _api(url, "PUT", f"/programs/{program}",
                           {"content": source, "overwrite": True}, token)
        assert status == 200, got
        status, got = _api(url, "POST", f"/programs/{program}/load", {},
                           token)
        assert status == 200, got
    return None if notice is None else leave_notice(
        url, notice, program=program, **how)


def execution(url):
    status, got = _api(url, "GET", "/execution")
    assert status == 200, got
    return got


@pytest.fixture(scope="module")
def gateway(tmp_path_factory, start_gateway):
    with start_gateway(SIMULATOR, tmp_path_factory.mktemp("notice")) as url:
        yield url


@pytest.fixture(autouse=True)
def as_it_was(gateway):
    """Every test leaves the gateway with no program running, no notice
    and nobody in control."""
    yield
    _api(gateway, "POST", "/execution/stop", {})
    deadline = time.monotonic() + 10
    while execution(gateway)["state"] != "stopped":
        assert time.monotonic() < deadline, execution(gateway)
        time.sleep(0.1)
    take_notice_off(gateway)
    take_notice_off(gateway, program=FAR)
    status, holders = _api(gateway, "GET", "/control")
    assert status == 200 and not holders.get("holders"), holders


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
def console(browser, gateway):
    """Open the console on a tab, as a person who then takes control.
    Every page is closed after the test, with control given back."""
    pages = []

    def open_at(tab, size=(1440, 900), control=True, before=None):
        page = browser.new_page(
            viewport={"width": size[0], "height": size[1]})
        pages.append(page)
        if before:
            before(page)
        page.script_errors = []
        page.on("pageerror", lambda e: page.script_errors.append(str(e)))
        page.sent = []

        def note(request):
            path = urlsplit(request.url).path
            if request.method == "GET" or path.startswith(f"{API}/control"):
                return
            body = request.post_data
            page.sent.append((request.method, path,
                              json.loads(body) if body else None))

        page.on("request", note)
        page.goto(f"{gateway}/console/#operate")
        page.wait_for_function(
            "document.getElementById('sc-stream-text').textContent"
            " === 'live'", timeout=15000)
        if control:
            page.click("#btn-lease")
            page.wait_for_function(
                "document.getElementById('lease-title').textContent"
                " === 'In control'", timeout=10000)
        go(page, tab)
        return page

    yield open_at
    for page in pages:
        # A test that failed with a question still open: the page behind
        # it takes no click, control would stay with this page, and every
        # test after it would fail for that.
        page.evaluate(
            "() => { const d = document.querySelector('dialog.dlg');"
            " if (d && d.open) d.close(); }")
        if page.text_content("#lease-title") == "In control":
            go(page, "operate")
            page.click("#btn-lease")
            page.wait_for_function(
                "document.getElementById('lease-title').textContent"
                " !== 'In control'", timeout=10000)
        errors = page.script_errors
        page.close()
        assert errors == []


def go(page, tab):
    page.evaluate("(t) => { location.hash = t; }", tab)
    page.wait_for_function(
        "(t) => !document.querySelector(`section[data-tab=\"${t}\"]`).hidden",
        arg=tab, timeout=10000)


def shown(page, where):
    """The notice on a page, once it stands there."""
    page.wait_for_function(
        "(s) => { const e = document.querySelector(s);"
        " return !!e && !e.hidden && e.textContent.trim() !== ''; }",
        arg=where, timeout=15000)
    return page.inner_text(where)


def gone(page, where):
    page.wait_for_function(
        "(s) => { const e = document.querySelector(s);"
        " return !!e && e.hidden; }", arg=where, timeout=15000)


def loaded_on(page, where):
    """Wait until the page says which program is loaded."""
    page.wait_for_function(
        "([s, name]) => { const e = document.querySelector(s);"
        " return !!e && e.textContent.includes(name); }",
        arg=[where, JOB], timeout=15000)


def asked(page, title):
    """Wait for the dialog with this title, and give its words."""
    page.wait_for_function(
        "(t) => { const d = document.querySelector('dialog.dlg');"
        " return !!d && d.open"
        " && document.getElementById('dlg-title').textContent === t; }",
        arg=title, timeout=15000)
    return page.inner_text("#dlg-body")


def no_dialog(page):
    return page.evaluate(
        "() => { const d = document.querySelector('dialog.dlg');"
        " return !d || !d.open; }")


def starts(page, expected=None):
    """The bodies of the starts this page has sent, in order. With
    `expected`, waits for them: what a page has sent is learnt a moment
    after it was sent."""
    def got():
        return [body for _, path, body in page.sent if path == RUN]

    deadline = time.monotonic() + 10
    while expected is not None and got() != expected \
            and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    return got()


def running(page, gateway):
    """Wait until the gateway says that the program runs."""
    deadline = time.monotonic() + 10
    while execution(gateway)["state"] != "running":
        assert time.monotonic() < deadline, execution(gateway)
        page.wait_for_timeout(100)


def output(page):
    """The lines of Develop's output, oldest first, without their time."""
    lines = page.eval_on_selector_all(
        "#wb-outlog > div", "els => els.map((e) => e.textContent)")
    return [line.split("  ", 1)[-1] for line in lines]


def said(page, lines, start):
    """Wait for a line that starts with `start` and give it."""
    deadline = time.monotonic() + 10
    while True:
        found = [line for line in lines(page) if line.startswith(start)]
        if found:
            return found[-1]
        assert time.monotonic() < deadline, lines(page)
        page.wait_for_timeout(100)


def activity(page):
    """The activity list's lines, oldest first."""
    lines = page.eval_on_selector_all(
        "#log > div > span", "els => els.map((e) => e.textContent)")
    return list(reversed(lines))


def box(page, selector):
    got = page.eval_on_selector(
        selector, "e => { const r = e.getBoundingClientRect();"
        " return [r.left, r.top, r.right, r.bottom]; }")
    return tuple(got)


# ------------------------------------------------------------ on Programs


def test_the_simulator_is_the_case_this_is_about(gateway):
    """If any of this stops being so, the tests below prove nothing."""
    notice = load_job(gateway, TEXT)
    got = execution(gateway)
    assert got["state"] == "stopped"
    assert got["loaded"].endswith(JOB)
    assert got["start_notice"]["id"] == notice["id"]
    assert got["start_notice"]["text"] == TEXT
    assert got["start_notice"]["by"] == "job-runner"
    # as installed, a write needs control
    status, refused = _api(gateway, "POST", "/execution/run",
                           {"confirm": True})
    assert status == 428, refused


def test_without_a_notice_the_page_has_no_word_of_one(gateway, console):
    load_job(gateway)
    page = console("programs")
    loaded_on(page, "#exec-state")
    assert page.is_hidden(ON_PROGRAMS)
    assert page.inner_text(ON_PROGRAMS) == ""


def test_the_notice_stands_over_run(gateway, console):
    load_job(gateway, TEXT)
    page = console("programs")
    said = shown(page, ON_PROGRAMS)
    assert "Notice on the start of this program" in said
    assert TEXT in said
    assert FROM in said
    # where whoever is about to press Run reads it first
    notice, run = box(page, ON_PROGRAMS), box(page, "#ex-run")
    card = box(page, ".prog-run")
    assert notice[3] <= run[1]
    assert card[0] <= notice[0] and notice[2] <= card[2]


def test_run_asks_about_the_notice_and_then_about_the_cell(gateway, console):
    notice = load_job(gateway, TEXT)
    page = console("programs")
    shown(page, ON_PROGRAMS)

    page.click("#ex-run")
    said = asked(page, ASKS_NOTICE)
    assert TEXT in said
    assert "Left by job-runner. It lapses in 15 min." in said
    assert "you can start all the same" in said
    assert page.text_content("#dlg-ok").strip() == "Start anyway"
    assert page.text_content("#dlg-cancel").strip() == "Not now"
    assert starts(page) == []                 # nothing was sent for it

    page.click("#dlg-ok")
    said = asked(page, ASKS_CLEAR)
    assert CLEAR in said
    assert page.text_content("#dlg-ok").strip() == "Clear — run it"
    # the start names the notice that was shown
    assert starts(page, [seen(notice)]) == [seen(notice)]
    assert execution(gateway)["state"] == "stopped"   # and nothing moves yet

    page.click("#dlg-ok")
    running(page, gateway)
    sent = [seen(notice), both(notice)]
    assert starts(page, sent) == sent
    assert "run (confirmed, notice seen)" in activity(page)
    # the notice has done its work
    gone(page, ON_PROGRAMS)
    assert execution(gateway)["start_notice"] is None


def test_not_now_sends_nothing(gateway, console):
    load_job(gateway, TEXT)
    page = console("programs")
    shown(page, ON_PROGRAMS)
    page.click("#ex-run")
    asked(page, ASKS_NOTICE)
    page.click("#dlg-cancel")
    page.wait_for_function(
        "() => !document.querySelector('dialog.dlg').open", timeout=10000)
    page.wait_for_timeout(500)
    assert starts(page) == []
    assert no_dialog(page)
    assert execution(gateway)["state"] == "stopped"
    assert execution(gateway)["start_notice"]["text"] == TEXT
    assert not [line for line in activity(page) if line.startswith("failed")]


def test_enter_on_the_notice_takes_the_way_out(gateway, console):
    """The notice is there to be read. The keyboard stands on "Not now", so
    Enter pressed out of habit starts nothing. The gateway's question about
    the cell keeps the keyboard where it was, on its yes."""
    load_job(gateway, TEXT)
    page = console("programs")
    shown(page, ON_PROGRAMS)
    page.click("#ex-run")
    asked(page, ASKS_NOTICE)
    assert page.evaluate("() => document.activeElement.id") == "dlg-cancel"
    page.keyboard.press("Enter")
    page.wait_for_function(
        "() => !document.querySelector('dialog.dlg').open", timeout=10000)
    page.wait_for_timeout(500)
    assert starts(page) == []
    assert execution(gateway)["state"] == "stopped"
    assert "run: not started, the notice on its start stands" in activity(page)

    page.click("#ex-run")
    asked(page, ASKS_NOTICE)
    page.click("#dlg-ok")
    asked(page, ASKS_CLEAR)
    assert page.evaluate("() => document.activeElement.id") == "dlg-ok"
    page.click("#dlg-cancel")


def test_no_to_the_cell_starts_nothing_and_leaves_the_notice(gateway,
                                                             console):
    notice = load_job(gateway, TEXT)
    page = console("programs")
    shown(page, ON_PROGRAMS)
    page.click("#ex-run")
    asked(page, ASKS_NOTICE)
    page.click("#dlg-ok")
    asked(page, ASKS_CLEAR)
    page.click("#dlg-cancel")
    page.wait_for_function(
        "() => !document.querySelector('dialog.dlg').open", timeout=10000)
    page.wait_for_timeout(500)
    assert starts(page, [seen(notice)]) == [seen(notice)]
    assert execution(gateway)["state"] == "stopped"
    assert shown(page, ON_PROGRAMS)
    assert execution(gateway)["start_notice"]["text"] == TEXT
    # said as it was before there were notices: the gateway's words
    assert f"failed: run: {CLEAR}" in activity(page)
    assert QUIET not in activity(page)


def test_without_a_notice_run_asks_about_the_cell_only(gateway, console):
    load_job(gateway)
    page = console("programs")
    loaded_on(page, "#exec-state")
    page.click("#ex-run")
    assert CLEAR in asked(page, ASKS_CLEAR)
    assert starts(page, [{}]) == [{}]
    page.click("#dlg-ok")
    running(page, gateway)
    assert starts(page, [{}, CONFIRMED]) == [{}, CONFIRMED]
    assert "run (confirmed)" in activity(page)


def test_a_notice_left_after_the_page_last_looked(gateway, console):
    """The page looks every two seconds. Here it is kept from seeing the
    notice at all, which is the same to it as a notice left a moment
    before the click."""
    notice = load_job(gateway, TEXT)
    page = console("programs")

    def without_the_notice(route):
        answer = route.fetch()
        body = answer.json()
        body["start_notice"] = None
        route.fulfill(response=answer, json=body)

    page.route(f"**{API}/execution", without_the_notice)
    loaded_on(page, "#exec-state")
    page.wait_for_timeout(2500)               # a poll has gone by
    assert page.is_hidden(ON_PROGRAMS)

    page.click("#ex-run")
    asked(page, ASKS_CLEAR)
    page.click("#dlg-ok")
    said = asked(page, ASKS_NOTICE)           # the gateway refused with it
    assert TEXT in said
    assert starts(page, [{}, CONFIRMED]) == [{}, CONFIRMED]
    assert execution(gateway)["state"] == "stopped"

    page.click("#dlg-ok")
    asked(page, ASKS_CLEAR)                   # the last question, again
    sent = [{}, CONFIRMED, seen(notice)]
    assert starts(page, sent) == sent
    assert execution(gateway)["state"] == "stopped"

    page.click("#dlg-ok")
    running(page, gateway)
    sent = [{}, CONFIRMED, seen(notice), both(notice)]
    assert starts(page, sent) == sent


def test_the_notice_goes_from_the_page_when_its_time_is_up(gateway, console):
    load_job(gateway, TEXT, ttl_s=8)
    page = console("programs")
    assert "It lapses in less than a minute." in shown(page, ON_PROGRAMS)
    gone(page, ON_PROGRAMS)
    page.click("#ex-run")
    asked(page, ASKS_CLEAR)                   # and Run asks about the cell
    page.click("#dlg-cancel")


def test_a_text_that_looks_like_markup_is_shown_as_text(gateway, console):
    bad = '<img src=x onerror="document.title=1"><b>bold</b>'
    load_job(gateway, bad, by="<i>runner</i>")
    page = console("programs")
    said = shown(page, ON_PROGRAMS)
    assert bad in said
    assert "Left by <i>runner</i>." in said
    assert page.eval_on_selector(
        ON_PROGRAMS, "e => e.querySelectorAll('img, i').length") == 0
    page.click("#ex-run")
    said = asked(page, ASKS_NOTICE)
    assert bad in said
    assert "Left by <i>runner</i>." in said
    assert page.eval_on_selector(
        "#dlg-body", "e => e.querySelectorAll('img, b, i').length") == 0
    page.click("#dlg-cancel")
    assert "FWS Console" in page.title()


@pytest.mark.parametrize("size", SIZES, ids=named)
def test_a_long_notice_stays_inside_the_page(gateway, console, size):
    """Three hundred characters with no blank among them."""
    load_job(gateway, "x" * 300)
    page = console("programs", size=size, control=False)
    shown(page, ON_PROGRAMS)
    notice, card = box(page, ON_PROGRAMS), box(page, ".prog-run")
    assert card[0] <= notice[0] and notice[2] <= card[2] + 0.5
    assert page.evaluate(
        "() => document.documentElement.scrollWidth"
        " <= document.documentElement.clientWidth")
    # Nothing of the text runs out of the notice. What does is cut off
    # further up, so the page stays as wide as it was and says nothing.
    assert page.eval_on_selector(
        ON_PROGRAMS, "e => e.scrollWidth <= e.clientWidth")
    # Run is still there to be pressed, under the notice
    run = box(page, "#ex-run")
    assert notice[3] <= run[1]
    assert run[2] - run[0] >= 44 and run[3] - run[1] >= 40


@pytest.mark.parametrize("size", SIZES, ids=named)
def test_a_long_notice_stays_inside_the_question(gateway, console, size):
    """The same in the question that Run asks: none of the text runs out
    of its box, and both answers are on the page."""
    load_job(gateway, "x" * 300)
    page = console("programs", size=size)
    shown(page, ON_PROGRAMS)
    page.click("#ex-run")
    asked(page, ASKS_NOTICE)
    assert page.eval_on_selector(
        "#dlg-body .dlg-quote", "e => e.scrollWidth <= e.clientWidth")
    question = box(page, "dialog.dlg")
    assert question[0] >= 0 and question[2] <= size[0]
    assert question[1] >= 0 and question[3] <= size[1]
    for answer in ("#dlg-cancel", "#dlg-ok"):
        at = box(page, answer)
        assert question[0] <= at[0] and at[2] <= question[2]
        assert question[1] <= at[1] and at[3] <= question[3]
    page.click("#dlg-cancel")


@pytest.mark.parametrize("size", [SIZES[0], SIZES[-1]], ids=named)
def test_a_long_notice_stays_inside_develop(gateway, console, size):
    load_job(gateway, "x" * 300)
    page = console("develop", size=size, control=False)
    shown(page, ON_DEVELOP)
    assert page.eval_on_selector(
        ON_DEVELOP, "e => e.scrollWidth <= e.clientWidth")
    assert page.evaluate(
        "() => document.documentElement.scrollWidth"
        " <= document.documentElement.clientWidth")


def test_a_notice_that_has_not_changed_is_left_as_it_stands(gateway,
                                                            console):
    """Programs looks every two seconds. A notice that says the same is
    not written again, so that text a person has marked stays marked."""
    load_job(gateway, TEXT, ttl_s=3620)       # "60 min" for the next 50 s
    page = console("programs", control=False)
    shown(page, ON_PROGRAMS)
    page.eval_on_selector(
        ON_PROGRAMS, "e => { e.firstElementChild.dataset.kept = 'yes'; }")
    page.wait_for_timeout(4500)                # two looks at the least
    assert page.eval_on_selector(
        ON_PROGRAMS, "e => e.firstElementChild.dataset.kept") == "yes"


def test_another_refusal_of_the_start_is_shown_as_it_is(gateway, console):
    """The flow asks its two questions and passes on whatever else the
    gateway says. Here the path check refuses the start, after both."""
    notice = load_job(gateway, TEXT, program=FAR, source=FAR_LUA)
    page = console("programs")
    shown(page, ON_PROGRAMS)
    page.click("#ex-run")
    asked(page, ASKS_NOTICE)
    page.click("#dlg-ok")
    asked(page, ASKS_CLEAR)
    page.click("#dlg-ok")
    line = said(page, activity, "failed: run: ")
    assert line.startswith(f"failed: run: {NOT_STARTED}")
    sent = [seen(notice), both(notice)]
    assert starts(page, sent) == sent
    assert no_dialog(page)
    assert execution(gateway)["state"] == "stopped"
    # a start that was refused leaves the notice where it stands
    assert execution(gateway)["start_notice"]["id"] == notice["id"]


def test_the_page_shows_the_run_without_waiting_for_its_next_look(
        gateway, console):
    """After a start Programs reads the program state again at once. The
    page's clock stands still here, so its look every two seconds cannot
    be what shows the run."""
    load_job(gateway)
    page = console("programs", before=lambda p: p.clock.install())
    loaded_on(page, "#exec-state")
    page.click("#ex-run")
    asked(page, ASKS_CLEAR)
    page.clock.pause_at(page.evaluate("() => Date.now()") + 1)
    try:
        page.click("#dlg-ok")
        running(page, gateway)
        deadline = time.monotonic() + 10
        while "running" not in page.text_content("#exec-state"):
            assert time.monotonic() < deadline, page.text_content(
                "#exec-state")
            page.wait_for_timeout(100)
    finally:
        page.clock.resume()


# ------------------------------------------------------------- on Develop


def test_develop_shows_it_under_the_loaded_program(gateway, console):
    load_job(gateway, TEXT)
    page = console("develop")
    said = shown(page, ON_DEVELOP)
    assert TEXT in said
    assert FROM in said
    loaded, notice = box(page, "#wb-exloaded"), box(page, ON_DEVELOP)
    assert loaded[3] <= notice[1]


def test_run_on_develop_asks_the_same_two_questions(gateway, console):
    notice = load_job(gateway, TEXT)
    page = console("develop")
    shown(page, ON_DEVELOP)
    page.click("#wb-run")
    assert TEXT in asked(page, ASKS_NOTICE)
    assert starts(page) == []
    page.click("#dlg-ok")
    assert CLEAR in asked(page, ASKS_CLEAR)
    assert starts(page, [seen(notice)]) == [seen(notice)]
    page.click("#dlg-ok")
    running(page, gateway)
    sent = [seen(notice), both(notice)]
    assert starts(page, sent) == sent
    gone(page, ON_DEVELOP)


def test_not_now_on_develop_sends_nothing(gateway, console):
    load_job(gateway, TEXT)
    page = console("develop")
    shown(page, ON_DEVELOP)
    page.click("#wb-run")
    asked(page, ASKS_NOTICE)
    page.click("#dlg-cancel")
    page.wait_for_function(
        "() => !document.querySelector('dialog.dlg').open", timeout=10000)
    page.wait_for_timeout(500)
    assert starts(page) == []
    assert execution(gateway)["state"] == "stopped"
    assert QUIET in output(page)


def test_no_to_the_cell_on_develop_is_said_as_before(gateway, console):
    notice = load_job(gateway, TEXT)
    page = console("develop")
    shown(page, ON_DEVELOP)
    page.click("#wb-run")
    asked(page, ASKS_NOTICE)
    page.click("#dlg-ok")
    asked(page, ASKS_CLEAR)
    page.click("#dlg-cancel")
    assert said(page, output, "run: ") == f"run: {CLEAR}"
    assert QUIET not in output(page)
    assert starts(page, [seen(notice)]) == [seen(notice)]
    assert execution(gateway)["state"] == "stopped"


def test_another_refusal_of_the_start_is_shown_on_develop_too(gateway,
                                                              console):
    notice = load_job(gateway, TEXT, program=FAR, source=FAR_LUA)
    page = console("develop")
    shown(page, ON_DEVELOP)
    page.click("#wb-run")
    asked(page, ASKS_NOTICE)
    page.click("#dlg-ok")
    asked(page, ASKS_CLEAR)
    page.click("#dlg-ok")
    assert said(page, output, f"run: {NOT_STARTED}")
    sent = [seen(notice), both(notice)]
    assert starts(page, sent) == sent
    assert execution(gateway)["state"] == "stopped"


def test_develop_learns_of_a_notice_that_is_left_while_it_is_open(
        gateway, console):
    """Develop does not look at the program state on a timer while nothing
    runs. It is told: the gateway says on its event stream that a notice
    was left or taken off."""
    load_job(gateway)
    page = console("develop", control=False)
    loaded_on(page, "#wb-exloaded")
    assert page.is_hidden(ON_DEVELOP)
    leave_notice(gateway)
    assert TEXT in shown(page, ON_DEVELOP)
    take_notice_off(gateway)
    gone(page, ON_DEVELOP)


def test_run_on_develop_asks_about_a_notice_it_was_not_told_of(
        gateway, console):
    """Develop looks at the program state when it is opened and after its
    own buttons, and is told of a notice by the gateway's event stream. An
    event can be lost. So Run looks once more before it asks anything.

    Here the page is kept from seeing the notice until the click, which is
    the same to it as a notice it was never told of."""
    load_job(gateway, TEXT)
    hide = [True]

    def unless_asked_at_the_click(route):
        answer = route.fetch()
        body = answer.json()
        if hide[0]:
            body["start_notice"] = None
        route.fulfill(response=answer, json=body)

    def before(page):
        page.route(f"**{API}/execution", unless_asked_at_the_click)

    page = console("develop", before=before)
    loaded_on(page, "#wb-exloaded")
    assert page.is_hidden(ON_DEVELOP)         # it does not know
    hide[0] = False
    page.click("#wb-run")
    assert TEXT in asked(page, ASKS_NOTICE)
    assert starts(page) == []
    assert TEXT in shown(page, ON_DEVELOP)    # and the page shows it now
    page.click("#dlg-cancel")


# ------------------------------------------------------- the activity list


def test_the_activity_list_says_who_left_it_and_who_took_it_off(
        gateway, console):
    load_job(gateway)
    page = console("operate", control=False)
    leave_notice(gateway)
    line = f"job-runner left a notice on the start of {JOB}: {TEXT}"
    page.wait_for_function(
        "(t) => [...document.querySelectorAll('#log > div > span')]"
        ".some((e) => e.textContent === t)", arg=line, timeout=15000)
    take_notice_off(gateway)
    line = f"job-runner took the notice off the start of {JOB}"
    page.wait_for_function(
        "(t) => [...document.querySelectorAll('#log > div > span')]"
        ".some((e) => e.textContent === t)", arg=line, timeout=15000)


def test_a_renewed_notice_is_named_once_and_shows_its_new_time(gateway,
                                                               console):
    """A client that keeps the time of its notice short leaves it again
    while it waits. The activity list names the notice once, and the page
    shows until when it stands now."""
    load_job(gateway)
    page = console("develop", control=False)
    loaded_on(page, "#wb-exloaded")
    leave_notice(gateway, ttl_s=80)
    assert "It lapses in 1 min." in shown(page, ON_DEVELOP)
    leave_notice(gateway, ttl_s=900)
    page.wait_for_function(
        "(s) => document.querySelector(s).textContent"
        ".includes('It lapses in 15 min.')", arg=ON_DEVELOP, timeout=15000)
    line = f"job-runner left a notice on the start of {JOB}: {TEXT}"
    assert activity(page).count(line) == 1
