"""Serve the robot's measured model, and every FR arm's published one.

    GET /api/v1/model            what the model is and where it came from
    GET /api/v1/model/urdf       the URDF, in metres, as URDF requires
    GET /api/v1/arms             every FR model: catalogue and geometry
    GET /api/v1/arms/{arm}       one model, with the source of each number
    GET /api/v1/arms/{arm}/urdf  a URDF for it, made without a robot

Point RViz, Foxglove or a three.js scene at the URDF, drive it from
`/ws/state`, and you have a digital shadow of this arm with nothing else
installed. No URDF matched to this firmware is published anywhere, and the
vendor's is measurably worse than the controller's own numbers -- see
fws/model.py for the residual.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse

from . import arm_dynamics as dyn_mod
from . import arm_reference as ref_mod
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
        """The controller's model string and the chain FWS holds for it.
        No chain is an answer, not a default: each route then refuses or
        falls back to the FR5, and says which."""
        hw = _hardware()
        arm = model_mod.arm_for(hw)
        return hw, arm

    def _no_model(hw: str, aid: str) -> HTTPException:
        """The controller names an FR arm and FWS holds no chain it has
        checked against that controller. Refuse rather than answer with
        another model's lengths, and say where the published ones are."""
        fit = model_mod.LEARNED.get(aid)
        why = (f": {fit['note']}." if fit and not fit["accepted"]
               else " yet. The gateway fits one from the controller's own "
                    "GetForwardKin at startup.")
        detail: dict = {
            "message": f"no kinematic model for {aid.upper()}{why}",
            "fit": fit,
            "arm": arms_mod.describe(hw)}
        if aid in ref_mod.REFERENCE:
            detail["published"] = f"{PREFIX}/arms/{aid}/urdf"
        return HTTPException(404, detail)

    @router.get("/model")
    def describe():
        limits = _soft_limits()
        hw, arm = _arm()
        aid = arms_mod.arm_id(hw)
        info: dict = {**model_mod.MODEL_INFO}
        if arm is None:
            if hw is not None and aid is not None:
                raise _no_model(hw, aid)
            arm = model_mod.BUILT_IN["fr5"]
            info["note"] = ("The controller could not be asked which arm "
                            "this is; this is the FR5's model.")
        # What this controller itself said when the gateway asked it
        # (model.learn_arm): None until it has been asked.
        fit = model_mod.LEARNED.get(aid) if aid else None
        info.update({"model": arm.name, "provenance": "measured",
                     "measured_how": arm.provenance,
                     "samples": arm.samples, "rms_mm": arm.rms_mm,
                     "reach_mm": arm.reach_mm,
                     "hardware": hw, "catalogue": arms_mod.describe(hw),
                     "fit": fit})
        if arm is not model_mod.BUILT_IN["fr5"]:
            # MODEL_INFO describes the fit of the FR5 this project runs;
            # say this arm's own.
            measured_here = arm is model_mod.BUILT_IN.get(arm.name)
            info["worst_case_mm"] = (0.00008 if measured_here
                                     else (fit or {}).get("worst_mm"))
            info["note"] = ("Same chain structure as every FR arm; the "
                            "lengths are this model's own, fitted to its "
                            "controller's GetForwardKin. Visual geometry in "
                            "the URDF is a primitive stand-in.")
            if measured_here:
                info.update(model_mod.built_in_words(arm.name))
            else:
                info["fitted_against"] = "this controller's own GetForwardKin"
                info["verification"] = (
                    "This chain was fitted at startup to this controller's "
                    "own GetForwardKin answers, and compared with nothing "
                    "else: not with the position the arm reports while it "
                    "moves, and not in a URDF consumer against the live "
                    "arm. Where its flange distance comes from is under "
                    "fit.flange.")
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
                "kinematics": ref_mod.summary(),
                "trust_levels": dict(ref_mod.TRUST_LEVELS),
                "fits": dict(model_mod.LEARNED)}

    def _unknown(arm: str) -> HTTPException:
        return HTTPException(404, {
            "message": f"no FR arm called {arm!r}",
            "known": sorted(ref_mod.REFERENCE)})

    @router.get("/arms/{arm}")
    def one_arm(arm: str):
        """One FR model: the catalogue numbers, the six link lengths, where
        each comes from and how far to trust it. Needs no robot."""
        aid = arm.lower()
        d = ref_mod.describe(aid)
        if d is None:
            raise _unknown(arm)
        d["dynamics"] = dyn_mod.describe(aid)
        # What this gateway's own controller said, when it is this model.
        d["fit"] = model_mod.LEARNED.get(aid)
        return d

    @router.get("/arms/{arm}/urdf", response_class=PlainTextResponse)
    def arm_urdf(arm: str,
                 visuals: str = Query(
                     default="primitives",
                     description="'primitives' draws stand-in cylinders; "
                                 "'none' is pure kinematics"),
                 name: str | None = Query(default=None, max_length=64),
                 dynamics: str = Query(
                     default="none",
                     description="'published' adds a mass, centre of mass "
                                 "and inertia tensor per link and an effort "
                                 "limit per joint, from FAIRINO's manual and "
                                 "Gazebo package; 'none' leaves them out")):
        """A URDF for any FR model, made without a robot: the measured
        chain for the arms this project runs, the vendor's published
        lengths (and a comment saying so) for the rest."""
        aid = arm.lower()
        if aid not in ref_mod.REFERENCE:
            raise _unknown(arm)
        try:
            body = ref_mod.urdf(aid, visuals=visuals, name=name,
                                dynamics=dynamics)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return PlainTextResponse(body, media_type="application/xml")

    @router.get("/model/urdf", response_class=PlainTextResponse)
    def urdf(visuals: str = Query(
                 default="primitives",
                 description="'primitives' draws stand-in cylinders so a "
                             "viewer shows an arm; 'none' is pure kinematics"),
             name: str | None = Query(default=None, max_length=64)):
        hw, arm = _arm()
        if arm is None:
            aid = arms_mod.arm_id(hw)
            if hw is not None and aid is not None:
                raise _no_model(hw, aid)
            arm = model_mod.BUILT_IN["fr5"]
        limits = _soft_limits()
        # The catalogue row of the arm being served, never of another one.
        spec = arms_mod.SPECS.get(arm.name)
        try:
            body = model_mod.urdf(
                name=name or arm.name, visuals=visuals,
                soft_limits=limits, arm=arm,
                joint_speed_deg_s=spec.joint_speed_deg_s if spec else None,
                limits_from=("this controller's own soft limits." if limits
                             else "the controller did not answer: a full "
                                  "turn per joint, not an invented bound."))
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return PlainTextResponse(body, media_type="application/xml")

    return router
