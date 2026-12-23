# Zones: tables, columns and walls the arm must stay out of

A zone is a simple shape in the robot's **base frame**, in millimetres, that
the gateway refuses to move the arm into (or, for a stay-inside zone, out
of). Zones are data: they are stored in `server.data_dir/zones.json`, edited
through `/api/v1/zones` or the console's **Zones** drawer, and every change
is written to the audit trail.

!!! danger "Not a safety function"
    The zone check is an **operational guard in the gateway**. It is ordinary
    software on an ordinary computer, with no performance level. It stops
    honest mistakes from reaching the controller; it does not protect a
    person. The fence, the interlocks, the E-stop and the controller's own
    safety configuration are the protection.

## Two layers, and which is which

| | Gateway layer (this page) | Controller layer |
|---|---|---|
| Where it runs | the FWS process | inside the robot controller |
| Applies to | motion sent through FWS's typed routes | every motion source |
| Sees the pendant, a running program, other clients | **no** | yes |
| Configured | `/api/v1/zones`, console | at the robot (its web interface) |
| Nature | operational | whatever the controller certifies it as |

**Gateway layer covers:** `POST /motion/jog`, `POST /motion/jog/linear`,
`POST /motion/move`, and `POST /programs/{name}/validate` (literal targets
and the paths between them).

**Gateway layer does not cover:** the teach pendant and the controller's web
interface, a program once it is running, the generic command route
(`/api/v1/invoke`), other clients on the robot network, and anything moved
in the cell after the zones were drawn.

**Controller layer.** Use it as well, whenever the robot's software offers
it:

- **Joint soft limits.** Read at `GET /api/v1/robot/limits`; every jog and
  move is already pre-flighted against them. Tightening a joint's limits is
  a blunt but controller-enforced way to keep the arm away from a fixed
  obstacle (for example, narrowing J1 so the arm cannot swing to a column).
- **Collision detection level.** Limits the force of a contact that happens
  anyway.
- **Interference zones / safety walls** in the robot's own web interface.
  Whether a given software version has them, and what they do when
  crossed, must be read from that robot's manual and screen: the gateway's
  registry of the controller's remote procedures contains none for zones or
  walls, so the gateway can neither set nor read them. Configure them at
  the robot and treat the gateway zones as the second layer.

`GET /api/v1/zones` returns both layers under `enforcement`, so a client can
show the difference instead of implying one.

## Shapes

All coordinates are in the robot base frame.

| Shape | Fields | Typical use |
|---|---|---|
| `box` | `center` [x, y, z], `size` [x, y, z] full extents, `yaw_deg` about Z | table, cabinet, part fixture |
| `cylinder` | `base` [x, y, z] (centre of the bottom face), `radius`, `height`; axis is Z | column, post |
| `plane` | `point` [x, y, z], `normal` [x, y, z] pointing to the **allowed** side | wall, floor, ceiling |

Common fields: `kind` (`keep_out`, or `keep_in` for a box or cylinder the
arm must stay inside), `scope` (`arm` = every moving link and the tool,
`tool` = only the tool), `enabled`, `margin_mm` (extra standoff for this
zone), `ignore_links` (links left out of this zone), `note`.

```bash
curl -X PUT localhost:8000/api/v1/zones/table -H 'content-type: application/json' -d '{
  "shape": "box", "center": [-1100, 0, 350], "size": [800, 1200, 700],
  "note": "sanding table"}'

curl -X PUT localhost:8000/api/v1/zones/column -H 'content-type: application/json' -d '{
  "shape": "cylinder", "base": [-600, 900, 0], "radius": 150, "height": 2500}'

curl -X PUT localhost:8000/api/v1/zones/floor -H 'content-type: application/json' -d '{
  "shape": "plane", "point": [0, 0, 0], "normal": [0, 0, 1]}'
```

Creating a zone only adds protection, so it needs nothing more. **Replacing,
disabling or deleting** one can remove protection, so it needs
`overwrite: true` (or `confirm=true` for a delete) and a `reason`; the old
and new shapes are recorded with it.

## How a move is checked

1. **The arm's body.** Each link is one or more capsules fixed in that
   link's frame and placed by the measured kinematic chain (`fws/model.py`).
   The tool is a capsule from the flange to the TCP with radius
   `zones.tool_radius_mm`; the TCP offset is recovered from the same
   telemetry frame as the joints. When an [end effector](end-effectors.md)
   with a shape is mounted, its capsules and boxes take the place of that
   one capsule.
2. **The path, not just the target.** A joint jog is followed in joint
   space. A Cartesian jog or an absolute move is followed along the
   straight TCP line, solved in joint space step by step. Between samples
   the check uses how far any point of the body can travel: if the
   clearance at both ends is larger than that, nothing in between can be
   reached; otherwise the segment is halved again. A thin post between two
   clear poses is found.
