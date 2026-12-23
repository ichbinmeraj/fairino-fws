"""The joints deck shows every row whole on a laptop screen.

At 1280 x 800 the deck was 194 px wide, its grid needed 214, and the last
column, each joint's headroom, was cut: "1" where "175°" belongs. The
headroom bar kept a 60 px minimum that the deck could not give. scrollWidth
and clientWidth do not show this: the cut cells read 40 for both. So the
test measures where each cell ends against the box of its deck.

Needs Playwright with Chromium, like test_boot.py.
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

#: Laptop screens the Operate tab must fit, the narrowest first. 1160 is
#: just above the 1150 px breakpoint where the cockpit turns into one
#: column and the deck gets the whole width.
SCREENS = [(1160, 720), (1280, 800), (1366, 768), (1440, 900), (1920, 1080)]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def gateway(tmp_path_factory):
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "fws_console.cli", "--simulator",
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


MEASURE = """() => {
  const deck = document.getElementById('deck-joints').getBoundingClientRect();
  return [0, 1, 2, 3, 4, 5].map((i) => {
    const head = document.getElementById(`jt-h-${i}`);
    const cell = head.getBoundingClientRect();
    const bar = document.getElementById(`jt-b-${i}`).getBoundingClientRect();
    const angle = document.getElementById(`jt-a-${i}`);
    const a = angle.getBoundingClientRect();
    return { right: cell.right, left: cell.left, deckRight: deck.right,
             barLeft: bar.left, barRight: bar.right, angleRight: a.right,
             deckLeft: deck.left, text: head.textContent,
             barWidth: bar.width, angleCut: angle.scrollWidth > angle.clientWidth };
  });
}"""


@pytest.mark.parametrize("size", SCREENS, ids=[f"{w}x{h}" for w, h in SCREENS])
def test_every_joint_row_is_whole(browser, gateway, size):
    w, h = size
    page = browser.new_page(viewport={"width": w, "height": h})
    try:
        page.goto(f"{gateway}/console/")
        # Headroom is drawn once the limits have come with a frame.
        page.wait_for_function(
            "[0,1,2,3,4,5].every((i) => { const e ="
            " document.getElementById(`jt-h-${i}`);"
            " return e && e.textContent.endsWith('°'); })", timeout=15000)
        for i, row in enumerate(page.evaluate(MEASURE)):
            assert row["right"] <= row["deckRight"] + 0.5, (
                f"J{i + 1} headroom {row['text']!r} ends at {row['right']:.0f}, "
                f"the deck at {row['deckRight']:.0f}")
            assert row["left"] >= row["deckLeft"], row
            assert row["barWidth"] >= 12, f"J{i + 1} bar is {row['barWidth']} px"
            assert not row["angleCut"], f"J{i + 1} angle is cut"
            # Whole is not enough: a bar that keeps its width in a narrower
            # track runs over the headroom number.
            assert row["barRight"] <= row["left"] + 0.5, (
                f"J{i + 1} bar ends at {row['barRight']:.1f}, over the "
                f"headroom from {row['left']:.1f}")
            assert row["angleRight"] <= row["barLeft"] + 0.5, (
                f"J{i + 1} angle ends at {row['angleRight']:.1f}, over the "
                f"bar from {row['barLeft']:.1f}")
    finally:
        page.close()
