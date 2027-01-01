# Reference & deployment

Two halves. The first is a reference to the API surface, the live specification,
the capability model, the served kinematic model, and the versioning contract.
The second is how to run FWS in earnest — on a Raspberry Pi, configured,
authenticated, and reached from another machine without exposing the robot
network.

!!! danger "FWS is not a safety device"
    No endpoint in FWS is an emergency stop. The only emergency stop is the
    physical button wired per ISO 13850. `POST /api/v1/motion/stop` is a
    software **functional** stop that depends on a network link, a host, a
    Python process and controller firmware — any of which can fail. It stops
    only the motion FWS itself started, and never a Lua program running on the
    controller or a move started from the teach pendant. Keep the physical
    E-stop within reach. See the safety policy before connecting FWS to a robot.

---

## Reference

### The API surface

Every REST route lives under `/api/v1`. The domains:

| Prefix | What it covers |
|---|---|
| `/state`, `/motion`, `/ws/state` | live state, jog, move, stop, preview, the WebSocket stream |
| `/ws/events`, `/events/stream` | pushed events: commands, faults, watchdog stops |
| `/recordings` | telemetry recordings and the automatic fault dump |
| `/robot`, `/io`, `/frames`, `/gripper` | control layer: pose, I/O, frames, payload, gripper |
| `/model` | the measured kinematic model, served as URDF |
| `/poses` | named poses: capture, edit, generate a program from them |
| `/programs`, `/execution` | program CRUD, load, run/pause/resume/stop |
| `/files` | controller file manager |
| `/sensors`, `/force` | force/torque, payload, sensor setup |
| `/backup`, `/points` | one-shot backup download and point-table restore |
| `/backups` | kept, hashed backups on a schedule; restore approved each time |
| `/alarms`, `/history` | durable alarm history and command and motion history |
| `/commands`, `/invoke` | the RPC registry and the gated invoker |
| `/system`, `/metrics` | version, health, boot/ports baseline, Prometheus metrics |

Five paths are always reachable without a key, whatever the configuration:
`POST /api/v1/motion/stop`, `GET /api/v1/system/health`, `/docs`, `/redoc`, and
`/openapi.json`. A client whose key is wrong or missing must still be able to
stop the arm and probe health.

### Raw commands and the type of a number

`POST /api/v1/invoke/{name}` sends one controller command that FWS has no
typed route for, through the same gates: the command's class decides whether
it needs a lease and a confirmation (`GET /api/v1/invoke/policy`), and every
call is audited. `GET /api/v1/invoke/{name}` shows a command's arguments in
wire order.

The controller's command channel is typed, and JSON has one number type. An
FR20 on robot software 3.9.8 answered `GetForwardKin` and `GetInverseKinRef`
with `fault -501: Value of type INT supplied where type DOUBLE was expected`
whenever one whole number in a joint list or a pose arrived as an integer.
So the gateway sends a number in the type FAIRINO's SDK sends it, wherever
the SDK says:

| In the command's entry | What goes out |
|---|---|
| `wire_types`: `int` or `float` | that type; `68` and `68.0` are the same |
| `wire_elements`: `[float]` or `[int]` | every number of the list in that type |
| `wire_elements`: `float` or `int` | that type, for one value the SDK takes out of such a list |
| `wire_types`: `any` or `list`, and nothing in `wire_elements` | as written: `68` as an integer, `68.0` as a double |

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/invoke/GetInverseKinRef \
  -H 'content-type: application/json' \
  -d '{"args": [0, [700, 0, 300, 180, 0, 0], [0, -90, 90, -90, -90, 0]]}'
