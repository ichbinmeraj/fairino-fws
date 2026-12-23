"""A command is put to the controller once.

xmlrpc.client.Transport.request() sends a request a second time when the
connection drops after the first: "retry request once if cached connection
has gone cold". That is written for a connection kept open between calls,
where a request written to a socket the server has closed was never taken.
The driver did not change it, and the driver dials anew for every call. A
connection that drops then belongs to a controller that accepted it, and
that may have taken the request and carried it out. The second send is a
second command: a jog step made twice.

The tests put a relay between the driver and the simulator. It passes a
request on, so the simulator carries it out, and then loses the answer: it
hangs up, or it resets the connection. No Fairino controller was seen doing
this. A controller process that restarts between taking a command and
answering it would look the same from here.
"""
from __future__ import annotations

import contextlib
import socket
import struct
import threading
import time

import pytest

from fws.driver import RobotDriver, TransportError, Unreadable, is_read

HOW = ("hangs up", "resets the connection")
NOT_KNOWN = "not known whether the controller carried it out"


def _whole_request(conn: socket.socket) -> bytes | None:
    data = b""
    while b"\r\n\r\n" not in data:
        more = conn.recv(65536)
        if not more:
            return None
        data += more
    head, _, body = data.partition(b"\r\n\r\n")
    length = 0
    for line in head.split(b"\r\n"):
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value)
    while len(body) < length:
        more = conn.recv(65536)
        if not more:
            return None
        body += more
    return head + b"\r\n\r\n" + body


def _method(request: bytes) -> str:
    return request.split(b"<methodName>")[1].split(b"<")[0].decode()


def _until_closed(conn: socket.socket) -> bytes:
    data = b""
    while more := conn.recv(65536):
        data += more
    return data


class Relay:
    """Stands between a driver and the simulator, on a port of its own.

    `loses` maps a method to how many of its answers are lost, from the
    first on: the request is passed on, the simulator carries it out, and
    the driver's connection is dropped in the way `how` says. Every other
    answer is passed back.

    With `says_nothing_about_closing` an answer goes back as HTTP/1.1 with
    no "Connection: close", and the connection is closed all the same: a
    server that ends every connection without saying so.

    With `then_is_gone` nothing listens on the port any more from the first
    lost answer on: a connect is refused.

    The answers to the methods in `garbles` go back as a body that is no
    XML, after the simulator has carried the request out.
    """

    def __init__(self, fake, *, loses: dict[str, int] | None = None,
                 how: str = HOW[0], says_nothing_about_closing: bool = False,
                 then_is_gone: bool = False, garbles: tuple[str, ...] = ()):
        self._fake = fake
        self._loses = dict(loses or {})
        self._garbles = garbles
        self._how = how
        self._quiet = says_nothing_about_closing
        self._gone_after = then_is_gone
        self._server = socket.create_server(("127.0.0.1", 0))
        self.port = self._server.getsockname()[1]
        #: Every method asked of this relay, in the order it arrived.
        self.seen: list[str] = []
        self._lock = threading.Lock()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self._server.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,),
                             daemon=True).start()

    def _one(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(5.0)
            request = _whole_request(conn)
            if request is None:
                return
            name = _method(request)
            with self._lock:
                self.seen.append(name)
                lost = self._loses.get(name, 0) > 0
                if lost:
                    self._loses[name] -= 1
            with socket.create_connection(
                    (self._fake.host, self._fake.rpc_port), 5.0) as up:
                up.sendall(request)
                answer = _until_closed(up)
            if lost:
                if self._gone_after:
                    self.close()        # before the caller hears of it
                if self._how == HOW[1]:
                    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                    struct.pack("ii", 1, 0))
                return
            if name in self._garbles:
                answer = (b"HTTP/1.0 200 OK\r\nContent-Type: text/xml\r\n"
                          b"Content-Length: 7\r\n\r\nnot xml")
            if self._quiet:
                status, _, rest = answer.partition(b"\r\n")
                assert status.startswith(b"HTTP/1.0 200"), status
                assert b"connection:" not in rest.lower()
                answer = b"HTTP/1.1 200 OK\r\n" + rest
            conn.sendall(answer)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self) -> None:
        # Closing alone leaves a thread that waits in accept() listening.
        with contextlib.suppress(OSError):
            self._server.shutdown(socket.SHUT_RDWR)
        self._server.close()


@contextlib.contextmanager
def _relay(fake, **how):
    relay = Relay(fake, **how)
    try:
        yield relay
    finally:
        relay.close()


def _driver(relay: Relay) -> RobotDriver:
    return RobotDriver("127.0.0.1", timeout=3.0, port=relay.port)


def _carried_out(fake, name: str) -> int:
    """How often the simulator carried this command out."""
    return [n for n, _ in fake.calls].count(name)


