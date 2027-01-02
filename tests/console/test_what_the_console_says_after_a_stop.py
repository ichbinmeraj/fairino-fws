"""What the console says after a stop, from what the gateway reported.

Two places tell a person at the console about a stop: the answer to the
page's own STOP, and the card for a stop that the gateway ran by itself
because a client's control ran out (the event `audit.watchdog.stop`). The
gateway reports the same with both. `ok` and `failed` name the steps that
the controller or a device did not take. `outputs_confirmed` is false when
a status frame from after the stop shows a safe output away from its safe
value, and `outputs` has a row for each output.

The page read `ok` and `failed` from the answer to its own STOP and nothing
of the kind from the event: its red card read "Watchdog STOPPED the arm"
whatever the stop had done. Seen on the simulator (2 Jan 2027) with a
controller that refused ProgramStop, ImmStopJOG and StopMotion: the record
said `ok` false and named the three, the program ran on with nobody in
control, and the card said that the arm was stopped. `outputs_confirmed`
was read in neither place: with an output that still read "on" after the
stop, the page's own STOP wrote "standstill confirmed by telemetry" and
nothing else.

A third place is the stop of a program: the Stop of the Programs page and
the one of the Develop workbench, which both ask POST /execution/stop. That
route sends ProgramStop and StopMotion and answers 200 with what became of
each (`results`). Both buttons wrote "stop" for any answer. Seen on the
simulator the same day, with a controller that refused both calls: "stop"
in the activity list, no card, and the program ran on.

The words are made in stopsaid.js, which node runs here. What the page
shows with them is in tests/console/browser/
test_a_stop_that_fell_short_page.py.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from fws_console import WEB

JS = WEB / "js"

HARNESS = r"""
const m = await import('./stopsaid.js');
const job = JSON.parse(process.argv[2]);
console.log(JSON.stringify(job.args.map((a) => m[job.call](...a))));
"""


def call(tmp_path, name, *argument_lists):
    """`name(*arguments)` of stopsaid.js, for each list of arguments."""
    exe = shutil.which("node")
    if not exe:
        pytest.skip("node is not installed")
    shutil.copy(JS / "stopsaid.js", tmp_path / "stopsaid.js")
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.mjs").write_text(HARNESS)
    job = {"call": name, "args": list(argument_lists)}
    done = subprocess.run([exe, "run.mjs", json.dumps(job)], cwd=tmp_path,
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


# What the gateway reports, as it sends it. The steps are those of a stop
# on the simulator whose controller refused the three calls.
REFUSED = ["ProgramStop", "ImmStopJOG", "StopMotion"]
RESULTS = {
    "safe_outputs": [],
    "ProgramStop": "error: ProgramStop: fault -1: ProgramStop refused",
    "ImmStopJOG": "error: ImmStopJOG: fault -1: ImmStopJOG refused",
    "StopMotion": "error: StopMotion: fault -1: StopMotion refused",
    "runners": "0 aborted", "safe_outputs_after_program_stop": []}
GUN_ON = {"output": "spray gun", "expected": 0, "read": 1,
          "confirmed": False}
FAN_OFF = {"output": "fan", "expected": 0, "read": 0, "confirmed": True}
AIR_HIGH = {"output": "air", "expected": 0.0, "read": 40.2,
            "confirmed": False}

#: A stop that did all of its work.
THROUGH = {"ok": True, "failed": [], "outputs_confirmed": None,
           "outputs": []}
#: A stop whose steps the controller refused.
FAILED = {"ok": False, "failed": REFUSED, "results": RESULTS,
          "outputs_confirmed": None, "outputs": []}
#: A stop that the controller took, and after which an output still reads
#: away from its safe value.
OUTPUT_ON = {"ok": True, "failed": [], "outputs_confirmed": False,
             "outputs": [GUN_ON, FAN_OFF]}

CHECK = "Check the robot; use the pendant or the E-stop if it still moves."


# ------------------------------------------------------- what fell short
class TestWhatFellShort:
    """`stopFellShort(report)`: the part of a sentence that says what a
    stop left undone, and nothing for a stop that left nothing."""

    def words(self, tmp_path, *reports):
        return call(tmp_path, "stopFellShort", *[[r] for r in reports])

    def test_a_stop_that_did_all_of_it_leaves_nothing_to_say(self, tmp_path):
        assert self.words(tmp_path, THROUGH, {**THROUGH,
                                              "outputs_confirmed": True,
                                              "outputs": [FAN_OFF]}) == [
            "", ""]

    def test_a_gateway_from_before_the_report_says_nothing(self, tmp_path):
        """Nothing is made of what is not there."""
        assert self.words(tmp_path, {}, {"actor": "a-script"}) == ["", ""]

    def test_the_steps_that_failed_are_named(self, tmp_path):
        assert self.words(tmp_path, FAILED) == [
            "part of it failed (ProgramStop, ImmStopJOG, StopMotion)"]

    def test_a_failure_without_names_is_still_a_failure(self, tmp_path):
        assert self.words(
            tmp_path, {"ok": False}, {"ok": False, "failed": None},
            {"ok": False, "failed": []}) == ["part of it failed"] * 3

    def test_names_count_where_ok_is_not_said(self, tmp_path):
        assert self.words(tmp_path, {"failed": ["StopMotion"]}) == [
            "part of it failed (StopMotion)"]

    def test_an_output_away_from_its_safe_value_is_named_with_what_it_reads(
            self, tmp_path):
        assert self.words(tmp_path, OUTPUT_ON) == [
            "an output is not at its safe value after it "
            "(spray gun reads 1, safe value 0)"]

    def test_several_outputs_are_each_named(self, tmp_path):
        report = {**OUTPUT_ON, "outputs": [GUN_ON, FAN_OFF, AIR_HIGH]}
        assert self.words(tmp_path, report) == [
            "outputs are not at their safe values after it "
            "(spray gun reads 1, safe value 0; air reads 40.2, safe value 0)"]

    def test_it_is_said_without_the_rows_too(self, tmp_path):
        assert self.words(
            tmp_path, {"ok": True, "outputs_confirmed": False},
            {"ok": True, "outputs_confirmed": False, "outputs": None},
            {"ok": True, "outputs_confirmed": False, "outputs": [FAN_OFF]},
        ) == ["an output is not at its safe value after it"] * 3

    def test_a_row_that_says_so_counts_without_the_overall_word(
            self, tmp_path):
        assert self.words(tmp_path, {"ok": True, "outputs": [GUN_ON]}) == [
            "an output is not at its safe value after it "
            "(spray gun reads 1, safe value 0)"]

    def test_an_output_that_could_not_be_read_is_not_called_unsafe(
            self, tmp_path):
        """null is "cannot tell": it is neither safe nor unsafe."""
        unread = {"output": "spray gun", "expected": 0, "read": None,
                  "confirmed": None,
                  "why": "no status frame arrived after the stop was issued"}
        assert self.words(tmp_path, {"ok": True, "failed": [],
                                     "outputs_confirmed": None,
                                     "outputs": [unread]}) == [""]

    def test_a_row_without_a_reading_is_named_alone(self, tmp_path):
        report = {"ok": True, "outputs_confirmed": False,
                  "outputs": [{"output": "spray gun", "confirmed": False}]}
        assert self.words(tmp_path, report) == [
            "an output is not at its safe value after it (spray gun)"]

    def test_both_are_said_together(self, tmp_path):
        report = {**FAILED, "failed": ["StopMotion"],
                  "outputs_confirmed": False, "outputs": [GUN_ON]}
        assert self.words(tmp_path, report) == [
            "part of it failed (StopMotion), and an output is not at its "
            "safe value after it (spray gun reads 1, safe value 0)"]

    def test_what_is_not_a_list_or_a_word_does_not_break_it(self, tmp_path):
        """A card about a stop must come up whatever the report holds."""
        assert self.words(
            tmp_path,
            {"ok": False, "failed": "StopMotion"},
            {"ok": False, "failed": [7, None, "StopMotion"]},
            {"ok": True, "outputs_confirmed": False,
             "outputs": [None, 3, {"confirmed": False}]},
            {"ok": True, "outputs_confirmed": False, "outputs": "spray gun"},
        ) == ["part of it failed",
              "part of it failed (7, StopMotion)",
              "an output is not at its safe value after it",
              "an output is not at its safe value after it"]


# --------------------------------------------- a stop the gateway ran itself
def watchdog(tmp_path, event, *saws):
    return call(tmp_path, "afterWatchdogStop", *[[event, s] for s in saws])


def lapsed(report=None, **more):
    return {"kind": "audit.watchdog.stop", "action": "watchdog.stop",
            "actor": "a-script", "reason": "lease expired without renewal",
            "domains": ["motion", "program"], "held_s": 6.3, "renewals": 0,
            **(report or {}), **more}


class TestAStopTheGatewayRanByItself:
    LINE = "watchdog stop (a-script: lease expired without renewal)"

    @pytest.mark.parametrize("report", [THROUGH, {}],
                             ids=["it went through", "an older gateway"])
    def test_a_stop_that_went_through_reads_as_before(self, tmp_path, report):
        still, moving, unseen = watchdog(tmp_path, lapsed(report),
                                         "still", "moving", "unseen")
        assert still == {
            "msg": "Control held by a-script ran out. The gateway ran its "
                   "stop routine; the arm was already still.",
            "kind": "warn", "sticky": False, "line": self.LINE}
        assert moving == {
            "msg": "Watchdog STOPPED the arm — a-script stopped renewing "
                   "its lease",
            "kind": "err", "sticky": True, "line": self.LINE}
        assert unseen == {
            "msg": "Control held by a-script ran out and the gateway ran "
                   "its stop routine. This console had no live data from "
                   "the robot, so it cannot tell whether the arm was "
                   "moving. Check the arm.",
            "kind": "err", "sticky": True, "line": self.LINE}

    def test_a_stop_that_failed_is_not_called_a_stop(self, tmp_path):
        [said] = watchdog(tmp_path, lapsed(FAILED), "moving")
        assert "STOPPED" not in said["msg"]
        assert said["msg"] == (
            "Control held by a-script ran out. The gateway ran its stop, "
            "but part of it failed (ProgramStop, ImmStopJOG, StopMotion). "
            "The arm was moving or a program was running. " + CHECK)
        assert (said["kind"], said["sticky"]) == ("err", True)

    def test_with_the_arm_at_rest_it_is_no_passing_notice(self, tmp_path):
        """What failed may be the output that keeps a tool on."""
        [said] = watchdog(tmp_path, lapsed(FAILED), "still")
        assert "already still" not in said["msg"]
        assert said["msg"] == (
            "Control held by a-script ran out. The gateway ran its stop, "
            "but part of it failed (ProgramStop, ImmStopJOG, StopMotion). "
            "The arm read as still here. " + CHECK)
        assert (said["kind"], said["sticky"]) == ("err", True)

    def test_a_page_that_was_not_seeing_the_arm_says_both(self, tmp_path):
        [said] = watchdog(tmp_path, lapsed(FAILED), "unseen")
        assert said["msg"] == (
            "Control held by a-script ran out. The gateway ran its stop, "
            "but part of it failed (ProgramStop, ImmStopJOG, StopMotion). "
            "This console had no live data from the robot, so it cannot "
            "tell whether the arm was moving. " + CHECK)
        assert (said["kind"], said["sticky"]) == ("err", True)

    @pytest.mark.parametrize("saw", ["still", "moving", "unseen"])
    def test_an_output_away_from_its_safe_value_is_a_card_that_stays(
            self, tmp_path, saw):
        [said] = watchdog(tmp_path, lapsed(OUTPUT_ON), saw)
        assert ("The gateway ran its stop, but an output is not at its safe "
                "value after it (spray gun reads 1, safe value 0).") in said[
                    "msg"]
        assert "STOPPED" not in said["msg"]
        assert "already still" not in said["msg"]
        assert said["msg"].endswith(CHECK)
        assert (said["kind"], said["sticky"]) == ("err", True)

    def test_the_activity_line_says_what_fell_short(self, tmp_path):
        failed, output = (watchdog(tmp_path, lapsed(r), "moving")[0]["line"]
                          for r in (FAILED, OUTPUT_ON))
        assert failed == (self.LINE + ": part of it failed (ProgramStop, "
                          "ImmStopJOG, StopMotion)")
        assert output == (self.LINE + ": an output is not at its safe value "
                          "after it (spray gun reads 1, safe value 0)")

    def test_an_event_without_a_name_still_reads(self, tmp_path):
        event = {"kind": "audit.watchdog.stop", **FAILED}
        [said] = watchdog(tmp_path, event, "moving")
        assert said["msg"].startswith("Control held by a client ran out. ")
        assert said["line"].startswith("watchdog stop (unknown: lapsed): ")


# ------------------------------------------------------ the page's own STOP
def own(tmp_path, answer, joints_unknown=False):
    [said] = call(tmp_path, "afterOwnStop",
                  ["STOP", answer, {"jointsUnknown": joints_unknown}])
    return said


class TestThePagesOwnStop:
    def test_steps_that_failed_are_a_card_that_stays(self, tmp_path):
        assert own(tmp_path, {**FAILED, "confirmed": None}) == {
            "msg": "STOP was sent, but part of it failed (ProgramStop, "
                   "ImmStopJOG, StopMotion). " + CHECK,
            "kind": "err", "toast": True, "sticky": True}

    @pytest.mark.parametrize("standstill", [True, False, None])
    def test_an_output_away_from_its_safe_value_is_one_too(
            self, tmp_path, standstill):
        """Also with the arm seen at rest: "standstill confirmed" is true
        of the arm and says nothing of a tool that is still on."""
        assert own(tmp_path, {**OUTPUT_ON, "confirmed": standstill}) == {
            "msg": "STOP was sent, but an output is not at its safe value "
                   "after it (spray gun reads 1, safe value 0). " + CHECK,
            "kind": "err", "toast": True, "sticky": True}

    @pytest.mark.parametrize("standstill", [False, None])
    def test_standstill_that_was_not_confirmed_is_said(
            self, tmp_path, standstill):
        assert own(tmp_path, {**THROUGH, "confirmed": standstill}) == {
            "msg": "STOP was sent. Fresh telemetry has not confirmed "
                   "standstill, so check the robot.",
            "kind": "warn", "toast": True, "sticky": False}

    def test_and_why_the_gateway_cannot_tell(self, tmp_path):
        said = own(tmp_path, {**THROUGH, "confirmed": None},
                   joints_unknown=True)
        assert said["msg"] == (
            "STOP was sent. Fresh telemetry has not confirmed standstill, "
            "so check the robot. The joint positions are withheld (the "
            "robot sent values that are not numbers), so the gateway "
            "cannot tell.")

    def test_a_stop_that_did_all_of_it_is_a_line_in_the_list(self, tmp_path):
        assert own(tmp_path, {**THROUGH, "confirmed": True}) == {
            "msg": "STOP: standstill confirmed by telemetry",
            "kind": "ok", "toast": False, "sticky": False}

    def test_an_answer_with_nothing_in_it_confirms_nothing(self, tmp_path):
        assert own(tmp_path, {})["kind"] == "warn"


# ------------------------------------------------------ the stop of a program
#: What POST /execution/stop answers: its two calls and what they waited
#: for. It has no `ok` and no `failed` of its own.
LINK = {"waited_s": 0.0, "behind": None, "ended": False, "took_s": 0.01}
PROGRAM_STOPPED = {"stop_requested": True, "link": LINK,
                   "results": {"ProgramStop": "ok", "StopMotion": "ok"}}
#: The answer of the look above.
PROGRAM_REFUSED = {"stop_requested": True, "link": LINK, "results": {
    "ProgramStop": "error: ProgramStop: fault -1: ProgramStop refused",
    "StopMotion": "error: StopMotion: fault -1: StopMotion refused"}}
UNTOLD = {
    "msg": "Program stop was sent. The gateway's answer does not say what "
           "came of it, so check the robot.",
    "kind": "warn", "toast": True, "sticky": False}


def program_stop(tmp_path, *answers):
    return call(tmp_path, "afterProgramStop", *[[a] for a in answers])


class TestTheStopOfAProgram:
    def test_one_that_went_through_is_the_line_it_was(self, tmp_path):
        assert program_stop(tmp_path, PROGRAM_STOPPED) == [{
            "msg": "stop", "kind": "ok", "toast": False, "sticky": False}]

    def test_calls_that_the_controller_refused_are_a_card_that_stays(
            self, tmp_path):
        assert program_stop(tmp_path, PROGRAM_REFUSED) == [{
            "msg": "Program stop was sent, but part of it failed "
                   "(ProgramStop, StopMotion). " + CHECK,
            "kind": "err", "toast": True, "sticky": True}]

    def test_one_call_that_failed_is_named_alone(self, tmp_path):
        [said] = program_stop(tmp_path, {**PROGRAM_STOPPED, "results": {
            "ProgramStop": "ok",
            "StopMotion": "error: the controller did not answer"}})
        assert said["msg"] == ("Program stop was sent, but part of it "
                               "failed (StopMotion). " + CHECK)
        assert (said["kind"], said["sticky"]) == ("err", True)

    def test_what_failed_is_read_by_the_gateways_own_rule(self, tmp_path):
        """fws/stopping.py counts a step as failed when its result starts
        with "error" or has "FAILED" in it. "not running" is what its stop
        routine says of a program step that it did not have to send."""
        failed, idle, rows = program_stop(
            tmp_path,
            {"results": {"ProgramStop": "ok",
                         "runners": "1 aborted, 1 FAILED to abort"}},
            {"results": {"ProgramStop": "not running", "StopMotion": "ok"}},
            # A result that is no text is no failure by that rule, and
            # breaks nothing: the stop routine has lists among its results.
            {"results": {"safe_outputs": [], "ProgramStop": "ok",
                         "StopMotion": None}})
        assert failed["msg"].startswith(
            "Program stop was sent, but part of it failed (runners). ")
        through = {"msg": "stop", "kind": "ok", "toast": False,
                   "sticky": False}
        assert idle == through
        assert rows == through

    def test_a_gateway_that_names_what_failed_is_believed(self, tmp_path):
        """The answer has no `ok` and no `failed` now. One that has them
        says it itself, as the answer to POST /motion/stop does."""
        named, bare, fine = program_stop(
            tmp_path,
            {"ok": False, "failed": ["ProgramStop"],
             "results": {"ProgramStop": "refused", "StopMotion": "ok"}},
            {"ok": False},
            {"ok": True, "failed": []})
        assert named["msg"] == ("Program stop was sent, but part of it "
                                "failed (ProgramStop). " + CHECK)
        assert bare["msg"] == ("Program stop was sent, but part of it "
                               "failed. " + CHECK)
        assert (bare["kind"], bare["sticky"]) == ("err", True)
        assert fine["msg"] == "stop"

    @pytest.mark.parametrize("answer", [
        None, {}, {"stop_requested": True}, {"results": {}},
        {"results": "ok"}, {"results": ["ok"]}, {"results": None}, "ok", 7])
    def test_an_answer_that_does_not_say_what_came_of_it_is_no_stop(
            self, tmp_path, answer):
        """The route answers 200 whatever became of its calls, so an answer
        alone is not a stop. What cannot be read is said, and breaks
        nothing."""
        assert program_stop(tmp_path, answer) == [UNTOLD]

    def test_one_that_did_not_get_through_is_a_card_that_stays(
            self, tmp_path):
        [said] = call(tmp_path, "programStopNotThrough",
                      ["cannot reach gateway: Failed to fetch"])
        assert said == {
            "msg": "Program stop did not get through: cannot reach "
                   "gateway: Failed to fetch. Use the pendant or the "
                   "E-stop.",
            "kind": "err", "toast": True, "sticky": True}
