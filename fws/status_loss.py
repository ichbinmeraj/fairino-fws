"""What a status reader notes when the connection that carried its feed ends.

Live status comes over one connection to the controller: the 8083 frame
(fws/telemetry.py) or CNDE (fws/cnde.py). When that connection ends, status
stands still until a new one carries frames. Neither reader said so. On an
FR20 the stream stood still for 3.09 s right after a program start, twice
in 15 starts (robot software 3.9.8, 28 Dec 2026), and the log had no line
of it: the only trace was that the speed read as not known afterwards.

A loss is the end of a connection that carried at least one frame, when
nobody asked for that end. It is written to the log with its reason, and
again when frames come, with how long the stream stood still. A connection
that was made and carried no frame has lost nothing: it begins no gap and
ends none, so a port that takes a connection and sends nothing (8083 while
another client is on it) fills no log.

Both lines are warnings. The gateway's server sets up its own loggers only,
so of this package's lines the ones below a warning are not shown, and the
second line holds the number a person looks for.

Used from the reader's own thread only, so it takes no lock. The reader
puts what `ended` and `frame` return into its snapshot as `last_loss`.
"""
from __future__ import annotations

import logging
import time
from typing import Any


class FeedLoss:
    """The losses of one reader: `label` is how the log names its
    connections, "CNDE" or "8083", and `log` is the reader's logger."""

    def __init__(self, label: str, log: logging.Logger) -> None:
        self.label = label
        self._log = log
        self._number = 0
        #: When the connection there is now was made; None without one.
        self._up_at: float | None = None
        #: Frames on the connection there is now.
        self._frames = 0
        #: When the last frame came, on whichever connection.
        self._frame_at: float | None = None
        #: The last loss while no frame has come since; else None.
        self._open: dict[str, Any] | None = None

    def up(self, number: int) -> None:
        """A connection was made. `number` is the reader's count of them."""
        self._number, self._up_at, self._frames = number, time.monotonic(), 0

    def frame(self) -> dict[str, Any] | None:
        """A frame came. Returns the last loss with how long the stream
        stood still when this is the first frame since it, else None."""
        now = time.monotonic()
        self._frames += 1
        loss, self._open = self._open, None
        last, self._frame_at = self._frame_at, now
        if loss is None or last is None:
            return None
        still = now - last
        self._log.warning(
            "%s status connection %d carries frames again: the stream "
            "stood still for %.2f s", self.label, self._number, still)
        return {**loss, "stood_still_s": round(still, 3)}

    def ended(self, reason: str) -> dict[str, Any] | None:
        """The connection there is now has ended and nobody asked for that.
        Returns the loss, or None when the connection had carried no frame
        (or there was none): the loss before it, if any, stays open."""
        up_at, self._up_at = self._up_at, None
        frames, self._frames = self._frames, 0
        if up_at is None or not frames:
            return None
        lasted = time.monotonic() - up_at
        self._open = {
            "number": self._number, "at": time.time(), "reason": reason,
            "lasted_s": round(lasted, 1), "frames": frames,
            "stood_still_s": None}
        self._log.warning(
            "%s status connection %d ended after %.1f s and %d frames: %s",
            self.label, self._number, lasted, frames, reason)
        return dict(self._open)
