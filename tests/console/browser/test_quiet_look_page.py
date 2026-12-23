"""The quiet look in a real browser: six sections, one jog pad, callouts.

tests/test_quiet_look.py reads the files; only a browser can say that the
callouts land on the stage without covering each other, or that a section
with one page shows no tab bar. Skipped where Playwright or Chromium is
missing, as the other files here are.
"""
from __future__ import annotations

import os
import socket
import subprocess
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


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def page(tmp_path_factory):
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


def test_the_rail_shows_six_sections_and_operate_has_no_tab_bar(page):
    assert page.locator("#sections button[data-section]").count() == 6
    assert page.locator("#tabs").is_hidden()
    page.click("#section-diagnose")
    assert page.locator("#tabs").is_visible()
    shown = page.locator("#tabs button[role=tab]:visible").all_inner_texts()
    assert shown == ["Overview", "Faults", "I/O", "Force", "Controller",
                     "Capabilities", "Audit"]
    assert page.locator("#section-diagnose").get_attribute(
        "aria-current") == "true"


def test_a_section_opens_on_the_page_last_seen_there(page):
    page.click("#section-diagnose")
    page.click("#tab-audit")
    page.click("#section-operate")
    page.click("#section-diagnose")
    assert page.locator("#tab-audit").get_attribute("aria-selected") == "true"
    page.click("#section-operate")


def test_the_overview_lists_what_the_controller_page_marks_for_power_up(page):
    """On the simulator the power-up setting has not been read and the
    inputs that can start the arm are not reported. The Controller page marks
    both. An overview that left them out would call them fine."""
    page.evaluate("location.hash = 'overview'")
    page.wait_for_function(
        "document.querySelector('#ov-when')"
        " && document.querySelector('#ov-when').textContent !== ''",
        timeout=15000)
    listed = page.eval_on_selector_all(
        "#ov-list .check-row b", "els => els.map((e) => e.textContent.trim())")
    assert "Loads a program at power-up" in listed
    assert "Inputs that can start the arm" in listed
    said = page.inner_text("#ov-list p")
    assert said.startswith(f"{len(listed)} reading(s)")
    page.evaluate("location.hash = 'operate'")


def test_a_healthy_link_is_plain_text(page):
    page.click("#section-operate")
    colours = page.evaluate(
        "() => { const c = document.getElementById('sc-stream');"
        " return [getComputedStyle(c.querySelector('span:last-child')).color,"
        " getComputedStyle(document.body).color,"
        " getComputedStyle(c.querySelector('.dot')).display]; }")
    assert colours[0] == colours[1], colours
    assert colours[2] == "none"


def test_operate_fits_the_screen_without_scrolling(page):
    page.click("#section-operate")
    fits = page.evaluate(
        "() => { const m = document.getElementById('main');"
        " const j = document.querySelector('.jog-panel').getBoundingClientRect();"
        " return [m.scrollHeight <= m.clientHeight + 1,"
        " j.bottom <= window.innerHeight + 1]; }")
    assert fits == [True, True], fits


def test_the_cartesian_pad_takes_the_place_of_the_joint_pad(page):
    page.click("#section-operate")
    page.click('#seg-jog button[data-jog="lin"]')
    assert page.locator("#jogpad").is_hidden()
    assert page.locator("#jogpad-lin").is_visible()
    page.click('#seg-jog button[data-jog="joint"]')
    assert page.locator("#jogpad").is_visible()
    assert page.locator("#jogpad-lin").is_hidden()


BOXES = """() => {
  const stage = document.querySelector('.stage-zone').getBoundingClientRect();
  return [...document.querySelectorAll('#callouts .callout')]
    .filter((b) => !b.hidden)
    .map((b) => { const r = b.getBoundingClientRect();
      return { l: r.left - stage.left, t: r.top - stage.top,
               r: stage.right - r.right, b: stage.bottom - r.bottom,
               x: r.left, y: r.top, w: r.width, h: r.height,
               text: b.textContent }; });
}"""


def test_every_drawn_joint_has_a_callout_inside_the_stage(page):
    page.click("#section-operate")
    page.wait_for_function(
        "document.querySelectorAll('#callouts .callout:not([hidden])').length"
        " > 0", timeout=15000)
    page.wait_for_timeout(300)
    boxes = page.evaluate(BOXES)
    assert boxes
    for b in boxes:
        assert min(b["l"], b["t"], b["r"], b["b"]) >= 0, b
        assert "to limit" in b["text"] or "limit unknown" in b["text"], b
    for i, a in enumerate(boxes):
        for c in boxes[i + 1:]:
            apart = (a["x"] + a["w"] <= c["x"] or c["x"] + c["w"] <= a["x"]
                     or a["y"] + a["h"] <= c["y"] or c["y"] + c["h"] <= a["y"])
            assert apart, (a, c)


def test_the_callouts_button_takes_them_away_and_brings_them_back(page):
    page.click("#section-operate")
    page.click("#btn-callouts")
    page.wait_for_timeout(200)
    assert page.locator("#callouts").is_hidden()
    assert page.locator("#btn-callouts").get_attribute("aria-pressed") == "false"
    page.click("#btn-callouts")
    page.wait_for_timeout(200)
    assert page.locator("#callouts").is_visible()
