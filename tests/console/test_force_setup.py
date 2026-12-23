"""The Force page's guided setup and its plot, without a browser.

Two modules decide what the page says, and both are run here by node:

- forceplot.js keeps the force readings the page receives (ten minutes, at
  most twenty a second), averages the last second for the weight check, and
  writes them out as CSV with what happened beside the reading;
- commission.js turns the gateway's five steps into rows: which is open,
  what is on record for each, and whether a reading is still enough to use.

The page in a real browser is tests/console/browser/test_commission_page.py.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from fws_console import WEB

JS = WEB / "js"
PANELS = (JS / "panels.js").read_text()
MAIN = (JS / "main.js").read_text()


def run(tmp_path, body: str):
    """Run `body` in node with forceplot.js as `p` and commission.js as
    `c`; it must set `out`."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    for module in ("forceplot.js", "commission.js", "readings.js",
                   "withheld.js", "ui.js", "words.js"):
        shutil.copy(JS / module, tmp_path / module)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.js").write_text(
        "const p = await import('./forceplot.js');\n"
        "const c = await import('./commission.js');\n"
        f"let out;\n{body}\nconsole.log(JSON.stringify(out));\n")
    return json.loads(subprocess.run(
        [node, "run.js"], cwd=tmp_path, check=True,
        capture_output=True, text=True).stdout)


FT = [0.1, -0.2, -14.0, 0.01, 0.02, 0.0]


class TestTheRecord:
    def test_it_keeps_confirmed_and_unconfirmed_readings_and_says_which(
            self, tmp_path):
        out = run(tmp_path, f"""
          const log = new p.ForceLog();
          log.add({{ft: {FT}}}, 1000);
          log.add({{ft: null, ft_unconfirmed: {FT}}}, 2000);
          out = log.rows;""")
        assert [r["confirmed"] for r in out] == [True, False]
        assert out[0]["fz"] == -14.0 and out[0]["tx"] == 0.01
        assert out[0]["f"] == pytest.approx(14.0018, abs=1e-4)

    def test_a_frame_without_a_usable_reading_is_not_a_row(self, tmp_path):
        out = run(tmp_path, """
          const log = new p.ForceLog();
          out = [log.add({}, 1), log.add(null, 2),
                 log.add({ft: [1, 2, 3]}, 3),
                 log.add({ft: [1, 2, null, 0, 0, 0]}, 4),
                 log.add({ft: [1, 2, NaN, 0, 0, 0]}, 5), log.rows.length];""")
        assert out == [False, False, False, False, False, 0]

    def test_at_most_twenty_a_second_and_ten_minutes(self, tmp_path):
        out = run(tmp_path, f"""
          const log = new p.ForceLog();
          for (let t = 0; t < 1000; t += 8) log.add({{ft: {FT}}}, t);
          const dense = log.rows.length;
          log.mark('zeroed', 500);
          log.add({{ft: {FT}}}, 700 * 1000);
          out = {{dense, kept: log.rows.length, marks: log.marks.length,
                  keep: p.KEEP_S, gap: p.MIN_GAP_MS}};""")
        assert out["gap"] == 50 and out["keep"] == 600
        assert 18 <= out["dense"] <= 20
        assert out["kept"] == 1 and out["marks"] == 0

    def test_the_mean_of_the_last_second_and_its_spread(self, tmp_path):
        out = run(tmp_path, """
          const log = new p.ForceLog();
          log.add({ft: [9, 9, 9, 0, 0, 0]}, 1000);
          log.add({ft: [0, 0, -19.0, 0, 0, 0]}, 5000);
          log.add({ft: [0, 0, -20.0, 0, 0, 0]}, 5500);
          out = [log.mean(1.0, 5600), log.mean(1.0, 60000)];""")
        assert out[0] == {"force": [0, 0, -19.5], "samples": 2, "spread_n": 1}
        assert out[1] is None

    def test_the_file_has_every_axis_and_the_event_at_its_reading(
            self, tmp_path):
        out = run(tmp_path, f"""
          const log = new p.ForceLog();
          log.add({{ft: {FT}}}, Date.UTC(2026, 11, 23, 22, 0, 0));
          log.mark('zeroed', Date.UTC(2026, 11, 23, 22, 0, 0, 400));
          log.add({{ft_unconfirmed: [0, 0, -0.00004, 0, 0, 0]}},
                  Date.UTC(2026, 11, 23, 22, 0, 1));
          out = [log.csv(), new p.ForceLog().csv()];""")
        lines = out[0].splitlines()
        assert lines[0] == ("time_utc,seconds,fx_n,fy_n,fz_n,tx_nm,ty_nm,"
                            "tz_nm,force_n,confirmed,event")
        assert lines[1] == ("2026-12-23T22:00:00.000Z,0.000,0.1000,-0.2000,"
                            "-14.0000,0.0100,0.0200,0.0000,14.0018,yes,")
        assert lines[2].startswith("2026-12-23T22:00:01.000Z,1.000,")
        assert lines[2].endswith(",no,zeroed")
        assert out[1] == lines[0] + "\n"

    def test_text_in_the_file_is_never_a_formula_or_a_second_column(
            self, tmp_path):
        out = run(tmp_path, """out = ['zeroed', '=1+1', '-2', 'a,b', 'a "b"']
          .map(p.csvText);""")
        assert out == ["zeroed", "'=1+1", "'-2", '"a,b"', '"a ""b"""']

    def test_round_numbers_on_the_axis(self, tmp_path):
        out = run(tmp_path, """out = [p.ticks(-21.2, 1.7), p.ticks(0, 0),
          p.ticks(-0.03, 0.04)];""")
        assert out[0] == [-30, -20, -10, 0, 10]
        assert out[1][0] <= -0.5 and out[1][-1] >= 0.5
        assert out[2][0] <= -0.03 and out[2][-1] >= 0.04 and 0 in out[2]


