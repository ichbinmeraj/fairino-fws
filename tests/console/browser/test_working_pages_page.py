"""The working pages in a real browser, filled the way a cell fills them.

Programs, Teach, Setup and the Diagnose overview are columns now. A column
is narrow, and the names a cell really has are long: two taught points that
differ only in their last word, a program called after a whole trial. Only
a browser can say that such a name is still readable, that nothing pushes
the page sideways, and that a message does not land on Run or Stop.
Skipped where Playwright or Chromium is missing, as the other files here.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import time
import urllib.request

import pytest

REQUIRED = bool(os.environ.get("FWS_BROWSER_REQUIRED"))

try:
    import playwright.sync_api as pw
except ImportError:
    if REQUIRED:
        raise
    pytest.skip("Playwright is not installed", allow_module_level=True)


SIMULATOR = [sys.executable, "-m", "fws_console.cli", "--simulator"]


@pytest.fixture(scope="module")
def page(tmp_path_factory, start_gateway):
    with (start_gateway(SIMULATOR, tmp_path_factory.mktemp("gateway")) as url,
          pw.sync_playwright() as p):
        try:
            browser = p.chromium.launch(
                executable_path=os.environ.get("FWS_CHROMIUM") or None)
        except pw.Error as e:
            if REQUIRED:
                raise
            pytest.skip(f"no Chromium to launch: {e}")
        pg = browser.new_page(viewport={"width": 1440, "height": 900})
        pg.goto(f"{url}/console/")
        pg.wait_for_function(
            "document.getElementById('sc-stream-text').textContent"
            " === 'live'", timeout=15000)
        pg.gateway = url
        yield pg
        browser.close()


LONG_A = "raster_row_03_part_edge_long_side_start"
LONG_B = "raster_row_03_part_edge_long_side_end"


def _call(base, method, path, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-FWS-Control-Token"] = token
    req = urllib.request.Request(
        base + path, method=method, headers=headers,
        data=None if body is None else json.dumps(body).encode())
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


@pytest.fixture(scope="module")
def taught(page):
    """Forty points and one sequence over the two long names."""
    base = page.gateway
    token = _call(base, "POST", "/api/v1/control",
                  {"domains": ["config"], "client_id": "test-seed"})["token"]
    names = [LONG_A, LONG_B] + [f"P{i}" for i in range(1, 39)]
    for i, n in enumerate(names):
        _call(base, "PUT", f"/api/v1/poses/{n}", {
            "joints": [-170.125 + i, -95.25, 110.5, -105.125, -89.9, 175.5],
            "tcp": [900.0 + 15 * i, -1234.567 + 40 * i, 182.5 + 9 * i,
                    -179.987, 0.512, -180.0],
            "tool": 1, "wobj": 0, "overwrite": True}, token)
    _call(base, "PUT", "/api/v1/sequences/long_names", {
        "steps": [{"kind": "move", "pose": LONG_A, "motion": "linear"},
                  {"kind": "move", "pose": LONG_B, "motion": "linear"},
                  {"kind": "move", "pose": "P7", "motion": "joint"}],
        "speed": 20, "expect_revision": None}, token)
    _call(base, "DELETE", "/api/v1/control", token=token)
    return names


def _open(page, section, tab=None):
    page.click(f"#section-{section}")
    if tab:
        page.click(f"#tab-{tab}")
    page.wait_for_timeout(900)


def _sideways(page):
    return page.evaluate(
        "document.documentElement.scrollWidth > innerWidth + 1")


POINT = {"joints": [0.0, -90.0, 90.0, -90.0, -90.0, 0.0],
         "tcp": [500.0, 100.0, 300.0, 180.0, 0.0, 90.0],
         "tool": 1, "wobj": 0, "overwrite": True}


@contextlib.contextmanager
def _a_point_from_elsewhere(base, name, client):
    """A point written through the API, as a script would, and removed."""
    token = _call(base, "POST", "/api/v1/control",
                  {"domains": ["config"], "client_id": client})["token"]
    try:
        _call(base, "PUT", f"/api/v1/poses/{name}", POINT, token)
        yield
    finally:
        with contextlib.suppress(Exception):
            _call(base, "DELETE", f"/api/v1/poses/{name}", token=token)
        _call(base, "DELETE", "/api/v1/control", token=token)


def _reads_of_the_points(page):
    reads = []
    page.on("request", lambda r: reads.append(r.url)
            if r.method == "GET" and r.url.endswith("/api/v1/poses") else None)
    return reads


def test_teach_shows_two_long_names_whole_and_draws_the_sequence(page, taught):
    _open(page, "teach")
    page.wait_for_selector(f'[data-show="{LONG_A}"]')
    for name in (LONG_A, LONG_B):
        cut = page.evaluate(
            "n => { const b = document.querySelector(`[data-show=\"${n}\"]`);"
            " return b.scrollWidth > b.clientWidth + 1; }", name)
        assert not cut, f"{name} is cut in the points list"
    # One dot per point in each of the two views, and no line yet.
    assert page.locator("#tp-map .tm-pt").count() == 2 * len(taught)
    assert page.locator("#tp-map .tm-route").count() == 0
    page.select_option("#sq-pick", "long_names")
    page.wait_for_selector("#tp-map .tm-route")
    assert page.locator("#tp-map .tm-route").count() == 2
    assert "3 targets" in page.inner_text("#tp-map-note")
    assert not _sideways(page)


def test_the_drawing_says_on_the_page_what_it_is_not(page, taught):
    """The line joins the targets with straight strokes. A joint move and an
    arc do not travel that way, and nothing in the drawing knows the cell.
    The card says both to the person looking at it, not only to whoever
    reads the code."""
    _open(page, "teach")
    page.select_option("#sq-pick", "long_names")
    page.wait_for_selector("#tp-map .tm-route")
    said = " ".join(page.inner_text(".teach-map").split())
    assert "not the path the tool takes" in said
    assert "nothing here knows what is in the way" in said


def test_the_drawing_is_left_alone_while_nothing_changes(page, taught):
    """Each dot carries its point's name for the pointer. A drawing that is
    built anew for every frame of an arm standing still takes the dot away
    from under the pointer before its name can show."""
    _open(page, "teach")
    page.wait_for_selector("#tp-map svg")
    same = page.evaluate(
        "async () => { const a = document.querySelector('#tp-map svg');"
        " await new Promise((r) => setTimeout(r, 1500));"
        " return a === document.querySelector('#tp-map svg'); }")
    assert same


def test_a_point_opens_its_numbers_and_actions_under_its_row(page, taught):
    _open(page, "teach")
    row = page.locator(f'tr[data-pt="{LONG_B}"]')
    assert not row.locator(".teach-pt-more").is_visible()
    page.click(f'[data-show="{LONG_B}"]')
    row = page.locator(f'tr[data-pt="{LONG_B}"]')
    assert row.locator(".teach-pt-more").is_visible()
    assert row.locator("[data-goto]").is_visible()
    # The drawing names the point that is open.
    assert LONG_B[:20] in page.inner_text("#tp-map")


def test_a_press_anywhere_on_a_point_row_opens_it(page, taught):
    _open(page, "teach")
    name = "P5"
    row = page.locator(f'tr[data-pt="{name}"]')
    if row.locator(".teach-pt-more").is_visible():
        page.click(f'[data-show="{name}"]')
    # The position under the name is part of the row, not of the button.
    page.locator(f'tr[data-pt="{name}"] .teach-xyz').click()
    row = page.locator(f'tr[data-pt="{name}"]')
    assert row.locator(".teach-pt-more").is_visible()
    # A press inside the open part does not close it again.
    row.locator(".teach-pt-more .mono").first.click()
    assert page.locator(
        f'tr[data-pt="{name}"] .teach-pt-more').is_visible()


def test_a_point_written_elsewhere_shows_when_teach_is_opened_again(page, taught):
    """A script or another console writes a point while this page is on
    another section. Opening Teach again read the sequences anew and not
    the points, so the new point was missing until the page was loaded
    again."""
    base, name = page.gateway, "written_elsewhere"
    _open(page, "teach")
    _open(page, "setup", "setup")
    token = _call(base, "POST", "/api/v1/control",
                  {"domains": ["config"], "client_id": "test-other"})["token"]
    try:
        _call(base, "PUT", f"/api/v1/poses/{name}", {
            "joints": [-170.0, -95.25, 110.5, -105.125, -89.9, 175.5],
            "tcp": [950.0, -500.0, 300.0, -179.987, 0.512, -180.0],
            "tool": 1, "wobj": 0, "overwrite": True}, token)
        _open(page, "teach")
        page.wait_for_selector(f'[data-show="{name}"]', timeout=5000)
    finally:
        _call(base, "DELETE", f"/api/v1/poses/{name}", token=token)
        _call(base, "DELETE", "/api/v1/control", token=token)
    _open(page, "setup", "setup")
    _open(page, "teach")
    assert page.locator(f'[data-show="{name}"]').count() == 0


def test_a_chosen_points_name_keeps_clear_of_the_drawings_headings(page, taught):
    """Each view has its heading in its top left corner. The highest point
    of all is drawn at the very top of the side view, and when it is also
    left of the others its name, shown when the point is chosen, was
    written across the heading. The numbers below put one point there:
    higher than every other by far, and left of them."""
    base, name = page.gateway, "corner_high_left"
    token = _call(base, "POST", "/api/v1/control",
                  {"domains": ["config"], "client_id": "test-corner"})["token"]
    try:
        _call(base, "PUT", f"/api/v1/poses/{name}", {
            "joints": [-170.0, -95.25, 110.5, -105.125, -89.9, 175.5],
            "tcp": [100.0, -500.0, 2500.0, -179.987, 0.512, -180.0],
            "tool": 1, "wobj": 0, "overwrite": True}, token)
        _open(page, "setup", "setup")      # the page reads its points
        _open(page, "teach")               # when it is opened
        page.wait_for_selector(f'[data-show="{name}"]')
        page.click(f'[data-show="{name}"]')
        page.wait_for_selector("#tp-map text.tm-n.sel")
        crossed = page.evaluate(
            "() => { const box = (e) => e.getBoundingClientRect();"
            " const hit = (a, b) => a.left < b.right && b.left < a.right"
            " && a.top < b.bottom && b.top < a.bottom;"
            " const heads = [...document.querySelectorAll("
            "'#tp-map text.tm-label')].map(box);"
            " return [...document.querySelectorAll('#tp-map text.tm-n.sel')]"
            ".filter((n) => heads.some((h) => hit(box(n), h)))"
            ".map((n) => n.textContent); }")
        assert page.locator("#tp-map text.tm-n.sel").count() == 2
        assert crossed == []
    finally:
        _call(base, "DELETE", f"/api/v1/poses/{name}", token=token)
        _call(base, "DELETE", "/api/v1/control", token=token)
        _open(page, "setup", "setup")
        _open(page, "teach")


def test_a_program_offered_again_does_not_push_another_offer_out(page):
    """Two new programs arrive, then the second arrives once more. Both
    offers stay: the repeated one replaces its own card, not the other's."""
    base = page.gateway
    token = _call(base, "POST", "/api/v1/control",
                  {"domains": ["program"], "client_id": "test-upload"})["token"]
    try:
        for name in ("offer_first.lua", "offer_second.lua", "offer_second.lua"):
            _call(base, "PUT", f"/api/v1/programs/{name}",
                  {"content": "-- nothing\n", "overwrite": True}, token)
            page.wait_for_function(
                "(n) => [...document.querySelectorAll('#toasts .toast.offer')]"
                ".some((c) => c.textContent.includes(n))", arg=name)
            page.wait_for_timeout(300)
        shown = page.locator("#toasts .toast.offer").all_inner_texts()
        assert len(shown) == 2
        assert any("offer_first.lua" in t for t in shown)
        assert any("offer_second.lua" in t for t in shown)
    finally:
        _call(base, "DELETE", "/api/v1/control", token=token)
        later = page.locator("#toasts .toast.offer button:text-is('Not now')")
        while later.count():
            later.first.click()


