# Field notes from real controllers

What an FR5 and an FR20 taught us that the manuals do not say. Each note names
the robot software it was seen on. These are observations from two arms at one
site, not a specification: check them on your own controller before you rely
on them, and read [Firmware support](firmware-support.md) for the per-release
table.

!!! warning "Not a safety document"
    Nothing here is a safety function. A stop sent by software is a functional
    stop. Your risk assessment, the emergency stop and the safety
    configuration of the controller decide what is safe. See
    [Safety](safety.md).

## Calls that take the controller down

Each of these left the controller unusable for a time, some until the control
box was restarted. FWS refuses them or never sends them.

| Call | What happened | Seen on |
|---|---|---|
| `system.listMethods` (XML-RPC introspection) | The controller stopped behaving until a restart | 3.8.5.1 |
| `GetLuaList`, `GetLuaListPrepare`, `GetLuaNameWithID` | The command channel wedged until a restart | 3.8.5.1, 3.8.1.1 |
| `ShutDownRobotOS` | Works, and there is no remote way to power on again | all |
| A blocking move over the command channel (blend value −1) | Holds the one connection for the whole move, so a stop cannot get through | 3.8.x |
| A hand-guided replay at 25 % with the global speed at 5 % | A 21-second path ran for 22 minutes 40 seconds, and the controller answered no command until it ended; three stops timed out | 3.8.1.1 |
| Uploading into a running program | Stopped the program in the middle of a move. An upload that landed just after a stop wedged the controller until a restart | 3.8.5.1 |
| Two archive transfers at once | They collide: the file ports have one transfer slot | 3.8.x |

## One connection, so a stop can wait

The command port (20003) serves one call at a time, so a stop can find
another call on the wire. FWS puts stops at the front of its own queue and
never sends a blocking move. Until 0.1.0a25 it could not cut a call in
flight, and a stop waited for it. Delays between 0 and 5 seconds were seen on
3.8.1.1 when a slow read was in the way.

It was seen again on an FR20 on 3.9.8 (25 Dec 2026). While a program ran, the
controller took 2 to 5 seconds over `GetTargetPayload` and
`GetTargetPayloadCog`, or did not answer within the 5 seconds FWS waits: 74
times in half an hour. With no program running it answered them in under half
a second. A program on the cell's computer asked for the gateway's health
every five seconds, and the health check sent one of the two each time. A
stop asked for during one of them waited about 4.4 seconds for the link, and
its `ProgramStop` went out 5.1 seconds after the request.

On that day 78 calls took longer than half a second, 44 of them the whole
5 seconds. One was a program upload. The other 77 were these two reads, and
every one of them came while a program ran. A later run of 13 minutes, with
the program that asked for the health stopped, had none.

