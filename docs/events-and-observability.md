# Events, recordings & metrics

Reading live state is only half of operating a cell. The other half is knowing
what *changed* — that a program finished, a fault latched, the watchdog stopped
the arm — and being able to reconstruct what the arm was doing when something
went wrong. FWS pushes those changes instead of making you diff snapshots, and
keeps enough history to answer "what happened just before?"

These surfaces cover this, each aimed at a different consumer:

| Surface | Route | What it is |
|---|---|---|
| Telemetry stream | `GET /ws/state` | ~10 Hz sample of what the robot *is* |
| Event stream | `GET /ws/events` | edge transitions — what *changed* |
| Event stream (SSE) | `GET /api/v1/events/stream` | the same events over `text/event-stream` |
| Audit trail | `GET /api/v1/events` | who commanded what, in memory and optionally on disk |
| Flight recorder | `GET /api/v1/recordings` | rolling telemetry buffer, dumped on fault |
| Metrics | `GET /api/v1/metrics` | Prometheus exposition |
| Clients | `GET /api/v1/system/clients` | who asked the gateway what in the last seconds, and what is open now |

The same state, faults and events can be published to an MQTT broker, for a
PLC, a historian or a fleet dashboard: see [MQTT](mqtt.md). It is off by
default and publish only.

The audit trail and the fault edges are also kept across restarts, as an alarm
history and a command history: see [History & backups](history-and-backups.md).

