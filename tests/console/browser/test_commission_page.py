"""Commission the sensor, walked through in a real browser.

The Force page had every part of a force sensor's setup as a card of its
own, with nothing to say which comes first or whether it was done. This
walks the five steps as a person does, on a simulator whose tool a weight
can be hung on (weight_sim.py):

- the card opens on the first step and counts five to do;
- the mounting and the frame are written on the Sensor frame card, and the
  steps follow;
- the payload and the zero are done on the card itself, each behind a
  dialog, and the zero shows on the plot;
- 2 kg hung on the tool pass as 2 kg, and fail as 3 kg;
- a new payload afterwards makes the zero and the check read "do again";
- the plot's file holds the readings, with the weight in them and the zero
  as an event.

Without control the commanding buttons are off, as everywhere.
Needs Playwright with Chromium, like test_boot.py.
"""
from __future__ import annotations

import os
import pathlib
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
G = 9.80665

STATES = """() => Object.fromEntries(
  [...document.querySelectorAll('#cm-steps .cm-step')].map((li) =>
    [li.dataset.step, li.querySelector('[data-state]').textContent]))"""
OPEN = ("() => { const li = document.querySelector('#cm-steps .cm-step.open');"
        " return li && li.dataset.step; }")

@pytest.fixture(scope="module")
def cell(tmp_path_factory, start_gateway):
    folder = tmp_path_factory.mktemp("weight")
    weight = folder / "weight.txt"
    weight.write_text("0")
    command = [sys.executable, str(HERE / "weight_sim.py"), str(weight)]
    with start_gateway(command, folder) as url:
        yield url, weight


@pytest.fixture(scope="module")
def page(cell):
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch(
                executable_path=os.environ.get("FWS_CHROMIUM") or None)
        except pw.Error as e:
            if REQUIRED:
                raise
            pytest.skip(f"no Chromium to launch: {e}")
        pg = b.new_page(viewport={"width": 1280, "height": 900},
                        accept_downloads=True)
        pg.goto(f"{cell[0]}/console/#force")
        pg.wait_for_selector("#cm-steps .cm-step")
        yield pg
        b.close()


def confirm(pg):
    pg.wait_for_selector("dialog.dlg[open]")
    pg.click("#dlg-ok")


def wait_state(pg, step, word):
    pg.wait_for_function(
        """([step, word]) => { const li = document.querySelector(
          `#cm-steps .cm-step[data-step="${step}"]`);
          return li && li.querySelector('[data-state]').textContent === word; }""",
        arg=[step, word])


def hang(pg, weight, kg, want):
    """Hang `kg` on the simulated tool and wait until the page has a still
    second of the new reading."""
    weight.write_text(str(kg))
    # The page's own record, by the address the page imported it from.
    pg.evaluate("import('./js/forceplot.js')"
                ".then((m) => { window.forceLog = m.forceLog; })")
    pg.wait_for_function(
        "(want) => { const r = window.forceLog.mean(1.0, Date.now());"
        " return Boolean(r) && r.samples > 5 && r.spread_n < 0.01"
        " && Math.abs(r.force[2] - want) < 0.01; }",
        arg=want, timeout=15000)


def it_starts_at_the_first_step_and_needs_control(page):
    assert page.evaluate(OPEN) == "mount"
    assert set(page.evaluate(STATES).values()) == {"to do"}
    assert "5 of 5 steps left" in page.inner_text("#cm-head")
    assert page.is_disabled("#f-zero")
    page.evaluate("location.hash = 'operate'")
    page.click("#btn-lease")
    page.wait_for_function(
        "document.getElementById('lease-title').textContent === 'In control'")
    page.evaluate("location.hash = 'force'")
    page.wait_for_function("!document.getElementById('f-zero').disabled")


def the_mounting_and_the_frame_are_set_on_their_card(page):
    page.click('[data-go="mount"]')
    assert page.evaluate("document.querySelector('#f-frame details').open")
    page.fill("#ff-z", "35.5")
    page.click("#ff-write")
    confirm(page)
    # Writing a slot may make it the active tool; the page then offers to
    # put the old one back, and the steps follow once that is answered.
    page.wait_for_function(
        """() => document.querySelector('#cm-steps .cm-step[data-step="mount"]'
          + ' [data-state]').textContent === 'done'
          || (document.querySelector('dialog.dlg[open]')
              && /active tool/.test(
                document.getElementById('dlg-title').textContent))""")
    if page.query_selector("dialog.dlg[open]"):
        page.click("#dlg-cancel")
    wait_state(page, "mount", "done")
    assert "35.5" in page.inner_text('.cm-step[data-step="mount"] .check-proof')
    page.wait_for_function("document.querySelector('#cm-steps .cm-step.open')"
                           ".dataset.step === 'frame'")
    page.click('#ff-ref button[data-ref="tool"]')
    confirm(page)
    wait_state(page, "frame", "done")
    assert "tool frame" in page.inner_text('.cm-step[data-step="frame"]')


