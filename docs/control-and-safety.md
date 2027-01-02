# Control lease & safety model

This page describes how FWS arbitrates who may command the robot, how it stops
gateway-initiated motion, and what those mechanisms are — and are not.

## Safety stance

!!! danger "FWS is not a safety device"
    No endpoint in FWS is an emergency stop. The only emergency stop is the
    physical button wired per ISO 13850. FWS carries no safety-rated function
    and is **not** certified to ISO 10218, ISO/TS 15066, IEC 61508 or
    ISO 13849.

The stop endpoints are software-implemented **functional** stops. They depend
on a network link, a host, a Python process and controller firmware — any of
which can fail at the moment you need them. They are a convenience, not a
protective measure. Keep the physical E-stop within reach.

The control lease described below prevents contradictory commands from two
clients. It is not a substitute for the physical E-stop, and losing it never
makes the machine safe on its own.

!!! note "Firmware under test"
    Behaviour here is described against Fairino controller firmware
    `v3.8.5.1`. The gateway-side logic (lease arbitration, the watchdog, the
    stop dispatch and its standstill check) is exercised in the test suite. The
    controller's real response to a stop command — how quickly the arm comes to
    rest — is a firmware property FWS does not measure and does not promise.

## The control lease

FWS is single-writer per domain. Reads, kinematics and the stop path are never
lockable; commands that move or reconfigure the robot are.

### Three domains

A lease is held over one or more named domains:

| Domain | Covers |
|---|---|
| `motion` | enable, jog, Cartesian jog, moves — anything that drives the arm |
| `config` | writes to configuration-class controller files (e.g. point tables) |
| `program` | writes to program-class controller files |

**Every write needs a lease** (`[safety] require_lease_for_writes`, default
`true`). A write without a valid token answers `428`, even when nobody else
holds the domain. The lease is how the gateway knows who is writing, and the
watchdog only protects writers it knows about: before this rule, a client that
wrote spray outputs without a lease and then died left the gun on, and nothing
noticed. Setting the option to `false` restores the old rule (an unheld domain
could be written with no token) for a client that has not been updated yet;
health warns while it is off. Stops are never gated by the lease.

A single lease can cover several domains and is identified by one token.
Acquiring `["motion", "config"]` returns one token that holds both; releasing
it releases both.

### TTL and heartbeat

A lease has a time-to-live. It expires at `acquired_at + ttl_s` unless renewed.

| Bound | Value |
|---|---|
| Default TTL | 30 s |
| Minimum TTL | 5 s |
| Maximum TTL | 600 s |

A TTL outside `[5, 600]` on acquire is rejected (`422`); on heartbeat it is
clamped into range. To hold a lease, renew it before it expires:

```bash
curl -sX POST 'http://127.0.0.1:8000/api/v1/control/heartbeat?ttl_s=30' \
  -H 'X-FWS-Control-Token: <token>'
```

Heartbeat extends the lease to `now + ttl_s` and returns the lease. If the
token is unknown — including because the lease already lapsed — heartbeat
returns `404`. A `404` here means the watchdog has probably already stopped
your motion; treat the next command as unsafe until you re-acquire.

!!! warning "Keep the TTL short and heartbeat faster than it"
    The TTL is your disconnect deadline. A 30 s TTL means a client that dies
    mid-move can keep the arm authorised for up to 30 s before the watchdog
    reaps the lease and stops it. Choose the shortest TTL your network latency
    tolerates and heartbeat well inside it.

### Acquire

```bash
curl -sX POST http://127.0.0.1:8000/api/v1/control \
  -H 'Content-Type: application/json' \
  -d '{"client_id": "cell-01", "domains": ["motion"], "ttl_s": 30}'
```

On success the response is `201` and includes the `token` — the one time it is
returned unredacted. Save it; send it as the `X-FWS-Control-Token` header on
every write:

```json
{
  "client_id": "cell-01",
  "domains": ["motion"],
  "acquired_at": 1755400000.0,
  "expires_at": 1755400030.0,
  "renewals": 0,
  "expires_in_s": 30.0,
  "token": "…"
}
```

Failure modes:

- **`423 Locked`** — a requested domain is already held by another client. The
  body carries the current holder's `client_id` and expiry.
- **`422`** — an unknown domain name, or an empty domain list.

