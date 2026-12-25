"""The robot's global speed, as far as this gateway can vouch for it.

FWS knows no command that reads the global speed back. So what the gateway
vouches for is the value last set through it. That is knowledge only while
the gateway has kept the controller in view since: it vouches for the value
when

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

The CNDE status carries two values the vendor's SDK names as the global
speed percentage, one for automatic and one for manual mode; the answer
shows them as `reported`, as they come. On an FR20 on robot software 3.9.8,
in automatic mode with no program running, the automatic-mode value
followed `SetSpeed` within a second, as a fraction of 1: 0.5 at 50 and 1.0
at 100 (25 Dec 2026). The manual-mode value stayed 0.2 at 5, 50 and 100.

So in that one situation, and in no other, the gateway compares the
automatic-mode value with the speed it set, and does not vouch for that
speed while the two differ: it was changed somewhere else, or the controller
did not keep it. The comparison can only take the gateway's word away. A
reported value never becomes `percent`: what the value does after a
controller restart, in manual mode or while a program runs has not been
measured, and a gateway that was not running did not see who set what.

Everywhere else a person at the pendant can still change the global speed
without the gateway seeing it. `note` in the answer says so, as before.
"""
from __future__ import annotations

import contextlib
import math
import pathlib
import threading
import time
from collections.abc import Callable
from typing import Any

from . import frames, support_matrix
from .workflow import JsonFile

FILENAME = "robot_speed.json"

#: Which status connection: the reader's source and the number of its
#: connection (`link()` on a reader).
Link = tuple[str, int]

#: How far the automatic-mode value may be from the speed that was set and
#: still agree, in percent of full speed. The speed is a whole percent and
#: the value a fraction of 1 in a double, so from one percent off it is
#: another speed.
TOLERANCE_PCT = 0.5

#: `robot_mode` in automatic mode, and `program_state` with no program
#: running or paused (fws/frames.py, fws/status.py).
AUTOMATIC = 0
STOPPED = 1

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
DIFFERS = (
    "The controller's status carries {reported}% as the global speed in "
    "automatic mode, and {set}% was last set through this gateway. The "
    "gateway does not vouch for a speed that the controller's own status "
    "contradicts.")
NOTE = ("not read from the controller; the pendant can change the global "
        "speed without this gateway seeing it")
REPORTED_NOTE = (
    "As the controller's status carries them: the CNDE fields "
    "speed_scaling_auto and speed_scaling_man, which the vendor's SDK names "
    "as the global speed percentage in automatic and in manual mode. The "
    "gateway never takes either as the speed: percent is only ever a value "
    "set through it. Where the automatic-mode value was measured to follow "
    "SetSpeed (robot software 3.9.8, automatic mode, no program running), "
    "the gateway compares it with the speed it set and does not vouch for "
    "that speed while the two differ: agrees says which, and not_compared "
    "says why when it did not compare. docs/field-notes.md says what has "
    "been measured.")

# Why the automatic-mode value was not compared (`reported.not_compared`).
NOTHING_VOUCHED = ("the gateway vouches for no speed now, so there is "
                   "nothing to compare with")
NO_AUTO_VALUE = "the status carries no value for automatic mode"
NOT_FRESH = "the status is not fresh"
SOFTWARE_UNKNOWN = "the controller's robot software is not known"
NOT_MEASURED_ON = ("measured on robot software {measured} only, and this "
                   "controller runs {version}")
NOT_AUTOMATIC = ("measured in automatic mode only, and the status does not "
                 "say that the controller is in automatic mode")
NOT_STOPPED = ("measured with no program running only, and the status does "
               "not say that none is running or paused")
JUST_SET = ("the speed was set less than {settle:g} s before this status "
            "arrived")


def _percent(value: Any) -> int | None:
    """A stored percentage, or None for anything that is not one."""
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not 0 < value <= 100):
        return None
    return int(value)


def _number(value: Any) -> float | None:
    """A reported value as a number, or None for anything that is not a
    finite one."""
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value)):
        return None
    return float(value)