def test_a_press_anywhere_on_a_program_row_shows_it(page):
    """The row shows a pointer over all of it. A press on the size, beside
    the name, shows the program as a press on the name does."""
    base, name = page.gateway, "row_press.lua"
    token = _call(base, "POST", "/api/v1/control",
                  {"domains": ["program"], "client_id": "test-row"})["token"]
    try:
        _call(base, "PUT", f"/api/v1/programs/{name}",
              {"content": "-- nothing\n", "overwrite": True}, token)
    finally:
        _call(base, "DELETE", "/api/v1/control", token=token)
    _open(page, "programs", "programs")
    row = page.locator(f'tr[data-row="{name}"]')
    row.wait_for()
    later = page.locator("#toasts .toast.offer button:text-is('Not now')")
    while later.count():
        later.first.click()
    row.locator("td").nth(1).click()       # the size, beside the name
    page.wait_for_function(
        "(n) => document.getElementById('rl-name').value === n", arg=name,
        timeout=5000)
    assert "is-shown" in (row.get_attribute("class") or "")


def test_teach_follows_a_point_written_while_it_is_on_screen(page, taught):
    """A point from a script or another console appears without a reload,
    and one that is deleted goes."""
    _open(page, "teach")
    page.wait_for_selector(f'[data-show="{LONG_A}"]')
    base = page.gateway
    token = _call(base, "POST", "/api/v1/control",
                  {"domains": ["config"], "client_id": "test-live"})["token"]
    try:
        _call(base, "PUT", "/api/v1/poses/written_by_a_script", {
            "joints": [0.0, -90.0, 90.0, -90.0, -90.0, 0.0],
            "tcp": [500.0, 100.0, 300.0, 180.0, 0.0, 90.0],
            "tool": 1, "wobj": 0, "overwrite": True}, token)
        page.wait_for_selector('[data-show="written_by_a_script"]',
                               timeout=5000)
        _call(base, "DELETE", "/api/v1/poses/written_by_a_script",
              token=token)
        page.wait_for_selector('[data-show="written_by_a_script"]',
                               state="detached", timeout=5000)
    finally:
        _call(base, "DELETE", "/api/v1/control", token=token)


