# Joint torque: what the number is

FWS shows the controller's joint torque as the controller reports it,
labelled "unconfirmed" and without a unit, until a person on site has compared
it with a torque that is known. This page says why, what was measured, and how
to check an arm of your own.

## The short version

- The vendor's SDK gives the reading in N·m. On an FR20 with robot software
  3.9.8 it was not N·m at the joint: one unit of it stood for about 140 N·m on
  joints 2 and 3.
- The controller's own call, `GetJointTorques`, answers that same number. So a
  reading that agrees with the call is shown to come from the controller. It is
  not shown to be N·m.
- On that arm the same six numbers also arrive as the motor current and as
  the driver torque. They are one reading under three names.
- The target torque is on another scale again. At rest it is the arm's
  gravity load at 100 N·m per unit, in each of eight poses.
- At rest the reading does not repeat from one arrival at a pose to the
  next, by a sixth on joint 2. Check it on a slow pass, not on a still arm.
- Nothing in FWS decides on the reading, and nothing records or publishes it
  as N·m, until a person has attested it.
- No other arm has been measured. That includes the FR5.

## Where the number comes from

| Source | Name | What the vendor says of it |
|---|---|---|
| CNDE (TCP 20005) | `actual_joint_torque` | "current torque of the six axes, unit N·m" |
| CNDE | `actual_joint_current` | "present current of the six joints, unit A" |
| CNDE | `joint_driver_torque` | "joint driver torque", no unit |
| CNDE | `target_joint_torque` | "joint command torque", no unit |
| XML-RPC | `GetJointTorques(1)` | "get the current joint torque", no unit |
| Status frame (TCP 8083) | joint torque, by position | 1000 times what `GetJointTorques` answers (compared on an FR5, robot software 3.8.5.1) |

The vendor's words are the comments in fairino-python-sdk 2.3.2, `Robot.py`
(`jt_cur_tor`, `actualJointCurrent`, `jointDriverTorque`, `jt_tgt_tor`, and
the docstring of `GetJointTorques`), translated.

## What was measured

One arm: an FR20 with robot software 3.9.8, mounted on the floor. The payload
set in the controller was 1.56 kg, 64.81 mm out from the flange. Everything
was read through the gateway, over CNDE. No reading needed a write to the
controller.

### One reading under three names

Over 60 s at rest (7171 frames, 23 Dec 2026) `actual_joint_torque`,
`actual_joint_current` and `joint_driver_torque` carried the same numbers.
In 25 of the frames they differed, as two samples a moment apart do.

`GetJointTorques(1)` answered the same reading: 2.41 on joint 2 while the
stream read 2.40.

### Its steps

At rest the reading moves in steps, and the step differs per joint:

| Joint | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|
| Step | 0.0072 | 0.0072 | 0.0038 | 0.001 | 0.001 | 0.001 |

Joint 2 wandered over 0.19 around 2.4 with the arm still.

### Against the arm's own weight

Six recordings of the arm running programs (18 and 19 Dec 2026, 53 minutes,
384,000 frames) hold the reading, under its name as current, beside the
joint angles and speeds. For every fifth frame the gravity load on each joint
was worked out from the pose: the link masses and centres of mass of the
vendor's URDF, plus the controller's payload. The reading was then fitted as

    reading = a × load + f × sign(speed) + c × speed

on frames where the joint moves steadily in one direction. `1/a` is how many
N·m at the joint one unit of the reading stands for, and `f` is friction.

| Joint | Load in these frames | N·m per unit, as above | With a constant term added | Friction `f` |
|---|---|---|---|---|
| 2 | 370 to 426 N·m | 142.5 | 163.5 ± 6.5 | ±0.47 units |
| 3 | 93 to 112 N·m | 139.6 | 148.0 ± 7.4 | ±0.17 units |
| 4 | 10.0 to 10.4 N·m | 150.9 | not determined | ±0.04 units |

On joints 2 and 3 the first fit explains 95 and 96 % of the reading's
spread. All 7211 frames at rest lie inside the friction band of the first
fit, widened by 0.02 units for the reading's noise. Fitted on the frames at
rest alone, with a constant term, joint 2 gives 146.9 and joint 3 gives
135.2.

