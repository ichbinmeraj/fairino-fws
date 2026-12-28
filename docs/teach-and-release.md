# Teaching and releasing programs

This page covers the path from a taught point to a program that is allowed to
run: waypoint sequences, free-drive, go to a pose, the release record, run
controls, and names for inputs and outputs.

!!! danger "None of this is a safety function"
    A release record, a go-to refusal and a guarded output are operational
    controls in software. The emergency stop, the controller's safety inputs
    and hardwired interlocks are the safety functions. The first go-to, the
    first free-drive and the first run of any new program on a robot are
    supervised tests with a person at the E-stop.

## The flow

1. **Teach poses.** Jog or hand-guide the arm, then
   `POST /poses/{name}/capture`.
2. **Build a sequence** from those poses: `PUT /sequences/{name}`.
3. **Generate** the program: `POST /sequences/{name}/program` returns Lua
   source and sends nothing to the robot.
4. **Upload**: `PUT /programs/{name}`.
5. **Check**: `POST /release/programs/{name}/check` runs lint and the path
   check on the controller's copy and stores the result under the SHA-256 of
   those bytes. A path check that could not be made, because the controller
   did not answer one of its questions, stores nothing and answers 503: run
   the check again.
6. **Preview**: watch the 3D preview, then
   `POST /release/programs/{name}/preview` with your name.
7. **Approve**: `POST /release/programs/{name}/approve`.
8. **Run**: `POST /execution/run`. It asks the release record first.

Change one byte of the program and its hash changes: the record no longer
applies and the program is a draft again.

## Sequences

A sequence is an ordered list of steps that refers to poses by name.
Re-teaching a pose updates every sequence that uses it
(`GET /poses/{name}/usage` lists them). The generated program holds literal
targets, because those are what the path check can solve.

| Step | Fields | Becomes |
|---|---|---|
| `move` | `pose`, `motion` (`joint` or `linear`), `speed`, `blend` | `MoveJ` (29 arguments) or `MoveL` (33) |
| `arc` | `via`, `to`, `speed`, `blend` | `MoveC` (56) |
| `wait` | `ms` | `WaitMs` |
| `wait_input` | `target` (`box` or `tool`), `index`, `value`, `timeout_ms` | `WaitDI` / `WaitToolDI`, stop with an error on timeout |
| `output` | `target`, `index`, `value` | `SetDO` / `SetToolDO` |
| `repeat` … `end` | `count` | a counted `for` loop, up to 3 deep |
| `counter` | `name`, `op` (`set` or `add`), `value` | a number, set to 0 at the top |
| `pause` | | `Pause(0)` |
| `comment` | `text` | a comment line |

`blend` rounds the corner instead of stopping at the point: milliseconds for a
joint move (0–500), a radius in mm for a linear move or an arc (0–1000).

Things to know:

- **Linear moves and arcs are refused** unless `features.enable_movel` is on.
  The straight-line family has not been proven on these robots.
