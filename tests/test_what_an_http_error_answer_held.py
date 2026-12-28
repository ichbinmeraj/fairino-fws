"""What an HTTP error answer of the controller held is written down.

The controller's own server has answered calls with "HTTP 408 Request
Timeout" on an FR20 on robot software 3.9.8: a program load and the read
after it (23 Dec 2026), a load (26 Dec), and two questions of a path check
and a start (28 Dec). Why is not known. Of each of those answers the
gateway kept the status line and nothing else. What the server called
itself, what it sent with the status and how long after the request it
came were gone by the time somebody asked.

Now the driver notes each such answer: the call, the status, how long the
call had had the link, the headers, and the beginning of the body where
the library read one. The journal has one line for each, on one line
whatever the answer held, the event stream has `driver.http_error`, and
GET /system/health counts them and names the last.

The driver reads nothing for this that it did not read before. The
library reads the body of such an answer to its end where the answer says
how long it is, and throws it away; the beginning of that is kept. So a
call takes as long as it took and ends the way it ended, and what its
caller is told is the same: the answer could not be read, and for a
command nobody knows whether it was carried out.

The simulator sends a body with its status when a test asks for one
(FakeController.answer_with_http, body=). What that controller's answers
held is exactly what is not known, so every body here is made up.
"""
from __future__ import annotations

import http.client
import json
import socket
import threading
import time
import xmlrpc.client

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import driver as driver_mod
from fws.driver import RobotDriver, Unreadable

API = "/api/v1"

#: Made up. No answer of a controller's has been kept.
BODY = (b"<HTML><HEAD><TITLE>Error 408</TITLE></HEAD><BODY><H1>Error 408"
        b"</H1><P>made up for a test</P></BODY></HTML>")

#: A read the simulator answers and nothing in the gateway asks by itself.
ONLY_HERE = "GetSDKVersion"

SAID = "[robot] the controller answered a call with an HTTP error: "


def _post(fake, method: str) -> tuple[int, str, dict, bytes]:
    """One call to the simulator's port, as raw HTTP."""
    conn = http.client.HTTPConnection(fake.host, fake.rpc_port, timeout=3.0)
    try:
        conn.request("POST", "/RPC2", xmlrpc.client.dumps((), method),
                     {"Content-Type": "text/xml"})
        r = conn.getresponse()
        return r.status, r.reason, dict(r.getheaders()), r.read()
    finally:
        conn.close()


class Says:
    """A server that answers each request with the bytes it was given: the
    first request with the first of them, and so on, and every later one
    with the last. It answers after `wait_s`, and then keeps the connection
    for `hold_s` before it closes it. For the answers the simulator does
    not give: one that does not say how long its body is, one that is cut
    short, one with many headers, one that is no HTTP."""

    def __init__(self, *answers: bytes, wait_s: float = 0.0,
                 hold_s: float = 0.0) -> None:
        self._answers = list(answers)
        self._wait_s, self._hold_s = wait_s, hold_s
        self._listening = socket.socket()
        self._listening.bind(("127.0.0.1", 0))
        self._listening.listen(8)
        self._listening.settimeout(0.1)
        self.port = self._listening.getsockname()[1]
        self._closing = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._closing.is_set():
            try:
                conn, _ = self._listening.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                conn.settimeout(3.0)
                seen = b""
                try:
                    while b"</methodCall>" not in seen:
                        piece = conn.recv(65536)
                        if not piece:
                            break
                        seen += piece
                    self._closing.wait(self._wait_s)
                    conn.sendall(self._answers.pop(0)
                                 if len(self._answers) > 1
                                 else self._answers[0])
                    self._closing.wait(self._hold_s)
                except OSError:
                    pass

    def close(self) -> None:
        self._closing.set()
        self._thread.join(3.0)
        self._listening.close()


@pytest.fixture
def says():
    """says(answer, ...) gives a driver whose controller answers so."""
    servers = []

    def make(*answers: bytes, **how) -> RobotDriver:
        server = Says(*answers, **how)
        servers.append(server)
        return RobotDriver("127.0.0.1", timeout=3.0, port=server.port)

    yield make
    for server in servers:
        server.close()


