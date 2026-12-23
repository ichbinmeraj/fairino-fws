"""Against the simulator the page draws the arm it names, and says simulator.

From fairino-fws 0.1.0a17 the gateway's simulator moves a real FR arm on the
gateway's own chain: the FR5, or the arm named with `--arm`. The console then
has a chain to hang the arm's body on and draws it, as it does for a real
controller. So the page has to say that it is not one: SIMULATOR beside the
name in the header, and beside the model badge that agreeing with the
simulator proves nothing about a real arm. An older gateway's simulator
serves no chain and the view stays a stick arm; these tests are skipped
there.

The mark must never show over a real controller: a page that says simulator
above a real arm invites a jog. The gateway reports its simulator as the
controller's OS, `FWS-SIMULATOR` (fws.model.SIMULATOR_QNX). The last tests
answer the page with other names, near misses among them, and hold the mark
off.

The sentences of docs/console.md on the simulator are read against this
file.

Needs Playwright with Chromium, like test_boot.py.
"""
from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys
import time

import pytest

import fws.model

REQUIRED = bool(os.environ.get("FWS_BROWSER_REQUIRED"))

try:
    import playwright.sync_api as pw
except ImportError:
    if REQUIRED:
        raise
    pytest.skip("Playwright is not installed", allow_module_level=True)

if not hasattr(fws.model, "SIMULATOR_QNX"):
    pytest.skip("this gateway's simulator does not move a real FR arm "
                "(fairino-fws 0.1.0a17 does)", allow_module_level=True)

#: What the page says beside the model badge on the simulator. The note has
#: one line; this is short enough to stand whole in it down to a 1160 px
#: screen, the narrowest with the stage beside the controls.
SIMULATOR_NOTE = "Proves nothing about a real arm."
#: And what it says on hover. The page writes a typographic apostrophe, here
#: as \u2019.
SIMULATOR_WHY = ("The gateway\u2019s own simulator moves this same chain, so "
                 "agreeing with it proves nothing about a real arm.")

#: "Take the gateway's own answer", for _open's controller_os.
AS_SENT = object()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def _simulator(directory, *args: str):
    """`fws-console --simulator` with these arguments; yields its address."""
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "fws_console.cli", "--simulator", *args,
         "--port", str(port)],
        cwd=directory, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    try:
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), 0.5):
                    break
            except OSError:
                time.sleep(0.3)
        else:
            pytest.fail("the simulator gateway did not start")
        yield f"http://127.0.0.1:{port}"
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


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


def _open(browser, url: str, controller_os=AS_SENT):
    """The page on this gateway, once its model badge has a verdict: (page,
    the arm bodies it asked for, each with the gateway's answer).

    With `controller_os` the gateway's answer to "which robot is this" is
    passed on with that OS in place of the simulator's own (None: with no OS
    at all). Everything else is the gateway's.
    """
    page = browser.new_page(viewport={"width": 1366, "height": 768})
    page.script_errors = []
    bodies: dict[str, int] = {}
    page.on("pageerror", lambda e: page.script_errors.append(str(e)))
    page.on("response", lambda r: _note_body(bodies, r))
    if controller_os is not AS_SENT:
        def as_another_controller(route):
            answer = route.fetch()
            robot = answer.json()
            assert fws.model.is_simulator(robot["os"]), robot["os"]
            if controller_os is None:
                del robot["os"]
            else:
                robot["os"] = controller_os
            route.fulfill(response=answer, body=json.dumps(robot))
        page.route("**/api/v1/robot", as_another_controller)
    page.goto(f"{url}/console/")
    page.wait_for_function(
        "document.getElementById('sc-stream-text').textContent === 'live'",
        timeout=15000)
    # The model is picked from the first second of frames. The badge has a
    # verdict from then on, and the body is asked for.
    page.wait_for_function(
        "document.getElementById('model-badge').textContent"
        " !== 'no comparison yet'", timeout=15000)
    deadline = time.time() + 10
    while not bodies and time.time() < deadline:
        page.wait_for_timeout(200)
    page.wait_for_timeout(500)      # a second body would be here by now
    return page, bodies


def _note_body(bodies: dict[str, int], response) -> None:
    """Every arm body the page asks for, by file name, with its answer."""
    marker = "/console/models/"
    if marker in response.url:
        bodies[response.url.split(marker, 1)[1]] = response.status


# The arm asked for on the command line, and the arm the page must draw. The
# console has the FR5's and the FR20's chains built in; the FR10 stands for
# every arm it draws from what the gateway serves.
ARMS = [pytest.param(((), "fr5"), id="the default"),
        pytest.param((("--arm", "fr20"), "fr20"), id="--arm fr20"),
        pytest.param((("--arm", "fr10"), "fr10"), id="--arm fr10")]


@pytest.fixture(scope="module", params=ARMS)
def cell(request, tmp_path_factory):
    """A simulator started with these arguments: (its address, the arm
    expected)."""
    args, arm = request.param
    with _simulator(tmp_path_factory.mktemp(arm), *args) as url:
        yield url, arm


@pytest.fixture(scope="module")
def drawn(cell, browser):
    """The page on that simulator: (page, the arm expected, the bodies it
    asked for)."""
    url, arm = cell
    page, bodies = _open(browser, url)
    yield page, arm, bodies
    page.close()


