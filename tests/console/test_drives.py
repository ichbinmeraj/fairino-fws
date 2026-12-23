"""The Drives page: what each joint's drive is doing, and what is known of it.

Over CNDE the gateway asks the controller for joint speed, motor current and
drive temperature besides the positions, and every frame carries them under
`dynamics` (docs/cnde.md). No page of the console showed them. This file
holds the page to three things:

- it shows the numbers the frame carries, per joint, with joint torque beside
  them under the label it has on the Operate page;
- a column with nothing to show says why, in words: the robot software does
  not send it, the robot sent values that are not numbers, or this gateway
  reads the status frame on port 8083, where it does not read them;
- a number never reads "-0.00".

The words and the decisions are in drives.js and readings.js, run here by
node. The page in a real browser is tests/console/browser/test_drives_page.py.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from fws_console import WEB

JS = WEB / "js"
MAIN = (JS / "main.js").read_text()
HTML = (WEB / "index.html").read_text()
PANELS = (JS / "panels.js").read_text()

SPEED = [0.0, 12.5, -3.25, 0.0, 40.0, -0.004]
CURRENT = [0.036, 2.765, 0.756, 0.071, 0.005, -0.007]
TEMP = [41.2, 55.0, 48.5, 44.0, 43.1, 42.9]
TORQUE = [0.4, -82.5, 31.2, 4.1, -0.3, 0.05]

CNDE = {
    "layout": "cnde", "frame_len": None, "frames": 40, "source": "cnde",
    "age_s": 0.02, "not_finite": [], "refused_fields": [],
    "fields": ["actual_joint_pos", "actual_joint_torque", "actual_joint_vel",
               "actual_joint_current", "actual_joint_temp"],
    "dynamics": {"joint_vel": SPEED, "joint_current": CURRENT,
                 "joint_temp": TEMP},
    "joint_torque": None, "joint_torque_unconfirmed": TORQUE,
    "trust": {"joint_torque": "documented"},
}
F8083 = {
    "layout": "v3.8.5 measured", "frame_len": 433, "frames": 40,
    "source": "8083", "age_s": 0.02, "not_finite": [],
    "joint_torque": TORQUE, "joint_torque_unconfirmed": None,
    "trust": {"joint_torque": "checked"},
}


def run(tmp_path, body: str):
    """Run `body` in node with drives.js imported as `m`; it must set `out`."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    for module in ("drives.js", "readings.js", "withheld.js", "stream.js"):
        shutil.copy(JS / module, tmp_path / module)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.js").write_text(
        "const m = await import('./drives.js');\n"
        "const r = await import('./readings.js');\n"
        f"let out;\n{body}\nconsole.log(JSON.stringify(out));\n")
    return json.loads(subprocess.run(
        [node, "run.js"], cwd=tmp_path, check=True,
        capture_output=True, text=True).stdout)


def shown(tmp_path, frame):
    return run(tmp_path, f"out = m.drivesShown({json.dumps(frame)});")


def column(out, key):
    col, = [c for c in out["columns"] if c["key"] == key]
    return col


class TestWhatTheTableShows:
    def test_the_four_columns_in_reading_order(self, tmp_path):
        out = shown(tmp_path, CNDE)
        assert [c["key"] for c in out["columns"]] == [
            "joint_vel", "joint_current", "joint_temp", "joint_torque"]
        assert [(c["label"], c["unit"]) for c in out["columns"]] == [
            ("Speed", "°/s"), ("Current", "A"), ("Temperature", "°C"),
            ("Torque", "N·m")]
        # A temperature to a tenth of a degree; the others to a hundredth.
        assert [c["digits"] for c in out["columns"]] == [2, 2, 1, 2]

    def test_each_column_carries_what_the_frame_carries(self, tmp_path):
        out = shown(tmp_path, CNDE)
        assert out["waiting"] is False
        assert column(out, "joint_vel")["values"] == SPEED
        assert column(out, "joint_current")["values"] == CURRENT
        assert column(out, "joint_temp")["values"] == TEMP
        assert out["notes"] == []

    def test_an_unconfirmed_torque_is_shown_and_marked(self, tmp_path):
        torque = column(shown(tmp_path, CNDE), "joint_torque")
        assert torque["values"] == TORQUE
        assert torque["unconfirmed"] is True

    def test_a_confirmed_torque_is_shown_without_the_mark(self, tmp_path):
        torque = column(shown(tmp_path, {
            **CNDE, "joint_torque": TORQUE, "joint_torque_unconfirmed": None,
            "trust": {"joint_torque": "confirmed"}}), "joint_torque")
        assert torque["values"] == TORQUE
        assert torque["unconfirmed"] is False

    def test_only_torque_can_be_marked_unconfirmed(self, tmp_path):
        out = shown(tmp_path, CNDE)
        assert [c["key"] for c in out["columns"] if c["unconfirmed"]] == [
            "joint_torque"]

    def test_every_column_says_where_its_unit_comes_from(self, tmp_path):
        out = shown(tmp_path, CNDE)
        about = {c["key"]: c["about"] for c in out["columns"]}
        assert "deg/s" in about["joint_vel"]
        assert "vendor" in about["joint_vel"]
        assert "vendor" in about["joint_current"]
        # The vendor's SDK names no unit for the temperature. The page
        # says so, and what the reading on a real arm looked like.
        assert "names no unit" in about["joint_temp"]
        assert "3.9.8" in about["joint_temp"]


