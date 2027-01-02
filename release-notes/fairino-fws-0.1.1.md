fairino-fws 0.1.1 is 0.1.0 with fixes for what was seen on an arm with it and with the alphas before it. It has been the gateway of one cell, with an FR20 on robot software 3.9.8, since 1 Jan 2027. On 2 Jan 2027 one program was uploaded, loaded and started through it there, and ran to its end in 1537 s with no fault. By the table in [`VERSIONING.md`](https://github.com/ichbinmeraj/fairino-fws/blob/master/VERSIONING.md) nothing in it is a breaking change to the API, and no setting is new, renamed or gone. A fix can still change what a failure answers, and "Upgrading" below lists what does.

FWS is a REST and WebSocket gateway for Fairino FR-series collaborative robots, with an operator console in the browser, a simulator, and a tested record of which robot software release does what. `pip install fairino-fws` installs this release.

## In short

- **A call to the controller is no longer held back for an acknowledgement.** On the one arm it was measured on, five reads of the gateway took 0.012 to 0.052 s with the arm at rest, where they had taken 0.39 to 0.64 s with 0.1.0a29 a few minutes before. A stop's commands are sent the same way. More under "On an arm".
- **A start whose answer was lost says whether the program runs.** The gateway looks for the program as it does after any start, and answers `200` with `start_answered` false where it runs and `503` where it was not seen running. It answered `502` and said only that it is not known whether the controller carried the start out.
- **A path check ends at a question that the controller did not answer.** It took such a question for a target that cannot be reached, which refused a start, or left the line unchecked.
- **The gateway says when its status connection ends** and when frames come again, in the log and in the health answer, and after a CNDE connection it connects again at once where it waited two seconds.
- **What an HTTP error answer of the controller held is kept:** the call, the status, the time it took, the headers and the first 400 bytes of the body.
- **In the experimental sanding part,** a sander that is switched off is called stopped only when its speed reads 0 (`at_rest`), and the feed of a sander on the network goes on after an error that is not the network's.
- **Run on one arm.** It has been the gateway of one cell, an FR20 on robot software 3.9.8, since 1 Jan 2027, and on 2 Jan 2027 one program was uploaded, loaded and started through it and ran to its end in 1537 s with no fault. Two of the fixes above were seen at work there: the request that is not held back, and `at_rest` at one "off" of a sander. The controller made no error in that run, so the fixes for a lost answer, for a path check's lost question, for the status connection and for an HTTP error answer were not: they can show only when the fault they are for comes again. This release's code has not been run on another arm or on another robot software release. More under "On an arm" and "Not tested".
- **Not a safety device.** No endpoint is an emergency stop, and the stop endpoints are software functional stops that depend on a network link, a host, a Python process and controller firmware. Read [`SAFETY.md`](https://github.com/ichbinmeraj/fairino-fws/blob/master/SAFETY.md) before you connect an arm.

## On an arm

0.1.1 was installed over 0.1.0a29 on 1 Jan 2027 at one cell, an FR20 on robot software 3.9.8, with the arm at rest and no program running. The wheel that runs there has the same bytes as a wheel built from this release's commit (sha256 `b8f4408fe84133551b472341836b935561fe011b8467f54836527ca010f16fef`). `fws --check` and `fws --print-config` printed the same for that cell's settings under both versions. Five reads were timed three times each just before the install, and three times each just after it:

| Read | 0.1.0a29 | 0.1.1 |
|---|---|---|
| `GET /api/v1/robot/payload` | 0.404 to 0.481 s | 0.013 to 0.022 s |
| `GET /api/v1/robot/frames/active` | 0.392 to 0.401 s | 0.012 s |
| `GET /api/v1/force/payload` | 0.598 to 0.619 s | 0.028 to 0.029 s |
| `GET /api/v1/execution` | 0.587 to 0.602 s | 0.014 to 0.015 s |
| `GET /api/v1/system/health` | 0.441 to 0.642 s | 0.046 to 0.052 s |

One `POST /api/v1/programs/{name}/validate` took 1.176 s before and 0.362 s after, with the same answer. It was for a program of the site's own that has no move the check asks the controller about, so it says nothing about the path check's questions. The arm's pose, its fault state, its zones and its payloads read as before. In the ten minutes after the install, `controller_http_errors` in the health answer read 0 in ten reads and `status_connection_last_loss` read null, a client that asked the state stream for 20 states a second received 11,904 frames with no gap longer than 0.062 s, and the service's log had no traceback and no slow call to the controller. In these checks no program was loaded or started, no stop, speed or sander command was sent, and the arm did not move.

So of this release's changes, the first was seen at work on an arm at that install: a request that is not held back. With 0.1.0a25 on that arm every call through the gateway had taken about 0.2 s (28 Dec 2026).

At the install the sander's feed at that cell read `feed lost: timed out`, before it and after it: its box had not answered since 31 Dec 2026. On 2 Jan 2027 the feed came back by itself, with no restart of the gateway and no command. The state read `feed lost: [Errno 111] Connection refused`, and 5 s later it read connected, stopped and at rest at 0 rpm, with no warning and no error flag. That is the feed trying again by itself, which 0.1.0 did as well. It fits a box that was off or could not be reached; when the box was switched on is not on record, and the times are those of a client that read the state. The target speed read 0 afterwards, where it had read 4000 before the box went away. One "on" and one "off" went through 0.1.1 after that, in the run below.

On 2 Jan 2027 one program was uploaded, loaded and started through 0.1.1 at that cell, and ran to its end in 1537 s with no fault. These are the numbers of the client that ran it, and nothing of it was measured for these notes:

- The start was answered `200` after 0.93 s, with `running` and `seen_running` true and with neither `start_answered` nor `note`: its own answer was not lost. Four starts through 0.1.0a29 at that cell had been answered after 2.2 to 2.4 s. The upload and the load took about 0.95 s together, with taking control and giving it back for them.
- The sander's "on" was answered after 0.19 s and its "off" after 0.12 s, both `confirmed`; with 0.1.0a29 they had been answered after 0.07 to 0.17 s and 0.07 to 0.12 s. That "off" read `at_rest` false at 1 rpm, and two reads about 1.5 s later, complete 1.65 s after the "off", read 0 rpm. The disc may have stood before them.
- After the run `controller_http_errors` counted 0 and `status_connection_last_loss` was `null`: the controller had answered no call with an HTTP error, and the status connection had not ended.
- The global speed had been set to 100 through the gateway before the run, and `GET /api/v1/robot/speed` then read `known` true and `agrees` true.
- In the gateway's own log of the half hour around the run every request was answered `200`, `201` or `204`, or was a WebSocket. None was answered with a `4xx` or a `5xx`, and the log has no traceback.

That is one run, and the controller made no error in it.

## What changed

The [changelog](https://github.com/ichbinmeraj/fairino-fws/blob/master/CHANGELOG.md) has each of these in full, with what a client sees differently.

**A request to the controller is not held back for an acknowledgement.** Python's `http.client` writes a request in two parts, the header and then the body, and a socket without `TCP_NODELAY` keeps the second until the peer has acknowledged the first. The driver's connection has connected by itself since 0.1.0a15, for its short connect timeout, and left the option out. It sets it now. What the gateway sends is the same, byte for byte, and only the moment at which the body of a request leaves has changed. A stop's commands are sent the same way, so they waited too. The simulator acknowledges at once, so no test had shown the wait; the new tests have a server that acknowledges late.

**A start whose answer was lost says whether the program runs.** On an FR20 on robot software 3.9.8 the controller's own server answered one `ProgramRun` with `HTTP 408 Request Timeout` (28 Dec 2026, seen once), the gateway answered `502` with "It is not known whether the controller carried it out", and the program did not run. Now the gateway looks for the program for 1.5 s, as it does after a start that was answered. Seen running or paused, the start is answered `200` with `start_answered` false and a `note`. Not seen running, it is answered `503`, which says what the controller reports, that the start was not sent again, and to read `GET /api/v1/execution` before another start. The start is never sent a second time. Run on the simulator only.

**A question of the path check that got no answer is no finding.** A question that was lost made a pose "unreachable", which refused a start with `409`, and for a joint move it left the line unchecked, which refuses no start. Now the check ends at that question: the validate route answers `503` and gives no report, a start answers `503` and says that the program was not started, a release check puts nothing on record, and a go-to says that the move was not started. What the controller answers is a finding as before. Seen on the same arm (28 Dec 2026, 0.1.0a25): 2 of 94 targets of a program were failed at a start, and the same program passed all 94 twice about ten minutes later. Run on the simulator only.

**The gateway says when its status connection ends, and a CNDE feed is back sooner.** On the same arm the status stream stood still for 3.09 s right after a program start, in 2 of 15 starts on 28 Dec 2026, and the log had no line of it. When a connection that carried frames ends and nobody asked for that, both readers now write a warning with the reason, and a second one when frames come again, with how long the stream stood still. `GET /api/v1/system/health` keeps the last such loss as `status_connection_last_loss`, and every frame of `/ws/state` carries it as `last_loss`. After a CNDE connection that had lasted two seconds, the next attempt is made at once where the reader waited two seconds. On the simulator a feed that went silent was back after 1.04 to 1.05 s where it took 3.04 to 3.05 s. Whether that controller takes a new connection at once is not known.

**What an HTTP error answer of the controller held is kept.** Six such answers are on record from that arm, each `HTTP 408 Request Timeout`, and of each the gateway kept the status line and nothing else. For the next one it keeps the call, the status, the seconds it took, the headers and the first 400 bytes of the body: one line in the log, the event `driver.http_error`, and `controller_http_errors` in the health answer. Nothing more is read from the controller for this, and nothing is asked a second time because of one.

**A sander that is switched off is called stopped only when its speed reads 0** (experimental part). On a cell with an OnRobot Sander the answers to two "off"s read `confirmed` true and `stopped` true while `current_rpm` read 1939 and 3689, and 0 rpm was read 0.5 s after them. `at_rest` is new: `true` only while the feed is fresh, says stopped and reads 0 rpm. The console's sander card reads "stopped" only for a sander at rest and "OFF, STILL TURNING" with the speed until then. The "off" is answered as fast as before and does not wait for the pad. `at_rest` is what the sander's own feed reads and no safety function.

**The feed of a sander on the network goes on after an error that is not the network's** (experimental part). Such an error ended the thread that reads the feed, nothing took the feed up again before the gateway was restarted, and the state kept what it had said last. Now it is said as `feed error: ...` and the feed is taken up again. A message whose fault flags are no number made every read of the sander answer `500`; it is not taken now, and the state says why. No real box was seen to send any of this.

**Field note: a program line of 0 is not the end of a program.** On an FR20 the line in the status stream read 0 in the middle of programs that ran or stood at a pause. The [field notes](https://github.com/ichbinmeraj/fairino-fws/blob/master/docs/field-notes.md) say what was counted. Go by the program state.

The hint of `fws-mcp` for a missing MCP SDK no longer says `pip install --pre`.

## Known

Each of these was seen on one arm, an FR20 on robot software 3.9.8, unless it says otherwise.

**The controller's own server answers some calls with `HTTP 408 Request Timeout`.** Six such answers are on record, of 23 to 28 Dec 2026, each within seconds of a program upload or load, or during the check of a program that had just been loaded. Why is not known. This release keeps what the next one holds, says of a start whether the program runs, and ends a path check at a question that got no answer. It does not make such an answer go away, and it asks nothing a second time.

**The time a call takes was measured with the arm at rest.** Nothing was timed call by call while the program of 2 Jan 2027 ran. Why the controller takes seconds over the two payload reads while a program runs is not known. The gateway does not send them then ([docs](https://github.com/ichbinmeraj/fairino-fws/blob/master/docs/control-and-safety.md#what-is-not-asked-while-a-program-runs)), and this release does not change that.

**A lease can lapse while the check inside a start runs.** The check takes as long as its questions take: about 22 s for the 94 targets of one program on 28 Dec 2026, with 0.1.0a25. The lease of the client that had asked for the start lapsed meanwhile, and the gateway sent its stop, as it does when a lease lapses. Such a start is answered `409` with `overtaken_by_stop` now. A client keeps its lease alive while it waits for the answer to a start (`POST /api/v1/control/heartbeat`; the Python client does it by itself).

**A console page that is loaded again loses its control.** The page keeps the token of its lease only in its own memory and makes itself a new name at every load. So after a reload the card reads "Held by another client" with the name the page had before, Take control is refused, and the lease of the old page runs out: on the simulator, in Chromium, a program that was running was stopped by the watchdog about 31 s after the reload. Not seen on an arm. Give control back before a reload, as before closing the page. A change that lets the page keep its control is open ([#228](https://github.com/ichbinmeraj/fairino-fws/pull/228)) and is not in this release.

**The watchdog's stop can be lost in the second after a lease ran out.** The watchdog looks about once a second. When another client is given control of that domain before that look, the new lease is written over the old one and no stop is sent: the program of the client that went away runs on under the next client's name, and the audit trail has no `watchdog.stop`. The same when the gateway is shut down cleanly in that second. On the simulator, with a client that asked for control ten times a second, the program still ran in 19 of 19 tries, and a gateway that was told to end in that second sent no stop in 8 of 8. A single request for control has to fall into that one second. Not seen on an arm, and 0.1.0 has it as well. A fix is open ([#232](https://github.com/ichbinmeraj/fairino-fws/pull/232)) and is not in this release.

**The watchdog's stop is run once.** A step of it that fails is not sent again, and health says nothing of it: on the simulator, with a controller that refused the program's stop, the program of a client that had gone away still ran 40 s later. The `watchdog.stop` entry of the audit trail has `ok: false` and names the step. Not seen on an arm, and 0.1.0 has it as well.

**The console's card says "Watchdog STOPPED the arm" whatever that stop did.** On the simulator it said so where the controller had refused the program's stop and both stops of motion, and the program ran on. The `watchdog.stop` entry says what the stop did. Not seen on an arm, and 0.1.0 has it as well. A fix is open ([#231](https://github.com/ichbinmeraj/fairino-fws/pull/231)) and is not in this release.

**One renewal that fails ends the renewing, in the console and in the Python client.** Both renew a lease at a third of its time and do not try again after a renewal that fails: the lease runs out, and the gateway stops what the client drove, over one answer that did not come. In the Python client the next command then raises `LeaseLost`, and an exception that leaves `with fws.control()` releases the lease on its way out where the gateway can be reached. A release stops nothing, so on the simulator the program ran on with nobody in control. Not seen on an arm, and 0.1.0 has it as well. Fixes are open ([#230](https://github.com/ichbinmeraj/fairino-fws/pull/230), [#229](https://github.com/ichbinmeraj/fairino-fws/pull/229)) and are not in this release.

**Why the status stream stood still after a start is not known.** This release says such a loss in the log and in health, and connects again at once. After a new status connection the speed reads "not known", as before, and has to be set again.

**A program line of 0 is not the end of a program.** Go by the program state.

**In the experimental sanding part, an "off" does not wait for the pad.** It is answered when the box says that it took the stop, and `at_rest` says whether the pad stood then. How long a pad turns that is pressed on work was not measured.

**A sander's feed that is lost to the network leaves no line in the log.** The sander's state says `feed lost: ...` and how the latest try ended, and not when the feed went or when it came back. At one cell the state read `feed lost: timed out` from 31 Dec 2026 until the feed came back by itself on 2 Jan 2027 (see "On an arm"), and the log has neither moment. A change that writes the loss and the return into the log is open ([#227](https://github.com/ichbinmeraj/fairino-fws/pull/227)) and is not in this release.

**The log has a line for every request.** With one console page open on Operate and in control, that was 36 lines in 30 seconds on the simulator, all of them reads and keep-alives that went well. A setting that leaves those out is open ([#225](https://github.com/ichbinmeraj/fairino-fws/pull/225)) and is not in this release.

**Robot software 4.0.3 is not in the call table**, which ends at 4.0.2 ([#211](https://github.com/ichbinmeraj/fairino-fws/issues/211)). A change that adds it is open ([#224](https://github.com/ichbinmeraj/fairino-fws/pull/224)) and is not in this release. Nothing in this release was run against a controller on 4.0.

What the notes of [0.1.0](https://github.com/ichbinmeraj/fairino-fws/releases/tag/v0.1.0) say under "Known" of the push setting, the notice, the global speed in the console, the sander's record, the simulator, joint moves, joint torque, the speed comparison and robot software before 3.9.5 holds for this release as well.

## Not tested

Two of this release's changes were seen at work on an arm: the request that is not held back, at the install, and `at_rest`, at one "off" of a sander. The one start that went through it was answered, so nothing says what a start whose answer is lost does on an arm. A lost question of the path check, a loss of the status connection, an HTTP error answer and an error in a sander's feed did not come in that run, and those changes can only be seen when one does. Every change was run on the simulator, and the entries of the changelog say so one by one.

The wheel was also run against the one before it on the simulator, each as its own process with a simulated FR20 on robot software 3.9.8 and a stand-in for a sander's box. Over that run the two sent the same 47 kinds of call to the controller and the same 8 commands to the box, and what differed in their answers is what the changelog names. An install of this wheel over 0.1.0a29 was tried there first, and so was the way back.

What the simulator cannot show: the time a call takes, because it acknowledges at once, and what a controller does at a new status connection.

The sander's changes were tested against the stand-in for the box, not against a sander. The shapes of the messages that ended the feed's thread are made up: no real box was seen to send them, and the box's interface is not a documented one.

Nothing in this release was run on another arm than an FR20, or on other robot software than 3.9.8.

## Upgrading

From 0.1.0, and from 0.1.0a29, whose code is the same: no setting changes. Pin the release you tested: `fairino-fws==0.1.1`. What a client can see differently:

- **A start that the controller did not answer** answers `503` where it answered `502`, or `200` with `start_answered` false and a `note` where the program was seen running. A start that the controller refuses is `502` as before.
- **A path check that got no answer to a question** ends with `503`. It reported the target as unreachable, which refused a start with `409`, or left the line unchecked. `POST /api/v1/programs/{name}/validate`, a start, a release check and a go-to answer so.
- **`stream_error`**, in health and in the robot's status, reads `ConnectionError: no data for 1 s` for a CNDE feed that went silent, where it read `TimeoutError: timed out`.
- **More in answers, and nothing less:** `controller_http_errors` and `status_connection_last_loss` in `GET /api/v1/system/health`, `last_loss` in a frame of `/ws/state`, the event `driver.http_error`, `at_rest` in the sander's state and in the answer to its "off", and `feed error: ...` as a value of the sander's `live.feed`.
- **In the experimental sanding part,** `GET /api/v1/sanding/sander` and a start of the sander were answered `500` after a message of the box's feed whose fault flags are no number. They are answered now, and the start is refused `503` with the reason.

A person at the console should reload the page after the update: a page that was open while the gateway was replaced keeps the old sander card until it is reloaded.

What the gateway sends to the controller differs in three places. A request leaves without waiting for an acknowledgement, with the same bytes as before. After a start that went out and was not answered, the gateway reads `GetProgramState` for 1.5 s, as it does after every start that was answered. And after a CNDE connection that had lasted two seconds has ended, it connects again at once. What it sends to a sander's box is the same.

Full record: https://github.com/ichbinmeraj/fairino-fws/blob/master/CHANGELOG.md
