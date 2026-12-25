"""A stop does not wait for a read that is on the wire.

25 Dec 2026, an FR20 on robot software 3.9.8, a program running under
force: POST /motion/stop arrived at the gateway and ProgramStop reached the
controller 5.1 s later. A program on the cell's computer asked GET
/system/health every 5 s, health asked the controller for the payload, and
while a program ran the controller answered that after 2 to 5 s or not
within the caller's 5 s. The stop was first in the queue for the link, and
the link was held by a read nobody needed.

The simulator here takes the read and keeps its answer back, as the
controller did (FakeController.answer_late), so these tests fail on a
driver that waits for the call on the wire.
"""
from __future__ import annotations

import errno
import http.client
import threading
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import driver as driver_mod
from fws import faults
from fws.driver import (
    GivenUp,
    PriorityLock,
    RobotDriver,
    RobotError,
    TransportError,
    stop_waits,
)
from fws.stopping import _link, safe_stop
from fws.testing import FakeController
from fws.testing.syn_drop import SynDropProxy

#: The slow read of the day, and how long the simulator keeps its answer.
SLOW_READ = "GetTargetPayload"
KEPT_BACK_S = 3.0
#: A stop that had to wait for the read would take most of KEPT_BACK_S.
#: One that does not is on the wire in a few milliseconds; the bound leaves
#: room for a busy test machine.
AT_ONCE_S = 0.6


def _until(pred, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.005)
    return pred()


def _in_a_thread(fn):
    """Run fn on a thread. Returns (thread, box): box["out"] or box["err"]
    when it has ended, and box["took_s"]."""
    box: dict = {}

    def run():
        t0 = time.monotonic()
        try:
            box["out"] = fn()
        except Exception as e:
            box["err"] = e
        box["took_s"] = time.monotonic() - t0

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, box


@pytest.fixture
def driver(fake):
    return RobotDriver(fake.host, timeout=5.0, port=fake.rpc_port,
                       offline_after_failures=0)


@pytest.fixture
def arrived(fake, monkeypatch):
    """Every request the simulator takes from here on, in the order it
    takes them. A request whose answer is kept back is in the list from the
    moment it arrives."""
    names: list[str] = []
    inner = fake._rpc._dispatch

    def dispatch(method, params):
        names.append(method)
        return inner(method, params)

    monkeypatch.setattr(fake._rpc, "_dispatch", dispatch)
    return names


@pytest.fixture
def sockets(monkeypatch):
    """How many sockets the driver has open to the controller, and the most
    it ever had at once: box["now"], box["most"]."""
    box = {"now": 0, "most": 0}
    lock = threading.Lock()
    connect, close = (driver_mod._Connection.connect,
                      driver_mod._Connection.close)

    def counting_connect(self):
        connect(self)
        with lock:
            box["now"] += 1
            box["most"] = max(box["most"], box["now"])

    def counting_close(self):
        with lock:
            if self.sock is not None:
                box["now"] -= 1
        close(self)

    monkeypatch.setattr(driver_mod._Connection, "connect", counting_connect)
    monkeypatch.setattr(driver_mod._Connection, "close", counting_close)
    return box


@pytest.fixture
def read_on_the_wire(fake, driver):
    """The slow read is on the wire: taken by the controller, not yet
    answered, holding the link. Yields (thread, box) of the reader."""
    fake.answer_late(SLOW_READ, KEPT_BACK_S)
    t, box = _in_a_thread(lambda: driver._call(SLOW_READ, 0))
    assert _until(lambda: fake.unanswered == 1), "the read never arrived"
    assert driver.busy()
    yield t, box
    fake.answer_late(SLOW_READ, 0)
    t.join(KEPT_BACK_S + 2)


