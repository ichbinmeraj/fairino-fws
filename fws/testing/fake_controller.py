"""A fake Fairino controller, faithful to the quirks that actually bite.

Lets CI and client developers run against something that behaves like the real
machine (controller software v3.8.5.1) without owning one. Reproduced quirks:

  * StartJOG wire order (ref, nb, dir, vel, acc, max_dis), max_dis a hard bound
  * >270 ms jog start latency
  * position getters return error 14 while faulted, though telemetry keeps flowing
  * port 8083 serves exactly one client
  * file-transfer ports appear ~250 ms after the matching RPC, not before
  * GetDO faults -506; FT_GetForceTorqueRCS requires an argument
  * FT_GetForceTorqueOrigin answers error 3 at every arity
  * the 8083 frame carries joint torque as 1000 times the number
    GetJointTorques answers
  * over CNDE one reading goes out as actual_joint_torque,
    actual_joint_current and joint_driver_torque, as an FR20 on 3.9.8 sent
    it
  * a soft-limit violation latches fault main=1 sub=22 until ResetAllError
  * an unreachable IK target returns error 112; on 3.9.8 and later a target
    beyond reach returns 38, as an FR20 on 3.9.8 did
  * GetForwardKin and GetInverseKinRef answer an integer in a list of
    doubles with fault -501 (the command channel is typed), as an FR20 on
    3.9.8 did
  * LuaUpLoadUpdate compiles and returns only 0 or -1; the real verdict goes to
    the controller log, whose filenames/mtimes do not order it
  * a wedged Lua validator returns -1 at a fixed ~4.09 s

The arm is a real FR arm as the gateway models it (FakeController(arm=...),
the FR5 by default; fws/testing/kinematics.py): the chain from fws/model.py,
the flange, and the active tool. GetForwardKin and GetActualTCPPose answer
for the active tool, GetActualToolFlangePose for the flange, and the joint
ranges are that arm's. What its inverse is measured against (67 answers
from an FR20 on 3.9.8, which it matches) and what is not measured is said
in that module.

It is stricter than the real controller in validating argument counts, and
weaker in that its Lua compiler only recognises a call that is a whole
statement on its own line. It names itself in GetSoftwareVersion's third
field (SIMULATOR_QNX), which a controller fills with its QNX release; the
gateway reads that to say that agreeing with its own simulator proves
nothing about a real arm.

On Linux it acknowledges what it is sent at once, as a socket there does
at the start of a connection. A controller may hold its acknowledgement
back for a while, and a client that writes a request in two parts and waits
for the first to be acknowledged then loses that time in every call. Against
this fake it loses none, so no test here showed it. On an FR20 on 3.9.8
every call took about 0.2 s through a gateway whose socket waited so
(28 Dec 2026); whether that wait is where the time went is not shown. What
this fake does on another operating system was not measured.
tests/test_a_request_is_not_held_for_an_acknowledgement.py has a server
that acknowledges late.

The Lua calls it knows are those measured on the upload check of v3.8.5.1:
the probe of 282 names (fws/protocol/lua_firmware.py), each at the one
argument count the probe gave it, and over that sixteen kept by hand
(LUA_BUILTINS), two of which differ from the probe (lua_builtins_for). A
fake of another build lays the calls measured on an arm with that build
over them and refuses every count the arm was not seen to accept; what
was not measured on that build it answers as v3.8.5.1 does, which is a
guess. The upload check of 3.9.8 runs the script against stub
functions, and a script that uses what a call returns can be refused
there although it is valid (an FR20, 17 Dec 2026). The fake reads the
text and runs nothing: a call through a table or inside an expression it
does not look at, and a script that 3.9.8 refuses for that reason passes
here.

Its joint torque is six fixed numbers on the scale GetJointTorques answers
in. They follow no load and no pose. On an FR20 on 3.9.8 that number was not
N·m at the joint: one unit of it was about 140 N·m (docs/joint-torque.md).
The fake sends the same numbers as the target torque; on that FR20 the
target differed from the actual reading.

Over CNDE it sends `speed_scaling_auto` and `speed_scaling_man`, the two
values the vendor's SDK names as the global speed percentage in automatic
and in manual mode. The automatic-mode value is the speed last given to
SetSpeed as a fraction of 1, and the manual-mode value is 0.2 always. That
is what an FR20 on 3.9.8 sent in automatic mode with no program running:
0.5 at 50 and 1.0 at 100, within a second of the change, and 0.2 at 5, 50
and 100 (docs/field-notes.md). The fake sends the same in manual mode, while
a program runs and as every release that has CNDE, none of which is
measured, and it follows at once. It starts at 100, which is the fake's own
choice: what a controller holds after a restart is not known. A test changes
the speed as a pendant would by setting `state.global_speed_pct`.

A fake of 3.9.8 or later waits up to 0.1 s for a half-close before the first
frame of a connection, so that a client which hangs up at once gets no frame
whatever the machine is doing. Measured on the FR20 on 17 Dec 2026: a client
that half-closed right after connect read 0 bytes, and a receive-only client
got frames at once. How soon the controller sends its first frame was not
measured, so the 0.1 s is the fake's own.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import socket
import socketserver
import struct
import tarfile
import threading
import time
import xmlrpc.client
import xmlrpc.server
from collections.abc import Sequence
from dataclasses import dataclass, field

from .. import firmware as fw
from .. import model as model_mod
from .. import support_matrix
from ..protocol.lua_firmware import LUA_FIRMWARE
from . import kinematics

# How often the fake's own server threads look at its stop flag. This is the
# fake's housekeeping, not controller behaviour: it bounds how long stop()
# takes and how long a stopped fake keeps its ports.
_RPC_POLL_S = 0.02
_ACCEPT_POLL_S = 0.05

# How long a fake that closes on a half-close (3.9.8) waits for one before
# the first frame of a connection. The fake's own choice: when the controller
# sends its first frame was not measured, only that a client which hangs up
# at once gets none.
HANG_UP_WAIT_S = 0.1

# Frame layout for the v3.8.5.1 telemetry frame.
FRAME_LEN = 433
DATA_LEN = 426
JOINTS_OFF = 8
TCP_OFF = 56
TORQUE_OFF = 108
FT_OFF = 184
# The frame carries milli-newton-metres; the RPC reports N·m. The fake emits
# the frame's units so a parser that forgets to divide fails here.
TORQUE_SCALE = 1000.0

# The FR5's soft limits, as GetJointSoftLimitDeg answers on v3.8.5.1. The
# fake answers its own arm's (FakeController(arm=...)); this name stays for
# code that wants the FR5's.
SOFT_LIMITS = list(kinematics.FR5_SOFT_LIMITS)

#: What GetSoftwareVersion reports in its third field (the QNX release on a
#: real controller). The gateway reads it to know it is talking to its own
#: simulator (fws.model.SIMULATOR_QNX).
SIMULATOR_QNX = model_mod.SIMULATOR_QNX
#: What the FR5 this fake models reports there (robot software v3.8.5.1).
REAL_QNX = "V3.8.25-QX"

#: Tool 1's offset until something writes the slot: a 50 mm tool along the
#: flange's z axis. Every other slot starts empty.
DEFAULT_TOOL = [0.0, 0.0, 50.0, 0.0, 0.0, 0.0]

# Jog rate: 0.54 deg/s per 1% velocity.
DEG_PER_SEC_PER_PCT = 0.54
MM_PER_SEC_PER_PCT = 10.0

# ---------------------------------------------------------------- Lua compiler
#
# The calls of the upload validator of v3.8.5.1 that are kept by hand. Names
# map to the accepted arity RANGE (minimum and maximum, optional parameters
# between). Only the arity is used; neither the fake nor the controller
# type-checks. Every other name the fake knows comes from the upload-check
# probe (fws/protocol/lua_firmware.py), at the one count the probe gave it:
# see lua_builtins_for, which lays this table over the probe.
#
#   MoveL     32 and 33 accepted, 34 rejected
#   WaitMs    1 accepted; 0 and 4 rejected
#   FT_Control  exactly 24 (manual says 21)
#   FT_Guard    exactly 26        FT_Click  exactly 6
#   PrintMsg  absent (documented in the manual, not on this firmware)
LUA_BUILTINS: dict[str, tuple[int, int]] = {
    "WaitMs": (1, 1),
    # PROBED on v3.8.5.1 at arity 29 (protocol/lua_firmware.py). It was
    # missing here, so the fake answered "attempt to call global MoveJ (a
    # nil value)" for a function the firmware really has.
    "MoveJ": (29, 29),
    # PROBED present at these arities (protocol/lua_firmware.py).
    "LoadTPD": (1, 1),
    "MoveTPD": (3, 3),
    "MoveL": (32, 33),
    "PTP": (1, 20),
    "SetDO": (2, 4),
    # Probed present at these arities on v3.8.5.1 (protocol/lua_firmware.py).
    # They were missing from this table, so the fake reported a nil value for
    # analog and tool IO the firmware really has -- which is exactly the
    # false alarm the MoveJ note below describes.
    "SetAO": (2, 3),
    "SetToolDO": (2, 4),
    "SetToolAO": (2, 3),
    "FT_Control": (24, 24),
    "FT_Guard": (26, 26),
    "FT_Click": (6, 6),
    # Present, but every call fails its point-name lookup on a cell with no
    # taught points (that is not the same as absent).
    "Lin": (11, 11),
    "ARC": (1, 40),
    "Circle": (1, 40),
}
LUA_NEEDS_A_TAUGHT_POINT = frozenset({"Lin", "ARC", "Circle"})
#: The build whose own upload check LUA_BUILTINS was measured on, and whose
#: upload-check probe is fws/protocol/lua_firmware.py.
LUA_BUILTINS_BUILD = "3.8.5.1"
#: A call that is there, with no argument count known to compile: the probe
#: gave it the manual's count, that was refused, and no other was tried. No
#: call has -1 arguments, so the fake refuses every count of it.
LUA_NO_COUNT_KNOWN = (-1, -1)


def _lua_probe() -> dict:
    return LUA_FIRMWARE["v" + LUA_BUILTINS_BUILD]


def lua_builtins_for(software_version: str) -> dict[str, tuple[int, int]]:
    """The upload check's table for a fake of one robot software build:
    each call it knows, with the lowest and the highest argument count it
    takes.

    v3.8.5.1 is what was measured on that build's own check. The probe
    (fws/protocol/lua_firmware.py) uploaded one line per name, at the
    count of FAIRINO's manual, or with one argument where the manual has
    no count:

    - a name that compiled is taken at that count and at no other;
    - a name that answered "failed to query the database" (the name it
      was given is not taught) is kept at that count as well, and
      answers the same here (lua_needs_a_taught_point_for);
    - a name that was refused for its count is there and passes at no
      count (LUA_NO_COUNT_KNOWN);
    - a name the probe found missing, or never asked, is "a nil value".

    LUA_BUILTINS, kept by hand, lies over all of that. It has what one
    count per name cannot give: MoveL with 32 and 33 accepted and 34
    refused, WaitMs with 1 accepted and 0 and 4 refused. Where its other
    ranges come from is not recorded. Two of its sixteen differ from the
    probe: PTP compiles here with 1 to 20 arguments, where the probe's
    PTP failed its lookup, and Circle takes up to 40 and waits for a
    taught point, where the probe compiled it with 51.

    For another build, the calls measured on an arm with that build
    (fws/support_matrix.py, LUA_CALLS) are laid over it: such a call is
    taken from the lowest to the highest count the arm accepted, and at
    no other. A count that nobody gave the arm is refused here, though
    nothing is known about it there; a program that passes is then one
    with measured counts.

    What was not measured on that build stays as v3.8.5.1 has it, a call
    that is "a nil value" there included. That is a guess: nobody asked
    that build's check. A build with nothing measured gets the whole
    table of v3.8.5.1 for the same reason.
    """
    table: dict[str, tuple[int, int]] = {}
    for name, found in _lua_probe().items():
        if found.status == "wrong_arity":
            table[name] = LUA_NO_COUNT_KNOWN
        elif found.present:
            table[name] = (found.probed_arity, found.probed_arity)
    table.update(LUA_BUILTINS)
    version = fw.FirmwareVersion.parse(software_version)
    if version is None or str(version) == LUA_BUILTINS_BUILD:
        return table
    for name, call in (support_matrix.lua_calls(version) or {}).items():
        table[name] = (min(call.accepted), max(call.accepted))
    return table


def lua_needs_a_taught_point_for(software_version: str) -> set[str]:
    """The calls that answer "failed to query the database" on a fake of
    one robot software build: those that answered so in the probe of
    v3.8.5.1, and the three kept by hand. A call that an arm of that
    build took (LUA_CALLS) is not among them."""
    names = {name for name, found in _lua_probe().items()
             if found.status == "present_other" and name not in LUA_BUILTINS}
    names |= LUA_NEEDS_A_TAUGHT_POINT
    version = fw.FirmwareVersion.parse(software_version)
    if version is not None and str(version) != LUA_BUILTINS_BUILD:
        names -= set(support_matrix.lua_calls(version) or {})
    return names

# A call that is a whole statement (see the module docstring's stated weakness).
LUA_CALL = re.compile(r"^([A-Za-z_]\w*)\s*\((.*)\)\s*;?\Z")

# `type(Name) == "function"` -- the program checking for an optional call
# before making it. Such a name is never an "attempt to call a nil value".
LUA_TYPE_GUARD = re.compile(
    r'type\s*\(\s*([A-Za-z_]\w*)\s*\)\s*==\s*[\'"]function[\'"]')

# A function DEFINED in the uploaded file. The controller compiles the whole
# chunk, so a call to a function the program itself defines is fine at any
# arity; without this the fake rejected `local function log(...)` programs
# that v3.8.5.1 verifiably compiles (same class of gap as MoveJ above).
#
# Anywhere on a line, not only at its start: a program that an FR20 on 3.9.8
# loaded and ran has `if MODE == 9 then local function job()`, and the fake
# called `job()` "a nil value". A field of a table (`t.job = function`) does
# not define the bare name. The fake keeps no scopes: a function defined
# anywhere in the file may be called anywhere in it.
LUA_LOCAL_DEF = re.compile(
    r"\bfunction\s+([A-Za-z_]\w*)\s*[(.:]"
    r"|(?<![.:\w])([A-Za-z_]\w*)\s*=\s*function\b")

# A wedged validator answers at a fixed ~4.09 s (the retry cycle on a dead web
# socket, not a validation result).
WEDGED_VALIDATOR_SECONDS = 4.09


def _lua_log_line(payload: str, seq: int) -> str:
    """One log line in the controller's own shape: the compiler's answer wrapped
    in "/f/b ... /b/f" framing and named PointTableUpdateLuaResult."""
    return (f"2015-01-06 09:58:{seq % 60:02d}.449 INFO RcvCmdThread_Web rcv "
            f"cmd is /f/bIII{seq}III845III142III"
            f"PointTableUpdateLuaResult('{payload}')III/b/f")


def _split_lua_args(text: str) -> list[str]:
    """Top-level comma split, so `MoveL({1,2})` counts as one argument."""
    if not text.strip():
        return []
    args, depth, current = [], 0, ""
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            args.append(current)
            current = ""
            continue
        current += ch
    args.append(current)
    return args


class Fault(xmlrpc.client.Fault):
    """An XML-RPC fault, as the controller raises them.

    Must subclass xmlrpc.client.Fault: SimpleXMLRPCServer wraps any other
    exception as generic fault code 1, which would hide the very codes a
    client needs to distinguish (-502 wrong arity, -506 no such method).
    """

    def __init__(self, code: int, message: str):
        super().__init__(code, message)

    @property
    def code(self) -> int:
        return self.faultCode


class _Handler(xmlrpc.server.SimpleXMLRPCRequestHandler):
    """Answers a request with an HTTP status where a test asked for one
    (FakeController.answer_with_http). That is done before the call is
    looked up, so it is not carried out."""

    def decode_request_content(self, data):
        data = super().decode_request_content(data)
        if data is None:
            return None                      # the library has answered
        ask = self.server.http_answer_for
        answer = ask(data) if ask is not None else None
        if answer is None:
            return data
        status, reason, body = answer
        self.send_response(status, reason)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return None


class _Server(socketserver.ThreadingMixIn, xmlrpc.server.SimpleXMLRPCServer):
    """Reports unknown methods as fault -506, the way the controller does (FWS
    relies on that code to tell a missing method from a failed call).

    THREADED, and it matters. Single-threaded, every caller queued behind the
    one in front: a client with several components reading state -- a gateway
    plus the application on top of it -- could push a request past its own
    socket timeout and read the delay as a controller that had gone away. The
    real controller does not make the whole world wait its turn, and neither
    should a fake that people test against. Callers that must not overlap are
    serialised by the driver's own lock, where that belongs.
    """

    daemon_threads = True
    # The default listen backlog is 5. A client with several components
    # reading state can have more than that in flight at once, and a refused
    # connection is indistinguishable from a controller that has gone away --
    # so a fake with a short queue teaches its users to expect failures the
    # real machine does not produce.
    request_queue_size = 128
    #: Set by the fake. Given a request's body, it says whether that
    #: request is answered with an HTTP status, as (status, reason), or
    #: None for the usual answer.
    http_answer_for = None

    def _dispatch(self, method, params):
        func = self.funcs.get(method)
        if func is None:
            raise Fault(-506, f"Method '{method}' not defined")
        return func(*params)


@dataclass
class RobotState:
    joints: list[float] = field(
        default_factory=lambda: [0.0, -90.0, 90.0, -90.0, -90.0, 0.0])
    ft: list[float] = field(
        default_factory=lambda: [0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    enabled: bool = False
    manual_mode: bool = True
    #: The global speed in percent: what SetSpeed last took, or what a test
    #: set as a pendant would. Goes out over CNDE (module docstring).
    global_speed_pct: float = 100.0
    drag_teach: bool = False
    error_main: int = 0
    error_sub: int = 0
    program_state: int = 1
    loaded_program: str = ""
    payload_kg: float = 0.0
    payload_cog: list[float] = field(
        default_factory=lambda: [0.0, 0.0, 0.0])
    # The force sensor's own payload compensation, deliberately separate from
    # payload_kg (the two can disagree on real hardware).
    ft_payload_kg: float = 0.0
    ft_payload_cog: list[float] = field(
        default_factory=lambda: [0.0, 0.0, 0.0])
    ft_active: bool = True
    # What FT_SetZero took as zero, and a weight hung on the tool (kg).
    ft_bias: list[float] = field(
        default_factory=lambda: [0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    ft_hung_kg: float = 0.0

    def ft_reading(self) -> list[float]:
        """The force reading as the controller reports it: what set_force
        put there, plus a hung weight, less what FT_SetZero took as zero.

        Not a model of a sensor. A hung weight pulls along -Z of the
        reading whatever the wrist's pose or the reference frame, with no
        torque and no noise, and the sensor payload changes nothing. On a
        real arm the weight's direction turns with the wrist in the tool
        frame."""
        raw = list(self.ft)
        raw[2] -= self.ft_hung_kg * 9.80665
        return [r - b for r, b in zip(raw, self.ft_bias, strict=True)]

    # joint_torque, below: as GetJointTorques answers it. The manual calls
    # that N·m; docs/joint-torque.md has what was measured. The 8083 frame
    # carries these x1000; see Telemetry.TORQUE_SCALE.
    joint_speed: list[float] = field(
        default_factory=lambda: [0.0] * 6)
    tcp_speed: list[float] = field(
        default_factory=lambda: [0.0] * 6)
    joint_torque: list[float] = field(
        default_factory=lambda: [-0.021, -0.529, -0.213, -0.0298, -0.0013,
                                 -0.0070])
    wobj_num: int = 0
    # The active tool. On the FR20 (3.8.1.1) writing a tool slot also made
    # it the active tool, so SetToolCoord below does the same.
    tool_num: int = 1
    # SoftwareUpgrade progress: 0 idle, 1-100 percent, negative a failure.
    software_upgrade_state: int = 0
    # Configurable inputs CI0-CI7: function codes, 0 = none.
    ci_config: list = field(default_factory=lambda: [0] * 8)
    # Power-up auto-load (LoadDefaultProgConfig): flag, program name.
    auto_load: tuple = (0, "/root/robot/test.lua")
    tool_frames: dict = field(default_factory=dict)
    work_frames: dict = field(default_factory=dict)
    di: dict = field(default_factory=dict)
    do: dict = field(default_factory=dict)
    tool_do: dict = field(default_factory=dict)
    ai: dict = field(default_factory=dict)
    ao: dict = field(default_factory=dict)
    # The rest of the tool-flange I/O: 2 DI, 1 AI, 1 AO.
    tool_di: dict = field(default_factory=dict)
    tool_ai: dict = field(default_factory=dict)
    tool_ao: dict = field(default_factory=dict)
    # Controller system variables, 1..20. See SetSysVarValue.
    sysvars: dict = field(default_factory=dict)
    # The line the loaded program is executing; 0 when nothing is running.
    current_line: int = 0
    moving: bool = False
    # The E-stop button, as the status frame reports it.
    estop: bool = False

    @property
    def faulted(self) -> bool:
        return self.error_main != 0 or self.error_sub != 0

    #: The arm this state moves (kinematics.arm); FakeController sets it.
    sim: kinematics.SimArm = field(default_factory=lambda: kinematics.arm())

    def tool_offset(self, tool_id: int | None = None) -> list[float]:
        """A tool slot's offset from the flange, the active one by default."""
        tid = self.tool_num if tool_id is None else int(tool_id)
        if tid in self.tool_frames:
            return list(self.tool_frames[tid])
        return list(DEFAULT_TOOL) if tid == 1 else [0.0] * 6

    def flange(self, joints: Sequence[float] | None = None) -> list[float]:
        """The flange pose for `joints` (the arm's own by default)."""
        q = self.joints if joints is None else joints
        return [round(v, 4) + 0.0 for v in self.sim.flange(list(q))]

    def tcp(self, joints: Sequence[float] | None = None) -> list[float]:
        """The active tool's point for `joints` (the arm's own by default),
        as GetActualTCPPose and GetForwardKin report it."""
        q = self.joints if joints is None else joints
        return self.sim.forward(list(q), self.tool_offset())

    def solve(self, pose: Sequence[float],
              reference: Sequence[float] | None = None) -> list[float]:
        """Joints that put the active tool at `pose`, nearest `reference`
        (the arm's own joints by default). Raises kinematics.Unreachable."""
        ref = self.joints if reference is None else reference
        return self.sim.inverse(list(pose), list(ref), self.tool_offset())


