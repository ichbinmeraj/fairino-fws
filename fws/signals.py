"""Named signals: the cell's inputs and outputs by what they mean.

A handling cell is wired, not typed. "DI 3" is the machine door on one cell
and the vacuum switch on the next, and a program written against the number
is one wiring change away from closing a gripper when it meant to start a
machine. So every input and output a program uses gets a name here, once,
and everything else (the I/O page, the gripper, a generated program) refers
to the name.

A signal lives in one of two places:

    source "controller"   the robot's own I/O: 16 DI, 16 DO, 2 AI, 2 AO on the
                          control box and 2 DI, 2 DO, 1 AI, 1 AO on the tool
    source <device name>  a coil or register of a Modbus TCP device named in
                          fws.toml ([[modbus.devices]])

The map is one JSON file in server.data_dir (io.json), served at
GET /api/v1/io/signals. It is data for people and for a program generator, so
it holds only what they need: where the signal is, which way it goes, what a
value means, and what value is safe.

WHAT A READING SAYS. Every reading carries where it came from and whether it
can be believed:

    rpc      asked of the controller just now (inputs only: this firmware
             has no output readback)
    frame    taken from the 8083 status frame, with the trust level of that
             field on this firmware (fws/frames.py). `trusted` is false for a
             field whose position is only documented
    modbus   asked of the device just now

A reading that is not fresh has no value. A consumer that guards anything
must check `trusted`, not only `value`.

WHAT A WRITE NEEDS. The signal must be marked writable in the map, the value
must be inside its bounds, and a Modbus device must not be read-only in
fws.toml. The lease and the confirmation are the route's business
(fws/io_api.py).
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import pathlib
import re
import tempfile
import threading
import time
from typing import Any, Literal

from pydantic import ConfigDict, Field, ValidationError, model_validator

from . import frames
from .driver import RobotError
from .finite_model import FiniteModel
from .modbus import ModbusError, ModbusPool

STORE_FILENAME = "io.json"
SCHEMA_VERSION = 1
# These names are written into generated programs.
NAME_RE = r"^[a-z][a-z0-9_]{0,39}$"
AO_COUNTS_PER_PERCENT = 40.95        # 12-bit DAC: 100 % is 4095
SAFE_MODBUS_TIMEOUT_S = 0.5
#: What a write to a Modbus device is called where it is refused because
#: of a stop (driver.Overtaken.call). No call to the controller has this
#: name.
MODBUS_WRITE = "ModbusWrite"
#: An output of the controller as a signal names its kind, and as [safety]
#: safe_outputs names it. The analog output on the tool flange has no
#: entry there; its name here is made the same way.
SAFE_OUTPUT_KINDS = {"do": "digital", "tool_do": "tool_digital",
                     "ao": "analog", "tool_ao": "tool_analog"}

# kind -> (how many, writable, digital, frame status key, trust key)
CONTROLLER_KINDS: dict[str, tuple[int, bool, bool, str, str]] = {
    "di": (16, False, True, "digital_in", "digital_in"),
    "do": (16, True, True, "digital_out", "digital_out"),
    "tool_di": (2, False, True, "tool_di", "tool_di"),
    "tool_do": (2, True, True, "tool_do", "tool_do"),
    "ai": (2, False, False, "analog_in", "analog_in"),
    "ao": (2, True, False, "analog_out", "analog_out"),
    "tool_ai": (1, False, False, "tool_analog_in", "tool_analog_in"),
    "tool_ao": (1, True, False, "tool_analog_out", "tool_analog_out"),
}
# kind -> (writable, digital)
MODBUS_KINDS: dict[str, tuple[bool, bool]] = {
    "coil": (True, True),
    "discrete_input": (False, True),
    "holding_register": (True, False),
    "input_register": (False, False),
}
INPUT_RPC = {"di": ("GetDI", "io.digital_in"),
             "ai": ("GetAI", "io.analog_in"),
             "tool_di": ("GetToolDI", "io.tool_digital_in"),
             "tool_ai": ("GetToolAI", "io.tool_analog_in")}

Kind = Literal["di", "do", "tool_di", "tool_do", "ai", "ao", "tool_ai",
               "tool_ao", "coil", "discrete_input", "holding_register",
               "input_register"]


class SignalError(ValueError):
    """A refusal with a reason a person can act on, and the HTTP status the
    route should answer with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class Signal(FiniteModel):
    """One named input or output."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=NAME_RE)
    source: str = Field(
        default="controller",
        description="'controller', or the name of a Modbus device")
    kind: Kind
    index: int = Field(ge=0, le=65535,
                       description="I/O number, or Modbus address")
    bit: int | None = Field(
        default=None, ge=0, le=15,
        description="read one bit of a register as a digital signal")
    signed: bool = Field(default=False,
                         description="register holds a signed 16-bit value")
    writable: bool = Field(
        default=False,
        description="must be true before the gateway will write it")
    invert: bool = Field(
        default=False,
        description="digital only: the wire is 0 when the signal is true")
    scale: float = Field(default=1.0, description="value = raw * scale + offset")
    offset: float = 0.0
    unit: str = Field(default="", max_length=16)
    min: float | None = None
    max: float | None = None
    safe_value: float | None = Field(
        default=None,
        description="driven to this value by every stop. Outputs only.")
    hazard: bool = Field(
        default=False,
        description="an output that can hurt someone or spoil the part "
                    "(a gun, a spindle, a clamp). Driving it away from its "
                    "safe value needs a recorded reason. Outputs only.")
    group: str = Field(default="", max_length=40)
    note: str = Field(default="", max_length=200)

    @property
    def on_controller(self) -> bool:
        return self.source == "controller"

    @property
    def digital(self) -> bool:
        if self.bit is not None:
            return True
        if self.on_controller:
            return CONTROLLER_KINDS[self.kind][2]
        return MODBUS_KINDS[self.kind][1]

    @property
    def is_output(self) -> bool:
        if self.on_controller:
            return CONTROLLER_KINDS[self.kind][1]
        return MODBUS_KINDS[self.kind][0]

    @property
    def address(self) -> tuple[str, str, int, int | None]:
        return (self.source, self.kind, self.index, self.bit)

    @model_validator(mode="after")
    def _consistent(self) -> Signal:
        if self.on_controller:
            if self.kind not in CONTROLLER_KINDS:
                raise ValueError(
                    f"{self.name}: kind {self.kind!r} is a Modbus table; a "
                    f"controller signal is one of {sorted(CONTROLLER_KINDS)}")
            count = CONTROLLER_KINDS[self.kind][0]
            if self.index >= count:
                raise ValueError(
                    f"{self.name}: {self.kind} has numbers 0..{count - 1}, "
                    f"got {self.index}")
            if self.bit is not None or self.signed:
                raise ValueError(
                    f"{self.name}: bit and signed apply to Modbus registers")
        else:
            if not re.match(r"^[a-z][a-z0-9_]{0,31}\Z", self.source):
                raise ValueError(f"{self.name}: bad source {self.source!r}")
            if self.kind not in MODBUS_KINDS:
                raise ValueError(
                    f"{self.name}: kind {self.kind!r} is controller I/O; a "
                    f"Modbus signal is one of {sorted(MODBUS_KINDS)}")
            if self.bit is not None and MODBUS_KINDS[self.kind][1]:
                raise ValueError(f"{self.name}: bit applies to registers")
            if self.bit is not None and self.writable:
                raise ValueError(
                    f"{self.name}: one bit of a register cannot be written "
                    f"without rewriting its neighbours. Use a coil, or map "
                    f"the whole register")
        if self.writable and not self.is_output:
            raise ValueError(f"{self.name}: a {self.kind} is an input and "
                             f"cannot be writable")
        if self.digital:
            if self.scale != 1.0 or self.offset != 0.0 or self.unit:
                raise ValueError(f"{self.name}: scale, offset and unit apply "
                                 f"to analog signals")
        else:
            if self.invert:
                raise ValueError(f"{self.name}: invert applies to digital "
                                 f"signals")
            if self.scale == 0:
                raise ValueError(f"{self.name}: scale cannot be 0")
        if self.hazard and not self.is_output:
            raise ValueError(f"{self.name}: hazard marks an output; a "
                             f"{self.kind} is an input")
        if (self.min is not None and self.max is not None
                and self.min > self.max):
            raise ValueError(f"{self.name}: min is above max")
        if self.safe_value is not None:
            if not self.writable:
                raise ValueError(f"{self.name}: safe_value needs a writable "
                                 f"output")
            if self.digital and self.safe_value not in (0, 1):
                raise ValueError(f"{self.name}: a digital safe_value is 0 "
                                 f"or 1")
        return self

    # ---------------------------------------------------------- conversion
    def to_value(self, raw: float) -> float | int:
        """Wire value to what the signal means."""
        if self.digital:
            bit = int(raw) & 1
            return bit ^ 1 if self.invert else bit
        return round(float(raw) * self.scale + self.offset, 6)

    def to_raw(self, value: float) -> float:
        """What the signal means to the wire value. Raises SignalError when
        the value is outside the signal's bounds."""
        if self.digital:
            if value not in (0, 1):
                raise SignalError(f"{self.name} is digital: 0 or 1", 422)
            return float(int(value) ^ 1 if self.invert else int(value))
        value = float(value)
        if not math.isfinite(value):
            # NaN is neither below a minimum nor above a maximum: the two
            # checks under this one would pass it.
            raise SignalError(
                f"{self.name}: {value} is not a finite number", 422)
        if self.min is not None and value < self.min:
            raise SignalError(
                f"{self.name}: {value} is below its minimum {self.min}"
                f"{' ' + self.unit if self.unit else ''}", 422)
        if self.max is not None and value > self.max:
            raise SignalError(
                f"{self.name}: {value} is above its maximum {self.max}"
                f"{' ' + self.unit if self.unit else ''}", 422)
        return (value - self.offset) / self.scale

    def needs_reason(self, value: float) -> bool:
        """A hazard output being driven to anything but its safe value."""
        if not self.hazard:
            return False
        return self.safe_value is None or float(value) != self.safe_value

    def lua(self) -> dict[str, str] | None:
        """The call a controller program uses for this signal. Controller
        I/O only: a program reaches a Modbus device through the controller's
        own Modbus master, which is configured on the pendant."""
        if not self.on_controller:
            return None
        i = self.index
        return {
            "di": {"read": f"GetDI({i},0)"},
            "tool_di": {"read": f"GetToolDI({i},0)"},
            "ai": {"read": f"GetAI({i},0)"},
            "tool_ai": {"read": f"GetToolAI({i},0)"},
            "do": {"write": f"SetDO({i},{{value}},0,0)"},
            "tool_do": {"write": f"SetToolDO({i},{{value}},0,0)"},
            "ao": {"write": f"SetAO({i},{{percent}},0)"},
            "tool_ao": {"write": f"SetToolAO({i},{{percent}},0)"},
        }[self.kind]

    def describe(self) -> dict[str, Any]:
        d = self.model_dump()
        d["direction"] = "out" if self.is_output else "in"
        d["type"] = "digital" if self.digital else "analog"
        d["lua"] = self.lua()
        return d


