"""Open and close the gripper, with bounds.

    GET  /api/v1/gripper/state       what the gripper is doing, part held?
    GET  /api/v1/gripper/config      the gripper definition
    PUT  /api/v1/gripper/config      define the gripper
    POST /api/v1/gripper/open        open, whatever kind of gripper it is
    POST /api/v1/gripper/close       close
    POST /api/v1/gripper/activate    power/reset a controller-driven gripper
    POST /api/v1/gripper/command     move a controller-driven gripper to a
                                     position

open, close and state work the same for every gripper type (fws/grippers.py):
a controller-driven gripper, or anything switched by named signals. activate
and command speak the controller's own gripper commands directly.

Open-and-close is a top-five request for any cobot gateway, and until now
reaching it meant `POST /invoke/MoveGripper` with a ten-argument list in
wire order and no bounds on any of them. The arguments are not innocuous:
`force` is how hard it squeezes, and the two rotation arguments belong to a
rotating gripper that most cells do not have.

WHY IT IS GATED ON A PROBE, not a feature flag. Unlike MoveL, nothing here
has a bad history -- the risk is simply that a gripper may not be fitted, and
this controller answers gripper getters with zeros rather than an error when
one is absent. So a caller who has not fitted one gets a clear refusal
instead of a command that silently does nothing. `?force_probe=false` skips
the check for a cell where the probe is wrong.

WHAT IS UNVERIFIED. MoveGripper has never been exercised on this hardware --
the registry marks it `documented`, not `measured`. The route bounds every
argument, sends the documented wire order, and says plainly in its response
that the call is unverified. That is the honest position: refusing to
implement it helps nobody, and implying it is proven would be worse.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import Field

from .access import full_access
from .control import LeaseRefused
from .driver import RobotError
from .finite_model import FiniteModel
from .modbus import ModbusError
from .signals import SignalError

PREFIX = "/api/v1"

# Documented ranges. The controller's own gripper configuration may be
# narrower; these keep a typo from becoming a crush.
POS_MIN, POS_MAX = 0, 100          # percent closed
VEL_MIN, VEL_MAX = 1, 100          # percent
FORCE_MIN, FORCE_MAX = 1, 100      # percent


class ActivateRequest(FiniteModel):
    index: int = Field(default=1, ge=1, le=8, description="gripper number")
    action: int = Field(default=1, ge=0, le=1,
                        description="1 = activate/reset, 0 = deactivate")
    confirm: bool = Field(default=False)


class GripperRequest(FiniteModel):
    index: int = Field(default=1, ge=1, le=8)
    position: int = Field(ge=POS_MIN, le=POS_MAX,
                          description="percent closed: 0 open, 100 closed")
    speed: int = Field(default=50, ge=VEL_MIN, le=VEL_MAX)
    force: int = Field(default=50, ge=FORCE_MIN, le=FORCE_MAX,
                       description="percent of maximum grip force")
    max_time_ms: int = Field(default=30000, ge=0, le=60000)
    confirm: bool = Field(
        default=False,
        description="must be true: a gripper closes on whatever is in it")


class OpenCloseRequest(FiniteModel):
    confirm: bool = Field(
        default=False,
        description="must be true: closing grips whatever is between the "
                    "jaws, opening drops whatever is held")


class GripperConfigRequest(FiniteModel):
    gripper: dict[str, Any] = Field(
        description="the definition; see fws/grippers.py GripperConfig. "
                    '{"type": "none"} removes it')
    revision: int | None = None
    reason: str = Field(min_length=3, max_length=200)
    confirm: bool = Field(default=False)


def build(get_driver, get_capabilities, get_control, audit,
          get_gripper=None) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["gripper"])

    def _gate(token: str | None, confirmed: bool, what: str) -> None:
        if full_access():
            return
        control = get_control()
        lease = control.held_by("motion")
        if lease is None:
            raise HTTPException(428, (
                "hold the 'motion' control lock: a gripper is motion, and a "
                "holder that disappears mid-grip must be stoppable."))
        ok, reason = control.check("motion", token)
        if not ok:
            raise HTTPException(423, reason)
        if not confirmed:
            raise HTTPException(400, (
                f"{what} closes on whatever is in the gripper -- a part, a "
                f"fixture, or a hand. Resend with confirm=true"))

    def _require_fitted(force_probe: bool) -> None:
        """A gripper that is not fitted answers with zeros, not an error, so
        a command to a missing gripper silently does nothing. Say so."""
        if not force_probe or full_access():
            return
        try:
            state = get_capabilities().state("gripper.position")
        except Exception:
            return                        # never block on the probe itself
        if state == "absent":
            raise HTTPException(409, (
                "no gripper is fitted, as far as the controller reports. A "
                "gripper command would be accepted and do nothing. Pass "
                "?force_probe=false if the probe is wrong for this cell."))

    @router.post("/gripper/activate")
    def activate(req: ActivateRequest, force_probe: bool = True,
                 x_fws_control_token: str | None = Header(default=None)):
        """Power up or reset the gripper. Most need this before they move."""
        _gate(x_fws_control_token, req.confirm, "activating a gripper")
        _require_fitted(force_probe)
        # Not `action=`: the audit helper's own first parameter is named
        # that, and the collision is a TypeError at the worst moment.
        audit("gripper.activate", index=req.index, act=req.action)
        try:
            get_driver()._call("ActGripper", int(req.index), int(req.action))
        except RobotError as e:
            raise HTTPException(502, str(e)) from e
        return {"index": req.index, "action": req.action,
                "verified": False,
                "note": "ActGripper is documented, not measured on v3.8.5.1"}

    @router.post("/gripper/command")
    def command(req: GripperRequest, force_probe: bool = True,
                x_fws_control_token: str | None = Header(default=None)):
        """Move the gripper to a position, with every argument bounded.

        The wire order is MoveGripper(index, pos, vel, force, maxtime, block,
        type, rotNum, rotVel, rotTorque). The last three belong to a rotating
        gripper; they are sent as zeros because sending a rotation to a
        gripper that does not rotate is not something to do by accident.
        """
        _gate(x_fws_control_token, req.confirm, "commanding a gripper")
        _require_fitted(force_probe)

        audit("gripper.command", index=req.index, position=req.position,
              speed=req.speed, force=req.force)
        try:
            get_driver()._call(
                "MoveGripper",
                int(req.index), int(req.position), int(req.speed),
                int(req.force), int(req.max_time_ms),
                0,          # block: 0 = non-blocking, so stop stays possible
                0,          # type: 0 = the ordinary parallel gripper
                0.0, 0, 0,  # rotNum, rotVel, rotTorque -- no rotation
            )
        except RobotError as e:
            raise HTTPException(502, str(e)) from e

        return {
            "index": req.index,
            "position": req.position,
            "speed": req.speed,
            "force": req.force,
            "verified": False,
            "note": ("MoveGripper is documented but has never been exercised "
                     "on this firmware. Every argument here is bounded and "
                     "the wire order is the documented one; watch the first "
                     "command on real hardware. Non-blocking, so "
                     "POST /api/v1/motion/stop still works."),
        }

    if get_gripper is None:
        return router

    from .io_api import raise_http

    @router.get("/gripper/state")
    def gripper_state():
        """What the gripper was last told, and what its sensors say.

        `grip` is "confirmed" only when a sensor says a part is held;
        "no_sensor" when the definition has nothing to tell by. `part_lost`
        latches when a confirmed grip drops while the gripper is closed."""
        return get_gripper().state()

    @router.get("/gripper/config")
    def gripper_config():
        """The gripper definition in use.

        `stored_error` is null unless a definition is stored and fails its
        checks. Such a definition is not used: `gripper` then shows no
        gripper, and `stored_error` names the place and the reason."""
        g = get_gripper()
        return {"revision": g.store.revision,
                "gripper": g.config().model_dump(mode="json"),
                "missing_signals": g.missing_signals(),
                "stored_error": g.stored_error()}

    @router.put("/gripper/config")
    def set_gripper_config(
            req: GripperConfigRequest,
            x_fws_control_token: str | None = Header(default=None)):
        """Define the gripper. A signals gripper may only write signals the
        map marks writable, and every value is checked against that signal's
        bounds now, not at the first close."""
        try:
            get_control().gate("config", x_fws_control_token)
        except LeaseRefused as e:
            raise HTTPException(e.status, str(e)) from e
        if not (req.confirm or full_access()):
            raise HTTPException(400, (
                "this changes what open and close do on the cell. Resend "
                "with confirm=true"))
        g = get_gripper()
        try:
            revision = g.set_config(req.gripper, req.revision)
        except SignalError as e:
            raise_http(e)
        cfg = g.config()
        audit("gripper.config", revision=revision, reason=req.reason,
              gripper_type=cfg.type, name=cfg.name)
        return {"revision": revision, "gripper": cfg.model_dump(mode="json")}

    def _open_close(what: str, req: OpenCloseRequest, force_probe: bool,
                    token: str | None) -> dict[str, Any]:
        _gate(token, req.confirm,
              "closing a gripper" if what == "close" else
              "opening a gripper drops what it holds, and closing")
        g = get_gripper()
        if g.config().type == "fairino":
            _require_fitted(force_probe)
        audit(f"gripper.{what}", gripper_type=g.config().type)
        try:
            out = g.command(what)        # type: ignore[arg-type]
        except (SignalError, ModbusError, RobotError) as e:
            raise_http(e)
        return {**out, "state": g.state()}

    @router.post("/gripper/open")
    def gripper_open(req: OpenCloseRequest, force_probe: bool = True,
                     x_fws_control_token: str | None = Header(default=None)):
        """Open the gripper. Whatever it holds is released."""
        return _open_close("open", req, force_probe, x_fws_control_token)

    @router.post("/gripper/close")
    def gripper_close(req: OpenCloseRequest, force_probe: bool = True,
                      x_fws_control_token: str | None = Header(default=None)):
        """Close the gripper. Read `state.grip` afterwards, once
        `state.settling` is false: a close that was sent is not a part
        that is held."""
        return _open_close("close", req, force_probe, x_fws_control_token)

    return router
