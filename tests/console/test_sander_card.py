"""The sander card says which warning the sander reports.

The Compute Box's feed carries a number called `warning` beside its fault
flags. The card said "The sander reports a warning." and nothing else, so a
person at the cell could not write it down, look it up, or tell one warning
from another.

What the number means is not documented. The gateway hands on, as
`warning_guess`, what it would mean if the box used its fault flags for
warnings, and the card may show that only as what it is: a guess.

The words are in sander.js, run here by node.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from fws_console import WEB

JS = WEB / "js"


def lines(tmp_path, live):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    for module in ("sander.js", "ui.js", "words.js"):
        shutil.copy(JS / module, tmp_path / module)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.js").write_text(
        "const m = await import('./sander.js');\n"
        f"console.log(JSON.stringify(m.warningLines({json.dumps(live)})));\n")
    return json.loads(subprocess.run(
        [node, "run.js"], cwd=tmp_path, check=True,
        capture_output=True, text=True).stdout)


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
