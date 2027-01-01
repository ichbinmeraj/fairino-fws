"""A question that got no answer is not a finding about a program.

The path check (fws/pathcheck.py) asks the controller for its soft limits,
for inverse kinematics of every move that goes to its pose, and for forward
kinematics of every joint move. It used to take whatever went wrong with a
kinematics question for an answer to it:

    inverse kinematics that got no answer made the target "unreachable: no
    inverse-kinematics solution", a failure, and a start was refused (409)
    with the advice to send it again with skip_validation;
    forward kinematics that got no answer left the joint move unchecked,
    which holds no start, and its joints were not held to the floor.

SEEN on an FR20 on robot software 3.9.8 (28 Dec 2026, gateway 0.1.0a25):
the check inside a start refused 2 of 94 targets of a program. The
gateway's log has the reason for each. To one GetInverseKin the controller
had answered "HTTP 408 Request Timeout". The other was a read that the
gateway had ended itself, for a stop. The same program passed all 94
targets twice about ten minutes later.

Now a question that gets no answer ends the check, and the route says that
the check was not made: 503, with what the question came to. Nothing is
counted as failed, nothing is left unchecked, and nothing goes on record
for a release. A start says that the program was not started. Where a stop
has run since the start was asked for, the answer is the one every command
gets that a stop overtook (409, overtaken_by_stop).

What the controller answers is a finding, as before: a pose it has no
solution for fails.

NOT KNOWN: why that controller answers a call with HTTP 408, and how often.
Everything here runs on the simulator, which answers a call with an HTTP
status when a test asks it to (FakeController.answer_with_http) and answers
one late (answer_late).
"""
from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import pathcheck
from fws.testing import kinematics

API = "/api/v1"

ARM = kinematics.arm("fr20")
TOOL = (0.0, 0.0, 128.0, 0.0, 0.0, 0.0)
LIMITS = [(-175.0, 175.0), (-265.0, 85.0), (-160.0, 160.0),
          (-265.0, 85.0), (-175.0, 175.0), (-175.0, 175.0)]

#: Two joint sets of a program of slow joint moves written for such an arm.
#: The tool is 747.6 mm above the base at the first and 475.0 mm at the
#: second.
LIFTED = [-160.0, -105.0, -90.0, -75.0, 90.0, 46.4]
LOWER = [-160.0, -120.0, -90.0, -60.0, 90.0, 46.4]

#: What follows the pose in a MoveJ line (29 arguments in all) and in a
#: MoveL line (33), the counts the simulator's upload check takes.
AFTER_MOVEJ = "1, 0, 3, 100, 100, 0, 0, 0, 0, -1, 0, 0, 0, 0, 0, 0, 0"
AFTER_MOVEL = ("1, 0, 3, 100, 100, -1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, "
               "0, 100, 0")

#: What the driver makes of a call that was answered with HTTP 408.
LOST = "the answer could not be read (HTTP 408 Request Timeout)"


class NoAnswer(Exception):
    """What a caller's kinematics raises when a question got no answer."""


def _numbers(values) -> str:
    return ", ".join(f"{v:.3f}" for v in values)


def movej(joints, pose) -> str:
    return f"MoveJ({_numbers([*joints, *pose])}, {AFTER_MOVEJ})\n"


def movel(joints, pose) -> str:
    return f"MoveL({_numbers([*joints, *pose])}, {AFTER_MOVEL})\n"


def forward(joints) -> list[float]:
    return ARM.forward(list(joints), tool=TOOL)


def inverse(pose) -> list[float]:
    return ARM.inverse(list(pose), reference=LIFTED, tool=TOOL)


def lost(*_):
    raise NoAnswer(f"GetInverseKin: {LOST}.")


def check(source: str, **more) -> dict:
    told = {"inverse_kin": inverse, "forward_kin": forward,
            "joint_limits": lambda: LIMITS, "not_answered": (NoAnswer,)}
    told.update(more)
    return pathcheck.validate(source, **told)


# ------------------------------------------------------------ the check

