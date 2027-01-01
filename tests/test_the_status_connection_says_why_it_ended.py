"""When the status connection ends, the gateway says so, and CNDE is back sooner.

On an FR20 on robot software 3.9.8 the gateway's status stream stood still
for 3.09 s right after a program start, twice in 15 starts (28 Dec 2026).
The CNDE reader takes a feed that is silent for a second as dead, closes
it, and then waited two seconds before it connected again: 3.09 s with the
time a new connection takes. Nothing was written to the log, and the only
trace was that the speed read as not known afterwards.

So both readers now say it. When a connection that carried frames ends,
there is a line in the log with the reason, and a second one when frames
come again, with how long the stream stood still. The snapshot and the
health answer carry the same as `last_loss`.

And the CNDE reader is back sooner. After a connection that had lasted, it
makes its next attempt at once, and gives that attempt up when the next one
is due, which comes when it always came: two seconds after the loss. So the
attempt at once takes the place of a wait, and status is never away for
longer than before. The reader of the 8083 frame keeps its wait: that port
serves one client.

All of it against the simulator, whose CNDE server can be made silent
(`cnde_go_silent`): whether a real feed goes silent or is closed then was
not recorded.
"""
from __future__ import annotations

import logging
import socket
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import cnde, telemetry
from fws import config as config_mod
from fws.testing import FakeController

PERIOD_MS = 20
#: The CNDE reader's own two waits (fws/cnde.py).
QUIET_S = 1.0
RETRY_S = 2.0
#: The wait of the 8083 reader before it connects again (fws/telemetry.py).
BACK_OFF_S = 2.0
HEALTH = "/api/v1/system/health"


