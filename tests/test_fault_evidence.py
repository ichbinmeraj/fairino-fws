"""The controller's own log, fetched and kept for every fault."""
from __future__ import annotations

import io
import tarfile
import time

from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.fault_evidence import FaultEvidence, notable_lines

API = "/api/v1"


def _archive(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in files.items():
            blob = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(blob)
            tar.addfile(info, io.BytesIO(blob))
    return buf.getvalue()


LOG = _archive({
    "rblog/a.log": "ok line\n[FATAL] overJointVel jC 0 90 0\nmore\n",
    "rblog/b.log": "statusWord 8712\nnothing here\n",
    "rblog/c.log": "quiet\n",
})


def test_notable_lines_keep_only_fault_records():
    lines = notable_lines(LOG)
    assert lines == {"rblog/a.log": ["[FATAL] overJointVel jC 0 90 0"],
                     "rblog/b.log": ["statusWord 8712"]}


def _wait(pred, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_a_fault_is_fetched_kept_and_linked_to_its_recording(tmp_path):
    ev = FaultEvidence(tmp_path, lambda since: (LOG, "fetched"), delay_s=0.05)
    ev.on_fault(1, 115, recording="fault_1_115.jsonl")
    assert _wait(lambda: ev.list())
    item = ev.list()[0]
    assert item["fault"] == "1/115" and item["lines"] == 2
    full = ev.get(item["id"])
    assert full["recording"] == "fault_1_115.jsonl"
    assert ev.archive_path(item["id"]).read_bytes() == LOG


def test_a_refused_fetch_is_retried_when_the_fault_clears(tmp_path):
    answers = [(None, "error 14: refused while faulted"), (LOG, "fetched")]
    ev = FaultEvidence(tmp_path, lambda since: answers.pop(0), delay_s=0.05)
    ev.on_fault(1, 149)
    assert _wait(lambda: (ev.state()["pending"] or {}).get("last_refusal"))
    assert ev.list() == []
    ev.on_clear()
    assert _wait(lambda: ev.list(), timeout=4)
    assert ev.state()["pending"] is None


# --- refusals by the gateway's own limit on log fetches -----------------------
#
# The fetcher allows one fetch per 15 s. A fault that follows another within
# that time, or a retry right after a fault was reset, is refused by that
# limit and not by the controller. Nothing tried again, and the note said
# "waiting for the fault to clear" about a fault that had cleared.

COOLDOWN = ("the controller log was fetched 11s ago; the next fetch is "
            "allowed in 4s")


def _answers(*answers):
    """A fetch that gives these answers in turn, and counts its calls."""
    left, calls = list(answers), []

    def fetch(since):
        calls.append(since)
        return left.pop(0)
    fetch.calls = calls
    return fetch


def test_a_fetch_the_gateways_own_limit_refused_is_tried_again_by_itself(tmp_path):
    fetch = _answers((None, COOLDOWN, 0.2), (LOG, "fetched", None))
    ev = FaultEvidence(tmp_path, fetch, delay_s=0.05)
    ev.on_fault(1, 113)
    assert _wait(lambda: ev.list(), timeout=4), (
        "the log was never fetched: nothing tried again after the limit")
    assert ev.list()[0]["fault"] == "1/113"
    assert ev.state()["pending"] is None


def test_while_it_waits_for_its_own_limit_it_says_so(tmp_path):
    fetch = _answers((None, COOLDOWN, 1.5), (LOG, "fetched", None))
    ev = FaultEvidence(tmp_path, fetch, delay_s=0.05)
    ev.on_fault(1, 113)
    assert _wait(lambda: (ev.state()["pending"] or {}).get("last_refusal"))
    waiting = ev.state()["pending"]["waiting_for"]
    assert "limit" in waiting and "fault to clear" not in waiting
    assert _wait(lambda: ev.list(), timeout=5)


def test_a_retry_refused_after_the_fault_cleared_is_tried_again_too(tmp_path):
    """The usual case on a controller that refuses the download while it is
    faulted: the first try fails, the fault is reset seconds later, and the
    retry after the reset comes inside the 15 s of the first try."""
    fetch = _answers((None, "error 14: refused while faulted"),
                     (None, COOLDOWN, 0.2), (LOG, "fetched", None))
    ev = FaultEvidence(tmp_path, fetch, delay_s=0.05)
    ev.on_fault(1, 149)
    assert _wait(lambda: (ev.state()["pending"] or {}).get("last_refusal"))
    ev.on_clear()
    assert _wait(lambda: ev.list(), timeout=6)
    assert ev.state()["pending"] is None


def test_a_long_wait_is_not_slept_through(tmp_path):
    """Four fetches in ten minutes is the ceiling, and the next opening can
    be minutes away. The gateway does not start a file transfer by itself
    minutes later: it says that it stopped and how to get the log."""
    fetch = _answers((None, "4 log fetches in the last 600s is this "
                            "gateway's ceiling", 420.0))
    ev = FaultEvidence(tmp_path, fetch, delay_s=0.05)
    ev.on_fault(1, 113)
    assert _wait(lambda: (ev.state()["pending"] or {}).get("last_refusal"))
    pending = ev.state()["pending"]
    assert "by hand" in pending["waiting_for"]
    assert "ceiling" in pending["last_refusal"]
    time.sleep(0.5)
    assert len(fetch.calls) == 1


def test_it_does_not_try_for_ever(tmp_path):
    fetch = _answers(*[(None, COOLDOWN, 0.05)] * 6)
    ev = FaultEvidence(tmp_path, fetch, delay_s=0.05)
    ev.on_fault(1, 113)
    assert _wait(lambda: "by hand" in (ev.state()["pending"] or {})
                 .get("waiting_for", ""), timeout=6)
    time.sleep(1.0)
    assert len(fetch.calls) == 3      # the first try and two more


def test_a_retry_does_not_start_while_a_program_runs(tmp_path):
    """What a log fetch does to a running program has not been measured.
    The first fetch comes seconds after the fault. A retry comes later,
    when somebody may have started the program again."""
    fetch = _answers((None, COOLDOWN, 0.2), (LOG, "fetched", None))
    ev = FaultEvidence(tmp_path, fetch, delay_s=0.05,
                       hold=lambda: "a program is running")
    ev.on_fault(1, 113)
    assert _wait(lambda: "by hand" in (ev.state()["pending"] or {})
                 .get("waiting_for", ""), timeout=4)
    assert "a program is running" in ev.state()["pending"]["last_refusal"]
    assert len(fetch.calls) == 1 and ev.list() == []


def test_a_fault_that_cleared_before_the_refusal_is_not_waited_for(tmp_path):
    """The fault was reset while the first fetch was still on its way. The
    refusal came after that, and the note waited for a clear that had
    already happened."""
    import threading
    entered, go_on = threading.Event(), threading.Event()
    answers = [(None, "the controller log could not be fetched: timed out"),
               (LOG, "fetched", None)]

    def fetch(since):
        if len(answers) == 2:
            entered.set()
            go_on.wait(5)
        return answers.pop(0)

    ev = FaultEvidence(tmp_path, fetch, delay_s=0.05)
    ev.on_fault(1, 149)
    assert entered.wait(3)
    ev.on_clear()                     # reset while the fetch is running
    go_on.set()
    assert _wait(lambda: ev.list(), timeout=5), (
        "no retry: the note waits for a clear that has already happened")


def test_that_late_retry_does_not_start_while_a_program_runs_either(tmp_path):
    """A fetch can take many seconds to be refused, and the reset came while
    it ran. By the time the refusal is in, somebody may have started the
    program again, so this retry asks first, as the one after the limit
    does."""
    import threading
    entered, go_on = threading.Event(), threading.Event()
    calls = []

    def fetch(since):
        calls.append(since)
        if len(calls) == 1:
            entered.set()
            go_on.wait(5)
            return (None, "the controller log could not be fetched: timed out")
        return (LOG, "fetched", None)

    ev = FaultEvidence(tmp_path, fetch, delay_s=0.05,
                       hold=lambda: "a program was running")
    ev.on_fault(1, 149)
    assert entered.wait(3)
    ev.on_clear()                     # reset while the fetch is running
    go_on.set()
    assert _wait(lambda: "by hand" in (ev.state()["pending"] or {})
                 .get("waiting_for", ""), timeout=4), (
        "a file transfer was started without asking whether a program runs")
    assert "a program was running" in ev.state()["pending"]["last_refusal"]
    assert "timed out" in ev.state()["pending"]["last_refusal"]
    assert len(calls) == 1 and ev.list() == []


def test_after_its_last_try_it_says_that_it_stopped(tmp_path):
    fetch = _answers((None, "error 14: refused while faulted"),
                     (None, "the controller log could not be fetched: reset"))
    ev = FaultEvidence(tmp_path, fetch, delay_s=0.05)
    ev.on_fault(1, 149)
    assert _wait(lambda: (ev.state()["pending"] or {}).get("last_refusal"))
    assert ev.state()["pending"]["waiting_for"] == "the fault to clear"
    ev.on_clear()
    assert _wait(lambda: "by hand" in ev.state()["pending"]["waiting_for"],
                 timeout=4)
    assert "reset" in ev.state()["pending"]["last_refusal"]


def test_a_fetch_by_hand_ends_the_note_that_asked_for_one(tmp_path):
    fetch = _answers((None, "ceiling", 420.0), (LOG, "fetched", None))
    ev = FaultEvidence(tmp_path, fetch, delay_s=0.05)
    ev.on_fault(1, 113)
    assert _wait(lambda: "by hand" in (ev.state()["pending"] or {})
                 .get("waiting_for", ""))
    assert ev.fetch_now("asked for on the Faults page")["saved"]
    assert ev.state()["pending"] is None


def test_old_logs_are_pruned(tmp_path):
    ev = FaultEvidence(tmp_path, lambda since: (LOG, "fetched"), keep=2)
    for i in range(4):
        ev.fetch_now(f"manual {i}")
        time.sleep(1.05)          # ids are per second
    assert len(ev.list()) == 2
    assert len(list((tmp_path / "fault_logs").glob("*.tar.gz"))) == 2


def test_disabled_does_nothing(tmp_path):
    ev = FaultEvidence(tmp_path, lambda since: (LOG, "fetched"),
                       delay_s=0.05, enabled=False)
    ev.on_fault(1, 115)
    time.sleep(0.3)
    assert ev.list() == []


def test_ids_cannot_reach_outside_the_folder(tmp_path):
    ev = FaultEvidence(tmp_path, lambda since: (LOG, "fetched"))
    assert ev.get("../../etc/passwd") is None
    assert ev.archive_path("..") is None


def test_the_gateway_fetches_the_log_after_a_fault(fake, tmp_path):
    settings = config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        "fault_logs.delay_s": 1.0,
    })
    app_mod.create_app(settings)
    with TestClient(app_mod.app) as c:
        # A fault already latched at the first reading is not an edge.
        assert _wait(lambda: app_mod.edges._faulted is False)
        fake.latch_fault(1, 115)
        assert _wait(lambda: c.get(f"{API}/errors/logs").json()["logs"],
                     timeout=10)
        item = c.get(f"{API}/errors/logs").json()["logs"][0]
        assert item["fault"] == "1/115"
        full = c.get(f"{API}/errors/logs/{item['id']}").json()
        assert any("fault 1/115" in ln for v in full["lines"].values()
                   for ln in v)
        r = c.get(f"{API}/errors/logs/{item['id']}/archive")
        assert r.status_code == 200 and r.content[:2] == b"\x1f\x8b"
        assert c.get(f"{API}/errors/logs/nope").status_code == 404