COMMANDS = {
    "SetSpeed": lambda d: d.set_speed(20),
    "RobotEnable": lambda d: d.enable(True),
    "StartJOG": lambda d: d.jog(1, True, 5.0, 10.0),
    "ProgramRun": lambda d: d._call("ProgramRun"),
}


class TestACommandWhoseAnswerIsLost:
    @pytest.mark.parametrize("how", HOW)
    @pytest.mark.parametrize("name", COMMANDS)
    def test_it_is_carried_out_once(self, fake, name, how):
        fake.state.enabled = True
        with _relay(fake, loses={name: 99}, how=how) as relay:
            driver = _driver(relay)
            with pytest.raises(TransportError):
                COMMANDS[name](driver)
            time.sleep(0.2)             # a second send would be in by now
            assert relay.seen.count(name) == 1
        assert _carried_out(fake, name) == 1

    @pytest.mark.parametrize("how", HOW)
    def test_it_says_that_nobody_knows_whether_it_was_carried_out(
            self, fake, how):
        with (_relay(fake, loses={"SetSpeed": 99}, how=how) as relay,
              pytest.raises(TransportError) as caught):
            _driver(relay).set_speed(20)
        said = str(caught.value)
        assert said.startswith("SetSpeed: ")
        assert NOT_KNOWN in said

    def test_it_counts_as_a_call_that_failed(self, fake):
        """As before: it is the link that failed."""
        with _relay(fake, loses={"SetSpeed": 99}) as relay:
            driver = _driver(relay)
            with pytest.raises(TransportError):
                driver.set_speed(20)
        assert driver._consecutive_transport_failures == 1

    def test_the_next_command_is_put_as_usual(self, fake):
        with _relay(fake, loses={"SetSpeed": 1}) as relay:
            driver = _driver(relay)
            with pytest.raises(TransportError):
                driver.set_speed(20)
            driver.set_speed(30)
        assert [a for n, a in fake.calls if n == "SetSpeed"] == [(20,), (30,)]

    def test_a_call_named_get_that_is_no_read_is_put_once_too(self, fake):
        """GetTPDStartPose is a command in the vendor's table, whatever its
        name. What is asked again is decided by what a call does."""
        with _relay(fake, loses={"GetTPDStartPose": 99}) as relay:
            with pytest.raises(TransportError):
                _driver(relay)._call("GetTPDStartPose", "a")
            time.sleep(0.2)
            assert relay.seen.count("GetTPDStartPose") == 1

    def test_a_call_that_jumps_the_queue_and_is_no_stop_is_put_once(
            self, fake):
        """The start of a software upgrade goes to the front of the queue
        and past the breaker, as a stop does. It is a command all the
        same."""
        with _relay(fake, loses={"SoftwareUpgrade": 99}) as relay:
            with pytest.raises(TransportError) as caught:
                _driver(relay)._call("SoftwareUpgrade", allow_refused=True,
                                     priority=True)
            time.sleep(0.2)
            assert relay.seen.count("SoftwareUpgrade") == 1
        assert _carried_out(fake, "SoftwareUpgrade") == 1
        assert NOT_KNOWN in str(caught.value)

    def test_a_call_the_table_does_not_know_is_put_once(self, fake):
        """The open invoker sends names nobody has classed."""
        with _relay(fake, loses={"SomethingNew": 99}) as relay:
            with pytest.raises(TransportError):
                _driver(relay)._call("SomethingNew")
            time.sleep(0.2)
            assert relay.seen.count("SomethingNew") == 1


class TestWhatIsAskedAgain:
    """Asking twice changes nothing on the controller, and sending a stop
    twice is what anyone would do by hand."""

    @pytest.mark.parametrize("how", HOW)
    @pytest.mark.parametrize("name, args", [
        ("GetSoftwareVersion", ()),     # a read in the vendor's table
        ("GetProgramState", ()),        # not in the table, named Get
        ("IsInDragTeach", ()),          # a read in the table, not named Get
    ])
    def test_a_read(self, fake, name, args, how):
        with _relay(fake, loses={name: 1}, how=how) as relay:
            answer = _driver(relay)._call(name, *args)
            assert relay.seen == [name, name]
        assert isinstance(answer, list) and answer[0] == 0

    @pytest.mark.parametrize("how", HOW)
    def test_a_stop(self, fake, how):
        with _relay(fake, loses={"StopMotion": 1}, how=how) as relay:
            _driver(relay).stop_motion()            # and it does not raise
        assert _carried_out(fake, "StopMotion") == 2

    def test_a_safe_output_on_the_stop_path(self, fake):
        with _relay(fake, loses={"SetDO": 1}) as relay:
            _driver(relay).set_safe_digital(3, 0)
        assert _carried_out(fake, "SetDO") == 2

    def test_once_and_no_more(self, fake):
        with _relay(fake, loses={"GetProgramState": 99}) as relay:
            with pytest.raises(TransportError):
                _driver(relay)._call("GetProgramState")
            assert relay.seen == ["GetProgramState"] * 2

    def test_a_read_that_stays_unanswered_does_not_say_carried_out(
            self, fake):
        with (_relay(fake, loses={"GetProgramState": 99}) as relay,
              pytest.raises(TransportError) as caught):
            _driver(relay)._call("GetProgramState")
        assert "carried it out" not in str(caught.value)


