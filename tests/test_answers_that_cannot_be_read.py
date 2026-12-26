"""An answer the gateway cannot read is a transport error.

The driver turns a refused call into ControllerFault and an unreachable
controller into TransportError, and every caller is written against those
two. An answer that arrived and could not be read went on as whatever the
library raised: an XML parse error for an answer cut short or not XML at
all, xmlrpc.client.ProtocolError for an HTTP status that is not 200,
xmlrpc.client.ResponseError for XML that is not an XML-RPC answer,
ValueError, IndexError or TypeError for an XML-RPC answer whose pieces do
not fit. No caller expects those. A route answered 500 where it means to
say 503, and the start-up sweep gave up at the first one ("probe failed")
where it means to mark one feature unknown.

One of these has been seen on a controller: an FR20 on robot software 3.9.8
answered a ProgramLoad with "HTTP 408 Request Timeout" (26 Dec 2026, once;
tests/test_a_load_with_no_answer_says_what_is_loaded.py). No Fairino
controller was seen sending any of the others. These are the ways an HTTP
answer can be unusable, sent here by a few lines of socket code, so that
what the library raises on each Python is what the driver is asked to
handle.
"""
from __future__ import annotations

import contextlib
import socket
import threading

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import capabilities as caps_mod
from fws import config as config_mod
from fws.driver import (
    ControllerFault,
    RobotDriver,
    TransportError,
    Unreadable,
)


def _http(body: bytes, *, status: bytes = b"200 OK",
          says_length: int | None = None) -> bytes:
    length = len(body) if says_length is None else says_length
    return (b"HTTP/1.1 " + status + b"\r\nContent-Type: text/xml\r\n"
            b"Content-Length: " + str(length).encode() + b"\r\n\r\n" + body)


def _answer(value: bytes) -> bytes:
    return (b"<?xml version='1.0'?><methodResponse><params><param><value>"
            + value + b"</value></param></params></methodResponse>")


_HALF = (b"<?xml version='1.0'?><methodResponse><params><param>"
         b"<value><array><data><value><int>0")
ANSWERS = {
    "cut short": _http(_HALF, says_length=400),
    "not XML": _http(b"not XML here"),
    "empty": _http(b""),
    "HTTP 500": _http(b"", status=b"500 Internal Server Error"),
    "not an XML-RPC answer": _http(b"<?xml version='1.0'?><html/>"),
    # Well-formed XML-RPC that the library's converters still cannot use.
    "a number that is not one": _http(_answer(b"<int>abc</int>")),
    "a structure with a piece missing": _http(_answer(
        b"<struct><member><name>a</name></member></struct>")),
    "a fault without its code": _http(
        b"<?xml version='1.0'?><methodResponse><fault><value><struct>"
        b"<member><name>why</name><value><string>?</string></value></member>"
        b"</struct></value></fault></methodResponse>"),
}


def _read_request(conn: socket.socket) -> None:
    data = b""
    while b"\r\n\r\n" not in data:
        more = conn.recv(4096)
        if not more:
            return
        data += more
    head, _, body = data.partition(b"\r\n\r\n")
    length = 0
    for line in head.split(b"\r\n"):
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value)
    while len(body) < length:
        more = conn.recv(4096)
        if not more:
            return
        body += more


@contextlib.contextmanager
def _controller_that_answers(raw: bytes, *, then_holds_s: float = 0.0):
    """Listens like a controller, answers every request with these bytes
    and hangs up, at once or after holding the connection open for a while.
    Yields its port and the list of requests it has had."""
    server = socket.create_server(("127.0.0.1", 0))
    had: list[int] = []
    over = threading.Event()

    def serve() -> None:
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(2.0)
                with contextlib.suppress(OSError):
                    _read_request(conn)
                    had.append(1)
                    conn.sendall(raw)
                    over.wait(then_holds_s)

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield server.getsockname()[1], had
    finally:
        over.set()
        server.close()


class TestItIsATransportError:
    @pytest.mark.parametrize("raw", ANSWERS.values(), ids=ANSWERS)
    def test_whatever_made_it_unreadable(self, raw):
        with _controller_that_answers(raw) as (port, had):
            driver = RobotDriver("127.0.0.1", timeout=2.0, port=port)
            with pytest.raises(TransportError) as caught:
                driver._call("GetSDKVersion")
        assert had, "the question was never put"
        said = str(caught.value)
        assert said.startswith("GetSDKVersion: ")
        assert "could not be read" in said

    def test_it_keeps_what_the_library_said(self):
        with _controller_that_answers(ANSWERS["HTTP 500"]) as (port, _):
            driver = RobotDriver("127.0.0.1", timeout=2.0, port=port)
            with pytest.raises(TransportError) as caught:
                driver._call("GetSDKVersion")
        assert "500" in str(caught.value)
        assert caught.value.__cause__ is not None

    def test_an_answer_that_is_no_xml_rpc_is_called_that(self):
        """The library's error for it has no text of its own."""
        with _controller_that_answers(
                ANSWERS["not an XML-RPC answer"]) as (port, _):
            driver = RobotDriver("127.0.0.1", timeout=2.0, port=port)
            with pytest.raises(TransportError) as caught:
                driver._call("GetSDKVersion")
        assert "(not an XML-RPC answer)" in str(caught.value)

    def test_it_can_be_told_from_a_controller_that_did_not_answer(self):
        with _controller_that_answers(ANSWERS["not XML"]) as (port, _):
            driver = RobotDriver("127.0.0.1", timeout=2.0, port=port)
            with pytest.raises(Unreadable):
                driver._call("GetSDKVersion")
        assert issubclass(Unreadable, TransportError)