What the numbers rest on, and how far they move:

- The link masses are the URDF's. Nobody weighed the arm.
- The payload is the controller's setting. With 0 kg the first fit gives
  134.5 (joint 2) and 125.4 (joint 3), with 3 kg 149.9 and 152.7.
- Joint 2 moved through 15° in these recordings and joint 3 through 45°, so
  the load covers a narrow range. On joint 4 it hardly changes at all, which
  is why only the fit without a constant term says anything there.
- Joints 1, 5 and 6 carried next to no gravity load in these poses. Nothing
  is known about their scale.

So on joints 2 and 3 one unit is about 140 N·m, and between 125 and 170
across everything above. It is not 1.

### The target torque is on another scale

At rest, `target_joint_torque` is the arm's gravity load on a scale of
100 N·m per unit.

In one pose at rest (23 Dec 2026) it read 3.3912, 0.8398 and 0.098 on joints
2, 3 and 4. The gravity load worked out for that pose is 339.5, 84.3 and
9.83 N·m: 100.1, 100.4 and 100.3 times the target.

A run that held the arm still in eight poses (24 Dec 2026) gave the same in
every one of them:

| Joint | Load across the eight poses | Load per unit of target, pose by pose | One factor for all eight | Worst miss with that factor |
|---|---|---|---|---|
| 2 | 249 to 462 N·m | 100.12 to 100.34 | 100.18 | 0.41 N·m |
| 3 | 78 to 119 N·m | 100.13 to 100.56 | 100.33 | 0.18 N·m |
| 4 | −3.9 to 10.1 N·m | not given: the load passes through zero | 100.70 | 0.08 N·m |

The target has the sign of the torque that holds the arm up.

The match needs the payload. With no payload in the load worked out here the
three factors are 94.7, 91.3 and 74.2, and with 3 kg they are 105.3, 108.7
and 125.2. So the target includes the payload set in the controller. It does
not tell that payload from one a little lighter and off the axis: in the
same run the force sensor weighed the tool as 1.41 kg at (−13.0, 6.2, 58.7)
mm from the flange, and with that the factors are 99.7, 99.5 and 99.3.

The target was not read while the arm moved.

The reading at rest in the first pose was about 2.40, 0.54 and 0.078: the
target is about 1.4, 1.6 and 1.3 times it.

### At rest the reading does not repeat

In the run of 24 Dec 2026 the arm came back to one pose six times. The target
read 3.053 on joint 2 and 1.094 on joint 3 each time. The reading did not.
Five of the arrivals gave one still stretch each, 0.9 to 30.8 s long, and
this is its mean over each:

| Joint | The reading, arrival by arrival | Spread |
|---|---|---|
| 2 | 2.138, 1.981, 1.913, 2.271, 2.109 | 17 % of their mean |
| 3 | 0.797, 0.834, 0.806, 0.712, 0.758 | 16 % of their mean |

The other arrival, the third in time, came as two stretches with joint 1
moving between them. It read 1.877 and 1.990 on joint 2, and 0.795 and 0.690
on joint 3.

The way each joint last moved does not order the values. Over eleven still
stretches in seven poses the load per unit of reading ran from 135 to 161 on
joint 2 and from 114 to 158 on joint 3, with medians of 145 and 143. One pose
at rest therefore gives the scale to no better than about ±10 %. The fit over
moving frames above is what the 140 rests on.

## What is not known

- What the reading is. Steps that differ per joint fit a drive value given in
  thousandths of a per-drive rating, which is a common way for servo drives to
  report torque. That is a guess.
- Whether it is amperes. If it were, one ampere would give about 140 N·m at
  joint 2. By the balance of power that means a back-EMF of some hundreds of
  volts at the catalogue's joint speed of 120°/s. Whether that can be depends
  on the drive's supply voltage, which was not checked.
- Why the target and the reading are on different scales, and what the
  target is. Its match with the load in eight poses, payload included, fits
  the controller's own estimate of the gravity load at 100 N·m per unit. A
  torque on the motor side of a gear of about 100 to 1 would give the same
  numbers. Nothing here tells the two apart.
- The target while the arm moves.
- Any other arm, and any other robot software. On an FR5 with robot software
  3.8.5.1 the status frame was compared with `GetJointTorques` and with
  nothing else.

