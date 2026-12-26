"""Sanding: hardware profile, recipes, coverage, disc life, sander switching.

The gateway owns the DATA of a sanding process and the one tool output it can
make safe: the sander. It does not own the stroke. Constant-force motion runs
in the Lua program next to its moves (GET /api/v1/force/strategies), so
nothing here starts a move, and the coverage plan is geometry, not a program.

Switching the sander on is the one hazardous thing in this module, and it is
only accepted when a stop would switch it off again: the sander's output must
be listed in [safety] safe_outputs, and the caller must hold the motion lease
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
from collections.abc import Callable, Iterator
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


class SanderStartBody(FiniteModel):
    speed_rpm: float | None = Field(
        default=None, gt=0, le=30000,
        description="required unless the hardware's speed_control is fixed")
    confirm: bool = Field(
        default=False,
        description="required: this starts a rotating tool")


def build(get_driver, get_telemetry, get_settings, get_store,
          get_control, audit, stopped_since=lambda ts: False,
          make_link=OnRobotSander, get_poses=None) -> APIRouter:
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
        _recall()
        sander.update(kw)
        sander.pop("restored_after_restart", None)
        with contextlib.suppress(OSError):
            path = _state_file()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({k: sander.get(k) for k in
                                       ("commanded", "speed_rpm", "at", "by")}))
            tmp.replace(path)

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
                cur = make_link(cfg.host, cfg.port, cfg.device_id)
                link_box.update(link=cur, key=key)
            return cur

    def _stop_sander_on_stop() -> str | None:
        """Runs on its own thread at the start of every gateway stop."""
        _recall()
        link = _link(_store().hardware())
        if link is None:
            return None
        try:
            link.stop(timeout_s=0.8)
            return "ok"
        except SanderLinkError as e:
            st = link.status()
            was_on = sander["commanded"] == "on" or (
                st["fresh"] and not st.get("stopped", True))
            if was_on:
                return f"error: {e}"
            # A box that is switched off cannot be running a sander. Saying
            # "error" on every stop of a cell that is not sanding would teach
            # people to ignore the word.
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
        _recall()
        hw = _store().hardware()
        # A stop from anywhere (the open stop route, the lease watchdog)
        # switches the sander off without passing through here.
        if sander["commanded"] == "on" and stopped_since(sander["at"]):
            _remember(commanded="off", by="a gateway stop",
                          at=time.time())
        link = _link(hw)
        out: dict[str, Any] = {
            "output": hw.sander_output.model_dump() if hw.sander_output
            else None,
            "in_safe_outputs": _in_safe_outputs(hw),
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
        """One answer to "is the sander running?": on, off or unknown, and
        where that comes from. A lost link is unknown, never off."""
        if live is not None:
            if live.get("fresh"):
                return {"value": "off" if live.get("stopped", True) else "on",
                        "source": "read from the sander's status feed"}
            return {"value": "unknown",
                    "source": ("the sander's status feed is not answering "
                               f"({live.get('feed') or 'link lost'}); a lost "
                               "link is never read as off. Check the sander "
                               "by eye before any run"),
                    "last_command": sander.get("commanded")}
        cmd = sander.get("commanded")
        if cmd is None:
            return {"value": "unknown",
                    "source": "no sander command is on record"}
        src = "commanded by the gateway, not read back"
        if sander.get("restored_after_restart"):
            src += "; recorded before the gateway's last restart"
        return {"value": "on" if cmd == "on" else "off", "source": src}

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
        try:
            switch_off()
            again = "ok"
        except (SanderLinkError, RobotError, OSError) as e:
            again = f"error: {e}"
        _remember(commanded="off" if again == "ok" else "off (failed)",
                      at=time.time(),
                      by="a sander off" if by_off else "a gateway stop")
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
        # Noted before the second look, not after it: a stop that begins
        # once the look is over is then later than this note, and the note
        # gives way to it (GET /sander). An "off" that begins then writes
        # its own note after this one. What the look finds is noted by what
        # undoes the start.
        _remember(commanded="on", speed_rpm=rpm,
                      at=time.time(), by=_actor(request))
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
        output, that output must be in [safety] safe_outputs. Either way the
        motion lease must be held so the watchdog covers this client, and
        where an extraction input is mapped it must read on.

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
        look = _not_after_an_off
        try:
            # Speed first, so the sander never starts at a stale selection.
            for idx, val in cmd["digital"].items():
                d._ok(d._call("SetDO", int(idx), int(val), 0, 0,
                              first=look), "SetDO")
            for idx, pct in cmd["analog"].items():
                d._ok(d._call("SetAO", int(idx), float(pct) * 40.95, 0,
                              first=look), "SetAO")
            d._ok(d._call("SetDO", run, 1, 0, 0, first=look), "SetDO")
        except RobotError as e:
            # Half-applied is the worst state: make it off before reporting.
            with contextlib.suppress(RobotError, OSError):
                d.set_safe_digital(run, 0)
            raise HTTPException(503, f"sander not started: {e}") from e
        _remember(commanded="on", speed_rpm=body.speed_rpm,
                      at=time.time(), by=_actor(request))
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
            with _an_off():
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
                bad = [r for r in results if r != "ok"]
                result = "; ".join(bad) if bad else "ok"
                _remember(commanded="off" if not bad else "off (failed)",
                              at=time.time(), by=_actor(request))
            confirmed = False
            live = None
            if link is not None:
                live = link.wait_for(lambda st: st["stopped"]
                                     and st["target_rpm"] == 0, 3.0)
                confirmed = bool(live["fresh"] and live.get("stopped"))
            audit("sanding.sander.off", actor=_actor(request), result=result,
                  output=hw.sander_output.index if has_output else None,
                  link=link.host if link else None, confirmed=confirmed)
            out = {"commanded": "off", "result": result, "confirmed": confirmed}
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
        elif not _in_safe_outputs(hw):
            add("sander_output", "blocked", "Sander switched off by a stop",
                f"{hw.sander_output.kind} output {hw.sander_output.index} "
                f"is not in [safety] safe_outputs")
        else:
            add("sander_output", "ok", "Sander switched off by a stop",
                f"{hw.sander_output.kind} output {hw.sander_output.index} "
                f"is driven safe first on every stop")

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
    return router