class TestWhatIsNotAnUnreadableAnswer:
    def test_a_refusal_is_still_a_fault(self, driver):
        """An answer that says no can be read."""
        with pytest.raises(ControllerFault) as caught:
            driver._call("NoSuchCall")
        assert caught.value.fault_code == -506

    def test_an_answer_that_stops_coming_is_still_the_link(self):
        """Half an answer and then silence is a call that timed out: the
        link's failure, which counts, and not an answer."""
        with _controller_that_answers(
                ANSWERS["cut short"], then_holds_s=5.0) as (port, _):
            driver = RobotDriver("127.0.0.1", timeout=0.4, port=port)
            with pytest.raises(TransportError) as caught:
                driver._call("GetSDKVersion")
        assert not isinstance(caught.value, Unreadable)
        assert "timed out" in str(caught.value)
        assert driver._consecutive_transport_failures == 1


class TestItSaysNothingAboutTheLink:
    def test_the_controller_is_not_taken_for_unreachable(self):
        """It answered. Calls that could not be made count toward treating
        the controller as gone for a moment; an answer does not."""
        with _controller_that_answers(ANSWERS["not XML"]) as (port, had):
            driver = RobotDriver("127.0.0.1", timeout=2.0, port=port,
                                 offline_after_failures=3)
            for _ in range(5):
                with pytest.raises(TransportError):
                    driver._call("GetSDKVersion")
            assert driver._offline_until == 0.0
            assert len(had) == 5             # every one of them was put

    def test_a_controller_that_cannot_be_reached_still_is(self):
        """What the count is for, so that the test above means something."""
        server = socket.create_server(("127.0.0.1", 0))
        port = server.getsockname()[1]
        server.close()                       # nothing listens there now
        driver = RobotDriver("127.0.0.1", timeout=1.0, port=port,
                             offline_after_failures=3)
        for _ in range(3):
            with pytest.raises(TransportError):
                driver._call("GetSDKVersion")
        assert driver._offline_until > 0.0


# ------------------------------------------------- what callers make of it
def _answers_badly(monkeypatch, driver, method: str, raw: bytes) -> None:
    """From now on this driver's `method` is answered by a controller that
    sends `raw`; every other call goes where it went."""
    real = driver._rpc

    class Proxy:
        def __getattr__(self, name):
            if name != method:
                return getattr(real, name)

            def call(*args):
                with _controller_that_answers(raw) as (port, _):
                    other = RobotDriver("127.0.0.1", timeout=2.0, port=port)
                    return getattr(other._rpc, name)(*args)
            return call

    monkeypatch.setattr(driver, "_rpc", Proxy())


@pytest.fixture
def client(fake):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
    }))
    with TestClient(app_mod.app) as c:
        yield c


class TestWhatCallersMakeOfIt:
    def test_a_route_answers_503(self, client, monkeypatch):
        _answers_badly(monkeypatch, app_mod.driver, "GetForwardKin",
                       ANSWERS["cut short"])
        r = client.post("/api/v1/motion/preview",
                        json=[0.0, -90.0, 90.0, -90.0, -90.0, 0.0])
        assert r.status_code == 503, r.text
        assert "could not be read" in r.json()["detail"]

    def test_the_start_up_sweep_marks_one_feature_and_goes_on(
            self, driver, monkeypatch):
        _answers_badly(monkeypatch, driver, "GetRobotErrorCode",
                       ANSWERS["not XML"])
        found = caps_mod.Capabilities(driver).probe()
        assert set(found) == {feature for feature, _, _ in caps_mod.PROBES}
        one = found["safety.error_code"]
        assert one.state == caps_mod.UNKNOWN
        assert "could not read the answer" in one.detail
        # The question was put, so it must not say that it could not be.
        assert "could not ask" not in one.detail
        # The feature asked about next, on the same controller.
        assert found["kinematics.forward"].state == caps_mod.AVAILABLE

    def test_a_command_says_that_nobody_knows_whether_it_was_carried_out(
            self, driver, monkeypatch):
        _answers_badly(monkeypatch, driver, "ResetAllError",
                       ANSWERS["cut short"])
        with pytest.raises(Unreadable) as caught:
            driver._call("ResetAllError")
        assert "not known whether the controller carried it out" in str(
            caught.value)

    def test_a_read_does_not(self, driver, monkeypatch):
        _answers_badly(monkeypatch, driver, "GetRobotErrorCode",
                       ANSWERS["cut short"])
        with pytest.raises(Unreadable) as caught:
            driver._call("GetRobotErrorCode")
        assert "carried it out" not in str(caught.value)
