"""The MQTT publisher (fws/mqtt.py): off by default, publish only.

The broker here is a test double written for this file. It reads the
packets with its own parser, so the client's packets are judged by other
code than the code that built them. It is NOT a broker: it keeps no
retained messages, has no sessions and routes nothing. What a real broker
does with the retain flag, the last will and the keep-alive is the last
class in this file, which runs against a real one when `amqtt` and
`paho-mqtt` are installed and is skipped when they are not.
"""
from __future__ import annotations

import contextlib
import json
import pathlib
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import types

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import mqtt
from fws.eventbus import EventBus

ROOT = pathlib.Path(__file__).resolve().parents[1]


def wait_for(what, timeout_s: float = 5.0, why: str = ""):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        got = what()
        if got:
            return got
        time.sleep(0.02)
    raise AssertionError(f"never happened: {why or what}")


class Broker:
    """Accepts connections, answers CONNECT, acknowledges, and records."""

    def __init__(self, *, connack: int = 0, ack: bool = True,
                 tls: ssl.SSLContext | None = None, port: int = 0) -> None:
        self.connack, self.ack, self.tls = connack, ack, tls
        self.connects: list[dict] = []
        self.messages: list[dict] = []
        self.other: list[int] = []       # packet types we did not expect
        self.disconnects = 0
        self.bytes_in = 0
        self._conns: list[socket.socket] = []
        self._srv = socket.create_server(("127.0.0.1", port))
        self.port = self._srv.getsockname()[1]
        self._up = True
        threading.Thread(target=self._accept, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        self._up = False
        # A close alone leaves the thread in accept() holding the port open
        # for one more connection; the shutdown wakes it.
        with contextlib.suppress(OSError):
            self._srv.shutdown(socket.SHUT_RDWR)
        self._srv.close()
        self.kick()

    def kick(self) -> None:
        for c in list(self._conns):
            with contextlib.suppress(OSError):
                c.shutdown(socket.SHUT_RDWR)
            c.close()
        self._conns.clear()

    def push(self, data: bytes) -> None:
        for c in list(self._conns):
            c.sendall(data)

    def topics(self, leaf: str) -> list[dict]:
        return [m for m in self.messages if m["topic"].endswith(leaf)]

    def _accept(self) -> None:
        while self._up:
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,),
                             daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        try:
            if self.tls is not None:
                conn = self.tls.wrap_socket(conn, server_side=True)
            self._conns.append(conn)
            buf = b""
            while True:
                data = conn.recv(65536)
                if not data:
                    return
                self.bytes_in += len(data)
                buf += data
                while True:
                    got = self._one(buf)
                    if got is None:
                        break
                    first, body, buf = got
                    self._packet(conn, first, body)
        except (OSError, ssl.SSLError):
            return

    @staticmethod
    def _one(buf: bytes):
        if len(buf) < 2:
            return None
        n, mult, i = 0, 1, 1
        while True:
            if i >= len(buf):
                return None
            n += (buf[i] & 127) * mult
            mult *= 128
            i += 1
            if buf[i - 1] < 128:
                break
        if len(buf) < i + n:
            return None
        return buf[0], buf[i:i + n], buf[i + n:]

    @staticmethod
    def _str(body: bytes, at: int) -> tuple[bytes, int]:
        (n,) = struct.unpack_from("!H", body, at)
        return body[at + 2:at + 2 + n], at + 2 + n

    def _packet(self, conn, first: int, body: bytes) -> None:
        kind = first >> 4
        if kind == 1:
            name, at = self._str(body, 0)
            level, flags = body[at], body[at + 1]
            (keepalive,) = struct.unpack_from("!H", body, at + 2)
            cid, at = self._str(body, at + 4)
            c = {"protocol": name.decode(), "level": level, "flags": flags,
                 "keepalive": keepalive, "client_id": cid.decode()}
            if flags & 0x04:
                t, at = self._str(body, at)
                p, at = self._str(body, at)
                c["will"] = {"topic": t.decode(), "payload": json.loads(p),
                             "qos": (flags >> 3) & 3,
                             "retain": bool(flags & 0x20)}
            if flags & 0x80:
                u, at = self._str(body, at)
                c["username"] = u.decode()
            if flags & 0x40:
                p, at = self._str(body, at)
                c["password"] = p.decode()
            assert at == len(body), "bytes left over in CONNECT"
            self.connects.append(c)
            conn.sendall(bytes([0x20, 2, 0, self.connack]))
        elif kind == 3:
            qos = (first >> 1) & 3
            topic, at = self._str(body, 0)
            pid = None
            if qos:
                (pid,) = struct.unpack_from("!H", body, at)
                at += 2
            self.messages.append({
                "topic": topic.decode(), "qos": qos,
                "retain": bool(first & 1), "id": pid,
                "payload": json.loads(body[at:])})
            if qos and self.ack:
                conn.sendall(bytes([0x40, 2]) + struct.pack("!H", pid))
        elif kind == 12:
            conn.sendall(b"\xd0\x00")
        elif kind == 14:
            self.disconnects += 1
        else:
            self.other.append(kind)


