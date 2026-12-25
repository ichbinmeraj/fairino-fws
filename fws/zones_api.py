"""Zones: describe the cell, and ask whether a move is clear of it.

    GET    /api/v1/zones                 every zone, the body, the settings
    GET    /api/v1/zones/status          the live arm against the zones
    POST   /api/v1/zones/check           would this move be allowed? (dry run)
    GET    /api/v1/zones/{name}          one zone
    PUT    /api/v1/zones/{name}          create or replace one
    DELETE /api/v1/zones/{name}          remove one

Zones are enforced inside the motion routes themselves (jog, linear jog,
absolute move, program validation): this router is where they are edited and
where a client can ask the same question without moving anything.

TWO LAYERS, KEPT APART IN EVERY ANSWER. What this gateway checks is the
GATEWAY layer: operational, software, and blind to anything that does not go
through its typed motion routes. The CONTROLLER layer -- joint soft limits,
collision detection, and whatever zone or wall features the robot's own
software has -- runs inside the controller and applies to every motion
source. `GET /zones` reports both and says which is which; see docs/zones.md.
"""
from __future__ import annotations

import contextlib
import dataclasses
import threading
import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import Field

from . import end_effectors as ee_mod
from . import zones as zones_mod
from .access import full_access
from .driver import RobotError, background_calls
from .finite_model import FiniteModel
from .zones import PathChecker, Verdict, Zone, ZoneError, ZoneStore

PREFIX = "/api/v1"

#: How long the monitor waits before it asks again a controller that could
#: not be asked which arm this is: one that is off, still booting, or not
#: answering mid-run. Until the arm is known the monitor sees nothing, so
#: this is short; asked on every pass, five times a second, the question
#: kept the fault poller off the controller link.
MODEL_ASK_AGAIN_S = 2.0

GATEWAY_LAYER = {
    "layer": "gateway",
    "nature": "operational guard in software; NOT a safety function",
    "covers": [
        "POST /api/v1/motion/jog",
        "POST /api/v1/motion/jog/linear",
        "POST /api/v1/motion/move",
        "POST /api/v1/programs/{name}/validate (literal targets and the "
        "paths between them)",
    ],
    "does_not_cover": [
        "the teach pendant and the controller's own web interface",
        "a program once it is running on the controller",
        "the generic command route (/api/v1/invoke)",
        "any other client on the robot network",
        "anything moved in the cell after the zones were drawn",
    ],
}

CONTROLLER_LAYER = {
    "layer": "controller",
    "nature": ("enforced inside the robot controller for every motion "
               "source; configured on the controller, not by this gateway"),
    "available_through_this_gateway": [
        "joint soft limits (read at GET /api/v1/robot/limits; every jog and "
        "move is pre-flighted against them)",
        "collision detection level (SetAnticollision), through the guarded "
        "command route",
    ],
    "configure_on_the_controller": [
        "interference zone / safety wall features of the robot's own web "
        "interface, where this software version has them. No remote "
        "procedure for them is in this gateway's command registry, so they "
        "cannot be set or read from here; set them at the robot and treat "
        "the gateway zones as the second layer.",
        "safety inputs, reduced mode and stop behaviour",
    ],
}