- **Argument counts are written for firmware v3.8.5.1.** On any other
  firmware the answer carries a warning that says so. Read `warnings` before
  uploading. A linear move is written as `MoveL` with 33 arguments whatever
  the robot software, and the FR20 took 30 on 3.8.1.1 and 3.9.8: the
  [release check](#the-release-record) says so for the robot software it runs on
  ([measured counts](firmware-support.md#lua-argument-counts)).
- A wait for an input always has a timeout. A wait for ever is not offered.
- **A number in a step is read as it is written.** `index`, `value`, `ms`,
  `timeout_ms` and `count` are whole numbers: `2`, `2.0` and `"2"` are two,
  and `2.5` is refused, not cut to 2. `speed` and `blend` take a fraction.
  `NaN`, an infinity, text that is no number, or `true` for a speed is
  refused with 422 and the step named. A counter's `value` stays within
  ±9007199254740992 (2^53): past that a number in the program no longer
  counts in ones.
- `step_mode: true` adds `Pause(0)` after every move.
- **Names and notes are words for a person, and a program holds each as one
  line.** The name of a pose or a sequence, a pose's note and the text of a
  `comment` step are written into the program as comments. A comment ends
  where its line ends, so each is written as one line of printable ASCII,
  and any other character as `?`: a line break, a tab, a letter of another
  script. A note `Übergabe links` reads `?bergabe links` in the program;
  the note itself is stored and shown as you gave it. Text that was one
  line of printable ASCII is written exactly as it is, blanks included. A
  name has no line break in it, at its end either.

## Single step

These firmware versions have no single-step command on the RPC interface.
Stepping is written into a copy of the program:
`POST /teach/stepped` returns the source with `Pause(0)` after each motion
call that sits alone on one line, and counts the calls it could not step. The
copy is a new file with a new hash and goes through the same release checks.
That `Pause(0)` holds until resume has not yet been watched on a robot.

While a program runs, `GET /execution` gives the state and, where the firmware
supports it, the current line. `PUT /robot/speed` sets the global speed, which
scales every motion; the console has its buttons in the Master card on Operate
and in the Run column on Programs. An approval can carry a `speed_cap_pct`; the
run answer reports it, and the console asks before it sets a speed above the
cap of the version that is shown on Programs.

`GET /robot/speed` answers the global speed as far as the gateway vouches for
it. FWS knows no command that reads it back, so the gateway goes by
what was set through it, and only while it has kept the controller in view
since: this gateway process set the value, and the status connection it had to
the controller then is the one it has now. A controller that restarts cannot
keep that connection. Late status on a connection that holds changes nothing.
Otherwise the answer says so (shortened):

```json
{"percent": null, "known": false,
 "why": "The status connection the gateway had to the controller when the speed was set has ended since, as it does when the controller restarts.",
 "last_set": {"percent": 100, "set_at": 1798044180.0, "age_s": 68412.3}}
```

`why` is one of five: never set through this gateway; set before the gateway
was restarted; set while the gateway had no status connection; the connection
has ended since; the controller's own status says another speed (below). A
check that reads `percent` for a number then fails, and a hand-guided replay
is refused with `global_speed_unknown` until the speed has been set again.
That includes the first replay after the gateway itself was restarted or
updated: a gateway that was not running cannot say what the controller did
meanwhile, and a power cut takes both.

`reported` in the same answer holds what the controller's own status carries
over CNDE: `speed_scale_auto` and `speed_scale_manual`, the two values the
vendor's SDK names as the global speed percentage in automatic and in manual
mode, with `fresh` and `age_s` of that status. They come as the controller
sends them. Neither is ever taken as the speed: `percent` is only a value
that was set through the gateway, and `confirmed` is false. `reported` is null
on the 8083 frame, which has no such values.

On an FR20 on robot software 3.9.8, in automatic mode with no program
running, the automatic-mode value followed the speed that was set, as a
fraction of 1: 0.5 at 50 and 1.0 at 100, within a second. The manual-mode
value stayed 0.2 ([field notes](field-notes.md#smaller-surprises)). In that
one situation the gateway compares the automatic-mode value with the speed it
set, in status that arrived at least 2 s after the set:

- `reported.agrees` is `true` when the two are within half a percent.
- It is `false` when they are not. The speed was changed somewhere else, or
  the controller did not keep it; the gateway cannot tell which. It does not
  vouch for the speed it set: `known` is false and `why` names both values.
  A replay is refused, and the gateway does not put its own value back. Set
  the speed again, or set it back where it was changed: the answer is worked
  out anew each time, and nothing is held against a value that agrees again.
- Anywhere else `agrees` is `null` and `reported.not_compared` says why: other
  robot software, another mode, a program running or paused, status that is
  not fresh, or a speed set a moment ago.

Set to 100 through the gateway and to 30 somewhere else, the answer reads
(shortened):

```json
{"percent": null, "known": false,
 "why": "The controller's status carries 30% as the global speed in automatic mode, and 100% was last set through this gateway. The gateway does not vouch for a speed that the controller's own status contradicts.",
 "last_set": {"percent": 100, "set_at": 1798206950.0, "age_s": 412.6},
 "reported": {"speed_scale_auto": 0.3, "speed_scale_manual": 0.2,
              "fresh": true, "age_s": 0.004, "agrees": false,
              "not_compared": null}}
```

The comparison can only take the gateway's word away. A reported value never
makes a speed known: after a restart of the gateway or of the controller the
speed is unknown until it is set, whatever the status reads. Wherever the
gateway did not compare, the pendant can change the global speed without the
gateway seeing it. `note` in the answer says so, whatever `known` is.

## Hand-guide mode

Moving the arm by hand, and recording points while doing it, has its own
page: [Hand-guide mode](hand-guide.md).

## Go to a pose and return home

`POST /teach/goto {"pose": "...", "speed": 5}` moves to a taught pose in
**one joint move**. `POST /teach/return-home` does the same to the policy's
`home_pose`. Neither plans a way around anything.

Both are off until `goto_enabled` is set in the workflow policy. They are
refused:

- in manual mode, and when the mode is not known;
- while a program runs or is paused, and on a fault;
- when the last status frame is stale;
- above `goto_max_speed_pct` (default 10 %);
- when the target is outside the soft limits or fails the path check;
- when the pose's joints are not at its tool pose for the tool and the work
  frame that are active now, within 1 mm and 0.5°. A pose taught with
  another tool or work frame reads that way, and so does one taught before
  the tool's centre point was changed. The move is a `MoveJ` that carries
  both, and what a controller does when the two are different places is
  not established ([the path check](motion.md#the-program-loop)). Make the
  pose's tool and work frame active again, or teach the pose again;
- when the swept arm or tool would enter a keep-out zone, or zones exist and
  the move cannot be checked (no fresh position, no body geometry);
- without `confirm: true`. That refusal lists how far each joint will travel.

Every refusal above the last one comes before it: nobody is asked to confirm
a move that will not be sent, and nothing is written to the controller for
one. The answer (409) carries the reason in `message`, which is what the
console shows, in a dialog that stays until it is closed. For a pose whose
joints are not at its tool pose the message says how far apart the two are,
which tool and work frame the pose was saved with and which are active now,
and `frames` holds the four numbers. `program_written` says whether
`fws_goto.lua` was written to the controller.

A path check that could not be made is no refusal of the move and no pass
either. When the controller does not answer a question of the check, the
answer is 503 and begins with "the move to … was not started", followed
by whether `fws_goto.lua` was written. Nothing is loaded or started. Ask
again if the move is still wanted.

The move does not use the RPC move that once went 300 mm wrong. It is a
one-line program with a literal `MoveJ`. Its text is path checked before the
confirmation. After the confirmation it is uploaded as `fws_goto.lua`, the
copy the controller gives back is path checked again, and that copy is
loaded and started. **It replaces the loaded program.** The answer names the
program that was loaded before; load it again before the next run.

## The release record

| Check | What it is |
|---|---|
| `lint` | static firmware-legality check |
| `path` | every literal motion target checked with the controller's kinematics against the soft limits, the floor and the zones; a `MoveJ` on the joints in its line |
| `preview` | a named person says they watched the 3D preview of this version |
| `approval` | a named person releases this version, optionally with a speed cap |

- Every step names the `sha256` it applies to. If the program changed on the
  controller in the meantime, the step is refused.
- Motion calls the path check cannot solve (computed poses, arcs) block the
  approval until someone accepts them with `accept_unchecked: true` and a
  note. So does a `MoveJ` whose joints are not at the pose in its line for
  the tool and the work frame that are active when the check runs: check a
  program with its own tool and work frame active. So does every place
  where the program could make a move that is not
  written as a call: a motion function kept under another name, `load`,
  `_G` ([what the check reads](motion.md#the-program-loop)).
- The 3D preview draws the `MoveJ` and `MoveL` calls whose joint targets are
  literal numbers, in the order of the file. A loop is drawn once and a
  computed pose not at all. A call written inside a string or a block
  comment is not drawn, because Lua does not run it. The record keeps those
  calls with the path result, under `written_not_run`, so that a person who
  approves a version sees that a move is written there and not run.
- Running the checks again clears the approval.
- `POST /release/programs/{name}/revoke` withdraws a release and needs no
  lease.
- A version registered as **generated** (written by a model) always needs
  every check and an approval, whatever the policy says, and the API key that
  generated it cannot approve it.

## Workflow policy

`GET /workflow/policy`, and `PUT` with the config lease, `confirm: true`, `by`
and `reason`. Every change is kept in the file and in the audit trail.

| Key | Default | Meaning |
|---|---|---|
| `release_mode` | `advise` | `advise`: a run reports the release status and starts. `enforce`: an unreleased version does not start. |
| `require_approval` | `true` | `false`: the three checks alone release a program. |
| `approvers` | `[]` | API key labels that may approve. Empty: any caller. |
| `goto_enabled` | `false` | allow go-to and return-home |
| `goto_max_speed_pct` | `10` | speed cap for them |
| `home_pose` | none | the pose return-home goes to |

`advise` is the default so that upgrading a gateway does not stop a cell that
runs an existing program. Switch to `enforce` once that program has been
released.

## Names for inputs and outputs

There is one name map for the cell: `io.json`, served at
`GET /api/v1/io/signals` (see the signals page). This workflow uses it in
two ways:

- `GET /io/signals` and `PUT /io/signals` answer with `stop_gaps`: outputs
  marked `hazard` that no stop makes safe, because they have no `safe_value`
  in the map and are not in `[safety] safe_outputs`; and digital outputs for
  which the two lists disagree.
- Generated programs carry the signal names as comments next to the output
  and input calls.

Switching an output by name is `PUT /api/v1/signals/{name}`. A hazard output
needs a written `reason` to leave its safe value.

## Files

All of this is plain JSON in `server.data_dir`, next to `poses.json`:
`sequences.json`, `releases.json`, `workflow.json`. Signal names live in
`io.json`.