def cfg(broker: Broker | None = None, **over) -> config_mod.MqttSettings:
    base = {"enabled": True, "robot_id": "r1", "state_period_s": 0.2,
            "keepalive_s": 5}
    if broker is not None:
        base["port"] = broker.port
    return config_mod.MqttSettings(**{**base, **over})


class Feeds:
    """What the gateway would hand the publisher."""

    def __init__(self) -> None:
        self.fault = {"known": True, "faulted": False, "main": 0, "sub": 0}
        self.calls = {"state": 0}

    def state(self) -> dict:
        self.calls["state"] += 1
        return {"schema": mqtt.STATE_SCHEMA, "mode": "auto"}

    def publisher(self, settings, bus=None) -> mqtt.Publisher:
        return mqtt.Publisher(
            settings, bus or EventBus(), state=self.state,
            fault=lambda: dict(self.fault),
            info=lambda: {"gateway": "test"})


@pytest.fixture
def fast(monkeypatch):
    """Dial again at once, so a test of a lost broker takes no seconds."""
    monkeypatch.setattr(mqtt, "BACKOFF_S", (0.05,))


@pytest.fixture
def running():
    started: list[mqtt.Publisher] = []

    def start(p: mqtt.Publisher) -> mqtt.Publisher:
        started.append(p)
        p.start()
        return p

    yield start
    for p in started:
        p.stop()


# ------------------------------------------------------------ off, safe
class TestOffByDefault:
    def test_the_setting_is_off(self):
        assert config_mod.load().mqtt.enabled is False

    def test_a_gateway_that_was_not_asked_starts_no_publisher(self, fake):
        settings = config_mod.load(**{
            "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.upload_port": fake.upload_port,
            "robot.download_port": fake.download_port})
        app_mod.create_app(settings)
        with TestClient(app_mod.app) as c:
            assert c.get("/api/v1/system/health").json()["mqtt"] == {
                "enabled": False}
            assert app_mod._mqtt["publisher"] is None
            assert not [t for t in threading.enumerate()
                        if t.name == "fws-mqtt"]

    def test_the_wire_layer_stays_on_the_standard_library(self):
        """A broker connection must not be a reason for a new dependency
        on a cell with no route to a package index."""
        code = ("import sys, fws.mqtt\n"
                "bad = [m for m in ('paho', 'fastapi', 'pydantic') "
                "if m in sys.modules]\nprint(bad)")
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                             capture_output=True, text=True, check=True)
        assert out.stdout.strip() == "[]"


class TestWhatIsRefusedAtStartup:
    def problems(self, **m):
        return config_mod.load(**{f"mqtt.{k}": v for k, v in m.items()}
                               ).check_safe_to_start()

    def test_this_machine_needs_only_a_robot_id(self):
        assert self.problems(enabled=True, robot_id="fr20-cell1") == []

    def test_no_robot_id(self):
        (p,) = self.problems(enabled=True)
        assert "mqtt.robot_id" in p

    def test_another_machine_in_the_clear(self, tmp_path):
        pw = tmp_path / "pw"
        pw.write_text("s3cret\n")
        (p,) = self.problems(enabled=True, robot_id="r1", host="10.10.10.10",
                             username="cell1", password_file=pw)
        assert "mqtt.tls" in p

    def test_another_machine_without_credentials(self):
        (p,) = self.problems(enabled=True, robot_id="r1", host="10.10.10.10",
                             tls=True)
        assert "identify itself" in p

    def test_another_machine_with_tls_and_credentials(self, tmp_path):
        pw = tmp_path / "pw"
        pw.write_text("s3cret\n")
        assert self.problems(enabled=True, robot_id="r1", host="10.10.10.10",
                             tls=True, username="cell1",
                             password_file=pw) == []

    def test_a_password_file_that_is_not_there(self, tmp_path):
        (p,) = self.problems(enabled=True, robot_id="r1", username="u",
                             password_file=tmp_path / "missing")
        assert "does not exist" in p

    def test_off_it_asks_for_nothing(self):
        assert self.problems(host="broker.example.com") == []

    @pytest.mark.parametrize("bad", ["a/b", "#", "cell+", "has space", "$SYS",
                                     "x\n", "-lead", "a" * 65])
    def test_a_robot_id_is_one_plain_topic_level(self, bad):
        with pytest.raises(ValueError):
            config_mod.MqttSettings(robot_id=bad)

    @pytest.mark.parametrize("bad", ["/lead", "trail/", "a//b", "a/#", "+/a",
                                     "", "a b", "a\n"])
    def test_a_prefix_is_plain_topic_levels(self, bad):
        with pytest.raises(ValueError):
            config_mod.MqttSettings(topic_prefix=bad)

    def test_there_is_no_setting_that_holds_the_password(self):
        fields = set(config_mod.MqttSettings.model_fields)
        assert "password" not in fields and "password_file" in fields


