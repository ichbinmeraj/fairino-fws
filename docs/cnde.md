# The CNDE status channel

FWS can read the robot's live status in two ways:

| Source | Port | How fields are found | Trust |
|---|---|---|---|
| `8083` (default) | TCP 8083 | By position in a fixed frame whose layout changes between releases (`fws/frames.py`) | Each field earns trust by evidence: three matching cross-checks, commands it followed, or a person's attestation (`fws/trust.py`) |
| `cnde` | TCP 20005 | **By name.** FWS sends the names it wants, the controller accepts them by name and replies with their types, then streams exactly those fields | `named`: trusted from the first frame. A cross-check mismatch streak still marks a field `contradicted` |
| `auto` (recommended from 3.9.5) | both | CNDE as soon as the controller accepts a configuration. Until then the 8083 frame stands in: at once when the port is closed, otherwise after 6 s. CNDE is asked again every 5 s, and once accepted it stays the source for the life of the process ([below](#auto-when-the-controller-is-not-there-yet)) | as above |

CNDE is Fairino's own status protocol from robot software **3.9.5**. Its
manual is at `RobotCommunication/cnde_intro.html` in the Fairino docs, and the
vendor SDKs use it in place of the older 20004 feed.

## Why it matters on 3.9.8

The 657-byte 8083 frame of 3.9.x carries no program state that FWS can trust,
so the gateway cannot tell from the stream that a program is running. On the
FR20 that let a background position check open RPC connections during runs.
3.9.8 is slow to accept those, so the live values froze every few seconds.
CNDE always reports `program_state`, plus the Lua line being executed
(`line_number`) and the whole program file name (`cur_lua_file_name`, which the
8083 frame cuts at 20 bytes).

## What FWS asks for

There are two groups of fields:

- **Core fields**, in every CNDE release:
  - program and robot state
  - fault codes and mode
  - joints, TCP and joint torque
  - tool and workpiece numbers
  - control box and tool digital I/O
  - F/T values and whether the sensor is active
  - E-stop and motion done
- **Newer fields**:
  - motion queue length
  - collision state and safety stops
  - enable state
  - tool offset, payload and speed scaling
  - Lua line number, abnormal stop and F/T error
  - program file name

If the controller refuses a name (`NOT_FOUND`), FWS drops it and asks again.
The refused names are listed under `cnde.refused_fields` in
`GET /api/v1/telemetry/layout`. A data frame that is not exactly the
configured size is dropped and counted (`cnde.bad_frames`), never read.

CNDE takes several clients at once, unlike 8083. The output configuration
belongs to FWS's own connection and changes nothing on the controller.

### When the feed ends

FWS takes a feed as ended when no data has come for ten periods, and for
at least a second, or when the controller closes the connection. It then
makes a new connection and asks for the same fields.

- After a connection that had lasted two seconds, the new one is asked for
  at once. CNDE takes several clients, so there is no place to wait for.
- If that brings no feed, the next attempt is made two seconds after the
  loss, which is when the first one was made before 0.1.0a30. An attempt
  at once that is still waiting for the controller then is given up for
  it. So the attempt at once takes the place of a wait, and FWS asks no
  later than it did.
- From then on FWS waits two seconds after each attempt that failed and
  after each connection that ended within two seconds. A feed that keeps
  ending is asked for every two seconds, not in a loop.

The log and `GET /api/v1/system/health` say why a connection ended and for
how long the stream stood still
([When the status connection ends](events-and-observability.md#when-the-status-connection-ends)).

On an FR20 on robot software 3.9.8 the stream stood still for 3.09 s right
after a program start, in 2 of 15 starts on 28 Dec 2026. The gateway then
waited two seconds before every new connection. The 3.09 s fit a feed
that was silent for a second, those two seconds, and the time a new
connection takes. They do not show it: the gateway logged nothing at the
time. Whether that feed was silent or closed, why, and whether that
controller takes a new connection at once are not known. So the new
attempt at once has run on the simulator only.

## Turning it on

```yaml
robot:
  telemetry_source: auto      # or cnde, or 8083
  cnde_port: 20005
  cnde_period_ms: 50          # 8..200; 8 gives 125 Hz, the fastest
server:
  state_stream_max_hz: 50     # the fastest /ws/state may push (?hz=N), up to 125
  recorder_hz: 10             # flight recorder sample rate, up to 125
```

### `auto` when the controller is not there yet

With `auto` the gateway asks for CNDE first, alone, for 6 s. If no
configuration has been accepted by then, or at once when the port is closed,
the 8083 frame stands in, so that status is there whatever the controller
offers. CNDE is asked again every 5 s. When the controller accepts a
configuration and the first CNDE frame is fresh, CNDE becomes the source and
the gateway's 8083 connection is closed, which frees the one client that port
serves. Clients of `/ws/state` stay connected: `source` in the stream changes
from `8083` to `cnde` and the rate goes up.

This is the case of a gateway that starts before its controller answers: both
came back from a power cut, a cable was out, the controller was still
starting. The gateway does not have to be restarted.

While 8083 stands in, `GET /api/v1/system/health` says so:

```json
"telemetry_source": "8083",
"telemetry_source_decision": "8083",
"telemetry_source_note": "The 8083 frame stands in: the controller has not accepted a CNDE configuration on port 20005 (last try: TimeoutError: timed out). It is asked again every 5 s, and CNDE becomes the source when it accepts."
```

`/ws/state` carries the same sentence as `source_note`, and the console's
Controller page shows it. On robot software 3.9.5 or later it is a warning
there: the data is slow where it could be fast.

The switch goes one way. Once CNDE has been accepted it stays the source for
the life of the process. A controller that offered CNDE and then stops is
shown as stale status, not covered by a second channel in the middle of a
run.

On robot software before 3.9.5, which has no CNDE, `auto` asks the closed
port every 5 s for as long as the gateway runs. Use `8083` there.

Until 0.1.0a22 the choice was made once, 6 s after the start, for the life of
the process: a gateway that started while its controller was not reachable
stayed on the 8083 frame, about 10 Hz, until it was restarted.

### Dynamics

Besides positions, torque and the force sensor, FWS asks CNDE for what the arm is doing. Every frame's snapshot, `/ws/state` and the flight recorder carry it under `dynamics`. Each value is a list of six numbers:

| Key | CNDE name | What |
| --- | --- | --- |
| `joint_vel` | `actual_joint_vel` | joint speeds |
| `joint_acc` | `actual_joint_acc` | joint accelerations |
| `joint_current` | `actual_joint_current` | motor currents |
| `joint_temp` | `actual_joint_temp` | drive temperatures |
| `joint_driver_torque` | `joint_driver_torque` | torque reported by each drive |
| `tcp_vel` | `actual_TCP_vel` | tool speed |
| `tcp_force` | `actual_TCP_force` | the controller's computed tool force |
| `ft_raw` | `ft_sensor_raw_data` | force sensor before zeroing |
| `target_joints` | `target_joint_pos` | where the controller is driving the joints |
| `target_joint_vel` | `target_joint_vel` | target joint speeds |
| `target_joint_torque` | `target_joint_torque` | target joint torques |
| `target_tcp` | `target_TCP_pos` | where the controller is driving the tool |

The names and types come from the vendor SDKs. The units are the SDK's, and no guard reads these values. Where one was compared on a real arm it is said below. The console's Drives page (Diagnose) shows joint speed, motor current and drive temperature per joint, beside joint torque. A release that lacks a name refuses it: FWS drops that name, lists it in `refused_fields`, and reports `null` for it.

Seen on the FR20 with robot software 3.9.8 (18 Dec 2026, arm at rest):

- `joint_driver_torque` arrives identical to `joint_current`, value for value ([0.036, 2.765, 0.756, 0.071, 0.005, -0.007]). FWS asks for each by its own name, as both vendor SDKs do, so the controller fills both with the same data. On 23 Dec 2026 joint torque (`actual_joint_torque`) turned out to carry the same numbers too, over 7171 frames: one reading under three names. The SDK gives the current in A and the torque in N·m, and compared with the arm's own weight the number was neither N·m at the joint nor shown to be amperes: [Joint torque](joint-torque.md).
- `target_joint_torque` is on another scale than the reading: in one pose at rest (23 Dec 2026) it was 1.4 times it on joint 2. At rest it is the arm's gravity load, payload included, at 100 N·m per unit: measured in eight poses on 24 Dec 2026 ([joint torque](joint-torque.md#the-target-torque-is-on-another-scale)).
- `joint_acc` reads ±2 to 6.5 °/s² with the arm still, so it is differentiated noise. Filter it before using it.
- `ft_raw` is the sensor before zeroing: about −90 N in z on this sensor.
- `joint_temp` read 41 to 55 °C, with joint 2 the warmest.
- `target_joints` matched the actual joints within 0.0004°.

### Going faster

CNDE can send a frame every 8 ms (125 Hz). FWS reads every frame, so its
guards and `GET /robot/status` always see the newest one. What a client sees
is set separately:

- `/ws/state` pushes 10 times a second unless the client asks for more with
  `?hz=N`, up to `server.state_stream_max_hz`. A rate under 1 is 1, and one
  over the cap is the cap. What is no rate (`abc`, `NaN`) reads as not
  asked.
- The flight recorder samples at `server.recorder_hz`.

On the FR20's Raspberry Pi (robot software 3.9.8) an 8 ms period gives
125 frames a second with no bad frames, for about 2.7% of the CPU. With
`state_stream_max_hz` at 100, `/ws/state?hz=100` delivered about 98 messages
a second. To get every frame on a client, set both to 125.

Before switching a site, compare the two sources on that robot with the arm
still, next to the running gateway. The probe only reads:

```bash
python tools/cnde_probe.py --robot 192.168.57.2 --gateway http://127.0.0.1:8000 --json cnde.json
```

## What has been checked on a real arm

On the FR20 (robot software 3.9.8, QX V3.9.35), on 17 Dec 2026, with the arm still, the probe was run next to the gateway, reading only:
- CNDE accepted all 33 fields FWS asks for, with no type differences.
- Joints matched the gateway's 8083 values within 0.0007°, and TCP within 0.01 mm.
- `program_state` came through, which the 657-byte 8083 frame does not offer in a form FWS can trust.
- `cur_lua_file_name` arrived cut at 20 characters, the same as 8083.

The force block and joint torque start as `documented` on CNDE: shown under a name of their own, `ft_unconfirmed` and `joint_torque_unconfirmed`, and used by no guard. A person attests the force block with `POST /api/v1/telemetry/trust/ft/attest` after seeing the reading follow a push on the tool. Joint torque takes more. The gateway compares it with the controller's answer to `GetJointTorques(1)` while the arm is still ([Trusted status](control-and-safety.md#trusted-status)), and three matches show that the stream holds the controller's own number. They do not show what the number measures, so they confirm nothing: a person attests joint torque with `POST /api/v1/telemetry/trust/joint_torque/attest`, and only after comparing it with a torque that is known ([Joint torque](joint-torque.md)). That it follows the arm is not enough. Attestations, and what the comparisons have shown, are kept in `cnde_trust.json` in the data directory.

Until then:

| Reading | Where the confirmed value would be | Where the unconfirmed reading is |
|---|---|---|
| Force block | `ft` in the stream, `force_torque` in `GET /robot/state`: `null` | `ft_unconfirmed` in the stream; `force_torque_unconfirmed` and `force_torque_trust: "documented"` in `GET /robot/state`; `GET /sensors/force` with `trust: "documented"` |
| Joint torque | `joint_torque` in the stream, `joint_torque_nm` in `GET /robot/state`: `null` | `joint_torque_unconfirmed` in the stream; `joint_torque_reported` and `joint_torque_trust: "documented"` in `GET /robot/state`; `GET /sensors/joint_torques` with `joint_torque_reported`, `unit: null` and `trust: "documented"` |

The console draws both with the label "unconfirmed", the joint torque without a unit. The metric `fws_joint_torque_nm`, the ROS 2 bridge's `effort` and the recorder's `torque1..6` columns read only the confirmed name, so they stay empty until the reading is confirmed. A client that guards on force must read it from `GET /sensors/force` or the stream, and must treat `null` as unknown, never as zero force.

The simulator's CNDE server follows the vendor's protocol and field names. It sends one number as joint torque, current and driver torque, as the FR20 did; the numbers themselves are fixed and follow no load.
