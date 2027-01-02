"""The watchdog's stop, tried again when it did not go through.

The lease watchdog stops what a client was driving when that client goes
away (fws/control.py, app._on_lease_lapse). The stop routine runs its steps
once (fws/stopping.py), and a step can fail: the controller refuses a call,
answers it with an HTTP error or not in time, a tool on its own network is
not reached. A client that asks for a stop reads the answer and can ask
again. After the watchdog's stop nobody does, because the client it was for
is gone. Up to 0.1.1 that was the end of it: what the client had left
running ran on, and the only trace was `ok: false` in one audit entry.

`StopAgain` runs the routine again for such a stop, after each of the waits
it was given (counted from the end of the try before), until one of these:

  went_through   a try did all of its work.
  held_again     a client answers for the cell again: it holds motion or
                 program control, or was given it since. A try would go
                 into that client's work, and that client is there to stop
                 what it finds running.
  gave_up        the waits are used up.
  shutdown       the gateway goes away, which it does after one last try.
  not_tried      there are no waits: the setting is empty, or a write needs
                 no lease on this gateway.

What a try sends is for the routine to say, which is told what the try
before it said: the gateway sends again what that one left, and not what
went through (app._watchdog_stop). A step whose call failed may have been
carried out all the same, and leaves the cell as it would after arriving
once. One that went through is another matter: half a minute is long
enough for a person to start something at the pendant, and the gateway
does not see that.

A stop is not a command that starts or moves something. Nothing here, or
anywhere in the gateway, sends one of those a second time.

None of this is a safety function. A controller that does not take a stop
six times in a row is stopped with the pendant or the E-stop.

Nothing in here knows the gateway. What runs the routine, who answers for
the cell and where the record goes are handed in, so that all of it can be
tried with none of them there.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

#: Seconds before each further try, from the end of the try before. Half a
#: minute in all, the time of a lease by default: the first tries come soon,
#: for a controller that was busy for a moment, and the last ones late, for
#: one that was away for longer.
DEFAULT_AFTER_S: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 15.0)

#: How long the shutdown waits for a try that is under way.
LAST_TRY_WAIT_S = 30.0

MEANS = (
    "a stop that the lease watchdog ran for a client that went away, and "
    "that did not do all of its work, is run again after each of after_s "
    "seconds: until it goes through, until a client holds motion or "
    "program control again or was given it since, or until the waits are "
    "used up. owed lists the stops that are being tried again now. "
    "not_through counts the ones the gateway gave up on since it started: "
    "what that client left running may still run, with nobody in control. "
    "None of this is a safety function.")


def went_through(report: dict[str, Any]) -> bool:
    """Whether a run of the stop routine did all of its work, by its own
    report: every step was taken, and no status frame from after it shows
    a safe output away from its safe value.

    An output that could not be read back (None) is neither safe nor
    unsafe, and is no reason for another run. A report that does not say
    that the steps were taken is not a yes.
    """
    return (report.get("ok") is True
            and report.get("outputs_confirmed") is not False)


def could_not_say(error: Exception) -> dict[str, Any]:
    """The report of a run that raised: it did not go through, and nothing
    is known of its steps."""
    return {"ok": False, "results": {},
            "failed": [f"error: {type(error).__name__}: {error}"]}


@dataclass(eq=False)
class _Owed:
    """A stop of the watchdog that did not go through."""

    lease: Any
    at: float                       # when the watchdog's first run began
    report: dict[str, Any]          # what the latest run said
    after_s: tuple[float, ...]      # the waits, as they stood at that run
    attempts: int = 1               # runs so far, the watchdog's included
    ended: bool = False
    # Held for a try, from the look at who answers for the cell to the
    # record of what the try did: one try at a time for a stop, and the
    # shutdown's last try waits for one that is under way.
    turn: threading.Lock = field(default_factory=threading.Lock)


class StopAgain:
    """Further tries for the stops of the watchdog that did not go through.

    run(lease, before) one run of the stop routine for what `lease` held,
                       and its report: results, ok, failed, link,
                       outputs_confirmed, outputs. `before` is the report
                       of the run before it, the watchdog's own at first,
                       as owe() was given it or as run() returned it.
    holder(lease, at)  the client that answers for the cell since the
                       watchdog's run at `at` for `lease`, or None.
    record(action, **fields)
                       where "watchdog.stop.again" and
                       "watchdog.stop.ended" go.
    after_s            the waits. Empty: nothing is tried again.
    wait(seconds)      waits that long, or until the gateway goes away.

    Between begin() and last_try() the gateway runs. A stop that is owed
    outside of that is not tried: there is nobody to try it for long.
    """

    def __init__(self, run: Callable[[Any, dict[str, Any]], dict[str, Any]],
                 holder: Callable[[Any, float], str | None],
                 record: Callable[..., Any],
                 after_s: tuple[float, ...] = DEFAULT_AFTER_S,
                 wait: Callable[[float], Any] | None = None) -> None:
        self._run = run
        self._holder = holder
        self._record = record
        self.after_s = tuple(after_s)
        # Set while the gateway does not run: before begin(), and from
        # last_try() on.
        self._closing = threading.Event()
        self._closing.set()
        self._wait = wait if wait is not None else self._closing.wait
        self._lock = threading.Lock()
        self._owed: list[_Owed] = []
        self._tries = 0
        self._went_through_later = 0
        self._handed_over = 0
        self._not_through = 0
        self._last_not_through: dict[str, Any] | None = None
        self._errors = 0
        self._last_error: str | None = None

    # ------------------------------------------------------------ lifecycle
    def begin(self) -> None:
        """A run of the gateway begins, with nothing owed and nothing
        counted: what an earlier run in this process left is not this
        run's."""
        with self._lock:
            for item in self._owed:
                item.ended = True
            self._owed.clear()
            self._tries = 0
            self._went_through_later = 0
            self._handed_over = 0
            self._not_through = 0
            self._last_not_through = None
            self._errors = 0
            self._last_error = None
            self._closing.clear()

    def last_try(self, wait_s: float = LAST_TRY_WAIT_S) -> None:
        """The gateway is going away: each stop that is owed is tried once
        more, now, and that is the end of it. With the gateway the tries go
        too, so this is the last one there can be.

        A try that is under way is that last try, and is waited for: up to
        `wait_s`, so that a controller that never answers does not hold the
        shutdown for good. Never raises.
        """
        self._closing.set()
        with self._lock:
            items = list(self._owed)
        for item in items:
            try:
                if not item.turn.acquire(timeout=wait_s):
                    self._end(item, "shutdown")
                    continue
                try:
                    if not item.ended:
                        self._a_try(item, last=True)
                finally:
                    item.turn.release()
            except Exception as e:      # the shutdown goes on whatever it was
                self._error(e)
                self._end(item, "shutdown")

    # ---------------------------------------------------------------- input
    def first_wait(self) -> float | None:
        """Seconds until the first further try of a stop that is owed from
        now, or None when there will be none. For the record of the
        watchdog's own run, which is written before owe() is told."""
        if self._closing.is_set() or not self.after_s:
            return None
        return float(self.after_s[0])

    def owe(self, lease: Any, report: dict[str, Any], at: float) -> None:
        """The watchdog ran its stop for `lease` at `at`, and `report` is
        what the run said. Nothing follows from one that went through."""
        if went_through(report):
            return
        item = _Owed(lease=lease, at=at, report=dict(report),
                     after_s=tuple(float(s) for s in self.after_s))
        with self._lock:
            closing = self._closing.is_set()
            tried = bool(item.after_s) and not closing
            if tried:
                self._owed.append(item)
        if not tried:
            self._end(item, "shutdown" if closing else "not_tried")
            return
        threading.Thread(target=self._keep_trying, args=(item,), daemon=True,
                         name="fws-watchdog-stop-again").start()

    # ---------------------------------------------------------------- tries
    def _keep_trying(self, item: _Owed) -> None:
        """The thread of one stop that is owed: it ends with that stop."""
        try:
            final = len(item.after_s) - 1
            for n, seconds in enumerate(item.after_s):
                self._wait(seconds)
                with item.turn:
                    if item.ended or self._closing.is_set():
                        return          # last_try() has it from here
                    if self._a_try(item, last=(n == final)):
                        return
        except Exception as e:          # said where its state is read
            self._error(e)
            self._end(item, "gave_up")

    def _a_try(self, item: _Owed, *, last: bool) -> bool:
        """One more run of the routine for `item`, unless a client answers
        for the cell again. The caller has the item's turn. True when this
        was the end of it."""
        who = self._who_answers(item)
        if who is not None:
            self._end(item, "held_again", holder=who)
            return True
        began = time.time()
        report = self._run_it(item.lease, item.report)
        with self._lock:
            if item.ended:              # the shutdown did not wait for it
                return True
            item.attempts += 1
            item.report = report
            self._tries += 1
            attempt = item.attempts
        through = went_through(report)
        closing = self._closing.is_set()
        over = through or closing or last
        self._say("watchdog.stop.again", attempt=attempt,
                  after_s=round(max(0.0, began - item.at), 1),
                  **self._of(item),
                  results=report.get("results"),
                  link=report.get("link"),
                  outputs=report.get("outputs"),
                  again_in_s=None if over else item.after_s[attempt - 1])
        if over:
            self._end(item, "went_through" if through
                      else "shutdown" if closing else "gave_up")
        return over

    def _run_it(self, lease: Any, before: dict[str, Any]) -> dict[str, Any]:
        try:
            report = self._run(lease, before)
            if not isinstance(report, dict):
                raise TypeError(f"the run reported {type(report).__name__}")
            return report
        except Exception as e:          # a run that raised did not go through
            self._error(e)
            return could_not_say(e)

    def _who_answers(self, item: _Owed) -> str | None:
        try:
            return self._holder(item.lease, item.at)
        except Exception as e:
            # Not knowing who is there is no reason to leave a program
            # running: a stop too many is the safe way to be wrong.
            self._error(e)
            return None

    # --------------------------------------------------------------- record
    def _of(self, item: _Owed) -> dict[str, Any]:
        """What every record says of a stop: whose it is, and what its
        latest run left undone."""
        report = item.report
        return {"actor": item.lease.client_id,
                "domains": sorted(item.lease.domains),
                "ok": report.get("ok"),
                "failed": list(report.get("failed") or []),
                "outputs_confirmed": report.get("outputs_confirmed")}

    def _end(self, item: _Owed, why: str, **more: Any) -> bool:
        """`item` is over, for the reason `why`. Once: False when it was
        over already."""
        now = time.time()
        with self._lock:
            if item.ended:
                return False
            item.ended = True
            self._owed = [owed for owed in self._owed if owed is not item]
            said = self._of(item)
            if why == "went_through":
                self._went_through_later += 1
            elif why == "held_again":
                self._handed_over += 1
            else:
                self._not_through += 1
                self._last_not_through = {
                    "client_id": said["actor"], "domains": said["domains"],
                    "why": why, "attempts": item.attempts,
                    "failed": said["failed"],
                    "outputs_confirmed": said["outputs_confirmed"],
                    "at": now}
            attempts = item.attempts
        self._say("watchdog.stop.ended", why=why, attempts=attempts,
                  after_s=round(max(0.0, now - item.at), 1), **said, **more)
        return True

    def _say(self, action: str, **fields: Any) -> None:
        try:
            self._record(action, **fields)
        except Exception as e:          # a record that fails ends no try
            self._error(e)

    def _error(self, e: Exception) -> None:
        with self._lock:
            self._errors += 1
            self._last_error = f"{type(e).__name__}: {e}"

    # ---------------------------------------------------------------- state
    def state(self) -> dict[str, Any]:
        """For /system/health: what is being tried again now, and what
        became of the stops that were, since the gateway started."""
        now = time.time()
        with self._lock:
            owed = [{"client_id": item.lease.client_id,
                     "domains": sorted(item.lease.domains),
                     "attempts": item.attempts,
                     "failed": list(item.report.get("failed") or []),
                     "outputs_confirmed":
                         item.report.get("outputs_confirmed"),
                     "since_s": round(max(0.0, now - item.at), 1)}
                    for item in self._owed]
            return {
                "after_s": [float(s) for s in self.after_s],
                "owed": owed,
                "tries": self._tries,
                "went_through_later": self._went_through_later,
                "handed_over": self._handed_over,
                "not_through": self._not_through,
                "last_not_through": (dict(self._last_not_through)
                                     if self._last_not_through else None),
                "errors": self._errors,
                "last_error": self._last_error,
                "means": MEANS,
            }
