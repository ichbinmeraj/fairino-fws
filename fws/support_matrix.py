"""Which robot software FWS supports, and what each Fairino release changes
for it.

fws/firmware.py answers "what shape does this firmware expect for a call?"
from the SDK Fairino publishes. This module answers the operator's questions
one level up:

    is the firmware on this arm supported, and how well?
    which release are we moving to, and why?
    what does each release change for FWS, the console and generated programs?

It is hand-maintained. tests/test_support_matrix.py fails when
fws/protocol/firmware_wire.py gains a release this matrix does not describe,
so regenerating the call table forces a decision here. The weekly release
watch (tools/fairino_watch.py, .github/workflows/fairino-watch.yml) opens an
issue when Fairino publishes a release, which is the prompt to do both.

Served at GET /api/v1/system/support and summarised in /system/profile.
Stdlib only.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import firmware as fw
from .protocol.firmware_wire import RELEASES

MATRIX_VERSION = 1
#: When a person last checked this file against Fairino's change log.
REVIEWED = "2027-01-01"

#: The oldest release whose controller can stop the arm by itself when the
#: gateway's connection drops (SetRobotStopOnComDisc / GetRobotStopOnComDisc
#: first appear in the SDK for 3.9.4). Below it the only controller-side
#: watchdog is a heartbeat inside the running Lua program.
COMMS_LOSS_STOP_FROM = "3.9.4"

#: From this release Fairino's change log says "Lua file input takes only a
#: name, not a path". FWS loads by full path (/fruser/x.lua) below it, which
#: is what 3.8 needs: a bare name answered 0 there and ran nothing, and by
#: name from it. Documented, not measured; programs_api switches on
#: program_load_form().
PROGRAM_LOAD_NAME_ONLY_FROM = "3.9.7"

#: The release the upgrade plan moves the arms to. Documented only until an
#: arm runs it; then its exact build goes into firmware.SITE_VERIFIED.
UPGRADE_TARGET = "3.9.8"

#: Releases on which the CNDE status's value for the global speed in
#: automatic mode (speed_scaling_auto) was measured to follow SetSpeed. An
#: FR20 on 3.9.8, 25 Dec 2026, in automatic mode with no program running: it
#: read 0.5 at 50 and 1.0 at 100, each within a second of the change, and
#: the manual-mode value (speed_scaling_man) stayed 0.2. Not measured on
#: another release, in manual mode, while a program runs, or after a
#: controller restart. fws/global_speed.py compares only where this says so.
GLOBAL_SPEED_IN_STATUS_MEASURED_ON = ("3.9.8",)

# -- status ------------------------------------------------------------------
VERIFIED = "verified"
TARGET = "upgrade_target"
DOCUMENTED = "documented"
UNLISTED = "unlisted"
UNKNOWN = "unknown"

STATUSES: dict[str, str] = {
    VERIFIED: "this exact build runs on one of our arms and FWS has been "
              "measured against it (status frame, call shapes, Lua, faults)",
    TARGET: "the release our arms are moving to; FWS knows its call shapes "
            "from Fairino's SDK. What has been measured on a robot so far is "
            "in the release's notes; it is not verified until a stop has "
            "been timed there",
    DOCUMENTED: "Fairino published an SDK for it, so FWS knows its call "
                "shapes; never run here. Usable with care, not supported",
    UNLISTED: "not in FWS's release table: only calls that never changed "
              "shape are sent. Regenerate the table and review this matrix",
    UNKNOWN: "the controller did not report a readable version",
}


@dataclass(frozen=True)
class Release:
    version: str
    date: str | None
    #: What the release changes for FWS, the console or generated programs.
    #: Only what matters to us; Fairino's change log has the rest.
    for_fws: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "date": self.date,
            "comms_loss_stop": _at_least(self.version, COMMS_LOSS_STOP_FROM),
            "for_fws": list(self.for_fws),
        }


def _key(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in v.split("."))


def _at_least(v: str, floor: str) -> bool:
    return _key(v) >= _key(floor)


# Sources: Fairino change log (CobotsManual/version_intro, read 16 Dec 2026
# and again 1 Jan 2027) and a diff of firmware_wire.HISTORY for the calls FWS
# sends. Dates are the change log's; a release it does not list has none.
# "Shape" means the XML-RPC argument list FWS sends.
_RELEASES: tuple[Release, ...] = (
    Release("3.7.6", "2024-11-18", (
        "oldest release in the call table",)),
    Release("3.7.8", "2025-01-20", (
        "upgrade first to 3.8.2 at most, then on: Fairino allows no "
        "direct jump from 3.7.8-3.8.1 past 3.8.2",)),
    Release("3.8.0", "2025-03-03"),
    Release("3.8.1", "2025-04-14", (
        "the FR20 ran build 3.8.1.1 (429-byte status frame) until 17 Dec "
        "2026, then went to 3.9.8 through 3.8.2.1",
        "upgrade first to 3.8.2 at most (Fairino, 'How to update Fairino "
        "Robot Software'); the FR20 did 3.8.1.1 -> 3.8.2.1 -> 3.9.8",
        "SDK can download logs and the all-data-source backup",)),
    Release("3.8.2", "2025-05-29", ("MoveL shape becomes 12 or 13",)),
    Release("3.8.3", "2025-06-27", ("ServoJ shape becomes 8",)),
    Release("3.8.4", "2025-07-18", ("MoveL shape becomes 13",)),
    Release("3.8.5", "2025-08-19", (
        "the FR5 runs build 3.8.5.1: 433-byte status frame",
        "MoveL and MoveC may be sent as one flat list ([33], [58])",
        "3.8.4.1 notes allow a downgrade only to 3.7.6-3.8.4",)),
    Release("3.8.6", "2025-09-19", (
        "per-slot reads GetToolCoordWithID / GetWObjCoordWithID / "
        "GetTargetPayloadWithID appear; SetLoadCoord shape becomes 4",)),
    Release("3.8.7", "2025-10-21", (
        "FT_Control shape becomes 14",
        "backups from here on can be imported by 3.9.2 and later",)),
    Release("3.8.7.1", None),
    Release("3.9.0", "2025-11-27", (
        "status frame grows to 657 bytes (8083 manual V3.9.0); layout "
        "documented only",
        "WebApp 2.0; user configuration backup and rollback",)),
    Release("3.9.1", "2025-12-30"),
    Release("3.9.2", "2026-01-26", (
        "the fault table FWS decodes with (Appendix 1) is this release's",
        "imports backup packages only from 3.8.7 onward: a 3.8.1.1 or "
        "3.8.5.1 backup cannot be restored into it",
        "FT_RotInsertion shape becomes 8",)),
    Release("3.9.3", "2026-02-11", (
        "SetOutputResetCtlBoxDO / AO take 2 arguments (reload flag)",
        "ServoCart shape becomes 9",)),
    Release("3.9.4", "2026-04-08", (
        "controller comms-loss stop: SetRobotStopOnComDisc / "
        "GetRobotStopOnComDisc",
        "overspeed now stops with an error and disables the arm",)),
    Release("3.9.5", "2026-04-24", (
        "controller 'safety stop' function; DO/AO read-back instructions",
        "CNDE status channel on TCP 20005 (C++ SDK V3.9.5 changelog): "
        "fields asked for and answered by name; see docs/cnde.md",)),
    Release("3.9.6", "2026-05-26", ("DI deceleration reworked",)),
    Release("3.9.7", "2026-06-25", (
        "Lua file input takes a name only, not a path: FWS loads by name "
        "from here (documented, to be confirmed on the first arm)",
        "MoveL is sent only as a flat list of 31, 33 or 34 values; MoveC "
        "only as [58]",
        "Lua print(); gripper drop detection stops motion",)),
    Release("3.9.8", "2026-07-27", (
        "tool/work frame and payload set and get over the SDK and 8080",
        "Lua files over 50 MB can be uploaded",
        "GetLuaList dropped; GetLuaListPrepare / GetLuaNameWithID appear "
        "(all stay refused: they wedged the RPC channel)",
        "upgrade target: newest 3.9 build on the distributor's download "
        "list",
        "closes the 8083 status stream when the client half-closes its "
        "send side (measured on the FR20, 17 Dec 2026); FWS no longer "
        "half-closes",
        "657-byte status frame measured on the FR20 (data length 650)",
        "the upgrade reset the tool table: slots read zero by number while "
        "the active tool kept its offset, and inverse kinematics used the "
        "slot (FR20, 17 Dec 2026). FWS refuses sanding generation while "
        "they disagree: GET /frames/tool-table",
        "F/T settings moved to /root/robot/dynamic.config, reinstalled "
        "with defaults: the sensor comes back inactive and reads exactly 0. "
        "FWS reports that as 'off', not as no contact",
        "neither user.config's tool table nor dynamic.config is in the "
        "vendor backup archive: record tool slots and the F/T zero before "
        "an upgrade",
        "CNDE (TCP 20005) measured on the FR20, 17 Dec 2026: all 33 FWS "
        "fields accepted; joints within 0.0007 deg and TCP within 0.01 mm "
        "of the 8083 frame; program state present. Set "
        "robot.telemetry_source auto on this release",
        "the upload check runs the script against stub functions: a "
        "script that uses a return value can be rejected although it is "
        "valid (in the check GetActualTCPPose returns a single 1). "
        "Measured on the FR20, 17 Dec 2026",
        "Lua argument counts that compile and ran on the FR20: MoveL 30, "
        "MoveJ 29, FT_Control 24, FT_Guard 26, FT_FindSurface 7 (8 is "
        "refused as a wrong argument count)",
        "the status frame cuts the loaded program's name at 20 "
        "characters: FWS reports it as loaded_program_truncated",
        "the command channel is typed: one whole number sent as an "
        "integer in a list of doubles is answered with fault -501, 'Value "
        "of type INT supplied where type DOUBLE was expected' "
        "(GetForwardKin once and GetInverseKinRef three times, on the "
        "FR20, 23 Dec 2026); the integer type argument of "
        "GetInverseKinRef is accepted as an integer. POST /invoke sends "
        "a list in the type FAIRINO's SDK sends it, however the caller "
        "wrote its numbers",
        "joint torque in the status data is not N·m at the joint: "
        "compared with the arm's own weight on the FR20 (recordings of "
        "18 and 19 Dec 2026), one unit stood for about 140 N·m on joints "
        "2 and 3, and over CNDE the same six numbers arrive as motor "
        "current and as driver torque (23 Dec 2026). GetJointTorques "
        "answers that same number. FWS shows it without a unit until a "
        "person has compared it with a known torque: docs/joint-torque.md",
        "run on the FR20, 17 to 22 Dec 2026: 48 program starts through "
        "FWS, one of them a program FWS generated (a go-to that ended "
        "within 0.02 mm). One stop of a moving program was timed (program "
        "stopped after 0.07 s, standstill after 0.27 s, from a 10 Hz log, "
        "before the CNDE source); a repeat at full rate is still owed, so "
        "this release is not marked verified",)),
    Release("3.9.9", "2026-09-01", (
        "safety configuration needs a password and produces a PDF report",
        "FT_FindSurface 8, FT_SpiralSearch 6, FT_LinInsertion 7 "
        "arguments",)),
    Release("4.0.0", "2026-09-23", (
        "WebApp moves to HTTPS; the command protocol gets a certificate; "
        "integrity check at start-up",
        "encryption covers 8080 (mutual TLS) and UDP 20007 (DTLS); the "
        "vendor's 4.0.3 SDK still uses plain XML-RPC on 20003 and CNDE on "
        "20005 (SDK source, Robot.py RPC.__init__). FWS reports the state: "
        "GET /system/firmware command_encryption",)),
    Release("4.0.1", "2026-10-27", (
        "configurable safety-stop pause/resume; backup upload and factory "
        "restore over port 8082",)),
    Release("4.0.2", "2026-11-27", (
        "factory reset needs the safety password; backup import can skip "
        "safety parameters",
        "WeaveSetPara 16 and DataPackageUpgrade 2 arguments",
        "reported by another site, not measured here: the ROS driver's "
        "state stream on 8081 changed layout and a 3.8.4-era reader got "
        "wrong joint values with no error; SetLoadCoord takes a fourth "
        "value (github.com/TechMagicKK/frcobot_ros2/pull/13). FWS "
        "does not parse a status frame whose length has no known layout",)),
    Release("4.0.3", None, (
        "known from Fairino's SDKs only: Python 2.3.3 and C++ 2.4.3, both "
        "of 24 Dec 2026. Fairino's change log ended at 4.0.2 when it was "
        "read on 1 Jan 2027, so no date is given here, and what the "
        "controller itself changes is not known",
        "no call FWS sends changes shape. The status data the SDKs read is "
        "that of 4.0.2: the CNDE fields and their types, the status "
        "structure and the error codes",
        "fourteen calls for a polishing head are new in the SDK "
        "(SetPolishType, PolishingDeviceEnable, GetPolishingState and "
        "eleven more); FWS sends none of them. Eight carry the names of "
        "Lua functions in the manual's 'Grinding equipment' section, "
        "which compiled on the FR5's 3.8.5.1, and the change log lists a "
        "'Grinding Product Process Package Interface Function' under "
        "4.0.2. Whether a controller before 4.0.3 answers them over "
        "XML-RPC is not known",)),
)

MATRIX: dict[str, Release] = {r.version: r for r in _RELEASES}


def unlisted_in_matrix() -> list[str]:
    """Releases in the call table that this matrix does not describe."""
    return [r[0] for r in RELEASES if r[0] not in MATRIX]


def program_load_form(version: fw.FirmwareVersion | None) -> str | None:
    """How ProgramLoad wants the program named on this firmware:
    "full_path" (/fruser/x.lua), "name_only" (x.lua), or None if unknown."""
    if version is None:
        return None
    if version.parts >= _key(PROGRAM_LOAD_NAME_ONLY_FROM):
        return "name_only"
    return "full_path"


# -- Lua argument counts ------------------------------------------------------
@dataclass(frozen=True)
class LuaCall:
    """How many arguments one Lua function takes on one build, as measured.

    `accepted`: counts the controller took. A program with that count passed
    the controller's own check at upload; `known_by` says whether the call
    was also executed, and how that is known. `refused`: counts that check
    refused. A count in neither list was not tried on that build: nothing is
    known about it there.

    A count the controller takes is not proof the call does what the program
    means: see `known_by` for FT_Guard.
    """
    accepted: tuple[int, ...]
    refused: tuple[int, ...] = ()
    known_by: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"accepted": list(self.accepted),
                "refused": list(self.refused),
                "known_by": self.known_by}


_FR20_398 = ("FR20, 17 Dec 2026: compiled at upload, and is in the "
             "program that ran that day")
_FR20_398_RETURNED = (
    _FR20_398 + "; the controller's log shows what it returned")

#: Lua argument counts measured on an arm, by exact build. The Lua check
#: (fws/lua_lint.py) holds a program to the table of the build it is for;
#: a build that is not here has no table, and a neighbouring build's is not
#: borrowed. The counts are the Lua ones: the XML-RPC lists FWS sends are
#: another matter (fws/protocol/firmware_wire.py).
#:
#: 3.8.5.1 lists only the two moves: nothing else has been measured for
#: this check on the FR5, so it says nothing else about a program there.
LUA_CALLS: dict[str, dict[str, LuaCall]] = {
    "3.8.1.1": {
        "MoveL": LuaCall((30,), (33,), (
            "FR20, 14 and 15 Dec 2026: programs with 30 ran; the compiler "
            "refused the manual's 33 (15 Dec)")),
        "MoveJ": LuaCall((29,), (), (
            "FR20, 14 to 16 Dec 2026: 55 program starts ran with MoveJ at "
            "29")),
        "FT_Control": LuaCall((24,), (36,), (
            "FR20, 14 to 16 Dec 2026: programs with 24 ran; the manual's "
            "36 was refused as a wrong argument count (16 Dec)")),
        "FT_Guard": LuaCall((26,), (), (
            "FR20, 16 Dec 2026: one program with 26 compiled and executed "
            "it with the guard on. A fault followed at the next MoveL; "
            "whether the guard caused it is not known")),
    },
    "3.8.5.1": {
        "MoveL": LuaCall((33,), (34,), (
            "FR5: the production programs run with 33; the upload check "
            "refused 34. It passes 32 too, but what 32 leaves out is not "
            "known, so 32 is not accepted here")),
        "MoveJ": LuaCall((29,), (), (
            "FR5: 29 compiled in the upload-check probe "
            "(fws/protocol/lua_firmware.py)")),
    },
    "3.9.8": {
        "MoveL": LuaCall((30,), (), (
            "FR20, 17 Dec 2026: compiled at upload, and every program run "
            "since uses 30. The manual's 33 was never given to this build")),
        "MoveJ": LuaCall((29,), (), (
            "FR20, 17 Dec 2026: compiled at upload and executed in five "
            "starts of one program; the largest of those moves was 2.3 "
            "degrees")),
        "FT_Control": LuaCall((24,), (), _FR20_398),
        "FT_Guard": LuaCall((26,), (), (
            _FR20_398 + ", where it switches the guard off. A guard "
            "switched on has never run on this build")),
        "FT_FindSurface": LuaCall((7,), (8,), (
            "FR20, 17 Dec 2026: 7 compiled at upload and ran up to the "
            "touch; 8 was refused at upload as a wrong argument count")),
        "FT_ComplianceStop": LuaCall((0,), (), (
            "FR20, 17 Dec 2026: compiled at upload with no argument; not "
            "in a program that ran")),
        "WaitMs": LuaCall((1,), (), (
            "FR20, since 17 Dec 2026: every program that ran calls it with "
            "1; not probed on its own")),
        "Pause": LuaCall((1,), (), _FR20_398),
        "GetActualTCPPose": LuaCall((1,), (), _FR20_398_RETURNED),
        "GetForwardKin": LuaCall((6,), (), _FR20_398_RETURNED),
        "GetInverseKinRef": LuaCall((3,), (), _FR20_398_RETURNED),
        "GetInverseKinHasSolution": LuaCall((3,), (), _FR20_398_RETURNED),
    },
}


def lua_calls(version: fw.FirmwareVersion | None
              ) -> dict[str, LuaCall] | None:
    """The measured Lua argument counts for exactly this build, or None when
    nothing was measured on it. Never a neighbouring build's."""
    if version is None:
        return None
    return LUA_CALLS.get(str(version))


