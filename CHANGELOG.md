# Changelog

## [Unreleased]

### Added

- **Robot software 4.0.3 is in the firmware table.** Fairino's SDKs for
  robot software 4.0.3 are of 24 Dec 2026 (Python 2.3.3 and C++ 2.4.3),
  and the release watch opened an issue for the release. The call table is
  regenerated from the tags of the Python SDK: every earlier release comes
  out as it was, and 4.0.3 adds fourteen calls for a polishing head and
  changes the shape of none. The gateway sends none of the fourteen.

  A controller that reports 4.0.3 was `unlisted` until now. A call that
  can move the arm and whose shape has changed between releases before,
  `MoveL` for one, was refused there unless
  `robot.trust_unlisted_firmware` was set. The release is `documented`
  now, and such a call is sent in the shape Fairino's SDK for 4.0.3 sends
  it, which is the shape of 4.0.2. `GET /system/updates` gives
  `newest_known` as 4.0.3, and the upgrade target stays 3.9.8: no arm
  here has run 4.0.3.

  What is known of 4.0.3 comes from the two SDKs and nothing else.
  Fairino's change log ended at 4.0.2 when it was read on 1 Jan 2027, so
  the release has no date in the table, and what the controller itself
  changes is not known. In both SDKs the status data is that of 4.0.2: the
  CNDE fields and their types, the status structure and the error codes.
  Eight of the fourteen calls carry the names of Lua functions that the
  manual lists under "Grinding equipment" and that compiled on an FR5 on
  3.8.5.1. Whether a controller before 4.0.3 answers them over XML-RPC is
  not known ([firmware support](docs/firmware-support.md)).

  The release watch reports the change log's entry for such a release
  once it is there. It passed over every release the table already had,
  so an entry written from the SDK alone would never have been held
  against the change log. A release the table describes without a date is
  now reported when the change log lists it, with the entry and what is
  left to do.

  The same read of the change log gave the dates of 3.7.6, 3.7.8 and
  3.8.0, which the table did not have, and `GET /system/support` gives
  `reviewed` as 2027-01-01.