# ---------------------------------------------------------- publish only
class TestNothingComesIn:
    def test_the_client_has_no_way_to_subscribe(self):
        """SUBSCRIBE is packet type 8 (first byte 0x82) and UNSUBSCRIBE is
        type 10 (0xA2). The module builds four kinds of packet and these
        are not among them."""
        src = (ROOT / "fws" / "mqtt.py").read_text()
        code = "\n".join(line.split("#", 1)[0] for line in src.splitlines()
                         if not line.lstrip().startswith(('"', "#")))
        firsts = {"0x10", "0x30", "xc0", "xe0"}
        import re
        used = set(re.findall(r"0x[0-9a-fA-F]0\b(?=\s*[|,])", code)) | {
            m for m in ("xc0", "xe0") if m in code}
        assert used == firsts, used
        assert "0x82" not in code and "0xa2" not in code.lower()
        assert not [n for n in dir(mqtt.Publisher) if "subscri" in n.lower()]

    def test_no_subscribe_is_ever_sent(self, running):
        with Broker() as b:
            bus = EventBus()
            p = running(Feeds().publisher(cfg(b), bus))
            wait_for(lambda: b.topics("/state"))
            bus.publish("fault.latched", main=1, sub=2)
            wait_for(lambda: b.topics("/event/fault/latched"))
            p.stop()
            assert b.other == [], "a packet that is no publish, ping or " \
                                  "disconnect was sent"

    def test_a_message_pushed_at_the_gateway_is_dropped_unread(self, running):
        """A broker should have nothing to deliver. One that delivers a
        command anyway gets no reply, and the gateway's own bus, where a
        command would have to show up, sees nothing."""
        with Broker() as b:
            bus = EventBus()
            seen = bus.subscribe()
            p = running(Feeds().publisher(cfg(b), bus))
            wait_for(lambda: p.connected)
            before = len(b.messages)
            b.push(mqtt.publish_packet(
                "fws/r1/cmd", b'{"action": "motion.start"}', qos=1,
                packet_id=7))
            wait_for(lambda: p.ignored_inbound == 1)
            time.sleep(0.3)
            assert p.connected
            assert seen.get(timeout=0) is None
            assert b.other == [], "the gateway acknowledged it"
            assert all(m["topic"].endswith(("/state", "/fault", "/status"))
                       for m in b.messages[before:])
            assert p.health()["ignored_inbound"] == 1

    def test_the_gateway_has_no_route_that_publishes_or_subscribes(self):
        paths = list(app_mod.app.openapi()["paths"])
        assert len(paths) > 50
        assert not [p for p in paths if "mqtt" in p.lower()]