def test_a_point_someone_is_reading_stays_put_when_the_list_is_read_again(
        page, taught):
    """Somebody has a point open far down the list and reads its numbers
    while a script writes another one, with a name that sorts above it. The
    list is read again under them. Their point stays open and stays where
    it is on the screen: its buttons are go to and delete, and a row that
    slides under the pointer takes a press meant for something else."""
    _open(page, "teach")
    page.wait_for_selector('[data-show="P30"]', state="attached")
    if "is-shown" not in (page.get_attribute('tr[data-pt="P30"]', "class") or ""):
        page.click('[data-show="P30"]')
    page.locator('tr[data-pt="P30"]').scroll_into_view_if_needed()
    assert page.evaluate("document.querySelector('.teach-list').scrollTop") > 0, (
        "the list is not scrolled, so this would prove nothing")
    top = ("Math.round(document.querySelector('tr[data-pt=\"P30\"]')"
           ".getBoundingClientRect().top)")
    before = page.evaluate(top)
    with _a_point_from_elsewhere(page.gateway, "A_written_above", "test-open"):
        page.wait_for_selector('[data-show="A_written_above"]',
                               state="attached", timeout=5000)
        assert "is-shown" in page.get_attribute('tr[data-pt="P30"]', "class"), (
            "the point somebody was reading closed under them")
        assert abs(page.evaluate(top) - before) <= 2, (
            "the point somebody was reading moved under them")
    # And when the point above is deleted again.
    page.wait_for_selector('[data-show="A_written_above"]', state="detached",
                           timeout=5000)
    assert abs(page.evaluate(top) - before) <= 2


