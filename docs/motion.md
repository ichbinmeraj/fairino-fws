# Moving the arm

Every way FWS can command motion, and the guard each one carries. The theme
runs through all of them: nothing moves the arm without a reason the gateway can
audit, and every path that can move the arm can be stopped by the watchdog and
by the functional stop.

!!! danger "FWS is not a safety device"
    No endpoint on this page is an emergency stop. The only emergency stop is
    the physical button wired per ISO 13850. `POST /api/v1/motion/stop` is a
    software **functional** stop of motion FWS itself started; it depends on a
    network link, a host, a Python process and controller firmware, any of
    which can fail. Keep the physical E-stop within reach. Read
    [`SAFETY.md`](safety.md) before connecting to a robot.

## The gates every motion command shares

Three things stand between a request and the arm. Which apply depends on the
route, but the vocabulary is the same everywhere.

**The control lease.** Motion is held by lease so that a client which
disappears mid-move is noticed. Acquire the `motion` domain, send its token as
`X-FWS-Control-Token` on every command, and heartbeat it before its TTL
expires. If the holder lapses while it holds `motion`, the disconnect watchdog
issues a functional stop on its own and records `watchdog.stop` in the audit
trail.

```bash
# Acquire the motion lease. The response includes the token.
curl -X POST http://127.0.0.1:8000/api/v1/control \
  -H 'Content-Type: application/json' \
  -d '{"client_id": "bench-01", "domains": ["motion"], "ttl_s": 30}'

# Heartbeat before ttl_s elapses (default 30 s, min 5, max 600).
curl -X POST http://127.0.0.1:8000/api/v1/control/heartbeat \
  -H 'X-FWS-Control-Token: <token>'
```

Every write route needs a lease; a few need it even with the opt-out below:

| Route | Lease requirement |
|---|---|
| `POST /motion/jog`, `/motion/jog/linear` | `motion` lease required (428 without a token, 423 with a wrong one). |
| `POST /motion/move` | **Always** required, even with `require_lease_for_writes = false`. |
| `POST /gripper/*` | **Always** required — a gripper is motion. |
| `POST /poses/*` writes | `config` lease required. |
| `PUT/DELETE /programs/*`, `/execution/*` | `program` or `motion` lease required. |

!!! note "`[safety] require_lease_for_writes = false`"
    With the option off, the routes above that are not marked **Always** go
    back to needing a lease only when another client holds the domain. A
    write without a lease has no watchdog behind it: if your process dies
    mid-step, nothing notices. Leave the option on.

**Confirmation.** Commands that move to an absolute pose, close a gripper, run
a program, or enable the arm require `confirm: true` in the body. It is not
decoration — each is a place where a wrong number moves the arm somewhere
nobody pictured.

**Enable.** The arm must be enabled before it will move. Enabling requires the
`motion` lease and `confirm: true`.

```bash
curl -X POST http://127.0.0.1:8000/api/v1/robot/enable \
  -H 'X-FWS-Control-Token: <token>' \
  -H 'Content-Type: application/json' \
  -d '{"enable": true, "confirm": true}'
```

!!! warning "`--full-access` removes all of it"
    `features.full_access` lifts every guard on this page at once: no lease, no
    confirmation, no jog ceiling, no soft-limit standoff, no IK pre-flight.
    Everything below assumes it is **off**, which is the default. See
    [`SAFETY.md`](safety.md) for what you give up.

## Jogging

Jogging is a bounded, discrete step: one call moves one joint (or one Cartesian
axis) a bounded distance, then stops. It is the safest way to move the arm
because every step is pre-flighted against the soft limits before it is sent.

### Joint jog — `POST /api/v1/motion/jog`

```bash
curl -X POST http://127.0.0.1:8000/api/v1/motion/jog \
  -H 'X-FWS-Control-Token: <token>' \
  -H 'Content-Type: application/json' \
  -d '{"joint": 1, "direction": 1, "step": 5, "vel": 10}'
```

| Field | Range | Default | Meaning |
|---|---|---|---|
| `joint` | 1–6 | — | which joint |
| `direction` | **0 or 1** | — | `1` = positive, `0` = negative |
| `step` | > 0, ≤ `limits.jog_max_deg` | 5.0 | degrees |
| `vel` | > 0, ≤ `limits.jog_max_vel_pct` | 10.0 | percent |