# ------------------------------------------------------------ the topics
class TestTopicsAndMessages:
    def test_connect_carries_a_retained_last_will(self, running):
        with Broker() as b:
            running(Feeds().publisher(cfg(b, topic_prefix="plant/hall2")))
            (c,) = wait_for(lambda: b.connects)
            assert (c["protocol"], c["level"]) == ("MQTT", 4)
            assert c["keepalive"] == 5
            assert c["flags"] & 0x02, "clean session"
            will = c["will"]
            assert will["topic"] == "plant/hall2/r1/status"
            assert (will["qos"], will["retain"]) == (1, True)
            assert will["payload"]["online"] is False
            assert len(c["client_id"]) == 23 and c["client_id"].isalnum()
            assert "username" not in c and "password" not in c

    def test_one_robot_one_client_id(self):
        assert mqtt.client_id("fws", "r1") == mqtt.client_id("fws", "r1")
        assert mqtt.client_id("fws", "r1") != mqtt.client_id("fws", "r2")

    def test_status_then_fault_then_state(self, running):
        with Broker() as b:
            running(Feeds().publisher(cfg(b)))
            wait_for(lambda: len(b.topics("/state")) >= 2)
            first = b.messages[0]
            assert first["topic"] == "fws/r1/status"
            assert (first["qos"], first["retain"]) == (1, True)
            assert first["payload"]["online"] is True
            assert first["payload"]["robot_id"] == "r1"
            assert first["payload"]["gateway"] == "test"
            (fault,) = b.topics("/fault")
            assert (fault["qos"], fault["retain"]) == (1, True)
            assert fault["payload"]["faulted"] is False
            assert fault["payload"]["schema"] == mqtt.FAULT_SCHEMA
            state = b.topics("/state")[0]
            assert (state["qos"], state["retain"]) == (0, True)
            assert state["payload"]["mode"] == "auto"
            assert abs(state["payload"]["ts"] - time.time()) < 5

    def test_status_is_said_again_when_what_it_says_changes(self, running):
        """A gateway that has just started does not know the robot software
        yet. A consumer must not be left with the null."""
        with Broker() as b:
            f = Feeds()
            about = {"gateway": "test", "robot_software": None}
            p = mqtt.Publisher(cfg(b), EventBus(), state=f.state,
                               fault=lambda: dict(f.fault),
                               info=lambda: dict(about))
            running(p)
            wait_for(lambda: len(b.topics("/state")) >= 3)
            assert len(b.topics("/status")) == 1
            about["robot_software"] = "V3.8.5"
            wait_for(lambda: len(b.topics("/status")) == 2)
            again = b.topics("/status")[1]
            assert again["payload"]["robot_software"] == "V3.8.5"
            assert again["payload"]["online"] is True and again["retain"]

    def test_state_comes_at_its_period(self, running):
        with Broker() as b:
            running(Feeds().publisher(cfg(b, state_period_s=0.2)))
            wait_for(lambda: b.topics("/state"))
            time.sleep(1.0)
            assert 3 <= len(b.topics("/state")) <= 8

    def test_fault_is_sent_on_change_only(self, running):
        with Broker() as b:
            f = Feeds()
            running(f.publisher(cfg(b)))
            wait_for(lambda: len(b.topics("/state")) >= 3)
            assert len(b.topics("/fault")) == 1
            f.fault = {"known": True, "faulted": True, "main": 1, "sub": 117}
            wait_for(lambda: len(b.topics("/fault")) == 2)
            assert b.topics("/fault")[1]["payload"]["sub"] == 117
            time.sleep(0.5)
            assert len(b.topics("/fault")) == 2

    def test_an_event_goes_to_a_topic_of_its_kind(self, running):
        with Broker() as b:
            bus = EventBus()
            running(Feeds().publisher(cfg(b), bus))
            wait_for(lambda: b.connects)
            sent = bus.publish("audit.motion.stop", action="motion.stop",
                               actor="cell1")
            (m,) = wait_for(lambda: b.topics("/event/audit/motion/stop"))
            assert (m["qos"], m["retain"]) == (1, False)
            assert m["payload"] == sent

    def test_only_the_events_asked_for(self, running):
        with Broker() as b:
            bus = EventBus()
            running(Feeds().publisher(cfg(b, events=("fault",)), bus))
            wait_for(lambda: bus.subscribers == 1)
            bus.publish("audit.motion.stop", action="motion.stop")
            bus.publish("fault.latched", main=1, sub=2)
            wait_for(lambda: b.topics("/event/fault/latched"))
            assert not b.topics("/event/audit/motion/stop")

    @pytest.mark.parametrize("kind, leaf", [
        ("fault.latched", "event/fault/latched"),
        ("audit.file.upload", "event/audit/file/upload"),
        ("a/b.#.c+d. .", "event/a_b/_/c_d/_/_"),
        ("", "event/_"),
    ])
    def test_an_event_cannot_name_a_topic_outside_its_own(self, kind, leaf):
        assert mqtt.event_topic("fws/r1", kind) == f"fws/r1/{leaf}"

    def test_a_clean_stop_says_offline_itself(self, running):
        with Broker() as b:
            p = running(Feeds().publisher(cfg(b)))
            wait_for(lambda: b.topics("/state"))
            p.stop()
            last = b.topics("/status")[-1]
            assert last["payload"]["online"] is False
            assert (last["qos"], last["retain"]) == (1, True)
            assert b.messages[-1] is last, "something followed the goodbye"
            wait_for(lambda: b.disconnects == 1)

    def test_a_reading_that_is_not_a_number_is_null(self, running):
        with Broker() as b:
            f = Feeds()
            f.state = lambda: {"joints_deg": [float("nan"), 1.0]}
            running(f.publisher(cfg(b)))
            (m, *_) = wait_for(lambda: b.topics("/state"))
            assert m["payload"]["joints_deg"] == [None, 1.0]

    def test_user_name_and_password_from_the_file(self, running, tmp_path):
        pw = tmp_path / "pw"
        pw.write_text("s3cret\n")
        with Broker() as b:
            p = running(Feeds().publisher(
                cfg(b, username="cell1", password_file=pw)))
            (c,) = wait_for(lambda: b.connects)
            assert (c["username"], c["password"]) == ("cell1", "s3cret")
            assert "s3cret" not in json.dumps(p.health())


