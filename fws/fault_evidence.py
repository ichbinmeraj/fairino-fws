"""The controller's own account of a fault, fetched and kept by the gateway.

On 16 Dec 2026 the cause of the FR20's 1/149 faults was found only in the
controller's own log (FATAL overJointVel with the wrist at 0/90/0,
overTransVel, statusWord 8712), long after the event, by hand. Fault codes
alone said "joint status word" or nothing at all on that firmware.

So on every fault's rising edge the gateway fetches the controller log
(rblog.tar.gz) a few seconds later, keeps it in data_dir/fault_logs next to
a short summary -- the log lines that name a fault or an error -- and links
the flight recording the poller dumped for the same fault. If the
controller refuses the download while faulted (error 14 refuses even
getters on 3.8), the fetch is retried once the fault clears.

It is a read: it sends nothing that changes the controller. It goes
through the gateway's one transfer slot (fws/files.py), so it never
overlaps a program upload.
"""
from __future__ import annotations

import io
import json
import pathlib
import re
import tarfile
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

DIRNAME = "fault_logs"

#: Lines worth showing from the controller log: fault and error records,
#: and the motion checks that tripped on 16 Dec.
NOTABLE = re.compile(
    r"FATAL|ERROR|\bErr|\berr(or)?\b|alarm|over\w*Vel|statusWord|"
    r"collision|overspeed|limit", re.IGNORECASE)

MAX_LINES_PER_FILE = 40
MAX_MEMBER_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024


def notable_lines(blob: bytes) -> dict[str, list[str]]:
    """{log file: the last MAX_LINES_PER_FILE notable lines}, in archive
    order. Not sorted by file time: the controller's clock runs backwards
    across reboots, so a newer-looking file can hold older records. Read in
    memory; nothing from the archive touches the disk here."""
    found: dict[str, list[str]] = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as tar:
        for member in tar:
            if not member.isfile() or member.size > MAX_MEMBER_BYTES:
                continue
            total += member.size
            if total > MAX_TOTAL_BYTES:
                break
            handle = tar.extractfile(member)
            if handle is None:
                continue
            text = handle.read().decode("utf-8", "replace")
            lines = [ln.strip() for ln in text.splitlines()
                     if NOTABLE.search(ln)]
            if lines:
                found[member.name] = lines[-MAX_LINES_PER_FILE:]
    return found


