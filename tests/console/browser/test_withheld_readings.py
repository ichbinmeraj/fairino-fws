"""Readings the gateway withholds because they are not numbers.

An FR20 sent NaN in all six numbers of its force block at a fault (robot
software 3.8.1.1, 16 Dec 2026). From fairino-fws 0.1.0a17 the gateway hands
on such a reading as null under every name, names it in `not_finite`, and
refuses motion while the joint positions are the ones withheld.

The console is driven against the gateway's simulator, whose status frames
carry NaN or infinity when the plan file says so (poisoned_sim.py). What is
checked is what the operator sees: which reading is missing and why, that
nothing on screen still shows the last good number as if it were live, that
a refused jog says why in the gateway's words, and that the force and torque
reads say what the gateway said rather than a generic failure.

Needs Playwright with Chromium, like test_boot.py.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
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

try:
    import fws.finite  # noqa: F401  (fairino-fws 0.1.0a17: readings withheld)
except ImportError:
    pytest.skip("this gateway does not withhold readings that are not "
                "numbers (fairino-fws 0.1.0a17 does)", allow_module_level=True)

HERE = pathlib.Path(__file__).parent
#: The gateway's own words for a jog refused while the joints are withheld.
JOINTS_REFUSAL = "not finite numbers"
FORCE_503 = "the force reading in the last status frame is not a finite number"
TORQUE_503 = "not a finite number"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def plan(tmp_path_factory):
    path = tmp_path_factory.mktemp("plan") / "plan.json"
    path.write_text("{}", encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def gateway(tmp_path_factory, plan):
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, str(HERE / "poisoned_sim.py"), str(plan),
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
        pg.on("pageerror", lambda e: pg.script_errors.append(str(e)))
        pg.goto(f"{gateway}/console/")
        pg.wait_for_function(
            "document.getElementById('sc-stream-text').textContent === 'live'",
            timeout=15000)
        # The joint rows are drawn from the first frame with joints.
        pg.wait_for_function(
            "document.getElementById('jt-a-0')"
            " && document.getElementById('jt-a-0').textContent !== '—'",
            timeout=15000)
        yield pg
        browser.close()


@pytest.fixture
def withhold(page, plan):
    """Send frames whose named readings are not numbers; good frames again
    when the test ends, and wait until the console has seen them."""
    def send(**readings: str) -> None:
        plan.write_text(json.dumps(readings), encoding="utf-8")

    yield send
    send()
    page.wait_for_function(
        "!document.getElementById('reading-banner').classList.contains('show')"
        " || document.getElementById('reading-banner').dataset.state === 'back'",
        timeout=10000)
    page.click("#section-operate")


def text(page, sel: str) -> str:
    return page.locator(sel).inner_text()


def banner_shows(page, words: str, timeout: int = 10000) -> None:
    page.wait_for_function(
        """(w) => {
             const b = document.getElementById('reading-banner');
             return b.classList.contains('show')
               && b.dataset.state === 'withheld'
               && b.textContent.toLowerCase().includes(w.toLowerCase());
           }""", arg=words, timeout=timeout)


def toast_says(page, words: str, timeout: int = 10000) -> None:
    page.wait_for_function(
        "(w) => [...document.querySelectorAll('.toast')]"
        ".some((t) => t.textContent.includes(w))", arg=words, timeout=timeout)


def test_good_frames_show_no_banner(page):
    page.click("#section-operate")
    page.wait_for_timeout(500)
    assert page.locator("#reading-banner").count() == 1
    assert not page.locator("#reading-banner").is_visible()
    assert page.script_errors == []


def test_a_force_that_is_not_a_number_is_named_and_does_not_hold_motion(
        page, withhold):
    page.click("#section-operate")
    withhold(ft="nan")
    banner_shows(page, "force")
    b = text(page, "#reading-banner")
    assert "not numbers" in b
    # Motion is refused for the joint positions only; saying otherwise for
    # a force would be wrong.
    assert "refused" not in b
    assert re.search(r"\d+ frames? withheld so far", b), b
    assert "warn" in page.locator("#reading-banner").get_attribute("class")
    page.wait_for_function(
        "document.getElementById('ft-none').textContent.includes('not numbers')",
        timeout=5000)
    assert page.locator("#ft-none").is_visible()
    assert page.locator("#deck-ft .deck-row").count() == 0
    assert page.script_errors == []


def test_joint_positions_that_are_not_numbers(page, withhold):
    page.click("#section-operate")
    withhold(joints="nan")
    banner_shows(page, "joint positions")
    b = text(page, "#reading-banner")
    assert "refused" in b and "Stop" in b
    assert re.search(r"\d+ frames? withheld so far", b), b
    # Red, not amber: the arm's position is unknown.
    cls = page.locator("#reading-banner").get_attribute("class").split()
    assert "danger" in cls and "warn" not in cls
    # Nothing still shows the last good joint angle as if it were live.
    page.wait_for_function(
        "document.getElementById('jt-a-0').textContent === '—'", timeout=5000)
    for i in range(6):
        assert text(page, f"#jt-a-{i}") == "—"
        assert text(page, f"#jog-val-{i + 1}") == "—"
    # The arm on the stage is the last good pose: it is covered, and says so.
    scrim = page.locator("#stage-scrim")
    assert scrim.is_visible()
    assert "POSITION UNKNOWN" in scrim.inner_text()
    # The TCP was good in those frames and is still shown.
    assert "X" in text(page, "#ro-tcp-pos")
    assert page.script_errors == []
    # A render error would put "render error" in place of "live".
    page.wait_for_timeout(500)
    assert text(page, "#sc-stream-text") == "live"



def test_a_refused_jog_says_why_in_the_gateways_words(page, withhold):
    page.click("#section-operate")
    withhold(joints="nan")
    banner_shows(page, "joint positions")
    if "Release" not in text(page, "#btn-lease"):
        page.click("#btn-lease")
        page.wait_for_function(
            "document.getElementById('btn-lease').textContent.includes('Release')",
            timeout=10000)
    page.click("#jogpad button[aria-label='J1 plus']")
    page.wait_for_function(
        "(w) => document.getElementById('jog-note').textContent.includes(w)",
        arg=JOINTS_REFUSAL, timeout=10000)
    assert page.script_errors == []


def test_a_stop_while_the_joints_are_withheld_says_why_it_is_unconfirmed(
        page, withhold):
    page.click("#section-operate")
    withhold(joints="nan")
    banner_shows(page, "joint positions")
    page.click("#btn-stop")
    page.wait_for_function(
        "[...document.querySelectorAll('.toast')]"
        ".some((t) => t.textContent.includes('withheld'))", timeout=10000)
    assert page.script_errors == []


def test_a_tcp_that_is_not_a_number(page, withhold):
    page.click("#section-operate")
    withhold(tcp="inf")
    banner_shows(page, "TCP")
    page.wait_for_function(
        "document.getElementById('ro-tcp-pos').textContent.includes('—')",
        timeout=5000)
    assert not any(ch.isdigit() for ch in text(page, "#ro-tcp-pos"))
    for i in range(6):
        assert text(page, f"#lin-val-{i}") == "—"
    page.wait_for_function(
        "document.getElementById('model-badge').textContent"
        " === 'no comparison: TCP withheld'", timeout=5000)
    assert page.script_errors == []
    page.wait_for_timeout(500)
    assert text(page, "#sc-stream-text") == "live"



def test_the_banner_goes_when_the_readings_are_back(page, withhold):
    page.click("#section-operate")
    withhold(joints="nan", ft="nan")
    banner_shows(page, "joint positions")
    withhold()
    page.wait_for_function(
        "document.getElementById('jt-a-0').textContent !== '—'", timeout=5000)
    page.wait_for_function(
        "document.getElementById('stage-scrim').hidden", timeout=5000)
    # Briefly says they are back, with how many frames were withheld, then
    # goes: a withheld reading can last a single frame.
    page.wait_for_function(
        "!document.getElementById('reading-banner').classList.contains('show')",
        timeout=15000)
    assert page.script_errors == []


def test_the_force_tab_shows_the_gateways_reason(page, withhold):
    withhold(ft="nan")
    banner_shows(page, "force")
    page.click("#section-diagnose")
    page.click("#tab-force")
    page.wait_for_function(
        "(w) => document.getElementById('f-now')"
        " && document.getElementById('f-now').textContent.includes(w)",
        arg=FORCE_503, timeout=10000)
    assert page.script_errors == []


def test_the_config_tab_shows_why_there_is_no_joint_torque(page, withhold):
    withhold(joint_torque="nan")
    banner_shows(page, "joint torque")
    page.click("#section-setup")
    page.click("#tab-config")
    page.wait_for_function(
        "(w) => document.getElementById('cf-torque')"
        " && document.getElementById('cf-torque').textContent.includes(w)",
        arg=TORQUE_503, timeout=10000)
    assert page.script_errors == []


def test_the_joint_torque_card_says_withheld(page, withhold):
    page.click("#section-operate")
    withhold(joint_torque="nan")
    banner_shows(page, "joint torque")
    page.wait_for_function(
        "document.getElementById('torque-none').textContent.startsWith('Withheld')",
        timeout=5000)
    assert page.locator("#torque-none").is_visible()
    assert not page.locator("#sparks").is_visible()


def test_zones_take_no_withheld_tcp(page, withhold):
    """'Centre at TCP' must not use the last good TCP while it is withheld."""
    page.click("#section-operate")
    page.click("#btn-zones")
    page.click("#zones-drawer [data-act=add][data-preset=box]")
    centre = "#zones-drawer [data-k=center]"
    page.wait_for_selector(centre)
    before = page.locator(centre).first.input_value()
    withhold(tcp="nan")
    banner_shows(page, "TCP")
    page.click("#zones-drawer [data-act=tcp-center]")
    toast_says(page, "withheld")
    assert page.locator(centre).first.input_value() == before
    page.click("#zones-drawer [data-act=cancel]")
    page.click("#zones-drawer [data-act=close]")


def test_the_workbench_shows_no_last_good_numbers(page, withhold):
    page.click("#section-developer")
    page.click("#tab-develop")
    page.wait_for_function(
        "document.getElementById('wb-j0')"
        " && document.getElementById('wb-j0').textContent.endsWith('°')"
        " && document.getElementById('wb-tcp').textContent !== '—'",
        timeout=10000)
    withhold(joints="nan", tcp="nan", ft="nan")
    banner_shows(page, "joint positions")
    page.wait_for_function(
        "document.getElementById('wb-j5').textContent === '—'"
        " && document.getElementById('wb-tcp').textContent === '—'"
        " && document.getElementById('wb-f').textContent === '—'",
        timeout=5000)
    for i in range(6):
        assert text(page, f"#wb-j{i}") == "—"


def test_teach_offers_no_withheld_pose(page, withhold):
    page.click("#section-teach")
    page.wait_for_function(
        "document.getElementById('tp-live').textContent.startsWith('J ')",
        timeout=10000)
    withhold(tcp="nan")
    banner_shows(page, "TCP")
    page.wait_for_function(
        "document.getElementById('tp-live').textContent"
        ".startsWith('position withheld (TCP)')", timeout=5000)
    inputs = page.locator("#wf-vec [data-vec]")
    before = [i.input_value() for i in inputs.all()]
    page.click("#wf-fill")
    toast_says(page, "The pose is withheld")
    assert [i.input_value() for i in inputs.all()] == before


def test_teach_blames_nan_only_for_the_pose(page):
    """Joints missing because this robot software's frame is not trusted
    for them, while the force is withheld: not a NaN position."""
    page.click("#section-teach")
    page.wait_for_function(
        "document.getElementById('tp-live').textContent.startsWith('J ')",
        timeout=10000)
    said = page.evaluate("""() => {
        const el = document.getElementById('tp-live');
        el.textContent = 'before';
        document.dispatchEvent(new CustomEvent('fws-frame', { detail: {
          joints: null, tcp: [1, 2, 3, 0, 0, 0], not_finite: ['ft'] } }));
        return el.textContent;
      }""")
    assert "withheld" not in said
    page.click("#section-operate")
