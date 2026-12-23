"""The page really starts, in a real browser, against the simulator.

The other tests read the files as text. They passed on the day a conflict
marker in one module left the console at "connecting…", because only a
browser notices a module that does not parse. This one opens the page.

It needs Playwright with Chromium and is skipped where that is missing; CI
has a job that installs both and runs it. FWS_CHROMIUM names a Chromium to
use in place of the one Playwright installs. With FWS_BROWSER_REQUIRED set,
as in that job, a browser that cannot start is a failure and not a skip.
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
def gateway(tmp_path_factory):
    port = _free_port()
    # In a scratch directory: the gateway writes its data files where it runs.
    proc = subprocess.Popen(
        [sys.executable, "-m", "fws_console.cli", "--simulator",
         "--port", str(port)],
        cwd=tmp_path_factory.mktemp("gateway"),
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}"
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
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture(scope="module")
def page(gateway):
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch(
                executable_path=os.environ.get("FWS_CHROMIUM") or None)
        except pw.Error as e:
            if REQUIRED:
                raise
            pytest.skip(f"no Chromium to launch: {e}")
        pg = browser.new_page(viewport={"width": 1366, "height": 768})
        pg.script_errors = []
        pg.refused = []
        pg.on("pageerror", lambda e: pg.script_errors.append(str(e)))
        pg.on("response", lambda r: _note_refusal(pg, gateway, r))
        pg.goto(f"{gateway}/console/")
        yield pg
        browser.close()


def _note_refusal(pg, gateway, response) -> None:
    if response.status >= 400:
        pg.refused.append(f"{response.status} {response.request.method} "
                          f"{response.url.removeprefix(gateway)}")


@pytest.fixture(scope="module")
def toured(page):
    """The page after every tab has been opened once."""
    page.wait_for_function(
        "document.getElementById('sc-stream-text').textContent === 'live'",
        timeout=15000)
    # The rail holds the six sections; a section's pages are the tabs above
    # the page, and a section with one page shows no tab bar.
    opened = 0
    for section in page.locator("#sections button[data-section]").all():
        section.click()
        page.wait_for_timeout(400)
        tabs = page.locator("#tabs button[role=tab]:visible").all()
        opened += len(tabs) or 1
        for tab in tabs:
            tab.click()
            page.wait_for_timeout(400)
    # Every page the document holds was reached from the rail.
    assert opened == page.locator("section[data-tab]").count(), opened
    page.wait_for_timeout(1000)         # answers still on their way
    return page


def test_the_page_starts_and_goes_live(page):
    # "connecting…" is what the header says until the script has run.
    page.wait_for_function(
        "document.getElementById('sc-robot-name').textContent"
        " !== 'connecting…'", timeout=15000)
    page.wait_for_function(
        "document.getElementById('sc-stream-text').textContent === 'live'",
        timeout=15000)
    assert page.locator("#tabs button[role=tab]").count() >= 17
    assert page.script_errors == []


def test_every_tab_opens_without_a_script_error(toured):
    assert toured.script_errors == []


def test_no_tab_asks_for_something_the_gateway_refuses(toured):
    """Opening the tabs sends only reads, and the simulator answers every
    one. A 404 here is a tab asking for a route this gateway does not have;
    a 403 or 409 is a tab asking before it has looked whether it may."""
    assert toured.refused == []


def test_the_jog_pad_is_on_screen_and_stop_needs_no_control(page):
    page.click("#section-operate")
    box = page.locator(".jog-panel").bounding_box()
    assert box and box["height"] > 300, box
    assert page.locator("#btn-stop").is_enabled()
