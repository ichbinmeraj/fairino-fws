"""What the console shows when a stop did not do all of its work.

Two places tell a person at the console about a stop: the card for a stop
that the gateway ran by itself because a client's control ran out (the
event `audit.watchdog.stop`), and what follows a press of the page's own
STOP. The gateway reports with both which steps failed (`ok`, `failed`) and
whether its safe outputs read at their safe values afterwards
(`outputs_confirmed`, `outputs`).

Seen on the simulator (2 Jan 2027): a script held control and a program
ran. The script stopped renewing while the controller refused ProgramStop,
ImmStopJOG and StopMotion. The gateway's record said `ok` false and named
the three, the program ran on with nobody in control, and the console's
red card read "Watchdog STOPPED the arm". The first test here is that
look, with the controller of refusing_sim.py.

The others stand between the page and the gateway, as
test_stop_notice_page.py does: they hand the page the event as the gateway
sends it, and change the answer to the page's STOP on its way back. The
words themselves are held by tests/console/
test_what_the_console_says_after_a_stop.py.

The last part is the stop of a program: the Stop of the Programs page and
the one of the Develop workbench, which both ask POST /execution/stop. Seen
on the simulator the same day, with a controller that refused ProgramStop
and StopMotion: the Programs page wrote "stop" into its activity list as it
does for a stop that went through, showed no card, and the program ran on.
And the workbench's Stop was marked as a command, so a page that was not in
control had it greyed out: with another client's program running, a press
sent nothing.

On the simulator. Skipped where Playwright or Chromium is missing, as the
other files here are.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import sys
import time
import types
import urllib.request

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
REFUSED = ["ProgramStop", "ImmStopJOG", "StopMotion"]
CHECK = "Check the robot; use the pendant or the E-stop if it still moves."

#: The event of a stop whose calls the controller refused, as the gateway
#: sent it in the look above.
FAILED = {
    "kind": "audit.watchdog.stop", "action": "watchdog.stop",
    "actor": "a-script", "reason": "lease expired without renewal",
    "domains": ["motion", "program"], "held_s": 6.3, "renewals": 0,
    "results": {
        "safe_outputs": [],
        "ProgramStop": "error: ProgramStop: fault -1: ProgramStop refused",
        "ImmStopJOG": "error: ImmStopJOG: fault -1: ImmStopJOG refused",
        "StopMotion": "error: StopMotion: fault -1: StopMotion refused",
        "runners": "0 aborted", "safe_outputs_after_program_stop": []},
    "ok": False, "failed": REFUSED, "outputs_confirmed": None, "outputs": []}
#: One that the controller took.
THROUGH = {**FAILED, "ok": True, "failed": [], "results": {
    "safe_outputs": [], "ProgramStop": "ok", "ImmStopJOG": "ok",
    "StopMotion": "ok", "runners": "0 aborted",
    "safe_outputs_after_program_stop": []}}
GUN_ON = {"output": "spray gun", "expected": 0, "read": 1,
          "confirmed": False}
#: One that the controller took, after which an output still reads "on".
OUTPUT_ON = {**THROUGH, "outputs_confirmed": False, "outputs": [GUN_ON]}
GUN_SAID = ("an output is not at its safe value after it (spray gun reads "
            "1, safe value 0)")


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        try:
            chromium = p.chromium.launch(
                executable_path=os.environ.get("FWS_CHROMIUM") or None)
        except pw.Error as e:
            if REQUIRED:
                raise
            pytest.skip(f"no Chromium to launch: {e}")
        yield chromium
        chromium.close()


@pytest.fixture(scope="module")
def site(tmp_path_factory, start_gateway, browser):
    with start_gateway(SIMULATOR, tmp_path_factory.mktemp("gateway")) as url:
        yield types.SimpleNamespace(url=url, browser=browser)


@pytest.fixture(scope="module")
def refusing(tmp_path_factory, start_gateway, browser):
    """A gateway whose simulated controller runs a program, and refuses
    the calls of a stop once the plan says so."""
    folder = tmp_path_factory.mktemp("refusing")
    plan = folder / "plan.json"
    plan.write_text(json.dumps({"program": 2}))
    command = [sys.executable, str(HERE / "refusing_sim.py"), str(plan)]
    with start_gateway(command, folder) as url:
        yield types.SimpleNamespace(url=url, browser=browser, plan=plan)


@pytest.fixture(scope="module")
def taking(tmp_path_factory, start_gateway, browser):
    """A gateway whose simulated controller runs a program and takes
    every call: nothing is ever refused here."""
    folder = tmp_path_factory.mktemp("taking")
    plan = folder / "plan.json"
    plan.write_text(json.dumps({"program": 2}))
    command = [sys.executable, str(HERE / "refusing_sim.py"), str(plan)]
    with start_gateway(command, folder) as url:
        yield types.SimpleNamespace(url=url, browser=browser, plan=plan)


def _call(base, method, path, body=None, token=None):
    req = urllib.request.Request(
        base + "/api/v1" + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"content-type": "application/json",
                 **({"X-FWS-Control-Token": token} if token else {})})
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


def _console(site):
    """The console on Operate with live data."""
    page = site.browser.new_context(
        viewport={"width": 1440, "height": 900}).new_page()
    page.goto(f"{site.url}/console/#operate")
    page.wait_for_function("document.body.dataset.stream === 'live'",
                           timeout=15000)
    return page


def _log(page):
    return [" ".join(line.split())
            for line in page.locator("#log > div span").all_inner_texts()]


def _stays(page, toast):
    """An ordinary notice is gone after six seconds."""
    page.wait_for_timeout(6600)
    return toast.is_visible()


# ------------------------------------------- the look: a refusing controller
def test_a_stop_that_the_controller_refused_is_not_called_a_stop(refusing):
    page = _console(refusing)
    try:
        # A script takes control, as one that drives a run does, and a
        # program runs.
        _call(refusing.url, "POST", "/control", {
            "client_id": "a-script", "domains": ["motion", "program"],
            "ttl_s": 5})
        assert _call(refusing.url, "GET", "/execution")["state"] == "running"
        # From here the controller takes no stop, and the script renews
        # nothing: its control runs out and the gateway runs its stop.
        refusing.plan.write_text(json.dumps(
            {"program": 2, "refuse": REFUSED}))
        card = page.locator("#toasts .toast", has_text="a-script")
        card.wait_for(timeout=20000)
        text = " ".join(card.inner_text().split())

        assert "STOPPED" not in text
        assert text == (
            "Control held by a-script ran out. The gateway ran its stop, "
            "but part of it failed (ProgramStop, ImmStopJOG, StopMotion). "
            "The arm was moving or a program was running. " + CHECK)
        assert "err" in card.get_attribute("class").split()
        assert ("watchdog stop (a-script: lease expired without renewal): "
                "part of it failed (ProgramStop, ImmStopJOG, StopMotion)"
                ) in _log(page)
        # And so it is: the program runs on, and nobody is in control.
        assert _call(refusing.url, "GET", "/execution")["state"] == "running"
        assert _call(refusing.url, "GET", "/control")["holders"] == {}
        assert _stays(page, card)
    finally:
        page.context.close()


def test_the_pages_own_stop_says_what_the_controller_refused(refusing):
    refusing.plan.write_text(json.dumps({"program": 2, "refuse": REFUSED}))
    page = _console(refusing)
    try:
        page.wait_for_timeout(600)        # the plan is read ten times a second
        page.click("#btn-stop")
        card = page.locator("#toasts .toast", has_text="STOP was sent")
        card.wait_for(timeout=10000)
        said = ("STOP was sent, but part of it failed (ProgramStop, "
                "ImmStopJOG, StopMotion). " + CHECK)
        assert " ".join(card.inner_text().split()) == said
        assert "err" in card.get_attribute("class").split()
        assert said in _log(page)
    finally:
        page.context.close()


# ------------------------------------ the event, handed to the page as sent
class Between:
    """Stands between the gateway's status stream and the page. `change`
    takes a frame and returns the frame to hand on, or None to hold it
    back; while it is unset every frame goes through as sent."""

    def __init__(self):
        self.change = None
        self.sent = 0

    def __call__(self, ws):
        server = ws.connect_to_server()

        def hand_on(message):
            if self.change is None:
                ws.send(message)
                return
            self.sent += 1
            frame = self.change(json.loads(message), self.sent)
            if frame is not None:
                ws.send(json.dumps(frame))
        server.on_message(hand_on)


def _open(site):
    """The console on Operate with live data, the arm at rest for longer
    than the page's three seconds. Returns the page, the stream's
    go-between, and a function that hands the page an event and returns
    the card it shows for it."""
    page = site.browser.new_context(
        viewport={"width": 1440, "height": 900}).new_page()
    between, sockets = Between(), []
    page.route_web_socket(re.compile(r".*/ws/state.*"),
                          lambda ws: between(ws))
    page.route_web_socket(re.compile(r"/ws/events"),
                          lambda ws: sockets.append(ws))
    page.goto(f"{site.url}/console/#operate")
    page.wait_for_function("document.body.dataset.stream === 'live'",
                           timeout=15000)
    deadline = time.time() + 5
    while not sockets and time.time() < deadline:
        page.wait_for_timeout(50)
    assert sockets
    page.wait_for_timeout(3500)

    def say(event):
        sockets[-1].send(json.dumps(event))
        toast = page.locator("#toasts .toast").last
        toast.wait_for(timeout=5000)
        return toast

    return page, between, say


def _moving(frame, n):
    joints = list(frame["joints"])
    joints[0] += 0.5 * n
    return {**frame, "joints": joints}


def _held(frame, n):
    return None


def _text(toast):
    return " ".join(toast.inner_text().split())


def _is_red(toast):
    return "err" in toast.get_attribute("class").split()


class TestAStopTheGatewayRanByItself:
    def test_one_that_failed_with_the_arm_seen_moving(self, site):
        page, between, say = _open(site)
        try:
            between.change = _moving
            page.wait_for_timeout(600)
            card = say(FAILED)
            assert "STOPPED" not in _text(card)
            assert _text(card) == (
                "Control held by a-script ran out. The gateway ran its "
                "stop, but part of it failed (ProgramStop, ImmStopJOG, "
                "StopMotion). The arm was moving or a program was running. "
                + CHECK)
            assert _is_red(card)
        finally:
            page.context.close()

    def test_one_that_failed_with_the_arm_at_rest_is_no_passing_notice(
            self, site):
        """Until this it was the notice for a closed tab: "the arm was
        already still", gone after six seconds."""
        page, _between, say = _open(site)
        try:
            card = say(FAILED)
            assert "already still" not in _text(card)
            assert _text(card) == (
                "Control held by a-script ran out. The gateway ran its "
                "stop, but part of it failed (ProgramStop, ImmStopJOG, "
                "StopMotion). The arm read as still here. " + CHECK)
            assert _is_red(card)
            assert _stays(page, card)
        finally:
            page.context.close()

    def test_one_that_failed_where_the_page_was_not_seeing_the_arm(
            self, site):
        page, between, say = _open(site)
        try:
            between.change = _held
            page.wait_for_function(
                "document.body.dataset.stream === 'stale'", timeout=8000)
            card = say(FAILED)
            assert _text(card) == (
                "Control held by a-script ran out. The gateway ran its "
                "stop, but part of it failed (ProgramStop, ImmStopJOG, "
                "StopMotion). This console had no live data from the "
                "robot, so it cannot tell whether the arm was moving. "
                + CHECK)
            assert _is_red(card)
        finally:
            page.context.close()

    def test_the_activity_list_says_what_failed(self, site):
        page, _between, say = _open(site)
        try:
            say(FAILED)
            assert ("watchdog stop (a-script: lease expired without "
                    "renewal): part of it failed (ProgramStop, ImmStopJOG, "
                    "StopMotion)") in _log(page)
        finally:
            page.context.close()

    def test_an_output_that_still_reads_on_is_a_card_that_stays(self, site):
        """With the arm at rest too: the stop went through, and the tool
        it should have switched off is still on."""
        page, _between, say = _open(site)
        try:
            card = say(OUTPUT_ON)
            assert _text(card) == (
                "Control held by a-script ran out. The gateway ran its "
                f"stop, but {GUN_SAID}. The arm read as still here. "
                + CHECK)
            assert _is_red(card)
            assert _stays(page, card)
            assert ("watchdog stop (a-script: lease expired without "
                    f"renewal): {GUN_SAID}") in _log(page)
        finally:
            page.context.close()

    def test_one_that_went_through_is_told_as_before(self, site):
        """The report is there and says that nothing fell short."""
        page, between, say = _open(site)
        try:
            notice = say(THROUGH)
            assert "already still" in _text(notice)
            assert not _is_red(notice)
            between.change = _moving
            page.wait_for_timeout(600)
            card = say(THROUGH)
            assert _text(card) == ("Watchdog STOPPED the arm — a-script "
                                   "stopped renewing its lease")
            assert _is_red(card)
            assert ("watchdog stop (a-script: lease expired without "
                    "renewal)") in _log(page)
        finally:
            page.context.close()