class GlobalSpeed:
    #: How long after a speed was set the status has to have arrived to be
    #: compared with it. On the FR20 the status carried the new value in a
    #: sample taken 0.02 s after one change and 0.35 s after another, at
    #: one sample a second.
    SETTLE_S = 2.0

    def __init__(self, data_dir: str | pathlib.Path,
                 get_telemetry: Callable[[], Any] | None = None,
                 get_firmware: Callable[[], Any] | None = None) -> None:
        self._path = pathlib.Path(data_dir) / FILENAME
        self._get_telemetry = get_telemetry
        #: The controller's robot software as the gateway already knows it
        #: (the driver's `firmware`), or None. Never a call to the
        #: controller.
        self._get_firmware = get_firmware
        self._lock = threading.Lock()
        #: What this process set: (percent, when, the status connection it
        #: was set under, when on the monotonic clock). None until it sets
        #: one.
        self._set_here: tuple[int, float, Link | None, float] | None = None

    def _link(self) -> Link | None:
        """The status connection the gateway has to the controller now.
        None without one. The reader gives both parts at once: asked for
        one after the other, they could come from two readers while
        `robot.telemetry_source: auto` changes from the 8083 frame to
        CNDE."""
        reader = self._get_telemetry() if self._get_telemetry else None
        return None if reader is None else reader.link()

    def _status(self) -> dict[str, Any] | None:
        """One snapshot of the status, for what is shown and for what is
        compared: the two are never from two frames."""
        reader = self._get_telemetry() if self._get_telemetry else None
        return None if reader is None else reader.snapshot()

    @staticmethod
    def _reported(snap: dict[str, Any] | None) -> dict[str, Any] | None:
        """What the controller's own status carries as the global speed,
        as it comes. None where the status has no such values: the 8083
        frame, or a controller that refused both fields."""
        if snap is None:
            return None
        status = snap.get("status") or {}
        auto = status.get("speed_scale_auto")
        manual = status.get("speed_scale_manual")
        if auto is None and manual is None:
            return None
        return {"speed_scale_auto": auto, "speed_scale_manual": manual,
                "fresh": bool(snap.get("fresh")), "age_s": snap.get("age_s"),
                "confirmed": False, "agrees": None, "not_compared": None,
                "note": REPORTED_NOTE}

    def _not_compared(self, snap: dict[str, Any],
                      set_mono: float) -> str | None:
        """Why this status is not compared with the speed that was set, or
        None when it is: the automatic-mode value, fresh, in the one
        situation it was measured in, and arrived after the set had time to
        show."""
        status = snap.get("status") or {}
        if _number(status.get("speed_scale_auto")) is None:
            return NO_AUTO_VALUE
        if not snap.get("fresh"):
            return NOT_FRESH
        version = self._get_firmware() if self._get_firmware else None
        if version is None:
            return SOFTWARE_UNKNOWN
        if support_matrix.global_speed_in_status(version) is not True:
            return NOT_MEASURED_ON.format(
                measured=", ".join(
                    support_matrix.GLOBAL_SPEED_IN_STATUS_MEASURED_ON),
                version=version)
        mode = status.get("robot_mode")
        trust = snap.get("trust") or {}
        if not (type(mode) is int and mode == AUTOMATIC
                and trust.get(frames.trust_key("robot_mode"))
                in frames.TRUSTED):
            return NOT_AUTOMATIC
        program = snap.get("program_state")
        if not (type(program) is int and program == STOPPED):
            return NOT_STOPPED
        age = _number(snap.get("age_s"))
        if age is None or time.monotonic() - set_mono - age < self.SETTLE_S:
            return JUST_SET.format(settle=self.SETTLE_S)
        return None

    def remember(self, percent: int) -> None:
        """The controller has just accepted this value. It is kept on disk
        too, to be shown after a restart of the gateway; a failure to write
        is not a failure of the command that was sent."""
        now = time.time()
        link = self._link()
        with self._lock:
            self._set_here = (int(percent), now, link, time.monotonic())
        f = JsonFile(self._path, {})
        f.data.update({"percent": int(percent), "set_at": now})
        with contextlib.suppress(OSError):
            f.save()

    def read(self) -> dict[str, Any]:
        """What `GET /robot/speed` answers. `percent` is a number only
        when the gateway vouches for it; what was last set is in `last_set`
        either way, and what the controller's status carries is in
        `reported`. That is never taken as the speed. Where it was measured
        to follow the speed that is set, a value that differs takes the
        gateway's word away."""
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
        snap = self._status()
        reported = self._reported(snap)
        if reported is not None and snap is not None:
            if why is not None or here is None or pct is None:
                reported["not_compared"] = NOTHING_VOUCHED
            else:
                reported["not_compared"] = self._not_compared(snap, here[3])
            if reported["not_compared"] is None:
                said = _number(reported["speed_scale_auto"]) or 0.0
                reported["agrees"] = abs(said * 100 - pct) < TOLERANCE_PCT
                if not reported["agrees"]:
                    why = DIFFERS.format(
                        reported=f"{round(said * 100, 1):g}", set=pct)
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
            "reported": reported,
        }