def the_payload_and_the_zero_are_done_on_the_card(page):
    page.wait_for_selector("#cm-pay")
    page.fill("#cm-mass", "1.25")
    page.fill("#cm-cz", "40")
    page.click("#cm-pay")
    confirm(page)
    wait_state(page, "payload", "done")
    assert "1.250 kg" in page.inner_text('.cm-step[data-step="payload"]')
    page.click("#cm-zero")
    confirm(page)
    wait_state(page, "zero", "done")
    assert page.evaluate(OPEN) == "verify"
    marks = page.evaluate("import('./js/forceplot.js').then("
                          "(m) => m.forceLog.marks.map((k) => k.label))")
    assert marks == ["payload set", "zeroed"]


def a_wrong_weight_does_not_pass_and_the_right_one_does(page, cell):
    _, weight = cell
    # The check cannot be asked for before the first reading is taken.
    assert page.is_disabled("#cm-check")
    hang(page, weight, 0, 0.0)
    page.fill("#cm-known", "3")
    page.click("#cm-before")
    page.wait_for_function("!document.getElementById('cm-check').disabled")
    hang(page, weight, 2, -2 * G)
    page.click("#cm-check")
    wait_state(page, "verify", "did not pass")
    assert "less than it should" in page.inner_text('.cm-step[data-step="verify"]')
    assert "5 of 5" not in page.inner_text("#cm-head")

    hang(page, weight, 0, 0.0)
    page.fill("#cm-known", "2")
    page.click("#cm-before")
    page.wait_for_function("!document.getElementById('cm-check').disabled")
    hang(page, weight, 2, -2 * G)
    page.click("#cm-check")
    wait_state(page, "verify", "done")
    assert "All five steps are done" in page.inner_text("#cm-head")
    assert "19.61 N" in page.inner_text('.cm-step[data-step="verify"] .check-proof')
    hang(page, weight, 0, 0.0)


def a_new_payload_makes_the_later_steps_old(page):
    page.click('[data-again="payload"]')
    # The form opens again with what the controller holds under it.
    page.wait_for_selector("#cm-pay")
    step = " ".join(
        page.inner_text('.cm-step[data-step="payload"]').split())
    assert "The controller holds 1.250 kg for the sensor" in step
    page.fill("#cm-mass", "1.4")
    page.click("#cm-pay")
    confirm(page)
    wait_state(page, "zero", "do again")
    states = page.evaluate(STATES)
    assert states == {"mount": "done", "frame": "done", "payload": "done",
                      "zero": "do again", "verify": "do again"}
    assert page.evaluate(OPEN) == "zero"


def the_plot_draws_and_its_file_holds_the_weight(page):
    box = page.evaluate(
        "(() => { const c = document.getElementById('fp-canvas');"
        " const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;"
        " let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i]) n++;"
        " return { w: c.width, h: c.height, drawn: n }; })()")
    assert box["w"] > 600 and box["h"] > 200 and box["drawn"] > 1000
    assert "Fz" in page.inner_text("#fp-read")
    page.click('#fp-series button[data-series="f"]')
    assert "|F|" in page.inner_text("#fp-read")
    with page.expect_download() as got:
        page.click("#fp-export")
    text = pathlib.Path(got.value.path()).read_text()
    lines = text.strip().splitlines()
    assert lines[0] == ("time_utc,seconds,fx_n,fy_n,fz_n,tx_nm,ty_nm,tz_nm,"
                        "force_n,confirmed,event")
    rows = [ln.split(",") for ln in lines[1:]]
    assert len(rows) > 50 and all(len(r) == 11 for r in rows)
    assert min(float(r[4]) for r in rows) == pytest.approx(-2 * G, abs=0.01)
    # Two things that happened between one reading and the next share
    # that reading's cell.
    events = [e for r in rows for e in r[10].split("; ") if e]
    assert "zeroed" in events and "weight checked" in events
    assert got.value.suggested_filename.startswith("force-")


def test_the_five_steps_walked_in_order(page, cell):
    """One test: each part starts where the one before it ended, and the
    suite's workers would otherwise each get a part of the walk."""
    it_starts_at_the_first_step_and_needs_control(page)
    the_mounting_and_the_frame_are_set_on_their_card(page)
    the_payload_and_the_zero_are_done_on_the_card(page)
    a_wrong_weight_does_not_pass_and_the_right_one_does(page, cell)
    a_new_payload_makes_the_later_steps_old(page)
    the_plot_draws_and_its_file_holds_the_weight(page)