# ------------------------------------------------------ the page's own STOP
def _stop_answers(page, change):
    """The gateway's answer to the page's STOP goes through `change` on
    its way back. The stop itself is sent to the simulator as it is."""
    def on_stop(route):
        response = route.fetch()
        route.fulfill(response=response, json=change(response.json()))
    page.route("**/api/v1/motion/stop", on_stop)


class TestThePagesOwnStop:
    def test_an_output_that_still_reads_on_is_said(self, site):
        """Until this the page wrote "standstill confirmed by telemetry"
        into its list and showed no card: true of the arm, and nothing
        about the tool."""
        page = _console(site)
        try:
            _stop_answers(page, lambda said: {
                **said, "ok": True, "failed": [], "confirmed": True,
                "outputs_confirmed": False, "outputs": [GUN_ON]})
            page.click("#btn-stop")
            card = page.locator("#toasts .toast", has_text="STOP was sent")
            card.wait_for(timeout=10000)
            said = f"STOP was sent, but {GUN_SAID}. {CHECK}"
            assert _text(card) == said
            assert _is_red(card)
            assert said in _log(page)
            assert "STOP: standstill confirmed by telemetry" not in _log(page)
            assert _stays(page, card)
        finally:
            page.context.close()

    def test_one_that_did_all_of_it_shows_no_card(self, site):
        page = _console(site)
        try:
            _stop_answers(page, lambda said: {
                **said, "ok": True, "failed": [], "confirmed": True,
                "outputs_confirmed": True,
                "outputs": [{**GUN_ON, "read": 0, "confirmed": True}]})
            page.click("#btn-stop")
            page.wait_for_function(
                "[...document.querySelectorAll('#log > div span')].some("
                "(s) => s.textContent.startsWith('STOP'))", timeout=10000)
            assert "STOP: standstill confirmed by telemetry" in _log(page)
            assert page.locator("#toasts .toast.err").count() == 0
            assert page.locator("#toasts .toast",
                                has_text="STOP").count() == 0
        finally:
            page.context.close()

    def test_standstill_that_was_not_confirmed_is_a_notice(self, site):
        page = _console(site)
        try:
            _stop_answers(page, lambda said: {
                **said, "ok": True, "failed": [], "confirmed": None,
                "outputs_confirmed": None, "outputs": []})
            page.click("#btn-stop")
            card = page.locator("#toasts .toast", has_text="STOP was sent")
            card.wait_for(timeout=10000)
            assert _text(card) == (
                "STOP was sent. Fresh telemetry has not confirmed "
                "standstill, so check the robot.")
            assert "warn" in card.get_attribute("class").split()
            assert not _is_red(card)
        finally:
            page.context.close()


