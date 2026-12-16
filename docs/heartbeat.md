# Program heartbeat

!!! warning "Off by default, and not yet proven on a robot"
    The heartbeat is a software measure, not a safety function. It is
    switched off (`[heartbeat] enabled = false`) until the bench test below
    has passed on the arm it will run on.

On robot software 3.8 the controller has no stop on lost communication:
`SetRobotStopOnComDisc` first appears for 3.9.4. If the gateway's computer,
the network or the gateway itself dies while a program runs, nothing outside
the controller can stop that program. The heartbeat puts a stop **inside**
every program FWS generates.

## How it works

| Part | What it does |
|---|---|
| Gateway | changes system variable `counter_var` (default 19) every `period_s` (0.5 s) while it runs |
| Watcher (Lua aux thread) | reads the counter every 100 ms; when it has not changed for `timeout_ms` (3 s), drives `[safety] safe_outputs` to their safe values and sets `lost_var` (default 20) to 1 |
| Check before every move | if `lost_var` is 1: safe outputs again, then `error()`, which ends the program and the move it is in |
| Last line | sets `lost_var` to 2 so the watcher ends and the program can end |

It is added to programs FWS generates and uploads: go-to and return-home,
path replays, template builds and prompt builds. Programs you upload
yourself are never changed. `GET /api/v1/safety/heartbeat` shows the
settings and whether the gateway's writes are succeeding.

The default timeout is above the FR20's 1.22 s stall every 15 s (gap G2).
Do not lower it until that stall is understood.

## Known limits

- A path replay is one `MoveTPD` move. The check runs before it only; the
  watcher can switch the outputs off during it but cannot end it.
- The Lua interpreter runs ahead of motion, so the last line can run while
  the last move still executes. That move is covered by the check before
  it, not by the watcher.
- A gateway that comes back does not clear a raised flag: the program still
  ends at its next check. Nothing resumes on its own.

## Bench test (needs Meri's OK; in the air, nothing in reach, a person at the E-stop)

Run each step on the arm the heartbeat will run on, and record the robot
software version with the results.

1. **Compile only.** Upload a go-to program generated with the heartbeat on,
   do not run it, and read the compiler verdict from the controller log. It
   settles the Lua spellings `GetSysVarValue`/`SetSysVarValue` and the form
   `NewAuxThread(fws_hb_watch, 0)`.
2. **Ends normally.** Enable the heartbeat, run a short go-to (one small,
   slow joint move). Pass: the program reaches "stopped" on its own after
   the move. Fail: it stays "running" (the watcher keeps the program alive).
3. **Gateway goes quiet between moves.** Run a sequence of several slow
   moves; stop the gateway service mid-sequence. Pass: within about
   `timeout_ms` plus one move, the arm stops at the next check and the safe
   outputs (a test lamp, not the sander) switch off.
4. **Gateway goes quiet during a long move.** One long, slow move; stop the
   gateway during it. Record: do the outputs switch off within `timeout_ms`?
   Does the move continue to its end?
5. **Blending.** A blended sequence with and without the heartbeat: compare
   the paths and times.

Record the results in knowledge-base file 14 and in `CHANGELOG.md`; switch
`[heartbeat] enabled` on for that arm only once steps 1 to 3 pass.
