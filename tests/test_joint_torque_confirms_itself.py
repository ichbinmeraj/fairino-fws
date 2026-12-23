"""A joint torque nobody has confirmed yet is compared with the
controller's own answer, and confirmed or contradicted by what comes back.

Where the status data carries joint torque that nothing has compared on
that robot software (CNDE, and the 657-byte frame on 8083), the gateway
shows it labelled "unconfirmed". The label went away only when a person
attested the field. The position in the same data is confirmed by the
gateway itself: it asks the controller over RPC while the arm is still and
counts the matches. This does the same for joint torque.

The question is GetJointTorques(1). It answered in N·m on robot software
3.8.1.1 and 3.8.5.1, on site; the vendor's Python SDK for robot software
3.7.6 to 4.0.2 does not send it, and whether a 3.9 controller answers it is
not known. So a controller that does not know
the call is asked once, and then only a person can confirm the reading.

What counts as evidence:

* a match only when a joint carries load. Six numbers near zero agree with
  six numbers near zero in any unit and any order;
* nothing while the reading itself is moving, so noise cannot contradict a
  reading that is right;
* three matches confirm, three mismatches in a row contradict, as for every
  other field (fws/trust.py).
"""
from __future__ import annotations

import math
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

# An arm holding itself out: the shoulder and the elbow carry it.
LOADED = [0.4, -82.5, 31.2, 4.1, -0.3, 0.05]
# The simulator's default: no joint carries anything to speak of.
RESTING = [-0.021, -0.529, -0.213, -0.0298, -0.0013, -0.007]

MATCHES = "compared: joint torque matches"
NO_MATCH = "compared: joint torque does NOT match"
SAYS_NOTHING = "compared: no joint carries load"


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

    def test_a_difference_within_tolerance_still_matches(self):
        # 1 N·m on a small joint, 10 % on a loaded one.
        near = [LOADED[0] + 0.9, LOADED[1] * 1.08, LOADED[2] * 0.93,
                LOADED[3] - 0.9, LOADED[4], LOADED[5]]
        assert torque_check.judge(LOADED, LOADED, near).kind == (
            torque_check.MATCH)

    def test_a_loaded_joint_that_is_further_off_does_not_match(self):
        off = list(LOADED)
        off[1] = LOADED[1] * 1.25
        v = torque_check.judge(LOADED, LOADED, off)
        assert v.kind == torque_check.MISMATCH
        assert "joint 2" in v.detail

    @pytest.mark.parametrize("factor", [1000.0, 0.001])
    def test_another_unit_does_not_match(self, factor):
        """The 8083 frame carries this quantity in milli-N·m. A stream in
        that unit beside an answer in N·m is the error to find."""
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
        # ... in any unit: a thousandth of nothing is nothing too.
        tiny = [t / 1000 for t in RESTING]
        assert torque_check.judge(tiny, tiny, RESTING).kind == (
            torque_check.UNLOADED)

    def test_one_loaded_joint_is_enough_to_say_something(self):
        one = [0.0, 0.0, torque_check.LOADED_NM, 0.0, 0.0, 0.0]
        assert torque_check.judge(one, one, one).kind == torque_check.MATCH
        below = [0.0, 0.0, torque_check.LOADED_NM - 0.01, 0.0, 0.0, 0.0]
        assert torque_check.judge(below, below, below).kind == (
            torque_check.UNLOADED)

    def test_a_reading_that_moves_is_not_compared(self):
        """Two frames bracket the controller's answer. If they differ by
        more than the tolerance, the answer between them proves nothing
        either way: noise must not contradict a reading that is right."""
        after = list(LOADED)
        after[1] = LOADED[1] - 12.0
        v = torque_check.judge(LOADED, after, LOADED)
        assert v.kind == torque_check.UNSTEADY
        assert "joint 2" in v.detail

    def test_an_answer_between_the_two_frames_matches(self):
        before, after = list(LOADED), list(LOADED)
        before[1], after[1] = -80.0, -84.0          # within 10 % of each other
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