def lua_calls_as_dict(version: fw.FirmwareVersion | None
                      ) -> dict[str, dict[str, Any]] | None:
    table = lua_calls(version)
    if table is None:
        return None
    return {name: call.as_dict() for name, call in sorted(table.items())}


def lua_counts_of(name: str) -> dict[str, LuaCall]:
    """Every measured build's entry for one Lua function, oldest first."""
    return {build: table[name]
            for build, table in sorted(LUA_CALLS.items(),
                                       key=lambda kv: _key(kv[0]))
            if name in table}


def global_speed_in_status(version: fw.FirmwareVersion | None
                           ) -> bool | None:
    """True where the status's automatic-mode speed value was measured to
    follow SetSpeed, on a build of one of those releases. None anywhere
    else: not measured there, which is not the same as measured not to."""
    if (version is not None
            and version.release in GLOBAL_SPEED_IN_STATUS_MEASURED_ON):
        return True
    return None


def facts(version: fw.FirmwareVersion | None) -> dict[str, Any]:
    """Per-firmware behaviour other modules switch on. Each fact says how
    it is known."""
    return {
        "global_speed_in_status": {
            "value": global_speed_in_status(version),
            "measured_on": list(GLOBAL_SPEED_IN_STATUS_MEASURED_ON),
            "known_by": ("measured on an FR20 on 3.9.8 (25 Dec 2026), in "
                         "automatic mode with no program running: the CNDE "
                         "value speed_scaling_auto read 0.5 at 50 and 1.0 "
                         "at 100; not measured on another release, in "
                         "manual mode, while a program runs, or after a "
                         "controller restart"),
        },
        "comms_loss_stop": {
            "value": (None if version is None
                      else version.parts >= _key(COMMS_LOSS_STOP_FROM)),
            "from": COMMS_LOSS_STOP_FROM,
            "known_by": "SDK call table (first sent for 3.9.4)",
        },
        "program_load": {
            "value": program_load_form(version),
            "from": PROGRAM_LOAD_NAME_ONLY_FROM,
            "known_by": ("measured on 3.8.5.1 and 3.8.1.1 (full path); "
                         "Fairino change log 3.9.7 (name only), not measured"),
        },
    }


