# AGENTS.md

Instructions for AI coding agents (Claude Code, Codex, Cursor, Copilot and the
like). There are two cases: you are **changing this repository**, or you are
**using FWS** to build something for a Fairino robot. Read the part that fits.

FWS talks to a machine that can move and hurt someone. Every rule below exists
for that reason.

## If you are using FWS for a user's Fairino project

1. **Start on the simulator.** `pip install fairino-fws`, then
   `fws --simulator`. Everything (state, programs, jogging, the lease) works
   with no robot. Point at a real controller only when the user asks, with
   `fws --robot-ip <ip>`.
2. **Talk to FWS, never to the controller.** One owner per controller link:
   do not open the Fairino SDK or ports 20003/20004/8083 next to a running
   gateway.
3. **Read freely; command deliberately.** GET routes and the WebSocket stream
   are safe. Motion, I/O writes, program run and configuration need a control
   lease (`with fws.control("motion"):` in the Python client) and some need an
   explicit confirmation. A refusal (`NeedsLease`, `HeldByAnother`,
   `NeedsConfirm`) is the gateway doing its job: report it to the user, do not
   work around it. A `StartNotice` carries a text that another client left
   for whoever starts the program: show it to the user, and name it as seen
   (`start_notice_seen`) only when they have read it and say so.
4. **Never retry motion automatically** and never queue a motion command to
   replay later.
5. **The stop is a software stop.** `POST /api/v1/motion/stop` is a functional
   stop, not an emergency stop. Never describe it, or anything in FWS, as an
   E-stop or a safety function. Read [SAFETY.md](SAFETY.md).
6. **Every value has an age.** Stale state is unknown state. Check timestamps
   before acting on telemetry.
7. **Fairino firmware differs by version.** Call shapes, the status frame and
   program loading change between releases. FWS hides that; check
   `GET /api/v1/system/support` and [docs/firmware-support.md](docs/firmware-support.md)
   instead of guessing from an SDK example.
8. **Programs from prompts are drafts.** `POST /api/v1/prompt` produces a
   program a person must approve before it can run. Keep it that way.

Useful entry points: [docs/quickstart.md](docs/quickstart.md),
[docs/python-client.md](docs/python-client.md),
[docs/ai-assistants.md](docs/ai-assistants.md), `GET /openapi.json` on a
running gateway (also committed as [openapi.json](openapi.json)), and
[docs/llms.txt](docs/llms.txt).

## If you are changing this repository

```bash
pip install -e ".[dev]"
pytest -q -n 4                  # all against the simulator, no robot
ruff check fws fws_console tools tests
mypy fws/protocol fws/driver.py fws/telemetry.py fws/files.py fws/firmware.py fws/frames.py fws/trust.py fws/access.py fws/finite.py fws/status_loss.py
```

- Python 3.11 is the deployment target and must stay green.
- `openapi.json` is committed and CI fails on drift. If you change a route,
  regenerate it and say why in the PR.
- Do not hand-edit generated modules under `fws/protocol/`.
- A change to anything named `stop`, the driver's refusal list, the invoker's
  gating, or `SAFETY.md` needs a safety note in the PR (see
  [CONTRIBUTING.md](CONTRIBUTING.md)). The stop path is never gated, never
  authenticated, and always returns 200.
- A stop route is a coroutine that runs its work through
  `stopping.on_a_stop_thread`, so that it never waits for one of the worker
  threads every other route shares. Nothing but a stop uses those threads.
  `tests/test_a_stop_has_a_thread_of_its_own.py` reads the package for both.
- A stop routine runs inside `RobotDriver.a_stop()`, which
  `stopping.safe_stop` and `stopping.stop_program` enter: the link is kept
  for it, and a command that a request asked for before it ended is refused
  with `driver.Overtaken` (409, `overtaken_by_stop`). So a step of a stop
  sends through `RobotDriver.stop_call` and nothing else, a new stop routine
  goes through one of those two functions, and a route that catches
  `RobotError` raises its `HTTPException` inside that `except`, where the
  answer keeps the code.