# ------------------------------------------------------ the stop of a program
BUTTONS = [("programs", "#ex-stop"), ("develop", "#wb-stop")]
PROGRAM_REFUSED = ("Program stop was sent, but part of it failed "
                   "(ProgramStop, StopMotion). " + CHECK)


def _at(site, tab, button):
    """The console on one of its pages, with live data and the button."""
    page = site.browser.new_context(
        viewport={"width": 1440, "height": 900}).new_page()
    page.goto(f"{site.url}/console/#{tab}")
    page.wait_for_function("document.body.dataset.stream === 'live'",
                           timeout=15000)
    page.locator(button).wait_for(timeout=15000)
    return page


def _state(site):
    return _call(site.url, "GET", "/execution")["state"]


def _until(site, state, within=10.0):
    deadline = time.time() + within
    while _state(site) != state and time.time() < deadline:
        time.sleep(0.1)
    return _state(site)


def _a_program_runs(site, refuse=()):
    """Set the simulated program running, again if a stop ended it. The
    plan is read ten times a second, and the state is set when what the
    plan says of it changes."""
    for program in (1, 2):
        site.plan.write_text(json.dumps(
            {"program": program, "refuse": list(refuse)}))
        time.sleep(0.4)
    assert _until(site, "running") == "running"


def _workbench_said(page):
    return [" ".join(line.split()) for line in
            page.locator("#wb-outlog > div").all_inner_texts()]