# -------------------------------------------------- the CNDE trust store
class TestTheNamedSourceCountsMatches:
    def test_three_matches_confirm_joint_torque(self):
        t = cnde.CndeTrust()
        assert t.level(None, "joint_torque") == frames.DOCUMENTED
        for n in range(trust_mod.MATCHES_TO_CONFIRM):
            assert t.level(None, "joint_torque") == frames.DOCUMENTED, n
            t.compare(None, "joint_torque", True, detail="test")
        assert t.level(None, "joint_torque") == frames.CONFIRMED

    def test_a_match_that_says_nothing_is_not_counted(self):
        t = cnde.CndeTrust()
        for _ in range(10):
            t.compare(None, "joint_torque", True, informative=False)
        assert t.level(None, "joint_torque") == frames.DOCUMENTED

    def test_only_what_a_comparison_can_show_is_confirmed_by_one(self):
        """The force block follows a push on the tool and the E-stop a
        button. No comparison the gateway makes can stand in for that, so
        a match never confirms them, whoever reports it."""
        t = cnde.CndeTrust()
        for key in sorted(cnde.UNPROVEN - {"joint_torque"}):
            for _ in range(10):
                t.compare(None, key, True, detail="test")
            assert t.level(None, key) == frames.DOCUMENTED, key

    def test_three_mismatches_in_a_row_contradict_it_even_once_confirmed(
            self):
        t = cnde.CndeTrust()
        for _ in range(3):
            t.compare(None, "joint_torque", True)
        assert t.level(None, "joint_torque") == frames.CONFIRMED
        for _ in range(2):
            t.compare(None, "joint_torque", False)
        assert t.level(None, "joint_torque") == frames.CONFIRMED
        t.compare(None, "joint_torque", False)
        assert t.level(None, "joint_torque") == frames.CONTRADICTED

    def test_what_was_learned_survives_a_restart(self, tmp_path):
        path = tmp_path / "cnde_trust.json"
        t = cnde.CndeTrust(path)
        t.set_software(None, "V3.9.8")
        for _ in range(3):
            t.compare(None, "joint_torque", True)
        again = cnde.CndeTrust(path)
        assert again.level(None, "joint_torque") == frames.CONFIRMED

    def test_a_contradiction_survives_a_restart_too(self, tmp_path):
        """Otherwise a reading in the wrong unit would be back on the
        screen after every restart, until the next three comparisons."""
        path = tmp_path / "cnde_trust.json"
        t = cnde.CndeTrust(path)
        for _ in range(3):
            t.compare(None, "joint_torque", False, detail="test")
        assert cnde.CndeTrust(path).level(None, "joint_torque") == (
            frames.CONTRADICTED)

    def test_another_robot_software_starts_from_nothing(self, tmp_path):
        """Evidence about one robot software says nothing about the next:
        the unit of a named field can change with an update."""
        path = tmp_path / "cnde_trust.json"
        t = cnde.CndeTrust(path)
        t.set_software(None, "V3.9.8")
        for _ in range(3):
            t.compare(None, "joint_torque", True)
        same = cnde.CndeTrust(path)
        same.set_software(None, "V3.9.8")
        assert same.level(None, "joint_torque") == frames.CONFIRMED
        other = cnde.CndeTrust(path)
        other.set_software(None, "V4.0.2")
        assert other.level(None, "joint_torque") == frames.DOCUMENTED
        # ... and that is on disk as well.
        assert cnde.CndeTrust(path).level(None, "joint_torque") == (
            frames.DOCUMENTED)

    def test_a_software_nobody_could_read_changes_nothing(self, tmp_path):
        path = tmp_path / "cnde_trust.json"
        t = cnde.CndeTrust(path)
        t.set_software(None, "V3.9.8")
        for _ in range(3):
            t.compare(None, "joint_torque", True)
        t.set_software(None, None)
        t.set_software(None, "")
        assert t.level(None, "joint_torque") == frames.CONFIRMED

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
        assert t.level(None, "joint_torque") == frames.DOCUMENTED
        assert cnde.CndeTrust(path).level(None, "joint_torque") == (
            frames.DOCUMENTED)

    def test_the_evidence_says_how_far_it_is(self):
        t = cnde.CndeTrust()
        t.compare(None, "joint_torque", True, detail="first")
        e = t.evidence()
        assert e["compared"]["joint_torque"]["matches"] == 1
        assert e["keys"]["joint_torque"]["detail"] == "first"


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