def validate_signals(items: list[Any], devices: list[str] | None = None,
                     read_only: Any = None) -> list[Signal]:
    """Parse and cross-check a whole map. One address may have one name and
    one name one address: that is the property the map exists for."""
    try:
        signals = [s if isinstance(s, Signal) else Signal.model_validate(s)
                   for s in items]
    except ValidationError as e:
        first = e.errors()[0]
        where = ".".join(str(p) for p in first["loc"])
        raise SignalError(
            f"invalid signal: {where + ': ' if where else ''}"
            f"{first['msg']}", 422) from e
    names: set[str] = set()
    addresses: dict[tuple, str] = {}
    for s in signals:
        if s.name in names:
            raise SignalError(f"two signals are named {s.name!r}", 422)
        names.add(s.name)
        other = addresses.get(s.address)
        if other is not None:
            raise SignalError(
                f"{s.name!r} and {other!r} are the same {s.kind} "
                f"{s.index} on {s.source}. One input or output has one "
                f"name", 422)
        addresses[s.address] = s.name
        if not s.on_controller and devices is not None:
            if s.source not in devices:
                raise SignalError(
                    f"{s.name}: no Modbus device named {s.source!r} is "
                    f"configured in fws.toml", 422)
            if s.writable and read_only is not None and read_only(s.source):
                raise SignalError(
                    f"{s.name}: device {s.source!r} is read-only in "
                    f"fws.toml, so a signal on it cannot be writable", 422)
    return signals


