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
   those bytes.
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
- **Argument counts are measured on firmware v3.8.5.1 only.** On any other
  firmware the answer carries a warning that says so. Read `warnings` before
  uploading.
- A wait for an input always has a timeout. A wait for ever is not offered.
- `step_mode: true` adds `Pause(0)` after every move.

## Single step

These firmware versions have no single-step command on the RPC interface.
Stepping is written into a copy of the program:
`POST /teach/stepped` returns the source with `Pause(0)` after each motion
call that sits alone on one line, and counts the calls it could not step. The
copy is a new file with a new hash and goes through the same release checks.
That `Pause(0)` holds until resume has not yet been watched on a robot.

While a program runs, `GET /execution` gives the state and, where the firmware
supports it, the current line. `PUT /robot/speed` changes the speed override.
An approval can carry a `speed_cap_pct`; the run answer reports it.

## Free-drive

`POST /teach/freedrive {"on": true}` makes the arm compliant so a person can
push it by hand.

- Entering needs the motion lease, a stopped program, no fault, and
  `confirm: true`. The refusal without confirm shows the payload the
  controller is using. **If that payload is wrong the arm drifts or drops when
  it goes compliant.** A person must be at the arm, holding it.
- The route does not change the mode. On these controllers free-drive is
  entered from manual mode.
- Leaving (`"on": false`) is never refused and needs no lease.
- `GET /teach/freedrive` reads the state from the controller. `active: null`
  means the controller did not say.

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
- when the swept arm or tool would enter a keep-out zone, or zones exist and
  the move cannot be checked (no fresh position, no body geometry);
- without `confirm: true`. That refusal lists how far each joint will travel.

The move does not use the RPC move that once went 300 mm wrong. It is a
one-line program with a literal `MoveJ`, uploaded as `fws_goto.lua`, path
checked, loaded and started. **It replaces the loaded program.** The answer
names the program that was loaded before; load it again before the next run.

## The release record

| Check | What it is |
|---|---|
| `lint` | static firmware-legality check |
| `path` | every literal motion target solved through the controller's kinematics against the soft limits and the floor |
| `preview` | a named person says they watched the 3D preview of this version |
| `approval` | a named person releases this version, optionally with a speed cap |

- Every step names the `sha256` it applies to. If the program changed on the
  controller in the meantime, the step is refused.
- Motion calls the path check cannot solve (computed poses, arcs) block the
  approval until someone accepts them with `accept_unchecked: true` and a
  note.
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

`PUT /io/map/{kind}/{index}` names a channel (`di`, `do`, `tool_di`,
`tool_do`, `ai`, `ao`, `tool_ai`, `tool_ao`). An output can be marked
`hazard` with its `safe_value`.

- `GET /io/map` returns the names, live values and `stop_gaps`: hazard
  outputs that are not in `[safety] safe_outputs`, so a stop would leave them
  on.
- A value is `null` when that field of the status frame is not trusted on
  this firmware or the frame is stale. Null means unknown, never off.
- `PUT /io/named/{name}` switches an output by name. It needs the motion lease
  and `confirm: true`. Forcing a hazard output away from its safe value also
  needs a written `reason`.
- Generated programs carry the names as comments.

## Files

All of this is plain JSON in `server.data_dir`, next to `poses.json`:
`sequences.json`, `releases.json`, `io_map.json`, `workflow.json`.
