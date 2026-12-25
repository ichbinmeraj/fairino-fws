"""Runtime capability discovery: probe the controller (read-only) and report
each feature as AVAILABLE, ABSENT, or UNKNOWN.

Probes are getters only, none that move the arm or change configuration.
UNKNOWN is distinct from ABSENT: it means the probe could not reach the
controller, not that the firmware lacks the feature, so require() re-probes on
UNKNOWN rather than reporting a firmware limitation.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from . import firmware as fw
from .driver import (
    ControllerFault,
    NotAsked,
    RobotDriver,
    RobotError,
    TransportError,
    Unreadable,
)

#: The controller answered and said yes.
AVAILABLE = "available"
#: The controller answered and said no. A fact about this firmware.
ABSENT = "absent"
#: Could not ask, or could not read the answer. Not a fact about the firmware.
UNKNOWN = "unknown"

# (feature, method, args). Every entry is a getter with no side effects.
PROBES: tuple[tuple[str, str, tuple], ...] = (
    # A gripper that is not fitted answers the getters with zeros rather
    # than an error, so a gripper command would silently do nothing. The
    # METHOD being absent is still worth knowing. UNMEASURED on hardware.
    ("gripper.position",        "GetGripperCurPosition", ()),
    ("identity.version",        "GetSoftwareVersion", ()),
    ("identity.controller_ip",  "GetControllerIP", ()),
    ("identity.install_angle",  "GetRobotInstallAngle", ()),
    ("identity.slave_hardware", "GetSlaveHardVersion", ()),
    ("identity.slave_firmware", "GetSlaveFirmVersion", ()),
    ("identity.dh_compensation", "GetDHCompensation", ()),

    ("io.digital_in",           "GetDI", (0, 0)),
    ("io.analog_in",            "GetAI", (0, 0)),
    ("io.tool_digital_in",      "GetToolDI", (0, 0)),
    ("io.tool_analog_in",       "GetToolAI", (0, 0)),
    ("io.digital_config",       "GetDIConfig", ()),

    ("frames.tool_number",      "GetActualTCPNum", (0,)),
    ("frames.tool_offset",      "GetTCPOffset", (0,)),
    ("frames.tool_by_id",       "GetToolCoordWithID", (1,)),
    ("frames.wobj_number",      "GetActualWObjNum", (0,)),
    ("frames.wobj_offset",      "GetWObjOffset", (0,)),
    ("frames.flange_pose",      "GetActualToolFlangePose", (0,)),

    ("payload.mass",            "GetTargetPayload", (0,)),
    ("payload.cog",             "GetTargetPayloadCog", (0,)),
    ("payload.by_id",           "GetTargetPayloadWithID", (1,)),

    ("program.state",           "GetProgramState", ()),
    ("program.current_line",    "GetCurrentLine", ()),
    ("program.loaded",          "GetLoadedProgram", ()),

    ("motion.done",             "GetRobotMotionDone", ()),
    ("motion.joint_speeds",     "GetActualJointSpeedsDegree", (0,)),
    ("motion.tcp_speed",        "GetActualTCPCompositeSpeed", (0,)),
    ("motion.joint_config",     "GetRobotCurJointsConfig", (0,)),
    ("motion.default_trans_vel", "GetDefaultTransVel", ()),

    ("safety.joint_limits",     "GetJointSoftLimitDeg", (0,)),
    ("safety.error_code",       "GetRobotErrorCode", ()),

    ("kinematics.forward",      "GetForwardKin", ([0.0] * 6,)),
)

#: What the controller can do that this gateway has no route, no console
#: page and no test for. Said out loud so that nobody takes silence for
#: support. `commands` matches the controller's calls for the area in the
#: command table (fws/protocol/commands.py); where it matches some, they can
#: be sent one by one through the generic command route, as they are and
#: untested. tests/test_capabilities.py holds each entry against the table.
NOT_COVERED: tuple[dict[str, str], ...] = (
    {"area": "conveyor tracking",
     "what": "following parts on a moving belt: belt encoder setup, "
             "detection and tracking moves",
     "commands": r"Conveyor"},
    {"area": "external axes",
     "what": "a positioner, a linear track or another extra servo axis "
             "moved together with the arm",
     "commands": r"ExtAxis|ExAxis|AuxServo|ExtDev"},
    {"area": "welding",
     "what": "arc and laser welding: the welder link, arc start and end, "
             "weaving, seam tracking and wire search",
     "commands": r"\AARC|\AArc|Weld|Weave|WireSearch|LaserSeam"},
    {"area": "vision",
     "what": "a camera that finds the part: calibration against the arm "
             "and taking a position from a picture",
     "commands": r"Camera|Vision"},
    {"area": "palletizing",
     "what": "stacking patterns and layer layouts, which the controller's "
             "own web interface builds",
     "commands": r"Pallet"},
)


def not_covered() -> list[dict]:
    """The list as the API gives it, with how many of the controller's
    calls for each area the command route could send."""
    import re

    from .protocol.commands import COMMANDS
    out = []
    for entry in NOT_COVERED:
        # A composite or local command is not one wire call, and the
        # command route does not send those.
        n = sum(1 for name, c in COMMANDS.items()
                if c.kind == "simple" and re.search(entry["commands"], name))
        out.append({
            "area": entry["area"], "what": entry["what"],
            "in_fws": "no route, no console page and no test",
            "commands_in_table": n,
            "through_the_command_route": (
                f"{n} of the controller's calls for it are in the command "
                f"table, so POST /api/v1/invoke can send them one by one, "
                f"under that route's own rules for a lease and a "
                f"confirmation. They are sent as they are; nothing here "
                f"has tried them on a robot" if n else
                "none of the controller's calls for it are in the command "
                "table; set it up on the controller"),
        })
    return out



@dataclass
class Capability:
    feature: str
    method: str
    state: str
    detail: str = ""

    @property
    def available(self) -> bool:
        """state == AVAILABLE, so UNKNOWN reads False. Use `state` to
        distinguish ABSENT from UNKNOWN."""
        return self.state == AVAILABLE


#: A sweep ends itself once the controller has not answered its calls for
#: this long in a row, from the start of the first that failed to the end of
#: the latest. It is 33 calls on the one controller link, and what it did
#: not ask is asked when it is needed. Longer than the FR20's stall of about
#: 1.22 s every 15 s, during which calls to the controller wait (16 Dec
#: 2026, not understood yet). Shorter than two calls with the short
#: background timeout while the controller takes no connects, which were
#: 0.8 s each on the simulator.
SWEEP_GIVES_UP_AFTER_S = 1.5


class _Sweep:
    """One sweep while it runs: what it read of the fault state at its
    start, and for how long its calls have gone unanswered in a row. A
    probe FWS did not send is neither: it leaves the run as it is."""

    def __init__(self) -> None:
        #: True, False, or None when it could not be read.
        self.faulted: bool | None = None
        self._since: float | None = None
        self._until = 0.0

    def answered(self) -> None:
        """Any answer ends the run: a value, an error code, a fault, also
        an answer that could not be read. The controller is there."""
        self._since = None

    def unanswered(self, started: float) -> None:
        """A call that began at `started` and got no answer."""
        if self._since is None:
            self._since = started
        self._until = time.monotonic()

    @property
    def unanswered_for_s(self) -> float:
        return 0.0 if self._since is None else self._until - self._since


@dataclass
class Capabilities:
    """Probed once at startup, cached, refreshable on demand."""

    driver: RobotDriver
    _map: dict[str, Capability] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    probed_at: float | None = None
    _reprobed_at: dict[str, float] = field(default_factory=dict)
    # An UNKNOWN verdict is retried lazily, at most this often per feature,
    # so a probe that ran while the RPC channel was down does not blank a
    # feature for the rest of the session (the startup sweep once timed out
    # on 29 of 32 features and /robot/state lost its program field for hours).
    REPROBE_INTERVAL_S = 15.0

    def _fault_state(self, sweep: _Sweep | None = None) -> bool | None:
        """True if the controller is in a fault right now, False if it says
        it is not, None if that could not be read: it may be one.

        A driver with no error_code() at all (unit stubs) reads as not
        faulted, and the plain error-code classification applies."""
        read = getattr(self.driver, "error_code", None)
        if read is None:
            return False
        started = time.monotonic()
        try:
            main, sub = read()
        except Unreadable:
            # An answer, though not one to read.
            return None
        except TransportError:
            if sweep is not None:
                sweep.unanswered(started)
            return None
        except Exception:
            return None
        return bool(main) or bool(sub)

    def _probe_one(self, feature: str, method: str, args: tuple,
                   sweep: _Sweep | None = None) -> Capability:
        """Probe one getter, classified into AVAILABLE/ABSENT/UNKNOWN.

        probe() passes its `sweep`, so the whole sweep shares one fault
        read; without it (require()'s re-probe) the fault state is read on
        demand.
        """
        tally = sweep or _Sweep()
        started = time.monotonic()
        try:
            result = self.driver._call(method, *args)
        except ControllerFault as e:
            # The controller raised "no such method": the firmware genuinely
            # lacks it. That holds regardless of fault state, so it stays
            # ABSENT -- a truly missing method faults here, it does not return
            # an error code below.
            tally.answered()
            return Capability(feature, method, ABSENT,
                              str(e).split(": ", 1)[-1][:90])
        except Unreadable as e:
            # It answered and the answer could not be read; says nothing
            # about the firmware either.
            tally.answered()
            return Capability(feature, method, UNKNOWN,
                              f"could not read the answer: {e.why[:80]}")
        except NotAsked as e:
            # Held back by the driver while a program runs or is paused.
            # Nothing was sent, so it is no question left unanswered, and
            # it says nothing about the firmware.
            return Capability(
                feature, method, UNKNOWN,
                f"FWS did not send this probe: "
                f"{str(e).split(': ', 1)[-1][:120]}")
        except TransportError as e:
            # No answer; says nothing about the firmware.
            tally.unanswered(started)
            return Capability(feature, method, UNKNOWN,
                              f"could not ask: {str(e).split(': ', 1)[-1][:80]}")
        except RobotError as e:
            # A refusal or introspection block (an FWS decision, not the
            # controller's); must not read as a firmware limitation.
            return Capability(feature, method, UNKNOWN,
                              f"FWS did not send this probe: {str(e)[:80]}")
        tally.answered()

        code: int | None = None
        if isinstance(result, list) and result:
            code = result[0]
        elif isinstance(result, int):
            code = result
        if code is None:
            # An empty list, None, or a string: unrecognised, so UNKNOWN
            # rather than assumed fine.
            return Capability(feature, method, UNKNOWN,
                              f"unrecognised reply {type(result).__name__}: "
                              f"{str(result)[:60]}")
        if code == 0:
            return Capability(feature, method, AVAILABLE)

        # A non-zero return code is NOT proof of absence. Many getters (the I/O
        # reads, payload, frame-number, position getters) answer error 14
        # purely because the controller is FAULTED; the identical call succeeds
        # once the fault clears. Probing during a fault therefore cannot tell
        # "absent" from "suppressed by the fault" -- record UNKNOWN so a later
        # re-probe settles it, and so require() never tells the operator their
        # firmware is too old when it is merely faulted.
        faulted = sweep.faulted if sweep is not None else self._fault_state()
        if faulted:
            return Capability(feature, method, UNKNOWN,
                              f"returned error {code} while the controller was "
                              f"faulted -- inconclusive; re-probe once cleared")
        if faulted is None:
            # A state nobody could read may be a fault: the same doubt.
            return Capability(feature, method, UNKNOWN,
                              f"returned error {code}, and whether the "
                              f"controller was faulted could not be read -- "
                              f"inconclusive")
        return Capability(feature, method, ABSENT, f"returned error {code}")

    def probe(self, done: threading.Event | None = None
              ) -> dict[str, Capability]:
        """Ask the controller about every feature in PROBES and keep the
        answers.

        `done` is the flag of the app the sweep was started for, set when
        that app ends. Once it is set no further call is made and nothing of
        this sweep is kept: the map and its time stay as they were, and that
        map is what comes back. Half a sweep kept as the map would say the
        rest was never probed.

        A sweep also ends itself, once its calls have gone unanswered in a
        row for SWEEP_GIVES_UP_AFTER_S. That sweep is kept: what it did not
        ask is UNKNOWN and says so, and has() and require() ask again.
        """
        def ended() -> bool:
            return done is not None and done.is_set()

        found: dict[str, Capability] = {}
        if not ended():
            # One fault read for the whole sweep: a probe that runs mid-fault
            # must not poison the cache with false "absent" verdicts.
            sweep = _Sweep()
            sweep.faulted = self._fault_state(sweep)
            for f, m, a in PROBES:
                if ended():
                    break
                silent = sweep.unanswered_for_s
                if silent >= SWEEP_GIVES_UP_AFTER_S:
                    found[f] = Capability(
                        f, m, UNKNOWN, f"not asked: the controller had not "
                                       f"answered for {silent:.1f} s")
                    continue
                found[f] = self._probe_one(f, m, a, sweep)
        with self._lock:
            if ended():
                return dict(self._map)
            self._map = found
            self.probed_at = time.time()
        return found

    def state(self, feature: str) -> str:
        """AVAILABLE, ABSENT or UNKNOWN. Unprobed is UNKNOWN, not ABSENT."""
        with self._lock:
            cap = self._map.get(feature)
        return cap.state if cap else UNKNOWN

    def has(self, feature: str) -> bool:
        """True only when the controller confirmed the feature.
        UNKNOWN reads False -- after one rate-limited re-probe, so a verdict
        taken while the RPC was down can heal; use `state` to check for
        ABSENT."""
        st = self.state(feature)
        if st == UNKNOWN:
            st = self._reprobe_unknown(feature)
        return st == AVAILABLE

    def _reprobe_unknown(self, feature: str) -> str:
        """Retry a probe whose earlier verdict was UNKNOWN, no more often
        than REPROBE_INTERVAL_S per feature. Returns the (possibly new) state."""
        entry = next((p for p in PROBES if p[0] == feature), None)
        if entry is None:
            return UNKNOWN
        now = time.time()
        with self._lock:
            if now - self._reprobed_at.get(feature, 0.0) < self.REPROBE_INTERVAL_S:
                return UNKNOWN
            self._reprobed_at[feature] = now
        cap = self._probe_one(*entry)
        with self._lock:
            self._map[feature] = cap
        return cap.state

    def require(self, feature: str) -> None:
        """Raise unless the feature is confirmed present. On UNKNOWN, re-probe
        rather than reporting a firmware limitation."""
        st = self.state(feature)
        if st == AVAILABLE:
            return

        if st == UNKNOWN:
            entry = next((p for p in PROBES if p[0] == feature), None)
            if entry is None:
                raise RobotError(
                    f"'{feature}' is not a probed capability. FWS cannot say "
                    f"whether this controller supports it.")
            cap = self._probe_one(*entry)
            with self._lock:
                self._map[feature] = cap
            if cap.state == AVAILABLE:
                return
            st = cap.state
        else:
            with self._lock:
                cap = self._map[feature]

        if st == ABSENT:
            raise RobotError(
                f"this controller does not support '{feature}' "
                f"({cap.method}: {cap.detail or 'unavailable'}). "
                f"{self._why_absent(cap.method)} See "
                f"GET /api/v1/capabilities.")
        raise RobotError(
            f"FWS does not know whether this controller supports '{feature}'. "
            f"The probe could not reach it ({cap.method}: {cap.detail}). This "
            f"is NOT evidence the feature is missing -- check the link and "
            f"POST /api/v1/capabilities/refresh.")

    def _why_absent(self, method: str) -> str:
        """What the firmware table says about a call the controller does
        not answer. The probe already settled that it is absent; this only
        adds, where it is known, which release brought it in."""
        version = getattr(self.driver, "firmware", None)
        if version is None:
            return "It is a later-firmware feature."
        if fw.expect(method, version).basis == fw.NOT_YET:
            return (f"It is a later-firmware feature: the vendor's SDK "
                    f"first sends {method} for robot software "
                    f"{fw.introduced_in(method)}, and this controller runs "
                    f"v{version}.")
        return (f"It is a later-firmware feature, or not fitted; this "
                f"controller runs v{version}.")

    def as_dict(self) -> dict:
        with self._lock:
            caps = dict(self._map)
        groups: dict[str, dict] = {}
        for feature, cap in sorted(caps.items()):
            group, _, leaf = feature.partition(".")
            groups.setdefault(group, {})[leaf] = {
                "available": cap.available,
                "state": cap.state,
                "method": cap.method,
                # First robot software release whose vendor SDK sends the
                # call; None when no release does. Context, not a verdict.
                "since": fw.introduced_in(cap.method),
                **({"detail": cap.detail} if cap.detail else {}),
            }
        n = {AVAILABLE: 0, ABSENT: 0, UNKNOWN: 0}
        for c in caps.values():
            n[c.state] = n.get(c.state, 0) + 1
        return {
            "probed_at": self.probed_at,
            "total": len(caps),
            "available": n[AVAILABLE],
            "absent": n[ABSENT],
            "unknown": n[UNKNOWN],
            # Kept for the old shape; sums ABSENT and UNKNOWN (two different
            # things).
            "unavailable": n[ABSENT] + n[UNKNOWN],
            "states": {
                AVAILABLE: "the controller answered and said yes",
                ABSENT: "the controller answered and said no -- a fact about "
                        "this firmware",
                UNKNOWN: "FWS could not ask, or could not read the answer. "
                         "NOT evidence the feature is missing",
            },
            "groups": groups,
            # Not probed: areas this gateway does not handle at all.
            "not_covered": not_covered(),
        }
