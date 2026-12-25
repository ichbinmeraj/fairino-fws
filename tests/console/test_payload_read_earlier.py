"""The arm's payload on the pages while a program runs.

While a program runs or is paused the gateway does not ask the controller
for the arm's payload: on an FR20 on robot software 3.9.8 the controller
took up to 5 s over that question then, with the one link to it held (25 Dec
2026, tests/test_payload_is_not_asked_during_a_program.py). What the gateway
answers then is the controller's last answer, with its age and the reason
it was not read now.

A page that drew that number as it draws one read now would show an earlier
value as the present one. This file holds the one place that words it
(`lastRead` in readings.js) and every page that prints the arm's payload to
using it. tests/console/browser/test_payload_read_earlier_page.py looks at
the pages themselves.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from fws_console import WEB

JS = WEB / "js"
WHY = ("not asked while a program runs or is paused (the controller can "
       "take seconds to answer it then)")
SHORT = "not asked while a program runs or is paused"


def last_read(tmp_path, *cases) -> list[str]:
    """What readings.js makes of each (reason, age), by node."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    for module in ("readings.js", "withheld.js"):
        shutil.copy(JS / module, tmp_path / module)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.js").write_text(
        "const m = await import('./readings.js');\n"
        f"const cases = {json.dumps([list(c) for c in cases])};\n"
        "console.log(JSON.stringify(cases.map((c) => m.lastRead(...c))));\n")
    return json.loads(subprocess.run(
        [node, "run.js"], cwd=tmp_path, check=True,
        capture_output=True, text=True).stdout)


class TestTheWords:
    def test_a_value_read_now_gets_none(self, tmp_path):
        assert last_read(tmp_path, (None, None), ("", 3.0), (None, 3.0)) == [
            "", "", ""]

    def test_an_earlier_answer_says_how_old_and_why(self, tmp_path):
        out, = last_read(tmp_path, (WHY, 12.3))
        assert out == f"read 12 s ago; {SHORT}"

    @pytest.mark.parametrize("age, ago", [
        (0.0, "1 s"), (0.4, "1 s"), (1.6, "2 s"), (89.0, "89 s"),
        (90.0, "2 min"), (600.0, "10 min"), (5399.0, "90 min"),
        (5400.0, "2 h"), (86400.0, "24 h"),
    ])
    def test_the_age_is_in_a_unit_a_person_reads(self, tmp_path, age, ago):
        out, = last_read(tmp_path, (WHY, age))
        assert out == f"read {ago} ago; {SHORT}"

    @pytest.mark.parametrize("age", [None, "12"], ids=["none", "no number"])
    def test_with_no_earlier_answer_it_is_the_reason_alone(self, tmp_path,
                                                           age):
        out, = last_read(tmp_path, (WHY, age))
        assert out == SHORT

    def test_a_reason_with_no_aside_is_given_whole(self, tmp_path):
        out, = last_read(tmp_path, ("not asked today", 3.0))
        assert out == "read 3 s ago; not asked today"


def page_words(tmp_path, module, function, *cases):
    """What `function` of a page's module makes of each case, by node. The
    module is loaded with the ones it imports and no page under it."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    for name in (module, "ui.js", "api.js", "words.js", "readings.js",
                 "withheld.js"):
        shutil.copy(JS / name, tmp_path / name)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.js").write_text(
        "globalThis.document = { addEventListener() {} };\n"
        f"const m = await import('./{module}');\n"
        f"const cases = {json.dumps(list(cases))};\n"
        f"console.log(JSON.stringify(cases.map((c) => m.{function}(c))));\n")
    out = json.loads(subprocess.run(
        [node, "run.js"], cwd=tmp_path, check=True,
        capture_output=True, text=True).stdout)
    return [" ".join(text.split()) for text in out]


class TestTheTeachCardsLine:
    """`payloadSaid` in handguide.js: the payload in the line under the
    hand-guide card's state."""

    def test_read_now_it_is_what_it_was(self, tmp_path):
        assert page_words(tmp_path, "handguide.js", "payloadSaid",
                          {"mass_kg": 2.5, "cog_mm": [0, 0, 30]},
                          {"mass_kg": None, "cog_mm": None}) == [
            "payload 2.5 kg", "payload not readable"]

    def test_an_earlier_answer_says_so_beside_the_number(self, tmp_path):
        out, = page_words(tmp_path, "handguide.js", "payloadSaid", {
            "mass_kg": 2.5, "not_read": WHY, "age_s": 12.0})
        assert out == f"payload 2.5 kg (read 12 s ago; {SHORT})"

    def test_one_that_was_not_asked_for_is_not_called_unreadable(
            self, tmp_path):
        """"Not readable" sends a person looking for a fault. Nothing was
        asked, and the line says that."""
        out, = page_words(tmp_path, "handguide.js", "payloadSaid", {
            "mass_kg": None, "not_read": WHY, "age_s": None})
        assert out == f"payload not read ({SHORT})"