def test_the_workbench_stop_needs_no_control(taking):
    """Another client's program runs, and this page is not in control. The
    gateway's program stop needs no control, so the button needs none."""
    _a_program_runs(taking)
    lease = _call(taking.url, "POST", "/control", {
        "client_id": "a-script", "domains": ["motion", "program"],
        "ttl_s": 60})
    page = _at(taking, "develop", "#wb-stop")
    try:
        assert page.evaluate(
            "document.getElementById('btn-lease').dataset.state") == "free"
        button = page.locator("#wb-stop")
        assert button.is_enabled()
        button.click()
        assert _until(taking, "stopped") == "stopped"
        assert any(line.endswith(" stop") for line in _workbench_said(page))
    finally:
        _call(taking.url, "DELETE", "/control", token=lease["token"])
        page.context.close()


@pytest.mark.parametrize("tab, button", BUTTONS)
def test_a_program_stop_says_what_the_controller_refused(
        refusing, tab, button):
    _a_program_runs(refusing, refuse=REFUSED)
    page = _at(refusing, tab, button)
    try:
        page.wait_for_timeout(600)        # the plan is read ten times a second
        page.click(button)
        card = page.locator("#toasts .toast", has_text="Program stop")
        card.wait_for(timeout=10000)
        assert _text(card) == PROGRAM_REFUSED
        assert _is_red(card)
        assert PROGRAM_REFUSED in _log(page)
        if tab == "develop":
            assert any(line.endswith(PROGRAM_REFUSED)
                       for line in _workbench_said(page))
        # And so it is: the program runs on.
        assert _state(refusing) == "running"
        assert _stays(page, card)
    finally:
        page.context.close()