!!! note "Why `direction` is `0`/`1`, not `-1`"
    The handler reads direction as truthy (`1` positive, anything falsy
    negative). If the field were merely a signed number, a client sending the
    plausible-looking `-1` would be silently accepted and jog **positive** —
    the opposite of intent. The model rejects anything outside `0`/`1` with a
    422 so that mistake cannot reach the arm.

**The soft-limit pre-flight.** Before sending, the handler predicts where the
joint would land (`current ± step`) and refuses with 409 if that lands outside
the safe band `[min + margin, max - margin]`, where the margin is
`limits.limit_margin_deg`. Current position is read from the 8083 telemetry
stream rather than an RPC getter, because the position getters return `error
14` while the controller is faulted.

`step` and `vel` ceilings are enforced in the handler (422) rather than the
schema, so `full_access` can lift them.

!!! warning "The pre-flight needs telemetry and cached limits"
    The soft-limit check runs only when both the cached soft limits and a live
    joint frame are available. If the telemetry stream is down or the limits
    could not be read, the gateway's pre-flight is skipped and the jog is sent
    unchecked — the controller's own soft limits still apply, but the
    gateway's standoff does not. Check `GET /api/v1/system/health`.

### Cartesian jog — `POST /api/v1/motion/jog/linear`

A linear jog is solved backwards through inverse kinematics and refused if any
joint would leave its band or the TCP would drop below the floor.

```bash
curl -X POST http://127.0.0.1:8000/api/v1/motion/jog/linear \
  -H 'X-FWS-Control-Token: <token>' \
  -H 'Content-Type: application/json' \
  -d '{"axis": 3, "direction": 0, "step": 10, "vel": 10, "frame": "base"}'
```

| Field | Range | Default | Meaning |
|---|---|---|---|
| `axis` | 1–6 | — | 1–3 = X/Y/Z, 4–6 = RX/RY/RZ |
| `direction` | 0 or 1 | — | `1` = positive, `0` = negative |
| `step` | > 0, ≤ `jog_max_mm` (axes 1–3) or `rotation_max_deg` (4–6) | 10.0 | mm for axes 1–3, degrees for 4–6 |
| `vel` | > 0, ≤ `jog_max_vel_pct` | 10.0 | percent |
| `frame` | `base` or `tool` | `base` | reference frame |

Guards, in order, before anything is transmitted:

1. **IK solve.** The delta is solved backwards. An unreachable pose or a
   singularity is refused with 409 here, not discovered by the arm.
2. **Soft-limit band.** Every solved joint must land inside
   `[min + margin, max - margin]`, else 409.
3. **Z-floor.** If `limits.z_floor_mm` is configured, the target joints are
   solved **forward** and the predicted TCP height checked against the floor
   (409 if below). The forward solve is deliberate: in the tool frame a Z step
   is not a base-frame Z step, so adding the delta to the current Z would give
   a floor that only works in one frame. If the height cannot be computed, the
   jog is refused rather than sent unchecked.
4. **Zones.** If zones are defined, the whole arm is checked along the
   straight line to the solved target; see [Zones](zones.md).

The response echoes the axis, frame, step, and the `predicted_joints` the move
was solved to.

## Absolute moves — `POST /api/v1/motion/move`

This sends the TCP to an absolute pose with one non-blocking `MoveL`, fully
pre-flighted. It is the typed replacement for hand-assembling a raw `MoveL`
argument list.

!!! danger "Off by default, and here is why"
    `features.enable_movel` is `false` out of the box, so this route returns
    403 until you turn it on. On software **v3.8.5.1**, `MoveL`'s argument
    layout once produced an **unintended ~300 mm motion and a controller
    fault**. That was a transcription error, and the layout has since been read
    carefully from the SDK source — but *carefully read* is not *verified*, and
    the difference is 300 mm of arm travel. The route exists, is fully guarded,
    and refuses until someone enables the flag deliberately, having read what
    it warns. Turn it on only when you can watch the arm and reach the E-stop.

```bash
curl -X POST http://127.0.0.1:8000/api/v1/motion/move \
  -H 'X-FWS-Control-Token: <token>' \
  -H 'Content-Type: application/json' \
  -d '{"pose": [300, 0, 400, 180, 0, 0], "tool": 0, "user": 0, "vel": 20, "confirm": true}'
```

