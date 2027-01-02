"""A history that survives a restart: alarms, and who commanded what.

WHY. The audit trail lives in a bounded deque unless a file is named, and a
fault exists only as an edge on the event bus -- so the morning after an
incident the two questions that matter ("what faulted, and how often?" and
"what was the arm told to do just before?") had nothing to read. The flight
recorder keeps the telemetry; this keeps the facts around it.

WHAT. One SQLite file beside the audit trail, with two tables:

  * events -- every audited command and every edge the bus carries, in one
    monotonic sequence. The id survives restarts, so a consumer that remembers
    the last id it read never misses or repeats a row. Commands that can move
    the arm also carry where the arm WAS when they were accepted.
  * alarms -- one row per latched fault: the code and its meaning, when it
    latched and cleared, the arm's pose and program at that moment, the
    commands of the preceding seconds, and the flight-recorder dump taken for
    it. That is the unit an operator, a Pareto chart, or a program that
    learns from faults actually wants; reassembling it from edges is the work
    every consumer would otherwise redo.

WHAT IT IS NOT. It is not telemetry (the recorder has that), and it records
nothing about reads. Nothing here is a safety function: a history is written
after the fact, by a process that can itself stop.

WRITES NEVER SLOW A COMMAND. The bus hands events to a bounded queue and a
single thread drains it into SQLite. An SD card that stalls costs history
rows, which are counted and reported through health -- never a robot command.
"""
from __future__ import annotations

import contextlib
import json
import pathlib
import queue
import sqlite3
import threading
import time
from collections.abc import Callable
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts     REAL NOT NULL,
    kind   TEXT NOT NULL,
    source TEXT NOT NULL,
    actor  TEXT,
    data   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_kind ON events(kind, id);
