# The console

An operator console for the gateway, served by the gateway itself, in any
browser: live telemetry, a 3D view that draws the real arm, jogging,
programs, I/O, force readout, fault decoding and the audit trail.

!!! warning "The console is not a safety device"
    Its Stop button is a functional stop, not an emergency stop. Read
    [Safety](safety.md) before connecting anything to a robot.

![The Operate page on the simulator: an FR5 drawn in 3D with its orange joint rings, the jog pad, joint angles with limit headroom, joint torque, wrist force and the activity log](img/console-operate.png)

*What `fws-console --simulator` opens with. No robot is needed to try it.*

## Start it

The console ships with the gateway. One install brings both:

```bash
pip install fairino-fws         # the gateway and the console
fws-console --simulator         # no hardware needed
```

Open <http://localhost:8000/console/>. `fws-console` is `fws` with the page
mounted, so every gateway flag works unchanged:

```bash
fws-console                          # robot at 192.168.57.2
fws-console --robot-ip 192.168.58.2  # teach port
fws-console --check                  # validate configuration and exit
```

`fws` alone serves the API and no page. Nothing in the gateway depends on
the console, and a cell that wants no browser interface runs `fws`.

`fws-live.toml.example` in the repository is a configuration for a real
robot with the developer features on, each one explained where it is
switched on.

## Why the gateway serves it

FWS deliberately ships no CORS middleware and binds to loopback only. A page
served from anywhere else cannot call its API, and that is a feature, not a
gap. The console therefore lives at the gateway's own origin: same process,
same port, no CORS exception, no extra listener, nothing new to secure.

To use it from another machine, tunnel, as with the gateway itself:

```bash
ssh -L 8000:localhost:8000 user@<gateway-host>
```

## What the pages show

The rail on the left has six sections. A section's pages are tabs above the
page, a section opens on the page last seen there, and every page has an
address of its own (`/console/#audit`). `g` then `1` to `6` jumps to a
section, and Ctrl K finds any page, endpoint or command by name.

Colour means trouble. A healthy state is plain text; a warning is amber and
a fault is red, each with a mark of its own, so the one thing that needs
attention is the one thing seen.

### Operate

| Page | What it binds to |
|---|---|
| **Operate** | 10 Hz WebSocket telemetry, a 3D view of the arm in its real shape with each joint's angle and its room to the limit written at the joint, one jog pad for joint or Cartesian steps, per-joint limit headroom, joint torque, wrist force, the Master card (control, arm power, the mode and the global speed), and the **Zones** drawer: tables, columns and walls the gateway keeps the arm out of, drawn on the stage with live clearance |

A force block or a joint torque that nothing has confirmed on this robot
software yet is drawn with the label "unconfirmed": it is the controller's
number, and nothing in the gateway relies on it. An unconfirmed joint torque
is shown without a unit ([Joint torque](joint-torque.md)). The label goes,
and the unit comes, when a person attests the reading. A card with nothing to draw
says why in one line: the robot has not been heard yet, the numbers were not
numbers, the reading did not match the controller's own answer, or this
robot's status data holds none.

