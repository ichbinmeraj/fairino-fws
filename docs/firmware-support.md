# Firmware support

FWS talks to the controller in raw XML-RPC, and Fairino changes call shapes,
the status frame and Lua between robot software releases. This page says
which releases FWS supports and how that list is kept current.

The data lives in `fws/support_matrix.py`. The gateway serves it:

```bash
curl -s localhost:8000/api/v1/system/support    # whole matrix + this controller
curl -s localhost:8000/api/v1/system/profile | jq .support   # the short form
```

## Status levels

| Status | Meaning |
|---|---|
| `verified` | This exact build runs on one of our arms and FWS was measured against it (status frame, call shapes, Lua, faults). |
| `upgrade_target` | The release we plan to move to. Call shapes known from Fairino's SDK, nothing measured on a robot yet. |
| `documented` | Fairino published an SDK, so call shapes are known. Never run here: usable with care, not supported. |
| `unlisted` | Not in FWS's release table. Only calls that never changed shape are sent. |
| `unknown` | The controller did not report a readable version. |

## Today

| Robot software | Arm | Status | Controller comms-loss stop |
|---|---|---|---|
| 3.8.5.1 | FR5 | verified | no |
| 3.8.1.1 | FR20, until 17 Dec 2026 | verified | no |
| 3.9.8 | FR20, since 17 Dec 2026 | upgrade target, measured in part (see its row below) | yes |
| 3.7.6 – 4.0.3 (others) | — | documented | from 3.9.4 |

## Every release