@pytest.fixture
def scripted(page):
    """A second console on the same gateway whose event stream is the
    test's to write: what arrives on /ws/events is what the test sends. So
    an event can carry a count of dropped ones, fifty can come at once, and
    a point written through the API reaches this console only when the test
    says so."""
    other = page.context.browser.new_page(
        viewport={"width": 1440, "height": 900})
    sockets = []
    other.route_web_socket(re.compile(r"/ws/events"),
                           lambda ws: sockets.append(ws))
    try:
        other.goto(f"{page.gateway}/console/")
        other.wait_for_function(
            "document.getElementById('sc-stream-text').textContent"
            " === 'live'", timeout=15000)
        deadline = time.time() + 5
        while not sockets and time.time() < deadline:
            other.wait_for_timeout(50)
        assert sockets, "the console never opened its event stream"
        other.gateway = page.gateway
        other.say = lambda **event: sockets[-1].send(json.dumps(event))
        yield other
    finally:
        other.close()


def test_a_gap_in_the_events_is_said_whichever_event_carries_it(scripted):
    """The gateway counts the events it had to drop for a console that fell
    behind, and puts the count on the next event it sends, whatever that
    event is. Here it rides on a fault clearing. That event has a handler of
    its own, and the count was read only after every such handler had
    returned, so the gap was said by luck."""
    scripted.say(kind="fault.cleared", main=1, sub=113, dropped=7)
    scripted.wait_for_function(
        "document.getElementById('log').textContent.includes('7 event')",
        timeout=5000)


