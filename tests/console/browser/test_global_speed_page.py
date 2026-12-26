"""The global speed on the Operate page, and one answer behind every button.

Seen at a cell on 26 Dec 2026: the global speed was to be set in the
console before a run, and no speed was set for more than half an hour. Why
was not established. What the console offered: the Operate page has the
control lease, arm power and the mode, and had a slider called "Speed" that
is the speed of a jog step. The global speed, which scales every motion
and a program's too, was set on Programs under "Speed override", on Teach
in the replay card and in a developer panel, and what the gateway knows of
it was said in the replay card only. The buttons on Programs showed the
one pressed last in that page: on a gateway that had been restarted since,
which vouches for no speed, nothing on Programs said so.

So the Master card on Operate has the global speed, the slider is called
what it is, and the buttons on Programs are the same control. Both show
the gateway's own answer (`GET /robot/speed`), which costs the controller
no call, and a press sends the one write the button names.

On Operate it is one row, as high as its buttons: the card shares its
column with the jog pad, which stays whole on screen beside the arm
(test_people_at_the_console_more holds that), and a small laptop screen
has no room for more. The name stands over the state, and the buttons take
the rest of the row, which keeps them a thumb wide on a tablet. The
sentence that goes with the state is on Programs under the buttons; on
Operate it is the state's tooltip and a line in the activity list.

Three gateways: the plain simulator started in an empty folder, the same
started in a folder where a gateway before it had kept a speed, and the
simulator of robot software 3.9.8 read over CNDE (release_sim.py), whose
status carries the value that the gateway compares with the speed set.

The simulator takes any speed and its status follows at once. What a
controller does with the speed is in docs/field-notes.md.

Needs Playwright with Chromium, like test_boot.py.
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import time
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

HERE = pathlib.Path(__file__).parent
SIMULATOR = [sys.executable, "-m", "fws_console.cli", "--simulator"]
RELEASE = [sys.executable, str(HERE / "release_sim.py"), "v3.9.8", "cnde"]

OPERATE = "#master-speed"
PROGRAMS = "#prog-runparts"

NOT_SET = ("Not set through the gateway yet, so not known. Set it before a "
           "run.")
NOT_COMPARED = "The pendant can change it unseen."
AGREES = "The controller's status agrees."
# The activity list's lines.
NOT_SET_YET = ("Global speed not set yet: choose it in the Master card "
               "before a run.")
NOT_VOUCHED_FOR = ("Global speed unknown: 100% was last set, and the gateway "
                   "does not vouch for that now. Set it again before a run.")
STOP_SAYS = "Stop is a functional stop, not an emergency stop."
SPEED = "**/api/v1/robot/speed"

# A desktop, two small laptops, a tablet on its side and a phone.
SIZES = [(1440, 900), (1366, 768), (1280, 720), (1024, 768), (390, 844)]


def named(size):
    return f"{size[0]}x{size[1]}"


@pytest.fixture(scope="module")
def untouched(tmp_path_factory, start_gateway):
    """A gateway nobody has set a speed through. No test writes to it."""
    with start_gateway(SIMULATOR, tmp_path_factory.mktemp("untouched")) as url:
        yield url


@pytest.fixture(scope="module")
def gateway(tmp_path_factory, start_gateway):
    """The gateway the tests set speeds through."""
    with start_gateway(SIMULATOR, tmp_path_factory.mktemp("gateway")) as url:
        yield url


@pytest.fixture(scope="module")
def restarted(tmp_path_factory, start_gateway):
    """A gateway started where a gateway before it kept the speed it had
    set, eighteen hours ago."""
    folder = tmp_path_factory.mktemp("restarted")
    (folder / "robot_speed.json").write_text(json.dumps(
        {"percent": 100, "set_at": time.time() - 18 * 3600}))
    with start_gateway(SIMULATOR, folder) as url:
        yield url


@pytest.fixture(scope="module")
def cnde(tmp_path_factory, start_gateway):
    with start_gateway(RELEASE, tmp_path_factory.mktemp("cnde")) as url:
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


def _get(base, path):
    with urllib.request.urlopen(base + path, timeout=10) as r:
        return json.loads(r.read())


def open_console(browser, base, tab="operate", size=(1440, 900), **screen):
    """The console as a person who has not taken control sees it.
    `page.sent` holds every request that is not a read, as (method, path,
    body), except the control lease's own."""
    page = browser.new_page(
        viewport={"width": size[0], "height": size[1]}, **screen)
    page.script_errors = []
    page.on("pageerror", lambda e: page.script_errors.append(str(e)))
    page.sent = []

    def note(request):
        path = urlsplit(request.url).path
        if request.method == "GET" or path.startswith("/api/v1/control"):
            return
        body = request.post_data
        page.sent.append((request.method, path,
                          json.loads(body) if body else None))

    page.on("request", note)
    page.goto(f"{base}/console/#{tab}")
    page.wait_for_function(
        "document.getElementById('sc-stream-text').textContent === 'live'",
        timeout=15000)
    return page