```

Both lists go out as doubles, and `args_sent` in the answer shows what was
sent. The last row covers the lists the SDK assembles value by value
(`SetAdmittanceParams`, for one): a browser cannot write `68.0` in JSON, so
call those from a client that can. The table of element types is
`fws/protocol/wire_elements.py`, read from the SDK release the command
registry was extracted from.

A number XML-RPC cannot carry is never sent, by this route or any other:
not-a-number, an infinity, or an integer beyond 32 bits. Python reads `NaN`,
`Infinity` and `1e999` from a request body, and its XML-RPC library would
write the first as `<double>nan</double>`. What a controller makes of that
is not known, and a command that moves an arm is no way to find out. The
route answers 422 and names the argument and the element. Below every
route, the driver refuses the same before anything is sent, with full
access too, because this is a rule of the protocol and not a guard. The
stop path is not checked: its arguments are the gateway's own.

A number is also read where it comes in, before anything is asked of the
controller. No request body, URL parameter or header may hold `NaN`, an
infinity, a number too large to be one (`1e999`), or one of those written as
text (`"nan"`, `"inf"`): the route answers 422 and names the place. Nine
places take free-form data and read their numbers themselves, to the same
answer: the arguments of a raw call (two routes), the fields of a template
(build and deploy), the steps of a plan, a hand-written answer for a draft,
the gripper definition, the signal map and the steps of a sequence. Only the
draft differs in form: its answer is a draft that failed, with no program
and the reason in `checks`. A WebSocket has no 422 to give, so `?hz=NaN` on
`/ws/state` reads as no rate asked. A setting is held to the same rule: TOML
has `nan` and `inf` as numbers, and with one of them in `fws.toml` or in an
`FWS_` variable the gateway names the key and does not start.
`tests/test_numbers_from_outside.py` reads the routes from the OpenAPI
document and the settings from their model. A route or a setting that is
added is checked without being listed, and a new place that takes free-form
data fails that test until it is named with the test that covers it.

The other direction has the same rule. A reading from the controller that
holds NaN or an infinity is not passed on as a number, and no answer of any
route holds the tokens `NaN` or `Infinity`: see
[A reading that is not a number](control-and-safety.md#a-reading-that-is-not-a-number).

### The live specification

The specification is the running application, not this page. It is served
by the gateway itself and is always current:

- `GET /openapi.json` — the machine-readable OpenAPI spec. Generate a client
  in any language from it.
- `/docs` — interactive Swagger UI.
- `/redoc` — a reference-style rendering of the same spec.

```bash
curl http://127.0.0.1:8000/openapi.json | jq '.paths | keys'
```

The gateway builds the specification once, in a thread of its own when it
starts, and sends it as stored bytes. Asking for it during a run costs the
`/ws/state` stream nothing. Built inside the first request, as the web
framework does it, it stopped the stream for 0.3 s on a Raspberry Pi 5.

The WebSocket streams (`/ws/state`, `/ws/events`) are **not** in the OpenAPI
spec — OpenAPI cannot describe WebSockets — so their frames are documented
separately in [WebSocket streams](websockets.md) and pinned by tests.

### Capabilities: what this controller actually supports

Firmware differs between controllers. Rather than assume a feature exists, FWS
probes for it and reports what it found.

- `GET /api/v1/capabilities` — the cached result.
- `POST /api/v1/capabilities/refresh` — re-probe now, then return the result.

Probing runs **once at startup** on a background thread (non-fatal, so an
unreachable robot still serves health and the capability report), is cached,
and is refreshable on demand. Every probe is a getter with no side effects —
nothing that moves the arm or changes configuration.

A sweep is 33 calls in a row on the one controller link: one read of the
fault state and 32 probes. Nobody waits on the sweep at startup, so it asks
with the short background timeout (0.4 s), and a probe the controller answers
later than that is `unknown` until a route needs it. A sweep ends itself once
its calls have gone unanswered in a row for 1.5 s, counted from the start of
the first that failed to the end of the latest; any answer ends that run, also
an error code and an answer that cannot be read. What it did not ask is
`unknown`, with the detail `not asked: the controller had not answered for
1.6 s`. A sweep asked for with `POST /api/v1/capabilities/refresh` keeps the
full call timeout and ends itself by the same rule.

Two of the probes, `payload.mass` and `payload.cog`, are not sent while a
program runs or is paused
([why](control-and-safety.md#what-is-not-asked-while-a-program-runs)). They
are `unknown` then, with the detail `FWS did not send this probe`. A sweep
that reaches them before the status stream has delivered a frame asks the
controller for its program state first, once for each, so such a sweep is up
to 35 calls.

The short background timeout is for reads on the loops nobody waits on, and
for nothing else. What a read is, the command table says and not the name of
the call: `IsInDragTeach` is one, `GetTPDStartPose` is not. A call that is
no read keeps the full call timeout on such a loop too.

Each feature is reported in one of three states:

| State | Meaning |
|---|---|
| `available` | The controller answered and said yes. |
| `absent` | The controller answered and said no — a fact about this firmware. |
| `unknown` | FWS could not ask, or could not read the answer. **Not** evidence the feature is missing. |

!!! warning "`unknown` is not `absent`"
    The distinction is load-bearing. A probe that cannot reach the controller,
    or that returns an error while the controller is **faulted** (many getters
    answer `error 14` purely because of a fault; the identical call succeeds
    once it clears), is recorded as `unknown` — never `absent`. The same holds
    when the fault state itself could not be read: it may be a fault, so an
    error code is `unknown` then too. `require()`
    re-probes on `unknown` rather than telling an operator their firmware is
    too old when it is merely unreachable or faulted. Treat `unknown` as "ask
    again", not "unsupported": check the link and
    `POST /api/v1/capabilities/refresh`.

Each feature also carries `since`: the first robot software release whose
vendor SDK sends that call, or `null` when no release does. It is context for
an `absent` verdict ("arrived in 3.8.6, this controller runs 3.8.1.1"), never a
verdict of its own.

### Not covered

A Fairino controller does more than this gateway handles. For the areas
below FWS has **no route, no console page and no test**. They are listed so
that nobody takes silence for support. The same list is in the answer of
`GET /api/v1/capabilities` under `not_covered`, and on the console's
**Diagnose › Capabilities** page.

| Area | What it is | Through the generic command route |
|---|---|---|
| Conveyor tracking | following parts on a moving belt: belt encoder setup, detection and tracking moves | the controller's `Conveyor…` calls are in the command table |
| External axes | a positioner, a linear track or another extra servo axis moved together with the arm | the `ExtAxis…`, `AuxServo…` and `ExtDev…` calls are in the command table |
| Welding | arc and laser welding: the welder link, arc start and end, weaving, seam tracking and wire search | the `ARC…`, `Weld…`, `Weave…` and `WireSearch…` calls are in the command table |
| Vision | a camera that finds the part: calibration against the arm and taking a position from a picture | no call for it is in the command table |
| Palletizing | stacking patterns and layer layouts, which the controller's own web interface builds | no call for it is in the command table |

"In the command table" means [`POST /api/v1/invoke`](#raw-commands-and-the-type-of-a-number)
can send those calls one by one, under that route's own rules for a lease
and a confirmation. They go out as they are: nothing in FWS has tried them
on a robot, and zones, the lease watchdog's stop and the program checks know
nothing about a belt, an extra axis or an arc. `not_covered` gives the number of such calls per area.

Not being covered is not a verdict on the controller. Set these up with the
vendor's own tools, and treat anything built on the generic route as
untested until it has been tried at the cell.

### Firmware: which release this is, and what it expects

FWS sends raw XML-RPC, so every call has a shape the controller must agree
with, and Fairino changes shapes between robot software releases. `MoveL` took
twelve arguments up to 3.8.1, thirteen by 3.8.4, and one flat list of 33 values
from 3.8.5. FWS reads the controller's version (`GetSoftwareVersion`) and
checks what it is about to send against a table of all published releases
(3.7.6 to 4.0.2), generated from the SDK Fairino tags for each one.

- `GET /api/v1/system/firmware` — the version, how well FWS knows it, whether
  the 8083 status frame has the length that version should send, and every
  call the gateway sends next to the shape this firmware expects.
  `?refresh=true` reads the version again.

| `level` | Meaning |
|---|---|
| `verified` | This exact version has run against FWS on a robot (v3.8.5.1 on an FR5, v3.8.1.1 on an FR20). |
| `documented` | Fairino published an SDK for this release; shapes come from it and were not measured here. |
| `between` | Inside the published range but not a tagged release; a call is known only if both neighbouring releases agree. |
| `newer`, `older` | Outside the table; a call is known only if its shape has never changed. |
| `unknown` | The version could not be read. Treated like the strictest case, never assumed. |

What FWS does with it:

- **A call whose shape is known and does not match is not sent.** This applies
  to anything that moves or changes configuration.
- **A motion call whose shape is not known for this firmware, and has changed
  before, is not sent.** After a firmware upgrade to a release newer than the
  table, `MoveL` is refused until the table is regenerated
  (`tools/gen_firmware_wire.py`) or `robot.trust_unlisted_firmware = true`
  accepts the newest known shape. Calls that have never changed shape (jog,
  program run) keep working.
- **Stops and reads are never held back.** A stop is sent whatever the
  firmware is, without waiting for the version to be read.
- `MoveL` is built in the shape the detected firmware takes. Only the 33-value
  list has run on a robot; make the first linear move on any other release a
  short one at low speed.

The table is what the vendor's SDK *sends*, which is evidence and not a
measurement. The capability probe above stays the authority on what a
controller answers; where the two disagree, the report lists it under
`probe_differences`.

The response groups features by domain and counts the states. Note that the
legacy `unavailable` count sums `absent` and `unknown`, which are two different
things — read the per-state counts instead:

```json
{
  "probed_at": 1755400000.0,
  "total": 31,
  "available": 24,
  "absent": 2,
  "unknown": 5,
  "unavailable": 7,
  "groups": { "identity": { "version": { "available": true, "state": "available", "method": "GetSoftwareVersion" } } }
}
```

!!! note "Some probes are unmeasured on hardware"
    A few probes (for example the gripper getters) have not yet been exercised
    on a real arm. A gripper that is not fitted answers the getters with zeros
    rather than an error, so `available` there means the *method* answered, not
    that a gripper is physically present.

### The served model (URDF)

FWS serves a URDF of the arm so RViz, Foxglove, a three.js scene or a digital
shadow work straight off `/ws/state` with nothing else installed. No URDF
matched to this firmware is published anywhere, and the vendor's URDF (for a
different software version) is measurably worse than the controller's own
numbers.

- `GET /api/v1/model` — provenance, the kinematic chain, flange offset, joint
  limits, and a pointer to the URDF.
- `GET /api/v1/model/urdf` — the URDF itself, `application/xml`, in metres (the
  internal model is millimetres; URDF requires metres).

Query parameters on `/model/urdf`:

| Parameter | Default | Effect |
|---|---|---|
| `visuals` | `primitives` | `primitives` draws stand-in cylinders so a viewer shows an arm; `none` omits all visual geometry — use it for anything that computes rather than draws. |
| `name` | `fr5` | the `<robot name="…">` (max 64 chars). |

```bash
# pure kinematics, no stand-in geometry
curl "http://127.0.0.1:8000/api/v1/model/urdf?visuals=none" -o fr5.urdf
```

That is the arm the gateway is connected to. Every other FR model has a
published chain and a URDF too, and they need no robot:

- `GET /api/v1/arms` — every model: catalogue numbers, link lengths and how
  far to trust them.
- `GET /api/v1/arms/{arm}` — one model (`fr10`, `fr5-wml`, ...) with the
  source of every number. `dynamics` holds each link's mass, centre of mass
  and inertia tensor where FAIRINO publishes them, and is null where it does
  not.
- `GET /api/v1/arms/{arm}/urdf` — its URDF, with the same `visuals` and `name`
  parameters. `dynamics=published` adds a mass, a centre of mass and an
  inertia tensor per link and an effort limit per joint, for a simulator. It
  answers 422 with the reason for a model that has none to give.

[Every Fairino arm](arms.md) has the table and says what each row rests on.

**Provenance.** The built-in FR5 chain was fitted against the `GetForwardKin`
of the FR5 this project runs, over 59 sampled joint configurations: 0.0000 mm
RMS, 0.000035 mm worst case. It is an FR5 with a 922 mm reach. When the gateway
starts it compares the chain with the connected controller, and `fit` in
`GET /api/v1/model` says what it found
([With a robot connected](arms.md#with-a-robot-connected)). The joint
`<limit>` values are the
controller's own soft limits when it will report them; when it will not, the
URDF falls back to a full turn per joint rather than inventing a tighter bound
that would make a planner refuse reachable poses. The model is served even when
the robot is unreachable, so you can open it on a laptop with the cell powered
down.

One case is refused. When the controller names an FR model and the gateway
holds no chain checked against that controller, both routes answer 404 and
name the model's published URDF under `/arms`. A URL that means "this arm"
never returns another model's lengths.

!!! warning "The visuals are a stand-in, and the rendering is unverified"
    The visual geometry is a set of primitive cylinders derived from the link
    lengths — a recognisable arm, not the real shell. The
    [console](console.md) draws that from FAIRINO's own meshes.

    The FR5 *chain* is hardware-verified on the FR5 this project runs: the
    console renders from these same numbers and compares its forward kinematics
    against the controller-reported TCP on every frame, holding 0.00 mm on that
    arm, and this URDF is a transcription of that chain pinned by test. What
    has **not** been done is an
    end-to-end check of this URDF inside a consumer (RViz, Foxglove, …) against
    the live arm. Treat the rendering as unverified until you have done that
    check yourself.

### Versioning & the contract

FWS is pre-1.0, but the API surface does not change silently.

- The REST surface at `/api/v1`, as described by `/openapi.json`, is under
  contract. A canonical copy of the spec is committed to the repository, and CI
  fails if the running app's surface drifts from it (a semantic comparison, not
  byte-exact). There are no silent surface changes, even before 1.0.
- **Additive changes** — a new route, a new optional field — arrive in any
  release without notice, because they cannot break a client that was not using
  them.
- **Breaking changes** — a removed route, a new required field, a changed type —
  are never silent: each is called out in the changelog and flagged by the
  contract-classification CI. From 0.1.0 on they wait for the next minor
  release (0.2.0), except in the two experimental parts, sanding and end
  effectors, where they can come in any release.

!!! note "Pin the release you tested"
    On a cell, pin the exact release you tested against, so that an upgrade
    is a decision:

    ```
    fairino-fws==0.1.0
    ```

    A compatible-release pin (`fairino-fws~=0.1.0`) takes the later releases
    of the 0.1 line and never 0.2.0. They carry no breaking change outside
    the experimental parts, but a fix can change what a failure answers, so
    read the changelog before you take one. The full additive-vs-breaking
    table is in [Versioning &amp; contract](versioning.md).

---

## Deployment

### Target: Raspberry Pi

The documented deployment target is a Raspberry Pi running Raspberry Pi OS
Bookworm, whose system Python is 3.11 — the minimum FWS supports. The Pi sits
with the robot network on one interface and your network on another.

```bash
python3 --version          # expect 3.11.x on Bookworm
pip install fairino-fws
fws --robot-ip 192.168.57.2
```

Install from source or via Docker instead if you prefer:

```bash
pip install .
# or
docker compose up
```

For an always-on install, use the systemd unit shipped at `deploy/fws.service`.
It runs FWS as an unprivileged `fws` user, restarts **cold** on failure (FWS
holds no lock and resumes no motion across a restart — an auto-restart that
resumed motion would be a hazard), and confines the process to loopback and the
robot LAN at the kernel level:

```ini
IPAddressAllow=127.0.0.1/32 192.168.57.0/24
IPAddressDeny=any
```

```bash
sudo cp deploy/fws.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now fws
```

#### Updating an install

Upgrade between programs, never while one runs, and keep the way back:

1. Check that no program is running (`program_state` in `GET /api/v1/robot/status`).
2. Note the installed wheels (`pip freeze`), and copy the config file and any
   systemd drop-ins. That is the rollback point.
3. Check each new wheel's sha256, then install it with `pip install
   --no-deps --force-reinstall`. Before the restart, run the new version's
   `fws --check --config <your file>` as the user the service runs as: it
   names a setting the new version refuses while the old one still runs.
   Then restart the service.
4. Within a minute, `GET /api/v1/system/health` should show the link fresh.
   If it does not, reinstall the old wheels, restore the config and restart.

Settings changed for the service go in a drop-in such as
`/etc/systemd/system/fws.service.d/override.conf` (`Environment=FWS_...`),
which wins over the config file. Write a drop-in with an editor or
`sudo tee` fed from the file you mean to write, never from a pipeline that
also carries a sudo password: on the FR20 cell (17 Dec 2026) a deploy script
that did so wrote the password into a world-readable drop-in. Give drop-ins
mode 644 only when they hold no secret, and keep secrets in files the `fws`
user alone can read.

### Configuration

Configure by config file, environment variable, or CLI flag. Precedence is:

```
CLI flags  >  environment  >  config file  >  defaults
```

Every default is the refusing, secure one — you loosen deliberately, not by
accident.

A section or a setting the gateway does not know is refused, wherever it
comes from: the file, an environment variable or a flag. The gateway does not
start, and `fws --check` says which name it was, where it stands and which
known name is nearest:

```text
$ fws --config /etc/fws/fws.toml --check
fws: configuration error: The gateway does not start with a setting it does not know: a limit that was mistyped would be a limit that is not in force.
  [limits] has no setting z_flor_mm (in /etc/fws/fws.toml). Did you mean z_floor_mm?
