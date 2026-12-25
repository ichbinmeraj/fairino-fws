"""The arm's payload on the pages, while a program runs.

While a program runs or is paused the gateway does not ask the controller
for the arm's payload (tests/test_payload_is_not_asked_during_a_program.py),
and answers with the controller's last answer, its age, and why it was not
read now. A page that printed that number as it prints one read now would
show an earlier value as the present one.

One gateway on a simulator whose program this file sets running and stops
(running_sim.py). Each page is looked at with no program, where it must be
what it was, and during a run, where the number has "read N s ago; not asked
while a program runs or is paused" beside it.

The step of "Commission the sensor" that prints the same number is held to
the same words by tests/console/test_payload_read_earlier.py; it opens only
after two steps that write to the controller.
Needs Playwright with Chromium, like test_boot.py.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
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

HERE = pathlib.Path(__file__).parent
EARLIER = re.compile(
    r"read \d+ s ago; not asked while a program runs or is paused")
WHY = ("not asked while a program runs or is paused (the controller can "
       "take seconds to answer it then)")


@pytest.fixture(scope="module")
def cell(tmp_path_factory, start_gateway):
    """The gateway's address and the file that says whether a program runs."""
    folder = tmp_path_factory.mktemp("running")
    program = folder / "program.txt"
    command = [sys.executable, str(HERE / "running_sim.py"), str(program)]
    with start_gateway(command, folder) as url:
        yield url, program


@pytest.fixture
def gateway(cell):
    return cell[0]


def _get(base, path):
    with urllib.request.urlopen(base + path, timeout=10) as r:
        return json.loads(r.read())


def _until(pred, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def program(cell):
    """Set the simulated program's state, and wait until the gateway goes
    by it: the status stream it reads that from is a moment behind the
    controller. Stopped again when the test ends."""
    url, file = cell

    def set_state(state: int) -> None:
        file.write_text(str(state))
        assert _until(lambda: ("not_read" in _get(
            url, "/api/v1/robot/payload")) == (state != 1)), (
            "the gateway never went by the program's new state")

    set_state(1)
    yield set_state
    set_state(1)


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


@pytest.fixture
def page(browser, gateway):
    pg = browser.new_page(viewport={"width": 1440, "height": 900})
    pg.script_errors = []
    pg.on("pageerror", lambda e: pg.script_errors.append(str(e)))
    yield pg
    pg.close()


def _open(page, gateway, tab):
    page.goto(f"{gateway}/console/#{tab}")
    page.wait_for_function(
        "document.getElementById('sc-stream-text').textContent === 'live'",
        timeout=15000)


def _text(page, selector):
    """The element's text with runs of white space made one space. A term
    and its value in a list have none between them."""
    return " ".join((page.text_content(selector) or "").split())


def test_the_simulator_is_the_case_this_is_about(gateway, program):
    """2.5 kg read with no program, and during a run the same number given
    as an earlier answer: if that stops being so, the tests below prove
    nothing."""
    assert _get(gateway, "/api/v1/robot/payload") == {
        "mass_kg": 2.5, "cog_mm": [1.0, 2.0, 30.0]}
    program(2)
    during = _get(gateway, "/api/v1/robot/payload")
    assert during["mass_kg"] == 2.5 and during["not_read"] == WHY
    assert during["age_s"] >= 0


def test_the_teach_page(browser, page, gateway, program):
    _open(page, gateway, "teach")
    page.wait_for_function(
        "document.getElementById('hg-sub').textContent.includes('payload')",
        timeout=15000)
    assert "payload 2.5 kg" in _text(page, "#hg-sub")
    assert "read" not in _text(page, "#hg-sub")
    program(2)
    # The card asks the gateway again every few seconds.
    page.wait_for_function(
        "document.getElementById('hg-sub').textContent.includes('(read ')",
        timeout=20000)
    sub = _text(page, "#hg-sub")
    assert re.search(r"payload 2\.5 kg \(" + EARLIER.pattern + r"\)", sub), sub
    program(1)
    page.wait_for_function(
        "!document.getElementById('hg-sub').textContent.includes('(read ')",
        timeout=20000)
    assert "payload 2.5 kg" in _text(page, "#hg-sub")
    assert page.script_errors == []


def test_the_setup_page(browser, page, gateway, program):
    _open(page, gateway, "setup")
    page.wait_for_function(
        "document.getElementById('su-status').textContent"
        ".includes('Active payload')", timeout=15000)
    assert "2.500 kg" in _text(page, "#su-status")
    assert page.query_selector("#su-payload-earlier") is None
    program(2)
    page.reload()
    page.wait_for_selector("#su-payload-earlier", timeout=15000)
    assert "2.500 kg" in _text(page, "#su-status")
    assert re.fullmatch("· " + EARLIER.pattern,
                        _text(page, "#su-payload-earlier"))
    assert page.script_errors == []


def test_the_end_effectors_page(browser, page, gateway, program):
    _open(page, gateway, "endeffectors")
    page.wait_for_function(
        "document.getElementById('ee-now').textContent"
        ".includes(\"Robot's payload\")", timeout=15000)
    assert "2.500 kg" in _text(page, "#ee-now")
    assert page.query_selector("#ee-payload-earlier") is None
    program(2)
    page.reload()
    page.wait_for_selector("#ee-payload-earlier", timeout=15000)
    assert "2.500 kg" in _text(page, "#ee-now")
    assert re.fullmatch("· " + EARLIER.pattern,
                        _text(page, "#ee-payload-earlier"))
    assert page.script_errors == []


def test_the_force_page(browser, page, gateway, program):
    _open(page, gateway, "force")
    page.wait_for_function(
        "document.getElementById('f-pay').textContent.includes('robot')",
        timeout=15000)
    assert "robot2.500 kg" in _text(page, "#f-pay")
    assert page.query_selector("#f-pay-earlier") is None
    assert page.query_selector("#f-pay-unchecked") is None
    program(2)
    page.reload()
    page.wait_for_selector("#f-pay-earlier", timeout=15000)
    assert "robot2.500 kg" in _text(page, "#f-pay")
    assert re.fullmatch("· " + EARLIER.pattern,
                        _text(page, "#f-pay-earlier"))
    assert _text(page, "#f-pay-unchecked") == (
        f"Not compared now: the arm's payload is {WHY}.")
    assert page.script_errors == []


def test_the_developers_payload_card(browser, page, gateway, program):
    _open(page, gateway, "config")
    page.wait_for_function(
        "document.getElementById('cf-payload').textContent.includes('mass')",
        timeout=15000)
    assert "mass2.5 kg" in _text(page, "#cf-payload")
    assert page.query_selector("#cf-payload-earlier") is None
    program(2)
    page.click("#cf-reload")
    page.wait_for_selector("#cf-payload-earlier", timeout=15000)
    assert "mass2.5 kg" in _text(page, "#cf-payload")
    assert re.fullmatch(EARLIER.pattern, _text(page, "#cf-payload-earlier"))
    assert page.script_errors == []
