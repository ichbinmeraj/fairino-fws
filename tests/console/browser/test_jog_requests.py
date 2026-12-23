"""Every jog button sends the one request its label names.

The jog pad moves the arm one step per press. A button that sent another
joint, the other direction, or a step or a speed the page does not show
would be a wrong move on a real arm, and only a browser can say what a
press sends. These tests press all twenty-four buttons on the simulator, at
every step size, and read the requests.

The simulator answers a jog the way no controller is known to (it moves its
own chain at once), so this says what the page sends, not what an arm does
with it.

Skipped where Playwright or Chromium is missing, as the other files here
are.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

import pytest

REQUIRED = bool(os.environ.get("FWS_BROWSER_REQUIRED"))

try:
    import playwright.sync_api as pw
except ImportError:
    if REQUIRED:
        raise
    pytest.skip("Playwright is not installed", allow_module_level=True)

AXES = ["X", "Y", "Z", "RX", "RY", "RZ"]

#: The step sizes of the pad, each with a speed of its own, so that a
#: request carrying the wrong one of either cannot pass for the right one.
SETTINGS = [("0.5", 1), ("1", 15), ("5", 22), ("10", 30)]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    """The console on the simulator, with control taken and the arm on.

    `page.sent` holds every request that is not a read, as (method, path,
    body), except the lease's own keep-alive, which comes when it comes.
    """
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "fws_console.cli", "--simulator",
         "--port", str(port)],
        cwd=tmp_path_factory.mktemp("gateway"),
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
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
        with pw.sync_playwright() as p:
            try:
                browser = p.chromium.launch(
                    executable_path=os.environ.get("FWS_CHROMIUM") or None)
            except pw.Error as e:
                if REQUIRED:
                    raise
                pytest.skip(f"no Chromium to launch: {e}")
            pg = browser.new_page(viewport={"width": 1440, "height": 900})
            pg.sent = []
            pg.script_errors = []
            pg.on("pageerror", lambda e: pg.script_errors.append(str(e)))

            def note(request):
                path = urlsplit(request.url).path
                if request.method == "GET" or path.startswith("/api/v1/control"):
                    return
                body = request.post_data
                pg.sent.append((request.method, path,
                                json.loads(body) if body else None))

            pg.on("request", note)
            pg.goto(f"http://127.0.0.1:{port}/console/")
            pg.wait_for_function(
                "document.getElementById('sc-stream-text').textContent"
                " === 'live'", timeout=15000)
            yield pg
            browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


def _buttons(page) -> list[str]:
    return page.eval_on_selector_all(
        "#jogpad button, #jogpad-lin button",
        "els => els.map((e) => e.getAttribute('aria-label'))")


def _take_control_and_switch_the_arm_on(page) -> None:
    if "Release" not in page.inner_text("#btn-lease"):
        page.click("#btn-lease")
        page.wait_for_function(
            "document.getElementById('btn-lease').textContent"
            ".includes('Release')", timeout=10000)
    page.wait_for_function(
        "!document.getElementById('switch-enable').disabled", timeout=10000)
    if page.get_attribute("#switch-enable", "aria-checked") != "true":
        page.click("#switch-enable")
        page.wait_for_function(
            "document.getElementById('switch-enable')"
            ".getAttribute('aria-checked') === 'true'", timeout=15000)


def _set(page, step: str, speed: int) -> None:
    """Choose a step and a speed the way the page offers them."""
    page.click(f"#seg-step button:text-is('{step}')")
    page.eval_on_selector(
        "#in-vel",
        "(el, v) => { el.value = String(v);"
        " el.dispatchEvent(new Event('input', { bubbles: true })); }", speed)


def _shown(page) -> tuple[float, float]:
    """The step and the speed the page shows the person at the pad."""
    step = page.inner_text("#seg-step button[aria-pressed='true']")
    speed = page.inner_text("#vel-label")
    assert speed.endswith("%"), speed
    return float(step), float(speed[:-1])


def _press(page, selector: str) -> list:
    """Press one jog button; what the page sent because of it."""
    enabled = "(s) => !document.querySelector(s).disabled"
    page.wait_for_function(enabled, arg=selector, timeout=20000)
    before = len(page.sent)
    with page.expect_response(
            lambda r: r.request.method == "POST" and "/motion/jog" in r.url,
            timeout=20000) as answer:
        page.click(selector)
    assert answer.value.status == 200, answer.value.text()
    # The pad is off while a command is in flight; it is back on when the
    # page has taken the answer in.
    page.wait_for_function(enabled, arg=selector, timeout=20000)
    return page.sent[before:]


def test_the_pad_has_a_minus_and_a_plus_for_each_joint_and_each_axis(page):
    want = [f"J{j} {sign}" for j in range(1, 7) for sign in ("minus", "plus")]
    want += [f"{a} {sign}" for a in AXES for sign in ("minus", "plus")]
    assert _buttons(page) == want


def test_without_control_the_pad_is_off_and_says_why(page):
    """Without the lease the gateway refuses every jog. The pad shows that
    before a press, not after one."""
    if "Release" in page.inner_text("#btn-lease"):
        page.click("#btn-lease")
        page.wait_for_function(
            "!document.getElementById('btn-lease').textContent"
            ".includes('Release')", timeout=10000)
    off = page.eval_on_selector_all(
        "#jogpad button, #jogpad-lin button",
        "els => els.map((e) => e.disabled)")
    assert off == [True] * 24
    assert page.locator("#jog-hint").is_visible()
    assert "control" in page.inner_text("#jog-hint").lower()


@pytest.mark.parametrize(("step", "speed"), SETTINGS)
def test_a_press_sends_one_request_and_it_is_the_one_the_label_names(
        page, step, speed):
    _take_control_and_switch_the_arm_on(page)
    _set(page, step, speed)
    assert _shown(page) == (float(step), float(speed))

    page.click('#seg-jog button[data-jog="joint"]')
    for joint in range(1, 7):
        # Minus, then plus: the arm ends each pair where it began.
        for sign, direction in (("minus", 0), ("plus", 1)):
            sent = _press(page, f"#jogpad button[aria-label='J{joint} {sign}']")
            assert sent == [("POST", "/api/v1/motion/jog", {
                "joint": joint, "direction": direction,
                "step": float(step), "vel": speed})], (joint, sign)

    page.click('#seg-jog button[data-jog="lin"]')
    for number, axis in enumerate(AXES, start=1):
        for sign, direction in (("minus", 0), ("plus", 1)):
            sent = _press(
                page, f"#jogpad-lin button[aria-label='{axis} {sign}']")
            assert sent == [("POST", "/api/v1/motion/jog/linear", {
                "axis": number, "direction": direction,
                "step": float(step), "vel": speed})], (axis, sign)

    # What was sent is what the page still shows: the switch between the
    # two pads kept the step and the speed.
    assert _shown(page) == (float(step), float(speed))
    page.click('#seg-jog button[data-jog="joint"]')
    assert page.script_errors == []