class ZoneGuard:
    """What the motion routes ask before they transmit.

    One per application. Holds nothing but references: the store, and ways
    to reach the current settings, driver and telemetry (which create_app
    may rebind).
    """

    def __init__(self, store: ZoneStore, get_settings, get_driver,
                 get_telemetry, get_cell=None) -> None:
        self.store = store
        self._cell = get_cell
        self._settings = get_settings
        self._driver = get_driver
        self._telemetry = get_telemetry
        self._model_string: str | None = None
        self._could_not_ask_at: float | None = None
        self._lock = threading.Lock()
        self.monitor_state: dict[str, Any] = {
            "running": False, "last_check": None, "inside": {}}

    # -- what arm is this ---------------------------------------------------
    def tool_shape(self) -> ee_mod.ToolShape | None:
        """The mounted end effector's shape, from the cell model. None
        when nothing is mounted, the mounted record has no shape, or the
        cell model cannot be read: the check then uses its plain capsule,
        as it did before there were shapes."""
        if self._cell is None:
            return None
        try:
            store = self._cell()
            mounted = store.mounted()
            if not mounted:
                return None
            entry = store.get("end_effectors", mounted["name"])
            tool = None
            with contextlib.suppress(Exception):
                tool = store.get("tools", entry.get("tool"))
            return ee_mod.tool_shape(mounted["name"], entry, tool)
        except Exception:
            return None

    def body(self) -> zones_mod.Body | None:
        z = self._settings().zones
        kw = {"padding_mm": z.body_padding_mm,
              "tool_radius_mm": z.tool_radius_mm}
        if z.model != "auto":
            body = zones_mod.body_for(z.model, **kw)
        else:
            if self._known_model() is None:
                try:
                    self._model_string = str(
                        self._driver().version().hardware)
                except Exception:
                    self._could_not_ask_at = time.monotonic()
                    return None       # could not ask; do not cache a guess
            body = zones_mod.body_for(self._model_string, **kw)
        shape = self.tool_shape() if body is not None else None
        return body if shape is None else dataclasses.replace(
            body, tool_shape=shape)

    def _known_model(self) -> str | None:
        """The controller's model string if this process has it already,
        without asking: told by the start-up arm check (remember_model),
        or kept by the driver, which notes it from every answer to
        GetSoftwareVersion, whoever asked. The driver is the one the
        process holds now, so the answer is its controller's."""
        if self._model_string is None:
            with contextlib.suppress(Exception):
                heard = getattr(self._driver(), "hardware", None)
                if isinstance(heard, str):
                    self._model_string = heard
        return self._model_string

    def _body_for_a_pass(self) -> zones_mod.Body | None:
        """body() for the monitor, which nobody waits on.

        Its one question to the controller, which arm this is, carries the
        short background timeout (fws/driver.py, background_calls): with
        the full call timeout it held the link for 2 s at a time while the
        controller ignored connects, and the driver took the controller
        for unreachable (the simulator, 23 Dec 2026). And one that could
        not be asked is not asked on the next pass but when
        MODEL_ASK_AGAIN_S have passed. A route asks whenever it is called,
        because a person waits on it, and what it learns is used here at
        once. So is what the start-up arm check learns (remember_model),
        and what the driver heard when anyone else asked (_known_model):
        the wait is for a question, and with an answer there is none."""
        if (self._known_model() is None and self._could_not_ask_at is not None
                and time.monotonic() - self._could_not_ask_at
                < MODEL_ASK_AGAIN_S):
            return None
        with background_calls():
            return self.body()

    def remember_model(self, model_string: str) -> None:
        """The controller's model string, from a caller that has just read
        it. The start-up arm check asks the controller the same question,
        in the background and until it is answered (app._ask_which_arm);
        with its answer kept here, the monitor has nothing to ask."""
        self._model_string = str(model_string)

    def forget_model(self) -> None:
        self._model_string = None
        self._could_not_ask_at = None

    @property
    def active(self) -> bool:
        """True when a motion route has something to check."""
        if not self._settings().zones.enabled:
            return False
        return bool(self.store.blocked) or any(
            z.enabled for z in self.store.list())

    # -- live state -----------------------------------------------------------
    def live(self) -> tuple[list[float], list[float] | None] | None:
        """Fresh joints and TCP from one telemetry frame, or None."""
        t = self._telemetry().snapshot()
        joints, ts = t.get("joints"), t.get("ts")
        if not t.get("connected") or not joints or len(joints) != 6:
            return None
        if ts is None or time.time() - ts > self._settings().zones.stale_after_s:
            return None
        return list(joints), t.get("tcp")

    def checker(self, body: zones_mod.Body) -> PathChecker:
        return PathChecker(self.store.list(), body,
                           margin_mm=self._settings().zones.margin_mm,
                           revision=self.store.revision)

    # -- the question a motion route asks ----------------------------------
    def preflight(self, target_joints, *, path: str,
                  what: str) -> Verdict | None:
        """Refuse (HTTP 409) a move that would enter a zone or that cannot
        be checked. Returns the verdict of an allowed move, or None when
        there is nothing to check.

        `target_joints` is the six target angles, or a callable taking the
        fresh start joints and returning them -- so a relative jog is
        computed from the same frame it is checked from.
        """
        if full_access() or not self.active:
            return None
        if self.store.blocked:
            raise HTTPException(409, f"blocked: {self.store.blocked}")
        body = self.body()
        if body is None:
            raise HTTPException(409, (
                f"blocked: zones are defined, but this gateway has no body "
                f"geometry for this robot model, so {what} cannot be "
                f"checked against them. Set zones.model, or disable the "
                f"zones deliberately."))
        live = self.live()
        if live is None:
            raise HTTPException(409, (
                f"blocked: zones are defined, but there are no fresh joint "
                f"angles from the controller to check {what} from. Stale "
                f"positions are not positions."))
        start, tcp = live
        target = target_joints(start) if callable(target_joints) \
            else list(target_joints)
        verdict = self.checker(body).check(
            start, [float(v) for v in target], path=path,
            tool_offset=body.tool_offset(start, tcp))
        if not verdict.allowed:
            raise HTTPException(409, verdict.reason)
        return verdict

    # -- program pre-flight ---------------------------------------------------
    def program_checker(self):
        """A callable for pathcheck.validate, or None when nothing to check.

        Called as fn(previous_joints_or_None, joints, call_name) and returns
        a problem string, or None when clear.
        """
        if full_access() or not self.active:
            return None
        if self.store.blocked:
            reason = self.store.blocked
            return lambda prev, joints, call: reason
        body = self.body()
        if body is None:
            return lambda prev, joints, call: (
                "zones are defined but there is no body geometry for this "
                "robot model, so this target could not be checked")
        live = self.live()
        offset = body.tool_offset(*live) if live else None
        checker = self.checker(body)

        def check(prev, joints, call: str) -> str | None:
            if prev is None:
                v = checker.check_point(list(joints), offset)
                return None if v.allowed else v.reason
            path = "linear" if call == "MoveL" else "joint"
            v = checker.check(list(prev), list(joints), path=path,
                              tool_offset=offset)
            if v.allowed:
                return None
            return f"on the way here from the previous target: {v.reason}"

        check.revision = self.store.revision      # type: ignore[attr-defined]
        check.start = live[0] if live else None   # type: ignore[attr-defined]
        return check

    # -- the live monitor -------------------------------------------------------
    def monitor_once(self, publish, stop_all, audit) -> None:
        """One look at the live arm. Publishes edges; optionally stops."""
        st = self.monitor_state
        st["last_check"] = time.time()
        z = self._settings().zones
        if not z.enabled or self.store.blocked:
            st["inside"] = {}
            return
        zones = [x for x in self.store.list() if x.enabled]
        live = self.live()
        st["fresh"] = live is not None
        if live is None:
            return
        joints, tcp = live
        # Only the question is a background call. The stop below is not.
        body = self._body_for_a_pass() if zones else None
        now_inside: dict[str, Any] = {}
        if body is not None:
            caps = body.capsules(joints, body.tool_offset(joints, tcp))
            readings = zones_mod.evaluate(zones, caps, margin_mm=z.margin_mm)
            now_inside = {r.zone: {"link": r.link,
                                   "clearance_mm": round(r.clearance_mm, 1)}
                          for r in readings if r.clearance_mm < 0}
        before = st.get("inside") or {}
        first = not st.get("primed")
        prev_joints = st.get("joints")
        moving = bool(prev_joints) and max(
            abs(a - b) for a, b in zip(joints, prev_joints, strict=True)) > 0.02
        st.update(inside=now_inside, joints=joints, fresh=True, primed=True)
        for name, info in now_inside.items():
            if name in before:
                continue
            publish("zone.entered", zone=name, **info, moving=moving,
                    at_startup=first)
            # Where the arm already was when the gateway started is a fact
            # to report, not a motion to stop.
            if z.stop_on_entry and moving and not first:
                results = stop_all()
                audit("zones.stop", zone=name, **info, results=results)
        for name in before:
            if name not in now_inside:
                publish("zone.left", zone=name)

    def monitor_loop(self, publish, stop_all, audit,
                     stop_event: threading.Event) -> None:
        self.monitor_state["running"] = True
        while not stop_event.is_set():
            try:
                if self._settings().zones.monitor:
                    self.monitor_once(publish, stop_all, audit)
            except Exception as e:          # the watcher must not die
                self.monitor_state["error"] = f"{type(e).__name__}: {e}"[:200]
            stop_event.wait(self._settings().zones.monitor_period_s)
        self.monitor_state["running"] = False


