"""What a second walk through the console found, on 23 Dec 2026, each as the
page now shows it. On the simulator.

- Search finds a control by what it does: "payload" opens Setup, ahead of
  the seven routes with that word in them.
- Diagnose, Overview: the mark says how much a row asks. An action is solid
  amber, a look is hollow, a thing to know is a grey dot.
- On a tablet (a finger, wider than a phone) buttons are tall enough to
  press, and the joint callouts start hidden, where they covered the wrist.
- Force strategies and the robot state on Config are set out for a reader,
  with the gateway's own answer one tap away.
- Every field on Teach, I/O and Config has a name.
- A rejected upload says what became of the file.
- Arm power that is not known reads "unknown", not "?".

Skipped where Playwright or Chromium is missing, as the other files here
are.
"""
from __future__ import annotations

import os
import sys

import pytest

REQUIRED = bool(os.environ.get("FWS_BROWSER_REQUIRED"))

try:
    import playwright.sync_api as pw
except ImportError:
    if REQUIRED:
        raise
    pytest.skip("Playwright is not installed", allow_module_level=True)

SIMULATOR = [sys.executable, "-m", "fws_console.cli", "--simulator"]
TABLET = {"viewport": {"width": 1024, "height": 768}, "has_touch": True}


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
        yield url, browser
        browser.close()


def _open(browser, url, page="operate", **ctx):
    ctx.setdefault("viewport", {"width": 1440, "height": 900})
    pg = browser.new_context(**ctx).new_page()
    pg.script_errors = []
    pg.on("pageerror", lambda e: pg.script_errors.append(str(e)))
    pg.goto(f"{url}/console/#{page}")
    pg.wait_for_function(
        "document.getElementById('sc-stream-text').textContent === 'live'",
        timeout=15000)
    pg.wait_for_timeout(800)
    return pg


def test_search_finds_a_control_by_what_it_does(site):
    url, browser = site
    pg = _open(browser, url)
    pg.click("#btn-palette")
    pg.fill("#pal-input", "payload")
    pg.wait_for_selector(".pal-item")
    first = pg.inner_text(".pal-item >> nth=0")
    assert "Payload: what the arm carries" in first
    assert "Setup" in first
    pg.keyboard.press("Enter")
    pg.wait_for_function("location.hash === '#setup'", timeout=5000)
    # A word the label does not have, but people say.
    pg.click("#btn-palette")
    pg.fill("#pal-input", "weight")
    assert "Payload" in pg.inner_text(".pal-item >> nth=0")
    pg.fill("#pal-input", "temperature")
    assert "Drives" in pg.inner_text(".pal-item >> nth=0")
    assert pg.script_errors == []
    pg.context.close()


def test_the_overview_mark_says_how_much_a_row_asks(site):
    url, browser = site
    pg = _open(browser, url, "overview")
    pg.wait_for_selector("#ov-list .check-row.ov-now", timeout=15000)
    got = pg.evaluate("""() => {
      const mark = (level) => {
        const m = document.querySelector(
          `#ov-list .check-row.ov-${level} .check-mark`);
        if (!m) return null;
        const s = getComputedStyle(m);
        return {fill: s.backgroundColor, border: s.borderTopWidth};
      };
      return {now: mark('now'), once: mark('once'), info: mark('info'),
              text: document.querySelector('#ov-list p').innerText};
    }""")
    assert got["now"] and got["once"] and got["info"]
    clear = "rgba(0, 0, 0, 0)"
    assert got["now"]["fill"] != clear
    assert got["once"]["fill"] == clear and got["once"]["border"] != "0px"
    assert got["info"]["fill"] not in (clear, got["now"]["fill"])
    assert "reading(s)" not in got["text"]
    assert "an action" in got["text"]
    pg.context.close()


def test_a_tablet_gets_buttons_a_finger_can_press(site):
    url, browser = site
    pg = _open(browser, url, "programs", **TABLET)
    pg.wait_for_selector("#prog-src")
    low = pg.evaluate("""() => [...document.querySelectorAll(
        'section:not([hidden]) .btn, section:not([hidden]) .seg button')]
      .filter((b) => b.getBoundingClientRect().height > 0
                  && b.getBoundingClientRect().height < 36)
      .map((b) => b.id || b.innerText.trim())""")
    assert low == []
    pg.context.close()
    # With a mouse the same width keeps its compact buttons.
    pg = _open(browser, url, "programs",
               viewport={"width": 1024, "height": 768})
    pg.wait_for_selector("#prog-src")
    assert pg.evaluate("""() => document.querySelector(
        '#prog-src button').getBoundingClientRect().height""") < 36
    pg.context.close()


def test_the_callouts_start_hidden_on_a_tablet(site):
    url, browser = site
    pg = _open(browser, url, **TABLET)
    assert pg.get_attribute("#btn-callouts", "aria-pressed") == "false"
    pg.context.close()
    pg = _open(browser, url, viewport={"width": 1280, "height": 720})
    assert pg.get_attribute("#btn-callouts", "aria-pressed") == "true"
    pg.context.close()