def test_the_page_asks_for_the_body_of_the_simulated_arm_and_no_other(drawn):
    _page, arm, bodies = drawn
    assert bodies == {f"{arm}.json": 200}


def test_the_header_names_the_simulated_arm(drawn):
    page, arm, _bodies = drawn
    assert arm.upper() in page.locator("#sc-robot-name").inner_text().upper()


def test_the_badge_says_it_matches_the_simulator(drawn):
    page, _arm, _bodies = drawn
    # 0.00 mm, as the README says: the simulator moves the chain the page
    # draws. And "simulator", not "controller": the badge is read on its own
    # in a picture of the stage.
    assert (page.locator("#model-badge").inner_text()
            == "matches simulator (0.00 mm)")
    assert page.script_errors == []


def test_the_header_says_simulator(drawn):
    page, _arm, _bodies = drawn
    mark = page.locator("#sc-simulator")
    assert mark.is_visible()
    assert mark.inner_text().strip().upper() == "SIMULATOR"


def test_the_note_beside_the_badge_says_what_the_agreement_is_worth(drawn):
    page, _arm, _bodies = drawn
    note = page.locator("#model-note")
    assert note.inner_text() == SIMULATOR_NOTE
    assert note.get_attribute("title") == SIMULATOR_WHY


@pytest.mark.parametrize("size", [(1160, 720), (1280, 800)],
                         ids=["1160x720", "1280x800"])
def test_that_note_stands_whole_on_a_laptop_screen(drawn, size):
    page, _arm, _bodies = drawn
    page.set_viewport_size({"width": size[0], "height": size[1]})
    try:
        page.wait_for_timeout(200)
        cut = page.evaluate(
            "(() => { const n = document.getElementById('model-note');"
            " return n.scrollWidth > n.clientWidth; })()")
        assert not cut
    finally:
        page.set_viewport_size({"width": 1366, "height": 768})


def test_the_activity_log_says_no_robot_is_connected(drawn):
    page, _arm, _bodies = drawn
    log = page.locator("#log").inner_text()
    assert "connected to the gateway\u2019s simulator" in log
    assert "No robot is connected" in log


def test_the_log_line_on_the_mode_says_unknown_once(drawn):
    # The gateway's reason begins "unknown: ..."; the line already says
    # "robot mode unknown".
    page, _arm, _bodies = drawn
    log = page.locator("#log").inner_text()
    assert "robot mode unknown \u2014 no RPC reports the mode" in log
    assert "unknown \u2014 unknown" not in log


# -- never over a real controller ------------------------------------------

@pytest.fixture(scope="module")
def as_a_controller(cell, browser):
    """The same arm, answered for as a controller with another OS: (page,
    the arm)."""
    url, arm = cell
    page, _bodies = _open(browser, url, controller_os="QNX-7.1")
    yield page, arm
    page.close()


#: What the page says beside the badge when the gateway is not its
#: simulator. The FR5's and the FR20's chains are built in: each was fitted
#: on an arm of that model, not on whichever controller is connected now.
#: What the gateway found on this controller is on the Controller tab. An
#: FR10's chain is what the gateway fitted to the connected controller at
#: startup.
NOTES = {
    "fr5": "Built in: fitted to an FR5 controller\u2019s own GetForwardKin, "
           "0.00 mm RMS over 59 sampled poses.",
    "fr20": "Built in: fitted to an FR20 controller\u2019s own GetForwardKin, "
            "0.00 mm RMS over 63 sampled poses.",
    "fr10": "Fitted to this controller\u2019s own GetForwardKin: "
            "0.00 mm RMS over 12 poses.",
}


def test_the_note_for_a_controller_names_what_the_chain_was_fitted_on(
        as_a_controller):
    page, arm = as_a_controller
    note = page.locator("#model-note")
    assert note.inner_text() == NOTES[arm]
    # One line that may be cut short on a narrow stage: whole on hover.
    assert note.get_attribute("title") == NOTES[arm]
    assert not page.locator("#sc-simulator").is_visible()
    assert page.script_errors == []


def test_the_badge_for_a_controller_says_controller(as_a_controller):
    page, _arm = as_a_controller
    assert (page.locator("#model-badge").inner_text()
            == "matches controller (0.00 mm)")


@pytest.fixture(scope="module")
def gateway(tmp_path_factory):
    with _simulator(tmp_path_factory.mktemp("other")) as url:
        yield url


# Not what any controller is known to report: only names that are not the
# simulator's. The near misses matter most.
OTHER = [pytest.param("QNX-7.1", id="another OS"),
         pytest.param("", id="an empty OS"),
         pytest.param(None, id="no OS in the answer"),
         pytest.param("FWS-SIMULATOR-2", id="a longer name"),
         pytest.param("fws-simulator", id="another case"),
         pytest.param("NOT FWS-SIMULATOR", id="the name inside another")]


@pytest.fixture(params=OTHER)
def other(request, browser, gateway):
    page, _bodies = _open(browser, gateway, controller_os=request.param)
    yield page
    page.close()


def test_no_simulator_mark_for_any_other_controller(other):
    assert not other.locator("#sc-simulator").is_visible()
    assert "simulator" not in other.locator("#log").inner_text().lower()
    assert other.locator("#model-note").inner_text() == NOTES["fr5"]
    assert (other.locator("#model-badge").inner_text()
            == "matches controller (0.00 mm)")
    assert other.script_errors == []