# ------------------------------------------------------------------ models
class ZoneBody(FiniteModel):
    shape: str = Field(description="box | cylinder | plane")
    kind: str = Field(default="keep_out", description="keep_out | keep_in")
    scope: str = Field(default="arm",
                       description="arm: every link and the tool; tool: only "
                                   "the tool")
    enabled: bool = True
    note: str = Field(default="", max_length=500)
    margin_mm: float = Field(default=0.0,
                             description="extra standoff for this zone, on "
                                         "top of zones.margin_mm")
    ignore_links: list[str] = Field(default_factory=list)
    center: list[float] | None = Field(default=None, description="box: mm")
    size: list[float] | None = Field(
        default=None, description="box: full extents x, y, z in mm")
    yaw_deg: float = Field(default=0.0, description="box: turn about base Z")
    base: list[float] | None = Field(
        default=None, description="cylinder: centre of the bottom face, mm")
    radius: float | None = Field(default=None, description="cylinder: mm")
    height: float | None = Field(default=None, description="cylinder: mm")
    point: list[float] | None = Field(
        default=None, description="plane: any point on it, mm")
    normal: list[float] | None = Field(
        default=None, description="plane: points to the ALLOWED side")
    overwrite: bool = Field(
        default=False, description="must be true to replace an existing zone")
    reason: str = Field(
        default="", max_length=300,
        description="why; required to replace, disable or delete a zone")