| Field | Range | Default | Meaning |
|---|---|---|---|
| `pose` | exactly 6 numbers | — | x, y, z, rx, ry, rz — mm and degrees |
| `tool` | 0–15 | 0 | tool frame |
| `user` | 0–14 | 0 | user frame |
| `vel` | > 0, ≤ `jog_max_vel_pct` | 20.0 | percent |
| `confirm` | — | `false` | must be `true` |

Every refusal happens **before** anything reaches the wire:

1. `features.enable_movel` must be on (403 otherwise).
2. `pose` must be exactly six numbers (422).
3. You must hold the `motion` lease — always, not just when contended (428/423).
4. `confirm` must be `true` (400).
5. `vel` must be within the configured cap (422).
6. **IK solve** — an unreachable pose or singularity is refused with 409.
7. **Soft-limit band** — every solved joint inside its band with the standoff, else 409.
8. **Z-floor** — the target's Z must be at or above `limits.z_floor_mm`, else 409.

The command is audited **before** transmission, so a review still has the line
saying what was sent even if the process then dies. The `MoveL` is
non-blocking — a blocking call would hold the RPC lock for the whole move and
make a stop impossible — so the route returns immediately with the solved
`target_joints`. Poll `GET /api/v1/motion/queue` or watch `/ws/events` for
completion.