The gateway's log is not one of these: it is text for a person, in the
journal of the gateway's computer. What stands in it, and which requests get
a line there, is under [The log](reference-and-deployment.md#the-log).

!!! danger "None of this is a safety function"
    FWS is not a safety device. No stream, event, dump, or metric is an
    emergency stop, and nothing here is safety-rated. The only emergency stop is
    the physical button wired per ISO 13850. The watchdog "stop" you will see on
    the event stream is a software **functional** stop — a convenience that
    depends on a network link, a host, and a Python process, any of which can
    fail. Keep the physical E-stop within reach. See
    [`SAFETY.md`](safety.md).

---

## Authentication

There is one rule and it applies to every surface on this page. When
`auth.api_keys_file` is configured (required for any non-loopback bind), a key
is needed; on a default loopback deployment it is not. Two open exceptions
exist because an unreachable stop is worse than a nuisance one:
`POST /api/v1/motion/stop` and `GET /api/v1/system/health` never require a key.

How the key is passed differs by transport:

- **HTTP** (SSE, audit, metrics, recordings) — the `X-API-Key` header.
- **WebSocket** (`/ws/state`, `/ws/events`) — also a header, never the URL:
    - from a program, `X-API-Key`, as for HTTP;
    - from a browser, which cannot set a header on a WebSocket, two
      subprotocols: `fws.v1` and `fws.key.<the key in base64url, no padding>`.
      The gateway selects `fws.v1`.

!!! danger "Do not put the key in the URL"
    A URL is written to access logs, by the gateway and by any proxy in
    front of it. `?key=...` is still accepted so an older console keeps
    working, and the gateway strikes the value out of its own log, but a
    proxy will not. If a key has been used that way, replace it.

!!! warning "Metrics and live state are not open"
    `/api/v1/metrics` carries live joint positions, so it is deliberately
    **not** on the always-open list — it needs a key like any other live-state
    route. Likewise `/ws/state` and `/ws/events` require the key when one is
    configured; only stop and health stay open.

---

## `GET /ws/state` — the telemetry stream

A sample of what the robot *is*, pushed at the rate the controller pushes its
own 8083 frame (~10 Hz). Every message is a JSON object with the same shape:

| field | type | meaning |
|---|---|---|
| `connected` | bool | the gateway's view of the 8083 link. `false` while the socket is open means FWS is up and the robot link is not |
| `joints` | float[6] | joint angles, degrees |
| `tcp` | float[6] | TCP pose: x, y, z (mm), rx, ry, rz (deg) |
| `force` | float[6] | wrist force/torque: fx, fy, fz (N), tx, ty, tz (Nm) |
| `joint_torque` | float[6] | per-joint torque in Nm, once a person has confirmed the reading. Until then `null`, and the controller's number stands under `joint_torque_unconfirmed`, without a unit ([Joint torque](joint-torque.md)) |
| `program_state` | int | controller program state |
| `error_main`, `error_sub` | int | latched fault codes, 0 when clear |
| `limits` | [lo, hi][6] | joint soft limits with the gateway's margin |
| `frames`, `bad_checksum` | int | frames parsed / dropped as corrupt |
| `not_finite` | string[] | readings withheld in this frame because a number in them was NaN or an infinity; `[]` when all is well |
| `not_finite_frames` | int | frames so far that withheld a reading; it only grows |
| `last_loss` | object \| null | the last time a status connection that carried frames ended and nobody had asked for that: why, how long it had lasted and how long the stream stood still. The same value as `status_connection_last_loss` in `GET /api/v1/system/health` ([below](#when-the-status-connection-ends)); `null` while none was lost |
| `ts` | float \| null | the frame's own timestamp; `null` before the first frame |
| `age_s` | float \| null | how old that frame is at send time |

A reading is `null` when the gateway has no number to show for it: before the
first frame, where its place in the frame is not trusted on this firmware, and
when a number in it was NaN or an infinity. Only the last case is named in
`not_finite`. A frame never holds the tokens `NaN` or `Infinity`. See
[A reading that is not a number](control-and-safety.md#a-reading-that-is-not-a-number).

A force block or a joint torque that the controller sends and nothing has
confirmed on this robot software yet is `null` under `ft` and `joint_torque`
and stands under `ft_unconfirmed` and `joint_torque_unconfirmed`: for a
display that labels it, never for a decision. `trust` gives each reading's
level. The unconfirmed joint torque has no unit: it is the controller's
number, and on the one arm where it was measured it was not N·m at the
joint ([Joint torque](joint-torque.md)).

The message is built by *spreading* the parsed frame, so it is a **superset**
of what `GET /api/v1/state` returns — never a subset. A field present over REST
but missing here would be a trap, because the socket is what you use when you
care about being current.

!!! note "Use `age_s`, not value diffs, to detect staleness"
    A parked arm sends identical frames, so equal consecutive values do not mean
    the stream stopped. `age_s` is the frame's age at send time; treat a growing
    `age_s` (or more than ~500 ms of silence) as stale even before the socket
    itself notices.

One naming difference: REST `/state` reports this link as `stream_connected`;
on the socket it is `connected` (the socket spreads the raw frame, which uses
the shorter name). Same fact, two labels — a test pins the equivalence so it
cannot drift.

```bash
# no auth (loopback dev)
websocat ws://127.0.0.1:8000/ws/state

# with a key configured
websocat -H 'X-API-Key: YOUR_KEY' ws://host:8000/ws/state
```

### Reconnect

The stream can drop — network, an FWS restart, or the controller reclaiming its
single-client 8083 slot. The contract for a client is capped exponential
backoff: start at **500 ms and double to a 10 s ceiling** rather than
hammering, and treat more than 500 ms of silence as stale. The bundled client
(`fws.client`) and the console both implement this; if you write your own,
match it.

---

## `GET /ws/events` — edge transitions

What *changed*, not what is. One message per event, so a client that wants to
know a program finished does not have to diff `/ws/state` samples to find out.
Two things go onto this bus: every audit record (so "who commanded what"
arrives as it happens), and the edge transitions the gateway is uniquely placed
to notice.

Every message carries `kind`, `seq`, `ts`, and fields specific to the kind:

| kind | when | extra fields |
|---|---|---|
| `audit.*` | any audited command (`audit.motion.jog`, `audit.watchdog.stop`, …) | the audit record's fields |
| `fault.latched` | a fault appears | `main`, `sub` |
| `fault.followed` | a fault replaces another without the arm reading healthy; the first is the likely cause | `main`, `sub`, `after`, `text` |
| `fault.cleared` | the fault clears | `main`, `sub` |
| `force.control_may_be_on` | a force-group fault (1/113..118, 1/149) latched or followed | `main`, `sub`, `what_to_do` |
| `program.state` | program state changes | `was`, `now` |
| `telemetry.down` / `telemetry.up` | the 8083 link drops / returns | — |
| `gateway.stall` | the gateway's event loop did not run for 0.25 s or longer, so no request was handled in that time, a stop included ([below](#when-the-gateway-itself-pauses)) | `late_s` |
| `driver.slow_call` | one call to the controller held the shared request link for more than 0.5 s | `method`, `held_s` |
| `driver.http_error` | the controller's own server answered a call with an HTTP status that is not 200 ([below](#when-the-controller-answers-with-an-http-error)) | `method`, `status`, `reason`, `after_s`, `headers`, `body`, `body_bytes` |
| `sander.feed_lost` | the status feed of a sander on the network is lost after it had carried messages ([Sanding](sanding.md#when-the-feed-is-lost)) | `number`, `reason`, `lasted_s`, `messages` |
| `sander.feed_back` | messages of that feed come again | `number`, `stood_still_s` |
| `sander.feed_unsteady` | that feed was lost again after six losses within an hour: further losses and returns are not published until an hour has had fewer, and `GET /api/v1/sanding/sander` counts them | `number`, `reason`, `published_an_hour` |
| `recording.dumped` | the flight recorder wrote a fault dump | `file`, `main`, `sub` |
| `keepalive` | ~1 s of quiet | — |

Filter with `?topics=`, a comma-separated list. A topic is a family or one
kind:

- **A family** is the first word of a kind, and for a command the first word
  after `audit.`. `?topics=fault` is the three fault events,
  `?topics=motion` is every motion command (`audit.motion.jog`,
  `audit.motion.stop`, …), `?topics=program` is the commands on programs
  and the `program.state` edge, and `?topics=audit` is every command.
- **One kind** is its whole name, and a command's with or without `audit.`:
  `?topics=fault.latched`, `?topics=motion.stop`.

No filter means everything. A word that names nothing is not refused: the
stream stays open and sends only `keepalive`, so check a filter once
against an event you can cause.

```bash
# the faults and the watchdog's stop
websocat 'ws://127.0.0.1:8000/ws/events?topics=fault,watchdog'
```

Two guarantees to rely on:

!!! note "A quiet stream is not a dead stream"
    `keepalive` is sent after ~1 s of silence, so a quiet stream is
    distinguishable from a broken one. It is not an event — ignore it.

!!! warning "A gap is never silent — watch for `dropped`"
    Backpressure is the whole design of the bus. Each subscriber has a bounded
    queue of 256 events; a subscriber that falls behind has its **oldest**
    events discarded so that a slow consumer can never block a robot command.
    When that happens, the count of discarded events rides along as a `dropped`
    field on the next event that subscriber receives, and then resets. If you
    see `dropped`, you missed exactly that many events — you will never lose
    events silently, but you can lose them.

### Why edges are detected here

Before this existed, every integrator diffed the 10 Hz stream to infer edges,
and each got the corners slightly different — and the watchdog stop existed only
as a line on stdout, so nothing could react to the single most important thing
the gateway does. Detecting edges once, in one place, means one definition of
"the fault cleared."

!!! note "The first reading is a baseline, not a transition"
    Fault, program-state, and link edges are computed against the previous
    reading. The first poll after startup only establishes the baseline, so if
    FWS starts while the arm is *already* faulted, that pre-existing fault emits
    no `fault.latched` and triggers no dump — there is no prior "clear" state to
    transition from.

### When the gateway itself pauses

Everything the gateway serves runs on one event loop. While something holds
that loop, no request is handled, `POST /api/v1/motion/stop` included, and
`/ws/state` sends no frame. The gateway watches for this itself: it looks at
the clock 50 times a second, and when 0.25 s or more lie between two looks
it counts a stall, publishes `gateway.stall` and keeps the worst and the
latest in `GET /api/v1/system/health`:

```json
"event_loop_stalls": {
  "count": 1,
  "worst_s": 0.282,
  "last": {"at": 1798100000.0, "late_s": 0.282},
  "threshold_s": 0.25,
  "looks_every_s": 0.02
}
```

- Every pause of `threshold_s` or longer is counted, whenever it begins.
  None that is more than `looks_every_s` shorter is.
- `late_s` is the least the pause lasted. It lasted at most `looks_every_s`
  longer.
- A count above zero is about the gateway or the computer it runs on, never
  about the arm: code that computes on the loop, a process that was
  suspended, a machine that swaps. The event lands in the history beside
  what it delayed.

Until 0.1.0a22 the watch looked every 0.1 s and counted when it woke more
than 0.25 s late, so a pause of 0.25 to 0.35 s was counted or not by when
between two looks it began. A count of zero from those versions does not
say that no such pause happened.

### Which status connection the gateway has

A controller that restarts ends every status connection it had. The gateway
counts the ones it makes, and `GET /api/v1/system/health` names the one it
has now:

```json
"status_connection": {"source": "cnde", "number": 1}
```

- `source` is where live status is read from, `8083` or `cnde`.
- `number` counts that source's connections from 1 since the gateway
  started. As long as it stays the same, the status stream has not been
  made again: the controller did not restart and the cable was not out long
  enough to end the connection.
- A number that has gone up is a stream that was made again. After one the
  gateway no longer vouches for the global speed it set before
  ([teach and release](teach-and-release.md)).
- It is `null` while the gateway has no status connection.
- With `robot.telemetry_source: auto` the source changes from `8083` to
  `cnde` when the controller accepts CNDE, and the count starts again at 1
  for the new source ([CNDE](cnde.md)). Source and number are read together,
  so the pair names one connection at that instant too.

The metrics carry the same pair as `fws_telemetry_connection_number`.

### When the status connection ends

Without a status connection, status stands still: no new frame comes, and
every value goes stale. When a connection that carried frames ends and the
gateway did not ask for that, the gateway says so in its log, and again
when frames come:

```text
CNDE status connection 1 ended after 13.5 s and 1486 frames: no data for 1 s
CNDE status connection 2 carries frames again: the stream stood still for 1.04 s
```

`GET /api/v1/system/health` keeps the last such loss:

```json
"status_connection_last_loss": {
  "number": 1,
  "at": 1798795080.22,
  "reason": "no data for 1 s",
  "lasted_s": 13.5,
  "frames": 1486,
  "stood_still_s": 1.044
}
```

(Both from the simulator, whose feed was made silent.)

- `number` is the connection that ended, and `at` is when the gateway saw
  it end.
- `reason` is why the gateway took it as ended. `no data for 1 s` is a
  CNDE feed that went silent: no data for ten periods, and for at least a
  second. `no data for 5 s` is the same for the 8083 frame. `controller
  closed ...` is a connection the other side ended. Anything else is the
  error of the socket.
- `lasted_s` is how long the connection had been there, and `frames` how
  many frames it carried.
- `stood_still_s` is the time from the last frame before the loss to the
  first frame after it: for that long a client got no new status. It is
  `null` until a frame has come.
- The whole value is `null` while no connection has been lost since the
  gateway started.

Every frame of `/ws/state` carries the same value as `last_loss`, so a
recording of the stream says by itself when it stood still, and why.

A connection that carried no frame is no loss, and is in none of these
places: port 8083 takes a second connection and sends it nothing while
another client is on the port. A gateway that is stopped loses nothing
either.

Both log lines are warnings, with the source in front, `CNDE` or `8083`.
The loggers are `fws.cnde` and `fws.telemetry`.

What the gateway does next depends on the source. With CNDE it connects
again at once when the connection had lasted two seconds, and otherwise
two seconds later. With the 8083 frame it waits two seconds: that port
serves one client. [CNDE](cnde.md#when-the-feed-ends) has the reasons.

### When the controller answers with an HTTP error

The controller's own server can answer a call with an HTTP status that is
not 200. An FR20 on robot software 3.9.8 has answered calls with
`HTTP 408 Request Timeout`, and why is not known
([Field notes](field-notes.md#loading-and-running-programs)). The caller is
told that the answer could not be read, and for a command that it is not
known whether the controller carried it out. Up to 0.1.0a28 that status
line was all the gateway kept of such an answer. It now keeps what the
answer held, and the journal has one line for each:

```text
[robot] the controller answered a call with an HTTP error: {"method": "GetInverseKin", "status": 408, "reason": "Request Timeout", "after_s": 0.013, "headers": {"Server": "BaseHTTP/0.6 Python/3.13.18", "Date": "Mon, 28 Dec 2026 13:35:23 GMT", "Content-Length": "60"}, "body": "<HTML><BODY><H1>Error 408</H1>\r\n<P>made up</P></BODY></HTML>", "body_bytes": 60}
```

That line is from the simulator, with a body a test made up. What a
controller sends with such a status is not on record: no answer of one has
been kept yet.

What follows the colon is JSON, so the line is one line whatever the
answer held. After 50 of them the gateway writes no more, says so once, and
goes on counting. The event `driver.http_error` carries the same fields,
and `GET /api/v1/system/health` counts the answers and names the last:

```json
"controller_http_errors": {
  "count": 1,
  "by_status": {"408": 1},
  "last": {"method": "GetInverseKin", "status": 408,
           "reason": "Request Timeout", "after_s": 0.013,
           "at": 1798464923.99}
}
```

- `after_s` runs from the moment the call had the link to the moment its
  answer had been read, the connect included.
- `headers` are the first 24 of the answer, each cut at 200 characters, and
  so is `reason`.
- `body` is the first 400 bytes of what came behind the headers, as text,
  and `body_bytes` says how many bytes were read. A body is read only where
  the answer says how long it is (`Content-Length`), which is what was read
  before. The gateway reads nothing more for this, so a call takes as long
  as it took, a stop's included.
- Health is read without a key, so it does not say what the answer held.
  That is in the journal and in the event.

---

## `GET /api/v1/events/stream` — the same events as SSE

The identical event payloads, framed as Server-Sent Events, for anything that
would rather not hold a WebSocket open — `curl`, a shell script, a browser
`EventSource`. Same `?topics=` filter, same `keepalive` and `dropped` semantics.

```bash
curl -N http://127.0.0.1:8000/api/v1/events/stream
# filtered
curl -N 'http://127.0.0.1:8000/api/v1/events/stream?topics=fault'
```

Each event arrives as an SSE frame whose `event:` line is the kind and whose
`data:` line is the JSON payload; keepalives arrive as SSE comment lines
(`: keepalive`).

!!! warning "SSE authenticates by header only"
    Under a configured key, the SSE stream needs the `X-API-Key` header
    (`curl -H 'X-API-Key: ...'`). A browser `EventSource` cannot set headers and
    cannot pass a key here — in an authenticated deployment, use `/ws/events`
    from the browser instead, with the key in a subprotocol
    ([Authentication](#authentication)).

---

## `GET /api/v1/events` — the audit trail

The audit trail records commands and state changes — not reads. It answers "who
commanded what," which is a different question from where the arm actually was
(that is the flight recorder, below).

```bash
curl http://127.0.0.1:8000/api/v1/events
curl 'http://127.0.0.1:8000/api/v1/events?limit=50&action=motion'
```

Returns `{"count": <total>, "events": [...]}`, newest first. `action` filters by
prefix (`motion`, `watchdog`, `recording`, …). Each event carries a monotonic
`seq`, a `ts`, the `action`, an `actor`, and the command's own detail fields.

The record of a stop (`motion.stop`, `safety.stop`, `watchdog.stop`,
`shutdown.stop`) has `link`: how long the stop's calls waited for the one
connection to the controller, behind which call, and whether that call was
a read the gateway ended for it
([the stop path](control-and-safety.md#its-place-in-the-queue)). In
`zones.stop` it is inside `results`.

A record is plain data, the same here, in the file and on the event bus. What
JSON carries is kept as it is, with `NaN` and the infinities as `null`. A
detail JSON cannot carry is kept as its text, so no record can fail to be
written or listed because of what it holds.

!!! note "What `actor` is, and is not"
    When API keys are configured, `actor` is the audit label of the key that
    sent the request (the second word on the key's line in the key file), for
    every route. Records that know a lease holder name the lease's
    `client_id` instead: `watchdog.stop`, the lease actions, and a raw
    `POST /invoke/{name}`. `"anonymous"` means the request carried no valid
    key. That is always the case when no keys are configured, and it can
    happen for a stop, which is never refused for a missing key. A label says
    which key was used, not which person held it.

!!! warning "Secrets are never written to the trail"
    A `token` field is stripped from every record before it is stored, and API
    keys never appear by value. Do not rely on the trail to tell you a raw
    credential; by design it cannot.

### In memory vs. durable

The trail is always held in memory, bounded to the most recent **2000** events;
past that, the oldest roll off. It survives a restart **only** if you configure
a file sink:

```toml
[audit]
file = "audit.jsonl"   # relative names resolve under server.data_dir
```

or `FWS_AUDIT__FILE=audit.jsonl`. The file is append-only JSON Lines.

!!! note "Durability is stated, not implied — check health"
    A failing sink (a full disk, a bad path) must never break a robot command,
    so a write failure is counted rather than raised. `GET /api/v1/system/health`
    surfaces the truth in its audit block:

    - `durable` — `true` only when a file is configured **and** no writes have
      failed. `false` means a restart loses the trail.
    - `file`, `in_memory`, `capacity` — where it writes and how full memory is.
    - `sink_errors`, `sink_last_error` — the count and text of write failures.

    A `durable: false` on a deployment you expected to persist is the signal that
    the on-disk trail has quietly stopped being written.

Every audited command is also pushed live as an `audit.*` event on the bus (see
`/ws/events` above), so you can watch commands happen rather than polling for
them.

---

## `GET /api/v1/recordings` — the flight recorder

When something goes wrong on a cell running undocumented firmware, the question
is always "what was the arm doing just before?" The audit trail says what was
*commanded*; it does not say where the arm actually was, how fast, or what the
wrist felt. The flight recorder keeps that evidence.

It has two modes.

### The automatic fault dump

The recorder keeps a rolling in-memory buffer of the last **60 s** of telemetry
at 10 Hz (about 600 frames — a few hundred kilobytes, nothing on a Pi). The
moment a fault latches, the whole window is written to disk beside the audit
trail, so the seconds *before* the fault — the ones worth having — survive the
event that destroyed the context. No route triggers it; nobody is at a keyboard
when a fault lands.

The dump is a JSONL file named `fault-YYYYMMDD-HHMMSS.jsonl` (UTC), whose first
line is a `_meta` record (`why`, `frames`, `window_s`) and whose remaining lines
are one telemetry frame each. A `recording.dumped` event (carrying the `file`
name and the fault codes) is published on the bus as it happens.

!!! note "Fault detection is polled at 2 Hz"
    Faults are polled on a background thread every 500 ms, while telemetry is
    sampled into the ring at 10 Hz. The dump therefore captures the full window
    up to the moment of *detection*, which can trail the fault latching in the
    controller by up to ~0.5 s. The pre-fault approach you want is in the buffer
    regardless; just don't read the last frame's timestamp as the exact instant
    the fault occurred.

### Explicit recordings

For "capture the next ten minutes while I reproduce this," start and stop a
recording by hand. Frames stream to the file as they arrive.

```bash
# start (201); name is letters, digits, dot, dash, underscore, max 64 chars
curl -X POST http://127.0.0.1:8000/api/v1/recordings/start \
  -H 'Content-Type: application/json' -d '{"name":"approach-test"}'

# stop — returns {"recording":"approach-test.jsonl","frames":<n>}
curl -X POST http://127.0.0.1:8000/api/v1/recordings/finish
```

The name is sanitised (anything outside letters, digits, `. _ -` is dropped,
then truncated to 64) and gets a `.jsonl` extension. Only one recording runs at
a time — starting a second returns **409**; an empty name returns **422**; a
disk that cannot be opened returns **507**.

### Reading recordings back

```bash
# list — includes recorder health (buffered_frames, fault_dumps, errors, dir)
curl http://127.0.0.1:8000/api/v1/recordings

# download as JSON Lines (default)
curl http://127.0.0.1:8000/api/v1/recordings/approach-test.jsonl

# download as CSV (the always-present columns, flattened)
curl 'http://127.0.0.1:8000/api/v1/recordings/approach-test.jsonl?format=csv'

# delete
curl -X DELETE http://127.0.0.1:8000/api/v1/recordings/approach-test.jsonl
```

JSONL is one frame per line — greppable, streamable, and loadable by pandas in
one call. CSV is offered for the columns that are always present, because a lot
of shop-floor analysis is still a spreadsheet. Its six-element vectors are
flattened to numbered columns, giving this header order:

```
ts, j1..j6, tcp1..tcp6, ft1..ft6, torque1..torque6, torque_unconfirmed1..torque_unconfirmed6, error_main, error_sub, program_state, not_finite
```

`torque1..6` are N·m and are filled only by a joint torque a person has
confirmed. Until then the controller's numbers are in
`torque_unconfirmed1..6`, without a unit ([Joint torque](joint-torque.md)).

Every row has these columns. A reading that is not in a frame (not trusted on
this firmware, or withheld because a number in it was NaN or an infinity)
leaves its six cells empty, and `not_finite` names the readings withheld in
that row, separated by spaces. Everything else in a frame stays in the JSONL
only.

A frame whose joint positions were withheld is recorded like any other: it is
one of the rows a recording is for.

!!! note "Recording is diagnostics; it never takes the gateway down"
    The recorder samples the telemetry *snapshot* rather than tapping the stream
    reader, so it cannot slow the reader. If a write fails mid-recording (a full
    disk), the recording stops, the error is counted, and the reason appears in
    the recorder's health block (`errors`, `last`) — the gateway keeps serving.

!!! warning "Names come from URLs — path escape is refused"
    Recording names are resolved against the recordings directory and rejected
    unless they land directly inside it and end in `.jsonl`. A name that tries to
    escape the directory returns **404**, not a file outside it.

---

## `GET /api/v1/metrics` — Prometheus

A cell gateway on a Pi is exactly the thing a plant scrapes. Every number here
already existed inside FWS — in health, in the watchdog, in the telemetry reader
— what was missing was a format anything could read. The exposition is
hand-rendered standard-library text (no `prometheus_client` dependency) in the
Prometheus format, `version=0.0.4`.

```bash
curl http://127.0.0.1:8000/api/v1/metrics
# under a configured key
curl -H 'X-API-Key: YOUR_KEY' http://127.0.0.1:8000/api/v1/metrics
```

Naming follows the Prometheus convention — an `fws_` prefix, base units, and
`_total` on counters — so a dashboard someone else wrote works against it
without translation.

| Metric | Type | Meaning |
|---|---|---|
| `fws_up` | gauge | 1 when the gateway is serving |
| `fws_uptime_seconds` | gauge | seconds since the process started |
| `fws_telemetry_connected` | gauge | 1 when the status stream is up |
| `fws_telemetry_source` | gauge | always 1, labelled `source="8083\|cnde"`: where live status is read from |
| `fws_telemetry_connection_number` | gauge | the status connection the gateway has now, counted from 1 since it started, labelled `source`. Absent without one. A change means the stream was made again, as after a controller restart |
| `fws_telemetry_frames_total` | counter | frames parsed from the stream |
| `fws_telemetry_bad_checksum_total` | counter | frames dropped as corrupt |
| `fws_telemetry_not_finite_frames_total` | counter | frames with a reading withheld because a number in it was NaN or an infinity |
| `fws_telemetry_age_seconds` | gauge | age of the newest frame (only once a frame exists) |
| `fws_robot_faulted` | gauge | 1 when a fault is latched |
| `fws_robot_error_code` | gauge | the latched main fault code, 0 if none |
| `fws_joint_position_degrees` | gauge | live joint positions, labelled `joint="j1".."j6"` |
| `fws_joint_torque_nm` | gauge | live joint torques in N·m, labelled `joint="j1".."j6"`. Only once a person has confirmed the reading ([Joint torque](joint-torque.md)) |
| `fws_joint_torque_reported` | gauge | joint torque as the controller reports it, confirmed or not, labelled the same. It has no unit: plot it, do not alert on it as N·m |
| `fws_control_watchdog_healthy` | gauge | 1 when the lease reaper runs |
| `fws_control_watchdog_errors_total` | counter | reap and lapse-callback failures |
| `fws_control_lock_held` | gauge | 1 when a domain is leased, labelled `domain="motion\|config\|program"` |
| `fws_event_loop_stalls_total` | counter | times the event loop did not run for 0.25 s or longer; no request is handled meanwhile, a stop included |
| `fws_event_loop_stall_worst_seconds` | gauge | the longest such stall since the gateway started |
| `fws_controller_slow_calls_total` | counter | controller calls that held the one connection for more than 0.5 s; every other call waits behind one |
| `fws_controller_slow_call_worst_seconds` | gauge | the longest such call since the gateway started |
| `fws_controller_connect_stalls_total` | counter | connects to the command port the controller did not accept in time |
| `fws_controller_connect_failed_total` | counter | calls given up after every connect attempt |
| `fws_audit_events_total` | gauge | audit events currently in memory |
| `fws_audit_durable` | gauge | 1 when the trail survives a restart |
| `fws_audit_sink_errors_total` | counter | failed writes to the audit file |
| `fws_events_published_total` | counter | events pushed to subscribers |
| `fws_event_subscribers` | gauge | current event-stream subscribers |
| `fws_recorder_dumps_total` | counter | flight-recorder dumps on fault |
| `fws_recorder_recording` | gauge | 1 while an explicit recording runs |
| `fws_capabilities` | gauge | probed features by `state="available\|absent\|unknown"` (only when a capability probe has run) |

Some of these are worth alerting on:

!!! warning "Watchdog health is page-worthy"
    `fws_control_watchdog_healthy` going to 0 means a client that disconnects
    mid-move may **not** trigger the functional stop the watchdog would normally
    apply — the disconnect protection is degraded. And read
    `fws_telemetry_bad_checksum_total` against `fws_telemetry_frames_total`: a
    rising bad-checksum count with a flat frame count is a wire problem. Either
    number alone means little; the two together are what make each meaningful.

!!! note "What makes a stop wait"
    `fws_event_loop_stalls_total`, `fws_controller_slow_calls_total` and
    `fws_controller_connect_stalls_total` count the times a request would
    have waited: on the gateway's own loop, or behind a call that held the
    controller connection. A stop waits on the loop, and for its own
    connect, like any request. Behind a slow call it waits only when that
    call is a command: a read it ends
    ([the stop path](control-and-safety.md#its-place-in-the-queue)), and
    the read is still counted as slow when it had the connection for more
    than 0.5 s. What one stop waited for is in its own record, under
    `link`. None of the three counts is about the arm. A count that rises
    while the cell works is worth a look at `GET /api/v1/system/health`,
    which has the latest case of each.

!!! note "A controller restart"
    `changes(fws_telemetry_connection_number[10m]) > 0` says that the status
    stream was made again. The metric is absent while there is no connection,
    which `fws_telemetry_connected` shows as 0.

---

!!! note "How this stays correct"
    The WebSocket streams are invisible to OpenAPI (FastAPI does not describe
    WebSockets), so their shape is pinned by tests (`tests/test_ws_state.py`,
    `tests/test_eventbus.py`) rather than by this page. If the payloads here ever
    disagree with what the socket sends, trust the socket and file it as a docs
    bug.

## `GET /api/v1/system/clients` — who is asking

One gateway has several clients: a console page, a site's own program, an
HMI, the ROS 2 bridge, an assistant behind the MCP server, a script somebody
left running. A client that is about to start something may have to know
that nobody else is asking. This read says which clients asked which routes
in the last seconds, and what the gateway is serving at this moment:

```bash
curl -H 'X-FWS-Client: cell-runner' \
  'http://localhost:8000/api/v1/system/clients?window_s=60'
```

```json
{
  "window_s": 60.0,
  "kept_s": 300.0,
  "reaches_back_s": 60.0,
  "complete": true,
  "not_counted": 0,
  "names_not_taken": 0,
  "unnamed": 1,
  "asked_by": {"address": "127.0.0.1", "name": "cell-runner", "key": null},
  "clients": [
    {"address": "127.0.0.1", "name": null, "key": null,
     "requests": 1, "last_age_s": 1.207,
     "asked": [
       {"method": "GET", "path": "/api/v1/system/health", "query": {},
        "count": 1, "last_age_s": 1.207, "last_status": 200}],
     "open": []},
    {"address": "127.0.0.1", "name": "cell-runner", "key": null,
     "requests": 4, "last_age_s": 0.001,
     "asked": [
       {"method": "GET", "path": "/api/v1/handguide", "query": {"detail": false},
        "count": 1, "last_age_s": 1.215, "last_status": 200},
       {"method": "GET", "path": "/api/v1/state", "query": {},
        "count": 2, "last_age_s": 1.217, "last_status": 200},
       {"method": "GET", "path": "/api/v1/system/clients", "query": {"window_s": null},
        "count": 1, "last_age_s": 0.001, "last_status": null}],
     "open": [
       {"method": "GET", "path": "/api/v1/system/clients", "query": {"window_s": null},
        "age_s": 0.001, "this": true}]},
    {"address": "127.0.0.1", "name": "line-hmi", "key": null,
     "requests": 1, "last_age_s": 1.21,
     "asked": [
       {"method": "WEBSOCKET", "path": "/ws/state", "query": {},
        "count": 1, "last_age_s": 1.21, "last_status": 101}],
     "open": [
       {"method": "WEBSOCKET", "path": "/ws/state", "query": {},
        "age_s": 1.21, "this": false}]}
  ]
}
```

That answer is from the simulator: a program that calls itself
`cell-runner` read the state twice and one more route and then asked this,
an HMI holds the state stream, and something without a name read health.

### What a client is known by

- `address`: the address the web server gives the request. That is the
  machine the connection came from. Where the connection came from the
  gateway's own computer and the request carries `X-Forwarded-For`, it is
  the address that header says: the server takes it at its word there
  (uvicorn's default, `FORWARDED_ALLOW_IPS`). So a proxy on the gateway's
  computer is seen through, a proxy on another machine is the address of
  everything behind it, and a program on the gateway's computer can be
  listed under any address.
- `name`: what the client calls itself, in the header `X-FWS-Client`. A
  page in a browser, which cannot set a header on a WebSocket, offers the
  subprotocol `fws.client.<name>` beside `fws.v1`. A name is 1 to 64 of
  `A-Z a-z 0-9 . _ -` and begins with a letter or a digit. One that does
  not fit is not taken: the client is listed without a name, and
  `names_not_taken` counts its requests.
- `key`: the label of the API key the request came with, where
  [keys](#authentication) are set. Never the key.

The same address with another name, or another key, is another client in
the list. `unnamed` says how many of them gave no name.

!!! warning "A name is a label and no right"
    Nothing is allowed or refused for a name, and any client can give any
    name. A rule that is built on this list holds where it asks for what
    it wants to see ("everything that asked has a name I know, and no page
    is open") and does not hold where it asks for what it does not want
    to see ("nobody called X"): a client that says nothing is found by the
    first and not by the second. What a client may do is a matter of its
    [key and its role](control-and-safety.md#authentication), not of its
    name.

These name themselves:

| Client | Name |
|---|---|
| The [console](console.md) | `fws-console` |
| The [MCP server](mcp.md) | `fws-mcp` |
| The [ROS 2 bridge](ros2.md) | `fairino_fws_bridge` |
| The [Python client](python-client.md) | the `name=` it is given, and none without |

A program of your own sends the header:

```python
from fws.client import FwsClient

fws = FwsClient("http://localhost:8000", name="cell-runner")
told = fws.clients(window_s=60)
# Nobody but this program asked in the last minute, as far as the gateway
# can say: an answer that is not complete says nothing about "nobody".
alone = told["complete"] and all(
    c["name"] == "cell-runner" for c in told["clients"])
```

### What is counted

Every HTTP request and every WebSocket that reaches the gateway, whatever
it was answered. Of each:

- `method`, with `WEBSOCKET` for a stream.
- `path`: the route as the API description writes it,
  `/api/v1/programs/{name}/validate`, and never the path that was asked,
  so that no program name and nothing a client typed is in the list. A
  file of a mounted page reads as the mount, `/console/*`. It is `null`
  where the gateway has no route for the path, and for a request it
  refused before it looked for one: 401 for its key, 403 on a
  [read-only](control-and-safety.md#read-only-mode) gateway. `last_status`
  says which.
- `query`: the names the route declares, with a value only where it is
  `true` or `false`. Any other value reads `null`, which says that one was
  given and not what it was. A name the route does not declare is left
  out. `GET /api/v1/handguide?detail=false` and the same read without the
  switch are two entries: with it the gateway answers from what it has,
  without it the controller is asked.
- `count`, `last_age_s` and `last_status`: how often in the window, how
  long ago the last one arrived, and the status of the latest one that was
  answered. The status is `null` where none has been answered yet, and 101
  for a stream that was accepted.

`open` is everything the gateway is serving now, the oldest first: a
stream for as long as it is connected, a request until its answer is
complete. It does not depend on the window. A stream that was opened hours
ago is in it, and `this` marks the request that is asking. An open console
page holds `/ws/state` and `/ws/events`.

A client that has its whole answer and asks again at once does not find
its last request in `open`: a request leaves the list when the end of its
answer is handed to the web server, which is before the client has it. A
stream that a client closed stays in the list until the gateway has
noticed, which takes a moment.

Nothing else is kept: no body, no header but the name, and no value of a
query but `true` and `false`.

### How far back an answer reaches

The gateway keeps the last 300 s, and 20 000 requests at most. `window_s`
is 60 where it is not given and can be up to 300. More is refused with 422
and not cut to 300: a program that asked for ten minutes and was answered
for five would not know.

`complete` says whether the answer holds the whole window, and
`reaches_back_s` how far back it does reach. An answer is not complete

- after a start, until the gateway has run for as long as the window. It
  starts with nothing: what was asked before a restart is not in it;
- when more requests arrived than are kept, so that some of the window had
  to go for room;
- when the gateway could not note a request. That is a fault of its own,
  which it counts in `not_counted`. The request was answered all the same.

"Nobody asked" can only be read from a complete answer. A program that
decides on this list treats `complete: false` as not known.

### What it does not say, and what it costs

- It says who asked the gateway. Who asked the controller another way is
  not in it: the teach pendant, the controller's own web page, a program
  that talks to the controller and not to the gateway.
- A page that lost its connection holds no stream until it is back. The
  list says what is open, not what is on a screen.
- It counts what reaches the gateway's own routes. A layer that a mounted
  page puts in front of them can answer first, as the console does when it
  sends a browser from `/` to `/console/`; that answer is not counted.
- Noting a request added about 0.02 ms to it on the machine this was
  measured on, a build machine and not a cell's computer. A request waits
  for nothing in it but a lock that is held for one copy of the notes while
  an answer like the one above is put together: 0.07 ms at the median and
  0.2 ms at the longest of 30, with all 20 000 kept. The
  [stop](control-and-safety.md#its-place-in-the-queue) passes through it
  like every other request, and is counted like one.

This ran on the simulator and in a real browser. It has not run at a cell.

## `GET /api/v1/system/support-bundle` — one zip for a bug report

When something goes wrong at a cell, download this and attach it to the
report:

```bash
curl -OJ http://localhost:8000/api/v1/system/support-bundle
```

The zip holds this gateway's own answers to its read-only routes (health,
version, firmware, support, profile, robot status, telemetry layout, errors,
faults and the list of kept controller logs), the configuration, and the last
500 lines of the audit log. `MANIFEST.json` lists each file with the status it
got; a route this firmware or build lacks is noted there instead of failing
the download.

Passwords, tokens and keys in the configuration and the audit log are struck
out. Serial numbers and IP addresses are kept, because they help find the
fault; look the zip over before you post it in public. Nothing is written to
the controller.