def test_after_a_gap_teach_reads_its_points_again(scripted, taught):
    """What was dropped is not known. It may have been a point being
    written, so Teach reads its points again after a gap."""
    _open(scripted, "teach")
    scripted.wait_for_selector(f'[data-show="{LONG_A}"]')
    with _a_point_from_elsewhere(scripted.gateway, "written_in_the_gap",
                                 "test-gap"):
        # The point's own event never arrives here: this stream is the
        # test's. All this console hears is that it missed something.
        scripted.say(kind="telemetry.up", dropped=3)
        scripted.wait_for_selector('[data-show="written_in_the_gap"]',
                                   timeout=5000)


def test_fifty_point_events_at_once_are_one_read(scripted, taught):
    """A script may write fifty points in a second. Teach reads them once,
    when the burst is over."""
    _open(scripted, "teach")
    scripted.wait_for_selector(f'[data-show="{LONG_A}"]')
    reads = _reads_of_the_points(scripted)
    scripted.wait_for_timeout(1200)
    assert reads == [], "Teach reads its points while nothing happens"
    for i in range(50):
        scripted.say(kind="audit.poses.write", name=f"burst_{i}",
                     actor="a script")
    scripted.wait_for_timeout(1500)
    assert len(reads) == 1, f"{len(reads)} reads of the points for one burst"


def test_a_slow_older_answer_does_not_put_the_older_list_back(scripted, taught):
    """Two reads of the points can answer in the wrong order. The first is
    slow; a point is written; the second read answers at once and the page
    shows the point. When the first answer comes in at last it holds the
    list from before, and it must not replace the newer one."""
    _open(scripted, "teach")
    scripted.wait_for_selector(f'[data-show="{LONG_A}"]')
    slow = []

    def first_is_slow(route):
        if slow:
            route.continue_()
        else:
            # The gateway's answer as of now, kept back by the test.
            slow.append((route, route.fetch()))

    scripted.route(re.compile(r"/api/v1/poses$"), first_is_slow)
    try:
        scripted.say(kind="audit.poses.write", name="anything")
        deadline = time.time() + 5
        while not slow and time.time() < deadline:
            scripted.wait_for_timeout(50)
        assert slow, "the first read never started"
        with _a_point_from_elsewhere(scripted.gateway, "written_second",
                                     "test-order"):
            scripted.say(kind="audit.poses.write", name="written_second")
            scripted.wait_for_selector('[data-show="written_second"]',
                                       timeout=5000)
            route, older = slow[0]
            route.fulfill(response=older)
            scripted.wait_for_timeout(700)
            assert scripted.locator('[data-show="written_second"]').count(), (
                "the slow answer put the older list back")
    finally:
        scripted.unroute(re.compile(r"/api/v1/poses$"))