def go(page, tab):
    page.evaluate("(t) => { location.hash = t; }", tab)
    page.wait_for_function(
        "(t) => !document.querySelector(`section[data-tab=\"${t}\"]`).hidden",
        arg=tab, timeout=10000)


def take_control(page):
    page.click("#btn-lease")
    page.wait_for_function(
        "document.getElementById('lease-title').textContent === 'In control'",
        timeout=10000)


def release_control(page):
    if page.text_content("#lease-title") == "In control":
        go(page, "operate")
        page.click("#btn-lease")
        page.wait_for_function(
            "document.getElementById('lease-title').textContent"
            " !== 'In control'", timeout=10000)


def state(page, where):
    return page.text_content(f"{where} [data-gs='state']")


def line(page, where):
    return page.text_content(f"{where} [data-gs='line']")


def pressed(page, where):
    """The percentages of the buttons that show as pressed."""
    return page.eval_on_selector_all(
        f"{where} button[data-speed]",
        "els => els.filter((e) => e.getAttribute('aria-pressed') === 'true')"
        ".map((e) => Number(e.dataset.speed))")


def activity(page):
    """The activity list's lines about the global speed, oldest first."""
    lines = page.eval_on_selector_all(
        "#log > div > span", "els => els.map((e) => e.textContent)")
    return [t for t in reversed(lines) if t.lower().startswith("global speed")]


def answer_with(page, say):
    """Have the page's reads of the speed answered by `say()`, a (status,
    body), in the gateway's place. Writes go to the gateway as they are."""
    def handle(route):
        if route.request.method != "GET":
            route.continue_()
            return
        status, body = say()
        route.fulfill(status=status, content_type="application/json",
                      body=json.dumps(body))
    page.route(SPEED, handle)


def wait_for_state(page, where, text):
    page.wait_for_function(
        "([s, t]) => { const e = document.querySelector(s);"
        " return !!e && e.textContent === t; }",
        arg=[f"{where} [data-gs='state']", text], timeout=15000)


def press(page, where, percent):
    """Press one speed button, and wait for the gateway's answer to it."""
    selector = f"{where} button[data-speed='{percent}']"
    page.wait_for_function("(s) => !document.querySelector(s).disabled",
                           arg=selector, timeout=10000)
    with page.expect_response(
            lambda r: r.request.method == "PUT"
            and r.url.endswith("/api/v1/robot/speed"), timeout=15000) as got:
        page.click(selector)
    assert got.value.status == 200, got.value.text()


# ------------------------------------------------- what the page says


def test_the_gateways_are_the_cases_this_is_about(untouched, restarted):
    """If either stops being so, the tests below prove nothing."""
    got = _get(untouched, "/api/v1/robot/speed")
    assert got["known"] is False and got["last_set"] is None
    got = _get(restarted, "/api/v1/robot/speed")
    assert got["known"] is False and got["percent"] is None
    assert got["last_set"]["percent"] == 100
    assert got["why"].startswith(
        "It was last set through this gateway before the gateway was "
        "restarted.")


def test_operate_says_that_no_speed_was_set(browser, untouched):
    page = open_console(browser, untouched)
    try:
        wait_for_state(page, OPERATE, "Not set")
        assert page.text_content(f"{OPERATE} [data-gs='label']") \
            == "Global speed"
        assert pressed(page, OPERATE) == []
        # Marked the way the mode switch is while the mode is not known.
        assert page.eval_on_selector(
            f"{OPERATE} [data-gs='buttons']",
            "(e) => e.classList.contains('unknown')") is True
        # The sentence that goes with the state: its tooltip, and what a
        # screen reader is given with the buttons.
        assert page.get_attribute(
            f"{OPERATE} [data-gs='state']", "title") == NOT_SET
        assert page.eval_on_selector(
            f"{OPERATE} [data-gs='buttons']",
            "(e) => document.getElementById("
            "e.getAttribute('aria-describedby')).textContent") == NOT_SET
        # And the gateway's own reason, word for word, on the buttons'.
        assert page.get_attribute(
            f"{OPERATE} [data-gs='buttons']", "title") \
            == _get(untouched, "/api/v1/robot/speed")["why"]
        assert page.script_errors == []
    finally:
        page.close()