class TestAStopWithAReadOnTheWire:
    def test_the_stop_reaches_the_controller_at_once(
            self, fake, driver, read_on_the_wire):
        t0 = time.monotonic()
        assert driver.stop_call("StopMotion") == 0
        took = time.monotonic() - t0
        assert took < AT_ONCE_S, f"the stop waited {took:.2f} s"
        assert [c[0] for c in fake.calls] == ["StopMotion"]

    def test_the_read_ends_and_says_why(self, driver, read_on_the_wire):
        t, box = read_on_the_wire
        driver.stop_call("StopMotion")
        t.join(2.0)
        assert not t.is_alive(), "the reader is still waiting"
        assert isinstance(box.get("err"), GivenUp), box
        # A caller that handles a controller that does not answer handles
        # this too.
        assert isinstance(box["err"], TransportError)
        assert isinstance(box["err"], RobotError)
        said = str(box["err"])
        assert said.startswith(f"{SLOW_READ}: given up after ")
        assert "a stop was waiting for the link" in said
        assert box["took_s"] < AT_ONCE_S + 0.5

    def test_the_read_is_not_asked_a_second_time(
            self, fake, driver, arrived, read_on_the_wire):
        """A read whose connection drops is asked again, once. This one's
        connection was ended by the gateway, for a stop: asking again would
        take the link the stop is waiting for."""
        t, _box = read_on_the_wire
        driver.stop_call("StopMotion")
        t.join(2.0)
        time.sleep(0.2)
        assert arrived.count(SLOW_READ) == 1, arrived

    def test_the_stop_is_what_the_controller_gets_next(
            self, fake, driver, arrived, read_on_the_wire):
        """Two more reads were waiting for the link behind the one on the
        wire. The stop goes before both."""
        waiting = [_in_a_thread(lambda: driver._call("GetSDKVersion"))
                   for _ in range(2)]
        time.sleep(0.1)
        driver.stop_call("StopMotion")
        for t, _box in waiting:
            t.join(2.0)
        assert arrived[:2] == [SLOW_READ, "StopMotion"], arrived

    def test_only_one_socket_is_ever_open(self, fake, driver, sockets,
                                          read_on_the_wire):
        """The stop is not sent on a second connection beside the read's.
        The read's socket is closed first, as it is after a timeout."""
        t, _box = read_on_the_wire
        assert sockets["now"] == 1
        driver.stop_call("StopMotion")
        t.join(2.0)
        assert sockets["most"] == 1
        assert sockets["now"] == 0

    def test_the_next_read_is_answered(self, fake, driver, read_on_the_wire):
        t, _box = read_on_the_wire
        driver.stop_call("StopMotion")
        t.join(2.0)
        fake.answer_late(SLOW_READ, 0)
        assert driver._call(SLOW_READ, 0) == [0, 0.0]
        assert not driver.busy()

    def test_the_whole_stop_routine_is_through_at_once(
            self, fake, driver, read_on_the_wire):
        t0 = time.monotonic()
        out = safe_stop(driver, [])
        took = time.monotonic() - t0
        assert took < AT_ONCE_S, f"the stop routine took {took:.2f} s"
        assert out["ok"] is True, out
        assert [c[0] for c in fake.calls] == ["ImmStopJOG", "StopMotion"]


#: The ways a connection drops after which the transport tries again.
DROPS = (
    http.client.RemoteDisconnected("the far end closed"),
    ConnectionResetError(errno.ECONNRESET, "reset"),
    ConnectionAbortedError(errno.ECONNABORTED, "aborted"),
    BrokenPipeError(errno.EPIPE, "broken pipe"),
)


