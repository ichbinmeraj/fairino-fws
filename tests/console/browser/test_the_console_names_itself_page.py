"""The console's page says who it is, in a real browser.

A program of a cell that is about to start something may have to know
whether a console page is open. The gateway lists who asked it what
(`GET /api/v1/system/clients`). This opens the page against the simulator
and reads that list: the page is in it under its name, with both of its
streams open, and nothing of the API was asked without the name.

It needs Playwright with Chromium and is skipped where that is missing; CI
has a job that installs both and runs it (see test_boot.py).
"""
from __future__ import annotations

import json
import os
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
WHO = "/api/v1/system/clients"
NAME = "fws-console"


@pytest.fixture(scope="module")
def gateway(tmp_path_factory, start_gateway):
    with start_gateway(SIMULATOR, tmp_path_factory.mktemp("gateway")) as url:
        yield url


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
        pg.on("pageerror", lambda e: pg.script_errors.append(str(e)))
        pg.goto(f"{gateway}/console/")
        pg.wait_for_function(
            "document.getElementById('sc-stream-text').textContent === 'live'",
            timeout=15000)
        yield pg
        browser.close()


def _told(gateway: str) -> dict:
    request = urllib.request.Request(
        gateway + WHO, headers={"X-FWS-Client": "the-test"})
    with urllib.request.urlopen(request, timeout=10) as answer:
        return json.loads(answer.read())


def _the_page(told: dict) -> dict | None:
    found = [c for c in told["clients"] if c["name"] == NAME]
    assert len(found) <= 1, found
    return found[0] if found else None


def test_the_page_is_listed_under_its_name_with_both_streams_open(
        page, gateway):
    deadline = time.monotonic() + 10.0
    while True:
        listed = _the_page(_told(gateway))
        streams = sorted(o["path"] for o in (listed or {}).get("open", [])
                         if o["method"] == "WEBSOCKET")
        if streams == ["/ws/events", "/ws/state"]:
            break
        assert time.monotonic() < deadline, (streams, listed)
        time.sleep(0.1)
    assert listed["requests"] > 0
    assert page.script_errors == []


def test_nothing_of_the_api_is_asked_without_the_name(page, gateway):
    """What a browser loads for a page (the files under /console) carries
    no header a page could set, and neither does what a browser asks for
    by itself: some ask for /favicon.ico, which is no route of the gateway
    and is listed with no path. Everything the page asks of the gateway
    does."""
    told = _told(gateway)
    without = [(c["address"], a["method"], a["path"])
               for c in told["clients"] if c["name"] is None
               for a in [*c["asked"], *c["open"]]
               if a["path"] not in (None, "/console/*")]
    assert without == []
    # And the files were counted, so the list above was not empty for
    # want of looking.
    assert any(a["path"] == "/console/*"
               for c in told["clients"] if c["name"] is None
               for a in c["asked"])


def test_a_stream_offers_the_name_with_and_without_a_key(page):
    offered = page.evaluate(
        "import('./js/stream.js').then((m) => "
        "[m.wsProtocols(null), m.wsProtocols('k')])")
    assert offered == [
        ["fws.v1", f"fws.client.{NAME}"],
        ["fws.v1", f"fws.client.{NAME}", "fws.key.aw"]]


def test_a_page_that_is_closed_is_listed_with_nothing_open(page, gateway):
    """Last, because it closes the page."""
    page.close()
    deadline = time.monotonic() + 10.0
    while True:
        listed = _the_page(_told(gateway))
        if listed is not None and listed["open"] == []:
            break
        assert time.monotonic() < deadline, listed
        time.sleep(0.1)
