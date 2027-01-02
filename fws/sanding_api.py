"""Sanding: hardware profile, recipes, coverage, disc life, sander switching.

The gateway owns the DATA of a sanding process and the one tool output it can
make safe: the sander. It does not own the stroke. Constant-force motion runs
in the Lua program next to its moves (GET /api/v1/force/strategies), so
nothing here starts a move, and the coverage plan is geometry, not a program.

Switching the sander on is the one hazardous thing in this module, and it is
only accepted when a stop would switch it off again: the sander's output must
be listed in [safety] safe_outputs, every stop must set it to 0 and to
nothing else (a_stop_would_start), and the caller must hold the motion lease
so the watchdog covers a client that disappears. Switching it off is never
gated.
"""
from __future__ import annotations

import collections
import contextlib
import hashlib
import json
import pathlib
import threading
import time
import weakref
from collections.abc import Callable, Hashable, Iterator
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import Field

from . import onrobot, sanding_program, sequences, stopping, tool_table
from . import sanding as model
from .access import full_access
from .control import LeaseRefused
from .driver import Overtaken, RobotError, asked_at
from .finite_model import FiniteModel
from .lua_lint import fatal, lint_text
from .onrobot import OnRobotSander, SanderLinkError
from .poses import PoseError
from .sanding import (
    Panel,
    ProvenForceProgram,
    SandingError,
    SandingHardware,
    SandingRecipe,
    SandingStore,
)

#: The last sander command, kept beside the sanding store.
SANDER_STATE_FILENAME = "sander_state.json"
PREFIX = "/api/v1/sanding"
#: What the start of a sander on the network is called where it is refused
#: because of a stop (driver.Overtaken.call). No call to the controller has
#: this name.
SANDER_START = "SanderStart"
#: `detail.code` of the answer to an "on" for the sander that is not
#: carried out because of an "off" (POST /sander/off). The status is 409.
OVERTAKEN_BY_OFF = "overtaken_by_off"
#: How long an "off" waits for the feed of a sander on the network to say
#: "stopped", counted from the moment its commands were done. That is the
#: box's word that it took the stop, and no pad that stands. It came 0.07
#: to 0.12 s after the request in five "off"s on a cell with an OnRobot
#: Sander (28 and 31 Dec 2026). A sander whose feed does not say it by
#: then is answered `confirmed: false`.
SANDER_OFF_CONFIRM_S = 3.0
UI_PATH = "/ui/sanding"
_UI_FILE = pathlib.Path(__file__).parent / "ui" / "sanding.html"


class _AnOffCameFirst(Exception):
    """An "on" for the sander that is not carried out: the sander is being
    switched off, or has been since the request for the "on" arrived."""

    def __init__(self, *, under_way: bool) -> None:
        super().__init__(
            f"{SANDER_START}: not sent: the sander is being switched off "
            f"(POST {PREFIX}/sander/off). Ask again when that is done, if "
            f"this is still wanted." if under_way else
            f"{SANDER_START}: not sent: the sander has been switched off "
            f"since this was asked for (POST {PREFIX}/sander/off), and an "
            f"\"on\" that was asked for before an \"off\" is not carried "
            f"out after it. Ask again if it is still wanted.")


# The force signal is judged over this window, sampled at this period.
SIGNAL_WINDOW_S = 5.0
SIGNAL_PERIOD_S = 0.2


class Reasoned(FiniteModel):
    """Every change to process data says why, for the audit trail."""

    reason: str = Field(min_length=5, max_length=300,
                        description="why this change is made")


class HardwareBody(Reasoned):
    hardware: SandingHardware
    confirm: bool = Field(
        default=False,
        description="required: every recipe is checked against these values")


class ForceProgramBody(Reasoned, ProvenForceProgram):
    confirm: bool = False


class RecipeBody(Reasoned):
    recipe: SandingRecipe
    overwrite: bool = False


class CheckBody(FiniteModel):
    recipe: SandingRecipe


class CalibrateBody(Reasoned):
    measured_um: float = Field(gt=0, le=5000,
                               description="removal measured after running "
                                           "this recipe once, in micrometres")


class PlanBody(FiniteModel):
    recipe: SandingRecipe | None = None
    recipe_name: str | None = None
    panel: Panel


class ProgramBody(FiniteModel):
    corners: list[str] = Field(
        min_length=4, max_length=4,
        description="four taught poses, in order round the surface: 1 to 2 "
                    "along the strokes, 1 to 4 across them")
    recipe: SandingRecipe | None = None
    recipe_name: str | None = None
    mode: sanding_program.Mode = "dry_run"
    lift_mm: float = Field(default=50.0, gt=0, le=1000,
                           description="height of a dry run off the surface")
    speed_pct: float = Field(default=10.0, gt=0, le=100)


class DiscChangeBody(FiniteModel):
    grit: int = Field(ge=16, le=5000)
    note: str = Field(default="", max_length=200)


class DiscUsageBody(FiniteModel):
    metres: float = Field(ge=0, le=100000)
    seconds: float = Field(ge=0, le=1e6)
    recipe_name: str | None = None


class TraceBody(FiniteModel):
    forces_n: list[float] = Field(min_length=2, max_length=200000)
    dt_s: float = Field(gt=0, le=10)
    setpoint_n: float = Field(gt=0, le=300)
    tolerance_n: float = Field(gt=0, le=50)
    abort_n: float | None = Field(default=None, gt=0, le=500)


def stop_sets(out, safe_outputs, signals=None) -> stopping.Write | None:
    """What a stop sets the sander's output to: of the writes a stop makes
    to that output (stopping.stop_writes), the first that is not 0, and
    where each is 0 the first of them. None where no stop writes that
    output, or no output runs the sander (`out` is None).

    A sander on an output is on at 1 and off at 0. That its output is
    among [safety] safe_outputs does not say that a stop switches it off:
    a safe value can be 1, an output can be listed twice, and a named
    signal with a safe value can sit on the same output and is driven
    after the list. One write that is not 0 is enough, whatever comes
    after it: a sander takes it as its start.
    """
    if out is None:
        return None
    writes = [w for w in stopping.stop_writes(safe_outputs, signals)
              if w.kind == out.kind and w.index == out.index]
    return next((w for w in writes if w.value != 0),
                writes[0] if writes else None)


def a_stop_would_start(out, safe_outputs, signals=None) -> str | None:
    """Why a stop would not switch the sander on this output off but set
    the output to something else, in one sentence. None where every stop
    sets it to 0, where none writes it, and where no output runs the
    sander.

    The start is refused with it, the check of the cell is blocked with
    it, and the gateway's health carries it as a warning. Only a 1 on a
    digital output is called a start: that is the gateway's own "on".
    What the controller makes of another number, and a sander of a
    percentage on an analog output, is not known here.
    """
    w = stop_sets(out, safe_outputs, signals)
    if w is None or w.value == 0:
        return None
    digital = w.kind == "digital"
    to = f"{w.value:g}" if digital else f"{w.value:g} %"
    does = ("which would start the sander" if digital and w.value == 1
            else "which is not the 0 that switches the sander off, and "
                 "may start it")
    source = (f"[safety] safe_outputs gives that output a safe value of {to}"
              if w.signal is None else
              f'the safe value of the named signal "{w.signal}" puts {to} '
              f"on that output")
    return (f"every gateway stop sets {w.kind} output {w.index} to {to}, "
            f"{does}: {source}")


class SanderStartBody(FiniteModel):
    speed_rpm: float | None = Field(
        default=None, gt=0, le=30000,
        description="required unless the hardware's speed_control is fixed")
    confirm: bool = Field(
        default=False,
        description="required: this starts a rotating tool")


