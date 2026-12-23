"""One gripper, whatever it is: open, close, is the part held, was it lost.

No gripper has been chosen for these cells, and the choice should not change
the programs. So a program says "close" and "is the part held", and this
module turns that into whichever of two things is fitted:

    type "fairino"   a gripper the controller drives itself, through its
                     gripper commands (ActGripper, MoveGripper). The gripper
                     is set up on the pendant; this side sends positions.
    type "signals"   anything driven by named signals (fws/signals.py): a
                     pneumatic gripper on a valve, a vacuum cup with a vacuum
                     switch, a gripper behind a Modbus device. Closing and
                     opening are lists of signal writes; "part held" and
                     "open" are conditions on signals.

The definition is the "gripper" section of io.json.

GRIP CONFIRMED means a sensor says so, and nothing less:

    signals   the `gripped_when` condition holds, read from a trusted source
    fairino   the jaws stopped inside `gripped_band`, short of fully closed

With no sensor and no band the answer is "no_sensor", never "confirmed". A
gripper that was told to close has not thereby gripped anything.

PART LOST is latched when a confirmed grip stops being confirmed while the
gripper is still commanded closed. It is published once as the event
`gripper.part_lost` and cleared by the next open or close. It is a report,
not a reaction: this module polls a few times a second over a network, so
the program that carries the part must check the sensor itself before it
moves on.

A stop does not open the gripper. Dropping the part is rarely the safe
state; holding it is. An output that must change on a stop gets a
`safe_value` in the signal map instead.

UNVERIFIED. The fairino type has never been run against a real gripper, on
either firmware. Every answer from it says so.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Literal

from pydantic import ConfigDict, Field, ValidationError, model_validator

from .driver import RobotError
from .finite_model import FiniteModel
from .modbus import ModbusError
from .signals import NAME_RE, SignalError, SignalIO, SignalStore

SECTION = "gripper"
MISSES_BEFORE_LOST = 2

FAIRINO_NOTE = ("the controller's gripper commands are documented, not "
                "measured, on this firmware: watch the first command on real "
                "hardware")


class Action(FiniteModel):
    model_config = ConfigDict(extra="forbid")
    signal: str = Field(pattern=NAME_RE)
    value: float


class Condition(FiniteModel):
    """True when the signal equals `value`, or lies within min..max."""

    model_config = ConfigDict(extra="forbid")
    signal: str = Field(pattern=NAME_RE)
    value: float | None = None
    min: float | None = None
    max: float | None = None

    @model_validator(mode="after")
    def _one_test(self) -> Condition:
        ranged = self.min is not None or self.max is not None
        if (self.value is None) == (not ranged):
            raise ValueError(f"condition on {self.signal}: give either "
                             f"value, or min and/or max")
        return self

    def holds(self, reading: float) -> bool:
        if self.value is not None:
            return reading == self.value
        return ((self.min is None or reading >= self.min)
                and (self.max is None or reading <= self.max))


class GripperConfig(FiniteModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["none", "fairino", "signals"] = "none"
    name: str = Field(default="", max_length=60)
    settle_ms: int = Field(
        default=300, ge=0, le=10000,
        description="how long after a command before sensors are believed")

    # -- type "fairino"
    index: int = Field(default=1, ge=1, le=8)
    open_position: int = Field(default=0, ge=0, le=100)
    closed_position: int = Field(default=100, ge=0, le=100)
    speed: int = Field(default=50, ge=1, le=100)
    force: int = Field(default=50, ge=1, le=100,
                       description="percent of maximum grip force")
    max_time_ms: int = Field(default=30000, ge=0, le=60000)
    gripped_band: tuple[int, int] | None = Field(
        default=None,
        description="jaw positions (percent) that mean a part is between "
                    "the jaws. Unset: a grip cannot be confirmed")

    # -- type "signals"
    close: list[Action] = Field(default_factory=list, max_length=8)
    open: list[Action] = Field(default_factory=list, max_length=8)
    gripped_when: Condition | None = None
    opened_when: Condition | None = None

    @model_validator(mode="after")
    def _complete(self) -> GripperConfig:
        if self.type == "signals" and not (self.close and self.open):
            raise ValueError("a signals gripper needs both a close and an "
                             "open list")
        if self.type == "fairino":
            if self.open_position == self.closed_position:
                raise ValueError("open_position and closed_position are "
                                 "the same")
            if self.gripped_band is not None:
                lo, hi = self.gripped_band
                if not 0 <= lo <= hi <= 100:
                    raise ValueError("gripped_band is [low, high] within "
                                     "0..100")
        return self

    def signal_names(self) -> set[str]:
        names = {a.signal for a in (*self.close, *self.open)}
        names |= {c.signal for c in (self.gripped_when, self.opened_when)
                  if c is not None}
        return names


def _first(e: ValidationError) -> str:
    """The first thing a definition failed on: the place, then the reason."""
    first = e.errors()[0]
    where = ".".join(str(p) for p in first["loc"])
    return f"{where + ': ' if where else ''}{first['msg']}"


class Gripper:
    def __init__(self, store: SignalStore, io: SignalIO, get_driver,
                 publish=None, audit=None):
        self.store = store
        self.io = io
        self._driver = get_driver
        self._publish = publish
        self._audit = audit
        self._lock = threading.Lock()
        self._commanded: str | None = None      # "open" | "closed"
        self._commanded_at: float | None = None
        self._was_gripped = False
        self._misses = 0
        self._part_lost = False

    # --------------------------------------------------------------- config
    def config(self) -> GripperConfig:
        raw = self.store.section(SECTION)
        if not raw:
            return GripperConfig()
        try:
            return GripperConfig.model_validate(raw)
        except ValidationError:
            return GripperConfig()

    def stored_error(self) -> str | None:
        """Why the stored definition is not used. None when it is used, and
        when there is none.

        `config()` reads a definition that fails its checks as no gripper.
        That is the safe reading and it says nothing; this is what health
        and the config route say it with."""
        raw = self.store.section(SECTION)
        if not raw:
            return None
        try:
            GripperConfig.model_validate(raw)
        except ValidationError as e:
            return _first(e)
        return None

    def validate(self, raw: Any) -> GripperConfig:
        """Parse a definition and check it against the signal map."""
        try:
            cfg = GripperConfig.model_validate(raw)
        except ValidationError as e:
            raise SignalError(f"invalid gripper: {_first(e)}", 422) from e
        if cfg.type != "signals":
            return cfg
        for action in (*cfg.close, *cfg.open):
            sig = self.store.get(action.signal)          # 404 when unknown
            if not sig.writable:
                raise SignalError(
                    f"the gripper writes {sig.name}, which is not marked "
                    f"writable in the signal map", 422)
            sig.to_raw(action.value)                     # bounds, now
        for cond in (cfg.gripped_when, cfg.opened_when):
            if cond is not None:
                self.store.get(cond.signal)
        return cfg

    def set_config(self, raw: Any,
                   expected_revision: int | None = None) -> int:
        cfg = self.validate(raw)
        revision = self.store.put_section(
            SECTION, cfg.model_dump(mode="json"), expected_revision)
        with self._lock:
            self._commanded = self._commanded_at = None
            self._was_gripped, self._misses, self._part_lost = False, 0, False
        return revision

    def missing_signals(self) -> list[str]:
        """Signals the definition uses that the map no longer has: the map
        can be replaced after the gripper was defined."""
        return sorted(n for n in self.config().signal_names()
                      if self.store.find(n) is None)

    # -------------------------------------------------------------- command
    def command(self, what: Literal["open", "close"]) -> dict[str, Any]:
        """Open or close. Raises SignalError for a refusal; RobotError or
        ModbusError when the controller or a device did not take it."""
        cfg = self.config()
        if cfg.type == "none":
            raise SignalError(
                "no gripper is defined. Define one with "
                "PUT /api/v1/gripper/config", 409)
        done: list[dict[str, Any]] = []
        if cfg.type == "fairino":
            pos = cfg.closed_position if what == "close" else cfg.open_position
            r = self._driver()._call(
                "MoveGripper", cfg.index, pos, cfg.speed, cfg.force,
                cfg.max_time_ms,
                0,           # block: 0, so a stop is never queued behind it
                0,           # type: parallel gripper
                0.0, 0, 0)   # no rotation
            code = r[0] if isinstance(r, list) else r
            if code != 0:
                raise RobotError(f"MoveGripper returned error {code}")
            done.append({"MoveGripper": pos})
        else:
            missing = self.missing_signals()
            if missing:
                raise SignalError(
                    f"the gripper uses signals that are no longer in the "
                    f"map: {', '.join(missing)}", 409)
            for action in (cfg.close if what == "close" else cfg.open):
                try:
                    self.io.write(action.signal, action.value)
                except (SignalError, RobotError, ModbusError) as e:
                    # Say how far it got: a half-switched valve pair is the
                    # state a person at the cell needs to know about.
                    e.args = (f"{e} (written before this failed: "
                              f"{[d['signal'] for d in done] or 'nothing'})",)
                    raise
                done.append({"signal": action.signal, "value": action.value})
        with self._lock:
            self._commanded = "closed" if what == "close" else "open"
            self._commanded_at = time.time()
            self._was_gripped, self._misses, self._part_lost = False, 0, False
        return {"commanded": self._commanded, "sent": done}

    # ---------------------------------------------------------------- state
    def _condition(self, cond: Condition | None) -> tuple[bool | None, Any]:
        """(holds, reading). None when it cannot be known: no condition, no
        value, or a value from a source that is not trusted."""
        if cond is None:
            return None, None
        try:
            r = self.io.read(cond.signal)
        except SignalError as e:
            return None, {"error": str(e)}
        if r["value"] is None or not r["trusted"]:
            return None, r
        return cond.holds(float(r["value"])), r

    def _fairino_position(self, cfg: GripperConfig) -> tuple[int | None, Any]:
        try:
            r = self._driver()._call("GetGripperCurPosition")
            if isinstance(r, list) and r and r[0] == 0 and len(r) >= 3:
                return int(r[2]), None
            return None, f"GetGripperCurPosition returned {r}"
        except (RobotError, OSError) as e:
            return None, str(e)

    def state(self) -> dict[str, Any]:
        cfg = self.config()
        with self._lock:
            commanded, at = self._commanded, self._commanded_at
            part_lost = self._part_lost
        out: dict[str, Any] = {
            "configured": cfg.type != "none", "type": cfg.type,
            "name": cfg.name, "commanded": commanded,
            "commanded_age_s": (None if at is None
                                else round(time.time() - at, 3)),
            "state": "unknown", "grip": None, "part_lost": part_lost,
        }
        if cfg.type == "none":
            return out
        settling = (at is not None
                    and time.time() - at < cfg.settle_ms / 1000.0)
        opened: bool | None = None
        if cfg.type == "fairino":
            pos, err = self._fairino_position(cfg)
            out.update(position=pos, verified=False, note=FAIRINO_NOTE)
            if err:
                out["error"] = err
            if cfg.gripped_band is None:
                grip = "no_sensor"
            elif pos is None:
                grip = "unknown"
            else:
                lo, hi = cfg.gripped_band
                grip = "confirmed" if lo <= pos <= hi else "not_confirmed"
            if pos is not None:
                opened = abs(pos - cfg.open_position) <= 2
        else:
            missing = self.missing_signals()
            if missing:
                out["error"] = (f"signals missing from the map: "
                                f"{', '.join(missing)}")
            held, held_r = self._condition(cfg.gripped_when)
            opened, open_r = self._condition(cfg.opened_when)
            out["readings"] = {"gripped_when": held_r, "opened_when": open_r}
            grip = ("no_sensor" if cfg.gripped_when is None
                    else "unknown" if held is None
                    else "confirmed" if held else "not_confirmed")
        out["grip"] = grip
        if settling:
            out["state"] = "moving"
        elif commanded == "closed":
            out["state"] = {"confirmed": "gripped",
                            "not_confirmed": "closed_empty"}.get(grip, "closed")
        elif commanded == "open":
            out["state"] = "not_open" if opened is False else "open"
        elif grip == "confirmed":
            out["state"] = "gripped"
        elif opened:
            out["state"] = "open"
        out["settling"] = settling
        return out

    # -------------------------------------------------------------- monitor
    def tick(self) -> dict[str, Any] | None:
        """Called a few times a second. Latches and publishes part_lost.
        Does nothing unless a gripper is commanded closed."""
        with self._lock:
            if self._commanded != "closed" or self._part_lost:
                return None
        st = self.state()
        if st.get("settling") or st["grip"] in (None, "no_sensor", "unknown"):
            return None
        lost = False
        with self._lock:
            if self._commanded != "closed":
                return None
            if st["grip"] == "confirmed":
                self._was_gripped, self._misses = True, 0
            elif self._was_gripped:
                self._misses += 1
                if self._misses >= MISSES_BEFORE_LOST:
                    self._part_lost = lost = True
        if not lost:
            return None
        if self._audit is not None:
            # The audit log pushes it to the event stream as
            # audit.gripper.part_lost; the bare event is for subscribers
            # that filter on "gripper".
            self._audit("gripper.part_lost", name=st.get("name"),
                        gripper_type=st.get("type"))
        if self._publish is not None:
            self._publish("gripper.part_lost", name=st.get("name"))
        return st
