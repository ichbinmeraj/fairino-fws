# Sanding

FWS holds the data of a sanding process and switches the sander. It does not
run the stroke: constant-force motion belongs in the Lua program next to its
moves (see `GET /api/v1/force/strategies`), and FWS does not generate that
call.

Open the page at `/ui/sanding`. It loads without a key and holds none; every
number on it comes from the API with the key you type in.

!!! warning "Not a safety function"
    Nothing here is an emergency stop or a protective stop. "Sander off" and
    the gateway's stop are operational commands sent over a network. Guarding,
    the dust-extraction interlock and the sander's hardware off path are
    decided at the cell.

!!! note "Experimental in the 0.1 line"
    Sanding is one of the two experimental parts of FWS: its routes can
    change in any release, and less of it has run on real hardware than of
    the rest ([Versioning & contract](versioning.md)). Its tests run against
    the simulator and a stand-in for the sander's box. Noted from one cell,
    an FR20 on robot software 3.9.8 with an OnRobot Sander (firmware 2.0.2):
    with 0.1.0a28 and 0.1.0a29 the sander was switched on six times and off
    six times through the gateway, and a program beside the gateway has
    offered its push setting to it. There an "off" was answered `confirmed`
    and `stopped` while `current_rpm` still read 1939 and 3689, and 0 rpm
    was read half a second later. `state.at_rest` now says whether the pad
    stands, as far as the sander's feed reads. It has run on the simulator
    only.

## What you set up once

`PUT /api/v1/sanding/hardware` describes what is on the flange:

