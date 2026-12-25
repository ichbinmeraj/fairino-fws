"""The joint torque in the status data is compared with the controller's
own answer, and agreeing with it is not being right.

Where the status data carries joint torque (CNDE, and the 657-byte frame on
8083), the gateway asks the controller GetJointTorques(1) while the arm is
still and compares the two. What that can show is where the number comes
from: the stream holds what the controller's own call answers, in the same
order and on the same scale. Three comparisons that disagree in a row mean
the gateway reads something else, and the reading is taken off the screen.

What it cannot show is what the number measures. The controller's manual
calls both N·m. On an FR20 with robot software 3.9.8 the call answered the
number the stream carries, and one unit of it was about 140 N·m at the joint
(docs/joint-torque.md). So agreement is kept as evidence and never confirms the
reading: it stays "unconfirmed", under its own name, used by nothing, until
a person who compared it with a known torque attests it.

What counts as evidence:

* a match only when a joint carries a number large enough for a wrong sign
  or a factor of two to show. Six numbers near zero agree with six numbers
  near zero on any scale and in any order;
* nothing while the reading itself is moving, so noise cannot contradict a
  reading that is right;
* three matches are agreement and the controller is not asked again; three
  mismatches in a row contradict, as for every other field (fws/trust.py).
"""
from __future__ import annotations

import json
import threading
import time
import xmlrpc.client

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import cnde, frames, torque_check
from fws import config as config_mod
from fws import driver as driver_mod
from fws import trust as trust_mod
from fws.firmware_api import GATEWAY_SENDS, tie_frame_to_firmware
from fws.testing import FakeController

# An arm holding itself out, on a scale where the shoulder reads tens.
LOADED = [0.4, -82.5, 31.2, 4.1, -0.3, 0.05]
# The simulator's default: no joint reads anything to speak of.
RESTING = [-0.021, -0.529, -0.213, -0.0298, -0.0013, -0.007]
# An FR20 on robot software 3.9.8 holding itself still, 23 Dec 2026: the
# actual and the target joint torque of one frame of its status data.
FR20_STREAM = [0.0, 2.4048, 0.5358, 0.078, -0.003, 0.013]
FR20_TARGET = [0.0, 3.3912, 0.8398, 0.098, 0.0, 0.0]
# An answer like the controller's to GetJointTorques(1): each number one of
# that joint's steps away from the frame (0.0072, 0.0072, 0.0038, 0.001).
# Of the answers on site only the largest number was written down, 2.41.
FR20_ANSWER = [0.0072, 2.412, 0.5396, 0.077, -0.002, 0.012]

MATCHES = "compared: joint torque matches"
NO_MATCH = "compared: joint torque does NOT match"
SAYS_NOTHING = "compared: all six are near zero"
NEITHER = "compared: neither the same nor far apart"
ALREADY = "skipped: already compared"
SETTLED = "skipped: nothing to compare"
SAME_POSE = "skipped: the arm stands where the last comparison settled"