class CheckBody(FiniteModel):
    joints: list[float] | None = Field(
        default=None, description="target joint angles, degrees")
    pose: list[float] | None = Field(
        default=None, description="target TCP x, y, z, rx, ry, rz; solved "
                                  "by the controller's inverse kinematics")
    from_joints: list[float] | None = Field(
        default=None, description="start; the live arm when omitted")
    path: str = Field(default="joint", pattern="^(joint|linear|point)$")


def build(get_guard, get_settings, get_driver, get_control,
          audit) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["zones"])

    def _lock(token: str | None) -> None:
        if full_access():
            return
        control = get_control()
        lease = control.held_by("config")
        if lease is None:
            return
        ok, reason = control.check("config", token)
        if not ok:
            raise HTTPException(428 if not token else 423, reason)

    def _read_only() -> None:
        if get_settings().server.read_only:
            raise HTTPException(403, "the gateway is read-only")

    def _settings_view() -> dict[str, Any]:
        z = get_settings().zones
        return {"enabled": z.enabled, "margin_mm": z.margin_mm,
                "tool_radius_mm": z.tool_radius_mm, "model": z.model,
                "stale_after_s": z.stale_after_s, "monitor": z.monitor,
                "stop_on_entry": z.stop_on_entry}

    @router.get("/zones")
    def list_zones():
        """Every zone, the body they are checked with, and what enforces
        them. Everything is in the robot base frame, in millimetres."""
        guard = get_guard()
        body = guard.body()
        return {
            "frame": "robot base", "units": "mm, degrees",
            "revision": guard.store.revision,
            "zones": [z.as_dict() for z in guard.store.list()],
            "settings": _settings_view(),
            "body": body.describe() if body else None,
            "body_missing": (None if body else
                             "no geometry for this robot model: motion is "
                             "refused while enabled zones exist"),
            "blocked": guard.store.blocked,
            "enforcement": [GATEWAY_LAYER, CONTROLLER_LAYER],
            "full_access": full_access(),
        }

    @router.get("/zones/status")
    def status():
        """The live arm against the zones: clearance per zone, the link that
        is closest, and the body's capsules for drawing."""
        guard = get_guard()
        body = guard.body()
        live = guard.live()
        out: dict[str, Any] = {
            "revision": guard.store.revision,
            "fresh": live is not None,
            "body": body.model if body else None,
            "monitor": {k: v for k, v in guard.monitor_state.items()
                        if k != "joints"},
            "readings": None, "capsules": None, "inside": [],
            "tool": None,
        }
        if body is None or live is None:
            out["why_unknown"] = ("no body geometry for this robot model"
                                  if body is None else
                                  "no fresh joint angles from the controller")
            return out
        joints, tcp = live
        offset = body.tool_offset(joints, tcp)
        caps = body.capsules(joints, offset)
        if body.tool_shape is not None:
            matches = body.tool_shape.matches(offset)
            out["tool"] = {
                "end_effector": body.tool_shape.name,
                "frame": "robot base",
                "shape": body.tool_drawing(joints),
                "matches_active_tool": matches,
                "note": None if matches is not False else (
                    f"the controller's active tool point is not the one "
                    f"of the mounted end effector "
                    f"{body.tool_shape.name!r}. Both the shape and the "
                    f"plain capsule to the live tool point are checked "
                    f"until they agree: mount the tool that is on the "
                    f"flange"),
            }
        zones = [z for z in guard.store.list() if z.enabled]
        readings = zones_mod.evaluate(
            zones, caps, margin_mm=get_settings().zones.margin_mm,
            exact=True)
        out["joints"] = joints
        out["capsules"] = [{"link": c.link,
                            "a": [round(v, 1) for v in c.a],
                            "b": [round(v, 1) for v in c.b],
                            "radius": round(c.r, 1)} for c in caps]
        out["readings"] = [{"zone": r.zone, "link": r.link,
                            "clearance_mm": round(r.clearance_mm, 1)}
                           for r in readings]
        out["inside"] = [r.zone for r in readings if r.clearance_mm < 0]
        return out

    @router.post("/zones/check")
    def check(req: CheckBody):
        """Would this move be allowed? Moves nothing.

        Give `joints`, or a `pose` for the controller to solve. With `path`
        "point" only the target is tested; otherwise the whole way from
        `from_joints` (or from where the arm is now).
        """
        guard = get_guard()
        if guard.store.blocked:
            raise HTTPException(409, guard.store.blocked)
        body = guard.body()
        if body is None:
            raise HTTPException(409, "no body geometry for this robot model")
        if (req.joints is None) == (req.pose is None):
            raise HTTPException(422, "give exactly one of joints or pose")
        for label, v in (("joints", req.joints), ("pose", req.pose),
                         ("from_joints", req.from_joints)):
            if v is not None and len(v) != 6:
                raise HTTPException(422, f"{label} must be six numbers")
        if req.joints is not None:
            target = [float(v) for v in req.joints]
        else:
            try:
                target = get_driver().inverse_kin(
                    list(req.pose or []), kind=0, config=-1)
            except RobotError as e:
                raise HTTPException(409, (
                    f"no inverse-kinematics solution for that pose: {e}"
                )) from e
        live = guard.live()
        offset = body.tool_offset(*live) if live else None
        checker = guard.checker(body)
        if req.path == "point":
            verdict = checker.check_point(target, offset)
        else:
            start = req.from_joints or (live[0] if live else None)
            if start is None:
                raise HTTPException(409, (
                    "no fresh joint angles to start the path from; give "
                    "from_joints, or use path=point"))
            verdict = checker.check([float(v) for v in start], target,
                                    path=req.path, tool_offset=offset)
        return {**verdict.as_dict(), "target_joints":
                [round(v, 4) for v in target], "moved": False}

    @router.get("/zones/{name}")
    def get_zone(name: str):
        try:
            return get_guard().store.get(name).as_dict()
        except ZoneError as e:
            raise HTTPException(404, str(e)) from e

    @router.put("/zones/{name}")
    def put_zone(name: str, req: ZoneBody,
                 x_fws_control_token: str | None = Header(default=None)):
        """Create or replace a zone.

        A new zone only adds protection, so it needs nothing more. Replacing
        or disabling one can remove protection, so it needs `overwrite` and a
        `reason`, and both the old and new shapes go into the audit trail.
        """
        _read_only()
        _lock(x_fws_control_token)
        store = get_guard().store
        data = req.model_dump(exclude_none=True,
                              exclude={"overwrite", "reason"})
        data["name"] = name
        try:
            zone = Zone.from_dict(data)
        except ZoneError as e:
            raise HTTPException(422, str(e)) from e
        before = None
        with contextlib.suppress(ZoneError):
            before = store.get(name).as_dict()
        if before is not None and not full_access():
            if not req.overwrite:
                raise HTTPException(409, (
                    f"{name!r} already exists. Changing a zone can remove "
                    f"protection; resend with overwrite=true and a reason."))
            if len(req.reason.strip()) < 3:
                raise HTTPException(400, (
                    "give a reason for changing an existing zone; it is "
                    "recorded with the old and new shapes"))
        try:
            store.put(zone)
        except ZoneError as e:
            raise HTTPException(409, str(e)) from e
        audit("zones.put", name=name, before=before, after=zone.as_dict(),
              reason=req.reason, revision=store.revision)
        return {**zone.as_dict(), "revision": store.revision,
                "replaced": before is not None}

    @router.delete("/zones/{name}")
    def delete_zone(name: str, confirm: bool = False, reason: str = "",
                    x_fws_control_token: str | None = Header(default=None)):
        """Remove a zone. Needs confirm=true and a reason."""
        _read_only()
        _lock(x_fws_control_token)
        store = get_guard().store
        try:
            before = store.get(name).as_dict()
        except ZoneError as e:
            raise HTTPException(404, str(e)) from e
        if not full_access():
            if not confirm:
                raise HTTPException(400, (
                    "deleting a zone removes protection. Resend with "
                    "confirm=true and a reason"))
            if len(reason.strip()) < 3:
                raise HTTPException(400, "give a reason; it is recorded")
        store.delete(name)
        audit("zones.delete", name=name, before=before, reason=reason,
              revision=store.revision)
        return {"deleted": name, "revision": store.revision}

    return router