def test_on_operate_it_is_one_row_under_the_mode(browser, untouched):
    """In the card where control, arm power and the mode are: what a run
    waits for. The name over the state, the buttons beside them, and the
    row no higher than the buttons."""
    page = open_console(browser, untouched)
    try:
        wait_for_state(page, OPERATE, "Not set")
        assert page.evaluate(
            "() => { const s = document.getElementById('master-speed');"
            " const m = document.getElementById('seg-mode');"
            " return s.closest('.panel') === m.closest('.panel')"
            " && !!(m.compareDocumentPosition(s)"
            " & Node.DOCUMENT_POSITION_FOLLOWING); }") is True
        got = page.evaluate("""() => {
          const box = (s) => document.querySelector(s).getBoundingClientRect();
          const host = box('#master-speed'), mode = box('#seg-mode');
          const parts = ['label', 'state', 'buttons'].map(
            (n) => box(`#master-speed [data-gs="${n}"]`));
          const [label, state, buttons] = parts;
          return {height: host.height, under: host.top - mode.bottom,
                  buttons: buttons.height,
                  over: state.top - label.bottom,
                  beside: buttons.left - Math.max(label.right, state.right),
                  within: label.top - buttons.top, below: buttons.bottom - state.bottom,
                  right: host.right - buttons.right};
        }""")
        assert 28 <= got["buttons"] <= 34, got
        assert got["height"] == pytest.approx(got["buttons"], abs=0.5), got
        assert 0 < got["under"] <= 12, got
        assert -1 <= got["over"] <= 4, got            # the state under the name
        assert got["beside"] >= 8, got                # the buttons beside both
        assert got["within"] >= -0.5 and got["below"] >= -0.5, got
        assert abs(got["right"]) < 1, got             # up to the card's edge
    finally:
        page.close()


@pytest.mark.parametrize("size", SIZES, ids=named)
def test_the_row_and_the_sentence_about_stop_are_whole_in_the_card(
        browser, untouched, size):
    """Every speed button inside the Master card and wide enough to press,
    the page no wider than the window, and the sentence that says what
    Stop is still in the card, whole. It made room for the row: it went
    from under the rows to beside the card's title, word for word."""
    page = open_console(browser, untouched, size=size)
    try:
        wait_for_state(page, OPERATE, "Not set")
        got = page.evaluate("""(sentence) => {
          const card = document.getElementById('master-speed')
            .closest('.panel');
          const c = card.getBoundingClientRect();
          const inside = (e) => {
            const b = e.getBoundingClientRect();
            return b.width > 0 && b.height > 0
              && b.left >= c.left - 0.5 && b.right <= c.right + 0.5
              && b.top >= c.top - 0.5 && b.bottom <= c.bottom + 0.5;
          };
          const buttons = [...card.querySelectorAll(
            '#master-speed button[data-speed]')];
          const says = [...card.querySelectorAll('*')].filter(
            (e) => e.children.length === 0
              && e.textContent.trim() === sentence);
          return {
            buttons: buttons.map(inside),
            widths: buttons.map((b) => b.getBoundingClientRect().width),
            says: says.map((e) => ({
              inside: inside(e),
              cut: e.scrollWidth > e.clientWidth
                || e.scrollHeight > e.clientHeight,
              seen: getComputedStyle(e).visibility === 'visible'
                && Number(getComputedStyle(e).opacity) === 1
                && e.getBoundingClientRect().height >= 12,
            })),
            page: document.documentElement.scrollWidth, window: innerWidth,
          };
        }""", STOP_SAYS)
        assert got["buttons"] == [True] * 5, got
        assert min(got["widths"]) >= 28, got
        assert got["says"] == [{"inside": True, "cut": False, "seen": True}], \
            got
        assert got["page"] <= got["window"], got
        assert page.script_errors == []
    finally:
        page.close()


@pytest.mark.parametrize("size", [(1024, 768), (390, 844)], ids=named)
def test_on_a_touch_screen_the_buttons_are_a_thumb_wide(
        browser, untouched, size):
    """The pendant tablet and a phone: a button 30 px wide is a miss with
    a glove. No smaller than the console's other buttons are there."""
    page = open_console(browser, untouched, size=size, has_touch=True,
                        is_mobile=True)
    try:
        assert page.evaluate("matchMedia('(pointer: coarse)').matches") \
            is True, "this browser does not play a touch screen"
        wait_for_state(page, OPERATE, "Not set")
        boxes = page.eval_on_selector_all(
            f"{OPERATE} button[data-speed]",
            "els => els.map((e) => { const b = e.getBoundingClientRect();"
            " return [b.width, b.height]; })")
        assert len(boxes) == 5
        assert all(w >= 40 and h >= 38 for w, h in boxes), boxes
    finally:
        page.close()