class TestTheTransportsSecondTry:
    """The transport puts a read a second time when its connection drops.
    Not a read that was ended for a stop: the stop is waiting for the link
    the second try would take. (Were it tried, the connect would refuse it
    too; this is the first of the two places that know.)"""

    def _transport(self, monkeypatch, dropped, *, given_up):
        transport = driver_mod._Transport(5.0)
        transport.ask_again = True
        transport.flight = driver_mod._Flight("GetSDKVersion", read=True)
        transport.flight.given_up = given_up
        tries: list[int] = []

        def single_request(host, handler, body, verbose=False):
            tries.append(1)
            raise dropped

        monkeypatch.setattr(transport, "single_request", single_request)
        return transport, tries

    @pytest.mark.parametrize("dropped", DROPS, ids=lambda e: type(e).__name__)
    def test_a_read_ended_for_a_stop_is_put_once(self, monkeypatch, dropped):
        transport, tries = self._transport(monkeypatch, dropped,
                                           given_up=True)
        with pytest.raises(type(dropped)):
            transport.request("127.0.0.1:1", "/RPC2", b"")
        assert tries == [1]

    @pytest.mark.parametrize("dropped", DROPS, ids=lambda e: type(e).__name__)
    def test_any_other_read_whose_connection_drops_is_put_twice(
            self, monkeypatch, dropped):
        transport, tries = self._transport(monkeypatch, dropped,
                                           given_up=False)
        with pytest.raises(type(dropped)):
            transport.request("127.0.0.1:1", "/RPC2", b"")
        assert tries == [1, 1]


class TestItSaysNothingAboutTheController:
    def test_a_read_given_up_is_not_counted_as_a_controller_that_is_gone(
            self, fake):
        """One transport failure trips this driver's breaker. A read the
        gateway ended itself is not one."""
        d = RobotDriver(fake.host, timeout=5.0, port=fake.rpc_port,
                        offline_after_failures=1)
        fake.answer_late(SLOW_READ, KEPT_BACK_S)
        t, box = _in_a_thread(lambda: d._call(SLOW_READ, 0))
        assert _until(lambda: fake.unanswered == 1)
        d.stop_call("StopMotion")
        t.join(2.0)
        assert isinstance(box.get("err"), GivenUp), box
        fake.answer_late(SLOW_READ, 0)
        # Not "treated as unreachable": it is asked, and answered.
        assert d.error_code() == (0, 0)


class TestACommandOnTheWireIsWaitedFor:
    """What became of a command that was cut off, nobody knows. So a stop
    still waits for one, as it always did."""

    COMMAND = "SetDO"
    KEPT_S = 0.8

    def test_the_stop_waits_and_the_command_gets_its_answer(self, fake,
                                                            driver):
        # The first command of a driver asks the robot software first.
        assert driver.detect_firmware() is not None
        fake.calls.clear()
        fake.answer_late(self.COMMAND, self.KEPT_S)
        t, box = _in_a_thread(lambda: driver._call(self.COMMAND, 1, 1, 0, 0))
        assert _until(lambda: fake.unanswered == 1)
        t0 = time.monotonic()
        assert driver.stop_call("StopMotion") == 0
        took = time.monotonic() - t0
        t.join(2.0)
        assert took > self.KEPT_S - 0.3, f"the stop took {took:.2f} s"
        assert box.get("out") == 0, box
        assert [c[0] for c in fake.calls] == [self.COMMAND, "StopMotion"]


class TestACallOfTheStopPathIsNeverEnded:
    def test_a_second_stop_waits_for_the_first_ones_read(self, fake, driver):
        """The stop routine reads the program state at the front of the
        queue. Another stop that arrives then does not end that read."""
        fake.answer_late("GetProgramState", 0.8)
        t, box = _in_a_thread(lambda: driver.stop_call("GetProgramState"))
        assert _until(lambda: fake.unanswered == 1)
        t0 = time.monotonic()
        driver.stop_call("StopMotion")
        took = time.monotonic() - t0
        t.join(2.0)
        assert took > 0.5, f"the second stop took {took:.2f} s"
        assert box.get("out") == [0, 1], box