class TestTheGatewayConfirmsItByItself:
    def test_three_matches_on_a_loaded_arm_take_the_label_off(
            self, unconfirmed):
        fake = unconfirmed.fake
        _load(fake)
        assert unconfirmed.get("/api/v1/sensors/joint_torques").json()[
            "trust"] == "documented"
        _turns(trust_mod.MATCHES_TO_CONFIRM, MATCHES)
        assert _wait(lambda: app_mod.telemetry.snapshot().get("joint_torque")
                     is not None)
        snap = app_mod.telemetry.snapshot()
        assert snap["trust"]["joint_torque"] == frames.CONFIRMED
        assert snap["joint_torque"] == pytest.approx(LOADED, abs=1e-3)
        assert snap["joint_torque_unconfirmed"] is None
        d = unconfirmed.get("/api/v1/sensors/joint_torques").json()
        assert d["trust"] == "confirmed" and d["trust_note"] is None
        s = unconfirmed.get("/api/v1/robot/state").json()
        assert s["joint_torque_nm"] == pytest.approx(LOADED, abs=1e-3)
        assert s["joint_torque_trust"] == "confirmed"

    def test_once_confirmed_the_controller_is_not_asked_again(
            self, unconfirmed):
        fake = unconfirmed.fake
        _load(fake)
        _turns(trust_mod.MATCHES_TO_CONFIRM, MATCHES)
        asked = len(_reads(fake))
        for _ in range(5):
            _turn("skipped: nothing to confirm")
        assert len(_reads(fake)) == asked

    def test_each_turn_asks_once_with_the_argument_that_answered_on_site(
            self, unconfirmed):
        fake = unconfirmed.fake
        _load(fake)
        before = len(_reads(fake))
        _turns(1, MATCHES)
        asked = _reads(fake)[before:]
        assert asked and all(c[1] == (1,) for c in asked)

    def test_an_arm_that_carries_nothing_proves_nothing(self, unconfirmed):
        """The simulator's own torques: the largest is half a newton
        metre. They agree, and that says nothing about unit or order."""
        said = _turns(5, SAYS_NOTHING)
        assert len(said) == 5
        assert app_mod.telemetry.snapshot()["trust"]["joint_torque"] == (
            frames.DOCUMENTED)

    def test_another_unit_is_found_out_and_the_reading_goes(
            self, unconfirmed):
        """The stream in milli-N·m beside an answer in N·m."""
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
        # Both readings are in the evidence, for whoever corrects the unit.
        layout = unconfirmed.get("/api/v1/telemetry/layout").json()
        assert "-82500" in str(layout["evidence"])
        assert "-82.5" in str(layout["evidence"])
        # Contradicted is settled: the controller is not asked again.
        asked = len(_reads(fake))
        _turn("skipped: nothing to confirm")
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

    def test_the_note_says_how_the_label_goes_away(self, unconfirmed):
        note = unconfirmed.get("/api/v1/sensors/joint_torques").json()[
            "trust_note"]
        assert "compares it with the controller's own answer" in note
        assert "/api/v1/telemetry/trust/joint_torque/attest" in note

    def test_an_arm_that_moves_is_not_compared(self, unconfirmed):
        fake = unconfirmed.fake
        _load(fake)
        funcs = fake._rpc.funcs
        real = funcs["GetJointTorques"]

        def moving(*a):
            fake.state.joints[0] += 1.0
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
            fake.state.joint_torque[1] -= 20.0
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


class TestWhereThereIsNothingToConfirm:
    def test_a_reading_checked_on_site_is_never_asked_about(self, tmp_path):
        """The FR5's 433-byte frame: compared on site. Its controller gets
        no new call from this."""
        with _fake(FRAME_433) as fake:
            time.sleep(0.15)
            _gateway(fake, FRAME_433, tmp_path)
            with TestClient(app_mod.app):
                assert _wait(lambda: app_mod.telemetry.snapshot().get(
                    "fresh"))
                fake.state.joint_torque = list(LOADED)
                for _ in range(5):
                    _turn("skipped: nothing to confirm")
                assert _reads(fake) == []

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
                _turn("skipped: nothing to confirm")
                assert _reads(fake) == []


class TestTheLoopTakesTheTurns:
    def test_a_loaded_arm_is_confirmed_with_nobody_asking(self, tmp_path):
        with _fake(CNDE) as fake:
            time.sleep(0.15)
            fake.state.joint_torque = list(LOADED)
            _gateway(fake, CNDE, tmp_path, **{"safety.cross_check_s": 0.1})
            with TestClient(app_mod.app):
                assert _wait(lambda: app_mod.telemetry.snapshot().get(
                    "joint_torque") is not None, timeout=10.0), (
                    app_mod.telemetry.snapshot().get("trust"))
                assert app_mod.telemetry.snapshot()["trust"][
                    "joint_torque"] == frames.CONFIRMED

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
                    "joint_torque") is not None)
                _turn("skipped: nothing to confirm")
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


def test_the_tolerances_are_what_the_page_says():
    """docs/control-and-safety.md names them."""
    assert (torque_check.TOL_NM, torque_check.TOL_REL,
            torque_check.LOADED_NM) == (1.0, 0.10, 5.0)
    assert math.isclose(torque_check.tolerance(-82.5), 8.25)
    assert torque_check.tolerance(0.3) == 1.0