class TestStateMessage:
    def status(self, **over) -> dict:
        doc = {
            "fresh": True, "age_s": 0.02, "stream_connected": True,
            "mode": {"value": "auto", "trust": "checked"},
            "estop": {"value": False, "trust": "checked"},
            "enabled": {"value": None, "why": "not in the frame"},
            "program_state": {"value": "running", "trust": "checked"},
            "moving": {"value": True, "trust": "checked"},
            "fault": {"value": {"main": 0, "sub": 0, "faulted": False},
                      "trust": "checked"},
            "position": {"trust": "checked", "joints": [1, 2, 3, 4, 5, 6],
                         "tcp": [7, 8, 9, 0, 0, 0]},
            "program": {"file": "sand.lua", "line": 12},
            "safe_outputs": [{"name": "sander", "index": 2, "kind": "digital",
                              "safe_value": 0, "value": 1, "safe": False}],
        }
        doc.update(over)
        return doc

    def test_flat_and_the_same_keys_whatever_is_known(self):
        full = mqtt.state_message(self.status())
        empty = mqtt.state_message({"fresh": False})
        assert list(full) == list(empty)
        assert full["mode"] == "auto" and full["estop"] is False
        assert full["faulted"] is False
        assert full["fault"] == {"main": 0, "sub": 0}
        assert full["joints_deg"] == [1, 2, 3, 4, 5, 6]
        assert full["program"] == {"file": "sand.lua", "line": 12}
        assert full["safe_outputs"] == [
            {"name": "sander", "value": 1, "safe": False}]

    def test_unknown_is_null_and_never_false(self):
        m = mqtt.state_message({"fresh": False})
        for key in ("mode", "enabled", "estop", "program_state", "moving",
                    "faulted", "fault", "joints_deg", "tcp"):
            assert m[key] is None, key

    @pytest.mark.parametrize("trust", [None, "contradicted"])
    def test_a_position_from_an_untrusted_place_is_not_sent(self, trust):
        m = mqtt.state_message(self.status(position={
            "trust": trust, "joints": [1] * 6, "tcp": [2] * 6}))
        assert m["joints_deg"] is None and m["tcp"] is None

    def test_it_is_made_from_the_document_the_rest_route_serves(self, fake):
        settings = config_mod.load(**{
            "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.upload_port": fake.upload_port,
            "robot.download_port": fake.download_port})
        app_mod.create_app(settings)
        with TestClient(app_mod.app) as c:
            wait_for(lambda: c.get("/api/v1/robot/status").json()["fresh"])
            doc = c.get("/api/v1/robot/status").json()
            m = app_mod._mqtt_state()
            assert m["fresh"] is True
            assert m["mode"] == doc["mode"]["value"]
            assert m["estop"] == doc["estop"]["value"]
            assert m["program_state"] == doc["program_state"]["value"]