def test_on_a_touch_tablet_the_jog_pad_is_still_whole_beside_the_arm(
        browser, untouched):
    """test_people_at_the_console_more holds this for a mouse. With a
    finger every button is 38 px high or more, and a form of this row that
    put its buttons on a line of their own pushed J6 off a 1024 x 768
    tablet."""
    page = open_console(browser, untouched, size=(1024, 768), has_touch=True,
                        is_mobile=True)
    try:
        assert page.evaluate("matchMedia('(pointer: coarse)').matches") \
            is True, "this browser does not play a touch screen"
        wait_for_state(page, OPERATE, "Not set")
        got = page.evaluate("""() => {
          const rows = [...document.querySelectorAll('#jogpad .jog-row')];
          const side = document.querySelector('.side-zone')
            .getBoundingClientRect();
          const stage = document.querySelector('.stage-zone')
            .getBoundingClientRect();
          return {rows: rows.length,
                  bottom: rows[rows.length - 1].getBoundingClientRect().bottom,
                  side: side.bottom, window: innerHeight,
                  sideTop: side.top, stageTop: stage.top};
        }""")
        assert got["rows"] == 6
        assert got["bottom"] <= min(got["side"], got["window"]) + 0.5, got
        assert abs(got["sideTop"] - got["stageTop"]) < 1, got
    finally:
        page.close()


def test_the_activity_list_says_once_that_no_speed_is_set(browser, untouched):
    """Once, and not again at every look. And on top, over the mode's line:
    the speed is read while the console starts, and a line from then would
    lie under all the others, out of sight on a small screen."""
    page = open_console(browser, untouched)
    try:
        wait_for_state(page, OPERATE, "Not set")
        page.wait_for_function(
            "() => document.querySelectorAll('#log > div').length >= 2"
            " && [...document.querySelectorAll('#log > div > span')]"
            ".some((e) => e.textContent.startsWith('Mode not known yet'))",
            timeout=15000)
        page.wait_for_timeout(7500)             # two more looks
        assert activity(page) == [NOT_SET_YET]
        newest = page.eval_on_selector_all(
            "#log > div > span", "els => els.map((e) => e.textContent)")[:2]
        assert newest == [
            NOT_SET_YET,
            "Mode not known yet: choose AUTO or MANUAL in the Master card."]
    finally:
        page.close()


def test_on_programs_the_sentence_is_under_the_buttons(browser, untouched):
    page = open_console(browser, untouched, tab="programs")
    try:
        wait_for_state(page, PROGRAMS, "Not set")
        assert page.text_content(f"{PROGRAMS} [data-gs='label']") \
            == "Global speed"
        assert page.eval_on_selector_all(
            f"{PROGRAMS} button[data-speed]",
            "els => els.map((e) => e.textContent.trim())") \
            == ["5%", "10%", "25%", "50%", "100%"]
        assert page.locator(f"{PROGRAMS} [data-gs='line']").is_visible()
        assert line(page, PROGRAMS) == NOT_SET
        assert page.script_errors == []
    finally:
        page.close()


def test_reading_it_wrote_nothing(browser, untouched):
    page = open_console(browser, untouched)
    try:
        wait_for_state(page, OPERATE, "Not set")
        go(page, "programs")
        wait_for_state(page, PROGRAMS, "Not set")
        assert page.sent == []
    finally:
        page.close()


def test_the_jog_slider_is_called_what_it_sets(browser, untouched):
    page = open_console(browser, untouched)
    try:
        assert page.text_content("label[for='in-vel']") == "Jog speed"
        assert page.eval_on_selector(
            "#in-vel", "(e) => !!e.closest('.jog-panel')") is True
    finally:
        page.close()


def test_the_buttons_wait_for_control(browser, untouched):
    page = open_console(browser, untouched)
    try:
        wait_for_state(page, OPERATE, "Not set")
        buttons = f"{OPERATE} button[data-speed]"
        # Numbers alone, for the room: the unit is in what each is called.
        assert page.eval_on_selector_all(
            buttons, "els => els.map((e) => e.textContent.trim())") \
            == ["5", "10", "25", "50", "100"]
        assert page.eval_on_selector_all(
            buttons, "els => els.map((e) => e.getAttribute('aria-label'))") \
            == ["5%", "10%", "25%", "50%", "100%"]
        assert page.eval_on_selector_all(
            buttons, "els => els.every((e) => e.disabled)") is True
    finally:
        page.close()


def test_after_a_restart_it_says_unknown_and_what_was_set(
        browser, restarted):
    """The state the cell's gateway was in: restarted, with 100 set the
    day before. No button shows as pressed, and the page says what to do."""
    page = open_console(browser, restarted)
    try:
        wait_for_state(page, OPERATE, "Unknown")
        then = ("Last set: 100% (18 h ago). The gateway does not vouch for "
                "that now. Set it again before a run.")
        assert page.get_attribute(
            f"{OPERATE} [data-gs='state']", "title") == then
        assert pressed(page, OPERATE) == []
        assert activity(page) == [NOT_VOUCHED_FOR]
        go(page, "programs")
        wait_for_state(page, PROGRAMS, "Unknown")
        assert line(page, PROGRAMS) == then
        assert pressed(page, PROGRAMS) == []
        assert page.sent == []
        assert page.script_errors == []
    finally:
        page.close()