class TestAReadThatGetsTheLinkWhileAStopWaits:
    """A stop takes its place at the front first and looks for a read to
    end second. A read that got the link in between is not found. It finds
    the stop waiting, and does not go out."""

    def test_it_is_not_sent(self, fake, driver, arrived, monkeypatch):
        monkeypatch.setattr(driver._lock, "stop_waiting", lambda: True)
        with pytest.raises(GivenUp) as e:
            driver._call("GetSDKVersion")
        assert str(e.value) == ("GetSDKVersion: not sent: a stop was "
                                "waiting for the link")
        assert arrived == []
        assert not driver.busy()

    def test_a_command_is_sent(self, fake, driver, monkeypatch):
        assert driver.detect_firmware() is not None
        monkeypatch.setattr(driver._lock, "stop_waiting", lambda: True)
        assert driver._call("SetDO", 1, 1, 0, 0) == 0

    def test_a_command_that_has_to_ask_the_robot_software_first_is_not_sent(
            self, fake, driver, arrived, monkeypatch):
        """The first command of a driver asks which robot software it talks
        to, and that question is a read. With a stop waiting it is not sent,
        so the command has nothing to go by and is not sent either."""
        monkeypatch.setattr(driver._lock, "stop_waiting", lambda: True)
        with pytest.raises(GivenUp) as e:
            driver._call("SetDO", 1, 1, 0, 0)
        assert str(e.value).startswith("GetSoftwareVersion: not sent")
        assert arrived == []

    def test_a_call_of_the_stop_path_is_sent(self, fake, driver,
                                             monkeypatch):
        monkeypatch.setattr(driver._lock, "stop_waiting", lambda: True)
        assert driver.stop_call("GetProgramState") == [0, 1]


class TestAReadThatIsStillConnecting:
    """While a program runs the controller was seen ignoring connects for
    seconds (17 Dec 2026). A read in that state has no socket to shut down.
    It finds out when its attempt to connect ends, and makes no second
    one."""

    CONNECT_S = 0.5

    def test_it_ends_with_that_attempt_and_sends_nothing(self):
        with FakeController(jog_start_latency_s=0.05,
                            transfer_port_delay_s=0.05) as fake:
            time.sleep(0.1)
            drop = {"on": False}
            with SynDropProxy(fake.rpc_port, lambda: drop["on"]) as proxy:
                d = RobotDriver(fake.host, timeout=5.0, port=proxy.port,
                                connect_timeout_s=self.CONNECT_S,
                                connect_attempts=2,
                                offline_after_failures=0)
                assert d.error_code() == (0, 0)
                drop["on"] = True
                time.sleep(0.05)
                t, box = _in_a_thread(lambda: d._call("GetSDKVersion"))
                assert _until(d.busy)
                time.sleep(0.1)
                # The stop cannot get through either: its own connects are
                # ignored too. What is measured is the read.
                stop, _ = _in_a_thread(lambda: d.stop_call("StopMotion"))
                t.join(3.0)
                assert isinstance(box.get("err"), GivenUp), box
                # One attempt, not two.
                assert box["took_s"] < self.CONNECT_S + 0.35, box
                drop["on"] = False
                stop.join(5.0)


class TestAReadWhoseConnectEndsAfterTheStopCame:
    """The stop arrives while the read is still connecting and finds no
    socket to shut down. The connect then succeeds, and the read is not
    sent on it."""

    def test_nothing_is_sent_on_the_new_connection(self, fake, driver,
                                                   arrived, monkeypatch):
        dialling, go_on = threading.Event(), threading.Event()
        real = driver_mod.socket.create_connection
        first = {"yes": True}

        def create_connection(*args, **kwargs):
            if first["yes"]:
                first["yes"] = False
                dialling.set()
                assert go_on.wait(5.0)
            return real(*args, **kwargs)

        monkeypatch.setattr(driver_mod.socket, "create_connection",
                            create_connection)
        read, box = _in_a_thread(lambda: driver._call("GetSDKVersion"))
        assert dialling.wait(2.0), "the read never began to connect"
        stop, stopped = _in_a_thread(lambda: driver.stop_call("StopMotion"))
        assert _until(driver._lock.stop_waiting)
        go_on.set()
        read.join(2.0)
        stop.join(2.0)
        assert isinstance(box.get("err"), GivenUp), box
        assert stopped.get("out") == 0, stopped
        assert arrived == ["StopMotion"], arrived


