"""The one stop routine.

Every stop in the gateway runs this: the open POST /motion/stop, POST
/safety/stop, the lease watchdog when a client goes quiet, and a forced lease
break. Before this module there were three different stops, and only the one
behind an API key drove the safe outputs. On a paint cell that meant the stop
anybody could reach, and the watchdog that fires when the dashboard dies
mid-spray, both left the gun on.

THE ORDER IS THE POINT.

1. Safe outputs (config: [safety] safe_outputs). A robot that has come to rest
   with the gun still open is not stopped in any sense that matters on a spray
   cell.
2. ProgramStop, so the resident Lua program (RAW_cell.lua) cannot issue
   another move or switch the gun back on. Skipped only when the interpreter
   reads as idle; sent when its state cannot be read.
3. ImmStopJOG, then StopMotion: jogs and program-space moves.
4. Gateway path runners are told to abort (no wire traffic).
   Tools reached over their own network (FIRST_ON_STOP, e.g. a sander
   behind its control box) are told to stop at the same moment as step 1,
   each from its own thread, so a box that does not answer delays nothing.
5. Safe outputs once more. Between step 1 and step 2 the Lua program was still
   running and could have set the output again. Writing it a second time once
   the program is stopped closes that gap for the price of one call per output.
   Where those writes leave each output is what the routine notes with
   the driver (RobotDriver.note_safe_stop_output), for the records of what
   a stop switches without telling its owner. Nothing is sent for the note.

From the first step to the last the link to the controller is kept for the
stop (RobotDriver.a_stop): only the calls of a stop are sent, a question
that arrives waits until the routine has ended, and a command that a
request asked for before then is not sent at all. Before that, whatever
waited for the link was sent as soon as the stop was through: on the
simulator a request to start a program, which had waited behind a slow
read, started the program after the stop (25 Dec 2026).

Every step runs even if an earlier one fails: a controller that refuses one
call may honour the next. That holds whatever a step fails with. The driver
reports a controller that refuses or does not answer in its own two errors,
and for a long time those were the only ones caught here; anything else (a
safe value that is not a number, an error nobody foresaw in the code a step
runs through) ended the stop at that step, with the arm not yet told to
stop. Now each step is on its own: what it raises becomes its result, and
the next step runs. Every wire call goes through RobotDriver.stop_call,
which skips the circuit breaker and goes to the front of the driver's lock
queue.

None of this is an emergency stop or a protective stop. It is an operational
stop sent over a network to a controller that has to be listening. The
physical E-stop, the controller's safety inputs and a hardwired spray-enable
interlock are the safety functions; this is the layer above them.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import contextvars
import functools
import threading
import time
from collections.abc import Callable
from typing import Any, NamedTuple

from .driver import RobotError, stop_waits
from .finite import finite

#: How many stops can run at the same moment on threads of their own. More
#: than that wait for one of those to end, which is what they would do at
#: the link to the controller in any case: a stop waits for another stop's
#: call.
STOP_THREADS = 8
#: The same for a request that switches a tool off. It has threads apart
#: from the stops', because it can wait seconds for the tool's own box to
#: say that it has stopped, and a stop must not wait for that. More of them
#: than a stop has: programs that watch a run each repeat their "off" after
#: a stop, a dozen within three seconds on one cell, and none of those
#: should wait for another to hear back from the tool.
TOOL_OFF_THREADS = 16
_stop_threads = concurrent.futures.ThreadPoolExecutor(
    max_workers=STOP_THREADS, thread_name_prefix="fws-stop")
_tool_off_threads = concurrent.futures.ThreadPoolExecutor(
    max_workers=TOOL_OFF_THREADS, thread_name_prefix="fws-tool-off")


async def _on(threads: concurrent.futures.ThreadPoolExecutor,
              fn: Callable[[], Any]) -> Any:
    loop = asyncio.get_running_loop()
    context = contextvars.copy_context()
    sent = loop.run_in_executor(threads, functools.partial(context.run, fn))
    # Shielded: a request that ends early (its client hung up, the server
    # gave up on it) has still asked. Without this, one that was waiting
    # for a thread was taken out of the line and never sent.
    sent.add_done_callback(_heard)
    return await asyncio.shield(sent)


def _heard(sent: asyncio.Future[Any]) -> None:
    """Take note of what a call on one of these threads raised.

    When its request has ended early nobody else does, and asyncio then
    writes "Future exception was never retrieved" into the log. The request
    that is still there gets the exception as before.
    """
    if not sent.cancelled():
        sent.exception()


async def on_a_stop_thread(fn: Callable[[], Any]) -> Any:
    """Run `fn` on a thread that is kept for stops, and wait for it without
    holding the event loop. For the stop routes and nothing else.

    The web framework runs a route that is a plain function on a worker
    thread, and all routes share forty of those (anyio's default). A request
    that asks the controller something keeps its thread while it waits for
    the one link, for up to ten seconds. With forty of them waiting, a stop
    that arrived had no thread to run on, and it got as far as the link only
    when enough of the others were done: 9.9 s on the simulator, behind 45
    requests for a read the simulator answered 4 s late. A controller that
    answers late does not open the driver's circuit breaker, which is what
    keeps the threads free when a controller is gone.

    So a stop does not share those threads. What it runs on is here, and
    nothing but another stop uses it.
    """
    return await _on(_stop_threads, fn)


async def on_a_tool_off_thread(fn: Callable[[], Any]) -> Any:
    """The same for a request that switches a tool off (the sander): it
    does not wait for one of the shared worker threads, and it does not
    take a stop's."""
    return await _on(_tool_off_threads, fn)

NO_SAFE_OUTPUTS = (
    "no safe outputs are configured ([safety] safe_outputs is empty), so this "
    "stop did not touch the spray gun or any other tool output")


def _error(e: Exception) -> str:
    """What a step that failed reports. The driver says what happened in its
    own words; anything else was not foreseen, so its kind is named too."""
    if isinstance(e, (RobotError, OSError)):
        return f"error: {e}"
    return f"error: {type(e).__name__}: {e}"


def _drive_outputs(driver, safe_outputs) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for out in safe_outputs:
        label = out.name or f"{out.kind} output {out.index}"
        if not finite(out.safe_value):
            # No output can be set to it, and a stop is not checked for
            # numbers XML-RPC cannot carry (see RobotDriver._call), so it is
            # held back here. It costs this output and nothing else.
            results.append({
                "output": label, "commanded": None,
                "result": f"error: not sent -- its safe value is "
                          f"{out.safe_value}, which is not a finite number"})
            continue
        try:
            if out.kind == "digital":
                driver.set_safe_digital(out.index, int(out.safe_value))
            elif out.kind == "tool_digital":
                driver.set_safe_tool_digital(out.index, int(out.safe_value))
            else:
                driver.set_safe_analog(out.index, out.safe_value)
            results.append({"output": label, "commanded": out.safe_value,
                            "result": "ok"})
        except Exception as e:          # one output never costs the rest
            results.append({"output": label, "commanded": out.safe_value,
                            "result": _error(e)})
    return results


class Write(NamedTuple):
    """One write that a stop makes to an output of the controller."""

    #: The output's kind as [safety] safe_outputs names it: "digital",
    #: "tool_digital" or "analog". "tool_analog" is the analog output on
    #: the tool flange, which only a named signal can drive.
    kind: str
    index: int
    #: As it is sent: 0 or 1 to a digital output, percent of its range to
    #: an analog one.
    value: float
    #: The named signal whose safe value it is. None for an entry of
    #: [safety] safe_outputs.
    signal: str | None


def written(out) -> float | None:
    """What a stop writes to one of [safety] safe_outputs: a whole number
    to a digital output, the safe value as it stands to an analog one.
    None where it writes nothing, because the safe value is no finite
    number. _drive_outputs does the writing, and
    tests/test_a_stop_that_would_start_the_sander.py holds the two
    together."""
    if not finite(out.safe_value):
        return None
    if out.kind in ("digital", "tool_digital"):
        return int(out.safe_value)
    return out.safe_value


def stop_writes(safe_outputs, signals=None) -> list[Write]:
    """Every write that safe_stop makes to an output of the controller
    when it makes the outputs safe, in the order it makes them: [safety]
    safe_outputs as they are listed, then the named signals that have a
    safe value (`signals`, as safe_stop is given it). A stop does all of
    that twice, before the program is stopped and again after.

    Nothing is sent. It is for whoever has to know what a stop does to
    one output before a stop comes. An output can be listed twice, a safe
    value can be 1, and a named signal can sit on an output that the
    settings file lists with another value. The last write stands, and
    for a sander on that output a 1 on the way is a start
    (fws/sanding_api.py).
    """
    writes = [Write(out.kind, out.index, value, None)
              for out in safe_outputs
              if (value := written(out)) is not None]
    named = getattr(signals, "stop_writes", None)
    if named is not None:
        writes += [Write(*w) for w in named()]
    return writes


def written_to(safe_outputs, kind: str, index: int,
               signals=None) -> list[float]:
    """The values that a stop writes to one output, in the order it writes
    them (stop_writes). Empty where no stop writes that output."""
    return [w.value for w in stop_writes(safe_outputs, signals)
            if w.kind == kind and w.index == index]


def left_at(tried) -> float | None:
    """Where a series of writes leaves one output. `tried` has, for each
    write in the order it was made, the value and whether the controller
    took it. None: it cannot be said.

    A write that was taken leaves the output at its value. One that was
    not taken may have been carried out all the same, when only its answer
    got lost on the way. So after it the output is known only where it
    stood at that value already."""
    at: float | None = None
    for value, took in tried:
        if took:
            at = float(value)
        elif at != value:
            at = None
    return at


def _note_outputs(driver, safe_outputs, results, named=()) -> None:
    """Tell the driver how this run left each output of the controller
    that it wrote to (RobotDriver.note_safe_stop_output): at which value,
    or that this cannot be said (left_at).

    `results` and `named` are those of the writes after the program was
    stopped, the safe outputs and then the named signals, which is the
    order they were made in. A program can set an output between the two
    rounds, so the first round does not say how the run left it. One
    output can be written more than once in a round: it can be listed
    twice, and a named signal can sit on an output that is listed as
    well. The last write stands, so there is one note for an output, made
    from all of them. A note for each write said "left at 0" of an output
    that the same run then set to 1.

    Each entry of `named` says what it put on the wire (`_wrote`,
    SignalIO.drive_safe): an output and a value, or None for a signal
    that wrote to no output of the controller. Where one of them does not
    say it (the layer failed as a whole, or it is a stand-in in a test),
    it may have written to any output after the list did. Every output
    that this run is known to have written to is then noted as one of
    which nothing can be said.

    For the records of what a stop switches without telling its owner
    (the sander: fws/sanding_api.py). It sends nothing, and a driver that
    cannot keep it (a stand-in in a test, one from before this was kept)
    changes nothing about the stop."""
    with contextlib.suppress(Exception):
        note = driver.note_safe_stop_output
        tried: dict[tuple[str, int], list[tuple[float, bool]]] = {}
        for out, entry in zip(safe_outputs, results, strict=False):
            value = written(out)
            if value is None:
                continue                # held back: nothing was written
            tried.setdefault((out.kind, out.index), []).append(
                (value, entry["result"] == "ok"))
        said = True
        for entry in named:
            try:
                wrote = entry["_wrote"]
                if wrote is None:
                    continue
                kind, index, value = wrote
                tried.setdefault((str(kind), int(index)), []).append(
                    (float(value), entry["result"] == "ok"))
            except Exception:
                said = False
        for (kind, index), series in tried.items():
            note(kind, index, left_at(series) if said else None)


def _drive_signals(signals, driver) -> list[dict[str, Any]]:
    """Named signals with a safe_value. A fault in that layer must not cost
    the motion stop, so anything it raises becomes one failed entry."""
    if signals is None:
        return []
    try:
        return signals.drive_safe(driver)
    except Exception as e:
        return [{"output": "named signals", "commanded": None,
                 "result": f"error: {e}"}]


def _stop_program_if_running(driver) -> str:
    """ProgramStop unless the interpreter is known to be idle.

    The state is read on the stop path too (front of the queue). If it cannot
    be read, ProgramStop is sent anyway: not knowing whether the program runs
    is a reason to stop it, not to leave it.
    """
    try:
        rtn = driver.stop_call("GetProgramState")
        code = rtn[1] if isinstance(rtn, list) and len(rtn) > 1 else None
    except Exception:                   # whatever it was: cannot tell
        code = None
    if code == 1:
        return "not running"
    try:
        driver.program_stop()
        return "ok"
    except Exception as e:
        return _error(e)


#: Steps other parts of the gateway add to every stop that halts motion,
#: as (result name, callable(driver) -> "ok" | "error: ..." | None). They run
#: after the motion commands. Only for steps that make the cell safer, such
#: as taking the arm out of hand-guide mode (fws/handguide.py).
#:
#: What a step sends to the controller it sends through
#: RobotDriver.stop_call, here and in FIRST_ON_STOP: to the front of the
#: queue and past the circuit breaker. A step in FIRST_ON_STOP has a thread
#: of its own, and an ordinary call made there would wait until the routine
#: has ended, because the link is kept for the stop until then.
AFTER_STOP: list[tuple[str, Any]] = []

#: Steps started at the very beginning of every stop, each on its own thread,
#: as (result name, callable() -> "ok" | "error: ..." | other text | None).
#: For tools the gateway reaches over a network of their own (a sander behind
#: its control box): the command leaves at once, and a device that does not
#: answer cannot delay the motion stop. Collected at the end of the stop.
FIRST_ON_STOP: list[tuple[str, Any]] = []
FIRST_ON_STOP_WAIT_S = 1.0


def _start_first() -> list[tuple[str, threading.Thread | None,
                                 dict[str, Any]]]:
    started: list[tuple[str, threading.Thread | None, dict[str, Any]]] = []
    for name, hook in list(FIRST_ON_STOP):
        box: dict[str, Any] = {}

        def run(hook=hook, box=box) -> None:
            try:
                box["outcome"] = hook()
            except Exception as e:      # a hook must never break a stop
                box["outcome"] = _error(e)

        try:
            t = threading.Thread(target=run, name=f"stop-{name}", daemon=True)
            t.start()
        except Exception as e:
            # A process that is out of threads cannot start one. That costs
            # this tool its stop command and nothing else: the controller's
            # steps need no thread.
            box["outcome"] = _error(e)
            started.append((name, None, box))
            continue
        started.append((name, t, box))
    return started


def _collect_first(started, results: dict[str, Any]) -> None:
    deadline = time.monotonic() + FIRST_ON_STOP_WAIT_S
    for name, t, box in started:
        if t is not None:
            t.join(max(0.0, deadline - time.monotonic()))
        if t is not None and t.is_alive():
            results[name] = (f"error: no answer within "
                             f"{FIRST_ON_STOP_WAIT_S:g} s")
        elif box.get("outcome") is not None:
            results[name] = box["outcome"]


def _link(waits: list[dict[str, Any]], took_s: float) -> dict[str, Any]:
    """What a stop waited for on the one link to the controller.

    `waited_s` is how long its calls waited for the link, all of them
    together. `behind` is the call that had the link during the longest of
    those waits, and `ended` what became of it: True when it was a read and
    the gateway ended it for this stop, False when it was a command and the
    stop waited for its answer. Both are None when nothing was in the way.
    `took_s` is the whole routine, from its start to its last step.
    """
    longest = max(waits, key=lambda w: w["waited_s"], default=None)
    return {"waited_s": round(sum(w["waited_s"] for w in waits), 3),
            "behind": longest["behind"] if longest else None,
            "ended": longest["ended"] if longest else None,
            "took_s": round(took_s, 3)}


@contextlib.contextmanager
def _as_a_stop(driver, *, safe_stop: bool = False):
    """Tell the driver that a stop routine runs from here to the end of
    the block (RobotDriver.a_stop): until then nothing but a stop gets the
    link, and a command some request asked for is not sent.

    `safe_stop` says that it is the routine that makes the outputs safe
    and tells the tools to stop. The driver counts those runs, for the
    records of what such a run switches off (RobotDriver.safe_stops_begun).

    A stop must run whatever becomes of that, so a driver that cannot say
    it (a stand-in in a test, one from before 0.1.0a25) changes nothing
    about the steps: they run as they did."""
    with contextlib.ExitStack() as told:
        with contextlib.suppress(Exception):
            told.enter_context(driver.a_stop(safe_stop=safe_stop))
        yield


def stop_program(driver) -> dict[str, Any]:
    """What POST /execution/stop sends: ProgramStop, then StopMotion.

    Each goes on the stop path (RobotDriver.stop_call): to the front of the
    queue for the link, past the circuit breaker, and a read that has the
    link is ended for it. They were ordinary calls until 0.1.0a25, so the
    button that stops a program waited behind every read that was there
    before it, and was refused without being sent while the breaker held
    the controller for gone.

    Each is attempted whatever became of the other. Never raises; returns
    the two `results` and `link`, what the calls waited for (see _link).
    It is not the stop routine: it drives no safe output and ends no jog.
    It is a stop all the same, and the link is kept for it as for that
    routine (see _as_a_stop).
    """
    started = time.monotonic()
    results: dict[str, str] = {}
    with _as_a_stop(driver), stop_waits() as waits:
        for name, send in (("ProgramStop", driver.program_stop),
                           ("StopMotion", driver.stop_motion)):
            try:
                send()
                results[name] = "ok"
            except Exception as e:      # the other call is still sent
                results[name] = _error(e)
    return {"results": results,
            "link": _link(waits, time.monotonic() - started)}


def safe_stop(driver, safe_outputs, abortables=None, *,
              program: bool = True, motion: bool = True,
              signals=None) -> dict[str, Any]:
    """Run the stop sequence. Never raises; returns the per-step outcome.

    program / motion select which halves run; both are on except for the
    lease watchdog, which stops only what the lapsed lease was driving. The
    safe outputs are driven whenever either half runs.

    The result has the step results, a flat `failed` list and `ok`. A safe
    output is commanded, never confirmed: this firmware cannot read control-box
    outputs back over 20003.

    It also has `link`: how long the stop waited for the link to the
    controller, and behind which call (see _link).

    `signals` is the named-signal layer (fws/signals.py SignalIO), or None.
    Its outputs that carry a safe_value are driven with the configured ones:
    controller outputs in line, Modbus outputs from their own threads so a
    device that does not answer cannot delay the motion stop.
    """
    started = time.monotonic()
    with _as_a_stop(driver, safe_stop=True), stop_waits() as waits:
        out = _steps(driver, safe_outputs, abortables, program=program,
                     motion=motion, signals=signals)
    out["link"] = _link(waits, time.monotonic() - started)
    return out


def _steps(driver, safe_outputs, abortables, *, program: bool, motion: bool,
           signals) -> dict[str, Any]:
    """The steps of safe_stop, in their order."""
    results: dict[str, Any] = {}
    first = _start_first()
    results["safe_outputs"] = _drive_outputs(driver, safe_outputs)
    named = _drive_signals(signals, driver)
    if named:
        results["safe_signals"] = named

    if program:
        results["ProgramStop"] = _stop_program_if_running(driver)
    steps = (("ImmStopJOG", driver.stop),
             ("StopMotion", driver.stop_motion)) if motion else ()
    for name, fn in steps:
        try:
            fn()
            results[name] = "ok"
        except Exception as e:          # the next step still runs
            results[name] = _error(e)

    if abortables is not None and motion:
        try:
            reached = abortables.request_abort_all()
            failed_aborts = abortables.failed_last_call
            results["runners"] = (
                f"{reached} aborted" if not failed_aborts
                else f"{reached} aborted, {failed_aborts} FAILED to abort -- "
                     f"use the physical stop")
        except Exception as e:          # the outputs below are still driven
            results["runners"] = (f"{_error(e)} -- the path runners could "
                                  f"not be told; use the physical stop")

    results["safe_outputs_after_program_stop"] = _drive_outputs(
        driver, safe_outputs)
    if named:
        results["safe_signals_after_program_stop"] = _drive_signals(
            signals, driver)
    # After the last write of this run to an output of the controller,
    # and before the wait for the devices on other networks: where the
    # run left each of those outputs is known from here on.
    _note_outputs(driver, safe_outputs,
                  results["safe_outputs_after_program_stop"],
                  results.get("safe_signals_after_program_stop", ()))
    if named:
        for key in ("safe_signals", "safe_signals_after_program_stop"):
            with contextlib.suppress(Exception):
                signals.settle(results[key])
            for entry in results[key]:
                # results must stay plain data, and say what they said
                entry.pop("_thread", None)
                entry.pop("_wrote", None)

    if motion:
        for name, hook in list(AFTER_STOP):
            try:
                outcome = hook(driver)
            except Exception as e:      # a hook must never break a stop
                outcome = _error(e)
            if outcome is not None:
                results[name] = outcome

    _collect_first(first, results)

    failed = [k for k, v in results.items()
              if isinstance(v, str) and (v.startswith("error")
                                         or "FAILED" in v)]
    for key in ("safe_outputs", "safe_outputs_after_program_stop",
                "safe_signals", "safe_signals_after_program_stop"):
        failed += [f"{key}: {o['output']}" for o in results.get(key, [])
                   if o["result"] != "ok"]
    out: dict[str, Any] = {"results": results, "failed": failed,
                           "ok": not failed}
    if not safe_outputs and not named:
        out["warning"] = NO_SAFE_OUTPUTS
    return out


#: The steps of safe_stop's motion half, by their names in `results`. The
#: steps that other parts of the gateway add to it (AFTER_STOP) are of
#: that half too.
MOTION_STEPS = ("ImmStopJOG", "StopMotion", "runners")


def halves_left(report: dict[str, Any]) -> tuple[bool, bool]:
    """Which halves of safe_stop a run did not get through, by the `failed`
    of its report: (program, motion), in the words safe_stop takes them in.

    For the lease watchdog, the one caller that runs the routine again by
    itself when a run did not go through (fws/stop_again.py,
    app._watchdog_stop). A half that went through is not sent again: the
    gateway does not see what was started at the pendant since, and a
    stop that was owed for a tool that did not answer must not end that.

    A safe output or a tool that failed is of neither half. Those are
    driven in every run, whichever halves it has.
    """
    failed = set(report.get("failed") or ())
    motion = {*MOTION_STEPS, *(name for name, _ in AFTER_STOP)}
    return "ProgramStop" in failed, bool(failed & motion)


def confirm_outputs(telemetry, safe_outputs, sent_at: float, *,
                    timeout_s: float = 0.8) -> dict[str, Any]:
    """Read the safe outputs back from status frames that arrived AFTER the
    stop's commands were sent, and say whether each one is at its safe value.

    `sent_at` is the time the stop routine RETURNED, not the time the stop
    was asked for. A frame that arrived between the request and the output
    command shows the output as it was before the stop; read as a result it
    reported a sander that had just been switched off as still on.

    Per output and overall, `confirmed` is True (a fresh frame, from a
    position trusted on this firmware, shows the safe value), False (such a
    frame shows it is NOT at the safe value) or None (cannot tell: no fresh
    frame, or the field's position is not trusted on this firmware). None is
    never rounded up to True. Runs after the stop commands, never before.

    Never raises. This is a report inside the answer to a stop that has been
    sent, and inside the watchdog's audit line: if reading it back fails,
    `confirmed` is None and `why` says what failed.
    """
    try:
        return _confirm_outputs(telemetry, safe_outputs, sent_at, timeout_s)
    except Exception as e:
        return {"confirmed": None, "outputs": [],
                "why": f"the readback failed: {type(e).__name__}: {e}"}


def _confirm_outputs(telemetry, safe_outputs, sent_at: float,
                     timeout_s: float) -> dict[str, Any]:
    from . import frames  # late: keeps this module importable on its own

    if not safe_outputs:
        return {"confirmed": None, "outputs": [],
                "why": "no safe outputs are configured"}
    deadline = time.monotonic() + timeout_s
    snap = telemetry.snapshot()
    # A False from the first frame after the command is not final: the
    # controller may not have switched yet. Keep reading until the window
    # closes or every output reads safe.
    # The same holds for a value from a position that is not trusted on this
    # firmware: it confirms nothing either way, but the row still reports
    # what was read, and that must be the value after the command.
    while True:
        new = snap.get("fresh") and (snap.get("ts") or 0) > sent_at
        rows = [_read_back(snap, o, bool(new), frames) for o in safe_outputs]
        done = new and all(r["_safe"] is not False for r in rows)
        if done or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
        snap = telemetry.snapshot()
    for r in rows:
        del r["_safe"]
    states = [r["confirmed"] for r in rows]
    overall = (False if False in states
               else None if None in states else True)
    return {"confirmed": overall, "outputs": rows,
            "source": "telemetry-8083"}


def _read_back(snap, out, new: bool, frames) -> dict[str, Any]:
    label = out.name or f"{out.kind} output {out.index}"
    # `_safe`: whether the value read is the safe one, whatever its trust.
    row: dict[str, Any] = {"output": label, "expected": out.safe_value,
                           "read": None, "confirmed": None, "_safe": None}
    if not finite(out.safe_value):
        row["expected"] = None
        row["why"] = ("its safe value is not a finite number, so there is "
                      "nothing to compare a reading with")
        return row
    if not new:
        row["why"] = "no status frame arrived after the stop was issued"
        return row
    key = {"digital": "digital_out", "tool_digital": "tool_do"}.get(
        out.kind, "analog_out")
    level = (snap.get("trust") or {}).get(key)
    raw = (snap.get("status") or {}).get(key)
    if level is None or raw is None:
        row["why"] = "this firmware's status frame does not carry it"
        return row
    if out.kind in ("digital", "tool_digital"):
        read = (raw >> out.index) & 1
        safe = read == int(out.safe_value)
    else:
        if out.index >= len(raw):
            row["why"] = "the status frame carries analog outputs 0 and 1 only"
            return row
        read = round(raw[out.index] / 40.95, 1)       # DAC count -> percent
        safe = abs(read - float(out.safe_value)) <= 2.0
    row["read"] = read
    row["_safe"] = safe
    if level not in frames.TRUSTED:
        row["why"] = (f"the frame shows {read}, but this field's position is "
                      f"{level} on this firmware, so it proves nothing yet")
        return row
    row["confirmed"] = safe
    return row