def status_of(version: fw.FirmwareVersion | None) -> str:
    if version is None:
        return UNKNOWN
    if str(version) in fw.SITE_VERIFIED:
        return VERIFIED
    release = version.release
    if release is None or release not in MATRIX:
        return UNLISTED
    if release == UPGRADE_TARGET:
        return TARGET
    return DOCUMENTED


def _controller(software: str | None,
                version: fw.FirmwareVersion | None) -> dict[str, Any]:
    status = status_of(version)
    release = version.release if version is not None else None
    entry = MATRIX.get(release) if release else None
    newer = ([r.as_dict() for r in _RELEASES
              if version is not None and _key(r.version) > version.parts]
             if version is not None else [])
    return {
        "software": software,
        "version": str(version) if version is not None else None,
        "status": status,
        "meaning": STATUSES[status],
        "arm_on_site": fw.SITE_VERIFIED.get(str(version)) if version else None,
        "comms_loss_stop": (None if version is None
                            else version.parts >= _key(COMMS_LOSS_STOP_FROM)),
        "release": entry.as_dict() if entry else None,
        "facts": facts(version),
        "lua_calls": lua_calls_as_dict(version),
        "newer_releases": newer,
    }


def summary(software: str | None,
            version: fw.FirmwareVersion | None) -> dict[str, Any]:
    """The short block in GET /system/profile."""
    c = _controller(software, version)
    return {
        "status": c["status"],
        "comms_loss_stop": c["comms_loss_stop"],
        "upgrade_target": UPGRADE_TARGET,
        "program_load": program_load_form(version),
        "newer_releases": [r["version"] for r in c["newer_releases"]],
        "detail": "GET /api/v1/system/support",
    }


def report(software: str | None,
           version: fw.FirmwareVersion | None) -> dict[str, Any]:
    """The whole matrix, plus where the connected controller sits in it."""
    return {
        "matrix_version": MATRIX_VERSION,
        "reviewed": REVIEWED,
        "statuses": STATUSES,
        "verified_on_site": dict(fw.SITE_VERIFIED),
        "comms_loss_stop_from": COMMS_LOSS_STOP_FROM,
        "upgrade_target": UPGRADE_TARGET,
        "this_controller": _controller(software, version),
        "releases": [r.as_dict() for r in _RELEASES],
        "lua_calls": {
            build: {name: call.as_dict()
                    for name, call in sorted(table.items())}
            for build, table in sorted(LUA_CALLS.items(),
                                       key=lambda kv: _key(kv[0]))},
        "sources": {
            "change_log": "https://fairino-doc-en.readthedocs.io/latest/"
                          "CobotsManual/version_intro.html",
            "call_shapes": "fws/protocol/firmware_wire.py (one SDK tag per "
                           "robot software release)",
            "release_watch": ".github/workflows/fairino-watch.yml",
        },
    }