class TestAColumnWithNothingSaysWhy:
    def test_the_robot_software_does_not_send_it(self, tmp_path):
        out = shown(tmp_path, {
            **CNDE,
            "fields": [n for n in CNDE["fields"] if n != "actual_joint_temp"],
            "refused_fields": ["actual_joint_temp"],
            "dynamics": {**CNDE["dynamics"], "joint_temp": None}})
        assert column(out, "joint_temp")["values"] is None
        assert column(out, "joint_vel")["values"] == SPEED
        assert out["notes"] == [
            "Temperature: this robot software does not send it "
            "(the controller refused the name actual_joint_temp)."]

    def test_the_robot_sent_values_that_are_not_numbers(self, tmp_path):
        out = shown(tmp_path, {
            **CNDE, "not_finite": ["dynamics.joint_current"],
            "dynamics": {**CNDE["dynamics"], "joint_current": None}})
        assert column(out, "joint_current")["values"] is None
        assert out["notes"] == [
            "Current: withheld, because the robot sent values that are not "
            "numbers (NaN or infinity). Shown again with the next good frame."]

    def test_columns_with_one_reason_share_one_sentence(self, tmp_path):
        out = shown(tmp_path, F8083)
        assert out["waiting"] is False
        for key in ("joint_vel", "joint_current", "joint_temp"):
            assert column(out, key)["values"] is None
        assert column(out, "joint_torque")["values"] == TORQUE
        assert column(out, "joint_torque")["unconfirmed"] is False
        note, = out["notes"]
        assert note.startswith("Speed, current and temperature: ")
        assert "CNDE" in note and "3.9.5" in note and "8083" in note

    def test_two_columns_join_with_and(self, tmp_path):
        out = shown(tmp_path, {
            **CNDE,
            "refused_fields": ["actual_joint_temp", "actual_joint_current"],
            "dynamics": {**CNDE["dynamics"], "joint_temp": None,
                         "joint_current": None}})
        note, = out["notes"]
        assert note.startswith("Current and temperature: this robot software "
                               "does not send them ")
        assert "actual_joint_current" in note and "actual_joint_temp" in note

    def test_a_value_that_is_simply_missing_is_not_explained_away(
            self, tmp_path):
        """Asked for, accepted, finite, and still not there: the page has
        no reason to give, so it gives none it would have to invent."""
        out = shown(tmp_path, {
            **CNDE, "dynamics": {**CNDE["dynamics"], "joint_vel": None}})
        assert out["notes"] == ["Speed: not in the robot's status data."]

    def test_torque_gives_its_own_reason(self, tmp_path):
        out = shown(tmp_path, {
            **CNDE, "joint_torque": None, "joint_torque_unconfirmed": None,
            "trust": {"joint_torque": "contradicted"}})
        assert column(out, "joint_torque")["values"] is None
        # The sentence of the Operate page's card, which names joint torque.
        note, = out["notes"]
        assert note.startswith("Not shown: on this robot software the joint "
                               "torque in the status data does not match")

    def test_nothing_read_from_the_robot_yet(self, tmp_path):
        for frame in ({}, {"frames": 0, "layout": None, "frame_len": None}):
            out = shown(tmp_path, frame)
            assert out["waiting"] is True
            assert out["notes"] == ["Waiting for the robot."]
        out = run(tmp_path, "out = m.drivesShown(null);")
        assert out["waiting"] is True