class TestWhatAReadIs:
    """Decided by what a call does. The command table says it for the calls
    it knows; of the others, the controller's getters are reads."""

    @pytest.mark.parametrize("name", [
        "GetSoftwareVersion", "GetActualJointPosDegree",    # in the table
        "IsInDragTeach", "FT_GetConfig", "AuxServoGetStatus",
        "GetProgramState", "GetRobotErrorCode", "GetDI",    # not in it
    ])
    def test_these_are(self, name):
        assert is_read(name)

    @pytest.mark.parametrize("name", [
        "GetTPDStartPose", "GetSSHKeygen", "GetTrajectoryStartPose",
        "GetWireSearchOffset",              # named Get, and commands
        "SetSpeed", "MoveL", "StartJOG", "ProgramRun", "RobotEnable",
        "StopMotion", "ProgramStop", "SoftwareUpgrade",
        "SomethingNew", "Fetch", "",        # nobody has classed these
    ])
    def test_these_are_not(self, name):
        assert not is_read(name)

    def test_an_answer_that_cannot_be_read_goes_by_it_too(self, fake):
        """Whether it says that nobody knows what the controller did."""
        with _relay(fake, garbles=("GetTPDStartPose",
                                   "IsInDragTeach")) as relay:
            driver = _driver(relay)
            with pytest.raises(Unreadable) as command:
                driver._call("GetTPDStartPose", "a")
            with pytest.raises(Unreadable) as read:
                driver._call("IsInDragTeach")
        assert NOT_KNOWN in str(command.value)
        assert "carried it out" not in str(read.value)


class TestEveryCallDialsAnew:
    """What makes it right to put a command once. A socket kept from the
    call before may have been closed by the controller, and a command
    written to it goes nowhere: the library's second send was what got it
    through. Whether the controller says that it closes (HTTP/1.0, or
    "Connection: close") is not on record, so the driver does not depend
    on it."""

    def test_a_controller_that_closes_without_saying_so(self, fake):
        with _relay(fake, says_nothing_about_closing=True) as relay:
            driver = _driver(relay)
            driver.set_speed(20)
            driver.set_speed(30)
            driver.set_speed(40)
            assert relay.seen.count("SetSpeed") == 3
        assert [a for n, a in fake.calls if n == "SetSpeed"] == [
            (20,), (30,), (40,)]


class TestWhatWasNeverSent:
    def test_a_command_that_could_not_be_sent_says_so(self):
        server = socket.create_server(("127.0.0.1", 0))
        port = server.getsockname()[1]
        server.close()                       # nothing listens there now
        driver = RobotDriver("127.0.0.1", timeout=1.0, port=port)
        with pytest.raises(TransportError) as caught:
            driver._call("ResetAllError")
        said = str(caught.value)
        assert "It was not sent." in said
        assert NOT_KNOWN not in said

    def test_so_does_one_after_a_command_that_was_sent(self, fake):
        """What the call before met says nothing about this one."""
        with _relay(fake) as relay:
            driver = _driver(relay)
            driver.set_speed(20)
        with pytest.raises(TransportError) as caught:       # relay is gone
            driver.set_speed(30)
        said = str(caught.value)
        assert "It was not sent." in said
        assert NOT_KNOWN not in said
        assert [a for n, a in fake.calls if n == "SetSpeed"] == [(20,)]

    def test_a_stop_that_went_out_once_does_not_say_it_was_not_sent(
            self, fake):
        """It is asked again, and the second time nothing listens. The
        first may have been carried out all the same."""
        with _relay(fake, loses={"StopMotion": 1},
                    then_is_gone=True) as relay:
            with pytest.raises(TransportError) as caught:
                _driver(relay).stop_motion()
            assert relay.seen == ["StopMotion"]
        said = str(caught.value)
        assert "refused" in said.lower()     # the second dial met nobody
        assert NOT_KNOWN in said
        assert "It was not sent." not in said

    def test_a_command_that_met_no_answer_in_time_is_not_known(self):
        """Taken, perhaps: the connection was made and the request went
        out."""
        server = socket.create_server(("127.0.0.1", 0))
        held = []

        def take() -> None:
            with contextlib.suppress(OSError):
                conn, _ = server.accept()
                held.append(conn)                # and never answers

        threading.Thread(target=take, daemon=True).start()
        try:
            driver = RobotDriver("127.0.0.1", timeout=0.4,
                                 port=server.getsockname()[1])
            with pytest.raises(TransportError) as caught:
                driver._call("ResetAllError")
        finally:
            server.close()
            for conn in held:
                conn.close()
        assert "timed out" in str(caught.value)
        assert NOT_KNOWN in str(caught.value)
