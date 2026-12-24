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
- a number never reads "-0.00";
- a unit stands over a column only where something supports it. A torque
  nobody has confirmed has none. And where the controller sends the same
  numbers as current and as torque, as an FR20 on robot software 3.9.8
  did, the page says that they are one reading and puts no "A" over it
  (docs/joint-torque.md).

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
    "joint_torque": None, "joint_torque_unconfirmed": TORQUE,
    "trust": {"joint_torque": "documented"},
}
#: What an FR20 on robot software 3.9.8 sent at rest: one reading under
#: both names. The torque went through the gateway's rounding.
FR20_READING = [0.0, 2.4048, 0.5358, 0.078, -0.003, 0.013]
ONE_READING = {
    **CNDE,
    "dynamics": {**CNDE["dynamics"],
                 "joint_current": [0.0, 2.404800001, 0.535799999, 0.078,
                                   -0.003, 0.013]},
    "joint_torque_unconfirmed": FR20_READING,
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


def shown(tmp_path, frame, same=None):
    """What the page shows for `frame`. `same` is the verdict the page
    holds on current and torque being one reading; without it the frame's
    own numbers decide."""
    held = "" if same is None else f", {json.dumps(same)}"
    return run(tmp_path, f"out = m.drivesShown({json.dumps(frame)}{held});")


def column(out, key):
    col, = [c for c in out["columns"] if c["key"] == key]
    return col


class TestWhatTheTableShows:
    def test_the_four_columns_in_reading_order(self, tmp_path):
        out = shown(tmp_path, CNDE)
        assert [c["key"] for c in out["columns"]] == [
            "joint_vel", "joint_current", "joint_temp", "joint_torque"]
        # The torque of this frame is one nobody confirmed: no unit.
        assert [(c["label"], c["unit"]) for c in out["columns"]] == [
            ("Speed", "°/s"), ("Current", "A"), ("Temperature", "°C"),
            ("Torque", "")]
        # A temperature to a tenth of a degree and a speed to a hundredth.
        # Current and torque to a thousandth: as the controller reports
        # them, an FR20's joint 4 read 0.078.
        assert [c["digits"] for c in out["columns"]] == [2, 3, 1, 3]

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
        assert torque["unit"] == ""

    def test_a_confirmed_torque_is_shown_without_the_mark(self, tmp_path):
        torque = column(shown(tmp_path, {
            **CNDE, "joint_torque": TORQUE, "joint_torque_unconfirmed": None,
            "trust": {"joint_torque": "confirmed"}}), "joint_torque")
        assert torque["values"] == TORQUE
        assert torque["unconfirmed"] is False
        assert torque["unit"] == "N·m"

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

    def test_torque_and_current_say_what_was_found_on_a_real_arm(
            self, tmp_path):
        out = shown(tmp_path, CNDE)
        about = {c["key"]: c["about"] for c in out["columns"]}
        assert "without a unit" in about["joint_torque"]
        assert "FR20" in about["joint_torque"]
        assert "about 140 N·m" in about["joint_torque"]
        assert "FR20" in about["joint_current"]
        assert "same numbers" in about["joint_current"]


SAME_NOTE = (
    "Current and torque are the same numbers: this robot software sends "
    "one reading under both names. One number cannot be both amperes and "
    "N·m, so the current column has no unit.")


class TestCurrentAndTorqueAsOneReading:
    def test_the_same_numbers_under_both_names_are_called_that(self,
                                                                tmp_path):
        out = shown(tmp_path, ONE_READING)
        assert column(out, "joint_current")["unit"] == ""
        assert column(out, "joint_torque")["unit"] == ""
        assert out["notes"] == [SAME_NOTE]
        # Both columns still show their numbers.
        assert column(out, "joint_current")["values"] == (
            ONE_READING["dynamics"]["joint_current"])
        assert column(out, "joint_torque")["values"] == FR20_READING

    def test_numbers_that_differ_keep_the_vendors_unit(self, tmp_path):
        out = shown(tmp_path, CNDE)
        assert column(out, "joint_current")["unit"] == "A"
        assert out["notes"] == []

    @pytest.mark.parametrize("frame,verdict", [
        (ONE_READING, True),
        (CNDE, False),
        # One joint apart is two readings.
        ({**ONE_READING, "dynamics": {
            **ONE_READING["dynamics"],
            "joint_current": [0.0, 2.4048, 0.5358, 0.078, -0.003, 0.4]}},
         False),
        # Zero is zero in any unit: all near zero says nothing.
        ({**ONE_READING, "joint_torque_unconfirmed": [0.0] * 6,
          "dynamics": {**ONE_READING["dynamics"],
                       "joint_current": [0.0] * 6}}, None),
        # Without one of the two there is nothing to compare.
        ({**ONE_READING, "dynamics": {**ONE_READING["dynamics"],
                                      "joint_current": None}}, None),
        ({**ONE_READING, "joint_torque_unconfirmed": None}, None),
        (F8083, None),
        ({}, None),
    ], ids=["same", "apart", "one-joint-apart", "all-zero", "no-current",
            "no-torque", "8083", "nothing-yet"])
    def test_what_one_frame_says(self, tmp_path, frame, verdict):
        assert run(tmp_path,
                   f"out = m.oneReading({json.dumps(frame)});") is verdict

    def test_a_confirmed_torque_keeps_its_unit_and_current_still_has_none(
            self, tmp_path):
        out = shown(tmp_path, {
            **ONE_READING, "joint_torque": FR20_READING,
            "joint_torque_unconfirmed": None,
            "trust": {"joint_torque": "confirmed"}})
        assert column(out, "joint_torque")["unit"] == "N·m"
        assert column(out, "joint_current")["unit"] == ""
        assert out["notes"] == [SAME_NOTE]

    def test_the_page_can_hold_the_verdict_over_a_frame_that_differs(
            self, tmp_path):
        """The two are sampled a moment apart: of 7171 frames from the
        FR20, 25 differed. The page holds what it found (heldVerdict), so
        one such frame changes neither the note nor the unit."""
        out = shown(tmp_path, CNDE, same=True)
        assert column(out, "joint_current")["unit"] == ""
        assert out["notes"] == [SAME_NOTE]
        out = shown(tmp_path, ONE_READING, same=False)
        assert column(out, "joint_current")["unit"] == "A"
        assert out["notes"] == []

    def test_a_held_verdict_needs_both_columns_on_the_page(self, tmp_path):
        out = shown(tmp_path, {
            **ONE_READING, "dynamics": {**ONE_READING["dynamics"],
                                        "joint_current": None}}, same=True)
        assert SAME_NOTE not in out["notes"]


def held(tmp_path, *verdicts):
    """The page's held verdict after each of `verdicts` in turn."""
    return run(tmp_path, f"""
        let state = m.HELD_NOTHING; out = [];
        for (const v of {json.dumps(list(verdicts))}) {{
          state = m.heldVerdict(state, v); out.push(state.value);
        }}""")


class TestTheVerdictIsHeld:
    def test_the_first_verdict_is_taken_at_once(self, tmp_path):
        assert held(tmp_path, True) == [True]
        assert held(tmp_path, False) == [False]

    def test_before_any_verdict_there_is_none(self, tmp_path):
        assert held(tmp_path, None, None) == [None, None]

    def test_one_draw_that_differs_does_not_change_it(self, tmp_path):
        assert held(tmp_path, True, False, True, False, False, True) == [
            True] * 6

    def test_eight_draws_in_a_row_do(self, tmp_path):
        assert run(tmp_path, "out = m.HOLD_DRAWS;") == 8
        out = held(tmp_path, True, *[False] * 8)
        assert out == [True] * 8 + [False]

    def test_a_draw_that_cannot_tell_counts_for_neither(self, tmp_path):
        out = held(tmp_path, True, *[False] * 7, None, False)
        assert out == [True] * 9 + [False]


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
        assert column(out, "joint_torque")["unconfirmed"] is True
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
        assert "fixed(shown, digitsFor(shown))" in charts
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

    def test_the_units_over_the_columns_are_drawn_with_the_numbers(self):
        """A unit depends on the frame: none over a torque nobody has
        confirmed, none over a current that is the torque's number. The
        page holds its verdict on the two being one reading from draw to
        draw."""
        src = (JS / "drives.js").read_text()
        built, drawn = src.split("  const draw = () => {")
        assert 'data-dr-unit="${esc(c.key)}"' in built
        assert "held = heldVerdict(held, oneReading(last));" in drawn
        assert "drivesShown(last, held.value)" in drawn
        assert "units[c.key].textContent = c.unit;" in drawn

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