class FaultEvidence:
    """Fetches and keeps the controller log for each fault."""

    def __init__(self, data_dir: str | pathlib.Path,
                 fetch: Callable[[float], tuple[bytes | None, str]],
                 *, delay_s: float = 5.0, keep: int = 20,
                 enabled: bool = True) -> None:
        self.dir = pathlib.Path(data_dir) / DIRNAME
        self._fetch = fetch
        self.delay_s = delay_s
        self.keep = keep
        self.enabled = enabled
        self._lock = threading.Lock()
        self._pending: dict[str, Any] | None = None
        self._busy = False

    # ----------------------------------------------------------- triggers
    def on_fault(self, main: int, sub: int, recording: str | None = None) -> None:
        """Rising edge of a fault: fetch after delay_s, on a thread."""
        if not self.enabled:
            return
        job = {"main": int(main), "sub": int(sub), "recording": recording,
               "at": time.time(), "since": time.monotonic()}
        with self._lock:
            self._pending = job
        threading.Thread(target=self._run, args=(job, self.delay_s),
                         daemon=True, name="fault-evidence").start()

    def on_clear(self) -> None:
        """The fault cleared: retry a fetch the controller refused."""
        with self._lock:
            job = self._pending
        if job is not None and job.get("refused"):
            threading.Thread(target=self._run, args=(job, 1.0),
                             daemon=True, name="fault-evidence").start()

    def drop_pending(self) -> None:
        """The app is ending. A fetch still waiting, for its delay or for
        the fault to clear, is dropped: it would run after the app and ask
        whatever controller the process is on by then. One already running
        finishes."""
        with self._lock:
            self._pending = None

    def fetch_now(self, reason: str) -> dict[str, Any]:
        """A person asked for the log now. Runs in the caller's thread."""
        job = {"main": None, "sub": None, "recording": None, "at": time.time(),
               "since": time.monotonic(), "reason": reason}
        return self._fetch_and_keep(job)

    # ----------------------------------------------------------- the work
    def _run(self, job: dict[str, Any], delay: float) -> None:
        time.sleep(delay)
        with self._lock:
            if self._busy or self._pending is not job:
                return
            self._busy = True
        try:
            out = self._fetch_and_keep(job)
            with self._lock:
                if out.get("saved"):
                    self._pending = None
                else:
                    job["refused"] = out.get("why")
        finally:
            with self._lock:
                self._busy = False

    def _fetch_and_keep(self, job: dict[str, Any]) -> dict[str, Any]:
        blob, why = self._fetch(job["since"])
        if blob is None:
            return {"saved": False, "why": why}
        stamp = datetime.fromtimestamp(job["at"], UTC).strftime("%Y%m%dT%H%M%SZ")
        code = (f"{job['main']}-{job['sub']}" if job["main"] is not None
                else "manual")
        base = f"{stamp}_{code}"
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / f"{base}_rblog.tar.gz").write_bytes(blob)
        try:
            lines = notable_lines(blob)
            unreadable = None
        except (tarfile.TarError, OSError, EOFError) as e:
            lines, unreadable = {}, f"archive not readable: {e}"
        summary = {
            "id": base,
            "fault": (f"{job['main']}/{job['sub']}" if job["main"] is not None
                      else None),
            "fault_at": job["at"],
            "fetched_at": time.time(),
            "reason": job.get("reason"),
            "recording": job.get("recording"),
            "archive": f"{base}_rblog.tar.gz",
            "bytes": len(blob),
            "lines": lines,
            "unreadable": unreadable,
            "note": ("lines that name a fault or an error, per log file in "
                     "archive order; times are the controller's own clock, "
                     "which runs backwards across reboots"),
        }
        (self.dir / f"{base}.json").write_text(json.dumps(summary, indent=1))
        self._prune()
        return {"saved": True, **summary}

    def _prune(self) -> None:
        for old in sorted(self.dir.glob("*.json"))[:-self.keep or None]:
            old.unlink(missing_ok=True)
            (self.dir / f"{old.stem}_rblog.tar.gz").unlink(missing_ok=True)

    # ------------------------------------------------------------- reads
    def list(self) -> list[dict[str, Any]]:
        if not self.dir.exists():
            return []
        out = []
        for p in sorted(self.dir.glob("*.json"), reverse=True):
            try:
                d = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            n = sum(len(v) for v in (d.get("lines") or {}).values())
            out.append({k: d.get(k) for k in
                        ("id", "fault", "fault_at", "fetched_at", "reason",
                         "recording", "bytes")} | {"lines": n})
        return out

    def get(self, evidence_id: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[0-9TZ]+_[0-9a-z-]+", evidence_id):
            return None
        p = self.dir / f"{evidence_id}.json"
        if not p.exists():
            return None
        return json.loads(p.read_text())

    def archive_path(self, evidence_id: str) -> pathlib.Path | None:
        if self.get(evidence_id) is None:
            return None
        p = self.dir / f"{evidence_id}_rblog.tar.gz"
        return p if p.exists() else None

    def state(self) -> dict[str, Any]:
        with self._lock:
            job = self._pending
        return {"enabled": self.enabled, "delay_s": self.delay_s,
                "keep": self.keep,
                "pending": (None if job is None else
                            {"fault": f"{job['main']}/{job['sub']}",
                             "waiting_for": ("the fault to clear"
                                             if job.get("refused") else
                                             "the fetch"),
                             "last_refusal": job.get("refused")})}