class TestTheCheck:
    def test_a_pose_nobody_solved_is_not_called_unreachable(self):
        with pytest.raises(NoAnswer, match="HTTP 408"):
            check(movel(LIFTED, forward(LIFTED)), inverse_kin=lost)

    def test_a_joint_move_nobody_compared_is_not_left_unchecked(self):
        with pytest.raises(NoAnswer, match="HTTP 408"):
            check(movej(LIFTED, forward(LIFTED)), forward_kin=lost)

    def test_nothing_more_is_asked_after_it(self):
        asked = []

        def once(pose):
            asked.append(list(pose))
            raise NoAnswer("no answer")

        three = movel(LIFTED, forward(LIFTED)) * 3
        with pytest.raises(NoAnswer):
            check(three, inverse_kin=once)
        assert len(asked) == 1

    def test_the_joints_of_such_a_line_were_not_held_to_the_floor(self):
        """The case that passed a start: the line's joints are under the
        floor and the pose beside them is above it. Forward kinematics is
        what shows the joints' height, and it got no answer."""
        line = movej(LOWER, forward(LIFTED))
        told = check(line, z_floor=575.0)
        assert told["failures"][0]["problems"][0] == (
            "at the joints in the line: Z 475.0 is below the configured "
            "floor 575.0")
        with pytest.raises(NoAnswer):
            check(line, z_floor=575.0, forward_kin=lost)

    def test_a_pose_the_controller_has_no_solution_for_still_fails(self):
        def none(pose):
            raise RuntimeError("GetInverseKin returned [112]")

        told = check(movel(LIFTED, forward(LIFTED)), inverse_kin=none)
        assert told["failed"] == 1
        assert told["failures"][0]["problems"] == [
            "unreachable: no inverse-kinematics solution (GetInverseKin "
            "returned [112])"]

    def test_forward_kinematics_the_controller_refuses_is_still_a_doubt(
            self):
        def refused(joints):
            raise RuntimeError("forward_kin: error 14")

        told = check(movej(LIFTED, forward(LIFTED)), forward_kin=refused)
        assert (told["failed"], told["unchecked"]) == (0, 1)
        assert "forward kinematics failed (forward_kin: error 14)" in (
            told["unchecked_detail"][0]["why"])

    def test_a_caller_that_names_no_such_error_is_answered_as_before(self):
        told = check(movel(LIFTED, forward(LIFTED)), inverse_kin=lost,
                     not_answered=())
        assert told["failed"] == 1

    def test_and_so_is_one_that_does_not_say(self):
        told = pathcheck.validate(
            movel(LIFTED, forward(LIFTED)), inverse_kin=lost,
            forward_kin=forward, joint_limits=lambda: LIMITS)
        assert told["failed"] == 1


# ---------------------------------------------------------- the gateway