@pytest.mark.parametrize("tab, button", BUTTONS)
def test_a_program_stop_that_went_through_reads_as_before(
        taking, tab, button):
    _a_program_runs(taking)
    page = _at(taking, tab, button)
    try:
        page.click(button)
        assert _until(taking, "stopped") == "stopped"
        page.wait_for_timeout(800)
        said = _log(page) if tab == "programs" else _workbench_said(page)
        assert any(line == "stop" or line.endswith(" stop") for line in said)
        assert not page.locator("#toasts .toast",
                                has_text="Program stop").count()
    finally:
        page.context.close()


@pytest.mark.parametrize("tab, button", BUTTONS)
def test_a_program_stop_that_got_no_answer_is_a_card_that_stays(
        taking, tab, button):
    """Until this it was "stop: ..." on a notice that passes, and in the
    workbench a line in its output list and nothing else."""
    page = _at(taking, tab, button)
    try:
        page.route("**/api/v1/execution/stop", lambda route: route.abort())
        page.click(button)
        card = page.locator("#toasts .toast", has_text="Program stop")
        card.wait_for(timeout=10000)
        text = _text(card)
        assert text.startswith("Program stop did not get through: ")
        assert text.endswith(" Use the pendant or the E-stop.")
        assert _is_red(card)
        assert text in _log(page)
        assert _stays(page, card)
    finally:
        page.context.close()


@pytest.mark.parametrize("tab, button", BUTTONS)
def test_an_answer_that_says_nothing_of_the_stop_is_not_taken_for_one(
        taking, tab, button):
    """The route answers 200 whatever became of its calls. An answer
    without them, as a proxy in between could give, is said as that."""
    untold = ("Program stop was sent. The gateway's answer does not say "
              "what came of it, so check the robot.")
    page = _at(taking, tab, button)
    try:
        page.route("**/api/v1/execution/stop",
                   lambda route: route.fulfill(json={}))
        page.click(button)
        notice = page.locator("#toasts .toast", has_text="Program stop")
        notice.wait_for(timeout=10000)
        assert _text(notice) == untold
        assert "warn" in notice.get_attribute("class").split()
        assert untold in _log(page)
        if tab == "develop":
            line = page.locator("#wb-outlog > div").last
            assert _text(line).endswith(untold)
            assert line.get_attribute("class") == "warn"
    finally:
        page.context.close()