def test_a_fetch_still_waiting_ends_with_its_app(fake, tmp_path):
    """The fetch waits a few seconds after the fault. An app that ends
    first asks the controller for nothing more. In one process the next
    app is already on another controller, and the fetch went to that one:
    a later test's simulator was asked for its log (CI runs of 22 Dec
    2026)."""
    settings = config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        "fault_logs.delay_s": 2.0,
    })
    app_mod.create_app(settings)
    with TestClient(app_mod.app):
        assert _wait(lambda: app_mod.edges._faulted is False)
        fake.latch_fault(1, 115)
        assert _wait(lambda: app_mod.fault_evidence.state()["pending"])
    assert not _wait(lambda: fake.rblog_fetches, timeout=3.0), (
        "the controller was asked for its log after the app had ended")
    assert app_mod.fault_evidence.list() == []


# --- through the whole gateway, with its real fetcher and limit ---------------

def _app(fake, tmp_path, monkeypatch, *, interval, budget=4):
    monkeypatch.setattr(app_mod, "FAULT_LOG_MIN_INTERVAL_S", interval)
    monkeypatch.setattr(app_mod, "FAULT_LOG_BUDGET", budget)
    settings = config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        "fault_logs.delay_s": 1.0,
    })
    app_mod.create_app(settings)