Newest first. Each row lists only what the release changes for FWS, the
console or generated programs. Fairino's
[change log](https://fairino-doc-en.readthedocs.io/latest/CobotsManual/version_intro.html)
has the rest. "Shape" means the XML-RPC argument list FWS sends. Where a row
says "measured", it was seen on one of the two arms; everything else comes
from Fairino's SDKs and change log.

<!-- firmware-table:begin (tools/gen_firmware_table.py) -->
| Robot software | Released | Status | Comms-loss stop | What it changes for FWS |
|---|---|---|---|---|
| 4.0.3 | not dated | documented | yes | Known from Fairino's SDKs only: Python 2.3.3 and C++ 2.4.3, both of 24 Dec 2026. Fairino's change log ended at 4.0.2 when it was read on 1 Jan 2027, so no date is given here, and what the controller itself changes is not known.<br>No call FWS sends changes shape. The status data the SDKs read is that of 4.0.2: the CNDE fields and their types, the status structure and the error codes.<br>Fourteen calls for a polishing head are new in the SDK (SetPolishType, PolishingDeviceEnable, GetPolishingState and eleven more); FWS sends none of them. Eight carry the names of Lua functions in the manual's 'Grinding equipment' section, which compiled on the FR5's 3.8.5.1, and the change log lists a 'Grinding Product Process Package Interface Function' under 4.0.2. Whether a controller before 4.0.3 answers them over XML-RPC is not known. |
| 4.0.2 | 2026-11-27 | documented | yes | Factory reset needs the safety password; backup import can skip safety parameters.<br>WeaveSetPara 16 and DataPackageUpgrade 2 arguments.<br>Reported by another site, not measured here: the ROS driver's state stream on 8081 changed layout and a 3.8.4-era reader got wrong joint values with no error; SetLoadCoord takes a fourth value (github.com/TechMagicKK/frcobot_ros2/pull/13). FWS does not parse a status frame whose length has no known layout. |
| 4.0.1 | 2026-10-27 | documented | yes | Configurable safety-stop pause/resume; backup upload and factory restore over port 8082. |
| 4.0.0 | 2026-09-23 | documented | yes | WebApp moves to HTTPS; the command protocol gets a certificate; integrity check at start-up.<br>Encryption covers 8080 (mutual TLS) and UDP 20007 (DTLS); the vendor's 4.0.3 SDK still uses plain XML-RPC on 20003 and CNDE on 20005 (SDK source, Robot.py RPC.__init__). FWS reports the state: GET /system/firmware command_encryption. |
| 3.9.9 | 2026-09-01 | documented | yes | Safety configuration needs a password and produces a PDF report.<br>FT_FindSurface 8, FT_SpiralSearch 6, FT_LinInsertion 7 arguments. |
| 3.9.8 | 2026-07-27 | upgrade target | yes | Tool/work frame and payload set and get over the SDK and 8080.<br>Lua files over 50 MB can be uploaded.<br>GetLuaList dropped; GetLuaListPrepare / GetLuaNameWithID appear (all stay refused: they wedged the RPC channel).<br>Upgrade target: newest 3.9 build on the distributor's download list.<br>Closes the 8083 status stream when the client half-closes its send side (measured on the FR20, 17 Dec 2026); FWS no longer half-closes.<br>657-byte status frame measured on the FR20 (data length 650).<br>The upgrade reset the tool table: slots read zero by number while the active tool kept its offset, and inverse kinematics used the slot (FR20, 17 Dec 2026). FWS refuses sanding generation while they disagree: GET /frames/tool-table.<br>F/T settings moved to /root/robot/dynamic.config, reinstalled with defaults: the sensor comes back inactive and reads exactly 0. FWS reports that as 'off', not as no contact.<br>Neither user.config's tool table nor dynamic.config is in the vendor backup archive: record tool slots and the F/T zero before an upgrade.<br>CNDE (TCP 20005) measured on the FR20, 17 Dec 2026: all 33 FWS fields accepted; joints within 0.0007 deg and TCP within 0.01 mm of the 8083 frame; program state present. Set robot.telemetry_source auto on this release.<br>The upload check runs the script against stub functions: a script that uses a return value can be rejected although it is valid (in the check GetActualTCPPose returns a single 1). Measured on the FR20, 17 Dec 2026.<br>Lua argument counts that compile and ran on the FR20: MoveL 30, MoveJ 29, FT_Control 24, FT_Guard 26, FT_FindSurface 7 (8 is refused as a wrong argument count).<br>The status frame cuts the loaded program's name at 20 characters: FWS reports it as loaded_program_truncated.<br>The command channel is typed: one whole number sent as an integer in a list of doubles is answered with fault -501, 'Value of type INT supplied where type DOUBLE was expected' (GetForwardKin once and GetInverseKinRef three times, on the FR20, 23 Dec 2026); the integer type argument of GetInverseKinRef is accepted as an integer. POST /invoke sends a list in the type FAIRINO's SDK sends it, however the caller wrote its numbers.<br>Joint torque in the status data is not N·m at the joint: compared with the arm's own weight on the FR20 (recordings of 18 and 19 Dec 2026), one unit stood for about 140 N·m on joints 2 and 3, and over CNDE the same six numbers arrive as motor current and as driver torque (23 Dec 2026). GetJointTorques answers that same number. FWS shows it without a unit until a person has compared it with a known torque: docs/joint-torque.md.<br>Run on the FR20, 17 to 22 Dec 2026: 48 program starts through FWS, one of them a program FWS generated (a go-to that ended within 0.02 mm). One stop of a moving program was timed (program stopped after 0.07 s, standstill after 0.27 s, from a 10 Hz log, before the CNDE source); a repeat at full rate is still owed, so this release is not marked verified. |
| 3.9.7 | 2026-06-25 | documented | yes | Lua file input takes a name only, not a path: FWS loads by name from here (documented, to be confirmed on the first arm).<br>MoveL is sent only as a flat list of 31, 33 or 34 values; MoveC only as [58].<br>Lua print(); gripper drop detection stops motion. |
| 3.9.6 | 2026-05-26 | documented | yes | DI deceleration reworked. |
| 3.9.5 | 2026-04-24 | documented | yes | Controller 'safety stop' function; DO/AO read-back instructions.<br>CNDE status channel on TCP 20005 (C++ SDK V3.9.5 changelog): fields asked for and answered by name; see docs/cnde.md. |
| 3.9.4 | 2026-04-08 | documented | yes | Controller comms-loss stop: SetRobotStopOnComDisc / GetRobotStopOnComDisc.<br>Overspeed now stops with an error and disables the arm. |
| 3.9.3 | 2026-02-11 | documented | no | SetOutputResetCtlBoxDO / AO take 2 arguments (reload flag).<br>ServoCart shape becomes 9. |
| 3.9.2 | 2026-01-26 | documented | no | The fault table FWS decodes with (Appendix 1) is this release's.<br>Imports backup packages only from 3.8.7 onward: a 3.8.1.1 or 3.8.5.1 backup cannot be restored into it.<br>FT_RotInsertion shape becomes 8. |
| 3.9.1 | 2025-12-30 | documented | no | Nothing FWS depends on. |
| 3.9.0 | 2025-11-27 | documented | no | Status frame grows to 657 bytes (8083 manual V3.9.0); layout documented only.<br>WebApp 2.0; user configuration backup and rollback. |
| 3.8.7.1 | not dated | documented | no | Nothing FWS depends on. |
| 3.8.7 | 2025-10-21 | documented | no | FT_Control shape becomes 14.<br>Backups from here on can be imported by 3.9.2 and later. |
| 3.8.6 | 2025-09-19 | documented | no | Per-slot reads GetToolCoordWithID / GetWObjCoordWithID / GetTargetPayloadWithID appear; SetLoadCoord shape becomes 4. |
| 3.8.5 | 2025-08-19 | **verified** (FR5, build 3.8.5.1) | no | The FR5 runs build 3.8.5.1: 433-byte status frame.<br>MoveL and MoveC may be sent as one flat list ([33], [58]).<br>3.8.4.1 notes allow a downgrade only to 3.7.6-3.8.4. |
| 3.8.4 | 2025-07-18 | documented | no | MoveL shape becomes 13. |
| 3.8.3 | 2025-06-27 | documented | no | ServoJ shape becomes 8. |
| 3.8.2 | 2025-05-29 | documented | no | MoveL shape becomes 12 or 13. |
| 3.8.1 | 2025-04-14 | **verified** (FR20, build 3.8.1.1) | no | The FR20 ran build 3.8.1.1 (429-byte status frame) until 17 Dec 2026, then went to 3.9.8 through 3.8.2.1.<br>Upgrade first to 3.8.2 at most (Fairino, 'How to update Fairino Robot Software'); the FR20 did 3.8.1.1 -> 3.8.2.1 -> 3.9.8.<br>SDK can download logs and the all-data-source backup. |
| 3.8.0 | 2025-03-03 | documented | no | Nothing FWS depends on. |
| 3.7.8 | 2025-01-20 | documented | no | Upgrade first to 3.8.2 at most, then on: Fairino allows no direct jump from 3.7.8-3.8.1 past 3.8.2. |
| 3.7.6 | 2024-11-18 | documented | no | Oldest release in the call table. |
<!-- firmware-table:end -->

The table is generated from `fws/support_matrix.py` with
`python tools/gen_firmware_table.py`, and a test fails when it is stale.

## Per-firmware facts other code switches on

`support_matrix.facts(version)` and `this_controller.facts` in the route:

- `comms_loss_stop`: the controller can stop the arm by itself when a
  connection drops (`SetRobotStopOnComDisc`, from 3.9.4).
- `program_load`: `full_path` (`/fruser/x.lua`, measured on 3.8) or
  `name_only` (from 3.9.7, per Fairino's change log, not measured).
- `global_speed_in_status`: `true` where the CNDE status's automatic-mode
  speed value was measured to follow `SetSpeed` (an FR20 on 3.9.8, in
  automatic mode with no program running), and `null` on every other
  release: not measured there. `GET /robot/speed` compares that value with
  the speed set through the gateway only where this is `true`
  ([teach and release](teach-and-release.md)).

## Lua argument counts

A Lua call does not take the same number of arguments on every robot
software, and FAIRINO's Lua manual does not always give the number a
controller takes. `MoveL` shows it: the manual gives 33 arguments, the FR5
on 3.8.5.1 takes 33, and the FR20 took 30 on 3.8.1.1 and takes 30 on 3.9.8.
The controller does not always catch a wrong count. 3.8.1.1 refused a
33-argument `MoveL` at upload, but the FR5's upload check passes 32 as well
as 33, and which argument a 32-argument call leaves out is not known.

The table lists what was measured on an arm, by exact build. "Takes" passed
the controller's own check at upload; the last column says whether the call
was also executed. "Refused" was refused at upload. A count in neither
column was never given to that build, and nothing is known about it there.
The manual's column has the count of the function's prototype and, where its
examples differ from it, theirs.

<!-- lua-counts:begin (tools/gen_firmware_table.py) -->
| Robot software | Lua function | Takes | Refused | FAIRINO's Lua manual | How it is known |
|---|---|---|---|---|---|
| 3.8.1.1 | `FT_Control` | 24 | 36 | 21, 23, 26, 35, 36, 37 | FR20, 14 to 16 Dec 2026: programs with 24 ran; the manual's 36 was refused as a wrong argument count (16 Dec). |
| 3.8.1.1 | `FT_Guard` | 26 | - | 26, 27 | FR20, 16 Dec 2026: one program with 26 compiled and executed it with the guard on. A fault followed at the next MoveL; whether the guard caused it is not known. |
| 3.8.1.1 | `MoveJ` | 29 | - | 29 | FR20, 14 to 16 Dec 2026: 55 program starts ran with MoveJ at 29. |
| 3.8.1.1 | `MoveL` | 30 | 33 | 33 | FR20, 14 and 15 Dec 2026: programs with 30 ran; the compiler refused the manual's 33 (15 Dec). |
| 3.8.5.1 | `MoveJ` | 29 | - | 29 | FR5: 29 compiled in the upload-check probe (fws/protocol/lua_firmware.py). |
| 3.8.5.1 | `MoveL` | 33 | 34 | 33 | FR5: the production programs run with 33; the upload check refused 34. It passes 32 too, but what 32 leaves out is not known, so 32 is not accepted here. |
| 3.9.8 | `FT_ComplianceStop` | 0 | - | 0 | FR20, 17 Dec 2026: compiled at upload with no argument; not in a program that ran. |
| 3.9.8 | `FT_Control` | 24 | - | 21, 23, 26, 35, 36, 37 | FR20, 17 Dec 2026: compiled at upload, and is in the program that ran that day. |
| 3.9.8 | `FT_FindSurface` | 7 | 8 | 7 | FR20, 17 Dec 2026: 7 compiled at upload and ran up to the touch; 8 was refused at upload as a wrong argument count. |
| 3.9.8 | `FT_Guard` | 26 | - | 26, 27 | FR20, 17 Dec 2026: compiled at upload, and is in the program that ran that day, where it switches the guard off. A guard switched on has never run on this build. |
| 3.9.8 | `GetActualTCPPose` | 1 | - | no count given | FR20, 17 Dec 2026: compiled at upload, and is in the program that ran that day; the controller's log shows what it returned. |
| 3.9.8 | `GetForwardKin` | 6 | - | no count given | FR20, 17 Dec 2026: compiled at upload, and is in the program that ran that day; the controller's log shows what it returned. |
| 3.9.8 | `GetInverseKinHasSolution` | 3 | - | 3 | FR20, 17 Dec 2026: compiled at upload, and is in the program that ran that day; the controller's log shows what it returned. |
| 3.9.8 | `GetInverseKinRef` | 3 | - | 3 | FR20, 17 Dec 2026: compiled at upload, and is in the program that ran that day; the controller's log shows what it returned. |
| 3.9.8 | `MoveJ` | 29 | - | 29 | FR20, 17 Dec 2026: compiled at upload and executed in five starts of one program; the largest of those moves was 2.3 degrees. |
| 3.9.8 | `MoveL` | 30 | - | 33 | FR20, 17 Dec 2026: compiled at upload, and every program run since uses 30. The manual's 33 was never given to this build. |
| 3.9.8 | `Pause` | 1 | - | 1 | FR20, 17 Dec 2026: compiled at upload, and is in the program that ran that day. |
| 3.9.8 | `WaitMs` | 1 | - | 1 | FR20, since 17 Dec 2026: every program that ran calls it with 1; not probed on its own. |
<!-- lua-counts:end -->

The gateway's Lua check holds a program to the row of the robot software it
is for (`POST /api/v1/lua/lint`, the release check, program templates, and
the MCP tool `fws_lint_lua`):

- a count that build takes passes;
- a count that build refused is an error;
- a count from the manual that was never given to that build is a warning,
  for a person to decide;
- any other count is an error, and the message gives the count that build
  takes.

On a robot software with no rows, and when the robot software is not known,
only what every measured build agrees on is held: a `MoveJ` that is not 29
arguments is an error, and a `MoveL` with 30 or 33 is a warning that says
the count depends on the robot software. A neighbouring build's row is never
borrowed.

To add a build, upload a one-line program per count to that controller, read
the compiler's answer from its log, and add the rows to `LUA_CALLS` in
`fws/support_matrix.py` with how each is known. The same rows are served at
`GET /api/v1/system/support` (`lua_calls`) and are in the data file below
(`lua_argument_counts`).

## Robot software 4.0 and command encryption

Robot software 4.0.0 can encrypt the command protocol. It uses mutual TLS on port 8080 and DTLS on UDP port 20007, both with client certificates. The vendor's 4.0.3 SDK still reaches XML-RPC on 20003 and CNDE on 20005 in plain text. It reads `GetTLSEnableState` and refuses to connect when its own setting disagrees, with error -22.

FWS uses neither 8080 nor 20007, so encryption does not block it. `GET /api/v1/system/firmware` reports the state under `command_encryption`. On 4.0 and later it holds `applies` and `enabled`. Older releases are never asked. A failed read is reported in the response and does not fail the request.

## Use the table from your own code

You do not need to run the gateway to use what it knows.

**As a data file.** [`data/fairino-firmware.json`](data/fairino-firmware.json)
holds every release, the shape of every call per release, and the status
frame layouts with their byte offsets. It is generated from the same tables
the gateway uses (`python tools/gen_firmware_data.py`), and a test fails when
it is stale. Read it from any language:

```
https://raw.githubusercontent.com/ichbinmeraj/fairino-fws/master/docs/data/fairino-firmware.json
```

| Key | What it holds |
|---|---|
| `releases` | One entry per robot software release: date, the vendor SDK that matches, status, where it was verified, whether the controller can stop on a lost connection, how `ProgramLoad` wants the name, known status frame lengths, and notes. |
| `calls` | For each XML-RPC call, the release where each shape first appeared. `"12"` is twelve arguments, `"[33]"` is one flat list of 33 values. |
| `status_frame_layouts` | For each known frame length on port 8083: every field with its offset, `struct` format and size, and whether it was checked on an arm. |
| `lua_argument_counts` | For each build measured on an arm: the argument counts each Lua function took (`accepted`) and was refused with (`refused`), and how that is known. |

The `schema` number goes up only when a key is renamed or removed. Pin a
commit instead of `master` if you need the file not to change under you.

**In Python.** The same tables import with no dependency beyond the standard
library:

```python
from fws import firmware as fw

v = fw.FirmwareVersion.parse("V3.9.8")      # from GetSoftwareVersion
fw.level_of(v)                               # how well this build is known
fw.expect("MoveL", v).shapes                 # ('[31]', '[33]', '[34]')
fw.frame_check(v, 657)["verdict"]            # 'match'
```

A frame whose length has no layout is a frame you cannot read. Refuse it
and say so: a reader that assumes the previous layout gets wrong joint values
and no error.

## Keeping it current

1. **The weekly release watch** (`.github/workflows/fairino-watch.yml`,
   Mondays, or run it by hand) reads Fairino's SDK tags, change log and the
   distributor's download list. For each release FWS does not describe, it
   opens an issue labelled `fairino-release` with the call shapes that
   changed, calls FWS sends listed first.
2. Regenerate the call table: `python -I tools/gen_firmware_wire.py <sdk>
   > fws/protocol/firmware_wire.py`. The table of list element types reads
   the same tags: `python -I tools/gen_wire_elements.py <sdk>
   > fws/protocol/wire_elements.py`.
3. The test suite then fails until `fws/support_matrix.py` has an entry for
   the new release. Write what it changes for FWS and decide whether it
   moves the upgrade target. An SDK can be out before the change log
   lists its release: the SDK for 4.0.3 is of 24 Dec 2026, and the change
   log did not have 4.0.3 on 1 Jan 2027. Such an entry has no date and
   says only what the SDK shows, and the watch reports the change log's
   entry once it is there.
4. When an arm runs a new build, add it to `firmware.SITE_VERIFIED` only
   after the status frame, the Lua shapes FWS generates and a stop have been
   checked on that arm.