class TestAFaultPollThatMadeWayForAStop:
    """The fault poll is a read like any other, twice a second. One that
    was ended for a stop says nothing about the controller, so the record
    of the last answer stays as it is: it is a turn that was not taken."""

    def test_the_last_answer_stands(self, monkeypatch):
        done = threading.Event()
        touched: list[str] = []

        class Seen:
            _faulted = False

            def __getattr__(self, name):
                def record(*a, **kw):
                    touched.append(name)
                    return {}
                return record

        class MadeWay:
            software = None

            def busy(self):
                return False

            def error_code(self, timeout_s=None):
                raise GivenUp("GetRobotErrorCode: given up after 0.02 s on "
                              "the wire: a stop was waiting for the link")

        seen = Seen()
        for name in ("telemetry", "edges", "records", "fault_evidence",
                     "recorder", "bus"):
            monkeypatch.setattr(app_mod, name, seen)
        monkeypatch.setattr(faults, "CURRENT_SOFTWARE",
                            faults.CURRENT_SOFTWARE)
        monkeypatch.setattr(app_mod, "driver", MadeWay())
        before = {"main": 0, "sub": 0, "ok": True, "msg": None, "at": 123.0}
        monkeypatch.setattr(app_mod, "_errors", dict(before))

        def tie(*a):
            done.set()            # one whole turn, then the app ends
        monkeypatch.setattr(app_mod, "tie_frame_to_firmware", tie)
        poller = threading.Thread(target=app_mod._error_poller, args=(done,),
                                  daemon=True)
        poller.start()
        poller.join(5)
        assert not poller.is_alive()
        assert app_mod._errors == before
        assert "fault" not in touched


@pytest.fixture
def frames_only(fake, tmp_path):
    """A gateway that is built and reads the status stream, with none of
    its loops running: what the controller is asked, the test asks."""
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    app_mod.telemetry.start()
    try:
        assert _until(lambda: app_mod.telemetry.snapshot().get("fresh"))
        yield
    finally:
        app_mod.telemetry.close()


class TestAPositionCheckThatMadeWayForAStop:
    def test_it_does_not_say_that_the_controller_did_not_answer(
            self, frames_only, monkeypatch):
        """Every ten seconds the gateway asks the controller where the arm
        is and compares that with the status stream. A stop that arrives
        meanwhile ends the question. The controller was not given the time
        to answer, and the turn says what happened."""
        real = app_mod.driver._call

        def call(method, *a, **k):
            if method == "GetActualJointPosDegree":
                raise GivenUp("GetActualJointPosDegree: given up after "
                              "0.02 s on the wire: a stop was waiting for "
                              "the link")
            return real(method, *a, **k)

        monkeypatch.setattr(app_mod.driver, "_call", call)
        assert app_mod._cross_check_once() == (
            "skipped: a stop was waiting for the link")


# ------------------------------------------------- what a stop waited for
LINK = {"waited_s", "behind", "ended", "took_s"}


