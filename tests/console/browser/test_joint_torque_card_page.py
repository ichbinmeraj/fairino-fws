"""The Joint torque card on a robot software where nothing confirmed it yet.

An FR20 on robot software 3.9.8, read over CNDE, showed an empty Joint
torque chart and no word (23 Dec 2026). The simulator here is that release,
read the same way (release_sim.py): the controller sends joint torque under
its own name and nothing has confirmed it.

The card must draw it, say "unconfirmed" beside the title, and keep the
title row whole on a small screen. Until a person has attested it the
numbers stand without a unit: the card said "Nm" over an FR20's numbers,
of which one unit was about 140 N·m at the joint (docs/joint-torque.md).
Once attested, the label goes, the unit comes and the chart stays. The
Config page says the same.
Needs Playwright with Chromium, like test_boot.py.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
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
SCREENS = [(1160, 720), (1280, 800), (1440, 900)]
IDS = [f"{w}x{h}" for w, h in SCREENS]


@pytest.fixture(scope="module")
def gateway(tmp_path_factory, start_gateway):
    command = [sys.executable, str(HERE / "release_sim.py"), "v3.9.8", "cnde"]
    with start_gateway(command, tmp_path_factory.mktemp("gateway")) as url:
        yield url


@pytest.fixture(scope="module")
def browser(gateway):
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


def _call(base, method, path, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-FWS-Control-Token"] = token
    req = urllib.request.Request(
        base + path, method=method, headers=headers,
        data=None if body is None else json.dumps(body).encode())
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


DRAWN = ("() => { const b = document.querySelector('#sparks .spark b');"
         " return b && /^-?\\d/.test(b.textContent); }")


def open_operate(browser, gateway, size=(1440, 900)):
    w, h = size
    page = browser.new_page(viewport={"width": w, "height": h})
    page.goto(f"{gateway}/console/")
    page.wait_for_function(
        "document.getElementById('sc-stream-text').textContent === 'live'",
        timeout=15000)
    page.wait_for_function(DRAWN, timeout=15000)
    return page


def test_the_simulator_is_the_case_this_is_about(gateway):
    """Read over CNDE, joint torque only documented: if the simulator or
    the gateway stops being that, the tests below prove nothing."""
    layout = _call(gateway, "GET", "/api/v1/telemetry/layout")
    assert layout["source"] == "cnde"
    assert layout["trust"]["joint_torque"] == "documented"
    state = _call(gateway, "GET", "/api/v1/robot/state")
    assert state["joint_torque_nm"] is None
    assert len(state["joint_torque_reported"]) == 6


def test_an_unconfirmed_torque_is_drawn_and_labelled(browser, gateway):
    page = open_operate(browser, gateway)
    try:
        assert page.locator("#sparks").is_visible()
        assert page.locator("#torque-none").is_hidden()
        tag = page.locator("#torque-trust")
        assert tag.is_visible()
        assert tag.text_content() == "unconfirmed"
        assert "nothing relies on it" in tag.get_attribute("title")
        assert "without a unit" in tag.get_attribute("title")
        assert page.locator("#torque-beside").text_content() == (
            "no unit · 60 s")
        # Six charts, each with a number of its own: the simulator's J2
        # carries more than its J5, and the page shows what was sent, to
        # the third decimal: its J5 reads -0.0013.
        sent = _call(gateway, "GET",
                     "/api/v1/robot/state")["joint_torque_reported"]
        shown = page.evaluate(
            "() => [...document.querySelectorAll('#sparks .spark b')]"
            ".map((b) => b.textContent)")
        assert len(shown) == 6
        assert all(re.fullmatch(r"-?\d\.\d{3}", text) for text in shown)
        assert [float(text) for text in shown] == pytest.approx(
            sent, abs=0.00051)
    finally:
        page.close()


MEASURE = """(id) => {
  const box = (b) => ({ left: b.left, right: b.right, top: b.top,
                        bottom: b.bottom });
  const tag = document.getElementById(id);
  const h2 = tag.closest('h2');
  const card = tag.closest('.deck-panel');
  // Every piece of the row with something to read in it, text that is
  // the title itself included, and the boxes its words stand in: one box
  // is one line.
  const pieces = [...h2.childNodes].filter(
    (n) => n.textContent.trim() && !n.hidden).map((n) => {
      const range = document.createRange();
      range.selectNodeContents(n);
      const lines = [...range.getClientRects()].filter((b) => b.width > 0);
      const tops = new Set(lines.map((b) => Math.round(b.top)));
      const b = range.getBoundingClientRect();
      const shown = n.nodeType === 1 ? getComputedStyle(n) : null;
      return { text: n.textContent.trim(), lines: tops.size,
               middle: (b.top + b.bottom) / 2,
               upper: shown ? shown.textTransform === 'uppercase' : true,
               ...box(b) };
    });
  return { pieces, card: box(card.getBoundingClientRect()),
           height: h2.getBoundingClientRect().height }; }"""


def _overlap(a, b) -> bool:
    return (a["left"] < b["right"] - 0.5 and b["left"] < a["right"] - 0.5
            and a["top"] < b["bottom"] - 0.5 and b["top"] < a["bottom"] - 0.5)


def _whole(m) -> None:
    for piece in m["pieces"]:
        # "JOINT / TORQUE" and "10.0 / HZ" were one piece on two lines.
        assert piece["lines"] == 1, (piece, m)
        assert piece["left"] >= m["card"]["left"] - 0.5, (piece, m)
        assert piece["right"] <= m["card"]["right"] + 0.5, (piece, m)
    for i, a in enumerate(m["pieces"]):
        for b in m["pieces"][i + 1:]:
            assert not _overlap(a, b), (a, b)
    # What does not fit goes to a second line; there is never a third.
    # Pieces of one line share its middle, whatever their height.
    rows: list[float] = []
    for piece in m["pieces"]:
        if not any(abs(piece["middle"] - row) < 4 for row in rows):
            rows.append(piece["middle"])
    assert len(rows) <= 2, (rows, m)


@pytest.mark.parametrize("size", SCREENS, ids=IDS)
def test_the_title_row_is_whole_with_the_label_in_it(browser, gateway, size):
    """The label joins a row that already held the title, the units and
    the stream rate, in a card about 270 px wide. No piece of the row may
    be broken in two, cut by the card or set over another."""
    page = open_operate(browser, gateway, size)
    try:
        page.wait_for_function(
            "document.getElementById('stream-rate').textContent.length > 0",
            timeout=15000)
        m = page.evaluate(MEASURE, "torque-trust")
        texts = [piece["text"] for piece in m["pieces"]]
        assert texts[:3] == ["Joint torque", "no unit · 60 s",
                             "unconfirmed"], m
        assert len(texts) == 4 and texts[3].endswith("Hz"), m
        _whole(m)
        # Only the title is set in capitals: the page showed "10.0 HZ",
        # and the label louder than every other label in the console.
        assert [piece["upper"] for piece in m["pieces"]] == [
            True, False, False, False], m
    finally:
        page.close()


@pytest.mark.parametrize("size", SCREENS, ids=IDS)
def test_the_force_card_keeps_its_title_row_whole_too(browser, gateway,
                                                      size):
    """The same label has stood in the Wrist F/T card since the force
    block was first shown unconfirmed, and broke that row the same way
    ("WRIST / F/T")."""
    page = open_operate(browser, gateway, size)
    try:
        page.wait_for_function(
            "!document.getElementById('ft-trust').hidden", timeout=15000)
        m = page.evaluate(MEASURE, "ft-trust")
        assert [piece["text"] for piece in m["pieces"]] == [
            "Wrist F/T", "N · Nm", "unconfirmed"], m
        _whole(m)
        assert [piece["upper"] for piece in m["pieces"]] == [
            True, False, False], m
    finally:
        page.close()


def test_the_config_page_says_unconfirmed_too(browser, gateway):
    page = open_operate(browser, gateway)
    try:
        page.click("#section-setup")
        page.click("#tab-config")
        page.wait_for_function(
            "document.querySelector('#cf-torque dl')", timeout=15000)
        card = page.locator("#cf-torque")
        assert card.locator(".tag.warn").text_content() == "unconfirmed"
        text = card.text_content()
        assert "nothing relies on it" in text
        assert "CNDE actual_joint_torque" in text
        # Six numbers as the controller reports them, and why no unit
        # stands behind them.
        numbers = card.locator("dl dd").all_text_contents()
        assert len(numbers) == 6
        assert all(re.fullmatch(r"-?\d+\.\d{3}", n) for n in numbers), numbers
        assert "without a unit" in text
        assert "docs/joint-torque.md" in text
    finally:
        page.close()


def test_once_attested_the_label_goes_and_the_chart_stays(browser, gateway):
    """Last in the file: the gateway keeps the attestation."""
    page = open_operate(browser, gateway)
    try:
        assert page.locator("#torque-trust").is_visible()
        token = _call(gateway, "POST", "/api/v1/control", {
            "domains": ["config"], "client_id": "test-attest"})["token"]
        _call(gateway, "POST", "/api/v1/telemetry/trust/joint_torque/attest", {
            "who": "a test", "confirm": True,
            "note": "a known weight at a known distance from joint 3"}, token)
        _call(gateway, "DELETE", "/api/v1/control", token=token)
        page.wait_for_function(
            "document.getElementById('torque-trust').hidden", timeout=15000)
        assert page.locator("#sparks").is_visible()
        assert page.locator("#torque-none").is_hidden()
        assert page.evaluate(DRAWN)
        # What a person confirmed is the unit, and now it stands there.
        assert page.locator("#torque-beside").text_content() == "Nm · 60 s"
        page.click("#section-setup")
        page.click("#tab-config")
        page.wait_for_function(
            "document.querySelector('#cf-torque dl')", timeout=15000)
        card = page.locator("#cf-torque")
        assert card.locator(".tag.warn").count() == 0
        numbers = card.locator("dl dd").all_text_contents()
        assert len(numbers) == 6
        assert all(n.endswith(" N·m") for n in numbers), numbers
    finally:
        page.close()
