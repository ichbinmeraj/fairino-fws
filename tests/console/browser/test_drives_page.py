"""The Drives page in a real browser, on three simulated controllers.

- Robot software 3.9.8 read over CNDE: the controller sends joint speed,
  motor current and drive temperature, and joint torque that nothing has
  confirmed. The page shows all four, per joint, and marks the torque. The
  simulator sends what an FR20 on that release sent, the same numbers as
  current and as torque: the page says that they are one reading and puts
  a unit over neither (docs/joint-torque.md).
- The same, with a controller that refuses the name for the temperature, as
  a release does that predates it: the column is empty and the page says so.
- The simulator as it comes (an FR5 read on port 8083): the gateway reads
  none of the three there. The page shows the torque, marked, and says
  where the others come from.

The last two tests stand between the page and the gateway's stream to hold
frames back and to age them, and hold the page to saying that its numbers
are not live.

On a screen with no pointer (a pendant, a phone) what is known about each
column is one tap away, and on a screen 390 px wide all five columns are on
it. Needs Playwright with Chromium, like test_boot.py.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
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
RELEASE = [sys.executable, str(HERE / "release_sim.py"), "v3.9.8", "cnde"]
SIMULATOR = [sys.executable, "-m", "fws_console.cli", "--simulator"]
KEYS = ["joint_vel", "joint_current", "joint_temp", "joint_torque"]

#: One frame of the gateway's stream, read by the browser itself.
ONE_FRAME = """() => new Promise((resolve) => {
  const ws = new WebSocket(`ws://${location.host}/ws/state`);
  ws.onmessage = (e) => {
    const f = JSON.parse(e.data);
    if (f.layout || f.frame_len) { ws.close(); resolve(f); }
  };
})"""
#: What the table shows, column by column.
TABLE = """(keys) => Object.fromEntries(keys.map((k) => [k,
  [...document.querySelectorAll(`#dr-table td[data-dr="${k}"]`)]
    .map((td) => td.textContent)]))"""
NOTES = ("() => [...document.querySelectorAll('#dr-notes p')]"
         ".map((p) => p.textContent)")
UNITS = """(keys) => Object.fromEntries(keys.map((k) => [k,
  document.querySelector(`#dr-table [data-dr-unit="${k}"]`).textContent]))"""
SAME_NOTE = (
    "Current and torque are the same numbers: this robot software sends "
    "one reading under both names. One number cannot be both amperes and "
    "N·m, so the current column has no unit.")
TORQUE_DRAWN = ("() => { const td = document.querySelector("
                "'#dr-table td[data-dr=\"joint_torque\"]');"
                " return td && /\\d/.test(td.textContent); }")


def fixed(value: float, digits: int) -> str:
    """The page's own rule: `digits` decimals, and never minus zero."""
    text = f"{value:.{digits}f}"
    return text.lstrip("-") if float(text) == 0 else text


@pytest.fixture(scope="module")
def cnde(tmp_path_factory, start_gateway):
    with start_gateway(RELEASE, tmp_path_factory.mktemp("cnde")) as url:
        yield url


@pytest.fixture(scope="module")
def no_temperature(tmp_path_factory, start_gateway):
    command = [*RELEASE, "--without", "actual_joint_temp"]
    with start_gateway(command, tmp_path_factory.mktemp("notemp")) as url:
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


def open_drives(browser, gateway, between=None, viewport=None):
    """The console opened on the Drives page. `between(message)` stands
    between the gateway's stream and the page: it returns the frame to hand
    on, or None to hold it back."""
    page = browser.new_page(viewport=viewport or {"width": 1280, "height": 800})
    if between is not None:
        def stream(ws):
            server = ws.connect_to_server()

            def hand_on(message):
                out = between(message)
                if out is not None:
                    ws.send(out)
            server.on_message(hand_on)
        page.route_web_socket(re.compile(r".*/ws/state.*"), stream)
    page.goto(f"{gateway}/console/#drives")
    page.wait_for_function(TORQUE_DRAWN, timeout=20000)
    return page