- A command that does not go through `RobotDriver._call` is held against
  nothing by the link, so whoever sends it asks
  `RobotDriver.not_overtaken("<its name>")` first, and makes sure a stop
  that begins right after has the last word at that device: by asking with
  the device in hand (a Modbus write, `signals.py`), or by asking again
  when the command has been sent and undoing it (the start of a sander on
  the network, `sanding_api.py`). Where neither can be done, it asks right
  before the command is sent and the docs say what is left (the
  controller's shell, `services_api.py`). What switches something off
  never asks.
- The "on" of a sander is held against the sander's own "off" as well
  (`sanding_api._not_after_an_off`), which is no stop routine: at the same
  two moments for a sander on the network, and with the link in hand
  (`RobotDriver._call(first=...)`) for one on an output. The "off" itself
  waits for nothing and cancels nothing else.
  `tests/test_the_ways_out_of_the_gateway.py` lists every module that opens
  a connection, and fails for a new one.
- What the stop routine switches without telling its owner (the sander)
  is brought up to date from what a run of that routine did, never from
  the fact that one ran. Each run notes it with the driver. For a tool on
  its own network: what became of the run's command, the tool's answer,
  under the run that was read before the command went out
  (`RobotDriver.note_safe_stop`). For an output of the controller: where
  the run left it, one note made from every write to that output after
  the program was stopped, the safe outputs and then the named signals
  (`RobotDriver.note_safe_stop_output`, `stopping.left_at`). One run can
  write to an output more than once and the last write stands: a note for
  each write said "left at 0" of an output that the same run then set to
  1. And a write that was not taken may have been carried out, so after
  it the output is known only where it stood at that value already. Runs
  at the same moment are held against each other: in which order their
  writes went out is not noted, so the output is known only where they
  all left it at the same value. The owner of a tool on its own network
  notes how many runs had begun when its own command went out
  (`RobotDriver.safe_stops_begun`), and its record gives way to the
  latest run after that (`safe_stops_left`). The owner of something on an
  output reads how many notes the driver had kept before its own command
  goes out (`RobotDriver.safe_stop_outputs_noted`), and its record gives
  way to every note from after that (`safe_stop_left_output`), whenever
  the run began: a run writes before the program is stopped and again
  after, and a command can go out in between. Read after the command, or
  held against the runs that began after it, the record said "off" of an
  output that a run then set to 1. Either way: "off" where the command
  was taken or the output was left at 0, "on" where a digital output was
  left at 1, "off (failed)" for everything else. Never from the audit
  log: a name that ends in "stop" says nothing
  about what was switched off. And never from a run that has only begun:
  the record said "off" of a sander whose output the controller had
  refused to switch, and of one whose box the stop had not reached.
- What confirms a command is what the device said after it. A wait for a
  device's feed takes the moment the command was done and counts only a
  message from then on (`OnRobotSander.wait_stopped`), and it waits for a
  value the device was seen to send: the sander's "off" waited three
  seconds each time for a target speed of 0, which its box never sends.
- A record of what was commanded is read by its exact word. Only "off" is
  an "off": an "off (failed)" was not carried out, and a word the reader
  does not know says nothing (`sanding_api._may_run`, `commandedTag` in
  the console's `sander.js`). Every reader took each word but "on" for an
  "off", and reported a sander as off that nothing had switched off.
- Whether a stop makes an output safe is read from what a stop writes to
  it (`stopping.stop_writes`), never from the output's being listed. A
  stop writes `[safety] safe_outputs` as they are listed, an output that
  is listed twice both times, and then the named signals that have a safe
  value. The sander's start took "listed" for "switched off by a stop",
  and was let through for an output that every stop would have set to 1
  (`sanding_api.a_stop_would_start`).
- A thread that keeps something up for as long as the gateway runs (the
  lease watchdog, a feed) catches every error in its loop, says it where
  its state is read, and goes on: `ControlLock._reap_loop`,
  `OnRobotSander._run_feed`. One that ends on an error takes its duty with
  it, and the state keeps what it said last. The sander's feed did, on a
  message of a shape it did not know. And it ends with the run of the
  gateway that started it (`_lifespan`): the app is one for the whole
  process, and a feed that stayed would write what its device does next
  into the log, and onto the event bus, of the run after it.
- What a device or a box sends is read where it comes in. A value the
  gateway works on (a flag that a start is refused on, a number it
  compares) is not guessed at when it cannot be read, and never read as
  0: the message is not taken, and the state says why
  (`onrobot.unreadable`).
- Firmware facts live in `fws/support_matrix.py`. Change them only with a
  source (release note, manual page or a measurement).
- Text that came from outside is never code. A comment in a program the
  gateway writes goes through `fws/lua_text.py` (`comment`, and `join` for
  the lines), and a pattern for a name ends in `\Z`: in Python `$` also
  matches before a line feed at the end. Tests read the package for both.
- A test double is only useful if it is honest: when the simulator diverges
  from the real controller, say so in its docstring.
- The console (`fws_console/`) is plain ES modules, served as they are: no
  build step, no framework, no `package.json`, and no outside URL in a
  shipped file, because a robot cell may have no internet. A value from a
  gateway answer goes into `innerHTML` only through `esc()`, and a
  confirmation uses `dialog()` from `js/ui.js`, never `window.confirm`.
  Nothing under `fws/` imports `fws_console`. Tests and CI hold each of
  these.
- Tests that move real hardware refuse to run when `CI` is set. Never remove
  that guard.
- If you add or rename a docs page, add it to `mkdocs.yml` and to
  `docs/llms.txt` (a test checks this).
