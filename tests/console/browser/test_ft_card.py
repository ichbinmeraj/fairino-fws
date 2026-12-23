"""The Wrist F/T card on the Operate tab fits its numbers and its note.

The deck is 200 px high. With the six values in one column they took 119 px
and the drift note under them ("Drift: no zero is on record from this
gateway", the simulator's own) had 25 px of the 35 its two lines need, at
every laptop size up to 1440. Forces and torques now stand side by side.

A note too long for any card (the gateway's "not at the zero pose"
sentence, about 190 characters) scrolls inside the card, as before.

The simulator's status frames carry the force values the test asks for
(poisoned_sim.py); the long note is answered by the test itself.
Needs Playwright with Chromium, like test_boot.py.
"""
from __future__ import annotations

import json
import os
import pathlib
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

HERE = pathlib.Path(__file__).parent
SCREENS = [(1160, 720), (1280, 800), (1366, 768), (1440, 900), (1920, 1080)]
IDS = [f"{w}x{h}" for w, h in SCREENS]
#: As wide as the card must take: a sign, three digits, two decimals.
WIDE = [-123.45, 123.45, -123.45, -123.45, -123.45, 123.45]
#: The gateway's longest drift sentence (fws/force_zero.py), as it answers.
LONG = {"state": "not_comparable", "trust": "checked",
        "detail": ("the arm is 123.4 deg from the pose it was zeroed in; the "
                   "tool's weight turns with the wrist, so a difference here "
                   "is not drift. Come back to that pose to measure it")}
#: The fixed height of the deck above the 1150 px breakpoint (app.css).
DECK_PX = 200


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def gateway(tmp_path_factory):
    plan = tmp_path_factory.mktemp("plan") / "plan.json"
    plan.write_text(json.dumps({"ft": WIDE}), encoding="utf-8")
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, str(HERE / "poisoned_sim.py"), str(plan),
         "--port", str(port)],
        cwd=tmp_path_factory.mktemp("gateway"),
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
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
        yield f"http://127.0.0.1:{port}"
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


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


def open_operate(browser, gateway, size, drift=None):
    w, h = size
    page = browser.new_page(viewport={"width": w, "height": h})
    if drift is not None:
        page.route("**/api/v1/force/drift", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps(drift)))
    page.goto(f"{gateway}/console/")
    page.wait_for_function(
        "document.getElementById('ft-5')"
        " && document.getElementById('ft-5').textContent === '123.45'",
        timeout=15000)
    page.wait_for_function(
        "!document.getElementById('ft-drift').hidden"
        " && document.getElementById('ft-drift').textContent.length > 0",
        timeout=15000)
    return page


MEASURE = """() => {
  const r = (e) => e.getBoundingClientRect();
  const note = document.getElementById('ft-drift');
  const card = note.closest('.deck-panel');
  const deck = document.querySelector('.deck-zone');
  const box = document.getElementById('deck-ft');
  const cells = [...box.querySelectorAll('.deck-row label, .deck-row b')]
    .map((e) => { const b = r(e); return { text: e.textContent,
      left: b.left, right: b.right, top: b.top, bottom: b.bottom,
      cut: e.scrollWidth > e.clientWidth }; });
  return { note: { ...r(note).toJSON(), scrollH: note.scrollHeight,
                   clientH: note.clientHeight, text: note.textContent },
           card: { ...r(card).toJSON(), scrollH: card.scrollHeight,
                   clientH: card.clientHeight },
           deck: r(deck).height, box: r(box).toJSON(), cells,
           values: [0, 1, 2, 3, 4, 5].map(
             (i) => r(document.getElementById(`ft-${i}`)).toJSON()) };
}"""


def overlaps(a, b) -> bool:
    return (a["left"] < b["right"] - 0.5 and b["left"] < a["right"] - 0.5
            and a["top"] < b["bottom"] - 0.5 and b["top"] < a["bottom"] - 0.5)


@pytest.mark.parametrize("size", SCREENS, ids=IDS)
def test_the_note_and_every_value_are_whole(browser, gateway, size):
    page = open_operate(browser, gateway, size)
    try:
        m = page.evaluate(MEASURE)
        note, card = m["note"], m["card"]
        assert note["scrollH"] <= note["clientH"], (
            f"the note {note['text']!r} needs {note['scrollH']} px "
            f"and has {note['clientH']}")
        assert note["top"] >= card["top"] and note["bottom"] <= card["bottom"] + 0.5
        # The card and the deck keep their height.
        assert round(m["deck"]) == DECK_PX, m["deck"]
        assert abs(card["height"] - m["deck"]) < 1, (card["height"], m["deck"])
        assert card["scrollH"] <= card["clientH"]
        cells = m["cells"]
        assert sorted(c["text"] for c in cells if c["text"].startswith(("F", "T"))) == [
            "Fx", "Fy", "Fz", "Tx", "Ty", "Tz"]
        for c in cells:
            assert not c["cut"], f"{c['text']!r} is cut"
            assert c["left"] >= m["box"]["left"] - 0.5
            assert c["right"] <= m["box"]["right"] + 0.5, c
        for i, a in enumerate(cells):
            for b in cells[i + 1:]:
                assert not overlaps(a, b), (a, b)
        # Forces on the left, torques on the right, three rows each.
        v = m["values"]
        assert max(x["right"] for x in v[:3]) <= min(x["left"] for x in v[3:]), v
        for f, t in zip(v[:3], v[3:], strict=True):
            assert abs(f["top"] - t["top"]) < 1
    finally:
        page.close()


@pytest.mark.parametrize("size", SCREENS, ids=IDS)
def test_a_long_note_scrolls_inside_the_card(browser, gateway, size):
    page = open_operate(browser, gateway, size, drift=LONG)
    try:
        page.wait_for_function(
            "document.getElementById('ft-drift').textContent.includes('Come back')",
            timeout=15000)
        m = page.evaluate(MEASURE)
        note, card = m["note"], m["card"]
        assert note["top"] >= card["top"] and note["bottom"] <= card["bottom"] + 0.5
        assert round(m["deck"]) == DECK_PX
        assert abs(card["height"] - m["deck"]) < 1
        # Whatever does not fit scrolls in the note; the card does not grow.
        assert page.evaluate(
            "getComputedStyle(document.getElementById('ft-drift')).overflowY") == "auto"
        assert note["clientH"] >= 30, "less than two lines of the note show"
    finally:
        page.close()
