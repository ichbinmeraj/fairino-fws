# Tool, work frame and payload setup

Before a robot can be programmed, three things have to be true on the
controller: it knows where the tool tip is, it knows where the part or table
is, and it knows how heavy the tool is. FWS gives each of these a guided
route, and keeps the results in one file per robot, the **cell model**.

Nothing on this page moves the arm.

A tool is more than its tool point: the [End effectors](end-effectors.md)
page ties a tool point and a payload from this page to the tool's shape,
signals and force sensor settings, and mounts them in one step. Teaching means jogging the arm (from the
pendant, the console or the jog routes) and asking the gateway where the
flange ended up.

## The three gates

| Call | What it changes | What it needs |
|---|---|---|
| `GET /setup/flange`, `POST /setup/*/solve` | nothing | nothing |
| `PUT /cell/...`, `DELETE /cell/...` | the cell model file on the gateway | a reason; the `config` lease when leases are required |
| `POST /cell/.../apply` | the **controller** | the `config` lease held by the caller, `confirm: true`, a reason, and no program running |

Saving and applying are separate on purpose. A tool point can be taught,
saved, reviewed and compared with what the controller holds before anything
on the robot changes.

## Teach a tool point (4 points)

1. Fix a sharp pointer firmly in the cell.
2. Jog the tool tip onto the pointer. `GET /api/v1/setup/flange` returns the
   flange pose. The gateway reads it twice and refuses if the arm is still
   moving.
3. Tilt the tool a clearly different way, touch the pointer again, capture.
   Do this four times or more. Tilt both sideways and forward/back: spinning
   the wrist about the tool's own axis gives four different poses and
   measures nothing along that axis.
4. `POST /api/v1/setup/tool/solve` with the captured poses shows the result
   without saving it:

```json
{
  "ok": true,
  "quality": "good",
  "offset": [10.0, -20.0, 120.0, 0.0, 0.0, 0.0],
  "worst_mm": 0.27,
  "residuals_mm": [0.24, 0.27, 0.18, 0.22],
  "spread": 0.74,
  "advice": []
}
```

`worst_mm` is how far the points disagree about where the tool tip is. Under
1 mm is a careful touch. Above 3 mm the result is refused and the worst
point is named. `spread` says how well the tilts pin the answer down; below
0.2 the result is refused.

5. `PUT /api/v1/cell/tools/{name}` with the same points saves it. The gateway
   solves again itself, so what is stored is never a number copied from a
   screen:

```json
{
  "slot": 1,
  "teach": {"points": [[...], [...], [...], [...]]},
  "payload": "sander",
  "reason": "new sander fitted"
}
```

### Tool direction (optional, 6 points)

With the tip still on the pointer after the last point, and using straight
X/Y/Z jog only:

- back the tool off at least 50 mm along the direction it works in (spray
  axis, sanding axis) and capture it as `z_point`. The pointer then lies on
  tool +Z.
- for a full orientation, return to the pointer, move so the pointer is on
  the tool's +X side, and capture `x_point`.

A move that turned the tool by more than 2° or travelled less than 20 mm is
refused.

### Why the gateway does the arithmetic

Fairino controllers have their own point-teaching calls. They differ between
firmware versions and keep hidden state on the controller between calls.
Solving here needs one thing from the robot, the flange pose, so it is the
same on every firmware, runs in tests without an arm, and returns a measure
of quality with the answer.

## Teach a work frame (3 points)

Touch three points with a tool that is already in the cell model:

1. the corner that will be the origin,
2. a point along the edge that will be +X, as far away as the part allows,
3. any point on the surface on the +Y side.

Z follows by the right-hand rule: a table taught left-to-right, then away
from you, has Z pointing up.

```json
PUT /api/v1/cell/frames/table
{
  "slot": 1,
  "teach": {"origin": [...], "x_point": [...], "xy_point": [...],
            "tool": "pointer"},
  "reason": "table bolted down"
}
```

The tool is part of the request because the three captures are flange poses;
the same poses mean a different frame with a different tool. Points closer
than 20 mm, or nearly in a line, are refused.

## Payload

A payload is a total, or a list of parts that the gateway adds up:

```json
PUT /api/v1/cell/payloads/sander
{
  "slot": 0,
  "parts": [
    {"name": "orbital sander", "mass_kg": 2.4, "cog_mm": [0, 0, 90]},
    {"name": "bracket", "mass_kg": 0.6, "cog_mm": [0, 20, 15]}
  ],
  "reason": "weighed on the bench"
}
```

