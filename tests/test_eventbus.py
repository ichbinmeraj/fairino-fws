"""Pushed events, and the backpressure that makes them safe to push.

A notification channel wired into a robot's command path is a liability
unless one property holds: a subscriber that stops reading must not slow
down, block, or break a command. These tests pin that first, because it is
the property that would otherwise be discovered on a shop floor.

The rest pin the point of the thing: an edge arrives once, when it happens,
so no client has to diff 10 Hz samples to notice a fault cleared.
"""
from __future__ import annotations

import json
import pathlib
import re
import threading
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.eventbus import QUEUE_DEPTH, EdgeDetector, EventBus


def _client(fake):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
    }))
    return TestClient(app_mod.app)


class TestASlowConsumerCannotHurtTheRobot:
    def test_publishing_never_blocks_on_a_full_queue(self):
        """The publisher is the request path. If it blocked here, one dead
        browser tab would stall a motion command."""
        bus = EventBus()
        bus.subscribe()                       # subscribed, never read
        started = time.monotonic()
        for i in range(QUEUE_DEPTH * 4):
            bus.publish("test.spam", i=i)
        assert time.monotonic() - started < 2.0, "publish must not block"

    def test_overflow_drops_the_oldest_and_counts_it(self):
        bus = EventBus()
        sub = bus.subscribe()
        for i in range(QUEUE_DEPTH + 25):
            bus.publish("test.n", i=i)
        first = sub.get(timeout=1)
        # The oldest went, so the first thing read is NOT i=0.
        assert first["i"] > 0
        assert first["dropped"] == 25, "the gap is reported, not hidden"

    def test_the_drop_count_is_reported_once_then_cleared(self):
        bus = EventBus()
        sub = bus.subscribe()
        for i in range(QUEUE_DEPTH + 5):
            bus.publish("test.n", i=i)
        assert sub.get(timeout=1)["dropped"] == 5
        assert "dropped" not in sub.get(timeout=1)

    def test_a_broken_subscriber_does_not_break_publish(self):
        bus = EventBus()
        sub = bus.subscribe()

        def explode(_event):
            raise RuntimeError("this subscriber is broken")

        sub._offer = explode
        bus.publish("test.one")              # must not raise
        assert bus.published == 1

    def test_publish_is_safe_from_many_threads(self):
        bus = EventBus()
        sub = bus.subscribe()
        threads = [threading.Thread(target=lambda: [
            bus.publish("test.t", n=n) for n in range(50)]) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert bus.published == 200
        seqs = []
        while (e := sub.get(timeout=0.05)) is not None:
            seqs.append(e["seq"])
        assert len(seqs) == len(set(seqs)), "sequence numbers are unique"


class TestEdgesArriveOnceWhenTheyHappen:
    def test_a_fault_latching_and_clearing_are_two_events(self):
        bus = EventBus()
        sub = bus.subscribe()
        edges = EdgeDetector(bus)
        edges.fault(0, 0)                    # first reading: not a transition
        assert sub.get(timeout=0.05) is None
        edges.fault(1, 22)
        assert sub.get(timeout=1)["kind"] == "fault.latched"
        edges.fault(1, 22)                   # still faulted: no new event
        assert sub.get(timeout=0.05) is None
        edges.fault(0, 0)
        assert sub.get(timeout=1)["kind"] == "fault.cleared"

    def test_the_first_reading_is_never_a_transition(self):
        """Otherwise every restart against a faulted controller announces a
        fault that did not just happen."""
        bus = EventBus()
        sub = bus.subscribe()
        EdgeDetector(bus).fault(1, 22)
        assert sub.get(timeout=0.05) is None

    def test_telemetry_going_down_and_coming_back(self):
        bus = EventBus()
        sub = bus.subscribe()
        edges = EdgeDetector(bus)
        edges.stream(True)
        edges.stream(False)
        assert sub.get(timeout=1)["kind"] == "telemetry.down"
        edges.stream(True)
        assert sub.get(timeout=1)["kind"] == "telemetry.up"

    def test_program_state_changes_carry_both_sides(self):
        bus = EventBus()
        sub = bus.subscribe()
        edges = EdgeDetector(bus)
        edges.program_state(1)
        edges.program_state(2)
        e = sub.get(timeout=1)
        assert (e["was"], e["now"]) == (1, 2)


def _kinds(sub) -> list[str]:
    """Everything waiting for this subscriber, in order."""
    got = []
    while (e := sub.get(timeout=0.05)) is not None:
        got.append(e["kind"])
    return got


class TestTopicFiltering:
    """A topic is a family or one kind, by the name the docs give it.

    A command reaches the bus as audit.<action>. The filter compared a
    topic with the first word of the kind, and for every command that word
    is "audit": a watcher on the documented ?topics=fault,watchdog got the
    faults and never the watchdog stop, and ?topics=motion got nothing at
    all. The first test here published "motion.jog", a kind the gateway
    never sends, so it passed all along."""

    def test_a_family_holds_the_commands_of_that_name(self):
        bus = EventBus()
        sub = bus.subscribe(["fault", "watchdog"])
        bus.publish("audit.motion.jog")
        bus.publish("audit.watchdog.stop")
        bus.publish("fault.latched")
        bus.publish("telemetry.down")
        assert _kinds(sub) == ["audit.watchdog.stop", "fault.latched"]

    def test_a_family_holds_its_commands_and_its_edges(self):
        bus = EventBus()
        sub = bus.subscribe(["program"])
        bus.publish("audit.program.load")
        bus.publish("program.state", was=1, now=2)
        bus.publish("audit.motion.jog")
        assert _kinds(sub) == ["audit.program.load", "program.state"]

    def test_one_command_can_be_named_with_or_without_audit(self):
        bus = EventBus()
        short = bus.subscribe(["motion.stop"])
        full = bus.subscribe(["audit.motion.stop"])
        bus.publish("audit.motion.jog")
        bus.publish("audit.motion.stop")
        assert _kinds(short) == ["audit.motion.stop"]
        assert _kinds(full) == ["audit.motion.stop"]

    def test_audit_is_every_command_and_no_edge(self):
        bus = EventBus()
        sub = bus.subscribe(["audit"])
        bus.publish("audit.motion.jog")
        bus.publish("fault.latched")
        bus.publish("audit.robot.enable")
        assert _kinds(sub) == ["audit.motion.jog", "audit.robot.enable"]

    def test_a_family_is_a_whole_word(self):
        """"program" is not "prog", and "motion" is not the second word of
        a kind that only contains it."""
        bus = EventBus()
        sub = bus.subscribe(["prog", "stop", "latched"])
        bus.publish("program.state", was=1, now=2)
        bus.publish("audit.motion.stop")
        bus.publish("fault.latched")
        assert _kinds(sub) == []

    def test_no_filter_means_everything(self):
        bus = EventBus()
        sub = bus.subscribe()
        bus.publish("fault.latched")
        bus.publish("motion.jog")
        assert sub.get(timeout=1)["kind"] == "fault.latched"
        assert sub.get(timeout=1)["kind"] == "motion.jog"

    def test_closing_stops_delivery(self):
        bus = EventBus()
        sub = bus.subscribe()
        sub.close()
        bus.publish("test.after")
        assert bus.subscribers == 0
        assert sub.get(timeout=0.05) is None


ROOT = pathlib.Path(__file__).resolve().parents[1]


def _kinds_the_gateway_sends() -> set[str]:
    """Every kind, read out of the source: the audit actions and the edges.
    A name put together at run time keeps its fixed first word
    ("setup.{section}.apply"), which is all a family needs."""
    kinds = set()
    for f in (ROOT / "fws").rglob("*.py"):
        if {"protocol", "testing"} & set(f.parts):
            continue
        text = f.read_text(encoding="utf-8")
        for m in re.finditer(
                r'\b(?:record|audit|_audit)\(\s*f?"([a-z_]+\.[a-z_.{}]+)"',
                text):
            kinds.add("audit." + m.group(1))
        for m in re.finditer(r'\bpublish\(\s*"([a-z_]+(?:\.[a-z_]+)*)"', text):
            kinds.add(m.group(1))
    return kinds


def _topics_the_docs_name() -> dict[str, set[str]]:
    """Each topic a page shows in a ?topics= address or in the Python
    client's events(topics=[...])."""
    found: dict[str, set[str]] = {}
    pages = [*sorted((ROOT / "docs").glob("*.md")), ROOT / "WEBSOCKETS.md",
             ROOT / "README.md"]
    for f in pages:
        text = f.read_text(encoding="utf-8")
        names: set[str] = set()
        for m in re.finditer(r"\?topics=([a-z_.,]+)", text):
            names |= {t for t in m.group(1).split(",") if t}
        for m in re.finditer(r"topics=\[([^\]]*)\]", text):
            names |= set(re.findall(r'"([^"]+)"', m.group(1)))
        if names:
            found[f.name] = names
    return found


class TestTheDocsNameTopicsThatExist:
    """The Python client's page showed events(topics=["faults",
    "commands"]). Neither word is a topic, so the example waited for ever
    and printed nothing. A filter that can match nothing is refused by
    nobody; this is where it is noticed."""

    def test_the_source_scan_finds_the_kinds_everyone_knows(self):
        kinds = _kinds_the_gateway_sends()
        assert {"audit.watchdog.stop", "audit.motion.jog", "audit.motion.stop",
                "audit.robot.enable", "fault.latched", "fault.cleared",
                "program.state"} <= kinds, sorted(kinds)

    def test_the_docs_show_topics(self):
        named = _topics_the_docs_name()
        assert {"events-and-observability.md", "WEBSOCKETS.md",
                "python-client.md"} <= set(named), sorted(named)

    def test_every_topic_the_docs_name_can_deliver_something(self):
        kinds = sorted(_kinds_the_gateway_sends())
        dead = []
        for page, topics in sorted(_topics_the_docs_name().items()):
            for topic in sorted(topics):
                bus = EventBus()
                sub = bus.subscribe([topic])
                for k in kinds:
                    bus.publish(k)
                if not _kinds(sub):
                    dead.append(f"{page}: {topic}")
        assert not dead, dead


class TestOverTheWire:
    def test_commands_arrive_on_the_websocket(self, fake):
        with _client(fake) as c, c.websocket_connect("/ws/events") as ws:
            c.post("/api/v1/motion/stop")
            for _ in range(20):
                msg = json.loads(ws.receive_text())
                if msg["kind"] == "audit.motion.stop":
                    break
            else:
                pytest.fail("the stop never arrived on the event socket")

    def test_the_socket_says_it_is_alive_when_nothing_happens(self, fake):
        """Silence and a dead socket look identical to a client otherwise, so
        an idle stream must still say something."""
        with _client(fake) as c, c.websocket_connect("/ws/events") as ws:
            # Nothing is commanded here on purpose. Within a few seconds the
            # stream must produce a keepalive rather than nothing at all.
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                if json.loads(ws.receive_text())["kind"] == "keepalive":
                    return
            pytest.fail("an idle event stream produced no keepalive")

    def test_the_watchdog_stop_is_pushed(self, fake):
        """The one event most worth reacting to. It used to be a print()."""
        with _client(fake) as c, c.websocket_connect("/ws/events") as ws:
            app_mod.control._leases.clear()
            c.post("/api/v1/control",
                   json={"client_id": "gone", "domains": ["motion"]})
            app_mod._on_lease_lapse("expired",
                                    app_mod.control.held_by("motion"))
            for _ in range(30):
                msg = json.loads(ws.receive_text())
                if msg["kind"] == "audit.watchdog.stop":
                    assert msg["actor"] == "gone"
                    break
            else:
                pytest.fail("the watchdog stop was not pushed")

    def test_the_documented_filter_delivers_the_watchdog_stop(self, fake):
        """docs/events-and-observability.md shows ?topics=fault,watchdog.
        Taking the lease is a command too, and must not arrive there."""
        with _client(fake) as c, c.websocket_connect(
                "/ws/events?topics=fault,watchdog") as ws:
            app_mod.control._leases.clear()
            c.post("/api/v1/control",
                   json={"client_id": "gone", "domains": ["motion"]})
            app_mod._on_lease_lapse("expired",
                                    app_mod.control.held_by("motion"))
            seen = []
            for _ in range(30):
                msg = json.loads(ws.receive_text())
                if msg["kind"] == "keepalive":
                    continue
                seen.append(msg["kind"])
                if msg["kind"] == "audit.watchdog.stop":
                    break
            assert seen and seen[-1] == "audit.watchdog.stop", seen
            assert all(k.startswith(("fault.", "audit.watchdog."))
                       for k in seen), seen

    def test_an_audit_detail_called_kind_still_reaches_the_bus(self):
        """file.upload records kind="lua". Handed on as a keyword, that
        collided with publish()'s own first argument; the TypeError was
        swallowed, so no file upload ever reached /ws/events or the durable
        history, and a console never learnt a program had arrived."""
        from fws.events import AuditLog
        bus = EventBus()
        got = []
        bus.on_publish = got.append
        log = AuditLog()
        log.on_record = bus.publish
        log.record("file.upload", actor="agent", kind="lua", name="t.lua")
        assert [e["kind"] for e in got] == ["audit.file.upload"]
        assert got[0]["item_kind"] == "lua" and got[0]["name"] == "t.lua"
        assert got[0]["actor"] == "agent"

    def test_a_field_never_renames_the_event(self):
        bus = EventBus()
        got = []
        bus.on_publish = got.append
        bus.publish("x.y", **{"kind": "spoof"})
        assert got[0]["kind"] == "x.y"

    def test_health_reports_the_bus(self, fake):
        with _client(fake) as c:
            ev = c.get("/api/v1/system/health").json()["events"]
            assert ev["queue_depth"] == QUEUE_DEPTH
            assert "dropped" in ev["backpressure"]