3. **The margin.** `zones.margin_mm` (default 30) is kept between the body
   and every zone, plus the zone's own `margin_mm`.
4. **The verdict** is returned in the motion route's answer under `zones`,
   with the smallest clearance, the link concerned and the zone revision it
   was checked against. A refusal is HTTP 409 and names the zone and link.

**Already inside a zone.** If the arm starts inside a zone (it was jogged
there from the pendant, or the zone was drawn around it), moves that back
out are allowed and moves that go further in are refused.

**Failing closed.** While enabled zones exist, a move is refused when it
cannot be checked: no fresh joint angles (`zones.stale_after_s`), no body
geometry for this robot model, a straight line the solver could not follow
(near a singularity), or a zone file that could not be read.

**Full access.** `features.full_access` lifts this guard with all the
others. The console says so.

## The body, and how far to trust it

`GET /api/v1/zones` reports the body under `body`, with its `provenance`:

| Model | Provenance | Meaning |
|---|---|---|
| FR5 | `fitted` | Capsules enclose the vendor's collision meshes. |
| FR20 | `estimated` | Joint positions and link lengths are measured from the controller. Housing radii and the upper arm's sideways offset are **not**: no licensed shell model is available. Padded by 30 mm by default. |
| FR5 or FR20 with other link lengths | `estimated` | The gateway [compares the built-in chain with the controller](arms.md#with-a-robot-connected). When the controller has other lengths, the joints and lengths are its own, and each shape is moved to the joint it sits at. Radii and sideways offsets are still those of the arm the shapes were made for. Padded by 30 mm by default. |
| Any other FR arm (FR3, FR10, FR16, FR30 and their variants) | `estimated` | The gateway [fits the joints and lengths](arms.md#with-a-robot-connected) from the controller. Nobody has measured a shell for these arms, so the shapes are borrowed: the FR5's when both wrist offsets are no larger than the FR5's (102 mm), the FR20's otherwise. Each shape is moved to the joint it sits at on this arm; radii and sideways offsets stay those of the arm they were made for. The note says whose they are. Padded by 30 mm by default. |

The simulator (`fws --simulator`) names its arm like a controller does (FR5 by default, `--arm` for another) and gets that arm's body from the table above.

For an estimated body, switch on **Show body** in the console and compare
the capsules with the real arm (a tape measure across the widest housings
is enough) before working close to an obstacle. Adjust
`zones.body_padding_mm` and `zones.tool_radius_mm` until the capsules wrap
the arm and the tool.

A robot model the gateway has no geometry for refuses motion while enabled
zones exist. That includes an FR5 or FR20 whose controller no FR chain
reproduces, and an arm whose wrist offsets are more than 5 % over the
FR20's: its housings are bigger than any shape here, and shapes known to
be too small are worse than none. Set `zones.model` if the controller's
model string is not recognised.

## Dry run, live status, events

- `POST /api/v1/zones/check` answers "would this move be allowed" for
  `joints` or a `pose`, with `path` `joint`, `linear` or `point`. It moves
  nothing.
- `GET /api/v1/zones/status` gives the live clearance to every zone, the
  closest link, and the body's capsules for drawing. With a mounted end
  effector that has a shape, `tool` holds the shape in the base frame and
  whether the controller's active tool point is that record's.
- The monitor publishes `zone.entered` and `zone.left` on `/ws/events` when
  the live arm crosses a zone, whatever moved it. With
  `zones.stop_on_entry = true` it also issues the gateway's functional stop
  when the **moving** arm enters a zone. That stop is late by design (the
  arm is already inside) and is not a protective stop.

## Settings

```toml
[zones]
enabled = true
model = "auto"          # auto | fr5 | fr20 | sim
margin_mm = 30.0
tool_radius_mm = 60.0
# body_padding_mm = 30.0
stale_after_s = 1.0
monitor = true
stop_on_entry = false
```

## Checking zones on a real cell

The gateway's own tests place the arm by forward kinematics only; nothing
in them moves a robot. Before relying on zones in a cell, a person at the
robot, with someone at the E-stop, should:

1. Open the console, switch on **Show body**, and confirm the drawn arm
   matches the real one in two different poses (the model badge should
   read under 1 mm).
2. Draw one zone well away from everything, in free air, and jog slowly
   toward it at low speed. The jog must be refused before the drawn
   boundary, with the zone's name in the message.
3. Jog away from it. That must be allowed.
4. Only then draw the real obstacles, with a margin that covers how
   roughly they were measured.
