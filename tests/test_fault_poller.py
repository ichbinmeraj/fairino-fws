"""The fault poller ends with the app it was started for.

It asks the controller for its fault code twice a second, on its own thread.
A call can still be out when the app ends: the controller is slow, or it
ignores connects and the call waits for its timeout. The rest of that turn
used to run when the call came back. By then the process may have built
another app (this suite does, for every test), and the turn wrote its result
into the one `_errors` record, asked that app's controller for its software
and raised edges on that app.
"""
from __future__ import annotations

import threading

import pytest

from fws import app as app_mod
from fws import faults
from fws.driver import LockBusy, TransportError


class _SlowController:
    """A driver whose fault read stays out until the test lets it return."""
    software = None

    def __init__(self, outcome):
        self.outcome = outcome
        self.asked = threading.Event()
        self.answer = threading.Event()

    def busy(self):
        return False

    def error_code(self, timeout_s=None):
        self.asked.set()
        assert self.answer.wait(5), "the test never let the call return"
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


class _NextApp:
    """What the process holds once another app has been built. Anything the
    old poller does to it is written down."""

    def __init__(self):
        self.touched: list[str] = []
        self._faulted = False

    def __getattr__(self, name):
        def record(*a, **kw):
            self.touched.append(name)
            return {}
        return record


@pytest.fixture
def late_poll(monkeypatch):
    """Run one poll whose call returns only after its app has ended and
    another has been built. Gives back what the old poller left behind."""
    def run(outcome):
        old = _SlowController(outcome)
        # Put back afterwards whatever the poller sets here.
        monkeypatch.setattr(faults, "CURRENT_SOFTWARE",
                            faults.CURRENT_SOFTWARE)
        monkeypatch.setattr(app_mod, "driver", old)
        monkeypatch.setattr(app_mod, "_errors", dict(app_mod._errors))
        done = threading.Event()
        poller = threading.Thread(target=app_mod._error_poller, args=(done,),
                                  daemon=True)
        poller.start()
        assert old.asked.wait(5), "the poller never asked"

        done.set()                                    # the app ends
        nxt = _NextApp()                              # the next one is built
        for name in ("driver", "telemetry", "edges", "records",
                     "fault_evidence", "recorder", "bus"):
            monkeypatch.setattr(app_mod, name, nxt)
        monkeypatch.setattr(
            app_mod, "tie_frame_to_firmware",
            lambda *a: nxt.touched.append("tie_frame_to_firmware"))
        record = {"main": 0, "sub": 0, "ok": True, "msg": None, "at": 123.0}
        monkeypatch.setattr(app_mod, "_errors", dict(record))

        old.answer.set()                              # the call comes back
        poller.join(5)
        assert not poller.is_alive(), "the poller did not end with its app"
        return nxt.touched, app_mod._errors, record
    return run


class TestACallStillOutWhenTheAppEnds:
    def test_an_answer_that_comes_late_is_dropped(self, late_poll):
        touched, errors, record = late_poll((0, 0))
        assert errors == record
        assert touched == []

    def test_a_fault_that_comes_late_raises_nothing_on_the_next_app(
            self, late_poll):
        """The worst case: a fault code read for the old app would be raised
        as a fault edge, with a recording and a log fetch, on the next one."""
        touched, errors, record = late_poll((1, 117))
        assert errors == record
        assert touched == []

    def test_a_failure_that_comes_late_is_dropped_too(self, late_poll):
        """This is the one seen in the suite: the call waits on a controller
        that ignores connects, the test ends, and the timeout is written into
        the next test's record as `ok: False`."""
        touched, errors, record = late_poll(
            TransportError("GetRobotErrorCode: transport error: timed out"))
        assert errors == record
        assert touched == []

    def test_a_turn_given_up_as_busy_is_dropped_too(self, late_poll):
        """The driver was free when the poller looked and taken when it
        called, so the call waited for its turn and gave up. Nothing was
        read. What the poller does at the end of every turn, the stream
        and program edges and the frame's tie to the firmware, went to the
        next app all the same."""
        touched, errors, record = late_poll(
            LockBusy("GetRobotErrorCode: not attempted -- the driver was "
                     "busy for 10.0 s with other calls."))
        assert errors == record
        assert touched == []


class TestAnAppThatEndsWhileItsAnswerIsHandled:
    def test_the_answer_is_handled_and_nothing_follows(self, monkeypatch):
        """The answer came in time, so it is handled to the end: its fault
        edge is raised. The end of the turn is not about that answer. It
        reads the stream's state anew and writes it to the edges, and by
        then those belong to whatever the process holds."""
        done = threading.Event()

        class EndsWhileHandled(_NextApp):
            def observe_fault(self, main, sub):       # records.observe_fault
                self.touched.append("observe_fault")
                done.set()                            # the app ends here

        seen = EndsWhileHandled()

        class Answers:
            software = None

            def busy(self):
                return False

            def error_code(self, timeout_s=None):
                return (0, 0)

        for name in ("telemetry", "edges", "records", "fault_evidence",
                     "recorder", "bus"):
            monkeypatch.setattr(app_mod, name, seen)
        monkeypatch.setattr(faults, "CURRENT_SOFTWARE",
                            faults.CURRENT_SOFTWARE)
        monkeypatch.setattr(app_mod, "driver", Answers())
        monkeypatch.setattr(app_mod, "_errors", dict(app_mod._errors))
        monkeypatch.setattr(
            app_mod, "tie_frame_to_firmware",
            lambda *a: seen.touched.append("tie_frame_to_firmware"))
        poller = threading.Thread(target=app_mod._error_poller, args=(done,),
                                  daemon=True)
        poller.start()
        poller.join(5)
        assert not poller.is_alive()
        after = seen.touched[seen.touched.index("observe_fault") + 1:]
        assert "fault" in after
        assert not {"stream", "program_state",
                    "tie_frame_to_firmware"} & set(after), after


class TestAnAppThatIsStillUp:
    def test_its_poll_is_recorded_as_before(self, monkeypatch):
        """The flag is looked at after the call, so a live app's turn must
        still write its answer and raise its edges."""
        done = threading.Event()
        seen = _NextApp()

        class Answers:
            software = None

            def busy(self):
                return False

            def error_code(self, timeout_s=None):
                return (0, 0)

        for name in ("telemetry", "edges", "records", "fault_evidence",
                     "recorder", "bus"):
            monkeypatch.setattr(app_mod, name, seen)
        monkeypatch.setattr(faults, "CURRENT_SOFTWARE",
                            faults.CURRENT_SOFTWARE)
        monkeypatch.setattr(app_mod, "driver", Answers())
        monkeypatch.setattr(app_mod, "_errors", dict(app_mod._errors))

        def tie(*a):
            seen.touched.append("tie_frame_to_firmware")
            done.set()            # one whole turn, then the app ends
        monkeypatch.setattr(app_mod, "tie_frame_to_firmware", tie)
        poller = threading.Thread(target=app_mod._error_poller, args=(done,),
                                  daemon=True)
        poller.start()
        poller.join(5)
        assert not poller.is_alive()
        assert app_mod._errors["ok"] is True
        assert app_mod._errors["at"] is not None
        assert "fault" in seen.touched and "stream" in seen.touched
        assert "program_state" in seen.touched