def test_it_is_said_again_the_next_time_the_speed_is_not_known(
        browser, untouched):
    """Once for as long as it lasts, and once more when it comes back after
    a speed was known in between. The gateway's answers are played here: a
    simulator does not stop vouching for a speed while it runs."""
    page = open_console(browser, untouched)
    try:
        wait_for_state(page, OPERATE, "Not set")
        not_set = _get(untouched, "/api/v1/robot/speed")
        now = time.time()
        known = {**not_set, "known": True, "why": None, "percent": 50,
                 "set_at": now, "age_s": 1.0,
                 "last_set": {"percent": 50, "set_at": now, "age_s": 1.0}}
        says = [known]
        answer_with(page, lambda: (200, says[0]))
        wait_for_state(page, OPERATE, "50%")
        assert pressed(page, OPERATE) == [50]
        says[0] = not_set
        wait_for_state(page, OPERATE, "Not set")
        page.wait_for_timeout(4000)             # one more look
        assert activity(page) == [NOT_SET_YET, NOT_SET_YET]
        assert page.sent == []
    finally:
        page.close()


def test_a_read_that_fails_is_not_shown_as_the_speed_read_before(
        browser, gateway):
    """The gateway stops answering, as while it restarts. The page does
    not go on showing the speed it read last, and no button stays pressed;
    when the answers come again, it shows them."""
    page = open_console(browser, gateway)
    try:
        take_control(page)
        press(page, OPERATE, 25)
        wait_for_state(page, OPERATE, "25%")
        answer_with(page, lambda: (503, {"detail": "starting"}))
        wait_for_state(page, OPERATE, "Not read")
        assert pressed(page, OPERATE) == []
        assert page.get_attribute(
            f"{OPERATE} [data-gs='state']", "title").startswith(
                "The gateway did not say what the speed is: ")
        page.unroute(SPEED)
        wait_for_state(page, OPERATE, "25%")
        assert pressed(page, OPERATE) == [25]
    finally:
        release_control(page)
        page.close()


def test_it_asks_every_three_seconds_and_only_while_on_screen(
        browser, untouched):
    """The answer costs the controller nothing and the gateway little, and
    a page that shows no control asks for none. Setup has no such control.
    Back on a page that has one, it asks within the second and not at the
    next third: four times over, so that a lucky third does not pass."""
    page = open_console(browser, untouched)
    asked = []
    page.on("request", lambda r: asked.append(time.monotonic())
            if r.method == "GET"
            and urlsplit(r.url).path == "/api/v1/robot/speed" else None)
    back = []
    try:
        wait_for_state(page, OPERATE, "Not set")
        asked.clear()
        page.wait_for_timeout(10000)
        on_operate = len(asked)
        go(page, "setup")
        page.wait_for_timeout(1500)       # one that was under way may land
        asked.clear()
        page.wait_for_timeout(6000)
        on_setup = len(asked)
        for _ in range(4):
            asked.clear()
            go(page, "operate")
            came = time.monotonic()
            for _ in range(40):
                if asked:
                    break
                page.wait_for_timeout(100)
            back.append(asked[0] - came if asked else None)
            go(page, "setup")
            page.wait_for_timeout(1300)
    finally:
        page.close()
    assert 2 <= on_operate <= 5, on_operate
    assert on_setup == 0
    assert all(t is not None and t <= 1.5 for t in back), back


# ------------------------------------------------------ what a press does


def test_a_press_on_operate_sets_that_speed_and_shows_it(browser, gateway):
    page = open_console(browser, gateway)
    try:
        take_control(page)
        press(page, OPERATE, 50)
        wait_for_state(page, OPERATE, "50%")
        assert page.sent == [("PUT", "/api/v1/robot/speed", {"percent": 50})]
        assert pressed(page, OPERATE) == [50]
        assert page.get_attribute(
            f"{OPERATE} [data-gs='state']", "title").endswith(NOT_COMPARED)
        assert activity(page)[-1] == "global speed set to 50%"
        got = _get(gateway, "/api/v1/robot/speed")
        assert got["known"] is True and got["percent"] == 50
        assert page.script_errors == []
    finally:
        release_control(page)
        page.close()