def test_a_read_of_the_points_that_fails_does_not_say_there_are_none(
        scripted, taught):
    """A list that reads itself again can fail by itself: the gateway is
    busy for a moment. That is not "no points yet". The page says the read
    failed, and reads again when asked."""
    _open(scripted, "teach")
    scripted.wait_for_selector(f'[data-show="{LONG_A}"]')
    rows = scripted.locator('#tp-rows tr[data-pt]').count()
    busy = [True]

    def busy_once(route):
        if busy[0]:
            route.fulfill(status=503, content_type="application/json",
                          body='{"detail": "the point store is busy"}')
        else:
            route.continue_()

    scripted.route(re.compile(r"/api/v1/poses$"), busy_once)
    try:
        scripted.say(kind="audit.poses.write", name="anything")
        scripted.wait_for_function(
            "!document.querySelector('#tp-rows tr[data-pt]')", timeout=5000)
        said = scripted.locator('#tp-rows').inner_text()
        assert "no points yet" not in said, said
        assert "could not be read" in said, said
        assert "the point store is busy" in said, said
        busy[0] = False
        scripted.click('#tp-rows [data-reread]')
        scripted.wait_for_selector(f'[data-show="{LONG_A}"]', timeout=5000)
        assert scripted.locator('#tp-rows tr[data-pt]').count() == rows
    finally:
        scripted.unroute(re.compile(r"/api/v1/poses$"))


def test_a_press_right_after_the_rows_moved_is_not_taken(scripted, taught):
    """Where the list cannot be held still (it is shorter than its box, so
    there is nothing to scroll), a point written above moves every row
    down. A press in the first moments after that was aimed at what stood
    there before. Go to moves the arm and delete asks nothing for a point
    that is not used, so such a press does nothing and says so. A press a
    moment later is taken.

    The point here is one a sequence uses, so the press that is taken ends
    in the page's question and not in a delete."""
    scripted.set_viewport_size({"width": 1440, "height": 3000})
    # Delete is a write to the gateway's points, so it needs control, as
    # the gateway does; without it the button is off. The point "from
    # elsewhere" is then written under this console's own lease, since a
    # second client cannot hold config beside it.
    with scripted.expect_response(
            lambda r: r.url.endswith("/api/v1/control")
            and r.request.method == "POST") as took:
        scripted.click("#btn-lease")
    token = took.value.json()["token"]
    scripted.wait_for_function(
        "document.getElementById('lease-title').textContent === 'In control'",
        timeout=5000)
    _open(scripted, "teach")
    scripted.wait_for_selector(f'[data-show="{LONG_A}"]')
    assert scripted.evaluate(
        "(() => { const b = document.querySelector('.teach-list');"
        " return b.scrollHeight <= b.clientHeight + 1; })()"), (
        "the list scrolls, so it can be held still and this proves nothing")
    asked = []
    scripted.on("request", lambda r: asked.append(r.url)
                if "/api/v1/poses/P7/" in r.url else None)
    scripted.click('[data-show="P7"]')
    delete = scripted.locator('tr[data-pt="P7"] [data-del="P7"]')
    delete.wait_for(state="visible")
    top = delete.bounding_box()["y"]
    _call(scripted.gateway, "PUT", "/api/v1/poses/A_written_above", POINT,
          token)
    try:
        scripted.say(kind="audit.poses.write", name="A_written_above")
        # Pressed in the page, in the frame the row is seen to have moved:
        # a press sent from here could arrive after the moment has passed.
        scripted.evaluate(
            """y => new Promise((done) => {
              const look = () => {
                const b = document.querySelector('[data-del="P7"]');
                if (b && b.getBoundingClientRect().top > y + 10) {
                  b.click(); done();
                } else requestAnimationFrame(look);
              };
              look();
            })""", top)
        scripted.wait_for_function(
            "document.getElementById('toasts').textContent"
            ".includes('nothing was done')", timeout=3000)
        scripted.wait_for_timeout(900)
        assert asked == [], "the press was taken: the page asked about P7"
        delete.click()
        # The dialog is made the first time one is shown.
        scripted.wait_for_function(
            "(document.getElementById('dlg-title') || {}).textContent"
            " === 'Delete P7?'", timeout=3000)
        assert asked and asked[0].endswith("/api/v1/poses/P7/usage")
        scripted.click("#dlg-cancel")
    finally:
        with contextlib.suppress(Exception):
            _call(scripted.gateway, "DELETE", "/api/v1/poses/A_written_above",
                  token=token)
        # Release from Teach: the button is on Operate.
        scripted.evaluate("document.getElementById('btn-lease').click()")
    points = _call(scripted.gateway, "GET", "/api/v1/poses")["poses"]
    assert "P7" in [p["name"] for p in points]


