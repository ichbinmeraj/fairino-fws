"""The sander card says which warning the sander reports.

The Compute Box's feed carries a number called `warning` beside its fault
flags. The card said "The sander reports a warning." and nothing else, so a
person at the cell could not write it down, look it up, or tell one warning
from another.

What the number means is not documented. The gateway hands on, as
`warning_guess`, what it would mean if the box used its fault flags for
warnings, and the card may show that only as what it is: a guess.

The words are in sander.js, run here by node.

The card also says what a sander it cannot see was last told. An "off"
that was not carried out is on record as "off (failed)", and the card read
every record but "on" as an "off": "commanded off — not read back", for a
sander that may be running. Its words for a record are tested here. What
the card shows for a gateway's answer is in
tests/test_a_sander_whose_off_failed_is_not_off.py.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from fws_console import WEB

JS = WEB / "js"


def said(tmp_path, function, argument):
    """What sander.js's `function` answers for `argument`."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    for module in ("sander.js", "ui.js", "words.js"):
        shutil.copy(JS / module, tmp_path / module)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.js").write_text(
        "const m = await import('./sander.js');\n"
        f"console.log(JSON.stringify(m.{function}("
        f"{json.dumps(argument)})));\n")
    return json.loads(subprocess.run(
        [node, "run.js"], cwd=tmp_path, check=True,
        capture_output=True, text=True).stdout)


def lines(tmp_path, live):
    return said(tmp_path, "warningLines", live)


class TestTheNumber:
    def test_the_card_names_the_number(self, tmp_path):
        assert lines(tmp_path, {"warning": 32, "warning_guess": []}) == [
            "The sander reports warning 32."]

    def test_a_gateway_that_sends_no_guess_is_enough(self, tmp_path):
        assert lines(tmp_path, {"warning": 32}) == [
            "The sander reports warning 32."]

    @pytest.mark.parametrize("live", [
        {"warning": 0}, {"warning": None}, {}, {"warning": False},
    ], ids=["zero", "null", "absent", "false"])
    def test_no_warning_no_line(self, tmp_path, live):
        assert lines(tmp_path, live) == []

    def test_a_warning_that_is_not_a_number_is_shown_as_it_came(
            self, tmp_path):
        assert lines(tmp_path, {"warning": "supply low"}) == [
            "The sander reports a warning: supply low."]

    def test_a_bare_yes_is_only_a_warning(self, tmp_path):
        assert lines(tmp_path, {"warning": True}) == [
            "The sander reports a warning."]


class TestWhatItMightMean:
    def test_a_guess_is_shown_as_a_guess(self, tmp_path):
        said = lines(tmp_path, {"warning": 32,
                                "warning_guess": ["30 V supply"]})
        assert said == [
            "The sander reports warning 32.",
            "If the box uses its fault flags for warnings, 32 is: 30 V "
            "supply. Whether it does is not known.",
        ]

    def test_several_names_are_all_given(self, tmp_path):
        said = lines(tmp_path, {
            "warning": 40, "warning_guess": ["temperature", "30 V supply"]})
        assert said[1] == (
            "If the box uses its fault flags for warnings, 40 is: "
            "temperature, 30 V supply. Whether it does is not known.")


class TestTheCardUsesIt:
    def test_the_card_takes_its_warning_lines_from_there(self):
        source = (JS / "sander.js").read_text()
        assert "why.push(...warningLines(live))" in source
        assert "why.push('The sander reports a warning.')" not in source


class TestASanderOnAnOutput:
    """It cannot be read back, so its tag is what the gateway last
    commanded."""

    def test_an_off_that_was_not_carried_out_is_not_shown_as_off(
            self, tmp_path):
        assert said(tmp_path, "commandedTag", "off (failed)") == {
            "cls": "tag bad", "text": "state UNKNOWN"}

    @pytest.mark.parametrize("command, tag", [
        ("on", {"cls": "tag warn", "text": "commanded on — not read back"}),
        ("off", {"cls": "tag", "text": "commanded off — not read back"}),
        (None, {"cls": "tag", "text": "no record — unknown"}),
    ], ids=["on", "off", "no record"])
    def test_the_other_records_read_as_they_did(self, tmp_path, command, tag):
        assert said(tmp_path, "commandedTag", command) == tag

    def test_a_record_the_card_does_not_know_is_not_off(self, tmp_path):
        assert said(tmp_path, "commandedTag", "off (who knows)") == {
            "cls": "tag bad", "text": "state UNKNOWN"}


class TestItMayStillSpin:
    """The line under the tag of a sander that cannot be seen."""

    def test_after_an_off_that_was_not_carried_out(self, tmp_path):
        line = said(tmp_path, "mayRunLine", "off (failed)")
        assert line.startswith('The last "off" was not carried out.')
        assert "It may still be spinning: check it by eye" in line
        assert "press Stop again" in line

    def test_after_an_on(self, tmp_path):
        assert said(tmp_path, "mayRunLine", "on") == (
            "It was last commanded ON. It may still be spinning: check it "
            "by eye before anyone goes near it.")

    @pytest.mark.parametrize("command", ["off", None],
                             ids=["off", "no record"])
    def test_no_line_where_nothing_says_that_it_runs(self, tmp_path, command):
        assert said(tmp_path, "mayRunLine", command) == ""

    def test_a_record_the_card_does_not_know_gets_a_line(self, tmp_path):
        line = said(tmp_path, "mayRunLine", "off (who knows)")
        assert line.startswith(
            'The gateway\'s record of the sander reads "off (who knows)"')
        assert "It may be spinning: check it by eye" in line
