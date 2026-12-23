"""What the person at the console is told, found in a walk through it as its
users (operator, setter, first install) on 23 Dec 2026.

- On a phone the page is as wide as the screen, so Stop is on it.
- A lease that another client still holds (a closed tab holds it until its
  time runs out) is shown with who holds it and when it frees, and pressing
  the button says the same in words instead of "'motion' is already held".
- After AUTO is chosen the switch shows AUTO, even when the status frame
  still carries MANUAL for a frame or two (the gateway's agrees: false).
- Arm power from AUTO leaves the controller in MANUAL; the page says so.
- A browser that opens the gateway's address gets the console; any other
  client still gets the JSON descriptor.
- With no theme chosen the page starts dark, as the script that runs after
  it decides, so a computer set to light sees no flash.

On the simulator. Its status frame lags a mode change by up to one of its
frames; how long a real controller's lags was not measured here.

Skipped where Playwright or Chromium is missing, as the other files here
are.
"""
from __future__ import annotations

import json
import os
import sys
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


def _open(browser, url, **ctx):
    context = browser.new_context(**ctx)
    pg = context.new_page()
    pg.script_errors = []
    pg.on("pageerror", lambda e: pg.script_errors.append(str(e)))
    pg.goto(f"{url}/console/#operate")
    pg.wait_for_function(
        "document.getElementById('sc-stream-text').textContent === 'live'",
        timeout=15000)
    return pg


def _take(pg):
    pg.click("#btn-lease")
    pg.wait_for_function(
        "document.getElementById('lease-title').textContent === 'In control'",
        timeout=5000)


def _release(pg):
    if pg.text_content("#lease-title") == "In control":
        pg.click("#btn-lease")
        pg.wait_for_function(
            "document.getElementById('lease-title').textContent"
            " !== 'In control'", timeout=5000)


def test_on_a_phone_the_page_fits_and_stop_is_on_it(site):
    url, browser = site
    pg = _open(browser, url, viewport={"width": 390, "height": 844})
    for page in ("operate", "programs", "templates", "faults", "setup"):
        pg.evaluate(f"location.hash = '{page}'")
        pg.wait_for_timeout(600)
        width = pg.evaluate("document.documentElement.scrollWidth")
        assert width <= 390, f"{page}: the page is {width} px on a 390 px phone"
        box = pg.locator("#btn-stop").bounding_box()
        assert box and box["x"] + box["width"] <= 390, (page, box)
    assert pg.script_errors == []
    pg.context.close()


def test_control_held_elsewhere_says_who_and_when_it_frees(site):
    url, browser = site
    other = _open(browser, url)
    _take(other)
    other_id = other.evaluate(
        "fetch('/api/v1/control').then(r => r.json())"
        ".then(c => c.holders.motion.client_id)")
    pg = _open(browser, url)
    try:
        pg.wait_for_function(
            "document.getElementById('lease-title').textContent"
            " === 'Held by another client'", timeout=6000)
        assert other_id in pg.text_content("#lease-sub")
        assert "free in" in pg.text_content("#lease-sub")
        assert "Ask for control" in pg.text_content("#btn-lease")
        pg.click("#btn-lease")
        toast = pg.locator("#toasts .toast").last
        toast.wait_for(timeout=5000)
        said = toast.inner_text()
        assert other_id in said and "frees by itself" in said, said
        assert "already held" not in said
        # Once the holder lets go, the card goes back to plain observing.
        _release(other)
        pg.wait_for_function(
            "document.getElementById('lease-title').textContent"
            " === 'Observing'", timeout=6000)
        assert "Take control" in pg.text_content("#btn-lease")
        assert pg.script_errors == []
    finally:
        _release(other)
        other.context.close()
        pg.context.close()


def test_auto_shows_auto_and_power_says_it_went_to_manual(site):
    url, browser = site
    pg = _open(browser, url, viewport={"width": 1440, "height": 900})
    _take(pg)
    try:
        for mode, label in (("manual", "Manual"), ("auto", "Auto"),
                            ("manual", "Manual"), ("auto", "Auto")):
            pg.click(f'#seg-mode button[data-mode="{mode}"]')
            pg.wait_for_timeout(2500)
            assert pg.text_content("#mode-label") == label, mode
            got = pg.evaluate(
                "fetch('/api/v1/robot/mode').then(r => r.json())"
                ".then(m => m.mode)")
            assert got == mode
        # AUTO now; switch power on.
        if pg.get_attribute("#switch-enable", "aria-checked") == "true":
            pg.click("#switch-enable")
            pg.wait_for_timeout(1500)
            pg.click('#seg-mode button[data-mode="auto"]')
            pg.wait_for_timeout(2500)
        pg.click("#switch-enable")
        pg.wait_for_function(
            "[...document.querySelectorAll('#toasts .toast')]"
            ".some(t => t.innerText.includes('MANUAL now'))", timeout=6000)
        pg.wait_for_function(
            "document.getElementById('mode-label').textContent === 'Manual'",
            timeout=4000)
        assert pg.script_errors == []
    finally:
        _release(pg)
        pg.context.close()


def test_a_browser_at_the_root_gets_the_console(site):
    url, _ = site

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    req = urllib.request.Request(f"{url}/", headers={
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
    with pytest.raises(urllib.error.HTTPError) as e:
        opener.open(req, timeout=5)
    assert e.value.code == 307
    assert e.value.headers["location"] == "/console/"
    with urllib.request.urlopen(f"{url}/", timeout=5) as r:
        assert json.load(r)["service"] == "fws"


def test_no_theme_chosen_starts_dark_on_a_light_computer(site):
    url, browser = site
    context = browser.new_context(color_scheme="light")
    pg = context.new_page()
    seen = []
    pg.expose_function("note", lambda t: seen.append(t))
    # Read the theme before any module has run.
    pg.add_init_script(
        "document.addEventListener('readystatechange', () =>"
        " window.note(document.documentElement.dataset.theme || 'dark'));")
    pg.goto(f"{url}/console/")
    pg.wait_for_timeout(1500)
    assert seen and all(t == "dark" for t in seen), seen
    context.close()