class SignalStore:
    """The map on disk. Loaded once, kept in memory, written atomically."""

    def __init__(self, path: pathlib.Path | None = None):
        self.path = path
        self._lock = threading.Lock()
        self.revision = 0
        self._signals: dict[str, Signal] = {}
        self._sections: dict[str, Any] = {}
        self.load_error: str | None = None
        self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text())
            signals = validate_signals(data.get("signals", []))
            self._signals = {s.name: s for s in signals}
            self.revision = int(data.get("revision", 0))
            self._sections = {k: v for k, v in data.items()
                              if k not in ("version", "revision", "signals")}
        except (OSError, ValueError, AttributeError) as e:
            # A map that cannot be read is no map: nothing is named, nothing
            # is writable through it, and health says why.
            self.load_error = f"{type(e).__name__}: {e}"

    def _save(self) -> None:
        if self.path is None:
            return
        data = {"version": SCHEMA_VERSION, "revision": self.revision,
                "signals": [s.model_dump() for s in self._signals.values()],
                **self._sections}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent),
                                   prefix=".io-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(data, fh, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    # -------------------------------------------------------------- reading
    def all(self) -> list[Signal]:
        with self._lock:
            return list(self._signals.values())

    def get(self, name: str) -> Signal:
        with self._lock:
            sig = self._signals.get(name)
        if sig is None:
            raise SignalError(f"no signal named {name!r}", 404)
        return sig

    def find(self, name: str) -> Signal | None:
        with self._lock:
            return self._signals.get(name)

    def safe_signals(self) -> list[Signal]:
        with self._lock:
            return [s for s in self._signals.values()
                    if s.safe_value is not None]

    def drives_safe(self, kind: str, index: int,
                    source: str = "controller") -> bool:
        """Whether a stop drives this output to a safe value through the
        map. The outputs named in [safety] safe_outputs are a separate list."""
        with self._lock:
            return any(s.safe_value is not None and s.source == source
                       and s.kind == kind and s.index == index
                       for s in self._signals.values())

    def stop_gaps(self, safe_outputs=()) -> list[dict[str, Any]]:
        """Hazard outputs that no stop makes safe.

        A stop drives two lists: the signals here that carry a safe_value,
        and [safety] safe_outputs in fws.toml. A hazard output in neither
        stays as it is when the arm stops. One in both with two different
        values is reported too, because the last one driven wins.
        """
        config_kind = SAFE_OUTPUT_KINDS
        listed = {(o.kind, o.index): float(o.safe_value)
                  for o in safe_outputs}
        gaps = []
        with self._lock:
            signals = list(self._signals.values())
        for s in signals:
            if not (s.hazard and s.is_output):
                continue
            in_config = None
            if s.on_controller and s.kind in config_kind:
                in_config = listed.get((config_kind[s.kind], s.index))
            ref = {"name": s.name, "source": s.source, "kind": s.kind,
                   "index": s.index}
            if s.safe_value is None and in_config is None:
                gaps.append({**ref, "problem": (
                    "has no safe_value and is not in [safety] safe_outputs, "
                    "so a stop leaves it as it is")})
            elif (s.digital and s.safe_value is not None
                  and in_config is not None
                  and s.to_raw(s.safe_value) != in_config):
                # Compared on the wire, so an inverted signal is judged by
                # what the output really does. Analog is left alone: the two
                # lists do not share a unit.
                gaps.append({**ref, "problem": (
                    f"its safe_value puts {s.to_raw(s.safe_value):g} on the "
                    f"wire but [safety] safe_outputs drives {in_config:g}")})
        return gaps

    def io_names(self) -> dict[tuple[str, int], str]:
        """Controller digital I/O names keyed the way the program generator
        asks for them: ("box" | "tool" | "box_in" | "tool_in", index)."""
        keys = {"do": "box", "tool_do": "tool", "di": "box_in",
                "tool_di": "tool_in"}
        with self._lock:
            return {(keys[s.kind], s.index): s.name
                    for s in self._signals.values()
                    if s.on_controller and s.kind in keys}

    def section(self, key: str) -> Any:
        with self._lock:
            return json.loads(json.dumps(self._sections.get(key)))

    def document(self) -> dict[str, Any]:
        with self._lock:
            return {"version": SCHEMA_VERSION, "revision": self.revision,
                    "signals": [s.describe() for s in self._signals.values()],
                    **json.loads(json.dumps(self._sections))}

    # -------------------------------------------------------------- writing
    def _check_revision(self, expected: int | None) -> None:
        if expected is not None and expected != self.revision:
            raise SignalError(
                f"the map is at revision {self.revision}, not {expected}: "
                f"someone else changed it. Read it again", 409)

    def replace(self, signals: list[Signal],
                expected_revision: int | None = None) -> int:
        with self._lock:
            self._check_revision(expected_revision)
            old = self._signals
            self._signals = {s.name: s for s in signals}
            self.revision += 1
            try:
                self._save()
            except OSError as e:
                self._signals = old
                self.revision -= 1
                raise SignalError(f"could not save the map: {e}", 500) from e
            self.load_error = None
            return self.revision

    def put_section(self, key: str, value: Any,
                    expected_revision: int | None = None) -> int:
        with self._lock:
            self._check_revision(expected_revision)
            old = self._sections.get(key)
            self._sections[key] = value
            self.revision += 1
            try:
                self._save()
            except OSError as e:
                self._sections[key] = old
                self.revision -= 1
                raise SignalError(f"could not save the map: {e}", 500) from e
            return self.revision