def _wait(pred, timeout=5.0, what="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


def _texts(caplog):
    return [r.getMessage() for r in caplog.records]


@pytest.fixture
def fake():
    with FakeController.for_release("v3.9.8", jog_start_latency_s=0.05,
                                    transfer_port_delay_s=0.05) as c:
        yield c


@pytest.fixture
def reader(fake):
    r = cnde.CndeTelemetry(fake.host, fake.cnde_port, period_ms=PERIOD_MS)
    r.start()
    _wait(lambda: r.snapshot()["fresh"], what="a fresh CNDE frame")
    yield r
    r.close()


def _lasted(reader):
    """Let the connection the reader has now be one that has lasted."""
    time.sleep(RETRY_S + 0.2)
    assert reader.snapshot()["fresh"]


def _stood_still(reader, cut):
    """Cut the feed with `cut` and say for how long no frame came, as a
    client sees it: from a frame before the cut to a frame on a new
    connection. Never less than the time the stream stood still."""
    number = reader.link()[1]
    last = reader.snapshot()["ts"]
    cut()
    _wait(lambda: (reader.link() or ("", number))[1] > number
          and reader.snapshot()["ts"] > last and reader.snapshot()["fresh"],
          timeout=8.0, what="frames on a new connection")
    return reader.snapshot()["ts"] - last


class TestTheSimulatorCanGoSilent:
    def test_a_silent_feed_stays_open_and_sends_nothing(self, fake):
        s = socket.create_connection((fake.host, fake.cnde_port), timeout=2)
        try:
            split = cnde.Splitter()
            s.sendall(cnde.pack(cnde.T_OUTPUT_CONFIG, cnde.config_payload(
                PERIOD_MS, cnde.CORE)))
            s.sendall(cnde.pack(cnde.T_START, b"", 1))
            got = []
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not got:
                got += [f for f in split.feed(s.recv(4096))
                        if f[1] == cnde.T_DATA]
            assert got, "no data frame before the silence"
            fake.cnde_go_silent()
            time.sleep(0.2)
            s.settimeout(0.05)
            while True:                     # what was still on its way
                try:
                    if not s.recv(4096):
                        raise AssertionError("the connection was closed")
                except TimeoutError:
                    break
            s.settimeout(0.5)
            with pytest.raises(TimeoutError):
                s.recv(4096)
        finally:
            s.close()

    def test_a_connection_made_after_the_silence_gets_frames(
            self, reader, fake):
        fake.cnde_go_silent()
        out = cnde.probe(fake.host, fake.cnde_port)
        assert out["available"] is True

    def test_it_counts_the_connections_it_took(self, reader, fake):
        before = fake.cnde_served
        assert before >= 1
        cnde.probe(fake.host, fake.cnde_port)
        assert fake.cnde_served == before + 1

    def test_it_can_take_a_connection_and_answer_nothing(self, fake):
        fake.cnde_answers = False
        s = socket.create_connection((fake.host, fake.cnde_port), timeout=2)
        try:
            s.sendall(cnde.pack(cnde.T_OUTPUT_CONFIG, cnde.config_payload(
                PERIOD_MS, cnde.CORE)))
            s.settimeout(0.5)
            with pytest.raises(TimeoutError):
                s.recv(4096)
        finally:
            s.close()
        assert fake.cnde_served == 1


class TestAFeedThatGoesSilent:
    def test_frames_are_back_a_second_after_the_silence_began(
            self, reader, fake):
        _lasted(reader)
        gap = _stood_still(reader, fake.cnde_go_silent)
        # The second of silence that the reader waits for, and no more than
        # the time a new connection takes. It was that and two seconds.
        assert QUIET_S <= gap < QUIET_S + 0.8, gap

    def test_the_log_says_why_and_for_how_long(self, reader, fake, caplog):
        _lasted(reader)
        with caplog.at_level(logging.DEBUG, logger="fws.cnde"):
            _stood_still(reader, fake.cnde_go_silent)
            _wait(lambda: len(caplog.records) >= 2, what="the log")
        ended, back = caplog.records
        # Both as warnings: the gateway's server shows nothing below one.
        assert ended.levelno == back.levelno == logging.WARNING
        assert "CNDE status connection 1 ended after " in ended.getMessage()
        assert ended.getMessage().endswith(" frames: no data for 1 s")
        assert back.getMessage().startswith(
            "CNDE status connection 2 carries frames again: the stream "
            "stood still for 1.")

    def test_the_snapshot_says_what_became_of_the_connection_before(
            self, reader, fake):
        assert reader.snapshot()["last_loss"] is None
        _lasted(reader)
        gap = _stood_still(reader, fake.cnde_go_silent)
        loss = reader.snapshot()["last_loss"]
        assert loss["number"] == 1
        assert loss["reason"] == "no data for 1 s"
        assert loss["lasted_s"] >= RETRY_S
        assert loss["frames"] > 50
        assert QUIET_S <= loss["stood_still_s"] <= gap + 0.02
        assert time.time() - loss["at"] < 10

    def test_the_readers_error_names_the_silence(self, reader, fake):
        """It read `TimeoutError: timed out`, as a port that does not
        answer reads."""
        fake.cnde_answers = False       # so that no new connection clears it
        fake.cnde_go_silent()
        _wait(lambda: reader.snapshot()["last_loss"] is not None,
              what="the loss")
        assert reader.snapshot()["error"] == (
            "ConnectionError: no data for 1 s")

    def test_while_the_stream_stands_still_the_gap_is_not_known_yet(
            self, fake):
        r = cnde.CndeTelemetry(fake.host, fake.cnde_port,
                               period_ms=PERIOD_MS)
        r.start()
        try:
            _wait(lambda: r.snapshot()["fresh"], what="a fresh frame")
            fake.has_cnde = False           # nothing to connect to next
            fake.cnde_go_silent()
            _wait(lambda: r.snapshot()["last_loss"] is not None,
                  what="the loss")
            loss = r.snapshot()["last_loss"]
            assert loss["stood_still_s"] is None
            assert not r.snapshot()["connected"]
        finally:
            r.close()


class TestAControllerThatHangsUp:
    def test_frames_are_back_at_once(self, reader, fake):
        _lasted(reader)
        gap = _stood_still(reader, fake.drop_status_clients)
        assert gap < 0.8, gap           # it was two seconds and more

    def test_the_reason_is_the_closed_connection(self, reader, fake):
        _lasted(reader)
        _stood_still(reader, fake.drop_status_clients)
        assert "closed" in reader.snapshot()["last_loss"]["reason"]


class TestAConnectionThatKeepsEnding:
    def test_it_is_not_asked_for_in_a_loop(self, reader, fake):
        _lasted(reader)
        fake.cnde_ends_after_start = True
        before = fake.cnde_served
        fake.drop_status_clients()
        time.sleep(RETRY_S + 1.0)
        # One attempt at once, because the connection before had lasted,
        # and then one every two seconds as before.
        assert 1 <= fake.cnde_served - before <= 3, fake.cnde_served - before

    def test_a_connection_that_ended_young_is_waited_for(self, reader, fake):
        # The reader's first connection is a fraction of a second old.
        before = fake.cnde_served
        t0 = time.monotonic()
        fake.drop_status_clients()
        _wait(lambda: fake.cnde_served > before, what="the next attempt")
        assert time.monotonic() - t0 >= RETRY_S - 0.3

    def test_only_the_connection_that_carried_frames_is_a_loss(
            self, reader, fake, caplog):
        _lasted(reader)
        fake.cnde_ends_after_start = True
        before = fake.cnde_served
        with caplog.at_level(logging.DEBUG, logger="fws.cnde"):
            fake.drop_status_clients()
            _wait(lambda: fake.cnde_served >= before + 2, timeout=6.0,
                  what="two connections that ended at once")
            time.sleep(0.2)
        # The two that were made and ended without a frame are in neither.
        assert len(caplog.records) == 1, _texts(caplog)
        assert "CNDE status connection 1 ended" in _texts(caplog)[0]
        loss = reader.snapshot()["last_loss"]
        assert loss["number"] == 1
        assert loss["stood_still_s"] is None

    def test_the_gap_is_counted_from_the_last_frame_there_was(
            self, reader, fake):
        _lasted(reader)
        fake.cnde_ends_after_start = True
        before = fake.cnde_served
        last = reader.snapshot()["ts"]
        fake.drop_status_clients()
        _wait(lambda: fake.cnde_served >= before + 1,
              what="a connection that ended at once")
        fake.cnde_ends_after_start = False
        _wait(lambda: reader.snapshot()["fresh"], timeout=6.0,
              what="frames again")
        gap = reader.snapshot()["ts"] - last
        loss = reader.snapshot()["last_loss"]
        # The connection in between carried nothing, so it ended no gap.
        assert loss["number"] == 1
        assert RETRY_S - 0.3 <= loss["stood_still_s"] <= gap + 0.02


class TestAnAttemptAtOnceThatGetsNoAnswer:
    def test_the_next_attempt_comes_when_it_always_came(self, reader, fake):
        _lasted(reader)
        fake.cnde_answers = False
        before = fake.cnde_served
        t0 = time.monotonic()
        fake.drop_status_clients()
        _wait(lambda: fake.cnde_served >= before + 1,
              what="the attempt at once")
        assert time.monotonic() - t0 < 0.5
        _wait(lambda: fake.cnde_served >= before + 2, timeout=8.0,
              what="the next attempt")
        # Two seconds after the loss. The attempt made at once would wait
        # three seconds for its answer, and was given up for this one.
        assert RETRY_S - 0.3 <= time.monotonic() - t0 < RETRY_S + 0.7

    def test_frames_are_back_with_the_attempt_that_is_answered(
            self, reader, fake):
        _lasted(reader)
        fake.cnde_answers = False
        before = fake.cnde_served
        last = reader.snapshot()["ts"]
        fake.drop_status_clients()
        _wait(lambda: fake.cnde_served >= before + 1,
              what="the attempt at once")
        fake.cnde_answers = True        # for connections made from now on
        _wait(lambda: reader.snapshot()["fresh"], timeout=8.0,
              what="frames again")
        # As long as it took before there was an attempt at once.
        assert reader.snapshot()["ts"] - last < RETRY_S + 0.8


class TestAReaderThatIsStopped:
    def test_stopping_it_is_no_loss(self, fake, caplog):
        r = cnde.CndeTelemetry(fake.host, fake.cnde_port,
                               period_ms=PERIOD_MS)
        r.start()
        _wait(lambda: r.snapshot()["fresh"], what="a fresh frame")
        with caplog.at_level(logging.DEBUG, logger="fws.cnde"):
            r.close()
            time.sleep(0.3)
        assert _texts(caplog) == []
        assert r.snapshot()["last_loss"] is None

    def test_a_port_that_never_answered_is_no_loss(self, caplog):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        r = cnde.CndeTelemetry("127.0.0.1", port, period_ms=PERIOD_MS)
        with caplog.at_level(logging.DEBUG, logger="fws.cnde"):
            r.start()
            time.sleep(0.6)
            r.close()
        assert _texts(caplog) == []
        assert r.snapshot()["last_loss"] is None

    def test_a_feed_that_never_sent_a_frame_is_no_loss(self, fake, caplog):
        fake.cnde_ends_after_start = True
        r = cnde.CndeTelemetry(fake.host, fake.cnde_port,
                               period_ms=PERIOD_MS)
        with caplog.at_level(logging.DEBUG, logger="fws.cnde"):
            r.start()
            _wait(lambda: r.links >= 1 and not r.snapshot()["connected"],
                  what="a connection that was made and ended")
            r.close()
        assert _texts(caplog) == []
        assert r.snapshot()["last_loss"] is None


# --------------------------------------------------------- the 8083 frame
class TestTheReaderOfThe8083Frame:
    @pytest.fixture
    def frame_reader(self, fake):
        r = telemetry.Telemetry(fake.host, fake.stream_port)
        r.start()
        _wait(lambda: r.snapshot()["fresh"], what="a fresh 8083 frame")
        yield r
        r.close()

    def test_it_says_that_the_controller_closed_the_stream(
            self, frame_reader, fake, caplog):
        assert frame_reader.snapshot()["last_loss"] is None
        with caplog.at_level(logging.DEBUG, logger="fws.telemetry"):
            fake.drop_status_clients()
            _wait(lambda: frame_reader.snapshot()["last_loss"] is not None,
                  what="the loss")
            loss = frame_reader.snapshot()["last_loss"]
            assert loss["number"] == 1
            assert loss["reason"] == "controller closed the stream"
            assert loss["frames"] >= 1
            assert loss["stood_still_s"] is None
            _wait(lambda: frame_reader.snapshot()["last_loss"]
                  ["stood_still_s"] is not None, timeout=6.0,
                  what="frames again")
        ended, back = caplog.records
        assert ended.levelno == back.levelno == logging.WARNING
        assert "8083 status connection 1 ended after " in ended.getMessage()
        assert ended.getMessage().endswith(
            " frames: controller closed the stream")
        assert back.getMessage().startswith(
            "8083 status connection 2 carries frames again: the stream "
            "stood still for 2.")

    def test_its_wait_before_the_next_connection_is_as_it_was(
            self, frame_reader, fake):
        fake.drop_status_clients()
        _wait(lambda: (frame_reader.snapshot()["last_loss"] or {}).get(
            "stood_still_s") is not None, timeout=6.0, what="frames again")
        still = frame_reader.snapshot()["last_loss"]["stood_still_s"]
        assert BACK_OFF_S <= still < BACK_OFF_S + 0.8, still

    def test_it_says_that_the_stream_went_silent(
            self, fake, monkeypatch, caplog):
        monkeypatch.setattr(telemetry, "QUIET_S", 0.5)
        r = telemetry.Telemetry(fake.host, fake.stream_port)
        r.start()
        try:
            _wait(lambda: r.snapshot()["fresh"], what="a fresh 8083 frame")
            with caplog.at_level(logging.DEBUG, logger="fws.telemetry"):
                fake.stream_period = 60.0   # the next frame is a minute off
                _wait(lambda: r.snapshot()["last_loss"] is not None,
                      what="the loss")
            assert r.snapshot()["last_loss"]["reason"] == "no data for 0.5 s"
            assert _texts(caplog)[0].endswith(" frames: no data for 0.5 s")
            # It read `TimeoutError: timed out`.
            assert r.snapshot()["error"] == (
                "ConnectionError: no data for 0.5 s")
        finally:
            r.close()

    def test_a_connection_that_carried_no_frame_is_no_loss(
            self, fake, monkeypatch, caplog):
        monkeypatch.setattr(telemetry, "QUIET_S", 0.3)
        # 8083 serves one client: the reader's connection is taken and
        # gets no frame while this one is there.
        other = socket.create_connection((fake.host, fake.stream_port),
                                         timeout=2)
        try:
            _wait(lambda: fake._stream_client_connected,
                  what="the other client to be served")
            r = telemetry.Telemetry(fake.host, fake.stream_port)
            with caplog.at_level(logging.DEBUG, logger="fws.telemetry"):
                r.start()
                _wait(lambda: r.links >= 1
                      and not r.snapshot()["connected"],
                      what="its connection to end")
                r.close()
            assert _texts(caplog) == []
            assert r.snapshot()["last_loss"] is None
        finally:
            other.close()

    def test_stopping_it_is_no_loss(self, fake, monkeypatch, caplog):
        monkeypatch.setattr(telemetry, "QUIET_S", 0.3)
        r = telemetry.Telemetry(fake.host, fake.stream_port)
        r.start()
        _wait(lambda: r.snapshot()["fresh"], what="a fresh 8083 frame")
        with caplog.at_level(logging.DEBUG, logger="fws.telemetry"):
            r.close()
            fake.stream_period = 60.0
            time.sleep(0.6)
        assert _texts(caplog) == []
        assert r.snapshot()["last_loss"] is None


# ------------------------------------------------------------ the gateway
@pytest.fixture
def client(fake, tmp_path):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.telemetry_source": "cnde",
        "robot.cnde_port": fake.cnde_port,
        "robot.cnde_period_ms": PERIOD_MS,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    with TestClient(app_mod.app) as c:
        _wait(lambda: app_mod.telemetry.snapshot().get("fresh"),
              what="fresh status")
        yield c


def _health(client):
    return client.get(HEALTH).json()


class TestTheHealthAnswer:
    def test_before_a_loss_it_names_none(self, client):
        health = _health(client)
        assert health["status_connection"] == {"source": "cnde", "number": 1}
        assert health["status_connection_last_loss"] is None

    def test_while_there_is_no_connection_it_says_why(self, client, fake):
        fake.has_cnde = False               # nothing to connect to next
        fake.cnde_go_silent()
        _wait(lambda: _health(client)["status_connection_last_loss"],
              what="the loss")
        health = _health(client)
        assert health["status_connection"] is None
        loss = health["status_connection_last_loss"]
        assert loss["number"] == 1
        assert loss["reason"] == "no data for 1 s"
        assert loss["stood_still_s"] is None

    def test_after_a_loss_it_says_why_and_for_how_long(self, client, fake):
        time.sleep(RETRY_S + 0.2)
        fake.cnde_go_silent()
        _wait(lambda: (_health(client)["status_connection"]
                       or {}).get("number") == 2,
              timeout=8.0, what="the second connection")
        _wait(lambda: _health(client)["status_connection_last_loss"]
              ["stood_still_s"] is not None, what="the gap")
        loss = _health(client)["status_connection_last_loss"]
        assert loss["number"] == 1
        assert loss["reason"] == "no data for 1 s"
        assert QUIET_S <= loss["stood_still_s"] < QUIET_S + 0.8

    def test_the_speed_is_still_not_known_after_it(self, client, fake):
        lease = client.post("/api/v1/control", json={
            "client_id": "someone", "domains": ["motion"]}).json()
        r = client.put("/api/v1/robot/speed", json={"percent": 50},
                       headers={"X-FWS-Control-Token": lease["token"]})
        assert r.status_code == 200, r.text
        assert client.get("/api/v1/robot/speed").json()["known"] is True
        time.sleep(RETRY_S + 0.2)
        fake.cnde_go_silent()
        _wait(lambda: (_health(client)["status_connection"]
                       or {}).get("number") == 2,
              timeout=8.0, what="the second connection")
        speed = client.get("/api/v1/robot/speed").json()
        assert speed["known"] is False
        assert "has ended since" in speed["why"]

    def test_with_the_8083_frame_as_the_source_it_says_it_too(
            self, fake, tmp_path):
        app_mod.create_app(config_mod.load(**{
            "robot.ip": fake.host,
            "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.telemetry_source": "8083",
            "server.data_dir": str(tmp_path),
        }))
        with TestClient(app_mod.app) as c:
            _wait(lambda: app_mod.telemetry.snapshot().get("fresh"),
                  what="fresh status")
            assert _health(c)["status_connection_last_loss"] is None
            fake.drop_status_clients()
            _wait(lambda: _health(c)["status_connection_last_loss"],
                  what="the loss")
            loss = _health(c)["status_connection_last_loss"]
            assert loss["number"] == 1
            assert loss["reason"] == "controller closed the stream"
        # 8083 serves one client: the next gateway on this controller gets
        # frames only once this one has let go.
        _wait(lambda: not fake._stream_client_connected,
              what="the gateway to let go of 8083")
