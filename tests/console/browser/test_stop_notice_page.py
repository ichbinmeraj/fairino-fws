"""What the console says when control ran out and the gateway's watchdog
ran its stop routine (the event `audit.watchdog.stop`).

- With live data and the arm at rest it is a notice that goes away
  (test_people_at_the_console_more.py holds the page to that).
- With the arm seen moving it is the red card that stays.
- When the page was not seeing the arm, it cannot call the arm still: its
  stream had stopped, the gateway was repeating an old frame, the robot
  link was down, or the joint positions were withheld because they were not
  numbers. The page then knows only that nothing it read changed, so it
  shows the red card and says that it cannot tell.

The tests stand between the page and the gateway's two sockets. They hold
status frames back, age them, mark the robot link as down or move a joint
in them, and hand the page the event. On the simulator. Skipped where
Playwright or Chromium is missing, as the other files here are.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

import pytest

REQUIRED = bool(os.environ.get("FWS_BROWSER_REQUIRED"))

try:
    import playwright.sync_api as pw
except ImportError:
    if REQUIRED:
        raise
    pytest.skip("Playwright is not installed", allow_module_level=True)

SIMULATOR = [sys.executable, "-m", "fws_console.cli", "--simulator"]
LAPSED = {"kind": "audit.watchdog.stop", "actor": "console-gone",
          "reason": "lapsed"}


@pytest.fixture(scope="module")
def site(tmp_path_factory, start_gateway):
    with (start_gateway(SIMULATOR, tmp_path_factory.mktemp("gateway")) as url,
          pw.sync_playwright() as p):
        try:
            browser = p.chromium.launch(
                executable_path=os.environ.get("FWS_CHROMIUM") or None)
        except pw.Error as e:
            if REQUIRED:
                raise
            pytest.skip(f"no Chromium to launch: {e}")
        yield url, browser
        browser.close()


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
    go-between, and a function that hands the page an event."""
    url, browser = site
    page = browser.new_context(
        viewport={"width": 1440, "height": 900}).new_page()
    between, sockets = Between(), []
    page.route_web_socket(re.compile(r".*/ws/state.*"),
                          lambda ws: between(ws))
    page.route_web_socket(re.compile(r"/ws/events"),
                          lambda ws: sockets.append(ws))
    page.goto(f"{url}/console/#operate")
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


def _held(frame, n):
    return None


def _aged(frame, n):
    return {**frame, "age_s": 7.5}


def _link_down(frame, n):
    # As the gateway sends it: its last frame from the robot, growing old.
    return {**frame, "connected": False, "age_s": 7.5}


def _joints_withheld(frame, n):
    # As the gateway sends a frame whose joint positions were not numbers.
    return {**frame, "joints": None,
            "not_finite": [*frame.get("not_finite", []), "joints"]}


#: What stood between the page and the arm, and what the page then shows:
#: the stream's state on the body, and whether the 3D view is covered.
NOT_SEEING = [(_held, "stale"), (_aged, "robot-stale"),
              (_link_down, "no-robot"), (_joints_withheld, "live")]


@pytest.mark.parametrize("change, shown", NOT_SEEING)
def test_a_page_that_was_not_seeing_the_arm_does_not_call_it_still(
        site, change, shown):
    page, between, say = _open(site)
    try:
        between.change = change
        page.wait_for_function(
            f"document.body.dataset.stream === '{shown}'"
            " && !document.getElementById('stage-scrim').hidden",
            timeout=8000)
        toast = say(LAPSED)
        text = toast.inner_text()
        assert "already still" not in text
        assert "cannot tell whether the arm was moving" in text
        assert "console-gone" in text
        assert "err" in toast.get_attribute("class").split()
        # It stays until someone has read it: an ordinary notice is gone
        # after six seconds.
        page.wait_for_timeout(6600)
        assert toast.is_visible()
    finally:
        page.context.close()


def test_with_the_arm_seen_moving_it_is_the_red_card(site):
    page, between, say = _open(site)
    try:
        def moving(frame, n):
            joints = list(frame["joints"])
            joints[0] += 0.5 * n
            return {**frame, "joints": joints}
        between.change = moving
        page.wait_for_timeout(600)
        assert page.evaluate("document.body.dataset.stream") == "live"
        toast = say(LAPSED)
        text = toast.inner_text()
        assert "STOPPED the arm" in text and "console-gone" in text
        assert "already still" not in text
        assert "err" in toast.get_attribute("class").split()
    finally:
        page.context.close()


def test_with_live_data_and_the_arm_at_rest_it_is_still_a_notice(site):
    page, _between, say = _open(site)
    try:
        toast = say(LAPSED)
        text = toast.inner_text()
        assert "already still" in text
        assert "err" not in toast.get_attribute("class").split()
    finally:
        page.context.close()