def test_every_column_shows_what_the_controller_sends(browser, cnde):
    page = open_drives(browser, cnde)
    try:
        frame = page.evaluate(ONE_FRAME)
        assert frame["source"] == "cnde"
        shown = page.evaluate(TABLE, KEYS)
        for key, digits in (("joint_vel", 2), ("joint_current", 3),
                            ("joint_temp", 1)):
            sent = frame["dynamics"][key]
            assert len(sent) == 6
            assert shown[key] == [fixed(v, digits) for v in sent], key
        torque = frame["joint_torque_unconfirmed"]
        assert shown["joint_torque"] == [fixed(v, 3) for v in torque]
        # Each joint has a number of its own: the simulator's J2 carries
        # more than its J5, and the page shows what was sent.
        assert len(set(shown["joint_torque"])) > 1
        assert shown["joint_temp"] == ["30.0"] * 6
        # One reading under two names, as the FR20 sent it.
        assert shown["joint_current"] == shown["joint_torque"]
        assert page.evaluate(NOTES) == [SAME_NOTE]
        assert page.locator("#dr-stale").is_hidden()
        assert page.evaluate(
            "() => [...document.querySelectorAll('#dr-table tbody tr')]"
            ".map((tr) => tr.cells[0].textContent)") == [
                "J1", "J2", "J3", "J4", "J5", "J6"]
    finally:
        page.close()


def test_a_torque_nothing_confirmed_is_marked_in_its_column(browser, cnde):
    page = open_drives(browser, cnde)
    try:
        tag = page.locator("#dr-unconfirmed")
        assert tag.is_visible()
        assert tag.text_content() == "unconfirmed"
        head = page.locator("#dr-table thead th").nth(4)
        assert "Torque" in head.text_content()
        assert "nothing relies on it" in head.get_attribute("title")
        assert "without a unit" in head.get_attribute("title")
    finally:
        page.close()


def test_a_unit_stands_only_where_something_supports_it(browser, cnde):
    """No "N·m" over a torque nobody has confirmed, and no "A" over a
    current that is the torque's number."""
    page = open_drives(browser, cnde)
    try:
        page.wait_for_function(
            "() => document.querySelectorAll('#dr-notes p').length > 0",
            timeout=8000)
        assert page.evaluate(UNITS, KEYS) == {
            "joint_vel": "°/s", "joint_current": "", "joint_temp": "°C",
            "joint_torque": ""}
        heads = page.locator("#dr-table thead th")
        assert "N·m" not in heads.nth(4).text_content()
        assert re.sub(r"\s+", " ", heads.nth(2).text_content()).strip() == (
            "Current")
    finally:
        page.close()


def test_a_column_head_says_what_is_known_of_its_unit(browser, cnde):
    page = open_drives(browser, cnde)
    try:
        heads = page.locator("#dr-table thead th")
        assert [heads.nth(i).text_content().split()[0] for i in range(5)] == [
            "Joint", "Speed", "Current", "Temperature", "Torque"]
        assert "deg/s" in heads.nth(1).get_attribute("title")
        assert "names no unit" in heads.nth(3).get_attribute("title")
    finally:
        page.close()


def test_what_is_known_of_a_column_is_one_tap_away(browser, cnde):
    """A pendant has no pointer to hold over a column's name. The same
    sentences are under one line that opens with a tap."""
    page = open_drives(browser, cnde)
    try:
        known = page.locator("#dr-known")
        assert known.evaluate("el => el.tagName") == "DETAILS"
        assert not known.evaluate("el => el.open")
        temperature = known.locator("p", has_text="Temperature")
        assert not temperature.is_visible()
        known.locator("summary").click()
        assert temperature.is_visible()
        assert "names no unit" in temperature.inner_text()
        said = known.locator("p").all_inner_texts()
        assert [t.split(":")[0] for t in said] == [
            "Speed", "Current", "Temperature", "Torque"]
        # The page no longer tells a person to point at something.
        assert "Point at" not in page.locator(".drives").inner_text()
    finally:
        page.close()


def test_on_a_phone_every_column_is_on_the_screen(browser, cnde):
    """Five columns on a screen 390 px wide: the torque column was past the
    right edge, with nothing to say it was there."""
    page = open_drives(browser, cnde, viewport={"width": 390, "height": 844})
    try:
        box = page.evaluate(r"""() => {
          const t = document.querySelector('#dr-table');
          const cells = [...t.querySelectorAll('thead th')];
          return { wide: t.scrollWidth - t.clientWidth,
                   right: Math.max(...cells.map(
                     (c) => c.getBoundingClientRect().right)),
                   left: Math.min(...cells.map(
                     (c) => c.getBoundingClientRect().left)),
                   screen: document.documentElement.clientWidth,
                   heads: cells.map((c) => c.textContent.replace(/\s+/g, ' ')
                     .trim()) };
        }""")
        assert len(box["heads"]) == 5
        assert box["wide"] <= 1, box
        assert box["left"] >= 0 and box["right"] <= box["screen"], box
        shown = page.evaluate(TABLE, KEYS)
        assert all(re.fullmatch(r"-?\d+\.\d+", v)
                   for v in shown["joint_torque"])
    finally:
        page.close()