# ---------------------------------------------------- a broker that fails
class TestABrokerThatIsAwayOrSlow:
    def test_events_wait_for_the_broker_and_arrive_in_order(self, fast,
                                                            running):
        with Broker() as b:
            port = b.port
        bus = EventBus()                     # the broker is gone now
        p = running(Feeds().publisher(cfg(port=port), bus))
        wait_for(lambda: p.last_error)
        for i in range(5):
            bus.publish("program.state", was=i, now=i + 1)
        b2 = Broker(port=port)
        try:
            got = wait_for(lambda: len(b2.topics("/event/program/state")) == 5
                           and b2.topics("/event/program/state"))
            assert [m["payload"]["was"] for m in got] == [0, 1, 2, 3, 4]
            assert b2.messages[0]["topic"] == "fws/r1/status"
        finally:
            b2.close()

    def test_what_was_not_acknowledged_is_sent_again(self, fast, running):
        with Broker(ack=False) as b:
            bus = EventBus()
            p = running(Feeds().publisher(cfg(b), bus))
            wait_for(lambda: p.connected)
            bus.publish("fault.latched", main=1, sub=2)
            wait_for(lambda: len(b.topics("/event/fault/latched")) == 1)
            b.ack = True
            b.kick()
            got = wait_for(
                lambda: len(b.topics("/event/fault/latched")) == 2
                and b.topics("/event/fault/latched"))
            assert got[0]["payload"]["seq"] == got[1]["payload"]["seq"]
            assert len(b.connects) == 2
            wait_for(lambda: p.health()["waiting"] == 0)

    def test_a_full_outbox_drops_the_oldest_and_says_so(self, fast, running,
                                                        monkeypatch):
        monkeypatch.setattr(mqtt, "OUTBOX_DEPTH", 10)
        with Broker(connack=3) as b:         # refuses every connection
            bus = EventBus()
            p = running(Feeds().publisher(cfg(b), bus))
            wait_for(lambda: p.last_error)
            for i in range(25):
                bus.publish("program.state", was=i)
            wait_for(lambda: p.dropped_events == 15)
            assert "unavailable" in p.last_error
            b.connack = 0
            got = wait_for(
                lambda: len(b.topics("/event/program/state")) == 10
                and b.topics("/event/program/state"))
            assert [m["payload"]["was"] for m in got] == list(range(15, 25))
            assert got[0]["payload"]["dropped"] == 15
            assert "dropped" not in got[1]["payload"]
            assert p.health()["dropped_events"] == 15

    def test_a_dead_broker_never_slows_the_bus(self, running):
        """The bus is what a robot command publishes to. A broker that
        accepts the connection and then reads nothing must cost it
        nothing."""
        srv = socket.create_server(("127.0.0.1", 0))
        try:
            bus = EventBus()
            running(Feeds().publisher(cfg(port=srv.getsockname()[1]), bus))
            wait_for(lambda: bus.subscribers == 1)
            big = "x" * 20000
            started = time.perf_counter()
            for i in range(3000):
                bus.publish("audit.motion.stop", n=i, detail=big)
            assert time.perf_counter() - started < 1.0
        finally:
            srv.close()

    def test_bad_credentials_are_said_in_health(self, fast, running):
        with Broker(connack=4) as b:
            p = running(Feeds().publisher(cfg(b)))
            wait_for(lambda: p.last_error)
            h = p.health()
            assert h["connected"] is False
            assert "bad user name or password" in h["last_error"]
            assert not b.messages

    def test_a_feed_that_raises_costs_that_message_only(self, running):
        with Broker() as b:
            f = Feeds()

            def boom():
                raise RuntimeError("no state")
            f.state = boom
            bus = EventBus()
            p = running(f.publisher(cfg(b), bus))
            wait_for(lambda: p.connected)
            bus.publish("fault.latched", main=1, sub=2)
            wait_for(lambda: b.topics("/event/fault/latched"))
            assert p.connected and not b.topics("/state")

    def test_stop_returns_when_the_broker_is_gone(self, fast):
        with Broker() as b:
            p = Feeds().publisher(cfg(b))
            p.start()
            wait_for(lambda: p.connected)
        started = time.monotonic()
        p.stop()
        assert time.monotonic() - started < 3.5
        assert not p._thread.is_alive()


class TestAPublicBroker:
    @pytest.mark.parametrize("address, public", [
        ("127.0.0.1", False), ("10.10.10.10", False), ("192.168.57.2", False),
        ("172.16.4.4", False), ("169.254.1.1", False), ("::1", False),
        ("fe80::1%eth0", False), ("::ffff:10.0.0.1", False),
        ("8.8.8.8", True), ("2001:4860:4860::8888", True),
        ("::ffff:8.8.8.8", True), ("not an address", True),
    ])
    def test_which_addresses_are_public(self, address, public):
        assert mqtt._is_public(address) is public

    def test_nothing_is_sent_to_one(self, fast, running, monkeypatch):
        """Judged on the address the connection reached. The double stands
        in for a public broker: the rule is told that its address is one."""
        monkeypatch.setattr(mqtt, "_is_public", lambda address: True)
        with Broker() as b:
            p = running(Feeds().publisher(cfg(b)))
            wait_for(lambda: p.last_error)
            assert "public address" in p.last_error
            time.sleep(0.3)
            assert b.bytes_in == 0 and not b.connects

    def test_unless_the_setting_allows_it(self, running, monkeypatch):
        monkeypatch.setattr(mqtt, "_is_public", lambda address: True)
        with Broker() as b:
            p = running(Feeds().publisher(cfg(b, allow_public_broker=True)))
            wait_for(lambda: p.connected)


