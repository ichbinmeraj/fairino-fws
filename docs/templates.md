# Program templates

One checked program per job type, filled in by a form. A person, a script or
a language model gives numbers and pose names; the only Lua that reaches the
controller is the Lua the gateway writes.

| Template | Job | What you give it |
|---|---|---|
| `paint_rows` | Painting: back-and-forth strokes over a flat face | three taught corners, fan width, overlap, gun output |
| `pick_place` | Pick and place with a gripper or suction cup on one output | pick pose, place pose, clearance, gripper output |

## The routes

| Route | What it does |
|---|---|
| `GET /api/v1/templates` | the templates and their form fields |
| `POST /api/v1/templates/{id}/build` | form values in; plan, checks and Lua out. Uploads nothing |
| `POST /api/v1/templates/plan/build` | a plan in (no template); the same checks, Lua out |
| `POST /api/v1/templates/{id}/deploy` | builds again on the gateway, then uploads. Needs the `program` lease |
| `GET /api/v1/templates/builds` | what was deployed: form values, recipe, program hash |

Building asks the controller four read-only questions (inverse kinematics,
forward kinematics for the joint moves it wrote, soft limits, active tool).
It sends no motion and switches no output.
Deploying uploads a file. **Nothing here loads or runs a program**: that is
still `POST /api/v1/programs/{name}/load` and `POST /api/v1/execution/run`.

```bash
curl -s -X POST http://localhost:8000/api/v1/templates/paint_rows/build \
  -H 'content-type: application/json' -d '{
    "params": {"tool": 1, "safe_pose": "safe", "corner_a": "door_a",
               "corner_b": "door_b", "corner_c": "door_c",
               "fan_width_mm": 200, "overlap_pct": 50, "spray_do": 3},
    "dry_run": true}'
```

A pose field takes the name of a stored pose (`/api/v1/poses`) or explicit
numbers, `{"tcp": [x, y, z, rx, ry, rz]}`.

## What is checked

Every build returns `checks`, each one `{name, ok, severity, step, text}`.
A failed check with severity `error` means no program: `lua` is `null`, so a
program that did not pass cannot be uploaded by mistake. A `warning` does not
block a build, and `deploy` asks for `accept_warnings: true` before it
uploads over one.

| Check | Refuses when |
|---|---|
| form | a field is missing or outside its range (all reported at once) |
| `straight_moves` | the plan has a straight move and `features.enable_movel` is off |
| `outputs.stop_switches_it_off` | a spray, air, sander, blast or dispense output is not in `[safety] safe_outputs`, so a stop would leave it on |
| `outputs.ends_safe` | the program ends with such an output away from its safe value |
| `outputs.one_role` | one output is used for two jobs |
| `firmware` | a function does not exist on this firmware (error), or the firmware was never measured (warning) |
| `frames.active_tool` | the plan's tool is not the active tool on the controller: reach would be solved for the wrong tool point |
| `frames.base_only` | the plan is in a work frame; reach can only be solved in the base frame today |
| `reach.*` | a target or a point along a straight move is out of reach, outside a joint limit, below the floor, or the arm would flip configuration on the way |
| `lint` | the text breaks a firmware rule (`fws/lua_lint.py`) |
| `run_gate` | the path check that `/execution/run` makes would refuse this text |

Every result also carries `not_proven`. The checks know the joint limits and
the floor height and nothing else in the cell; the path of a joint move
between its ends is not checked.

## Dry run

`"dry_run": true` writes the same path with process outputs not switched
(their lines become comments) and every move capped at 10 percent speed. It
is the program for a first supervised run, and it builds without the outputs
being in `safe_outputs`.

## Painting

Corner A is where the first stroke starts, B where it ends, C where the last
stroke starts. The gun keeps the orientation taught at A, and the tool point
travels where the corners were taught, so the taught height is the gun
distance.

Each stroke runs past both edges by the overtravel, and the gun is switched
while the arm stands still out there, off the part. Valve delay then costs
paint beside the part; it cannot leave a bare edge. Switching at an exact
point of a moving path needs the valve's measured response time and is not
written.

Speed is **percent**. The firmware's mm/s mode (`velAccParamMode` 1) is
documented and compiles, and nobody has measured what v3.8.5.1 does with it,
so it is never written. Time one stroke on the dry run.

The recipe fields (paint, batch, pressures, target film) do not change the
motion. They are stored with the build so a part can be traced to the recipe
and the exact program text.

## Pick and place

The arm comes in above each pose by the clearance (base-frame Z), goes
straight down, switches the gripper, waits, and goes straight up. With a
grip-confirm input the program stops at the pick when the signal does not
come (`WaitDI(id, value, ms, 0)`). Without one the build warns: the program
cannot tell an empty gripper. A part lost on the way is not detected.

## A plan without a template

```json
{"tool": 1, "steps": [
  {"op": "move_j", "pose": [350, 0, 400, 0, 90, 0], "speed_pct": 20},
  {"op": "move_l", "pose": [450, 0, 400, 0, 90, 0], "speed_pct": 10},
  {"op": "set_do", "where": "box", "id": 6, "value": 1, "role": "signal"},
  {"op": "wait_ms", "ms": 200},
  {"op": "wait_di", "where": "box", "id": 1, "value": 1, "timeout_ms": 2000},
  {"op": "repeat", "count": 3, "steps": [{"op": "wait_ms", "ms": 100}]}
]}
```

Roles for `set_do`: `spray`, `atomising_air`, `paint_valve`, `sander`,
`blast`, `dispense` (a stop must switch these), `gripper`, `vacuum`,
`signal`. The first move must be a joint move. `wait_di` always stops the
program on a timeout.

## From Python

```python
from fws.templates import Context, build, build_plan, list_templates

ctx = Context(driver=driver, settings=settings, poses=pose_store)
result = build("pick_place", {"tool": 1, "safe_pose": "safe",
                              "pick": "tray", "place": "fixture",
                              "gripper_do": 5}, ctx)
```

## Adding a template

A template is a tuple of `Field`s and an `expand(values, ctx)` that returns
plan steps (`fws/templates/pick_place.py` is the short example). Register it
in `fws/templates/__init__.py`. It gets the form, every check and the writer
without further code, and it cannot write a call the writer does not have.

## Before a first run

Each template lists what to do before its first run on a cell
(`before_first_run`). For all of them: dry run first, cell clear, a person
at the stop button. The stop in this gateway is a functional stop that
depends on a network and a process.
