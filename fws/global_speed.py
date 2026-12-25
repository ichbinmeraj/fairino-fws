"""The robot's global speed, as far as this gateway can vouch for it.

FWS knows no command that reads the global speed back. The CNDE status
carries two values the vendor's SDK names as the global speed percentage,
one for automatic and one for manual mode; the answer shows them as
`reported`, as they come, and they are not confirmed as the speed `SetSpeed`
sets (docs/field-notes.md). So what the gateway vouches for is the value
last set through it. That is knowledge only while the gateway has kept the
controller in view since: it vouches for the value when

- this gateway process set it, and
- the status connection the gateway had to the controller then is the one it
  has now.

A controller that restarts cannot keep a connection, so a reader on its
first connection since the value was set is the sign that the controller may
have restarted. Late frames on a connection that holds are not. A gateway
that was itself restarted has no view of the time it was not running, and a
power cut takes the gateway's computer and the controller together. The
gateway's clock is not used for any of this: a computer that comes back
from a power cut can be behind the time it wrote down before.

Whether a controller keeps its global speed over a restart is not known
here. Until 0.1.0a22 the stored value counted as known for good: after an
FR20 cell's computer and its controller had both restarted, the gateway
answered "100, known" from a value it had stored the day before (24 Dec
2026).

What the gateway never sees is the pendant: a person there can change the
global speed at any time. `note` in the answer says so, as before.
"""
from __future__ import annotations

import contextlib
import math
import pathlib
import threading
import time
from collections.abc import Callable
from typing import Any

from .workflow import JsonFile

FILENAME = "robot_speed.json"

#: Which status connection: the reader's source and the number of its
#: connection (`link()` on a reader).
Link = tuple[str, int]

NEVER_SET = "The global speed has not been set through this gateway."
BEFORE_A_RESTART = (
    "It was last set through this gateway before the gateway was "
    "restarted. A gateway that was not running cannot say whether the "
    "controller restarted meanwhile.")
NO_LINK_THEN = (
    "The gateway had no status connection to the controller when the "
    "speed was set, so it has nothing to tell by whether the controller "
    "has restarted since.")
LINK_ENDED = (
    "The status connection the gateway had to the controller when the "
    "speed was set has ended since, as it does when the controller "
    "restarts.")
NOTE = ("not read from the controller; the pendant can change the global "
        "speed without this gateway seeing it")
REPORTED_NOTE = (
    "As the controller's status carries them: the CNDE fields "
    "speed_scaling_auto and speed_scaling_man, which the vendor's SDK names "
    "as the global speed percentage in automatic and in manual mode. Not "
    "confirmed as the speed SetSpeed sets, and nothing in the gateway goes "
    "by them. docs/field-notes.md says what has been measured.")


def _percent(value: Any) -> int | None:
    """A stored percentage, or None for anything that is not one."""
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not 0 < value <= 100):
        return None
    return int(value)


class GlobalSpeed:
    def __init__(self, data_dir: str | pathlib.Path,
                 get_telemetry: Callable[[], Any] | None = None) -> None:
        self._path = pathlib.Path(data_dir) / FILENAME
        self._get_telemetry = get_telemetry
        self._lock = threading.Lock()
        #: What this process set: (percent, when, the status connection it
        #: was set under). None until it sets one.
        self._set_here: tuple[int, float, Link | None] | None = None

    def _link(self) -> Link | None:
        """The status connection the gateway has to the controller now.
        None without one. The reader gives both parts at once: asked for
        one after the other, they could come from two readers while
        `robot.telemetry_source: auto` changes from the 8083 frame to
        CNDE."""
        reader = self._get_telemetry() if self._get_telemetry else None
        return None if reader is None else reader.link()

    def _reported(self) -> dict[str, Any] | None:
        """What the controller's own status carries as the global speed,
        as it comes. None where the status has no such values: the 8083
        frame, or a controller that refused both fields."""
        reader = self._get_telemetry() if self._get_telemetry else None
        if reader is None:
            return None
        snap = reader.snapshot()
        status = snap.get("status") or {}
        auto = status.get("speed_scale_auto")
        manual = status.get("speed_scale_manual")
        if auto is None and manual is None:
            return None
        return {"speed_scale_auto": auto, "speed_scale_manual": manual,
                "fresh": bool(snap.get("fresh")), "age_s": snap.get("age_s"),
                "confirmed": False, "note": REPORTED_NOTE}

    def remember(self, percent: int) -> None:
        """The controller has just accepted this value. It is kept on disk
        too, to be shown after a restart of the gateway; a failure to write
        is not a failure of the command that was sent."""
        now = time.time()
        link = self._link()
        with self._lock:
            self._set_here = (int(percent), now, link)
        f = JsonFile(self._path, {})
        f.data.update({"percent": int(percent), "set_at": now})
        with contextlib.suppress(OSError):
            f.save()

    def read(self) -> dict[str, Any]:
        """What `GET /robot/speed` answers. `percent` is a number only
        when the gateway vouches for it; what was last set is in `last_set`
        either way, and what the controller's status carries is in
        `reported`, which nothing here goes by."""
        with self._lock:
            here = self._set_here
        if here is not None:
            pct: int | None = here[0]
            at: Any = here[1]
        else:
            stored = JsonFile(self._path, {}).data
            pct, at = _percent(stored.get("percent")), stored.get("set_at")
            if (isinstance(at, bool) or not isinstance(at, (int, float))
                    or not math.isfinite(at)):
                at = None
        now = time.time()
        age = None if at is None else round(now - at, 1)
        why = None
        if pct is None:
            why = NEVER_SET
        elif here is None:
            why = BEFORE_A_RESTART
        elif here[2] is None:
            why = NO_LINK_THEN
        elif here[2] != self._link():
            why = LINK_ENDED
        known = why is None
        return {
            "percent": pct if known else None,
            "set_at": at if known else None,
            "age_s": age if known else None,
            "known": known,
            "why": why,
            "last_set": (None if pct is None else
                         {"percent": pct, "set_at": at, "age_s": age}),
            "source": "last value set through this gateway",
            "note": NOTE,
            "reported": self._reported(),
        }
