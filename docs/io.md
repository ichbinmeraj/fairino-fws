# Signals, Modbus devices and the gripper

A handling cell is wired, not typed. "DI 3" is the machine door on one cell
and the vacuum switch on the next. This page describes the layer that lets a
person, a panel and a generated program use the cell's inputs and outputs by
what they mean.

!!! danger "None of this is a safety function"
    A signal read or written here travels over a network, through this
    process and through the controller. A door switch, a light curtain or a
    two-hand start that protects a person must be wired to the controller's
    safety inputs or a safety relay. Naming it here lets you see it. It does
    not make the gateway part of the protection.

!!! note "What has been measured"
    Everything on this page runs in the test suite against the simulated
    controller and a simulated Modbus device. On real hardware, reading the
    control-box inputs over RPC is measured on v3.8.5.1. Tool outputs
    (`SetToolDO`, `SetToolAO`), the controller's gripper commands and the
    position of the I/O bytes in the status frame are taken from the vendor
    documents and have not been compared with a real controller. The answers
    say so (`trusted`, `verified`).

## The signal map

One JSON file, `io.json` in `server.data_dir`, served at
`GET /api/v1/io/signals`:

```json
{
  "version": 1,
  "revision": 4,
  "signals": [
    {"name": "door_closed", "kind": "di", "index": 3, "group": "machine"},
    {"name": "vacuum_on", "kind": "tool_do", "index": 0, "writable": true},
    {"name": "spindle_speed", "kind": "ao", "index": 1, "writable": true,
     "scale": 30, "unit": "rpm", "min": 0, "max": 2400, "safe_value": 0},
    {"name": "machine_start", "source": "machine", "kind": "coil",
     "index": 0, "writable": true, "safe_value": 0}
  ],
  "gripper": {"type": "none"}
}
```