A domain whose lease has run out is free. If the watchdog has not come to
that lease yet, the request runs its stop first and is answered after it:
see [A request for control and a lease that ran out](#a-request-for-control-and-a-lease-that-ran-out).

Then command under the token, release when done:

```bash
curl -sX POST http://127.0.0.1:8000/api/v1/motion/jog \
  -H 'X-FWS-Control-Token: <token>' \
  -H 'Content-Type: application/json' \
  -d '{"joint": 1, "direction": 1, "step": 5, "vel": 10}'

curl -sX DELETE http://127.0.0.1:8000/api/v1/control \
  -H 'X-FWS-Control-Token: <token>'
```

The Python client (`fws.control("motion")`) does the acquire, heartbeat and
release for you; the raw handshake above is what any other language reproduces
from the OpenAPI spec.

`GET /api/v1/control` reports the domains and current holders (tokens
redacted). `DELETE /api/v1/control/{domain}` is an administrative override that
force-releases a stuck lease for one domain.

### 423 vs 428

Both mean "you may not write this domain," but they ask for different fixes:

| Status | Meaning | What to do |
|---|---|---|
| `428 Precondition Required` | The domain is held by another client and you sent **no** control token. | Acquire the lease (or wait for the holder), then send `X-FWS-Control-Token`. |
| `423 Locked` | The domain is held by another client and the token you sent does **not** match. | You do not hold this domain. Do not retry with the same token; the current holder must release, or an administrator must break the lock. |

`428` is the "you forgot to hold the lease" answer, and with
`require_lease_for_writes` on it is also the answer for an unheld domain;
`423` is the "someone else holds it" answer. An `acquire` that collides with
an existing holder also returns `423`.

### Explicit release does not fire the watchdog

`DELETE /api/v1/control` (release) removes the lease **without** issuing a
stop. A client that says goodbye has not disconnected; stopping the arm on a
clean handoff would be a surprise, and it would punish the normal path.

`DELETE /api/v1/control/{domain}` (break) is different: it takes the lease
away from a holder that did not say goodbye, so the arm it was driving would
keep moving with nobody supervising it. Breaking a lease that held `motion`
or `program` therefore runs the stop routine, exactly as a lapse does.

## The disconnect watchdog

Client disconnect is modelled as lease expiry. There is no separate "are you
still there" ping: the holder simply stops heartbeating, the lease lapses, and
**lapsing is what issues the stop.**

A reaper thread runs about once a second. For every lease past its
`expires_at`, it removes the lease and, if that lease held `motion` or
`program`, runs the stop routine (below) and records a `watchdog.stop` entry
in the audit trail naming the client that lapsed. The safe outputs go off
first, so a dashboard that dies mid-spray no longer leaves the gun on.

!!! note "Which lapses stop what"
    `motion`: safe outputs, the program if it is running, jogs and moves.
    `program` only: safe outputs and the program, no motion cascade.
    `config` only: nothing is stopped.

The stop fires outside the lock's internal mutex, so a stop that blocks on the
RPC channel does not hold up the other clients: their heartbeats, their
releases and their requests for control go on. The one request that waits for
a stop is the one that found the lapsed lease itself (below). If one lapse
callback fails, the watchdog still runs for every other lapsed lease.

### A request for control and a lease that ran out

The reaper looks about once a second, so for up to a second a lease can be
past its time and still be in the table. A `POST /api/v1/control` for one of
its domains in that moment does what the reaper would have done: it takes the
lease out, runs the stop routine for it if it held `motion` or `program`,
records the `watchdog.stop`, and only then gives the new lease. So:

- the stop is issued once, by whoever comes first, the reaper or the request;
- it is in the audit trail before the new holder's `control.acquire`, and
  what the new holder sends goes out after the stop and not into it;
- the request takes as long as the stop routine takes, and the time of the
  new lease starts after it;
- a client that comes back under the same `client_id` after its lease ran out
  is treated the same way: that lease lapsed, so what it drove is stopped.
  Coming back while the lease is still live replaces it without a stop, as
  before.

A request for other domains does not wait: a lease that ran out on `motion`
is left to the reaper by a request for `config`.

Up to 0.1.1 the new lease was written over the one that had run out, and the
reaper then found nothing to stop for. The program of the client that had
gone away ran on under the next client's name, the safe outputs stayed as
they were, and the audit trail had no stop in it. On the simulator, a client
that asked for control ten times a second had it within 0.1 s of the other
lease's end in each of 19 tries, and the program still ran three seconds
later. It was not seen on a robot.

Two things are as they were:

- A heartbeat that arrives after the lease's time, and before the reaper or
  a request for control has looked at it, still renews the lease: its holder
  is there. A release in that moment is a release, with no stop.
- Once the reaper has taken a lease out, its domains are free while its stop
  is still on its way. A request in that moment is given control at once, and
  the stop for the client that went away can then reach what the new holder
  has just started. The `watchdog.stop` entry names the client it was issued
  for.

### When the watchdog's stop does not go through

The stop routine runs its steps once, and a step can fail: the controller
refuses a call, answers it with an HTTP error or not in time, a tool on its
own network is not reached. A client that asks for a stop reads the answer
and can ask again. After the watchdog's stop nobody does, because the client
it was for is gone.

So the gateway runs that stop again. A run has gone through when every step
was taken (`ok`) and no status frame from after it shows a safe output away
from its safe value (`outputs_confirmed` is not `false`). After a run that
has not, the routine is run again: after 1, 2, 4, 8 and 15 seconds, each
counted from the end of the run before (`[safety] watchdog_stop_again_s`),
so six runs in about half a minute. The runs end with the first of these:

| `why` | What happened |
|---|---|
| `went_through` | a run did all of its work |
| `held_again` | a client answers for the cell again: it holds `motion` or `program`, or was given one of them since the stop, also when it has given it back. `holder` names it |
| `gave_up` | the waits are used up |
| `shutdown` | the gateway went away, after one last run |
| `not_tried` | nothing is run again on this gateway (below) |

**A further run sends again what the run before it left**, and not what
went through:

| What the run before did not get through | What the next run sends |
|---|---|
| the program's stop (`ProgramStop` in `failed`) and no stop of motion | the safe outputs, the stop for each tool on its own network, and the program's stop |
| a stop of motion: `ImmStopJOG`, `StopMotion`, `runners`, or a step that another part of the gateway adds to a stop of motion | the whole routine for what the lease held |
| a safe output or a tool, and nothing else | the safe outputs and the stop for each tool on its own network. No program's stop and no stop of motion |
| not known, because the run ended in an error of the gateway itself | the whole routine for what the lease held |

The gateway does not see what a person starts at the pendant, and half a
minute is long enough to start something there. A stop that is run again
because a tool on its own network did not answer does not end that person's
program: the program's stop and the stops of motion went through, and they
are not sent again. A step whose call failed may have been carried out all
the same, so it is sent again, and it leaves the cell as it would after
arriving once. Two things a further run does whatever was left:

- A stop of motion is never sent without the program's stop before it, as
  in the watchdog's own run: cut into a program's move, a stop of motion
  leaves that program half-stopped. Where a stop of motion is what is left,
  a program that runs by then is stopped first, also one that was started
  at the pendant in the meantime.
- The safe outputs are written and the tools are told to stop in every run,
  as in every stop. An output that was switched on at the pendant in that
  half minute is switched off again.

The audit trail has all of it. The `watchdog.stop` entry of a run that did
not go through carries `again_in_s`: the seconds until the next run, or
`null` when there will be none. Each further run writes `watchdog.stop.again`,
with the fields of `watchdog.stop` and `attempt` (2 for the first of them),
`after_s` (seconds since the watchdog's own run began) and `again_in_s`. Its
`results` have the steps that this run took, so they show what it sent. One
`watchdog.stop.ended` entry says how it ended: `why`, `attempts`, and what
the last run left undone. A run that ended in an error of the gateway
itself is in the trail as one that did not go through: `ok: false`, the
error in `failed`, and empty `results`. The watchdog counts that error as
it did before (`lapse_callback_errors`, below).

**No run goes into the work of a client that came after.** Before each run
the gateway looks at the leases, and a client that took control in the
meantime ends the runs: it is there, and what it finds running is its to
stop. That holds for a client that has given control back as well. A release
stops nothing, so a program that such a client started is left running on
purpose, and a stop a few seconds later would end it. A lease on `config`
alone ends nothing. A run that has begun is not called back: a command that
a client sends while it is under way is refused with `409`
(`overtaken_by_stop`), as during [every stop](#what-a-stop-overtakes).

`GET /api/v1/system/health` reports `watchdog_stops`: the waits (`after_s`),
the stops that are being run again now (`owed`), and, since the gateway
started, the further runs (`tries`), the stops that went through in one of
them (`went_through_later`), the ones that ended with a client in control
(`handed_over`) and the ones the gateway gave up on (`not_through`, with
`last_not_through`). Health warns while a stop is owed. After the gateway
has given up it warns until a client holds `motion` or `program` again:
until then, what the client that went away left running may still run, with
nobody in control.

!!! warning "Six runs are not a safety function"
    A controller that does not take a stop six times in half a minute is
    stopped with the pendant or the E-stop. The further runs make it likely
    that a stop which failed for a moment arrives. They do not make it
    certain.

Where it does not apply, or differs:

- `watchdog_stop_again_s = []` runs the stop once, as it was up to 0.1.1. A
  wait is 0.2 to 60 s, and there are ten at most.
- Where a write needs no lease (`require_lease_for_writes = false`, or full
  access) nothing is run again, whatever that setting says. A client can
  start a program there while it holds nothing, so the gateway cannot tell
  that somebody answers for the cell again, and a further run could go into
  that client's work.
- A lease broken by an administrator (`DELETE /api/v1/control/{domain}`) is
  treated as one that ran out, and its stop is run again in the same way. A
  lease that was broken on one of its domains still holds the other: its
  client answers for the cell, and nothing is run again.
- On a clean shutdown each stop that is owed is run once more, at once, and
  not after that: the further runs go with the gateway. A run that is under
  way then is that last run, and the shutdown waits up to 30 s for it.

Up to 0.1.1 the routine ran once. On the simulator, with a controller that
refused the program's stop twice, the program of a client that had gone away
still ran 40 s later; the audit trail had one `watchdog.stop` with
`ok: false`, and health said nothing. With the further runs the same program
was stopped by the third run, 3.6 s after the lease ran out, and the same
with a controller that answered the stop twice with `HTTP 408 Request
Timeout`. With a controller that refused one write to a safe output and took
the rest, the next run wrote that output and sent nothing else, and a
program that the simulated controller was told to run in between, as one
started at the pendant would, ran on. No stop of a robot was seen to fail
this way. An FR20 on 3.9.8 answered other calls so
([Field notes](field-notes.md#loading-and-running-programs)).

### Watchdog health

`GET /api/v1/system/health` (open, no key required) reports `control_watchdog`:
whether the reaper is running, how long since its last pass, and cumulative
reap and lapse-callback error counts. Health raises a warning when it is
unhealthy. What became of the stops it ran is in `watchdog_stops`
([above](#when-the-watchdogs-stop-does-not-go-through)).

!!! warning "A dead reaper is not the same as a quiet one"
    If the reaper thread is not running, leases still **expire** for the
    purposes of who-holds-what — but no stop is issued when a holder
    disconnects, which is the entire point of a lease. The error counts are
    cumulative and never reset: a stop that did not happen is not something to
    age out of the health signal. Watch this field.

!!! danger "`--full-access` removes the lease and the watchdog"
    Developer full access (`features.full_access`) turns off the control lease
    entirely. With it on there is no lease, and therefore **no watchdog**: if
    your client dies mid-move, nothing notices and nothing stops. Use it only
    on a cell you control physically, standing where you can reach the E-stop.
    See `SAFETY.md`.

## The stop path

```bash
curl -sX POST http://127.0.0.1:8000/api/v1/motion/stop
```

`POST /api/v1/motion/stop` and `POST /api/v1/safety/stop` are **never
authenticated** and **never gated by the control lease.** No API key, no
control token. A client whose key is wrong,
expired or fumbled must still be able to stop the arm; a stop that can fail
teaches people to retry instead of reaching for the physical button. It
normally returns `200`.

### One stop routine

Both stop routes, the watchdog and a lease break run the same routine
(`fws/stopping.py`), in this order, each step attempted even if an earlier
one failed:

1. The outputs in `[safety] safe_outputs` driven to their safe value (spray
   gun, paint valve, atomising air on a paint cell).
2. `ProgramStop`, unless the interpreter reads as idle (sent when its state
   cannot be read), so a running Lua program such as `RAW_cell.lua` cannot
   issue another move or switch the gun back on.
3. `ImmStopJOG` (jogs), then `StopMotion` (program-space moves; `ImmStopJOG`
   does **not** stop these).
4. Aborts of FWS's own path runners.
5. The safe outputs again: between step 1 and step 2 the program could have
   set them back.

A step that fails is one entry in `results` and `failed`, and the next step
runs, whatever it failed with: a controller that refuses, a call that gets
no answer or an answer that cannot be read, or an error in the gateway
itself that nobody foresaw. A safe output whose configured value is not a
finite number is not sent, and its entry says so.

With `safe_outputs` empty the response carries a `warning` and health warns:
the stop then halts the program and motion and leaves every tool output as it
is. A safe output is commanded, never confirmed: this firmware cannot read
control-box outputs back.

### Its place in the queue

Every call to the controller goes through one XML-RPC connection, one at a
time. Stop calls go to the **front** of that queue and **skip the circuit
breaker**: a stop does not wait behind the 2 Hz fault poller and queued
uploads, and it is still sent when earlier calls failed. Ordinary calls give
up with `503` after waiting about 10 s for the connection, and the fault
poller skips a tick instead of queueing.

What a stop does about the one call that is already on the wire depends on
what that call is:

- A **read** is ended. Its socket is shut down, it fails with `503`
  (`given up after 1.94 s on the wire: a stop was waiting for the link`), and
  the stop is the next call sent, on a connection of its own. A read that
  gets the link while a stop waits for it is not sent at all.
- A **command** is waited for, up to `robot.rpc_timeout_s`. Cutting it would
  leave nobody knowing whether the controller carried it out.
- Another call of the stop path is waited for.

Before 0.1.0a25 a stop waited for a read as well. On an FR20 on robot
software 3.9.8 (25 Dec 2026) a stop asked for while a slow read had the link
waited about 4.4 s for it, and its `ProgramStop` went out 5.1 s after the
request.

**What this does on a real controller is not measured.** The gateway no
longer waits for a read's answer before it sends a stop. Whether the
controller serves that stop at once, while it still owes the answer to the
read, has not been tested; the simulator does. That is why the gateway also
keeps the reads that were seen to be slow off the link while a program runs
([below](#what-is-not-asked-while-a-program-runs)).

Every stop says what it waited for. Both stop routes and
`POST /execution/stop` answer with `link`, and so does the audit entry of
every stop (`motion.stop`, `safety.stop`, `execution.stop`, `watchdog.stop`,
`shutdown.stop`; in `zones.stop` it is inside `results`):

```json
"link": {"waited_s": 0.004, "behind": "GetRobotErrorCode", "ended": true,
         "took_s": 0.031}
```

`waited_s` is how long the routine's calls waited for the link, added up.
`behind` is the call that was in the way of the longest of those waits, and
`ended` whether it was a read that was ended for the stop; both are null when
nothing was in the way. `took_s` is the whole routine.

`POST /api/v1/execution/stop`, which the console's program card sends, is on
the stop path as well: its `ProgramStop` and `StopMotion` go to the front of
the queue, past the circuit breaker, and end a read that has the link. Before
0.1.0a25 they were ordinary calls. They waited in the queue behind whatever
was there, and while the breaker held the controller for unreachable they
were refused without being sent. This route drives no safe output and ends
no jog, and it needs an API key when keys are configured; `POST /motion/stop`
does all of the stop routine and needs none.

### What a stop overtakes

Going to the front of the queue was not all a stop needed. Whatever waited
for the link behind it was sent as soon as the stop was through.

On the simulator, with a read on the wire that was answered 3 s late, a
request to start a program arrived, and then a stop. `POST /execution/run`
asks the controller for its fault state and the loaded program before it
sends `ProgramRun`, and those questions waited for the link. The stop ended
the read and ran. Then the questions were answered, `ProgramRun` was sent,
and the simulator's program ran: after the stop, started by a request from
before it. Six requests that set an output were sent after the stop in the
same way. This was found on the simulator. It has not been seen on a cell.

Since 0.1.0a25 two things hold.

**While a stop routine runs, the link is kept for it.** From the routine's
first call to its last, only the calls of a stop are sent: its own, and
those of another stop that runs at the same time. A read that arrives waits
until the routine has ended and is then asked. What the gateway sends by
itself waits in the same way, such as the counter of a
[program's heartbeat](heartbeat.md), or skips its turn where it never queues
for the link (the position and torque checks). Before, the link was free
between two calls of a stop, and a call that waited could take it there. In
the measurement above none did, because the routine's thread was the
quicker one each time; a routine that takes its time between two calls
loses that race.

**A command that a request asked for before the stop had ended is not
sent.** The gateway notes when each request arrives. When one of its
commands gets as far as the link and a stop routine is running, or one has
ended since the request arrived, nothing goes to the controller and the
request is answered `409`:

```json
{"detail": {"code": "overtaken_by_stop", "call": "SetDO",
            "message": "SetDO: not sent: a stop has run since this was asked for, and what was asked for before a stop is not carried out after it. Ask again if it is still wanted."}}
```

`code` is the same on every route, so a program can tell this from a
route's other reasons for `409`. `call` is the controller command that was
not sent. `message` is the route's own sentence where it has one, and a
route that reports more, such as what became of a file after an upload that
was not finished, still does. A command of a request that arrives while a
stop runs is refused at once, and the message says "a stop is running".

Send the request again if it is still wanted: one that arrives after the
stop has ended is carried out as before. The gateway never sends it again
by itself, and neither does `fws.client`, which raises `OvertakenByStop`.

A **question** is never refused. Asking changes nothing, and its answer is
one from after the stop.

**Never refused** this way: `POST /motion/stop`, `POST /safety/stop`,
`POST /execution/stop`, `POST /sanding/sander/off`,
`POST /control/heartbeat` and `DELETE /control`. They send calls of the
stop path, or nothing.

In the same test as above the start request is answered `409` after the
stop and the simulator's program does not run, and the six requests for an
output are answered `409` with no `SetDO` sent.

**What does not go over the link is held the same way.** Three kinds of
command leave the gateway by another way, so the link to the controller
holds them against nothing:

- the start of a sander that is switched over the network
  (`POST /sanding/sander/on`, which also changes the speed of one that
  runs);
- a write to an output on a Modbus device (`PUT /signals/{name}`, an end
  effector's action, a gripper that is switched by such outputs);
- what changes something through the controller's own shell or its file
  service, where `[services]` in the configuration turns those on
  (`POST /controller/shell`, `/controller/restart` and `/controller/reboot`,
  `PUT` and `DELETE /controller/files`).

On the simulator a "sander on" asked the controller first whether the
extraction runs, that question waited for the link through a stop, and the
sander was started after the stop had switched it off. A write that waited
for its Modbus device through a stop was sent after it, and so was a shell
command when the stop came during the login. All three were found in review
of this change. None has been seen on a cell.

They are now refused like a command to the controller, with the same
`code`; `call` is `SanderStart`, `ModbusWrite`, `ShellCommand`,
`ControllerRestart`, `ControllerReboot`, `FtpWrite` or `FtpDelete`.

- A **Modbus write** looks for a stop with the device in hand. What a stop
  writes to that device waits for the same hand, so it comes after the
  write or instead of it.
- The **sander's box** has no such hand. The gateway looks before the start
  goes out, and once more when the box has answered. If a stop began or ran
  in between, the gateway cannot tell which of the two the box took first.
  It tells the box to stop once more and answers `409` with
  `stopped_again`: `"ok"`, or `"error: ..."` when the box did not take that
  stop. Then the sander may be running, and `message` says so. A start that
  went out this way is in the audit log as `sanding.sander.on` with
  `overtaken_by_stop`.
- A command for the **controller's shell or file service** is looked at
  after the login, right before it is sent. One that is under way when a
  stop begins runs to its end. A shell command is written to the audit log
  before it runs; one that was not sent gets a second entry with
  `sent: false`. Listing processes and reading files are questions, and
  are not refused.

What this does not cover:

- **A command that is on the wire** when the stop arrives. The stop waits
  for it, as described [above](#its-place-in-the-queue).
- **Fetching a file counts as a command.** The gateway takes every call for
  a command that it does not know to be a read, and the controller opens a
  transfer for `FileDownload`. So `GET /programs/{name}`,
  `POST /programs/{name}/validate` and the path check before a start are
  answered `409` as well when a stop comes while they are under way.
- **What the gateway does by itself is not cancelled.** It waits, and is
  sent when the routine has ended. That includes a job that a request
  started and that runs on after the request was answered: the install of
  robot software.
- **A connection of its own.** For a download that the controller takes long
  to prepare (a backup, a snapshot, the controller's log) the gateway opens
  a second connection, so that the link is not held meanwhile. Those calls
  are neither kept out nor refused. None of them moves the arm or starts a
  program.
- **One call of the stop path by itself**, such as the arm taken out of
  hand-guide, is not a stop routine. It keeps nothing out and cancels
  nothing. Switching the sander off is the same in that, and has one rule
  of its own, [below](#the-sanders-off-has-the-last-word).
- **A route that keeps a driver error inside its own answer** says the
  reason in that answer's words, without the code. The check before a
  hand-guided replay is one.
- **Other clients of the controller**: the teach pendant, a second gateway,
  a program that talks to the controller directly.
- **A program that uses `RobotDriver` by itself** has no requests. It says
  what counts as one piece of work with `fws.driver.asked_now()`. Without
  that, its commands wait for a stop and are then sent.

### The sander's "off" has the last word

`POST /sanding/sander/off` is no stop routine. It keeps nothing from the
link and cancels no other command. For the sander it has the last word all
the same. A program that watches a run sends it by itself when the run has
ended, and a person presses "on" and then "off". In both the "off" is the
later of the two, and it has to stay the later one.

On the simulator it did not. A "sander on" that was still waiting, for the
link or for the answer to its question about the extraction, started the
sander after the "off" and was answered `200`. Found in review; not seen on
a cell.

Since 0.1.0a25:

- An "on" that arrives while the sander is being switched off is refused
  at once.
- An "on" that was asked for before an "off" had been sent is not carried
  out after it.
- Where the "on" had already gone out, the gateway switches the sander off
  once more. That is the case when the two crossed on their way to the
  sander's box, which takes its commands in the order they reach it, and
  when the "off" came while the controller was answering an "on" for an
  output.
- An "on" that arrives after the "off" has been sent is carried out, also
  while the "off" still waits for the sander's feed to confirm. Of two
  presses the later one wins.

The answer to such an "on" is `409`:

```json
{"detail": {"code": "overtaken_by_off", "call": "SanderStart",
            "message": "SanderStart: not sent: the sander has been switched off since this was asked for (POST /api/v1/sanding/sander/off), and an \"on\" that was asked for before an \"off\" is not carried out after it. Ask again if it is still wanted."}}
```

`stopped_again` is there when the "on" had gone out: `"ok"`, or
`"error: ..."` when the second "off" was not taken. Then the sander may be
running, and `message` says so. Such an "on" is in the audit log as
`sanding.sander.on` with `overtaken_by_off`. `fws.client` raises
`OvertakenByOff`. Where a stop and an "off" both came, the answer names the
stop.

For a sander on an output of the controller the gateway looks for an "off"
with the link in hand, so nothing of an "on" that was overtaken is sent,
the outputs that select its speed included.

With a network link and an output both configured, the "off" switches both
before it waits for the sander's feed. Before, the output waited for that
feed, for up to three seconds.

That wait ended only when its three seconds were up. The "off" waited for
the feed to say "stopped" with a target speed of 0, and the feed's
`target_rpm` is the speed last set. With an OnRobot Sander
(firmware 2.0.2) set to 4000 rpm it read 4000 while the sander ran, at the
stop and minutes after it, in five recordings of the feed (18 and 19 Dec
2026). On a cell with gateway 0.1.0a24, three "off"s, each at the end of
a run, were answered about 3 s after they were sent (25 Dec 2026; the
sending times are logged to the second). The one answer that was kept has
`stopped: true` and `target_rpm: 4000`, and in the recording of that stop
the sander's speed read 0 within about a second. The sander was told to
stop at once each time. Only the answer was late: a program that sends an
"off" and waits for its answer lost three seconds on each.

Now the "off" answers when a message of the feed that came after its
commands says "stopped": 0.2 s on the simulator, with a box that keeps its
set speed as that one did, and 0.07 to 0.12 s in five "off"s on a cell
with an OnRobot Sander (28 Dec 2026 with gateway 0.1.0a28, 31 Dec 2026
with gateway 0.1.0a29). What the feed said before the commands is not
taken as confirmation, so `confirmed: true` means that the box said
"stopped" after it had been told to stop. That is its word that it took
the stop, and no pad that stands: two of those five answers read 1939 and
3689 rpm. `at_rest` in the answer says whether the pad stood
([Switched off is not at rest](sanding.md#switched-off-is-not-at-rest)).

What this does not cover: an output that runs a sander can also be set as
a plain output (`PUT /io/digital/outputs/{n}`), and by a program on the
controller. Neither is the sander's "on", and the sander's "off" holds
neither back.

### A thread to run on

A request also needs a thread of the web server. Most routes share forty
worker threads, and a request that asks the controller something keeps its
thread while it waits for the link, for up to about 10 s. When the controller
answers late, forty such requests can be waiting at once, and a request that
arrives then has no thread until one of them is done.

On the simulator, with 45 requests waiting for a read that was answered 4 s
late, a stop was answered after 9.9 s, `POST /sanding/sander/off` after 9.5 s
and `POST /control/heartbeat` after 9.6 s. A lease shorter than that would
have lapsed meanwhile, and a lapse stops the arm. This was found on the
simulator. It has not been seen on a cell.

Since 0.1.0a25 these requests do not share the forty:

| Request | Runs on | In the same test |
|---|---|---|
| `POST /motion/stop`, `POST /safety/stop`, `POST /execution/stop` | Eight threads that only a stop uses. | 0.01 s; 0.4 s for `/motion/stop`, which then reads the status stream for standstill |
| `POST /sanding/sander/off` | Sixteen threads of its own. It can wait three seconds for the sander's control box, and a stop must not wait for that. | 0.02 s |
| `POST /control/heartbeat` | The event loop itself. It asks the controller nothing. | under 0.01 s |

A stop that has reached the gateway is carried out even when its client
hangs up before the answer, also while it waits for one of the eight threads.
More than eight stops at once wait for one another, as they would at the
link.

Every other request still shares the forty, `DELETE /control` among them, and
can still wait about 10 s for a thread when the controller answers late. The
number of requests that may wait for the link is not limited.

The stop does **not** stop motion started from the teach pendant or another
client on the robot network.

That limit is a property of the system, not a bug. When a runner fails to
abort, the response says so explicitly (`"N aborted, M FAILED to abort — use
the physical stop"`).

### What is not asked while a program runs

On an FR20 on robot software 3.9.8 (25 Dec 2026), while a program ran, the
controller answered `GetTargetPayload` and `GetTargetPayloadCog` after 2 to
5 s, or not within the 5 s the gateway waits: 74 times in half an hour, each
with the one link held for that long. With no program running it answered the
same calls in under half a second. `GetForceSensorPayload` was asked every
five seconds in the same runs and was never late.

The gateway does not send those two calls while a program runs or is paused.
What used to send them answers like this then:

| Asked by | While a program runs or is paused |
|---|---|
| `GET /system/health` | The two payloads are not compared. The check is in `checks_not_run`, with what the last comparison saw, and a mismatch seen then stays a warning. |
| `GET /robot/payload` | The controller's last answer, with `not_read` (why), `read_at` and `age_s`. `503` when there is no earlier answer. |
| `GET /force/payload` | `robot_payload_kg` is the last answer, with `robot_payload_not_read`, `robot_payload_read_at` and `robot_payload_age_s`. `mismatch` is null and `mismatch_not_checked` says why: a number read now is not compared with one from before. |
| `GET /handguide` | `payload` is the last answer, with `not_read`, `read_at` and `age_s`. |
| `GET /setup/status` | `active.payload_kg` and `active.payload_cog_mm` are the last answer, with `active.payload_not_read`, `active.payload_read_at` and `active.payload_age_s`. |
| The capability sweep | `payload.mass` and `payload.cog` are `unknown` ("FWS did not send this probe") until they are probed after the run. |

The console prints such a number with "read 12 s ago; not asked while a
program runs or is paused" beside it.

An answer is kept until a payload is set through the gateway. After that
there is none until the controller is asked again. A payload changed on the
pendant, or by the program itself, during the run is not seen: that is what
`age_s` is there for.

Whether a program runs is read from the status stream. When the stream
cannot say (no fresh frame, as on a gateway that starts during a run, or a
value that is none of stopped, running and paused), the gateway asks the
controller with `GetProgramState` before either call, and sends the call
only when the answer is "stopped".

Not measured: a paused program (held back like a running one), other robot
software, other arms, and `GetTargetPayloadWithID`, which nothing asks in a
loop.

**To ask all the same**, for a measurement: `[robot]
ask_payload_during_program = true` sends the two calls while a program runs
or is paused, as every release before 0.1.0a25 did. It is there to time a
stop on an arm while the controller owes the answer to such a read. The
gateway ends the read for the stop ([above](#its-place-in-the-queue)); how
soon a controller then serves the stop has not been measured, and with the
two calls held back no read is left that is known to be slow. The answer to
each stop says in `link` what it waited for, whether that was ended, and for
how long. While the setting is on, `GET /system/health` carries a warning
that names it, and `fws --check` and the lines at a start say `ON` beside
`ask_payload_during_program`. Take it out again after the measurement.

### Standstill confirmation

The response reports whether the arm was seen to come to rest, read from the
8083 telemetry stream:

```json
{
  "stop_requested": true,
  "ok": true,
  "failed": [],
  "results": {"safe_outputs": [{"output": "spray gun", "commanded": 0, "result": "ok"}],
              "ProgramStop": "ok", "ImmStopJOG": "ok", "StopMotion": "ok",
              "runners": "1 aborted",
              "safe_outputs_after_program_stop": [{"output": "spray gun", "commanded": 0, "result": "ok"}]},
  "confirmed": true,
  "confirmation_source": "telemetry-8083"
}
```

`confirmed` is:

- `true` — joint positions held within tolerance across consecutive **new**
  telemetry frames inside the confirmation window,
- `false` — new frames kept showing motion until the window closed,
- `null` — unknown: the stream is down, the newest frame is older than 0.3 s,
  no new frame arrived, or reading the stream failed. Frozen values are
  never read as standstill.

!!! warning "Confirmation is a check, not an interlock"
    The stop is dispatched first; confirmation only observes the telemetry
    afterward. `confirmed: false` or `null` means FWS could not verify a
    standstill — it does not mean the stop was retried or escalated. If you
    cannot confirm the arm has stopped, use the physical E-stop.

### Output readback

After the stop commands, the gateway reads each safe output back from status
frames that arrived after the stop was issued. The stop answer carries
`outputs_confirmed` and one row per output:

| Value | Meaning |
|---|---|
| `true` | a fresh frame shows the safe value, and the field is trusted on this firmware |
| `false` | a fresh frame shows the output is **not** at its safe value |
| `null` | cannot tell: no fresh frame, or the field is not yet trusted on this firmware |

`null` is never rounded up. The lease watchdog writes the same result into its
`watchdog.stop` audit event.

## A command is sent once

Every call to the controller dials a new connection. If that connection
drops before the answer is back, nobody can tell from the gateway whether
the controller took the request and carried it out. Python's XML-RPC client
sends the request a second time when that happens. The gateway lets it do so
for a read and for a stop, and for nothing else: a jog step or a program
start sent twice is a second command.

- **A command is sent once.** When its connection drops, or no answer comes
  within `robot.rpc_timeout_s`, the route answers `503` and the message ends
  with "It is not known whether the controller carried it out." Read the
  state back before you send it again.
- **When no connection could be opened** nothing went out, and the message
  ends with "It was not sent."
- **A load says what is loaded.** When the answer to a program load does not
  come, or cannot be read, the load is not sent again either. The gateway
  asks the controller once what it has loaded, and its `503` says that in
  place of "It is not known...": another program, with "a start now would
  run" and its name, because a start runs whatever is loaded; the program
  that was asked for, which may have been loaded before and so does not
  show that this load was carried out; or that this could not be read
  either. An FR20 on 3.9.8 answered a load with `HTTP 408 Request Timeout`
  and had not carried it out
  ([Field notes](field-notes.md#loading-and-running-programs)).
- **A start says whether the program runs.** When the answer to a program
  start does not come, or cannot be read, the start is not sent again
  either. The gateway looks for the program as it does after a start that
  was answered, for as long. Seen running, the start is answered as a start,
  with `start_answered: false` and a `note`. Not seen running, its `503`
  says what the controller reports the program as in place of "It is not
  known...", and that it is not known whether the controller starts it
  later. Where the state could not be read either, it says so, and to treat
  the arm as moving until `GET /api/v1/execution` says what the program is
  doing. A start that nobody looks for afterwards, because the program is
  too short to be seen running, keeps "It is not known...". An FR20 on
  3.9.8 answered a start with `HTTP 408 Request Timeout` (28 Dec 2026) and
  did not run the program
  ([Field notes](field-notes.md#loading-and-running-programs)).
- **A read is asked a second time, once.** Asking changes nothing on the
  controller.
- **A stop is sent a second time, once:** `ProgramStop`, `ImmStopJOG`,
  `StopMotion`, the safe outputs, and the stop steps for hand-guiding and
  path recording. Each leaves the cell as it would after arriving once.
- **The watchdog's stop is run again.** It is the one thing the gateway
  sends again by itself after an answer that said no: the stop that the
  lease watchdog runs for a client that went away, when that stop did not
  go through (`[safety] watchdog_stop_again_s`,
  [the disconnect watchdog](#when-the-watchdogs-stop-does-not-go-through)).
  It is a stop, and nobody is left to ask for it again. Nothing that starts
  or moves something is ever sent again.

What a read is goes by the command registry for the calls it lists:
`IsInDragTeach` is a read there, and `GetTPDStartPose` is classed as a
command and sent once. A controller call the registry does not list is a
read when it is named `Get...`, as `GetProgramState` is, and a command
otherwise. The start of a software upgrade goes to the front of the queue as
a stop does; it is a command and is sent once.

No Fairino controller was seen dropping a connection between taking a
command and answering it. The tests make it happen with a relay in front of
the simulator that passes a request on and loses the answer. With the
library's second send the simulator carried out `SetSpeed`, `RobotEnable`,
`StartJOG` and `ProgramRun` twice each.

## Trusted status

`GET /api/v1/robot/status` reports mode, E-stop state, faults, motion, I/O and
the safe outputs from the 8083 status frame. A value is shown only when the
frame is fresh (`[safety] telemetry_max_age_s`, default 0.5 s) and its position
in the frame is trusted on this firmware. Otherwise it is `null` with `why`.

The frame layout is firmware-specific. `fws/frames.py` holds one ordered field
list from the vendor's 8083 manual and one entry per frame length. Each field
has a trust level:

| Level | Meaning | Used by guards |
|---|---|---|
| `checked` | compared with the controller's RPC answers on that firmware, on site | yes |
| `confirmed` | confirmed at run time (below) | yes |
| `documented` | position from the manual only | no, shown with a label |
| `contradicted` | did not agree with the controller | no, not shown |

How a field becomes `confirmed`:

- **Mode and outputs**: the frame followed the gateway's own `Mode` or `SetDO`
  commands to two different values. Ordinary use does this.
- **Joints, TCP, fault codes**: repeated matches with the RPC answers
  (`[safety] cross_check_s`, only while the arm is still; a zero fault code
  matching zero does not count). A turn of the position cross-check that
  the controller does not answer within the short background timeout
  (0.4 s) is skipped: it is neither a match nor a mismatch, and the next
  turn asks again.
- **Joint torque** is the one reading that a match with the RPC answer
  does not confirm. `GetJointTorques(1)` answers the number the status data
  carries, so a match shows where the number comes from and not what it
  measures. On an FR20 with robot software 3.9.8 the two agreed, and one
  unit of them was about 140 N·m at the joint
  ([Joint torque](joint-torque.md)). Only a person confirms this reading,
  with `POST /api/v1/telemetry/trust/joint_torque/attest`, after comparing
  it with a torque that is known.

  The gateway still compares the two, every `cross_check_s` while no
  program runs and the arm is still, under the same rules as the position
  cross-check. Two sets of six numbers are the same when no joint differs
  by more than 10 % of the largest number compared, and far apart when one
  differs by more than 50 %. Three matches are kept as evidence that the
  stream holds the controller's own answer, and the controller is then not
  asked again. Three comparisons in a row that are far apart take the
  reading off the screen. In between nothing is settled, and nothing is
  settled when the largest number is below 1.0: six numbers near zero agree
  with six numbers near zero on any scale, in any sign and order. The
  stream is read before and after the controller answers, and if its own
  two readings are not the same the turn is skipped, so noise cannot
  contradict a reading that is right. After a turn that settled nothing the
  controller is asked again only once the arm stands somewhere else.

  The vendor's Python SDK for robot software 3.7.6 to 4.0.2 does not send
  `GetJointTorques`; in the newest, the function of that name reads the
  status data. The controller answered the call on robot software 3.8.1.1,
  3.8.5.1 and 3.9.8, on site. A controller that answers with a fault is not
  asked again while the gateway runs. `GET /api/v1/sensors/joint_torques`
  says which of these applies in `trust_note`, and what the last turn said
  in `last_comparison`.
- **E-stop state**: only a person can exercise it. After the supervised test,
  record it with `POST /api/v1/telemetry/trust/estop/attest`.

Three disagreements in a row make a field `contradicted`, even one checked on
site, so a firmware update that moves a field is noticed. Evidence is in
`telemetry_trust.json` in `server.data_dir`, and for the CNDE source in
`cnde_trust.json`, where what the comparisons have shown is kept for one
robot software and dropped when the controller reports another;
`GET /api/v1/telemetry/layout` shows it. In both files joint torque's
matches are kept as `agreed`. 0.1.0a19 and 0.1.0a20 kept them as `matches`
and took three for a confirmation, so under that name a later gateway's
count would confirm the reading for one of those builds if it were started
on the same data directory again. For a frame length with no layout, nothing is parsed, jogs are
refused, and `GET /api/v1/telemetry/raw` serves the frames for analysis with
`tools/frame_diff.py`.

Not available from this frame on any firmware seen so far: the enable state and
the two safety stop inputs (SI0, SI1). The status document says so.

### A reading that is not a number

A status frame can carry NaN or an infinity where a number belongs. An FR20's
did, in all six numbers of its force block, at a fault (robot software
3.8.1.1, 16 December 2026, five times that evening, for 1 to 13 frames each
time). The checksum was right, so the frame was not corrupt.

JSON has no such value, and every comparison with NaN is false: a check that
asks "above the limit?" or "did it move?" hears no. The readers therefore hand
on a reading of six numbers only when all six are finite. Otherwise:

- the reading is `null` under every name it has (`joints`, `tcp`,
  `joint_torque` and `joint_torque_unconfirmed`, `ft` and `ft_unconfirmed`,
  and on CNDE the entries of `status` and `dynamics`), as it is when its
  place in the frame is not trusted. The other readings of that frame stand;
- `not_finite` names it: in `GET /api/v1/robot/state`, `/robot/status`,
  `/state` and in every `/ws/state` frame. It is `[]` when all is well. The
  names are `joints`, `tcp`, `joint_torque` and `ft`, and on CNDE also
  `status.<name>` and `dynamics.<name>`;
- `not_finite_frames` counts the frames so far that withheld a reading. It is
  beside `not_finite`, in `GET /api/v1/system/health`, and it is the metric
  `fws_telemetry_not_finite_frames_total`. It only grows, so a client that
  looks between two frames can still tell that one was bad.

A reading is named only if it would have been shown, under its own name or
as an unconfirmed force or joint torque. Bytes the gateway does not show at
all, because they are a position whose place is not confirmed on this firmware
or because their place is known to hold something else, can decode to NaN on
every frame without any reading having gone missing.

What follows from a withheld reading:

| Reading | What the gateway does |
|---|---|
| Joint positions | Jogs, moves and program starts answer 409 with the reason, as for a position that is not trusted. A stop is never refused; its `confirmed` is `null`, "cannot tell" |
| Joint positions or TCP | The position cross-check has nothing to compare and does not ask the controller. An answer of the controller that is not finite is no evidence either way |
| Force | `GET /api/v1/sensors/force` answers 503 with `not_finite` in the body. The drift check says `unknown` and the sanding force report `absent`, never "ok" |
| Joint torque | `GET /api/v1/sensors/joint_torques` answers 503 with `not_finite` in the body |

Only NaN and the two infinities are withheld. A number far too large to be
true is still a number, and is passed on.

The gateway stops nothing on its own because of such a reading. A client that
supervises a program decides what a missing force means for it.

Nothing the gateway writes as JSON holds `NaN` or `Infinity`: answers, both
streams, the audit trail and the recordings write `null` for such a number,
wherever it came from. Before, an answer that held one failed with a 500, and
a stream frame carried a token that a strict parser, a browser's among them,
refuses.

### The motion guard

Jogs, absolute moves and program starts answer 409 when:

- the status frame is stale, has no layout, or the joint positions are not
  trusted or are not finite numbers;
- the E-stop is active (the gateway never resets it);
- the robot is in drag mode;
- the controller reports a mode the gateway did not set: someone changed it at
  the pendant, and the person at the cell is in charge. Setting the mode again
  through the gateway takes over.

The last three apply only once the field is trusted
(`[safety] refuse_motion_on_mode_mismatch`). A stop, a disable and a mode
change are never refused by this guard.

## The controller's own safety settings, read-only

The settings that protect people at the cell live on the controller, and a
person sets them there. `GET /api/v1/safety/settings` shows what the
controller will say about them. It sends reads only, has no `PUT`, and needs
no lease. The console shows the same on **Diagnose › Controller**, in the
card "Safety settings on the controller".

Every item is in one of three states, and they are kept apart:

| State | Meaning |
|---|---|
| `reported` | The controller answered, and this is its answer. |
| `not_reported` | The controller has no read for it on this robot software, or the gateway does not ask. Look where the item's `where` says. |
| `could_not_read` | The call did not get through or could not be read. Not a fact about the setting: ask again. |

What is read, each with a call the gateway already sent before this route
existed:

| Item | Read with | Notes |
|---|---|---|
| Joint soft limits | `GetJointSoftLimitDeg` | minimum and maximum per joint, in degrees |
| Mounting | `GetRobotInstallAngle` | the tilt and rotation the controller was told; a wrong value weakens collision detection and hand guiding |
| Inputs set to a reduced mode or E-stop | `GetDIConfig` | which configurable inputs (CI0 to CI7) carry a reduced mode, safe speed or an external E-stop. The vendor's SDK sends this call from robot software 3.9.4; a controller that does not answer it is `not_reported` |
| Stop on lost communication | `GetRobotStopOnComDisc` | the same reading as `GET /api/v1/safety/controller-watchdog` |

What is always `not_reported`, because there is no call to read it:

| Item | Why |
|---|---|
| Collision level | `SetAnticollision` sets it; no call reads it back |
| What the arm does after a collision | `SetCollisionStrategy` sets it; no call reads it back |
| Reduced-mode speed limits | `SetVelReducePara` (robot software 3.9.4 and later) sets the safe speed parameters; no call reads them back |
| E-stop and protective stop types | no call in the gateway's command table |
| Safety walls and interference zones | no call in the gateway's command table; the gateway's [zones](zones.md) are a separate layer |
| Output states on a safety stop | no call in the gateway's command table |
| Safety parameter checksum | the vendor's SDK has `GetSafetyParamsCheckSum` from robot software 3.9.9; the gateway does not send it yet |

For these, read the controller's own web interface at the robot and write
the values down with the cell's records.

!!! warning "A reading, not a guarantee"
    A value here is what the controller answered, not proof of what it
    enforces, and none of it is a safety function. The route was tested on
    the simulator. The cell's safety rests on its risk assessment and its
    wired safety devices.

## When the gateway itself goes away

| What happens | What stops the cell |
|---|---|
| The client goes quiet | the lease watchdog (above) |
| The gateway restarts or shuts down cleanly with a motion or program lease held | the stop routine, run during shutdown (`[safety] stop_on_shutdown`) |
| The gateway restarts or shuts down cleanly in the second after a lease ran out | the lease watchdog, which looks one last time during shutdown |
| The gateway restarts or shuts down cleanly while a stop of the watchdog that did not go through is being run again | one last run of that stop, during shutdown |
| The gateway crashes, its computer loses power, or the cable is pulled | only the controller: its stop on lost communication |

A lease that ran out in the second before a clean shutdown is not held any
more, so the shutdown's own stop does not see it. Up to 0.1.1 it got its stop
only if the watchdog happened to look before the gateway was gone: on the
simulator, a gateway that was told to end 0.02 s after a client's lease had
run out issued no stop in 8 of 8 tries. The watchdog's last look does not
depend on `stop_on_shutdown`, which is about a client that is still there. A
stop of the watchdog that is still on its way when the gateway exits is not
waited for.

`GET /api/v1/safety/controller-watchdog` reads the controller's setting for
the gateway's 8083 connection; `PUT` switches it (config lease, a reason, and
`confirm=true` to switch it off). With it on, the controller stops the robot
once the connection has been gone for `confirm_ms`. A gateway restart then
stops the robot too, which is the intent.

Whether that stop also switches outputs off is a separate controller setting:
`PUT /api/v1/safety/output-reset` makes the controller drop its control-box
outputs whenever the robot stops or pauses. The firmware cannot read this
setting back.

!!! warning "Not yet run on hardware"
    Both settings come from the vendor SDK for robot software 4.0.2. Whether
    v3.8.1.1 and v3.8.5.1 have them, how fast the stop is, and what happens to
    the outputs must be found by a supervised test on each robot. Until then
    `/system/health` warns. A tool that must be off for safety also needs a
    hardware interlock; none of this is a safety function.

## Read-only mode

`server.read_only` makes the whole gateway an observer. It refuses every
state-changing HTTP request — anything that is not `GET`, `HEAD` or `OPTIONS` —
with `403`. The rule is by verb, not by route, so a route added later cannot
slip through an incomplete denylist.

!!! warning "Read-only refuses the stop too"
    Read-only mode is the one thing that disables `POST /api/v1/motion/stop`: a
    gateway that could stop a program someone else started is not read-only.
    In read-only mode the gateway commands nothing, including stop — **the
    physical E-stop is your only stop.** Restart without `read_only` to enable
    commanding. The telemetry WebSocket is unaffected; it is not an HTTP
    request.

## Authentication

FWS authenticates with an API-key file, and only when one is configured.

- Keys live one per line in the file named by `auth.api_keys_file` (`#`
  comments ignored; an optional label after the key names it in the audit log).
  They are held as SHA-256 digests and compared in constant time.
- Send the key in the `X-API-Key` header. A missing or invalid key gets `401`
  with `WWW-Authenticate: X-API-Key`.

```bash
curl http://127.0.0.1:8000/api/v1/state -H 'X-API-Key: <key>'
```

!!! note "A named file with zero usable keys locks everyone out"
    Enforcement keys off whether a file was *named*, not whether it parsed to
    any usable keys. A key file that is empty or all-comments returns `401` to
    every request rather than silently serving unauthenticated. It fails
    closed.

### Always-open paths

These paths never require a key, whatever the configuration says:

| Path | Why |
|---|---|
| `POST /api/v1/motion/stop` | An unreachable stop is worse than a nuisance stop. |
| `GET /api/v1/system/health` | An orchestrator that holds no key must still be able to probe health. |
| `/docs`, `/redoc`, `/openapi.json` | The interactive API and its spec. |

Matching is segment-aware: an open `/docs` matches `/docs` and `/docs/…` but
not a longer sibling like `/docsxyz`.

!!! note "Auth is the boundary FWS defends, not the robot network"
    FWS binds to `127.0.0.1` by default and refuses to start on a non-loopback
    address without `auth.api_keys_file` configured — it declines the unsafe
    combination rather than warning about it. Authentication guards the
    boundary between *your* network and the robot network. It does nothing
    about the robot network itself, which is hostile by design: anyone who can
    reach it already controls the robot completely, with or without FWS. See
    `SAFETY.md` and `SECURITY.md`.