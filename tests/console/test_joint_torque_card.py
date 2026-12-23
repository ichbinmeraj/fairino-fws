"""The Joint torque card draws what the gateway shows, and never stands empty.

On an FR20 read over CNDE (robot software 3.9.8, 23 Dec 2026) the card was
an empty chart with no word of explanation. Two things met there. The
gateway held joint torque back because nothing had confirmed it on that
source, with no labelled copy such as the force block has. And the card's
note asked for `frame_len`, which only the 8083 source has, so on CNDE the
note stayed hidden whatever the reason.

The gateway now sends `joint_torque_unconfirmed`
(tests/test_unconfirmed_joint_torque_is_shown.py). This file holds the page
to drawing it with a label, and to saying why whenever there is nothing to
draw, on either source.

It also holds the page to printing no unit beside a reading nobody has
confirmed. The card said "Nm" over the FR20's numbers, and on that arm one
unit of them was about 140 N·m at the joint (docs/joint-torque.md).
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
DEV = (JS / "devpanels.js").read_text()

SIX = [1.5, -42.0, 17.25, 0.5, -0.25, 0.0]


def shown(tmp_path, *frames: dict) -> list[dict]:
    """What readings.js makes of each frame, by node."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    for module in ("readings.js", "withheld.js"):
        shutil.copy(JS / module, tmp_path / module)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.js").write_text(
        "const m = await import('./readings.js');\n"
        f"const frames = {json.dumps(list(frames))};\n"
        "console.log(JSON.stringify(frames.map((f) => ({\n"
        "  torque: m.torqueShown(f), seen: m.robotSeen(f),\n"
        "  beside: m.torqueBeside(m.torqueShown(f)) }))));\n")
    return json.loads(subprocess.run(
        [node, "run.js"], cwd=tmp_path, check=True,
        capture_output=True, text=True).stdout)


CNDE = {"layout": "cnde", "frame_len": None, "frames": 12}
F8083 = {"layout": "v3.9.0 manual", "frame_len": 657, "frames": 12}


class TestWhatIsDrawn:
    @pytest.mark.parametrize("source", [CNDE, F8083], ids=["cnde", "8083"])
    def test_a_trusted_reading_is_drawn_without_a_label(self, tmp_path,
                                                         source):
        out, = shown(tmp_path, {
            **source, "joint_torque": SIX, "joint_torque_unconfirmed": None,
            "trust": {"joint_torque": "confirmed"}})
        assert out["torque"] == {"values": SIX, "unconfirmed": False,
                                 "unit": "N·m", "note": ""}

    @pytest.mark.parametrize("source", [CNDE, F8083], ids=["cnde", "8083"])
    def test_an_unconfirmed_reading_is_drawn_and_labelled(self, tmp_path,
                                                          source):
        out, = shown(tmp_path, {
            **source, "joint_torque": None, "joint_torque_unconfirmed": SIX,
            "trust": {"joint_torque": "documented"}})
        assert out["torque"] == {"values": SIX, "unconfirmed": True,
                                 "unit": "", "note": ""}

    def test_the_trusted_reading_wins_when_both_are_there(self, tmp_path):
        other = [9.0] * 6
        out, = shown(tmp_path, {
            **CNDE, "joint_torque": SIX, "joint_torque_unconfirmed": other})
        assert out["torque"]["values"] == SIX
        assert out["torque"]["unconfirmed"] is False


class TestAnEmptyCardSaysWhy:
    @pytest.mark.parametrize("source", [CNDE, F8083], ids=["cnde", "8083"])
    def test_withheld_because_it_is_not_numbers(self, tmp_path, source):
        out, = shown(tmp_path, {
            **source, "joint_torque": None, "joint_torque_unconfirmed": None,
            "not_finite": ["joint_torque"],
            "trust": {"joint_torque": "documented"}})
        assert out["torque"]["values"] is None
        assert out["torque"]["note"].startswith("Withheld: ")
        assert "not numbers" in out["torque"]["note"]

    @pytest.mark.parametrize("source", [CNDE, F8083], ids=["cnde", "8083"])
    def test_not_believed(self, tmp_path, source):
        out, = shown(tmp_path, {
            **source, "joint_torque": None, "joint_torque_unconfirmed": None,
            "trust": {"joint_torque": "contradicted"}})
        assert out["torque"]["note"].startswith("Not shown: ")
        assert "does not match what the controller reports" in (
            out["torque"]["note"])

    @pytest.mark.parametrize("source", [CNDE, F8083], ids=["cnde", "8083"])
    def test_not_sent(self, tmp_path, source):
        """A release that lacks the name refuses it, and an 8083 frame
        with no such field has none: there is nothing to draw and nothing
        went wrong."""
        out, = shown(tmp_path, {
            **source, "joint_torque": None, "joint_torque_unconfirmed": None,
            "trust": {}})
        assert out["torque"]["note"] == (
            "No joint torque in this robot's status data.")

    def test_nothing_read_from_the_robot_yet(self, tmp_path):
        before, cnde_before = shown(
            tmp_path, {}, {"source": "cnde", "frames": 0, "connected": False})
        for out in (before, cnde_before):
            assert out["seen"] is False
            assert out["torque"] == {"values": None, "unconfirmed": False,
                                     "unit": "",
                                     "note": "Waiting for the robot."}

    def test_cnde_counts_as_read_although_it_has_no_frame_length(
            self, tmp_path):
        """The note asked for frame_len. CNDE has none, so on CNDE the note
        was hidden for every reason there is."""
        cnde, f8083 = shown(tmp_path, CNDE, F8083)
        assert cnde["seen"] is True and f8083["seen"] is True