```

The same goes for a variable: `FWS_LIMITS__Z_FLOR_MM` is refused, and so is
`FWS_LIMTS__Z_FLOOR_MM`, whose section is mistyped. A variable can also give
a whole section as a table, `FWS_LIMITS='{"z_floor_mm": 120}'`; the names in
the table are held to the same, and `FWS_LIMTS='{"z_floor_mm": 120}'` is
refused for its own name. Any other name without a double underscore
(`FWS_CONFIG`, `FWS_URL`, `FWS_API_KEY`) is not a setting and is left alone.
A variable set in a systemd drop-in is read when the service starts, not by a
`fws --check` typed in a shell, so a mistyped one shows as a service that does
not start, with these lines in its journal.

A setting of the wrong kind is refused without repeating what was typed, so a
password written without its quotes does not go to the terminal or into the
journal. The gateway's own refusals name what they are about where that is the
point: an address that is not one, a file that is not there.

Up to 0.1.0a24 this held for a section only. A mistyped setting inside a
section passed `fws --check` and did nothing: `z_flor_mm = 120` under
`[limits]` gave "configuration OK" and a gateway with no floor. No setting has
been removed since the first release, so a newer version refuses only a name
that never was a setting.

The same setting three ways — the controller IP. `192.168.57.2` is the
default (the user LAN port); the teach port is `192.168.58.2`.

```bash
fws --robot-ip 192.168.57.2                 # CLI (highest precedence)
FWS_ROBOT__IP=192.168.57.2 fws              # environment
```

```toml
# fws.toml (lowest of the three)
[robot]
ip = "192.168.57.2"
```

Environment variables take the `FWS_` prefix and nest with a double underscore:
`FWS_ROBOT__IP` sets `robot.ip`, `FWS_SERVER__BIND_HOST` sets
`server.bind_host`. Copy `fws.toml.example`, edit it, and point FWS at it:

```bash
fws --config /etc/fws/fws.toml
# or
FWS_CONFIG=/etc/fws/fws.toml fws
```

These flags tell you what is installed and check a configuration before you commit to it:

```bash
fws --version       # print the installed version
fws --check         # validate config and the startup safety gate, then exit
fws --print-config  # print the fully-resolved config and exit (passwords redacted)
```

`fws --check` and the lines at a start end with the motion limits a request
is held to. A setting that is mistyped is refused; a value that is typed right
and is not the one that was meant is only seen, and this is where:

```text
$ fws --config /etc/fws/fws.toml --check
configuration OK
  robot            192.168.57.2:20003
  ...
  limits           jog step 15 deg (joint), 50 mm (linear), 15 deg (rotation); speed up to 30 %; 0.5 deg inside the joint limits; floor z 120 mm