class TestTheStopSaysWhatItWaitedFor:
    """The stop routine's result has `link`: how long its calls waited for
    the link to the controller, the call that had it, and what became of
    that call."""

    def test_with_nothing_in_the_way(self, fake, driver):
        link = safe_stop(driver, [])["link"]
        assert set(link) == LINK
        assert link["behind"] is None and link["ended"] is None
        assert link["waited_s"] < 0.05
        assert 0 < link["took_s"] < AT_ONCE_S

    def test_behind_a_read_that_was_ended(self, fake, driver,
                                          read_on_the_wire):
        link = safe_stop(driver, [])["link"]
        assert link["behind"] == SLOW_READ and link["ended"] is True
        assert link["waited_s"] < AT_ONCE_S
        assert link["waited_s"] <= link["took_s"] < AT_ONCE_S

    def test_behind_a_command_that_was_waited_for(self, fake, driver):
        assert driver.detect_firmware() is not None
        fake.answer_late("SetDO", 0.8)
        t, _box = _in_a_thread(lambda: driver._call("SetDO", 1, 1, 0, 0))
        assert _until(lambda: fake.unanswered == 1)
        link = safe_stop(driver, [])["link"]
        t.join(2.0)
        assert link["behind"] == "SetDO" and link["ended"] is False
        assert 0.5 < link["waited_s"] <= link["took_s"]

    def test_the_numbers_are_plain_and_rounded(self, fake, driver,
                                               read_on_the_wire):
        link = safe_stop(driver, [])["link"]
        for key in ("waited_s", "took_s"):
            assert isinstance(link[key], float)
            assert link[key] == round(link[key], 3)

    def test_of_several_waits_it_adds_them_up_and_names_the_longest(self):
        waits = [
            {"call": "GetProgramState", "waited_s": 0.1004,
             "behind": "GetSDKVersion", "ended": True},
            {"call": "ProgramStop", "waited_s": 0.4003,
             "behind": "SetDO", "ended": False},
            {"call": "StopMotion", "waited_s": 0.0, "behind": None,
             "ended": None},
        ]
        assert _link(waits, 1.23456) == {
            "waited_s": 0.501, "behind": "SetDO", "ended": False,
            "took_s": 1.235}

    def test_a_driver_that_keeps_no_such_record(self):
        """Whatever stands in for the driver, the result has the key."""
        class Other:
            def stop_call(self, method, *args):
                return [0, 1]

            def stop(self):
                pass

            stop_motion = program_stop = stop

        link = safe_stop(Other(), [])["link"]
        assert set(link) == LINK
        assert (link["waited_s"], link["behind"], link["ended"]) == (
            0.0, None, None)


class TestWhatAStopCallWaitedForIsNotedOnItsThread:
    def test_only_while_someone_listens_and_only_there(self, fake, driver,
                                                       read_on_the_wire):
        heard_elsewhere: list = []

        def elsewhere():
            with stop_waits() as waits:
                time.sleep(0.4)
                heard_elsewhere.extend(waits)

        other = threading.Thread(target=elsewhere, daemon=True)
        other.start()
        time.sleep(0.05)
        with stop_waits() as waits:
            driver.stop_call("StopMotion")
        other.join(2.0)
        assert [(w["call"], w["behind"], w["ended"]) for w in waits] == [
            ("StopMotion", SLOW_READ, True)]
        assert heard_elsewhere == []
        # Nobody listens now, and nothing breaks.
        assert driver.stop_call("StopMotion") == 0

    def test_one_inside_another_hears_its_own(self, fake, driver):
        with stop_waits() as outer:
            driver.stop_call("StopMotion")
            with stop_waits() as inner:
                driver.stop_call("ImmStopJOG")
            driver.stop_call("StopMotion")
        assert [w["call"] for w in inner] == ["ImmStopJOG"]
        assert [w["call"] for w in outer] == ["StopMotion", "StopMotion"]

    def test_a_call_that_is_no_stop_is_not_noted(self, fake, driver):
        with stop_waits() as waits:
            driver._call("GetSDKVersion")
        assert waits == []

    def test_nor_is_the_other_call_that_goes_to_the_front(self, fake,
                                                          driver):
        """The start of a robot software install goes to the front too. It
        is no stop, and leaves no note."""
        assert driver.detect_firmware() is not None
        with stop_waits() as waits:
            assert driver._call("SetDO", 1, 1, 0, 0, priority=True) == 0
        assert waits == []


