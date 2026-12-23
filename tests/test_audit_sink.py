"""An audit record is plain data from the moment it is made, and writing it
never breaks the command it describes.

The file sink promised that for a file it cannot open (OSError). It did not
hold for a value JSON cannot carry: a set, a path, a key that is no text.
`record()` then raised TypeError into the route and nothing was written, and
a record with such a key in memory made GET /api/v1/events answer 500 for as
long as it was among the newest. No call in the gateway passes such a value
today (checked over the whole suite, 23 Dec 2026); the next one that does
must not turn a stop's answer into a 500.
"""
from __future__ import annotations

import json
import pathlib

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.events import AuditLog


def _lines(path: pathlib.Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def _circular() -> list:
    loop: list = []
    loop.append(loop)
    return loop


class _NoText:
    def __repr__(self) -> str:
        raise RuntimeError("no text for you")

    __str__ = __repr__


class TestAValueJsonCannotCarry:
    """Kept as its text, the same in memory and in the file."""

    @pytest.mark.parametrize("value, text", [
        ({1}, "{1}"),
        (pathlib.PurePosixPath("/fruser/a.lua"), "/fruser/a.lua"),
        (ValueError("no such slot"), "no such slot"),
        (b"\x01\x02", "b'\\x01\\x02'"),
    ], ids=["a set", "a path", "an exception", "bytes"])
    def test_is_recorded_as_its_text(self, tmp_path, value, text):
        log = AuditLog(tmp_path / "audit.jsonl")
        event = log.record("probe", thing=value)
        assert event["thing"] == text
        assert log.recent(1)[0]["thing"] == text
        (line,) = _lines(tmp_path / "audit.jsonl")
        assert line == event
        assert log.sink_errors == 0

    def test_inside_a_list_or_a_dict(self, tmp_path):
        log = AuditLog(tmp_path / "audit.jsonl")
        event = log.record("probe", results=[{"step": "stop", "why": {2}}])
        assert event["results"] == [{"step": "stop", "why": "{2}"}]
        assert _lines(tmp_path / "audit.jsonl") == [event]

    def test_without_a_file_too(self):
        """The listing and the event bus read the record in memory."""
        event = AuditLog().record("probe", thing={1})
        assert event["thing"] == "{1}"


class TestWhatJsonCarriesIsKeptAsItIs:
    def test_numbers_text_lists_and_dicts(self, tmp_path):
        log = AuditLog(tmp_path / "audit.jsonl")
        detail = {"n": 3, "x": 0.25, "ok": True, "none": None, "name": "J1",
                  "joints": [0.0, -90.0, 90.0], "nested": {"a": [1, {"b": 2}]}}
        event = log.record("probe", **detail)
        assert {k: event[k] for k in detail} == detail
        assert type(event["n"]) is int and type(event["x"]) is float
        assert _lines(tmp_path / "audit.jsonl") == [event]

    def test_a_tuple_is_a_list(self):
        """JSON has one kind of list, and so has the record."""
        assert AuditLog().record("probe", pair=(1, 2))["pair"] == [1, 2]

    def test_a_number_that_is_not_a_number_is_null(self, tmp_path):
        """As everywhere the gateway writes JSON (fws/finite.py)."""
        log = AuditLog(tmp_path / "audit.jsonl")
        event = log.record("probe", value=float("nan"), other=float("inf"))
        assert event["value"] is None and event["other"] is None
        assert "NaN" not in (tmp_path / "audit.jsonl").read_text()

    def test_the_token_is_still_left_out(self):
        event = AuditLog().record("probe", token="secret", n=1)
        assert "token" not in event and event["n"] == 1

    def test_seq_action_and_actor(self):
        log = AuditLog()
        first = log.record("a.b", actor="cell-key")
        second = log.record("c.d")
        assert (first["seq"], first["action"], first["actor"]) == (
            1, "a.b", "cell-key")
        assert (second["seq"], second["actor"]) == (2, "anonymous")


class TestAValueThatIsNoJsonAtAll:
    """A key that is no text, or a value that holds itself. Its text is
    better than no record, and the rest of the record stands."""

    def test_a_key_that_is_no_text(self, tmp_path):
        log = AuditLog(tmp_path / "audit.jsonl")
        event = log.record("probe", bad={(1, 2): "x"}, n=1)
        assert event["bad"] == "{(1, 2): 'x'}"
        assert event["n"] == 1
        assert _lines(tmp_path / "audit.jsonl") == [event]
        assert log.sink_errors == 0

    def test_a_value_that_holds_itself(self, tmp_path):
        log = AuditLog(tmp_path / "audit.jsonl")
        event = log.record("probe", bad=_circular())
        assert event["bad"] == "[[...]]"
        assert _lines(tmp_path / "audit.jsonl") == [event]

    def test_a_long_text_is_cut(self):
        event = AuditLog().record("probe", bad={(1, 2): "x" * 5000})
        assert len(event["bad"]) == 500

    def test_a_value_with_no_text(self, tmp_path):
        log = AuditLog(tmp_path / "audit.jsonl")
        event = log.record("probe", bad=_NoText())
        assert event["bad"] == "<_NoText, which has no text>"
        assert _lines(tmp_path / "audit.jsonl") == [event]

    def test_the_bus_gets_the_same_record(self):
        seen = []
        log = AuditLog()
        log.on_record = lambda kind, **fields: seen.append((kind, fields))
        log.record("probe", bad={(1, 2): "x"})
        assert seen == [("audit.probe", {"action": "probe",
                                         "actor": "anonymous",
                                         "bad": "{(1, 2): 'x'}"})]


class _BrokenPath:
    """A sink that fails with something other than OSError."""

    def open(self, mode):
        raise RuntimeError("the sink broke in a new way")

    def __str__(self) -> str:
        return "/nowhere/audit.jsonl"


class TestTheSinkNeverRaises:
    def test_whatever_it_fails_with(self):
        log = AuditLog(_BrokenPath())                 # type: ignore[arg-type]
        event = log.record("probe", n=1)
        assert event["action"] == "probe"
        assert log.sink_errors == 1
        assert log.sink_last_error == "the sink broke in a new way"
        assert len(log) == 1, "the record is still in memory"

    def test_health_says_the_trail_is_no_longer_whole(self):
        log = AuditLog(_BrokenPath())                 # type: ignore[arg-type]
        log.record("probe")
        health = log.health()
        assert health["durable"] is False and health["sink_errors"] == 1

    def test_the_bus_is_still_told(self):
        seen = []
        log = AuditLog(_BrokenPath())                 # type: ignore[arg-type]
        log.on_record = lambda kind, **fields: seen.append(kind)
        log.record("probe")
        assert seen == ["audit.probe"]


class TestAStopIsAnsweredWhateverItsRecordHolds:
    """POST /motion/stop records after it has sent its commands. A record
    that cannot be written as it came must not take the answer away."""

    @pytest.fixture
    def client(self, fake, tmp_path):
        app_mod.create_app(config_mod.load(**{
            "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.upload_port": fake.upload_port,
            "robot.download_port": fake.download_port,
            "audit.file": str(tmp_path / "audit.jsonl")}))
        with TestClient(app_mod.app) as c:
            yield c

    @pytest.fixture
    def planted(self, monkeypatch):
        """Every record gets one more detail, as a careless caller would
        add it."""
        def plant(extra):
            real = app_mod.audit.record

            def record(action, **detail):
                return real(action, planted=extra, **detail)

            monkeypatch.setattr(app_mod.audit, "record", record)
        return plant

    @pytest.mark.parametrize("extra", [{1}, {(1, 2): "x"}],
                             ids=["a set", "a key that is no text"])
    def test_stop(self, client, fake, planted, extra):
        planted(extra)
        fake.calls.clear()
        answer = client.post("/api/v1/motion/stop")
        assert answer.status_code == 200, answer.text
        assert answer.json()["stop_requested"] is True
        assert "StopMotion" in [name for name, _ in fake.calls]

    @pytest.mark.parametrize("extra", [{1}, {(1, 2): "x"}],
                             ids=["a set", "a key that is no text"])
    def test_the_listing_still_answers(self, client, planted, extra):
        """GET /api/v1/events answered 500 for a key that is no text, for
        as long as the record was among the newest."""
        planted(extra)
        client.post("/api/v1/motion/stop")
        listing = client.get("/api/v1/events")
        assert listing.status_code == 200, listing.text
        (stop,) = [e for e in listing.json()["events"]
                   if e["action"] == "motion.stop"]
        assert stop["planted"] == str(extra)

    def test_the_file_and_the_listing_agree(self, client, planted, tmp_path):
        planted({1})
        client.post("/api/v1/motion/stop")
        listed = client.get("/api/v1/events").json()["events"]
        written = _lines(tmp_path / "audit.jsonl")
        assert sorted(written, key=lambda e: e["seq"]) == sorted(
            listed, key=lambda e: e["seq"])