The Master card holds what a run waits for: control, arm power, the mode and
the global speed. The global speed scales every motion of the arm, a
program's too. It has five buttons in the Master card and the same five in
the Run column on Programs, and both show what the gateway says of it
(`GET /api/v1/robot/speed`, which costs the controller no call), never the
button that was pressed last. A button reads as pressed only while the
gateway vouches for that speed. Where it does not, after a restart of the
gateway or of the controller for one, the control reads "Not set" or
"Unknown" and shows no button as pressed until the speed is set again. What
was last set, and when, is under the buttons on Programs, on the state's
tooltip on Operate, and once in the activity list
([what the gateway vouches for](teach-and-release.md#single-step)). The
slider in the jog pad, "Jog speed", is the speed of a jog step and nothing
else.

### Programs

| Page | What it binds to |
|---|---|
| **Programs** | the programs already on the controller, to list and download, plus upload with md5 verification, load, select, validate against the controller's own Lua compiler, run/pause/resume/stop, and the release card: lint, path check, preview and approval for one exact version, each a line with its evidence |
| **Templates** | one checked program per job type, filled in by a form: the gateway describes each template, builds the program and runs every check, and "Send to robot" posts the form values, never program text |

A client that has plans for the loaded program can leave a
[notice on its start](motion.md#a-notice-on-the-start): its own checks are
not on yet, or the run is to be started from another page. The notice
stands over **Run** on Programs and under the loaded program on Develop,
with who left it and when it lapses. Run asks about it first ("Start
anyway" or "Not now"), and then asks whether the cell is clear, which stays
the last click before the arm moves. "Not now" sends nothing. The activity
list says who left a notice and who took it off. It is a notice and no
lock: it does not take Run away.

### Teach

| Page | What it binds to |
|---|---|
| **Teach** | capture live poses into a point store, generate literal-pose programs the gateway can pre-flight, read the controller's own taught points, move point tables whole, define tool and work object frames with current-TCP capture, and an honestly-labelled experimental drag-teach. The point list follows a point written by a script or another console while the page is on screen |

### Setup

| Page | What it binds to |
|---|---|
| **Setup** | guided tool-point teaching (touch one pointer from four directions, see the fit after every point), tool direction, three-point work frames and payload from a parts list; everything is solved and stored by the gateway's cell model, and writing an entry to the controller is a separate, confirmed step that reports whether it could be read back |
| **End effectors** | one record per tool on the flange: tool point, mass and centre of gravity, a shape of capsules and boxes for the zone check, signals and actions, force sensor settings; a library of known tools with the source of every number; "Mount this tool" writes the record to the controller in one confirmed step and reports each write, and the mounted tool's shape is drawn on the arm in the 3D view. See [End effectors](end-effectors.md) |
| **Config** | robot state, velocity, flange pose, tool and work frames, active frames, joint torques, gripper, payload, global speed, motion queue, IK pre-flight, point tables |

### Diagnose

| Page | What it binds to |
|---|---|
| **Overview** | what needs attention, worst first: the current fault, then every reading of the Controller page that is bad, a warning, or did not arrive. It covers those readings only, not the cell |
| **Faults** | live fault state, searchable error-code table with the gateway's own caveat about firmware versions |
| **I/O** | digital, tool digital and analog, read on demand |
| **Force** | **Commission the sensor**: the five steps of a force sensor's setup in the order they have to be done, each with what is on record for it ([setup](setup.md#commission-the-force-sensor)). **Force over time**: the last ten minutes of the wrist reading as the page received them, one axis at a time, with the zero and the weight check marked, and a CSV of every axis. Below them the parts: wrist force/torque, sensor config, zeroing, activation, the sensor frame, and the strategy boundary |
| **Drives** | per joint, live: speed, motor current, drive temperature and joint torque, as the status data carries them. A column with nothing to show says why: the robot software does not send it, the robot sent values that are not numbers, or the gateway is reading port 8083, where it does not read them (they come over [CNDE](cnde.md#dynamics)). Joint torque carries the label it has on Operate, and no unit until a person has confirmed it. Where the controller sends the same numbers as current and as torque, the page says that they are one reading and puts no unit over either ([Joint torque](joint-torque.md)). Numbers that are no longer live are marked as the last ones received |
| **Controller** | where live status comes from, robot software and board firmware versions, what the controller does at power-up, the upgrade path with its checks, whether the arm model was compared with this controller, and a one-click support bundle. A second card, **Safety settings on the controller**, is read-only: joint soft limits, mounting, the inputs set to a reduced mode and the stop on lost communication as the controller reports them, and "not reported" with where to look for what it does not report (collision level, reduced speeds, stop types, walls). See [the controller's own safety settings](control-and-safety.md#the-controllers-own-safety-settings-read-only) |
| **Capabilities** | the controller's available / absent / unknown feature matrix, with re-probe, and the list of what the gateway [does not cover](reference-and-deployment.md#not-covered) |
| **Audit** | who commanded what, when |

### Developer

The console reaches every operation the gateway exposes.

| Page | What it gives you |
|---|---|
| **Develop** | the whole edit → compile → run → watch loop in one view: the controller's program directory, a Lua editor (syntax highlighting, line numbers, Ctrl+S saves to the controller with md5 verification), compile-check, load, run/stop with the gateway's confirm flow and a [notice on the start](motion.md#a-notice-on-the-start) where a client left one, and a live strip of joints, TCP, force and fault beside the code |
| **Commands** | the 594-command wire registry: filter by danger class and kind, read each command's wire arguments, arity, evidence basis and hazards, and invoke it with the policy matrix beside you |
| **Lua** | the 282-function controller catalogue, manual sections, the RPC↔Lua bridge, the argument-order conflicts, what this firmware is missing, and a box that compiles a snippet on the controller itself |
| **API** | every operation, **generated from the gateway's own `/openapi.json`**: filter, fill parameters, edit a JSON body built from the schema, send, read the response with timing, or copy the request as `curl` |
| **Files** | file kinds and their limits, controller filesystem browse/read, Lua compile verdicts, program version history, backup downloads |
| **System** | health warnings, boot/recovery layers with port state, versions, controller services, processes, qconn, the controller shell, and the guarded restart / reboot / shutdown paths |

The API page is generated, not hand-written: an endpoint added to the
gateway appears in the console without a change to the page.

## After a stop

The Stop button is on every page and needs no control and no key. The
gateway answers a stop with what became of each of its steps, and the page
reads that answer. It does not take "sent" for "stopped".

| The gateway reports | The page shows |
|---|---|
| a step that failed (`ok` false, the names in `failed`) | a red card that stays until it is clicked: "STOP was sent, but part of it failed (StopMotion). Check the robot; use the pendant or the E-stop if it still moves." |
| a safe output that reads away from its safe value after the stop (`outputs_confirmed` false) | the same card, with the output and what it reads: "an output is not at its safe value after it (spray gun reads 1, safe value 0)" |
| neither, and fresh telemetry did not confirm standstill | an amber notice that says so |
| neither, and standstill was seen | one line in the activity list |

An output away from its safe value is said whatever the arm does.
"Standstill confirmed" is true of the arm and says nothing of a tool that is
still on. An output that could not be read back is `null` in the answer,
which is neither safe nor unsafe, and the page says nothing of it
([Output readback](control-and-safety.md#output-readback)).

The gateway runs the same stop by itself when the control of a client that
held motion or a program runs out
([the disconnect watchdog](control-and-safety.md#the-disconnect-watchdog)),
and tells every open console. What the card says goes by what that stop did
and by what the page was reading of the arm at that moment:

- **The stop went through, and the arm was at rest with no program
  running.** A notice that goes away: "the arm was already still". A closed
  browser tab is the usual cause.
- **The stop went through, and the arm was moving or a program was
  running.** A red card that stays, "Watchdog STOPPED the arm", with the
  name of the client whose control ran out.
- **The stop went through, and the page had no live data from the robot.**
  A red card that stays and says that the page cannot tell whether the arm
  was moving.
- **Part of the stop failed, or an output still reads away from its safe
  value.** A red card that stays in all three cases. It names what failed,
  says what the page had read of the arm, and does not say that the arm was
  stopped: "Control held by a-script ran out. The gateway ran its stop, but
  part of it failed (ProgramStop, ImmStopJOG, StopMotion). The arm was
  moving or a program was running. Check the robot; use the pendant or the
  E-stop if it still moves." The activity list has the same.

The gateway runs that stop once for a control that ran out. A card that says
part of it failed means that, as far as the gateway knows, nothing has
stopped what the client drove, and nobody is in control of it.

### The stop of a program

Programs and Develop each have a Stop beside Run. It asks the gateway for
`POST /execution/stop`, which sends `ProgramStop` and `StopMotion` and
drives no safe output ([Stopping](motion.md#stopping)). That route
needs no control, so neither button is tied to it: both can be pressed on a
page that only watches, and while another command of the page is on its
way. With API keys configured the route needs a key, which the Stop at the
top right does not.

The route answers 200 whatever became of its two calls, with each of them
in `results`, and the page reads them:

| The gateway reports | The page shows |
|---|---|
| a call that failed (its result starts with `error`) | a red card that stays until it is clicked: "Program stop was sent, but part of it failed (ProgramStop, StopMotion). Check the robot; use the pendant or the E-stop if it still moves." The activity list has the same, and on Develop the output list has it too. |
| both calls taken | "stop", in the activity list on Programs and in the output list on Develop |
| no answer from the gateway | a red card that stays: "Program stop did not get through", with the reason, and "Use the pendant or the E-stop." |

An answer that does not say what became of the calls, as a proxy in between
could give, is an amber notice that says so. It is not taken for a stop.

### What was so before

Until this, the card for the gateway's own stop did not read what the stop
had done. With a controller that refused `ProgramStop`, `ImmStopJOG` and
`StopMotion`, on the simulator, the gateway's record named the three, the
program ran on with nobody in control, and the card read "Watchdog STOPPED
the arm". The page's own Stop read `ok` and `failed` and not the readback of
the outputs: with an output that still read "on" and the arm at rest, it
wrote "standstill confirmed by telemetry" into the activity list and showed
no card.

The two buttons that stop a program wrote "stop" for any answer. With a
controller that refused both calls, on the simulator, Programs wrote "stop"
into the activity list, showed no card, and the program ran on. And the
Stop on Develop was marked as a command, so a page that was not in control
had it greyed out: with another client's program running, a press sent
nothing. The Stop at the top right was there all the while.

None of these was seen on an arm.

## The 3D view draws the real arm, and checks itself

Eleven FR arms are drawn with their own bodies: FR3, FR3-WMS, FR3-WML, FR3-C,
FR5, FR5-C, FR5-WML, FR10, FR16, FR20 and FR30. The shapes are FAIRINO's
visual meshes (see
[NOTICE](https://github.com/ichbinmeraj/fairino-fws/blob/master/NOTICE)),
simplified and moved onto the kinematic chain the console and the gateway
share. The orange rings on the joint caps are added by this project;
FAIRINO's files have none. An arm with no body of its own is drawn as plain
cylinders sized from its chain.

The link lengths never come from the picture. For the FR5 and FR20 they were
measured on real arms. For any other arm the gateway fits them to the
connected controller's own forward kinematics, and until it has, the console
draws FAIRINO's published lengths and says so ([every Fairino arm](arms.md)).

Whatever it draws, the console **checks itself on every frame**: it compares
its own forward kinematics against the TCP the controller reports and shows
the disagreement in millimetres. The Controller page adds the gateway's own
verdict on whether the model was compared with this controller.

Against `--simulator` the console draws the arm the simulator moves: the FR5,
or the one named with `--arm` (`fws-console --simulator --arm fr20`). The
page says what it is: SIMULATOR stands beside the name in the header, and
the badge reads "matches simulator (0.00 mm)". The simulator moves the
gateway's own chain for that arm, so that agreement proves nothing about a
real arm, and the note beside the badge says so.

## Coming from fairino-fws-console

Until 0.1.0a5 the console was a package of its own, `fairino-fws-console`.
It installed the same files this package installs now, and pip does not know
that two packages write the same files. Remove the old package first, then
upgrade:

```bash
pip uninstall fairino-fws-console
pip install --upgrade fairino-fws
```

If the old package was removed after the upgrade, it took the page with it.
This puts the page back:

```bash
pip install --force-reinstall --no-deps fairino-fws
```

`fws-console` prints both commands at start when it finds one of the old
releases installed.

## Working on the page

No build step, no bundler, no CDN, no JavaScript dependencies. The page is
plain ES modules in `fws_console/web/`, served by the gateway `no-cache`.
Edit a file, refresh the browser.

```bash
git clone https://github.com/ichbinmeraj/fairino-fws && cd fairino-fws
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/fws-console --simulator
```

That is deliberate: robot cells are often air-gapped, so every byte the
console needs ships in the wheel.
[CONTRIBUTING](https://github.com/ichbinmeraj/fairino-fws/blob/master/CONTRIBUTING.md)
has the rules the page's tests hold it to.