class TestTheUnit:
    """A unit stands beside the title only once a person has confirmed
    what the reading measures. Until then the numbers are the
    controller's, and the card says that they have no unit."""

    def test_a_confirmed_reading_has_its_unit_beside_the_title(self,
                                                                tmp_path):
        out, = shown(tmp_path, {
            **CNDE, "joint_torque": SIX, "joint_torque_unconfirmed": None,
            "trust": {"joint_torque": "confirmed"}})
        assert out["beside"] == "Nm · 60 s"

    @pytest.mark.parametrize("source", [CNDE, F8083], ids=["cnde", "8083"])
    def test_an_unconfirmed_reading_has_none(self, tmp_path, source):
        out, = shown(tmp_path, {
            **source, "joint_torque": None, "joint_torque_unconfirmed": SIX,
            "trust": {"joint_torque": "documented"}})
        assert out["beside"] == "no unit · 60 s"

    def test_a_card_with_nothing_to_draw_names_neither(self, tmp_path):
        out, = shown(tmp_path, {
            **CNDE, "joint_torque": None, "joint_torque_unconfirmed": None,
            "trust": {"joint_torque": "contradicted"}})
        assert out["beside"] == "60 s"

    def test_the_title_row_has_no_unit_written_into_the_page(self):
        card = HTML.split("<h2>Joint torque")[1].split("</h2>")[0]
        assert 'id="torque-beside"' in card
        text = re.sub(r"<[^>]*>", "", card)
        assert "Nm" not in text and "N·m" not in text

    def test_the_page_writes_what_the_same_answer_says(self):
        assert "$('torque-beside').textContent = torqueBeside(tq)" in MAIN

    def test_the_label_says_that_the_number_has_no_unit(self):
        tag = re.search(r'id="torque-trust" hidden\s+title="([^"]+)"', HTML)
        assert "without a unit" in tag.group(1)
        assert "what it measures" in tag.group(1)


class TestSmallNumbersAreNotRoundedAway:
    """As the controller reports it, an FR20's joint 4 read 0.078 and its
    joint 5 read -0.004 (robot software 3.9.8). To a hundredth that is
    "0.08" and "0.00"."""

    @pytest.mark.parametrize("value,digits", [
        (0.078, 3), (-0.004, 3), (2.4048, 3), (9.999, 3),
        (10.0, 2), (42.5, 2), (-82.5, 2), (100.0, 1), (-250.0, 1)])
    def test_the_chart_shows_a_third_decimal_below_ten(self, tmp_path,
                                                       value, digits):
        node = shutil.which("node")
        if not node:
            pytest.skip("node is not installed")
        for module in ("charts.js", "readings.js", "withheld.js"):
            shutil.copy(JS / module, tmp_path / module)
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "run.js").write_text(
            "const c = await import('./charts.js');\n"
            f"console.log(JSON.stringify(c.digitsFor({value})));\n")
        got = json.loads(subprocess.run(
            [node, "run.js"], cwd=tmp_path, check=True,
            capture_output=True, text=True).stdout)
        assert got == digits


class TestThePageUsesIt:
    def test_the_card_has_a_label_that_starts_hidden(self):
        tag = re.search(r'<span class="tag warn" id="torque-trust" hidden\s+'
                        r'title="([^"]+)">unconfirmed</span>', HTML)
        assert tag, "no #torque-trust tag in the Joint torque card"
        assert "nothing relies on it" in tag.group(1)
        card = HTML.split("<h2>Joint torque")[1].split("</h2>")[0]
        assert 'id="torque-trust"' in card

    def test_the_card_and_the_history_take_one_answer(self):
        """One function says what is shown, for the chart's history and for
        the card: a history fed from `joint_torque` alone stayed empty while
        the card said "unconfirmed"."""
        assert "from './readings.js'" in MAIN
        assert MAIN.count("torqueShown(f)") >= 2
        assert "f.joint_torque" not in MAIN

    def test_no_note_asks_for_a_frame_length(self):
        assert "frame_len" not in MAIN
        assert MAIN.count("robotSeen(f)") >= 1

    def test_the_config_page_labels_it_too(self):
        i = DEV.index("'/api/v1/sensors/joint_torques', '#cf-torque'")
        render = DEV[i:DEV.index("loadSlots();", i)]
        assert "r.trust === 'documented'" in render
        assert "esc(r.trust_note" in render
        assert 'class="tag warn">unconfirmed<' in render

    def test_the_config_page_shows_the_numbers_as_reported(self):
        """The gateway gives the numbers under joint_torque_reported
        whether or not anybody confirmed them, and names a unit only once
        somebody has. The page printed " Nm" after every one."""
        i = DEV.index("'/api/v1/sensors/joint_torques', '#cf-torque'")
        render = DEV[i:DEV.index("loadSlots();", i)]
        assert "r.joint_torque_reported" in render
        assert "r.joint_torque_nm" not in render
        assert " Nm" not in render and "N·m" not in render
        assert "r.unit ? ` ${esc(r.unit)}` : ''" in render
        assert "esc(r.unit_note" in render

    def test_the_config_page_says_what_the_last_comparison_said(self):
        """While the label is there, the gateway's last turn says why: the
        arm carried nothing, a program ran, the controller does not answer
        the call. Without it the label just stays."""
        i = DEV.index("'/api/v1/sensors/joint_torques', '#cf-torque'")
        render = DEV[i:DEV.index("loadSlots();", i)]
        assert "r.last_comparison ?" in render
        assert "esc(r.last_comparison)" in render
