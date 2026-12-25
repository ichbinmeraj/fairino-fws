"""The replay card's line about the global speed, before any path is recorded.

The line beside "robot global speed %" says what the gateway knows of the
controller's global speed and what the controller's own status reads. It was
filled in only once a recorded path was picked. On a console with no path
recorded it stayed empty, and the one way to make it speak was Set, which
writes to the controller. Reading must not need a write.

Two gateways. The simulator of robot software 3.9.8 read over CNDE
(release_sim.py), whose status carries the two values the vendor's SDK names
as the global speed, and the plain simulator, whose 8083 frame carries
neither.

On that release, in automatic mode with no program running, the gateway
compares the automatic-mode value with the speed set through it, and the
line says what came of it. The simulator starts in manual mode, where the
value is shown and not compared.
Needs Playwright with Chromium, like test_boot.py.
"""
from __future__ import annotations

import contextlib
import json
import os
import pathlib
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

HERE = pathlib.Path(__file__).parent
RELEASE = [sys.executable, str(HERE / "release_sim.py"), "v3.9.8", "cnde"]
SIMULATOR = [sys.executable, "-m", "fws_console.cli", "--simulator"]

UNKNOWN = ("not set from here yet, so unknown. Set it before Play: the "
           "replay percentage multiplies it.")
READS = " The controller's status reads {auto} for automatic mode and 0.2 " \
        "for manual mode"
REPORTED = READS.format(auto=1) + "; the gateway does not take that as the " \
                                  "speed."
NOT_COMPARED = (
    "; not compared with the speed set: measured in automatic mode only, "
    "and the status does not say that the controller is in automatic mode.")
AGREES = "; the automatic-mode value agrees with the speed set."
SPOKEN = "() => document.getElementById('pr-gs-now').textContent.length > 0"


@pytest.fixture(scope="module")
def cnde(tmp_path_factory, start_gateway):
    with start_gateway(RELEASE, tmp_path_factory.mktemp("cnde")) as url:
        yield url


@pytest.fixture(scope="module")
def on_8083(tmp_path_factory, start_gateway):
    with start_gateway(SIMULATOR, tmp_path_factory.mktemp("8083")) as url:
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


def _get(base, path):
    with urllib.request.urlopen(base + path, timeout=10) as r:
        return json.loads(r.read())


def open_teach(browser, gateway):
    """The Teach page as a person who has not taken control sees it, with
    every request the page sent that was not a read."""
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.script_errors = []
    page.on("pageerror", lambda e: page.script_errors.append(str(e)))
    page.wrote = []
    page.on("request", lambda r: page.wrote.append(f"{r.method} {r.url}")
            if r.method != "GET" else None)
    page.goto(f"{gateway}/console/#teach")
    page.wait_for_function(
        "document.getElementById('sc-stream-text').textContent === 'live'",
        timeout=15000)
    return page


def test_the_simulators_are_the_cases_this_is_about(cnde, on_8083):
    """No path recorded, no speed set from here, and the two values in the
    one gateway's answer and not in the other's: if that stops being so,
    the tests below prove nothing."""
    for gateway in (cnde, on_8083):
        assert _get(gateway, "/api/v1/handguide/recordings")["items"] == []
        assert _get(gateway, "/api/v1/robot/speed")["known"] is False
    reported = _get(cnde, "/api/v1/robot/speed")["reported"]
    assert reported["speed_scale_auto"] == 1.0
    assert reported["speed_scale_manual"] == 0.2
    assert reported["confirmed"] is False
    assert reported["agrees"] is None
    assert _get(on_8083, "/api/v1/robot/speed")["reported"] is None
    assert _get(cnde, "/api/v1/robot/status")["mode"]["value"] == "manual"


def test_the_line_speaks_before_any_path_is_recorded(browser, cnde):
    page = open_teach(browser, cnde)
    try:
        page.wait_for_function(SPOKEN, timeout=15000)
        assert page.text_content("#pr-gs-now") == UNKNOWN + REPORTED
        assert page.script_errors == []
    finally:
        page.close()


