# MQTT

A PLC, a historian or a fleet dashboard that already speaks MQTT does not
have to poll the REST API or hold a WebSocket per robot. With `[mqtt]`
enabled the gateway publishes the robot's state, its latched fault and every
event to one broker, under topics that are the same for every robot.

It is **off by default**, and it is **publish only**: the gateway subscribes
to nothing, so no command can reach a robot through the broker. To command a
robot, use the REST API with a control lease
([Control & safety](control-and-safety.md)).

!!! danger "None of this is a safety function"
    A message on a broker is the last thing a gateway said, not what the arm
    is doing now. Read `ts`, and read `status` before you trust a retained
    `state`. Nothing here is an emergency stop or replaces one. See
    [`SAFETY.md`](safety.md).

## Switch it on

```toml
[mqtt]
enabled = true
robot_id = "fr20-cell1"        # this robot's own topic level
topic_prefix = "plant/hall2"   # the same on every robot of the fleet
# host = "127.0.0.1"           # the broker; port 1883, or 8883 with tls
```

That is enough for a broker on the same machine as the gateway. For a broker
on another machine the gateway refuses to start until the connection is
encrypted and the gateway identifies itself:

```toml
[mqtt]
enabled = true
robot_id = "fr20-cell1"
topic_prefix = "plant/hall2"
host = "10.10.10.10"
tls = true
ca_file = "/etc/fws/broker-ca.pem"       # unset: the system's CAs
username = "fr20-cell1"
password_file = "/etc/fws/mqtt-password" # the password and nothing else
```

- The password has no setting of its own, so it is in no config file, no
  environment listing and no log. A client certificate (`cert_file`,
  `key_file`) can stand in for the user name and password.
- The broker's certificate and host name are always checked. There is no
  switch that turns the check off.
- The gateway dials out to the broker and opens no port for this. If the
  connection reaches a public address it is closed before a byte is sent,
  unless `allow_public_broker = true`. That is judged on the address the
  connection reached, not on the name in the config.
- At the broker, give each robot its own account and let it write only under
  `<topic_prefix>/<robot_id>/#`. The gateway needs no read permission.

`GET /api/v1/system/health` has an `mqtt` block: whether the broker is
connected, the last error, how many messages were sent and how many events
were dropped.

## Topics

Every topic starts with `<topic_prefix>/<robot_id>/`. A prefix is one to
eight levels of letters, digits, `_` and `-`; a robot id is one such level.

| Topic | Retained | QoS | When |
|---|---|---|---|
| `status` | yes | 1 | when the gateway connects, when what it says changes, when the gateway stops, and by the broker when the gateway disappears (last will) |
| `state` | yes | 0 | every `state_period_s` (default 1 s, 0.2 to 60) |
| `fault` | yes | 1 | when the gateway connects and when the fault changes |
| `event/<kind>` | no | 1 | as it happens; the dots of a kind are topic levels: `fault.latched` goes to `event/fault/latched` |

To follow a fleet: `plant/hall2/+/status` is who is online,
`plant/hall2/+/fault` every latched fault, `plant/hall2/+/event/fault/#` the
fault edges of every robot.

Every message is one JSON object with `ts`, the gateway's clock in seconds
since 1970 (UTC) at the moment it was written. A number that is not finite
is `null`.

### `status`

```json
{"schema": "fws.status/1", "online": true, "robot_id": "sim-1",
 "ts": 1798064847.567, "gateway": "0.1.0a20",
 "robot_hardware": "FR5-V1-002(V6.0)", "arm": "fr5",
 "robot_software": "v3.8.5.1", "telemetry_source": "8083",
 "read_only": false}
```

`online: false` comes with a `reason`: "the gateway was stopped" from the
gateway itself, or "the gateway's connection to the broker was lost" from
the broker, as the gateway's last will. The broker publishes the will after
about 1.5 times `keepalive_s` (default 30 s) without a word from the
gateway, and its `ts` is the time the lost connection was made, not the time
it was lost.