def test_the_answer_is_asked_for_right_after_a_press(browser, gateway):
    """Not at the next look, up to three seconds later. The looks are
    stopped here, the way they stop while the window is not shown, and the
    page still shows what the press did."""
    page = open_console(browser, gateway)
    try:
        take_control(page)
        press(page, OPERATE, 5)
        wait_for_state(page, OPERATE, "5%")
        page.evaluate("Object.defineProperty(document, 'hidden',"
                      " {get: () => true, configurable: true})")
        page.wait_for_timeout(1500)       # a look under way has landed
        press(page, OPERATE, 10)
        wait_for_state(page, OPERATE, "10%")
        assert pressed(page, OPERATE) == [10]
    finally:
        release_control(page)
        page.close()


def test_a_double_click_sends_one_write(browser, gateway):
    page = open_console(browser, gateway)
    try:
        take_control(page)
        selector = f"{OPERATE} button[data-speed='25']"
        page.wait_for_function("(s) => !document.querySelector(s).disabled",
                               arg=selector, timeout=10000)
        page.dblclick(selector)
        wait_for_state(page, OPERATE, "25%")
        page.wait_for_timeout(1000)
        assert page.sent == [("PUT", "/api/v1/robot/speed", {"percent": 25})]
    finally:
        release_control(page)
        page.close()


def test_an_answer_from_before_a_press_is_never_the_last_one_shown(
        browser, gateway):
    """A look is under way when the button is pressed, and its answer, from
    before the press, comes after the press was taken. The page asks once
    more. The looks by the clock are stopped here, so that nothing else
    would put it right."""
    page = open_console(browser, gateway)
    try:
        take_control(page)
        press(page, OPERATE, 5)
        wait_for_state(page, OPERATE, "5%")
        before = _get(gateway, "/api/v1/robot/speed")
        assert before["known"] is True and before["percent"] == 5
        held = []
        holding = [True]

        def handle(route):
            if route.request.method == "GET" and holding[0]:
                held.append(route)              # no answer yet
            else:
                route.continue_()

        page.route(SPEED, handle)
        for _ in range(60):                     # the next look by the clock
            if held:
                break
            page.wait_for_timeout(100)
        assert len(held) == 1
        page.evaluate("Object.defineProperty(document, 'hidden',"
                      " {get: () => true, configurable: true})")
        holding[0] = False
        press(page, OPERATE, 10)
        page.wait_for_timeout(300)              # the page has asked to look
        assert state(page, OPERATE) == "5%"
        held[0].fulfill(status=200, content_type="application/json",
                        body=json.dumps(before))
        wait_for_state(page, OPERATE, "10%")
        assert pressed(page, OPERATE) == [10]
    finally:
        release_control(page)
        page.close()


def test_the_buttons_stay_where_they_are_when_the_state_changes(
        browser, gateway):
    """"5%" is narrower than "100%". A button that moved when the answer
    came would not be under the pointer for the next press."""
    page = open_console(browser, gateway)
    try:
        take_control(page)
        where = (f"(() => {{ const b = document.querySelector("
                 f"\"{OPERATE} [data-gs='buttons']\")"
                 f".getBoundingClientRect();"
                 f" return [b.left, b.top, b.width, b.height]; }})()")
        press(page, OPERATE, 5)
        wait_for_state(page, OPERATE, "5%")
        narrow = page.evaluate(where)
        press(page, OPERATE, 100)
        wait_for_state(page, OPERATE, "100%")
        assert page.evaluate(where) == narrow
    finally:
        release_control(page)
        page.close()


def test_programs_shows_the_gateways_answer_and_not_a_press(browser, gateway):
    """Set on Operate, and on Programs the same button shows as pressed,
    though nothing was pressed there."""
    page = open_console(browser, gateway)
    try:
        take_control(page)
        press(page, OPERATE, 25)
        wait_for_state(page, OPERATE, "25%")
        go(page, "programs")
        wait_for_state(page, PROGRAMS, "25%")
        assert pressed(page, PROGRAMS) == [25]
        assert page.sent == [("PUT", "/api/v1/robot/speed", {"percent": 25})]
    finally:
        release_control(page)
        page.close()


def test_a_press_on_programs_shows_on_operate(browser, gateway):
    page = open_console(browser, gateway)
    try:
        take_control(page)
        go(page, "programs")
        press(page, PROGRAMS, 10)
        wait_for_state(page, PROGRAMS, "10%")
        assert pressed(page, PROGRAMS) == [10]
        assert page.sent == [("PUT", "/api/v1/robot/speed", {"percent": 10})]
        go(page, "operate")
        wait_for_state(page, OPERATE, "10%")
        assert pressed(page, OPERATE) == [10]
        assert page.script_errors == []
    finally:
        release_control(page)
        page.close()