!!! note "This is not a path runner"
    `/motion/move` sends a single move. Executing a multi-point trajectory from
    outside the controller is the wrong architecture — every motion bug in this
    project came from trying it. Trajectories belong in Lua on the controller,
    which is also how ABB's Robot Web Services works. For a sequence, generate a
    program (see [Named poses](#named-poses)) and run it.

## The gripper

Open and close, with every argument bounded. Two routes: `activate` powers or
resets the gripper (most need this first), and `command` moves it to a
position.

```bash
# Power up / reset
curl -X POST http://127.0.0.1:8000/api/v1/gripper/activate \
  -H 'X-FWS-Control-Token: <token>' \
  -H 'Content-Type: application/json' \
  -d '{"index": 1, "action": 1, "confirm": true}'

# Close fully at half speed, half force
curl -X POST http://127.0.0.1:8000/api/v1/gripper/command \
  -H 'X-FWS-Control-Token: <token>' \
  -H 'Content-Type: application/json' \
  -d '{"index": 1, "position": 100, "speed": 50, "force": 50, "confirm": true}'
```

`command` fields:

| Field | Range | Default | Meaning |
|---|---|---|---|
| `index` | 1–8 | 1 | gripper number |
| `position` | 0–100 | — | percent closed: 0 open, 100 closed |
| `speed` | 1–100 | 50 | percent |
| `force` | 1–100 | 50 | percent of maximum grip force |
| `max_time_ms` | 0–60000 | 30000 | timeout |
| `confirm` | — | `false` | must be `true` |

Both routes require the `motion` lease (a gripper is motion, and a holder that
disappears mid-grip must be stoppable) and `confirm: true` — a gripper closes
on whatever is in it, a part, a fixture, or a hand. The bounds keep a typo from
becoming a crush; the controller's own gripper configuration may be narrower.

**Probe-gated, not flag-gated.** A gripper that is not fitted answers the
controller's gripper getters with zeros rather than an error, so a command to a
missing gripper would be accepted and silently do nothing. Before commanding,
the route checks the capability probe and refuses with 409 if no gripper is
reported. Unlike `MoveL`, nothing here has a bad history — the only risk is a
gripper that is absent — so a probe is the right gate. If the probe is wrong for
your cell, pass `?force_probe=false`.

!!! warning "Documented, not measured"
    `ActGripper` and `MoveGripper` have never been exercised on this hardware —
    the command registry marks them `documented`, not `measured`. The routes
    bound every argument and send the documented wire order, and every response
    carries `"verified": false`. Watch the first command on real hardware. The
    call is non-blocking, so `POST /api/v1/motion/stop` still works.

## Named poses

FWS stores taught poses **gateway-side**, as ordinary data — backed up,
diffable, readable by any client, usable from CI.

!!! note "Why gateway-side and not the controller's point table"
    This firmware cannot write a single named point into a controller point
    table. More importantly, the generated program uses **literal joint
    targets, never point-table names** — and that is exactly what lets
    `POST /programs/{name}/validate` check every target with the
    controller's kinematics before anything moves. A program referring to named
    points on the controller cannot be checked that way. For whole-file
    transfers see `/api/v1/points/tables`.

Capture where the arm is now:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/poses/pick/capture \
  -H 'Content-Type: application/json' \
  -d '{"note": "pick position", "overwrite": false}'
```

Joints and TCP come from **one** telemetry frame, so the two representations
cannot disagree. Telemetry is used rather than the RPC position getters because
those answer `error 14` while faulted — which is precisely when someone is most
likely to be hand-guiding the arm and marking positions.

!!! warning "A stale pose is worse than no pose"
    The telemetry snapshot keeps its last values after the stream drops.
    Capturing without checking age would record where the arm **was** — and if
    it was moved from the pendant since, a later move to this "taught" point
    goes somewhere nobody chose. Frames arrive at 10 Hz, so capture refuses
    with 503 if the last frame is older than 1 second or of unknown age. The
    `tool` and `wobj` frames are read from the controller when omitted.

The rest of the surface:

| Method & path | Purpose |
|---|---|
| `GET /api/v1/poses` | list stored poses |
| `GET /api/v1/poses/{name}` | read one |
| `PUT /api/v1/poses/{name}` | write one explicitly (from CAD, a calculation, another cell) |
| `POST /api/v1/poses/{name}/rename` | rename |
| `DELETE /api/v1/poses/{name}` | forget one |
| `POST /api/v1/poses/program` | generate a Lua program through named poses |

Writing a pose is a `config`-class change — it is the data a later motion
command will use — so writes need the `config` lease if another client holds
it.

Turn poses into a runnable program:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/poses/program \
  -H 'Content-Type: application/json' \
  -d '{"poses": ["home", "pick", "place"], "speed": 20, "dwell_ms": 500}'
```

This returns the Lua **source** and does not upload or run it: generating a
program is safe, running one moves the arm, so they stay separate calls with
separate gates. The generated `MoveJ` lines carry the full 29-argument layout
this firmware requires (probed, not read off a manual — the controller does not
ignore a wrong argument count safely). Upload the source with
`PUT /api/v1/programs/{name}`, check it with `.../validate`, then run it.

## The program loop

A Lua program runs on the controller and commands motion directly. The
gateway's jog bounds, step limits and IK pre-flight **do not apply** once it is
running — the guard is the whole-path validation done *before* it starts.

!!! warning "A running program is unbounded motion"
    Running a program commands motion FWS does not bound. Clear the cell first.
    `run` requires the `motion` lease, `confirm: true`, and a non-faulted
    controller.

The five steps:

```bash
# 1. Upload. Name must end in .lua; 512 KiB max.
curl -X PUT http://127.0.0.1:8000/api/v1/programs/cycle.lua \
  -H 'X-FWS-Control-Token: <token>' \
  -H 'Content-Type: application/json' \
  -d '{"content": "MoveJ(...)", "overwrite": true}'

# 2. Validate: solve every literal motion target backwards. Sends no motion.
curl -X POST http://127.0.0.1:8000/api/v1/programs/cycle.lua/validate

# 3. Load it into the controller.
curl -X POST http://127.0.0.1:8000/api/v1/programs/cycle.lua/load \
  -H 'X-FWS-Control-Token: <token>'

# 4. Run the loaded program.
curl -X POST http://127.0.0.1:8000/api/v1/execution/run \
  -H 'X-FWS-Control-Token: <token>' \
  -H 'Content-Type: application/json' \
  -d '{"confirm": true}'

# 5. Watch.
curl http://127.0.0.1:8000/api/v1/execution
```

**Upload** (`PUT /programs/{name}`) rejects path traversal and names that do
not end in `.lua`, caps size at 512 KiB (413), and refuses to clobber an
existing name unless `overwrite: true` (409). If the controller's Lua compiler
rejects the source, you get a 422 with the compiler's verdict — note that the
bytes were still transferred and any prior program under that name is
overwritten.

**Validate** (`POST /programs/{name}/validate`) checks each *literal* motion
target with the controller's own kinematics against its soft limits, the
floor and the [zones](zones.md), without sending motion. `run` performs the
same check automatically unless you pass `skip_validation: true` with a
`validation_note` (recorded in the audit log); a failed target blocks the
run with 409 and the list of failures.

**A check that could not be made is not a report.** The check asks the
controller for its soft limits once, for inverse kinematics of every move
that goes to its pose, and for forward kinematics of every joint move. When
one of those questions gets no answer, the check ends there: `validate`
answers 503 with what became of the question, and nothing is counted as
failed or left unchecked. `run` answers 503 as well and says that the
program was not started; it gives no advice to skip the check, because the
check found nothing. When the program's text cannot be read back for the
check, both answer 502. If a stop has run since the start was asked for,
`run` answers as every command does that a stop overtook: 409 with
`detail.code` `overtaken_by_stop`. Ask again if the check or the start is
still wanted: the gateway does not ask the controller a second time by
itself.

Up to 0.1.0a28 a kinematics question that got no answer was taken for an
answer. A move to a pose was reported as `unreachable: no
inverse-kinematics solution`, which refused the start with 409 and the
advice to resend with `skip_validation`. A joint move was listed as
unchecked, which refuses no start. Seen on an FR20 on robot software 3.9.8
(28 Dec 2026): 2 of 94 targets of a program were failed at a start, one
after the controller had answered the question with `HTTP 408 Request
Timeout`, the other after the gateway had ended the read itself for a
stop. The same program passed all 94 twice about ten minutes later.

!!! note "`unchecked` is the part nobody verified"
    Validation can only check literal targets. Point names, computed poses and
    arcs cannot be solved statically — they land in `unchecked`, not `failed`.
    `safe_to_run` is true only when no target failed **and** `unchecked` is
    empty. `run` is blocked by a failed target only: a program with unchecked
    calls still starts, and the answer and the audit log say how many there
    were. A [release](teach-and-release.md#the-release-record) is where
    unchecked calls need a named person to accept them.

The check knows these motion calls: `MoveJ`, `MoveL` and `MoveCart` (solved
when the target is literal numbers), and `Lin`, `PTP`, `ARC`, `MoveC`,
`Circle`, `NewSpiral`, `Spiral`, `ServoJ`, `ServoCart`, `MoveTPD` and
`MoveTrajectory` (always unchecked). A subroutine call, `NewDofile`, is
always unchecked as well: the moves of the other file are not in this
program's text, so check that file on its own. Other motion functions, the
spline and external-axis moves among them, are not looked for.

**A joint move is checked on the joints it gives.** A `MoveJ` line names one
place twice: six joints, then the pose of the tool there. A joint move goes
to its joints, so:

- the joint limits, and the zones along the joint path from the target
  before, are checked on the joints in the line. Solving the pose backwards
  instead can answer in another configuration of the arm (the base turned
  half round, the elbow the other way), whose limits and zones are not the
  program's;
- the controller's forward kinematics of those joints has to be the pose in
  the same line, within 1 mm and 0.5°. It answers for the tool and the work
  frame that are active when the check runs, so a line written for another
  tool reads as two places;
- what a controller does with a `MoveJ` whose joints and pose are two
  different places is **not established**: no such line has been run on
  purpose. Such a line is not passed. It is listed in `unchecked` with how
  far apart the two are, in words and as numbers (`joints_from_pose`, in mm
  and degrees), and both places are checked, its joints and its pose solved
  backwards. A problem at either fails it;
- a `MoveJ` whose joints are names goes to a place that is not in the text.
  Its pose is solved backwards and checked, and where that finds nothing
  the line is in `unchecked`;
- joints past a soft limit, or a joint that is no finite number, fail the
  line on that alone. Nothing else is asked about them, and the path to the
  next target is checked from the target before.

The answer says so under `joint_moves`, and a failed `MoveJ` carries the
`joints` of its line. `joint_moves.same_place` counts the joint moves whose
joints are at their pose and gives the largest distance among them
(`largest`, in mm and degrees; each number is a bound for every one of
those lines, and it is `null` when there is none). A program written for
the active tool to three decimals is a few hundredths of a millimetre away;
a line that passes close to the limit of 1 mm is worth a second look.
`MoveL` and `MoveCart` go to their pose, which is solved backwards from
where the arm is now. The joints a `MoveL` line carries are not read.

The program is read the way Lua reads it, so a move Lua would make with one
of those calls is in the list, or `unchecked` says why the list may be short:

- A move that follows a string, a block comment (`--[[ ... ]]`) or a carriage
  return on the same line is code, and it is checked. So is a move written in
  the arguments of another call.
- A motion function that is not called where it is named (`local m = MoveL`,
  `pcall(MoveL, ...)`, a table that holds it) can be called from anywhere
  under another name. No reader of the text can follow that, so the place is
  reported as unchecked. So is a use of `_G`, `_ENV`, `getfenv`, `setfenv`,
  `load`, `loadstring`, `loadfile`, `dofile`, `require`, `debug` or
  `package`, and a program that gives the name of a motion call a meaning
  of its own.
- Asking whether something is there (`if MoveCart then`,
  `type(MoveCart) == "function"`, `if debug then`) is not a use of it.
- A call written inside a string or a block comment is no move, because Lua
  does not run it. It is not a target and not part of the path: with a
  waypoint commented out, the way that is checked is the way Lua goes, from
  the move before it straight to the move after it. The report names such
  calls under `written_not_run`, with the line and whether the call stands in
  a string or a block comment. A call behind `--` on its line is not named:
  the line shows that it is a comment. Text in a string does run when it is
  handed to `load`, and a use of `load` is reported as unchecked.

All of this was measured against Lua 5.1 to 5.4 and LuaJIT on a workstation.
Nothing was measured on a controller.

**Run** (`POST /execution/run`) answers with `running` and `seen_running`:
whether the program was seen running in the 1.5 s after the start. A program
that is over sooner is answered `false`, with a `note`.

When the controller does not answer the start itself, or its answer cannot be
read, the start is not sent a second time. The gateway looks for the program
all the same, for the same 1.5 s:

- **Seen running**, the answer is `200` as for any start, with
  `start_answered: false` and a `note` that says what became of the start's
  own answer. The audit line of the start carries it as `answer_lost`.
- **Not seen running**, the answer is `503` and says what the controller
  reports the program as, and that it is not known whether the controller
  starts it later.
- **Where the program's state cannot be read either**, the `503` says so, and
  to treat the arm as moving until `GET /api/v1/execution` says what the
  program is doing.

The `503` for a start that a controller answered with an HTTP error, as an
FR20 on 3.9.8 did once (28 Dec 2026), reads:

```text
ProgramRun: the answer could not be read (HTTP 408 Request Timeout). In the
1.5 s after it the program was not seen running: the controller reports it
as stopped. Whether the controller starts it later is not known. The start
was not sent again. Read GET /api/v1/execution before another start.
```

A start that fails leaves an `execution.run_failed` line in the audit log,
with the status and the text it was answered with. `select` with
`start: true` answers and records the same
([A command is sent once](control-and-safety.md#a-command-is-sent-once)).

**Watch** with `GET /api/v1/execution` — it reports `state` (`stopped`,
`running`, `paused`), and the loaded program and current line where the
controller supports it — or subscribe to `/ws/events` for pushed state changes.
`list` (`GET /programs`) shows an FWS-side index of what this gateway uploaded,
not the controller's directory: the controller's own listing command
(`GetLuaList`) is quarantined because it is reported to wedge the RPC channel
until the controller is restarted.

Control it with `POST /execution/pause`, `/execution/resume`, and
`/execution/stop`. `select` (`POST /programs/{name}/select`) loads and, with
`start: true`, runs in one call under the same guards as `run`.

### A notice on the start

The client that loads a program is not always the one that starts it. It may
give control back after the load, so that a person can jog or hand-guide the
arm before the run, and mean to start the program itself once its own checks
are on. From then on nobody holds control, and whoever takes it next can
start the loaded program in good faith. Seen at a cell with an FR20 on
26 Dec 2026 (gateway 0.1.0a25): a program was started from the console in
that gap, and the checks its client makes last before a start were skipped.
Nothing on the page said that anybody had plans for the program.

Such a client leaves a notice on the start of its program:

```bash
curl -X PUT http://127.0.0.1:8000/api/v1/programs/cycle.lua/start-notice \
  -H 'X-FWS-Control-Token: <token>' \
  -H 'Content-Type: application/json' \
  -d '{"text": "The checks for this run are not on yet. Start it from the job page.", "ttl_s": 3600}'
```

`text` is one line of plain text, 1 to 300 characters, with no line break,
tab or other control character. `ttl_s` is how long the notice stands: 900 s
unless given, 86400 s (a day) at the most. The answer is the notice:

```json
{"id": "5f0c1e9a47b2", "program": "cycle.lua",
 "text": "The checks for this run are not on yet. Start it from the job page.",
 "by": "job-runner", "set_at": 1798311161.4, "expires_at": 1798314761.4,
 "expires_in_s": 3600.0}
```

`by` is the `client_id` of the lease the request came with, else the label
of its API key, else `anonymous`.

While the notice stands:

- `GET /api/v1/execution` gives it as `start_notice` while that program is
  the loaded one, and `null` otherwise.
  `GET /api/v1/programs/{name}/start-notice` gives it whether the program is
  loaded or not.
- A start of that program, `POST /execution/run` or `select` with
  `start: true`, is refused with 409. `detail.code` is `start_notice`,
  `detail.notice` is the notice, and `detail.message` says both in a
  sentence. Sent again with `"start_notice_seen": "<the notice's id>"`, the
  start is carried out. `confirm: true` is asked for first, as for every
  start. Under `--full-access` neither a lease nor `confirm` is asked for,
  and the notice still is: it is a word from another client, not one of the
  gateway's guards.
- The start names the notice that was read. If another notice has taken its
  place by the time the start arrives, the start is refused with that one.
- The [console](console.md) shows the notice over **Run** on Programs and
  under the loaded program on Develop. Run asks about the notice first and
  then whether the cell is clear, which stays the last click before the arm
  moves.

The notice goes when the program has been started through the gateway, when
it is taken off (`DELETE /api/v1/programs/{name}/start-notice`), and when
its time is up. A start that was refused or that failed leaves it. So do a
load and an upload under the same name: the notice is on the program's file
name. The audit entry of a start that went over a notice, `execution.run`,
carries `start_notice_seen` with the text and who left it.

A second notice on the same program takes the place of the first. The same
text from the same client again renews the notice: `id` and `set_at` stay,
and its end is `ttl_s` from that moment, nearer or further than before.
Every `PUT` is written to the audit log (`program.start_notice`, with
`renewed`), and every `DELETE` (`program.start_notice_cleared`).

`PUT` and `DELETE` need the `program` lease, like a load. So a notice can be
neither left, renewed nor taken off while another client holds `program`,
which the console does while a person is in control there: give the notice
a time that covers the wait. None of the three routes sends anything to the
controller.

!!! warning "A notice, not a lock"
    - Whoever has read the notice can start all the same. That includes the
      client that left it: it takes the notice off when what it says is no
      longer so, or names it in its own start.
    - A start from the teach pendant or from the controller's own web
      interface does not pass through the gateway and never meets the
      notice.
    - Go-to on Teach, the replay of a recorded path and switching force
      control off load a program of their own. They are not held.
    - A paused program that goes on (`POST /execution/resume`) is not
      started again. A resume is not held.
    - The raw command route (`POST /api/v1/invoke/ProgramRun`) sends the
      controller's own start as it is, under
      [the gate of that route](reference-and-deployment.md#raw-commands-and-the-type-of-a-number):
      no path check, no release record and no notice.
    - The notice is kept in memory. A restart of the gateway forgets it.
    - At most 32 notices are kept. The oldest goes for a new one.

    What keeps a program from being started is control (the lease) and,
    where the workflow asks for one, the
    [release record](teach-and-release.md#the-release-record).

All of this was run on the simulator. No notice has been left on a real
cell.

## Stopping

```bash
curl -X POST http://127.0.0.1:8000/api/v1/motion/stop
```

`POST /api/v1/motion/stop` is never authenticated, never gated, and always
returns 200 — a client whose key is wrong or fumbled must still be able to stop
the arm. It issues `ImmStopJOG` (jogs), `StopMotion` (program-space moves) and
aborts FWS's own path runners, then confirms standstill from the telemetry
stream and reports it in `confirmed`.

`POST /api/v1/execution/stop` stops a running program (`ProgramStop` +
`StopMotion`). Like every stop in FWS, it is neither lockable nor confirmable.
Both calls go on the stop path: to the front of the queue for the one
connection to the controller, past the circuit breaker, and a read that has
the connection is ended for them. The answer has `results` (what came of
each call; the route answers 200 either way) and `link` (what the two waited
for). It drives no safe output, ends no jog and aborts no path runner, and
with API keys configured it needs one. `POST /api/v1/motion/stop` does all
of that, stops the program too, and needs no key.

While either of them runs, only a stop's calls are sent to the controller.
A command that another request asked for before the stop had ended is not
sent after it: that request is answered `409` with `detail.code`
`overtaken_by_stop`, and its caller sends it again if it is still wanted.
See [What a stop overtakes](control-and-safety.md#what-a-stop-overtakes).

!!! danger "What stop cannot reach"
    Its span of control is the motion FWS itself started. It does **not** stop
    motion started from the teach pendant, a Lua program already running on the
    controller before FWS loaded it, or another client on the robot network.
    That limit is a property of the system, not a bug. For anything you cannot
    stop this way, use the physical E-stop.