def test_programs_is_three_columns_and_a_message_stays_off_run_and_stop(page):
    _open(page, "programs", "programs")
    page.wait_for_selector("#ex-run")
    xs = page.evaluate(
        "['.prog-list', '#prog-release', '.prog-run'].map("
        "s => Math.round(document.querySelector(s).getBoundingClientRect().left))")
    assert xs[0] < xs[1] < xs[2], xs
    page.evaluate("""() => {
        const t = document.getElementById('toasts');
        for (let i = 0; i < 3; i++) {
          const d = document.createElement('div');
          d.className = 'toast err test-toast';
          d.textContent = 'could not read the list: the gateway did not answer';
          t.append(d);
        }}""")
    hit = page.evaluate("""() => {
        const r = document.getElementById('toasts').getBoundingClientRect();
        return ['#ex-run', '#ex-stop', '#btn-stop', '.prog-list .seg'].filter((s) => {
          const el = document.querySelector(s);
          if (!el) return false;
          const q = el.getBoundingClientRect();
          return q.left < r.right && q.right > r.left
              && q.top < r.bottom && q.bottom > r.top;
        });}""")
    page.evaluate(
        "document.querySelectorAll('.test-toast').forEach(e => e.remove())")
    assert hit == [], f"a message covers {hit}"
    assert not _sideways(page)


def test_setup_shows_one_step_at_a_time(page):
    _open(page, "setup", "setup")
    page.wait_for_selector("#su-steps")
    # What is drawn, not what is marked hidden: a display rule of the page's
    # own beats the hidden attribute, and all three cards would show.
    shown = "[...document.querySelectorAll('.setup-stage > [data-step]')]" \
            ".filter(c => getComputedStyle(c).display !== 'none'" \
            " && c.getBoundingClientRect().height > 0)" \
            ".map(c => c.dataset.step)"
    assert page.evaluate(shown) == ["payload"]
    page.click('#su-steps [data-step="frame"]')
    assert page.evaluate(shown) == ["frame"]
    assert page.get_attribute(
        '#su-steps [data-step="frame"]', "aria-selected") == "true"
    # What the controller holds stays beside every step.
    assert page.locator("#su-status").is_visible()
    page.click('#su-steps [data-step="payload"]')
    assert not _sideways(page)


def test_the_overview_has_recent_faults_and_claims_none_it_was_not_given(page):
    _open(page, "diagnose", "overview")
    page.wait_for_function(
        "!document.querySelector('#ov-recent').textContent.includes('reading')")
    text = page.inner_text("#ov-recent")
    assert "No controller log kept yet" in text
    assert page.locator("#ov-recent tr").count() == 0