def test_the_page_is_a_tab_of_diagnose(browser, cnde):
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    try:
        page.goto(f"{cnde}/console/")
        page.wait_for_function(
            "document.getElementById('sc-stream-text').textContent === 'live'",
            timeout=20000)
        page.click("#section-diagnose")
        tab = page.locator("#tab-drives")
        assert tab.is_visible()
        assert tab.text_content() == "Drives"
        tab.click()
        page.wait_for_function(TORQUE_DRAWN, timeout=20000)
        assert page.locator("#panel-drives").is_visible()
        assert page.title() == "Drives · FWS Console"
        assert page.evaluate("location.hash") == "#drives"
    finally:
        page.close()


def test_a_name_the_robot_software_refuses_is_said(browser, no_temperature):
    page = open_drives(browser, no_temperature)
    try:
        frame = page.evaluate(ONE_FRAME)
        assert frame["refused_fields"] == ["actual_joint_temp"]
        assert frame["dynamics"]["joint_temp"] is None
        shown = page.evaluate(TABLE, KEYS)
        assert shown["joint_temp"] == ["—"] * 6
        assert shown["joint_vel"] == [
            fixed(v, 2) for v in frame["dynamics"]["joint_vel"]]
        assert page.evaluate(NOTES) == [
            "Temperature: this robot software does not send it (the "
            "controller refused the name actual_joint_temp).", SAME_NOTE]
    finally:
        page.close()


def test_on_8083_the_page_says_where_the_readings_come_from(browser, on_8083):
    page = open_drives(browser, on_8083)
    try:
        frame = page.evaluate(ONE_FRAME)
        assert frame.get("dynamics") is None
        shown = page.evaluate(TABLE, KEYS)
        for key in ("joint_vel", "joint_current", "joint_temp"):
            assert shown[key] == ["—"] * 6
        # This frame's joint torque was compared with the controller's
        # call on site. That shows where the number comes from, not what
        # it measures, so it is marked here too.
        assert frame["joint_torque"] is None
        assert shown["joint_torque"] == [
            fixed(v, 3) for v in frame["joint_torque_unconfirmed"]]
        assert page.locator("#dr-unconfirmed").is_visible()
        assert page.evaluate(UNITS, KEYS)["joint_torque"] == ""
        note, = page.evaluate(NOTES)
        assert note == (
            "Speed, current and temperature: the gateway reads these from "
            "the controller's CNDE channel, which robot software 3.9.5 and "
            "newer has. This gateway is reading the status frame on port "
            "8083.")
    finally:
        page.close()


def test_numbers_are_called_old_when_the_gateway_falls_silent(browser, cnde):
    held = {"back": False}
    page = open_drives(
        browser, cnde, lambda m: None if held["back"] else m)
    try:
        stale = page.locator("#dr-stale")
        assert stale.is_hidden()
        before = page.evaluate(TABLE, KEYS)
        held["back"] = True
        page.wait_for_function(
            "() => !document.getElementById('dr-stale').hidden", timeout=8000)
        assert re.fullmatch(
            r"Not live: nothing from the gateway for \d+ s\. "
            r"The numbers are the last ones received\.", stale.text_content())
        assert page.evaluate(
            "document.getElementById('dr-table').classList.contains('dr-old')")
        # The last numbers stay, marked: an empty table would say less.
        assert page.evaluate(TABLE, KEYS) == before
        held["back"] = False
        page.wait_for_function(
            "() => document.getElementById('dr-stale').hidden", timeout=8000)
        assert not page.evaluate(
            "document.getElementById('dr-table').classList.contains('dr-old')")
    finally:
        page.close()


def test_numbers_are_called_old_when_the_robot_stopped_sending(browser, cnde):
    """The gateway keeps sending frames and says how old the robot's own
    data was. The page goes by that age, not by the frames arriving."""
    age = {"s": None}

    def aged(message):
        if age["s"] is None:
            return message
        frame = json.loads(message)
        frame["age_s"] = age["s"]
        return json.dumps(frame)

    page = open_drives(browser, cnde, aged)
    try:
        stale = page.locator("#dr-stale")
        assert stale.is_hidden()
        age["s"] = 7.4
        page.wait_for_function(
            "() => !document.getElementById('dr-stale').hidden", timeout=8000)
        assert stale.text_content() == (
            "Not live: the robot's last status data is 7 s old. "
            "The numbers are the last ones it sent.")
        age["s"] = None
        page.wait_for_function(
            "() => document.getElementById('dr-stale').hidden", timeout=8000)
    finally:
        page.close()