#: An answer of GET /force/payload with both payloads read now.
PAY = {"sensor_payload_kg": 1.9, "sensor_payload_cog_mm": [0, 0, 45],
       "robot_payload_kg": 2.5}


class TestTheCommissioningStepsLine:
    """`payloadsHeld` in commission.js: what the controller holds, under
    the form of the payload step. In a browser that step is reached only
    by doing the two before it, which write to the controller
    (tests/console/browser/test_commission_page.py does, with no program
    running). So the words for a running program are held here."""

    def test_read_now_it_is_what_it_was(self, tmp_path):
        assert page_words(tmp_path, "commission.js", "payloadsHeld",
                          PAY, {"sensor_payload_kg": 1.9,
                                     "robot_payload_kg": None}) == [
            "The controller holds 1.900 kg for the sensor and 2.500 kg for "
            "the robot.",
            "The controller holds 1.900 kg for the sensor."]

    def test_an_earlier_answer_for_the_robot_says_so(self, tmp_path):
        out, = page_words(tmp_path, "commission.js", "payloadsHeld", {
            **PAY, "robot_payload_not_read": WHY,
            "robot_payload_age_s": 12.0})
        assert out == (
            "The controller holds 1.900 kg for the sensor and 2.500 kg for "
            f"the robot (the robot's: read 12 s ago; {SHORT}).")

    def test_with_no_earlier_answer_for_the_robot(self, tmp_path):
        out, = page_words(tmp_path, "commission.js", "payloadsHeld", {
            "sensor_payload_kg": 1.9, "robot_payload_kg": None,
            "robot_payload_not_read": WHY, "robot_payload_age_s": None})
        assert out == ("The controller holds 1.900 kg for the sensor "
                       f"(the robot's: {SHORT}).")

    def test_the_gateways_words_are_escaped(self, tmp_path):
        out, = page_words(tmp_path, "commission.js", "payloadsHeld", {
            **PAY, "robot_payload_not_read": "<b>later</b>",
            "robot_payload_age_s": 3.0})
        assert "&lt;b&gt;later&lt;/b&gt;" in out and "<b>" not in out

    def test_with_nothing_read_there_is_no_line(self, tmp_path):
        assert page_words(tmp_path, "commission.js", "payloadsHeld",
                          None) == [""]


#: Each page that prints the arm's payload, and the fields of the gateway's
#: answer that say it is an earlier one.
PAGES = {
    "handguide.js": ("not_read", "age_s"),
    "setup.js": ("payload_not_read", "payload_age_s"),
    "endeffectors.js": ("payload_not_read", "payload_age_s"),
    "commission.js": ("robot_payload_not_read", "robot_payload_age_s"),
    "panels.js": ("robot_payload_not_read", "robot_payload_age_s"),
    "devpanels.js": ("not_read", "age_s"),
}


class TestEveryPageThatPrintsIt:
    @pytest.mark.parametrize("page", sorted(PAGES))
    def test_words_an_earlier_answer_with_the_one_helper(self, page):
        src = (JS / page).read_text()
        assert re.search(
            r"import \{[^}]*\blastRead\b[^}]*\} from './readings\.js';", src)
        why, age = PAGES[page]
        assert re.search(
            rf"lastRead\(\s*[\w.?]+\.{why},\s*[\w.?]+\.{age}\s*\)", src), (
            f"{page} does not hand {why} and {age} to lastRead")

    def test_the_force_card_says_when_the_two_were_not_compared(self):
        src = (JS / "panels.js").read_text()
        assert "mismatch_not_checked" in src

    def test_the_gateways_words_reach_a_page_only_escaped(self):
        """`not_read` is the gateway's text. Where it goes into markup it
        goes through esc(), like every other value from the gateway."""
        for page in ("setup.js", "endeffectors.js", "commission.js",
                     "panels.js", "devpanels.js"):
            src = (JS / page).read_text()
            for call in re.finditer(r"lastRead\(", src):
                before = src[max(0, call.start() - 12):call.start()]
                assert before.endswith("esc("), (
                    f"{page}: lastRead( at {call.start()} is not inside "
                    f"esc(): ...{before!r}")