Centre of gravity is measured from the flange centre, in the flange frame.
A mass above the arm's maximum payload is refused; above the rated payload
it is saved with a warning. The arm model comes from the controller's
hardware string, or from `PUT /api/v1/cell/robot` when that does not say.

The controller's own load identification routine is **not** wrapped here: it
moves the arm, and it has not been run on the firmware this project uses.

## Write an entry to the controller

```
POST /api/v1/cell/tools/sander_disc/apply
X-FWS-Control-Token: <config lease token>

{"confirm": true, "reason": "commissioning the sander"}
```

The answer records what happened:

```json
{
  "controller": {
    "slot": 1,
    "written": [10.0, -20.0, 120.0, 0.0, 0.0, 0.0],
    "before": [0.0, 0.0, 50.0, 0.0, 0.0, 0.0],
    "read_back": [10.0, -20.0, 120.0, 0.0, 0.0, 0.0],
    "verified": true,
    "detail": "read from the active tool"
  }
}
```

`verified` has three values, and the difference matters:

- `true`: the controller was read back and holds what was sent.
- `false`: it was read back and holds something else, or only part of a
  payload was accepted.
- `null`: this firmware could not be asked. Controller software 3.8.x has no
  lookup by number (`GetToolCoordWithID` is absent), so a slot that is not
  the active tool or frame cannot be read back. The cell model is then the
  record of what that slot holds.

A payload is sent as mass first, then centre of gravity. If the controller
refuses the second call, the answer says the mass **was** written.

## What the controller says now

`GET /api/v1/setup/status` puts the controller's active tool, work frame and
payload next to the cell model and lists every disagreement under `drift`,
for example a tool slot that someone changed on the pendant. It also reports
what this firmware can and cannot be asked.

`POST /api/v1/setup/rotation-check` tests the angle convention
(`R = Rz(rz) · Ry(ry) · Rx(rx)`, fixed axes, degrees) against the
controller's own forward kinematics. It is a calculation on the controller;
nothing moves. Run it once on each robot. A taught tool **point** is checked
by its own fit either way, but taught tool **rotations** and work-frame
**angles** depend on this convention being right.

## The cell model file

`<data_dir>/cell.json`, also served at `GET /api/v1/cell` with its schema at
`GET /api/v1/cell/schema`. Millimetres, degrees, kilograms.

```json
{
  "schema_version": 1,
  "revision": 6,
  "robot": {"model": "fr20", "firmware": "v3.8.1.1",
            "rated_payload_kg": 20.0, "max_payload_kg": 25.0},
  "tools": {
    "sander_disc": {
      "slot": 1,
      "offset": [10.0, -20.0, 120.0, 0.0, 0.0, 0.0],
      "method": "4-point",
      "payload": "sander",
      "quality": {"quality": "good", "worst_mm": 0.27, "points": 4},
      "points": {"points": [[...], [...], [...], [...]]},
      "reason": "new sander fitted",
      "controller": {"slot": 1, "verified": true, "written": [...]}
    }
  },
  "frames": {"table": {"slot": 1, "pose": [350, -100, 150, 0, 0, 30],
                       "method": "3-point",
                       "taught_with_tool": "sander_disc"}},
  "payloads": {"sander": {"slot": 0, "mass_kg": 3.0,
                          "cog_mm": [0, 4, 75], "method": "parts"}},
  "end_effectors": {"sander": {"tool": "sander_disc", "payload": "sander",
                               "shape": [...], "actions": {...}}},
  "mounted_end_effector": {"name": "sander", "at": 1798000000.0},
  "zones": {"source": "zones.json"},
  "io": {"source": "io.json"},
  "limits": {},
  "recipes": {}
}
```

Rules a reader can rely on:

- An entry without `controller` has never been written to the robot. An
  entry whose `controller.written` differs from its current value was
  changed since.
- `method` says whether a value was measured (`4-point`, `6-point`,
  `3-point`, `parts`) or typed in (`entered`); measured entries keep the
  points they were solved from.
- Two names never share a controller slot. Tool 0 and work frame 0 are the
  controller's own defaults and are never claimed.
- `zones` and `io` are merged in from their own files when those exist; this
  file does not store them. Top-level keys this version does not know are
  kept on write.
- A file that cannot be parsed is reported and never overwritten.