| Field | Meaning |
|---|---|
| `name` | Lower case, digits and `_`, up to 40 characters. Written into generated programs. |
| `source` | `controller` (the default), or the name of a Modbus device from `fws.toml`. |
| `kind` | Controller: `di`, `do` (0–15), `ai`, `ao` (0–1), `tool_di`, `tool_do` (0–1), `tool_ai`, `tool_ao` (0). Modbus: `coil`, `discrete_input`, `holding_register`, `input_register`. |
| `index` | The I/O number, or the Modbus address. |
| `writable` | Must be `true` before the gateway will write the signal. Outputs only. |
| `invert` | Digital: the wire is 0 when the signal is true (a normally-closed contact). |
| `scale`, `offset`, `unit` | Analog: `value = raw × scale + offset`. Raw is percent (0–100) for controller analog I/O and the register count for Modbus. |
| `min`, `max` | Analog: a write outside these is refused before it reaches the wire. |
| `bit`, `signed` | Modbus registers: read one bit as a digital signal, or treat the register as signed 16-bit. |
| `safe_value` | Every stop drives the output to this value. See [Stops](#stops). |
| `hazard` | An output that can hurt someone or spoil the part. Writing it to anything but its `safe_value` needs a `reason`, which is kept in the audit trail. |
| `group`, `note` | For people. |

The map refuses a mix-up when it is saved and again when the file is loaded:
two names on one address, one name twice, an index the controller does not
have, an input marked writable, a Modbus signal on a device `fws.toml` does
not name, or a writable signal on a read-only device. A `scale`, `offset`,
`min`, `max` or `safe_value` that is `NaN` or an infinity is refused the
same way: `NaN` is neither under a minimum nor over a maximum, so a limit
that holds one limits nothing. A file that fails on loading is not used.
No signal is named, none of its safe values is driven on a stop, and
`GET /api/v1/system/health` warns with the reason until the file is put
right.

Each controller signal also carries `lua`, the call a controller program uses
for it (`GetDI(3,0)`, `SetToolDO(0,{value},0,0)`). A program generator takes
the call from the map, so a name and its number cannot drift apart.

Replace the map with `PUT /api/v1/io/signals`:

```json
{"signals": [...], "revision": 4, "reason": "vacuum switch moved to tool DI 1",
 "confirm": true}
```

It needs the `config` lease, `confirm` and a `reason`, which goes into the
audit trail with the names added, removed and changed. `revision` is the
revision you edited from; if the map has moved on the answer is `409`. A map
that drops a signal the gripper uses is refused until the gripper is changed.

## Reading

`GET /api/v1/signals/{name}`:

```json
{"name": "door_closed", "value": 1, "raw": 1.0, "source": "rpc",
 "trust": "rpc", "trusted": true, "age_s": 0.0, "error": null,
 "unit": "", "direction": "in"}
```

| `source` | Where the value came from |
|---|---|
| `rpc` | Asked of the controller just now. Inputs only: this firmware has no output readback. |
| `frame` | The 8083 status frame. `trust` is the trust level of that field on this firmware; `trusted` is `false` while the field is only documented. |
| `modbus` | Asked of the device just now. |

A value that cannot be known is `null`, with the reason in `error`: the status
stream is not fresh, the device did not answer. Check `trusted` before acting
on `value`.

An output also shows `commanded`: the last value the gateway wrote, and when.
That is what was sent, not what the output is doing.

`GET /api/v1/signals` returns every signal. It reads controller values from
the status frame only, so it is cheap enough to poll; `?rpc=true` asks the
controller for each input instead.

`GET /api/v1/io` lists every input and output of the controller, named or
not. `?verify=true` also reads the inputs over RPC, lists any that differ from
the frame, and records the comparison as evidence for the frame's trust level.
Use it once on a new firmware with an input switched on.

## Writing

`PUT /api/v1/signals/{name}` with `{"value": 1, "confirm": true}`.

- The signal must be `writable` in the map. `403` otherwise.
- The value must be 0 or 1 for a digital signal and inside `min`..`max` for an
  analog one. `422` otherwise, and nothing is sent.
- A Modbus device must not be `read_only` in `fws.toml`.
- It needs the `motion` lease and `confirm`, like every output write.
- A `hazard` output also needs `"reason": "..."` to leave its safe value.
  Switching it back to the safe value never does.
- A device that refuses answers `502`; one that does not answer, `503`.

There is no route that writes a Modbus address by number. A machine's start
coil is reached by its name or not at all.

This is for setting a cell up, looking at it and testing it. A handshake that
a running program depends on belongs in that program, on the controller, where
it does not wait on a network.

## Modbus devices

Devices are named in `fws.toml` and nowhere else, so the set of hosts the
gateway will dial is fixed when it starts:

```toml
[[modbus.devices]]
name = "machine"
host = "192.168.57.20"
port = 502
unit_id = 1
timeout_s = 1.0
read_only = true      # the default; set false to let signals write to it
```

- Modbus TCP only, functions 1–6. A device on the tool flange's RS-485 is
  reached by the controller, not by this host.
- A device at the robot controller's own address is refused at startup.
- `GET /api/v1/modbus/devices` lists them and when each last answered.
- `GET /api/v1/modbus/devices/{name}/read?table=holding_register&address=10&count=4`
  reads a table by address, to work out or check a signal list. Reading only.

Putting a machine on the robot network is a network change. Decide it
deliberately; the gateway host should stay the only route between the plant
network and the cell.

## The gripper

!!! note "Experimental in the 0.1 line"
    The routes under `/api/v1/gripper` belong to the end effectors, one of
    the two experimental parts of FWS: they can change in any release
    ([Versioning & contract](versioning.md)). The controller's gripper
    commands have not been compared with a real controller ("What has been
    measured" above).

The definition is the `gripper` section of `io.json`, set with
`PUT /api/v1/gripper/config` (`config` lease, `confirm`, `reason`):

**Vacuum cup or pneumatic gripper**

```json
{"gripper": {
   "type": "signals", "name": "vacuum cup", "settle_ms": 300,
   "close": [{"signal": "blow_off", "value": 0},
             {"signal": "vacuum_on", "value": 1}],
   "open":  [{"signal": "vacuum_on", "value": 0},
             {"signal": "blow_off", "value": 1}],
   "gripped_when": {"signal": "vacuum_ok", "value": 1},
   "opened_when": null},
 "reason": "first setup", "confirm": true}
```

`close` and `open` are signal writes, done in order. A condition is
`{"signal", "value"}` for an exact match or `{"signal", "min", "max"}` for
an analog range. The signals may be on the controller or on a Modbus
device, so a gripper behind a Modbus box is the same definition.

**Gripper driven by the controller**

```json
{"gripper": {
   "type": "fairino", "name": "two finger", "index": 1,
   "open_position": 0, "closed_position": 100,
   "speed": 50, "force": 30, "gripped_band": [10, 90]},
 "reason": "first setup", "confirm": true}
```

The gripper itself is set up on the pendant. `gripped_band` is the range
of jaw positions, in percent, that means a part is between the jaws.
Without it a grip cannot be confirmed.

A stored definition that fails its checks is not used, whether an older
gateway stored it or the file was edited by hand: an unknown key, say, or
a condition with `NaN` in it. The gripper then reads as not configured, so
nothing opens or closes and no grip is confirmed.
`GET /api/v1/gripper/config` names the place and the reason in
`stored_error`, and `GET /api/v1/system/health` warns until the definition
is set again with `PUT /api/v1/gripper/config`.

`POST /api/v1/gripper/close` and `POST /api/v1/gripper/open` take
`{"confirm": true}` and the `motion` lease. Opening needs the confirmation as
much as closing: it drops the part.

`GET /api/v1/gripper/state`:

| Field | Values |
|---|---|
| `commanded` | `open`, `closed`, or `null` if the gateway has not commanded it since it started. |
| `state` | `moving` (inside `settle_ms`), `gripped`, `closed_empty`, `closed`, `open`, `not_open`, `unknown`. |
| `grip` | `confirmed`: a sensor says a part is held. `not_confirmed`: the sensor says it is not. `no_sensor`: the definition has nothing to tell by. `unknown`: the sensor could not be read from a trusted source. |
| `part_lost` | Latched when a confirmed grip stops being confirmed while the gripper is commanded closed. Published once as the event `gripper.part_lost`. Cleared by the next open or close. |

A close that was sent is not a part that is held. With no sensor the answer is
`no_sensor`, never `confirmed`.

`part_lost` is a report, not a reaction. The gateway looks four times a second
over a network. A program that carries a part must check the sensor itself
before it moves on.

`POST /gripper/activate` and `POST /gripper/command` still speak the
controller's gripper commands directly, with every argument bounded.

## Stops

Every stop (`POST /motion/stop`, `POST /safety/stop`, the lease watchdog, a
broken lease) drives each signal that has a `safe_value` to it, together with
the outputs in `[safety] safe_outputs`: first, before the program and motion
are touched, and again once the program is stopped.

- Controller outputs, including tool outputs, go through the stop call at the
  front of the driver's queue.
- Modbus outputs are written from their own threads with a 0.5 s limit, so a
  device that does not answer cannot delay the motion stop. A write that did
  not get through is listed in `failed` and makes `ok` false.
- A stop does **not** open the gripper. Dropping the part is rarely the safe
  state. If an output must change on a stop, give its signal a `safe_value`.

`[safety] safe_outputs` in the config file stays the floor: it cannot be
changed through the API. Signal safe values add to it.

They are written after it. A named signal on an output that the config
file lists as well has the last word for that output, and `stop_gaps` in
`GET /io/signals` reports a hazard output whose two values differ. For
the output that runs a sander the gateway looks at both: it starts the
sander only where every write a stop makes to that output is 0
([sanding](sanding.md#what-a-stop-sets-the-sanders-output-to)).

The outputs are commanded, not confirmed. An output that must be off for a
person to be safe needs a hardwired interlock as well.

## Trying it without hardware

`fws --simulator` starts a simulated controller and, when no config file is
given, a simulated Modbus device named `sim_machine`. In tests:

```python
from fws.testing.fake_modbus import FakeModbusDevice

with FakeModbusDevice() as machine:
    machine.discrete_inputs[2] = 1      # "machine ready"
    ...
    assert machine.writes == [("coil", 0, 1)]
```

The simulated controller has `set_input(kind, index, value)` for its inputs
and `hold_part(position)` to put a part between a controller-driven gripper's
jaws.