def _two_faults(fake, c):
    """One fault, fetched and reset, then another inside the limit."""
    assert _wait(lambda: app_mod.edges._faulted is False)
    fake.trip_fault(1, 115)
    assert _wait(lambda: c.get(f"{API}/errors/logs").json()["logs"], timeout=10)
    fake.clear_fault()
    assert _wait(lambda: app_mod.edges._faulted is False)
    fake.trip_fault(1, 113)
    assert _wait(lambda: (c.get(f"{API}/errors/logs").json()["fetch"]["pending"]
                          or {}).get("last_refusal"), timeout=10)


def test_a_second_fault_within_seconds_gets_its_log_too(fake, tmp_path, monkeypatch):
    _app(fake, tmp_path, monkeypatch, interval=4.0)
    with TestClient(app_mod.app) as c:
        _two_faults(fake, c)
        pending = c.get(f"{API}/errors/logs").json()["fetch"]["pending"]
        assert "limit" in pending["waiting_for"]
        assert _wait(lambda: len(c.get(f"{API}/errors/logs").json()["logs"]) == 2,
                     timeout=12), "the second fault's log was never fetched"
        got = c.get(f"{API}/errors/logs").json()
        assert [x["fault"] for x in got["logs"]] == ["1/113", "1/115"]
        assert got["fetch"]["pending"] is None
        assert fake.rblog_fetches == 2


