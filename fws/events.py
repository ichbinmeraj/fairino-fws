"""Audit log of commands and state changes (not reads).

Never records secrets: API keys are identified by their audit label, control
tokens are truncated. Bounded in memory with an optional file sink.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import pathlib
import threading
import time
from collections import deque
from typing import Any

from .finite import dumps as json_dumps

MAX_IN_MEMORY = 2000

#: How much of a value's text is kept when the value is no JSON at all.
TEXT_MAX = 500


def _plain(value: Any) -> Any:
    """`value` as the plain data a line of JSON holds.

    A record is read by the file sink, the listing, the event bus and the
    durable history, and each writes JSON in its own way. A value one of
    them cannot write would fail there, in the middle of the command the
    record describes. So a detail is made plain once, here: what JSON
    carries stays as it is (a tuple as a list, NaN and the infinities as
    null), and what it does not carry (a set, a path, an exception) becomes
    its text. A value that is no JSON even then, with a key that is no text
    or holding itself, becomes the start of its `repr`.
    """
    try:
        return json.loads(json_dumps(value, default=str))
    except Exception:
        try:
            return repr(value)[:TEXT_MAX]
        except Exception:
            return f"<{type(value).__name__}, which has no text>"

#: The audit label of the API key that made the current request, set by the
#: gateway's auth middleware. A record that names no actor of its own takes
#: this, so a program run or a stop says whose key sent it. A label, never
#: the key.
request_actor: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "fws_request_actor", default=None)


class AuditLog:
    def __init__(self, path: pathlib.Path | None = None,
                 maxlen: int = MAX_IN_MEMORY):
        self.path = path
        self._events: deque[dict] = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._seq = 0
        # Sink failures are counted, not raised, so health can say the
        # durable trail stopped being written.
        self.sink_errors = 0
        self.sink_last_error: str | None = None
        # Set by the app to the event bus's publish, so every audited command
        # is also pushed. A plain attribute rather than a constructor
        # argument: the log is built before the bus and must work without it.
        self.on_record = None

    def record(self, action: str, *, actor: str | None = None,
               **detail: Any) -> dict:
        # A caller that knows a lease holder passes it. Otherwise the key's
        # label from the request stands in; "anonymous" is left for a call
        # that came with no key at all.
        if actor is None or actor == "anonymous":
            actor = request_actor.get() or "anonymous"
        # Made plain before the lock is taken: a large detail takes a moment.
        plain = {k: _plain(v) for k, v in detail.items() if k != "token"}
        with self._lock:
            self._seq += 1
            event = {
                "seq": self._seq,
                "ts": time.time(),
                "action": action,
                "actor": actor,
                **plain,
            }
            self._events.append(event)
        if self.path is not None:
            try:
                # The line is whole before the file is opened.
                line = json_dumps(event)
                with self.path.open("a") as fh:
                    fh.write(line + "\n")
            except Exception as e:
                # A failing sink must never break a robot command, whatever
                # it fails with; the event is still in memory, and the
                # failure is counted.
                self.sink_errors += 1
                self.sink_last_error = str(e)[:200]
        if self.on_record is not None:
            # A notification must never break the command it describes.
            # "kind" is the bus event's own name (audit.<action>), so a
            # detail called kind -- file.upload's "lua", backup.download's
            # archive kind -- travels as item_kind. Passed as a keyword it
            # used to collide with publish()'s first argument, the TypeError
            # was swallowed here, and those events never reached /ws/events
            # or the durable history.
            fields = {k: v for k, v in event.items() if k not in ("ts", "seq")}
            if "kind" in fields:
                fields["item_kind"] = fields.pop("kind")
            with contextlib.suppress(Exception):
                self.on_record(f"audit.{action}", **fields)
        return event

    def health(self) -> dict[str, Any]:
        """What the durable trail is doing, for GET /system/health."""
        return {
            "in_memory": len(self._events),
            "capacity": self._events.maxlen,
            "file": str(self.path) if self.path else None,
            # False means a restart loses the trail. Stated rather than
            # implied: "file": null is easy to read past.
            "durable": self.path is not None and self.sink_errors == 0,
            "sink_errors": self.sink_errors,
            "sink_last_error": self.sink_last_error,
        }

    def recent(self, limit: int = 100, action: str | None = None) -> list[dict]:
        with self._lock:
            items = list(self._events)
        if action:
            items = [e for e in items if e["action"].startswith(action)]
        return items[-limit:][::-1]

    def __len__(self) -> int:
        with self._lock:
            return len(self._events)