def test_the_overview_says_when_the_newest_faults_log_is_still_waiting(page):
    """The table lists kept logs. The newest fault may have none yet: the
    controller refused the fetch, or the gateway's own limit on fetches held
    it back. Without the note the table's first row reads as the last fault."""
    answer = {
        "logs": [
            {"id": "20261223T143522Z_1-113", "fault": "1/113",
             "fault_at": 1798036522.0, "fetched_at": 1798036527.0,
             "reason": None, "recording": None, "bytes": 512, "lines": 10},
            {"id": "20261223T143453Z_1-22", "fault": "1/22",
             "fault_at": 1798036493.0, "fetched_at": 1798036498.0,
             "reason": None, "recording": None, "bytes": 498, "lines": 8}],
        "fetch": {"enabled": True, "delay_s": 5.0, "keep": 20, "pending": {
            "fault": "1/25", "waiting_for": "the fault to clear",
            "last_refusal": "the controller log was fetched 11s ago; the "
                            "next fetch is allowed in 4s."}}}
    page.route("**/api/v1/errors/logs", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(answer)))
    try:
        _open(page, "diagnose", "overview")
        page.click("#ov-refresh")
        page.wait_for_selector("#ov-recent tbody tr")
        text = " ".join(page.inner_text("#ov-recent").split())
        assert page.locator("#ov-recent tbody tr").count() == 2
        assert "Log for fault 1/25 not fetched yet" in text
        assert "fetched 11s ago" in text
        # The note stands before the table, where the newest row would be.
        assert text.index("1/25") < text.index("1/113")
    finally:
        page.unroute("**/api/v1/errors/logs")


def test_no_working_page_pushes_sideways_on_a_small_screen(page, taught):
    page.set_viewport_size({"width": 1024, "height": 768})
    try:
        for section, tab in (("programs", "programs"), ("teach", None),
                             ("setup", "setup"), ("diagnose", "overview")):
            _open(page, section, tab)
            assert not _sideways(page), f"{section} scrolls sideways at 1024"
    finally:
        page.set_viewport_size({"width": 1440, "height": 900})


# What the gateway answers on GET /force/control after a force-limit fault:
# force control may still be on, and programs that move with it are blocked.
FORCE_BLOCKED = {
    "state": "may_be_on", "since": 1798036522.2, "fault": "1/113",
    "reason": "fault 1/113 ended or refused a force-controlled move; the "
              "program's FT_Control(0, ...) line may not have run",
    "readable": False,
    "why_not_read": "no call on robot software 3.8 reports whether "
                    "FT_Control is on; this is the gateway's own record",
    "off_available": False, "off_measured_on": ["3.8.1.1"],
    "force_motion": {
        "blocked": True, "since": 1798036395.5, "fault": "1/113",
        "reason": "fault 1/113: a force-limit fault left the controller's "
                  "planner giving a wrong first target to every move made "
                  "with force control on, until a restart",
        "what_is_refused": "starting a program that moves while FT_Control "
                           "is on (direct calls and helpers)",
        "what_to_do": "Restart the controller (power-cycle), then confirm "
                      "it. Or prove it in the air: allow one small verify "
                      "move under force control, run it, and if no force "
                      "fault follows, mark it verified."},
    "what_to_do": "Switch force control off before the next force program, "
                  "or make sure that program calls FT_Control(0, ...) "
                  "before its first move."}


def test_the_force_notice_stays_readable_on_a_narrow_screen(page):
    """After a force-limit fault the notice holds a paragraph and four
    buttons. In one row on a narrow screen the buttons take the width and
    the paragraph becomes a column a few words wide and most of the screen
    tall, at the moment somebody has to read it."""
    page.route("**/api/v1/force/control", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps(FORCE_BLOCKED)))
    page.set_viewport_size({"width": 820, "height": 900})
    try:
        page.reload()
        page.wait_for_selector("#force-banner.show")
        for button in ("restarted", "allow", "verified", "off"):
            assert page.is_visible(f"#force-banner-{button}")
        wide, tall = page.evaluate(
            "() => { const t = document.getElementById('force-banner-text')"
            ".getBoundingClientRect(); const b = document.getElementById("
            "'force-banner').getBoundingClientRect();"
            " return [t.width, b.height]; }")
        assert wide >= 320, f"the notice's text is {wide:.0f} px wide"
        assert tall <= 300, f"the notice is {tall:.0f} px tall"
        assert not _sideways(page)
    finally:
        page.unroute("**/api/v1/force/control")
        page.set_viewport_size({"width": 1440, "height": 900})
        page.reload()
        page.wait_for_function(
            "document.getElementById('sc-stream-text').textContent"
            " === 'live'", timeout=15000)
