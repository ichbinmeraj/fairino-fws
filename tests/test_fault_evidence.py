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