def build(get_driver, get_telemetry, get_settings, get_store,
          get_control, audit, make_link=OnRobotSander,
          get_poses=None, get_signals=None, publish=None) -> APIRouter:
    """`get_signals` gives the named-signal layer that a stop drives
    (signals.SignalIO), as safe_stop is given it. Without it only [safety]
    safe_outputs is looked at for what a stop does to the sander's
    output.

    `publish(kind, **fields)` is the gateway's event bus. The link of a
    sander on the network tells it when its feed is lost and when it is
    back (fws/onrobot.py).

    The router that is returned has `close_link()`, for the gateway's
    shutdown: the link and the thread of its feed end with the run that
    made them."""
    router = APIRouter()
    link_box: dict[str, Any] = {}
    link_lock = threading.Lock()
    api = APIRouter(prefix=PREFIX, tags=["sanding"])
    # What the gateway last commanded. The controller offers no output
    # readback on the firmware this was written against, so this is a record
    # of intent and is reported as such.
    sander: dict[str, Any] = {"commanded": None, "speed_rpm": None,
                              "at": None, "by": None}
    # Kept on disk beside the sanding store: a gateway restart does not stop
    # a sander, so forgetting that it was commanded on is the wrong default
    # (16 Dec 2026: after a restart the record was gone and every run had to
    # be started on a person's word that the sander was still).
    kept: dict[str, Any] = {"loaded_from": None}

    # A STOP SWITCHES THE SANDER OFF AND DOES NOT PASS THROUGH HERE.
    #
    # The stop routine (stopping.safe_stop) makes the sander's output
    # safe, or tells its box to stop, from wherever it is run: the open
    # stop route, the lease watchdog, a zone, the end of the gateway.
    # GET /sander is where the record catches up (_after_a_stop).
    #
    # It used to look for that stop in the audit log: an entry since the
    # "on" whose name ends in "stop", among the latest two hundred. The
    # end of a recording has such a name, and so have the stop on the
    # program card and a stop-class command through the invoker. None of
    # them switches a sander off, and after each the record said "off" of
    # a sander that ran (read in the code and reproduced on the
    # simulator, 26 Dec 2026; not seen on a cell).
    #
    # Then the driver counted the runs of that routine
    # (RobotDriver.safe_stops_begun), an "on" noted how many had begun
    # before the look that let it through (`stops`), and the record read
    # "off" as soon as a run had begun after that. Whatever had become of
    # that run's command for the sander: a write that the controller did
    # not take, a box that the stop could not reach, a stop that had sent
    # nothing yet. The record said "off" of a sander that ran, and the
    # next stop that could not reach its box said that the gateway had
    # not started it (read in the code and reproduced on the simulator,
    # 26 Dec 2026; not seen on a cell).
    #
    # After that each run noted with the driver what became of its
    # command for the sander (RobotDriver.note_safe_stop):
    # _stop_sander_on_stop for the box, and the routine for each entry
    # of [safety] safe_outputs, under the output and the value it had
    # written. The record gave way to the latest run that began after
    # its own command: "off" where its command was taken, "off (failed)"
    # where it was not. For a sander on an output it went by the note
    # for that output at 0. But a run can write to one output more than
    # once: the output can be listed twice, and a named signal can sit
    # on it, which is written after the list. A run that wrote 0 and
    # then 1 left "off" on record for an output that stood at 1. One
    # whose only write was a 1 left the record as it was. And a 0 from a
    # named signal was not seen at all (read in the code and reproduced
    # on the simulator, 26 Dec 2026; not seen on a cell).
    #
    # Then a sander on the network was as it is now, and for each output
    # of the controller that a run wrote to it made one note: where it
    # left the output, or that this cannot be said
    # (RobotDriver.note_safe_stop_output). The record of a sander on an
    # output went by the note of the latest run that had begun after its
    # own command. But a run writes to the outputs before the program is
    # stopped and again after. An "off" for the sander that arrived in
    # between was from before that run's last write, and the run had
    # begun before it. Where the run then left the output at 1, the
    # record read "off" for a sander that ran (read in the code and
    # reproduced on the simulator, 26 Dec 2026; not seen on a cell).
    #
    # Now the record of a sander on an output goes by every note that
    # was made after its own command went out, whenever the run that
    # made it began (_after_a_stop_wrote). The driver counts the notes
    # (RobotDriver.safe_stop_outputs_noted), and it holds the notes of
    # runs at the same moment against each other. A record made under
    # another driver, or read from the file after a restart, is older
    # than every run of this one.
    #
    # `stops` is what goes with what is on record.
    #
    # `begun`, for a sander on the network: how many runs had begun. For
    # an "on", before the look that let it through. For an "off" that a
    # route sent, when it was noted. A run that was under way then is
    # not taken for a later one, also where its command for the sander
    # went out after that "off". Only the order in which two answers came
    # could tell, and an answer can be late. Such a run tells the box to
    # stop and nothing else, so it makes no "off" wrong.
    #
    # `noted`, for a sander on an output: how many notes the driver had
    # kept. For an "on", before the look that let it through. No run is
    # under way then, so a note from after it is from a run that wrote
    # after that "on". For an "off" that a route sent, before its first
    # command went out. A note from after that is from a run that was
    # still writing then. Its last write to the sander's output may have
    # come just before the "off" all the same, because a run notes when
    # all its writes are done. The record then says "on" or "off
    # (failed)" of a sander that the "off" has stopped, and somebody
    # looks at it. The other way round it said "off" of one that ran.
    #
    # `noting`: one note at a time, and the look for a stop in one piece
    # with the note it leads to. Without it an "on" could write its note
    # between the two and have it overwritten with "off". Nothing on the
    # way of a stop takes this lock before its command has gone: what a
    # run notes it notes with the driver, an "off" has switched the
    # sander before it notes that, and the stop's step for the box reads
    # the record only when the box has not answered, to say what that
    # means (_stop_sander_on_stop).
    stops: dict[str, Any] = {"driver": None, "begun": 0, "noted": 0}
    noting = threading.RLock()

    def _state_file() -> pathlib.Path:
        return pathlib.Path(_store().path).parent / SANDER_STATE_FILENAME

    def _recall() -> None:
        path = _state_file()
        if kept["loaded_from"] == str(path):
            return
        kept["loaded_from"] = str(path)
        # Another data directory is another cell: nothing carries over.
        sander.clear()
        sander.update(commanded=None, speed_rpm=None, at=None, by=None)
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return
        if isinstance(data, dict) and sander["at"] is None:
            sander.update({k: data.get(k) for k in
                           ("commanded", "speed_rpm", "at", "by")})
            sander["restored_after_restart"] = True

    def _remember(**kw: Any) -> None:
        with noting:
            _recall()
            sander.update(kw)
            sander.pop("restored_after_restart", None)
            with contextlib.suppress(OSError):
                path = _state_file()
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(
                    {k: sander.get(k) for k in
                     ("commanded", "speed_rpm", "at", "by")}))
                tmp.replace(path)

    def _may_run() -> bool:
        """Whether the sander may be running as far as the record goes:
        what was last commanded is neither an "off" that was carried out
        nor nothing at all.

        An "off (failed)" is no "off". Whoever read the record took every
        word but "on" for one, and so a sander that nothing had switched
        off was reported as off, and a stop that could not reach its box
        said that the gateway had not started it (read in the code and
        reproduced on the simulator, 26 Dec 2026; not seen on a cell)."""
        return sander["commanded"] not in (None, "off")

    def _remember_on(d, begun: int, noted: int, speed_rpm,
                     request: Request) -> None:
        """Note an "on" that went out. `begun`: how many runs of the stop
        routine had begun on `d` (RobotDriver.safe_stops_begun) before the
        look that let this "on" through. `noted`: how many notes of where
        a run left an output `d` had kept by then
        (RobotDriver.safe_stop_outputs_noted)."""
        with noting:
            _remember(commanded="on", speed_rpm=speed_rpm,
                      at=time.time(), by=_actor(request))
            stops.update(driver=weakref.ref(d), begun=begun, noted=noted)

    @contextlib.contextmanager
    def _noted_as_an_off(by: str) -> Iterator[list[str]]:
        """An "off" that a route sends. Its commands go out inside this,
        and when they are done it is noted: "off" where they were all
        carried out, "off (failed)" where the list this gives holds what
        went wrong with one of them.

        With it goes what the stops had done (`stops`).

        How many runs of the stop routine have begun when the commands
        are done. For a sander on the network, only a run that begins
        after this has something to say about what this leaves on record
        (_after_a_stop). Without that, a stop that had switched the
        sander off before would make an "off" that failed since read as
        "off".

        And how many notes of where a run left an output the driver had
        kept before the first command went out. For a sander on an
        output, every note from after that is held against this "off"
        (_after_a_stop_wrote). Read when the commands were done, it took
        a run that wrote to the output after this "off", and noted that
        before this was written down, for one from before."""
        d = get_driver()
        noted = d.safe_stop_outputs_noted()
        failed: list[str] = []
        yield failed
        with noting:
            _remember(commanded="off (failed)" if failed else "off",
                      at=time.time(), by=by)
            stops.update(driver=weakref.ref(d),
                         begun=d.safe_stops_begun()[0], noted=noted)

    def _switched_by_a_stop(hw: SandingHardware) -> Hashable:
        """The name under which a run of the stop routine notes what
        became of its command for a sander on the network
        (RobotDriver.note_safe_stop): its box, which every run tells to
        stop (_stop_sander_on_stop). None: the sander is not on the
        network."""
        cfg = hw.sander_link
        if cfg is None:
            return None
        return ("sander", cfg.host, cfg.port, cfg.device_id)

    def _after_a_stop(hw: SandingHardware) -> None:
        """Bring the record up to date with the stops since its last
        command. `at` is when the run of the stop routine that counts
        began, not when somebody asked. While none has got as far as
        this sander, the record stays as it is: a stop that has begun
        has switched nothing off yet.

        A sander on the network, by what became of the command for its
        box of the latest run that began after the record's own. A
        sander on an output, by where the runs that were still writing
        after the record's own command left that output
        (_after_a_stop_wrote).

        Its command was not taken: "off (failed)", whatever the record
        said before. Also after an "off" that went through, and where
        nothing is on record, because who else has started the sander
        the gateway cannot see: a program on the controller sets the
        output, and a box takes a start from anybody.

        Its command was taken: "off". Also where nothing was on record:
        the gateway had commanded nothing, and now it has switched the
        sander off. Only an "off" that went through stays as it is, with
        who said so and when."""
        d = get_driver()
        what = _switched_by_a_stop(hw)
        if what is None and hw.sander_output is None:
            return
        with noting:
            under = stops["driver"]
            ours = under is not None and under() is d
            if what is None:
                _after_a_stop_wrote(d, hw.sander_output,
                                    stops["noted"] if ours else 0)
                return
            before = stops["begun"] if ours else 0
            took, refused = (
                run if run is not None and run[0] > before else None
                for run in d.safe_stops_left(what))
            if refused is not None and (took is None
                                        or refused[0] > took[0]):
                _remember(commanded="off (failed)", by="a gateway stop",
                          at=refused[1])
                # What comes after that run is held against it: a later
                # run that is taken makes this an "off", and a later one
                # that fails is the one on record then.
                stops.update(driver=weakref.ref(d), begun=refused[0],
                             noted=d.safe_stop_outputs_noted())
            elif took is not None and sander["commanded"] != "off":
                _remember(commanded="off", by="a gateway stop", at=took[1])

    def _after_a_stop_wrote(d, out, seen: int) -> None:
        """The same for a sander on an output of the controller: by where
        the runs that wrote to that output left it
        (RobotDriver.safe_stop_left_output), if that was noted after the
        command on record went out. `seen` is how many notes the driver
        had kept by then (`stops`), and `noting` is held.

        That counts a run that began before the command and made its
        last write after it. A run writes to the outputs before the
        program is stopped and again after, and an "off" can arrive in
        between. Runs at the same moment are one answer: the driver says
        where they left the output only where they all left it there.

        Left at 0: "off", as where a box took its command.

        A digital output left at 1: "on". That run has started the
        sander, or left it running: a 1 on that output is what the
        gateway's own "on" writes. At which speed, nobody has said.

        Everything else: "off (failed)". An analog output that was left
        at another value, which the gateway does not take for a start
        and cannot take for an "off". And an output of which it cannot
        be said where it stands, because the controller did not take a
        write (stopping.left_at).

        An "on" and an "off (failed)" are on record whatever was there
        before, and what is noted after that is held against it."""
        left = d.safe_stop_left_output(out.kind, out.index)
        if left is None or left[2] <= seen:
            return
        run, at, noted = left
        if at == 0:
            if sander["commanded"] != "off":
                _remember(commanded="off", by="a gateway stop", at=run[1])
            return
        if at == 1 and out.kind == "digital":
            _remember(commanded="on", speed_rpm=None, by="a gateway stop",
                      at=run[1])
        else:
            _remember(commanded="off (failed)", by="a gateway stop",
                      at=run[1])
        stops.update(driver=weakref.ref(d), begun=run[0], noted=noted)

    # FOR THE SANDER ITS "OFF" HAS THE LAST WORD.
    #
    # Switching the sander off is no stop routine: it keeps nothing from
    # the link and cancels nothing else (the driver's a_stop does both).
    # But an "on" that was asked for before an "off" must not be carried
    # out after it. A program that watches a run sends the "off" by itself
    # when the run has ended; a person presses "on" and then "off". Either
    # way the later one is the "off", and an "on" that was still waiting,
    # for the link or for the answer to a question, started the sander
    # after it.
    #
    # `running`: the offs whose commands are under way. `ended_at`: when
    # the commands of the latest one had been sent, as time.monotonic()
    # gave it. Its wait for the sander's feed comes after that and does
    # not count: an "on" that arrives then is the later of the two.
    offs: dict[str, Any] = {"running": 0, "ended_at": float("-inf")}
    offs_lock = threading.Lock()

    @contextlib.contextmanager
    def _an_off() -> Iterator[None]:
        with offs_lock:
            offs["running"] += 1
        try:
            yield
        finally:
            with offs_lock:
                offs["running"] -= 1
                offs["ended_at"] = time.monotonic()

    def _not_after_an_off() -> None:
        """Raise _AnOffCameFirst when the sander is being switched off, or
        has been since the request arrived that asked for the "on" this is
        called for. Nothing is sent to find that out."""
        with offs_lock:
            running, ended = offs["running"], offs["ended_at"]
        if running:
            raise _AnOffCameFirst(under_way=True)
        # When the request arrived is the gateway's note (driver.asked_now,
        # made for every request). Where these routes run without it there
        # is nothing to hold against an "off" that has ended, and what
        # cannot be shown to be the earlier one is sent. That the sander is
        # being switched off right now, above, needs no such note.
        asked = asked_at()
        if asked is None:
            return
        # `<=`, as the driver has it for a stop: where the clock gives both
        # the same reading, the "on" counts as the earlier one. That is the
        # side on which nothing is sent.
        if asked <= ended:
            raise _AnOffCameFirst(under_way=False)

    def _store() -> SandingStore:
        return get_store()

    def _actor(request: Request) -> str:
        return getattr(request.state, "api_key_label", None) or "anonymous"

    def _gate(domain: str, token: str | None) -> None:
        try:
            get_control().gate(domain, token)
        except LeaseRefused as e:
            raise HTTPException(e.status, str(e)) from e

    def _refuse(e: Exception, status: int = 422):
        raise HTTPException(status, str(e)) from e

    def _recipe(name: str) -> tuple[dict[str, Any], SandingRecipe]:
        try:
            entry = _store().recipe(name)
        except SandingError as e:
            _refuse(e, 404)
        return entry, SandingRecipe(**entry["recipe"])

    def _view(entry: dict[str, Any] | None, recipe: SandingRecipe,
              hw: SandingHardware) -> dict[str, Any]:
        findings = model.check(recipe, hw)
        return {**(entry or {"recipe": recipe.model_dump()}),
                "derived": model.derive(recipe, hw),
                "findings": findings,
                "blocked": model.blocked(findings)}

    # ------------------------------------------------------------ hardware
    @api.get("/hardware")
    def get_hardware():
        return {"hardware": _store().hardware().model_dump(),
                **_store().health()}

    @api.get("/hardware/templates")
    def templates():
        """Starting values for known tools. Read `verified` before trusting
        a number."""
        return {"templates": model.DEVICE_TEMPLATES}

    @api.put("/hardware")
    def put_hardware(body: HardwareBody, request: Request,
                     x_fws_control_token: str | None = Header(default=None)):
        """Describe what is on the flange and how it is wired.

        The proven-force-program record is kept across this call; it changes
        only through its own route.
        """
        if not (body.confirm or full_access()):
            raise HTTPException(422, "confirm=true required: every recipe "
                                     "is checked against these values")
        _gate("config", x_fws_control_token)
        hw = body.hardware
        old = _store().hardware()
        if hw.force_program is None or hw.force_program != old.force_program:
            hw = hw.model_copy(update={"force_program": old.force_program})
        _store().set_hardware(hw)
        audit("sanding.hardware", actor=_actor(request), reason=body.reason,
              compliance=hw.compliance, device=hw.device)
        return {"hardware": hw.model_dump()}

    @api.post("/hardware/force-program")
    def set_force_program(body: ForceProgramBody, request: Request,
                          x_fws_control_token: str | None = Header(
                              default=None)):
        """Record that a constant-force program was proven by hand.

        The gateway cannot check this. It records who says so and for which
        firmware, and recipes above `max_force_n` stay blocked.
        """
        if not (body.confirm or full_access()):
            raise HTTPException(422, "confirm=true required: this unblocks "
                                     "force-controlled recipes")
        _gate("config", x_fws_control_token)
        proven = ProvenForceProgram(**body.model_dump(
            exclude={"reason", "confirm"}))
        hw = _store().hardware().model_copy(update={"force_program": proven})
        _store().set_hardware(hw)
        audit("sanding.force_program", actor=_actor(request),
              reason=body.reason, firmware=proven.firmware,
              program=proven.program, max_force_n=proven.max_force_n)
        return {"force_program": proven.model_dump()}

    @api.delete("/hardware/force-program")
    def clear_force_program(request: Request, reason: str,
                            x_fws_control_token: str | None = Header(
                                default=None)):
        """Withdraw the record, for instance after a firmware change."""
        if len(reason.strip()) < 5:
            raise HTTPException(422, "a reason of at least 5 characters")
        _gate("config", x_fws_control_token)
        hw = _store().hardware().model_copy(update={"force_program": None})
        _store().set_hardware(hw)
        audit("sanding.force_program.clear", actor=_actor(request),
              reason=reason)
        return {"force_program": None}

    # ------------------------------------------------------------- recipes
    @api.get("/recipes")
    def list_recipes():
        hw = _store().hardware()
        return {"recipes": [
            _view(e, SandingRecipe(**e["recipe"]), hw)
            for e in _store().recipes()]}

    @api.post("/recipes/check")
    def check_recipe(body: CheckBody):
        """Check a draft without saving it. Changes nothing."""
        return _view(None, body.recipe, _store().hardware())

    @api.get("/recipes/{name}")
    def get_recipe(name: str):
        entry, recipe = _recipe(name)
        return _view(entry, recipe, _store().hardware())

    @api.put("/recipes/{name}")
    def put_recipe(name: str, body: RecipeBody, request: Request,
                   x_fws_control_token: str | None = Header(default=None)):
        """Save a recipe. A blocked recipe can be saved; it cannot be marked
        ready, and its findings travel with it."""
        _gate("config", x_fws_control_token)
        try:
            entry = _store().save_recipe(
                name, body.recipe, reason=body.reason,
                actor=_actor(request), overwrite=body.overwrite)
        except SandingError as e:
            _refuse(e, 409 if "already exists" in str(e) else 422)
        audit("sanding.recipe", actor=_actor(request), name=name,
              revision=entry["revision"], hash=entry["hash"],
              reason=body.reason)
        return _view(entry, body.recipe, _store().hardware())

    @api.delete("/recipes/{name}")
    def delete_recipe(name: str, request: Request, reason: str,
                      x_fws_control_token: str | None = Header(default=None)):
        if len(reason.strip()) < 5:
            raise HTTPException(422, "a reason of at least 5 characters")
        _gate("config", x_fws_control_token)
        try:
            _store().delete_recipe(name)
        except SandingError as e:
            _refuse(e, 404)
        audit("sanding.recipe.delete", actor=_actor(request), name=name,
              reason=reason)
        return {"deleted": name}

    @api.post("/recipes/{name}/calibrate")
    def calibrate(name: str, body: CalibrateBody, request: Request,
                  x_fws_control_token: str | None = Header(default=None)):
        """Turn one measured result into this recipe's removal constant.

        Valid for this abrasive, grit and coating only, and it drifts as the
        disc wears. Measure again when any of them changes.
        """
        _gate("config", x_fws_control_token)
        _, recipe = _recipe(name)
        hw = _store().hardware()
        try:
            k = model.calibrate(recipe, hw, body.measured_um)
        except SandingError as e:
            _refuse(e)
        recipe = recipe.model_copy(update={"preston_k": k})
        entry = _store().save_recipe(name, recipe, reason=body.reason,
                                     actor=_actor(request), overwrite=True)
        audit("sanding.recipe.calibrate", actor=_actor(request), name=name,
              measured_um=body.measured_um, preston_k=k, reason=body.reason)
        return _view(entry, recipe, hw)

    # ---------------------------------------------------------------- plan
    def _plan(recipe: SandingRecipe, panel: Panel) -> dict[str, Any]:
        hw = _store().hardware()
        try:
            out = model.plan(recipe, hw, panel)
        except SandingError as e:
            _refuse(e)
        findings = model.check(recipe, hw)
        return {**out, "recipe_hash": model.recipe_hash(recipe),
                "derived": model.derive(recipe, hw),
                "findings": findings, "blocked": model.blocked(findings)}

    @api.post("/plan")
    def plan(body: PlanBody):
        """Coverage of a flat panel as pad-centre strokes, with time and disc
        totals. Geometry for a preview; nothing is sent to the robot."""
        if (body.recipe is None) == (body.recipe_name is None):
            raise HTTPException(422, "give exactly one of recipe or "
                                     "recipe_name")
        recipe = body.recipe or _recipe(body.recipe_name or "")[1]
        return _plan(recipe, body.panel)

    @api.get("/recipes/{name}/plan")
    def plan_saved(name: str,
                   length_mm: float = Query(allow_inf_nan=False),
                   width_mm: float = Query(allow_inf_nan=False),
                   frame: str = ""):
        """The same plan for a saved recipe, as a read."""
        try:
            panel = Panel(length_mm=length_mm, width_mm=width_mm, frame=frame)
        except ValueError as e:
            _refuse(e)
        return _plan(_recipe(name)[1], panel)

    # ------------------------------------------------------------- program
    def _solve(pose: list[float], ref: list[float]) -> list[float]:
        """Joints for a base-frame pose, nearest the reference. A
        calculation on the controller; it moves nothing."""
        try:
            r = get_driver()._call("GetInverseKinRef", 0,
                                   [float(v) for v in pose],
                                   [float(v) for v in ref[:6]])
        except (RobotError, OSError) as e:
            raise SandingError(
                f"the controller did not solve the joints ({e})") from e
        if not isinstance(r, list) or r[0] != 0 or len(r) < 7:
            raise SandingError(
                f"the robot cannot reach {[round(v, 1) for v in pose[:3]]} "
                f"mm with the taught orientation (the controller answered "
                f"{r[0] if isinstance(r, list) and r else r!r})")
        return [float(v) for v in r[1:7]]

    def _corners(names: list[str]):
        if get_poses is None:
            raise HTTPException(503, "this gateway has no pose store")
        out = []
        for n in names:
            try:
                out.append(get_poses().get(n))
            except PoseError as e:
                _refuse(e, 404)
        return out

    @api.post("/surface")
    def taught_surface(corners: list[str]):
        """The rectangle four taught poses describe, with what is wrong with
        it. A read of stored poses; nothing is sent to the robot."""
        if len(corners) != 4:
            raise HTTPException(422, "give exactly four pose names")
        try:
            out = sanding_program.surface(_corners(corners))
        except SandingError as e:
            _refuse(e)
        return {k: v for k, v in out.items() if not k.startswith("_")}

    @api.post("/program")
    def program(body: ProgramBody):
        """Lua source for sanding lanes on a surface taught by its four
        corners. Today this is the DRY RUN only: the lanes in the air, no
        force call, sander untouched. Nothing is uploaded or run: upload it
        with PUT /programs/{name}, then take it through
        /release/programs/{name}/check."""
        if (body.recipe is None) == (body.recipe_name is None):
            raise HTTPException(422, "give exactly one of recipe or "
                                     "recipe_name")
        recipe = body.recipe or _recipe(body.recipe_name or "")[1]
        corners = _corners(body.corners)
        # The lanes are solved by the controller's inverse kinematics, which
        # use the tool SLOT: a reset tool table solved the FR20 128 mm low.
        why = tool_table.refusal(get_driver()._call)
        if why:
            raise HTTPException(409, why)
        hw = _store().hardware()
        try:
            surf = sanding_program.surface(corners)
            panel = Panel(length_mm=surf["length_mm"],
                          width_mm=surf["width_mm"])
            plan = model.plan(recipe, hw, panel)
            out = sanding_program.generate(
                corners, plan, _solve, mode=body.mode, lift_mm=body.lift_mm,
                speed_pct=body.speed_pct,
                allow_linear=(get_settings().features.enable_movel
                              or full_access()),
                name=body.recipe_name or "unsaved recipe")
        except (SandingError, ValueError) as e:
            _refuse(e)
        try:
            software = get_driver().version().software
        except (RobotError, ValueError, TypeError):
            software = None
        out["warnings"] += sequences.firmware_warnings(
            software, set(out["functions"]))
        out["source"] += "\n"
        out["sha256"] = hashlib.sha256(out["source"].encode()).hexdigest()
        out["lint_errors"] = [str(f) for f in fatal(lint_text(out["source"]))]
        out["plan"] = {k: plan[k] for k in (
            "stroke_count", "sanding_path_m", "link_path_m", "area_m2")}
        out["recipe_hash"] = model.recipe_hash(recipe)
        out["next"] = ("PUT /api/v1/programs/{name} to upload, then "
                       "POST /api/v1/release/programs/{name}/check")
        return out

    # ---------------------------------------------------------------- disc
    def _disc_view() -> dict[str, Any]:
        disc = _store().disc()
        lives = [e["recipe"]["disc_life_m"] for e in _store().recipes()
                 if e["recipe"].get("disc_life_m")
                 and e["recipe"].get("grit") == disc["grit"]]
        life = min(lives) if lives else None
        remaining = None if life is None else round(life - disc["used_m"], 3)
        return {**disc, "life_m": life, "remaining_m": remaining,
                "change_due": remaining is not None and remaining <= 0,
                "life_source": ("shortest disc_life_m among recipes of this "
                                "grit" if life is not None else None)}

    @api.get("/disc")
    def get_disc():
        return _disc_view()

    @api.post("/disc/change")
    def change_disc(body: DiscChangeBody, request: Request,
                    x_fws_control_token: str | None = Header(default=None)):
        """Record that a new disc was fitted. Resets the wear counter."""
        _gate("config", x_fws_control_token)
        old = _store().disc()
        _store().change_disc(body.grit, body.note)
        audit("sanding.disc.change", actor=_actor(request), grit=body.grit,
              previous_grit=old["grit"], previous_used_m=old["used_m"],
              note=body.note)
        return _disc_view()

    @api.post("/disc/usage")
    def disc_usage(body: DiscUsageBody, request: Request,
                   x_fws_control_token: str | None = Header(default=None)):
        """Add one run's path and time to the fitted disc."""
        _gate("config", x_fws_control_token)
        try:
            _store().add_disc_usage(body.metres, body.seconds)
        except SandingError as e:
            _refuse(e, 409)
        audit("sanding.disc.usage", actor=_actor(request),
              metres=body.metres, seconds=body.seconds,
              recipe=body.recipe_name)
        return _disc_view()

    # --------------------------------------------------------------- force
    # Own samples at a fixed rate rather than the flight recorder's ring:
    # that ring is sized in frames, so anything feeding it faster than 10 Hz
    # shortens the time it spans, and this verdict needs seconds, not frames.
    watch: collections.deque[tuple[float, list[float]]] = collections.deque(
        maxlen=int(2 * SIGNAL_WINDOW_S / SIGNAL_PERIOD_S))
    watching = threading.Event()

    def _watch_force() -> None:
        while True:
            with contextlib.suppress(Exception):
                snap = get_telemetry().snapshot()
                ft = snap.get("ft")
                if ft is not None and snap.get("fresh", True):
                    watch.append((time.time(), list(ft)))
            time.sleep(SIGNAL_PERIOD_S)

    def _signal() -> dict[str, Any]:
        """Judge the force signal from the last few seconds of samples."""
        if not watching.is_set():
            watching.set()
            threading.Thread(target=_watch_force, daemon=True,
                             name="sanding-force-watch").start()
        cut = time.time() - SIGNAL_WINDOW_S
        recent = [(ts, ft) for ts, ft in list(watch) if ts >= cut]
        if not recent:
            return {"state": "unknown",
                    "detail": "no fresh force samples yet"}
        span = recent[-1][0] - recent[0][0]
        return model.signal_state([ft for _, ft in recent], span)

    @api.get("/force")
    def live_force():
        """The force along the pad's normal axis, with its age.

        Not gravity-compensated (see GET /api/v1/sensors/force): the tool's
        weight is in this number and turns with the wrist. `usable` is false
        whenever the value is stale, untrusted on this firmware, or flat.
        """
        snap = get_telemetry().snapshot()
        hw = _store().hardware()
        ft = snap.get("ft")
        age = snap.get("age_s")
        if age is None and snap.get("ts"):
            age = time.time() - snap["ts"]
        fresh = bool(snap.get("fresh", age is not None and age <= 0.5))
        not_finite = list(snap.get("not_finite") or [])
        if ft is not None:
            signal = _signal()
        elif "ft" in not_finite:
            # Withheld by the reader (fws/finite.py). Still "absent", which
            # the checks below read as blocked; the words say what it is.
            signal = {
                "state": "absent",
                "detail": "the force reading in the last status frame is "
                          "not a finite number (NaN or infinity)"}
        else:
            signal = {
                "state": "absent",
                "detail": "the status stream carries no trusted force field "
                          "on this firmware"}
        axis = "xyz".index(hw.force_axis)
        usable = ft is not None and fresh and signal["state"] == "alive"
        return {
            "normal_force_n": None if ft is None or not fresh else ft[axis],
            "axis": hw.force_axis,
            "ft": ft if fresh else None,
            "not_finite": not_finite,
            "age_s": None if age is None else round(age, 3),
            "fresh": fresh,
            "signal": signal,
            "usable": usable,
            "gravity_compensated": False,
        }

    @api.post("/force/evaluate")
    def evaluate(body: TraceBody):
        """Score a recorded normal-force trace against its set-point. Pure
        arithmetic on the numbers sent; touches nothing."""
        try:
            return model.evaluate_trace(body.forces_n, body.dt_s,
                                        body.setpoint_n, body.tolerance_n,
                                        body.abort_n)
        except SandingError as e:
            _refuse(e)

    # -------------------------------------------------------------- sander
    def _in_safe_outputs(hw: SandingHardware) -> bool:
        out = hw.sander_output
        return out is not None and any(
            s.kind == out.kind and s.index == out.index
            for s in get_settings().safety.safe_outputs)

    def _a_stop_writes(hw: SandingHardware) -> tuple:
        """What stop_sets() and a_stop_would_start() are asked with: the
        sander's output and the two lists that a stop drives."""
        return (hw.sander_output, get_settings().safety.safe_outputs,
                get_signals() if get_signals is not None else None)

    def _link(hw: SandingHardware) -> OnRobotSander | None:
        """The network sander for this hardware profile, opened on first use
        and replaced when the profile names a different box."""
        cfg = hw.sander_link
        with link_lock:
            cur = link_box.get("link")
            key = None if cfg is None else (cfg.host, cfg.port, cfg.device_id)
            if cur is not None and link_box.get("key") != key:
                cur.close()
                cur = None
                link_box.clear()
            if cfg is None:
                return None
            if cur is None:
                cur = make_link(cfg.host, cfg.port, cfg.device_id,
                                on_event=publish)
                link_box.update(link=cur, key=key)
            return cur

    def _close_link() -> None:
        """Close the link there is and forget it, so that the next use
        makes one. A feed that ends because its link was closed is no
        loss, and a link that stayed would go on reading for a gateway
        that has shut down: what its box then does would be written to
        the log, and onto the event bus, of whatever runs next in this
        process."""
        with link_lock:
            cur = link_box.get("link")
            link_box.clear()
        if cur is not None:
            cur.close()

    def _stop_sander_on_stop() -> str | None:
        """Runs on its own thread at the start of every gateway stop.

        What became of it is noted with the driver, for the record of
        what was last commanded (_after_a_stop): that the box took it,
        or that it failed. Under the run of the routine that is read here
        before the box is told: its answer can come when that routine has
        given up on it and ended, and a sander that was started since is
        not stopped by it."""
        _recall()
        hw = _store().hardware()
        link = _link(hw)
        if link is None:
            return None
        run = None
        # The box is told to stop whatever becomes of the note.
        with contextlib.suppress(Exception):
            d = get_driver()
            run = (d, _switched_by_a_stop(hw), d.safe_stops_begun())

        def note(took: bool) -> None:
            if run is not None:
                with contextlib.suppress(Exception):
                    run[0].note_safe_stop(run[1], took, run[2])

        try:
            link.stop(timeout_s=0.8)
            note(True)
            return "ok"
        except SanderLinkError as e:
            # The record as the stops before this one left it. Where
            # nobody has asked about the sander since, it still says what
            # it said before them: "on" after a stop that switched the
            # sander off, which made this one a failed stop.
            with contextlib.suppress(Exception):
                _after_a_stop(hw)
            st = link.status()
            was_on = _may_run() or (
                st["fresh"] and not st.get("stopped", True))
            if was_on:
                note(False)
                return f"error: {e}"
            # A box that is switched off cannot be running a sander. Saying
            # "error" on every stop of a cell that is not sanding would teach
            # people to ignore the word. That holds where the gateway never
            # started the sander, or switched it off since. Where its "off"
            # was not carried out it does not (_may_run).
            #
            # Nothing is noted for the record either: by its own account
            # this stop has not failed. A note would make the record say
            # "off (failed)", and every stop after it an error.
            return ("not reached; the gateway had not started the sander "
                    f"({e})")

    stopping.FIRST_ON_STOP[:] = [
        (n, h) for n, h in stopping.FIRST_ON_STOP if n != "SanderStop"
    ] + [("SanderStop", _stop_sander_on_stop)]

    def _extraction(hw: SandingHardware) -> dict[str, Any]:
        if hw.extraction_input is None:
            return {"state": "unmapped", "running": None}
        try:
            r = get_driver()._call("GetDI", hw.extraction_input, 0)
        except RobotError as e:
            return {"state": "unknown", "running": None, "detail": str(e)}
        if not isinstance(r, list) or len(r) < 2 or r[0] != 0:
            return {"state": "unknown", "running": None,
                    "detail": f"GetDI answered {r}"}
        return {"state": "read", "running": bool(r[1]),
                "input": hw.extraction_input}

    def _link_range(hw: SandingHardware) -> tuple[int, int]:
        lo, hi = onrobot.MIN_RPM, onrobot.MAX_RPM
        if hw.speed_max_rpm > 0:
            lo, hi = max(lo, int(hw.speed_min_rpm)), min(hi, int(hw.speed_max_rpm))
        return lo, hi

    @api.get("/sander")
    def sander_state():
        """The sander: how it is wired, what the gateway last told it,
        and for a sander on the network what its own feed reports.

        `last_command` is what the gateway last commanded: "on", "off" or
        "off (failed)", with `at` and `by`. A sander on an output of the
        controller cannot be read back, so for it `state` is that record,
        and `state.source` says so. An "off (failed)" is an "off" that was
        not carried out, and no "off": `state.value` is then "unknown",
        until an "off" goes through. That holds after an earlier "off"
        that did go through as well: the gateway cannot see whether
        something else has started the sander since. For a sander on the
        network `state` comes from the feed (`live`), and a feed that does
        not answer is "unknown", never "off".

        `state.value` "off" is the box's word that the sander is switched
        off, and no pad that stands: after a stop the feed says "stopped"
        while its speed still falls. `state.at_rest` says whether the pad
        stands. It is true only while the feed is fresh, says stopped and
        reads 0 rpm, false while the feed says that the sander runs or
        reads a speed, and null where that cannot be told: a feed that
        does not answer, a message without a speed, and every sander on
        an output. It is what the sander's own feed reads, as old as
        `live.age_s` says, and no safety function: it keeps nobody from
        the pad.

        A stop switches the sander off without passing through the
        sander's routes: POST /api/v1/motion/stop, POST
        /api/v1/safety/stop, a lease for motion or for programs that
        lapses, a zone, the end of the gateway. The record follows it
        here, by what that stop did for the sander. `at` is when that
        stop began. While a stop has not got that far, the record stays
        as it was.

        A sander on the network: where its box answered the stop,
        `last_command` reads "off" by "a gateway stop". Where the box
        could not be reached, it reads "off (failed)" by "a gateway
        stop": the sander may be running.

        A sander on an output: the record goes by where the stop left
        that output, from the writes it made to it once the program was
        stopped. A stop can write to one output more than once, and the
        last write stands (see `safe_value` below). Left at 0: "off" by
        "a gateway stop". A digital output left at 1: "on" by "a gateway
        stop", with `speed_rpm` null, because that stop has started the
        sander or left it running. Everything else reads "off (failed)"
        by "a gateway stop", and the sander may be running: an analog
        output left at another value, and an output of which it cannot
        be said where it stands, because the controller did not take a
        write. Such a write may have been carried out all the same, so
        after it the output is known only where it stood at that value
        already, or where a later write was taken.

        Only a stop from after the last command counts. For a sander on
        the network: one that began after an "on" was let through, or
        after an "off" was noted. Of several, the latest. For a sander
        on an output: every stop that was not done with its writes when
        the "on" was let through or the "off" was sent, whenever it
        began. A stop writes to the outputs before it stops the program
        and again after, so an "off" can arrive in the middle of one.

        Stops can run at the same moment. In which order their writes
        to one output went out is not noted, so the output is known only
        where they all left it at the same value. Nor is it noted in
        which order an "off" and the last write of a stop that was under
        way went out: after such a stop the record says where the stop
        left the output, also where the "off" was the last to switch it.

        A stop that failed is on record whatever was there before, also
        after an "off" that went through and where nothing was: the
        gateway cannot see whether a program on the controller, or
        somebody at the box, has started the sander since. So is a stop
        that left the sander's output at 1. A stop that switched the
        sander off is on record too, also where nothing was. Only an
        "off" that went through stays as it is then, with who sent it
        and when.

        A stop that cannot reach the box has not failed for the sander
        where the gateway had not started it, or had switched it off,
        and its feed does not show it running. That stop answers "not
        reached" for it, and the record stays as it is.

        `safe_value` is what a stop sets the sander's output to: 0, or
        the first value a stop writes to it that is not 0. A stop writes
        the outputs in [safety] safe_outputs as they are listed, also one
        that is listed twice, and then the named signals that have a safe
        value (GET /api/v1/io/signals). `null` where no stop writes that
        output, and where no output runs the sander. `in_safe_outputs`
        says only that the settings file lists the output. While
        `safe_value` is not 0 a stop would not switch the sander off, and
        with 1 it would start it: POST /api/v1/sanding/sander/on is
        refused, and GET /api/v1/system/health says so.

        It follows only a stop that does something to this sander: a
        sander on the network, which every such stop tells to stop, or
        one on an output that such a stop writes to. A stop that writes
        nothing to the sander's output leaves the record as it is
        (`safe_value` is null where no stop does). So do the end of a
        recording, POST /api/v1/execution/stop and a single stop command
        sent through POST /api/v1/invoke/{name}: they stop no sander.

        That the controller took a write is its answer to the command and
        no reading of the output, which is commanded and never confirmed.
        For a sander on the network `live` is what tells.
        """
        _recall()
        hw = _store().hardware()
        link = _link(hw)
        _after_a_stop(hw)
        out: dict[str, Any] = {
            "output": hw.sander_output.model_dump() if hw.sander_output
            else None,
            "in_safe_outputs": _in_safe_outputs(hw),
            "safe_value": getattr(stop_sets(*_a_stop_writes(hw)), "value",
                                  None),
            "speed_control": "network" if link else hw.speed_control,
            "speeds_rpm": (hw.speed_presets_rpm
                           if hw.speed_control == "presets" and not link
                           else None),
            "speed_range_rpm": (list(_link_range(hw)) if link
                                else [hw.speed_min_rpm, hw.speed_max_rpm]),
            "last_command": dict(sander),
            "extraction": _extraction(hw),
        }
        if link is None:
            out.update(link=None, live=None, confirmed=False,
                       confirmed_detail="the gateway records what it "
                                        "commanded; it cannot read the "
                                        "output back",
                       state=_summary(None))
            return out
        live = link.status()
        out.update(
            link=hw.sander_link.model_dump(), live=live,
            confirmed=bool(live["fresh"]),
            confirmed_detail=(
                "read from the sander's own status feed" if live["fresh"]
                else "the sander's status feed is not answering, so its "
                     "state is not known"),
            state=_summary(live))
        return out

    def _summary(live: dict[str, Any] | None) -> dict[str, Any]:
        """One answer to "is the sander switched on?": on, off or unknown,
        and where that comes from. A lost link is unknown, never off.

        "off" is no pad that stands: a box says "stopped" while the speed
        still falls. `at_rest` says that, and only a fresh feed that says
        stopped and reads 0 rpm makes it true. It is None wherever that
        cannot be told, which is every sander on an output."""
        if live is not None:
            if live.get("fresh"):
                return {"value": "off" if live.get("stopped", True) else "on",
                        "at_rest": live.get("at_rest"),
                        "source": "read from the sander's status feed"}
            return {"value": "unknown", "at_rest": None,
                    "source": ("the sander's status feed is not answering "
                               f"({live.get('feed') or 'link lost'}); a lost "
                               "link is never read as off. Check the sander "
                               "by eye before any run"),
                    "last_command": sander.get("commanded")}
        cmd = sander.get("commanded")
        if cmd is None:
            return {"value": "unknown", "at_rest": None,
                    "source": "no sander command is on record"}
        restart = ("; recorded before the gateway's last restart"
                   if sander.get("restored_after_restart") else "")
        if cmd in ("on", "off"):
            return {"value": cmd, "at_rest": None,
                    "source": "commanded by the gateway, not read back"
                              + restart}
        # Only the word "off" is an "off". The gateway knows that an "off
        # (failed)" was not carried out, and a word it does not know (a
        # record that another version wrote) says nothing that it could
        # take for one.
        why = ('the last "off" was not carried out' if cmd == "off (failed)"
               else f"the last command on record is {str(cmd)!r}, which "
                    "this gateway does not know")
        return {"value": "unknown", "at_rest": None,
                "source": (f"{why}, so the sander may be running, and its "
                           "output cannot be read back. Check the sander by "
                           "eye and switch it off again" + restart),
                "last_command": cmd}

    def _start_checks(hw, body, token) -> dict[str, Any]:
        if not (body.confirm or full_access()):
            raise HTTPException(422, "confirm=true required: this starts a "
                                     "rotating tool")
        _gate("motion", token)
        # Before the controller is asked anything on its behalf: an "on"
        # that arrives while the sander is being switched off is told so
        # at once.
        _not_after_an_off()
        ext = _extraction(hw)
        if ext["state"] != "unmapped" and ext["running"] is not True:
            raise HTTPException(409, (
                "dust extraction is not proven running (input "
                f"{hw.extraction_input}: {ext['state']})"))
        return ext

    def _undo_a_start(switch_off: Callable[[], None], rpm, ext, request,
                      late: Overtaken | _AnOffCameFirst, **where: Any):
        """The start went out, and before it had been answered a stop
        began or ran (`late` is the driver's Overtaken), or the sander was
        switched off (`late` is _AnOffCameFirst).

        A sander on the network: that stop, or that "off", told the box to
        stop the sander, and in which order the box took the two cannot be
        told from here. A sander on an output of the controller: the "off"
        follows the start on the same link, but whether it was taken is
        the other request's to say, and what the gateway remembers as last
        commanded would depend on which of the two wrote it down last.

        So the sander is switched off once more (`switch_off`), and the
        request is answered as one that was overtaken. `where` says where
        the start went, for the record. Always raises."""
        by_off = isinstance(late, _AnOffCameFirst)
        at_the_box = "link" in where
        with _noted_as_an_off(
                "a sander off" if by_off else "a gateway stop") as failed:
            try:
                switch_off()
                again = "ok"
            except (SanderLinkError, RobotError, OSError) as e:
                again = f"error: {e}"
                failed.append(again)
        # A start did go out, so it is in the record.
        audit("sanding.sander.on", actor=_actor(request), speed_rpm=rpm,
              **where, confirmed=False, extraction=ext["state"],
              **{"overtaken_by_off" if by_off else "overtaken_by_stop": True},
              stopped_again=again)
        said = f"{SANDER_START}: sent, and " + (
            f"the sander was switched off (POST {PREFIX}/sander/off)"
            if by_off else "a stop began")
        said += (" before the sander's box had answered. " if at_the_box
                 else " before the controller had answered. ")
        if again == "ok":
            said += ("An \"on\" that was asked for before an \"off\" is "
                     "not carried out after it" if by_off else
                     "What was asked for before a stop is not carried out "
                     "after it")
            said += (", so the box was told to stop again." if at_the_box
                     else ", so the output was switched off again.")
            said += " Ask again if it is still wanted."
        else:
            said += ("The box was told to stop again and did not take it"
                     if at_the_box else
                     "The controller was told to switch the output off "
                     "again and did not take it")
            said += (f" ({again}): the sander may be running. Switch it "
                     f"off (POST {PREFIX}/sander/off) and look at it.")
        detail: dict[str, Any] = {"message": said, "stopped_again": again}
        if by_off:
            # A stop's code and call are added where every refusal for a
            # stop gets them (app._say_why). This one is the sander's own.
            detail.update(code=OVERTAKEN_BY_OFF, call=SANDER_START)
        raise HTTPException(409, detail) from late

    def _on_by_link(link: OnRobotSander, hw, body, request, token):
        if body.speed_rpm is None:
            raise HTTPException(422, "speed_rpm is required: the sander "
                                     "takes its speed over the network")
        lo, hi = _link_range(hw)
        if body.speed_rpm != int(body.speed_rpm) or not lo <= body.speed_rpm <= hi:
            raise HTTPException(422, f"speed_rpm must be a whole number "
                                     f"from {lo} to {hi}")
        rpm = int(body.speed_rpm)
        ext = _start_checks(hw, body, token)
        # Only start a sander we can see: the same feed is how a fault, and
        # the stop, are confirmed afterwards.
        before = link.status()
        if not before["fresh"]:
            raise HTTPException(503, (
                "sander not started: its status feed is not answering "
                f"({before['feed']})"))
        if before["error_flags"]:
            raise HTTPException(409, (
                "sander not started: it reports "
                + ", ".join(before["errors"] or [hex(before["error_flags"])])))
        # The box is not behind the link to the controller, where a command
        # is held against a stop (RobotDriver._call). So the start is held
        # against one here: now, and once more when the box has answered,
        # because between the two nothing keeps a stop out. A change of
        # speed is the same call to the box, and goes the same way. The
        # sander's own "off" is looked for at the same two moments, after
        # the stop: where both came, the answer names the stop.
        d = get_driver()
        d.not_overtaken(SANDER_START)
        _not_after_an_off()
        try:
            link.start(rpm)
        except SanderLinkError as e:
            # The request may have arrived even though the answer did not.
            with contextlib.suppress(SanderLinkError):
                link.stop()
            raise HTTPException(503, f"sander not started: {e}") from e
        # Noted before the second look, not after it, with the stops that
        # have begun by now: one that begins once the look is over is then
        # one more than that, and the note gives way to it (_after_a_stop).
        # An "off" that begins then writes its own note after this one.
        # A stop from between the first look and this line is among what
        # the second look finds, and that is noted by what undoes the
        # start.
        _remember_on(d, d.safe_stops_begun()[0],
                     d.safe_stop_outputs_noted(), rpm, request)
        try:
            d.not_overtaken(SANDER_START)
            _not_after_an_off()
        except (Overtaken, _AnOffCameFirst) as late:
            _undo_a_start(link.stop, rpm, ext, request, late,
                          link=link.host)
        live = link.wait_for(
            lambda st: st["target_rpm"] == rpm and not st["stopped"], 2.0)
        confirmed = bool(live["fresh"] and live.get("target_rpm") == rpm
                         and not live.get("stopped", True))
        audit("sanding.sander.on", actor=_actor(request), speed_rpm=rpm,
              link=link.host, confirmed=confirmed, extraction=ext["state"])
        return {"commanded": "on", "speed_rpm": rpm, "confirmed": confirmed,
                "live": live, "extraction": ext}

    @api.post("/sander/on")
    def sander_on(body: SanderStartBody, request: Request,
                     x_fws_control_token: str | None = Header(default=None)):
        """Start the sander at a speed. Starts a rotating tool; moves nothing.

        Refused unless a stop would switch it off again. With a network link
        every gateway stop tells the box to stop the sander, and the start is
        only sent while the sander's status feed answers. With a controller
        output, that output must be in [safety] safe_outputs, and every stop
        must set it to 0 and to nothing else: 409 where a stop would set it
        to 1 or to another value, because [safety] safe_outputs gives it
        such a safe value, lists it twice, or a named signal with a safe
        value sits on it (`safe_value` in GET /api/v1/sanding/sander).
        Either way the motion lease must be held so the watchdog covers
        this client, and where an extraction input is mapped it must read
        on.

        A start that a stop has overtaken is not carried out: 409 with
        `detail.code` "overtaken_by_stop", as for a command to the
        controller (POST /api/v1/motion/stop). With a network link the
        gateway looks for a stop before the start goes to the box and
        again when the box has answered. If a stop began in between, the
        box is told to stop once more, and `detail.stopped_again` says
        whether it took that: "ok", or the error, and then the sander may
        be running.

        For the sander its "off" has the last word (POST
        /api/v1/sanding/sander/off). An "on" that arrives while the sander
        is being switched off, or that was asked for before an "off" and
        is still under way when it comes, is not carried out: 409 with
        `detail.code` "overtaken_by_off", `detail.call` "SanderStart" and
        `detail.message`. Where the "on" had already gone out, to the box
        or to the controller, the gateway switches the sander off once
        more and `detail.stopped_again` says whether that was taken. An
        "on" that arrives after the "off" has been sent is carried out:
        of two presses the later one wins.
        """
        try:
            return _on(body, request, x_fws_control_token)
        except _AnOffCameFirst as late:
            # Not sent. (One that was sent and then switched off again is
            # answered by _undo_a_start.)
            raise HTTPException(409, {
                "code": OVERTAKEN_BY_OFF, "call": SANDER_START,
                "message": str(late)}) from late

    def _on(body: SanderStartBody, request: Request, token: str | None):
        hw = _store().hardware()
        link = _link(hw)
        if link is not None:
            return _on_by_link(link, hw, body, request, token)
        if hw.sander_output is None:
            raise HTTPException(409, "no sander output or network link is "
                                     "configured "
                                     "(PUT /api/v1/sanding/hardware)")
        if hw.sander_output.kind != "digital":
            raise HTTPException(409, "the sander's run output must be "
                                     "digital")
        # What a stop would do comes before what it would not: an output
        # that a stop sets to 1 is worse than one it leaves alone.
        starts = a_stop_would_start(*_a_stop_writes(hw))
        if starts and not full_access():
            raise HTTPException(409, (
                f"{starts}. The sander is not started until every stop "
                f"sets that output to 0 and to nothing else."))
        if not (_in_safe_outputs(hw) or full_access()):
            raise HTTPException(409, (
                f"digital output {hw.sander_output.index} is not in "
                f"[safety] safe_outputs, so neither a stop nor the lease "
                f"watchdog would switch the sander off. Add it to the "
                f"configuration first."))
        if hw.speed_control != "fixed" and body.speed_rpm is None:
            raise HTTPException(422, "speed_rpm is required on this hardware")
        try:
            cmd = (hw.speed_command(body.speed_rpm)
                   if body.speed_rpm is not None
                   else {"digital": {}, "analog": {}})
        except SandingError as e:
            _refuse(e)
        ext = _start_checks(hw, body, token)
        d = get_driver()
        run = hw.sander_output.index
        # The "off" for this sander goes over the same link. So the look
        # for one is taken with the link in hand (`first`): what is sent
        # after it goes out before an "off" that comes later.
        #
        # A stop makes the output safe over that link as well. The driver
        # has looked for one before `first` is called; how many had begun
        # is read here and the driver asked once more, so that a stop
        # which begins between the two is not counted as one from before
        # this "on". It refuses what was let through a moment ago, and
        # nothing has been sent. How many notes the stops had made of the
        # outputs is read with it: no stop is under way when the "on" is
        # let through, so each of them has made its notes.
        begun = {"before": 0, "noted": 0}

        def look(call: str) -> Callable[[], None]:
            def with_the_link_in_hand() -> None:
                _not_after_an_off()
                begun["before"] = d.safe_stops_begun()[0]
                begun["noted"] = d.safe_stop_outputs_noted()
                d.not_overtaken(call)
            return with_the_link_in_hand

        try:
            # Speed first, so the sander never starts at a stale selection.
            for idx, val in cmd["digital"].items():
                d._ok(d._call("SetDO", int(idx), int(val), 0, 0,
                              first=look("SetDO")), "SetDO")
            for idx, pct in cmd["analog"].items():
                d._ok(d._call("SetAO", int(idx), float(pct) * 40.95, 0,
                              first=look("SetAO")), "SetAO")
            d._ok(d._call("SetDO", run, 1, 0, 0, first=look("SetDO")),
                  "SetDO")
        except RobotError as e:
            # Half-applied is the worst state: make it off before reporting.
            with contextlib.suppress(RobotError, OSError):
                d.set_safe_digital(run, 0)
            raise HTTPException(503, f"sander not started: {e}") from e
        _remember_on(d, begun["before"], begun["noted"], body.speed_rpm,
                     request)
        # An "off" that came while the controller was answering follows
        # the "on" on the link. This request does not leave it at that:
        # see _undo_a_start.
        try:
            _not_after_an_off()
        except _AnOffCameFirst as late:
            _undo_a_start(lambda: d.set_safe_digital(run, 0),
                          body.speed_rpm, ext, request, late, output=run)
        audit("sanding.sander.on", actor=_actor(request),
              speed_rpm=body.speed_rpm, output=hw.sander_output.index,
              extraction=ext["state"])
        return {"commanded": "on", "speed_rpm": body.speed_rpm,
                "confirmed": False, "extraction": ext}

    @api.post("/sander/off")
    async def sander_off(request: Request):
        """Switch the sander off. Never gated by a lease or a confirmation,
        and sent on the stop path so it is not queued behind other calls.

        This switches the sander and is deliberately not named a stop: it
        does not touch motion. POST /api/v1/motion/stop needs no key and
        switches the sander off as the first step of a full stop.

        It does not wait for a worker thread either: it runs on threads
        kept for switching a tool off, which are not the ones a stop runs
        on.

        It is no stop routine, so it keeps nothing from the controller and
        cancels nothing else. For the sander it has the last word: an "on"
        (POST /api/v1/sanding/sander/on) that was asked for before it is
        not carried out after it, and one that arrives while this is under
        way is refused. Both are answered 409 with `detail.code`
        "overtaken_by_off".

        Where the sander has a network link and an output, both are
        switched before this waits for the sander's feed to confirm.

        `confirmed` is true when a message of the sander's feed that came
        after those commands were done says "stopped". That is the box's
        word that it took the stop. The answer comes then, or after three
        seconds with `confirmed: false`. It does not wait for the pad: on
        a cell with an OnRobot Sander two such answers came 0.07 s after
        the request while the speed still read 1939 and 3689 rpm, and
        0 rpm was read half a second after the stop.

        `at_rest` says whether the pad stood when this answered: true
        only where the feed was fresh, said stopped and read 0 rpm, false
        where it read a speed, and null where that cannot be told. Where
        the pad has to stand, ask GET /api/v1/sanding/sander until
        `state.at_rest` is true. It is what the sander's own feed reads
        and no safety function: it keeps nobody from the pad.

        `live` is the last the feed said, either way. In it `target_rpm`
        is the speed last set, which a stop leaves as it is. A sander on
        an output only cannot be read back: `confirmed` is false for it,
        and `at_rest` is null.
        """
        def now() -> dict:
            hw = _store().hardware()
            link = _link(hw)
            has_output = (hw.sander_output is not None
                          and hw.sander_output.kind == "digital")
            if link is None and not has_output:
                raise HTTPException(409, "no sander output or network link is "
                                         "configured")
            results: list[str] = []
            # Its commands, and what is remembered of them, as one piece:
            # an "on" that was asked for before this piece has ended is not
            # carried out (_not_after_an_off). The wait for the sander's
            # feed comes after it and keeps nobody out.
            #
            # A failed "off" is noted also where the record says "off"
            # already. Who else has started the sander since, the gateway
            # cannot see: a program on the controller sets the output,
            # and a box takes a start from anybody. So it cannot tell a
            # sander that stands from the one that this "off" was sent
            # for.
            with _an_off(), _noted_as_an_off(_actor(request)) as bad:
                if link is not None:
                    try:
                        link.stop()
                        results.append("ok")
                    except SanderLinkError as e:
                        results.append(f"error: {e}")
                if has_output:
                    try:
                        get_driver().set_safe_digital(
                            hw.sander_output.index, 0)
                        results.append("ok")
                    except (RobotError, OSError) as e:
                        results.append(f"error: {e}")
                bad += [r for r in results if r != "ok"]
                result = "; ".join(bad) if bad else "ok"
            # The commands are done. Only what the sander's feed says
            # from here on says anything about them.
            told = time.monotonic()
            confirmed = False
            live = None
            if link is not None:
                live, confirmed = link.wait_stopped(
                    told, SANDER_OFF_CONFIRM_S)
            # Whether the pad stood when this answered, and what its speed
            # read: "confirmed" is the box's word that it took the stop.
            rest = live.get("at_rest") if live is not None else None
            audit("sanding.sander.off", actor=_actor(request), result=result,
                  output=hw.sander_output.index if has_output else None,
                  link=link.host if link else None, confirmed=confirmed,
                  at_rest=rest,
                  current_rpm=live.get("current_rpm") if live else None)
            out = {"commanded": "off", "result": result,
                   "confirmed": confirmed, "at_rest": rest}
            if live is not None:
                out["live"] = live
            return out

        # Not on the worker threads every route shares: with those all
        # waiting for the controller this waited with them (9.5 s on the
        # simulator). And not on the threads kept for stops: one of these
        # can wait three seconds for the sander's own box, and a dozen can
        # arrive at once.
        return await stopping.on_a_tool_off_thread(now)

    # ----------------------------------------------------------- readiness
    @api.get("/readiness")
    def readiness():
        """What still stands between this cell and a sanding run.

        `ready` covers what software can see. It is not permission to run:
        guarding, extraction interlocks and the first strokes at low force
        are decided at the cell.
        """
        hw = _store().hardware()
        items: list[dict[str, Any]] = []

        def add(item_id: str, state: str, title: str, detail: str) -> None:
            items.append({"id": item_id, "state": state, "title": title,
                          "detail": detail})

        chosen = hw.compliance != "undecided"
        add("hardware", "ok" if chosen else "blocked",
            "Force hardware configured",
            f"{hw.compliance}: {hw.device or 'unnamed device'}" if chosen
            else "no compliance device is configured")

        if hw.compliance == "robot_ft":
            live = live_force()
            state = {"alive": "ok", "flat": "blocked", "off": "blocked",
                     "absent": "blocked",
                     "unknown": "unknown"}[live["signal"]["state"]]
            if state == "ok" and not live["fresh"]:
                state = "unknown"
            add("force_signal", state, "Force sensor answers",
                live["signal"]["detail"] if live["fresh"] or state != "unknown"
                else "the status stream is stale")
            add("force_program",
                "ok" if hw.force_program else "blocked",
                "Constant-force program proven by hand",
                (f"up to {hw.force_program.max_force_n:g} N on firmware "
                 f"{hw.force_program.firmware} by {hw.force_program.by}")
                if hw.force_program else
                "not recorded. The gateway does not generate this call; "
                "prove it at low force, then record it")
        elif chosen:
            add("force_signal", "not_needed", "Force sensor answers",
                "the device holds the force itself; the arm runs a position "
                "path. Its force feedback is not read by the gateway")
            add("force_program", "not_needed",
                "Constant-force program proven by hand",
                "not used with this device")

        tt = tool_table.check(get_driver()._call)
        add("tool_table",
            {True: "ok", False: "blocked", None: "unknown"}[tt["agrees"]],
            "Tool slot matches the active tool", tt["detail"])

        if hw.sander_link is not None:
            live = _link(hw).status()
            add("sander_output", "ok" if live["fresh"] else "blocked",
                "Sander switched off by a stop",
                (f"every gateway stop tells the box at {hw.sander_link.host} "
                 f"to stop the sander. That is an operational stop over a "
                 f"network; cutting the tool's power belongs to the cell's "
                 f"safety circuit") if live["fresh"] else
                (f"the sander's box at {hw.sander_link.host} is not "
                 f"answering ({live['feed']})"))
        elif hw.sander_output is None:
            add("sander_output", "blocked", "Sander switched off by a stop",
                "neither an output nor a network link runs the sander")
        elif (starts := a_stop_would_start(*_a_stop_writes(hw))):
            add("sander_output", "blocked", "Sander switched off by a stop",
                starts)
        elif not _in_safe_outputs(hw):
            add("sander_output", "blocked", "Sander switched off by a stop",
                f"{hw.sander_output.kind} output {hw.sander_output.index} "
                f"is not in [safety] safe_outputs")
        else:
            add("sander_output", "ok", "Sander switched off by a stop",
                f"{hw.sander_output.kind} output {hw.sander_output.index} "
                f"is set to 0 first on every gateway stop, and again once "
                f"the program is stopped")

        ext = _extraction(hw)
        add("extraction",
            {"unmapped": "blocked", "unknown": "unknown"}.get(
                ext["state"], "ok" if ext["running"] else "blocked"),
            "Dust extraction proven running",
            {"unmapped": "no input is mapped. The interlock itself belongs "
                         "in hardware",
             "unknown": ext.get("detail", "input could not be read")}.get(
                ext["state"],
                f"input {hw.extraction_input} reads "
                f"{'on' if ext['running'] else 'off'}"))

        entries = _store().recipes()
        clear = [e["name"] for e in entries if not model.blocked(
            model.check(SandingRecipe(**e["recipe"]), hw))]
        add("recipe", "ok" if clear else "blocked",
            "A recipe passes its checks",
            f"{len(clear)} of {len(entries)}: {', '.join(clear)}" if clear
            else f"none of {len(entries)} saved recipe(s)")

        disc = _disc_view()
        if disc["grit"] is None:
            add("disc", "blocked", "Disc wear is counted",
                "no disc is recorded as fitted")
        elif disc["change_due"]:
            add("disc", "blocked", "Disc wear is counted",
                f"P{disc['grit']} disc is past its life "
                f"({disc['used_m']:g} of {disc['life_m']:g} m)")
        else:
            add("disc", "ok", "Disc wear is counted",
                f"P{disc['grit']} disc, {disc['used_m']:g} m used")

        ready = all(i["state"] in ("ok", "not_needed") for i in items)
        return {"ready": ready, "items": items,
                "means": "Ready means every prerequisite that software can "
                         "see is met. It is not permission to run."}

    @api.get("")
    def overview():
        """Everything the sanding page shows, in one read."""
        return {"hardware": _store().hardware().model_dump(),
                "recipes": list_recipes()["recipes"],
                "disc": _disc_view(),
                "sander": sander_state(),
                "readiness": readiness(),
                "store": _store().health()}

    # ------------------------------------------------------------------ ui
    @router.get(UI_PATH, include_in_schema=False)
    def page():
        """The sanding page. It holds no data and no key; every number on it
        comes from the API with the key the user types in."""
        return HTMLResponse(
            _UI_FILE.read_text(encoding="utf-8"),
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": (
                    "default-src 'none'; connect-src 'self'; "
                    "style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                    "img-src 'self' data:; base-uri 'none'; "
                    "frame-ancestors 'self'"),
                "X-Content-Type-Options": "nosniff",
            })

    router.include_router(api)
    router.close_link = _close_link          # for the gateway's shutdown
    return router
