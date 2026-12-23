"""The Safety card and the "not covered" list in a real browser.

- Diagnose > Controller has a card with the controller's own safety
  settings. What the controller reported is shown as its answer, what it
  does not report says so and says where to look, and the card has no
  control that writes.
- On the simulator as it comes (robot software 3.8.5.1) the inputs set to a
  reduced mode are not reported, because that release has no read for them;
  on 3.9.8 they are.
- Diagnose > Capabilities lists what the gateway does not handle.

Needs Playwright with Chromium, like test_boot.py.
"""
from __future__ import annotations

import os
import pathlib
import sys

import pytest

REQUIRED = bool(os.environ.get("FWS_BROWSER_REQUIRED"))

try:
    import playwright.sync_api as pw
except ImportError:
    if REQUIRED:
        raise
    pytest.skip("Playwright is not installed", allow_module_level=True)

HERE = pathlib.Path(__file__).parent
RELEASE = [sys.executable, str(HERE / "release_sim.py"), "v3.9.8", "8083"]
SIMULATOR = [sys.executable, "-m", "fws_console.cli", "--simulator"]

ROWS = """() => Object.fromEntries(
  [...document.querySelectorAll('#ctl-safety tr[data-safety]')].map((tr) => [
    tr.dataset.safety,
    {state: tr.dataset.state, tag: tr.querySelector('.tag').textContent,
     text: tr.querySelector('td').textContent.replace(/\\s+/g, ' ').trim()}]))"""


@pytest.fixture(scope="module")
def old(tmp_path_factory, start_gateway):
    with start_gateway(SIMULATOR, tmp_path_factory.mktemp("old")) as url:
        yield url


@pytest.fixture(scope="module")
def new(tmp_path_factory, start_gateway):
    with start_gateway(RELEASE, tmp_path_factory.mktemp("new")) as url:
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


def safety_rows(browser, gateway, sent=None):
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    if sent is not None:
        page.on("request", lambda r: sent.append((r.method, r.url)))
    page.goto(f"{gateway}/console/#controller")
    page.wait_for_selector("#ctl-safety tr[data-safety]", timeout=20000)
    rows = page.evaluate(ROWS)
    return page, rows


def test_the_card_shows_the_controllers_answers(browser, old):
    page, rows = safety_rows(browser, old)
    try:
        lim = rows["joint_soft_limits"]
        assert lim["state"] == "reported" and lim["tag"] == "6 joints"
        assert "J1 -175° to 175°" in lim["text"]
        assert "GetJointSoftLimitDeg" in lim["text"]
        assert rows["mounting"]["tag"] == "upright"
        assert rows["comms_loss_stop"]["tag"] == "off"
        assert "0 could not be read" in page.inner_text("#safety-sum")
    finally:
        page.close()


def test_what_the_controller_does_not_report_says_so(browser, old):
    page, rows = safety_rows(browser, old)
    try:
        for key in ("collision_level", "collision_strategy",
                    "reduced_mode_speeds", "stop_types", "safety_walls",
                    "safe_output_states", "safety_inputs"):
            assert rows[key]["state"] == "not_reported", key
            assert rows[key]["tag"] == "not reported", key
            assert "Look in the controller's own web interface" in (
                rows[key]["text"]), key
        assert "SetAnticollision" in rows["collision_level"]["text"]
        checksum = rows["safety_parameter_checksum"]
        assert checksum["tag"] == "not reported"
        assert "does not send it yet" in checksum["text"]
        assert "Look in" not in checksum["text"]
    finally:
        page.close()


def test_a_release_that_has_the_read_reports_the_inputs(browser, new):
    page, rows = safety_rows(browser, new)
    try:
        assert rows["safety_inputs"]["state"] == "reported"
        assert rows["safety_inputs"]["tag"] == "none set"
    finally:
        page.close()


def test_the_card_has_nothing_to_press_and_the_page_only_reads(browser, old):
    sent: list[tuple[str, str]] = []
    page, _ = safety_rows(browser, old, sent)
    try:
        assert page.locator(
            "#ctl-safety :is(button, input, select, textarea)").count() == 0
        page.wait_for_load_state("networkidle")
        asked = [m for m, url in sent if "/api/v1/safety/settings" in url]
        assert asked and set(asked) == {"GET"}
    finally:
        page.close()


def test_capabilities_lists_what_is_not_covered(browser, old):
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    try:
        page.goto(f"{old}/console/#capabilities")
        page.wait_for_selector("tr[data-not-covered]", timeout=20000)
        areas = page.evaluate(
            "() => [...document.querySelectorAll('tr[data-not-covered]')]"
            ".map((tr) => tr.dataset.notCovered)")
        assert areas == ["conveyor tracking", "external axes", "welding",
                         "vision", "palletizing"]
        assert page.locator("tr[data-not-covered] .tag").all_inner_texts() == [
            "not covered"] * 5
    finally:
        page.close()