# ------------------------------------------------------------ the simulator

class TestTheSimulatorSendsABodyWithItsStatus:
    def test_the_body_and_its_length(self, fake):
        fake.answer_with_http(ONLY_HERE, body=BODY)
        status, reason, headers, body = _post(fake, ONLY_HERE)
        assert (status, reason) == (408, "Request Timeout")
        assert headers["Content-Length"] == str(len(BODY))
        assert body == BODY

    def test_without_one_the_answer_is_empty_as_before(self, fake):
        fake.answer_with_http(ONLY_HERE)
        status, _reason, headers, body = _post(fake, ONLY_HERE)
        assert status == 408
        assert headers["Content-Length"] == "0"
        assert body == b""

    def test_the_call_after_it_is_answered_as_usual(self, fake, driver):
        fake.answer_with_http(ONLY_HERE, body=BODY)
        with pytest.raises(Unreadable):
            driver._call(ONLY_HERE)
        assert driver._call(ONLY_HERE)[0] == 0


# --------------------------------------------------------------- the driver

class TestTheDriverNotesIt:
    def _lost(self, fake, driver, **with_it) -> dict:
        fake.answer_with_http(ONLY_HERE, **with_it)
        with pytest.raises(Unreadable):
            driver._call(ONLY_HERE)
        return driver.http_errors["last"]

    def test_the_caller_is_told_what_it_was_told_before(self, fake, driver):
        fake.answer_with_http(ONLY_HERE, body=BODY)
        with pytest.raises(Unreadable) as caught:
            driver._call(ONLY_HERE)
        assert str(caught.value) == (
            f"{ONLY_HERE}: the answer could not be read (HTTP 408 Request "
            f"Timeout).")
        assert caught.value.why == "HTTP 408 Request Timeout"

    def test_the_call_and_the_status(self, fake, driver):
        last = self._lost(fake, driver, body=BODY)
        assert (last["method"], last["status"], last["reason"]) == (
            ONLY_HERE, 408, "Request Timeout")

    def test_when_it_came(self, fake, driver):
        before = time.time()
        last = self._lost(fake, driver, body=BODY)
        assert before <= last["at"] <= time.time()
        assert 0.0 <= last["after_s"] < 2.0

    def test_the_headers(self, fake, driver):
        last = self._lost(fake, driver, body=BODY)
        assert last["headers"]["Content-Length"] == str(len(BODY))
        # What the simulator's server calls itself. A controller's is not
        # on record.
        assert last["headers"]["Server"].startswith("BaseHTTP")

    def test_the_body(self, fake, driver):
        last = self._lost(fake, driver, body=BODY)
        assert last["body"] == BODY.decode()
        assert last["body_bytes"] == len(BODY)

    def test_an_answer_without_a_body_has_none(self, fake, driver):
        last = self._lost(fake, driver)
        assert (last["body"], last["body_bytes"]) == ("", 0)

    def test_of_a_long_body_only_the_beginning_is_kept(self, fake, driver):
        last = self._lost(fake, driver, body=b"x" * 5000)
        assert last["body"] == "x" * driver_mod.ERROR_BODY_BYTES
        assert last["body_bytes"] == 5000

    def test_a_body_that_is_no_text_is_kept_as_text(self, fake, driver):
        last = self._lost(fake, driver, body=b"\xff\xfe\x00ok")
        assert last["body"].endswith("\x00ok")
        json.dumps(last)

    def test_of_a_long_reason_only_the_beginning_is_kept(self, fake, driver):
        last = self._lost(fake, driver, reason="x" * 5000)
        assert last["reason"] == "x" * driver_mod.ERROR_HEADER_CHARS

    def test_they_are_counted_by_status(self, fake, driver):
        self._lost(fake, driver, body=BODY)
        self._lost(fake, driver)
        self._lost(fake, driver, status=503, reason="Service Unavailable")
        assert driver.http_errors["count"] == 3
        assert driver.http_errors["by_status"] == {"408": 2, "503": 1}
        assert driver.http_errors["last"]["status"] == 503

    def test_whoever_listens_is_told_which_one_it_is(self, fake, driver):
        told = []
        driver.on_http_error = lambda note, nth: told.append((note, nth))
        first = self._lost(fake, driver, body=BODY)
        second = self._lost(fake, driver)
        assert told == [(first, 1), (second, 2)]

    def test_and_is_told_with_the_link_given_back(self, fake, driver):
        """A listener that takes its time keeps no other call waiting, a
        stop's included."""
        got = []

        def listens(note, nth):
            def asks():
                try:
                    got.append(driver._call("GetSoftwareVersion",
                                            lock_wait_s=0)[0])
                except Exception as e:
                    got.append(e)

            other = threading.Thread(target=asks)
            other.start()
            other.join(5.0)

        driver.on_http_error = listens
        self._lost(fake, driver)
        assert got == [0]

    def test_a_listener_that_fails_does_not_change_the_answer(
            self, fake, driver):
        def fails(note, nth):
            raise RuntimeError("the listener fell over")

        driver.on_http_error = fails
        fake.answer_with_http(ONLY_HERE, body=BODY)
        with pytest.raises(Unreadable):
            driver._call(ONLY_HERE)
        assert driver.http_errors["count"] == 1

    def test_a_command_is_noted_like_a_read(self, fake, driver):
        fake.answer_with_http("ProgramLoad", body=BODY)
        with pytest.raises(Unreadable) as caught:
            driver._call("ProgramLoad", "/fruser/one.lua")
        assert caught.value.maybe_carried_out
        assert driver.http_errors["last"]["method"] == "ProgramLoad"

    def test_and_so_is_a_call_of_a_stop(self, fake, driver):
        fake.answer_with_http("StopMotion")
        with pytest.raises(Unreadable):
            driver.stop_call("StopMotion")
        assert driver.http_errors["last"]["method"] == "StopMotion"

    def test_an_answer_that_is_read_is_not_noted(self, fake, driver):
        assert driver._call(ONLY_HERE)[0] == 0
        assert driver.http_errors == {"count": 0, "by_status": {},
                                      "last": None}

    def test_an_error_code_of_the_controller_is_not_noted(self, fake, driver):
        """A call the controller does not know is answered "200" with a
        fault inside. That is an answer, and none of these."""
        with pytest.raises(driver_mod.ControllerFault):
            driver._call("NoSuchCall")
        assert driver.http_errors["count"] == 0