CREATE TABLE IF NOT EXISTS alarms (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    raised_at  REAL NOT NULL,
    cleared_at REAL,
    main       INTEGER NOT NULL,
    sub        INTEGER NOT NULL,
    text       TEXT,
    known      INTEGER NOT NULL,
    how_seen   TEXT NOT NULL,
    how_cleared TEXT,
    recording  TEXT,
    context    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS alarms_code ON alarms(main, sub, raised_at);
"""

# Commands that can move the arm or change what moves it. These rows carry
# the pose at the moment the command was accepted. "watchdog.stop." is the
# watchdog's stop when it is run again, and the row that says how that
# ended (fws/stop_again.py).
MOTION_KINDS = ("motion.", "execution.", "safety.stop", "watchdog.stop",
                "watchdog.stop.",
                "robot.enable", "robot.mode", "robot.speed", "gripper.")

# How far back "what was commanded just before the fault" looks.
CONTEXT_WINDOW_S = 30.0
CONTEXT_MAX = 20

# Deep enough for a burst of jogs behind a slow disk; a dead disk drops and
# counts rather than holding memory.
QUEUE_DEPTH = 5000

DEFAULT_MAX_EVENTS = 200_000


def is_motion(kind: str) -> bool:
    return kind.startswith(MOTION_KINDS)


def _round(values: Any) -> Any:
    if isinstance(values, (list, tuple)):
        return [round(float(v), 3) if isinstance(v, (int, float)) else v
                for v in values]
    return None


class RecordStore:
    def __init__(self, path: pathlib.Path | str,
                 max_events: int = DEFAULT_MAX_EVENTS,
                 describe: Callable[[int], dict[str, Any]] | None = None,
                 snapshot: Callable[[], dict[str, Any]] | None = None,
                 describe_fault: Callable[[int, int], dict[str, Any]]
                 | None = None) -> None:
        self.path = pathlib.Path(path)
        self.max_events = max_events
        self._describe = describe
        # Preferred: the meaning of the main/sub PAIR. ``describe`` looks the
        # two numbers up one by one and stays only for older callers.
        self._describe_fault = describe_fault
        self._snapshot = snapshot
        self._lock = threading.Lock()
        self._q: queue.Queue[tuple | None] = (
            queue.Queue(maxsize=QUEUE_DEPTH))
        self.dropped = 0
        self.write_errors = 0
        self.last_error: str | None = None
        self._conn: sqlite3.Connection | None = None
        self._opened = False
        self._open_lock = threading.Lock()
        self._fault_lock = threading.Lock()
        self._open_alarm: int | None = None
        self._fault: tuple[int, int] | None = None   # None == not yet read
        self._writes = 0
        self._thread = threading.Thread(target=self._drain, daemon=True)
        self._thread.start()

    @property
    def _db(self) -> sqlite3.Connection | None:
        """Opened on first use, not at construction: importing the gateway
        must not create files in a data directory nobody chose yet."""
        if not self._opened:
            with self._open_lock:
                if not self._opened:
                    self._connect()
                    self._opened = True
        return self._conn

    def _connect(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(self.path), check_same_thread=False,
                                 isolation_level=None)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript(SCHEMA)
            row = db.execute("SELECT id FROM alarms WHERE cleared_at IS NULL "
                             "ORDER BY id DESC LIMIT 1").fetchone()
            self._open_alarm = row[0] if row else None
            self._conn = db
        except (OSError, sqlite3.Error) as e:
            # A history that cannot open must not stop the gateway.
            self.write_errors += 1
            self.last_error = f"could not open {self.path}: {e}"[:300]

    # -- ingest ------------------------------------------------------------
    def on_bus_event(self, event: dict[str, Any]) -> None:
        """Called by the bus for every event. Never blocks, never raises."""
        kind = str(event.get("kind", ""))
        fields = {k: v for k, v in event.items()
                  if k not in ("seq", "ts", "kind", "dropped")}
        if kind.startswith("audit."):
            kind, source = kind[len("audit."):], "command"
            fields.pop("action", None)
        else:
            source = "edge"
        actor = fields.pop("actor", None)
        if is_motion(kind) and self._snapshot is not None:
            with contextlib.suppress(Exception):
                snap = self._snapshot()
                at = {"joints": _round(snap.get("joints")),
                      "tcp": _round(snap.get("tcp"))}
                if at["joints"] or at["tcp"]:
                    fields["at"] = at
        if kind == "recording.dumped" and fields.get("file"):
            self._attach_recording(str(fields["file"]))
        try:
            self._q.put_nowait((float(event.get("ts") or time.time()), kind,
                                source, actor, fields))
        except queue.Full:
            self.dropped += 1

    def _drain(self) -> None:
        while True:
            item = self._q.get()
            try:
                if item is None:
                    return
                self._insert(*item)
            finally:
                self._q.task_done()

    def _insert(self, ts: float, kind: str, source: str, actor: str | None,
                data: dict) -> None:
        if self._db is None:
            self.dropped += 1
            return
        try:
            with self._lock:
                self._db.execute(
                    "INSERT INTO events(ts, kind, source, actor, data) "
                    "VALUES(?,?,?,?,?)",
                    (ts, kind, source, actor,
                     json.dumps(data, default=str, separators=(",", ":"))))
                self._writes += 1
                if self._writes % 500 == 0:
                    self._trim()
        except sqlite3.Error as e:
            self.write_errors += 1
            self.last_error = str(e)[:300]

    def _trim(self) -> None:
        """Oldest events go first. Alarms are never trimmed: they are few,
        and each already carries the commands that preceded it."""
        assert self._db is not None
        (top,) = self._db.execute("SELECT MAX(id) FROM events").fetchone()
        if top:
            self._db.execute("DELETE FROM events WHERE id <= ?",
                             (top - self.max_events,))

    def flush(self, timeout: float = 5.0) -> None:
        """Wait until everything queued so far is on disk (tests, shutdown)."""
        deadline = time.time() + timeout
        while self._q.unfinished_tasks and time.time() < deadline:
            time.sleep(0.005)

    # -- alarms ------------------------------------------------------------
    def observe_fault(self, main: int, sub: int) -> None:
        """Feed every successful fault reading. Opens and closes alarm rows.

        Driven by readings rather than by the bus's latch/clear edges for two
        cases the edges cannot express: a fault already latched when the
        gateway starts (the first reading is not a transition, and the
        gateway restarting is exactly when someone is looking), and one fault
        code replacing another without the arm ever reading healthy.
        """
        with self._fault_lock:
            self._observe(int(main), int(sub))

    def _observe(self, main: int, sub: int) -> None:
        now = (main, sub)
        if self._db is None:
            return
        first = self._fault is None
        if now == self._fault:
            return
        was, self._fault = self._fault, now
        faulted = bool(now[0] or now[1])
        with contextlib.suppress(sqlite3.Error):
            if self._open_alarm is not None:
                open_code = self._code_of(self._open_alarm)
                if faulted and first and open_code == now:
                    return      # the same fault, still latched across a restart
                self._close(self._open_alarm, (
                    "while the gateway was not running" if first
                    else "replaced by another fault" if faulted
                    else self._how_cleared()))
            if faulted:
                self._open(now, "already latched when the gateway started"
                           if first else "latched" if not (was and any(was))
                           else "followed another fault")

    def _code_of(self, alarm_id: int) -> tuple[int, int] | None:
        if self._db is None:
            return None
        with self._lock:
            row = self._db.execute("SELECT main, sub FROM alarms WHERE id=?",
                                   (alarm_id,)).fetchone()
        return (row[0], row[1]) if row else None

    def _how_cleared(self) -> str:
        """Was the clear asked for through this gateway? A fault that clears
        with no reset on record was cleared at the pendant or by the
        controller, which is worth telling apart."""
        self.flush(1.0)
        if self._db is None:
            return "cleared"
        with self._lock:
            row = self._db.execute(
                "SELECT actor FROM events WHERE kind='errors.reset' "
                "AND ts >= ? ORDER BY id DESC LIMIT 1",
                (time.time() - 10.0,)).fetchone()
        if row is None:
            return "cleared outside this gateway (pendant or controller)"
        return f"reset through the gateway by {row[0] or 'anonymous'}"

    def _open(self, code: tuple[int, int], how_seen: str) -> None:
        if self._db is None:
            return
        self.flush(1.0)
        main, sub = code
        text, known = None, False
        if self._describe_fault is not None:
            with contextlib.suppress(Exception):
                d = self._describe_fault(main, sub)
                known = bool(d.get("known"))
                text = d.get("description") or d.get("group")
        elif self._describe is not None:
            with contextlib.suppress(Exception):
                parts = []
                for c in (main, sub):
                    if not c:
                        continue
                    d = self._describe(c)
                    known = known or bool(d.get("known"))
                    if d.get("description"):
                        parts.append(str(d["description"]))
                text = "; ".join(parts) or None
        ts = time.time()
        context: dict[str, Any] = {}
        if self._snapshot is not None:
            with contextlib.suppress(Exception):
                snap = self._snapshot()
                context["joints"] = _round(snap.get("joints"))
                context["tcp"] = _round(snap.get("tcp"))
                context["program_state"] = snap.get("program_state")
                context["loaded_program"] = (
                    str(snap.get("loaded_program_truncated") or "")
                    .strip("\x00 ") or None)
                context["telemetry_age_s"] = (
                    None if not snap.get("ts")
                    else round(ts - float(snap["ts"]), 3))
        with self._lock:
            rows = self._db.execute(
                "SELECT id, ts, kind, actor FROM events WHERE source='command' "
                "AND ts >= ? ORDER BY id DESC LIMIT ?",
                (ts - CONTEXT_WINDOW_S, CONTEXT_MAX)).fetchall()
            context["commands_before"] = [
                {"event": r[0], "seconds_before": round(ts - r[1], 2),
                 "kind": r[2], "actor": r[3]} for r in rows]
            cur = self._db.execute(
                "INSERT INTO alarms(raised_at, main, sub, text, known, "
                "how_seen, context) VALUES(?,?,?,?,?,?,?)",
                (ts, main, sub, text, int(known), how_seen,
                 json.dumps(context, default=str, separators=(",", ":"))))
            self._open_alarm = cur.lastrowid

    def _close(self, alarm_id: int, how: str) -> None:
        if self._db is None:
            return
        with self._lock:
            self._db.execute(
                "UPDATE alarms SET cleared_at=?, how_cleared=? WHERE id=? "
                "AND cleared_at IS NULL", (time.time(), how, alarm_id))
        self._open_alarm = None

    def _attach_recording(self, file: str) -> None:
        """The dump is published a moment after the fault is read, so it
        attaches to the alarm that reading opened."""
        if self._db is None or self._open_alarm is None:
            return
        with contextlib.suppress(sqlite3.Error), self._lock:
            self._db.execute(
                "UPDATE alarms SET recording=? WHERE id=? AND recording IS NULL",
                (file, self._open_alarm))

    # -- reading back ------------------------------------------------------
    @staticmethod
    def _event(row: tuple) -> dict[str, Any]:
        return {"id": row[0], "ts": row[1], "kind": row[2], "source": row[3],
                "actor": row[4], "data": json.loads(row[5])}

    def events(self, after: int = 0, limit: int = 200,
               kind: str | None = None, motion: bool = False,
               newest_first: bool = False) -> list[dict[str, Any]]:
        if self._db is None:
            return []
        where, args = ["id > ?"], [after]
        if kind:
            where.append("(kind = ? OR kind LIKE ?)")
            args += [kind, kind.rstrip(".") + ".%"]
        if motion:
            where.append("(" + " OR ".join(
                "kind LIKE ?" if k.endswith(".") else "kind = ?"
                for k in MOTION_KINDS) + ")")
            args += [k + "%" if k.endswith(".") else k for k in MOTION_KINDS]
        sql = (f"SELECT id, ts, kind, source, actor, data FROM events "
               f"WHERE {' AND '.join(where)} "
               f"ORDER BY id {'DESC' if newest_first else 'ASC'} LIMIT ?")
        with self._lock:
            rows = self._db.execute(sql, (*args, limit)).fetchall()
        return [self._event(r) for r in rows]

    @staticmethod
    def _alarm(row: tuple) -> dict[str, Any]:
        raised, cleared = row[1], row[2]
        return {
            "id": row[0], "raised_at": raised, "cleared_at": cleared,
            "active": cleared is None,
            "duration_s": None if cleared is None else round(
                cleared - raised, 2),
            "main": row[3], "sub": row[4],
            "code": f"{row[3]}/{row[4]}",
            "text": row[5], "known": bool(row[6]),
            "how_seen": row[7], "how_cleared": row[8],
            "recording": row[9], "context": json.loads(row[10]),
        }

    _ALARM_COLS = ("id, raised_at, cleared_at, main, sub, text, known, "
                   "how_seen, how_cleared, recording, context")

    def alarms(self, after: int = 0, limit: int = 100,
               active: bool | None = None,
               newest_first: bool = True) -> list[dict[str, Any]]:
        if self._db is None:
            return []
        where = ["id > ?"]
        if active is True:
            where.append("cleared_at IS NULL")
        elif active is False:
            where.append("cleared_at IS NOT NULL")
        sql = (f"SELECT {self._ALARM_COLS} FROM alarms "
               f"WHERE {' AND '.join(where)} "
               f"ORDER BY id {'DESC' if newest_first else 'ASC'} LIMIT ?")
        with self._lock:
            rows = self._db.execute(sql, (after, limit)).fetchall()
        return [self._alarm(r) for r in rows]

    def alarm(self, alarm_id: int) -> dict[str, Any] | None:
        if self._db is None:
            return None
        with self._lock:
            row = self._db.execute(
                f"SELECT {self._ALARM_COLS} FROM alarms WHERE id=?",
                (alarm_id,)).fetchone()
        return self._alarm(row) if row else None

    def summary(self, since_ts: float) -> list[dict[str, Any]]:
        """Faults by code since `since_ts`, most frequent first: the Pareto
        that says which fault to fix."""
        if self._db is None:
            return []
        now = time.time()
        with self._lock:
            rows = self._db.execute(
                "SELECT main, sub, COUNT(*), MAX(raised_at), "
                "SUM(COALESCE(cleared_at, ?) - raised_at), MAX(text) "
                "FROM alarms WHERE raised_at >= ? GROUP BY main, sub "
                "ORDER BY COUNT(*) DESC, MAX(raised_at) DESC",
                (now, since_ts)).fetchall()
        return [{"code": f"{r[0]}/{r[1]}", "main": r[0], "sub": r[1],
                 "count": r[2], "last_raised_at": r[3],
                 "total_duration_s": round(r[4] or 0.0, 1), "text": r[5]}
                for r in rows]

    def health(self) -> dict[str, Any]:
        counts: dict[str, Any] = {"events": None, "alarms": None,
                                  "last_event_id": None}
        if self._db is not None:
            with contextlib.suppress(sqlite3.Error), self._lock:
                counts["events"], counts["last_event_id"] = self._db.execute(
                    "SELECT COUNT(*), MAX(id) FROM events").fetchone()
                (counts["alarms"],) = self._db.execute(
                    "SELECT COUNT(*) FROM alarms").fetchone()
        return {
            "file": str(self.path),
            "durable": self._db is not None and not self.write_errors,
            **counts,
            "max_events": self.max_events,
            "open_alarm": self._open_alarm,
            "queued": self._q.qsize(),
            "dropped": self.dropped,
            "write_errors": self.write_errors,
            "last_error": self.last_error,
        }

    def close(self) -> None:
        with contextlib.suppress(queue.Full):
            self._q.put_nowait(None)
        self._thread.join(2.0)
        with self._open_lock:
            if self._conn is not None:
                with contextlib.suppress(sqlite3.Error), self._lock:
                    self._conn.close()
            self._conn, self._opened = None, True
