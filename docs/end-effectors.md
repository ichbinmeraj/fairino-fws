# End effectors

An end effector is one record for one tool on the flange: where its tool
point is, how heavy it is, what shape it has, which signals drive it, and
its force sensor settings when it sits on one. **Mount this tool** writes
all of it to the controller in one confirmed step.

Before this, the same tool was set up in five places (tool point, payload,
gripper signals, the zone check's tool radius, the force sensor), and
changing the tool meant five chances to leave one stale. A payload left over
from the last tool is a common reason for an arm that sags or stops with a
collision fault.

Nothing on this page moves the arm.

!!! note "Experimental in the 0.1 line"
    End effectors are one of the two experimental parts of FWS: the routes
    under `/api/v1/cell/end-effectors` and `/api/v1/gripper` can change in
    any release, and less of them has run on real hardware than of the rest
    ([Versioning & contract](versioning.md)).

!!! note "Run on the simulator only so far"
    Every test of the mount step is on the simulator. The calls it sends
    are the ones the [setup](setup.md) and force routes already send, in a
    fixed order. On a real arm, watch the first mount and compare the
    pendant's tool and payload with the answer.

## The record

```json
PUT /api/v1/cell/end-effectors/sander
{
  "tcp": [0, 0, 128, 0, 0, 0],   "tool_slot": 2,
  "mass_kg": 2.4, "cog_mm": [0, 5, 60], "payload_slot": 2,
  "kind": "sander",
  "shape": [
    {"type": "box", "center": [0, 0, 110], "size": [150, 150, 40]},
    {"type": "capsule", "a": [0, 0, 0], "b": [0, 0, 90], "radius": 45}
  ],
  "actions": {"on":  [{"signal": "sander_run", "value": 1}],
              "off": [{"signal": "sander_run", "value": 0}]},
  "force_sensor": {"payload_kg": 1.9, "payload_cog_mm": [0, 0, 45],
                   "reference": "tool"},
  "reason": "sander fitted"
}
```

| Field | Meaning |
|---|---|
| `tcp`, `tool_slot` | The tool point from the flange, `[x, y, z, rx, ry, rz]` in mm and degrees, and the controller tool number (1 to 14) it is written to. Or `tool`: the name of a tool point taught on the [Setup](setup.md) page. |
| `mass_kg`, `cog_mm`, `payload_slot` | Everything on the flange (tool, adapter, fingers, the share of hose the wrist carries), its centre of gravity from the flange centre, and the controller payload number (0 to 14). Or `payload`: the name of a payload in the cell model. |
| `shape` | Up to eight capsules and boxes in the flange frame, for the zone check and the 3D view. See below. |
| `signals`, `actions` | Names from the [signal map](io.md), and named lists of signal writes. |
| `force_sensor` | The mass **below** the sensor with its centre of gravity in the sensor's frame, and the frame readings use (`tool` or `base`). Leave it out for a tool with no sensor. |
| `library` | The id of a known tool to start from. See below. |
| `kind`, `note`, `reason` | `reason` is required and kept with the record. |

The tool point and the payload are saved in the cell model's own `tools`
and `payloads` sections, under the end effector's name, and the record
points at them. There is one copy of each number, and the checks of the
Setup page (the arm's maximum payload, a slot used twice) apply. A tool
point or payload that an end effector uses cannot be deleted.

On an existing record, send `overwrite: true`; anything left out keeps its
value.

`GET /api/v1/cell/end-effectors` lists every record with its tool point and
payload resolved, `can_mount` with the reasons when it cannot, and
`mount_plan`: what mounting would write, in order.

## The shape

The zone check used to treat every tool as one capsule from the flange to
the tool point, with the radius `zones.tool_radius_mm`. A spray gun on a
lance or a wide sanding plate is not that. A shape is a few pieces in the
flange frame (origin at the flange centre, Z pointing out of the flange):

```json
{"type": "capsule", "a": [0, 0, 0], "b": [0, 0, 300], "radius": 20}
{"type": "box", "center": [0, 0, 60], "size": [400, 60, 20], "rpy_deg": [0, 0, 0]}
```

- **While this end effector is the mounted one**, the [zone check](zones.md)
  uses its shape in place of the plain capsule, for jogs, moves, program
  validation and the live monitor.
- **A box is checked as capsules that enclose it.** The box is cut into
  slabs and each slab is wrapped in a capsule along the box's longest side.
  The capsules contain the whole box and reach past it, most at the two
  ends of the long side (14 mm for the 400 x 60 x 20 plate above). The
  error is always toward "closer to the zone", and the record's
  `shape_notes` says how large it is. `checked_as_capsules` lists them.
- **When the controller's active tool point is not the mounted record's**,
  the tool on the flange may be another one. The check then uses the shape
  **and** the plain capsule to the live tool point, and
  `GET /api/v1/zones/status` says so under `tool`. Mount the tool that is
  on the flange.
- The shape is what you typed. It knows nothing about a hose, a cable or a
  part in the gripper. It is an operational check, not a safety function.

A record without a shape is checked as before.

## Mount this tool

```
POST /api/v1/cell/end-effectors/sander/mount
X-FWS-Control-Token: <config lease token>

{"confirm": true, "reason": "sander fitted"}
```

It needs the `config` lease held by the caller, `confirm: true` and a
reason, and it is refused while a program runs or is paused. Without `confirm` the
refusal carries the plan. It writes, in this order:

1. the payload (`SetLoadWeight`, `SetLoadCoord`),
2. the tool point (`SetToolCoord`, which carries the payload's number),
3. the force sensor's payload (`SetForceSensorPayload`,
   `SetForceSensorPayloadCog`), when the record has one,
4. the force sensor's reference frame (`FT_SetRCS`), when the record has one.

The answer lists each step with what was written and whether it could be
read back, as on the Setup page. The record becomes the mounted end
effector in the cell model (`mounted_end_effector`).

What mounting does **not** do:

- It does not move the arm and switches no signal.
- It does not zero a force sensor. Do that with the tool hanging free and
  the arm still (`POST /api/v1/force/zero`).
- It does not select a tool by itself. On the robot software observed so
  far, writing a tool slot also made it the active tool. Where it does not,
  the answer says which tool is active and to select the right one on the
  pendant.

**If a step fails**, mounting stops there. The answer (HTTP 502) names the
step and lists what the controller already took: it may then hold the new
payload with the old tool point. Which end effector is recorded as mounted
is not changed. Fix the cause and mount again.

`POST /api/v1/cell/end-effectors/unmount` records that nothing is mounted.
It sends nothing to the controller, which keeps the last tool point and
payload until another tool is mounted. The zone check goes back to its
plain capsule.

"Mounted" is what this gateway last wrote. A tool changed on the pendant,
or by hand, does not show there; `GET /api/v1/setup/status` shows what the
controller holds now.

## Actions

```
POST /api/v1/cell/end-effectors/gripper/actions/close
{"confirm": true}
```

An action writes its signals in order. It runs only for the mounted end
effector, so "close" cannot reach another tool's valve, and it needs the
`motion` lease and `confirm: true`, like the gripper routes. An action may
only write signals the map marks writable, within their bounds; that is
checked when the record is saved, and again for every signal of the action
before the first one is written, so a refusal never follows a write.

An action that drives a signal the map marks as a hazard output away from
its safe value needs a `reason` as well, as `PUT /signals/{name}` does. The
record's `actions_needing_reason` lists them. The values, the hazard
signals and the reason go into the audit log.

Several grippers in one cell are several records. The single gripper of
[`/gripper`](io.md), with its part-held and part-lost logic, is unchanged
and separate.

## The library

`GET /api/v1/cell/end-effectors/library` lists tools people put on FAIRINO
arms, with the numbers from their data sheets: FAIRINO's FR-6F-75MM sensor
and the Jodell grippers in its accessories catalogue, DH-Robotics PGE, PGC
and AG, OnRobot RG2, RG6, 2FG7, VG10, VGC10, Sander and HEX-E QC, Robotiq
2F-85, 2F-140, Hand-E and EPick, the SCHUNK Co-act EGP-C 40 and the Schmalz
ECBPi.

```json
PUT /api/v1/cell/end-effectors/rg2
{"library": "onrobot-rg2", "tool_slot": 3, "payload_slot": 3,
 "reason": "gripper fitted"}
```

How to read it:

- **Every number names its document.** Each entry carries `sources`, and
  each value the key of the one it was read from. The record keeps them.
- **A value no data sheet gave is `null`** and listed under
  `not_in_data_sheet`. The record is refused until you give it. The OnRobot
  Sander's data sheet, for example, has no centre of gravity and no tool
  point, so both must be sent with the request. Nothing is filled in.
- **Mass is the tool alone** unless the entry says more. Add the flange
  adapter, a quick changer, fingers, cups and hoses: the payload on the
  controller must be the total.
- **The shape is derived**, not from a data sheet: one capsule that
  encloses the maker's outer dimensions at any turn about the flange axis.
  It is larger than the tool. Replace it once the tool is on the arm.
- **Centre of gravity and tool point** are from the tool's own mounting
  face. The makers show their axes only in a figure, so x and y depend on
  how the tool is turned on the flange.
- **The numbers were read from the text extracted from each document** on
  23 Dec 2026. They were not compared with the printed page by eye and none
  was measured on a tool. Check them against your own data sheet, or weigh
  the tool, before the first mount on a real arm.

`fairino_gripper` gives the two numbers the controller's own gripper
commands take for a make (`SetGripperConfig` company and device), where
FAIRINO's SDK manual lists it: Robotiq, Huiling, Tianji, Dahuan and
Zhixing. That the controller's driver works with a given model was not
tested here.

## In the console

**Setup › End effectors.** Pick a known tool or fill the form in, save,
then **Mount this tool**: the dialog lists what will be written, as the
gateway reports it, and asks for the reason. The mounted tool's shape is
drawn on the arm in the 3D view, dashed when the robot's active tool is not
the mounted one.
