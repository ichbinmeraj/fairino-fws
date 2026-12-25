"""Hand-guide mode: a person takes the arm by hand and moves it.

A collaborative arm can be made compliant, so that it holds itself against
gravity and follows a hand. Fairino calls this drag teaching
(`DragTeachSwitch`, `IsInDragTeach`). It is how positions get taught, and it
is the one mode in which the arm moves with no command from anybody's
software.

WHAT THIS IS NOT. Hand-guide mode is not a safety function, and neither is
leaving it. The force and speed limits that make it tolerable to stand next
to the arm live in the controller's safety configuration, which this gateway
does not read or change. A person guiding the arm needs the E-stop in reach
like anybody else working inside the cell.

WHAT THE GATEWAY ADDS around the two controller calls:

    entering   only with the motion lease, in MANUAL mode, with no program
               running and no fault, from a fresh status frame, and after a
               confirmation that shows the payload the controller will use
               to hold the arm up. A wrong payload is the classic way a
               compliant arm drifts or drops.
    a session  the gateway remembers that it switched the mode on, for whom,
               and when, so that the page can show it and so that somebody
               other than the person at the arm cannot be left guessing.
    leaving    is never held up by a lease or a confirmation. It also happens
               by itself: on any stop, when the holder's control lapses or is
               released, when the status stream goes stale, and on shutdown.
               Leaving makes the arm hold its position, which is the cautious
               direction, so it is sent on the stop path.
    points     the pose under the hand is saved as a named pose from one
               status frame, and can be appended to a waypoint sequence.

VENDOR DETAILS NOT YET CONFIRMED ON OUR ARMS (FR5 3.8.5.1, FR20 v3.8.1.1):
`DragTeachSwitch` and `IsInDragTeach` are in every published SDK release with
one and zero arguments, but neither has been sent to these controllers by
this gateway. The vendor examples switch to manual mode first; whether the
controller refuses the call in automatic mode is not measured. The first
entry on each arm is a supervised test.
"""
from __future__ import annotations

import contextlib
import threading
import time
from typing import Any

from . import firmware as fw
from . import frames
from .driver import RobotError, last_read, target_payload
from .telemetry import FRESH_S

ENTER = "DragTeachSwitch"
QUERY = "IsInDragTeach"

#: A status stream this old ends the session: nobody can see what the arm
#: is doing any more. Longer than FRESH_S so one late frame does not end it.
STALE_EXIT_S = 2.0
#: Seconds between readings of the controller's own answer while guiding.
QUERY_EVERY_S = 1.0
#: Consecutive "not in hand-guide" answers before the session is closed.
QUERY_MISSES = 2

PROGRAM_STATE = {1: "stopped", 2: "running", 3: "paused"}


def drag_state(driver) -> bool | None:
    """The controller's own answer. None means it did not say."""
    try:
        rtn = driver._call("IsInDragTeach")
    except RobotError:
        return None
    if isinstance(rtn, list) and len(rtn) > 1 and rtn[0] == 0:
        return bool(rtn[-1])
    return None


def payload(driver) -> dict[str, Any]:
    """The payload the controller holds for the arm. While a program runs
    or is paused it is not asked for, and this is its last answer with
    `not_read`, `read_at` and `age_s` beside it (driver.target_payload)."""
    return target_payload(driver)


def payload_warnings(load: dict[str, Any]) -> list[str]:
    mass = load.get("mass_kg")
    not_read = load.get("not_read")
    if mass is None:
        if not_read:
            return [f"the payload on the controller is {not_read}, and "
                    "there is no earlier answer. The arm holds itself up "
                    "with that number; check it on the Setup page before "
                    "going compliant"]
        return ["the payload on the controller could not be read. The arm "
                "holds itself up with that number; check it on the Setup "
                "page before going compliant"]
    if mass <= 0:
        return ["the payload on the controller "
                + ("was 0 kg when it was last read" + last_read(load)
                   if not_read else "is 0 kg")
                + ". That is right only "
                "for a bare flange. With a tool or a part mounted the arm "
                "will sag or drop when it goes compliant; set the payload "
                "on the Setup page first"]
    return []


def program_state(driver) -> int | None:
    try:
        rtn = driver._call("GetProgramState")
    except RobotError:
        return None
    return rtn[1] if isinstance(rtn, list) and len(rtn) > 1 else None


def mode(driver, snap: dict[str, Any],
         age: float | None) -> tuple[str | None, str]:
    """auto / manual / None, and where the answer came from."""
    status = snap.get("status") or {}
    trust = snap.get("trust") or {}
    value = status.get("robot_mode")
    if (age is not None and age <= FRESH_S and value in (0, 1)
            and trust.get(frames.trust_key("robot_mode")) in frames.TRUSTED):
        return ("auto" if value == 0 else "manual"), "status frame"
    last = driver.last_set_mode
    if last:
        return last, "last mode set through this gateway"
    return None, "unknown"


def firmware_view(driver) -> dict[str, Any]:
    """What the firmware table says about the two calls on this controller."""
    version = getattr(driver, "firmware", None)
    out: dict[str, Any] = {
        "software": getattr(driver, "software", None), "calls": {},
        "supported": True, "note": None}
    for method in (ENTER, QUERY):
        e = fw.expect(method, version)
        out["calls"][method] = e.as_dict()
        if e.basis in (fw.NOT_YET, fw.DROPPED):
            out["supported"] = False
            out["note"] = (
                f"{method} is not in the SDK for robot software "
                f"{out['software']} (first sent in {e.since})")
    if out["supported"] and version is None:
        out["note"] = ("the robot software version has not been read, so "
                       "the calls are sent in the form every release uses")
    return out


