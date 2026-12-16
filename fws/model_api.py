"""Serve the robot's measured model.

    GET /api/v1/model            what the model is and where it came from
    GET /api/v1/model/urdf       the URDF, in metres, as URDF requires

Point RViz, Foxglove or a three.js scene at the URDF, drive it from
`/ws/state`, and you have a digital shadow of this arm with nothing else
installed. No URDF matched to this firmware is published anywhere, and the
vendor's is measurably worse than the controller's own numbers -- see
fws/model.py for the residual.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse

from . import arms as arms_mod
from . import model as model_mod

PREFIX = "/api/v1"


def build(get_driver) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["model"])

    def _soft_limits():
        """The controller's own joint limits, when it will say.

        Falling back to a full turn rather than inventing a tight limit: a
        planner that trusts a fabricated bound refuses reachable poses, which
        is a harder failure to diagnose than a loose one.
        """
        try:
            return get_driver().joint_limits()
        except Exception:
            # Deliberately broad: serving the model must not depend on the
            # robot being reachable. A developer opening this in RViz on a
            # laptop, with the cell powered down, still gets the geometry.
            return None

    def _hardware() -> str | None:
        try:
            return get_driver().version().hardware
        except Exception:
            # Same reason as above: the geometry must stay servable with
            # the cell powered down.
            return None

    def _arm():
        """This controller's arm, or the FR5 when it cannot be asked --
        said in the answer, never silent."""
        hw = _hardware()
        arm = model_mod.arm_for(hw)
        return hw, arm

    @router.get("/model")
    def describe():
        limits = _soft_limits()
        hw, arm = _arm()
        aid = arms_mod.arm_id(hw)
        info: dict = {**model_mod.MODEL_INFO}
        if arm is None:
            if hw is not None and aid is not None:
                raise HTTPException(404, {
                    "message": (f"no kinematic model for {aid.upper()} yet. "
                                "The gateway fits one from the controller's "
                                "own GetForwardKin at startup."),
                    "fit": model_mod.LEARNED.get(aid),
                    "arm": arms_mod.describe(hw)})
            arm = model_mod.ARMS["fr5"]
            info["note"] = ("The controller could not be asked which arm "
                            "this is; this is the FR5's model.")
        info.update({"model": arm.name, "provenance": "measured",
                     "measured_how": arm.provenance,
                     "samples": arm.samples, "rms_mm": arm.rms_mm,
                     "reach_mm": arm.reach_mm,
                     "hardware": hw, "catalogue": arms_mod.describe(hw)})
        if arm.name != "fr5":
            # MODEL_INFO describes the FR5's fit; say this arm's own.
            fit = model_mod.LEARNED.get(arm.name, {})
            info["worst_case_mm"] = (0.00008 if arm.name == "fr20"
                                     else fit.get("worst_mm"))
            info["note"] = ("Same chain structure as every FR arm; the "
                            "lengths are this model's own, fitted to its "
                            "controller's GetForwardKin. Visual geometry in "
                            "the URDF is a primitive stand-in.")
        return {
            **info,
            "chain": [
                {"joint": link.name, "xyz_mm": list(link.xyz_mm),
                 "twist_rad": link.twist_rad}
                for link in arm.chain
            ],
            "flange_mm": list(arm.flange_mm),
            "joint_limits_deg": ([list(p) for p in limits] if limits
                                 else None),
            "joint_limits_source": ("the controller" if limits else
                                    "unavailable -- the URDF falls back to a "
                                    "full turn per joint rather than "
                                    "inventing a tighter bound"),
            "urdf": "/api/v1/model/urdf",
        }

    @router.get("/arms")
    def arm_catalogue():
        """Every FR arm the gateway knows by its vendor numbers, and which
        one this controller is."""
        hw = _hardware()
        return {"this_arm": arms_mod.describe(hw),
                "source": arms_mod.SOURCE,
                "arms": arms_mod.catalogue(),
                "fits": dict(model_mod.LEARNED)}

    @router.get("/model/urdf", response_class=PlainTextResponse)
    def urdf(visuals: str = Query(
                 default="primitives",
                 description="'primitives' draws stand-in cylinders so a "
                             "viewer shows an arm; 'none' is pure kinematics"),
             name: str | None = Query(default=None, max_length=64)):
        _, arm = _arm()
        arm = arm or model_mod.ARMS["fr5"]
        try:
            body = model_mod.urdf(name=name or arm.name, visuals=visuals,
                                  soft_limits=_soft_limits(), arm=arm)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return PlainTextResponse(body, media_type="application/xml")

    return router