```

Without `limits.z_floor_mm` the line ends with "no floor (limits.z_floor_mm
is not set)". Under full access it begins with "NOT IN FORCE under full
access", because full access lifts every one of these limits.
`GET /api/v1/system/health` gives the same values to a program under
`config.limits`, with `in_force`, and with `z_floor_mm: null` when there is
no floor.

Three more work on reference data and exit. They read no config and need no
robot:

```bash
fws --arms                        # every FR arm: link lengths and trust
fws --urdf fr10 > fr10.urdf       # a URDF for any FR arm
fws --urdf fr10 --visuals none    # the same, without stand-in cylinders
fws --urdf fr10 --dynamics published      # with inertials, for a simulator
fws --check-urdf my_fr10.urdf --arm fr10  # someone else's URDF against the reference
```

`--check-urdf` exits 0 when the file's link lengths, centres of mass and
inertia tensors agree with the reference, 1 when they do not, and 2 when it
could not read the file. [Every Fairino arm](arms.md#check-a-file-yourself)
shows what it prints.

!!! note "Optional features are off by default"
    Feature flags such as `enable_movel`, `enable_command_passthrough`, and the
    controller-service integrations (FTP, telnet shell, qconn, Lua validator)
    are all off unless you turn them on. `enable_movel` in particular is off
    because MoveL's argument layout produced an unintended ~300 mm motion and a
    controller fault on firmware v3.8.5.1 — verify on the simulator before
    enabling it. `--full-access` turns off **every** software guard at once and
    is only for a cell you control physically; see the safety policy.

!!! warning "Read-only mode also refuses to stop"
    `server.read_only` (or `--read-only`) serves only GET/HEAD/OPTIONS and the
    telemetry WebSocket — including refusing `POST /motion/stop`, because a
    gateway that can stop a program someone else started is not read-only. In
    that mode the physical E-stop is your only stop.

### The log

The gateway writes to its standard output and error. Under the shipped unit
both go to the journal:

```bash
journalctl -u fws -f            # follow it
journalctl -u fws -b            # since this boot
journalctl -u fws | head -n 3   # its oldest lines: how far back it reaches
```

Three kinds of line stand in it.

**The lines of a start** are the settings in force, the same lines
`fws --check` prints.

**The gateway's own lines** say what happened, as it happens: a status
connection that ended, why a request was refused or failed, a controller
that answered with an HTTP error, the watchdog's stop, what a shutdown did.
Two from the simulator, with its controller taken away:

```text
8083 status connection 1 ended after 75.4 s and 752 frames: controller closed the stream
GET /api/v1/errors -> 503: GetRobotErrorCode: transport error: [Errno 111] Connection refused
```

**The web server's line for a request**:

```text
INFO:     127.0.0.1:39308 - "POST /api/v1/control HTTP/1.1" 201 Created
```

`server.access_log` says which requests get such a line:

| `access_log` | A line for |
|---|---|
| `all`, unless you set another | every request. Every version before this setting wrote that |
| `changes` | a request that can change something, which is every method but GET, HEAD and OPTIONS; and a request that was refused or failed, which is every answer from 400 up. The keep-alive of a control lease (`POST /api/v1/control/heartbeat`) gets none while it goes well |
| `off` | no request |

The lines of a start and the gateway's own lines are written whichever it
is. So is the web server's line for a WebSocket that opens. A request that
failed therefore has two lines: the server's, with the status and the
address it came from, and the gateway's, with the reason. A key in a query
string is struck out of a line (`key=REDACTED`).

**Why set `changes`.** Programs and pages read the gateway all the time,
and the line of a read that went well says that nothing happened. One
console page left open on Operate while it held control caused 36 request
lines in 30 seconds on the simulator, all of them reads and keep-alives that
went well: about 100,000 lines a day. With `changes` the same page caused
none. A journal has a size, and these lines fill it. On an FR20 cell the
journal reached back less than ten hours when it was read on 1 Jan 2027, by
the site's notes because of the request lines. Whether the gateway had
written anything the evening before, when a device's feed was lost, could
not be read there any more.

```toml
[server]
access_log = "changes"
```

or `FWS_SERVER__ACCESS_LOG=changes`.

**Before you set it**, make sure that no program of yours reads request
lines out of the journal: a monitor that counts them, or a client that
looks there for other clients. At that cell one does. Before it starts a
program it looks through the last half minute of request lines, to see
whether a console page is open or another client is reading. With `changes`
it would find no read and take that for quiet. That is why `all` stays what
a gateway does unless told: a default that changed under such a program
would have switched its check off without a word. A site that has to show
who read what keeps `all` too, and gives its journal the room for it. A
read that was refused for its key is written in every setting but `off`.

A log without reads can be taken for a gateway that nobody asked. So
`fws --check`, the lines of a start and `GET /api/v1/system/health`, under
`config.access_log`, say which requests get a line:

```text
  access_log       all -- every request writes a line (access_log = "changes" leaves out the reads that went well)