class HandGuide:
    """The gateway's record of a hand-guide session, and the way out of it.

    One per application. Dependencies are getters because create_app()
    rebinds the driver, the status reader and the control lock.
    """

    def __init__(self, get_driver, get_telemetry, get_control, audit,
                 publish=None) -> None:
        self._driver = get_driver
        self._telemetry = get_telemetry
        self._control = get_control
        self._audit = audit
        self._publish = publish or (lambda kind, **kw: None)
        self._lock = threading.Lock()
        self._session: dict[str, Any] | None = None
        self._last_exit: dict[str, Any] | None = None
        self._last_query = 0.0
        self._misses = 0

    # ----------------------------------------------------------------- read
    @property
    def active(self) -> bool:
        return self._session is not None

    def session(self) -> dict[str, Any] | None:
        with self._lock:
            if self._session is None:
                return None
            s = {k: v for k, v in self._session.items() if k != "token"}
        s["for_s"] = round(time.time() - s["since"], 1)
        return s

    def last_exit(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._last_exit) if self._last_exit else None

    def holds(self, token: str | None) -> bool:
        """Whether this caller is the one the session was opened for."""
        with self._lock:
            s = self._session
            return bool(s) and (s["token"] is None or s["token"] == token)

    # ---------------------------------------------------------------- write
    def begin(self, *, token: str | None, by: str | None,
              load: dict[str, Any], mode_source: str,
              adopted: bool = False) -> dict[str, Any]:
        with self._lock:
            self._session = {
                "since": time.time(), "by": by, "token": token,
                "payload": load, "mode_source": mode_source,
                "adopted": adopted, "points": [],
                "controller_says": None}
            self._misses = 0
            self._last_query = time.time()
        self._publish("handguide", active=True, by=by)
        return self.session() or {}

    def note_point(self, name: str) -> None:
        with self._lock:
            if self._session is not None:
                self._session["points"].append(name)

    def leave(self, reason: str, *, actor: str | None = None,
              send: bool = True, driver=None) -> dict[str, Any]:
        """Put the arm back under position control and close the session.

        Never raises. `send=False` only closes the record, for when the
        controller has already left the mode by itself.
        """
        with self._lock:
            had = self._session
            self._session = None
        result: Any = "not sent"
        ok = True
        if send:
            d = driver if driver is not None else self._driver()
            try:
                rtn = d.stop_call("DragTeachSwitch", 0)
                code = rtn[0] if isinstance(rtn, list) else rtn
                result = "ok" if code == 0 else f"error {code}"
                ok = code == 0
            except (RobotError, OSError) as e:
                result, ok = f"error: {e}", False
        out = {"at": time.time(), "reason": reason, "result": result,
               "ok": ok, "had_session": had is not None,
               "points": list(had["points"]) if had else []}
        with self._lock:
            self._last_exit = out
        if had is not None or send:
            with contextlib.suppress(Exception):
                self._audit("handguide.exit", actor=actor, reason=reason,
                            result=result, ok=ok,
                            had_session=had is not None,
                            points=out["points"])
            self._publish("handguide", active=False, reason=reason, ok=ok)
        return out

    def leave_if_active(self, reason: str, *, driver=None) -> dict | None:
        """For the stop routine, the lease watchdog and shutdown."""
        if not self.active:
            return None
        return self.leave(reason, driver=driver)

    # -------------------------------------------------------------- monitor
    def tick(self) -> str | None:
        """One look at a running session. Returns the reason it was ended,
        or None. Cheap when nobody is guiding."""
        with self._lock:
            s = self._session
            token = s["token"] if s else None
        if s is None:
            return None

        if token is not None:
            lease = self._control().held_by("motion")
            if lease is None or lease.token != token:
                reason = ("control of the arm was released or lost while "
                          "hand-guiding")
                self.leave(reason)
                return reason

        snap = self._telemetry().snapshot()
        ts = snap.get("ts")
        age = None if not ts else time.time() - ts
        if not snap.get("connected") or age is None or age > STALE_EXIT_S:
            reason = ("the status stream went stale while hand-guiding, so "
                      "nobody could see the arm any more")
            self.leave(reason)
            return reason

        now = time.time()
        if now - self._last_query >= QUERY_EVERY_S:
            self._last_query = now
            d = self._driver()
            busy = getattr(d, "busy", None)
            if busy is not None and busy():
                return None            # never queue ahead of a stop
            says = drag_state(d)
            with self._lock:
                if self._session is not None:
                    self._session["controller_says"] = says
            if says is False:
                self._misses += 1
                if self._misses >= QUERY_MISSES:
                    reason = ("the controller left hand-guide mode by "
                              "itself (pendant, fault or stop)")
                    self.leave(reason, send=False)
                    return reason
            elif says is True:
                self._misses = 0
        return None

    def monitor_loop(self, done: threading.Event,
                     interval_s: float = 0.25) -> None:
        while not done.wait(interval_s):
            # Monitoring must never take the gateway down.
            with contextlib.suppress(Exception):
                self.tick()