- **A setting for which requests get a line in the log:
  `server.access_log`.** The web server writes a line for every request
  it answers. Programs and pages read the gateway all the time: one
  console page left open on Operate while it held control caused 36
  request lines in 30 seconds on the simulator, all of them reads and
  lease keep-alives that went well, which is about 100,000 lines a day. A
  journal has a size, and these lines fill it. On an FR20 cell the journal
  reached back less than ten hours when it was read on 1 Jan 2027, by the
  site's notes because of the request lines. Whether the gateway had
  written anything the evening before, when a device's feed was lost,
  could not be read there any more.

  `all`, which is what a gateway does unless told: every request, as
  before. `changes`: a request that can change something (every method
  but GET, HEAD and OPTIONS) and a request that was refused or failed
  (every answer from 400 up); the keep-alive of a control lease gets none
  while it goes well. `off`: none. The lines of a start, the gateway's
  own lines (a status connection that ended, why a request was refused or
  failed, the watchdog's stop) and the server's line for a WebSocket that
  opens are written whichever it is. With `changes` the same page caused
  no request line in those 30 seconds, with the simulator's controller
  there and with it taken away, and none in a walk through all 21 pages.
  The same walk with the controller away caused four: the reads that were
  answered `503`.
  ([The log](docs/reference-and-deployment.md#the-log))

  `all` stays the default because the lines are read by programs too. At
  that cell a program of the site's own reads them, to see whether
  anything else is asking the gateway. With no line for a read it would
  find nothing and take that for quiet. A site sets `changes` once it
  knows that no program of its own reads these lines.

  **On an update** nothing changes in what is written. `fws --check` and
  the lines of a start have one more line, `access_log`, after `mqtt`.
  `fws --print-config` has one more setting under `server`, and
  `GET /api/v1/system/health` has `config.access_log`. The lines of a
  start go out before the server takes over: where the output is a pipe
  they stood in a buffer until a request line flushed it, and with
  `changes` or `off` that line may not come. No route, answer or status
  changes. Run on the simulator only.

- **The gateway says who asked it what.** One gateway has several clients,
  and a client that is about to start something may have to know that
  nobody else is asking. The only record of that was the web server's log:
  a line for each request, with an address and a path, for as far back as
  the computer's journal reaches. `GET /system/clients?window_s=60` answers
  it: for the last `window_s` seconds (300 at most; more is refused with
  422 and not cut), each client with the routes it asked, how often, how
  long ago and with what status, and everything the gateway is serving at
  this moment, a stream that was opened hours ago included. A request is
  in that list until its answer is complete, so a client that has its
  answer and asks again at once does not find its last request there.

  A client is known by its address, by the label of its API key and by a
  name it gives itself: the header `X-FWS-Client`, or from a browser, which
  can set no header on a WebSocket, the subprotocol `fws.client.<name>`.
  The name is a label and no right. Nothing is allowed or refused for it, a
  client without one is listed as unnamed, and one that is not 1 to 64 of
  `A-Z a-z 0-9 . _ -` is not taken and counted. The console names itself
  `fws-console`, the MCP server `fws-mcp` and the ROS 2 bridge
  `fairino_fws_bridge`; the Python client takes `name=` and has
  `clients()`.

  Of a request the gateway keeps its route as the API description writes
  it (`/programs/{name}`, never the path that was asked), of its query the
  names the route declares, with a value only where it is `true` or
  `false`, and the status it was answered. No body, no other header and no
  other value. A request that was refused for its key, or by a read-only
  gateway, is counted without a route, because it is refused before one is
  looked for.

  An answer says how far back it reaches. `complete` is false after a
  start until the gateway has run for as long as the window, when more
  than 20 000 requests arrived in the 300 s that are kept, and when a
  request could not be noted. "Nobody asked" is only read from a complete
  answer.

  Every request passes the layer that notes it, a stop too, and is counted
  there like any other. It waits for nothing in it but a lock, which an
  answer holds for one copy of the notes. Measured on a build machine, not
  on a cell's computer: about 0.02 ms added to a request, and the lock
  held for 0.07 ms at the median and 0.2 ms at the longest of 30 answers
  over 20 000 notes. An arrival lets at most 64 old notes go, so that no
  request does that work for a quiet hour before it. An error in the
  noting is counted and the request is answered as it would have been,
  and the time at which a request is asked is still read before anything
  else.

  The address is the one the web server reports. For a request from the
  gateway's own computer that carries `X-Forwarded-For` that is the address
  the header says (uvicorn's default), so a program there can be listed
  under any address, as it can under any name. Ran on the simulator, and
  the console's part in a real browser. It has not run at a cell.
  See [who is asking](docs/events-and-observability.md#get-apiv1systemclients-who-is-asking).

- **A sander's feed that is lost says so.** The live values of a sander on
  the network come over one connection to its box. When the network ended
  it, or the box sent nothing on it for five seconds, `live.feed` in
  `GET /sanding/sander` read `feed lost: ...` and the gateway connected
  again by itself. That was all: the log had no line of it and the event
  stream no event. On a cell with an OnRobot Sander a feed read "lost" on
  the day after, and nothing said since when.

  Now the log has one line when the feed is lost, with for how long
  messages had come, how many, and the reason, and one more when messages
  come again, with how long the feed stood still. The tries to come back
  write nothing. `live` counts the losses (`feed_losses`) and keeps the
  last one (`feed_last_loss`: its number, when, the reason, `lasted_s`,
  `messages` and `stood_still_s`), and the event stream has
  `sander.feed_lost` and `sander.feed_back`. A feed that has not come up
  since the gateway made its link, as with a box that is off when the
  gateway starts, is no loss: the log says it once, and once more when the
  feed comes. Of a feed that comes and goes, six losses within an hour are
  written and published, each with its end. The state counts the rest, and
  one line and the event `sander.feed_unsteady` say that they are left
  out, once an hour at most: the gateway keeps every event on disk.

  A gateway that shuts down now closes its link to the box. Until now the
  link, and the thread that reads its feed, outlived the run that made
  them. That matters to a process that runs more than one gateway, a test
  suite for example: the box of one run going away would have been written
  into the log, and onto the event stream, of the next.

  Two things in what `live.feed` says changed on the way. A network error
  that has no text reads as its kind, `feed lost: TimeoutError`; it read
  `feed lost: ` with nothing behind it. And the reason is one line of at
  most 280 characters, as that of a `feed error` already was.

  Not covered: a connection that stays and carries no message of the
  sander is no loss, and `live.feed` reads `connected` then. Whether the
  values are current is what `live.fresh` and `live.age_s` say. Nothing is
  sent to a sander or to a controller for any of this. Run on the
  simulator only, with the stand-in for the box.

### Fixed

- **A console page that is loaded again keeps its control.** A page in
  control holds a lease and renews it every ten seconds. A lease that
  nobody renews lapses after thirty, and the gateway then runs its stop:
  the lease is the dead-man of what the page drives. A page that was
  loaded again knew nothing of the lease it had held, because the token
  lived in the page's memory and every load made itself a new name. Its
  card read "Held by another client" with the name the page had just had,
  Take control was refused, and the old page's lease ran out. On the
  simulator, in Chromium, a program that was running when the page in
  control was loaded again was stopped by the watchdog about 31 s later
  (`watchdog.stop`, "lease expired without renewal"). Not seen on an arm.

  The tab keeps the lease now, where a browser keeps things for one tab
  over a reload (`sessionStorage`): its name, and the token while the page
  is in control. A page that goes says so there, and the page that comes
  next in the tab asks the gateway once whether that lease still stands,
  with the heartbeat the page before it would have sent next. Where it
  stands, the page is in control again with no press, under the same name
  and with the same lease, and its activity list says so. In the same look
  on the simulator the program was still running 41 s after the reload,
  and the gateway had control on record as taken once. Where the gateway
  no longer has the lease, the page says so and takes no control by
  itself: Take control is a person's press. Where the question got no
  answer, the page says what follows from that, and Take control then puts
  a new lease in the place of the old one, which stops nothing. The
  gateway has always let a client that asks again under its own name do
  that, and the docs say so now
  ([a client that comes back](docs/control-and-safety.md#a-client-that-comes-back)).

  What a lapse does has not changed, and nothing gives control back when a
  page goes away: a tab that is closed, or a page that does not come back,
  renews nothing, and the gateway stops what it drove as before. A second
  tab has a name and a store of its own and is not in control. Neither is
  a copy of a tab, which a browser gives a copy of what the first tab
  keeps: without the word that its page went, nothing is taken up, and the
  copy makes itself a name. The same holds for a tab whose page died
  without a word ([docs](docs/console.md#a-page-that-is-loaded-again)).

  For a page that is built from the console's modules: `Lease` in `api.js`
  takes `keep`, a tab's store (`tabStore()`), and has `resume()`,
  `leaving()` and `back()`. The page calls `leaving()` on `pagehide` and
  `back()` on `pageshow`, as `main.js` does. Without `keep` nothing is
  kept, and such a page is as it was. Run on the simulator only.

- **A renewal of a lease that fails is tried again, and a lease that was
  lost is not given back.** The Python client renews its lease at a third of
  the lease's time, "so two consecutive failed renewals still leave
  headroom", and never used that room. The first renewal that failed, for
  whatever reason, ended the thread that renews. Nothing was tried again,
  the lease ran out, and the gateway stopped what the client drove, over
  one answer that did not come. On the simulator, with a lease of 6 s whose
  renewal at 2 s failed once while the gateway was there all along, the
  program was stopped when the lease ran out. Now a renewal that fails is
  tried again after a fifteenth of the lease's time, and no sooner than
  half a second, for as long as the lease stands: until the time the
  gateway last gave it (`expires_in_s`), counted from the moment that
  request was sent. A renewal waits for its answer no longer than a period
  and no longer than the lease has left. It waited as long as the client
  waits for any answer, 15 s unless set, which outlasts a short lease. Only
  `404`, the gateway's word that it has no such lease, ends a lease before
  its time is over.

  And the error said what was not so. After the failed renewal the next
  command raised `LeaseLost`, "the gateway's watchdog stops motion". An
  exception leaves the `with fws.control()` block, as it does in the example
  in the docs, and the block released the lease on its way out wherever the
  gateway could be reached. A release is a goodbye, and the gateway stops
  nothing after one: on the simulator the program ran on with nobody in
  control and no stop on record. Now a lease that the client has given up as
  lost is not released, on the way out of the block or by `close()`. It runs
  out, and the gateway stops what the block drove. `LeaseLost` says which of
  the two ended the lease, what the gateway does about it, what the client
  cannot tell (after a `404` from a gateway that was restarted: whether
  anything was stopped), and that the command was not sent. It said "do not
  assume this command arrived" of a command that had not been sent.

  **For a script, on an update.** `LeaseLost` comes later than it did, or
  not at all: after a renewal that failed, commands are sent for as long
  as the lease stands. After `LeaseLost` the gateway may still have the
  lease until it runs out. Asking for control again under the same
  `client_id` takes its place at once, and nothing is stopped then: the
  script is in control again. Under another name the answer is `423`
  until the lease has run out.

  It has been so since the client was written. It was found by reading
  the code and is not known to have happened at a cell. What is left:
  where the renewals arrive and only their answers are lost, the client
  gives the lease up when its time is over while the gateway still has it,
  and the gateway stops the program up to one more lease time later. And
  an error of any other kind that leaves the block still releases the
  lease, as leaving the block always has, so a program that the block
  started runs on.
  [Control and safety](docs/control-and-safety.md#when-a-renewal-fails)
  says what a client in any language does when a renewal fails. Run on
  the simulator only.

- **A renewal of the console page's control that fails is tried again.** A
  page in control holds a lease of thirty seconds and renews it every ten,
  "so two consecutive failures still leave a whole interval of headroom",
  as its code said. It never used that room. The first renewal that
  failed, for whatever reason, ended the renewing: the page dropped its
  token, and its card read "Control LOST" and "the gateway watchdog stops
  motion", then within three seconds "Observing, no control held" over a
  lease that still stood. When that lease ran out, the gateway ran its
  stop. On the simulator, in Chromium, with the gateway there all along, a
  program that was running when one renewal did not arrive was stopped by
  the watchdog 30.7 s after control was taken (`watchdog.stop`, "lease
  expired without renewal", no renewal on record). Not seen on an arm. The
  console has done so since its first version of 12 Aug 2026.

  Now a renewal that fails is tried again two seconds later, and again,
  for as long as the lease stands: until the time the gateway last gave it
  (`expires_in_s`), counted from the moment that request was sent. The
  page is in control all the while and its controls work. The card reads
  "renewal failed · trying again" with the seconds the lease still stands,
  the activity list has the first failure, and a second in a row raises a
  card over the page. In the same look on the simulator the renewal that
  did not arrive at 10.2 s was sent again at 12.2 s, and the program was
  still running when the look ended 50 s after control was taken, with no
  stop on record. A renewal waits for its answer no longer than a period
  and no longer than the lease has left, where it had the 15 s of any
  request, and one is on its way at a time.

  Control is lost when the gateway says that it has no such lease (404),
  or when the lease's time is over and no renewal succeeded. The page says
  which, and of the arm only what it knows. Where none succeeded it does
  not know that the gateway is running, and a gateway that is down stops
  nothing. Nor does it know that the lease has run out: a renewal whose
  answer was lost on the way back has renewed it at the gateway. The card
  said "the gateway watchdog stops motion" for every loss. A page that was
  not running (hidden tab, locked screen, sleeping computer) is told so as
  before, now where its renewal went out seconds late and after the
  lease's time. By the time since the last good answer alone, every lease
  that ran out while renewals were tried again read as a page that slept.

  A page that is not in control while the gateway still has a lease under
  its name says so on its card: "Control running out", with the seconds
  until the gateway runs its stop, by the gateway's own word. That is so
  after a page was loaded again and its question got no answer, after the
  answers to its renewals were lost, and where what it sent to give
  control back did not arrive. The card read "Observing, no control held"
  over each of these, and the lease ran out under it. The page takes
  nothing by itself: Take control puts a new lease in the place of that
  one, which stops nothing
  ([docs](docs/console.md#a-renewal-that-fails)).

  Nothing changes at the gateway: what a lapse does, what a break does and
  what a lease is required for are as they were. For a page that is built
  from the console's modules: `Lease` in `api.js` keeps `onChange` with
  its three words and has `onDoubt(error)` for a renewal that is tried
  again (`error.tries`, `error.until`), `until`, and on a loss
  `error.ended` ('gone' or 'late'). A page that sets no `onDoubt` is told
  as before and gets the retries. Run on the simulator only.

- **The console says when a stop did not do all of its work.** When the
  control of a client that held motion or a program runs out, the gateway
  runs its stop by itself and tells every open console, and the page's red
  card read "Watchdog STOPPED the arm" whatever that stop had done. Seen on
  the simulator with a controller that refused `ProgramStop`, `ImmStopJOG`
  and `StopMotion`: the gateway's record said `ok` false and named the
  three, the program ran on with nobody in control, and the card said that
  the arm was stopped. With the arm at rest the same event was the notice
  for a closed tab, "the arm was already still", gone after six seconds.
  The card now reads what the event says of the stop. Where part of it
  failed, it is a red card that stays in every case, it names what failed
  and what the page had read of the arm, and it does not say that the arm
  was stopped: "Control held by a-script ran out. The gateway ran its stop,
  but part of it failed (ProgramStop, ImmStopJOG, StopMotion). The arm was
  moving or a program was running. Check the robot; use the pendant or the
  E-stop if it still moves." The activity list has the same.

  Both that card and the page's own Stop now read the readback of the safe
  outputs too (`outputs_confirmed`). An output that reads away from its
  safe value after a stop is named with what it reads, on a red card that
  stays: "an output is not at its safe value after it (spray gun reads 1,
  safe value 0)". Until this the page's own Stop, with such an output and
  the arm at rest, wrote "standstill confirmed by telemetry" into the
  activity list and showed no card. An output that could not be read back
  is neither safe nor unsafe, and nothing is said of it.

  The two buttons that stop a program, on Programs and on Develop, read
  their answer as well. `POST /execution/stop` answers 200 whatever became
  of its `ProgramStop` and `StopMotion`, with each in `results`, and both
  buttons wrote "stop" for any answer. Seen on the simulator with a
  controller that refused both calls: "stop" in the activity list, no
  card, and the program ran on. A call that failed is now a red card that
  stays: "Program stop was sent, but part of it failed (ProgramStop,
  StopMotion). Check the robot; use the pendant or the E-stop if it still
  moves." A program stop that got no answer from the gateway is one too;
  it was a notice that passes on Programs, and on Develop a line in the
  output list and nothing else.

  What the gateway does has not changed: it runs that stop once for a
  control that ran out, and its records, its event and its answers said
  all of this before. A stop that went through reads as it did. The words
  are in a module of their own, `stopsaid.js`, which the tests run without
  a page ([the console](docs/console.md#after-a-stop)). Run on the
  simulator only; none of these faults was seen on an arm.
- **The Stop on the console's Develop page needs no control.** The button
  beside Run in the workbench asks for `POST /execution/stop`, which needs
  no control, as the Stop on Programs does. It was marked as a command of
  the page all the same, so it was greyed out on a page that was not in
  control and while another command of the page was on its way. Seen on
  the simulator: with another client's program running, a press on a page
  that only watched sent nothing. The Stop at the top right was there all
  the while. The mark is gone, and a test holds both buttons to it.

- **A lease that ran out gets its stop, also when another client takes
  its place first.** The watchdog looks about once a second. A
  `POST /api/v1/control` that came after a lease had run out and before
  that look wrote the new lease over the old one, and the watchdog then
  found nothing that had run out: no stop was issued, the program of the
  client that had gone away ran on under the next client's name, the safe
  outputs stayed as they were, and the audit trail had no `watchdog.stop`.
  The request now runs that stop first and is granted after it. The stop
  is in the audit trail before the new holder's `control.acquire`, the
  request takes as long as the stop routine does, and the time of the new
  lease starts after it. A client that comes back under its own
  `client_id` after its lease ran out gets the stop as well; coming back
  while the lease is live replaces it without one, as before. A request
  for other domains does not wait for a stop that is not in its way.

  The same at a clean shutdown. A lease that ran out in the second before
  it is not held any more, so the shutdown's own stop did not see it, and
  it got its stop only if the watchdog happened to look before the gateway
  was gone. The watchdog now looks one last time during shutdown, whatever
  `[safety] stop_on_shutdown` says.

  Three things are as they were. A heartbeat that is late, but arrives
  before the watchdog or a request for control has looked, still renews
  the lease, and a release then is a release. Once the watchdog has taken
  a lease out, a request for its domains is granted at once while that
  stop is still on its way, so the stop can reach what the new holder has
  just started. And a stop of the watchdog that is on its way when the
  gateway exits is not waited for.

  Simulator only. With a client that asked for control ten times a second,
  the program of the client that had gone away still ran three seconds
  later in 19 of 19 tries before this change, and was stopped before the
  next client had control in 15 of 15 after it. A gateway that was told to
  end 0.02 s after a client's lease had run out issued no stop in 8 of 8
  tries before, and the watchdog's stop in 8 of 8 after. Not seen on a
  robot. See
  [A request for control and a lease that ran out](docs/control-and-safety.md#a-request-for-control-and-a-lease-that-ran-out)
  and [When the gateway itself goes away](docs/control-and-safety.md#when-the-gateway-itself-goes-away).

## [0.1.1] — 2027-01-02

0.1.0 and fixes for what was seen on an arm with it and with the alphas
before it. The section of 0.1.0 names four of them under "Known" as merged
and not yet run on an arm: a request to the controller is not held back
for an acknowledgement, a question of the path check that got no answer
is no finding, the gateway says when its status connection ends, and a
start whose answer was lost says whether the program runs. Beside them:
what an HTTP error answer of the controller held is kept, a sander is
called stopped only when its speed reads 0, the feed of a sander on the
network goes on after an error that is not the network's, and a field
note on the program line.

By the table in [VERSIONING.md](VERSIONING.md) nothing in this release
is a breaking change to the API, and no setting is new, renamed or gone.
A fix can still change what a failure answers. "Upgrading" below lists
what does.

### Run on an arm

The entries below were written before this release had run on an arm.
Each says what its change was run on then, which is the simulator, and
what was seen on an arm before it.

This release has been the gateway of one cell since 1 Jan 2027: an FR20
on robot software 3.9.8, with an OnRobot Sander.

**At the install**, with the arm at rest and no program running, five
reads of the gateway were timed three times each just before it and just
after it. They took 0.39 to 0.64 s with 0.1.0a29 and 0.012 to 0.052 s
with this release, and one `POST /api/v1/programs/{name}/validate` took
1.176 s before and 0.362 s after, with the same answer. So the first fix
below, a request that is not held back for an acknowledgement, was seen
at work on that arm. In the ten minutes after the install
`controller_http_errors` read 0 in ten reads,
`status_connection_last_loss` read `null`, and the log had no traceback.

**The sander's feed came back by itself.** At the install it read `feed
lost: timed out`: the sander's box had not answered since 31 Dec 2026. On
2 Jan 2027 the state read `feed lost: [Errno 111] Connection refused`
and, 5 s later, connected, stopped and at rest at 0 rpm, with no restart
of the gateway and no command. That is the feed trying again by itself,
which 0.1.0 did as well.

**On 2 Jan 2027 one program was uploaded, loaded and started** through
this release, and ran to its end in 1537 s with no fault. What was read
in that run:

- The start was answered `200` after 0.93 s, with `running` and
  `seen_running` true and with neither `start_answered` nor `note`: its
  own answer was not lost. Four starts through 0.1.0a29 on that arm had
  been answered after 2.2 to 2.4 s. The upload and the load took about
  0.95 s together, with taking control and giving it back for them.
  Nothing was timed call by call in this run.
- The sander's "on" was answered after 0.19 s and its "off" after 0.12 s,
  both `confirmed`; with 0.1.0a29 they had been answered after 0.07 to
  0.17 s and 0.07 to 0.12 s. That "off" read `at_rest` false at 1 rpm,
  and two reads about 1.5 s later read 0 rpm.
- After the run `controller_http_errors` counted 0 and
  `status_connection_last_loss` was `null`: the controller had answered
  no call with an HTTP error, and the status connection had not ended.
- The global speed had been set to 100 through the gateway before the
  run, and `GET /api/v1/robot/speed` then read `known` true and `agrees`
  true.
- In the gateway's own log of the half hour around the run every request
  was answered `200`, `201` or `204`, or was a WebSocket. None was
  answered with a `4xx` or a `5xx`, and the log has no traceback.

That is one run, and the controller made no error in it. So these have
still run on the simulator only: a start whose answer is lost, with both
of its outcomes; a path check that gets no answer to a question; a status
connection that ends, and the new connection at once; what is kept of an
HTTP error answer; and a sander's feed after an error that is not the
network's. The code of 0.1.0 had been the gateway of that cell since
31 Dec 2026, and the section of 0.1.0 says what ran through it there.

### Added
- **What an HTTP error answer of the controller held is kept.** The
  controller's own server has answered calls with `HTTP 408 Request
  Timeout` on an FR20 on robot software 3.9.8: a program load and the read
  after it, a load right after an upload, and on 28 Dec 2026 one
  `GetJointSoftLimitDeg`, one `GetInverseKin` and one `ProgramRun`. Why is
  not known, and of each answer the gateway kept the status line and
  nothing else: not what that server calls itself, not what it sent with
  the status, not how long it took to. For the next one it keeps the call,
  the status, the seconds from the moment the call had the link, the
  headers and the first 400 bytes of the body. The journal has one line
  for each,
  `[robot] the controller answered a call with an HTTP error: {...}`, with
  the answer as JSON, so that it is one line whatever the answer held;
  after 50 lines the rest are counted only. The event stream has
  `driver.http_error` with the same fields, and `GET /system/health` has
  `controller_http_errors`: how many, how many with each status, and the
  call, status and time of the last. Health is read without a key and does
  not say what the answer held.

  Nothing more is read from the controller for this. The library read the
  body of such an answer where the answer says how long it is, and threw it
  away; the beginning of that is kept now. A call takes as long as it took
  and its caller is told what it was told, a stop's too. This does not say
  why such an answer comes, and nothing is asked a second time because of
  one.

  `FakeController.answer_with_http(..., body=b"...")` sends a body behind
  the status. What a controller sends there is not on record, so a body in
  a test is made up. Run on the simulator only.
- **Field note: a program line of 0 is not the end of a program.** On an
  FR20 the line in the status stream (`status.prog_cur_line`, the
  controller's `line_number` over CNDE) read 0 in the middle of programs
  that ran or stood at a pause: 2942 times in 34 recordings of 18 to 25
  Dec 2026, for under 0.4 s in about two thirds of them and for 5 s or
  longer in one of ten. On 29 Dec 2026 it went to 0 under a program that
  stood at its own pause, and the client that had started the program
  stopped it 0.19 s later. What makes the controller send 0 is not known.
  The note says what was counted, what was not looked at, and to go by
  the program state ([Field notes](docs/field-notes.md)). Nothing in the
  gateway changes: it hands the line on as it comes and decides nothing
  on it.

### Changed
- A program start whose answer was lost says whether the program runs. On
  an FR20 on robot software 3.9.8 (28 Dec 2026, seen once) the controller's
  own server answered a `ProgramRun`, sent a few seconds after a load that
  it had answered, with `HTTP 408 Request Timeout`. The gateway answered
  `502` with "ProgramRun: ProgramRun: the answer could not be read (HTTP
  408 Request Timeout). It is not known whether the controller carried it
  out." The program did not run, and the same start was taken about ten
  minutes later. Whoever had asked for the start was left to find out
  whether the arm moves.

  Now the gateway looks for the program as it does after a start that was
  answered, for the same 1.5 s. Seen running or paused, the program runs,
  whatever became of the answer: the start is answered `200` as any start
  is, with `start_answered: false` and a `note` that says so. Not seen
  running, the answer is `503`: "...In the 1.5 s after it the program was
  not seen running: the controller reports it as stopped. Whether the
  controller starts it later is not known. The start was not sent again.
  Read GET /api/v1/execution before another start." Where the program's
  state cannot be read either, it says that, and to treat the arm as
  moving until `GET /api/v1/execution` says what the program is doing. The
  start is not sent a second time: a command is sent once. This holds for
  `POST /execution/run` and `POST /programs/{name}/select`, and for the
  start that a replay makes and that a go-to makes for a move of a degree
  or more.

  **For a client, on an update.** A start that was not answered, or whose
  answer could not be read, answers `503` where it answered `502`, also
  for a client that takes `seen_running: false` for an answer: a start
  that was answered and not seen running may have finished at once, and
  one that was not answered may not have been taken at all. A start that
  was not sent (no connection, the driver busy, the controller taken for
  unreachable) answers `503` as well. So does a start that nobody looks
  for afterwards (switching force control off, a go-to of less than a
  degree), which keeps "It is not known whether the controller carried it
  out." A start the controller refuses is `502` as before. The call's
  name stands once in each of these messages; it stood twice. The answer
  to a start has two more keys, `start_answered` and `note`, and only
  where the start's own answer was lost and the program was seen running.
  Every start of `run` and `select` that fails leaves a line
  `execution.run_failed` in the audit log, with the status and the words
  it was answered with, and the line `execution.run` carries `answer_lost`
  where the start's own answer was lost. One read follows where none did:
  after a start that went out and was not answered, `GetProgramState`, as
  after every start that was answered, for 1.5 s, each with at most 2 s
  for its turn on the link and 2 s for the answer. A stop ends one that is
  on the wire. The console shows the `503` as any refusal, and does not
  show the `note` yet. All of this was run on the simulator only; what was
  seen on an arm is the one start above.

### Fixed
- A request to the controller is not held back for an acknowledgement.
  `http.client` writes a request in two parts, the header and then the
  body, and a socket without `TCP_NODELAY` keeps the second until the peer
  has acknowledged the first. The standard library sets the option when it
  connects. The driver's connection has connected by itself since 0.1.0a15,
  for the short connect timeout, and left the option out. Against a test
  server that acknowledges after 40 ms, a call took 44 ms that way; it takes
  1 ms now, as it does through Python's own transport. A stop's commands
  are sent the same way, so they waited too. On an FR20 on robot software
  3.9.8 (28 Dec 2026, gateway 0.1.0a25) every call through the gateway took
  about 0.2 s, whatever it asked: one read 0.21 to 0.28 s, routes that make
  two calls about 0.4 s, routes that make three about 0.6 s, and a path
  check of 94 targets about 22 s. When this entry was written no call had
  been timed on an arm with the option set. Since then five reads on that
  arm took 0.012 to 0.052 s with it, where they had taken 0.39 to 0.64 s
  a few minutes before ("Run on an arm" above). The simulator
  acknowledges at once, so no test showed the wait; its docstring says so
  now, and the new tests have a server that acknowledges late. What the
  gateway sends is the same, byte for byte. Only the moment at which the
  body of a request leaves has changed.
- A question of the path check that got no answer is no longer taken for a
  finding. The check asks the controller for inverse kinematics of every
  move that goes to its pose and for forward kinematics of every joint
  move. A question that was lost made a pose "unreachable: no
  inverse-kinematics solution", which refused a start with `409` and the
  advice to resend with `skip_validation`. For a joint move it left the
  line unchecked, which refuses no start, with its joints not held to the
  floor: on the simulator such a start went out. Now the check ends at
  that question.
  `POST /api/v1/programs/{name}/validate` answers `503` and gives no
  report, `POST /api/v1/execution/run` answers `503` and says that the
  program was not started, `POST /api/v1/release/programs/{name}/check`
  answers `503` and puts nothing on record, and a go-to answers `503` and
  says that the move was not started. A start whose check could not be made
  because the program's text was not read back (`502`) says "was NOT
  started" as well, where it said "cannot validate". Where a stop has run
  since the start was asked for, the start is answered as a command that a
  stop overtook (`409`, `overtaken_by_stop`). The gateway asks no question
  a second time by itself. What the controller answers is a finding as
  before: a pose it has no solution for fails. Seen on an FR20 on robot
  software 3.9.8 (28 Dec 2026, gateway 0.1.0a25): 2 of 94 targets of a
  program were failed at a start, one after the controller had answered
  the question with `HTTP 408 Request Timeout`, the other after the
  gateway had ended the read itself for a stop. The same program passed
  all 94 twice about ten minutes later. Run on the simulator only.
- The gateway says when its status connection ends, and a CNDE feed is
  back sooner. On an FR20 on robot software 3.9.8 the status stream stood
  still for 3.09 s right after a program start, in 2 of 15 starts on
  28 Dec 2026 (gateway 0.1.0a25 and 0.1.0a28), and the log had no line of
  it. The CNDE reader takes a feed that is silent for a second as ended,
  and it then waited two seconds before it connected again. With the time
  a new connection takes, that fits the 3.09 s.
  - When a connection that carried frames ends and nobody asked for that,
    both readers, of CNDE and of the 8083 frame, write a warning with the
    reason, and a second one when frames come again, with how long the
    stream stood still. `GET /api/v1/system/health` keeps the last such
    loss as `status_connection_last_loss`
    ([docs](docs/events-and-observability.md#when-the-status-connection-ends)),
    and every frame of `/ws/state` carries it as `last_loss`.
    A connection that carried no frame is no loss.
  - After a CNDE connection that had lasted two seconds, the next attempt
    is made at once. If the controller has not accepted it two seconds
    after the loss, it is given up and the next attempt is made then,
    which is when the first one was made before. So the gateway asks no
    later than it did. On the simulator, in five runs each, a feed that
    went silent was back after 1.04 to 1.05 s where it took 3.04 to
    3.05 s, and one that the controller closed after 0.05 s where it took
    2.05 s.
  - The reader of the 8083 frame keeps its wait of two seconds: that port
    serves one client.

  After a new status connection the speed is "not known" as before:
  nothing in the stream says that the controller did not restart.
  `stream_error`, in health and in the robot's status, reads
  `ConnectionError: no data for 1 s` for a CNDE feed that went silent,
  where it read `TimeoutError: timed out`, and the same for the 8083
  frame with 5 s. Whether the feed of that FR20 was silent or closed,
  why, and whether that controller takes a new connection at once are not
  known: the log will say the first the next time, and the attempt at
  once has run on the simulator only.
- A sander that is switched off is called stopped only when its speed
  reads 0. On a cell with an OnRobot Sander that had run at its set speed
  of 4000 rpm with the pad in the air, the answers to two "off"s came
  0.07 s after the request and read `confirmed` true, `stopped` true and
  `ramping` false while `current_rpm` read 1939 (28 Dec 2026, 0.1.0a28)
  and 3689 (31 Dec 2026, 0.1.0a29). A recording with a reading every 0.2 s
  read 14 and 33 rpm 0.3 s after those "off"s and 0 rpm 0.5 s after them.
  So the feed's `motor_stopped` is the box's word that it took the stop,
  and no pad that stands. The gateway, the console's sander card and the
  gateway's sanding page all went by that flag: for such an answer the
  card shows a green "stopped" and the toast "Sander is stopped." That
  was reproduced on the simulator. What the card showed on that cell was
  not recorded.
  - `at_rest` is new, and it is `true` only while the feed is fresh, says
    stopped and reads 0 rpm. It is `false` while the feed says that the
    sander runs or reads a speed, and `null` where that cannot be told: a
    feed that does not answer, a message without a speed, and every sander
    on an output, which cannot be read back. It is in `live` and in `state`
    of `GET /api/v1/sanding/sander`, in the answer to `POST
    /api/v1/sanding/sander/off` and in that "off"'s line of the audit log,
    with the speed that was read
    ([docs](docs/sanding.md#switched-off-is-not-at-rest)).
  - The console's card reads "stopped" only for a sander at rest, "OFF,
    STILL TURNING" with the speed until then, and "off, speed not read"
    where the speed cannot be read. After Stop it says which of these it
    was, and while the pad turns it asks every second. The gateway's
    sanding page does the same. After Start the card says "Sander is on,
    set to 4,000 rpm." where it said "Sander is running at 4,000 rpm.":
    the answer to an "on" on that cell read 0 rpm and ramping, and 3996 to
    4001 rpm eleven seconds later (28 Dec 2026).
    Where a gateway gives no `at_rest`, as every release before this one,
    the card works it out from `stopped` and `current_rpm` by the same
    rule: the console's modules are plain files, and a page that carries
    the card and talks to such a gateway then reads the same.
  - The stand-in for the box (`fws.testing.FakeSanderBox`) says stopped
    from the stop on and lets its speed fall for `run_down_s`, as the real
    feed did. It said stopped only at 0 rpm, which is why no test saw this.

  **For a client, on an update.** Nothing that was answered changes:
  `state.value` "off", `live.stopped` and `confirmed` say what they said,
  and the "off" is answered as fast as before. It does not wait for the
  pad. A client that needs the pad to stand asks `GET
  /api/v1/sanding/sander` until `state.at_rest` is `true`. `state` has one
  more key, also for a sander on an output, where it is `null`.

  `at_rest` is what the sander's own feed reads and no safety function: it
  keeps nobody from the pad. How long a pad turns that is pressed on work,
  or that ran at another speed, was not measured. When this entry was
  written the change had run on the simulator only, and no sander had been
  switched for it. "Run on an arm" above has the one "off" of a real
  sander that was read through it since.
- The feed of a sander on the network goes on after an error that is not
  the network's, and says it. The live values of an OnRobot Sander are read
  on a thread of their own. A lost connection, a refused one and a silent
  box were said in `live.feed` (`feed lost: ...`), and the feed was tried
  again. An error of any other kind ended that thread. Nothing took the
  feed up again before the gateway was restarted, and `live.feed` kept
  what it had said last, so a start stayed refused with no reason, or
  with an old one. Two shapes of a message did that, a `devices` that is
  a number or `true`, and so did a frame nested deeper than the JSON
  reader goes. Such messages and frames are passed over now. Any other
  error is said as `feed error: ...` in `live.feed`, in one line of at
  most 300 characters, and the feed is taken up again like a lost one,
  0.5 to 5 seconds apart. The log has such an error once for as long as it
  stays the same and the feed is not heard again, and at most 20 times
  from one link.

  A message that was taken could make every read of the sander fail. The
  fault flags (`error_flags`) are the one value of the feed that the
  gateway works on as a number, and a start is refused on them. With
  flags that are no number (a text that is none, a list, an object, NaN
  or an infinity), `GET /api/v1/sanding/sander` and a start of the sander
  were answered `500` until the box sent a message that could be read.
  Nothing was sent to the box for such a start. A gateway stop was
  answered `200` and sent the sander its "off", as always. Where the box
  did not take that "off", the sander's step failed on the read that
  follows: the stop's answer named that error in place of the box's, and
  the record of what was last commanded kept "on" where it says
  "off (failed)". Such a message is not taken now. `live.feed` says
  `feed error: a message of the sander cannot be read, error_flags is no
  number: ...`, the values of the message before it stay and age, and a
  start is refused `503` with that reason once they are older than two
  seconds. The flags are not read as 0 there: that would hide a fault.
  `constants` that are no object no longer fail a read either: the
  serial number and the firmware then read as not known.

  No real box was seen to send any of this: the shapes in the tests are
  made up, and the interface is not a documented one. This is also not
  what kept the feed of one cell at `feed lost: timed out` from 31 Dec
  2026 into 1 Jan 2027: that text is the network's, and why the box did
  not answer there is not known. Run on the simulator only, against the
  stand-in for the box.
- The hint of `fws-mcp` for a missing MCP SDK no longer says `pip install
  --pre`. 0.1.0 is a final release, and `--pre` would take the next alpha
  or release candidate in its place.

### Known

What was seen on an arm and is still so with this release. Each of these
was seen on one arm, an FR20 on robot software 3.9.8.

- **The controller's own server answers some calls with `HTTP 408 Request
  Timeout`.** Six such answers are on record, of 23 to 28 Dec 2026, each
  within seconds of a program upload or load, or during the check of a
  program that had just been loaded. Why is not known. This release keeps
  what the next one holds, says of a start whether the program runs, and
  ends a path check at a question that got no answer. It does not make
  such an answer go away, and it asks nothing a second time.
- **The time a call takes was measured with the arm at rest.** Five reads
  took 0.012 to 0.052 s then, where they had taken 0.39 to 0.64 s. Nothing
  was timed call by call while a program ran. Why the controller takes
  seconds over the two payload reads while a program runs is not known.
  The gateway does not send them then
  ([docs](docs/control-and-safety.md#what-is-not-asked-while-a-program-runs)),
  and this release does not change that.
- **A lease can lapse while the check inside a start runs.** The check
  takes as long as its questions take: about 22 s for the 94 targets of
  one program on 28 Dec 2026, with 0.1.0a25. The lease of the client that
  had asked for the start lapsed meanwhile, and the gateway sent its stop,
  as it does when a lease lapses. The gateway renews no lease by itself.
  Such a start is answered `409` with `overtaken_by_stop` now. A client
  keeps its lease alive while it waits for the answer to a start (`POST
  /api/v1/control/heartbeat`; the Python client does it by itself).
- **Why the status stream stood still after a start is not known.** It
  did for 3.09 s in 2 of 15 starts on 28 Dec 2026. This release says such
  a loss in the log and in health, and connects again at once. Whether
  that controller takes a new connection at once is not known. After a
  new status connection the speed reads "not known", as before, and has
  to be set again.
- **A program line of 0 is not the end of a program.** The line in the
  status stream read 0 in the middle of running and paused programs. The
  field note above has the count. Go by the program state.
- **A sander's feed that is lost to the network leaves no line in the
  log.** The sander's state says `feed lost: ...` and how the latest try
  ended, and not when the feed went or when it came back. At one cell it
  read `feed lost: timed out` from 31 Dec 2026 until the feed came back
  by itself on 2 Jan 2027, and the log has neither moment
  ([#227](https://github.com/ichbinmeraj/fairino-fws/pull/227), not in
  this release).
- **In the experimental sanding part, an "off" does not wait for the
  pad.** It is answered when the box says that it took the stop, and
  `at_rest` says whether the pad stood then. How long a pad turns that is
  pressed on work was not measured.
- **Robot software 4.0.3 is not in the call table**, which ends at 4.0.2.
  FAIRINO's Python SDK 2.3.3 for it adds fourteen calls for a polishing
  device ([#211](https://github.com/ichbinmeraj/fairino-fws/issues/211)).
  Nothing in this release was run against a controller on 4.0.

Found on the simulator since 0.1.0, and not seen on an arm. Each of
these is so in 0.1.0 as well, and none of the fixes is in this release:

- **The watchdog's stop can be lost in the second after a lease ran
  out.** The watchdog looks about once a second. When another client is
  given control of that domain before that look, the new lease is written
  over the old one and no stop is sent: the program of the client that
  went away runs on under the next client's name, and the audit trail has
  no `watchdog.stop`. The same when the gateway is shut down cleanly in
  that second. On the simulator, with a client that asked for control
  ten times a second, the program still ran in 19 of 19 tries, and a
  gateway that was told to end in that second sent no stop in 8 of 8. A
  single request for control has to fall into that one second
  ([#232](https://github.com/ichbinmeraj/fairino-fws/pull/232)).
- **The watchdog's stop is run once.** A step of it that fails is not
  sent again, and health says nothing of it: on the simulator, with a
  controller that refused the program's stop, the program of a client
  that had gone away still ran 40 s later. The `watchdog.stop` entry of
  the audit trail has `ok: false` and names the step.
- **The console's card says "Watchdog STOPPED the arm" whatever that stop
  did.** On the simulator it said so where the controller had refused
  the program's stop and both stops of motion, and the program ran on.
  The `watchdog.stop` entry says what the stop did
  ([#231](https://github.com/ichbinmeraj/fairino-fws/pull/231)).
- **A console page that is loaded again loses its control.** The page
  that comes back knows nothing of the lease it held, so nothing renews
  it, and when it runs out the gateway stops what the page drove: about
  31 s after the reload, on the simulator. Give control back before
  loading the page again
  ([#228](https://github.com/ichbinmeraj/fairino-fws/pull/228)).
- **One renewal that fails ends the renewing, in the console and in the
  Python client.** Both renew a lease at a third of its time and do not
  try again after a renewal that fails: the lease runs out, and the
  gateway stops what the client drove, over one answer that did not
  come. In the Python client the next command then raises `LeaseLost`,
  and an exception that leaves `with fws.control()` releases the lease on
  its way out where the gateway can be reached. A release stops nothing,
  so on the simulator the program ran on with nobody in control
  ([#230](https://github.com/ichbinmeraj/fairino-fws/pull/230),
  [#229](https://github.com/ichbinmeraj/fairino-fws/pull/229)).

### Upgrading

From 0.1.0, and from 0.1.0a29, whose code is the same: no setting
changes. What a client can see differently:

- **A start that the controller did not answer** answers `503` where it
  answered `502`, or `200` with `start_answered` false and a `note` where
  the program was seen running. A start that the controller refuses is
  `502` as before. "Changed" above has every case.
- **A path check that got no answer to a question** ends with `503`. It
  reported the target as unreachable, which refused a start with `409`,
  or left the line unchecked. `POST /api/v1/programs/{name}/validate`, a
  start, a release check and a go-to answer so.
- **`stream_error`**, in health and in the robot's status, reads
  `ConnectionError: no data for 1 s` for a CNDE feed that went silent,
  where it read `TimeoutError: timed out`.
- **More in answers, and nothing less**: `controller_http_errors` and
  `status_connection_last_loss` in `GET /api/v1/system/health`,
  `last_loss` in a frame of `/ws/state`, the event `driver.http_error`,
  `at_rest` in the sander's state and in the answer to its "off", and
  `feed error: ...` as a value of the sander's `live.feed`.
- **In the experimental sanding part**, `GET /api/v1/sanding/sander` and
  a start of the sander were answered `500` after a message of the box's
  feed whose fault flags are no number. They are answered now, and the
  start is refused `503` with the reason.

What the gateway sends to the controller differs in three places. A
request leaves without waiting for an acknowledgement, with the same
bytes as before. After a start that went out and was not answered, the
gateway reads `GetProgramState` for 1.5 s, as it does after every start
that was answered. And after a CNDE connection that had lasted two
seconds has ended, it connects again at once. What it sends to a
sander's box is the same.

## [0.1.0] — 2027-01-01

The first release without the alpha label. Its code is the code of
0.1.0a29: no file of the packages `fws` and `fws_console` differs between
the two. What differs is the version, the package's classifier (Beta, was
Alpha), and what the readme and the docs say about installing and pinning.
`pip install fairino-fws` installs it without `--pre`.

When this was cut, PyPI's newest release was 0.1.0a20: this release holds
everything in the sections of 0.1.0a21 to 0.1.0a29 below as well.

### Run on an arm

0.1.0a29 has been the gateway of one cell, an FR20 on robot software
3.9.8, since 31 Dec 2026, and 0.1.0a28 was from 28 to 31 Dec 2026. This is
from the notes of the client that ran the programs there, up to 1 Jan
2027, and nothing of it was measured for this release:

- With 0.1.0a29, seven programs were uploaded and loaded, and five were
  started. Every start was answered `200`. Four programs ran to their
  normal end, after 682 s, 1527 s, 1537 s and 25 s, and one was stopped by
  that client's own watch on the force.
- No call is noted as answered `408`, `502` or `503`, and the gateway was
  not restarted.
- Three stops are noted with their answers, each answered `200` with `ok`
  true and nothing in `failed`. One of them ended a read that had the link
  to the controller, with no program running.
- The wheel that runs there has the same bytes as a wheel built from the
  commit of 0.1.0a29.

This release's code has not been run on another arm or on another robot
software release. What was measured on an FR5 on robot software 3.8.5.1
and on an FR20 on 3.8.1.1 was measured with earlier alphas.

### Experimental

Two parts are experimental in the 0.1 line: sanding (every route under
`/api/v1/sanding`, the page at `/ui/sanding`, the console's sander and
sanding pressure cards) and end effectors (every route under
`/api/v1/cell/end-effectors` and `/api/v1/gripper`, and the console's end
effector cards). Less of them has run on real hardware than of the rest,
and a breaking change to their routes can come in any release.
[VERSIONING.md](VERSIONING.md) says what that means, and each part's page
says what has run on a cell.

### Changed
- From 0.1.0 on, a breaking change to the API outside the experimental
  parts waits for the next minor release (0.2.0). A release of the 0.1
  line (0.1.1, 0.1.2) carries fixes and additive changes. Before, any
  release could carry a breaking change. [VERSIONING.md](VERSIONING.md)
  has the promise, the table of what counts as breaking, and how to pin.
- The install lines in the readme, the docs and the examples no longer
  say `--pre`, and the pages that pin a version pin `fairino-fws==0.1.0`.
- `SECURITY.md` says which releases get fixes: the newest one.

### Known

What was seen on an arm and is still in this release. Each of these was
seen on one arm, an FR20 on robot software 3.9.8. A fix for each of the
first four is merged for the next release. None of those fixes has run
on an arm, which is why they are not in this one.

- **A call to the controller takes about 0.2 s through the gateway, and
  a stop's calls are sent the same way.** One read, sent twelve times
  through `POST /api/v1/invoke/{name}` with 0.1.0a25, took 0.21 to 0.28 s
  each time. Three stop routines with 0.1.0a29 (31 Dec 2026) took 0.59 to
  0.62 s once they had the link, and each was answered 0.4 to 0.5 s later
  than its routine took. A likely cause is in the gateway, in every
  release from 0.1.0a15 on: it writes a request in two parts and its
  connection does not set `TCP_NODELAY`, so the operating system holds
  the second part back until the first is acknowledged. Whether that is
  what costs the 0.2 s on an arm is not shown: no call was timed there
  with the option set.
- **The path check counts a question that the controller did not answer
  as a target that cannot be reached.** On 28 Dec 2026 the check inside a
  start refused 2 of 94 targets of a program with `409`. To one
  `GetInverseKin` the controller had answered `HTTP 408 Request Timeout`.
  The other was ended for a stop of the gateway's own: the check took
  about 22 s, the lease of the client that had asked for the start was
  not renewed meanwhile, and the gateway sends its stop when a lease
  lapses. `POST /api/v1/programs/{name}/validate` passed all 94 twice
  about ten minutes later. Each failure's `problems` says which it was.
- **The status stream can stand still for about three seconds right
  after a start.** On 28 Dec 2026 it stood still for 3.09 s in 2 of 15
  starts, once with 0.1.0a25 and once with 0.1.0a28, each time while
  `POST /api/v1/execution/run` was still open. Afterwards `GET
  /api/v1/robot/speed` said that the speed is not known, and the speed
  had to be set again. The gateway's reader takes a CNDE feed that has
  been silent for a second as dead, closes it, and waits two seconds
  before it connects again. Why the controller's feed was silent for a
  second is not known. A client that stops a program when it gets no
  fresh state for two seconds stops it then. It is not in that client's
  notes for 0.1.0a29.
- **A start whose answer was lost says only that it is not known whether
  the controller carried it out**, and answers `502`. On 28 Dec 2026,
  with 0.1.0a25, the controller's own server answered one `ProgramRun`
  with `HTTP 408 Request Timeout`, and the program did not run. It
  answered a `ProgramLoad` the same way on 26 Dec 2026, and two reads,
  `GetJointSoftLimitDeg` and `GetInverseKin`, on 28 Dec 2026. Why it
  answers so is not known. No such answer is noted with 0.1.0a29.
- **A program line of 0 is not the end of a program.** On 29 Dec 2026,
  with 0.1.0a28, a program stood at a pause of its own while a console
  page was loaded. `GET /api/v1/frames/tool`, which a page asks when it
  loads, was open for about half a second and was answered `503`. During
  it the program line in the status stream went from the line of the
  pause to 0 and stayed there, while the program state stayed paused.
  That is one case and a match in time only. Go by the program state.
  Where something goes by the program line, keep that route and a fresh
  console page away from a program that stands at a pause.
- **In the experimental sanding part, an "off" is answered as stopped
  while the pad still turns.** On a cell with an OnRobot Sander an "off"
  was answered with `confirmed` true and `stopped` true while
  `current_rpm` read 1939 (28 Dec 2026, 0.1.0a28) and 3689 (31 Dec 2026,
  0.1.0a29). 0 rpm was read 0.5 s after each. The console's sander card
  reads "stopped" on that flag. Go by `current_rpm` before anyone
  touches the pad. A fix is merged for the next release and has not run
  on a cell.
- The message of `fws-mcp` for a missing MCP SDK still says `pip install
  --pre`. `--pre` is no longer needed.

The release notes of 0.1.0 say more under "Known" and "Not tested":
<https://github.com/ichbinmeraj/fairino-fws/releases/tag/v0.1.0>.

### Upgrading

From 0.1.0a29: nothing changes for a client or for a settings file.

From 0.1.0a20, PyPI's release before this one: run this release's `fws
--check --config <file>` before restarting a service on it. A setting
name inside a section that the gateway does not know was ignored before
and stops the start now. Then read the "Changed" and "Fixed" parts of
the sections of 0.1.0a21 to 0.1.0a28 below for what a client sees
differently. Two faults of 0.1.0a20 are fixed on the way: a stop could
wait for seconds behind a read that the controller answered late (fixed
in 0.1.0a25), and the path check could pass a joint move whose joints
stand in a zone or past a joint limit (fixed in 0.1.0a22).

## [0.1.0a29] — 2026-12-30

A program that owns the push of its sanding jobs can offer it to the console.
A job page beside the gateway keeps the push in its own store, because it
knows the limits and puts the value into the next run. The console could not
show it, and a second value in the gateway would have differed from the one
in use sooner or later. The program now offers its values and limits
(`PUT /api/v1/sanding/push-setting`), the console shows them on Operate, and
a change made there is handed to the program, which takes or refuses it. The
gateway keeps no value, calls nobody and sends nothing to the controller.
[docs/sanding.md](docs/sanding.md) has the routes.

## [0.1.0a28] — 2026-12-26

Two changes, both from one day at a cell with an FR20 (26 Dec 2026, gateway
0.1.0a25, robot software 3.9.8).

A program load that the controller did not answer says what the controller
reports as loaded. The controller's own server answered one `ProgramLoad`
with `HTTP 408 Request Timeout` and kept the program from before loaded.
The gateway said that it did not know whether the load was carried out, and
asked nothing more. It now asks once what is loaded and says it, with what
a start would run.

A client can leave a notice on the start of a program. A client had loaded
a program and given control back, so that the arm could be moved by hand
before the run. The program was then started from the console, and the
checks that client makes last before a start were skipped. Nothing said
that it had plans for the loaded program. It can now say so: the console
shows the notice over Run and asks about it first, and a start through the
gateway is refused with it until the start names the notice as read. It is
a notice and no lock.

Two faults were found on the way and are fixed: a request body with half of
a character in a text was answered `500`, and a quoted text with no blank
in it ran out of a dialog of the console.

**For a client, on an update, in short.** Each entry below says more.

- One read is new on the wire, and only after a load that went out and was
  not answered: `GetLoadedProgram`, once. The notice sends nothing to a
  controller.
- A load that was not answered, or not sent, answers `503` where it
  answered `502`.
- `GET /api/v1/execution` has one more key, `start_notice`: `null` unless a
  client has left a notice on the loaded program.
- `POST /execution/run` and `POST /programs/{name}/select` take one more
  field, `start_notice_seen`, and refuse a start in one more case: `409`
  with `detail.code` `start_notice`, and only where a client has left a
  notice.
- Three routes are new: `PUT`, `GET` and `DELETE
  /api/v1/programs/{name}/start-notice`.
- A body that fails validation and holds half of a character in a text is
  answered `422` where it was `500`.
- No setting is added, and none changes.

Everything in this release was run on the simulator only. What was seen on
an arm is the one load that was answered with an HTTP error, and the start
that the notice comes from. No notice has been left on a real cell. When
this was cut, PyPI's newest release was 0.1.0a20: this release holds
everything in the sections of 0.1.0a21 to 0.1.0a27 below as well.

### Changed
- A program load whose answer was lost says what the controller reports as
  loaded. On an FR20 on robot software 3.9.8 (26 Dec 2026, seen once) the
  controller's own server answered a `ProgramLoad`, sent right after a
  program upload, with `HTTP 408 Request Timeout`. The gateway answered
  `502` with "ProgramLoad: ProgramLoad: the answer could not be read (HTTP
  408 Request Timeout). It is not known whether the controller carried it
  out." Three seconds later the controller still reported the program that
  had been loaded before, and the same load sent again was taken. A start
  runs whatever is loaded, so a start in between would have run the
  program from before.

  Now the gateway asks the controller once, right afterwards, what it has
  loaded, and says it: "...the controller reports /fruser/one.lua as
  loaded, not /fruser/two.lua: a start now would run /fruser/one.lua.
  Nothing was started. Try again." Where the controller reports the
  program that was asked for, the answer says that this shows nothing,
  because it may have been loaded before. Where what is loaded could not
  be read either, it says that. The load is not sent a second time: a
  command is sent once. This holds for `POST /programs/{name}/load` and
  `POST /programs/{name}/select`, and for the load that go-to, a replay and
  switching force control off each make.

  **For a client, on an update.** Such a load answers `503` where it
  answered `502`: the status the docs give for a command whose answer did
  not come, and the one a route answers that leaves the driver's error to
  the gateway. A load that was not sent (no connection, the driver busy,
  the controller taken for unreachable) answers `503` as well. A load the
  controller refuses is `502` as before. The call's name stands once in
  each of these messages; it stood twice. The audit line
  `program.load_failed` carries the same status and words. One read is new
  on the wire, and only after a load that went out and was not answered:
  `GetLoadedProgram`, once, with at most 2 s for its turn on the link and
  2 s for the answer. `openapi.json` is unchanged. All of this was run on
  the simulator only; what was seen on an arm is the one load above.

### Added
- A notice on the start of a program. Seen at a cell with an FR20 on
  26 Dec 2026 (gateway 0.1.0a25): a client had loaded a program and given
  control back, so that the arm could be moved by hand before the run. The
  program was then started from the console, and the checks that client
  makes last before a start were skipped. Gateway and console were right
  to allow the start: the client had given control back, and nothing said
  that it had plans for the loaded program.

  A client can now say so. `PUT /api/v1/programs/{name}/start-notice`
  leaves one line of plain text (1 to 300 characters) on the start of a
  program, for `ttl_s` seconds: 900 unless given, a day at the most. `GET`
  on the same route reads it, `DELETE` takes it off. While it stands,
  `GET /api/v1/execution` gives it as `start_notice` when that program is
  the loaded one, and a start of that program through the gateway
  (`POST /execution/run`, or `select` with `start`) is refused with `409`
  and `detail.code` `start_notice`, with the notice. Sent again with
  `start_notice_seen` set to the notice's `id`, the start is carried out
  and the notice goes. A start names the notice that was read, so one that
  took its place in the meantime is said too. The same text from the same
  client again renews a notice. `fws.client` has `set_start_notice`,
  `clear_start_notice`, the refusal `StartNotice` and
  `run_program(name, start_notice_seen=...)`.

  The console shows the notice over Run on Programs and under the loaded
  program on Develop, with who left it and when it lapses. Run asks about
  it first ("Start anyway" or "Not now") and then whether the cell is
  clear, which stays the last click before the arm moves. The activity
  list says who left a notice and who took it off.

  It is a notice and no lock. Whoever has read it can start all the same,
  the client that left it included. A start from the pendant or from the
  controller's own web interface never meets it. Go-to, a replay and
  switching force control off load a program of their own and are not
  held, and neither are a resume and the raw command route
  (`POST /api/v1/invoke/ProgramRun`). A restart of the gateway forgets it
  ([Motion](docs/motion.md#a-notice-on-the-start)).

  **For a client, on an update.** `GET /api/v1/execution` has one more
  key, `start_notice`: `null` unless a client has left a notice on the
  loaded program. No start is refused that was not refused before, unless
  a client leaves a notice. `PUT` and `DELETE` need the `program` lease
  and none of the three routes sends anything to the controller: what the
  gateway sends to a controller is unchanged. `openapi.json` has the three
  routes, the request body of a notice and `start_notice_seen` in the two
  start requests. All of this was run on the simulator only; no notice has
  been left on a real cell.
- The simulator answers a call with an HTTP status.
  `FakeController.answer_with_http("ProgramLoad")` answers the next
  `ProgramLoad` with `HTTP 408 Request Timeout` and does not carry it out,
  as the FR20 did; its text says what was seen and what is not known. It is
  not one of the five scenario calls that are frozen
  ([Testing](docs/testing.md#the-scenario-api-a-frozen-surface)).
- `fws.driver.TransportError.maybe_carried_out`: true for a command that
  went out and whose answer did not come or could not be read, false for a
  command that was not sent and for every read. A program can go by it
  where a person reads the sentence at the end of the message, which
  `fws.driver.NOT_KNOWN` and `NOT_SENT` now name.
- Field notes: a load that was answered with an HTTP error.

### Fixed
- A request body with half of a character in a text was answered with
  `500`. JSON can spell half of a surrogate pair (`"\ud800"`), and a text
  with one cannot be written as UTF-8. The gateway's answer to a body that
  fails validation quotes the offending input, so that answer failed while
  it was being written: for any route with a body. It is `422` now, with
  the character spelled out as the body spelled it. Found with the notice
  above, whose text is refused when it holds such a character. Simulator
  only.
- A quoted text with no blank in it ran out of a dialog of the console and
  was cut off at the dialog's edge. It wraps inside the quote now. Seen
  with a notice of 300 characters without a blank, in Chromium.
- The Programs example of the Python client page named its program `demo`.
  A program name ends in `.lua`, so the example as written was refused with
  `422` (simulator). It says `demo.lua` now.

## [0.1.0a27] — 2026-12-26

The console's global speed, and nothing else. The global speed scales every
motion and a program's too. The console had it on Programs, in the replay
card on Teach and in a developer panel, and not on Operate, where control,
arm power and the mode are. It is now in the Master card on Operate and on
Programs as one control, "Global speed": five buttons and, with them, what
the gateway says of the speed. A button reads as pressed only while the
gateway vouches for that speed. After a restart of the gateway, or where no
speed was set through it, the control reads "Unknown" or "Not set" and no
button is pressed.

The change is in the console's pages alone. No file under `fws/` differs
from 0.1.0a26: the routes and their fields, the settings and what the
gateway sends to a controller are those of 0.1.0a26, and `openapi.json` is
the same file. A press sends `PUT /api/v1/robot/speed`, as a press on
Programs did. The control reads `GET /api/v1/robot/speed` every three
seconds while it is on screen, and the gateway answers that from what it
holds, without a call to the controller.

**For a person at the console, on an update.** The Master card on Operate
has one row more, "Global speed". The slider in the jog pad is called "Jog
speed"; it was called "Speed". The sentence "Stop is a functional stop, not
an emergency stop." is in the Master card's title line, word for word; it
stood at the foot of the card. On Programs, "Speed override" is called
"Global speed". Five buttons that write to the controller are on one more
page: they wait for control like every other command, and a press sets the
speed at once, also while a program runs, as a press on Programs did and
does. With a mouse the Master card keeps its height at four of the six
window sizes that were measured, and is 12 px higher at 1366 × 1024 and
28 px higher at 1024 × 768. On a touch screen it is 10 px higher at four
of the six, 22 px at 1366 × 1024 and 38 px at 1024 × 768. A touch screen of
1280 × 720 did not show the whole jog pad before, and shows 10 px less of
it now.

Seen at a cell: the global speed was to be set in the console before a run,
and no speed was set for more than half an hour. Why was not established.
The change of this release was run on the simulator only, in Chromium. No
arm was moved and no controller was written to. When this was cut, PyPI's
newest release was 0.1.0a20: this release holds everything in the sections
of 0.1.0a21 to 0.1.0a26 below as well.

### Fixed
- **The console has the global speed on its Operate page, and its buttons
  show what the gateway says.** Seen at a cell on 26 Dec 2026: the global
  speed was to be set in the console before a run, and no speed was set for
  more than half an hour. Why was not established. What the console
  offered: the Operate page has the control lease, arm power and the mode,
  and had a slider called "Speed" that is the speed of a jog step. The
  global speed, which scales every motion and a program's too, was set on
  Programs under "Speed override", in the replay card on Teach and in a
  developer panel, and only the replay card said what the gateway knows of
  it. The buttons on Programs showed the one pressed last in that page for
  as long as it stayed open: also on a gateway that had been restarted
  since, which vouches for no speed, and after the speed had been set to
  another value from somewhere else. The Master card on Operate and the Run
  column on Programs now carry one control, "Global speed": five buttons,
  and with them what `GET /api/v1/robot/speed` answers. A button reads as
  pressed only while the gateway vouches for that speed. Where it does not,
  the control reads "Not set" or "Unknown" and shows no button as pressed;
  what was last set, and how long ago, is under the buttons on Programs and
  on the state's tooltip on Operate, and the activity list says it once.
  On Operate the control is one row, so that the jog pad keeps its place on
  a small screen. For that row the sentence "Stop is a functional stop, not
  an emergency stop." went from the foot of the Master card to its title
  line, word for word. The slider in the jog pad is called "Jog speed". A
  press sends `PUT /api/v1/robot/speed` as before. The control asks the
  gateway every three seconds while it is on screen, which costs the
  controller no call. The question before a speed above what the version
  shown on Programs was approved for is asked wherever on the page the
  button is pressed, and names the program. The search finds the control
  under "speed override" and "program speed" too. Where a refusal names
  this route, the console points to "the Global speed buttons on Operate".
  Run on the simulator only.

## [0.1.0a26] — 2026-12-26

What the gateway says of a sander, and what it does with one. `GET
/api/v1/sanding/sander` keeps a record of what was last commanded, and a
stop switches the sander without passing through the sander's routes. The
record now gives way only to a stop that switches this sander, and says
what that stop did: "off" where its command for the sander was taken, "off
(failed)" where it was not or where that cannot be said, and for a sander
on an output of the controller "on" where the stop's last write left that
output at 1. While a stop is still writing, with two stops at the same
moment or an "off" in the middle of one, the record goes by every stop that
wrote after the command on record. An "off" that was not carried out is no
longer read as an "off": for a sander that cannot be read back the state is
"unknown" until one goes through.

Two changes are to what the gateway does. A sander on an output is not
started where a stop would start it too: where a stop sets that output to
anything but 0, `POST /api/v1/sanding/sander/on` answers `409`, and health,
the readiness check, the gateway's sanding page and the console say why.
And `POST /api/v1/sanding/sander/off` for a sander on the network answers
when the sander's feed says that the motor stands. With a box that keeps
the speed last set in its feed, as an OnRobot Sander (firmware 2.0.2) was
recorded to, it waited its full three seconds every time: on a cell with
gateway 0.1.0a24, three "off"s were each answered about 3 s after they were
sent (25 Dec 2026). The sander was told to stop at once each time; only the
answer was late.

The simulator checks an uploaded program by what was measured on the robot
software it is set to. A simulator of 3.9.8 takes the calls and argument
counts that an FR20 on 3.9.8 took, and the default one, v3.8.5.1, goes by
what that software's own upload check answered for 282 names. Another
count of a call that was measured is refused: a simulator of 3.9.8 no
longer takes a `MoveL` with 33 arguments, which no arm on 3.9.8 was given.
What was not measured on a release it answers as v3.8.5.1 does, which is a
guess. `fws.testing.FakeSanderBox` is a stand-in for a sander's box, so
that a client which switches a sander can be run without one.

Seen on a cell: the late answer to the "off", and a program that an FR20 on
3.9.8 ran and that a simulator of 3.9.8 refused. Everything else was found
by reading the code and reproduced on the simulator, and every fix of this
release was run on the simulator only. No sander was switched. There, with
a stand-in box that keeps its set speed in the feed as the real one was
recorded to, the "off" was answered within 0.11 s where 0.1.0a25 took
3.0 s. **Not measured on a cell:** how soon after a stop the real feed says
that the motor stands.

**For a client, on an update.** `GET /api/v1/sanding/sander` has one key
more, `safe_value`, and `last_command.commanded` can read "off (failed)" by
"a gateway stop". A stop that gets no answer from the box of a sander on
the network answers `ok: false`, with `SanderStop` in `failed`, for as long
as the record says that the sander may be running: after an "on", and
after an "off" or a stop that the box did not answer. An "off" that goes
through ends that. On 0.1.0a25 only the first stop after an "on" answered
so; the stops after it, and a stop after an "off" that had failed, answered
`ok: true` and "not reached; the gateway had not started the sander".

What the gateway sends is unchanged. On the simulator this release sent the
controller the same calls as 0.1.0a25, the same number of times, in a
minute left alone and, but for the fault poll that runs twice a second, in
the first twelve seconds of three starts. A stop sent the controller the
same calls in the same order, and the sander's box was sent the same
commands. No setting is new, removed or renamed, and no field of
`GET /api/v1/robot/state` or of the state stream changed. When this was
cut, PyPI's newest release was 0.1.0a20: this release holds everything in
the sections of 0.1.0a21 to 0.1.0a25 below as well.

### Added
- **A stand-in for a sander's box, `fws.testing.FakeSanderBox`.** The
  simulator had no sander: with none configured, `POST
  /api/v1/sanding/sander/on` and `/off` answer 409, so a client that
  switches a sander could not be run against it. The stand-in takes the
  start and the stop of an OnRobot Compute Box with one Sander and sends
  the sander's feed, on 127.0.0.1. A test gives the gateway its address in
  the hardware profile, reads what the box was sent (`calls`, `running`,
  `rpm`, `set_rpm`) and sets what can go wrong on a cell: commands
  answered with 503, a feed that goes quiet, fault flags, a warning, a
  sander that takes its time to stand, a box that drops off the network.
  As a real box was seen to, it keeps the speed last set in the feed's
  `target_rpm` after a stop. Where it is weaker than a real box is in its
  docstring and in [Testing](docs/testing.md#a-sander-on-the-network).
  The gateway's own sander tests run on it now. Simulator only.

### Fixed
- **The record of a sander on an output while a stop is still writing.**
  `GET /api/v1/sanding/sander` says where a stop left the sander's output
  (the entry below). Two cases were still wrong, both with settings under
  which a stop writes something other than 0 to that output:
  - Two stops at the same moment, as when a person presses Stop while a
    lease lapses. Each writes to the output, and of the two the record
    went by the one that began later. Where every stop writes 1 and then
    0, and the 0 of the stop that began earlier was not taken, the record
    read "off" by "a gateway stop" for an output that stood at 1.
  - An "off" for the sander in the middle of a stop. A stop writes to the
    outputs before it stops the program and again after. The record held
    an "off" only against the stops that began after it, so a stop that
    had begun before and then left the output at 1 was not seen: "off" on
    record for a sander that ran.

  Now the notes of stops at the same moment are held against each other.
  In which order their writes went out is not noted, so the output is
  known only where they all left it at the same value, and reads "off
  (failed)" otherwise. And the record goes by every stop that was not
  done with its writes when the command on record was sent, whenever
  that stop began.

  The cost: the gateway does not note in which order an "off" and the
  last write of a stop that was under way went out. Where the "off" came
  last, the record says what the stop left all the same: "on" or "off
  (failed)" for a sander that the "off" has stopped, until the next
  "off". Before, it said "off" there, and "off" as well where the stop
  wrote last and started the sander. And two stops at the same moment
  read "off (failed)" where one of them cannot say how it left the
  output, also where the other left it at 0. Where every stop sets the
  sander's output to 0 and nothing else, "off (failed)" follows a stop
  only where a stop has answered that a write to that output failed.

  What a stop sends is not changed, nor what it answers, and nothing more
  is sent (`RobotDriver.safe_stop_outputs_noted`; `safe_stop_left_output`
  gives a third value). A sander on the network is as it was. Found by
  reading the code and reproduced on the simulator; not seen on a cell.
  ([Sanding](docs/sanding.md#what-a-stop-sets-the-sanders-output-to))
- **After a gateway stop, the record of a sander on an output says where
  that stop left the output.** A stop can write to one output of the
  controller more than once: `[safety] safe_outputs` can list it twice,
  and a named signal with a safe value can sit on it, which is written
  after the list. The last write stands. `GET /api/v1/sanding/sander`
  went by one of those writes only, the one from the settings' list that
  sets the sander's output to 0:
  - A stop that wrote 0 and then 1 left `last_command` "off" by "a gateway
    stop", and `state.value` "off", for an output that stood at 1.
  - A stop whose only write to the output was a 1 left the record as it
    was: "off" after an "off" that had gone through, and nothing where
    nothing was on record.
  - A 0 that a named signal wrote, to an output that the list does not
    name or names with 1, was not seen. The record stayed "on" for a
    sander that the stop had switched off.
  - A 0 from the list that the controller did not take, and then a 0 from
    a named signal that it took, read "off (failed)" for a sander that
    stood.
  - A 0 that was taken and then a 1 that was not read "off". A write that
    fails may have been carried out all the same, when only its answer
    got lost on the way.

  Now the stop routine notes for each output it wrote to where the writes
  after the program was stopped left it, the safe outputs and the named
  signals together, and the record goes by that:
  - left at 0: "off" by "a gateway stop". An "off" that went through
    before it stays as it is.
  - a digital output left at 1: "on" by "a gateway stop", with `speed_rpm`
    null. That stop has started the sander, or left it running.
  - everything else: "off (failed)" by "a gateway stop", and `state.value`
    "unknown". That is an analog output left at another value, and an
    output of which nobody can say where it stands, because the
    controller did not take a write. After such a write an output is
    known again only where it stood at that value already, or where a
    later write was taken.

  An "on" and an "off (failed)" are on record whatever was there before.
  The console's sander card and the gateway's sanding page say under
  "commanded on" that a stop left the output at 1.

  What a stop sends is not changed, nor what it answers, and nothing more
  is sent for the note (`RobotDriver.note_safe_stop_output`,
  `safe_stop_left_output`, `stopping.left_at`). A sander on the network is
  as it was. With the settings of the fourth case the gateway does start
  a sander. For the others to show, the settings were changed after the
  start, or the sander was started by a program or by hand: the gateway
  starts none on an output that a stop would set to anything but 0. Found
  by reading the code and reproduced on the simulator; not seen on a cell.
  ([Sanding](docs/sanding.md#what-a-stop-sets-the-sanders-output-to))
- **A sander is not started where a stop would start it too.** The gateway
  starts a sander on an output of the controller only where a stop
  switches it off again, and took the output's being listed in `[safety]
  safe_outputs` for that. A stop can set a listed output to 1 all the
  same:
  - The list gives the output a safe value of 1. That is right for a
    valve that is shut while it is on, and wrong for a sander, which is
    on at 1.
  - The list names the output twice, once with 1. A stop writes both, in
    the order of the settings file.
  - A named signal with a safe value sits on the same output
    (`PUT /api/v1/io/signals`). A stop drives the named signals after the
    list, so one whose safe value puts 1 on the wire has the last word.

  In each of these `POST /api/v1/sanding/sander/on` was let through, and
  `GET /api/v1/sanding/readiness` read "driven safe first on every stop"
  for the sander's output. Every stop, and the lease watchdog, would then
  have set that output to 1, which is the gateway's own "on" for the
  sander. Now:
  - `GET /api/v1/sanding/sander` has `safe_value`: what a stop sets the
    sander's output to. 0, or the first value a stop writes to it that is
    not 0, or `null` where no stop writes it and where no output runs the
    sander. `in_safe_outputs` is what it was: whether the settings file
    lists the output.
  - While `safe_value` is not 0, the start is refused with 409 and the
    reason: which output, which value, and whether it comes from `[safety]
    safe_outputs` or from which named signal. `sander_output` in the
    readiness answer is `blocked` with the same reason, and
    `GET /api/v1/system/health` carries it as a warning, also on a cell
    whose sander is started by a program or by hand.
  - The gateway's sanding page and the console's sander card hold Start
    and say why.
  - The readiness detail of an output that passes reads "is set to 0
    first on every gateway stop, and again once the program is stopped".

  Only a 1 on a digital output is called a start. What the controller
  makes of another number, or a sander of a percentage on an analog
  output, is not known to the gateway: it says "may start it" and refuses
  all the same. What a stop writes is not changed, and neither is the
  start of a sander on the network. Found by reading the code and
  reproduced on the simulator; not seen on a cell.
  ([Sanding](docs/sanding.md#what-a-stop-sets-the-sanders-output-to))
- **After a gateway stop, the sander's record says what that stop did to
  the sander.** A stop switches the sander off without passing through
  the sander's routes, and `GET /api/v1/sanding/sander` brings
  `last_command` up to date with it. It read "off" by "a gateway stop" as
  soon as a stop had begun after an "on", whatever became of that stop's
  command for the sander:
  - The controller did not take the stop's write of the sander's output:
    `last_command` read "off" and `state.value` "off", for an output that
    was still on. They read "off (failed)" by "a gateway stop" and
    "unknown" now.
  - The stop could not reach the box of a sander on the network: the same
    "off". The next stop that could not reach it answered `SanderStop:
    "not reached; the gateway had not started the sander"` and did not
    count as failed. It is an error now, and the stop's `failed` names it.
  - A stop that was under way and had sent nothing yet: "off" already. The
    record stays as it was until the stop's command for the sander has
    been answered.
  - A stop whose safe value for the sander's output is 1: "off". The
    record stays "on".

  And the record gave way to a stop only where it said "on":
  - An "off (failed)" stayed on record after a stop that did switch the
    sander off, and a record with nothing on it stayed empty. Both read
    "off" by "a gateway stop" now. An "off" that went through stays as it
    is, with who sent it and when.
  - A stop that failed for the sander left a record alone that said "off",
    or nothing. A program on the controller that sets the output by
    itself, and a start at the box's own address, are not on the gateway's
    record, so it said "off" of a sander that a stop had failed to switch
    off. It reads "off (failed)" by "a gateway stop" now. A stop that
    cannot reach the box of a sander which the gateway had not started, or
    had switched off, and whose feed does not show it running, still
    answers "not reached" and leaves the record as it is.

  For a sander on an output the write that counts is the one after the
  program was stopped. Of several stops since the last command the latest
  counts, and `at` is when it began. The driver keeps what became of each
  run's commands (`RobotDriver.note_safe_stop`, `safe_stops_left`), and
  nothing more is sent to the controller or to the box for it. A stop
  that cannot reach the box now reads the record as the stops before it
  left it: after a stop that had switched the sander off and that nobody
  had asked about since, it was an error. Found by reading the code and
  reproduced on the simulator; not seen on a cell.
- **An "off" that was not carried out is no longer read as an "off".**
  When the controller does not take the write that switches a sander's
  output off, or the sander's box does not answer its stop, the gateway
  records "off (failed)" as what it last commanded. Whoever read that
  record took every word but "on" for an "off":
  - `GET /api/v1/sanding/sander` answered `state.value: "off"`, "commanded
    by the gateway, not read back", for a sander on an output of the
    controller whose output was still on. It answers "unknown" now, says
    in `state.source` that the last "off" was not carried out, and carries
    the record in `state.last_command`, until an "off" goes through. A
    restart does not change that.
  - A gateway stop that could not reach the box of a sander on the network
    answered `SanderStop: "not reached; the gateway had not started the
    sander"` and did not count as failed, after an "off" that had not
    reached the box either. It is an error now, and the stop's `failed`
    names it.
  - The console's sander card read "commanded off — not read back". It
    reads "state UNKNOWN" now, with a line that says that the last "off"
    was not carried out and that the sander may still be spinning. Where
    the sander's feed does not answer, the same line follows the one about
    the feed.
  - The gateway's own page (`/ui/sanding`) showed the record in the grey of
    a sander that stands. It is red now, and the line under it says that
    the sander may be running.

  A word in the record that the gateway does not know, which another
  version may have written, is not read as an "off" either. An "off" that
  fails is on record as "off (failed)" also after one that went through:
  the gateway cannot see who else has started the sander since. Read in
  the code and reproduced on the simulator, with the stand-in for a
  sander's box; not seen on a cell.

- **The gateway no longer says "off" of a sander that nothing switched
  off.** A stop switches the sander off without passing through the
  sander's routes, so `GET /api/v1/sanding/sander` is where the record of
  what was last commanded catches up. It looked for that stop in the audit
  log: any entry since the "on" whose name ends in "stop", among the
  latest 200. Four things have such a name and stop no sander: the end of
  a telemetry recording, the end of a hand-guided recording,
  `POST /api/v1/execution/stop`, and a single stop command sent through
  `POST /api/v1/invoke/{name}`. After each of them `last_command` read
  "off" by "a gateway stop" while the sander ran. For a sander on an
  output of the controller, which cannot be read back, `state.value` is
  that record, and it read "off" as well. Read in the code and reproduced
  on the simulator; not seen on a cell.

  The same look was wrong in three more ways. A stop with more than 200
  audit entries after it, before anyone asked about the sander, was not
  found, and the record stayed "on". A stop that leaves the sander's
  output alone counted as one that switched it off: that is a sander
  started with every guard standing aside on an output that is not in
  `[safety] safe_outputs`. And `at` was the time of the question, not of
  the stop.

  The driver now counts the runs of the stop routine
  (`RobotDriver.safe_stops_begun`), and an "on" notes how many had begun
  when it was let through. The record gives way to a run that began after
  that and switches this sander off, and to nothing else; `at` is when
  that run began. A record from before a restart gives way to the first
  such run of the new gateway. For a sander on an output the "on" looks
  for a stop once more with the link in hand, after it has read that
  count: a stop that begins at that moment would follow the "on" on the
  link, so the "on" is not sent (`409`, `overtaken_by_stop`). Notes are
  written one at a time, and the look for a stop is one piece with the
  note it leads to, so an "on" or an "off" that comes meanwhile is the
  later note.

  Whether the sander took the stop's command was not in the record yet
  with this change: a box that the stop could not reach, or an output the
  controller did not set, still read "off" in `last_command`. That is the
  entry "After a gateway stop, the sander's record says what that stop did
  to the sander" above. Tested on the simulator only; no sander was
  switched.
- **A simulator of robot software 3.9.8 takes a program that 3.9.8 ran.**
  The simulator's check of an uploaded program knew one table of sixteen
  calls, measured on the upload check of v3.8.5.1, and a simulator of any
  other release answered from it (`FakeController.for_release`). A
  program that an FR20 on 3.9.8 loaded and ran (25 Dec 2026) was refused
  by a simulator of 3.9.8 with `422`: `FT_FindSurface` was "a nil value".
  A `MoveL` with the 30 arguments that 3.9.8 takes was refused as well
  where it stood as a statement of its own. Now a simulator of a release
  whose calls were measured on an arm (`LUA_CALLS` in
  `fws/support_matrix.py`: 3.8.1.1 and 3.9.8) takes those calls from the
  lowest to the highest count the arm accepted, and refuses every other
  count of them. What was not measured on that release it answers as
  v3.8.5.1 does, which is a guess. A simulator of v3.8.5.1 checks as
  before.

  The same program was refused a second time, on any release. It defines
  a function after other words on a line (`if MODE == 9 then local
  function job()`); the check knew a definition only at the start of a
  line, and the call to it was "a nil value". A definition now counts
  wherever it stands on its line. A field of a table (`t.job = function`)
  does not define the bare name.

  Still weaker than a controller: the simulator reads only a call that is
  a statement of its own, keeps no scopes and runs nothing. The check of
  3.9.8 on the arm runs the script against stub functions, and can refuse
  a script that uses what a call returns (an FR20, 17 Dec 2026); the
  simulator passes such a script. `fws --simulator` still starts a
  controller of v3.8.5.1.
- **The simulator of v3.8.5.1 agrees with the upload-check probe of
  v3.8.5.1.** `fws/protocol/lua_firmware.py` has what that robot
  software's own upload check answered for 282 Lua names, and
  `GET /api/v1/lua/firmware` serves it. The simulator kept a table of
  sixteen calls of its own and answered "a nil value" for every other
  name: for 162 that the probe saw compile, for 34 that are there and
  answered "failed to query the database" (the name they were given is
  not taught), and for 19 that are there and were refused for their
  argument count. A program with `Pause(1)` or with `FT_FindSurface`
  and its 7 arguments was refused by `fws --simulator` with `422`, on
  the robot software that compiles it, while the gateway's own table
  said it compiles.

  Now the simulator answers a name it does not keep by hand as the probe
  measured it: it compiles at the probe's argument count, fails the
  database lookup at that count, or is refused for its count, and the
  answer of the upload says which (`wrong_argument_count`, not
  `unknown_function`).
  The sixteen hand-kept calls are as they were. Two of them still differ
  from the probe: `PTP` compiles in the simulator with 1 to 20 arguments,
  where the probe's point name was not taught and the lookup failed, and
  `Circle` takes up to 40 arguments and waits for a taught point, where
  the probe compiled it with the manual's 51.

  The simulator is stricter than the probe knows. It refuses every count
  of a call other than the one the probe gave it, and every count of a
  call that the probe saw refused for its count, because no count of
  such a call is known to compile. A simulator of another release
  answers what no arm of that release measured from this table, which is
  a guess. Simulator and tests only.
- **Switching a sander on the network off is answered when it stands,
  not three seconds later.** After `POST /sanding/sander/off` has told
  the box to stop, it waits for the sander's feed to confirm. It waited
  for the motor to stand and for a target speed of 0, and the feed's
  `target_rpm` is the speed last set: with an OnRobot Sander (firmware
  2.0.2) set to 4000 rpm it read 4000 while the sander ran, at the stop
  and minutes after it (five recordings of the feed, 18 and 19 Dec
  2026). So the wait ran its full three seconds every time. On a cell
  with gateway 0.1.0a24, three "off"s, each at the end of a run, were
  answered about 3 s after they were sent (25 Dec 2026), and the one
  answer that was kept has `stopped: true` and `target_rpm: 4000`. The
  sander was told to stop at once each time; only the answer was late.
  The gateway's own test box set the target to 0 on a stop, which no
  box was seen to do, so no test showed it.

  Now the "off" answers when a message of the feed that came after its
  commands says that the motor stands, or after three seconds with
  `confirmed: false`. What the feed said before the commands is no
  longer taken as confirmation. On the simulator, with a test box that
  keeps its set speed, the answer comes after 0.2 s. The answer has the
  same fields as before. Nothing the gateway sends to the box or to the
  controller changes, and no stop waits for this. Not measured on a
  cell yet.

## [0.1.0a25] — 2026-12-26

A stop that does not wait. On an FR20 on robot software 3.9.8 (25 Dec
2026) a stop waited about 4.4 s for the link to the controller, behind a
read that the controller answered late while a program ran, and its
`ProgramStop` went out 5.1 s after the request. Every release before this
one can do the same. Now a stop ends a read that has the link, the two
reads that were late are not sent while a program runs or is paused, the
stop routes run on threads of their own, and every stop says in `link`
what it waited for. What was asked for before a stop is not carried out
after it: such a request is answered `409` with `overtaken_by_stop`. For a
sander its "off" has the last word in the same way (`overtaken_by_off`).

Only the wait behind the read was seen on a cell. The rest was found on
the simulator and in review, and every fix of this release was run on the
simulator only. There, a stop asked for 0.5 s into a read that was
answered 4 s late sent its first call 3.5 s after the request on 0.1.0a24.
On this release that read is not sent while a program runs, and with the
setting that sends it the stop ended the read and sent its first call
0.01 s after the request. **Not measured on a controller:** how soon it
serves a stop while it still owes the answer to a read that the gateway
ended. `[robot] ask_payload_during_program` is there for that one
measurement.

Also in this release: `GET /api/v1/robot/speed` compares the speed set
through the gateway with the one the controller's status carries, and no
longer vouches for a speed that the status contradicts. `fws --check`, the
lines at a start and the health answer show the motion limits in force.
A setting the gateway does not know is refused inside a section too. **On
an update, run this version's `fws --check --config <file>` before
restarting a service on it:** a configuration with a mistyped setting
inside a section started before and does not now.

Left alone, the gateway sends a controller no kind of call that 0.1.0a24
did not send: on the simulator the calls of three starts of each and of a
minute without a request were the same, kind for kind and count for count.
It no longer sends `GetTargetPayload` and `GetTargetPayloadCog` while a
program runs or is paused, and it sends `GetProgramState` before one of
them whenever the status stream cannot say whether a program runs. A read
that has the link when a stop arrives is now cut off, where the stop used
to wait for its answer: the controller sees a client that hangs up without
waiting, and the stop's connection after it. One setting is new, and none
was removed or renamed. When this was cut, PyPI's newest release was
0.1.0a20: this release holds everything in the sections of 0.1.0a21 to
0.1.0a24 below as well.

### Added
- `fws --check` and the lines at a start end with the motion limits in force:
  the largest jog step of a joint, of a line and of a rotation, the speed cap,
  the standoff from the joint limits, and the floor, or "no floor" when
  `limits.z_floor_mm` is not set. `GET /api/v1/system/health` gives the same
  values to a program under `config.limits`, with `in_force`. No line of the
  check and no field of health named a limit before, so a floor of 12 where
  120 was meant could be seen only in the file. Under full access the line
  begins with "NOT IN FORCE", because full access lifts every one of these
  limits. `fws --check` prints one line more; its other lines are unchanged.

- `GET /api/v1/robot/speed` compares the controller's own status with the
  speed that was set through the gateway, where that status was measured to
  follow it: robot software 3.9.8, automatic mode, no program running. On an
  FR20 on 3.9.8 the CNDE value for automatic mode (`speed_scaling_auto`)
  read 0.5 with the speed set to 50 and 1.0 with it set to 100, each within
  a second; the value for manual mode stayed 0.2. `reported.agrees` says
  what came of it, and `reported.not_compared` says why when the two were
  not compared: other robot software, another mode, a program running or
  paused, status that is not fresh, or a speed set less than 2 s before.
  `GET /api/v1/system/support` has the fact `global_speed_in_status`, with
  the release it was measured on.

  **When the two differ, the gateway no longer vouches for the speed it
  set.** `known` is false, `percent` is null and `why` names both values:
  the speed was changed at the pendant, on the controller's own page or by a
  program, or the controller did not keep it. A hand-guided replay is then
  refused with `global_speed_unknown`, where it used to send the gateway's
  own value again and start. Set the speed again, or set it back where it
  was changed; the answer is worked out anew each time. The comparison can
  only take the gateway's word away. A reported value never makes a speed
  known, so after a restart of the gateway or of the controller the speed
  is still unknown until it is set. The controller is asked nothing for
  this: the value comes with the status the gateway already receives.
  Not tested on the arm: manual mode, a change made at the pendant, a
  program running, and any speed other than 50 and 100.
- The console's replay card says what came of that comparison. When the
  controller's status agrees with the speed set, the line says so and no
  longer says that the pendant can have changed it. When the status was not
  compared, the line gives the reason.
- Every stop says what it waited for. `POST /api/v1/motion/stop` and
  `POST /api/v1/safety/stop` answer with `link`, and the audit entry of
  every stop has it (`motion.stop`, `safety.stop`, `watchdog.stop`,
  `shutdown.stop`; inside `results` in `zones.stop`): `waited_s`, how long
  the stop's calls waited for the link to the controller; `behind`, the
  call that had the link during the longest of those waits; `ended`,
  whether that was a read the gateway ended for the stop; and `took_s`,
  the whole routine. A stop that waited can be seen afterwards without a
  packet capture.
- `[robot] ask_payload_during_program` (default `false`), for one
  measurement on an arm. Set to `true`, the gateway sends `GetTargetPayload`
  and `GetTargetPayloadCog` while a program runs or is paused, as every
  release before this one did (under Changed). That is how a stop can be
  timed on an arm while the controller owes the answer to such a read: the
  gateway ends the read for the stop, and how soon a controller then serves
  the stop has not been measured. With the two reads held back, no read is
  left that is known to be slow. The answer to each stop says in `link`
  what it waited for. While the setting is on, `GET /api/v1/system/health`
  carries a warning that names it. `fws --check` and the lines at a start
  print one line more, `ask_payload_during_program`, which is `False`
  unless it is set, and `config` in the health answer has the same.
- The simulator can answer a call late:
  `FakeController.answer_late(method, seconds, only_while_running=False)`,
  with `unanswered` for how many requests are waiting. It takes the request
  and holds the answer back. Other connections are answered meanwhile,
  which is not measured on a controller.
- The simulator's automatic-mode speed value over CNDE follows `SetSpeed`,
  as the FR20's did. It was the constant 1.0. The manual-mode value stays
  0.2. The simulator sends the same in manual mode, while a program runs
  and as every release that has CNDE, none of which is measured; a test
  changes the speed as a pendant would with `state.global_speed_pct`.

### Fixed
- **A stop no longer waits for a read that is on the wire.** Calls to the
  controller go one at a time. A stop went to the front of that queue and
  then waited for the call that already had the link, for as long as that
  call took. On an FR20 on robot software 3.9.8 (25 Dec 2026), while a
  program ran, the controller answered `GetTargetPayload` and
  `GetTargetPayloadCog` after 2 to 5 s, or not within the 5 s the gateway
  waits: 74 times in half an hour. `GET /api/v1/system/health` sent the
  first of them each time it was asked, and a program on the cell's
  computer asked every five seconds; an open Teach page asked for both as
  often. A stop that arrived during one of them waited about 4.4 s for the
  link, and its `ProgramStop` went out 5.1 s after the request. Every
  release before this one can do the same.

  A stop now ends a read that has the link. The read's socket is shut down,
  the read fails with `503` and says why (`given up after 1.94 s on the
  wire: a stop was waiting for the link`), and the stop is the next call
  the controller gets. A read that gets the link while a stop is waiting is
  not sent. A command on the wire is waited for as before, because cutting
  it would leave nobody knowing whether the controller carried it out, and
  so is another call of the stop path. A read that was ended is not held
  against the controller: the circuit breaker does not count it, the fault
  poll keeps its last answer, and the position and torque checks say
  "skipped: a stop was waiting for the link".

  **Not measured on a controller:** whether it serves the stop at once
  while it still owes the answer to the read that was ended. The simulator
  does. That is why the two reads above are also kept off the link during a
  run (under Changed). Not tested either: Windows and macOS, where shutting
  down a socket that another thread is reading may not wake that thread.
- **A stop no longer waits for a thread of the web server.** Routes that
  are plain functions share forty worker threads, and a request that asks
  the controller something keeps its thread while it waits for the link,
  for up to about 10 s. With forty of them waiting, a stop that arrived had
  no thread to run on. On the simulator, with 45 requests waiting for a
  read that was answered 4 s late, `POST /api/v1/motion/stop` was answered
  after 9.9 s, `POST /api/v1/sanding/sander/off` after 9.5 s, and
  `POST /api/v1/control/heartbeat` after 9.6 s. A lease shorter than that
  would have lapsed meanwhile, and a lapse stops the arm. Found on the
  simulator while testing the fix above; not seen on a cell.

  The stop routes now run on eight threads that only a stop uses, the
  sander's "off" on sixteen of its own, and the heartbeat is answered by
  the event loop itself. In the same test: 0.4 s for `/motion/stop` (0.01 s
  for its routine; the rest is its look at the status stream for
  standstill), 0.02 s for the sander, under 0.01 s for the heartbeat. A
  stop that has reached the gateway is carried out even when its client
  hangs up before the answer, also while it waits for one of the eight
  threads. Every other request still shares the forty and can still wait
  about 10 s for one when the controller answers late.
- **What was asked for before a stop is no longer carried out after it.**
  A call that waited for the link while a stop went through was sent as
  soon as the stop was done. On the simulator, with a read on the wire that
  was answered 3 s late, a request to start a program arrived and then a
  stop. The stop ended the read and ran, the questions of the start request
  were answered after it, `ProgramRun` was sent, and the simulator's program
  ran after the stop. Six requests that set an output were sent after the
  stop in the same way. Found on the simulator while testing the two fixes
  above; not seen on a cell.

  While a stop routine runs, the link is now kept for it: from the
  routine's first call to its last only the calls of a stop are sent. A
  read that arrives waits until the routine has ended and is then asked,
  and so does what the gateway sends by itself, such as the counter of a
  program's heartbeat. A command that a request asked for is not sent when
  a stop routine is running, or has ended since the request arrived. That
  request is answered `409` with `detail.code` `overtaken_by_stop`,
  `detail.call` (the command that was not sent) and `detail.message`; its
  caller sends it again if it is still wanted, and a request that arrives
  after the stop is carried out as before. In the same test the start
  request is now answered 409 and the program does not run. Never refused
  this way: the three stop routes, `POST /api/v1/sanding/sander/off`,
  `POST /api/v1/control/heartbeat` and `DELETE /api/v1/control`.
  `fws.client` raises `OvertakenByStop` for this answer.

  A command is whatever the gateway does not know to be a read, and that
  includes fetching a file from the controller: `GET /api/v1/programs/{name}`,
  `POST /api/v1/programs/{name}/validate` and the path check before a start
  are answered 409 as well when a stop comes while they are under way. A
  command that is already on the wire when the stop arrives is waited for,
  as before. Not covered: a job that a request started and that runs on after
  its answer (the install of robot software), which waits for the stop and
  is then sent, and the downloads the gateway makes over a connection of
  their own (a backup, a snapshot, the controller's log).

  Three kinds of command do not go over the link, and it held them against
  nothing: the start of a sander that is switched over the network, a write
  to an output on a Modbus device, and what changes something through the
  controller's shell or its file service (`/api/v1/controller/shell`,
  `restart`, `reboot`, and writing or deleting under
  `/api/v1/controller/files`; all off unless the configuration turns them
  on). On the simulator a `POST /api/v1/sanding/sander/on` that asked the
  controller first whether the extraction runs, and waited for that answer
  through a stop, started the sander after the stop had switched it off. A
  write that waited for its Modbus device through a stop was sent after it,
  and so was a shell command when the stop came during the login. All are
  now held against a stop in the same way and answered 409 with the same
  code; `detail.call` is `SanderStart`, `ModbusWrite`, `ShellCommand`,
  `ControllerRestart`, `ControllerReboot`, `FtpWrite` or `FtpDelete`. A
  shell command that was not sent has a second entry in the audit log, with
  `sent: false`. The sander's box takes
  its commands in whatever order they reach it, so the gateway looks again
  when the box has answered the start: if a stop began meanwhile it tells
  the box to stop once more, and the answer has `detail.stopped_again`
  (`ok`, or the error when the box did not take it). That start is in the
  audit log with `overtaken_by_stop`. Found in review; not seen on a cell.
  `POST /api/v1/sanding/sander/off` is no stop routine; what holds for it
  is the next entry.
- For the sander its "off" has the last word. `POST
  /api/v1/sanding/sander/off` keeps nothing back, and on the simulator a
  `POST /api/v1/sanding/sander/on` that was still waiting, for the link or
  for the answer to its question about the extraction, started the sander
  after the "off" and was answered 200. A program that watches a run sends
  the "off" by itself when the run has ended, and a person presses "on" and
  then "off": in both the "off" is the later one. Now an "on" that arrives
  while the sander is being switched off is refused at once, and one that
  was asked for before an "off" had been sent is not carried out after it:
  `409` with `detail.code` `overtaken_by_off`, `detail.call` `SanderStart`
  and `detail.message`. Where the "on" had already gone out (the two
  crossed on their way to the sander's box, or the "off" came while the
  controller was answering an "on" for an output), the gateway switches
  the sander off once more, `detail.stopped_again` says whether that was
  taken, and the "on" is in the audit log with `overtaken_by_off`. An "on"
  that arrives after the "off" has been sent is carried out: of two
  presses the later one wins. The "off" still cancels nothing else. With a
  network link and an output both configured, it now switches both before
  it waits for the sander's feed; the output used to wait for that feed,
  for up to three seconds. `fws.client` raises `OvertakenByOff`. Found in
  review; not seen on a cell.
- `POST /api/v1/execution/stop`, which the console's program card sends,
  sent `ProgramStop` and `StopMotion` as ordinary calls. They waited in the
  queue for the link behind whatever was there (3.99 s on the simulator,
  behind a read answered 4 s late), and while the circuit breaker held the
  controller for unreachable they were refused without being sent. Both now
  go on the stop path, as the calls of `POST /api/v1/motion/stop` do. The
  answer has `link`, and so has the audit entry `execution.stop`. A call
  that fails for a reason nobody foresaw is an entry in `results` and the
  answer is still 200, where it was a 500, and the text of a call the
  controller refused no longer begins with `502: `. What the route sends,
  and that it needs an API key when keys are configured, is as it was.
- `GET /api/v1/handguide` took the arm's payload from an answer that carried
  an error code: the number after the code was shown on the Teach page and
  in the confirmation before hand-guiding. Such an answer now gives no
  payload, and the page says that it could not be read, as
  `GET /api/v1/setup/status` already did. Found by reading the code; no
  controller was seen to answer so.
- A setting the gateway does not know is refused, as the deployment page has
  said since the first release. It was true of a section the gateway does
  not know and of nothing inside one. A mistyped setting inside a section
  passed `fws --check` and was ignored: `z_flor_mm = 120` under `[limits]`
  gave "configuration OK" and a gateway with no floor, and a variable with a
  mistyped section, `FWS_LIMTS__Z_FLOOR_MM`, was never looked at. Now the
  gateway does not start, whether the name comes from the file, from a
  variable or from a flag. A variable that gives a whole section as a table,
  `FWS_LIMITS='{"z_floor_mm": 120}'`, is held to the same. The message names
  the setting, where it stands and the nearest known name, and lists the
  section's settings when none is near. **On an update: a configuration that held such a name started before
  and does not now.** Run the new version's `fws --check --config <file>`
  before restarting a service on it. No setting has been removed since
  0.1.0a0, so only a name that never was a setting is refused. Found by
  reading the code; the tests now ask every section, every table inside one,
  and every example and variable this project's own pages and example files
  name.
- A setting of the wrong kind is refused without repeating what was typed.
  pydantic's text did (`input_value=...`), so a password written without its
  quotes went to the terminal and the journal. The gateway's own refusals
  still name what they are about: an address that is not one, a file that is
  not there.
- A second gateway in the same process said what the one before it had been
  told about a fault, until its own controller had first answered: a fault
  that controller did not have, or "no fault" for one that had one. It said
  so in the MQTT `fault` message, which a broker retains, in the `/ws/state`
  frame (`error_main`, `error_sub`), in the metrics (`fws_robot_faulted`,
  `fws_robot_error_code`) and in the recorder's rows, and a `fault.followed`
  event could name a fault of the gateway before as the likely cause of
  this one's. The last answer to the fault poll was kept in the process when
  a gateway ended. A start now holds no answer, as the first start of a
  process always did: the MQTT message says `known: false` until the
  controller has answered, and the frame, the metrics and the rows say
  code 0. A gateway in service is the one gateway of its process and was
  not affected. A test suite that starts several was, with
  `fws.testing.harness` or without. Found by a test of the MQTT topic that
  failed once on GitHub: the test before it on the same worker had ended
  with its simulator in a fault.

### Changed
- **The controller is not asked for the arm's payload while a program runs
  or is paused.** `GetTargetPayload` and `GetTargetPayloadCog` are the two
  reads that took seconds then (under Fixed). What used to send them
  answers from the controller's last answer and says so:
    - `GET /api/v1/robot/payload`: the last answer, with `not_read` (why),
      `read_at` and `age_s`. `503` when there is no earlier answer.
    - `GET /api/v1/system/health`: neither payload is asked for, and the
      two are not compared. The check is listed under `checks_not_run`
      with what the last comparison saw, so `all_checks_ran` is false
      during a run. A mismatch seen before the run stays a warning.
    - `GET /api/v1/force/payload`: `robot_payload_kg` is the last answer,
      with `robot_payload_not_read`, `robot_payload_read_at` and
      `robot_payload_age_s`. `mismatch` is null and `mismatch_not_checked`
      says why.
    - `GET /api/v1/handguide` and `GET /api/v1/setup/status`: the payload
      is the last answer, with `not_read`, `read_at` and `age_s`
      (`active.payload_not_read` and so on in the setup status). The
      warnings, the drift list and the confirmation before hand-guiding
      say how old the number is.
    - The capability sweep: `payload.mass` and `payload.cog` are `unknown`
      ("FWS did not send this probe") until they are probed after the run.

  An answer is kept until a payload is set through the gateway. A payload
  changed on the pendant or by the program during the run is not seen; that
  is what `age_s` is for. Whether a program runs is read from the status
  stream. When the stream cannot say (no fresh frame, as on a gateway that
  starts during a run), the gateway asks the controller with
  `GetProgramState` first and sends the question only when the answer is
  "stopped". `GetProgramState` is a call the gateway has always sent; a
  start can now send it twice more, once before each payload probe of the
  first sweep. `GetForceSensorPayload` was asked every five seconds in the
  same runs, never took half a second, and is still asked. Not measured: a
  paused program, other robot software and other arms.
- The console shows a payload that was not read now as "read 12 s ago; not
  asked while a program runs or is paused": on the Teach, Setup, End
  effectors and Force pages, in the payload step of "Commission the sensor"
  and on the developer payload card.
- The repository, not the package: an issue starts from a form and a pull
  request from a template (`.github/`). The forms ask for the FWS version
  and, for a real arm, its model and robot software version. "What a
  controller did" is the form for an arm or a release that answered
  differently from what FWS or its pages say. `SECURITY.md` says what to do
  when GitHub's private reporting form is not offered. The `dev` extra gains
  PyYAML, which the tests read the forms with.

## [0.1.0a24] — 2026-12-25

What the controller's own status says about the global speed, and which
status connection the gateway has. `GET /api/v1/robot/speed` has
`reported`: the two values the CNDE status carries as the global speed, as
they come. They are shown, and nothing goes by them. On the one arm they
have been read on, an FR20 on robot software 3.9.8, the manual-mode value
read 0.2 with the global speed at 5 and at 100, and the automatic-mode
value has been read with the speed at 100 only. Health and the metrics name
the status connection, which the gateway has gone by since 0.1.0a23 when it
says whether the speed is known.

Three fixes to what 0.1.0a23 added: an instant in which
`GET /api/v1/robot/speed` could answer `known: true` when it should not, a
version read too many at a start, and a console card that said nothing
about the global speed until a path had been recorded. A sentence of the
notes of 0.1.0a23 that went too far is corrected under "Fixed".

Left alone, the gateway sends a controller no call that 0.1.0a23 did not
send, and with zones stored it sends one fewer at a start. No setting
changed. The changes of this release were run on the simulator only. When
this was cut, PyPI's newest release was 0.1.0a20: this release holds
everything in the sections of 0.1.0a21, 0.1.0a22 and 0.1.0a23 below as
well.

### Added
- `GET /api/v1/robot/speed` has `reported`: what the controller's own status
  carries as the global speed, as it comes. These are the CNDE fields
  `speed_scaling_auto` and `speed_scaling_man`, which the vendor's SDK names
  as the global speed percentage in automatic and in manual mode. The
  gateway has received them since 0.1.0a15 and showed them only in
  `/ws/state`. They are not confirmed as the speed `SetSpeed` sets:
  `confirmed` is false, and `percent` and `known` never go by them.
  `reported` is null on the 8083 frame. The console's replay card says the
  two values beside the speed, and does no sum with them.
- `GET /api/v1/system/health` has `status_connection`: the source live
  status is read from and the number of the connection the gateway has now,
  counted from 1 since it started, or null without one. A controller that
  restarts cannot keep its status connection, so a number that has gone up
  is a stream that was made again. Until now only the `why` of the speed
  answer showed it.
- Metrics: `fws_telemetry_source` and `fws_telemetry_connection_number` for
  the same pair, and the three counts health has of what makes a stop wait:
  `fws_event_loop_stalls_total`, `fws_controller_slow_calls_total` and
  `fws_controller_connect_stalls_total`, with the worst stall, the worst
  call and `fws_controller_connect_failed_total`
  (`docs/events-and-observability.md`).

### Changed
- The simulator sends `speed_scaling_auto` 1.0 and `speed_scaling_man` 0.2
  over CNDE, as an FR20 on 3.9.8 sent them with its global speed at 100. It
  sent 100.0 for both. They are constants: `SetSpeed` changes neither.
- Wording only, in tests, comments and docs. Test data and one documented
  example use a sample name; references to notes outside this repository are
  removed, or replaced by the public source where there is one; the "Today"
  table on the firmware page names the arm alone. Nothing behaves
  differently. `openapi.json` changes in one description
  (`GET /api/v1/safety/heartbeat`).
- Docs: the page on joint torque has a second measurement of the target
  torque and a first one of how the reading behaves at rest, both on an FR20
  on 3.9.8 held still in eight poses. At rest the target is the arm's
  gravity load, payload included, at 100 N·m per unit: one factor per joint
  fits all eight poses within 0.41 N·m. The reading does not repeat at rest:
  five arrivals at one pose differ by 17 % on joint 2. Nothing in the
  gateway changes.

### Fixed
- At a start, a gateway with zones stored asked the controller for its
  version once more than it needed to. The zone monitor asked which arm this
  is, although the driver already held the answer from the start-up sweep.
  The monitor now takes that answer, and so does the zone check of a motion
  route. On the simulator the version is read twice at a start again, as
  before 0.1.0a23, where it was read three times.
- `GET /api/v1/robot/speed` could answer `known: true` once when it should
  not, with `robot.telemetry_source: auto`. The gateway told its status
  connection by two values it read one after the other: the source, and the
  number of that source's connection. At the instant the gateway changed
  from the 8083 frame to CNDE the source could be the 8083 reader's and the
  number CNDE's. Both count from 1, so the pair could be the very connection
  a speed had been set under before the controller restarted. Each reader
  now gives both in one read (`link()`), and so does `auto`. Found by
  reading the code; not seen on a robot.
- The console's replay card said nothing about the global speed until a
  recorded path was picked. With no path recorded, the line beside "robot
  global speed %" stayed empty, and only Set, which writes to the
  controller, made it speak. The line is now read when the card opens and
  with the card's slow tick, with or without a path.
- A sentence that went too far. The notes of 0.1.0a23, the field notes and
  the page on teach and release said that no robot software FWS has met has
  a read for the global speed. That had been checked for the controller's
  commands, not for its status. The pages now say what is known: FWS knows
  no command that reads it back, and the CNDE status carries two values the
  vendor's SDK names as the global speed percentage. On an FR20 on 3.9.8
  the manual-mode value read 0.2 with the global speed at 5 and at 100, so
  it is not the speed `SetSpeed` sets. The automatic-mode value read 1.0
  with the speed at 100 and has not been read at another speed
  (`docs/field-notes.md`).

## [0.1.0a23] — 2026-12-25

Two things a gateway got wrong after a restart, both seen on one cell on
24 Dec 2026. `GET /api/v1/robot/speed` said the global speed was known,
from a value stored before the restart; the gateway now vouches for a speed
only while it has kept the controller in view since it set it. And with
`robot.telemetry_source: auto`, a gateway that started before its
controller was reachable read status at about 10 Hz until it was restarted;
it now takes CNDE as soon as the controller accepts it.

A client that reads `GET /api/v1/robot/speed` should read "Fixed" below:
`percent` is null whenever the gateway does not vouch for the value, and
that is so after every start of the gateway, an update included, until the
speed has been set again. A hand-guided replay is refused until then; a
program start is not. A client of `POST /teach/goto` should read "Changed":
a go-to that the path check does not pass is refused before the
confirmation.

Also here: the first `GET /openapi.json` no longer stops the stream for
0.3 s, the gateway's count of its own stalls counts every pause of 0.25 s
or longer, the path check says how close the joints of a joint move are to
its pose, and a stamp of the ROS 2 bridge is no longer older than the one
before it.

Left alone, the gateway sends a controller no call that 0.1.0a22 did not
send. One of them can be sent once more at a start, `GetSoftwareVersion`
by the zone monitor; the `/openapi.json` entry below says why. With `auto`,
a controller that has not accepted CNDE yet is asked for it again every
5 s. Run on the simulator only. When this was cut, PyPI's newest release
was 0.1.0a20: this release holds everything in the sections of 0.1.0a21
and 0.1.0a22 below as well.

### Changed
- A go-to or return-home that the path check does not pass is refused
  before the confirmation, with the reason, and nothing is written to the
  controller for it. Until now the answer without `confirm` was the
  invitation to confirm; the refusal came after the confirmation and after
  `fws_goto.lua` had been uploaded, and its message was the path check's
  verdict without the reason. The path check now reads the text of the
  one-line program before it is sent. The copy the controller gives back is
  checked again after the upload, as before. For a pose whose joints are not
  at its tool pose, the 409 says how far apart the two are, which tool and
  work frame the pose was saved with and which are active, and what to do.
  Its `detail` has `program_written` (false before the upload, true after
  it), `frames` (`saved_with` and `active`) for such a pose, and `failures`
  and `unchecked` as before. A request without `confirm` now makes the
  gateway ask the controller for the path check's calculations (the soft
  limits, `GetActualTCPPose`, `GetForwardKin`, and `GetInverseKin` where the
  joints and the pose differ), and for `GetActualTCPNum` and
  `GetActualWObjNum` when it refuses such a pose. None of these calls is
  new to a controller.
- Console, Teach: a go-to that is not sent is explained in a dialog that
  stays until it is closed. It was a toast, gone after six seconds. A
  confirmation that is cancelled leaves nothing behind; it used to repeat
  the confirmation's text as an error.

### Added
- Path check: an unchecked or failed `MoveJ` whose joints and pose are two
  places carries `joints_from_pose` (`mm`, `deg`), the distance its text
  gives, as numbers.
- Path check: `joint_moves.same_place` in the answer counts the joint moves
  whose joints are at their pose and gives the largest distance among them
  (`largest`: `mm`, `deg`; `null` when there is none). Until now a line that
  passed said only that it was within 1 mm and 0.5°, not how close. The
  numbers come from the forward kinematics the check already asks for; no
  call is added.

### Fixed
- ROS 2 bridge: a stamp on `joint_states`, `tcp_pose`, `wrench` and the
  transform could be a few milliseconds older than the stamp before it. The
  stamp is the local clock minus the frame's age. A bridge that had been held
  up handled the frames that waited for it within a millisecond of each
  other, and one of them could have waited longer at the gateway than the
  one before. On the simulator, a bridge held up for 0.35 s after every
  fourth frame stamped 8 or 9 of 23 frames that way, by up to 3.7 ms. Such
  a stamp is now put one microsecond after the one before it, and counted
  as `stamps_put_in_order` in the `fws: telemetry` diagnostics. A step back
  of more than `stale_after_s` is the clock's own and is followed.
  `stamp:=frame` passes the gateway's timestamps on unchanged, as before.
- The gateway's own count of stalls (`event_loop_stalls` in
  `GET /api/v1/system/health`, and the `gateway.stall` event) missed pauses.
  The watch looked every 0.1 s and counted when it woke more than 0.25 s
  late, so a pause of 0.25 to 0.35 s was counted or not by when between two
  looks it began: three of five pauses of 0.28 to 0.30 s were counted on the
  simulator. It now looks every 0.02 s and counts when 0.25 s or more lie
  between two looks. Every pause of 0.25 s or longer is counted, whenever it
  begins, and none shorter than 0.23 s. `late_s` is the least the pause
  lasted; it lasted at most 0.02 s longer. Health says how often the watch
  looks, in `looks_every_s`. The count is stricter than it was: a gateway
  that showed zero stalls on an earlier version can show some on this one
  for the same behaviour.
- The first `GET /openapi.json` of a gateway process stopped everything
  else the gateway does for about 0.3 s: the `/ws/state` stream sent no
  frame, and a stop request would have waited as long. The web framework
  builds the description of all routes (249 paths, 251 kB of JSON) inside
  that first request, on the event loop, and serialises it there again at
  every later one. Measured on a Raspberry Pi 5 with an FR20's stream at
  125 Hz (0.1.0a22): the request took 0.307 s, the largest gap between two
  frames was 0.305 s where it is 8 ms, and the gateway's own watch counted
  one stall. Nobody had to open `/docs` for it: the console asks for this
  URL the first time its command palette is opened and in its API explorer,
  and `fws-mcp` reads it for its `fws://openapi` resource. The gateway now
  serves the description itself (`fws/api_description.py`): it is built in
  a thread of its own when the gateway starts, once, and sent as stored
  bytes. What a client reads is the same, byte for byte. While it is being
  built, threads take turns of 0.5 ms and not Python's 5 ms, so that the
  build does not hold up the gateway's start either. Measured on the
  simulator, five new processes each: one gap of 279 to 297 ms before; now
  the largest gap after the request is 9 to 11 ms, which is what the stream
  has when nothing is asked, and the request takes 3 to 4 ms where the
  first took 280 to 293 ms. Not measured on a robot's computer yet. An
  install sends a controller no call it was not sent before, and can send
  one of them once more at a start. The description is built while the
  start-up sweep asks the controller its questions, and the two share the
  interpreter: on the simulator the arm check that follows the sweep
  asked its first question 0.22 to 0.28 s after the sweep's question for
  the robot software, where it was 0.03 s after it. A zone monitor that
  has a zone to watch makes its first pass in between, has not been told
  yet which arm this is, and asks `GetSoftwareVersion` itself, as it
  always did when it had not been told. With zones stored, six of six
  starts asked it three times; six of six starts of 0.1.0a22 asked twice,
  and so did six of six of this version with the build at the start
  taken out. With no zone stored it is asked twice, as before.
- `robot.telemetry_source: auto` settled on the 8083 frame for the life of
  the process when the controller had not answered within 6 s of the
  gateway's start. A gateway that started before its controller was
  reachable (a power cut that took both, a cable, a controller still
  starting) read status at about 10 Hz where the controller offers 125,
  until somebody restarted it, and its console said "This controller does
  not offer CNDE". Seen on an FR20 cell on 24 Dec 2026. The 8083 frame now
  only stands in. CNDE is asked again every 5 s, and when the controller
  accepts a configuration and the first CNDE frame is fresh, CNDE becomes
  the source: no restart, no gap in the status, and `/ws/state` clients
  stay connected. The gateway's 8083 connection is closed then, which frees
  the one client that port serves. A closed port is no longer an answer for
  good either: the port of a controller that is still starting is closed
  too. The switch goes one way, as before: once CNDE has been accepted it
  stays the source. While 8083 stands in, health says why in
  `telemetry_source_note`, `/ws/state` carries it as `source_note`, and the
  console's Controller page shows it, as a warning on robot software 3.9.5
  or later. On robot software before 3.9.5 `auto` now asks the closed port
  every 5 s for as long as the gateway runs; use `8083` there. Run on the
  simulator only. An install asks a controller nothing it was not asked
  before: the CNDE configuration is the one sent at every start.
- `GET /api/v1/robot/speed` answered `"known": true` with the stored
  percentage for good once the speed had been set through the gateway:
  also after the controller had restarted, and after the gateway had. No
  robot software FWS has met has a read for the global speed, and whether
  a controller keeps it over a restart is not known here. Seen on an FR20
  cell on 24 Dec 2026: after the cell's computer and its controller had
  both restarted, the gateway answered "100, known" from a value stored the
  day before, and a start check that asks "is it 100" would have passed.
  The gateway now vouches for the value only while it has kept the
  controller in view since: this gateway process set it, and the status
  connection it had to the controller then is the one it has now. A
  controller that restarts cannot keep a connection; late status on a
  connection that holds changes nothing. For a client: when
  `known` is false, `percent`, `set_at` and `age_s` are null, the new
  `why` says which case it is, and the new `last_set` holds what was last
  set through the gateway. A hand-guided replay is refused with
  `global_speed_unknown` until the speed has been set again, and the
  refusal carries `why` and `last_set`; it no longer sends a stored value
  to the controller that was set before the gateway lost sight of it. So
  the first replay after a restart or an update of the gateway needs the
  speed set once more. The console's replay card says why and what was
  last set. `robot_speed.json` is written as before. Run on the simulator
  only. An install asks the controller nothing new.

## [0.1.0a22] — 2026-12-24

One change: the path check judges a joint move on the joints its line
gives. It read the pose of a `MoveJ` only and solved that backwards, which
can answer in another configuration of the arm than the program's. A joint
move could then pass or fail for joints it never goes to.

A client that reads the path check's answer should read "Changed" below.
`POST /teach/goto` is now refused for a pose whose joints are not at its
tool pose under the tool and the work frame that are active, where it was
sent before.

Left alone, the gateway sends a controller no call that 0.1.0a21 did not
send. When a check is asked for, it asks `GetForwardKin` once for a joint
move whose joints are numbers inside the soft limits, where it asked
`GetInverseKin`. It asks `GetInverseKin` as well where the two halves of
the line turn out to be different places, and the program builder asks
both. Neither call is new to a controller: 0.1.0a21 sends `GetForwardKin`
at every start and `GetInverseKin` at every check. Run on the simulator
only. When this was cut, 0.1.0a21 was not on PyPI: this release holds
everything in its section below as well.

### Fixed
- The path check judged a `MoveJ` on the wrong joints. A `MoveJ` line names
  one place twice: six joints, then the pose of the tool there, and a joint
  move goes to its joints. The check read the pose only and solved it
  backwards. The joints that came out could be another configuration of the
  arm than the line's, with the base turned half round or the elbow the
  other way, and the joint limits and the zones were then checked on a
  configuration the program never asks for. A line whose own joints were
  clear was failed for a zone that only the solved configuration crossed.
  A line whose own joints crossed a zone, or stood inside the band kept
  free at a soft limit, passed whenever the solved configuration was clear.
  Found with a program of 29 joint moves written for an FR20: checked
  offline with a solver seeded elsewhere, 10 of them failed for a zone that
  the joints in the file stay clear of. `POST /programs/{name}/validate`,
  the release check and the check before a start now:
  - check the joint limits, and the zones along the joint path from the
    target before, on the joints the line gives. `GetInverseKin` is not
    asked about such a line;
  - ask the controller's `GetForwardKin` for those joints. Its answer has
    to be the pose in the same line within 1 mm and 0.5 degrees, for the
    tool and the work frame that are active when the check runs;
  - do not pass a line where the two are different places. What a
    controller does with one is not established: no such line has been run
    on purpose. It is listed under `unchecked` with how far apart the two
    are, and both places are checked, so a problem at either fails it;
  - solve a `MoveJ` whose joints are names from its pose, as before. Where
    that found nothing, the line is now `unchecked` and no longer passed:
    where it goes is not in the text.

  A start is still refused for a failed target only. A program that started
  before is refused now when one of its joint moves has a joint inside the
  band at a soft limit, or a joint path through a zone. `MoveL` and
  `MoveCart` go to their pose and are checked and answered as before; the
  joints a `MoveL` line carries are not read. Tested on the simulator only.

  What follows from it, where a line must be checked and not only free of
  failures:
  - forward kinematics answers for the tool and the work frame that are
    active when the check runs. A program whose joint moves were written
    for another tool has them all under `unchecked`: check it with its own
    tool and work frame active;
  - `POST /teach/goto` and `POST /teach/return-home` are refused (409) for
    a pose whose joints are not at its tool pose for the active tool and
    work frame: one taught with another tool or work frame, or before the
    tool's centre point was changed. The gateway's own limit and zone
    checks of such a move were made on the pose's joints before and are
    unchanged;
  - a release needs `accept_unchecked` for such lines, as it does for a
    computed pose;
  - building from a template or a plan asks `GetForwardKin` once for each
    joint move it wrote.
- A `MoveJ` whose joints are past a soft limit, or no finite number (a run
  of digits long enough is infinity), fails on that alone. Nothing else is
  asked about such joints: not the controller's kinematics, and not the
  zones, whose check of a joint path grows with its length.

### Changed
- The path check's answer has a new key, `joint_moves`: how many joint
  moves the program has, and the two limits above. A failed `MoveJ`
  carries the `joints` of its line beside its `pose`.

## [0.1.0a21] — 2026-12-24

What is on the flange becomes one record, a force sensor is set up in five
steps, and joint torque is shown as the controller reports it. An end
effector holds its tool point, its weight, a shape, its signals and its
force sensor settings, with a library of 19 tools read from data sheets and
a "Mount this tool" step. The controller's own safety settings can be read
on one card. State, faults and events can go to an MQTT broker, which is
off by default.

Joint torque loses its unit. On the one arm where it was compared with the
arm's own weight, an FR20 on robot software 3.9.8, the reading was not N·m
at the joint, so the gateway no longer confirms it by comparing two of the
controller's own answers. A client that reads `joint_torque_nm` or
`joint_torque_unconfirmed_nm` should read "Changed" below.

Left alone, the gateway sends a controller no call that 0.1.0a20 did not
send, and it asks `GetJointTorques(1)` less often. What is new and writes
to a controller ("Mount this tool", an end effector's actions) is sent only
when a person calls it, with a lease and a confirmation. Everything new in
this release was run on the simulator only; the change to joint torque
rests on recordings from one FR20.

### Added
- Console, Operate: the sander card names the warning the sander reports
  ("warning 32") where it said only that there was one. The number is the
  Compute Box's own and is not documented. `GET /sanding/sander` has
  `live.warning_guess`: what the number would mean if the box used its
  fault flags for warnings (32 would be the 30 V supply). Nobody has
  established that it does, so the card shows that line as a guess. A
  warning alone still does not refuse a start.
- `GET /api/v1/safety/settings`: the controller's own safety settings,
  read-only. Joint soft limits, mounting, the configurable inputs set to a
  reduced mode or an external E-stop, and the stop on lost communication
  are shown as the controller answers them. The collision level, what the
  arm does after a collision, the reduced speeds, the stop types, the
  walls, the output states on a safety stop and the safety parameter
  checksum are listed as `not_reported`, with the reason. A call that did
  not get through is `could_not_read`, which is a different thing. The
  route sends four reads, all of which the gateway already sent elsewhere,
  and no write. Tested on the simulator only. `FwsClient.safety_settings()` in
  the Python client.
- Console, Diagnose › Controller: the card "Safety settings on the
  controller" shows the same. It has nothing to press.
- `GET /api/v1/capabilities` has `not_covered`: conveyor tracking,
  external axes, welding, vision and palletizing, for which the gateway
  has no route, no console page and no test. The console lists them on
  Diagnose › Capabilities and the docs under
  [Reference](docs/reference-and-deployment.md#not-covered).
- An MQTT publisher, off by default (`[mqtt]`, [docs/mqtt.md](docs/mqtt.md)).
  The gateway publishes the robot's state, its latched fault and every event
  to one broker, under topics that are the same for every robot:
  `<topic_prefix>/<robot_id>/status`, `state`, `fault` and `event/<kind>`.
  `status` carries a last will, so a broker says when a gateway is gone.
  Publish only: the client cannot subscribe, so no command reaches a robot
  through the broker. A broker on another machine needs TLS and credentials,
  and a broker at a public address is refused unless a setting allows it.
  A broker that is slow or away costs events (the oldest first, counted),
  never a robot command. No new dependency. Tested against the amqtt broker
  with the simulator; not yet against Mosquitto, and not with a real arm
  behind the gateway.
- Console, Diagnose › Force: **Commission the sensor**. The five steps of a
  force sensor's setup on one card, in the order they have to be done:
  where it sits, the frame its numbers use, what hangs below it, the zero
  with the tool free, and a check with a known weight. Each step shows what
  is on record for it, and a step done before an earlier one was done again
  reads "do again". The payload can now be set from the page.
- Console, Diagnose › Force: **Force over time**. The last ten minutes of
  the wrist reading as the page received them, one axis at a time with
  numbers on the axis, the zero and the weight check marked, and a CSV of
  every axis.
- `GET /api/v1/force/commissioning`: the five steps, which is next, and the
  sensor's settings as one record. `POST /api/v1/force/commissioning/verify`
  compares the change in the reading with a known weight and keeps the
  result. It sends nothing to the controller. It passes within the larger
  of 0.5 N and 5 % of the weight; those limits were chosen, not measured on
  a sensor.
- End effectors: one record per tool on the flange
  (`/api/v1/cell/end-effectors/{name}`) with its tool point, its mass and
  centre of gravity, a shape, its signals and named actions, and its force
  sensor settings. The tool point and the payload stay in the cell model's
  own sections and the record points at them. See `docs/end-effectors.md`.
- "Mount this tool" (`POST /cell/end-effectors/{name}/mount`) writes the
  payload, then the tool point, then the force sensor's payload and
  reference frame to the controller, with the config lease, a confirmation
  and a reason. If a step fails, the answer lists what the controller
  already took. It moves nothing, switches no signal and does not zero a
  sensor. Run on the simulator only so far; the calls are the ones the
  setup and force routes already send.
- Zones: a mounted end effector's shape (up to eight capsules and boxes in
  the flange frame) takes the place of the one tool capsule in the zone
  check. A box is checked as capsules that enclose it. When the
  controller's active tool point is not the mounted record's, the shape and
  the plain capsule are both checked.
- A library of 19 tools used on FAIRINO arms, from their data sheets
  (`GET /cell/end-effectors/library`): FAIRINO's force sensor, grippers by
  Jodell, DH-Robotics, OnRobot, Robotiq and SCHUNK, vacuum grippers, and
  the OnRobot Sander. Each number names the document it was read from; a
  value no data sheet gave is empty and must be filled in. The numbers were
  read from the documents' extracted text and not measured on a tool.
- An end effector's actions (`POST /cell/end-effectors/{name}/actions/{action}`)
  run only for the mounted record, with the motion lease and a
  confirmation. An action that drives a hazard output away from its safe
  value needs a reason, and every signal is checked before the first one
  is written.
- Console: Setup › End effectors, with the library, the record's form and
  "Mount this tool". The mounted tool's shape is drawn on the arm in the 3D
  view.
- [docs/joint-torque.md](docs/joint-torque.md): what the controller's joint
  torque was on the one arm where it was measured, what is not known, what
  FWS does with the reading, and how to check it on your own arm.
- `fws_joint_torque_reported` in `/metrics`: the six numbers as the
  controller reports them, confirmed or not, with no unit in the name.
- Recorder: the CSV has `torque_unconfirmed1..6`, so a recording keeps the
  reading while nobody has confirmed it.
- Console: a joint torque nobody has confirmed is shown without a unit,
  on the Operate card, on Diagnose › Drives and under Config, and small
  numbers get a third decimal (an FR20's fourth joint read 0.078). Where
  the controller sends the same six numbers as current and as torque,
  Drives says that they are one reading and puts no unit over either.

### Changed
- Joint torque is shown as the controller reports it, and the gateway no
  longer confirms it by itself. Up to 0.1.0a20 three matches with the
  controller's own `GetJointTorques(1)` made the reading trusted, and the
  FR5's 433-byte frame was trusted from the comparison made on site. A
  match shows that the status data holds the controller's own number. It
  does not show what the number measures. On an FR20 with robot software
  3.9.8 the call answered the number the stream carries, and compared with
  the arm's own weight one unit of that number stood for about 140 N·m on
  joints 2 and 3 (between 125 and 170, depending on how it is fitted), not
  for 1 N·m. The same six numbers arrived as the motor current and as the
  driver torque. So the reading now stays `documented` on every robot
  software: under its own name, labelled "unconfirmed", without a unit and
  used by nothing, until a person who compared it with a known torque
  confirms it (`POST /api/v1/telemetry/trust/joint_torque/attest`).
  [docs/joint-torque.md](docs/joint-torque.md) has the measurements, what
  is not known, and how to check an arm. Not measured: joints 1, 5 and 6,
  any other robot software, and the FR5. For a client this means:
  - `GET /robot/state`: `joint_torque_unconfirmed_nm` is now
    `joint_torque_reported`. `joint_torque_nm` is filled only once a person
    has confirmed the reading.
  - `GET /sensors/joint_torques`: `joint_torque_reported` always holds the
    six numbers. `joint_torque_nm` and `unit` are `null` until the reading
    is confirmed, and `unit_note` says why.
  - On an FR5 with the 433-byte frame, where the torque was trusted until
    now, `joint_torque` in the stream is `null` and the numbers are under
    `joint_torque_unconfirmed`. `fws_joint_torque_nm`, the recorder's
    `torque1..6` columns and the ROS 2 bridge's `effort` stay empty until
    a person confirms the reading.
  - The names in the stream have not changed.
- The comparison with `GetJointTorques(1)` no longer takes the numbers for
  N·m. It counted a match from 5 N·m on a joint, within 1 N·m or a tenth;
  it now compares the two as plain numbers: the same within a tenth of the
  largest of them, far apart from a half, and only when that largest is at
  least 1.0.
  Three matches are kept as agreement, and the controller is then not
  asked again. After a comparison that settled nothing it is asked again
  only once the arm stands somewhere else. The gateway sends no call it
  did not send before, and this one less often.
- The trust files (`cnde_trust.json`, `telemetry_trust.json`) keep joint
  torque's matches as `agreed`. 0.1.0a19 and 0.1.0a20 kept them as
  `matches` and took three for a confirmation, and this gateway counts a
  match from a smaller reading than they did: an FR20 at rest read 2.4 on
  joint 2, which they never counted. Under the old name, a data directory
  this gateway had run on would have made one of those builds show a
  confirmed joint torque in N·m when an install was undone. A file they
  wrote is read as before, and `GET /telemetry/layout` shows `matches` as
  before.
- Simulator: over CNDE the motor current carries the joint torque's
  numbers, as an FR20 on robot software 3.9.8 sent them. It was zeros
  before. The simulator's torque numbers are fixed and follow no load.
- Tests: the suite runs on four cores (`pytest -n 4`), in CI and in the
  commands the contributor docs give, and `pytest-xdist` joins the dev
  extras. Run one after another the tests took 17 minutes in CI, nearly
  all of it waiting on the simulator. `pytest -q` still runs them
  serially.
- Simulator: `FT_SetZero` takes the present reading as zero, and a test can
  hang a weight on the tool (`FakeController.hang_weight`). The weight pulls
  along -Z of the reading whatever the pose, with no torque and no noise.

### Fixed
- The comparisons of the status data with the controller's answers
  (joints and TCP, and joint torque) read the stream, ask the controller
  and read the stream again. The second reading could be a frame that
  came in while the controller was still answering. An arm that started
  to move after that frame and before the answer was then compared as if
  it stood still, and the difference counted against the frame; three in
  a row make the position unknown and motion is refused. The second
  reading is now a frame that arrived after the answer. No such wrong
  count is known from a real arm: it showed as a test that failed now and
  then under load (7 of 160 runs on the code of 0.1.0a20, none of 400
  after).
- A paused program refuses what a running one refuses: writing a tool, a
  frame or a payload to the controller (`POST /cell/.../apply`) and "Mount
  this tool". Until now only a running program did. A paused program goes
  on from the line it stopped at, so a tool or payload changed in between
  would have been the one of its next move. `GET /setup/status` has
  `program_paused` beside `program_running`. Seen on the simulator only.

## [0.1.0a20] — 2026-12-23

The console after a second walk through it as the people who use it.
Search finds a control by what it does, every field has a name for a
screen reader, buttons are taller under a finger on a tablet, and the
Diagnose overview shows how much each row asks. Nothing the gateway sends
to a controller changes.

0.1.0a17, 0.1.0a18 and 0.1.0a19 were not published to PyPI. Coming from
0.1.0a16, this release brings what their three sections below describe as
well.

### Added
- Console: search (Ctrl K) finds a control by what it does. "payload" or
  "weight" opens Setup and "temperature" opens Drives, ahead of the routes
  with that word in them.
- Console: every field has a name for a screen reader or a voice control.
  A label written beside a field is now tied to it. A checkbox or a radio
  takes the name only, so its label is not a second place to press it.

### Fixed
- Console, Programs: the "Show Uploaded here" offer sits under the empty
  list, not squeezed in beside it.
- Console: a rejected upload says what became of the file. The gateway's
  answer already said the bytes are on the controller and have replaced a
  program of that name; the page dropped that part.
- Console, on a tablet: buttons are 38 px tall under a finger (they were
  28 px), and the joint callouts start hidden, where they covered the wrist.

### Changed
- Console, Diagnose › Overview: the mark says how much a row asks. An
  action is solid amber, a look is hollow, a thing to know is a grey dot.
  The summary counts the rows that need an action.
- Console: the force strategies on Diagnose › Force and the robot state and
  velocity on Setup › Config are set out as rows, with the gateway's own
  answer one tap away. The Force page now warns that FT_SpiralSearch takes
  two arguments in a different order in a program than over the SDK.
- Console: arm power or mode that is not known reads "unknown" in the
  header, not "?".
- `fws.client`: the refusal of a call without control says
  `with client.control("<domain>"):`, where `client` is your FWS object. It
  assumed the variable was named `fws`.

### Known
- Joint torque on an FR20 with robot software 3.9.8 is the same number as
  the motor current, and it is not N·m at the joint. Over CNDE that
  controller sends the same six numbers as `actual_joint_torque`,
  `actual_joint_current` and `joint_driver_torque`, and it answers
  `GetJointTorques(1)` with numbers that agree with them. With the arm
  still, joint 2 read 2.38 while the arm's own weight, worked out from
  FAIRINO's published link masses, puts about 320 N·m on it in that
  pose, and joint 3 read 0.55 against about 76. That is one arm, one
  pose and one robot software; no other arm has been looked at this way.
  The console tags the reading "unconfirmed", which is right, and prints
  N·m beside it, which is not. The comparison added in 0.1.0a19 has a
  flaw: it removes the tag after three matches once a joint reports 5 or
  more, and two answers of one controller that agree show only that
  they are the same number. It will be changed so that agreement alone
  never removes the tag. Until then, do not take the unit from a missing
  tag.

## [0.1.0a19] — 2026-12-23

Joint torque on a robot software where nothing has confirmed it yet, a
page for the drives, and a console that tells the person at the cell what
to press. Read over CNDE, a controller's joint torque was held back, and
the console's Joint torque card was an empty box with no reason on it. The
reading is now drawn with the label "unconfirmed", and the gateway confirms
it by itself against the controller's own answer. The sections below this
summary are the full record.

### Highlights

**Joint torque that nothing has confirmed yet**
- It is shown with the label "unconfirmed": in the stream, on the Joint
  torque card and on the new Drives page. Nothing in the gateway relies on
  it while it carries the label.
- The gateway compares it with the controller's answer to
  `GetJointTorques(1)` while the arm is still and no program runs. Three
  matches confirm it for that robot software, and three mismatches in a row
  take it off the screen. A controller that answers the call with a fault
  is asked once.
- A card with nothing to draw says why.

**Drives**
- Diagnose > Drives shows speed, motor current, drive temperature and
  torque per joint, as the controller sends them over CNDE, and says where
  each unit comes from.

**What the console tells the person at the cell**
- Messages name the button to press, not the route to call.
- The Master card says who holds control and when it frees, the mode
  switch shows the mode that was chosen, and switching power from AUTO says
  that the controller is in MANUAL now.
- The page fits a phone and a pendant: Stop is on the screen, the jog pad
  is whole beside the arm, and a long list opens with a tap.
- After control ran out, the console calls the arm "already still" only
  when it was watching the arm.

**Events**
- An event filter names commands by the word the docs give:
  `?topics=motion`, `?topics=fault,watchdog`.

### Added
- **The gateway confirms a joint torque by itself.** Where the status data
  carries joint torque that nothing has confirmed on that robot software
  (over CNDE, and in the 657-byte frame on 8083), the label "unconfirmed"
  went away only when a person attested the field. The gateway now compares
  the reading with the controller's answer to `GetJointTorques(1)`, as it
  compares the position: every `cross_check_s`, while no program runs and
  the arm is still, only if the link is free and with the short background
  timeout. Three matches confirm the reading, and three mismatches in a row
  contradict it and take it off the screen. A match counts only when a
  joint carries at least 5 N·m, because six numbers near zero agree in any
  unit and order, and a turn is skipped when the stream's own two readings
  around the answer differ, so noise cannot contradict a reading that is
  right. A mismatch keeps both readings in the evidence.
- The vendor's Python SDK for robot software 3.7.6 to 4.0.2 does not send
  `GetJointTorques`; in the newest, the function of that name reads the
  status data. The controller answered the call on robot software 3.8.1.1
  and 3.8.5.1, on site; whether a later one answers it is not known. A
  controller that answers with a fault is asked once, and
  `GET /sensors/joint_torques` then says that only a person can confirm the
  reading. A reading that was checked on site, is confirmed or was
  contradicted is settled, and its controller gets no call from this.
- `GET /sensors/joint_torques` gains `last_comparison`: what the last turn
  of the comparison said, while the reading is unconfirmed.
- On the CNDE source, what the comparisons have shown is kept in
  `cnde_trust.json` for one robot software and dropped when the controller
  reports another. The 8083 store has always done this; the call that ties
  evidence to the robot software did not reach the CNDE store, because it
  asked for a frame length.
- **The console has a Drives page.** Diagnose > Drives shows, per joint and
  live, the speed, motor current and drive temperature the controller sends
  over CNDE, beside joint torque under the label it has on Operate. The
  gateway has carried these under `dynamics` since it reads CNDE, and no
  page showed them. A column with nothing to show says why: the robot
  software does not send it (the controller refused the name), the robot
  sent values that are not numbers, or the gateway is reading the status
  frame on port 8083, where it does not read them. Numbers that are no
  longer live, because the gateway fell silent or the robot stopped sending,
  stay on the page marked as the last ones received. Each column's name
  says where its unit comes from: the vendor's SDK gives deg/s and A, and
  none for the temperature. The same sentences are one tap away under the
  table, for a pendant with no pointer, and on a phone all five columns are
  on the screen.
- Console: switching arm power on or off from AUTO leaves the controller in
  MANUAL (the gateway switches power through manual). The page says so,
  because the controller ignores a program start in MANUAL without an error.
- `fws-console`: a browser that opens the gateway's address is sent to the
  console. Other clients still get the JSON descriptor at `GET /`.
- When the controller answers none of the start-up questions, the gateway
  prints one line that says to check power, cabling and the address given
  with `--robot-ip`.

### Fixed
- **An event filter names commands by the word the docs give.** A command
  reaches `/ws/events` and `/api/v1/events/stream` as `audit.<action>`, and
  the filter compared a topic with the first word of that name, which is
  `audit` for every command. `?topics=motion` delivered nothing, and the
  `?topics=fault,watchdog` the docs show delivered the faults and never the
  watchdog's stop. A topic is now a family or one kind: `motion` is every
  motion command, `watchdog` the watchdog's stop, `program` the commands on
  programs and the `program.state` edge, and `motion.stop` one command,
  with or without `audit.` in front. `audit` is still every command.
- The Python client's page showed `events(topics=["faults", "commands"])`.
  Neither word is a topic, so the example printed nothing. It shows
  `["fault", "watchdog"]`, and a test checks that every topic a page names
  can deliver something.
- **A joint torque nobody has confirmed yet is shown, labelled, and no
  longer missing without a word.** On the CNDE channel and on the 657-byte
  status frame the joint torque is `documented`: the controller sends it,
  and nothing has compared it on that robot software. The gateway held it
  back entirely, so the console's Joint torque card was an empty box with
  no reason on it, while the force block in the same position was drawn
  with the label "unconfirmed". The reading is now in the stream as
  `joint_torque_unconfirmed`, in `GET /robot/state` as
  `joint_torque_unconfirmed_nm` with `joint_torque_trust`, and
  `GET /sensors/joint_torques` returns it with `trust: "documented"` and a
  note. The console draws it with the same label. `joint_torque` stays
  `null` until the reading is confirmed, and the metric, the recorder and
  the ROS 2 bridge read only that name, so nothing relies on the
  unconfirmed number.
- A card with no joint torque or force to draw says why: the robot has not
  been heard yet, the numbers were not numbers, the reading did not match
  the controller's own answer, or this robot's status data holds none. On
  CNDE the card could not tell "no data yet" from "no such data", because
  it looked for the length of a status frame that CNDE does not have.
- `GET /sensors/joint_torques` named port 8083 and "cross-checked against
  GetJointTorques(1)" for every reading. It names the source the reading
  came from, and the cross-check only where one was made (the 433-byte
  frame). For a reading that was contradicted it answered 503 "no torque
  data"; it says the reading did not match and is not shown.
- With a label in it, the title row of the Joint torque and Wrist F/T cards
  broke its words in two ("JOINT / TORQUE", "10.0 / HZ"). The row now gives
  way as whole pieces, and the label and the rate are set as a word and a
  unit, not in capitals.
- A reading that rounds to zero is shown as zero. The console printed
  `-0.00` for a small negative joint angle, tool coordinate, force or joint
  torque, which reads like a small push the other way.
- Console: the mode switch shows the mode that was chosen. Right after AUTO
  was chosen the status frame could still carry MANUAL, and the page showed
  that: the switch went back to MANUAL over an arm in AUTO, and a press on
  MANUAL was then skipped as "already there". The page now reads the mode
  again while the gateway says the frame and the last change disagree.
  Measured on the simulator; how long a real controller's frame lags was not
  measured.
- Console: when another client holds control, the Master card says who and
  when it frees, and the button asks for control. Before, the card said "no
  control held" over a lease a closed tab still held, and the press answered
  "'motion' is already held".
- Console: on a phone the page is as wide as the screen: Stop was pushed past
  the right edge, and pages with two columns did not stack.
- Console: with no theme chosen the page starts dark at once; on a computer
  set to light it flashed light first.
- Console: on a laptop or tablet screen the jog pad fits without scrolling,
  so the wrist buttons are on screen next to the arm.
- `fws-console --help` names `fws-console` and says the console is at
  `/console/`.
- README: the state sample matches what the simulator sends.

### Changed
- `not_finite` names a joint torque that is shown as unconfirmed when a
  number in it is NaN or an infinity, as it already did for the force
  block. Before, an unconfirmed joint torque was never shown, so it was
  never named.
- Console: with no robot reached yet, the 3D view says the gateway cannot
  reach the controller instead of "values frozen", the frame rate shows a
  dash instead of the gateway's own 10 Hz, and the program state shows a dash
  instead of "null".
- Messages in the console name the button to press, not the route to call.
  "Switch to AUTO with PUT /api/v1/robot/mode" now reads "Switch to AUTO with
  the Mode switch on Operate". The gateway's JSON keeps the routes.
- Console: when the mode is not known yet, the page says to choose AUTO or
  MANUAL in the Master card.
- Console: on a phone the joint callouts start hidden, and on a wider screen
  they sit beside the arm instead of over it.
- Console: a watchdog stop with the arm already still says so, instead of
  reading like the arm was stopped mid-move. The console says it only while
  it has live data from the robot. When its stream had stopped, the gateway
  was repeating an old frame, the robot link was down or the joint positions
  were withheld, the card stays and says that the console cannot tell whether
  the arm was moving.
- Console, Programs: an empty controller list says why it can be empty, and
  offers the programs uploaded to this gateway.
- Console, Faults: a code with no advice yet says to note the code and the
  program line instead of leaving the cell blank.
- Console, Diagnose overview: findings are grouped into "Needs action",
  "Check once" and "For information", and long lists fold.
- Console, Templates: the MoveL banner says why MoveL is off and how to turn
  it on. An empty pose field links to Teach.
- Console, Setup: payload, tool and frame slots say they are slots on the
  robot, and list the slots this cell already uses.
- Console, Teach: Capture and point delete wait for control like the other
  buttons.
- Console, Controller and Updates: "Path" is now "Upgrade path", and lists
  say they can be tapped.
- A request to a route that does not exist answers with a pointer to
  `/openapi.json` and `/docs`.
- `fws.client`: a refused call without control says to wrap it in
  `with fws.control("<domain>"):`.

## [0.1.0a18] — 2026-12-23

One package, and a console laid out for the work. The operator console
ships in `fairino-fws`, with a quiet look and six sections. Under it, a
stop tries every step, a command is sent once, the path check lists every
move Lua would make, and text from outside does not become code. The
sections below this summary are the full record. 0.1.0a17 was not
published, so this release also carries everything listed under it.

### Highlights

**One package**
- `pip install --pre fairino-fws` installs the gateway and the operator
  console. `fws` is the gateway alone; `fws-console` is the same gateway
  with the console at `/console/`. The console was the separate package
  `fairino-fws-console`.
- Nothing in the gateway imports the console and `fws` serves no page, so a
  cell that runs `fws` runs what it ran before.

**A console laid out for the work**
- Colour means trouble. A healthy status is plain text, a warning is amber
  and a fault is red. A filled red button is a stop or a step that needs
  care, such as a delete or a write to the robot. The gateway's Stop is top
  right on every page.
- Six sections in place of a list of eighteen pages: Operate, Programs,
  Teach, Setup, Diagnose and Developer. Every page keeps its address.
- Programs, Teach and Setup are laid out for the work done on them. The arm
  in the 3D view carries each joint's angle and its room to the nearer
  limit. A Diagnose overview lists what needs attention, worst first.
- Teach follows its points: one written by a script, an agent or another
  console appears without a reload.

**A stop tries every step, and a command is sent once**
- A stop went past the errors the driver raises about a controller, and no
  others. Any other error ended it at the step that raised it: with a safe
  output value that is not a number in the settings, the program and the
  arm were never told to stop. Now what a step raises is that step's
  result, and the next step runs.
- Python's XML-RPC client sends a request a second time when its connection
  drops before the answer is back. With a relay in front of the simulator
  that passes a request on and loses the answer, `StartJOG` and
  `ProgramRun` were each carried out twice. Now only a read and a stop are
  sent a second time. Every other command is sent once, and its error says
  whether it is known that the controller carried it out. No Fairino
  controller was seen dropping a connection like this.
- An answer from the controller that cannot be read is a 503 with the
  reason. It was a 500, and it ended the capability sweep at start-up.
- The loops nobody waits on ask with the short background timeout: the
  zone monitor, the start-up capability sweep, the hand-guide monitor and
  the position cross-check. With a controller that does not answer, each
  held the one controller link for 2 s at a time, and a stop could wait
  behind it that long. Measured on the simulator; no robot was measured.

**The path check lists every move Lua would make**
- The check read a program line by line. Run in Lua 5.1, Lua 5.4 and
  LuaJIT 2.1, 17 of 26 small programs made a move that was not in the
  check's list, and each of those reports said `complete: true`. A move
  hidden like this started without the check of limits, floor and zones.
- The text is cut into Lua's tokens now, and the tests hold the check to
  what Lua 5.1 to 5.4 and LuaJIT 2.1 did, with 2,000 programs put together
  at random in each. What no reader of the text can follow is reported as
  unchecked. A call inside a string or a block comment is no target.
- Nothing here was measured on a controller, and which Lua a controller
  runs is not documented.

**Text from outside does not become code**
- A pose's note with a line break in it put a line of code into the program
  the gateway writes for that pose. Nothing ran by this alone: a person
  uploads and starts that program. One function writes every comment now,
  as one line of printable ASCII.
- A name that ends in a line break is refused. A number that is not finite
  is refused where it comes in: in a request, in `fws.toml` and in
  `io.json`.

**Evidence that is kept**
- The controller's log of a fault is no longer lost to the gateway's own
  limit on log fetches.
- Writing an audit record cannot break the command it describes. With a
  detail JSON cannot carry, a stop was sent and its answer was a 500. No
  call in the gateway passes such a detail today.

**When you upgrade**
- With `fairino-fws-console` installed, remove it first
  (`pip uninstall fairino-fws-console`), then upgrade. Both packages install
  the same files and pip does not know it.
- A program with a move the path check cannot follow reports `partial` and
  `safe_to_run: false` where it was clean before. A release of it needs
  `accept_unchecked` and a note. `POST /api/v1/execution/run` starts it as
  before.
- A move commented out with a block comment over several lines, or written
  in a string, is no target any more. A run that was refused because such a
  move could not be reached is not refused for that now.
- A program the gateway writes carries a `?` for a line break or a letter
  outside ASCII in a note, so the hash of such a program changes. A program
  of names and notes that were one line of printable ASCII is byte for byte
  the file it was.
- `NaN` or an infinity as the `ttl_s` of a lease is a 422. A config file
  with one does not start, and `fws --check` exits 2. A name that ends in a
  line break is a 422; what was stored under such a name is still loaded
  and can be listed, read and deleted.
- A command is not sent a second time when its connection drops. Its error
  says what is known: "It was not sent." or "It is not known whether the
  controller carried it out."
- A scheduled backup waits while a program runs or the program state cannot
  be read. `status.skipped` in `GET /api/v1/backups` says why.
- `pip install -e ".[dev]"` brings `lupa`, which the tests use to run real
  Lua. The gateway does not need it.

### Added

- The operator console ships in this package. It was the separate package
  `fairino-fws-console` up to its 0.1.0a5, and it moves here with its
  history. `pip install fairino-fws` installs two commands: `fws`, the
  gateway alone, and `fws-console`, the same gateway with the console at
  `/console/`. `fws` serves no page and nothing in the gateway imports the
  console, so a cell that runs `fws` runs what it ran before. The wheel
  grows from about 0.7 MB to about 3.4 MB, most of it the bodies of the
  eleven arms the console draws.
  ([docs/console.md](docs/console.md))
- Upgrading an install that has `fairino-fws-console`: remove that package
  first (`pip uninstall fairino-fws-console`), then upgrade this one. Both
  install the same files and pip does not know it. Removing the old package
  after the upgrade takes the console's page with it, and
  `pip install --force-reinstall --no-deps fairino-fws` puts the page back.
  `fws-console` prints both commands at start when it finds one of the old
  releases installed.
- Console: joint callouts on the arm. Each joint shows its angle and its
  room to the nearer limit at the joint in the 3D view. A box turns amber
  under 20° of room and red under 5°, the same thresholds as the bars in the
  Joints deck. A joint whose limit has not been read says "limit unknown".
  The Callouts button on the stage switches them off. They only read the
  newest frame; the Joints deck carries the same numbers for a screen
  reader.
- Console: a Diagnose overview. The first page of the Diagnose section lists
  what needs attention: the current fault, then every reading of the
  Controller page that is bad, a warning, or did not arrive, worst first.
  Both pages read through one function, so the overview cannot call a
  reading fine that it did not ask for: the power-up and upgrade rows are in
  the list too. It says that it covers those readings only, not the cell.
  No answer about the fault state is shown as unknown, never as "no fault".
- Console: calls written but not run, on the Release card. When the path
  check reports `written_not_run` (calls inside a string or a block comment,
  which Lua does not run), the card lists them under the path result with
  their lines. The line is a note, not an open check: nothing waits on it.
  With a gateway that does not send the field nothing changes.
- Console: a search button in the header opens the command palette (Ctrl K
  as before).
- Console: Geist and Geist Mono ship in the wheel (`fws_console/web/fonts/`,
  SIL Open Font License 1.1, see NOTICE). Nothing is fetched; the system
  fonts remain the fallback.
- Console: Teach follows its points while it is on screen. A point written,
  captured, renamed or deleted by a script, an agent or another console
  appears or goes without a reload. A burst is read once, when it is over.
  A point somebody has open stays open and stays where it is on the screen:
  its row carries go to and delete, and a row that slides under the pointer
  takes a press meant for something else. Where the list cannot be held
  still (it is shorter than its box), a press on a row's buttons in the
  first 0.6 s after the rows moved is not taken, and says so.

### Changed

- An audit record is plain data from the moment it is made, the same in
  memory, in the audit file, in `GET /api/v1/events` and on the event bus.
  What JSON carries is kept as it is, with a tuple as a list and `NaN` and
  the infinities as `null`. A detail JSON cannot carry (a set, a path, an
  exception) is kept as its text; it used to stay in memory as the object
  it was. `AuditLog.record()` returns the plain record.
- A number that is not finite is refused where it comes in: `NaN`,
  `Infinity`, `1e999`, and the texts `"nan"` and `"inf"` where a number is
  asked for. The reasons are under Fixed. This is what changes for a client
  or a site that had one:
  - `ttl_s` of a lease. An infinity was a long lease like any other and was
    cut to 600 s, with `ttl_clamped` in the answer of `POST
    /api/v1/control`. `NaN` on `POST /api/v1/control/heartbeat` renewed the
    lease for 600 s, the longest there is. Both are a 422 now. A number
    above 600 is cut to 600 as before.
  - `POST /api/v1/motion/preview` answers a joint that is not finite with
    the list every route's 422 carries (`loc`, `msg`). The answer was the
    driver's sentence.
  - A step of a sequence. `"ms": 1.5` was stored as 1 and `"speed": true`
    as 1 percent. Both are refused; a whole number is `2`, `2.0` or `"2"`.
  - A pose given as numbers in a template or a plan takes the `tool` and
    the `wobj` a stored pose takes, 0 to 15 and 0 to 14. Any whole number
    was taken.
  - `fws.toml` and the `FWS_` variables. TOML has `nan` and `inf` as
    numbers, and the gateway started with them. It now names the key and
    does not start, and `fws --check` exits 2.
  - `io.json`. A signal map with one in `scale`, `offset`, `min`, `max` or
    `safe_value` is not loaded, like any map that fails its checks: no
    signal is named, none of its safe values is driven on a stop, and
    health says why. A gripper definition with one in a condition is not
    used. A browser cannot write such a file through the gateway, because
    it sends `null` for these; a client that sends the token `NaN` could,
    and so can an editor.
  - `/ws/state?hz=` is not refused: a WebSocket has no 422 to give. `NaN`
    reads as no rate asked, and an infinity is the cap, as before.
- A name that ends in a line break is refused. A name check is a pattern,
  and each was written with `$` at its end, which in Python also matches
  before a line feed that ends the text. So `pick` followed by a line feed
  (`%0A` in a URL) was a name. Measured on the simulator, these stored one
  and answered 200: a pose, a sequence, a counter in a step of a sequence,
  a zone, a cell tool, a cell payload and a sanding recipe. A pose could be
  renamed to one, and the controller was asked to record a path under one.
  They answer 422 now, and the rename 409, as for any name it does not
  take. Why it mattered is under Fixed. A name that ended in a carriage
  return was refused before, and a program name by its `.lua` ending.

  What an older gateway stored under such a name is the cell's data, and a
  script that reads its names from a file line by line sends exactly such
  names. After the upgrade it is still loaded, and it can be listed, read
  and deleted by the same routes: a pose (which can also be renamed), a
  sequence, a zone, a cell tool, a cell payload, a recipe and a recorded
  path. A zone goes on protecting the cell; the zone file is read under the
  rule it was written under, because a zone file that cannot be read stops
  all motion. Two things such data no longer does: a recorded path is not
  replayed, since its name stands inside quotes in the replay program, and
  a sequence with a counter stored under such a name writes no program. The
  422 names the step.
- The path check reports the places where a program could make a move that
  is not written in it as a call. Each is one entry in `unchecked`, so such
  a report is `partial` and `safe_to_run` is false where both were clean
  before:
  - a motion function that is not called where it is named: kept under
    another name (`local m = MoveL`), passed on (`pcall(MoveL, ...)`), put
    in a table, or called through brackets (`(MoveL)(...)`);
  - a use of `_G`, `_ENV`, `getfenv`, `setfenv`, `load`, `loadstring`,
    `loadfile`, `dofile`, `require`, `debug` or `package`. A field of such
    a name (`t.load`), a table key and a question (`if debug then`) are not
    reported. A variable of the program's own named `load`, `debug` or the
    like is reported where its value is used, and the entry says to give it
    another name;
  - a program that gives the name of a motion call a meaning of its own
    (`function MoveL(...)`, `MoveL = ...`);
  - a subroutine call, `NewDofile(...)`: the moves of the other file are
    not in this program's text.

  Asking whether a function is there (`if MoveCart then`,
  `type(MoveCart) == "function"`) is not reported. For a program with one
  of these entries a release needs `accept_unchecked` and a note.
  `POST /api/v1/execution/run` starts it as before, because only a failed
  target blocks a run. Why is under Fixed.
- A motion call written inside a string or a block comment is no target of
  the path check any more, and the 3D preview does not draw it. Lua does
  not run it. The report names such calls in a new field,
  `written_not_run`: how many there are, the first 50 with the call, its
  line and whether it stands in a string or a block comment, and a note.
  `POST /api/v1/release/programs/{name}/check` keeps the field with the
  path result. A program with a move commented out in a block comment over
  several lines, or written in a string, has fewer targets than it had:
  such a move was solved like any other, and when it could not be reached
  the run was refused. It is not refused for that now. Why is under Fixed.
- `pip install -e ".[dev]"` brings `lupa`, which the tests use to ask real
  Lua what a program runs. The gateway does not need it.
- The console gets a quiet look. No route is new and every page keeps its
  address, so a link to `#audit` still opens Audit.
  - Colour means trouble. A healthy status cell in the header is plain text
    with no lamp; a warning is amber with a diamond and a fault red with a
    square. An ordinary tag, a switched-on switch, the lease ring and the
    headroom bars are neutral. The primary button is the brightest neutral,
    not blue. Green is left for a passed check. A filled red button is a
    stop or a step that needs care, such as a delete or a write to the
    robot; the gateway's Stop is always top right.
  - Six sections in place of a list of eighteen pages. The rail shows
    Operate, Programs, Teach, Setup, Diagnose and Developer. A section's
    pages are tabs above the page, and a section opens on the page last
    seen there. `g` then `1`–`6` jumps to a section.
  - One jog pad at a time. Joint and Cartesian share one pad, step and
    speed, so the pad no longer runs off a 1440 × 900 screen. Jog buttons
    are 44 px.
  - The fault band under the header carries the code as one filled block
    and takes its own row above the Operate zones, so the deck stays on
    screen while a fault is latched. The Diagnose entry on the rail carries
    a red mark for as long.
  - Release checks read as one line each: mark, name, evidence. Open is an
    amber ring, failed a red square, done a tick, and each line says its
    state in words for a screen reader. What a check found stands under
    that check: a target that cannot be reached is listed under Path check,
    where it used to follow the Approval line.
  - Neutral graphite grounds in both themes, 6 px corners, zones on Operate
    that meet on hairlines.
- Programs, Teach, Setup and the Diagnose overview are laid out for the
  work done on them. No route and no gateway call is new.
  - Programs is three columns: the list, the shown program's release checks
    with its source, and Run. A row is a name and a size; press the row to
    show the program, and its load and download buttons open under it. Run,
    Pause, Resume, Stop and the speed override stay on screen while the
    checks scroll. From 1750 px the source stands beside the checks.
  - Teach is three columns: the points, the path, and teaching by hand. The
    path is drawn flat, from above and from the side to one scale, with the
    sequence on screen as the line through its targets. The card says on
    the page what the drawing is not: the line is straight strokes between
    targets, not the path the tool takes, and nothing in it knows what is
    in the way. A point's joints, full pose and actions open under its row.
  - Setup shows payload, tool point and work frame one at a time, picked
    from a list of the three in the order to set them up, with what the
    controller holds now beside each.
  - The Diagnose overview lists recent faults: code, meaning from the fault
    table, when, and how many lines of the controller's log were kept. A
    code the table does not hold is shown without a meaning. The list holds
    the faults a log was kept for, so a fault whose log is still waiting to
    be fetched is named above it, with the reason. A warning on the
    overview wears the header's amber diamond.
  - A name is never cut. A program or point name too long for its column
    breaks onto a second line, so `…_start` and `…_end` stay two names.
  - Messages appear bottom right, and on Operate in the stage's top left.
    They used to cover Run, Refresh and Take control at the top right. At
    most two "new program on the robot" offers show at once; the rest are
    in the Programs list.
  - The file list of Developer → Develop is wider and shows sizes in kB.

### Fixed

- Console: a point written by a script or another console shows when Teach
  is opened again. Opening the page read the sequences anew but not the
  points, so the point was missing until the page was loaded again.
- Console: a count of dropped events is said whichever event carries it.
  The gateway puts the count on the next event it sends to a console that
  fell behind. The console read it only on an audit event it had no other
  use for, so a count that came with a fault, a program upload or the
  watchdog's stop was never shown. After a gap Teach reads its points again,
  since what was dropped is not known.
- Console: a slow answer no longer puts an older list of points back. Two
  reads of the points could answer in the wrong order, and the later answer
  won whatever it held.
- Console: a read of the taught points that fails no longer shows "no points
  yet". The list says that the points could not be read and why, and offers
  to read again. A list that follows its points reads them more often, so
  it meets a busy gateway more often.
- Console: the notice shown after a force-limit fault stays readable on a
  narrow screen. Its paragraph and four buttons shared one row, and at
  820 px the paragraph was a column about 150 px wide and 620 px tall. The
  paragraph now keeps a readable width and the buttons go under it when
  both do not fit.
- The controller log of a fault is no longer lost to the gateway's own
  limit on log fetches. The fetcher allows one fetch in 15 s. A second fault
  within those seconds, or the retry after a fault was reset quickly, was
  refused by that limit and never tried again, and `GET /errors/logs` said
  it was waiting for the fault to clear when the fault had cleared. Such a
  fetch is now tried again when the limit allows: twice at most, only when
  that is within 30 s, and not while a program runs, because what the
  download does to a running program has not been measured. A fault that
  was reset while its first fetch was still on its way gets its retry too,
  after the same question about a running program.
  When the gateway stops trying, the note says so and asks for a fetch by
  hand, and a fetch by hand ends that note. The refusals shown for a
  fault's log no longer end with "the upload was still rejected", which is
  true only where a rejected upload asked for the log.
- Writing an audit record cannot break the command it describes. The audit
  file is a side channel, and a file that could not be opened was counted
  and not raised. A detail JSON cannot carry was not: with an audit file
  configured, `record()` raised `TypeError` into the route and nothing was
  written. `POST /api/v1/motion/stop` records after it has sent its
  commands, so with such a detail the stop was sent and its answer was a
  500. A record in memory with a key that is no text made
  `GET /api/v1/events` answer 500 for as long as it was among the newest,
  with or without a file. No call in the gateway passes such a value (a run
  of the whole suite with every record tried found none); this is for the
  next caller that does. A value that is no JSON even as text, with a key
  that is no text or holding itself, is kept as the first 500 characters of
  its `repr`. The file sink also counts any failure now, not only one of
  the file.
- A slow call is published as an event only for the driver the process
  holds. The driver names every call that held the controller link for
  more than 0.5 s, and the gateway publishes it as `driver.slow_call`. The
  event bus is one per process, so a call of an earlier gateway's driver
  that ended after the next gateway was built was published to the new
  gateway's listeners and written into its event history. A process that
  runs one gateway, as the `fws` command does, is not affected: every
  report is published as before, a slow stop on shutdown included. In this
  project's test suite it happened once in a full run, and no test was
  seen to fail from it. The driver's own count, `slow_controller_calls` in
  `GET /api/v1/system/health`, keeps every call.
- The zone monitor no longer keeps the controller link busy to ask which
  arm this is. With `zones.model: auto`, the default, the zone guard needs
  the controller's model string and asked for it itself. The monitor asked
  on every pass, five times a second, until it was answered once, and with
  the full call timeout. Measured on the simulator, with the first zone
  stored while a program ran on a controller that ignored connects: each
  question held the one controller connection for 2 s, the driver counted
  three failed calls in 9 s and then treated the controller as
  unreachable, and the fault poller got one turn where it gets seven. No
  robot was measured. The start-up arm check asks the controller the same
  question in the background. It now tells the zone guard, so the monitor
  of a gateway that has learned its arm asks nothing, and watches a zone
  from the pass after it is stored. Where the monitor still has to ask, in
  a gateway started while its controller does not answer, the question
  carries the short background timeout (0.4 s) and is not counted as a
  failed call, and one that could not be asked is asked again after 2 s,
  not on the next pass. The routes ask as before, whenever they are called
  and with the full timeout, and what they learn serves the monitor at
  once. The stop the monitor issues with `zones.stop_on_entry` is not
  changed.
- A stop tries every step, whatever one of them fails with. The stop
  routine caught what the driver raises about a controller that refuses or
  does not answer, and nothing else. Any other error ended the stop at the
  step that raised it. The safe outputs are the first step: with a safe
  value that is NaN or an infinity in `[safety] safe_outputs`, which the
  settings took, the program and the arm were never told to
  stop, `POST /api/v1/motion/stop` answered 500, and the watchdog of a
  lapsed lease stopped nothing. Now what a step raises is that step's
  result and the next step runs. That holds for each safe output, for
  reading the program state and for `ProgramStop`, for `ImmStopJOG` and
  `StopMotion`, for telling the path runners, and for a tool on a network
  of its own whose thread cannot be started. A safe value that is not a
  finite number is not sent (an analog one was, as `<double>nan</double>`):
  its entry says so, and the readback says there is nothing to compare a
  reading with. An error nobody foresaw is reported with its kind, as in
  `error: RuntimeError: ...`, by the routine's own steps and by the steps
  other parts of the gateway add to it. What the answer reads back after
  the commands are out cannot fail it either: if the status stream cannot
  be read, `confirmed` and `outputs_confirmed` are `null`, both stop routes
  answer 200, and the watchdog still writes its `watchdog.stop` record.
- An answer from the controller that cannot be read is a transport error.
  An answer cut short or not XML, XML that is no XML-RPC answer, an XML-RPC
  answer whose pieces do not fit, and an HTTP status other than 200 left
  the driver as the error of whichever library met them (`ExpatError`,
  `ResponseError`, `ValueError`, `IndexError`, `TypeError`,
  `ProtocolError`). Routes are written for the driver's two errors, so they
  answered 500, and the start-up capability sweep gave up at the first one.
  These are now `Unreadable`, a `TransportError`: a route answers 503 with
  the reason, the sweep marks that one feature `unknown` with "could not
  read the answer" and goes on, and for a call that is not a read the
  message says that it is not known whether the controller carried it out.
  An unreadable answer does not count toward treating the controller as
  unreachable; an answer that stops coming is still a call that timed out,
  and counts. No Fairino controller was seen answering like this: the
  cases were made with a socket that sends such bytes.
- A command is put to the controller once. Python's XML-RPC client sends a
  request a second time when its connection drops before the answer is back
  (the far end closes without answering, or resets). The driver did not
  change that, and it dials anew for every call, so a connection that drops
  is one the controller accepted, and the first request may have been
  carried out. With a relay in front of the simulator that passes a request
  on and loses the answer, `SetSpeed`, `RobotEnable`, `StartJOG` and
  `ProgramRun` were each carried out twice, and when the second answer came
  through the caller saw no sign of it. The start of a software upgrade
  (`POST /system/updates/install`) was sent the same way. Now a read and a
  stop are sent a second time, once, and nothing else is: `ProgramStop`,
  `ImmStopJOG`, `StopMotion`, the safe outputs and the stop steps for
  hand-guiding and path recording. Every other command is sent once, and
  its error says what is known: "It was not sent." when no connection could
  be opened, and "It is not known whether the controller carried it out."
  after that, also when no answer came in time. What a read is goes by the
  command registry where it lists the call (`IsInDragTeach` is one,
  `GetTPDStartPose` is not) and by the name `Get...` for the controller
  calls it does not list. A socket kept from the call before is closed
  before the next call dials: whether the controller says that it closes
  its end is not on record, and a command written into a socket it had
  closed went nowhere. No Fairino controller was seen dropping a connection
  between taking a command and answering it.
- The capability sweep at start-up no longer holds the controller link for
  seconds when the controller does not answer. A sweep is 33 calls in a row
  on the one link, the fault read and 32 probes, and at start-up they were
  made with the full call timeout. A gateway started while a program ran on
  a controller that took no connects held the link for 2.0 s three times in
  its first 6 s, and those three failed calls made the driver treat the
  controller as unreachable, which is what ended the sweep. The start-up
  sweep now asks with the short background timeout, like the loops nobody
  waits on, and a call that fails with that timeout is not counted against
  the controller. So that something still ends it, a sweep ends itself once
  its calls have gone unanswered in a row for 1.5 s, from the start of the
  first that failed to the end of the latest. Any answer ends that run: a
  value, an error code, a refusal, also an answer that cannot be read. What
  the sweep did not ask is `unknown` with the detail `not asked: the
  controller had not answered for 1.6 s`, and it is asked when a route
  needs it, like any `unknown`. A sweep asked for with
  `POST /api/v1/capabilities/refresh` keeps the full call timeout and ends
  itself by the same rule. Measured on the simulator of robot software
  3.8.5.1 behind a door that ignores connects while a program runs, one run
  each. A gateway started during the run with one zone stored, over its
  first 30 s: the sweep was over after 1.6 s (6.0 s before), the longest
  hold of the link was 0.8 s (2.0 s), the controller was treated as
  unreachable for none of the time (7%), and the fault poller got 17 turns
  (13). A refresh asked for during the run: answered after 2.3 s and one
  failed call of 2.0 s (6.3 s and three, which left the controller treated
  as unreachable). What it costs: a probe the controller answers later than
  0.4 s is `unknown` after start-up, until a route needs it or a refresh is
  asked for. The FR20 has stalled for about 1.22 s every 15 s, during which
  calls to the controller wait (16 Dec 2026, not understood yet). With one
  such stall modelled on the idle simulator (connections taken, every
  answer held back for 1.22 s), 29 of 32 features were known after the
  sweep when it began at the sweep's sixth call and 30 when it began at its
  first. Before, all 32 were, after one call of 1.22 s. No robot was
  measured.
- A feature is no longer recorded as `absent` when the controller's fault
  state could not be read. Many getters answer an error code only because
  the controller is faulted, so a code is the firmware's "no" only when the
  fault read said there is no fault. When that read itself failed, the
  sweep took it for "not faulted" and recorded the code as `absent`, which
  is not asked again and makes a route say that the firmware lacks the
  feature. Now a non-zero code, -506 included, is `unknown` in that case,
  with the detail `returned error 14, and whether the controller was
  faulted could not be read -- inconclusive`, and it is asked again when a
  route needs it. The same holds when one feature is asked again and the
  fault read fails then. A call the controller refuses as an XML-RPC fault
  ("no such method") stays `absent`, as it does during a fault. With the
  short timeout at start-up the fault read fails whenever its answer takes
  longer than 0.4 s, which is why this comes with the entry above: on the
  simulator of 3.8.5.1, faulted, with every answer held back for 1.22 s
  from that read on, `frames.flange_pose` came out `absent` with the short
  timeout alone and is `unknown` with this.
- A number from outside is read where it comes in. Python's JSON reader
  takes `NaN`, `Infinity` and `1e999`, and a field that asks for a number
  takes those and the texts `"nan"` and `"inf"`. Whether one got through
  was left to each route, and to how its check happened to be written:
  `max(5, min(600, ttl))` makes 600 of NaN, `min(max(hz, 1), cap)` hands it
  on, and `z < floor` is false for every `z`. Now every model of the gateway
  refuses them, 113 in all: the request bodies, the settings, the signal
  map and the gripper definition. So do the three URL parameters that are
  numbers. `tests/test_numbers_from_outside.py` reads the routes from the
  OpenAPI document and the settings from their model and tries every number
  it finds, so a route or a setting that is added is checked without being
  listed. A field that takes any JSON value cannot be read that way: there
  are nine, and each has to be named there with the test that covers it.
- A limit of NaN limited nothing. NaN is neither under a minimum nor over a
  maximum, and two places took one for a limit. The settings: with
  `z_floor_mm = nan` under `[limits]`, the path check passed a target at
  Z 50 mm that it fails with a floor of 100, and reported the program safe
  to run. The signal map: with `"max": NaN` on an analog output, a write
  of 90 went out to the simulator where the same write with `"max": 50` is
  refused; the controller's own 0 to 100 percent still held. A gripper
  condition took NaN as well, and a `gripped_when` with one never held and
  never said why. All three are refused now, the signal map and the
  gripper definition both when they are saved and when the file is loaded,
  and a signal refuses a value that is not finite before it looks at its
  limits.
- A stored gripper definition that is not used says so. A definition in
  `io.json` that failed its checks read as no gripper, and nothing said
  why. `GET /api/v1/gripper/config` now carries the place and the reason
  in `stored_error`, and `GET /api/v1/system/health` warns until the
  definition is set again.
- A sequence step with a bad number is a 422 with the step named.
  `PUT /api/v1/sequences/{name}` answered 500 for `"ms": null`,
  `"ms": "abc"` and `"ms": NaN`, for the same in the other whole numbers of
  a step, and for `"speed": "abc"`. A counter's `value` is held within
  2^53 either way: past that, a number in the program no longer counts in
  ones.
- A whole number too large for a double is a 422. JSON as Python reads it
  makes a whole number of 400 digits an integer, and making a double of
  one raises. That answered 500 in a field of a template, in a pose given
  as numbers, in a hand-written answer for a draft, and in an argument of
  a raw call (`POST /api/v1/commands/{name}`,
  `POST /api/v1/invoke/{name}`). The `tool` and the `wobj` of a pose given
  as numbers answered 500 for `NaN`, an infinity and text, and `1.5` there
  was cut to 1.
- `/ws/state?hz=NaN` gets the default rate. NaN passed the clamp between
  1 Hz and the cap, so the pause between two frames was NaN seconds. uvloop,
  which this package's dependencies install on Linux, refuses such a
  pause, and so does asyncio from Python 3.13: the stream ended after its
  first frame, with a traceback in the log for every try (seen on 3.11
  with uvloop and on 3.13). asyncio's own loop before 3.13 takes the pause
  and ends it when any other timer is due, or at once when none is. `NaN`
  is what a page writes for 0/0.
- A scheduled backup starts only when the controller says that no program is
  running. A state that could not be read was taken for "not running". On
  the simulator of 3.8.5.1, with the controller ignoring connects during a
  run, a due pass went on to the backup: it held the controller link three
  times for 2.0 s, had three failed calls counted, which leaves the
  controller treated as unreachable, and ended after 14.3 s as a failed
  attempt, which the schedule repeats after an hour. Now that pass is
  skipped. When the status stream says that a program is running or paused,
  the controller is not asked at all (0.0 s). When the stream says nothing,
  it is asked once with the short background timeout: one hold of 0.8 s, no
  failed call counted. Either way the backup stays due and the controller is
  asked again on the next pass, a minute later. A state FWS does not know
  counts as not read, and a status frame that says "stopped" does not start
  a backup by itself. A skipped pass is neither an attempt nor a failure:
  `status.skipped` in `GET /api/v1/backups` says why, since when, how many
  passes in a row and when the controller is asked again, and is `null` once
  a backup was tried. `GET /api/v1/system/health` names the skipped passes
  in its warning about an old backup, and warns when no backup was made yet
  and passes were skipped for more than twice the schedule. A backup asked
  for with `POST /api/v1/backups` is as before. What it costs: a controller
  that never answers the question with a state FWS knows gets no scheduled
  backup, where it got one before, and health says so after twice the
  schedule. No robot was measured.
- Text from outside does not become code in a program the gateway writes.
  Such a program is calls the gateway builds, and comments that carry the
  names and notes people gave. A comment ends where its line ends, and a
  pose's note was written into one as it was given. Measured on a gateway
  running on the simulator: a pose with the note `left)`, a line feed,
  `SetDO(3, 1, 0, 0)`, a line feed and `-- (` put the code line
  `SetDO(3, 1, 0, 0)` into the answer of `POST /api/v1/poses/program` and
  into the program of every sequence that moves to the pose, and the
  program check had nothing against it: the line is a call like any other.
  A carriage return did the same for a reader that ends a line there, as
  Lua does. A note of two honest lines put its second line into the program
  as code that is no Lua. With a name that ended in a line feed (under
  Changed) the note behind it needed no line break of its own:
  `(SetDO)(3, 1, 0, 0)`. Nothing ran by this alone. The program is text a
  route answers with, which a person uploads and starts, and the line was
  in the text that person saw; under `release_mode: enforce` a person also
  previews and approves it. But a note is not where anybody looks for code,
  and whoever may save a pose could write into the program of someone
  else's sequence. No robot was part of the measurement.

  One function writes every comment now (`fws/lua_text.py`): as one line of
  printable ASCII, with any other character as `?`. The six places that put
  a name, a note or a label into a program use it: the program of poses,
  the program of a sequence, the go-to move, the replay of a recorded path,
  the lanes program and the template writer. The lines of a program are
  joined by one function, which writes no program if a line holds a line
  break. A counter's name is code, so it is read again where the program is
  written. Two tests read the package itself, and fail when a comment is
  put together anywhere else or a pattern handed to `re` ends in `$`.

  What changes in a program: a line break in a note is a `?`, and so is a
  letter of another script. `Übergabe links` used to make a program that is
  not plain ASCII, which the program check refuses; it reads
  `?bergabe links` now and the program passes. The note itself is stored
  and shown as it was given. A program of names and notes that were one
  line of printable ASCII is byte for byte the file it was, so its hash and
  its release record stand. A tab is not printable ASCII: it was written
  as it is and is a `?` now. Tests hold the hashes the commit before gave
  for the program of poses, of a sequence with every kind of step, of its
  step copy and of the lanes program.
- The short timeout of the loops nobody waits on goes by the command table,
  and no longer by the name of the call. It was given to every call named
  `Get*`. So the hand-guide monitor's question, `IsInDragTeach` once a
  second while somebody guides the arm, kept the full call timeout, and its
  failures were counted. On the simulator of 3.8.5.1, with the controller
  ignoring connects for 20 s during a session, it held the controller link
  for 2.0 s four times, and after the third the controller was treated as
  unreachable. Now it holds the link for 0.8 s each time, 13 times in those
  20 s, and no failure is counted. The other way round, `GetTPDStartPose` is
  named like a getter and the command table has it as a change: asked about
  a recording with no file it latched a fault on one cell. It was cut short
  when the path recorder's monitor ended a recording, and a call cut short
  after the controller acted is reported as failed when it happened. It
  keeps the full call timeout now, and a failure of it is counted like that
  of any command; this half is shown by tests on a clock and was not
  measured on the simulator. Of the 486 calls in the command table the two
  rules treat 27 differently, and the gateway makes these two of them on
  such a loop. What it costs: an answer to the hand-guide monitor's question
  that takes longer than 0.4 s now counts as no answer, which leaves the
  session as it is until the question is asked again a second later. And
  when the controller does not answer it, the path recorder's question holds
  the link for up to the full call timeout (`robot.rpc_timeout_s`, 5 s
  unless set) where it was cut short after 0.4 s, once per recording that
  its monitor ends. No robot was measured.
- The position cross-check asks with the short timeout of the loops nobody
  waits on, 0.4 s, the driver's number for them. It brought 1.0 s of its
  own. On the simulator of 3.8.5.1, with no program running and the
  controller ignoring connects, a turn of the check held the controller link
  for 2.0 s, and that is how long a stop could wait behind it; the check
  takes a turn every ten seconds unless set otherwise. Now a turn holds the
  link for 0.8 s. As before, such a turn is skipped and no failed call is
  counted. What it costs: an answer that takes longer than 0.4 s skips that
  turn's comparison, where one that took up to 1.0 s was used; the turn is
  neither a match nor a mismatch, and the next one asks again. No robot was
  measured.
- The path check lists every move Lua would make with a motion call it
  knows. It read a program line by line and took whatever followed `--` for
  a comment, which is not how Lua reads. Measured by running 26 small
  programs in Lua 5.1, Lua 5.4 and LuaJIT 2.1, with the motion functions
  replaced by ones that write down each call: in 17 of them Lua made a move
  that was not in the check's list, and each of the 17 reports read
  `no motion calls were found in this program` and `complete: true`.

  Ten were hidden by how the text was cut:
  - `--` inside a string, in either kind of quotes or in long brackets:
    `x = "--" MoveL(...)`;
  - a block comment in front of a move on the same line:
    `--[[ note ]] MoveL(...)`;
  - a carriage return, which ends a comment and a line for Lua. In a file
    with carriage returns for line ends, everything after the first comment
    was that comment;
  - a comment between the name and its bracket: `MoveL --[[c]] (...)`.

  Seven were moves made under another name: `local m = MoveL`,
  `_G["MoveL"](...)`, a table that holds the function, `pcall(MoveL, ...)`,
  `(MoveL)(...)`, `loadstring` and `rawget(_G, ...)`. Two more were found
  outside the 26. A move in a later argument of another move, which Lua
  makes first, was left out so as not to count it twice. And a program that
  only calls a subroutine (`NewDofile`) was reported as free of motion.

  `POST /api/v1/execution/run` checks the loaded program before it starts
  it, and blocks on a failed target. A move hidden in one of these ways was
  never a target, so it started without the check of limits, floor and
  zones, and a release record held a path check that had not seen it. The
  3D preview left out eight of the ten as well (not the two behind a
  carriage return). No robot was part of the measurement and nothing was
  measured on a controller. Which Lua a controller runs is not documented.

  The text is cut into Lua's tokens in one place now (`fws/lua_read.py`),
  by the rules that Lua 5.1 to 5.4 share, and the path check and the 3D
  preview ask there. A move behind a string, a block comment or a carriage
  return is checked, and so is one in the arguments of another call. What
  no reader of the text can follow is reported as unchecked (under
  Changed). The tests run each case in Lua 5.1, 5.2, 5.3, 5.4 and LuaJIT
  2.1 and hold the check to what Lua did. They also run 2,000 programs put
  together at random in each version: a report with nothing unchecked has
  to hold every move Lua made. The 55 different programs that the rest of
  the test suite puts to the check or the preview, programs the gateway
  writes among them, are read as before, and so are their heartbeat and
  step copies. A program of 543 KB with 3,000 moves is read for the check
  in about 0.4 s (0.35 s before) and for the preview in about 0.12 s (0.01 s
  before).

  Not in this change: the program check (lint) and the two functions that
  rewrite a program, for the heartbeat and for the step copy, still read
  line by line. Motion functions the path check does not know, the spline
  and external-axis moves among them, are still not looked for.
- A waypoint that is commented out is not part of the checked path. The path
  check took a call inside a block comment for a move when the comment ran
  over several lines: it read each line on its own, and a line in the middle
  of such a comment has nothing that marks it. It took a call written in a
  string for a move as well. Measured with a program of three moves, the
  second inside `--[[` and `]]` on lines of their own: Lua makes the first
  and the third. The check solved all three, and with zones it checked the
  way from the first to the second and from the second to the third. The way
  from the first straight to the third, which is what Lua asks the arm for,
  was not checked. The 3D preview drew all three. With the first move of a
  program commented out like this, the opening transit was reported to the
  commented move. And a move that had been commented out because it could
  not be reached still counted as a failed target, so the run was refused.

  Such a call is no target now. The path, the opening transit and the
  preview are those of the moves Lua makes, and the report names the call
  under `written_not_run` (under Changed). A block comment of one line and a
  line comment were read as comments before, and still are. The tests run
  the program in Lua 5.1 to 5.4 and LuaJIT 2.1 and hold the ways that are
  checked to the moves Lua made. No robot was part of the measurement.
- The 3D preview leaves out a waypoint with a joint that is no finite
  number. A joint written as `1e400`, or as 400 digits in a row, is infinity
  to Lua and to Python, and it reached the release view as `null` in the
  list of waypoints, for a page to draw. This did not come with the new
  reader: the preview took such a number before as well.

## [0.1.0a17] — 2026-12-23

Not published. Everything in this section shipped first in 0.1.0a18.

This release is about numbers. A number that is not a number is neither
sent to the controller nor passed on from it, a program is checked for the
robot software that will run it, and the simulator moves like the arm it
names. The sections below this summary are the full record.

### Highlights

**A number that is not a number goes nowhere**
- An FR20's status frame held NaN in all six numbers of its force block at
  a fault (robot software 3.8.1.1, 16 Dec 2026). The gateway handed it on:
  with that frame on the simulator, read routes answered 500 and the
  stream held a token that is not JSON, and with NaN in the joint positions
  a jog passed the motion guard and was sent.
- Such a reading is now withheld. `not_finite` names it and
  `not_finite_frames` counts the frames. While the joint positions are
  withheld, jogs, moves and program starts are refused; a stop is never
  refused. The gateway stops nothing on its own because of such a reading.
- NaN, an infinity or an integer beyond 32 bits in a request is never sent
  to the controller. The driver refuses before anything is sent, and the
  routes answer 422.
- Nothing the gateway writes as JSON holds `NaN` or `Infinity`.

**Checked for the robot software that will run it**
- The Lua check follows the connected controller. `MoveL` takes 30
  arguments on 3.8.1.1 and 3.9.8 and 33 on 3.8.5.1, each measured on an
  arm. The check held every controller to 33, so correct FR20 programs
  were refused: 13 of 15 files tried.
- `firmware` on `POST /api/v1/lua/lint` checks a program for another
  robot's software, and the measured counts are published over the API, in
  `docs/firmware-support.md` and in `docs/data/fairino-firmware.json`.
- `POST /api/v1/invoke/{name}` sends the numbers of a list in the type the
  controller takes. An FR20 on 3.9.8 refused a joint list or a pose as soon
  as one number in it was whole.

**The simulator moves like the arm it names**
- `fws --simulator` moves a real FR arm, the FR5 by default and
  `--arm fr20` for another, on the gateway's own chain. Its inverse
  kinematics are held to 67 answers from an FR20 on 3.9.8.
- The simulator names itself (`FWS-SIMULATOR`), and the startup model check
  says that agreeing with the simulator proves nothing about a real arm.

**What a gateway starts ends with it**
- The status reader, a waiting log fetch, the start-up sweep and the fault
  poller end with the gateway that started them. A deployment runs one
  gateway per process and behaves as before; a program or a test suite
  that builds several no longer finds one gateway's leftovers in the next.
- The simulator's `stop()` gives its threads and ports back. One stop takes
  0.02 s instead of 0.48 s.

**When you upgrade**
- A config file that sets `zones.model = "sim"` no longer loads. Remove the
  line; the simulator gets the body of the arm it names.
- The spreadsheet export of a recording has the same columns in every row
  and a new last column, `not_finite`. A reading that is not in a frame
  leaves six empty cells, where it used to become a column of its own.
- A reading in `/ws/state` or `GET /api/v1/robot/state` can be `null` while
  `not_finite` names it, as it already could when its place in the frame
  is not trusted. `GET /api/v1/sensors/force` answers 503 while the force
  is withheld.
- A program template's build reports a warning on robot software 3.9.8 and
  an error on 3.8.1.1: the writer writes `MoveL` with 33 arguments, which
  3.8.1.1 refused and 3.9.8 was never given.
- `fws.lua_lint.ARITY_RULES` is gone; the counts are in
  `fws.support_matrix.LUA_CALLS`.

### Added

- The simulator has the kinematics of a real FR arm:
  `fws.testing.kinematics.arm("fr5")` (or `"fr20"`, or any model
  `fws.arm_reference` has lengths for) moves the gateway's own chain from
  `fws/model.py`, with the flange and the active tool, angles in
  `fws.setup_math`'s convention. Its inverse solves in closed form from
  the reference joints, checks every answer against the gateway's forward
  kinematics, and answers error 112 outside reach or the joint ranges. An
  FR20 reading is pinned in a test: joints [0, -90, 90, -90, -90, 0] with
  the 128 mm tool give (-854, -166, 967, 180, 0, 90). It is held to 67
  `GetInverseKinRef` answers from an FR20 on 3.9.8
  (`tests/data/fr20_ikref_398.json`): the same joints for the 60 solved
  rows, the same codes for the 7 refused. Like the arm, it keeps the
  reference's configuration and answers 112 when that configuration has no
  joint set in range, rather than switching configuration. A fake of 3.9.8
  or later answers 38 for a target beyond reach, as the arm did.
- `firmware` on `POST /api/v1/lua/lint` and on the MCP tool `fws_lint_lua`
  checks a program for another robot's software. The answer says which
  robot software the program was checked for and where that came from
  (`firmware`, `firmware_from`), what the argument counts were held to
  (`argument_counts`), and whether unknown function names were checked
  (`function_table`). The release check's lint record has
  `argument_counts` too.
- The Lua argument counts measured on an arm are published, with how each
  is known: `GET /api/v1/system/support` (`lua_calls`),
  `GET /api/v1/system/profile` (`lua.argument_counts`),
  `GET /api/v1/lua/functions/{name}` (`argument_counts`), the table in
  `docs/firmware-support.md`, and `lua_argument_counts` in
  `docs/data/fairino-firmware.json`.
- `not_finite` and `not_finite_frames` say when a reading was withheld
  because a number in it was NaN or an infinity (see Fixed). `not_finite`
  names the readings withheld in the newest frame (`joints`, `tcp`,
  `joint_torque`, `ft`, and on CNDE `status.<name>` and
  `dynamics.<name>`), and is `[]` when all is well. `not_finite_frames`
  counts the frames so far that withheld one, and only grows. Both are in
  `GET /api/v1/robot/state`, `GET /api/v1/robot/status` and every
  `/ws/state` frame; `GET /api/v1/state` and `GET /api/v1/sanding/force`
  have the names, `GET /api/v1/system/health` has the count, and the count
  is the metric `fws_telemetry_not_finite_frames_total`.

### Changed

- `fws --simulator` moves a real FR arm: the FR5 by default, and
  `--arm fr20` (or any model `fws --arms` lists) for another. The fake
  controller uses `fws.testing.kinematics.arm()`, so `GetForwardKin` and
  `GetActualTCPPose` answer for the active tool (tool 1, 50 mm, as before),
  `GetActualToolFlangePose` answers for the flange instead of the tool point,
  the joint ranges are that arm's, and the model string names it. The
  console can draw the real body, the ROS 2 bridge's `fws_tcp` agrees with
  its URDF, and the setup page's angle check passes on the simulator.
- The simulator names itself: `GetSoftwareVersion` reports `FWS-SIMULATOR`
  where a controller names its QNX release (`/robot` shows it as `os`). The
  startup model check compares the simulator like any controller, and its
  verdict says that agreeing with the gateway's own simulator proves nothing
  about a real arm (`fit.built_in` stays `simulator`, and the record says
  `simulator: true`).
- Removed the schematic arm and the special cases for it: the zone body
  `sim` and `zones.model = "sim"` are gone. The simulator gets the body of
  the arm it names. A config file that sets `zones.model = "sim"` now fails
  to load; remove the line.
- A program template's build is checked for the controller's robot
  software. The writer writes `MoveL` with 33 arguments, so on a robot
  software measured with another count the build now says so: a warning on
  3.9.8, where 33 was never tried, and an error on 3.8.1.1, which refused
  33. On 3.8.5.1 nothing changes.
- `fws.lua_lint.lint_text` takes `firmware`. Without it a `MoveL` with 30 or
  33 arguments is a warning that the count depends on the robot software;
  it was an error for 30. `ARITY_RULES` is gone: the counts are in
  `fws.support_matrix.LUA_CALLS`.
- The spreadsheet export of a recording
  (`GET /api/v1/recordings/{name}?format=csv`) has the same columns in
  every file and every row. A reading that is not in a frame leaves its six
  cells empty; it used to become one column of its own (`ft` or
  `joint_torque` beside or in place of `ft1`..`ft6`). There is a new last
  column, `not_finite`, with the readings withheld in that row.

### Fixed

- The Lua check follows the robot software. It held every controller to the
  FR5's counts (`MoveL` 33), and `POST /api/v1/lua/lint` checked every
  program for v3.8.5.1 whatever was connected. An FR20 takes `MoveL` with
  30 arguments, so its correct programs were refused: of 15 FR20 program
  files tried, 13 were refused only for "MoveL arity: this firmware takes
  exactly 33 arguments, found 30". The lint route, the release check, program
  templates and `fws_lint_lua` now check a program for the connected
  controller's robot software, against counts measured on an arm with that
  exact build: `MoveL` 30 on 3.8.1.1 and 3.9.8, 33 on 3.8.5.1. A count the
  build refused is an error, a count from FAIRINO's manual that was never
  given to that build is a warning, and on a robot software with no
  measurements only what every measured build agrees on is held. Those 13
  files now pass for 3.9.8, and a miscounted `MoveL` is still an error on
  every robot software. The lint route asks the controller nothing: it uses
  the version the gateway already remembers.
- A gateway run closes the status reader it started. Shutdown closed
  whichever reader the process held at that moment, so a gateway started
  while another was still running (two `fws.testing.gateway()` blocks
  nested, or `create_app()` called inside a running app) left the first
  one's reader connected, or retrying its port every 2 s, for the life of
  the process. In a long test run that reader could take the status stream
  or an upload of a later simulator, and an unrelated test failed. A
  deployment runs one gateway per process and behaves as before.
- A fault's log fetch that is still waiting ends with its gateway. The
  fetch comes a few seconds after the fault, and nothing ended that wait
  when the gateway did. In a process that then built another gateway, the
  fetch went to that one's controller: in a test run, a later test's
  simulator was asked for its log. A gateway process that ends has always
  taken the waiting fetch with it, and still does.
- The simulator's `stop()` ends the threads `start()` made and gives its
  ports back. Two threads stayed behind waiting for a connection, three
  after a file transfer that was announced and never sent, and their ports
  stayed bound until the next connection to them. `stop()` also waited for
  the XML-RPC server's half-second poll. One stop now takes 0.02 s instead
  of 0.48 s. This project's suite starts about 1,200 simulators, and a
  full run took 10 minutes instead of 17 on the same machine.
- A simulator of robot software 3.9.8 or later waits up to 0.1 s for a
  half-close before the first frame of a status connection. Its first look
  came without waiting, so a client that hung up right after connecting
  got a frame whenever the simulator looked first. The controller sent
  such a client nothing (FR20, 17 Dec 2026). A test of this could fail on
  a busy machine, and a reader that half-closes by mistake could pass one.
  A receive-only client of such a simulator gets its first frame 0.1 s
  later than before. The default simulator, on 3.8.5.1, does not wait.
- The simulator's `stop()` returns on a simulator that was never started.
  It asked the XML-RPC server to leave a loop that had never begun, and
  waited for that for good.
- `POST /api/v1/invoke/{name}` sends the numbers of a list in the type the
  controller takes. A list argument went out as the caller wrote it, and a
  whole number in JSON is an integer. An FR20 on 3.9.8 answered
  `GetForwardKin` and `GetInverseKinRef` with
  `fault -501: Value of type INT supplied where type DOUBLE was expected`
  as soon as one number of a joint list or a pose was whole (four calls,
  23 Dec 2026), and the gateway answered 502. A browser cannot write
  `68.0`, so such a caller had no way through. FAIRINO's SDK coerces these
  lists before it sends them, and the gateway now does the same: 54
  commands have a list it sends as doubles or as integers, or a value it
  takes out of one (`fws/protocol/wire_elements.py`, read from the 24
  tagged SDK releases; `wire_elements` in `GET /api/v1/invoke/{name}`). A
  value that is not a number is refused with 422 before anything is sent,
  naming the element. Lists the SDK assembles value by value still go out
  as written. The simulator's `GetForwardKin` and `GetInverseKinRef` now
  refuse an integer as the arm did.
- A number XML-RPC cannot carry is never sent to the controller:
  not-a-number, an infinity, or an integer beyond 32 bits. Python reads
  `NaN`, `Infinity` and `1e999` from a request body, and the gateway passed
  them on as `<double>nan</double>`. `POST /api/v1/motion/move` sent such a
  pose to the controller's solver, and `POST /api/v1/invoke/{name}` sent it
  in any command. The driver now refuses before anything is sent, below
  every route and with full access too; the stop path is not checked.
  `/invoke` answers 422 and names the argument and the element (an integer
  beyond 32 bits was a 500), and the move, jog and preview routes answer
  422.
- A request body that fails validation is answered 422 when it holds `NaN`
  or an infinity. FastAPI's answer quotes the input, could not be written as
  JSON, and became a 500 with no reason. The number is now quoted as text.
- A reading that is not a number is not passed on. A status frame can carry
  NaN where a number belongs: an FR20's did, in all six numbers of its
  force block, at a fault (robot software 3.8.1.1, 16 Dec 2026, five times
  that evening, for 1 to 13 frames each time). The gateway handed such a
  reading on as it came. With that frame on the simulator,
  `GET /api/v1/robot/state` and `GET /api/v1/sensors/force` answered 500,
  and every `/ws/state` frame held the token `NaN`, which a strict JSON
  parser, a browser's among them, refuses. With NaN in the joint positions
  instead, eight read routes answered 500, and what compares numbers was
  wrong without saying so, because every comparison with NaN is false: a
  jog passed the motion guard and the soft-limit check and was sent, a
  stop's standstill check answered "confirmed", the position cross-check
  counted the frame as agreeing with the controller, and the force drift
  check answered "ok".

  The readers now hand on a reading only when every number in it is finite.
  Otherwise it is `null` under every name it has, as a reading whose place
  in the frame is not trusted already was, and `not_finite` names it (see
  Added). The other readings of that frame stand. From there:
  - jogs, moves and program starts are refused with 409 and the reason
    when the joint positions are withheld; a stop is never refused, and
    its `confirmed` is `null`;
  - the position cross-check has nothing to compare and does not ask the
    controller, and an answer of the controller that is not finite counts
    neither for nor against the frame;
  - `GET /api/v1/sensors/force` and `GET /api/v1/sensors/joint_torques`
    answer 503 with the reason and `not_finite` in the body;
  - the drift check says `unknown`, and the sanding force report says
    `absent` with the reason.

  Only NaN and the two infinities are withheld; a number too large to be
  true is still passed on. The gateway stops nothing on its own because of
  such a reading. Bytes it does not show (a place in the frame that is not
  confirmed on this firmware, or known to hold something else) are not
  named, whatever they decode to.
- Nothing the gateway writes as JSON holds `NaN` or `Infinity`. Answers,
  `/ws/state`, `/ws/events`, the event stream, the audit trail and the
  recordings write `null` for such a number, wherever it came from: a
  controller's answer to a read can hold one as well, and then
  `POST /api/v1/invoke/{name}` answered 500.
- The flight recorder keeps a frame whose joint positions were withheld. It
  dropped every frame without joint positions, which is right before the
  first frame and wrong for the rows a recording is for.
- The spreadsheet export of a recording no longer fails when a reading
  comes or goes during the recording. The header was the first row's, and
  a later row with other columns ended the export with a 500.
- `fws --simulator` stops what it started on every way out of
  `fws.cli.main()`. With `--check` or `--print-config`, with settings that
  do not load, and with a start the safety check refuses, the call returned
  and left the simulator running, and the simulated Modbus device with it
  when no config file was given. A command typed in a shell ends with its
  process, so nothing stayed behind there. A program that calls
  `fws.cli.main()` kept four threads and the listening ports of each such
  call for as long as it ran.
- The capability sweep at start-up ends with its gateway. It asks the
  controller one question per feature, 32 and a fault read, on its own
  thread, and went on asking after the gateway had ended. Now it makes no
  further call once the gateway has ended, and keeps nothing of a sweep
  that was cut short: the map of an earlier whole sweep stays.
  `Capabilities.probe()` takes the gateway's flag as `done`; called without
  it, it behaves as before. A deployment's sweep ends with its process, as
  it always did.
- A fault poll that is still out when its gateway ends is dropped. The
  poller asks for the fault code twice a second, and a call can wait 0.8 s
  on a controller that does not answer. A call that came back after the
  gateway had ended was still handled: its answer or its failure went into
  the fault record, and a fault code raised its edge, with a recording and
  a log fetch. In a process that had built another gateway by then, all of
  that landed on the new one: in this project's suite, a test that ended
  while the controller ignored connects left `ok: false` in the next
  test's record. A running gateway's polls are handled as before. A fault
  whose code arrives after the gateway has ended is not recorded by that
  gateway; before, it was recorded only if a poll happened to be out at
  that moment.
- The end of a fault poller's turn is left once its gateway has ended.
  Every turn ends by reading the stream's state, handing it to the edge
  detector and tying the status frame to the firmware. A turn could still
  get there after its gateway had ended: when its call had waited for a
  busy driver and given up, or when the gateway ended while its answer was
  being handled. The edge detector and the event bus are one per process,
  and a status reader that was closed keeps its last state. So in a
  process that had built another gateway by then, the old controller's
  program state would reach the edges the new gateway uses, and a
  `program.state` event would be published for a change the new gateway's
  controller never made. This was not seen to happen: a full run of this
  project's suite did not reach it once. An answer that came in time is
  still handled to the end. A gateway that ends in the middle of a
  poller's turn no longer gets that turn's stream and program edges;
  before, it got them only if a turn happened to be under way at that
  moment.

## [0.1.0a16] — 2026-12-22

This release is about the arm itself. It answers two questions for any FR
arm: what are its link lengths, masses and inertia, and where does each
number come from; and does the model FWS holds agree with the controller it
is connected to. The sections below this summary are the full record.

### Highlights

**Every FR arm, with its sources**
- Link lengths for twelve models, and link masses, centres of mass and
  inertia for eleven, each with its source and a trust level. This project
  measured the FR5 and the FR20; the rest is FAIRINO's published data, and
  where FAIRINO's own sources disagree both values are shown.
- A URDF for every model with no robot and no config (`fws --urdf fr10`),
  the same table over the API (`GET /api/v1/arms`) and as plain data
  (`docs/data/fairino-arms.json`). `docs/arms.md` explains it.
- `fws --check-urdf FILE --arm ARM` compares any URDF of an FR arm with the
  reference: lengths, centres of mass and inertia.

**The model is checked against the connected controller**
- At startup the gateway asks the controller's own forward kinematics and
  compares. The built-in chain is kept, replaced by the controller's own
  lengths, or withdrawn, and `fit.verdict` says which in one sentence, in
  the log and over the API.
- The active tool is kept out of the flange, nothing is concluded while a
  work frame is active, and a controller that was off, or a model that was
  refused, is asked again without a restart.
- The zone body of an arm with no shapes of its own sits on that arm's own
  joints and is reported as an estimate.

**ROS 2**
- A read-only bridge, `ros2/fairino_fws_bridge`: joint states, tool pose,
  TF, diagnostics and `robot_description` from a running gateway. It
  publishes only. Tested on the simulator with ROS 2 Jazzy, not yet on a
  real arm.

**AI assistants**
- A demo anyone can run with no robot: `python examples/05_mcp_demo.py`
  asks a read-only simulated cell eight questions through `fws-mcp` and is
  refused a move. `docs/mcp-demo.md` has the transcript of a real run.
- `fws_arm_model` gives an assistant the link lengths and where they come
  from, and `fws_robot_state` now reports mode, motion and program state
  with how far each can be trusted.

**Firmware and operations**
- The firmware table as plain data (`docs/data/fairino-firmware.json`),
  what the FR20 showed on robot software 3.9.8, and field notes from real
  controllers.
- The audit trail names the API key behind every command.

### Added

- Docs: "Field notes from real controllers", what an FR5 and an FR20 showed
  that the manuals do not say: the calls that take a controller down, why a
  stop can wait, what the upgrade to 3.9.8 changed, and how programs load.
- Every FR arm, without a robot. Link lengths for twelve models (FR3, FR3-C,
  FR3-MT, FR3-WMS, FR3-WML, FR5, FR5-C, FR5-WML, FR10, FR16, FR20, FR30),
  each with its source and a trust level: `measured` for the FR5 and FR20,
  `published` where FAIRINO's manual and URDF agree, `conflict` where they
  do not (FR5-C, FR5-WML; both values are shown), `single_source` for the
  FR3-MT. `GET /api/v1/arms/{arm}` returns one model, and
  `GET /api/v1/arms/{arm}/urdf`, `fws --urdf ARM` and `fws --arms` work with
  no controller and no config. `FwsClient` gains `arms()`, `arm()` and
  `arm_urdf()`.
- `docs/data/fairino-arms.json` holds the same table as plain data, and
  `docs/arms.md` ("Every Fairino arm") explains it, lists what is still
  open, and says where FAIRINO's own URDF files differ. Generated by
  `tools/gen_arm_data.py`; a test fails when either is stale.
- A fitted chain is compared with the published lengths. `GET /arms` and the
  startup log say whether a controller's own lengths agree with the table,
  and name the lengths that differ.
- Link masses, centres of mass and inertia tensors for eleven FR models,
  from FAIRINO's manual and Gazebo package, each in two frames: as FAIRINO
  prints it, and in the URDF link frame. `GET /api/v1/arms/{arm}` carries
  them under `dynamics`, and so does `docs/data/fairino-arms.json`.
  `fws --urdf ARM --dynamics published`, `?dynamics=published` on
  `GET /api/v1/arms/{arm}/urdf` and `FwsClient.arm_urdf(dynamics=...)` write
  them into the URDF with an effort limit per joint, for a simulator. Two
  models whose sources disagree (FR3-WML, FR5-C) are refused with the
  reason. None of it was measured by this project.
- `fws --check-urdf FILE --arm ARM` compares any URDF of an FR arm with the
  reference: link lengths, each link's centre of mass, each inertia tensor,
  and where each centre of mass lies against the file's own meshes. It
  exits 0, 1 or 2. FAIRINO's own URDF files place every link's centre of
  mass outside the link: the manual's numbers fit the links when read in
  each link's DH frame, and the files put them in the link frame as
  printed. Others reported this first (`frcobot_ros2` issues 42 and 46),
  and NREC's fork has a fix, which this check agrees with on the six
  standard models. `docs/arms.md` has the count for 22 of FAIRINO's files,
  the earlier reports and how to repeat it.
- `fit.verdict`: what the gateway found when it compared the arm with the
  connected controller, in one sentence. It is word for word what the
  startup log says, so `GET /model`, `GET /arms` and the log cannot tell
  different stories.
- A read-only ROS 2 bridge, `ros2/fairino_fws_bridge`: joint states, tool
  pose, TF, diagnostics and `robot_description` from a running gateway, and
  a wrench only when FWS trusts the force on this firmware. It publishes
  only and cannot command the arm. Tested on the simulator with ROS 2 Jazzy,
  not yet on a real arm (`docs/ros2.md`).
- MCP demo: `examples/05_mcp_demo.py` and docs/mcp-demo.md. An MCP client
  asks a read-only simulated cell eight questions and is refused a move, with
  the real transcript and a recording.
- MCP: `fws_arm_model` (link lengths and where they come from).
  `fws_robot_state` now also reports mode, motion and program state with how
  far each is trusted.

### Fixed

- A controller that names itself FR5 or FR20 no longer gets the built-in
  chain unasked. The gateway fits the controller's own `GetForwardKin`
  answers and compares: the built-in chain is kept when every length agrees
  within 0.5 mm, replaced by the controller's own lengths when they differ
  (an FR5 of another hardware generation has 155 mm to the shoulder and a
  130 mm wrist offset, not 152 and 102), and withdrawn when no FR chain
  reproduces the controller. The log says which, and `GET /model` and
  `GET /arms` report it under `fit`. The gateway's own simulator is
  recognised and keeps the model it is drawn with.
- On a replaced chain the zone body is no longer the shell fitted to the
  measured FR5 with no padding. Each shape is moved to the joint it sits
  at, and the body is reported as `estimated` and padded by 30 mm.
- The zone body of an arm fitted from its controller (FR3, FR10, FR16,
  FR30 and variants) sits on that arm's joints. It was the FR20's shapes
  where the FR20 has them: on an FR10 the upper-arm tube ran 300 mm past
  the elbow, and the elbow housing sat out there with it. The shapes are
  now moved to the arm's own joints, and an arm with wrist offsets no
  larger than the FR5's borrows the FR5's shapes, not the FR20's. An arm
  more than 5 % larger than the FR20 gets no body, and so no zone check,
  rather than shapes that are too small.
- A controller that was off or still booting when the gateway started is
  asked again every 15 seconds. Before, it was asked once: a model with no
  built-in chain then had no 3D view, URDF or zone check until the gateway
  was restarted.
- A chain is no longer fitted to answers that changed while the controller
  was being asked. `GetForwardKin` answers for the active tool, so a
  program switching tools between two of the twelve questions produced a
  mix that fits no arm. The first joint set is now asked again at the end,
  and two answers to it mean the controller is asked again later.
- The active tool is no longer part of a fitted arm's flange. An FR10 with
  a 128 mm tool active got a flange 234 mm out: the URDF's flange at the
  tool tip, and no zone shape over the tool. The gateway now reads the
  active tool's offset (`GetTCPOffset`) before its twelve questions and
  after them, and takes it off the end point. When the offset cannot be
  read, or does not account for the end point, the published flange
  distance for the model is used instead. `fit.flange` says which.
- With the tool's offset known, the flange distance of an FR5 or FR20 is
  compared with the controller like the other five lengths (`d6`), and
  replaced when it differs. On this project's FR20: 248 mm end point less
  the 128 mm tool is the built-in 120 mm.
- A model refused at startup is no longer gone until the gateway is
  restarted. Answers that no FR chain reproduces need not be about the
  arm: a controller setting that changes what `GetForwardKin` means reads
  the same. The gateway asks again every 60 seconds and serves the model
  as soon as the answers fit.
- Nothing is concluded about an arm while a work frame is active. What
  `GetForwardKin` answers under a work frame has not been established on
  hardware; if it follows the frame, one 100 mm above the base would have
  read as a 100 mm shorter column and replaced the chain, and any other as
  no FR arm at all, which withdraws the model. The gateway waits and asks
  again every 15 seconds, and the log says why.
- `GET /model` no longer describes a chain fitted at startup with the
  sample count and the verification of the FR5 this project measured.
- With the controller silent, `GET /model` and `GET /model/urdf` fall back
  to the measured FR5 chain, whatever chain the last controller left.
- The audit trail names the API key behind every command. Program runs,
  stops and error resets were recorded as "anonymous" even when the request
  carried a valid key; only leases, the sander and frame changes carried a
  label. A stop is still never refused for a missing or wrong key: with a
  valid key it is named, without one it stays "anonymous".
- `GET /model/urdf` answered with the FR5's chain when the controller named
  another FR model and no fit had run, for example because the controller
  was off when the gateway started. It now answers 404 like `GET /model`,
  and both name that model's published URDF.
- A compact arm is no longer read as the plain size: "FR5C-V1" and "FR3-MT"
  map to `fr5-c` and `fr3-mt`, so an FR5-C never borrows the FR5's measured
  chain.
- A double quote in `?name=` on `GET /model/urdf` ended the `<robot>`
  attribute early and gave a document that did not parse. It is now escaped.
- `GET /model` no longer says a built-in chain was fitted against "this
  controller's own GetForwardKin". It names the arm the chain was measured
  on (the FR5 or the FR20 this project runs) and points to `fit` for the
  connected controller; on the simulator the old wording was untrue. The
  FR20 no longer carries the FR5's console check: it says what was done on
  the FR20 (63 poses, and the reported flange pose within 0.01 mm). A
  fitted chain no longer says its flange distance is not part of the fit.
- Three documentation pages (WEBSOCKETS.md, events and observability,
  reference and deployment) still told WebSocket clients to put the API key
  in the URL. They now say what the gateway expects: `X-API-Key` from a
  program, the `fws.v1` and `fws.key.<base64url>` subprotocols from a
  browser. `?key=` is still read so that an older console keeps working,
  and a test keeps it out of the docs.

### Changed

- The firmware table is also published as plain data, for projects that do
  not run the gateway: `docs/data/fairino-firmware.json` holds every release,
  the shape of every call per release, and the 8083 status frame layouts with
  byte offsets. Generated by `tools/gen_firmware_data.py`; a test fails when
  it is stale. `docs/firmware-support.md` shows how to use it, and how to
  import the same tables in Python.
- 3.9.8 is expected to send a 657-byte status frame (measured on the FR20),
  so `GET /system/firmware` reports a frame of another length as a mismatch.
- The "upgrade target" status no longer says nothing was measured on a robot.
- Firmware table: what the FR20 showed on robot software 3.9.8 between 17 and
  22 Dec 2026 (the upload check that runs scripts against stubs, the Lua
  argument counts that ran, the 20-character program name, and what has and
  has not been timed for the stop), and one outside report about 4.0.2,
  marked as not measured here.
- `fws --version` prints the installed version without starting the gateway.
- The served URDF says in a comment where its joint limits come from, and
  takes joint speeds from the catalogue row of the arm it describes. An arm
  with a published chain says "PUBLISHED ... NOT measured" where a measured
  one says "MEASURED".

## [0.1.0a15] — 2026-12-22

The first release since August. It covers four months of work on two real
arms, an FR5 on robot software 3.8.5.1 and an FR20 that went from 3.8.1.1 to
3.9.8 on 17 December 2026. The sections below this summary are the full
record, newest first.

### Highlights

**Firmware differences, handled and published**
- One table of every release from 3.7.6 to 4.0.2 and what it changes,
  generated from the same data the gateway serves.
- A support matrix for robot software 3.7.6 to 4.0.2: what each release
  changes in call shapes, the status frame and Lua, and how far FWS has been
  proven on it (`GET /api/v1/system/support`, `docs/firmware-support.md`).
- A weekly watch on Fairino's releases that opens an issue with the call
  shapes that changed.
- Status frame layouts for 429, 433 and 657 bytes from one field list, with
  per-field trust: a field is used by a guard only once it is confirmed.
- CNDE (TCP 20005, robot software 3.9.5 and later) as a status source that
  names every field, at up to 125 Hz, with joint speeds, currents,
  temperatures, tool force and the controller's targets.
- Ready for robot software 4.0: command encryption is reported and does not
  block FWS.

**Reading a cell safely**
- One status document (`GET /api/v1/robot/status`), a power-up report, the
  controller's own log kept for every fault, a support bundle for bug
  reports, and an update center that shows every version on the controller.
- Durable alarm and command history, and kept, hashed backups that only read
  the controller. Backups keep what an upgrade resets.

**For AI assistants**
- `fws-mcp`, an MCP server that reads the robot, explains faults, lints Lua
  and drafts programs. It cannot move the arm.
- `docs/llms.txt`, `AGENTS.md` and a controller profile for generators.

**Setup, teaching and motion**
- Tool, work frame and payload setup; named poses; hand-guide mode and
  hand-guided paths; a teach, check, preview, approve and release flow.
- Keep-out and keep-in zones checked against every link.
- Named signals, Modbus devices and one gripper interface.
- Sanding: recipes, coverage, disc life, and a program from four taught
  corners.

**Stops and guards**
- A stop also drives every output that has a safe value, and a slow device
  cannot delay the motion stop.
- Force control: a block on force motion after a force-limit fault until
  the controller restarts, and a heartbeat inside generated programs.
- The controller's own comms-loss stop (3.9.4 and later) is reported and
  can be switched on.
- Installing robot software from FWS is off by default and guarded.
  Joint-drive firmware is never flashed from FWS.

**Security**
- WebSocket API keys move from the query string to a header, so they no
  longer reach the access log.

### Changed
- `GET /robot/state` says why `force_torque` is null: it adds `force_torque_unconfirmed` (the reading, until a person attests the force block on this source) and `force_torque_trust`. On CNDE the force block starts unconfirmed, so since the switch to CNDE `force_torque` has been null on the FR20.

### Added
- CNDE `dynamics` in the status snapshot, `/ws/state` and the flight recorder: joint speed, acceleration, motor current and drive temperature, drive torque, tool speed, the controller's computed tool force, the raw force sensor, and the controller's targets. Read by no guard until compared on a real arm. A release without a name drops it and reports `null`.

### Changed
- `server.state_stream_max_hz` and `server.recorder_hz` go up to 125, the fastest CNDE rate, so `/ws/state` and the recorder can carry every frame. They stopped at 100.

### Added
- `POST /api/v1/system/updates/install`, the update center's install step, off by default (`features.enable_controller_updates`). It installs a robot software or QNX package staged with `PUT /api/v1/system/updates/packages/{name}`. It needs the config lease, the typed text `install <package>`, the package's sha256, a disabled arm, no program running, no active error and fresh CNDE progress. It backs up the data source and user data first, sends the package once, starts the upgrade once and reports progress. Nothing is retried. Joint-drive boot-mode flashing stays refused.
- `GET /api/v1/system/updates`, the first part of the update center. It shows every version the controller reports: robot software, QNX, and the firmware and hardware of the control box, each joint drive and the end board. It also gives the release path to a target, following Fairino's 3.8.2 stepping rule, what each release on the way changes for FWS, and the checks to run before and after an upgrade. Read-only. Joint-drive boot-mode flashing stays refused.
- Faster live data. `/ws/state?hz=N` pushes up to `server.state_stream_max_hz` (default 50; 10 Hz when not asked), and `server.recorder_hz` sets the flight recorder rate (default 10, up to 100). With `robot.cnde_period_ms: 10`, CNDE delivers 100 frames a second.
- `GET /api/v1/robot/power-up`: what the controller can do by itself after a power cycle. It shows the loaded program and its state, and which configurable inputs (CI0-CI7) can start, resume or enable. With `?read_settings=true` it also shows the auto-load setting, read from the controller's user data package (`robotcfg/ex_device.config [TM_INIT]`, measured on the FR20 on 3.8.1.1 and 3.9.8); the controller has no direct read for that setting. Read-only.

### Fixed
- `/robot/status` program block: `file_may_be_cut` is true when the controller's program name filled its fixed-width CNDE field. The FR20 on 3.9.8 sends it 20 bytes wide, so `/fruser/miss_test7.lua` arrived as `/fruser/miss_test7.l`.

### Docs
- Deployment: how to update an install with a rollback point, and never to write a sudo password into a systemd drop-in.

### Added
- `GET /api/v1/system/support-bundle`: one zip for a bug report, with health, firmware, status, faults and kept controller logs as the gateway answers them, the configuration with secrets struck out, and the last 500 audit lines. Read-only.

### Changed
- Writing a tool slot reports the active tool before and after the write, and warns when the write changed it. On the FR20 (robot software 3.8.1.1) a tool write also makes that slot the active tool; the simulator now does the same.

### Added

- Robot software 4.0 readiness: `GET /api/v1/system/firmware` reports `command_encryption`, read with `GetTLSEnableState` on 4.0 and later and never asked of older releases. FWS uses neither encrypted port (8080, UDP 20007), so encryption does not block it. The vendor's 4.0.2 SDK keeps XML-RPC on 20003 and CNDE on 20005 in plain text.
- `GET /api/v1/robot/status` on CNDE adds what the 8083 frame cannot carry:
  - arm power (`enabled`)
  - the two safety stop inputs
  - the collision flag
  - `program` (current Lua line, file, abnormal stop, motion queue)

  Power, safety inputs and collision start as `documented` until a person attests them. `/health` reports `telemetry_source` and any CNDE refused fields and dropped frames.
- CNDE status channel (`fws/cnde.py`, `docs/cnde.md`): live status read from the controller's own named-field feed on TCP 20005 (robot software 3.9.5 and later). There is no frame-layout guessing, program state is always present, and the current Lua line and full program file are included. A data frame of the wrong size is dropped, never read. The new `robot.telemetry_source` setting chooses `8083` (the default), `cnde` or `auto` (CNDE where offered, else 8083; recommended from robot software 3.9.5). On the FR20 (3.9.8), joints matched 8083 within 0.0007° and TCP within 0.01 mm. Force and joint torque stay `documented` on CNDE until a person attests them. The simulator serves CNDE from 3.9.5. `tools/cnde_probe.py` compares CNDE with a running gateway's 8083 values on site, and only reads.

### Fixed (test fake)
- The 3.9.8 fake's half-close check used select(), which refuses file
  descriptors above 1023. A long CI run got there, the fake's frame thread
  died and the stream closed, failing test_it_streams_from_3_9_8 at random.
  It now peeks without blocking. A test holds 1100 descriptors to prove it.

### Added (AI assistants)
- `fws-mcp`, an MCP server (`pip install --pre "fairino-fws[mcp]"`). Twenty
  tools to read state, faults, frames, I/O, programs and firmware support,
  lint Lua, validate a program, compute forward kinematics and draft a
  program from a prompt. No tool moves the arm or changes the controller; a
  test fails if any tool sends a request outside the read and draft routes.
  Works with mcp 1.x and 2.x.
- AGENTS.md, docs/llms.txt (generated, checked in CI) and llms-full.txt on
  the docs site; a page for AI assistants with a which-tool guide.

### Added (backups keep what an upgrade resets)
- Every backup stores `gateway/controller_setup.json`: the active tool and
  its offset, every tool slot read by number (3.8.6 and later), the force
  sensor configuration, and the gateway's force zero. The FR20's upgrade to
  3.9.8 reset the tool table and the F/T settings, and neither is in the
  vendor archive. FWS does not restore this file; it is the record to put
  back by hand.

### Added (after the FR20's upgrade to 3.9.8)
- `GET /frames/tool-table`: does the active tool's offset match its slot read
  by number? The upgrade reset the slots while the active offset survived,
  and the controller's inverse kinematics (which use the slot) solved 128 mm
  low. `POST /sanding/program` refuses with 409 while they disagree, and
  sanding readiness shows a "Tool slot matches the active tool" item.
- `GET /frames/tools/{slot}`: one tool slot read by number (3.8.6 and later).
- The force signal reads `off` when all six values are exactly 0 for
  seconds: a sensor switched off or reset by an upgrade, never "no contact".
  Sanding readiness blocks on it.
- Support matrix: 3.9.8's tool table reset, its new F/T settings file, and
  that neither is in the vendor backup.
- The fake controller answers GetToolCoordWithID from 3.8.6, with
  `tool_table_reset` to model the upgrade.

### Fixed (status stream on 3.9.8)
- The 8083 reader no longer half-closes its socket after connecting. Robot
  software 3.9.8 answers a half-close by closing the stream without sending
  a frame (measured on the FR20 after its upgrade, 17 Dec 2026), so the
  gateway saw no telemetry and reconnected every 2 s. The reader stays
  receive-only by never sending; a test checks the source for that.
- The fake controller closes the stream on a half-close from 3.9.8
  (`closes_on_half_close`, set by `for_release`).
- Support matrix: the upgrade path from 3.7.8-3.8.1 goes through 3.8.2;
  3.9.8's half-close behaviour and its measured 657-byte frame.

### Changed (ready for 3.9.8)
- ProgramLoad names the program the way the controller's release wants it:
  the full path (/fruser/x.lua) up to 3.9.6, as measured on 3.8.1.1 and
  3.8.5.1, and the name only from 3.9.7, per Fairino's change log (not yet
  measured). An unknown release gets the full path. A load is accepted when
  the controller reports either form back; the "loaded without its folder"
  refusal applies only to full-path releases.
- `FakeController.for_release(version)` builds a fake of one release with
  its status frame: 429 bytes on 3.8.1, 433 on 3.8.5, 657 from 3.9.0. The
  fake pads frames longer than 433 with zeros, and from 3.9.7 runs only a
  program loaded by name.
- tests/test_release_398.py runs the gateway against 3.9.8: the 657-byte
  frame is read with the manual's layout, no program starts until the
  frame's joints are confirmed against GetActualJointPosDegree, and then a
  program loaded by name runs.

### Changed (global speed before a replay)
- A replay now sends the global speed again, right before it starts, with the
  value its duration and confirmation were worked out from. The pendant or
  WebApp can change it unseen and 3.8 cannot read it back.
- A replay is refused below a global speed of 10 % (`global_speed_too_low`):
  at 5 % an FR20 replay of a 20 s path ran 22 minutes with the controller
  answering no command. Slow the replay with its own speed instead.
- The fake controller records SetSpeed.

### Added (force: drift, a block set by hand, and a way back without a restart)
- `GET /api/v1/force/drift`: how far the sensor has drifted since this
  gateway last zeroed it (16 Dec: 0.8 N while idle in the air). At zero
  time the gateway keeps the pose and the reading just after; later, at
  the same pose (0.5 deg) with the arm still, the difference is drift:
  `ok`, `warn` from 1 N, `rezero` from 2 N. Anywhere else it answers
  `not_comparable`, because the tool's weight turns with the wrist.
- `POST /api/v1/force/control/block`: set the force-motion block by hand,
  for a fault this gateway did not see (the FR20 has not been restarted
  since the 17:39 fault, which came back at 23:06).
- A restart is not a production fix, so the block can also be cleared on
  a verify run: `POST /api/v1/force/control/allow-once` lets one named
  program move under force control once (10 min to use it; every other
  check still applies), and `POST /api/v1/force/control/verified` clears
  the block only if that run went through the gateway and no force-group
  fault latched after it started. All three are audited and send nothing
  to the robot themselves.

### Fixed (the sander's state across a restart and a lost link)
- On 16 Dec the sander's box dropped off the network (eth2 no carrier),
  and after a gateway restart the gateway no longer knew what it had last
  commanded, so every run had to be started on a person's word. The last
  sander command is now kept in `data_dir/sander_state.json`: a gateway
  restart does not stop a sander, so it must not forget one either.
- `GET /api/v1/sanding/sander` gains `state`: one answer (on, off or
  unknown) and where it comes from. With a network link it is read from
  the sander's own feed; when the feed is silent it is `unknown`, never
  off, with the last command beside it. Without a link it is the last
  command, marked as not read back and, after a restart, as recorded
  before it.
### Fixed (a fault that follows another)
- On 16 Dec the FR20 latched 1/20 (Cartesian overspeed) and then 1/149
  without reading healthy in between. Only the first change was an edge,
  so a force-group code arriving second never marked force control or
  the force-motion block. The poller now reports such a change as
  `fault.followed` (with `after`, the code it replaced; the first is the
  likely cause) and feeds it to the force-control record.
### Added (the sander's tail in the recipe check)
- The FR20 sander's tail hangs 11 mm above the pad face, out to 192 mm
  from the pad axis; a tilt lowers part of it (modelled as a full ring,
  because the tail's direction is only roughly known). The sanding
  hardware profile gains
  `tail_ring_outer_mm` and `tail_ring_above_pad_mm`, and the recipe check
  blocks a tilt at or past the angle where that ring reaches a flat
  surface (about 4.9 deg for the FR20 sander with a 127 mm pad), and
  warns within one degree of it. Edge passes with the low side past the
  part are not judged by this check.

### Added (no force motion after a force-limit fault until a restart)
- On the FR20 (3.8.1.1), after a 1/115 in the middle of a pressing
  stroke, the controller's own log showed every later move made with
  FT_Control on starting from a wrong first target from its planner (wrist
  to 0/90/0, J2/J3 jumping 12-17 deg). The speed check tripped (1/20) and
  the drives switched off (1/149). Force control while standing still was
  fine, and FT_Control(0, ...) did not clear it.
- Any force-group fault (1/113..1/118, 1/149) now sets a "force motion"
  block, kept in `data_dir/force_control.json` so a gateway restart does
  not forget it. While it stands, a program start reads the program back
  and refuses (409) one that moves with force control on, naming the
  first such move. Programs without force control, or standing still
  under it, still run. A program that cannot be read back is refused.
- `POST /api/v1/force/control/restarted` (confirm and a note): a person
  states the controller was power-cycled, which clears the block. It
  sends nothing to the controller and is audited.
- `GET /api/v1/force/control` carries the block as `force_motion`.
### Added (lint rules from the 16 Dec force faults)
- FT_Guard with a negative threshold is now a lint error: both margins are
  distances from the current force, and a negative one made an empty
  window that faulted 1/149 the instant the guard armed on the FR20.
- FT_Control with a positive Fz target (Fz selected) warns: pressing is a
  negative target on this site, so a positive one pulls or pushes the
  wrong way. Both rules check only the Lua shapes measured on 3.8.1.1
  (FT_Guard 26, FT_Control 24 arguments) and literal values.
### Added (the controller's own log, kept for every fault)
- On 16 Dec the cause of the FR20's 1/149 faults was found only in the
  controller's own log, by hand, hours later. Now, a few seconds after
  each fault's rising edge, the gateway fetches rblog.tar.gz and keeps it
  in `data_dir/fault_logs` with the lines that name a fault or an error,
  linked to the flight recording of the same fault. If the controller
  refuses the download while faulted, it is fetched again once the fault
  clears. A read; it changes nothing on the controller.
- `GET /api/v1/errors/logs`, `GET /api/v1/errors/logs/{id}` (the lines),
  `GET /api/v1/errors/logs/{id}/archive` (the whole archive) and
  `POST /api/v1/errors/logs` (fetch now, with a reason; audited).
- `[fault_logs]` settings: `fetch_on_fault` (on), `delay_s`, `keep`.

### Fixed (one file transfer at a time)
- The controller has one file-transfer service, and two transfers at once
  collided on site; an upload into a busy service once wedged a controller
  until a reboot. Nothing in the gateway stopped two at once: a program
  upload, a read-back for a run gate and a controller-log fetch could
  overlap. Every transfer (Lua upload and download, point tables, the
  controller log) now takes one gateway-wide slot. A second waits up to
  15 s, then is refused with what holds the slot and for how long.

### Added (the controller profile, for generators and agents)
- `GET /api/v1/system/profile`: one versioned, read-only document with
  what a program generator or a local agent must know about this
  controller: the arm, the robot software and how well it is proven, the
  status-frame layout and field trust, which RPC call shapes fit, the
  measured Lua table for this firmware (or a plain "none measured", never
  another firmware's), how far the fault table applies, the refused calls,
  what froze a controller on site, the stops that work without the gateway,
  and whether force control can be switched off here.

### Added (firmware support matrix and Fairino release watch)
- `fws/support_matrix.py`: which robot software FWS supports (`verified`,
  `upgrade_target`, `documented`, `unlisted`, `unknown`) and, per Fairino
  release from 3.7.6 to 4.0.2, what it changes for FWS. Per-firmware facts
  other code can switch on: `comms_loss_stop` (from 3.9.4) and
  `program_load` (`full_path` on 3.8, `name_only` from 3.9.7 per Fairino's
  change log). The test suite fails when the call table gains a release the
  matrix does not describe.
- `GET /api/v1/system/support` (read-only) and a short `support` block in
  `GET /api/v1/system/profile` (additive; `profile_version` stays 1).
- `tools/fairino_watch.py` and `.github/workflows/fairino-watch.yml`: every
  Monday, compare Fairino's SDK tags, change log and the distributor's
  download list with what FWS describes, and open one `fairino-release`
  issue per new release with the call shapes it changes, calls FWS sends
  first. Reads only.
- `docs/firmware-support.md`.

### Fixed (a 3.9 fault label on 3.8 firmware)
- Fault meanings now depend on the controller's robot software. The table
  is Fairino's 3.9.2 one; on older software a meaning is marked
  `certainty: "uncertain"`, and a code that firmware's own manual does not
  list gets no meaning at all. 1/149 on the FR20 (3.8.1.1) was shown as
  "joint status word feedback abnormal", a 3.9 label: the 3.8.1 manual has
  no such fault. It now reads "not in this firmware's manual; meaning
  unknown", keeps the 3.9.2 text aside (`table_3_9_2_says`), and carries
  what was seen on site: J5 moving smoothly to 90.000 deg in the
  controller's own fault recording, a commanded move, cause open.
- Every answer carries `certainty` (observed, documented, uncertain,
  unknown) and the `software` it was decoded for.

### Added (a heartbeat inside generated programs, off by default)
- Robot software 3.8 has no controller-side stop on lost communication, so
  nothing stops a running program if the Pi or the gateway dies. With
  `[heartbeat] enabled`, the gateway changes system variable 19 every
  0.5 s, and every program FWS generates and uploads (go-to, replay,
  template and prompt builds) carries a Lua watcher thread: when the counter
  stands still for 3 s it drives `[safety] safe_outputs` safe and raises a
  flag, and the check before every move ends the program. Programs a person
  uploads are not changed. `GET /api/v1/safety/heartbeat` shows it.
- NOT PROVEN on a controller, and therefore off: the Lua spellings, the
  aux-thread form, whether a program with a watcher ends by itself, and
  what it does to blending. `docs/heartbeat.md` has the bench test.

### Added (force control the controller may still have on)
- `FT_Control(1, ...)` stays on in the controller until `FT_Control(0, ...)`
  runs, and robot software 3.8 cannot read it back. After a force-group
  fault (1/113..1/118, 1/149) `GET /force/control` now says force control
  MAY still be on, the event stream publishes `force.control_may_be_on`,
  and the reset answer carries the same note.
- `POST /force/control/off` runs a one-line program with no motion in it
  (`fws_ft_off.lua`), only where the Lua form of FT_Control is measured
  (3.8.1.1, the FR20), only with the interpreter stopped and no fault
  latched, and with confirm=true. It reports "off" only after the program
  was seen ending with no fault.
- The Lua linter warns when a program switches force control on before (or
  without ever) switching it off. Helpers such as `force_on()` are followed.
- NOT CLAIMED: that a leftover mode caused the 1/149 faults on the FR20 on
  16 Dec 2026. Switching it off and on in the air was clean afterwards and
  1/149 still came back when force control started pressing. The cause is
  open.

### Added (a sanding program from four taught corners, dry run only)
- `POST /sanding/surface` measures the rectangle four taught poses describe
  and refuses points that are not one flat rectangle, or that were taught
  with the pad not lying flat.
- `POST /sanding/program` places the recipe's coverage lanes on that surface
  and returns Lua source: one joint move, then straight moves along the
  lanes, every target solved by the controller's own inverse kinematics.
  Today this is the DRY RUN only, lifted 20 to 300 mm off the surface, with
  no force call and nothing that switches the sander. Nothing is uploaded or
  run.
- NOT BUILT, on purpose: `mode: "contact"` is refused. FT_Control has no
  measured argument list on any firmware here, and it has to be proven by
  hand first. Straight moves stay refused while `features.enable_movel` is
  off.

### Fixed (a read of a tool input that does not exist)
- `GET /io/tool/digital/inputs/{index}` answers 422 for an index other than
  0 or 1 and does not ask the controller. OBSERVED on the FR20, one
  coincidence and not proof: a read of index 3 answered error 75 in the
  second the controller raised 7/7 "The tpd file creation failed".

### Fixed (a replay at 1.25% of its speed, and a silent controller)
- MEASURED on the FR20 (v3.8.1.1): the replay percentage multiplies the
  robot's global speed. With the global speed at 5%, Play at 25% took
  22 min 40 s for a 20.8 s path, and for that whole run the controller
  answered no command: three stops from the gateway timed out. With the
  global speed at 100% three replays ran correctly (25%: about 82 s, 100%:
  about 20 s), ended on the exact end point, and the controller kept
  answering. A stop pressed during a replay has not been tried.
- **The global speed is part of a replay.** `GET /robot/speed` gives the
  value last set through the gateway with its age (the controller is not
  asked; no read of it is known on this firmware). A replay is refused
  while it is unknown, and the confirmation names it, the resulting speed
  and the expected duration.
- **The confirmation before a replay says that stop from here may not
  work** and to count on the E-stop or the pendant.
- **A replay is followed until its program has really ended**, by the
  status stream, however long it takes. `GET /handguide/recordings` lists
  it under `replaying` with `controller_answers` and `stop_asked`; a stop
  that was sent no longer ends the follow-up, and a second replay is
  refused while one runs.

### Fixed (a replay that faulted and was reported as moving)
- Measured on the FR20 (v3.8.1.1), from the controller's own log: every
  replay was seen running and the controller raised 1/12 ("The contents of
  the tpd file are inconsistent") within a second, with no motion. The
  gateway answered "moving". The log shows why: the arm stood on the
  gateway's first 10 Hz sample, and the recording's own first point was
  15.6 mm and 1.5 deg away. The hand had moved the arm in between.
- **The start of a path is now the first point the controller recorded.**
  After a clean stop the gateway asks for it (`GetTPDStartPose`), solves the
  joints near its own first sample (`GetInverseKinRef`) and uses that for
  the start pose, go-to and the at-start check. A recording made before
  this is corrected at its next replay, which then asks for go-to again.
  NOT YET CONFIRMED on v3.8.1.1: the form of `GetTPDStartPose`'s answer.
  When the controller cannot say, the first sample is kept and the
  recording says so.
- **Replay now watches for a fault for 2 s after the start** and answers 502
  with the controller's fault text instead of "moving".
- **A path that has never completed a replay plays at 25% or slower.** It
  counts as completed when its program ended without a fault with the arm
  at the end of the path; a stop, a fault or an arm elsewhere proves nothing.
- **A recording the controller faulted on is not a recording.** A fault just
  after the start refuses it; a fault at the finish marks it bad, and a bad
  recording is not replayed.
- A recording that is being closed is reported as running (`closing: true`)
  until its saved copy exists. For a moment the list said "not recording"
  with nothing saved, which also failed a test by timing.
- The replay program sends `MoveTPD(name, 0, speed)` as both vendor examples
  do. It sent blend 1. `smooth: true` on the replay request sends 1. Whether
  blend 1 raised the fault is not confirmed.

### Fixed (a program load that failed without saying why)
- **A load while a program is running or paused is refused with 409 and a
  sentence**, before the controller is asked. Observed on the FR20
  (v3.8.1.1): a Load pressed while go-to was still running answered 502 once
  and loaded fine seconds later. The cause is inferred from the timing, not
  confirmed; the text of that 502 was kept nowhere.
- A failed load from the Programs page is recorded in the audit log as
  `program.load_failed`, with its status and text.
- The reason for every refused change, and for every 5xx, is written to the
  server log (`fws.refusals`). The access log kept only the status.

### Fixed (what a stop reports about its outputs)
- **A stop could report an output it had just switched off as still on.**
  The readback counted status frames newer than the stop REQUEST, so a frame
  from before the output command was sometimes read as the result. It now
  counts frames newer than the stop's commands, and keeps reading until the
  value read is the safe one or the window closes, also for a field whose
  position is not trusted on this firmware. The confirmation rule is
  unchanged: an untrusted position still confirms nothing.

### Fixed (programs that were accepted and never ran)
- **Go-to, replay and the Programs page loaded programs by bare file name.**
  Observed on the FR20 (v3.8.1.1) in the gateway log, not in a controlled
  test: the controller answers 0 to `ProgramLoad("fws_goto.lua")`, reports
  that bare name as loaded, answers 0 to `ProgramRun`, and runs nothing. The gateway reported "moving". Programs
  are now loaded by full path (`/fruser/<name>`), as the vendor SDK does.
- After a load the gateway asks the controller what it loaded and refuses to
  start anything else. After a start it watches for the interpreter to
  report running: go-to and replay answer 502 instead of "moving" when it
  does not, and `/execution/run` reports `seen_running`.
- `/execution/run` refuses a program the controller reports without its
  folder.
- The simulated controller now behaves as measured: a bare name is accepted
  and runs nothing. It used to add the folder itself, which hid this.
- Not yet confirmed on the arm: that a load by full path runs. That is the
  next supervised test.

### Added (hand-guided paths)
- **Record a hand-guided path and play it back** (`fws/pathrecord.py`,
  `/api/v1/handguide/recordings`). The controller records the path itself
  (`SetTPDParam`, `SetTPDStart`, `SetWebTPDStop`) and replays it from a
  generated program (`LoadTPD`, `MoveTPD` in `fws_replay.lua`). The gateway
  keeps its own samples from the status stream: they are what a person sees
  before a replay and what the joint limits and keep-out zones are checked
  against. The first sample is saved as the pose `<name>_start`.
- Recording starts only inside a hand-guide session, for the client that
  opened it. It ends on `POST /handguide/recordings/finish` (never gated),
  when hand-guiding ends, on any stop, after 300 s and on shutdown.
- A replay takes the motion and program leases, the `goto_enabled` policy,
  AUTO mode, a stopped interpreter, no fault, the arm within 0.5 deg of the
  start, and a confirmation.
- Not yet confirmed on our arms: no path has been recorded or replayed
  through the gateway on a real controller. The vendor states no maximum
  recording length.

### Added (sander over the network)
- **OnRobot Sander through its Compute Box's Ethernet port**
  (`fws/onrobot.py`, hardware field `sander_link`). `POST /sanding/sander/on`
  takes a target speed in rpm (1000 to 10000) and is confirmed from the
  sander's own status feed; `GET /sanding/sander` shows live speed,
  temperature and fault flags. A start is only sent while that feed answers
  and reports no fault.
- Every gateway stop tells the box to stop the sander (`SanderStop` in the
  stop result), from its own thread so a box that does not answer delays
  nothing. `fws/stopping.py`: `FIRST_ON_STOP` for such steps.
- The box's address must be a private IPv4 literal: its start command is an
  unauthenticated GET.

### Added (hand-guide mode)
- **Hand-guide mode** (`/api/v1/handguide`, `fws/handguide.py`): a person
  moves the arm by hand. Entering needs the motion lease, manual mode, no
  running program, no fault, a fresh status frame and a confirmation that
  shows the payload, with a warning when the payload is 0 kg or unreadable.
  `GET /handguide` lists what stands in the way. Leaving is never gated.
- Every stop that halts motion leaves hand-guide mode (`LeaveHandGuide` in
  the stop result), and so do a released or lapsed lease, a status stream
  older than 2 s and a gateway shutdown.
- `POST /handguide/points` saves the pose under the hand (`hg_001`, ...) and
  can append it to a waypoint sequence.
- `fws/stopping.py`: `AFTER_STOP` for steps other modules add to every stop.

### Removed
- `GET` and `POST /api/v1/teach/freedrive`, replaced by the routes above.

### Changed (one I/O name map)
- The separate I/O name map (`/api/v1/io/map`, `PUT /io/named/{name}`,
  `io_map.json`) is gone. Names, hazard marking and writes by name live in
  the signal map only (`/api/v1/io/signals`, `PUT /signals/{name}`,
  `io.json`). An existing `io_map.json` is not read; enter its names in the
  signal map.
- `GET` and `PUT /io/signals` report `stop_gaps`: hazard outputs that no stop
  makes safe.
- Generated sequence programs take their I/O name comments from the signal
  map.

### Security
- An API key sent as `?key=` on `/ws/state` or `/ws/events` was written to
  the access log, and from there to the journal. WebSocket clients now send
  it in a header: `X-API-Key`, or from a browser the subprotocols `fws.v1`
  and `fws.key.<base64url>`. `?key=` is still accepted for older consoles.
- The value of any credential query parameter (`key`, `token`, and similar)
  is struck out of the access log before the line is written. **A key that
  was used in a URL before this release should be replaced**, and the old
  log lines removed.

### Added
- Taking and releasing control are in the audit trail (`control.acquire`,
  `control.release`) with the client, its address, the domains and the
  lease time, and a `watchdog.stop` row says how long the lease was held and
  how often it was renewed. Heartbeats are not recorded.

### Fixed
- The status reader assumed the frame counter goes up by one per frame and
  reported every other step as lost frames. On the FR20 (v3.8.1.1) health
  showed 1081 of 1125 frames dropped on a healthy stream. The step is now
  learned from the stream (`counter_step`; on that firmware the counter is
  a clock tick, mostly 2 per frame); `dropped_frames` is `null` until
  it is known, or when the counter does not move, and is not carried across
  a reconnect. `frame_hz` reports the rate frames actually arrive at.
- Two archive transfers started together (a file listing during a backup, two
  backup downloads) could each prepare an archive and then collide on the
  controller's single transfer slot: one was refused or failed. Archive
  transfers now run one at a time across the process.
- A backup tries each bundle a second time before recording it as missing, so
  one bad transfer no longer makes a backup incomplete.

### Added (signals, Modbus devices, gripper)
- **Named signals** (`fws/signals.py`, `io.json` in `server.data_dir`): every
  input and output a program uses gets one name, on the controller (control
  box and tool I/O) or on a Modbus TCP device. `GET /io/signals` serves the
  map with the controller call for each signal, `PUT /io/signals` replaces it
  (config lease, confirm, reason, revision check). Two names on one address,
  an index the controller does not have or a writable input are refused.
- `GET /signals`, `GET /signals/{name}`: values with their source (`rpc`,
  `frame`, `modbus`), trust and age. Unknown is `null`, never a stale value.
- `PUT /signals/{name}`: write an output by name, only if the map marks it
  writable and the value is inside its bounds. Motion lease and confirm.
  An output marked `hazard` also needs a recorded reason to leave its safe
  value.
- `GET /io`: every controller input and output, named or not; `?verify=true`
  compares the status frame with the RPC answers and records the result as
  trust evidence.
- **Modbus TCP devices** (`fws/modbus.py`, `[[modbus.devices]]`): named in the
  config file only, read-only unless stated, refused at the controller's own
  address. `GET /modbus/devices`, `GET /modbus/devices/{name}/read`. No route
  writes a Modbus address by number.
- **One gripper interface** (`fws/grippers.py`): `PUT /gripper/config`,
  `POST /gripper/open`, `POST /gripper/close`, `GET /gripper/state`, for a
  controller-driven gripper or anything switched by named signals. A grip is
  `confirmed` only by a sensor; a part lost while closed is latched and
  published once as `gripper.part_lost`.
- Simulator: `fws.testing.fake_modbus.FakeModbusDevice`; the simulated
  controller gains tool I/O, `set_input()`, `hold_part()` and the I/O and
  gripper bytes of the status frame. `fws --simulator` adds a simulated
  Modbus device when no config file is given.
- Docs: `docs/io.md`.

### Changed (stop path)
- The stop routine also drives every signal that has a `safe_value`: tool and
  control-box outputs through the stop call, Modbus outputs from their own
  threads with a 0.5 s limit so a quiet device cannot delay the motion stop.
  `results` gains `safe_signals` and `safe_signals_after_program_stop` when
  the map has any. A stop does not open the gripper.
- Health no longer warns about missing safe outputs when the signal map
  provides some, and warns when `io.json` cannot be read.

### Added (teaching and release flow)
- **Waypoint sequences** (`/api/v1/sequences`): ordered steps over named
  poses with joint, linear and arc moves, blending, waits, input waits with a
  timeout, outputs, counted loops, counters and pauses.
  `POST /sequences/{name}/program` returns Lua with literal targets and sends
  nothing. Linear moves and arcs stay behind `features.enable_movel`; an
  unmeasured firmware is reported in `warnings`.
- **Release record** (`/api/v1/release/programs/{name}`): lint, path check,
  preview and approval, stored per SHA-256 of the bytes on the controller.
  `/execution/run` and `/programs/{name}/select` ask it before a start.
  `release_mode` is `advise` by default (reports, then runs); `enforce`
  refuses an unreleased version. A version registered as generated by a model
  always needs every check and an approval by another key.
- **Workflow policy** (`GET/PUT /api/v1/workflow/policy`): release mode,
  approvers, go-to switch and speed cap, home pose. A change needs the config
  lease, a confirmation, a name and a reason.
- **Free-drive** (`/api/v1/teach/freedrive`): guarded entry that shows the
  payload in use; leaving is never refused.
- **Go to a pose / return home** (`/api/v1/teach/goto`,
  `/api/v1/teach/return-home`): off by default; a checked one-line `MoveJ`
  program, AUTO mode only, speed capped, and refused when the move would
  enter a keep-out zone.
- **Step copy** (`POST /api/v1/teach/stepped`): `Pause(0)` after each motion
  line, because the RPC interface has no single-step command.
- `fws/programs_api.py`: `RUN_GATES` and `HOOKS["check_path"]` for other
  routers.

### Added (firmware versions)
- **Firmware detection and a per-release call table.** FWS reads the robot
  software version and checks every motion and configuration call against what
  that release expects (`fws/firmware.py`). The table covers all 24 releases
  Fairino has published an SDK for, 3.7.6 to 4.0.2, and is generated by
  `tools/gen_firmware_wire.py` (names and shapes only, no SDK source).
- `GET /api/v1/system/firmware` — version, support level, status-frame length
  check, and each gateway call beside the shape this firmware expects.
- `MoveL` is built per firmware: 12 arguments up to 3.8.1, 13 through 3.8.4,
  the 33-value list from 3.8.5. Before this, the list went to every firmware,
  including the FR20's v3.8.1.1, whose SDK sends 12 arguments.
- A motion call is refused on a firmware outside the table when its shape has
  changed between releases before; `[robot] trust_unlisted_firmware` overrides.
  Stops and reads are never held back.
- Capabilities carry `since` (the release that introduced the call) and the
  "absent" message names it.

### Added (sanding)
- Sanding (`/api/v1/sanding`, page at `/ui/sanding`): a hardware profile for
  the compliance device and the sander, recipes with physical checks against
  it, a removal index that follows pressure x speed x time, a coverage preview
  for flat panels, a disc wear counter, a force-signal verdict that calls a
  flat reading dead instead of 0 N, trace scoring, and a readiness list.
  Nothing here moves the arm. See `docs/sanding.md`.
- `POST /api/v1/sanding/sander/on` and `/sander/off`: switch the sander and
  select its speed (presets on digital outputs, or an analog output). Start is
  refused unless the sander's output is in `[safety] safe_outputs`, the motion
  lease is held and, where mapped, dust extraction reads on. Stop is never
  gated.

### Added (history and backups)
- **Alarm history** (`GET /api/v1/alarms`, `/alarms/summary`, `/alarms/{id}`).
  Every latched fault is one durable row: code and meaning, when it latched and
  cleared, how it was cleared, the arm's pose and program at that moment, the
  commands of the 30 s before, and the flight-recorder dump. A fault already
  latched at start-up is recorded; one that cleared while the gateway was down
  is closed. Codes missing from the shipped table are kept with their raw
  numbers.
- **Command and motion history** (`GET /api/v1/history`, `/history/motion`).
  The audit trail and the bus's edges in one sequence in
  `data_dir/records.sqlite3`, read by a cursor that survives restarts. Rows
  for commands that can move the arm carry the pose they started from. It no
  longer takes `[audit] file` for the trail to outlive the process.
- **Kept backups** (`/api/v1/backups`). Each backup is a directory with a
  manifest hashing every stored file and every file inside the controller's
  archives, so two backups can be compared by program. Unchanged controllers
  store nothing new. `[backup] enabled` takes them on a schedule, skipping
  while a program runs. Taking a backup only reads the controller.
- **Approved restore** (`POST /api/v1/backups/{id}/restore/plan`, then
  `.../restore`). Programs and point tables only. The plan shows what would be
  overwritten; the apply needs the plan, a one-time code written only on the
  gateway host, who approved it and why, both control locks and an idle
  controller. The current state is backed up and pinned first, and everything
  is read back.
- `EventBus.on_publish`: a hook that sees every event, for consumers that
  cannot accept a subscription's drop-oldest backpressure.
- Health reports `records` and `backups`, and warns when history rows were
  dropped or the last good backup is older than twice the schedule.

### Changed
- Simulator: the configuration bundle (`alldatasource.tar.gz`) is now a real
  archive with a placeholder member, so code that opens what it downloads works
  against it. Its contents are not a claim about the real bundle.

### Added (zones)
- **Keep-out and keep-in zones** (`fws/zones.py`, `/api/v1/zones`,
  [docs/zones.md](docs/zones.md)). Boxes, vertical cylinders and planes in the
  robot base frame, stored in `server.data_dir/zones.json`. Joint jogs,
  Cartesian jogs and absolute moves are refused (409, naming the zone and the
  link) when any part of the arm or the tool would come within
  `zones.margin_mm` of a zone anywhere along the path; program validation
  checks each literal target and the path between targets. Backing out of a
  zone the arm is already in is allowed. A move that cannot be checked (stale
  joints, no body geometry for the model, an unreadable zone file) is refused
  while enabled zones exist.
- `POST /api/v1/zones/check` (dry run), `GET /api/v1/zones/status` (live
  clearance and the body's capsules), and `zone.entered` / `zone.left` events
  from a live monitor; `zones.stop_on_entry` optionally issues the functional
  stop.
- **FR20 kinematic chain** in `fws/model.py`, and forward kinematics for both
  measured chains.
- This is an operational guard in the gateway, not a safety function, and it
  does not see the pendant, a running program or other clients. The
  controller-side layer is described beside it in `GET /api/v1/zones` and the
  docs.

### Added (trusted status, 10 Dec 2026)
- **Status frame layouts from one field list** (`fws/frames.py`): 433 bytes
  (v3.8.5.1), 429 bytes (v3.8.1.1) and 657 bytes (the vendor's V3.9.0
  manual). Offsets are computed; a new firmware is one table entry.
- **Per-field trust** (`fws/trust.py`): checked, confirmed, documented or
  contradicted. Confirmed and contradicted come from run-time evidence, which
  is kept in `telemetry_trust.json` under `server.data_dir`.
- `GET /api/v1/robot/status`: mode, E-stop state, faults, motion, I/O and the
  configured safe outputs, each null with a reason when stale or untrusted.
- `GET /api/v1/telemetry/layout`, `GET /api/v1/telemetry/raw`,
  `POST /api/v1/telemetry/trust/{key}/attest`,
  `DELETE /api/v1/telemetry/trust/{key}`.
- `GET`/`PUT /api/v1/safety/controller-watchdog` and
  `PUT /api/v1/safety/output-reset`: the controller's own stop on lost
  communication and its output reset on stop. **Not yet run on hardware.**
- `[safety] safe_outputs` accepts `kind = "tool_digital"` (tool flange DO).
- `[safety] telemetry_max_age_s`, `refuse_motion_on_mode_mismatch`,
  `stop_on_shutdown`, `cross_check_s`.

### Changed (trusted status, 10 Dec 2026)
- **Jogs, moves and program starts are refused (409)** on a stale status
  frame, an untrusted or unknown position, an active E-stop, drag mode, or a
  mode changed at the pendant. The last three apply only once their field is
  trusted on the firmware. Stops are never refused.
- **Stops report `outputs_confirmed`** (true, false or null) from frames newer
  than the stop. The note that outputs cannot be read back is gone: they can,
  once the field is confirmed.
- **A shutdown with a motion or program lease held runs the stop routine.**
- `GET /robot/mode` answers from the status frame (`source: telemetry-8083`)
  once the mode byte is confirmed, and adds `reported` before that.
- `/system/health` warns about a frame with no layout, stale frames,
  contradicted fields and a controller watchdog that is off or absent.

### Added (tool, frame and payload setup)
- Tool, work-frame and payload setup with guided teaching, saved to a cell
  model. A tool point is taught by touching one fixed pointer from four or
  more directions (`GET /api/v1/setup/flange` to capture,
  `POST /api/v1/setup/tool/solve` to see the fit), its direction by one or two
  straight moves, and a work frame by three touches. The gateway does the
  arithmetic itself rather than using the controller's point-teaching calls,
  so it is the same on every firmware and returns how well the points agree;
  points that disagree by more than 3 mm, or that were not tilted enough to
  determine the answer, are refused. A payload is a total or a list of parts,
  checked against the arm's maximum. Nothing here moves the arm.
- The cell model: `<data_dir>/cell.json`, served at `GET /api/v1/cell` with
  its schema at `/api/v1/cell/schema`. One file per robot holding named tools,
  work frames and payloads, how each was found, and whether it was written to
  the controller. Zones and I/O names are merged in from their own files on
  read. See `docs/setup.md`.
- `POST /api/v1/cell/{tools|frames|payloads}/{name}/apply` writes one entry to
  its controller slot. It needs the `config` lease held by the caller,
  `confirm`, and a reason, is refused while a program runs, and audits the
  value that was there before. The result says `verified: true`, `false`, or
  `null` when the firmware cannot be asked: controller software 3.8.x has no
  lookup by number, so only the active tool or frame can be read back.
- `GET /api/v1/setup/status` shows the controller's active tool, frame and
  payload next to the cell model and lists drift between them.
  `POST /api/v1/setup/rotation-check` tests the rotation-angle convention
  against the controller's own forward kinematics, without motion.

### Changed (stop path, 26 Nov 2026)
- **One stop routine** (`fws/stopping.py`) for `POST /motion/stop`,
  `POST /safety/stop`, the lease watchdog and a lease break: safe outputs,
  `ProgramStop` (unless idle), `ImmStopJOG`, `StopMotion`, runner aborts, safe
  outputs again. The open stop and the watchdog used to leave the configured
  safe outputs alone, so a stop or a dead client could leave a spray gun on.
- **Stops jump the queue and skip the circuit breaker.** The driver lock is a
  priority lock; stop calls go first and are sent even while the breaker is
  open. Ordinary calls give up with 503 (`LockBusy`) after about 10 s; the fault
  poller skips busy ticks.
- **Every write needs a lease** (`[safety] require_lease_for_writes`, default
  true): 428 without a token even when the domain is unheld. All routers use
  one gate, `ControlLock.gate`. **Breaking change** for clients that write
  without a lease (an older dashboard did): set the option to false until
  they are updated.
- **Breaking a `motion` or `program` lease runs the stop routine.**
- `POST /safety/stop` needs no API key, like `/motion/stop`.
- **Stop confirmation counts only fresh, new frames** (under 0.3 s old);
  frozen telemetry gives `confirmed: null`, never `true`.
- Health warns when `safe_outputs` is empty or leases are not required.

### Added
- **Programs from a prompt** (`[prompt]`, off by default; `docs/prompt.md`).
  `POST /api/v1/prompt` sends a request in plain words to a local
  OpenAI-compatible model, which answers with template parameters, a flat plan
  or "cannot", never Lua. The template build checks the answer and writes the
  program; failed checks go back to the model a bounded number of times. Every
  request leaves a draft (`/api/v1/prompt/drafts`) with the request, each
  attempt, the checks and the program hash. Drafts are dry runs unless the
  request says otherwise. `.../drafts/{id}/deploy` rebuilds,
  requires the same bytes, uploads with the program lease and never runs. A
  deployed program is registered with the release gate as generated: it does
  not start until check, preview and approval are recorded for those bytes,
  and the API key that asked cannot be the one that approves. The
  model address must be this machine or a private one unless
  `allow_remote_llm` is set.
- **Program templates** (`fws/templates/`, `docs/templates.md`): one checked
  program per job type, filled in by a form. `GET /api/v1/templates` lists the
  templates and their fields, `POST /templates/{id}/build` returns the plan,
  the checks and the Lua and uploads nothing, `POST /templates/plan/build`
  checks a plan that has no template, and `POST /templates/{id}/deploy`
  builds again on the gateway and uploads under the `program` lease. Nothing
  loads or runs a program. First two templates: `paint_rows` (strokes over a
  flat face from three taught corners, gun switched off the part) and
  `pick_place` (gripper on one output, optional grip-confirm and part-ready
  inputs, counted cycles). A process output is only written when it is in
  `[safety] safe_outputs`; targets and points along every straight move are
  solved through the controller; `lua` is null while any check fails.
- `POST /api/v1/safety/stop` — the stop an application should call. Drives the
  outputs named in `[safety] safe_outputs` to their safe value FIRST, then
  stops the program, then motion, then jogs. An arm at rest with the tool still
  firing is not stopped in any sense the operator cares about. Every step is
  attempted even if an earlier one fails, it is never gated by the control
  lease, and it always answers 200 with the per-step outcome.
- `[safety] safe_outputs` configuration: which digital or analog outputs a stop
  must make safe, and what value is safe for each (a normally-closed valve is
  safe at 1, not 0). Empty by default — FWS will not guess which output on your
  cell is dangerous.
- `POST /api/v1/lua/lint` and `fws.lua_lint`: a static firmware-legality check
  for controller Lua, offline and robot-free. Catches the `%` and `#` operators
  this parser predates, `os`/`io`/`require`, a bare `PrintMsg` (absent on
  v3.8.5.1), a `MoveL` that is not 33 arguments and a `MoveJ` that is not 29.
  Severities are evidence-based: `math.*` is proven, `string.*` only ever
  appears inside error paths that never fired. Validated against four programs
  that have painted parts on real hardware.

### Fixed
- The gateway went silent when the controller did. Every call is serialised
  through one driver lock and waits out its own socket timeout, so with the
  arm unreachable, callers queued behind the lock until the worker threads
  filled and FWS stopped answering HTTP entirely -- including `/openapi.json`,
  which needs no robot, and which is exactly what somebody reaches for when
  the robot has vanished. Measured on a live cell with the arm unplugged.
  The driver now fails fast after three consecutive transport failures and
  retries after a two-second cooldown; a controller that answers, even to
  refuse, resets it. `/api/v1/robot/state` went from timing out at 30 s to
  2.5 ms, and the console stayed usable throughout.
- Simulator: `fail_once()` reached only the methods that happened to record
  their calls, so a test asking "what if reading the fault state fails" got a
  healthy answer instead. Injection now wraps every registered method, and
  takes a `times` count — background pollers would otherwise absorb a single
  injected failure before the call under test.
- Simulator: the Lua compiler rejected the guarded-optional-call idiom
  (`if type(X) == "function" then X() end`) whenever the guard and the call
  were on different lines. That is how portable controller Lua is written, and
  the real controller compiles it.
- Simulator: `SetAO`, `SetToolDO` and `SetToolAO` were missing from the
  builtin table although the firmware has them at the probed arities, so
  analog and tool IO were reported as nil values.
- Simulator: system variables (`SetSysVarValue`/`GetSysVarValue`, slots 1–20)
  and `GetCurrentLine` were not implemented. They are the only shared memory
  between a running Lua program and the outside world on this firmware, which
  makes them the channel an application uses to command a running program and
  read its progress back.

All notable changes to FWS are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/), and the project follows
[Semantic Versioning](https://semver.org/).

### Fixed

- **A lease TTL above the cap is clamped and reported, not refused.**
  `POST /api/v1/control` with `ttl_s` above 600 s used to return 422 — and a
  client observed on live hardware then carried on without a token, every
  later load and run failing quietly. The grant now clamps to the cap and
  says so (`ttl_clamped: {requested_s, granted_s}`); the cap itself is
  unchanged.

- **A client can re-acquire its own live lease.** Acquiring while a lease
  for the same `client_id` is still live replaces it (new token, old token
  dead) instead of answering 423. A runner that crashed mid-hold could not
  get back in until its own lease lapsed — up to a full TTL of a blocked
  robot.

- **`/robot/enable` reports the mode it leaves the controller in.** Enabling
  passes through manual on the wire, which silently disarmed callers that
  then expected a program start to work. The response now carries
  `mode`, and `mode: "auto"` in the request re-applies auto after the
  enable (same `confirm` that enabling already requires).

- **A capability probed while the RPC channel was down heals itself.**
  `has()` re-probes an UNKNOWN verdict (rate-limited to once per 15 s per
  feature) instead of reading False for the rest of the session. The
  startup sweep once timed out on 29 of 32 features and `/robot/state`
  lost its `program` field for hours — while `/execution`, which asks the
  controller directly, answered fine.

- **Program upload is refused while a program is running or paused** (409).
  On v3.8.5.1 an upload into a running program stops it mid-move, and one
  that landed in the half-stopped state after a watchdog stop wedged the
  controller until a reboot. Stop the program first.

- **The disconnect watchdog stops a running program through the
  interpreter first.** A lapsed lease that held the `program` domain now
  issues `ProgramStop` (when a program is running or paused) before the
  motion cascade; a `StopMotion` cut straight into a program's move is what
  produced the half-stopped interpreter above. A lapsed lease that held
  only `program` no longer fires the motion cascade at all. Every outcome
  is in the `watchdog.stop` audit record.

- **Client heartbeat renews to the acquired TTL.** `FwsClient.control(ttl_s=…)`
  now echoes `ttl_s` on every heartbeat. The heartbeat route defaults to 30 s,
  so a lease acquired above ~90 s previously renewed *down* to 30 s and lapsed
  between beats (the client beats every `ttl_s/3`) — silently stopping the arm
  mid-hold. Covered by a new test that captures the heartbeat request.

### Known firmware behaviour (v3.8.5.1, measured, not fixable in the gateway)

- The program interpreter runs ahead of motion: a Lua `error()` thrown while
  a move executes kills that move silently. Probe reachability with a
  non-throwing IK check rather than `error()`.
- The state RPC reports `stopped` during every line-end pause, so poll
  position (back at home) rather than program state to detect completion.
- `StartJOG` with direction 0 (negative) produced no motion through the
  base/tool frames, and `max_dis` above roughly 10 mm was ignored; positive
  jogs in the tool frame reach the other directions. Under investigation.

### Added

- **A mode API — `GET`/`PUT /api/v1/robot/mode`.** The controller silently
  ignores program starts in manual mode (discovered on live hardware), and
  this firmware offers no way to read the mode: nothing in the 433-byte
  telemetry frame, no Get RPC. `PUT` switches via the wire command
  `Mode(0|1)` under the motion lock, with `confirm=true` required to reach
  auto (it arms remote program starts; manual, the disarming direction,
  needs none). `GET` answers from the last mode the gateway set this
  session, labelled `"last-set-by-gateway"` — before that, `mode` is `null`
  with a source saying why, never a guess. Raw `Mode` through `/invoke` now
  redirects to the typed route, which is what keeps that record complete.

- **Documentation site.** A mkdocs-material site (Quickstart, task guides,
  concepts, reference) builds `--strict` in CI and deploys to GitHub Pages. It
  sources the safety, versioning and WebSocket policies from the repository's
  own Markdown via `include-markdown`, so the published docs cannot drift from
  the files CI checks.

## [0.1.0a14] — 2026-08-15

### Added

- **API contract discipline.** `openapi.json` is now committed to the repo,
  and CI fails if the running app's surface drifts from it — so the API can
  only change through a commit a reviewer sees, even pre-1.0.
  `tools/check_contract.py` regenerates it (`--write`) and classifies a
  pending change as additive or breaking (`--since <ref>`), dependency-free.
- **`VERSIONING.md`** states the pre-1.0 promise: additive changes without
  notice, breaking changes allowed but never silent (changelog + CI
  classification).
- **`WEBSOCKETS.md`** documents `/ws/state` and `/ws/events`, which OpenAPI
  cannot describe. `/ws/state` gains `ts` and `age_s`, so a client can tell a
  fresh frame from a stale repeat without diffing values a parked arm sends
  identically.

### Fixed

- A test that exercised the `configure_app` seam mounted a route onto the
  shared app and never removed it, leaking it into later views of the API
  surface. It now restores the app's routes.

## [0.1.0a13] — 2026-08-15

### Added

- **A Python client library — `fws.client.FwsClient`.** The gateway's pitch
  is "drive the robot from any language, no vendor SDK", which was true of
  the wire and a half-truth in practice: every integrator reimplemented the
  same control-lease state machine, and three copies existed in this project
  alone.

  ```python
  from fws.client import FwsClient

  with FwsClient("http://localhost:8000") as fws:
      with fws.control("motion"):        # acquires, heartbeats, releases
          fws.enable()
          fws.jog(joint=1, direction=1, step=5)
      # released cleanly — no watchdog stop
  ```

  Dependency-free (urllib, not requests). Typed refusals — `NeedsLease`,
  `HeldByAnother`, `NeedsConfirm`, all subclassing `Refused` — carry the
  gateway's own wording. `control()` heartbeats at a third of the TTL and
  raises `LeaseLost` if renewal fails, rather than letting you keep
  commanding a robot the watchdog is about to stop.

- The four `examples/` now drive this client instead of a private copy;
  lease handling drops from thirty lines to three.

### Fixed

- `wait_until_idle` in the client polled `motion_done` before the controller
  had begun moving (it takes >270 ms to start), read the previous move's
  "done", and returned immediately. It now waits out the start latency.

## [0.1.0a12] — 2026-08-15

### Added

- **The typed gripper route** — `POST /api/v1/gripper/activate` and
  `POST /api/v1/gripper/command`. Open-and-close is a top-five request for
  any cobot gateway, and reaching it meant `POST /invoke/MoveGripper` with a
  ten-argument list in wire order and no bounds on any of them — one of
  which is how hard it squeezes.

  Every argument is bounded, rotation is sent as zeros (sending one to a
  gripper that does not rotate is not an accident to have), and the call is
  non-blocking so stop still works while it grips. Motion lease plus
  confirm; the refusal names the consequence rather than the rule.

  Gated on a **capability probe**, not a feature flag: this controller
  answers gripper getters with zeros when none is fitted, so a command would
  be accepted and silently do nothing. A missing gripper is now a clear 409,
  with `?force_probe=false` for a cell where the probe is wrong.

  `MoveGripper` is *documented*, not *measured*, on this firmware. The
  response says so in a `verified: false` field, and a test fails if someone
  measures it and forgets to update the note.

## [0.1.0a11] — 2026-08-15

### Added

- **`POST /api/v1/motion/move` — go to a pose, pre-flighted.** The single
  largest capability missing from this gateway. Every ingredient already
  existed; what was missing was a route putting them in the right order.

  Before anything is transmitted: the pose is six numbers; inverse
  kinematics solves it, so an unreachable pose or a singularity is refused
  here rather than discovered by the arm; every solved joint lands inside
  its soft-limit band with the standoff; the *target* TCP is above the
  configured floor; speed is inside the cap; the caller holds the motion
  lease and has confirmed. The command is audited *before* transmission, so
  a controller that wedges mid-move still leaves a record.

  Then one `MoveL` goes out, non-blocking — a blocking call would hold the
  RPC lock for the whole move and make a stop impossible.

  **Still off by default.** `features.enable_movel` stays false because this
  layout once produced an unintended ~300 mm motion and a controller fault
  on v3.8.5.1. It has since been read carefully from the SDK source, but
  that is not the same as verified on your hardware, and the difference is
  300 mm of arm travel. The refusal says so, with the evidence.

  It is not a path runner: trajectories belong in Lua on the controller.

## [0.1.0a10] — 2026-08-15

### Added

- **Prometheus metrics** at `GET /api/v1/metrics`. A cell gateway on a Pi is
  exactly what a plant scrapes, and every number already existed inside FWS
  — what was missing was a format anything could read. Exposed: the robot
  link (connected, frames, corrupt frames, frame age), the robot (faulted,
  error code, per-joint position and torque), the safety layer (watchdog
  health and errors, which lock domains are held), the record (audit events,
  durability, sink errors, events published, subscribers, fault dumps) and
  the probed capability counts.

  Hand-rendered rather than adding `prometheus_client` — a text exposition
  is a dozen lines and this gateway keeps four runtime dependencies. It is
  **not** on the always-open list: it carries live joint positions, and live
  state needs a key here. `/health` and stop stay open, so a failed scrape
  is still distinguishable from a dead gateway.

## [0.1.0a9] — 2026-08-15

### Added

- **A flight recorder for the arm** — `GET /api/v1/recordings`,
  `POST /recordings/start`, `POST /recordings/finish`, and per-recording
  download as JSONL or `?format=csv`.

  When something goes wrong on a cell running undocumented firmware, the
  question is always "what was the arm doing just before?" The audit trail
  says what was *commanded*; it never said where the arm actually was, how
  fast, or what the wrist felt. A rolling 60 s window of telemetry is now
  kept in memory and dumped beside the audit trail the moment a fault
  **latches** — on the rising edge, so the file holds the seconds *before*
  the fault. That needs no route: nobody is at a keyboard when a fault lands.

  Diagnostics never cost availability. The sampler reads the telemetry
  snapshot rather than tapping the parser, so it cannot slow the stream
  reader; a write failure stops the recording, counts the error and surfaces
  it in health rather than raising; and a recording name from a URL cannot
  escape the directory.

## [0.1.0a8] — 2026-08-15

### Added

- **Pushed events** — `WS /ws/events` and `GET /api/v1/events/stream` (SSE).
  To learn that a program finished, a fault latched, or the watchdog stopped
  the arm, a client had to poll or diff the 10 Hz telemetry stream and infer
  the edge itself. The watchdog stop was worse: it existed only as a line on
  stdout, so nothing could react to it.

  Two kinds of message go out: every audit record, so "who commanded what"
  arrives as it happens; and the edges the gateway is placed to notice —
  fault latched and cleared, program state changed, telemetry down and back.
  The first reading is never a transition, so restarting against a faulted
  controller does not announce a fault that did not just happen.
  `?topics=motion,fault` filters.

  **A subscriber that stops reading cannot slow down a command.** Each gets a
  bounded queue; on overflow the *oldest* events are dropped and counted, and
  the count rides on that subscriber's next event — so a consumer can never
  mistake a gap for quiet. `publish()` never blocks and never raises.

  The SSE form works from `curl`, so a shell script can react to robot events
  with nothing installed.

## [0.1.0a7] — 2026-08-15

### Added

- **The measured robot model, served as URDF** — `GET /api/v1/model` and
  `GET /api/v1/model/urdf`. No URDF matched to this firmware is published
  anywhere, and the vendor's rounded lengths are measurably worse than this
  controller's own, so RViz, Foxglove or a three.js scene can now draw this
  arm off `/ws/state` with nothing else installed.

  The chain is the measured one (59 `GetForwardKin` samples, 0.0000 mm RMS)
  and the joint limits come from the controller when it answers, falling
  back to a full turn rather than inventing a tighter bound — a planner that
  trusts a fabricated limit refuses reachable poses.

  The visual geometry is a primitive stand-in derived from the link lengths,
  said so in the document itself; `?visuals=none` omits it. The real meshes
  ship with `fairino-fws-console`. The chain is hardware-verified, but this
  *document* has not been checked in a URDF consumer against the live arm,
  and `/api/v1/model` says so.

## [0.1.0a6] — 2026-08-15

### Fixed

- **The watchdog stop leaves an audit line.** The gateway stopping the arm
  on its own — because a motion-lease holder went away mid-move — is the
  single most important thing the audit trail can hold, and it existed only
  as a `print()`. An incident review found the arm stopped and nothing
  saying who or why.

## [0.1.0a5] — 2026-08-15

### Added

- **Named poses, stored by the gateway.** A taught point is production data,
  and until now it lived in one browser's localStorage: it died with a
  profile, could not be reviewed or backed up, and no API client or CI job
  could see it. The controller cannot help — this firmware has no way to
  write a single named point into a point table — so the gateway keeps them.

  ```
  POST   /api/v1/poses/{name}/capture   record where the arm is now
  GET    /api/v1/poses                  list
  GET    /api/v1/poses/{name}           read
  PUT    /api/v1/poses/{name}           write explicitly
  POST   /api/v1/poses/{name}/rename    rename
  DELETE /api/v1/poses/{name}           forget
  POST   /api/v1/poses/program          generate Lua through named poses
  ```

  Kept as JSON in `data_dir` and written atomically, so a crash cannot leave
  a truncated file where the taught points were. A corrupt store starts empty
  and *keeps* the bad file rather than looking like someone deleted the
  points.

  Capture takes one telemetry snapshot, so a pose's joint and Cartesian
  halves cannot describe different positions, and it **refuses a stale
  frame** — the snapshot keeps its last values after the stream drops, so
  capturing without an age check would record where the arm *was*.

  Generated programs use literal joint targets, never point-table names, so
  `POST /programs/{name}/validate` can still solve every target backwards
  before anything moves. Generating never uploads or runs: generating is
  safe, running moves the arm, so they stay separate calls with separate
  gates.

## [0.1.0a4] — 2026-08-15

### Added

- **A supported test harness.** `fws.testing.gateway()` starts the fake
  controller, the driver, telemetry and the app on ephemeral ports and hands
  back a client, so you can test your cell logic against FWS in CI without
  hardware:

  ```python
  from fws.testing import gateway

  with gateway() as g:
      assert g.get("/api/v1/state").status_code == 200
      g.controller.trip_fault()
  ```

  The fake was always the strongest thing FWS shipped, but using it took
  private knowledge that lived only in this repo's test wiring. A pytest
  plugin (`pytest_plugins = ["fws.testing.pytest_plugin"]`, then the
  `fws_gateway` fixture) comes with it, and `FakeController` gains a
  **frozen** scenario API: `trip_fault`, `clear_fault`, `set_joints`,
  `set_force`, `corrupt_next_frame`. Everything else on that class stays an
  implementation detail.

- **`examples/`** — four runnable programs covering reading state, jogging
  under a control lease, the whole generate → upload → validate → load → run
  loop, and fault handling. Each starts its own simulated gateway, or takes
  `--url` to run against a real one. CI runs all four, so they cannot drift
  from the API.

### Fixed

- `MoveJ` was missing from the simulator's Lua builtin table although
  `lua_firmware` records it probed present at arity 29, so the fake rejected
  correct programs with "attempt to call global MoveJ".
- The harness gives each gateway a temporary `data_dir`, so running one no
  longer writes an upload index into the caller's working directory.

## [0.1.0a3] — 2026-08-15

### Fixed

Three promises the gateway made and did not keep — the failure mode this
project condemns everywhere else.

- **`limits.z_floor_mm` now protects something.** The floor was configurable
  and documented ("refuse any commanded pose below this TCP height") and
  enforced nowhere: `pathcheck.validate` grew a `z_floor` parameter that no
  call site ever passed, and the Cartesian jog never checked height at all.
  Both routes honour it now. The jog solves its target *forward* rather than
  adding the delta to the current Z — a tool-frame Z step is not a base-frame
  Z step, and a floor that only works in one frame is worse than none — and
  refuses when a configured floor cannot be checked.

- **The audit trail can be durable.** `AuditLog` accepted a file path that
  nothing ever passed, so every trail died with the process. `audit.file`
  (relative paths resolve against `server.data_dir`) wires it, and
  `GET /system/health` reports `file`, `durable` and `sink_errors`. The
  sink's own comment claimed its failures were "visible in health" while
  nothing counted them; they are now counted and warned about.

- **The typed motion routes are audited.** Jog, linear jog, servo enable,
  error reset and stop recorded *nothing* — only the router-based surfaces
  had been given the recorder — so every command the console can send was
  invisible to the trail that exists to answer "who commanded what". Stop
  records after the stop, deliberately: nothing sits between a stop request
  and the stop.

## [0.1.0a2] — 2026-08-15

### Added

- **`features.full_access` / `--full-access`: developer mode.** One switch
  that takes every software guard off at once — no control lease, no
  confirmations, no jog bounds or soft-limit pre-flight, all 594 commands
  callable raw including the ones normally refused at both the HTTP and
  driver layers, the optional feature flags and controller services forced
  on, and the startup safety refusals downgraded to printed warnings.

  It is **off by default**: a default install behaves exactly as before, and
  the guarded behaviour stays under test. When it is on, the startup banner,
  `GET /` and the config summary all say so.

  **This removes the rails that stop a mistake from reaching the
  controller.** A wrong argument can power the controller off one-way or
  write firmware, with no remote way back, and a runaway move is stopped
  only by the physical E-stop. Use it on a cell you control physically. FWS
  remains not a safety device; see SAFETY.md.

- The simulator now answers `?source=controller` file listings from its own
  stores, building a real `fr_user_data.tar.gz` from whatever has been
  uploaded to it. Point tables and pendant-written programs enumerate
  against `fws --simulator` exactly as against hardware.

### Changed

- Jog `step` and `vel` ceilings moved from the request models into the
  handlers, so `full_access` can lift them. `direction` keeps its model
  bound: that one is about meaning (a truthy `-1` jogs positive), not
  magnitude.

## [0.1.0a1] — 2026-08-15

FWS is an API-only gateway; user interfaces live in separate packages.

### Added

- `fws.cli.main()` accepts a `configure_app` callback, invoked with the built
  application and resolved settings after all startup checks pass and before
  the server starts. This is the seam a separately installed package (such as
  `fairino-fws-console`) mounts extra routes through, without reimplementing
  argument parsing, simulator wiring or the safety checks.

### Removed

- The built-in jog console. `GET /` now returns a JSON service descriptor
  instead of an HTML page. The operator UI moved to its own package,
  `fairino-fws-console`; installing it restores a UI at `/console/`, and the
  gateway itself no longer ships any.

### Fixed

- Capability probing is now **fault-aware**. Many getters (the I/O reads,
  payload, frame-number and position getters) answer `error 14` purely
  because the controller is faulted; the identical call succeeds once the
  fault clears. The probe previously cached every non-zero return code as
  `ABSENT` ("a later-firmware feature"), so a probe that happened to run while
  the controller was faulted reported real features as permanently missing —
  observed on a live FR5 as `14/31 available · 17 absent`. A non-zero code
  read while the controller is faulted is now `UNKNOWN` ("re-probe once
  cleared"), never `ABSENT`; a method that truly does not exist still faults
  with `-506` and stays `ABSENT`. Re-probing the same unit healthy reports
  `28/31 · 3 absent · 0 unknown`.
- `GET /controller/services` no longer hangs for the full `connect_timeout_s`.
  Its liveness probes now use a dedicated, short `services.liveness_timeout_s`
  (default 5 s): a liveness verdict is decided at connect time, so the long
  connect timeout — which may be tuned high for slow FTP transfers — only ever
  delayed the "unreachable" answer. On a controller whose ftpd greets after a
  30 s reverse-DNS timeout this cut the status endpoint from 45 s to ~5 s with
  no change to any verdict.

## [0.1.0] — unreleased

First public release.

### Added

- REST + WebSocket gateway for Fairino FR-series controllers.
- Live telemetry over REST and a 10 Hz WebSocket stream: joint angles, TCP
  pose, force/torque, joint torques, program and fault state.
- Bounded jogging with server-side limits and an inverse-kinematics pre-flight,
  on top of the controller's own soft limits.
- Program management: upload, load, run / pause / resume / stop Lua programs,
  with whole-path validation before a program is started.
- Controller file manager: list, read, write with optimistic concurrency,
  delete, and version history.
- Force/torque sensing and sensor setup: payload, centre of gravity, zero,
  activate.
- Full controller backup and verified point-table restore.
- Browsable RPC command registry and a gated invoker for the commands that are
  safe to call directly.
- Control lock over motion / config / program domains, with lease, heartbeat
  and a disconnect watchdog.
- API-key authentication. Loopback-only by default; refuses to start on a
  non-loopback address without an API-key file configured.
- `--simulator` mode: the whole gateway running against an in-process fake, no
  hardware required.
- Runs on Python 3.11–3.13; Docker image and systemd unit provided.