def test_a_speed_set_somewhere_else_shows_without_a_press(browser, gateway):
    """Through the API, to a value that has no button: the page follows
    the gateway, and shows no button as pressed."""
    page = open_console(browser, gateway)
    try:
        req = urllib.request.Request(
            f"{gateway}/api/v1/control", method="POST",
            data=json.dumps({"client_id": "another console",
                             "domains": ["motion"], "ttl_s": 30}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            token = json.loads(r.read())["token"]
        try:
            req = urllib.request.Request(
                f"{gateway}/api/v1/robot/speed", method="PUT",
                data=json.dumps({"percent": 37}).encode(),
                headers={"Content-Type": "application/json",
                         "X-FWS-Control-Token": token})
            urllib.request.urlopen(req, timeout=10).close()
        finally:
            req = urllib.request.Request(
                f"{gateway}/api/v1/control", method="DELETE",
                headers={"X-FWS-Control-Token": token})
            urllib.request.urlopen(req, timeout=10).close()
        wait_for_state(page, OPERATE, "37%")
        assert pressed(page, OPERATE) == []
        assert page.sent == []
    finally:
        page.close()


def test_a_refused_press_changes_nothing_on_the_page(browser, gateway):
    """Without control the buttons are off. A press that gets through all
    the same is refused by the gateway. The page says so, and goes on
    showing the gateway's answer: a speed, or none if none was set through
    this gateway yet."""
    was = _get(gateway, "/api/v1/robot/speed")
    shows = f"{was['percent']}%" if was["known"] else "Not set"
    buttons = [was["percent"]] if was["percent"] in (5, 10, 25, 50, 100) \
        else []
    page = open_console(browser, gateway)
    try:
        wait_for_state(page, OPERATE, shows)
        with page.expect_response(
                lambda r: r.request.method == "PUT"
                and r.url.endswith("/api/v1/robot/speed"),
                timeout=15000) as got:
            page.eval_on_selector(
                f"{OPERATE} button[data-speed='100']",
                "(b) => { b.disabled = false; b.click(); }")
        # 428: the gateway asks for control first.
        assert got.value.status == 428
        refusal = page.wait_for_selector("#toasts .toast.err", timeout=5000)
        said = refusal.text_content()
        assert "control" in said.lower(), said
        page.wait_for_timeout(1500)
        assert activity(page)[-1] == f"global speed: {said}"
        assert state(page, OPERATE) == shows
        assert pressed(page, OPERATE) == buttons
        now = _get(gateway, "/api/v1/robot/speed")
        assert (now["known"], now["percent"]) == (was["known"], was["percent"])
    finally:
        page.close()


@pytest.mark.parametrize(
    "typed", ["global speed", "speed override", "program speed", "override"])
def test_search_finds_it_by_the_names_people_have_for_it(
        browser, untouched, typed):
    """"Speed override" is what the Programs page called it, and "program
    speed" what it was asked for at the cell. Operate first, then Programs."""
    page = open_console(browser, untouched, tab="setup")
    try:
        page.click("#btn-palette")
        page.fill("#pal-input", typed)
        page.wait_for_selector(".pal-item")
        first = page.inner_text(".pal-item >> nth=0")
        assert "Global speed" in first and "Operate" in first, first
        second = page.inner_text(".pal-item >> nth=1")
        assert "Global speed" in second and "Programs" in second, second
        page.keyboard.press("Enter")
        page.wait_for_function("location.hash === '#operate'", timeout=5000)
        assert page.script_errors == []
    finally:
        page.close()


# ------------------------------- a version approved up to a speed


JOB = "capped.lua"


def approve_up_to(base, percent):
    """Put a program on the simulator's controller and approve the version
    that is there up to `percent` of the speed, the way the release card
    does it."""
    def send(method, path, body=None, token=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-FWS-Control-Token"] = token
        req = urllib.request.Request(
            f"{base}/api/v1{path}", method=method, headers=headers,
            data=None if body is None else json.dumps(body).encode())
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")

    token = send("POST", "/control", {
        "client_id": "the approver", "domains": ["program"],
        "ttl_s": 30})["token"]
    try:
        send("PUT", f"/programs/{JOB}", {
            "content": "-- no motion\nlocal x = 1\n", "overwrite": True},
            token)
        sha = send("POST", f"/release/programs/{JOB}/check",
                   token=token)["sha256"]
        send("POST", f"/release/programs/{JOB}/preview",
             {"sha256": sha, "by": "Alex"}, token)
        view = send("POST", f"/release/programs/{JOB}/approve",
                    {"sha256": sha, "by": "Alex", "speed_cap_pct": percent},
                    token)
    finally:
        req = urllib.request.Request(
            f"{base}/api/v1/control", method="DELETE",
            headers={"X-FWS-Control-Token": token})
        urllib.request.urlopen(req, timeout=10).close()
    assert view["record"]["approval"]["speed_cap_pct"] == percent


@pytest.fixture(scope="module")
def approved(tmp_path_factory, start_gateway):
    """A gateway whose controller holds a program approved up to 25 %."""
    with start_gateway(SIMULATOR, tmp_path_factory.mktemp("approved")) as url:
        approve_up_to(url, 25)
        yield url


def show_the_job(page):
    go(page, "programs")
    page.fill("#rl-name", JOB)
    page.click("#rl-load")
    page.wait_for_function(
        "() => document.getElementById('rm-cap').textContent"
        " === 'this version was approved up to 25% speed'", timeout=20000)


def answer_the_question(page, button):
    """The dialog about the approved speed: read it, then press `button`."""
    page.wait_for_selector("dialog[open]", timeout=10000)
    text = page.inner_text("dialog[open]")
    page.click(f"dialog[open] button:text-is('{button}')")
    page.wait_for_selector("dialog[open]", state="detached", timeout=10000)
    return text


def test_a_speed_above_the_approved_one_is_asked_about_on_programs(
        browser, approved):
    page = open_console(browser, approved)
    try:
        take_control(page)
        show_the_job(page)
        before = state(page, PROGRAMS)
        assert before != "Checking…"
        selector = f"{PROGRAMS} button[data-speed='50']"
        page.wait_for_function("(s) => !document.querySelector(s).disabled",
                               arg=selector, timeout=10000)
        page.click(selector)
        text = answer_the_question(page, "Cancel")
        assert ("The version of capped.lua shown on Programs was approved "
                "up to 25% speed. 50% is above that.") in text
        page.wait_for_timeout(500)
        assert page.sent == []
        assert state(page, PROGRAMS) == before

        with page.expect_response(
                lambda r: r.request.method == "PUT"
                and r.url.endswith("/api/v1/robot/speed"),
                timeout=15000) as got:
            page.click(selector)
            answer_the_question(page, "Set 50%")
        assert got.value.status == 200
        wait_for_state(page, PROGRAMS, "50%")
        assert page.sent == [("PUT", "/api/v1/robot/speed", {"percent": 50})]
        assert page.script_errors == []
    finally:
        release_control(page)
        page.close()


def test_a_speed_within_the_approved_one_is_not_asked_about(
        browser, approved):
    page = open_console(browser, approved)
    try:
        take_control(page)
        show_the_job(page)
        press(page, PROGRAMS, 25)
        wait_for_state(page, PROGRAMS, "25%")
        assert page.query_selector("dialog[open]") is None
        assert page.sent == [("PUT", "/api/v1/robot/speed", {"percent": 25})]
    finally:
        release_control(page)
        page.close()


def test_the_same_question_is_asked_on_operate_once_the_version_is_shown(
        browser, approved):
    """One control, so one rule: the page knows what the shown version was
    approved for, and a press on Operate is the same press."""
    page = open_console(browser, approved)
    try:
        take_control(page)
        show_the_job(page)
        go(page, "operate")
        selector = f"{OPERATE} button[data-speed='100']"
        page.wait_for_function("(s) => !document.querySelector(s).disabled",
                               arg=selector, timeout=10000)
        page.click(selector)
        text = answer_the_question(page, "Cancel")
        assert ("The version of capped.lua shown on Programs was approved "
                "up to 25% speed. 100% is above that.") in text
        page.wait_for_timeout(500)
        assert page.sent == []
    finally:
        release_control(page)
        page.close()


# -------------------------------------- where the status is compared


def test_where_the_controllers_status_agrees_the_page_says_so(browser, cnde):
    """Robot software 3.9.8, automatic mode, no program running: a couple
    of seconds after a speed is set, the gateway has compared the status
    with it, and the page no longer says that the pendant can have changed
    it."""
    page = open_console(browser, cnde)
    try:
        take_control(page)
        page.wait_for_function(
            "!document.querySelector(\"#seg-mode [data-mode='auto']\")"
            ".disabled", timeout=10000)
        page.click("#seg-mode [data-mode='auto']")
        page.wait_for_function(
            "document.getElementById('mode-label').textContent === 'Auto'",
            timeout=15000)
        try:
            press(page, OPERATE, 50)
            wait_for_state(page, OPERATE, "50%")
            page.wait_for_function(
                "([s, t]) => document.querySelector(s).title.endsWith(t)",
                arg=[f"{OPERATE} [data-gs='state']", AGREES], timeout=20000)
            assert NOT_COMPARED not in page.get_attribute(
                f"{OPERATE} [data-gs='state']", "title")
            got = _get(cnde, "/api/v1/robot/speed")
            assert got["known"] is True and got["percent"] == 50
            assert got["reported"]["agrees"] is True
            assert page.script_errors == []
        finally:
            page.click("#seg-mode [data-mode='manual']")
            page.wait_for_function(
                "document.getElementById('mode-label').textContent"
                " === 'Manual'", timeout=15000)
    finally:
        release_control(page)
        page.close()