class TestNothingIsReadThatWasNotReadBefore:
    """The library reads the body of an HTTP error answer where the answer
    says how long it is, and not otherwise. What is kept is the beginning
    of that. A body of unknown length would be read until the server
    closes, and no call waits for that: a stop's would wait too."""

    def test_a_body_of_unknown_length_is_not_waited_for(self, says):
        driver = says(b"HTTP/1.1 408 Request Timeout\r\n"
                      b"Server: made-up/1.0\r\n\r\n" + BODY, hold_s=3.0)
        asked = time.monotonic()
        with pytest.raises(Unreadable) as caught:
            driver._call(ONLY_HERE)
        assert time.monotonic() - asked < 1.5
        assert caught.value.why == "HTTP 408 Request Timeout"
        last = driver.http_errors["last"]
        assert last["headers"] == {"Server": "made-up/1.0"}
        assert (last["body"], last["body_bytes"]) == ("", 0)

    def test_a_body_that_is_cut_short_is_kept_as_far_as_it_came(self, says):
        driver = says(b"HTTP/1.1 408 Request Timeout\r\n"
                      b"Content-Length: 300\r\n\r\n" + b"made up, and cut")
        with pytest.raises(Unreadable) as caught:
            driver._call(ONLY_HERE)
        # As before: the library's word for it, and not the status.
        assert caught.value.why == (
            "IncompleteRead: IncompleteRead(16 bytes read, 284 more "
            "expected)")
        last = driver.http_errors["last"]
        assert (last["status"], last["reason"]) == (408, "Request Timeout")
        assert (last["body"], last["body_bytes"]) == ("made up, and cut", 16)

    def test_how_long_the_call_had_the_link(self, says):
        driver = says(b"HTTP/1.1 408 Request Timeout\r\n"
                      b"Content-Length: 0\r\n\r\n", wait_s=0.3)
        with pytest.raises(Unreadable):
            driver._call(ONLY_HERE)
        assert 0.25 <= driver.http_errors["last"]["after_s"] < 2.0

    def test_of_many_headers_and_long_ones_only_so_much_is_kept(self, says):
        many = b"".join(b"X-Made-Up-%d: %d\r\n" % (n, n) for n in range(60))
        driver = says(b"HTTP/1.1 408 Request Timeout\r\n"
                      b"X-Long: " + b"y" * 5000 + b"\r\n" + many
                      + b"Content-Length: 0\r\n\r\n")
        with pytest.raises(Unreadable):
            driver._call(ONLY_HERE)
        headers = driver.http_errors["last"]["headers"]
        assert len(headers) == driver_mod.ERROR_HEADERS
        assert headers["X-Long"] == "y" * driver_mod.ERROR_HEADER_CHARS

    def test_an_answer_of_the_call_before_is_not_taken_for_this_one(
            self, says):
        """One connection object serves every call. What comes back for
        the second call here is no HTTP, and so no HTTP error either."""
        driver = says(b"HTTP/1.1 408 Request Timeout\r\n"
                      b"Content-Length: 0\r\n\r\n",
                      b"no status line at all\r\n\r\n")
        with pytest.raises(Unreadable):
            driver._call(ONLY_HERE)
        with pytest.raises(Unreadable) as caught:
            driver._call(ONLY_HERE)
        assert "BadStatusLine" in caught.value.why
        assert driver.http_errors["count"] == 1

    def test_an_answer_with_status_200_keeps_nothing(self, says):
        """Its body is the answer, read in pieces by the library's parser.
        Here it is no XML-RPC answer, which is another failure than an HTTP
        error."""
        driver = says(b"HTTP/1.1 200 OK\r\nContent-Length: 11\r\n\r\n"
                      b"not an answ")
        with pytest.raises(Unreadable):
            driver._call(ONLY_HERE)
        assert driver.http_errors["count"] == 0