```

The log is text for a person. Who commanded what is in the
[audit trail](events-and-observability.md#get-apiv1events-the-audit-trail),
which a program can read and which can be kept in a file; it records no
reads either. How much the journal keeps is the journal's own setting and
not the gateway's: `journalctl --disk-usage` shows what it holds, and
`SystemMaxUse=` in `journald.conf` is its limit.

### Authentication

Authentication is by API key, and it is only meaningful once FWS binds beyond
loopback. Keys live in a file — one per line, `#` comments ignored, with an
optional audit label after a space:

```
# /etc/fws/api-keys  (chmod 600, owned by the fws user)
3f9c1b…longrandomkey    ci-runner
a17d90…anotherkey       office-laptop
```

Generate a key with real entropy:

```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

Point FWS at the file:

```toml
[auth]
api_keys_file = "/etc/fws/api-keys"
```

Clients send the key in the `X-API-Key` header, on WebSockets too. A browser
cannot set a header on a WebSocket handshake and sends the key as a
subprotocol ([Events](events-and-observability.md#authentication)). The key
never goes in the URL, which is written to access logs:

```bash
curl -H "X-API-Key: 3f9c1b…longrandomkey" http://127.0.0.1:8000/api/v1/state
```

Keys are held as SHA-256 digests and compared in constant time. Stop, health
and the doc endpoints are never authenticated — an unreachable stop is worse
than a nuisance stop, and an orchestrator that holds no key must still be able
to probe health.

!!! warning "The refusing defaults"
    - FWS **refuses to start** on any non-loopback bind with no
      `api_keys_file`. Bind loopback and tunnel, or configure auth — it will
      not warn and serve the unsafe combination.
    - A named key file that parses to **zero** usable keys (emptied, truncated,
      every line commented) is a refusal, not a fallback: FWS `401`s every
      request rather than serving them unauthenticated. Enforcement keys off
      "a file was named", not "keys were loaded".
    - The privileged controller services (telnet shell, qconn) reach a
      root-equivalent path and require auth **even on loopback**; FWS refuses to
      start with them enabled and no key file.

### Reaching it from another machine: the SSH tunnel

FWS binds `127.0.0.1:8000` by default and installs **no CORS handling** by
design — it is not meant to be called from arbitrary browser origins, and the
robot network is never proxied. To reach it from your workstation, forward the
port over SSH rather than binding wider:

```bash
ssh -L 8000:localhost:8000 user@<gateway-host>
# then, locally:
curl http://127.0.0.1:8000/api/v1/state
```

The tunnel gives you a loopback endpoint on your own machine, authenticated by
SSH, with nothing new exposed on either network. Binding to a non-loopback
address is supported — but only with `api_keys_file` configured, and FWS
enforces that at startup.

### The controller network & ports

FWS assumes it runs on a host with the robot network on one interface and your
network on another, and that it is the only thing on the robot network besides
the controller. It talks to the controller on these ports:

| Port | Purpose |
|---|---|
| 20003 | XML-RPC command channel (default `rpc_port`; single-writer — one lock serialises every call) |
| 8083 | telemetry stream (`telemetry_port`); single-client — accepts a second TCP connection but then sends no frame, so a connect test says nothing. `stream_connected` in health is the honest signal |
| 20010 / 20011 | file upload / download (`upload_port` / `download_port`; open on demand, ~250 ms after the RPC) |
| 20002 / 20004 | additional robot control channels |

The controller also exposes base QNX services on the robot LAN. FWS keeps
integrations with all of these **off by default** and gates any it uses behind
its own auth and audit:

| Port | Service | Notes |
|---|---|---|
| 21 | FTP | file get/put; a Lua put this way bypasses the compile-and-register step |
| 23 | telnet | a **root shell** on the controller; requires auth configured |
| 8000 | qconn | QNX target agent, **unauthenticated root by design**; requires auth configured |
| 8060 | Lua validator | compile-check without uploading; the least-proven path |
| 8061 / 8062 | internal single-client listeners | state feedback / file receive |

!!! note "8060–8062 read backwards, and 8000 is two different things"
    Ports 8060–8062 are single-client listeners whose reachability reads
    *inverted*: a **refused** connection means a live client is attached
    (healthy); an **accepting** socket means nobody is consuming it. `8060`
    unattached, for example, means the arm moves and reports normally but no
    program can be uploaded, because the Lua compiler's verdict has nowhere to
    go.

    Note that `8000` appears twice with different meaning: FWS's own gateway
    binds `8000` on the host (loopback), while the controller's qconn is on
    `8000` on the robot LAN — different interfaces, unrelated.

`GET /api/v1/system/recovery` reports the controller against a **boot
baseline** — ports come up in layers after a power cycle (QNX base ~26 s after
power, then the control channels), so a partial set is a controller mid-boot,
not a broken one.

!!! danger "The robot network is hostile by design"
    A Fairino controller exposes FTP, telnet and an unauthenticated qconn on the
    same network as the arm, and FWS cannot change that. **Anyone who can reach
    the robot network already controls the robot completely, with or without
    FWS.** FWS defends the boundary between your network and the robot network —
    it binds loopback, refuses the unsafe bind, and never proxies the robot LAN.
    If you put the robot network on your office network, no configuration of FWS
    makes that safe.
