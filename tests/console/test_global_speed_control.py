"""What the console says of the global speed, beside the buttons that set it.

The global speed scales every motion, a program's too. The console set it
in three places and said what it is in one of them, the replay card on
Teach. The buttons on Programs showed the one pressed last in that page,
for as long as the page stayed open: also after the gateway had stopped
vouching for that speed, as it does when it or the controller restarts.
And the Operate page, where arm power and the mode are, had no word of
it, only a slider called "Speed" that is the speed of a jog step.

The control has one answer to go by, the gateway's own
(`GET /robot/speed`), and its words for that answer are in globalspeed.js,
run here by node: the state beside the label, the sentence that goes with
it, and the one line for the activity list while the speed is not known.
What the page shows and sends is in
tests/console/browser/test_global_speed_page.py.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from fws_console import WEB

JS = WEB / "js"

NOTE = ("not read from the controller; the pendant can change the global "
        "speed without this gateway seeing it")
NEVER = "The global speed has not been set through this gateway."
RESTARTED = (
    "It was last set through this gateway before the gateway was "
    "restarted. A gateway that was not running cannot say whether the "
    "controller restarted meanwhile.")
DIFFERS = (
    "The controller's status carries 30% as the global speed in automatic "
    "mode, and 100% was last set through this gateway. The gateway does "
    "not vouch for a speed that the controller's own status contradicts.")
NOT_AUTOMATIC = ("measured in automatic mode only, and the status does not "
                 "say that the controller is in automatic mode")


def answer(**over):
    """An answer of `GET /robot/speed` for a speed that was never set."""
    return {"percent": None, "set_at": None, "age_s": None, "known": False,
            "why": NEVER, "last_set": None,
            "source": "last value set through this gateway", "note": NOTE,
            "reported": None, **over}


def known(percent, age_s, reported=None):
    return answer(percent=percent, set_at=1.0, age_s=age_s, known=True,
                  why=None, reported=reported,
                  last_set={"percent": percent, "set_at": 1.0,
                            "age_s": age_s})


def reported(auto, agrees=None, not_compared=None):
    return {"speed_scale_auto": auto, "speed_scale_manual": 0.2,
            "fresh": True, "age_s": 0.01, "confirmed": False,
            "agrees": agrees, "not_compared": not_compared, "note": "…"}


def said(tmp_path, *arguments):
    """What globalspeed.js's `speedState` answers."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    shutil.copy(JS / "globalspeed.js", tmp_path / "globalspeed.js")
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.js").write_text(
        "const m = await import('./globalspeed.js');\n"
        "console.log(JSON.stringify(m.speedState(..."
        f"{json.dumps(list(arguments))})));\n")
    return json.loads(subprocess.run(
        [node, "run.js"], cwd=tmp_path, check=True,
        capture_output=True, text=True).stdout)


class TestASpeedTheGatewayVouchesFor:
    def test_it_is_shown_with_its_button_pressed(self, tmp_path):
        got = said(tmp_path, known(50, 45.2))
        assert got["text"] == "50%"
        assert got["pressed"] == 50
        assert got["unknown"] is False
        assert got["activity"] is None

    def test_where_the_status_was_not_compared_the_pendant_is_named(
            self, tmp_path):
        got = said(tmp_path, known(100, 300.0, reported(
            1.0, not_compared=NOT_AUTOMATIC)))
        assert got["line"] == (
            "Set 5 min ago. The pendant can change it unseen.")
        assert got["title"] == (
            f"{NOTE}. Not compared with the controller's status: "
            f"{NOT_AUTOMATIC}.")

    def test_a_status_without_the_values_is_not_compared_either(
            self, tmp_path):
        got = said(tmp_path, known(100, 300.0))
        assert got["line"] == (
            "Set 5 min ago. The pendant can change it unseen.")
        assert got["title"] == f"{NOTE}."

    def test_where_the_status_agrees_it_says_so_and_not_the_caution(
            self, tmp_path):
        got = said(tmp_path, known(100, 7300.0, reported(1.0, agrees=True)))
        assert got["text"] == "100%"
        assert got["line"] == ("Set 2 h ago. The controller's status "
                               "agrees.")
        assert got["title"] == ""

    def test_a_speed_that_has_no_button_is_shown_all_the_same(
            self, tmp_path):
        got = said(tmp_path, known(37, 10.0))
        assert got["text"] == "37%"
        assert got["pressed"] == 37

    def test_an_answer_without_an_age_gives_none(self, tmp_path):
        got = said(tmp_path, known(25, None))
        assert got["line"] == "The pendant can change it unseen."

    def test_a_speed_set_a_moment_ago_is_not_given_in_seconds(
            self, tmp_path):
        """The answer right after a press is 0.1 s old, and "0 s ago" reads
        as a fault."""
        assert said(tmp_path, known(25, 0.1))["line"] == (
            "Set just now. The pendant can change it unseen.")
        assert said(tmp_path, known(25, 4.9))["line"] == (
            "Set just now. The pendant can change it unseen.")
        assert said(tmp_path, known(25, 5.0))["line"] == (
            "Set 5 s ago. The pendant can change it unseen.")