def _until(pred, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return bool(pred())


@pytest.fixture
def client(fake, asked, tmp_path, monkeypatch):
    """A gateway on the simulator that asks the controller nothing by
    itself any more: its first sweep is over, and so is the comparison of
    its chain with the controller's forward kinematics, which it makes
    once on a thread of its own when it starts. A test here has the
    simulator lose the next GetForwardKin, and that has to be the one the
    path check sends."""
    compared = threading.Event()
    real = app_mod._learn_arm

    def learn(done=None):
        try:
            real(done)
        finally:
            compared.set()

    monkeypatch.setattr(app_mod, "_learn_arm", learn)
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    with TestClient(app_mod.app) as c:
        assert compared.wait(20), "the chain was never compared"
        app_mod.capabilities.probe()
        app_mod.control._leases.clear()
        assert _until(lambda: c.get(f"{API}/state").json().get("joints"))
        yield c
        app_mod.control._leases.clear()


def _place(client, j1: float = 10.0) -> tuple[list[float], list[float]]:
    """Joints `j1` degrees of joint 1 from where the simulated arm stands,
    and the tool's pose there by the controller's forward kinematics."""
    joints = client.get(f"{API}/state").json()["joints"]
    joints = [joints[0] + j1, *joints[1:]]
    r = client.post(f"{API}/motion/preview", json=joints)
    assert r.status_code == 200, r.text
    return joints, r.json()["tcp"]


def _put(client, source: str, name: str = "asked.lua") -> None:
    r = client.put(f"{API}/programs/{name}",
                   json={"content": source, "overwrite": True})
    assert r.status_code == 200, r.text


def _loaded(client, source: str, name: str = "asked.lua") -> None:
    _put(client, source, name)
    r = client.post(f"{API}/programs/{name}/load")
    assert r.status_code == 200, r.text


def _start(client):
    return client.post(f"{API}/execution/run", json={"confirm": True})


class TestACheckSomebodyAsksFor:
    def test_inverse_kinematics_that_got_no_answer_fails_no_target(
            self, client, fake):
        _put(client, movel(*_place(client)))
        fake.answer_with_http("GetInverseKin")
        r = client.post(f"{API}/programs/asked.lua/validate")
        assert r.status_code == 503, r.text
        assert fake.http_answers == [("GetInverseKin", 408)]
        told = r.json()["detail"]
        assert told.startswith("asked.lua was not checked: ")
        assert "got no answer" in told and f"GetInverseKin: {LOST}" in told

    def test_forward_kinematics_that_got_no_answer_leaves_no_line_unchecked(
            self, client, fake):
        _put(client, movej(*_place(client)))
        fake.answer_with_http("GetForwardKin")
        r = client.post(f"{API}/programs/asked.lua/validate")
        assert r.status_code == 503, r.text
        assert fake.http_answers == [("GetForwardKin", 408)]
        assert f"GetForwardKin: {LOST}" in r.json()["detail"]

    def test_soft_limits_that_got_no_answer_say_the_same(self, client, fake):
        _put(client, movel(*_place(client)))
        fake.answer_with_http("GetJointSoftLimitDeg")
        r = client.post(f"{API}/programs/asked.lua/validate")
        assert r.status_code == 503, r.text
        told = r.json()["detail"]
        assert told.startswith("asked.lua was not checked: ")
        assert f"GetJointSoftLimitDeg: {LOST}" in told

    def test_the_same_check_asked_again_is_made(self, client, fake):
        _put(client, movel(*_place(client)))
        fake.answer_with_http("GetInverseKin")
        assert client.post(
            f"{API}/programs/asked.lua/validate").status_code == 503
        r = client.post(f"{API}/programs/asked.lua/validate")
        assert r.status_code == 200, r.text
        assert (r.json()["passed"], r.json()["failed"]) == (1, 0)

    def test_a_pose_with_no_solution_is_still_a_failure(self, client):
        joints, pose = _place(client)
        out_of_reach = [pose[0] + 5000.0, *pose[1:]]
        _put(client, movel(joints, out_of_reach))
        r = client.post(f"{API}/programs/asked.lua/validate")
        assert r.status_code == 200, r.text
        assert r.json()["failed"] == 1
        assert r.json()["failures"][0]["problems"][0].startswith(
            "unreachable: no inverse-kinematics solution")


class TestAStart:
    def test_it_is_not_refused_for_a_target_nobody_solved(
            self, client, fake, asked):
        """What was seen: 409, "cannot be reached", and the advice to send
        the start again with skip_validation."""
        _loaded(client, movel(*_place(client)))
        del asked[:]
        fake.answer_with_http("GetInverseKin")
        r = _start(client)
        assert r.status_code == 503, r.text
        told = r.json()["detail"]
        assert told.startswith("/fruser/asked.lua was NOT started: ")
        assert "got no answer" in told and f"GetInverseKin: {LOST}" in told
        assert "skip_validation" not in told
        assert "ProgramRun" not in asked

    def test_it_does_not_go_out_past_a_joint_move_nobody_compared(
            self, client, fake, asked):
        """An unchecked line holds no start, so this one was sent."""
        _loaded(client, movej(*_place(client)))
        del asked[:]
        fake.answer_with_http("GetForwardKin")
        r = _start(client)
        assert r.status_code == 503, r.text
        told = r.json()["detail"]
        assert told.startswith("/fruser/asked.lua was NOT started: ")
        assert f"GetForwardKin: {LOST}" in told
        assert "ProgramRun" not in asked
        assert client.get(f"{API}/execution").json()["state"] == "stopped"

    def test_soft_limits_that_got_no_answer_say_what_was_not_done(
            self, client, fake, asked):
        _loaded(client, movel(*_place(client)))
        del asked[:]
        fake.answer_with_http("GetJointSoftLimitDeg")
        r = _start(client)
        assert r.status_code == 503, r.text
        told = r.json()["detail"]
        assert told.startswith("/fruser/asked.lua was NOT started: ")
        assert f"GetJointSoftLimitDeg: {LOST}" in told
        assert "ProgramRun" not in asked

    def test_a_text_that_was_not_read_back_says_what_was_not_done(
            self, client, fake, asked):
        """The check reads the program back first. That is a command to the
        controller, and where it is lost the start said "cannot validate"
        and not what became of the start."""
        _loaded(client, movel(*_place(client)))
        del asked[:]
        fake.answer_with_http("FileDownload")
        r = _start(client)
        assert r.status_code == 502, r.text
        assert r.json()["detail"].startswith(
            "/fruser/asked.lua was NOT started: its source could not be "
            "read back from the controller (FileDownload: ")
        assert "ProgramRun" not in asked

    def test_the_same_start_asked_again_goes_out(self, client, fake, asked):
        _loaded(client, movel(*_place(client)))
        fake.answer_with_http("GetInverseKin")
        assert _start(client).status_code == 503
        del asked[:]
        r = _start(client)
        assert r.status_code == 200, r.text
        assert r.json()["validation"]["passed"] == 1
        assert "ProgramRun" in asked

    def test_one_a_stop_overtook_in_its_check_is_answered_as_overtaken(
            self, client, fake, asked):
        """The other case that was seen: a stop arrived while the check
        had a question on the wire, and the gateway ended that read for
        it. The start is answered as every command is that a stop
        overtook, and is not sent."""
        _loaded(client, movel(*_place(client)))
        del asked[:]
        fake.answer_late("GetInverseKin", 3.0)
        box: list = []
        t = threading.Thread(target=lambda: box.append(_start(client)),
                             daemon=True)
        t.start()
        try:
            assert _until(lambda: fake.unanswered >= 1), "never on the wire"
            stop = client.post(f"{API}/motion/stop")
            assert stop.status_code == 200, stop.text
        finally:
            t.join(30)
        r = box[0]
        assert r.status_code == 409, r.text
        told = r.json()["detail"]
        assert told.get("code") == "overtaken_by_stop", told
        assert told["call"] == "ProgramRun"
        assert "ProgramRun" not in asked


class TestAGoTo:
    """A go-to writes a joint move of its own and has it checked, before
    the program is written and again on the copy the controller gives
    back."""

    @pytest.fixture
    def away_from_home(self, client, fake):
        """A pose `home` where the arm stands, go-to switched on, AUTO, and
        the arm then 20 degrees of joint 1 away from it."""
        assert client.post(f"{API}/poses/home/capture",
                           json={}).status_code == 201
        r = client.put(f"{API}/workflow/policy", json={
            "goto_enabled": True, "goto_max_speed_pct": 10,
            "home_pose": "home", "by": "Alex", "reason": "test setup",
            "confirm": True})
        assert r.status_code == 200, r.text
        r = client.put(f"{API}/robot/mode",
                       json={"mode": "auto", "confirm": True})
        assert r.status_code == 200, r.text
        fake.state.joints = [j + (20.0 if i == 0 else 0.0)
                             for i, j in enumerate(fake.state.joints)]
        time.sleep(0.3)

    def _go(self, client):
        return client.post(f"{API}/teach/goto",
                           json={"pose": "home", "confirm": True})

    def test_it_says_that_the_move_was_not_started(
            self, client, fake, asked, away_from_home):
        del asked[:]
        fake.answer_with_http("GetForwardKin")
        r = self._go(client)
        assert r.status_code == 503, r.text
        assert fake.http_answers == [("GetForwardKin", 408)]
        told = r.json()["detail"]
        assert told.startswith("the move to home was not started and "
                               "nothing was written to the controller: ")
        assert "got no answer" in told and f"GetForwardKin: {LOST}" in told
        assert not {"FileUpload", "ProgramLoad", "ProgramRun"} & set(asked)

    def test_after_the_program_is_written_it_says_that_too(
            self, client, fake, asked, away_from_home, monkeypatch):
        """The copy the controller gives back is checked again. The
        question that is lost here is the one of that second check."""
        inner = fake._rpc._dispatch

        def dispatch(method, params):
            if method == "FileUpload":
                fake.answer_with_http("GetForwardKin")
            return inner(method, params)

        monkeypatch.setattr(fake._rpc, "_dispatch", dispatch)
        del asked[:]
        r = self._go(client)
        assert r.status_code == 503, r.text
        assert fake.http_answers == [("GetForwardKin", 408)]
        assert r.json()["detail"].startswith(
            "the move to home was not started (fws_goto.lua was written to "
            "the controller and is not loaded): ")
        assert "FileUpload" in asked
        assert not {"ProgramLoad", "ProgramRun"} & set(asked)

    def test_the_same_go_to_asked_again_is_made(
            self, client, fake, asked, away_from_home):
        fake.answer_with_http("GetForwardKin")
        assert self._go(client).status_code == 503
        r = self._go(client)
        assert r.status_code == 200, r.text
        assert "ProgramRun" in asked


class TestTheRecordOfARelease:
    def test_a_check_that_was_not_made_is_not_on_record_as_failed(
            self, client, fake):
        _put(client, movel(*_place(client)), "job.lua")
        fake.answer_with_http("GetInverseKin")
        r = client.post(f"{API}/release/programs/job.lua/check")
        assert r.status_code == 503, r.text
        assert "job.lua was not checked: " in r.json()["detail"]
        kept = client.get(f"{API}/release/programs/job.lua").json()["record"]
        assert not (kept or {}).get("path"), kept

    def test_the_check_made_again_is_on_record_as_passed(self, client, fake):
        _put(client, movel(*_place(client)), "job.lua")
        fake.answer_with_http("GetInverseKin")
        assert client.post(
            f"{API}/release/programs/job.lua/check").status_code == 503
        r = client.post(f"{API}/release/programs/job.lua/check")
        assert r.status_code == 200, r.text
        assert r.json()["record"]["path"]["failed"] == 0
        assert r.json()["record"]["path"]["passed"] == 1