## What FWS does with the reading

| Where | Confirmed by a person | Not confirmed |
|---|---|---|
| `/ws/state` | `joint_torque` | `joint_torque_unconfirmed` |
| `GET /api/v1/robot/state` | `joint_torque_nm` and `joint_torque_reported` | `joint_torque_reported` only; `joint_torque_nm` is `null` |
| `GET /api/v1/sensors/joint_torques` | `joint_torque_nm`, `unit: "N·m"` | `joint_torque_reported`, `unit: null`, and `unit_note` says why |
| Metrics | `fws_joint_torque_nm` and `fws_joint_torque_reported` | `fws_joint_torque_reported` only |
| Recorder, CSV | `torque1` to `torque6` | `torque_unconfirmed1` to `torque_unconfirmed6` |
| ROS 2 bridge | `effort` in `joint_states` | no `effort` |
| Console | the chart and the Drives column, with the unit | the same, marked "unconfirmed", with no unit |

The trust level of the reading is `documented` until a person attests it,
and `confirmed` after. That holds on every source, the FR5's 433-byte frame
included: up to 0.1.0a20 FWS trusted that frame's torque and called it N·m,
because it had matched `GetJointTorques` on site.

Where the controller sends the same six numbers as current and as torque,
the console's Drives page says so and puts no "A" over the current.

### The comparison with the controller's call

While the arm is still and no program runs, the gateway asks
`GetJointTorques(1)` and compares the answer with the stream. It reads the
stream before and after the answer, and drops the comparison if those two
differ.

- The numbers are **the same** when no joint differs by more than 10 % of the
  largest number compared. Three such comparisons are kept as evidence that
  the stream holds the controller's own answer, and the controller is not
  asked again.
- They are **far apart** when a joint differs by more than 50 %: a wrong sign,
  two joints changed over, another scale. Three in a row take the reading off
  the screen (`contradicted`).
- In between, nothing is settled. Nothing is settled either when the largest
  number is below 1.0: near zero agrees with near zero on any scale. The
  controller is then asked again only once the arm stands somewhere else.

No threshold is a unit. `GET /api/v1/sensors/joint_torques` gives the last
comparison in `last_comparison`, and `cross_checked_against` once the three
matches are in. `safety.cross_check_s = 0` switches the comparisons off.

## Checking your own arm

You need a torque that is known in N·m at a joint. A weight at the flange
gives one without trusting the arm's link masses.

1. Pick joint 2 or 3 and a pose in which the tool is far out from that
   joint's axis. Measure the horizontal distance `r` from the axis to where
   the weight will hang.
2. With no weight, move the joint slowly up through the pose and then slowly
   down through it, at the same speed, and note the reading each time it
   passes. Friction pushes the two readings apart by the same amount, so take
   the middle of them. Do not read it with the arm standing in the pose: at
   rest the reading depends on how the arm came to stop, by a sixth on the
   FR20 above.
3. Hang a known mass `m`, set the payload in the controller as you would
   for any tool of that weight, and do the same again.
4. The reading changed by `d`. One unit of it stands for `m × 9.81 × r / d`
   N·m at the joint.

This moves the arm with a weight on it. Do it under your site's own rules for
that. FWS does not move the arm for it, and reading the stream is all it
needs: `joint_torque_unconfirmed` in `/ws/state`, or the console's Drives
page.

If the result is 1 within a few percent, the reading is N·m at the joint, and
you can say so:

```bash
curl -X POST localhost:8000/api/v1/telemetry/trust/joint_torque/attest \
  -H "X-FWS-Control-Token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"who": "your name", "confirm": true,
       "note": "5.0 kg at 0.80 m from joint 3: reading rose by 39.1"}'
```

`$TOKEN` is from a control lease on the `config` domain. From then on the
reading is `joint_torque`, with its unit, in every place of the table above.
The attestation is kept with its note, and
`DELETE /api/v1/telemetry/trust/joint_torque?reason=...` drops it again.

If the result is not 1, do not attest. FWS has no setting that rescales the
reading. An issue with the arm model, the robot software and your numbers
would help the next person: we know of no such measurement published for
another arm.