# -------------------------------------------------------------- the gateway

def _until(pred, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return bool(pred())


@pytest.fixture
def client(fake, tmp_path):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    with TestClient(app_mod.app) as c:
        assert _until(lambda: app_mod.capabilities.probed_at is not None,
                      timeout=10.0), "the first sweep never ended"
        app_mod.control._leases.clear()
        yield c
        app_mod.control._leases.clear()


def _said(text: str) -> list[dict]:
    """What the journal's lines about HTTP error answers say."""
    return [json.loads(line[len(SAID):]) for line in text.splitlines()
            if line.startswith(SAID)]


class TestTheGatewaySaysIt:
    def _lose(self, fake, **with_it) -> None:
        fake.answer_with_http(ONLY_HERE, **with_it)
        with pytest.raises(Unreadable):
            app_mod.driver._call(ONLY_HERE)

    def test_the_journal_has_a_line_for_it(self, client, fake, capsys):
        capsys.readouterr()
        self._lose(fake, body=BODY)
        said = _said(capsys.readouterr().out)
        assert len(said) == 1, said
        line = said[0]
        assert (line["method"], line["status"], line["reason"]) == (
            ONLY_HERE, 408, "Request Timeout")
        assert 0.0 <= line["after_s"] < 2.0
        assert line["headers"]["Content-Length"] == str(len(BODY))
        assert line["headers"]["Server"].startswith("BaseHTTP")
        assert (line["body"], line["body_bytes"]) == (
            BODY.decode(), len(BODY))

    def test_the_line_is_one_line_whatever_the_answer_held(
            self, client, fake, capsys):
        """What a device at the controller's address sends is text from
        outside: it starts no line of its own in the journal and colours
        nobody's terminal."""
        capsys.readouterr()
        held = b"first\r\nsecond\n\x1b[31mthird\x00"
        self._lose(fake, reason="Request\x1b[31m Timeout", body=held)
        out = capsys.readouterr().out
        assert "\x1b" not in out and "\x00" not in out and "\r" not in out
        about = [line for line in out.splitlines() if "first" in line]
        assert len(about) == 1, out
        assert about[0].startswith(SAID)
        assert "first\\r\\nsecond\\n\\u001b[31mthird\\u0000" in about[0]
        said = _said(out)
        assert said[0]["body"] == held.decode()
        assert said[0]["reason"] == "Request\x1b[31m Timeout"

    def test_health_counts_them_and_names_the_last(self, client, fake):
        self._lose(fake, body=BODY)
        self._lose(fake, status=503, reason="Service Unavailable")
        told = client.get(f"{API}/system/health").json()[
            "controller_http_errors"]
        assert told["count"] == 2
        assert told["by_status"] == {"408": 1, "503": 1}
        assert (told["last"]["method"], told["last"]["status"],
                told["last"]["reason"]) == (
                    ONLY_HERE, 503, "Service Unavailable")
        assert 0.0 <= told["last"]["after_s"] < 2.0
        assert told["last"]["at"] <= time.time()

    def test_health_does_not_say_what_the_answer_held(self, client, fake):
        """Health is read without a key. What a device sent with its status
        is in the journal and in the event."""
        self._lose(fake, body=BODY)
        last = client.get(f"{API}/system/health").json()[
            "controller_http_errors"]["last"]
        assert sorted(last) == ["after_s", "at", "method", "reason",
                                "status"]

    def test_health_says_none_where_there_was_none(self, client):
        told = client.get(f"{API}/system/health").json()[
            "controller_http_errors"]
        assert told == {"count": 0, "by_status": {}, "last": None}

    def test_it_is_an_event(self, client, fake, monkeypatch):
        published = []
        monkeypatch.setattr(app_mod.bus, "on_publish", published.append)
        self._lose(fake, body=BODY)
        events = [e for e in published if e["kind"] == "driver.http_error"]
        assert len(events) == 1
        event = events[0]
        assert (event["method"], event["status"], event["reason"]) == (
            ONLY_HERE, 408, "Request Timeout")
        assert 0.0 <= event["after_s"] < 2.0
        assert event["headers"]["Content-Length"] == str(len(BODY))
        assert (event["body"], event["body_bytes"]) == (
            BODY.decode(), len(BODY))
        json.dumps(event)

    def test_past_a_number_of_lines_they_are_counted_only(
            self, client, fake, capsys, monkeypatch):
        """A device that answers every call with an HTTP error is no
        controller, and its answers must not fill the journal."""
        monkeypatch.setattr(app_mod, "HTTP_ERRORS_SAID", 2)
        published = []
        monkeypatch.setattr(app_mod.bus, "on_publish", published.append)
        capsys.readouterr()
        for _ in range(5):
            self._lose(fake)
        out = capsys.readouterr().out
        assert len(_said(out)) == 2, out
        assert out.count("are counted and not written here") == 1, out
        assert client.get(f"{API}/system/health").json()[
            "controller_http_errors"]["count"] == 5
        assert len([e for e in published
                    if e["kind"] == "driver.http_error"]) == 5

    def test_only_of_the_driver_the_gateway_holds(
            self, client, fake, capsys, monkeypatch):
        """A call of an earlier gateway's driver can end after the next
        gateway is built. Its answer is that driver's to count."""
        published = []
        monkeypatch.setattr(app_mod.bus, "on_publish", published.append)
        earlier = RobotDriver(fake.host, timeout=3.0, port=fake.rpc_port)
        earlier.on_http_error = (
            lambda note, nth: app_mod._note_http_error(earlier, note, nth))
        capsys.readouterr()
        fake.answer_with_http(ONLY_HERE, body=BODY)
        with pytest.raises(Unreadable):
            earlier._call(ONLY_HERE)
        assert earlier.http_errors["count"] == 1
        assert _said(capsys.readouterr().out) == []
        assert [e for e in published
                if e["kind"] == "driver.http_error"] == []
