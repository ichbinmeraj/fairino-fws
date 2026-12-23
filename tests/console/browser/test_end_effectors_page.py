"""The End effectors page in a real browser, on the simulator.

A person picks a known tool, gives the two numbers the data sheet cannot
know (the slots), saves, and mounts it: the page asks first and shows the
gateway's own plan, the simulator then holds the tool point and the payload,
and the 3D view is given the shape to draw. A tool whose data sheet lacks a
value leaves that field empty and is not saved until it is filled in.

Needs Playwright with Chromium, like test_boot.py.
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
def gateway(tmp_path_factory, start_gateway):
    with start_gateway(SIMULATOR, tmp_path_factory.mktemp("ee")) as url:
        yield url


@pytest.fixture(scope="module")
def browser():
    try:
        with pw.sync_playwright() as p:
            b = p.chromium.launch()
            yield b
            b.close()
    except pw.Error as e:
        if REQUIRED:
            raise
        pytest.skip(f"Chromium could not start: {e}")


@pytest.fixture
def page(gateway, browser):
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    pg = context.new_page()
    pg.script_errors = []
    pg.on("pageerror", lambda e: pg.script_errors.append(str(e)))
    pg.goto(f"{gateway}/console/#operate")
    pg.wait_for_function(
        "document.getElementById('sc-stream-text').textContent === 'live'",
        timeout=15000)
    yield pg
    pg.goto(f"{gateway}/console/#operate")
    pg.wait_for_selector("#btn-lease", state="visible")
    if pg.text_content("#lease-title") == "In control":
        pg.click("#btn-lease")
        pg.wait_for_function(
            "document.getElementById('lease-title').textContent"
            " !== 'In control'", timeout=5000)
    assert pg.script_errors == []
    context.close()


def _get(url: str, path: str):
    with urllib.request.urlopen(url + path, timeout=5) as r:
        return json.loads(r.read())


def _take(pg):
    pg.click("#btn-lease")
    pg.wait_for_function(
        "document.getElementById('lease-title').textContent === 'In control'",
        timeout=5000)


def _open(pg, gateway):
    pg.goto(f"{gateway}/console/#endeffectors")
    pg.wait_for_selector("#ee-lib optgroup option", state="attached",
                         timeout=10000)


def test_the_page_is_in_the_setup_section(page, gateway):
    _open(page, gateway)
    tabs = page.eval_on_selector_all(
        "#tabs [role=tab]",
        "els => els.filter(e => e.offsetParent !== null)"
        ".map(e => e.textContent.trim())")
    assert tabs == ["Setup", "End effectors", "Config"]
    assert page.is_visible("section[data-tab=endeffectors] #ee-form")


def test_a_value_the_data_sheet_lacks_is_left_empty_and_not_saved(
        page, gateway):
    _take(page)
    _open(page, gateway)
    page.select_option("#ee-lib", "onrobot-sander")
    note = page.inner_text("#ee-lib-note")
    assert "not in the data sheet" in note and "1.2 kg" in note
    assert page.input_value("#ee-mass") == "1.2"
    assert page.eval_on_selector_all(
        "#ee-cog input", "els => els.map(e => e.value)") == ["", "", ""]
    assert page.eval_on_selector_all(
        "#ee-tcp input", "els => els.map(e => e.value)")[:3] == ["", "", ""]
    page.fill("#ee-reason", "sander fitted")
    page.click("#ee-save")
    page.wait_for_timeout(600)
    assert _get(gateway, "/api/v1/cell/end-effectors")["end_effectors"] == {}


def test_pick_save_and_mount_a_known_tool(page, gateway):
    _take(page)
    _open(page, gateway)
    page.select_option("#ee-lib", "onrobot-rg2")
    assert "OnRobot RG2 data sheet" in page.inner_text("#ee-lib-note")
    assert page.input_value("#ee-name") == "onrobot_rg2"
    page.fill("#ee-tool-slot", "3")
    page.fill("#ee-load-slot", "3")
    page.fill("#ee-reason", "gripper fitted")
    page.click("#ee-save")
    page.wait_for_selector(".ee-row[data-name=onrobot_rg2]", timeout=5000)
    before = _get(gateway, "/api/v1/setup/status")["active"]
    assert before["tool"] != 3                     # saving wrote nothing

    page.click(".ee-row[data-name=onrobot_rg2] [data-act=mount]")
    page.wait_for_selector("#dlg-ok", state="visible")
    plan = page.inner_text("#dlg-body")
    assert "Payload number 3" in plan and "0.780 kg" in plan
    assert "Tool point number 3" in plan and "200.00" in plan
    assert "simulator only" in plan
    page.fill("#dlg-input", "first fit")
    page.click("#dlg-ok")
    page.wait_for_selector(".ee-row[data-name=onrobot_rg2] .tag.ok",
                           timeout=5000)

    active = _get(gateway, "/api/v1/setup/status")["active"]
    assert active["tool"] == 3
    assert active["tool_offset"][:3] == [0.0, 0.0, 200.0]
    assert active["payload_kg"] == pytest.approx(0.78)
    doc = _get(gateway, "/api/v1/cell/end-effectors")
    assert doc["mounted"]["name"] == "onrobot_rg2"
    assert doc["mounted"]["reason"] == "first fit"
    assert "onrobot_rg2" in page.inner_text("#ee-now")

    # The 3D view is handed the shape, in the base frame, to draw.
    status = _get(gateway, "/api/v1/zones/status")
    assert status["tool"]["end_effector"] == "onrobot_rg2"
    assert status["tool"]["shape"][0]["type"] == "capsule"
