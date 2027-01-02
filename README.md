# FWS — Fairino Web Services

[![CI](https://github.com/ichbinmeraj/fairino-fws/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/ichbinmeraj/fairino-fws/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/fairino-fws)](https://pypi.org/project/fairino-fws/)
[![Python](https://img.shields.io/pypi/pyversions/fairino-fws)](https://pypi.org/project/fairino-fws/)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](https://github.com/ichbinmeraj/fairino-fws/blob/master/LICENSE)

A REST and WebSocket gateway for Fairino (FAIRINO) FR-series collaborative
robots, and a tested record of which robot software release does what.

Fairino changes call shapes, the status frame and Lua between releases, and
much of the controller's command set is not in the manuals. FWS maps those
differences so your code does not have to:

- **A firmware support matrix** for robot software 3.7.6 to 4.0.3, with what
  each release changes ([firmware support](https://github.com/ichbinmeraj/fairino-fws/blob/master/docs/firmware-support.md)).
- **594 controller commands** catalogued with their wire shapes, browsable
  over the API.
- **Measured on real arms**: an FR5 on 3.8.5.1 and an FR20 on 3.8.1.1 and
  3.9.8. More than 7,500 tests run with no robot; the ones that need a
  controller get a simulator that reproduces what those controllers really do.
- **Every FR arm as data**: link lengths, masses and inertia for twelve
  models with their sources, a URDF for each without a robot, and a startup
  check that says whether the model agrees with your controller
  ([every Fairino arm](https://github.com/ichbinmeraj/fairino-fws/blob/master/docs/arms.md)).
- **Safe first**: `--read-only` observes a cell and commands nothing.
  Motion needs a lease, limits and confirmations.

It is, in spirit, what ABB's Robot Web Services is for ABB controllers: a
language-agnostic web layer for a robot that did not ship with one. Any
language over HTTP, no vendor SDK in your client.

## Five minutes, no robot needed

```bash
pip install fairino-fws         # the gateway, its console and the simulator
fws --simulator                 # the whole gateway, with a simulated FR5
                                # (--arm fr20 for an FR20, or any FR model)
```

In another terminal:

```bash
curl -s localhost:8000/api/v1/state
```

```json
{"joints":[0.0,-90.0,90.0,-90.0,-90.0,0.0],"tcp":[-497.0,-102.0,427.0,180.0,0.0,90.0],
 "force":[0.0,0.0,0.0,0.0,0.0,0.0],"not_finite":[],"error_main":0,"error_sub":0,
 "stream_connected":true,"age_s":0.062}
```

Ask what this controller's robot software means for you:

```bash
curl -s localhost:8000/api/v1/system/support | jq .this_controller
```

```json
{"software": "v3.8.5.1", "status": "verified", "arm_on_site": "FR5",
 "meaning": "this exact build runs on one of our arms and FWS has been measured against it (status frame, call shapes, Lua, faults)",
 "facts": {"comms_loss_stop": {"value": false, "from": "3.9.4"},
           "program_load": {"value": "full_path"}}}
```

The interactive API is at <http://127.0.0.1:8000/docs>.

For a browser in place of `curl`, start the same gateway with its console:

```bash
fws-console --simulator         # then open http://localhost:8000/console/
```

![The console's Operate page on the simulator: an FR5 drawn in 3D with its orange joint rings, the jog pad, joint angles with limit headroom, joint torque, wrist force and the activity log](https://raw.githubusercontent.com/ichbinmeraj/fairino-fws/master/docs/img/console-operate.png)

Live telemetry, a 3D view that draws the arm in its real shape, jogging,
programs, teaching, I/O, force and faults, served by the gateway itself with
no build step and no CDN
([the console](https://github.com/ichbinmeraj/fairino-fws/blob/master/docs/console.md)).
Its Stop button is a functional stop, not an emergency stop.

## On a real robot, read-only first

```bash
fws --read-only --robot-ip 192.168.58.2
```

The same two calls now answer for your arm. In this mode every command is
refused, so it is safe to point at a running cell:

```json
{"detail":"this gateway is running read-only: it observes the robot and commands nothing, including stop. Use the physical E-stop for emergencies. Restart without read_only to enable commanding."}
```

When you are ready to command the arm, read [`SAFETY.md`](https://github.com/ichbinmeraj/fairino-fws/blob/master/SAFETY.md) first.

---

## Safety

**FWS is not a safety device.** No endpoint is an emergency stop; the only
emergency stop is the physical button wired per ISO 13850. FWS carries no
safety-rated function and is not certified to ISO 10218, ISO/TS 15066,
IEC 61508 or ISO 13849. Its stop endpoints are software functional stops that
depend on a network link, a host, a Python process and controller firmware —
any of which can fail. Read [`SAFETY.md`](https://github.com/ichbinmeraj/fairino-fws/blob/master/SAFETY.md) before connecting it to a
robot.

---

## What it does

- **Live telemetry** — joint angles, TCP pose, force/torque, joint torques,
  program and fault state, over REST and a WebSocket stream (10 Hz by
  default, up to 125 Hz on robot software 3.9.5 and later).
- **Bounded motion** — jogging with server-side limits and an
  inverse-kinematics pre-flight, on top of the controller's own soft limits.
- **Programs** — upload, load, run/pause/resume/stop Lua programs, with
  whole-path validation before a program is started.
- **Files** — list, read, write (with optimistic concurrency), delete, and
  version history for controller programs and point tables.
- **Force & sensors** — read the force/torque sensor, set payload and centre of
  gravity, zero and activate the sensor.
- **Backup & restore** — full controller backup and verified point-table
  restore.
- **History & kept backups** — a durable alarm history and command history,
  scheduled hashed backups that only read the controller, and a restore that
  is planned first and approved every time.
- **The command surface** — the controller's RPC commands are browsable and,
  where safe, directly callable through a gated invoker.
- **A control lock** — motion / config / program domains held by lease with a
  heartbeat and a disconnect watchdog.
- **An operator console** — `fws-console` is the same gateway with a browser
  console at `/console/`: every panel an operator or a developer needs, and
  eleven FR arms drawn in their real shape. `fws` alone serves the API and
  no page.

## Which Fairino tool do I want?

FWS sits next to Fairino's own software rather than replacing it. Use
Fairino's SDKs to call the controller directly from a script on the robot
network, `frcobot_ros2` for MoveIt and ROS 2, RoboDK for offline programming.
Use FWS when you want any language over HTTP, a browser or another host, an
AI agent with leases and confirmations in the way, a simulator in CI, or
firmware differences handled for you. If you already run ROS 2, a read-only
bridge publishes what FWS knows as standard topics
([docs/ros2.md](https://github.com/ichbinmeraj/fairino-fws/blob/master/docs/ros2.md)).

**Building with an AI assistant?** `pip install "fairino-fws[mcp]"`
and run `fws-mcp`: an MCP server that reads the robot, explains faults, lints
Lua and drafts programs, and cannot move the arm ([docs/mcp.md](https://github.com/ichbinmeraj/fairino-fws/blob/master/docs/mcp.md)).
Also point it at
[`docs/llms.txt`](https://github.com/ichbinmeraj/fairino-fws/blob/master/docs/llms.txt) and [`AGENTS.md`](https://github.com/ichbinmeraj/fairino-fws/blob/master/AGENTS.md), and read
[FWS for AI assistants](https://github.com/ichbinmeraj/fairino-fws/blob/master/docs/ai-assistants.md).

To watch it read a simulated cell and be refused a move, run
`python examples/05_mcp_demo.py` ([docs/mcp-demo.md](https://github.com/ichbinmeraj/fairino-fws/blob/master/docs/mcp-demo.md)):

![An assistant's MCP client reading a simulated Fairino cell](https://raw.githubusercontent.com/ichbinmeraj/fairino-fws/master/docs/img/mcp-demo.gif)

## Requirements

- Python 3.11+ (3.11 is the Raspberry Pi OS Bookworm system Python and the
  documented deployment target)
- A Fairino FR-series controller on the network — or none at all, using
  `--simulator`

## Install

```bash
pip install fairino-fws          # from PyPI
# or, from source:
pip install .
# or with Docker:
docker compose up
```

## Quick start

Against the simulator (no hardware):

```bash
fws --simulator
curl http://127.0.0.1:8000/api/v1/state
```

Against a real controller:

```bash
fws --robot-ip 192.168.58.2
```

By default FWS binds to `127.0.0.1`. Reach it from another host over an SSH
tunnel, or bind elsewhere **with authentication configured** — it refuses to
start on a non-loopback address without an API-key file.

## Configuration

Configure by file, environment variable, or CLI flag. Copy
[`fws.toml.example`](https://github.com/ichbinmeraj/fairino-fws/blob/master/fws.toml.example) and edit it, or set `FWS_`-prefixed
environment variables (e.g. `FWS_ROBOT__IP=192.168.58.2`). Every setting is
documented inline in the example file.

## The API

All routes are under `/api/v1`. The full, live specification is served at
`/openapi.json`, with interactive docs at `/docs`. Domains:

| Prefix | What it covers |
|---|---|
| `/state`, `/motion`, `/ws/state` | live state, jog, move, stop, preview, the WebSocket stream |
| `/ws/events`, `/events/stream` | pushed events: commands, faults, watchdog stops |
| `/recordings` | telemetry recordings and the automatic fault dump |
| `/robot`, `/io`, `/frames`, `/gripper` | control layer: pose, I/O, frames, payload, gripper |
| `/signals`, `/io/signals`, `/modbus` | named signals on the controller or a Modbus device, guarded writes by name; one open/close/state interface for any gripper |
| `/model` | the measured kinematic model, served as URDF |
| `/arms` | every FR model: catalogue numbers, link lengths, link masses and centres of mass with their sources, and a URDF without a robot, with inertials when asked |
| `/poses` | named poses: capture, edit, generate a program from them |
| `/programs`, `/execution` | program CRUD, load, run/pause/resume/stop |
| `/files` | controller file manager |
| `/sensors`, `/force` | force/torque, payload, sensor setup |
| `/backup`, `/points` | one-shot backup download and point-table restore |
| `/backups` | kept, hashed backups on a schedule; restore approved each time |
| `/alarms`, `/history` | durable alarm history and command and motion history |
| `/commands`, `/invoke` | the RPC registry and the gated invoker |
| `/system`, `/metrics` | version, health, ports baseline, Prometheus metrics |

Stop and health are never authenticated: a client whose key is wrong or missing
must still be able to stop the arm and probe health.

## Driving it from Python

`pip install fairino-fws` ships a client, so you do not have to reimplement
the control-lease handshake yourself:

```python
from fws.client import FwsClient

with FwsClient("http://localhost:8000") as fws:
    print(fws.state()["joints"])
    with fws.control("motion"):        # acquires, heartbeats, releases
        fws.enable()
        fws.jog(joint=1, direction=1, step=5)
        fws.wait_until_idle()
```

It is dependency-free (urllib), its refusals are typed (`NeedsLease`,
`HeldByAnother`, `NeedsConfirm`), and the lease heartbeat is handled for you —
a renewal that fails is tried again, and if the lease is lost all the same,
the next command raises rather than letting you drive a robot the watchdog
is stopping. From any other language, the OpenAPI spec at `/openapi.json`
generates an equivalent.

## Testing your code against FWS

Your cell logic can run against a fake robot in CI. `fws.testing.gateway()`
starts the whole stack — fake controller, driver, telemetry, the app — on
ephemeral ports:

```python
from fws.testing import gateway

def test_my_cell_logic():
    with gateway() as g:
        assert g.get("/api/v1/state").status_code == 200
        g.controller.trip_fault()          # now handle it
```

For pytest, add `pytest_plugins = ["fws.testing.pytest_plugin"]` to your
conftest and take the `fws_gateway` fixture. The scenario API on the fake
(`trip_fault`, `clear_fault`, `set_joints`, `set_force`,
`corrupt_next_frame`) is a stable surface you can depend on.

The simulator reproduces the quirks that actually bite: StartJOG's wire
argument order, the >270 ms jog start latency, `error 14` while faulted, the
433-byte telemetry frame, and a Lua compiler that rejects what this firmware
really rejects.

## Examples

`examples/` has five runnable programs — read state, jog under a lease, the
full program loop, fault handling, and the MCP demo. They need no robot and no configuration:

```bash
python examples/01_read_state.py
```

Pass `--url http://localhost:8000` to run any of them against a gateway you
started yourself, including one connected to a real arm. Read `SAFETY.md`
first if you do.

## Stability

0.1.0 was the first release without the alpha label. Its code became the
gateway of one cell, with an FR20 on robot software 3.9.8, on 31 Dec
2026. 0.1.1 is 0.1.0 and fixes for what was seen on that arm. The
[changelog](https://github.com/ichbinmeraj/fairino-fws/blob/master/CHANGELOG.md) says of each release what ran on an arm, what is
known to be wrong in it and what was not tested, and of each fix what it
was run on. On other arms and on other robot software releases the code of
these releases has not been run.

Two parts are experimental: sanding (`/api/v1/sanding`) and end effectors
(`/api/v1/cell/end-effectors`, `/api/v1/gripper`). Less of them has run on
real hardware, and their routes can change in any release.

FWS is pre-1.0, but the API surface does not change silently. `openapi.json`
is committed and CI fails if the app drifts from it, so every change is a
reviewed commit; [`VERSIONING.md`](https://github.com/ichbinmeraj/fairino-fws/blob/master/VERSIONING.md) states which changes are
additive (any release) and which are breaking (the next minor release, with
the changelog and CI classification).
The WebSocket streams, which OpenAPI cannot describe, are documented in
[`WEBSOCKETS.md`](https://github.com/ichbinmeraj/fairino-fws/blob/master/WEBSOCKETS.md). On a cell, pin the release you tested:
`fairino-fws==0.1.1`.

## Development

The whole gateway runs against an in-process simulator, so you can develop with
no hardware:

```bash
pip install -e ".[dev]"
pytest -q -n 4       # no robot required; -n 4 runs it on four cores
ruff check fws fws_console tools tests
fws-console --simulator
```

See [`CONTRIBUTING.md`](https://github.com/ichbinmeraj/fairino-fws/blob/master/CONTRIBUTING.md).

## License

FWS is licensed under the [Apache License 2.0](https://github.com/ichbinmeraj/fairino-fws/blob/master/LICENSE) — see also [`NOTICE`](https://github.com/ichbinmeraj/fairino-fws/blob/master/NOTICE).
Copyright © 2026 Meraj Safari.

FWS is an independent project and is not affiliated with or endorsed by
Fairino / FAIR Innovation.