`robot_hardware` is the controller's own model string and `arm` the arm the
gateway takes it for (`fr5`, `fr20`), null when the string names no arm it
knows. Both, and `robot_software`, are null until the gateway has read them
from the controller; `status` is then published again.

### `state`

```json
{"ts": 1798064849.632, "schema": "fws.state/1", "fresh": true,
 "age_s": 0.095, "stream_connected": true, "mode": "manual",
 "enabled": null, "estop": false, "program_state": "stopped",
 "program": {"file": null, "line": 0}, "moving": false, "faulted": false,
 "fault": {"main": 0, "sub": 0},
 "joints_deg": [0.0, -90.0, 90.0, -90.0, -90.0, 0.0],
 "tcp": [-497.0, -102.0, 427.0, 180.0, 0.0, 90.0], "safe_outputs": []}
```

It is the document `GET /api/v1/robot/status` serves, made flat, with the
same keys on every robot and every robot software.

- **`null` means not known. It never means false.** A value is null when
  the status frame is not fresh (`fresh: false`), when this robot software's
  frame does not carry the field, or when the field's position in the frame
  is not trusted. `GET /api/v1/robot/status` says which, field by field.
- `age_s` is the age of the status frame the message was made from.
- `mode` is `auto`, `manual` or `drag`; `program_state` is `stopped`,
  `running`, `paused` or `drag`.
- `joints_deg` is J1 to J6 in degrees. `tcp` is x, y, z in mm and rx, ry, rz
  in degrees.
- `safe_outputs` lists the outputs configured under `[safety]`, each with
  `name`, `value` and `safe`.

### `fault`

```json
{"schema": "fws.fault/1", "ts": 1798064848.627, "known": true,
 "faulted": false, "main": 0, "sub": 0, "text": null, "resettable": null,
 "what_to_do": null}
```

From the gateway's 2 Hz poll of the controller's fault code. With a fault
latched, `text`, `resettable` and `what_to_do` are filled in from the
gateway's fault table. `known: false` (with `faulted: null`) means the
controller has not answered the poll.

### `event/<kind>`

```json
{"seq": 1, "ts": 1798064852.496, "action": "motion.stop",
 "actor": "anonymous", "results": {"StopMotion": "ok"},
 "kind": "audit.motion.stop"}
```

The same events as `/ws/events`
([Events, recordings & metrics](events-and-observability.md)): the edges
(`fault.latched`, `fault.cleared`, `program.state`, `telemetry.down`) and
every audited command as `audit.<action>`. `events = ["fault", "program"]`
publishes only those families.

- `seq` counts up by one per event of a gateway run. An event can arrive
  twice (QoS 1 is at least once): tell by `seq`.
- An event that carries `dropped: n` says that `n` events before it were
  lost.

## When the broker is away

The publisher is a thread of its own that reads the gateway's event bus
through a bounded queue, as any other subscriber does. A broker that is
slow, gone or refusing never slows a robot command and never delays a stop.

- The gateway dials again after 1, 2, 5, 10 and then every 30 seconds.
- Events wait in memory, the newest 1000. Older ones are dropped and
  counted, and the count rides on the next event as `dropped`. They do not
  survive a restart of the gateway; the durable record is the gateway's own
  history ([History & backups](history-and-backups.md)).
- `state` does not wait: after a gap the next message is the current state.

## What it does not do

- It takes no commands, and it does not subscribe.
- It asks the controller nothing: the messages are made from the status
  stream and the fault poll the gateway already runs.
- It is not Sparkplug B and not OPC UA. The payloads are plain JSON.
- It speaks MQTT 3.1.1 with a client written for this purpose on Python's
  standard library, so it adds no dependency.

## What has been tested

The test suite runs the publisher against a test broker of its own and,
where the `amqtt` broker and the `paho-mqtt` client are installed, against
that real broker: retained messages reach a late subscriber, and the last
will is published when the gateway's connection dies without a word.
Checked by hand against amqtt 0.12.2 with the gateway's simulator. It has
not been run against Mosquitto, EMQX or HiveMQ, and not with a real arm
behind the gateway.