class SignalIO:
    """Reads and writes signals, wherever they live.

    Dependencies are passed as getters because the app rebinds its driver and
    telemetry in create_app().
    """

    def __init__(self, store: SignalStore, get_driver, get_telemetry,
                 pool: ModbusPool | None = None, get_capabilities=None):
        self.store = store
        self._driver = get_driver
        self._telemetry = get_telemetry
        self.pool = pool if pool is not None else ModbusPool()
        self._caps = get_capabilities
        self._commanded: dict[str, dict[str, Any]] = {}

    # --------------------------------------------------------------- frame
    @staticmethod
    def _frame_raw(sig: Signal, snap: dict[str, Any]) -> float | None:
        """The signal's wire value from a telemetry snapshot: a bit, or a
        percent for analog. None when the frame does not carry it."""
        status = snap.get("status") or {}
        v = status.get(CONTROLLER_KINDS[sig.kind][3])
        if v is None:
            return None
        if CONTROLLER_KINDS[sig.kind][2]:
            return float((int(v) >> sig.index) & 1)
        if isinstance(v, list):
            if sig.index >= len(v):
                return None
            v = v[sig.index]
        return float(v) / AO_COUNTS_PER_PERCENT

    def _rpc_allowed(self, feature: str) -> bool:
        if self._caps is None:
            return True
        try:
            return self._caps().state(feature) != "absent"
        except Exception:
            return True

    def _rpc_input(self, sig: Signal) -> float:
        method, _ = INPUT_RPC[sig.kind]
        r = self._driver()._call(method, sig.index, 0)
        if not isinstance(r, list) or r[0] != 0 or len(r) < 2:
            raise RobotError(f"{method} returned {r}")
        return float(r[1])

    # ---------------------------------------------------------------- read
    def read(self, sig: Signal | str, *, rpc: bool = True,
             snap: dict[str, Any] | None = None) -> dict[str, Any]:
        """One reading. Never raises: a signal that cannot be read has value
        None and says why in `error`."""
        if isinstance(sig, str):
            sig = self.store.get(sig)
        out: dict[str, Any] = {
            "name": sig.name, "value": None, "raw": None, "source": None,
            "trust": None, "trusted": False, "age_s": None, "error": None,
            "unit": sig.unit, "direction": "out" if sig.is_output else "in",
        }
        if sig.name in self._commanded:
            out["commanded"] = dict(self._commanded[sig.name])
        if sig.on_controller:
            self._read_controller(sig, out, rpc, snap)
        else:
            self._read_modbus(sig, out)
        if out["raw"] is not None:
            out["value"] = sig.to_value(out["raw"])
            if not sig.digital:
                out["raw"] = round(out["raw"], 4)
        return out

    def _read_controller(self, sig: Signal, out: dict[str, Any], rpc: bool,
                         snap: dict[str, Any] | None) -> None:
        if snap is None:
            snap = self._telemetry().snapshot()
        level = (snap.get("trust") or {}).get(CONTROLLER_KINDS[sig.kind][4])
        frame_raw = self._frame_raw(sig, snap) if snap.get("fresh") else None
        frame_ok = frame_raw is not None and level in frames.TRUSTED

        if (sig.kind in INPUT_RPC and rpc and not frame_ok
                and self._rpc_allowed(INPUT_RPC[sig.kind][1])):
            try:
                out.update(raw=self._rpc_input(sig), source="rpc",
                           trust="rpc", trusted=True, age_s=0.0)
                return
            except (RobotError, OSError) as e:
                out["error"] = f"{type(e).__name__}: {e}"
        if frame_raw is not None:
            out.update(raw=frame_raw, source="frame", trust=level,
                       trusted=frame_ok, age_s=snap.get("age_s"))
        elif out["error"] is None:
            out["error"] = (
                "the status stream is not fresh, so the value is unknown"
                if not snap.get("fresh") else
                "this firmware's status frame does not carry this field")

    def _read_modbus(self, sig: Signal, out: dict[str, Any]) -> None:
        try:
            raw = self.pool.client(sig.source).read(sig.kind, sig.index, 1)[0]
        except ModbusError as e:
            out["error"] = str(e)
            return
        if sig.bit is not None:
            raw = (raw >> sig.bit) & 1
        elif sig.signed and raw >= 0x8000:
            raw -= 0x10000
        out.update(raw=float(raw), source="modbus", trust="device",
                   trusted=True, age_s=0.0)

    def read_all(self, *, rpc: bool = False) -> list[dict[str, Any]]:
        snap = self._telemetry().snapshot()
        return [self.read(s, rpc=rpc, snap=snap) for s in self.store.all()]

    # --------------------------------------------------------------- write
    def check_writable(self, sig: Signal) -> None:
        if not sig.writable:
            raise SignalError(
                f"{sig.name} is not writable. An output is written only when "
                f"the map marks it writable", 403)
        if not sig.on_controller:
            if not self.pool.has(sig.source):
                raise SignalError(
                    f"{sig.name}: Modbus device {sig.source!r} is not "
                    f"configured in fws.toml", 409)
            if self.pool.read_only(sig.source):
                raise SignalError(
                    f"{sig.name}: device {sig.source!r} is read-only in "
                    f"fws.toml", 403)

    def _register_raw(self, sig: Signal, raw: float) -> int:
        n = round(raw)
        lo, hi = (-0x8000, 0x7FFF) if sig.signed else (0, 0xFFFF)
        if not lo <= n <= hi:
            raise SignalError(
                f"{sig.name}: {n} does not fit its register ({lo}..{hi})",
                422)
        return n & 0xFFFF

    def _send(self, sig: Signal, raw: float, *, stop_path: bool = False,
              driver=None) -> None:
        d = driver if driver is not None else self._driver()
        if not sig.on_controller:
            client = self.pool.client(sig.source)
            value = int(raw) if sig.digital else self._register_raw(sig, raw)
            if stop_path:
                client.write(sig.kind, sig.index, value,
                             timeout=min(client.timeout,
                                         SAFE_MODBUS_TIMEOUT_S))
                return
            # The device is not behind the link to the controller, where a
            # command is held against a stop (RobotDriver._call). So it is
            # held against one here, with the device in hand: what a stop
            # writes to this device waits for the same hand, and comes
            # after this write or instead of it.
            client.write(sig.kind, sig.index, value,
                         first=lambda: d.not_overtaken(MODBUS_WRITE))
            return
        call = d.stop_call if stop_path else d._call
        if sig.digital:
            method = "SetDO" if sig.kind == "do" else "SetToolDO"
            args: tuple = (sig.index, int(raw), 0, 0)
        else:
            if not 0 <= raw <= 100:
                raise SignalError(
                    f"{sig.name}: the output would be {raw:.1f} %, outside "
                    f"0..100 %", 422)
            method = "SetAO" if sig.kind == "ao" else "SetToolAO"
            args = (sig.index, float(raw) * AO_COUNTS_PER_PERCENT, 0)
        r = call(method, *args)
        code = r[0] if isinstance(r, list) else r
        if code != 0:
            raise RobotError(f"{method} returned error {code}")

    def write(self, sig: Signal | str, value: float) -> dict[str, Any]:
        """Write one signal. Raises SignalError for a refusal, RobotError or
        ModbusError when the controller or the device did not take it."""
        if isinstance(sig, str):
            sig = self.store.get(sig)
        self.check_writable(sig)
        raw = sig.to_raw(value)
        self._send(sig, raw)
        self._commanded[sig.name] = {"value": value, "at": time.time()}
        return {"name": sig.name, "value": value,
                "raw": raw if not sig.digital else int(raw),
                "source": sig.source, "kind": sig.kind, "index": sig.index}

    # ---------------------------------------------------------------- stop
    def drive_safe(self, driver) -> list[dict[str, Any]]:
        """Drive every signal that has a safe_value to it. Called by the stop
        routine; never raises.

        Controller outputs go through the driver's stop call, in line.
        Modbus outputs are written from their own threads, because a device
        that does not answer must not hold up the motion stop by its
        timeout. settle() collects their results.
        """
        results: list[dict[str, Any]] = []
        for sig in self.store.safe_signals():
            entry: dict[str, Any] = {"output": sig.name,
                                     "commanded": sig.safe_value,
                                     "result": "pending"}
            # What it puts on the wire, for the routine's note of how it
            # left each output of the controller (stopping._note_outputs),
            # which takes it out again. Where it cannot be worked out the
            # entry does not say it, and the routine takes no output of
            # that run for known.
            with contextlib.suppress(Exception):
                entry["_wrote"] = self._stop_write(sig)
            results.append(entry)
            if sig.on_controller:
                self._drive_one(sig, entry, driver)
            else:
                t = threading.Thread(target=self._drive_one,
                                     args=(sig, entry, driver), daemon=True)
                entry["_thread"] = t
                t.start()
        return results

    def stop_writes(self) -> list[tuple[str, int, float, str]]:
        """What drive_safe() writes to outputs of the controller, in the
        order it writes them. For each write: the output's kind as [safety]
        safe_outputs names it (SAFE_OUTPUT_KINDS), its number, the value
        on the wire and the signal's name. A digital output gets 0 or 1,
        from an inverted signal the other way round. An analog one gets
        percent of its range.

        A signal on a Modbus device is no output of the controller and is
        left out. So is one whose safe value cannot be sent, which
        drive_safe() reports and does not write. Nothing is sent to find
        any of this out.

        It is for whoever has to know what a stop does to one output
        before a stop comes (stopping.stop_writes): the sander's, where a
        1 is a start. What a stop did write, each entry of drive_safe()
        says for itself.
        """
        return [(*wrote, sig.name) for sig in self.store.safe_signals()
                if (wrote := self._stop_write(sig)) is not None]

    @staticmethod
    def _stop_write(sig: Signal) -> tuple[str, int, float] | None:
        """What a stop writes for one signal that has a safe value: the
        output's kind as [safety] safe_outputs names it, its number and
        the value on the wire. None where it writes to no output of the
        controller: a signal on a Modbus device, and a safe value that
        cannot be sent."""
        # A signal on a Modbus device has none of these kinds.
        kind = SAFE_OUTPUT_KINDS.get(sig.kind)
        if kind is None:
            return None
        try:
            raw = sig.to_raw(float(sig.safe_value or 0))
        except SignalError:
            return None
        # As _send puts it on the wire, or refuses to.
        if sig.digital:
            raw = int(raw)
        elif not 0 <= raw <= 100:
            return None
        return kind, sig.index, raw

    def _drive_one(self, sig: Signal, entry: dict[str, Any], driver) -> None:
        try:
            self._send(sig, sig.to_raw(float(sig.safe_value or 0)),
                       stop_path=True, driver=driver)
            self._commanded[sig.name] = {"value": sig.safe_value,
                                         "at": time.time(), "by": "stop"}
            entry["result"] = "ok"
        except Exception as e:      # the stop path reports, it never raises
            entry["result"] = f"error: {e}"

    @staticmethod
    def settle(results: list[dict[str, Any]],
               timeout_s: float = SAFE_MODBUS_TIMEOUT_S + 0.2) -> None:
        """Wait, briefly, for the Modbus writes drive_safe() started."""
        deadline = time.monotonic() + timeout_s
        for entry in results:
            t = entry.pop("_thread", None)
            if t is None:
                continue
            t.join(max(0.0, deadline - time.monotonic()))
            if entry["result"] == "pending":
                entry["result"] = ("error: no answer from the device in time; "
                                   "the write may still arrive")

    # ---------------------------------------------------------------- view
    def controller_view(self, *, verify: bool = False) -> dict[str, Any]:
        """Every input and output of the controller, named where the map
        names it. From the status frame; with verify, the inputs are also
        asked over RPC and the comparison is recorded as trust evidence."""
        tel = self._telemetry()
        snap = tel.snapshot()
        fresh = bool(snap.get("fresh"))
        names = {(s.kind, s.index): s for s in self.store.all()
                 if s.on_controller}
        levels = snap.get("trust") or {}
        view: dict[str, Any] = {
            "fresh": fresh, "age_s": snap.get("age_s"),
            "layout": snap.get("layout"),
            "trust": {k: levels.get(CONTROLLER_KINDS[k][4])
                      for k in CONTROLLER_KINDS},
            "checked_against_rpc": None,
        }
        mismatches: list[str] = []
        for kind, (count, _w, digital, _key, trust_key) in (
                CONTROLLER_KINDS.items()):
            rows = []
            rpc_ok = (verify and kind in INPUT_RPC
                      and self._rpc_allowed(INPUT_RPC[kind][1]))
            compared, informative, matched = 0, False, True
            for i in range(count):
                probe = Signal(name="x", kind=kind, index=i)  # type: ignore[arg-type]
                raw = self._frame_raw(probe, snap) if fresh else None
                sig = names.get((kind, i))
                row: dict[str, Any] = {
                    "index": i, "name": sig.name if sig else None,
                    "raw": (None if raw is None else
                            int(raw) if digital else round(raw, 2))}
                if sig is not None and raw is not None:
                    row["value"] = sig.to_value(raw)
                if rpc_ok:
                    try:
                        got = self._rpc_input(probe)
                        row["rpc"] = int(got) if digital else round(got, 2)
                        if raw is not None:
                            same = (int(got) == int(raw) if digital
                                    else abs(got - raw) <= 1.0)
                            compared += 1
                            matched = matched and same
                            informative = informative or got != 0
                            if not same:
                                mismatches.append(f"{kind} {i}")
                    except (RobotError, OSError) as e:
                        row["rpc_error"] = str(e)
                rows.append(row)
            view[kind] = rows
            if compared and snap.get("frame_len"):
                with contextlib.suppress(Exception):
                    tel.trust.compare(snap["frame_len"], trust_key, matched,
                                      informative=informative,
                                      detail=f"{compared} {kind} compared")
        if verify:
            view["checked_against_rpc"] = {"mismatches": mismatches}
        return view