def steps(**states):
    titles = {"mount": "Say where the sensor sits",
              "frame": "Choose the frame its numbers use",
              "payload": "Tell it what hangs below it",
              "zero": "Zero it with the tool free",
              "verify": "Check it with a known weight"}
    rows = [{"id": k, "title": titles[k], "state": states.get(k, "todo"),
             "detail": "no longer stands" if states.get(k) == "redo" else None}
            for k in titles]
    nxt = next((r["id"] for r in rows if r["state"] != "done"), None)
    return {"complete": nxt is None, "next": nxt, "steps": rows, "sensor": {
        "mount": {"slot": 10, "offset": [0, 0, 35.5, 0, 0, 12],
                  "mount_angle_deg": 12, "install": "robot end"},
        "reference_frame": "tool", "payload_kg": 1.25,
        "payload_cog_mm": [0, 0, 40],
        "zero": {"at": 1798063200, "joints": [0] * 6},
        "verify": {"verdict": "pass", "known_mass_kg": 2.0,
                   "measured_n": 19.61, "expected_n": 19.613}}}


class TestTheSteps:
    def shown(self, tmp_path, answer):
        return run(tmp_path, f"out = c.stepsShown({json.dumps(answer)});")

    def test_the_first_step_not_done_is_the_open_one(self, tmp_path):
        out = self.shown(tmp_path, steps(mount="done", frame="done"))
        assert out["open"] == "payload"
        assert [r["open"] for r in out["rows"]] == [
            False, False, True, False, False]
        assert out["head"] == ("3 of 5 steps left. "
                               "Next: tell it what hangs below it.")
        assert [r["word"] for r in out["rows"]] == [
            "done", "done", "to do", "to do", "to do"]

    def test_what_is_on_record_stands_beside_a_step_that_was_done(
            self, tmp_path):
        done = dict.fromkeys(("mount", "frame", "payload", "zero", "verify"),
                             "done")
        out = self.shown(tmp_path, steps(**done))
        proof = {r["id"]: r["proof"] for r in out["rows"]}
        assert proof["mount"] == "slot 10, 0.0, 0.0, 35.5 mm, turned 12.0°"
        assert proof["frame"] == "tool frame"
        assert proof["payload"] == "1.250 kg, centre 0.0, 0.0, 40.0 mm"
        assert proof["zero"].startswith("zeroed ")
        assert proof["verify"] == "2.000 kg read as 19.61 N of 19.61 N"
        assert out["open"] is None
        assert out["head"].startswith("All five steps are done.")

    def test_a_step_to_do_shows_nothing_of_an_older_record(self, tmp_path):
        out = self.shown(tmp_path, steps())
        assert {r["proof"] for r in out["rows"]} == {""}

    def test_an_old_step_and_a_failed_check_are_named_as_such(self, tmp_path):
        out = self.shown(tmp_path, steps(
            mount="done", frame="done", payload="done", zero="redo",
            verify="failed"))
        zero, verify = out["rows"][3], out["rows"][4]
        assert (zero["word"], zero["cls"]) == ("do again", "warn")
        assert zero["detail"] == "no longer stands" and zero["open"] is True
        assert (verify["word"], verify["cls"]) == ("did not pass", "bad")
        assert out["head"].startswith("2 of 5 steps left.")

    def test_an_answer_with_no_steps_shows_no_steps(self, tmp_path):
        out = run(tmp_path, "out = [c.stepsShown(null), c.stepsShown({})];")
        assert out == [{"head": "", "rows": [], "open": None}] * 2

    def test_a_reading_is_used_only_when_the_tool_hangs_still(self, tmp_path):
        out = run(tmp_path, """out = [
          c.readingUsable(null),
          c.readingUsable({force: [0, 0, 0], samples: 2, spread_n: 0}),
          c.readingUsable({force: [0, 0, 0], samples: 20, spread_n: 0.7}),
          c.readingUsable({force: [0, 0, 0], samples: 20, spread_n: 0.4}),
          c.STILL_N, c.AVERAGE_S];""")
        assert out[0]["ok"] is False and out[1]["ok"] is False
        assert out[2]["ok"] is False and "0.70 N" in out[2]["why"]
        assert out[3] == {"ok": True, "why": ""}
        assert out[4:] == [0.5, 1.0]


class TestThePage:
    def test_the_record_fills_whichever_page_is_in_front(self):
        """The plot's history starts when the console is opened, not when
        the Force page is: the module listens by itself, and the shell
        loads it with the panels."""
        plot = (JS / "forceplot.js").read_text()
        assert "document.addEventListener('fws-frame'" in plot
        assert "from './forceplot.js'" in PANELS
        assert "from './panels.js'" in MAIN

    def test_the_writes_go_through_the_routes_that_were_there(self):
        text = (JS / "commission.js").read_text()
        for route in ("/api/v1/force/payload", "/api/v1/force/zero",
                      "/api/v1/force/commissioning/verify",
                      "/api/v1/force/commissioning"):
            assert f"'{route}'" in text, route
        # The sensor frame and the reference frame keep their one place.
        assert "/frames/tool" not in text and "/force/reference" not in text
        assert PANELS.count("/api/v1/force/reference'") == 1

    def test_the_search_finds_the_setup_and_the_plot(self):
        assert "commission" in MAIN and "plot" in MAIN
