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

The fetcher has a limit of its own (one fetch per 15 s, four in ten
minutes), because repeated file-transfer load wedged the controller once.
A second fault within those seconds, or the retry after a quick reset, is
refused by that limit and not by the controller. Such a fetch is tried
again when the limit allows, twice at most and only when that is seconds
away, and not while a program runs. When the gateway stops trying, the
note says so and asks for a fetch by hand; it does not go on saying that it
waits for a fault to clear.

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

#: What the note waits for, in the words of GET /errors/logs.
WAITS_FOR_FETCH = "the fetch"
WAITS_FOR_CLEAR = "the fault to clear"
WAITS_FOR_LIMIT = "this gateway's own limit on log fetches"
WAITS_FOR_RETRY = "one more try, now that the fault has cleared"
GAVE_UP = ("a fetch by hand (POST /api/v1/errors/logs): the gateway has "
           "stopped trying")
#: A refusal by the gateway's own limit is tried again this many times,
LIMIT_RETRIES = 2
#: and only when the limit opens within this time. The ceiling of four
#: fetches in ten minutes can be minutes away; nothing sleeps that long to
#: start a file transfer by itself.
MAX_LIMIT_WAIT_S = 30.0
#: Past the moment the limit names, so the retry is not refused by a hair.
LIMIT_MARGIN_S = 0.5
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
                 fetch: Callable[[float], tuple[Any, ...]],
                 *, delay_s: float = 5.0, keep: int = 20,
                 enabled: bool = True,
                 hold: Callable[[], str | None] | None = None) -> None:
        """`fetch(since)` answers (archive or None, why) and may add a
        third value: the seconds until the fetcher's own limit allows
        another try, when that limit is what refused. `hold()` gives a
        reason not to start a retry now (a program is running), or None.
        It is asked before every retry but the one a second after the fault
        clears, which is as it always was."""
        self.dir = pathlib.Path(data_dir) / DIRNAME
        self._fetch = fetch
        self._hold = hold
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
               "at": time.time(), "since": time.monotonic(),
               "waiting_for": WAITS_FOR_FETCH, "limit_tries": 0}
        with self._lock:
            self._pending = job
        self._later(job, self.delay_s)

    def on_clear(self) -> None:
        """The fault cleared: retry a fetch the controller refused. A fetch
        still on its way learns of the clear from the job."""
        with self._lock:
            job = self._pending
            if job is None:
                return
            job["cleared"] = True
            go = job["waiting_for"] == WAITS_FOR_CLEAR
            if go:
                job["waiting_for"] = WAITS_FOR_RETRY
                job["tried_after_clear"] = True
        if go:
            self._later(job, 1.0)

    def _later(self, job: dict[str, Any], delay: float, *,
               ask: bool = False) -> None:
        """Try this job's fetch after `delay`. With `ask`, whatever holds a
        retry (a running program) is asked first."""
        threading.Thread(target=self._run, args=(job, delay, ask),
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
        out = self._fetch_and_keep(job)
        if out.get("saved"):
            # The note asked for this fetch, and the archive is newer than
            # its fault. A fetch the gateway is still trying keeps its note:
            # it will save its own archive, linked to the recording.
            with self._lock:
                if (self._pending is not None
                        and self._pending["waiting_for"] == GAVE_UP):
                    self._pending = None
        return out

    # ----------------------------------------------------------- the work
    def _run(self, job: dict[str, Any], delay: float,
             ask: bool = False) -> None:
        time.sleep(delay)
        with self._lock:
            if self._busy or self._pending is not job:
                return
            self._busy = True
        try:
            held = self._hold() if ask and self._hold is not None else None
            if held:
                with self._lock:
                    job["refused"] = (f"{held} at the moment the fetch could "
                                      f"be tried again; before that: "
                                      f"{job.get('refused')}")
                    job["waiting_for"] = GAVE_UP
                return
            out = self._fetch_and_keep(job)
            with self._lock:
                if out.get("saved"):
                    self._pending = None
                else:
                    self._refused(job, out)
        finally:
            with self._lock:
                self._busy = False

    def _refused(self, job: dict[str, Any], out: dict[str, Any]) -> None:
        """What a refused fetch waits for next. Called with the lock held."""
        job["refused"] = out.get("why")
        wait = out.get("retry_in_s")
        if wait is not None:
            # This gateway's own limit refused, not the controller.
            if wait <= MAX_LIMIT_WAIT_S and job["limit_tries"] < LIMIT_RETRIES:
                job["limit_tries"] += 1
                job["waiting_for"] = WAITS_FOR_LIMIT
                self._later(job, wait + LIMIT_MARGIN_S, ask=True)
            else:
                job["waiting_for"] = GAVE_UP
        elif not job.get("cleared"):
            job["waiting_for"] = WAITS_FOR_CLEAR
        elif not job.get("tried_after_clear"):
            # The fault was reset while this fetch was on its way. How long
            # ago is not bounded (a download can take its whole timeout to
            # fail), so this retry asks whether a program runs, as the ones
            # after the limit do.
            job["tried_after_clear"] = True
            job["waiting_for"] = WAITS_FOR_RETRY
            self._later(job, 1.0, ask=True)
        else:
            job["waiting_for"] = GAVE_UP

    def _fetch_and_keep(self, job: dict[str, Any]) -> dict[str, Any]:
        blob, why, *more = self._fetch(job["since"])
        if blob is None:
            return {"saved": False, "why": why,
                    "retry_in_s": more[0] if more else None}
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
                             "waiting_for": job["waiting_for"],
                             "last_refusal": job.get("refused")})}