def _wait(pred, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


# ------------------------------------------------------------ the judgement
class TestWhatCountsAsTheSame:
    def test_the_same_numbers_on_a_loaded_arm_match(self):
        v = torque_check.judge(LOADED, LOADED, LOADED)
        assert v.kind == torque_check.MATCH

    def test_a_difference_within_a_tenth_of_the_largest_still_matches(self):
        near = [LOADED[0] + 0.9, LOADED[1] * 1.08, LOADED[2] * 0.93,
                LOADED[3] - 0.9, LOADED[4], LOADED[5]]
        assert torque_check.judge(LOADED, LOADED, near).kind == (
            torque_check.MATCH)

    def test_a_joint_that_is_far_off_does_not_match(self):
        off = list(LOADED)
        off[1] = LOADED[1] * 3
        v = torque_check.judge(LOADED, LOADED, off)
        assert v.kind == torque_check.MISMATCH
        assert "joint 2" in v.detail

    def test_a_joint_that_is_a_quarter_off_is_neither(self):
        """Not the same, and not so far apart that the gateway must be
        reading something else: no evidence either way, so noise and a
        slow reading can never take a reading off the screen."""
        off = list(LOADED)
        off[1] = LOADED[1] * 1.25
        v = torque_check.judge(LOADED, LOADED, off)
        assert v.kind == torque_check.UNCLEAR
        assert "joint 2" in v.detail

    @pytest.mark.parametrize("factor", [1000.0, 0.001])
    def test_another_scale_does_not_match(self, factor):
        """The 8083 frame carries a thousand times what the call answers.
        A reader that forgets that is the error to find."""
        stream = [t * factor for t in LOADED]
        assert torque_check.judge(stream, stream, LOADED).kind == (
            torque_check.MISMATCH)

    def test_the_other_sign_does_not_match(self):
        stream = [-t for t in LOADED]
        assert torque_check.judge(stream, stream, LOADED).kind == (
            torque_check.MISMATCH)

    def test_two_joints_changed_over_do_not_match(self):
        stream = list(LOADED)
        stream[1], stream[2] = stream[2], stream[1]
        assert torque_check.judge(stream, stream, LOADED).kind == (
            torque_check.MISMATCH)

    def test_agreement_about_nothing_is_not_information(self):
        v = torque_check.judge(RESTING, RESTING, RESTING)
        assert v.kind == torque_check.UNLOADED
        # ... on any scale: a thousandth of nothing is nothing too.
        tiny = [t / 1000 for t in RESTING]
        assert torque_check.judge(tiny, tiny, RESTING).kind == (
            torque_check.UNLOADED)

    def test_one_loaded_joint_is_enough_to_say_something(self):
        one = [0.0, 0.0, torque_check.LOADED, 0.0, 0.0, 0.0]
        assert torque_check.judge(one, one, one).kind == torque_check.MATCH
        below = [0.0, 0.0, torque_check.LOADED - 0.01, 0.0, 0.0, 0.0]
        assert torque_check.judge(below, below, below).kind == (
            torque_check.UNLOADED)

    def test_a_reading_that_moves_is_not_compared(self):
        """Two frames bracket the controller's answer. If they differ by
        more than what counts as the same, the answer between them proves
        nothing either way."""
        after = list(LOADED)
        after[1] = LOADED[1] - 12.0
        v = torque_check.judge(LOADED, after, LOADED)
        assert v.kind == torque_check.UNSTEADY
        assert "joint 2" in v.detail

    def test_an_answer_between_the_two_frames_matches(self):
        before, after = list(LOADED), list(LOADED)
        before[1], after[1] = -80.0, -84.0
        answer = list(LOADED)
        answer[1] = -82.0
        assert torque_check.judge(before, after, answer).kind == (
            torque_check.MATCH)

    def test_a_mismatch_names_both_readings(self):
        """Whoever reads the evidence must be able to see a factor of a
        thousand without asking the robot again."""
        stream = [t * 1000 for t in LOADED]
        v = torque_check.judge(stream, stream, LOADED)
        assert "-82500" in v.detail and "-82.5" in v.detail

    def test_no_verdict_names_a_unit(self):
        """What the numbers measure is the open question. The words of a
        comparison must not answer it in passing."""
        doubled = [t * 3 for t in LOADED]
        moved = [t * 1.5 for t in LOADED]
        quarter = [t * 1.25 for t in LOADED]
        for v in (torque_check.judge(LOADED, LOADED, LOADED),
                  torque_check.judge(LOADED, LOADED, doubled),
                  torque_check.judge(LOADED, LOADED, quarter),
                  torque_check.judge(LOADED, moved, LOADED),
                  torque_check.judge(RESTING, RESTING, RESTING)):
            assert "N·m" not in v.detail and "Nm" not in v.detail, v

    @pytest.mark.parametrize("bad", [
        [1.0, 2.0, 3.0],                              # too few
        [1.0, 2.0, 3.0, 4.0, 5.0, float("nan")],
        [1.0, 2.0, 3.0, 4.0, 5.0, float("inf")],
        [1.0, 2.0, 3.0, 4.0, 5.0, "six"],
        None,
    ])
    def test_six_finite_numbers_or_nothing(self, bad):
        assert torque_check.six(bad) is None
        assert torque_check.six([1, 2.5, -3, 4, 5, 6]) == [
            1.0, 2.5, -3.0, 4.0, 5.0, 6.0]
        # More than six: the first six, as the answer after its code.
        assert torque_check.six([1, 2, 3, 4, 5, 6, 7]) == [
            1.0, 2.0, 3.0, 4.0, 5.0, 6.0]


class TestOnTheNumbersOfARealArm:
    """The comparison was first written for readings in the tens. A real
    controller's are a hundred times smaller, and it has to work there."""

    def test_the_stream_and_the_controllers_answer_match(self):
        v = torque_check.judge(FR20_STREAM, FR20_STREAM, FR20_ANSWER)
        assert v.kind == torque_check.MATCH

    def test_the_target_torque_is_not_taken_for_the_actual_one(self):
        """They are 0.99 apart on joint 2. A comparison that called that
        the same would say that a stream holding the target agrees with a
        call that answers the actual reading."""
        v = torque_check.judge(FR20_TARGET, FR20_TARGET, FR20_ANSWER)
        assert v.kind == torque_check.UNCLEAR
        assert "joint 2" in v.detail

    def test_two_joints_changed_over_do_not_match_there_either(self):
        stream = list(FR20_STREAM)
        stream[1], stream[2] = stream[2], stream[1]
        assert torque_check.judge(stream, stream, FR20_ANSWER).kind == (
            torque_check.MISMATCH)

    def test_the_reading_wandering_at_rest_is_not_a_mismatch(self):
        """Joint 2 moved over 0.19 in a minute at rest, in steps of
        0.0072. The two ends of that beside its middle are still the same
        reading."""
        low, high = list(FR20_STREAM), list(FR20_STREAM)
        low[1], high[1] = 2.3112, 2.4984
        assert torque_check.judge(low, low, high).kind == torque_check.MATCH
        assert torque_check.judge(high, low, FR20_ANSWER).kind == (
            torque_check.MATCH)


# -------------------------------------------------- the CNDE trust store
class TestAgreeingWithTheControllerIsNotTrust:
    """The store for the CNDE source."""

    def test_matches_never_confirm_joint_torque(self):
        t = cnde.CndeTrust()
        for _ in range(10):
            t.compare(None, "joint_torque", True, detail="test")
        assert t.level(None, "joint_torque") == frames.DOCUMENTED
        assert not t.trusted(None, "joint_torque")

    def test_three_matches_are_kept_as_agreement(self):
        t = cnde.CndeTrust()
        for n in range(trust_mod.MATCHES_TO_CONFIRM):
            assert not t.agrees(None, "joint_torque"), n
            t.compare(None, "joint_torque", True, detail="test")
        assert t.agrees(None, "joint_torque")

    def test_a_match_that_says_nothing_is_not_counted(self):
        t = cnde.CndeTrust()
        for _ in range(10):
            t.compare(None, "joint_torque", True, informative=False)
        assert not t.agrees(None, "joint_torque")
        assert t.level(None, "joint_torque") == frames.DOCUMENTED

    def test_nothing_else_is_compared(self):
        """The force block follows a push on the tool and the E-stop a
        button. No comparison the gateway makes stands in for that, so a
        match reported for them is neither agreement nor trust."""
        t = cnde.CndeTrust()
        for key in sorted(cnde.UNPROVEN - {"joint_torque"}):
            for _ in range(10):
                t.compare(None, key, True, detail="test")
            assert t.level(None, key) == frames.DOCUMENTED, key
            assert not t.agrees(None, key), key

    def test_a_person_who_compared_it_with_a_known_torque_confirms_it(self):
        t = cnde.CndeTrust()
        t.attest(None, "joint_torque", "someone",
                 "20 kg at 0.5 m on joint 3 read 98")
        assert t.level(None, "joint_torque") == frames.CONFIRMED
        assert t.trusted(None, "joint_torque")

    def test_three_mismatches_in_a_row_contradict_it_even_after_agreeing(
            self):
        t = cnde.CndeTrust()
        for _ in range(3):
            t.compare(None, "joint_torque", True)
        assert t.agrees(None, "joint_torque")
        for _ in range(2):
            t.compare(None, "joint_torque", False)
        assert t.level(None, "joint_torque") == frames.DOCUMENTED
        t.compare(None, "joint_torque", False)
        assert t.level(None, "joint_torque") == frames.CONTRADICTED
        assert not t.agrees(None, "joint_torque")

    def test_agreement_survives_a_restart(self, tmp_path):
        path = tmp_path / "cnde_trust.json"
        t = cnde.CndeTrust(path)
        t.set_software(None, "V3.9.8")
        for _ in range(3):
            t.compare(None, "joint_torque", True)
        again = cnde.CndeTrust(path)
        assert again.agrees(None, "joint_torque")
        assert again.level(None, "joint_torque") == frames.DOCUMENTED

    def test_a_file_from_when_matches_confirmed_does_not_confirm(
            self, tmp_path):
        """A gateway that counted three matches as confirmation left them
        in this file. Read again, they are agreement."""
        path = tmp_path / "cnde_trust.json"
        path.write_text(
            '{"attested": {}, "compared": {"software": "V3.9.8", "keys": '
            '{"joint_torque": {"matches": 3, "mismatches": 0}}}}')
        t = cnde.CndeTrust(path)
        assert t.level(None, "joint_torque") == frames.DOCUMENTED
        assert t.agrees(None, "joint_torque")

    def test_a_contradiction_survives_a_restart_too(self, tmp_path):
        """Otherwise a reading the gateway reads wrongly would be back on
        the screen after every restart, until the next three
        comparisons."""
        path = tmp_path / "cnde_trust.json"
        t = cnde.CndeTrust(path)
        for _ in range(3):
            t.compare(None, "joint_torque", False, detail="test")
        assert cnde.CndeTrust(path).level(None, "joint_torque") == (
            frames.CONTRADICTED)

    def test_another_robot_software_starts_from_nothing(self, tmp_path):
        """What was compared on one robot software says nothing about the
        next: a named field keeps its name through an update, and what it
        holds need not."""
        path = tmp_path / "cnde_trust.json"
        t = cnde.CndeTrust(path)
        t.set_software(None, "V3.9.8")
        for _ in range(3):
            t.compare(None, "joint_torque", True)
        same = cnde.CndeTrust(path)
        same.set_software(None, "V3.9.8")
        assert same.agrees(None, "joint_torque")
        other = cnde.CndeTrust(path)
        other.set_software(None, "V4.0.2")
        assert not other.agrees(None, "joint_torque")
        # ... and that is on disk as well.
        assert not cnde.CndeTrust(path).agrees(None, "joint_torque")

    def test_a_software_nobody_could_read_changes_nothing(self, tmp_path):
        path = tmp_path / "cnde_trust.json"
        t = cnde.CndeTrust(path)
        t.set_software(None, "V3.9.8")
        for _ in range(3):
            t.compare(None, "joint_torque", True)
        t.set_software(None, None)
        t.set_software(None, "")
        assert t.agrees(None, "joint_torque")

    def test_an_older_file_is_still_read(self, tmp_path):
        """A file from before comparisons were kept holds attestations
        only."""
        path = tmp_path / "cnde_trust.json"
        path.write_text('{"attested": {"ft": {"by": "someone", '
                        '"note": "pushed the tool", "at": 1.0}}}')
        t = cnde.CndeTrust(path)
        assert t.level(None, "ft") == frames.CONFIRMED
        assert t.level(None, "joint_torque") == frames.DOCUMENTED
        t.set_software(None, "V3.9.8")
        assert cnde.CndeTrust(path).level(None, "ft") == frames.CONFIRMED

    def test_forgetting_a_field_forgets_its_matches(self, tmp_path):
        path = tmp_path / "cnde_trust.json"
        t = cnde.CndeTrust(path)
        for _ in range(3):
            t.compare(None, "joint_torque", True)
        t.forget(None, "joint_torque")
        assert not t.agrees(None, "joint_torque")
        assert not cnde.CndeTrust(path).agrees(None, "joint_torque")

    def test_the_evidence_says_how_far_it_is(self):
        t = cnde.CndeTrust()
        t.compare(None, "joint_torque", True, detail="first")
        e = t.evidence()
        assert e["compared"]["joint_torque"]["matches"] == 1
        assert e["compared"]["joint_torque"]["agrees_at"] == (
            trust_mod.MATCHES_TO_CONFIRM)
        assert "confirms_at" not in e["compared"]["joint_torque"]
        assert e["keys"]["joint_torque"]["detail"] == "first"


class TestTheFrameOn8083:
    """The store for the 8083 frame, where a match with the RPC confirms
    every other field."""

    def test_matches_never_confirm_joint_torque(self):
        t = trust_mod.FieldTrust()
        for _ in range(10):
            t.compare(657, "joint_torque", True, detail="test")
        assert t.level(657, "joint_torque") == frames.DOCUMENTED
        assert not t.trusted(657, "joint_torque")
        assert t.agrees(657, "joint_torque")

    def test_two_matches_are_not_yet_agreement(self):
        t = trust_mod.FieldTrust()
        for _ in range(trust_mod.MATCHES_TO_CONFIRM - 1):
            t.compare(657, "joint_torque", True)
        assert not t.agrees(657, "joint_torque")

    def test_matches_still_confirm_a_position(self):
        t = trust_mod.FieldTrust()
        for _ in range(trust_mod.MATCHES_TO_CONFIRM):
            t.compare(657, "joints", True)
        assert t.level(657, "joints") == frames.CONFIRMED

    def test_what_was_compared_on_site_is_agreement_and_not_trust(self):
        """The FR5's 433-byte frame: its joint torque matched
        GetJointTorques on site, and nobody compared either with a known
        torque. Its positions were compared with the RPC too, and what a
        position is was never in doubt."""
        t = trust_mod.FieldTrust()
        assert t.level(433, "joint_torque") == frames.DOCUMENTED
        assert not t.trusted(433, "joint_torque")
        assert t.agrees(433, "joint_torque")
        assert t.level(433, "joints") == frames.CHECKED
        assert frames.base_trust(433)["joint_torque"] == frames.DOCUMENTED

    def test_a_person_confirms_it_there_too(self):
        t = trust_mod.FieldTrust()
        t.attest(433, "joint_torque", "someone", "compared with a weight")
        assert t.level(433, "joint_torque") == frames.CONFIRMED

    def test_three_mismatches_in_a_row_contradict_it(self):
        t = trust_mod.FieldTrust()
        for _ in range(trust_mod.MISSES_TO_CONTRADICT):
            t.compare(433, "joint_torque", False)
        assert t.level(433, "joint_torque") == frames.CONTRADICTED
        assert not t.agrees(433, "joint_torque")

    def test_a_frame_that_did_not_match_on_site_stays_contradicted(self):
        t = trust_mod.FieldTrust()
        assert t.level(429, "joint_torque") == frames.CONTRADICTED
        assert not t.agrees(429, "joint_torque")

    def test_agreement_is_kept_on_disk(self, tmp_path):
        path = tmp_path / "telemetry_trust.json"
        t = trust_mod.FieldTrust(path)
        for _ in range(trust_mod.MATCHES_TO_CONFIRM):
            t.compare(657, "joint_torque", True)
        assert trust_mod.FieldTrust(path).agrees(657, "joint_torque")

    def test_a_field_this_layout_does_not_have_agrees_with_nothing(self):
        t = trust_mod.FieldTrust()
        assert not t.agrees(None, "joint_torque")
        assert not t.agrees(1234, "joint_torque")
        assert not t.agrees(657, "no_such_field")


# -------------------------------------------------- an older build, again
def _0_1_0a20_would_confirm_from_the_cnde_file(path) -> bool:
    """How 0.1.0a19 and 0.1.0a20 read cnde_trust.json: three kept matches
    of joint torque, short of three mismatches, were a confirmation."""
    kept = json.loads(path.read_text()).get("compared") or {}
    rec = (kept.get("keys") or {}).get("joint_torque") or {}
    return (int(rec.get("mismatches", 0)) < 3
            and int(rec.get("matches", 0)) >= 3)


def _0_1_0a20_would_confirm_from_the_8083_file(path, frame_len) -> bool:
    """How every build up to 0.1.0a20 read telemetry_trust.json: it takes
    the record's own fields, so they all have to be there, and three
    matches confirmed any field."""
    rec = json.loads(path.read_text())[str(frame_len)]["keys"]["joint_torque"]
    if rec["misses"] >= 3 or rec["mismatches"] >= 3:
        return False
    return bool(len(rec["followed"]) >= 2 or rec["matches"] >= 3
                or rec["attested"])


class TestWhatIsKeptDoesNotConfirmItForAnOlderBuild:
    """0.1.0a19 and 0.1.0a20 took three kept matches of joint torque for a
    confirmation and showed the reading as N·m. This gateway counts a
    match from a smaller reading than they did (an FR20 at rest reads 2.4
    on joint 2, which they never counted), so after a minute on such an
    arm its file holds three. Whoever goes back to one of those builds on
    the same data directory, to undo an install for one, must not get a
    confirmed joint torque out of that."""

    def test_the_cnde_file(self, tmp_path):
        path = tmp_path / "cnde_trust.json"
        t = cnde.CndeTrust(path)
        t.set_software(None, "V3.9.8")
        for _ in range(trust_mod.MATCHES_TO_CONFIRM + 2):
            t.compare(None, "joint_torque", True)
        assert t.agrees(None, "joint_torque")
        assert not _0_1_0a20_would_confirm_from_the_cnde_file(path)
        # ... and this gateway still reads its own file.
        assert cnde.CndeTrust(path).agrees(None, "joint_torque")

    def test_the_cnde_file_after_a_contradiction_that_was_made_up_for(
            self, tmp_path):
        path = tmp_path / "cnde_trust.json"
        t = cnde.CndeTrust(path)
        for _ in range(3):
            t.compare(None, "joint_torque", False)
        for _ in range(3):
            t.compare(None, "joint_torque", True)
        assert t.agrees(None, "joint_torque")
        assert not _0_1_0a20_would_confirm_from_the_cnde_file(path)

    def test_the_8083_file(self, tmp_path):
        path = tmp_path / "telemetry_trust.json"
        t = trust_mod.FieldTrust(path)
        for _ in range(trust_mod.MATCHES_TO_CONFIRM + 2):
            t.compare(657, "joint_torque", True)
        assert t.agrees(657, "joint_torque")
        assert not _0_1_0a20_would_confirm_from_the_8083_file(path, 657)
        # ... and this gateway still reads its own file.
        again = trust_mod.FieldTrust(path)
        assert again.agrees(657, "joint_torque")
        assert again.level(657, "joint_torque") == frames.DOCUMENTED

    def test_a_contradiction_is_still_one_for_an_older_build(self, tmp_path):
        """Three mismatches in a row hide the reading. That is the careful
        direction, and an older build should keep it."""
        path = tmp_path / "telemetry_trust.json"
        t = trust_mod.FieldTrust(path)
        for _ in range(3):
            t.compare(657, "joint_torque", False)
        rec = json.loads(path.read_text())["657"]["keys"]["joint_torque"]
        assert rec["mismatches"] == 3

        path = tmp_path / "cnde_trust.json"
        c = cnde.CndeTrust(path)
        for _ in range(3):
            c.compare(None, "joint_torque", False)
        rec = json.loads(path.read_text())["compared"]["keys"]["joint_torque"]
        assert rec["mismatches"] == 3

    def test_a_position_is_kept_as_it_always_was(self, tmp_path):
        """A match with the RPC is proof of a position, in every build."""
        path = tmp_path / "telemetry_trust.json"
        t = trust_mod.FieldTrust(path)
        for _ in range(trust_mod.MATCHES_TO_CONFIRM):
            t.compare(657, "joints", True)
        rec = json.loads(path.read_text())["657"]["keys"]["joints"]
        assert rec["matches"] == trust_mod.MATCHES_TO_CONFIRM
        assert "agreed" not in rec
        assert trust_mod.FieldTrust(path).level(657, "joints") == (
            frames.CONFIRMED)

    def test_matches_an_older_build_left_in_the_8083_file_are_agreement(
            self, tmp_path):
        path = tmp_path / "telemetry_trust.json"
        path.write_text(json.dumps({"657": {"software": "V3.9.8", "keys": {
            "joint_torque": {"followed": {}, "misses": 0, "matches": 3,
                             "mismatches": 0, "attested": None,
                             "last": None}}}}))
        t = trust_mod.FieldTrust(path)
        assert t.agrees(657, "joint_torque")
        assert t.level(657, "joint_torque") == frames.DOCUMENTED

    def test_the_count_goes_on_from_what_either_build_left(self, tmp_path):
        """An older build that ran in between keeps what it does not know
        in the record and adds its own matches. Both are agreement."""
        path = tmp_path / "telemetry_trust.json"
        path.write_text(json.dumps({"657": {"software": "V3.9.8", "keys": {
            "joint_torque": {"followed": {}, "misses": 0, "matches": 1,
                             "mismatches": 0, "attested": None,
                             "last": None, "agreed": 1}}}}))
        t = trust_mod.FieldTrust(path)
        assert not t.agrees(657, "joint_torque")
        t.compare(657, "joint_torque", True)
        assert t.agrees(657, "joint_torque")
        assert not _0_1_0a20_would_confirm_from_the_8083_file(path, 657)

    def test_the_evidence_route_counts_as_before(self, tmp_path):
        """What the file calls it is the file's business: a caller of
        GET /telemetry/layout reads `matches`, on both sources."""
        t = trust_mod.FieldTrust(tmp_path / "telemetry_trust.json")
        c = cnde.CndeTrust(tmp_path / "cnde_trust.json")
        for _ in range(2):
            t.compare(657, "joint_torque", True)
            c.compare(None, "joint_torque", True)
        assert t.evidence(657)["keys"]["joint_torque"]["matches"] == 2
        assert "agreed" not in t.evidence(657)["keys"]["joint_torque"]
        assert c.evidence()["compared"]["joint_torque"]["matches"] == 2

    def test_a_file_with_something_else_in_the_count_is_still_read(
            self, tmp_path):
        path = tmp_path / "telemetry_trust.json"
        path.write_text(json.dumps({"657": {"software": "V3.9.8", "keys": {
            "joint_torque": {"followed": {}, "misses": 0, "matches": 0,
                             "mismatches": 0, "attested": None,
                             "last": None, "agreed": "three"}}}}))
        t = trust_mod.FieldTrust(path)
        assert not t.agrees(657, "joint_torque")
        assert t.level(657, "joint_torque") == frames.DOCUMENTED

        path = tmp_path / "cnde_trust.json"
        path.write_text('{"attested": {}, "compared": {"software": "V3.9.8", '
                        '"keys": {"joint_torque": {"agreed": "three"}}}}')
        c = cnde.CndeTrust(path)
        assert not c.agrees(None, "joint_torque")
        assert c.level(None, "joint_torque") == frames.DOCUMENTED


# ------------------------------------------------------------- the gateway
CNDE, FRAME_657, FRAME_433 = "cnde", "8083-657", "fr5-433"


def _fake(case):
    kw = {"jog_start_latency_s": 0.05, "transfer_port_delay_s": 0.05}
    if case == CNDE:
        return FakeController.for_release("v3.9.8", **kw)
    if case == FRAME_657:
        return FakeController.for_release("v3.9.8", has_cnde=False, **kw)
    return FakeController(frame_len=433, **kw)


def _gateway(fake, case, data_dir, **more):
    settings = {
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(data_dir),
        # The loop is on and takes its first turn in an hour: the test
        # takes each turn itself.
        "safety.cross_check_s": 3600,
        **more,
    }
    if case == CNDE:
        settings["robot.cnde_port"] = fake.cnde_port
        settings["robot.telemetry_source"] = "cnde"
    app_mod.create_app(config_mod.load(**settings))


def _reads(fake):
    """The times the controller was asked for its joint torques."""
    return [c for c in fake.calls if c[0] == "GetJointTorques"]


def _load(fake, torque=LOADED):
    fake.state.joint_torque = list(torque)
    assert _wait(lambda: (app_mod.telemetry.snapshot()
                          .get("joint_torque_unconfirmed") or [0, 0])[1]
                 == pytest.approx(torque[1], abs=1e-3))


# A turn the gateway could not take at that moment. Under load any turn can
# be one of these, and the next one is taken instead.
NOT_NOW = ("skipped: driver busy", "skipped: no fresh frame",
           "skipped: no new frame", "skipped: the controller did not answer")


def _turn(expect):
    """Take turns until one says `expect`, and return what it said. A turn
    that could not be taken just then is taken again; a turn that says
    anything else fails the test."""
    deadline = time.monotonic() + 8.0
    while True:
        out = app_mod._torque_check_once()
        if out.startswith(expect):
            return out
        assert out in NOT_NOW, out
        assert time.monotonic() < deadline, out
        time.sleep(0.03)


def _held_until(shows):
    """Inside the simulator's answer: hold it until the gateway's stream
    shows what the test just changed, as a controller does whose answer
    takes longer than a frame. Every frame after that one shows the change
    too, so the reading the gateway takes after the answer does.

    A stream slower than that makes the answer come too late on purpose:
    the gateway gives up on it (driver.BACKGROUND_TIMEOUT_S) and the turn
    is taken again."""
    if not _wait(shows, timeout=0.25):
        time.sleep(0.3)


def _turns(n, expect):
    """Take turns until `n` of them compared, and say what each said."""
    said = []
    deadline = time.monotonic() + 8.0
    while len(said) < n:
        assert time.monotonic() < deadline, said
        out = app_mod._torque_check_once()
        if out.startswith("compared"):
            assert out.startswith(expect), out
            said.append(out)
        else:
            time.sleep(0.03)
    return said


@pytest.fixture(params=[CNDE, FRAME_657])
def unconfirmed(request, tmp_path):
    """A gateway on a robot software whose joint torque nobody confirmed."""
    with _fake(request.param) as fake:
        fake.case = request.param
        time.sleep(0.15)
        _gateway(fake, request.param, tmp_path)
        with TestClient(app_mod.app) as c:
            app_mod.control._leases.clear()
            assert _wait(lambda: app_mod.telemetry.snapshot().get("fresh"))
            c.fake = fake
            yield c
            app_mod.control._leases.clear()


class TestTheGatewayComparesItAndTheLabelStays:
    def test_three_matches_are_agreement_and_confirm_nothing(
            self, unconfirmed):
        fake = unconfirmed.fake
        _load(fake)
        _turns(trust_mod.MATCHES_TO_CONFIRM, MATCHES)
        snap = app_mod.telemetry.snapshot()
        assert app_mod.telemetry.trust.agrees(snap.get("frame_len"),
                                              "joint_torque")
        # A frame later it is still what it was: shown under its own name,
        # and absent under the name that the metric, the recorder and the
        # ROS bridge read.
        time.sleep(0.3)
        snap = app_mod.telemetry.snapshot()
        assert snap["trust"]["joint_torque"] == frames.DOCUMENTED
        assert snap["joint_torque"] is None
        assert snap["joint_torque_unconfirmed"] == pytest.approx(
            LOADED, abs=1e-3)
        d = unconfirmed.get("/api/v1/sensors/joint_torques").json()
        assert d["trust"] == "documented"
        assert d["cross_checked_against"] == "GetJointTorques(1)"
        assert "holds the same number" in d["trust_note"]
        assert "not what it measures" in d["trust_note"]
        s = unconfirmed.get("/api/v1/robot/state").json()
        assert s["joint_torque_nm"] is None
        assert s["joint_torque_trust"] == "documented"

    def test_once_they_agree_the_controller_is_not_asked_again(
            self, unconfirmed):
        fake = unconfirmed.fake
        _load(fake)
        _turns(trust_mod.MATCHES_TO_CONFIRM, MATCHES)
        asked = len(_reads(fake))
        for _ in range(5):
            _turn(ALREADY)
        assert len(_reads(fake)) == asked

    def test_a_person_confirms_it_and_then_it_has_its_unit(
            self, unconfirmed):
        fake = unconfirmed.fake
        _load(fake)
        said = {"who": "someone at the cell",
                "note": "20 kg at 0.5 m on joint 3 read 98"}
        r = unconfirmed.post(
            "/api/v1/telemetry/trust/joint_torque/attest", json=said)
        assert r.status_code == 400
        # What attesting this reading claims, in the refusal itself.
        assert "known in N·m at the joint" in r.text
        r = unconfirmed.post(
            "/api/v1/telemetry/trust/joint_torque/attest",
            json={**said, "confirm": True})
        assert r.status_code == 200, r.text
        assert _wait(lambda: app_mod.telemetry.snapshot().get("joint_torque")
                     is not None)
        d = unconfirmed.get("/api/v1/sensors/joint_torques").json()
        assert d["trust"] == "confirmed" and d["trust_note"] is None
        s = unconfirmed.get("/api/v1/robot/state").json()
        assert s["joint_torque_nm"] == pytest.approx(LOADED, abs=1e-3)
        # Settled by a person: the controller is not asked about it.
        asked = len(_reads(fake))
        _turn(SETTLED)
        assert len(_reads(fake)) == asked

    def test_each_turn_asks_once_with_the_argument_that_answered_on_site(
            self, unconfirmed):
        fake = unconfirmed.fake
        _load(fake)
        before = len(_reads(fake))
        _turns(1, MATCHES)
        asked = _reads(fake)[before:]
        assert asked and all(c[1] == (1,) for c in asked)

    def test_numbers_near_zero_are_asked_about_once_in_one_pose(
            self, unconfirmed):
        """The simulator's own torques: the largest is 0.53. They agree,
        and that says nothing about scale or order. Asking again in the
        same pose would say the same, so the gateway waits until the arm
        stands somewhere else."""
        fake = unconfirmed.fake
        before = len(_reads(fake))
        _turns(1, SAYS_NOTHING)
        for _ in range(5):
            _turn(SAME_POSE)
        assert len(_reads(fake)) == before + 1
        snap = app_mod.telemetry.snapshot()
        assert snap["trust"]["joint_torque"] == frames.DOCUMENTED
        assert not app_mod.telemetry.trust.agrees(snap.get("frame_len"),
                                                  "joint_torque")
        # Another pose is another question.
        fake.state.joints[1] += 5.0
        assert _wait(lambda: abs(app_mod.telemetry.snapshot()["raw_joints"][1]
                                 - fake.state.joints[1]) < 0.01)
        _turns(1, SAYS_NOTHING)
        assert len(_reads(fake)) == before + 2

    def test_an_answer_that_is_neither_settles_nothing(self, unconfirmed):
        """A quarter off: not the same, and not so far apart that the
        gateway must be reading something else. The reading stays, no
        agreement is recorded, and the same pose is not asked about
        twice."""
        fake = unconfirmed.fake
        funcs = fake._rpc.funcs
        real = funcs["GetJointTorques"]
        funcs["GetJointTorques"] = lambda *a: [
            0, *[t * 1.25 for t in real(*a)[1:]]]
        _load(fake)
        before = len(_reads(fake))
        said = _turns(1, NEITHER)
        assert "joint 2" in said[0]
        for _ in range(3):
            _turn(SAME_POSE)
        assert len(_reads(fake)) == before + 1
        snap = app_mod.telemetry.snapshot()
        assert snap["trust"]["joint_torque"] == frames.DOCUMENTED
        assert snap["joint_torque_unconfirmed"] is not None
        assert not app_mod.telemetry.trust.agrees(snap.get("frame_len"),
                                                  "joint_torque")

    def test_another_scale_is_found_out_and_the_reading_goes(
            self, unconfirmed):
        """A stream a thousand times the controller's answer."""
        fake = unconfirmed.fake
        funcs = fake._rpc.funcs
        real = funcs["GetJointTorques"]
        funcs["GetJointTorques"] = lambda *a: [
            0, *[t / 1000 for t in real(*a)[1:]]]
        _load(fake, [t * 1000 for t in LOADED])
        said = _turns(trust_mod.MISSES_TO_CONTRADICT, NO_MATCH)
        assert "controller" in said[-1]
        assert _wait(lambda: app_mod.telemetry.snapshot()["trust"][
            "joint_torque"] == frames.CONTRADICTED)
        assert _wait(lambda: app_mod.telemetry.snapshot().get(
            "joint_torque_unconfirmed") is None)
        assert app_mod.telemetry.snapshot()["joint_torque"] is None
        r = unconfirmed.get("/api/v1/sensors/joint_torques")
        assert r.status_code == 503 and "did not match" in r.text
        # Both readings are in the evidence, for whoever corrects it.
        layout = unconfirmed.get("/api/v1/telemetry/layout").json()
        assert "-82500" in str(layout["evidence"])
        assert "-82.5" in str(layout["evidence"])
        # Contradicted is settled: the controller is not asked again.
        asked = len(_reads(fake))
        _turn(SETTLED)
        assert len(_reads(fake)) == asked

    def test_it_is_not_asked_while_a_program_runs(self, unconfirmed):
        fake = unconfirmed.fake
        _load(fake)
        fake.state.program_state = 2
        if fake.case == CNDE:
            assert _wait(lambda: app_mod.telemetry.snapshot()[
                "program_state"] == 2)
        else:
            assert _wait(lambda: app_mod.telemetry.snapshot().get(
                "raw_program_state") == 2)
        asked = len(_reads(fake))
        _turn("skipped: a program is running")
        assert len(_reads(fake)) == asked

    def test_a_controller_that_does_not_know_the_call_is_asked_once(
            self, unconfirmed):
        """Whether a 3.9 controller answers GetJointTorques is not known.
        One that does not says so with a fault, and that is an answer: the
        gateway does not ask again, and says that only a person can
        confirm the reading."""
        fake = unconfirmed.fake
        _load(fake)
        asked = []
        funcs = fake._rpc.funcs
        del funcs["GetJointTorques"]
        real = fake._rpc._dispatch

        def noting(method, params):
            if method == "GetJointTorques":
                asked.append(params)
            return real(method, params)

        fake._rpc._dispatch = noting
        for _ in range(6):
            _turn("skipped: this controller does not answer GetJointTorques")
        assert len(asked) == 1
        assert app_mod.telemetry.snapshot()["trust"]["joint_torque"] == (
            frames.DOCUMENTED)
        note = unconfirmed.get("/api/v1/sensors/joint_torques").json()[
            "trust_note"]
        assert "does not answer GetJointTorques" in note
        assert "/api/v1/telemetry/trust/joint_torque/attest" in note

    def test_the_note_says_what_a_comparison_shows_and_who_confirms(
            self, unconfirmed):
        note = unconfirmed.get("/api/v1/sensors/joint_torques").json()[
            "trust_note"]
        assert "compares it with the controller's own answer" in note
        assert "not what it measures" in note
        assert "/api/v1/telemetry/trust/joint_torque/attest" in note
        # What a person has to have done before attesting.
        assert "known in N·m at the joint" in note
        # No promise that the gateway will take the label off by itself.
        assert "confirms it after" not in note

    def test_an_arm_that_moves_is_not_compared(self, unconfirmed):
        fake = unconfirmed.fake
        _load(fake)
        funcs = fake._rpc.funcs
        real = funcs["GetJointTorques"]

        def moving(*a):
            fake.state.joints[0] += 1.0
            to = fake.state.joints[0]
            _held_until(lambda: abs(
                app_mod.telemetry.snapshot()["raw_joints"][0] - to) < 0.01)
            return real(*a)

        funcs["GetJointTorques"] = moving
        _turn("skipped: the arm is moving")
        assert app_mod.telemetry.snapshot()["trust"]["joint_torque"] == (
            frames.DOCUMENTED)

    def test_a_torque_that_moves_is_not_compared(self, unconfirmed):
        """The arm is still and the load on it changes: someone leans on
        it, or it has just stopped. No evidence either way."""
        fake = unconfirmed.fake
        _load(fake)
        funcs = fake._rpc.funcs
        real = funcs["GetJointTorques"]

        def leaning(*a):
            answer = real(*a)
            # Half as much again each time, so that a turn taken twice
            # still finds a change the comparison counts.
            fake.state.joint_torque[1] *= 1.5
            to = fake.state.joint_torque[1]
            _held_until(lambda: abs(
                app_mod.telemetry.snapshot()["joint_torque_unconfirmed"][1]
                - to) < 0.01)
            return answer

        funcs["GetJointTorques"] = leaning
        _turn("skipped: the joint torque is not steady")

    @pytest.mark.parametrize("answer", [
        [0, 1.0, 2.0, 3.0],
        [0, 1.0, 2.0, 3.0, 4.0, 5.0, float("nan")],
    ], ids=["too few", "not a number"])
    def test_an_answer_that_is_not_six_numbers_is_no_evidence(
            self, unconfirmed, answer, monkeypatch):
        fake = unconfirmed.fake
        _load(fake)
        # NaN cannot cross the simulator's XML-RPC, so the answer is put
        # where the driver hands it on.
        real = app_mod.driver._call

        def call(method, *a, **k):
            if method == "GetJointTorques":
                return answer
            return real(method, *a, **k)

        monkeypatch.setattr(app_mod.driver, "_call", call)
        for _ in range(4):
            _turn("skipped: the controller's answer is not six finite "
                  "numbers")
        assert app_mod.telemetry.snapshot()["trust"]["joint_torque"] == (
            frames.DOCUMENTED)

    def test_an_error_code_is_no_evidence_and_is_asked_again(
            self, unconfirmed):
        """Many getters answer an error code only because the controller
        is faulted. That is not "no such call"."""
        fake = unconfirmed.fake
        _load(fake)
        funcs = fake._rpc.funcs
        real = funcs["GetJointTorques"]
        funcs["GetJointTorques"] = lambda *a: [14]
        _turn("skipped: the controller did not answer")
        assert app_mod.torque_asked.unanswered is None
        funcs["GetJointTorques"] = real
        _turns(1, MATCHES)

    def test_a_question_ended_for_a_stop_is_no_evidence_and_says_so(
            self, unconfirmed, monkeypatch):
        """A stop that arrives while the question is on the wire ends it
        (the driver's GivenUp). The controller was not given the time to
        answer, so the turn does not say that it did not."""
        fake = unconfirmed.fake
        _load(fake)
        real = app_mod.driver._call

        def call(method, *a, **k):
            if method == "GetJointTorques":
                raise driver_mod.GivenUp(
                    "GetJointTorques: given up after 0.02 s on the wire: a "
                    "stop was waiting for the link")
            return real(method, *a, **k)

        monkeypatch.setattr(app_mod.driver, "_call", call)
        _turn("skipped: a stop was waiting for the link")
        assert app_mod.torque_asked.unanswered is None
        monkeypatch.setattr(app_mod.driver, "_call", real)
        _turns(1, MATCHES)


class TestTheSecondReadingComesAfterTheAnswer:
    """The gateway reads the stream, asks the controller, and reads the
    stream again, so that two readings stand on either side of the answer.
    A frame that came in while the controller was still working on its
    answer is not that second reading: the load can change after it and
    before the answer is made, and nothing would show it.

    The stream and the controller are scripted here, frame by frame, so
    that the order of things is the test's and not the machine's."""

    LEANT_ON = (LOADED[0], LOADED[1] - 20.0, *LOADED[2:])

    def _script(self, monkeypatch, then):
        """The stream shows LOADED, one more frame of LOADED comes in while
        the controller answers LOADED, and the first frame after the
        answer shows `then`."""
        base = app_mod.telemetry.snapshot()
        n = base["frames"]
        shows = [{"frames": n, "joint_torque_unconfirmed": list(LOADED)},
                 {"frames": n + 1, "joint_torque_unconfirmed": list(LOADED)},
                 {"frames": n + 2, "joint_torque_unconfirmed": list(then)}]
        at = {"frame": 0}

        def snapshot():
            shown = {**base, "fresh": True, **shows[at["frame"]]}
            if at["frame"] == 1:
                at["frame"] = 2     # whoever looks again sees the next one
            return shown

        def call(method, *a, **kw):
            assert method == "GetJointTorques", method
            at["frame"] = 1         # it comes in while the controller works
            return [0, *LOADED]

        monkeypatch.setattr(app_mod.telemetry, "snapshot", snapshot)
        monkeypatch.setattr(app_mod.driver, "_call", call)
        monkeypatch.setattr(app_mod.driver, "busy", lambda: False)
        return base["frame_len"]

    @staticmethod
    def _counted(frame_len):
        """The matches and mismatches on record for joint torque. The two
        stores keep them in different places."""
        ev = app_mod.telemetry.trust.evidence(frame_len)
        rec = ev.get("compared", ev.get("keys", {})).get("joint_torque", {})
        return rec.get("matches", 0), rec.get("mismatches", 0)

    def test_a_frame_from_during_the_call_is_not_the_second_reading(
            self, unconfirmed, monkeypatch):
        _load(unconfirmed.fake)
        frame_len = self._script(monkeypatch, then=self.LEANT_ON)
        out = app_mod._torque_check_once()
        assert out.startswith("skipped: the joint torque is not steady"), out
        assert self._counted(frame_len) == (0, 0)

    def test_a_steady_reading_after_the_answer_still_matches(
            self, unconfirmed, monkeypatch):
        _load(unconfirmed.fake)
        frame_len = self._script(monkeypatch, then=LOADED)
        out = app_mod._torque_check_once()
        assert out.startswith(MATCHES), out
        assert self._counted(frame_len) == (1, 0)


class TestItNeverHoldsUpAStop:
    """The same discipline as the position check
    (tests/test_stop_is_never_held_up.py): ask only if the link is free at
    that moment, and with the short timeout of the loops nobody waits on."""

    def test_it_asks_with_the_short_timeout(self, unconfirmed, monkeypatch):
        fake = unconfirmed.fake
        _load(fake)
        carried = []
        driver = app_mod.driver
        real = driver._rpc

        class Noting:
            def __getattr__(self, name):
                fn = getattr(real, name)

                def call(*a):
                    if name == "GetJointTorques":
                        carried.append(driver._transport.call_timeout)
                    return fn(*a)
                return call

        monkeypatch.setattr(driver, "_rpc", Noting())
        _turns(1, MATCHES)
        assert carried
        assert set(carried) == {driver_mod.BACKGROUND_TIMEOUT_S}

    def test_it_does_not_wait_for_the_link(self, unconfirmed, monkeypatch):
        """The turn is taken on this thread, and only what this thread asks
        of the link is the check's own. This gateway is a whole one: its
        start-up reads (the arm model's comparison, the capability probe)
        run on a thread of their own and wait for the link as any call
        does. Counted in, they failed this test by chance: 12 of 80 runs
        with eight test processes at work."""
        fake = unconfirmed.fake
        _load(fake)
        lock = app_mod.driver._lock
        waits = []
        acquire = lock.acquire
        here = threading.get_ident()

        def noting(*, priority=False, timeout=None):
            if threading.get_ident() == here:
                waits.append(timeout)
            return acquire(priority=priority, timeout=timeout)

        monkeypatch.setattr(lock, "acquire", noting)
        _turns(1, MATCHES)
        assert waits and set(waits) == {0}

    def test_a_busy_link_is_left_alone(self, unconfirmed, monkeypatch):
        fake = unconfirmed.fake
        _load(fake)
        asked = len(_reads(fake))
        monkeypatch.setattr(app_mod.driver, "busy", lambda: True)
        for _ in range(3):
            _turn("skipped: driver busy")
        assert len(_reads(fake)) == asked


class TestWhereThereIsNothingToCompare:
    def test_a_reading_compared_on_site_is_never_asked_about(self, tmp_path):
        """The FR5's 433-byte frame: compared with GetJointTorques on
        site. Its controller gets no call from this, and its reading is
        shown as every other one is: as reported, unconfirmed."""
        with _fake(FRAME_433) as fake:
            time.sleep(0.15)
            _gateway(fake, FRAME_433, tmp_path)
            with TestClient(app_mod.app) as c:
                assert _wait(lambda: app_mod.telemetry.snapshot().get(
                    "fresh"))
                fake.state.joint_torque = list(LOADED)
                for _ in range(5):
                    _turn(ALREADY)
                assert _reads(fake) == []
                assert _wait(lambda: (app_mod.telemetry.snapshot().get(
                    "joint_torque_unconfirmed") or [0, 0])[1]
                    == pytest.approx(LOADED[1], abs=1e-3))
                snap = app_mod.telemetry.snapshot()
                assert snap["joint_torque"] is None
                assert snap["trust"]["joint_torque"] == frames.DOCUMENTED
                d = c.get("/api/v1/sensors/joint_torques").json()
                assert d["trust"] == "documented"
                assert d["cross_checked_against"] == "GetJointTorques(1)"

    def test_a_reading_already_contradicted_is_never_asked_about(
            self, tmp_path):
        """The 429-byte frame, where joint torque did not match on site."""
        kw = {"jog_start_latency_s": 0.05, "transfer_port_delay_s": 0.05}
        with FakeController(frame_len=429, **kw) as fake:
            time.sleep(0.15)
            _gateway(fake, "fr20-429", tmp_path)
            with TestClient(app_mod.app):
                assert _wait(lambda: app_mod.telemetry.snapshot().get(
                    "fresh"))
                _turn(SETTLED)
                assert _reads(fake) == []


class TestTheLoopTakesTheTurns:
    def test_a_loaded_arm_is_compared_with_nobody_asking(self, tmp_path):
        with _fake(CNDE) as fake:
            time.sleep(0.15)
            fake.state.joint_torque = list(LOADED)
            _gateway(fake, CNDE, tmp_path, **{"safety.cross_check_s": 0.1})
            with TestClient(app_mod.app):
                assert _wait(lambda: app_mod.telemetry.trust.agrees(
                    None, "joint_torque"), timeout=10.0), (
                    app_mod.torque_asked.last)
                # ... and then the loop leaves the controller alone.
                asked = len(_reads(fake))
                time.sleep(0.5)
                assert len(_reads(fake)) == asked
                snap = app_mod.telemetry.snapshot()
                assert snap["trust"]["joint_torque"] == frames.DOCUMENTED
                assert snap["joint_torque"] is None

    def test_with_the_comparisons_off_nothing_is_asked(self, tmp_path):
        with _fake(CNDE) as fake:
            time.sleep(0.15)
            fake.state.joint_torque = list(LOADED)
            _gateway(fake, CNDE, tmp_path, **{"safety.cross_check_s": 0})
            with TestClient(app_mod.app) as c:
                assert _wait(lambda: app_mod.telemetry.snapshot().get(
                    "fresh"))
                time.sleep(0.5)
                assert _reads(fake) == []
                note = c.get("/api/v1/sensors/joint_torques").json()[
                    "trust_note"]
                # No promise of a comparison that is switched off.
                assert "compares it" not in note
                assert "/api/v1/telemetry/trust/joint_torque/attest" in note


class TestWhatWasLearnedIsKept:
    def test_a_restart_does_not_ask_again(self, tmp_path):
        with _fake(CNDE) as fake:
            time.sleep(0.15)
            _gateway(fake, CNDE, tmp_path)
            with TestClient(app_mod.app):
                assert _wait(lambda: app_mod.telemetry.snapshot().get(
                    "fresh"))
                _load(fake)
                _turns(trust_mod.MATCHES_TO_CONFIRM, MATCHES)
            asked = len(_reads(fake))
            _gateway(fake, CNDE, tmp_path)
            with TestClient(app_mod.app):
                assert _wait(lambda: app_mod.telemetry.snapshot().get(
                    "joint_torque_unconfirmed") is not None)
                _turn(ALREADY)
            assert len(_reads(fake)) == asked

    def test_the_named_source_is_tied_to_the_robot_software(self, tmp_path):
        """What ties 8083 evidence to a firmware did not reach the CNDE
        store: it asked for a frame length, and CNDE has none."""
        with _fake(CNDE) as fake:
            time.sleep(0.15)
            _gateway(fake, CNDE, tmp_path)
            with TestClient(app_mod.app):
                assert _wait(lambda: app_mod.telemetry.snapshot().get(
                    "fresh"))
                app_mod.driver.version()
                assert app_mod.driver.software
                seen = []
                real = app_mod.telemetry.trust.set_software

                def noting(n, software):
                    seen.append(software)
                    return real(n, software)

                app_mod.telemetry.trust.set_software = noting
                tie_frame_to_firmware(app_mod.driver, app_mod.telemetry)
                assert seen == [app_mod.driver.software]

    def test_a_new_controller_is_asked_afresh(self, tmp_path):
        """"Does not answer GetJointTorques" is a fact about one
        controller. A gateway pointed at another one asks it."""
        with _fake(CNDE) as fake:
            time.sleep(0.15)
            _gateway(fake, CNDE, tmp_path)
            with TestClient(app_mod.app):
                assert _wait(lambda: app_mod.telemetry.snapshot().get(
                    "fresh"))
                _load(fake)
                del fake._rpc.funcs["GetJointTorques"]
                _turn("skipped: this controller does not answer")
        with _fake(CNDE) as other:
            time.sleep(0.15)
            _gateway(other, CNDE, tmp_path / "other")
            with TestClient(app_mod.app):
                assert _wait(lambda: app_mod.telemetry.snapshot().get(
                    "fresh"))
                _load(other)
                _turns(1, MATCHES)


class TestTheCallIsOnTheGatewaysList:
    def test_the_gateways_own_calls_name_it(self):
        """tests/test_firmware.py holds the list to the source. This says
        why it is there."""
        assert GATEWAY_SENDS["GetJointTorques"] == ("1",)

    def test_the_simulator_counts_the_question(self):
        with _fake(CNDE) as fake:
            time.sleep(0.1)
            proxy = xmlrpc.client.ServerProxy(
                f"http://{fake.host}:{fake.rpc_port}/RPC2")
            answer = proxy.GetJointTorques(1)
            assert answer[0] == 0 and len(answer) == 7
            assert _reads(fake) == [("GetJointTorques", (1,))]


def test_the_thresholds_are_what_the_page_says():
    """docs/joint-torque.md names them."""
    assert (torque_check.SAME_WITHIN, torque_check.APART_FROM,
            torque_check.LOADED) == (0.10, 0.50, 1.0)