def test_force_strategies_are_set_out_for_a_reader(site):
    url, browser = site
    pg = _open(browser, url, "force")
    pg.wait_for_selector("#f-strat table", timeout=15000)
    assert pg.locator("#f-strat > pre").count() == 0
    text = pg.inner_text("#f-strat table")
    assert "Constant force" in text and "FT_Control" in text
    # The one that bites: the argument order differs between Lua and the SDK.
    assert "FT_SpiralSearch" in pg.inner_text("#f-strat .banner")
    assert pg.locator("#f-strat details pre.jsonview").count() == 1
    assert not pg.evaluate("document.querySelector('#f-strat details').open")
    pg.context.close()


def test_the_robot_state_on_config_is_rows_not_json(site):
    url, browser = site
    pg = _open(browser, url, "config")
    pg.wait_for_selector("#cf-state dl.kv-read", timeout=15000)
    pg.wait_for_selector("#cf-vel dl.kv-read", timeout=15000)
    assert pg.locator("#cf-state > pre").count() == 0
    rows = pg.inner_text("#cf-state dl.kv-read")
    assert "joints deg" in rows and "null" not in rows and "{" not in rows
    assert pg.locator("#cf-state details pre.jsonview").count() == 1
    pg.context.close()


@pytest.mark.parametrize("page", ["teach", "io", "config", "commands", "setup"])
def test_every_field_has_a_name(site, page):
    url, browser = site
    pg = _open(browser, url, page)
    pg.wait_for_timeout(1500)       # the page draws, then the names are given
    nameless = pg.evaluate("""() => [...document.querySelectorAll(
        'section:not([hidden]) input, section:not([hidden]) select, '
        + 'section:not([hidden]) textarea')]
      .filter((e) => e.type !== 'hidden' && e.getBoundingClientRect().width > 0)
      .filter((e) => !((e.labels && e.labels.length)
        || e.getAttribute('aria-label') || e.getAttribute('aria-labelledby')
        || e.title || e.placeholder))
      .map((e) => e.id || e.name || e.outerHTML.slice(0, 80))""")
    assert nameless == []
    pg.context.close()


def test_a_field_takes_the_label_written_beside_it(site):
    url, browser = site
    pg = _open(browser, url, "teach")
    pg.wait_for_function(
        "document.getElementById('tp-speed')?.labels.length === 1",
        timeout=5000)
    assert pg.evaluate(
        "document.getElementById('tp-speed').labels[0].textContent") == "speed %"
    pg.context.close()


def test_a_rejected_upload_says_what_became_of_the_file(site):
    url, browser = site
    pg = _open(browser, url)
    said = pg.evaluate("""async () => {
      const { ApiError } = await import('/console/js/api.js');
      return [
        new ApiError(422, {detail: {message: 'the compiler rejected a.lua',
          file_state: 'the bytes are on the controller, not compiled'}},
          '/api/v1/programs/a.lua').message,
        new ApiError(409, {detail: {message: 'plain'}}, '/x').message,
      ];
    }""")
    assert said[0] == ("the compiler rejected a.lua. What happened to the "
                       "file: the bytes are on the controller, not compiled.")
    assert said[1] == "plain"
    pg.context.close()


def test_power_not_known_reads_unknown(site):
    url, browser = site
    pg = _open(browser, url)
    # Before anyone has switched it from this page, the gateway cannot say.
    shown = pg.inner_text("#sc-enable-text")
    assert shown in ("unknown", "on", "off")
    assert "?" not in shown
    assert "'unknown' : enabledState ? 'on' : 'off'" in pg.evaluate(
        "fetch('/console/js/main.js').then((r) => r.text())")
    pg.context.close()


def test_a_toggle_takes_the_name_but_its_label_stays_inert(site):
    """A label tied to a checkbox is a second place to press it. On a
    pendant that is a way to switch something by accident."""
    url, browser = site
    pg = _open(browser, url)
    got = pg.evaluate("""async () => {
      const { nameFields } = await import('/console/js/ui.js');
      const box = document.createElement('div');
      box.innerHTML = '<label>spray on</label><input type="checkbox" id="t-chk">'
        + '<label>mode a</label><input type="radio" id="t-rad">'
        + '<label>speed %</label><input type="number" id="t-num">';
      document.body.append(box);
      nameFields(box);
      const f = (id) => document.getElementById(id);
      const out = {
        chk: [f('t-chk').getAttribute('aria-label'), f('t-chk').labels.length],
        rad: [f('t-rad').getAttribute('aria-label'), f('t-rad').labels.length],
        num: [f('t-num').labels.length, f('t-num').labels[0]?.textContent],
      };
      box.querySelector('label').click();
      out.checkedByLabel = f('t-chk').checked;
      box.remove();
      return out;
    }""")
    assert got["chk"] == ["spray on", 0]
    assert got["rad"] == ["mode a", 0]
    assert got["num"] == [1, "speed %"]
    assert got["checkedByLabel"] is False
    pg.context.close()
