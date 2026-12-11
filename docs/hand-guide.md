# Hand-guide mode

A collaborative arm can be made compliant, so that it holds itself against
gravity and follows a hand. Fairino calls this drag teaching. It is how
positions get taught, and it is the one mode in which the arm moves with no
command from software.

Hand-guide mode is **not a safety function**, and neither is leaving it. The
force and speed limits that apply while someone holds the arm are part of the
controller's safety configuration, which the gateway does not read or change.
The person guiding the arm needs the E-stop within reach.

!!! warning "Not yet measured on our arms"
    `DragTeachSwitch` and `IsInDragTeach` are in every published SDK release,
    but this gateway has not sent them to the FR5 (3.8.5.1) or the FR20
    (v3.8.1.1). The vendor examples switch to manual mode first. The first
    entry on each arm is a supervised test: bare flange or a correct payload,
    one hand on the arm, the other person at the E-stop.

## Routes

| Route | What it does |
|---|---|
| `GET /api/v1/handguide` | state, the open session, and `blockers`: what stands in the way of entering |
| `POST /api/v1/handguide/enter` | make the arm compliant |
| `POST /api/v1/handguide/exit` | make it hold position again; never gated |
| `POST /api/v1/handguide/points` | save the pose under the hand |

`GET /handguide?detail=false` uses only the gateway's record and the status
frame, so it is cheap enough to poll while someone is guiding.

## Entering

`POST /handguide/enter` is refused (409, with the full `blockers` list) unless:

- the caller holds the motion lease;
- the robot software has the call (see `GET /api/v1/system/firmware`);
- there is a fresh status frame;
- the arm is in **manual** mode, from a trusted status frame or from the last
  mode set through this gateway. Unknown counts as not manual;
- no program is running or paused;
- the controller is not faulted.

Without `confirm=true` it answers 400 with the payload the controller will
use to hold the arm up, and `warnings` when that payload is 0 kg or cannot be
read. A wrong payload makes a compliant arm drift or drop.

The audit event `handguide.enter` is written before the command is sent. If
the controller is already in the mode (entered on the pendant), nothing is
sent and the gateway adopts it (`adopted: true`).

`active` in every answer is the controller's own reply to `IsInDragTeach`.
`null` means it did not say. It never means off.

## Leaving

`POST /handguide/exit` needs no lease and no confirmation. The gateway also
leaves the mode by itself, and records why in `last_exit` and in the audit
trail (`handguide.exit`):

- on every stop that halts motion (`POST /safety/stop`, the lease watchdog,
  a zone stop). The step appears as `LeaveHandGuide` in the stop result;
- when the control lease the session was opened with is released or lapses;
- when the status stream is older than 2 s;
- when the gateway shuts down.

If the controller leaves the mode itself (pendant, fault, E-stop), the
session is closed and nothing is sent.

A power cut or a crashed gateway is not covered: the controller stays in
whatever mode it was in.

## Recording points

`POST /handguide/points` saves the pose from one fresh status frame as a
named pose. With no `name` it uses the next free `hg_001`, `hg_002`, ... With
`sequence` it also appends a joint move to that waypoint sequence, creating
it if needed. It works only while a session is open and only for the client
that opened it; at any other time use `POST /poses/{name}/capture`.

## Events and audit

Event bus kind `handguide` (`active`, `by`, `reason`). Audit actions:
`handguide.enter`, `handguide.refused`, `handguide.exit`, `handguide.point`.