| Field | Meaning |
|---|---|
| `compliance` | `robot_ft` (flange force sensor, the arm holds the force), `active_flange` (the device holds the force, the arm runs a position path), `passive` (spring or air), or `undecided` |
| `force_min_n`, `force_max_n`, `stroke_mm` | the device's range |
| `tool_mass_kg`, `robot_payload_kg` | for the payload budget |
| `sander_kind`, `pad_diameter_mm`, `orbit_mm`, `speed_min_rpm`, `speed_max_rpm` | the sander |
| `sander_output` | the digital output that runs the sander |
| `speed_control` | `fixed`, `presets` (digital outputs select a speed programmed in the sander's control box), or `analog` |
| `extraction_input` | digital input that proves dust extraction is running |

`GET /api/v1/sanding/hardware/templates` gives starting values for known tools
and says which of them were checked against a source.

With `undecided`, every recipe is blocked. That is deliberate: a recipe cannot
be checked against a force range nobody has stated.

## Recipes

A recipe carries force, sander speed, feed, overlap, grit, tilt, passes, the
abort force, the surface-search values and the disc life together, because
removal depends on all of them:

    removal ∝ contact pressure × abrasive speed × time under the pad

`derived` in every recipe answer gives those quantities, and a
`removal_index` that compares recipes. It predicts no depth until
`POST /recipes/{name}/calibrate` is given one measured result; the constant
is then valid for that abrasive, grit and coating only.

`findings` lists what is wrong, each `block`, `warn` or `info`. Examples: a
set-point outside the device's range, a speed that is not one of the presets,
a force inside the error band of the arm's own force control, tool mass plus
abort force above the arm's payload.

Every change needs a `reason` and the `config` lease, and is written to the
audit trail with the recipe's revision and hash.

## Coverage preview

`POST /api/v1/sanding/plan` (or `GET /recipes/{name}/plan`) returns the
serpentine pad-centre strokes for a flat panel, with path length, time and
discs needed. First and last strokes carry the reduced edge force. This is
geometry for a preview. It is not a program and nothing is sent to the robot.

## The sander

`POST /api/v1/sanding/sander/on` is refused unless all of these hold:

1. the sander's output is listed in `[safety] safe_outputs`, and every stop
   sets it to 0 and to nothing else, so every stop and the lease watchdog
   switch it off first ([below](#what-a-stop-sets-the-sanders-output-to));
2. the caller holds the `motion` lease, so a client that disappears is covered;
3. `confirm` is true;
4. where an extraction input is mapped, it reads on.

Speed outputs are written before the run output. `POST /sander/off` is never
gated. FWS records what it commanded; it cannot read the output back.

### What a stop sets the sander's output to

A sander on an output is on at 1 and off at 0. That its output is listed
in `[safety] safe_outputs` does not say that a stop switches it off. A
stop writes that list in the order of the settings file, and then the
named signals that have a `safe_value` ([inputs and outputs](io.md#stops)).
So a stop can set the sander's output to 1 in three ways:

- the list gives the output a safe value of 1, which is right for a valve
  that is shut while it is on, and wrong for a sander;
- the list names the output twice, once with 1: both are written;
- a named signal sits on the same output, and its safe value puts 1 on the
  wire (`"safe_value": 1`, or 0 on a signal with `"invert": true`). It is
  written after the list, so it has the last word.

`GET /sander` says what a stop does, in `safe_value`:

| `safe_value` | What a stop does to the sander's output |
|---|---|
| `0` | every write a stop makes to it is 0 |
| another number | the first value a stop writes to it that is not 0 |
| `null` | no stop writes it, or no output runs the sander |

`in_safe_outputs` says only that the settings file lists the output. While
`safe_value` is not 0, a stop would not switch the sander off, and with 1
it would start it. The gateway then

- refuses `POST /sander/on` with `409` and the reason: which output, which
  value, and whether it comes from `[safety] safe_outputs` or from which
  named signal;
- answers `blocked` for `sander_output` in `GET /readiness`, with the same
  reason;
- carries that reason as a warning in `GET /api/v1/system/health`, from its
  start on and for as long as the settings say so, also on a cell whose
  sander is started by a program or by hand;
- holds Start on its sanding page and on the console's sander card, with
  the reason beside it.

Only a 1 on a digital output is called a start: that is the gateway's own
"on". What the controller makes of another number, or a sander of a
percentage on an analog output, is not known to the gateway. It says "may
start it" there, and refuses all the same. The stop itself is not changed
by any of this: it writes what the settings say. A sander on the network
is stopped through its box, and its start is not held by this.

This was found by reading the code and reproduced on the simulator. It has
not been seen on a cell.

`GET /sander` answers "is the sander switched on?" in one word,
`state.value`, and says in `state.source` where the word comes from.
Whether its pad stands is a second answer, `state.at_rest`, which only a
sander on the network can give
([Switched off is not at rest](#switched-off-is-not-at-rest)). For a sander
on an output the word is that record: "on" after an "on", and "off" after
an "off" that the controller took. An "off" that was not carried out is on
record as "off (failed)", and that is no "off": `state.value` is then "unknown"
until an "off" goes through, because the sander may be running. Look at
it, and switch it off again. That is so after an earlier "off" that did
go through as well: the gateway cannot see who else has started the sander
since. A program on the controller sets the output, and a sander's box
takes a start from anybody. "unknown" is also the answer where nothing is
on record.

A stop switches the sander off without passing through these routes: `POST
/api/v1/motion/stop`, `POST /api/v1/safety/stop`, a lease that lapses, a
zone, the end of the gateway. `GET /sander` brings the record up to date
with the stops since the last command, by what they did for the sander.
`at` is when the latest of them began. While a stop has begun and has not
got that far, the record stays as it was.

For a sander on the network it goes by the box's answer to the latest
stop that began after the last command:

- The sander's box answered the stop: "off" by "a gateway stop". An "off"
  that went through before it stays as it is, with who sent it and when.
- The stop failed for the sander (see `SanderStop` below): "off (failed)"
  by "a gateway stop", whatever the record said before. The sander may be
  running.

For a sander on an output it goes by where the stop left that output. A
stop can write to one output more than once
([above](#what-a-stop-sets-the-sanders-output-to)), and the last write
stands. The writes that count are the ones the stop makes once the program
is stopped, because a program can set the output before that.

| The stop left the output | `last_command` |
|---|---|
| at 0 | "off" by "a gateway stop". An "off" that went through before it stays as it is |
| digital, at 1 | "on" by "a gateway stop", with `speed_rpm` null: that stop has started the sander, or left it running |
| analog, at another value | "off (failed)" by "a gateway stop": the sander may be running |
| nobody can say where | "off (failed)" by "a gateway stop": the sander may be running |

Nobody can say where an output stands after a write that the controller
did not take. Such a write may have been carried out all the same, when
only its answer got lost on the way. So the output is known again only
where it stood at that value already, or where a later write was taken: a
0 that was taken and then a 0 that was not is still "off", and a 0 that
was taken and then a 1 that was not is "off (failed)". An "on" and an "off
(failed)" are on record whatever was there before. Under "commanded on"
the console's sander card and the gateway's sanding page then say that a
stop left the output at 1.

Stops can run at the same moment: a person presses Stop while a lease
lapses, or two programs that watch a run both send one. Each of them
writes to the sander's output, and the gateway does not note in which
order their writes went out. So it says where they left the output only
where they all left it at the same value. Otherwise nobody can say where
it stands.

And a stop writes to the outputs before it stops the program and again
after. An "off" for the sander can arrive in between, and that stop's last
write follows it. So the record goes by every stop that was not done with
its writes when the command on record was sent, whenever that stop began.
In which order an "off" and the last write of such a stop went out, the
gateway does not note either. Where the "off" came last, the record says
what the stop left all the same: "on" or "off (failed)" for a sander that
the "off" has stopped. Look at it and switch it off again. An "off" that
is sent when the stop has ended is on record as what it is.

Where every stop sets the sander's output to 0 and to nothing else, the
record reads "off (failed)" after a stop only where a stop has answered
that a write to that output failed.

A stop that writes nothing to the sander's output leaves the record as it
is. That the controller took a write is its answer to the command; it is
not a reading of the output.

The record used to go by one write only: the one from `[safety]
safe_outputs` that sets the sander's output to 0. A stop that wrote 0 and
then 1 left "off" on record for an output that stood at 1, a stop whose
only write was a 1 left the record as it was, and a 0 that a named signal
wrote was not seen. This was found by reading the code and reproduced on
the simulator. It has not been seen on a cell.

After that, of two stops at the same moment the record went by the one
that began later, and it held an "off" only against the stops that began
after it. Where every stop writes 1 and then 0, and the 0 of the stop that
began earlier was not taken, the record read "off" for an output that
stood at 1. And an "off" in the middle of a stop that then left the output
at 1 stayed "off" on record. Both were found by reading the code and
reproduced on the simulator, and neither has been seen on a cell. Both
need settings under which a stop writes something other than 0 to the
sander's output, with which the gateway starts no sander.

For the sander its "off" has the last word. An "on" that was asked for
before an "off" is not carried out after it, and one that arrives while
the sander is being switched off is refused: `409` with `detail.code`
`overtaken_by_off`
([control and safety](control-and-safety.md#the-sanders-off-has-the-last-word)).
Send the "on" again if the sander is still wanted.

```toml
[[safety.safe_outputs]]
kind = "digital"
index = 3
name = "sander"
```

### A sander behind an OnRobot Compute Box

The OnRobot Sander is driven by its Compute Box, not by the robot. Put the
box's Ethernet port on a private network that only the gateway host reaches
and name it in the hardware profile:

```json
"sander_link": {"kind": "onrobot_http", "host": "192.168.1.1"}
```

With a link set, `sander_output` and `speed_control` are not used:

- `POST /sander/on` takes `speed_rpm`, a whole number from 1000 to 10000. It
  is only sent while the sander's status feed answers and reports no fault,
  and the answer says `confirmed: true` only when the feed shows the new
  target speed and a motor that is no longer stopped. That is the box's
  word that it took the start, and no pad that turns at that speed: on one
  cell the feed read 0 rpm and ramping in that answer, and 3996 to
  4001 rpm eleven seconds later (28 Dec 2026). Go by `live.current_rpm`
  where the work needs the speed.
- `POST /sander/off` needs no lease and no confirmation. It answers when a
  message of the feed that came after the stop command says "stopped"
  (`confirmed: true`), or after three seconds (`confirmed: false`).
  What the feed said before the command is not taken as confirmation.
  "Stopped" is the box's word that it took the stop, and the answer does
  not wait for the pad: `at_rest` in it says whether the pad stood then
  ([Switched off is not at rest](#switched-off-is-not-at-rest)).
- `GET /sander` returns `live`: speed, target, temperature, vibration and
  fault flags as the sander reports them, with their age. `target_rpm` is
  the speed last set, and a stop leaves it: a sander that stands can show a
  target of 4000. `warning` is the
  box's own number, handed on as it came. What it means is not documented.
  `warning_guess` names what it would mean if the box used its fault flags
  for warnings, which nobody has established: it is a guess, and the
  console shows it as one. A warning alone does not refuse a start.
- `live.feed` says how the gateway's connection to the box's feed stands:
  `connected`, `not connected yet`, `feed lost: ...` with the network's
  own reason (the box does not answer, refuses the connection or closed
  it), or `feed error: ...` for what is not the network's, which the
  gateway's log has too. After a lost feed and after an error that ended
  it, the gateway takes the feed up again by itself, 0.5 to 5 seconds
  apart, for as long as it runs. A message whose fault flags
  (`error_flags`) are no number is a `feed error` as well: it is not
  taken, and the values of the message before it stay, with their age.
  `live.fresh` is false from two seconds after the last message that was
  taken, and a start is refused from then on, with what `live.feed` says
  as the reason. What the log, the state and the event stream keep of a
  feed that was lost is [below](#when-the-feed-is-lost).
- Every gateway stop, including the open stop route and the lease watchdog,
  tells the box to stop the sander at the same moment it drives the safe
  outputs. The result carries `SanderStop`: "ok" when the box took the
  command. When the box did not answer, it is an error and the stop counts
  as failed, wherever the sander may be running: the last command on
  record is an "on" or an "off" that was not carried out, or the feed says
  that the motor runs. Where the gateway never started the sander, or has
  switched it off since, it reads "not reached; the gateway had not
  started the sander", and the stop does not count as failed for it.
  A stop that was an error for the sander is on record: `GET /sander` reads
  `last_command` "off (failed)" by "a gateway stop" after it, so the next
  stop that cannot reach the box is an error as well, until an "off" or a
  stop goes through.

What this is not. The box's start command is an unauthenticated web request,
so anything that can reach the box can start the sander; keep it off shared
networks. Nothing on the box stops the sander when the gateway or its host
dies. A network stop is an operational stop. Cutting the sander's power on
an emergency stop is a job for the cell's safety circuit, wired by whoever
is responsible for the cell.

The interface is the one the box's own web client uses (observed on web
client 6.6.1, Compute Box firmware 150, Sander firmware 2.0.2). It is not a
documented API. After a box firmware update, check `GET /sander` and one
start and stop in the air before relying on it.

To try these routes with no sander, or to test a client against them, use
the stand-in for the box that ships with the package:
[A sander on the network](testing.md#a-sander-on-the-network).

#### Switched off is not at rest

The feed's `motor_stopped` says that the box took the stop. It does not say
that the pad stands. On a cell with an OnRobot Sander that had run at its
set speed of 4000 rpm with the pad in the air, the answers to two "off"s
came 0.07 s after the request and read `stopped` true, `running` false and
`ramping` false while `current_rpm` read 1939 (28 Dec 2026) and 3689
(31 Dec 2026). A recording with a reading every 0.2 s read 14 and 33 rpm
0.3 s after those "off"s and 0 rpm 0.5 s after them. How long a pad turns
that is pressed on work, or that ran at another speed, was not measured.

So the gateway keeps the two apart:

| What | It says | Where |
|---|---|---|
| `state.value` "off", `live.stopped`, and `confirmed` in the answer to an "off" | The box says that the sander is switched off | `GET /sander`, `POST /sander/off` |
| `at_rest` | The pad stands, as far as the feed reads: it is fresh, says stopped and reads 0 rpm | `state.at_rest` and `live.at_rest` in `GET /sander`; `at_rest` and `live.at_rest` in the answer to an "off" |

`at_rest` is `true` only then. It is `false` while the feed says that the
sander runs or reads a speed, and `null` where it cannot be told: a feed
that does not answer, a message without a speed, and every sander on an
output of the controller, which cannot be read back. The "off" does not
wait for it. A client that needs the pad to stand asks `GET /sander` until
`state.at_rest` is `true`.

The console's sander card and the gateway's sanding page read "stopped"
only for a sander that is at rest. Until then the card reads "OFF, STILL
TURNING" and the page "off, still turning at", each with the speed, and
both ask again every second. Where the speed cannot be read, they read
"off, speed not read".

`at_rest` is what the sander's own feed reads, as old as `live.age_s`
says. It is no safety function: it keeps nobody from the pad, and a box
that reports a speed of 0 wrongly is not caught. Look at the pad before
anyone touches it.

#### When the feed is lost

The sander's live values come over one connection to the box. When the
network ends it, or the box sends nothing on it for five seconds,
`live.feed` reads `feed lost: ...` and the gateway connects again by
itself. That alone left no trace of when it happened: on one cell a feed
read "lost" on the day after, and nothing said since when. So the gateway
writes it down. The feed is lost when that happens after messages of the
sander had come. The log has one line for it, and one more when messages
come again:

```text
the sander's status feed is lost after 12.0 s and 120 messages: timed out in 5.0s (it is tried again by itself)
the sander's status feed is back: it stood still for 8.11 s
```

`GET /sander` counts the losses and keeps the last one:

```json
"live": {
  "feed": "connected",
  "feed_losses": 1,
  "feed_last_loss": {
    "number": 1,
    "at": 1798845694.419,
    "reason": "timed out in 5.0s",
    "lasted_s": 12.0,
    "messages": 120,
    "stood_still_s": 8.11
  }
}
```

(From the simulator, whose box was made silent for eight seconds. The
other values of `live` are left out here.)

- `feed_losses` counts from 0 since the gateway started, and from 0
  again when the hardware profile names another box or another device on
  it.
- `at` is when the gateway noticed the loss, in seconds since 1970. Where
  the box fell silent, that is five seconds after its last message.
- `reason` is what `live.feed` said of it, in one line. While the feed is
  lost, `live.feed` goes on to say what the latest try met, and `reason`
  stays.
- `lasted_s` is for how long messages had come before the loss, and
  `messages` how many.
- `stood_still_s` is the time from the last message before the loss to
  the first one after it: for that long no new value came. It is `null`
  until a message has come.
- `feed_last_loss` is `null` while the link has lost nothing.

The event stream has the two moments as `sander.feed_lost` and
`sander.feed_back`
([the events](events-and-observability.md#get-wsevents-edge-transitions)).

What is no loss, and is not counted:

- The tries to come back, however many there are. They write nothing.
- A feed that has not come up since the gateway made its link, as with a
  box that is switched off when the gateway starts. The log says that
  once, and once more when the feed comes:

  ```text
  the sander's status feed has not come up: timed out in 5.0s (it is tried again by itself, and GET /api/v1/sanding/sander says how it stands in live.feed)
  the sander's status feed is up: its first message came 9.0 s after the first try failed
  ```

  (From the simulator, whose box said nothing at first.) Neither line is
  an event. `live.feed` says how the feed stands in the meantime.
- A `feed error`, which has a line of its own. Where the network then has
  no feed, that is a loss, and it is said.
- A gateway that shuts down, which closes its link, and a link that is
  closed because the box's address was changed.

A feed that comes and goes does not fill the log. Six losses within an
hour are written and published, each with its end. Further ones are
counted in `feed_losses` and kept in `feed_last_loss`, and are neither
written nor published: one line says so, and the event
`sander.feed_unsteady`, once an hour at most. Whoever follows the events
reads `GET /sander` after that one, because the losses and returns that
follow it are not among them.

What this does not cover. A connection that stays and carries no message
of this sander is no loss: `live.feed` reads `connected`, and `live.fresh`
is false. Whether a real box does that, with the sander unplugged from it
for example, has not been observed. So whether the values are current is
what `live.fresh` and `live.age_s` say, and never that the log has no
line. The lines are warnings of the logger `fws.onrobot`. All of this was
run on the simulator only.

## Force

`GET /api/v1/sanding/force` gives the force along the pad axis with its age
and a verdict on the signal. Six values that stay bit-identical for seconds
are reported as `flat`, meaning nothing is measuring, and not as 0 N.
`POST /force/evaluate` scores a recorded trace against its set-point: time to
settle, overshoot, share of samples in band.

## A push that another program owns

A job page or run program beside the gateway may own the push of its sanding
jobs: it knows the limits, keeps the values and puts them into the next run.
It can offer them to the console, so that both show and change the same
values. The gateway keeps none of its own.

- `PUT /api/v1/sanding/push-setting` is for that program. It offers its parts
  (`id`, `label`, `min`, `max`, `step`, `default`, `value`, all in N) and
  renews the offer before `ttl_s` is up (10 s unless it says otherwise). The
  answer's `change` is what a person asked for, or `null`. The program takes
  or refuses it and offers again with `answer` (`id`, `taken`, `message`) and
  the values as they are then.
- `locked` says why nothing can be changed now, for example during a run.
- `POST /api/v1/sanding/push-setting/change` asks for a change, as the
  console does. It needs control of `config`. It is not in force before the
  program has taken it: read `GET /api/v1/sanding/push-setting` until
  `answer.id` is the `id` that was given. A change nobody fetched lapses
  after 15 s.

The console shows the offer as "Sanding pressure" on Operate, and no card while
there is no offer. Nothing here asks the controller anything or sends it
anything, and all of it is kept in memory: after a restart the program offers
again.

```bash
curl -X PUT localhost:8000/api/v1/sanding/push-setting -H 'content-type: application/json' -d '{
  "owner": "job page",
  "parts": [{"id": "top", "label": "Top", "min": 8, "max": 18, "step": 1, "default": 15, "value": 15}]}'
```

## Readiness

`GET /api/v1/sanding/readiness` lists what still stands between the cell and
a run: force hardware, a live force signal, a force program proven by hand
(for `robot_ft`), the sander covered by the stop, extraction, a recipe that
passes, and a counted disc. Ready means what software can see is in place. It
is not permission to run.

## A program from four taught corners (dry run)

Teach four poses with the pad lying flat on the corners of the surface, in
order round it: 1 to 2 is the stroke direction, 1 to 4 is across it. Then:

- `POST /api/v1/sanding/surface` with the four pose names returns the
  measured rectangle and what is wrong with it.
- `POST /api/v1/sanding/program` with `corners`, a `recipe` or `recipe_name`,
  `lift_mm` (20 to 300, default 50) and `speed_pct` returns Lua source for
  the lanes in the air. Upload it with `PUT /programs/{name}` and take it
  through the release checks like any other program.

This is a dry run: no force call, and the sander is not switched. The contact
program is refused until the constant-force call has been proven by hand on
the firmware in the cell, and straight moves are refused while
`features.enable_movel` is off.
