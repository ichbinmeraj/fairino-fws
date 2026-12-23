"""The rest of what the walk through the console on 23 Dec 2026 found,
each as the page now shows it. On the simulator.

- The jog pad is whole on screen beside the arm on a 1280 x 720 laptop and
  a 1024 x 768 tablet held sideways, and the header fits at 900 px.
- A program uploaded while the controller's listing is empty is one press
  from the list it is in.
- Capture pose on Teach needs control, as the gateway does.
- On a phone the joint callouts start hidden.
- Diagnose, Overview, puts the comms-loss stop under "Needs action", and a
  long list is one tap away.
- A template's empty pose field says where poses are made.
- Faults: a code with no advice says so.
- Setup: the slot field says what a slot is and which are used.
- Hand-guide's refusal names the Mode switch, not a route.
- A closed tab's lease running out with the arm at rest is a notice, not a
  red STOPPED card.

Skipped where Playwright or Chromium is missing, as the other files here
are.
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


def _open(browser, url, page="operate", **ctx):
    ctx.setdefault("viewport", {"width": 1440, "height": 900})
    pg = browser.new_context(**ctx).new_page()
    pg.script_errors = []
    pg.on("pageerror", lambda e: pg.script_errors.append(str(e)))
    pg.goto(f"{url}/console/#{page}")
    pg.wait_for_function(
        "document.getElementById('sc-stream-text').textContent === 'live'",
        timeout=15000)
    pg.wait_for_timeout(800)
    return pg


@pytest.mark.parametrize("size", [(1280, 720), (1366, 768), (1024, 768)])
def test_the_jog_pad_is_whole_beside_the_arm(site, size):
    url, browser = site
    w, h = size
    pg = _open(browser, url, viewport={"width": w, "height": h})
    got = pg.evaluate("""() => {
      const rows = [...document.querySelectorAll('#jogpad .jog-row')];
      const side = document.querySelector('.side-zone').getBoundingClientRect();
      const stage = document.querySelector('.stage-zone').getBoundingClientRect();
      const last = rows[rows.length - 1].getBoundingClientRect();
      return {rows: rows.length, bottom: last.bottom, side: side.bottom,
              vh: innerHeight, stageTop: stage.top, sideTop: side.top,
              width: document.documentElement.scrollWidth};
    }""")
    assert got["rows"] == 6
    assert got["bottom"] <= min(got["side"], got["vh"]) + 0.5, got
    # Beside the arm, not under it.
    assert abs(got["sideTop"] - got["stageTop"]) < 1, got
    assert got["width"] <= w
    assert pg.script_errors == []
    pg.context.close()


def test_the_header_fits_at_900_px(site):
    url, browser = site
    pg = _open(browser, url, viewport={"width": 900, "height": 700})
    box = pg.locator("#btn-stop").bounding_box()
    assert box["x"] + box["width"] <= 900
    assert pg.evaluate("document.documentElement.scrollWidth") <= 900
    pg.context.close()


def test_an_upload_the_controller_list_cannot_show_is_one_press_away(site):
    url, browser = site
    pg = _open(browser, url, "programs")
    pg.evaluate("document.getElementById('btn-lease').click()")   # uploads need control
    pg.wait_for_function(
        "!document.getElementById('prog-file').disabled", timeout=5000)
    try:
        _upload_and_follow(pg)
    finally:
        pg.evaluate("document.getElementById('btn-lease').click()")
        pg.wait_for_function(
            "document.getElementById('prog-file').disabled", timeout=5000)
        pg.context.close()


def _upload_and_follow(pg):
    pg.set_input_files("#prog-file", files=[{
        "name": "first_try.lua", "mimeType": "text/plain",
        "buffer": b"WaitMs(100)\n"}])
    pg.wait_for_selector("#prog-show-gateway", timeout=10000)
    assert "uploaded through this" in pg.inner_text("#prog-elsewhere")
    # Under the "nothing listed" line, not squeezed in beside it.
    stacked = pg.evaluate("""() => {
      const e = document.querySelector('.empty-stack .empty').getBoundingClientRect();
      const s = document.querySelector('#prog-elsewhere').getBoundingClientRect();
      return s.top >= e.bottom - 1 && s.width >= e.width - 1;
    }""")
    assert stacked
    pg.click("#prog-show-gateway")
    pg.wait_for_selector('tr[data-row="first_try.lua"] [data-load]',
                         state="attached", timeout=10000)
    assert pg.get_attribute('#prog-src button[data-src="gateway"]',
                            "aria-pressed") == "true"


def test_capture_pose_needs_control(site):
    url, browser = site
    pg = _open(browser, url, "teach")
    pg.wait_for_selector("#tp-capture")
    assert pg.is_disabled("#tp-capture")
    pg.evaluate("document.getElementById('btn-lease').click()")
    pg.wait_for_function(
        "!document.getElementById('tp-capture').disabled", timeout=5000)
    pg.evaluate("document.getElementById('btn-lease').click()")
    pg.wait_for_function(
        "document.getElementById('tp-capture').disabled", timeout=5000)
    pg.context.close()


def test_on_a_phone_the_callouts_start_hidden(site):
    url, browser = site
    pg = _open(browser, url, viewport={"width": 390, "height": 844})
    assert pg.get_attribute("#btn-callouts", "aria-pressed") == "false"
    assert pg.evaluate("document.getElementById('callouts').hidden")
    pg.context.close()
    wide = _open(browser, url)
    assert wide.get_attribute("#btn-callouts", "aria-pressed") == "true"
    wide.context.close()


def test_the_overview_ranks_what_needs_action_first(site):
    url, browser = site
    pg = _open(browser, url, "overview")
    pg.wait_for_selector("#ov-list .ov-level", timeout=20000)
    levels = pg.eval_on_selector_all(
        "#ov-list .ov-level", "els => els.map(e => e.textContent)")
    assert levels[0] == "Needs action", levels
    text = pg.inner_text("#ov-list")
    action = text.split("Check once")[0].split("For information")[0]
    assert "Controller comms-loss stop" in action
    assert "test it on the robot" in action
    # "Changes on the way" is for information, never above an action.
    if "Changes on the way" in text:
        assert text.index("Changes on the way") > text.index(
            "Controller comms-loss stop")
    # A long list behind a tap: closed, then open.
    more = pg.locator("#ov-list details.more-list",
                      has_text="tap for the list").first
    more.wait_for(timeout=5000)
    assert not more.evaluate("d => d.open")
    more.locator("summary").click()
    assert more.evaluate("d => d.open")
    assert "hover" not in text
    pg.context.close()


def test_an_empty_pose_field_says_where_poses_are_made(site):
    url, browser = site
    pg = _open(browser, url, "templates")
    pg.wait_for_selector('#tpl-form a[href="#teach"]', timeout=15000)
    assert pg.locator('#tpl-form a[href="#teach"]').count() >= 1
    banner = pg.inner_text("section[data-tab=templates]")
    if "Straight moves are switched off" in banner:
        assert "enable_movel = true" in banner and "[features]" in banner
    pg.context.close()


def test_a_code_with_no_advice_says_so(site):
    url, browser = site
    pg = _open(browser, url, "faults")
    pg.wait_for_selector("#code-rows tr", timeout=15000)
    first = pg.inner_text("#code-rows tr:first-child")
    assert "no advice written for this code yet" in first
    pg.context.close()


def test_the_slot_field_says_what_a_slot_is(site):
    url, browser = site
    pg = _open(browser, url, "setup")
    pg.wait_for_selector("#pl-slot-hint")
    pg.wait_for_function(
        "document.getElementById('pl-slot-hint').textContent"
        ".includes('this cell model')", timeout=10000)
    hint = pg.inner_text("#pl-slot-hint")
    assert "payload number on the robot, 0\u201314" in hint
    assert pg.inner_text('label[for="pl-slot"]') == "slot on the robot"
    pg.context.close()


def test_hand_guide_names_the_mode_switch_not_a_route(site):
    url, browser = site
    pg = _open(browser, url, "teach")
    pg.wait_for_selector("#hg-enter", timeout=10000)
    pg.wait_for_timeout(1500)
    text = pg.inner_text("section[data-tab=teach]")
    assert "PUT /api/v1/robot/mode" not in text
    title = pg.get_attribute("#hg-enter", "title") or ""
    assert "PUT /api/v1" not in title
    pg.context.close()


def test_a_lease_that_runs_out_at_rest_is_a_notice(site):
    url, browser = site
    pg = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
    sockets = []
    pg.route_web_socket(re.compile(r"/ws/events"), lambda ws: sockets.append(ws))
    pg.goto(f"{url}/console/#operate")
    pg.wait_for_function(
        "document.getElementById('sc-stream-text').textContent === 'live'",
        timeout=15000)
    deadline = time.time() + 5
    while not sockets and time.time() < deadline:
        pg.wait_for_timeout(50)
    assert sockets
    pg.wait_for_timeout(3500)          # nothing has moved for three seconds
    sockets[-1].send(json.dumps({"kind": "audit.watchdog.stop",
                                 "actor": "console-gone", "reason": "lapsed"}))
    toast = pg.locator("#toasts .toast").last
    toast.wait_for(timeout=5000)
    assert "already still" in toast.inner_text()
    assert "STOPPED" not in toast.inner_text()
    assert "err" not in (toast.get_attribute("class") or "")
    pg.context.close()