def test_a_program_started_again_keeps_the_retry_away(fake, tmp_path, monkeypatch):
    _app(fake, tmp_path, monkeypatch, interval=4.0)
    with TestClient(app_mod.app) as c:
        _two_faults(fake, c)
        fake.clear_fault()
        fake.state.program_state = 2          # somebody pressed Run again
        try:
            assert _wait(lambda: "by hand" in c.get(f"{API}/errors/logs")
                         .json()["fetch"]["pending"]["waiting_for"], timeout=12)
            pending = c.get(f"{API}/errors/logs").json()["fetch"]["pending"]
            assert "a program was running" in pending["last_refusal"]
            assert fake.rblog_fetches == 1
        finally:
            fake.state.program_state = 1


def test_at_the_ceiling_the_note_asks_for_a_fetch_by_hand(fake, tmp_path, monkeypatch):
    _app(fake, tmp_path, monkeypatch, interval=0.0, budget=1)
    with TestClient(app_mod.app) as c:
        _two_faults(fake, c)
        pending = c.get(f"{API}/errors/logs").json()["fetch"]["pending"]
        assert pending["fault"] == "1/113"
        assert "by hand" in pending["waiting_for"]
        assert "ceiling" in pending["last_refusal"]
        assert "upload" not in pending["last_refusal"]
        assert fake.rblog_fetches == 1


class TestWhatHoldsARetry:
    """The status stream answers; the controller is not asked."""

    def _frame(self, monkeypatch, **frame):
        monkeypatch.setattr(app_mod.telemetry, "snapshot", lambda: frame)
        return app_mod._fault_log_hold()

    def test_a_running_program_does(self, monkeypatch):
        assert "running" in self._frame(monkeypatch, fresh=True, program_state=2)

    def test_the_byte_as_read_counts_where_the_value_is_not_trusted_yet(
            self, monkeypatch):
        assert "running" in self._frame(
            monkeypatch, fresh=True, program_state=None, raw_program_state=2)

    def test_a_stopped_or_a_paused_program_does_not(self, monkeypatch):
        assert self._frame(monkeypatch, fresh=True, program_state=1) is None
        # A fault often leaves the program paused. That is when the log is
        # wanted, and nothing moves.
        assert self._frame(monkeypatch, fresh=True, program_state=3) is None

    def test_a_stream_that_cannot_say_does(self, monkeypatch):
        assert "could not say" in self._frame(monkeypatch, fresh=False)