class TestASpeedItDoesNotVouchFor:
    def test_never_set_reads_as_not_set(self, tmp_path):
        got = said(tmp_path, answer())
        assert got == {
            "text": "Not set", "unknown": True, "pressed": None,
            "line": "Not set through the gateway yet, so not known. Set it "
                    "before a run.",
            "title": NEVER,
            "activity": "Global speed not set yet: choose it in the Master "
                        "card before a run."}

    def test_set_before_a_restart_reads_as_unknown_with_what_was_set(
            self, tmp_path):
        """"Unknown" is the word the Master card has for arm power and for
        the mode while the gateway cannot say."""
        got = said(tmp_path, answer(
            why=RESTARTED,
            last_set={"percent": 100, "set_at": 1.0, "age_s": 64800.0}))
        assert got == {
            "text": "Unknown", "unknown": True, "pressed": None,
            "line": "Last set: 100% (18 h ago). The gateway does not "
                    "vouch for that now. Set it again before a run.",
            "title": RESTARTED,
            "activity": "Global speed unknown: 100% was last set, and the "
                        "gateway does not vouch for that now. Set it again "
                        "before a run."}

    def test_the_line_for_the_activity_list_does_not_change_with_time(
            self, tmp_path):
        """It is said once, and a sentence with an age in it would be a new
        one every minute."""
        an_hour = said(tmp_path, answer(
            why=RESTARTED,
            last_set={"percent": 100, "set_at": 1.0, "age_s": 3600.0}))
        a_day = said(tmp_path, answer(
            why=RESTARTED,
            last_set={"percent": 100, "set_at": 1.0, "age_s": 86400.0}))
        assert an_hour["line"] != a_day["line"]
        assert an_hour["activity"] == a_day["activity"]

    def test_no_button_is_pressed_for_what_was_set_once(self, tmp_path):
        """The button of the last value would read as the speed."""
        got = said(tmp_path, answer(
            why=RESTARTED,
            last_set={"percent": 50, "set_at": 1.0, "age_s": 30.0}))
        assert got["pressed"] is None
        assert "50% (30 s ago)" in got["line"]

    def test_what_was_set_once_without_a_time_is_given_without_one(
            self, tmp_path):
        got = said(tmp_path, answer(
            why=RESTARTED,
            last_set={"percent": 50, "set_at": None, "age_s": None}))
        assert got["line"].startswith(
            "Last set: 50%. The gateway does not vouch")

    def test_a_status_that_says_another_speed_is_given_with_both_values(
            self, tmp_path):
        got = said(tmp_path, answer(
            why=DIFFERS, reported=reported(0.3, agrees=False),
            last_set={"percent": 100, "set_at": 1.0, "age_s": 20.0}))
        assert got == {
            "text": "Unknown", "unknown": True, "pressed": None,
            "line": "The controller's status reads 30%, and 100% was set "
                    "through the gateway. Set it again.",
            "title": DIFFERS,
            "activity": "Global speed unknown: the controller's status "
                        "reads 30%, and 100% was set through the gateway. "
                        "Set it again."}

    def test_the_status_value_is_given_to_a_tenth(self, tmp_path):
        got = said(tmp_path, answer(
            why=DIFFERS, reported=reported(0.125, agrees=False),
            last_set={"percent": 100, "set_at": 1.0, "age_s": 20.0}))
        assert got["line"].startswith("The controller's status reads 12.5%,")


class TestNoAnswer:
    def test_before_the_first_answer_it_says_that_it_is_asking(
            self, tmp_path):
        assert said(tmp_path, None) == {
            "text": "Checking…", "unknown": False, "pressed": None,
            "line": "", "title": "", "activity": None}

    def test_a_read_that_failed_is_not_shown_as_a_speed(self, tmp_path):
        assert said(tmp_path, None, "HTTP 404: Not Found") == {
            "text": "Not read", "unknown": True, "pressed": None,
            "line": "The gateway did not say what the speed is: HTTP 404: "
                    "Not Found.",
            "title": "", "activity": None}

    @pytest.mark.parametrize("percent", [None, "50", True, float("nan")],
                             ids=["null", "text", "true", "not a number"])
    def test_known_without_a_number_is_not_shown_as_a_speed(
            self, tmp_path, percent):
        got = said(tmp_path, answer(known=True, why=None, percent=percent))
        assert got == {
            "text": "Not read", "unknown": True, "pressed": None,
            "line": "The gateway's answer about the speed holds no number.",
            "title": "", "activity": None}

    @pytest.mark.parametrize("percent", [0, -5, 101, 250])
    def test_a_number_that_is_no_percentage_is_not_shown_as_a_speed(
            self, tmp_path, percent):
        got = said(tmp_path, answer(known=True, why=None, percent=percent))
        assert got["text"] == "Not read"
        assert got["pressed"] is None


class TestTheButtons:
    def test_they_are_the_five_the_programs_page_had(self, tmp_path):
        node = shutil.which("node")
        if not node:
            pytest.skip("node is not installed")
        shutil.copy(JS / "globalspeed.js", tmp_path / "globalspeed.js")
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "run.js").write_text(
            "const m = await import('./globalspeed.js');\n"
            "console.log(JSON.stringify(m.CHOICES));\n")
        assert json.loads(subprocess.run(
            [node, "run.js"], cwd=tmp_path, check=True,
            capture_output=True, text=True).stdout) == [5, 10, 25, 50, 100]