class TestNumbersThatAreNotLive:
    def test_fresh_data_has_nothing_to_say(self, tmp_path):
        assert run(tmp_path, f"out = m.notLive({json.dumps(CNDE)}, 120);") == ""

    def test_a_frame_the_robot_sent_long_ago_is_called_old(self, tmp_path):
        out = run(tmp_path,
                  f"out = m.notLive({json.dumps({**CNDE, 'age_s': 3.2})}, 80);")
        assert out == ("Not live: the robot's last status data is 3 s old. "
                       "The numbers are the last ones it sent.")

    def test_silence_from_the_gateway_is_named_as_that(self, tmp_path):
        out = run(tmp_path, f"out = m.notLive({json.dumps(CNDE)}, 4300);")
        assert out == ("Not live: nothing from the gateway for 4 s. "
                       "The numbers are the last ones received.")

    def test_before_the_first_frame_there_is_nothing_to_call_old(
            self, tmp_path):
        assert run(tmp_path, "out = m.notLive(null, 99999);") == ""


class TestANumberIsNeverMinusZero:
    @pytest.mark.parametrize("value,digits,text", [
        (-0.004, 2, "0.00"), (-0.0, 2, "0.00"), (0.004, 2, "0.00"),
        (-0.04, 1, "0.0"), (-0.4, 0, "0"),
        (-0.006, 2, "-0.01"), (-12.5, 1, "-12.5"), (3.14159, 3, "3.142"),
        (-0.0004, 3, "0.000"), (55, 1, "55.0"),
    ])
    def test_fixed(self, tmp_path, value, digits, text):
        js = "-0" if str(value) == "-0.0" else repr(value)
        assert run(tmp_path, f"out = r.fixed({js}, {digits});") == text

    def test_what_is_not_a_number_is_a_dash(self, tmp_path):
        for js in ("null", "undefined", "NaN", "Infinity", "'x'"):
            assert run(tmp_path, f"out = r.fixed({js}, 2);") == "—"

    def test_the_readings_on_the_operate_page_use_it(self):
        """Joint angles, the force block and the torque charts printed
        `-0.00` for a small negative reading."""
        charts = (JS / "charts.js").read_text()
        assert "fixed(shown, digits)" in charts
        assert "shown.toFixed(" not in charts
        assert "fixed(q, 2)" in MAIN
        assert "q.toFixed(2)" not in MAIN
        assert MAIN.count("fixed(angle, 2)") == 2
        assert "angle.toFixed(2)" not in MAIN
        # The tool's position and orientation, in both places they stand.
        for name in ("x", "y", "z", "rx", "ry", "rz", "p"):
            assert f"fixed({name}, 1)" in MAIN
            assert f"{name}.toFixed(1)" not in MAIN


class TestThePageIsThere:
    def test_it_is_a_page_of_diagnose_after_force(self):
        m = re.search(r"\['diagnose', 'Diagnose', 'i-diagnose', \[(.*?)\]\],",
                      MAIN, re.S)
        pages = re.findall(r"\['(\w+)', '([^']+)'\]", m.group(1))
        assert ("drives", "Drives") in pages
        ids = [p for p, _ in pages]
        assert ids.index("drives") == ids.index("force") + 1

    def test_it_has_a_section_and_a_builder(self):
        assert '<section data-tab="drives" hidden></section>' in HTML
        assert re.search(r"import \{[^}]*\bdrives\b[^}]*\} from './drives.js'",
                         PANELS)
        exported = re.search(r"export const PANELS = \{(.*?)\};", PANELS, re.S)
        assert re.search(r"\bdrives\b", exported.group(1))

    def test_nothing_from_a_frame_is_written_as_html(self):
        """The page is built once from its own words. What a frame brings
        is numbers, written as text."""
        src = (JS / "drives.js").read_text()
        assert src.count("innerHTML") == 1
        for other in ("outerHTML", "insertAdjacentHTML", "document.write"):
            assert other not in src
        built, drawn = src.split("  const draw = () => {")
        assert "innerHTML" in built and "innerHTML" not in drawn
        assert "td.textContent = " in drawn
        assert "p.textContent = n" in drawn
        # In the part built once, every name and unit goes through esc().
        skeleton = built[built.index("export function drives(root)"):
                         built.index("  const cells = ")]
        for name in ("c.about", "c.label", "c.unit", "c.key"):
            assert f"esc({name})" in skeleton
            assert f"${{{name}}}" not in skeleton