def test_reading_the_line_wrote_nothing(browser, cnde):
    page = open_teach(browser, cnde)
    try:
        page.wait_for_function(SPOKEN, timeout=15000)
        assert page.wrote == []
    finally:
        page.close()


def test_what_the_status_reads_fills_no_box(browser, cnde):
    """The two values are shown and used by nothing: the box a speed is
    typed into stays empty, so Set cannot send a number nobody typed."""
    page = open_teach(browser, cnde)
    try:
        page.wait_for_function(SPOKEN, timeout=15000)
        assert page.input_value("#pr-gs") == ""
    finally:
        page.close()


def test_a_status_without_the_two_values_adds_no_sentence(browser, on_8083):
    page = open_teach(browser, on_8083)
    try:
        page.wait_for_function(SPOKEN, timeout=15000)
        assert page.text_content("#pr-gs-now") == UNKNOWN
        assert page.script_errors == []
    finally:
        page.close()


@contextlib.contextmanager
def another_console(gateway):
    """A second client with control of motion: `put(path, body)` writes
    through the gateway as it would."""
    req = urllib.request.Request(
        f"{gateway}/api/v1/control", method="POST",
        data=json.dumps({"client_id": "another console",
                         "domains": ["motion"], "ttl_s": 30}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        token = json.loads(r.read())["token"]

    def put(path, body):
        req = urllib.request.Request(
            f"{gateway}{path}", method="PUT", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json",
                     "X-FWS-Control-Token": token})
        with urllib.request.urlopen(req, timeout=10) as r:
            assert r.status == 200

    try:
        yield put
    finally:
        req = urllib.request.Request(
            f"{gateway}/api/v1/control", method="DELETE",
            headers={"X-FWS-Control-Token": token})
        urllib.request.urlopen(req, timeout=10).close()


def test_the_line_follows_the_gateway_while_the_page_is_open(browser, cnde):
    """Set from another console, with no path recorded here: the line says
    so within the card's slow tick, without the page being opened again.
    The simulator is in manual mode, so what its status reads is shown and
    not compared, and the line says why."""
    page = open_teach(browser, cnde)
    try:
        page.wait_for_function(SPOKEN, timeout=15000)
        assert page.text_content("#pr-gs-now").startswith("not set from here")
        with another_console(cnde) as put:
            put("/api/v1/robot/speed", {"percent": 40})
        page.wait_for_function(
            "() => document.getElementById('pr-gs-now').textContent"
            ".startsWith('last set from here: 40%')", timeout=15000)
        line = page.text_content("#pr-gs-now")
        assert "; the pendant can have changed it." in line
        assert line.endswith(READS.format(auto=0.4) + NOT_COMPARED)
    finally:
        page.close()


def test_in_automatic_mode_the_line_says_that_the_controller_agrees(
        browser, cnde):
    """Robot software 3.9.8, automatic mode, no program running: a couple
    of seconds after a speed is set, the status has been compared with it.
    The line says that the two agree, and no longer that the pendant can
    have changed it."""
    page = open_teach(browser, cnde)
    try:
        page.wait_for_function(SPOKEN, timeout=15000)
        with another_console(cnde) as put:
            put("/api/v1/robot/mode", {"mode": "auto", "confirm": True})
            try:
                put("/api/v1/robot/speed", {"percent": 60})
                page.wait_for_function(
                    "() => document.getElementById('pr-gs-now').textContent"
                    f".endsWith({json.dumps(AGREES)})", timeout=20000)
                line = page.text_content("#pr-gs-now")
                assert line.startswith("last set from here: 60% (")
                assert "the pendant can have changed it" not in line
                assert line.endswith(READS.format(auto=0.6) + AGREES)
                got = _get(cnde, "/api/v1/robot/speed")
                assert got["known"] is True and got["percent"] == 60
                assert got["reported"]["agrees"] is True
                assert page.script_errors == []
            finally:
                put("/api/v1/robot/mode", {"mode": "manual"})
    finally:
        page.close()