class FakeController:
    """Serves XML-RPC, an 8083 telemetry stream, and file transfer."""

    # Writing a tool slot also makes it the active tool, as seen on the
    # FR20 (robot software 3.8.1.1). A test may set this False.
    tool_write_activates = True

    def __init__(self, host: str = "127.0.0.1", *,
                 jog_start_latency_s: float = 0.30,
                 transfer_port_delay_s: float = 0.25,
                 stream_hz: float = 10.0,
                 software_version: str = "v3.8.5.1",
                 frame_len: int = FRAME_LEN,
                 counter_step: int = 1,
                 report_mode: bool = True,
                 has_comms_watchdog: bool = True,
                 closes_on_half_close: bool = False,
                 has_cnde: bool = False,
                 arm: str = "fr5"):
        self.host = host
        #: The arm this controller moves: the gateway's own chain for that
        #: model (fws.testing.kinematics.arm). "fr5" by default; any model
        #: fws.arm_reference has lengths for.
        self.arm = kinematics.arm(arm)
        #: GetSoftwareVersion's third field. SIMULATOR_QNX tells the gateway
        #: it is talking to its own simulator; a test that makes the fake
        #: stand in for a real controller sets a controller's (REAL_QNX).
        self.qnx = SIMULATOR_QNX
        #: The CNDE status channel (TCP 20005), robot software 3.9.5 and
        #: later. for_release() sets it. See _serve_cnde for how faithful
        #: the fake is.
        self.has_cnde = has_cnde
        #: CNDE names this fake refuses with NOT_FOUND, to model a release
        #: that predates some of them.
        self.cnde_unknown: set[str] = set()
        #: Every CNDE output config received, as (period_ms, [names]).
        self.cnde_configs: list[tuple[int, list[str]]] = []
        self.cnde_clients = 0
        #: How many CNDE connections were taken so far, the closed ones too.
        self.cnde_served = 0
        #: Connections up to this number send no more frames and stay open
        #: (cnde_go_silent).
        self.cnde_silent_up_to = 0
        #: Set: a connection is closed right after its feed was started, as
        #: a feed that keeps ending would be. Not seen on a controller.
        self.cnde_ends_after_start = False
        #: Cleared: a connection made from then on is taken and gets no
        #: answer to anything, as from a server that has stalled. Not seen
        #: on a controller.
        self.cnde_answers = True
        #: GetTLSEnableState's answer on 4.0 and later.
        self.tls_enabled = False
        # 433 is the v3.8.5.1 frame; 429 is the v3.8.1.1 one (the same
        # fields, ending four bytes earlier).
        self.frame_len = frame_len
        # How much the frame counter goes up per frame. Not every firmware
        # counts by one.
        self.counter_step = counter_step
        # False models a firmware whose mode byte never changes, which is
        # what a reader must NOT mistake for "always automatic".
        self.report_mode = report_mode
        # The controller's own stop when a port goes quiet
        # (SetRobotStopOnComDisc). Whether a given firmware has it is not
        # known until it is asked, so the fake can be built without it.
        self.has_comms_watchdog = has_comms_watchdog
        #: Robot software 3.9.8 closes the 8083 stream when the client
        #: half-closes its send side (measured on the FR20, 17 Dec 2026).
        #: Older releases tolerated it. for_release() sets this from 3.9.8.
        self.closes_on_half_close = closes_on_half_close
        #: The tool table after the FR20's upgrade to 3.9.8: slots read zero
        #: by number, the active tool keeps its offset.
        self.tool_table_reset = False
        self.comms_watchdog: dict[int, tuple[int, int]] = {}
        self.output_reset_on_stop = False
        self.comms_loss_stops = 0
        self.jog_start_latency_s = jog_start_latency_s
        self.transfer_port_delay_s = transfer_port_delay_s
        self.stream_period = 1.0 / stream_hz
        self.software_version = software_version

        self.state = RobotState(sim=self.arm)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._transfer_threads: list[threading.Thread] = []

        self.calls: list[tuple[str, tuple]] = []      # for assertions in tests
        # Test switches: a load the controller answers 0 to but does not
        # take, and a start it answers 0 to but does not run.
        self.program_load_keeps: str | None = None
        self.program_run_does_nothing = False
        #: (main, sub): a started program is seen running, then the
        #: controller faults and nothing moves. OBSERVED on the FR20 for a
        #: replay: 1/12 about 0.7 s after ProgramRun.
        self.program_run_faults: tuple[int, int] | None = None
        self.program_run_faults_after_s = 0.3
        #: (main, sub) latched when a recording is started or closed.
        self.tpd_start_faults: tuple[int, int] | None = None
        self.tpd_stop_faults: tuple[int, int] | None = None
        self.tpd_recording: str | None = None
        self.tpd_files: set[str] = set()
        self.tpd_starts: dict[str, list[float]] = {}
        self.tpd_start_shift_deg = 0.0
        # Per-method one-shot failure injection; see fail_once().
        self._fail_next: dict[str, int] = {}
        self._fail_with: dict[str, tuple[int, str]] = {}
        #: The name of each call that fail_once() refused, in their order.
        self.refused: list[str] = []
        # Methods that wait before they answer; see answer_late().
        self._late: dict[str, tuple[float, bool]] = {}
        #: How many requests are waiting that way now.
        self.unanswered = 0
        # Calls that are answered with an HTTP status and not carried out;
        # see answer_with_http().
        self._http_next: dict[str, int] = {}
        self._http_with: dict[str, tuple[int, str, bytes]] = {}
        #: (method, status) of every call that was answered that way, in
        #: the order they came.
        self.http_answers: list[tuple[str, int]] = []
        self.shut_down = False                       # ShutDownRobotOS reached
        self._corrupt_frames = 0                     # corrupt_next_frame()
        self.gripper_position = 0                    # MoveGripper
        # A part between the jaws: closing stops at this position instead of
        # the commanded one. None = nothing in the gripper. See hold_part().
        self.gripper_part_at: int | None = None
        self._frame_counter = 0
        self._stream_client_connected = False
        #: Every status connection that is open now, 8083 and CNDE, for
        #: drop_status_clients().
        self._status_conns: set[socket.socket] = set()
        self._status_conns_lock = threading.Lock()
        self._pending_upload: str | None = None
        self._pending_download: bytes | None = None
        self.files: dict[str, bytes] = {}
        self.point_tables: dict[str, bytes] = {}
        self.backups: dict[str, bytes] = {}
        self.active_point_table: str | None = None
        self._prepared_backup: str | None = None
        self._pending_upload_kind = "lua"
        self._pending_upload_store = "files"
        self._pending_download_header = 46

        # -- open-protocol device Lua (fileType 11), kept apart from plain
        # Lua so a client that routes by type wrongly fails a test.
        self.open_luas: dict[str, bytes] = {}
        # -- software upgrade packages (fileType 1 upload) and what
        # SoftwareUpgrade turns this fake into. upgrade_fails, if set, is the
        # negative state it ends in (-2 checksum, -4 unpack, ...).
        self.upgrade_packages: dict[str, bytes] = {}
        self.upgrade_to: str | None = None
        self.upgrade_fails: int | None = None

        # -- the Lua compiler and the log it answers on ------------------
        self.lua_builtins = lua_builtins_for(software_version)
        self.lua_needs_a_taught_point = lua_needs_a_taught_point_for(
            software_version)
        # Verdicts from the current run, in order, as log lines.
        self.lua_log: list[str] = []
        # Verdicts from an earlier run, in a log file whose name and mtime both
        # look newer than the live one. Seeded on purpose: a client that picks
        # the log file by filename or mtime gets these, about the wrong program.
        self.stale_lua_log: list[str] = [
            _lua_log_line("success", 41),
            _lua_log_line(
                "lua_name:/fruser/legacy_demo.lua---line_num:7---error_info: "
                "attempt to call global PrintMsg (a nil value)", 42),
        ]
        self.rblog_fetches = 0
        self.lua_validator_wedged = False
        self.wedge_delay_s = WEDGED_VALIDATOR_SECONDS
        self._lua_seq = 1000
        # Which header width a point-table download is framed with. The two
        # vendor parsers disagree, so this is a knob, not a fact. See
        # fws/files_wire.py.
        self.point_table_download_header = 46

        self._rpc = _Server((host, 0), requestHandler=_Handler,
                            allow_none=True, logRequests=False)
        self._rpc.http_answer_for = self._http_answer_for
        self.rpc_port = self._rpc.server_address[1]
        self._register()

        self._stream_sock = socket.socket()
        self._stream_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._stream_sock.bind((host, 0))
        self._stream_sock.listen(4)
        self._stream_sock.settimeout(_ACCEPT_POLL_S)
        self.stream_port = self._stream_sock.getsockname()[1]

        self._cnde_sock = socket.socket()
        self._cnde_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._cnde_sock.bind((host, 0))
        self._cnde_sock.listen(8)
        self._cnde_sock.settimeout(_ACCEPT_POLL_S)
        self.cnde_port = self._cnde_sock.getsockname()[1]

        # Persistent transfer listeners on ephemeral ports.
        #
        # Fidelity gap: the real controller does not listen on 20010/20011
        # until FileUpload/FileDownload is called (the port appears ~250 ms
        # later), so a client must retry the connect. The fake keeps them bound
        # throughout, because a client cannot discover an ephemeral port that
        # does not exist yet.
        self._xfer_up = socket.socket()
        self._xfer_up.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._xfer_up.bind((host, 0))
        self._xfer_up.listen(2)
        self._xfer_up.settimeout(_ACCEPT_POLL_S)
        self._xfer_up_port = self._xfer_up.getsockname()[1]

        self._xfer_down = socket.socket()
        self._xfer_down.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._xfer_down.bind((host, 0))
        self._xfer_down.listen(2)
        self._xfer_down.settimeout(_ACCEPT_POLL_S)
        self._xfer_down_port = self._xfer_down.getsockname()[1]

    # ------------------------------------------------------------- lifecycle
    def __enter__(self) -> FakeController:
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    def start(self) -> None:
        for target in (self._serve_rpc, self._serve_stream,
                       self._serve_cnde):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        """End the fake: when this returns, the threads start() made have
        ended and the ports are free."""
        self._stop.set()
        if self._threads:
            # shutdown() waits for serve_forever() to end: for good, on a
            # fake that was never started.
            self._rpc.shutdown()
        self._rpc.server_close()
        listeners = (self._stream_sock, self._cnde_sock, self._xfer_up,
                     self._xfer_down)
        for sock in listeners:
            # Closing a listening socket does not wake a thread waiting in
            # accept() on it. Shutting it down does, at once, on Linux;
            # elsewhere the listener's timeout brings the thread back.
            with contextlib.suppress(OSError, AttributeError):
                sock.shutdown(socket.SHUT_RDWR)
        me = threading.current_thread()
        for t in self._threads:
            if t is not me:
                t.join(timeout=1.0)
        # One that waits for a file comes back as fast as the others. One
        # in the middle of a transfer is not waited for.
        for t in self._transfer_threads:
            if t is not me:
                t.join(timeout=2 * _ACCEPT_POLL_S)
        for sock in listeners:
            with contextlib.suppress(OSError, AttributeError):
                sock.close()

    def _serve_rpc(self) -> None:
        # The default poll is 0.5 s, and shutdown() waits for it to end.
        self._rpc.serve_forever(poll_interval=_RPC_POLL_S)

    def _accept(self, sock: socket.socket) -> socket.socket | None:
        """The next connection on one of the fake's listeners, or None once
        the fake is stopping. A thread left waiting in accept() keeps its
        port bound after the socket is closed, until the next connection."""
        while not self._stop.is_set():
            try:
                return sock.accept()[0]
            except TimeoutError:
                continue
            except OSError:
                return None
        return None

    # ---------------------------------------------------------------- helpers
    @classmethod
    def for_release(cls, software_version: str, **kw) -> FakeController:
        """A fake of one robot software release, with the status frame that
        release sends: 429 bytes on 3.8.1.x, 433 on 3.8.5.x, and the 657 of
        the V3.9.0 manual from 3.9.0 (documented, not seen on site).

        Its upload check takes the Lua calls measured on an arm with that
        release, where there are any (lua_builtins_for). That goes by the
        release the fake is made with: a fake that is upgraded while it
        runs keeps the check it had."""
        v = fw.FirmwareVersion.parse(software_version)
        parts = v.parts if v is not None else ()
        if parts >= (3, 9, 0):
            frame_len = 657
        elif parts[:3] == (3, 8, 1):
            frame_len = 429
        else:
            frame_len = FRAME_LEN
        kw.setdefault("frame_len", frame_len)
        kw.setdefault("closes_on_half_close", parts >= (3, 9, 8))
        kw.setdefault("has_cnde", parts >= (3, 9, 5))
        return cls(software_version=software_version, **kw)

    def _unreachable_code(self, exc: Exception) -> int:
        """The code an inverse answers when no joints reach the pose. An
        FR20 on 3.9.8 answered 38 for a target beyond reach and 112 for one
        too close to its base (tests/data/fr20_ikref_398.json, one row
        each); older software is taken to answer 112 for both."""
        if (isinstance(exc, kinematics.BeyondReach)
                and not self._before((3, 9, 8))):
            return 38
        return 112

    def _before(self, release: tuple[int, ...]) -> bool:
        """True when this fake's software is older than `release`."""
        try:
            v = fw.FirmwareVersion.parse(self.software_version)
        except Exception:
            return False
        return v is not None and v.parts < release

    def _loads_by_name(self) -> bool:
        """3.9.7 and later: ProgramLoad takes a name, not a path."""
        try:
            v = fw.FirmwareVersion.parse(self.software_version)
        except Exception:
            return False
        return v is not None and v.parts >= (3, 9, 7)

    def _record(self, name: str, *args) -> None:
        with self._lock:
            self.calls.append((name, args))
    def fail_once(self, method: str, code: int = -1, message: str = "",
                  times: int = 1) -> None:
        """Make the next `times` calls to `method` fail, then behave normally.

        For testing what a client does when ONE thing goes wrong -- which is
        the interesting case, and the one that is otherwise hard to reach. A
        controller that refuses one command often honours the next, so code
        that abandons a sequence at the first error is a real defect and this
        is how you catch it.

        `times` matters more than it looks: anything polling the controller in
        the background -- a gateway's own health loop, a telemetry reader --
        can consume a single injected failure before the call under test ever
        happens, and the test then passes for the wrong reason. Raise it when
        the method is one somebody else also calls.

        Such a call is not in `calls`: it is refused before the method is
        looked at, and `calls` holds what a method noted of itself. `refused`
        lists each one by its name. (This said until January 2027 that the
        call is recorded before it fails. It was, while the refusal was
        made where calls are noted. Since it moved in front of every
        method, so that it reaches the ones that note nothing, it is not.)
        """
        with self._lock:
            self._fail_next[method] = self._fail_next.get(method, 0) + int(times)
            self._fail_with[method] = (code, message or f"{method} refused")

    def answer_late(self, method: str, seconds: float, *,
                    only_while_running: bool = False) -> None:
        """From now on `method` is answered `seconds` after it was asked.
        0 ends that.

        OBSERVED on an FR20 on robot software 3.9.8 (25 Dec 2026): while a
        program ran, GetTargetPayload and GetTargetPayloadCog were answered
        after 2 to 5 s, or not within the 5 s the caller waited. With no
        program running they were answered in under 0.5 s.
        `only_while_running` is that: the wait is made only while
        `state.program_state` is 2, looked at when the request arrives.

        The request is taken at once and its answer is what waits, as on
        the controller: the caller connects, sends, and reads nothing.
        What the controller does with another connection meanwhile is not
        measured, beyond this: a ProgramStop sent right after one such read
        had timed out was carried out. This fake answers other connections
        at once.

        A command that is answered late is carried out late too: the fake
        waits first and carries it out when its answer goes, so a caller
        that gave up waiting finds it done a moment afterwards. What a
        controller has done with a command by the time it answers late is
        not measured.

        A request that is waiting when the fake stops is answered then.
        `unanswered` says how many are waiting now.
        """
        with self._lock:
            if seconds > 0:
                self._late[method] = (float(seconds), only_while_running)
            else:
                self._late.pop(method, None)

    def answer_with_http(self, method: str, status: int = 408,
                         reason: str = "Request Timeout", *,
                         times: int = 1, body: bytes = b"") -> None:
        """The next `times` calls to `method` are answered with this HTTP
        status, and with `body` behind it where a test gives one, and are
        not carried out. `times=0` ends that.

        OBSERVED on an FR20 on robot software 3.9.8. 26 Dec 2026: a
        ProgramLoad sent right after a program upload was answered "HTTP
        408 Request Timeout" by the controller's own server. Three seconds
        later the controller still reported the program that had been
        loaded before, and the same load sent again was taken. Three days
        before, a load and the read after it had been answered the same
        way. 28 Dec 2026: two questions of a path check
        (GetJointSoftLimitDeg, GetInverseKin) and a ProgramRun.

        Not known: why the controller answered so, how long it took to,
        what the answer held besides its status line, how often it
        happens, and whether a call that is answered so is ever carried
        out. This fake answers at once, with an empty body, and never
        carries the call out: that is what was seen of the load of 26 Dec,
        and it is not known of the others.

        Such a call is not in `calls`, and neither fail_once() nor
        answer_late() reaches it: it is answered before it is looked up.
        `http_answers` lists each one.

        `body` goes out with its length in a Content-Length header. What a
        controller sent with such a status is not on record (see "Not
        known"), so a body given here is made up by the test that gives
        it, and shows what the gateway does with one and nothing about a
        controller.
        """
        with self._lock:
            if times > 0:
                self._http_next[method] = int(times)
                self._http_with[method] = (int(status), str(reason),
                                           bytes(body))
            else:
                self._http_next.pop(method, None)

    def _http_answer_for(self, body: bytes) -> tuple[int, str, bytes] | None:
        """The HTTP status this request is answered with, and what is sent
        behind it, where answer_with_http() asked for one. Counts it."""
        if not self._http_next:
            return None             # as a rule: no request is read twice
        try:
            _params, method = xmlrpc.client.loads(body)
        except Exception:
            return None             # the library says what is wrong with it
        with self._lock:
            left = self._http_next.get(method, 0)
            if not left:
                return None
            if left > 1:
                self._http_next[method] = left - 1
            else:
                del self._http_next[method]
            answer = self._http_with[method]
            self.http_answers.append((method, answer[0]))
        return answer

    def _blind(self) -> bool:
        """True when position getters should refuse. [PN 3.4]

        Error 14 arrives as a RETURN VALUE ([14, ...]), not as an XML-RPC
        fault -- that is how FWS observed it on the real controller, and a
        client distinguishing the two would break against a fake that raised.
        """
        return self.state.faulted

    def latch_fault(self, main: int, sub: int) -> None:
        with self._lock:
            self.state.error_main = main
            self.state.error_sub = sub
            self.state.moving = False
            # What the controller's own log says, as rblog.tar.gz carries it.
            self.lua_log.append(f"[FATAL] fake controller: fault {main}/{sub}")

    # ------------------------------------------------------- scenario API
    # The STABLE surface for tests outside this package. Everything else on
    # this class is an implementation detail that may change with the
    # protocol work; these five names will not, because a customer's CI
    # suite is allowed to depend on them. See fws/testing/harness.py.

    def trip_fault(self, main: int = 1, sub: int = 22) -> None:
        """Put the controller into a fault, the way the arm does.

        While faulted, many getters answer `error 14` as a RETURN VALUE
        rather than raising -- the behaviour that makes 'absent' and
        'suppressed by a fault' indistinguishable, so it is worth testing.
        """
        self.latch_fault(main, sub)

    def clear_fault(self) -> None:
        """Clear the latched fault. The getters start answering again."""
        self.latch_fault(0, 0)

    def set_joints(self, joints: Sequence[float]) -> None:
        """Place the arm. Six degrees; the TCP follows through forward
        kinematics, so telemetry and the position getters stay consistent."""
        vals = [float(j) for j in joints]
        if len(vals) != 6:
            raise ValueError(f"six joint angles required, got {len(vals)}")
        with self._lock:
            self.state.joints = vals

    def set_force(self, ft: Sequence[float]) -> None:
        """Set the wrist force/torque reading: [fx, fy, fz, tx, ty, tz]."""
        vals = [float(v) for v in ft]
        if len(vals) != 6:
            raise ValueError(f"six force/torque values required, got {len(vals)}")
        with self._lock:
            self.state.ft = vals

    def hang_weight(self, mass_kg: float) -> None:
        """Hang a weight on the tool (0 takes it off). See
        RobotState.ft_reading for how little of a sensor this models."""
        with self._lock:
            self.state.ft_hung_kg = float(mass_kg)

    def set_input(self, kind: str, index: int, value: float) -> None:
        """Set an input as the wiring would: kind is "di", "ai", "tool_di"
        or "tool_ai". Analog values are percent, 0-100."""
        table = {"di": self.state.di, "ai": self.state.ai,
                 "tool_di": self.state.tool_di,
                 "tool_ai": self.state.tool_ai}.get(kind)
        if table is None:
            raise ValueError(f"unknown input kind {kind!r}")
        with self._lock:
            table[int(index)] = int(value) if "di" in kind else float(value)

    def hold_part(self, at_position: int | None) -> None:
        """Put a part between the gripper jaws: a close command stops at
        `at_position` (percent) instead of where it was sent. None removes
        the part, as if it was dropped."""
        with self._lock:
            self.gripper_part_at = at_position
            if at_position is None and self.gripper_position:
                # Jaws that were resting on the part travel on to closed.
                self.gripper_position = 100

    def corrupt_next_frame(self, count: int = 1) -> None:
        """Send `count` telemetry frames with a deliberately wrong checksum.

        A client must DROP these, not read them: a corrupt frame carries
        plausible-looking joint angles. FWS counts them in `bad_checksum`.
        """
        with self._lock:
            self._corrupt_frames = max(0, int(count))

    # ------------------------------------------------------------ RPC surface
    def _register(self) -> None:
        raw_register = self._rpc.register_function

        def r(func, name=None):
            """Register one RPC, wrapped so fail_once() reaches every method.

            The injection used to live in _record, which meant it only worked
            for the methods that happen to record their calls -- so a test
            asking "what if reading the fault state fails" silently got a
            healthy answer instead. Wrapping at registration covers all of
            them.
            """
            method = name or func.__name__

            def wrapped(*args, **kwargs):
                late = self._late.get(method)
                if late and (not late[1] or self.state.program_state == 2):
                    with self._lock:
                        self.unanswered += 1
                    try:
                        self._stop.wait(late[0])
                    finally:
                        with self._lock:
                            self.unanswered -= 1
                pending = self._fail_next.get(method, 0)
                if pending:
                    with self._lock:
                        self._fail_next[method] = pending - 1
                        self.refused.append(method)
                    raise Fault(*self._fail_with.get(
                        method, (-1, f"{method} refused")))
                return func(*args, **kwargs)

            wrapped.__name__ = method
            raw_register(wrapped, method)

        def ok(*payload):
            return [0, *payload]

        # -- the one-way one ---------------------------------------------
        def ShutDownRobotOS(delay=0):
            """Modelled only so full-access tests can prove the call reaches
            the wire. On hardware this powers the controller off with no
            remote way back; the fake records it and stays up."""
            self._record("ShutDownRobotOS", delay)
            self.shut_down = True
            return ok()

        def SoftwareUpgrade():
            """Installs the last uploaded package. The real controller
            unpacks, checks and installs, reporting 1-100 percent in its
            status, then needs a restart. The fake runs through the percents
            in about a second and then reports the new version; it does not
            restart. Not measured on a real controller."""
            self._record("SoftwareUpgrade")
            if not self.upgrade_packages:
                return -1

            def run():
                for pct in range(1, 101, 9):
                    self.state.software_upgrade_state = pct
                    time.sleep(0.08)
                    if self.upgrade_fails is not None and pct > 40:
                        self.state.software_upgrade_state = self.upgrade_fails
                        return
                self.state.software_upgrade_state = 100
                if self.upgrade_to:
                    self.software_version = self.upgrade_to
            threading.Thread(target=run, daemon=True).start()
            return 0

        # -- identity ----------------------------------------------------
        def GetSoftwareVersion():
            self._record("GetSoftwareVersion")
            return ok(self.arm.model_string, self.software_version, self.qnx)

        def GetSDKVersion():
            return ok("SDK 1.0.0.0")

        def GetControllerIP():
            return ok("192.168.100.155")     # the controller reports this fixed address

        # -- state -------------------------------------------------------
        def SetSysVarValue(index, value):
            """Controller system variables: 20 float slots, id 1..20.

            The only shared memory between a running Lua program and the
            outside world on this firmware, which is what makes them the
            channel an application uses to command a program already running
            and to read its progress back.
            """
            self._record("SetSysVarValue", int(index), float(value))
            if not 1 <= int(index) <= 20:
                return 1
            self.state.sysvars[int(index)] = float(value)
            return 0

        def GetSysVarValue(index):
            self._record("GetSysVarValue", int(index))
            if not 1 <= int(index) <= 20:
                return [1, 0.0]
            return ok(self.state.sysvars.get(int(index), 0.0))

        def GetCurrentLine():
            return ok(self.state.current_line)

        def GetRobotErrorCode():
            return [0, self.state.error_main, self.state.error_sub]

        def GetRobotMotionDone():
            return ok(0 if self.state.moving else 1)

        def GetActualJointPosDegree(flag):
            if self._blind():
                return [14, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            return ok(*self.state.joints)

        def GetActualTCPPose(flag):
            if self._blind():
                return [14, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            return ok(*self.state.tcp())

        def GetJointSoftLimitDeg(flag):
            out = []
            for lo, hi in self.arm.limits:
                out.extend([lo, hi])
            return ok(*out)

        def GetDefaultTransVel():
            return ok(1000.0)

        def GetProgramState():
            return ok(self.state.program_state)

        def GetLoadedProgram():
            return ok(self.state.loaded_program)

        # -- kinematics --------------------------------------------------
        def doubles(*lists):
            """The command channel is typed. MEASURED on an FR20 on 3.9.8,
            23 Dec 2026: GetForwardKin with whole-number joints, and
            GetInverseKinRef with one whole number in the pose or in the
            reference joints, were each answered with this fault when the
            number arrived as an integer. ASSUMED: the same on every other
            release. The fake's other calls still take an integer where a
            controller may not."""
            if any(type(v) is int for values in lists for v in values):
                raise Fault(-501, "Value of type INT supplied where type "
                                  "DOUBLE was expected.")

        def GetForwardKin(joints):
            if len(joints) != 6:
                raise Fault(-502, "GetForwardKin expects 6 joint values")
            doubles(joints)
            return ok(*self.state.tcp(list(joints)))

        def GetInverseKin(kind, pose, config):
            if len(pose) != 6:
                raise Fault(-502, "GetInverseKin expects a 6-element pose")
            target = list(pose)
            if kind == 1 or kind == 2:                      # relative, base frame
                target = [self.state.tcp()[i] + pose[i] for i in range(6)]
            try:
                joints = self.state.solve(target)
            except kinematics.Unreachable as exc:
                return [self._unreachable_code(exc)] + [0.0] * 6
            return ok(*joints)

        def GetInverseKinRef(kind, pose, ref):
            if len(pose) != 6 or len(ref) != 6:
                raise Fault(-502, "GetInverseKinRef expects two 6-vectors")
            doubles(pose, ref)
            try:
                joints = self.state.solve(list(pose), list(ref))
            except kinematics.Unreachable as exc:
                return [self._unreachable_code(exc)] + [0.0] * 6
            return ok(*joints)

        def GetTPDStartPose(name):
            """ASSUMED form: [0, x, y, z, rx, ry, rz]. Not yet confirmed on
            hardware. A name with no file latches 13/15, as measured on
            another cell."""
            self._record("GetTPDStartPose", name)
            if name not in self.tpd_starts:
                self.latch_fault(13, 15)
                return 14
            return ok(*self.state.tcp(self.tpd_starts[name]))

        # -- control -----------------------------------------------------
        def Mode(state):
            self._record("Mode", state)
            self.state.manual_mode = bool(state)
            return 0

        def DragTeachSwitch(state):
            """Hand-guide (drag teach) on or off. The simulated arm stays
            where it is; a test moves the joints to stand in for a hand."""
            self._record("DragTeachSwitch", state)
            self.state.drag_teach = bool(state)
            return 0

        def IsInDragTeach():
            return ok(1 if self.state.drag_teach else 0)

        def SetTPDParam(kind, name, period_ms, di_choose, do_choose):
            self._record("SetTPDParam", kind, name, period_ms, di_choose,
                         do_choose)
            if kind != 1 or period_ms not in (2, 4, 8):
                return 4
            return 0

        def SetTPDStart(kind, name, period_ms, di_choose, do_choose):
            """Trajectory recording. The simulated controller only keeps
            the name; the path itself is whatever a test moves the joints
            through."""
            self._record("SetTPDStart", kind, name, period_ms, di_choose,
                         do_choose)
            if kind != 1 or period_ms not in (2, 4, 8):
                return 4
            if self.tpd_start_faults:
                self.latch_fault(*self.tpd_start_faults)
                return 0
            self.tpd_recording = name
            self.tpd_files.add(name)
            # The controller's first point: where the arm is now, moved by
            # tpd_start_shift_deg on J1 to stand in for a hand that moved
            # the arm before the gateway's first look.
            j = list(self.state.joints)
            j[0] -= self.tpd_start_shift_deg
            self.tpd_starts[name] = j
            return 0

        def SetWebTPDStop():
            self._record("SetWebTPDStop")
            self.tpd_recording = None
            if self.tpd_stop_faults:
                self.latch_fault(*self.tpd_stop_faults)
            return 0

        def SetTPDDelete(name):
            self._record("SetTPDDelete", name)
            self.tpd_files.discard(name)
            self.tpd_starts.pop(name, None)
            return 0

        def RobotEnable(state):
            self._record("RobotEnable", state)
            self.state.enabled = bool(state)
            return 0

        def ResetAllError():
            self._record("ResetAllError")
            with self._lock:
                self.state.error_main = 0
                self.state.error_sub = 0
            return 0

        def StartJOG(ref, nb, dir_, vel, acc, max_dis):
            """Wire order is (ref, nb, dir, vel, acc, max_dis) — not the SDK's
            documented Python order."""
            self._record("StartJOG", ref, nb, dir_, vel, acc, max_dis)
            if self.state.faulted:
                return 14
            if not self.state.enabled:
                return 14
            if ref == 0 and not 1 <= nb <= 6:
                raise Fault(-502, "joint index out of range")
            self._begin_jog(int(ref), int(nb), int(dir_),
                            float(vel), float(max_dis))
            return 0

        def ImmStopJOG():
            self._record("ImmStopJOG")
            self.state.moving = False
            return 0

        def StopJOG(ref):
            self._record("StopJOG", ref)
            self.state.moving = False
            return 0

        def StopMotion():
            self._record("StopMotion")
            self.state.moving = False
            return 0

        def SetSpeed(vel):
            self._record("SetSpeed", int(vel))
            self.state.global_speed_pct = float(int(vel))
            return 0

        def MoveL(*args):
            """Strictly validates the shape this firmware takes (the
            33-element array on v3.8.5.1, separate arguments on older
            releases; see fws/firmware.py), so a malformed call fails in CI
            rather than moving a real arm."""
            self._record("MoveL", *args)
            expected = fw.expect(
                "MoveL", fw.FirmwareVersion.parse(self.software_version))
            sent = fw.shape_of(args)
            if expected.known and "[33]" not in expected.shapes:
                if not expected.accepts(sent):
                    raise Fault(-502, f"MoveL expects "
                                      f"{' or '.join(expected.shapes)} "
                                      f"arguments, got {sent}")
                return 0
            if sent != "[33]":
                got = sent[1:-1] if sent.startswith("[") else "?"
                raise Fault(-502,
                            f"MoveL expects a 33-element array, got {got}")
            return 0

        # -- force sensor -------------------------------------------------
        def FT_GetConfig():
            return ok(0, 23, 0, 0)

        def FT_SetRCS(ref, coord):
            """Wire: FT_SetRCS(ref, coord). 0 tool frame, 1 base frame."""
            self._record("FT_SetRCS", ref, tuple(coord))
            if int(ref) not in (0, 1):
                raise Fault(-502, "ref must be 0 (tool) or 1 (base)")
            return 0

        def FT_GetForceTorqueRCS(*a):
            """Requires an argument despite its docstring saying otherwise."""
            if not a:
                raise Fault(-502, "Format string requests 1 items from array, "
                                  "but array has only 0 items.")
            return ok(*self.state.ft_reading())

        def FT_GetForceTorqueOrigin(*a):
            """Answers error 3 at every arity: there is no uncompensated force
            reading on this firmware."""
            if not a:
                raise Fault(-502, "Format string requests 1 items from array, "
                                  "but array has only 0 items.")
            return [3, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]

        def FT_Activate(state):
            self._record("FT_Activate", state)
            self.state.ft_active = bool(state)
            return 0

        def FT_SetZero(state):
            self._record("FT_SetZero", state)
            # 1 takes the present reading as zero, 0 removes the zero.
            cur = self.state.ft_reading()
            self.state.ft_bias = (
                [b + c for b, c in zip(self.state.ft_bias, cur, strict=True)]
                if int(state) else [0.0] * 6)
            return 0

        def GetForceSensorPayload():
            return ok(self.state.ft_payload_kg)

        def GetForceSensorPayloadCog():
            return ok(*self.state.ft_payload_cog)

        def SetForceSensorPayload(weight):
            self._record("SetForceSensorPayload", weight)
            self.state.ft_payload_kg = float(weight)
            return 0

        def SetForceSensorPayloadCog(x, y, z):
            self._record("SetForceSensorPayloadCog", x, y, z)
            self.state.ft_payload_cog = [float(x), float(y), float(z)]
            return 0

        def GetForceAndTorqueDragState():
            return ok(0, 0)

        def AxleSensorConfigGet():
            return ok(23, 0)

        def GetJointTorques(*a):
            # Answered like this on robot software 3.8.1.1 and 3.8.5.1, on
            # site. The vendor's Python SDK for robot software 3.7.6 to
            # 4.0.2 does not send the call, and whether a 3.9 or 4.0
            # controller answers it is not known: the simulator
            # answers on every release. A test of a controller that does
            # not removes it from the server's functions.
            self._record("GetJointTorques", *a)
            return ok(*self.state.joint_torque)

        # -- files ---------------------------------------------------------
        def FileUpload(file_type, name):
            self._record("FileUpload", file_type, name)
            if file_type in (5, 6):
                raise Fault(-502, "refused: firmware file type")
            self._pending_upload = name
            # fileType 11 is the open-protocol device Lua and lands in its own
            # store. The framing is the generic 46-byte one either way; only
            # the destination differs.
            self._pending_upload_store = (
                "open_luas" if file_type == 11
                else "upgrade_packages" if file_type == 1 else "files")
            self._open_transfer_port(upload=True)
            return 0

        def FileDownload(file_type, name):
            self._record("FileDownload", file_type, name)
            self._pending_download_header = 46
            if file_type == 1:
                # The controller log. Two-step rule as for the bundles:
                # RbLogDownloadPrepare builds the archive, this opens the port.
                # fileType 1 in the OTHER direction is the software-upgrade
                # slot (the integer is an opcode, not a type).
                if self._prepared_backup != name:
                    return -1
                self._prepared_backup = None
                self.rblog_fetches += 1
                self._pending_download = self._build_rblog()
                self._open_transfer_port(upload=False)
                return 0
            if file_type in (2, 3):
                if self._prepared_backup != name:
                    return -1        # prepare must come first, for this name
                payload = self.backups.get(name)
                if payload is None and file_type == 3:
                    # The user-data bundle is a REAL archive of the fake's
                    # stores, so ?source=controller listings work against the
                    # simulator exactly as against hardware.
                    payload = self._build_user_data()
                if payload is None:
                    # A real (if tiny) archive, so a client that opens what
                    # it downloads -- as the snapshot store does -- gets a
                    # file tree rather than a parse error. What the real
                    # bundle contains is not documented; this member is a
                    # placeholder, not a claim about it.
                    payload = self._build_data_source()
                self._pending_download = payload
                self._prepared_backup = None
                self._open_transfer_port(upload=False)
                return 0
            store = self.open_luas if file_type == 11 else self.files
            if name not in store:
                return -1
            self._pending_download = store[name]
            self._open_transfer_port(upload=False)
            return 0

        def RbLogDownloadPrepare():
            """Builds the log archive. Does NOT open the transfer port."""
            self._record("RbLogDownloadPrepare")
            self._prepared_backup = "rblog.tar.gz"
            return 0

        def LuaUpLoadUpdate(name):
            """Compiles the uploaded program; returns 0 or -1 only, with the
            verdict itself going to the log."""
            self._record("LuaUpLoadUpdate", name)
            if self.lua_validator_wedged:
                # Not a verdict: the controller is waiting out its retry cycle
                # on a dead web socket. Nothing is written to the log, so a
                # client that fetches it here finds nothing.
                time.sleep(self.wedge_delay_s)
                return -1
            payload = self.compile_lua(name, self.files.get(name, b""))
            self._lua_seq += 1
            self.lua_log.append(_lua_log_line(payload, self._lua_seq))
            return 0 if payload == "success" else -1

        def CtrlOpenLuaUpLoadCheck(name):
            """The open-protocol Lua's commit step, modelled as a plain accept
            (unverified on v3.8.5.1)."""
            self._record("CtrlOpenLuaUpLoadCheck", name)
            return 0

        def AllDataSourceDownloadPrepare():
            """Builds the archive (~14 s) but does NOT open the transfer port;
            FileDownload must be called separately."""
            self._record("AllDataSourceDownloadPrepare")
            self._prepared_backup = "alldatasource.tar.gz"
            return 0

        def DataPackageDownloadPrepare():
            self._record("DataPackageDownloadPrepare")
            self._prepared_backup = "fr_user_data.tar.gz"
            return 0

        def PointTableDownload(name):
            self._record("PointTableDownload", name)
            if name not in self.point_tables:
                return -1
            self._pending_download = self.point_tables[name]
            self._pending_download_header = self.point_table_download_header
            self._open_transfer_port(upload=False)
            return 0

        def PointTableUpload(name):
            """Point tables use a 44-byte header, not the Lua path's 46."""
            self._record("PointTableUpload", name)
            self._pending_upload = name
            self._pending_upload_kind = "point_table"
            self._open_transfer_port(upload=True)
            return 0

        def PointTableSwitch(name):
            self._record("PointTableSwitch", name)
            self.active_point_table = name or None
            return 0

        def FileDelete(file_type, name):
            """The wire call behind the SDK's LuaDelete wrapper. Deleting a
            missing file answers 144 ("the LUA file does not exist"), not
            silent success."""
            self._record("FileDelete", file_type, name)
            store = self.open_luas if file_type == 11 else self.files
            if name not in store:
                return 144
            store.pop(name, None)
            return 0

        def ProgramLoad(name):
            """OBSERVED on the FR20 (v3.8.1.1) in the gateway's log: any
            name answers 0, and a bare file name is reported back as loaded
            and then runs nothing. That a full path under /fruser/ runs is
            what the vendor SDK examples do; it is not yet confirmed on
            that arm.

            From 3.9.7 Fairino's change log says Lua file input takes a
            name only. Not measured: the fake models the strict reading, a
            path is accepted and then runs nothing, so a gateway that still
            sends paths fails here rather than on the arm."""
            self._record("ProgramLoad", name)
            self.state.loaded_program = self.program_load_keeps or name
            return 0

        def ProgramRun():
            self._record("ProgramRun")
            if self.state.faulted:
                return 14
            loaded = self.state.loaded_program
            runs = ("/" not in loaded if self._loads_by_name()
                    else loaded.startswith("/fruser/"))
            if self.program_run_does_nothing or not runs:
                return 0                # accepted, and nothing runs
            self.state.program_state = 2
            if self.program_run_faults:
                def fault(code=self.program_run_faults):
                    self.latch_fault(*code)
                    self.state.program_state = 1
                threading.Timer(self.program_run_faults_after_s, fault).start()
            return 0

        def ProgramPause():
            self._record("ProgramPause")
            self.state.program_state = 3
            return 0

        def ProgramResume():
            self._record("ProgramResume")
            self.state.program_state = 2
            return 0

        def ProgramStop():
            self._record("ProgramStop")
            self.state.program_state = 1
            return 0


        # -- control-layer surface ----------------------------------------
        # Present or absent to match a real v3.8.5.1 controller: the *WithID
        # and *Config variants are later-firmware additions and must be absent
        # here too, or capability probing would be untestable.
        def GetDI(index, flag):
            return ok(self.state.di.get(int(index), 0))

        def GetAI(index, flag):
            return ok(self.state.ai.get(int(index), 0.0))

        def GetToolDI(index, flag):
            return ok(self.state.tool_di.get(int(index), 0))

        def GetToolAI(index, flag):
            return ok(self.state.tool_ai.get(int(index), 0.0))

        def SetToolAO(index, value, block):
            """A 12-bit DAC count on the wire, like SetAO."""
            self._record("SetToolAO", index, value)
            self.state.tool_ao[int(index)] = float(value)
            return 0

        def SetDO(index, value, smooth, block):
            self._record("SetDO", index, value)
            self.state.do[int(index)] = int(value)
            return 0

        def SetToolDO(index, value, smooth, block):
            self._record("SetToolDO", index, value)
            self.state.tool_do[int(index)] = int(value)
            return 0

        def SetAO(index, value, block):
            """The wire receives a 12-bit DAC count (percent x 40.95).

            The fake stores what it was SENT, so a client that forgets the
            scaling fails a test here rather than driving 2.4% of the
            intended output on real hardware.
            """
            self._record("SetAO", index, value)
            self.state.ao[int(index)] = float(value)
            return 0

        def GetActualTCPNum(flag):
            return ok(self.state.tool_num)

        def GetTCPOffset(flag):
            # The active tool's offset; tool 1 starts out active.
            return ok(*self.state.tool_offset())

        def GetToolCoordWithID(tool_id):
            """Robot software 3.8.6 and later. `tool_table_reset` models the
            FR20 after its upgrade to 3.9.8: every slot reads zero by number
            while the active tool keeps its offset."""
            if self._before((3, 8, 6)):
                raise Fault(-1, "GetToolCoordWithID: method not found")
            if self.tool_table_reset:
                return ok(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
            return ok(*self.state.tool_offset(int(tool_id)))

        def GetActualWObjNum(flag):
            return ok(self.state.wobj_num)

        def SetToolCoord(frame_id, coord, type_, install, tool_id, load_num):
            """Wire: SetToolCoord(id, t_coord, type, install, toolID, loadNum).
            Tool frame ids are 1-15 (work object frames are 0-14)."""
            self._record("SetToolCoord", frame_id, tuple(coord), type_,
                         install, tool_id, load_num)
            if not 1 <= int(frame_id) <= 15:
                raise Fault(-502, "tool frame id out of range (1-15)")
            if len(coord) != 6:
                raise Fault(-502, "t_coord must have 6 elements")
            self.state.tool_frames[int(frame_id)] = [float(v) for v in coord]
            if self.tool_write_activates:  # as on the FR20 (3.8.1.1)
                self.state.tool_num = int(frame_id)
            return 0

        def SetWObjCoord(frame_id, coord, ref_frame):
            """Wire: SetWObjCoord(id, coord, refFrame). Ids are 0-14."""
            self._record("SetWObjCoord", frame_id, tuple(coord), ref_frame)
            if not 0 <= int(frame_id) <= 14:
                raise Fault(-502, "work object frame id out of range (0-14)")
            if len(coord) != 6:
                raise Fault(-502, "coord must have 6 elements")
            self.state.work_frames[int(frame_id)] = [float(v) for v in coord]
            return 0

        def GetWObjOffset(flag):
            return ok(*self.state.work_frames.get(
                self.state.wobj_num, [0.0] * 6))

        def GetActualToolFlangePose(flag):
            if self._blind():
                return [14, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            return ok(*self.state.flange())

        def GetTargetPayload(flag):
            return ok(self.state.payload_kg)

        def GetTargetPayloadCog(flag):
            return ok(*self.state.payload_cog)

        def SetLoadWeight(load_num, weight):
            """SetLoadWeight(loadNum, weight) -- two arguments, not one."""
            self._record("SetLoadWeight", load_num, weight)
            self.state.payload_kg = float(weight)
            return 0

        def SetLoadCoord(x, y, z, *load_num):
            """Wire: SetLoadCoord(x, y, z, loadNum) from release 3.8.6,
            SetLoadCoord(x, y, z) before it. Documented arity, not measured
            on a real controller."""
            self._record("SetLoadCoord", x, y, z, *load_num)
            self.state.payload_cog = [float(x), float(y), float(z)]
            return 0

        def MoveGripper(index, pos, vel, force, maxtime, block,
                        gtype, rot_num, rot_vel, rot_torque):
            """Ten arguments, documented order. NEVER exercised on the real
            v3.8.5.1 -- the registry marks it `documented`, not `measured`.
            Modelled here so the typed route is testable and the arity is
            pinned; a client that gets the count wrong fails here rather than
            against an arm holding a part."""
            self._record("MoveGripper", index, pos, vel, force, maxtime,
                         block, gtype, rot_num, rot_vel, rot_torque)
            part = self.gripper_part_at
            self.gripper_position = (min(int(pos), part)
                                     if part is not None else int(pos))
            return 0

        def ActGripper(index, action):
            """Motion-class command not owned by a typed FWS route; a motion
            exemplar the generic invoker will dispatch (StartJOG is
            refused there)."""
            self._record("ActGripper", index, action)
            return 0

        # Recovered RPCs: local in the registry because the SDK reads its own
        # state struct, but the controller answers them. See
        # fws/protocol/recovered_rpcs.py.
        def GetActualTCPSpeed():
            """Arity 0, as on v3.8.5.1."""
            return ok(*self.state.tcp_speed)

        def GetTargetTCPSpeed():
            return ok(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

        def GetActualTCPCompositeSpeed():
            return ok(0.0, 0.0)

        def GetTargetTCPCompositeSpeed():
            return ok(0.0, 0.0)

        def GetMotionQueueLength():
            return ok(0)

        def GetGripperCurPosition():
            return ok(1, self.gripper_position)

        def GetGripperMotionDone():
            return ok(0, 1)

        def GetGripperCurSpeed():
            return ok(1, 0)

        def GetGripperCurCurrent():
            return ok(1, 0)

        def GetGripperVoltage():
            return ok(1, 0)

        def GetGripperTemp():
            return ok(1, 0)

        def GetActualJointSpeedsDegree(flag):
            return ok(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

        def GetRobotCurJointsConfig(flag):
            return ok(2)

        def GetDIConfig():
            """CI0-CI7 function codes (C++ SDK 4.0.2 GetDIConfig). Absent
            on a real 3.8.5.1 unit (capability probe). That it answers from
            3.9.0 is an assumption, not a measurement."""
            if self._before((3, 9, 0)):
                raise Fault(-1, "GetDIConfig: method not found")
            return ok(*self.state.ci_config)

        def GetSlaveHardVersion():
            return ok("FR-CB-V0.5", "/", "/", "/", "/", "/", "/", "FR-TOOL")

        def GetSlaveFirmVersion():
            # Eight values, as the Python SDK 2.3.2 reads them: control box,
            # joint drives 1-6, end board. The strings are made up.
            return ok("FR_CTRL_FV2.010.12", "FR_SLAVE_FV1.0",
                      "FR_SLAVE_FV1.0", "FR_SLAVE_FV1.0", "FR_SLAVE_FV1.0",
                      "FR_SLAVE_FV1.0", "FR_SLAVE_FV1.0", "FR_END_FV1.2")

        def GetDHCompensation():
            return ok(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

        def GetRobotInstallAngle():
            return ok(0.0, 0.0)

        for fn in (ShutDownRobotOS, SoftwareUpgrade, MoveGripper,
                   GetSoftwareVersion, GetSDKVersion, GetControllerIP,
                   GetRobotErrorCode, GetRobotMotionDone,
                   SetSysVarValue, GetSysVarValue, GetCurrentLine,
                   GetActualJointPosDegree, GetActualTCPPose,
                   GetJointSoftLimitDeg, GetDefaultTransVel, GetProgramState,
                   GetLoadedProgram, GetForwardKin, GetInverseKin, Mode,
                   RobotEnable, ResetAllError, StartJOG, ImmStopJOG, StopJOG,
                   StopMotion, SetSpeed, MoveL, FT_GetConfig, FT_SetRCS,
                   FT_GetForceTorqueRCS, FT_GetForceTorqueOrigin,
                   FT_Activate, FT_SetZero, GetForceSensorPayload,
                   GetForceSensorPayloadCog, SetForceSensorPayload,
                   SetForceSensorPayloadCog,
                   GetForceAndTorqueDragState, AxleSensorConfigGet,
                   GetJointTorques, FileUpload, FileDownload,
                   LuaUpLoadUpdate, GetDI, GetAI, GetToolDI, GetToolAI,
                   SetDO, SetToolDO, SetAO, SetToolAO, GetGripperMotionDone,
                   GetActualTCPNum, GetTCPOffset, GetToolCoordWithID,
                   GetActualWObjNum, GetWObjOffset,
                   GetActualToolFlangePose, GetTargetPayload, ActGripper,
                   DragTeachSwitch, IsInDragTeach,
                   SetTPDParam, SetTPDStart, SetWebTPDStop,
                   SetTPDDelete, GetTPDStartPose, GetInverseKinRef,
                   GetActualTCPSpeed, GetTargetTCPSpeed,
                   GetActualTCPCompositeSpeed,
                   GetTargetTCPCompositeSpeed, GetMotionQueueLength,
                   GetGripperCurPosition, GetGripperCurSpeed,
                   GetGripperCurCurrent, GetGripperVoltage,
                   GetGripperTemp,
                   GetTargetPayloadCog, SetLoadWeight, SetLoadCoord,
                   GetCurrentLine,
                   GetActualJointSpeedsDegree,
                   GetActualTCPCompositeSpeed, GetRobotCurJointsConfig,
                   GetSlaveHardVersion, GetSlaveFirmVersion, GetDIConfig,
                   GetDHCompensation, GetRobotInstallAngle, FileDelete,
                   SetToolCoord, SetWObjCoord,
                   AllDataSourceDownloadPrepare,
                   DataPackageDownloadPrepare, PointTableDownload,
                   PointTableUpload, PointTableSwitch,
                   RbLogDownloadPrepare, CtrlOpenLuaUpLoadCheck,
                   ProgramLoad, ProgramRun, ProgramPause,
                   ProgramResume, ProgramStop):
            r(fn, fn.__name__)

        # -- the controller's own watchdogs --------------------------------
        def SetRobotStopOnComDisc(params):
            port, enable, confirm_ms = (int(x) for x in params)
            self._record("SetRobotStopOnComDisc", port, enable, confirm_ms)
            self.comms_watchdog[port] = (enable, confirm_ms)
            return 0

        def GetRobotStopOnComDisc(params):
            enable, confirm_ms = self.comms_watchdog.get(int(params[0]), (0, 0))
            return ok(enable, confirm_ms)

        def SetOutputResetCtlBoxDO(reset, reload=0):
            self._record("SetOutputResetCtlBoxDO", reset, reload)
            self.output_reset_on_stop = bool(reset)
            return 0

        def SetOutputResetCtlBoxAO(reset, reload=0):
            self._record("SetOutputResetCtlBoxAO", reset, reload)
            return 0

        if self.has_comms_watchdog:
            for fn in (SetRobotStopOnComDisc, GetRobotStopOnComDisc,
                       SetOutputResetCtlBoxDO, SetOutputResetCtlBoxAO):
                r(fn, fn.__name__)

        def GetTLSEnableState():
            """4.0.0 and later: whether the command protocol is encrypted.
            The fake answers off unless tls_enabled is set; it has no
            8080 or 20007 to encrypt."""
            return ok(1 if self.tls_enabled else 0)

        if not self._before((4, 0, 0)):
            r(GetTLSEnableState, "GetTLSEnableState")

        # Anything not registered above is reported as fault -506 by
        # _Server._dispatch, matching the real controller (GetDO is the known
        # case). Introspection is deliberately not registered: system.listMethods
        # can power a controller off, so the fake must not offer it either.

    # ------------------------------------------------------------------ motion
    def _begin_jog(self, ref: int, nb: int, dir_: int,
                   vel: float, max_dis: float) -> None:
        """Simulate a bounded jog, including its start latency."""
        sign = 1.0 if dir_ else -1.0
        joint = nb - 1

        def run():
            # The arm does not move the instant StartJOG returns; a closed loop
            # that assumes it does will stack commands.
            time.sleep(self.jog_start_latency_s)
            if self._stop.is_set():
                return
            with self._lock:
                self.state.moving = True
            rate = (DEG_PER_SEC_PER_PCT if ref == 0
                    else MM_PER_SEC_PER_PCT) * vel
            travelled = 0.0
            tick = 0.02
            while travelled < max_dis and not self._stop.is_set():
                if not self.state.moving:        # stopped by ImmStopJOG
                    return
                step = min(rate * tick, max_dis - travelled)
                travelled += step
                with self._lock:
                    if ref == 0:
                        new = self.state.joints[joint] + sign * step
                        lo, hi = self.arm.limits[joint]
                        if not lo <= new <= hi:
                            # Soft-limit violation latches a fault and stops
                            # all motion until reset.
                            self.state.joints[joint] = max(lo, min(hi, new))
                            self.state.error_main, self.state.error_sub = 1, 22
                            self.state.moving = False
                            return
                        self.state.joints[joint] = new
                    else:
                        # Cartesian jog: move the TCP, solve back to joints.
                        pose = self.state.tcp()
                        pose[nb - 1] += sign * step
                        try:
                            self.state.joints = self.state.solve(pose)
                        except kinematics.Unreachable:
                            self.state.moving = False
                            return
                time.sleep(tick)
            with self._lock:
                self.state.moving = False

        threading.Thread(target=run, daemon=True).start()

    # --------------------------------------------------------------- telemetry
    def build_frame(self) -> bytes:
        """A 433-byte telemetry frame with a correct checksum."""
        buf = bytearray(FRAME_LEN)
        buf[0:2] = b"\x5a\x5a"
        buf[2] = self._frame_counter & 0xFF
        struct.pack_into("<H", buf, 3, DATA_LEN)
        buf[5] = self.state.program_state
        struct.pack_into("<6d", buf, JOINTS_OFF, *self.state.joints)
        struct.pack_into("<6d", buf, TCP_OFF, *self.state.tcp())
        struct.pack_into("<6d", buf, TORQUE_OFF,
                         *[t * TORQUE_SCALE
                           for t in self.state.joint_torque])
        struct.pack_into("<6d", buf, FT_OFF, *self.state.ft_reading())
        # The rest of the documented status fields (fws/frames.py). A fake
        # that left them at zero would let a reader that never looks at them
        # pass every test.
        st = self.state
        if self.report_mode:
            buf[7] = 1 if st.manual_mode else 0
        do = sum(1 << i for i, v in st.do.items() if v and 0 <= i <= 15)
        di = sum(1 << i for i, v in st.di.items() if v and 0 <= i <= 15)
        buf[178], buf[179] = do >> 8, do & 0xFF
        buf[180] = sum(1 << i for i, v in st.tool_do.items() if v and i in (0, 1))
        buf[181], buf[182] = di >> 8, di & 0xFF
        buf[232] = 1 if st.ft_active else 0
        buf[233] = 1 if st.estop else 0
        struct.pack_into("<i", buf, 234, 0 if st.moving else 1)
        for i in (0, 1):
            struct.pack_into("<H", buf, 389 + 2 * i,
                             min(4095, round(st.ao.get(i, 0.0))))
        struct.pack_into("<ii", buf, 417, st.error_main, st.error_sub)
        self._pack_extra_io(buf)
        if self.frame_len != FRAME_LEN:
            # A shorter frame is the same fields cut earlier (429 bytes on
            # v3.8.1.1); a longer one carries more of the manual's list
            # after them (657 bytes from 3.9.0), sent here as zeros.
            # Re-stamp the length before the checksum.
            del buf[min(self.frame_len, FRAME_LEN) - 2:]
            buf += bytes(self.frame_len - len(buf))
            struct.pack_into("<H", buf, 3, self.frame_len - 7)
        data_len = len(buf) - 7
        checksum = sum(buf[:5 + data_len]) & 0xFFFF
        if self._corrupt_frames > 0:
            # Deliberately wrong, for corrupt_next_frame(). The DATA is left
            # plausible on purpose: a client that ignores the checksum reads
            # a believable pose, which is the failure worth testing.
            checksum = (checksum + 1) & 0xFFFF
            self._corrupt_frames -= 1
        struct.pack_into("<H", buf, 5 + data_len, checksum)
        self._frame_counter += self.counter_step
        return bytes(buf)

    def _pack_extra_io(self, buf: bytearray) -> None:
        """Tool inputs, analog inputs, tool analog I/O and the gripper bytes,
        at the offsets the vendor field list gives (fws/frames.py)."""
        from .. import frames
        at = frames.LAYOUTS[FRAME_LEN].fields
        st = self.state

        def bits(table: dict, lo: int, hi: int) -> int:
            return sum(1 << (i - lo) for i in range(lo, hi)
                       if table.get(i))

        def counts(table: dict, i: int, already_counts: bool) -> int:
            v = float(table.get(i, 0.0))
            return max(0, min(4095, round(v if already_counts
                                          else v * 40.95)))

        buf[at["tool_di"].offset] = bits(st.tool_di, 0, 2)
        # Inputs are held as percent; outputs as the DAC count they were sent.
        struct.pack_into("<2H", buf, at["analog_in"].offset,
                         counts(st.ai, 0, False), counts(st.ai, 1, False))
        struct.pack_into("<H", buf, at["tool_analog_in"].offset,
                         counts(st.tool_ai, 0, False))
        struct.pack_into("<H", buf, at["tool_analog_out"].offset,
                         counts(st.tool_ao, 0, True))
        buf[at["gripper_motion_done"].offset] = 1
        buf[at["gripper_position"].offset] = (
            max(0, min(100, int(self.gripper_position))))

    def _serve_stream(self) -> None:
        """Port 8083 serves exactly one client; a second connection is accepted
        at TCP level but never receives a frame."""
        while (conn := self._accept(self._stream_sock)) is not None:
            if self._stream_client_connected:
                # Accepted, then ignored. Deliberately not closed.
                continue
            self._stream_client_connected = True
            threading.Thread(target=self._push_frames, args=(conn,),
                             daemon=True).start()

    def _peer_half_closed(self, conn: socket.socket,
                          wait_s: float = 0.0) -> bool:
        """True when the client has shut down its send side (a FIN with
        the connection still open for reading). Waits up to wait_s for it."""
        # A peek, not select(): select() refuses descriptors above 1023,
        # which a long test run reaches (CI, 17 Dec 2026).
        timeout = conn.gettimeout()
        conn.settimeout(wait_s)           # 0 is a look without waiting
        try:
            return conn.recv(1, socket.MSG_PEEK) == b""
        except (BlockingIOError, TimeoutError):
            return False                  # nothing to read: still open
        except OSError:
            return True
        finally:
            conn.settimeout(timeout)

    def drop_status_clients(self) -> int:
        """End every status connection, 8083 and CNDE, as a controller that
        restarts does: none of them survives it. The ports stay open, so a
        client that connects again is served. Returns how many it ended."""
        with self._status_conns_lock:
            conns = list(self._status_conns)
        for conn in conns:
            with contextlib.suppress(OSError):
                conn.shutdown(socket.SHUT_RDWR)
        return len(conns)

    def _status_conn(self, conn: socket.socket, there: bool) -> None:
        with self._status_conns_lock:
            (self._status_conns.add if there
             else self._status_conns.discard)(conn)

    def _push_frames(self, conn: socket.socket) -> None:
        self._status_conn(conn, True)
        try:
            with contextlib.suppress(OSError):
                # A client that hangs up at once is still a moment behind
                # its own connection, so the first look waits for it.
                wait_s = HANG_UP_WAIT_S
                while not self._stop.is_set():
                    if (self.closes_on_half_close
                            and self._peer_half_closed(conn, wait_s)):
                        # 3.9.8, measured on the FR20: a client that
                        # half-closes gets no frame, then the stream closes.
                        return
                    wait_s = 0.0
                    conn.sendall(self.build_frame())
                    time.sleep(self.stream_period)
        finally:
            # Release the single-client slot even if the peer vanished, or the
            # fake would refuse every reconnect for the rest of the run.
            self._stream_client_connected = False
            self._status_conn(conn, False)
            with contextlib.suppress(OSError):
                conn.close()
            self._on_stream_lost()

    def _on_stream_lost(self) -> None:
        """What the controller does when its 8083 client goes away and the
        comms-loss stop is on for that port (port id 1): after the confirm
        time with nobody back, it stops the program and motion. Outputs drop
        only if output reset on stop is on. ASSUMED behaviour, taken from the
        vendor's description of the setting; not yet seen on hardware."""
        enable, confirm_ms = self.comms_watchdog.get(1, (0, 0))
        if not enable or self._stop.is_set():
            return
        deadline = time.monotonic() + confirm_ms / 1000.0
        while time.monotonic() < deadline:
            if self._stream_client_connected or self._stop.is_set():
                return
            time.sleep(0.01)
        with self._lock:
            self.comms_loss_stops += 1
            self.state.moving = False
            self.state.program_state = 1
            if self.output_reset_on_stop:
                self.state.do = {i: 0 for i in self.state.do}
                self.state.ao = {i: 0.0 for i in self.state.ao}
        self._record("<comms-loss stop>")

    # -------------------------------------------------------------- CNDE
    def cnde_values(self) -> dict[str, tuple[str, object]]:
        """CNDE name -> (wire type, value), from the fake's state.

        Fidelity: the names and wire types are the vendor SDKs' (fws/cnde.py
        cites them). Positions and force are on the scale of the RPC
        answers (degrees, mm, N). Joint torque is the number GetJointTorques
        answers, and it also goes out as the current and as the driver
        torque: an FR20 on 3.9.8 sent one reading under the three names."""
        st = self.state
        do = sum(1 << i for i, v in st.do.items() if v and 0 <= i <= 15)
        di = sum(1 << i for i, v in st.di.items() if v and 0 <= i <= 15)
        name = (st.loaded_program or "").encode()[:255]
        return {
            "program_state": ("UINT8", st.program_state),
            "robot_state": ("UINT8", 2 if st.moving else 1),
            "main_code": ("INT32", st.error_main),
            "sub_code": ("INT32", st.error_sub),
            "robot_mode": ("UINT8", 1 if st.manual_mode else 0),
            "actual_joint_pos": ("DOUBLE_6", list(st.joints)),
            "actual_TCP_pos": ("DOUBLE_6", list(st.tcp())),
            "actual_joint_torque": ("DOUBLE_6", list(st.joint_torque)),
            "tool_id": ("INT32", 0),
            "wobj_id": ("INT32", st.wobj_num),
            "cfg_DO_box": ("UINT8", do >> 8),
            "std_DO_box": ("UINT8", do & 0xFF),
            "cfg_DO_tool": ("UINT8", sum(1 << i for i, v in st.tool_do.items()
                                         if v and i in (0, 1))),
            "cfg_DI_box": ("UINT8", di >> 8),
            "std_DI_box": ("UINT8", di & 0xFF),
            "cfg_DI_tool": ("UINT8", sum(1 << i for i, v in st.tool_di.items()
                                         if v and i in (0, 1))),
            "ft_sensor_data": ("DOUBLE_6", st.ft_reading()),
            "ft_sensor_active": ("UINT8", 1 if st.ft_active else 0),
            # The vendor's field name for the physical E-stop state.
            "emergency_stop": ("UINT8", 1 if st.estop else 0),
            "motion_done": ("INT32", 0 if st.moving else 1),
            "motion_queue_len": ("INT32", 0),
            "collision_state": ("UINT8", 0),
            "safety_stop0_state": ("UINT8", 0),
            "safety_stop1_state": ("UINT8", 0),
            "rbt_enable_state": ("INT32", 1 if st.enabled else 0),
            "tool_coord": ("DOUBLE_6", [0.0] * 6),
            "payload": ("DOUBLE", float(st.payload_kg)),
            # As an FR20 on 3.9.8 sent them in automatic mode: the speed
            # that was set as a fraction of 1, and 0.2 (module docstring).
            "speed_scaling_auto": ("DOUBLE", st.global_speed_pct / 100.0),
            "speed_scaling_man": ("DOUBLE", 0.2),
            "line_number": ("INT32", st.current_line),
            "abnormal_stop": ("UINT8", 0),
            "force_sensor_err_state": ("UINT8", 0),
            "cur_lua_file_name": ("UINT8_256", name + bytes(256 - len(name))),
            "software_upgrade_state": ("INT32", st.software_upgrade_state),
            # Dynamics. The fake does not model speeds or heat: a parked
            # arm's zeros and a fixed 30 C, not measured values. The
            # current is the torque's number, as the FR20 sent it. Targets
            # equal the actual position.
            "actual_joint_vel": ("DOUBLE_6", [0.0] * 6),
            "actual_joint_acc": ("DOUBLE_6", [0.0] * 6),
            "actual_joint_current": ("DOUBLE_6", list(st.joint_torque)),
            "actual_joint_temp": ("DOUBLE_6", [30.0] * 6),
            "joint_driver_torque": ("DOUBLE_6", list(st.joint_torque)),
            "actual_TCP_vel": ("DOUBLE_6", [0.0] * 6),
            "actual_TCP_force": ("DOUBLE_6", st.ft_reading()),
            "ft_sensor_raw_data": ("DOUBLE_6", list(st.ft)),
            "target_joint_pos": ("DOUBLE_6", list(st.joints)),
            "target_joint_vel": ("DOUBLE_6", [0.0] * 6),
            "target_joint_torque": ("DOUBLE_6", list(st.joint_torque)),
            "target_TCP_pos": ("DOUBLE_6", list(st.tcp())),
        }

    def _serve_cnde(self) -> None:
        """TCP 20005. Unlike 8083 it takes several clients. Without CNDE
        (before 3.9.5) the port is closed: the fake accepts and closes at
        once, which a client sees as the connection ending before a reply,
        the nearest a test can get to a refused port."""
        while (conn := self._accept(self._cnde_sock)) is not None:
            if not self.has_cnde:
                with contextlib.suppress(OSError):
                    conn.close()
                continue
            threading.Thread(target=self._cnde_client, args=(conn,),
                             daemon=True).start()

    def cnde_go_silent(self) -> None:
        """Every CNDE connection there is now sends no more frames and stays
        open. A connection made after this gets its frames.

        Fidelity: this only lets a test make a feed silent. On an FR20 on
        robot software 3.9.8 the gateway's status stream stood still for
        3.09 s right after a program start, twice (28 Dec 2026), which fits
        a feed that was silent for a second, and the waits of the reader at
        the time. Whether that controller's feed was silent or closed, and
        whether a silent feed there goes on by itself, was not recorded."""
        self.cnde_silent_up_to = self.cnde_served

    def _cnde_client(self, conn: socket.socket) -> None:
        from .. import cnde
        self.cnde_clients += 1
        self.cnde_served += 1
        number = self.cnde_served
        answers = self.cnde_answers
        self._status_conn(conn, True)
        split = cnde.Splitter()
        names: list[str] = []
        period = 0.1
        sending = threading.Event()

        def msg(kind: int, text: str = "") -> None:
            conn.sendall(cnde.pack(cnde.T_MESSAGE,
                                   bytes([kind]) + text.encode()))

        def pump() -> None:
            with contextlib.suppress(OSError):
                while not self._stop.is_set() and sending.is_set():
                    if number <= self.cnde_silent_up_to:
                        time.sleep(period)
                        continue
                    vals = self.cnde_values()
                    data = b""
                    for n in names:
                        wire, v = vals[n]
                        fmt = "<" + cnde.type_format(wire)
                        if wire == "UINT8_256":
                            data += bytes(v)
                        elif isinstance(v, list):
                            data += struct.pack(fmt, *v)
                        else:
                            data += struct.pack(fmt, v)
                    conn.sendall(cnde.pack(cnde.T_DATA, data))
                    time.sleep(period)

        try:
            conn.settimeout(0.2)
            while not self._stop.is_set():
                try:
                    chunk = conn.recv(4096)
                except TimeoutError:
                    continue
                if not chunk:
                    return
                if not answers:
                    continue
                for _c, ftype, data in split.feed(chunk):
                    if ftype == cnde.T_OUTPUT_CONFIG:
                        period_ms = struct.unpack_from("<H", data, 0)[0]
                        asked = [n.strip() for n in data[2:].decode().split(",")
                                 if n.strip()]
                        self.cnde_configs.append((period_ms, asked))
                        known = self.cnde_values()
                        bad = [n for n in asked
                               if n not in known or n in self.cnde_unknown]
                        if bad:
                            msg(3, "NOT_FOUND:" + ",".join(bad))
                        elif not 1 <= period_ms <= 1000:
                            msg(3, "period out of range")
                        else:
                            names, period = asked, period_ms / 1000.0
                            msg(0, ",".join(known[n][0] for n in names))
                    elif ftype == cnde.T_START:
                        if not names:
                            msg(3, "no output configured")
                            continue
                        msg(0)
                        if self.cnde_ends_after_start:
                            return
                        if not sending.is_set():
                            sending.set()
                            threading.Thread(target=pump, daemon=True).start()
                    elif ftype == cnde.T_STOP:
                        sending.clear()
                        msg(0)
                    elif ftype == cnde.T_GET_VERSION:
                        conn.sendall(cnde.pack(
                            cnde.T_GET_VERSION,
                            f"FR20,{self.software_version},V3.9.35-QX,"
                            f"V6.0".encode()))
        except OSError:
            return
        finally:
            sending.clear()
            self.cnde_clients -= 1
            self._status_conn(conn, False)
            with contextlib.suppress(OSError):
                conn.close()

    # --------------------------------------------------------- Lua compiler
    def compile_lua(self, name: str, source: bytes) -> str:
        """The verdict payload the controller would log for this program:
        success, absent function, wrong argument count, or failed
        point-name lookup."""
        text = source.decode("utf-8", "replace")
        defined: set[str] = set()
        for raw in text.splitlines():
            for m in LUA_LOCAL_DEF.finditer(raw.split("--", 1)[0]):
                defined.add(m.group(1) or m.group(2))
        # Names the program itself tests for before calling. Lua resolves
        # globals at run time, so
        #
        #     if type(SetSysNumber) == "function" then SetSysNumber(1, 2) end
        #
        # compiles whether or not the firmware has that function -- and it is
        # how portable controller Lua is written, because a program that must
        # run on several firmwares cannot assume any optional call exists.
        # Treating a guarded name as absent made the fake reject programs the
        # real controller compiles, but only when the guard and the call were
        # on separate lines, which is arbitrary.
        defined |= set(LUA_TYPE_GUARD.findall(text))
        for lineno, raw in enumerate(text.splitlines(), 1):
            line = raw.split("--", 1)[0].strip()
            if not line:
                continue
            m = LUA_CALL.match(line)
            if not m:
                continue
            fn, argtext = m.group(1), m.group(2).strip()
            args = _split_lua_args(argtext)
            where = f"lua_name:/fruser/{name}---line_num:{lineno}---error_info:"
            if fn in defined:
                continue
            if fn not in self.lua_builtins:
                return (f"{where} attempt to call global {fn} "
                        f"(a nil value)")
            lo, hi = self.lua_builtins[fn]
            if not lo <= len(args) <= hi:
                return (f"{where} bad argument #{max(len(args), 1)} to {fn} "
                        f"(Error number of parameters)")
            if fn in self.lua_needs_a_taught_point:
                return (f"{where} failed to query the database "
                        f"(the data does not exist)")
        return "success"

    def _build_user_data(self) -> bytes:
        """fr_user_data.tar.gz, built from this fake's CURRENT stores.

        The real controller's archive is its file tree under root/web/file/;
        the fake's equivalent is whatever has been uploaded to it. Built on
        demand rather than seeded, so causality matches hardware: a listing
        taken after an upload shows the upload. Tests needing a specific tree
        override self.backups["fr_user_data.tar.gz"].
        """
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            def add(path: str, body: bytes) -> None:
                info = tarfile.TarInfo(path)
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))
            for name, body in sorted(self.files.items()):
                add("root/web/file/user/" + name, body)
            for name, body in sorted(self.point_tables.items()):
                add("root/web/file/points/point_table/" + name, body)
            # The power-up auto-load setting, where the FR20 (3.8.1.1 and
            # 3.9.8) keeps it. The real file holds many more sections.
            flag, name = self.state.auto_load
            add("root/web/file/robotcfg/ex_device.config", (
                "[TM_INIT]\n"
                f"TM_AUTO_LOAD_PROG_FLAG = {flag}\n"
                f"TM_AUTO_LOAD_PROG_NAME = {name}\n"
                "TM_LAST_PROG_NAME = /fruser/test.lua\n").encode())
        return buf.getvalue()

    def _build_data_source(self) -> bytes:
        buf = io.BytesIO()
        body = json.dumps({"simulated": True}).encode()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            info = tarfile.TarInfo("datasource/simulated.json")
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
        return buf.getvalue()

    def _build_rblog(self) -> bytes:
        """rblog.tar.gz with the ordering trap intact: the live verdicts are in
        the file with the EARLIER name and mtime, the stale ones in the
        newer-looking file, because the controller clock runs backwards across
        reboots."""
        buf = io.BytesIO()
        members = [
            ("rblog/rblog_2015-01-06_09-58-13.455.log", self.lua_log, 1_000),
            ("rblog/rblog_2026-03-03_16-56-58.504.log", self.stale_lua_log,
             2_000_000_000),
        ]
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for path, lines, mtime in members:
                blob = ("\n".join(lines) + "\n").encode()
                info = tarfile.TarInfo(path)
                info.size = len(blob)
                info.mtime = mtime
                tar.addfile(info, io.BytesIO(blob))
        return buf.getvalue()

    # ------------------------------------------------------------- file ports
    def _open_transfer_port(self, *, upload: bool) -> None:
        """Serve one transfer on the persistent listener."""
        sock = self._xfer_up if upload else self._xfer_down

        def serve():
            conn = self._accept(sock)
            if conn is None:
                return
            try:
                if upload:
                    data = b""
                    while not data.endswith(b"/b/f"):
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        data += chunk
                    # Header widths differ by kind: Lua uses a 10-digit size
                    # (46 bytes total), point tables an 8-digit one (44). A
                    # client that reuses the wrong framing must fail here.
                    if self._pending_upload_kind == "point_table":
                        head, body = data[:44], data[44:-4]
                        # Validate the FORMAT, not just the length: point
                        # tables zero-pad the size to 8 digits, Lua right-aligns
                        # it in 10 with spaces, so "all digits at 4:12"
                        # separates them.
                        size_field = head[4:12]
                        md5_field = head[12:44]
                        if (not head.startswith(b"/f/b")
                                or not size_field.isdigit()
                                or len(md5_field) != 32
                                or not all(c in b"0123456789abcdefABCDEF"
                                           for c in md5_field)):
                            conn.sendall(b"ERROR bad point-table header")
                            self._pending_upload_kind = "lua"
                            return
                        self.point_tables[self._pending_upload] = body
                    else:
                        body = data[46:-4]
                        if self._pending_upload:
                            store = getattr(self, self._pending_upload_store)
                            store[self._pending_upload] = body
                    self._pending_upload_kind = "lua"
                    self._pending_upload_store = "files"
                    conn.sendall(b"SUCCESS")
                else:
                    import hashlib
                    body = self._pending_download or b""
                    # The width is per-transfer: generic downloads are framed
                    # in 46 bytes, and the point-table width is disputed
                    # between the vendor's own two parsers. See
                    # `point_table_download_header`.
                    width = self._pending_download_header
                    total = len(body) + width + 4
                    digits = width - 4 - 32
                    size = (f"{total:{digits}d}" if width == 46
                            else f"{total:0{digits}d}")
                    conn.sendall(b"/f/b" + size.encode()
                                 + hashlib.md5(body).hexdigest().encode()
                                 + body + b"/b/f")
                    self._pending_download_header = 46
            finally:
                conn.close()

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        # Kept for stop() to wait for, and only while they run: a fake that
        # stays up for weeks would hold one finished thread per transfer.
        with self._lock:
            self._transfer_threads = [
                x for x in self._transfer_threads if x.is_alive()] + [t]

    @property
    def upload_port(self) -> int | None:
        return self._xfer_up_port

    @property
    def download_port(self) -> int | None:
        return self._xfer_down_port
