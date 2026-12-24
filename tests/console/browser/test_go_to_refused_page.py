"""What the person at the console is told when a go-to is not sent (Teach).

The answer to "go to" is read, not glimpsed. A move the gateway refuses is
explained in a dialog that stays until it is closed, in the gateway's own
words: a note at the edge of the page is gone after six seconds, and the
reason for a pose that was taught with another tool takes longer than that
to read. Nobody is asked to confirm a move that is then refused, and a
confirmation that is cancelled says nothing more.

On the simulator. Skipped where Playwright or Chromium is missing, as the
other files here are.
"""
from __future__ import annotations

import json
import math
import os
import sys
import urllib.error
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
API = "/api/v1"


def _api(url, method, path, body=None, token=None):
    req = urllib.request.Request(
        f"{url}{API}{path}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 **({"X-FWS-Control-Token": token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, json.loads(raw) if raw else None


def _prepare(url) -> None:
    """Go-to switched on, AUTO, a home pose where the arm is, and `longer`:
    joints 20 degrees of joint 1 from there, saved with a tool pose 50 mm
    above where the active tool is at those joints."""
    status, lease = _api(url, "POST", "/control", {
        "client_id": "test-setup", "domains": ["program", "motion", "config"],
        "ttl_s": 30})
    assert status == 201, lease
    token = lease["token"]
    try:
        status, _ = _api(url, "POST", "/poses/home/capture", {}, token)
        assert status == 201
        status, _ = _api(url, "PUT", "/workflow/policy", {
            "goto_enabled": True, "goto_max_speed_pct": 10,
            "home_pose": "home", "by": "test setup",
            "reason": "the go-to tests", "confirm": True}, token)
        assert status == 200
        status, _ = _api(url, "PUT", "/robot/mode",
                         {"mode": "auto", "confirm": True}, token)
        assert status == 200
        _, state = _api(url, "GET", "/state")
        joints, (x, y, z, rx, ry, rz) = state["joints"], state["tcp"]
        # Joint 1 turns the whole arm about the base's upright axis.
        c, s = math.cos(math.radians(20)), math.sin(math.radians(20))
        status, _ = _api(url, "PUT", "/poses/longer", {
            "joints": [joints[0] + 20, *joints[1:]],
            "tcp": [x * c - y * s, x * s + y * c, z + 50.0, rx, ry, rz + 20]},
            token)
        assert status in (200, 201)
    finally:
        _api(url, "DELETE", "/control", None, token)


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
        _prepare(url)
        yield url, browser
        browser.close()


@pytest.fixture
def teach(site):
    """The Teach page with control taken, and the go-to requests it sends."""
    url, browser = site
    context = browser.new_context()
    pg = context.new_page()
    pg.script_errors = []
    pg.on("pageerror", lambda e: pg.script_errors.append(str(e)))
    pg.sent = []
    pg.on("request", lambda r: pg.sent.append(json.loads(r.post_data))
          if r.method == "POST" and "/teach/" in r.url else None)
    pg.goto(f"{url}/console/#operate")
    pg.wait_for_function(
        "document.getElementById('sc-stream-text').textContent === 'live'",
        timeout=15000)
    pg.click("#btn-lease")
    pg.wait_for_function(
        "document.getElementById('lease-title').textContent === 'In control'",
        timeout=5000)
    pg.evaluate("location.hash = 'teach'")
    pg.wait_for_selector('[data-show="longer"]', timeout=10000)
    yield pg
    assert pg.script_errors == []
    pg.evaluate("location.hash = 'operate'")
    if pg.text_content("#lease-title") == "In control":
        pg.click("#btn-lease")
        pg.wait_for_function(
            "document.getElementById('lease-title').textContent"
            " !== 'In control'", timeout=5000)
    context.close()


def _go_to(pg, pose: str) -> None:
    pg.click(f'[data-show="{pose}"]')
    pg.click(f'[data-goto="{pose}"]')
    pg.wait_for_selector("dialog[open]", timeout=10000)


def test_a_refused_go_to_is_explained_until_it_is_closed(teach):
    pg = teach
    _go_to(pg, "longer")
    assert pg.text_content("#dlg-title") == "Not going to longer"
    said = pg.inner_text("#dlg-body")
    assert "50.0 mm" in said
    assert "saved with tool 0 and work frame 0" in said
    assert "active now are tool 1 and work frame 0" in said
    assert "Nothing was written to the controller" in said
    # Nothing is asked, so there is one button, and it promises nothing.
    assert pg.text_content("#dlg-ok").strip() == "Close"
    assert pg.is_hidden("#dlg-cancel")
    # Not a note that goes away by itself.
    assert pg.locator("#toasts .toast.err").count() == 0
    pg.click("#dlg-ok")
    pg.wait_for_selector("dialog[open]", state="detached", timeout=3000)
    # The move was asked for once, and never with a confirmation.
    assert pg.sent == [{"pose": "longer", "speed": 5}]


def test_a_move_that_passes_is_confirmed_with_both_buttons(teach):
    """The dialog is one shared element. A refusal before it must not leave
    the confirmation without its way out."""
    pg = teach
    _go_to(pg, "longer")
    pg.click("#dlg-ok")
    pg.wait_for_selector("dialog[open]", state="detached", timeout=3000)
    _go_to(pg, "home")
    assert pg.text_content("#dlg-title") == "Go to home?"
    assert pg.is_visible("#dlg-cancel")
    assert "move" in pg.text_content("#dlg-ok")
    pg.click("#dlg-cancel")
    pg.wait_for_selector("dialog[open]", state="detached", timeout=3000)


def test_a_cancelled_confirmation_says_nothing_more(teach):
    pg = teach
    _go_to(pg, "home")
    pg.click("#dlg-cancel")
    pg.wait_for_selector("dialog[open]", state="detached", timeout=3000)
    pg.wait_for_timeout(600)
    assert pg.locator("dialog[open]").count() == 0
    assert pg.locator("#toasts .toast.err").count() == 0
    assert pg.sent == [{"pose": "home", "speed": 5}]


def test_a_confirmed_move_is_sent_and_told(teach):
    pg = teach
    _go_to(pg, "home")
    pg.click("#dlg-ok")
    pg.wait_for_selector("#toasts .toast.warn", timeout=15000)
    assert "Moving to home" in pg.text_content("#toasts .toast.warn")
    assert pg.sent == [{"pose": "home", "speed": 5},
                       {"pose": "home", "speed": 5, "confirm": True}]
    assert pg.locator("dialog[open]").count() == 0