FWS now ends a read for a stop, and does not send those two calls while a
program runs or is paused
([the stop path](control-and-safety.md#its-place-in-the-queue)). Whether the
controller serves a stop at once while it still owes the answer to a slow
read has not been measured for a read that is ended early. Seen once, on the
same arm and day: a stop dialled right after such a read had run into the
5-second timeout was served in 0.68 seconds, as fast as a stop with nothing
in the way (0.59 and 0.77 seconds).

A call can also take about 0.2 seconds, whatever it asks. On an FR20 on 3.9.8
(28 Dec 2026, gateway 0.1.0a25) one read through the gateway took 0.21 to
0.28 seconds, routes that make two calls took about 0.4 and routes that make
three about 0.6, and a path check of 94 targets took about 22 seconds. The
routes took the same with 0.1.0a28. The time went with the number of calls
and not with what was asked, so it is not the controller's work on the
questions. From 0.1.0a15 to 0.1.0a28 the gateway's connection left out a
socket option that Python's own HTTP client sets, `TCP_NODELAY`. A request is
written in two parts, the header and the body, and without the option the
operating system keeps the body until the controller has acknowledged the
header. Against a test server that acknowledges after 40 ms, a call took
44 ms that way and 1 ms with the option, which the gateway sets again.
Whether that is what cost the 0.2 seconds on the arm is not shown: no call
has been timed there with the option set. If you talk to the port with a
client of your own, write the header and the body of a request together, or
set `TCP_NODELAY`.

Three things follow:

- Keep slow reads off the command port while a program runs. From 3.9.5 the
  controller offers a second, fast status channel (CNDE, port 20005). On the
  FR20, moving status reads to it ended the stalls: 54 slow calls of up to 5
  seconds on one day before, none on state reads after.
- "Stopped" must be measured, not assumed. FWS reports standstill only after
  the joints stayed within 0.02° for about 0.4 seconds.
- A stop does not switch outputs off unless the controller is configured to do
  so. A tool that is powered by a digital output keeps running after a
  software stop. FWS drives the outputs it was told are safe before it sends
  the stop.

Before robot software 3.9.4 the controller has no stop for a lost connection.
If the gateway or its computer dies, a running program runs on. The only
protection that lives in the controller is a heartbeat inside the program
itself, and the force limits of the force-control functions.

## What an upgrade to 3.9.8 changed

The FR20 went from 3.8.1.1 to 3.9.8 through 3.8.2.1 in December 2026.

- **The tool table came back empty.** Tool slots read zero by number while the
  active tool kept its offset. The planner used the empty slot, so the first
  linear move failed with fault 1/2, "linear target point error". Writing the
  tool again fixed it. Record every tool slot before an upgrade.
- **The force sensor came back switched off.** Its settings file was
  reinstalled with defaults, and the sensor read exactly zero. An exact zero
  from a force sensor means "off", not "no contact".
- **The vendor backup does not hold either of those.** Neither the tool table
  nor the force sensor settings are in the backup archive.
- **The status frame grew** from 429 to 657 bytes. A reader that assumes the
  old length reads wrong values without any error. FWS parses a frame only
  when it knows the layout for its length.
- **The upload check now runs the script** against stub functions. A valid
  script that uses a return value can be rejected, because in the check
  `GetActualTCPPose` returns a single number.
- **Lua argument counts are not the manual's.** These compiled at upload and
  are in the program that ran: `MoveL` 30 (the manual gives 33), `MoveJ` 29,
  `FT_Control` 24, `FT_Guard` 26, `FT_FindSurface` 7 (8 was refused). What
  each row rests on is in
  [Firmware support](firmware-support.md#lua-argument-counts), and the
  gateway's Lua check holds a 3.9.8 program to these counts.
- **The loaded program's name is cut at 20 characters** in the status frame.
- **Closing the send side of the status socket closes the stream.** A client
  that half-closes after connecting gets no frames.

## Loading and running programs

- `RobotEnable(1)` leaves the controller in manual mode. Set automatic mode
  again after enabling, or the next program start fails without an error
  (3.8.x).
- On 3.8.x `ProgramLoad` needs the full path (`/fruser/x.lua`). A bare name
  answers 0, the program is reported as loaded, `ProgramRun` answers 0, and
  nothing runs. From 3.9.7 it wants the name only. After a load, ask what was
  loaded; after a start, wait until the program state says running.
- The Lua interpreter runs ahead of the motion. A Lua `error()` thrown while a
  move executes ends that move without a fault. `GetProgramState` can report
  "stopped" at every pause between lines, so watch the position to detect the
  end (3.8.5.1).
- A healthy upload compiles in about 0.55 seconds. A wedged one answers −1
  after about 4.09 seconds, every time.
- **A load can be answered with an HTTP error, and then it was not carried
  out.** On an FR20 on 3.9.8 (26 Dec 2026) a `ProgramLoad` sent right after
  a program upload was answered `HTTP 408 Request Timeout` by the
  controller's own server. Three seconds later the controller still
  reported the program that had been loaded before, and the same load sent
  again was taken. Why it answered so, how often it happens and whether a
  load answered so is ever carried out later are not known. A start runs
  whatever is loaded, so read what is loaded before one. The gateway asks
  the controller once and says it in its answer
  ([A command is sent once](control-and-safety.md#a-command-is-sent-once)).
- **Other calls are answered so too.** On the same arm a load and the read
  after it had been answered `HTTP 408` three days before, and on 28 Dec
  2026 one `GetJointSoftLimitDeg`, one `GetInverseKin` and one `ProgramRun`
  were, in three start requests within 17 minutes. The program did not run
  after that `ProgramRun`. All six came right after a program upload or
  load: within seconds of one, or, the `GetInverseKin`, during the check of
  a program that had just been loaded. Of none of these answers was more
  kept than the status line: not what the server calls itself, not what it
  sent with the status, not how long it took to. The gateway keeps those
  now
  ([When the controller answers with an HTTP error](events-and-observability.md#when-the-controller-answers-with-an-http-error)).
- **A program line of 0 is not the end of a program.** The status stream
  over CNDE carries the line a program is at (`line_number`). The gateway
  hands it on as it comes, as `status.prog_cur_line` in `/ws/state`. On an
  FR20 it read 0 in the middle of programs that ran or stood at a pause:
    - In 34 recordings of 18 to 25 Dec 2026 the line fell to 0 and came
      back 2942 times, while the program state read running or paused.
      About two thirds of these lasted under 0.4 s, one in ten lasted 5 s
      or longer, and the longest 51 s. The state read running throughout
      in 2907 of them, paused throughout in 29, and changed between the
      two in 6.
    - In 31 recordings of one other program, 28 to 31 Dec 2026, with
      18,421 s of a running or paused program in all, the line did not
      fall to 0 and come back once.
    - On 29 Dec 2026 that program stood at a pause of its own on line
      1179 when the line went to 0, and the state stayed paused. The
      client that had started the program stopped it 0.19 s later, before
      any motion, so whether the line would have come back is not known.
      A read of the tool frame (`GET /api/v1/frames/tool`, which a console
      page asks for when it loads) had been open for about 0.3 s when the
      line went to 0. That is a match in time, in one case. In the older
      recordings nothing was found that ties a drop to a request.

    What makes the controller send 0 is not known. The recordings with
    drops are of other programs and of older gateways than the ones
    without, and a gateway's version decides what it asks of the
    controller while a program runs, so neither the program nor the
    gateway is ruled out. The robot software was 3.9.8 by the site's
    notes, since 17 Dec 2026; the recordings do not hold it. Not looked
    at: the line that `GetCurrentLine` answers, any other arm and any
    other robot software.

    A line of 0 says that no line is reported, and nothing about the end.
    Go by the program state. The gateway decides nothing on the line.

## Smaller surprises

- Writing a tool slot made it the active tool (FR20, 3.8.1.1). Select the tool
  you mean after any write.
- Asking for a tool digital input above index 1 raised a controller fault.
  FWS refuses the index without asking.
- FWS knows no command that reads the global speed back, on 3.8 or on
  3.9.8. After anyone used the pendant or the WebApp, a cached value can be
  wrong, and a replay multiplies its own speed by the global one. Set it
  again before a replay. Whether a controller keeps its global speed over a
  restart is not known here, so from 0.1.0a23 the gateway stops vouching for
  the value it set once the controller may have restarted
  (`GET /robot/speed`, in [Teach and release](teach-and-release.md)).
- Over CNDE the controller's status carries two values the vendor's SDK
  names as the global speed percentage: `speed_scaling_auto` for automatic
  mode and `speed_scaling_man` for manual mode. On an FR20 on 3.9.8
  (December 2026):
    - The automatic-mode value follows `SetSpeed` as a fraction of 1. In
      automatic mode, with the arm at rest and no program running, the speed
      was set to 50 and then to 100 through the gateway while both values
      were read once a second. The automatic-mode value read 1.0 before, 0.5
      in the first sample after the 50 (0.02 s after it) and 1.0 again in
      the sample 0.35 s after the 100. It had read 1.0 on two earlier days
      when the speed last set was 100, once after the controller had
      restarted since.
    - The manual-mode value read 0.2 throughout, and in every frame of two
      recorded runs before, one with the global speed set to 5 and one with
      it set to 100. It is not the speed `SetSpeed` sets.
    - Not tested: manual mode, a change made at the pendant or by a program,
      a program running, the value after a controller restart, any other
      speed than 50 and 100, and any other robot software.

  So `GET /robot/speed` compares the automatic-mode value with the speed
  that was set through the gateway on 3.9.8, in automatic mode with no
  program running, and nowhere else. It never takes either value as the
  speed.
- The CNDE status stream can stand still right after a program start. On
  an FR20 on 3.9.8 it did for 3.09 s, in 2 of 15 starts on one day (28 Dec
  2026). The gateway of that day took a feed as ended after a second
  without data and waited two more before it connected again, which fits
  the 3.09 s, and it logged nothing, so whether the controller's feed was
  silent or closed is not known. The releases after 0.1.0 say which, and
  for how long the stream stood still
  ([When the status connection ends](events-and-observability.md#when-the-status-connection-ends)).
  A client that stops a program when it gets no fresh status for two
  seconds stops it then.
- A wrong payload weakens collision detection and force control. From the 3.9
  SDKs a payload is numbered and tied to a tool.
- In hand-guide mode, a joint reaching its soft limit raised fault 3/6, and
  the controller left hand-guide mode by itself (FR20, 3.9.8).
- Joint torque was not N·m at the joint (FR20, 3.9.8). The SDK gives it in
  N·m. Compared with the arm's own weight, one unit of it stood for about
  140 N·m on joints 2 and 3, and the same six numbers arrived as the motor
  current and as the driver torque. `GetJointTorques` answers that same
  number, so it is no check on it. FWS shows the reading without a unit
  until a person has compared it with a known torque:
  [Joint torque](joint-torque.md).

## How to add your own

If your controller behaves differently, or you run a release we have not
measured, open an issue with the robot model, the full software version and
what you saw. Facts enter the table with their source: measured on an arm, or
read from FAIRINO's SDK for that release.