class TestOnlyTheStopPathEndsARead:
    """One other call goes to the front of the queue: the start of a robot
    software install. It makes nothing safer, so it waits for a read on
    the wire as it always did."""

    def test_another_call_at_the_front_waits_for_the_read(self, fake,
                                                          driver):
        assert driver.detect_firmware() is not None
        fake.answer_late(SLOW_READ, 0.8)
        t, box = _in_a_thread(lambda: driver._call(SLOW_READ, 0))
        assert _until(lambda: fake.unanswered == 1)
        t0 = time.monotonic()
        assert driver._call("SetDO", 1, 1, 0, 0, priority=True) == 0
        assert time.monotonic() - t0 > 0.5
        t.join(2.0)
        assert box.get("out") == [0, 0.0], box

    def test_the_lock_tells_the_two_apart(self):
        lock = PriorityLock()
        lock.acquire()
        front, _ = _in_a_thread(lambda: lock.acquire(priority=True))
        assert _until(lambda: lock._priority_waiting == 1)
        assert lock.stop_waiting() is False
        met: list = []
        stop, _ = _in_a_thread(lambda: lock.acquire(
            priority=True, on_wait=lambda: met.append(1)))
        assert _until(lambda: lock.stop_waiting() is True)
        assert met == [1]
        lock.release()                 # to one of the two
        assert _until(lambda: lock._priority_waiting == 1)
        lock.release()                 # to the other
        front.join(2.0)
        stop.join(2.0)
        assert lock.stop_waiting() is False
        lock.release()


@pytest.fixture
def gateway(fake, tmp_path):
    """A gateway on the simulator that is built and not started: none of
    its loops asks the controller anything, so the only read on the wire
    is the test's."""
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    return TestClient(app_mod.app)


@pytest.fixture
def slow_read_through_the_gateway(fake, gateway):
    fake.answer_late(SLOW_READ, KEPT_BACK_S)
    t, box = _in_a_thread(lambda: app_mod.driver._call(SLOW_READ, 0))
    assert _until(lambda: fake.unanswered == 1), "the read never went out"
    return t, box


def _last(action):
    rows = [e for e in app_mod.audit.recent(200) if e["action"] == action]
    assert rows, f"no {action} in the audit log"
    return rows[0]


class TestTheRecordOfAStop:
    """Every stop the gateway makes is in the audit log, and its entry says
    what the stop waited for."""

    @pytest.mark.parametrize("route, action", [
        ("/api/v1/motion/stop", "motion.stop"),
        ("/api/v1/safety/stop", "safety.stop"),
    ])
    def test_a_stop_somebody_sent(self, gateway,
                                  slow_read_through_the_gateway, route,
                                  action):
        t0 = time.monotonic()
        r = gateway.post(route)
        took = time.monotonic() - t0
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True, body
        assert took < 1.5, f"the stop took {took:.2f} s"
        assert set(body["link"]) == LINK
        assert body["link"]["behind"] == SLOW_READ
        assert body["link"]["ended"] is True
        assert body["link"]["waited_s"] < AT_ONCE_S
        assert _last(action)["link"] == body["link"]

    def test_the_stop_of_a_lease_that_lapsed(
            self, gateway, slow_read_through_the_gateway):
        lease = app_mod.control.acquire("panel-1", ["motion"])
        app_mod._on_lease_lapse("lease expired without renewal", lease)
        link = _last("watchdog.stop")["link"]
        assert link["behind"] == SLOW_READ and link["ended"] is True

    def test_the_stop_at_a_shutdown(self, gateway,
                                    slow_read_through_the_gateway):
        app_mod.control.acquire("panel-1", ["motion"])
        app_mod._stop_on_shutdown()
        link = _last("shutdown.stop")["link"]
        assert set(link) == LINK
        assert link["behind"] == SLOW_READ and link["ended"] is True