# -------------------------------------------------------------------- TLS
@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("needs the openssl command to make a certificate")
    d = tmp_path_factory.mktemp("tls")
    subprocess.run(
        [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
         "-keyout", str(d / "key.pem"), "-out", str(d / "cert.pem"),
         "-days", "2", "-subj", "/CN=localhost",
         "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
        check=True, capture_output=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(d / "cert.pem", d / "key.pem")
    return types.SimpleNamespace(server=ctx, ca=d / "cert.pem")


class TestTls:
    def test_with_the_brokers_ca_it_publishes(self, cert, running):
        with Broker(tls=cert.server) as b:
            p = running(Feeds().publisher(
                cfg(b, tls=True, ca_file=cert.ca, host="localhost")))
            wait_for(lambda: b.topics("/state"))
            assert p.health()["tls"] is True

    def test_a_certificate_nobody_vouches_for_gets_nothing(self, cert, fast,
                                                           running):
        with Broker(tls=cert.server) as b:
            p = running(Feeds().publisher(
                cfg(b, tls=True, host="localhost")))     # the system's CAs
            wait_for(lambda: p.last_error)
            assert "CERTIFICATE_VERIFY_FAILED" in p.last_error
            assert not b.connects and not b.messages

    def test_a_certificate_for_another_name_gets_nothing(self, cert, fast,
                                                         running,
                                                         monkeypatch):
        real = socket.create_connection
        monkeypatch.setattr(
            mqtt.socket, "create_connection",
            lambda addr, **kw: real(("127.0.0.1", addr[1]), **kw))
        with Broker(tls=cert.server) as b:
            p = running(Feeds().publisher(
                cfg(b, tls=True, ca_file=cert.ca, host="broker.plant")))
            wait_for(lambda: p.last_error)
            assert "CERTIFICATE_VERIFY_FAILED" in p.last_error
            assert not b.connects

    def test_there_is_no_switch_that_turns_the_check_off(self):
        src = (ROOT / "fws" / "mqtt.py").read_text()
        assert "CERT_NONE" not in src and "check_hostname" not in src
        assert "_create_unverified_context" not in src


# ------------------------------------------------------- the whole gateway
class TestInTheGateway:
    def client(self, fake, b: Broker, **extra):
        settings = config_mod.load(**{
            "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.upload_port": fake.upload_port,
            "robot.download_port": fake.download_port,
            "mqtt.enabled": True, "mqtt.port": b.port,
            "mqtt.robot_id": "fr5-cell1", "mqtt.state_period_s": 0.2,
            **extra})
        app_mod.create_app(settings)
        return TestClient(app_mod.app)

    def test_state_a_stop_and_the_goodbye(self, fake):
        with Broker() as b:
            with self.client(fake, b) as c:
                state = wait_for(lambda: [
                    m for m in b.topics("fr5-cell1/state")
                    if m["payload"]["fresh"]], 8)[0]["payload"]
                assert state["schema"] == mqtt.STATE_SCHEMA
                assert len(state["joints_deg"]) == 6
                assert c.post("/api/v1/motion/stop").status_code == 200
                (stop,) = wait_for(
                    lambda: b.topics("/event/audit/motion/stop"))
                assert stop["payload"]["action"] == "motion.stop"
                h = c.get("/api/v1/system/health").json()["mqtt"]
                assert h["connected"] is True
                assert h["topics"] == "fws/fr5-cell1/#"
                birth = b.topics("/status")[0]["payload"]
                assert birth["online"] is True and birth["gateway"]
                told = wait_for(lambda: [
                    m["payload"] for m in b.topics("/status")
                    if m["payload"].get("robot_software")], 8)[-1]
                assert told["robot_hardware"] == app_mod.driver.hardware
                assert told["arm"] == "fr5"
            assert b.topics("/status")[-1]["payload"]["online"] is False
            assert app_mod._mqtt["publisher"] is None

    def test_the_fault_topic_follows_the_controller(self, fake):
        with Broker() as b, self.client(fake, b):
            wait_for(lambda: [m for m in b.topics("/fault")
                              if m["payload"]["faulted"] is False], 8)
            fake.state.error_main, fake.state.error_sub = 1, 117
            (m,) = wait_for(lambda: [x for x in b.topics("/fault")
                                     if x["payload"]["faulted"]], 8)
            assert (m["payload"]["main"], m["payload"]["sub"]) == (1, 117)
            assert m["payload"]["text"] and m["retain"]
            wait_for(lambda: b.topics("/event/fault/latched"), 8)

    def test_the_stop_is_answered_with_no_broker_at_all(self, fake):
        with Broker() as b:
            pass
        with self.client(fake, b) as c:
            started = time.monotonic()
            assert c.post("/api/v1/motion/stop").status_code == 200
            assert time.monotonic() - started < 2.0
            h = c.get("/api/v1/system/health").json()["mqtt"]
            assert h["connected"] is False

    def test_the_controller_is_not_asked_anything_for_it(self, fake, asked):
        """One owner per controller link, and no new traffic on it: the
        messages are made from what the gateway already holds."""
        def reads(seconds: float) -> dict:
            asked.clear()
            time.sleep(seconds)
            out: dict = {}
            for name in list(asked):
                out[name] = out.get(name, 0) + 1
            return out

        with Broker() as b, self.client(fake, b):
            wait_for(lambda: len(b.topics("/state")) >= 3, 8)
            with_mqtt = reads(2.0)
        settings = config_mod.load(**{
            "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.upload_port": fake.upload_port,
            "robot.download_port": fake.download_port})
        app_mod.create_app(settings)
        with TestClient(app_mod.app):
            time.sleep(1.5)
            without = reads(2.0)
        assert set(with_mqtt) <= set(without), (with_mqtt, without)


# ------------------------------------------------------------ a real one
class TestAgainstARealBroker:
    """What the double cannot show: that a broker keeps the retained
    messages for a late subscriber and publishes the will when the gateway
    dies without a word."""

    @pytest.fixture
    def broker(self, tmp_path):
        pytest.importorskip("paho.mqtt.client")
        exe = shutil.which("amqtt")
        if exe is None:
            pytest.skip("needs the amqtt broker (pip install amqtt)")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        conf = tmp_path / "broker.yaml"
        conf.write_text(
            "listeners:\n  default:\n    type: tcp\n"
            f"    bind: 127.0.0.1:{port}\n"
            "plugins:\n"
            "  amqtt.plugins.authentication.AnonymousAuthPlugin:\n"
            "    allow_anonymous: true\n")
        proc = subprocess.Popen([exe, "-c", str(conf)],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        try:
            def up():
                try:
                    socket.create_connection(("127.0.0.1", port), 0.2).close()
                    return True
                except OSError:
                    return False
            wait_for(up, 15, "the broker never listened")
            yield port
        finally:
            proc.kill()
            proc.wait()

    @staticmethod
    def listen(port: int, topic: str = "#"):
        import paho.mqtt.client as paho
        got: list = []
        c = paho.Client(paho.CallbackAPIVersion.VERSION2)
        c.on_message = lambda _c, _u, m: got.append(
            (m.topic, bool(m.retain), json.loads(m.payload)))
        c.on_connect = lambda c, *_: c.subscribe(topic, 1)
        c.connect("127.0.0.1", port)
        c.loop_start()
        return c, got

    def test_a_late_subscriber_gets_the_retained_three(self, broker, running):
        bus = EventBus()
        running(Feeds().publisher(cfg(port=broker), bus))
        early, first = self.listen(broker)
        try:
            wait_for(lambda: [t for t, *_ in first if t.endswith("/state")])
            bus.publish("fault.latched", main=1, sub=2)
            wait_for(lambda: [t for t, *_ in first
                              if t == "fws/r1/event/fault/latched"])
        finally:
            early.loop_stop()
            early.disconnect()
        late, got = self.listen(broker)
        try:
            wait_for(lambda: {t for t, r, _ in got if r} >= {
                "fws/r1/status", "fws/r1/state", "fws/r1/fault"})
            time.sleep(0.5)
            assert not [t for t, r, _ in got if "/event/" in t and r], \
                "an event was retained"
            status = next(p for t, r, p in got if t.endswith("/status"))
            assert status["online"] is True
        finally:
            late.loop_stop()
            late.disconnect()

    def test_the_will_when_the_gateway_dies_without_a_word(self, broker):
        p = Feeds().publisher(cfg(port=broker, keepalive_s=5))
        p.start()
        wait_for(lambda: p.connected)
        client, got = self.listen(broker, "fws/r1/status")
        try:
            wait_for(lambda: got)
            assert got[-1][2]["online"] is True
            # Dies as a killed process does: the socket goes, nothing is
            # said. The thread is left to find its socket closed.
            p._stop.set()
            p._sock.close()
            wait_for(lambda: got[-1][2]["online"] is False, 15)
            assert "lost" in got[-1][2]["reason"]
        finally:
            client.loop_stop()
            client.disconnect()
            p.stop()
