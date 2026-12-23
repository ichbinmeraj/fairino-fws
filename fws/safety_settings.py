"""GET /api/v1/safety/settings: the controller's own safety settings, read.

What protects people at a Fairino cell is configured on the controller:
joint soft limits, the collision level, reduced modes, stop types, walls.
This gateway sets none of them here and this route sends no write. It shows
what the controller will say about them, and for the rest it says plainly
that the controller does not report it, and where a person can look.

Three states, kept apart:

    reported        the controller answered, and this is its answer
    not_reported    the controller has no read for it on this robot
                    software, or this gateway does not ask. A fact, not a
                    fault: look at the place named in `where`
    could_not_read  the call did not get through or could not be read. Not
                    a fact about the setting: ask again

Every read here is one the gateway already sent before this route existed
(GetJointSoftLimitDeg, GetRobotInstallAngle, GetDIConfig,
GetRobotStopOnComDisc). None of this is a safety function, and a value shown
here is what the controller answered, not proof of what it enforces.
"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter

from .driver import ControllerFault, RobotError
from .powerup_api import CI_FUNCTIONS

REPORTED = "reported"
NOT_REPORTED = "not_reported"
COULD_NOT_READ = "could_not_read"

#: Where a person reads what the controller does not report.
WEB_APP = ("the controller's own web interface, under its safety settings, "
           "at the robot")

#: Configurable-input functions that put the controller into a reduced or
#: safe-speed mode, or that are an external E-stop (fws/powerup_api.py).
SAFETY_INPUT_CODES: frozenset[int] = frozenset({20, 21, 22, 23, 24, 36})

#: Settings the controller keeps and does not answer for. `set_with` names
#: the call that sets it where one exists, so a reader can see that the
#: missing half is the read. tests/test_safety_settings.py holds each
#: "no read" against the firmware table.
NOT_REPORTED_SETTINGS: tuple[dict[str, Any], ...] = (
    {"key": "collision_level",
     "label": "Collision level",
     "set_with": "SetAnticollision",
     "why": "the robot software has a call that sets the collision level "
            "(SetAnticollision) and none that reads it back",
     "where": WEB_APP},
    {"key": "collision_strategy",
     "label": "What the arm does after a collision",
     "set_with": "SetCollisionStrategy",
     "why": "the robot software has a call that sets the strategy "
            "(SetCollisionStrategy) and none that reads it back",
     "where": WEB_APP},
    {"key": "reduced_mode_speeds",
     "label": "Reduced-mode speed limits",
     "set_with": "SetVelReducePara",
     "why": "the vendor's SDK has, from robot software 3.9.4, a call that "
            "sets the safe speed parameters (SetVelReducePara), and no "
            "call that reads the reduced or safe speeds back",
     "where": WEB_APP},
    {"key": "stop_types",
     "label": "E-stop and protective stop types",
     "set_with": None,
     "why": "the stop types, and the stop time and distance limits, have no "
            "call in this gateway's command table",
     "where": WEB_APP},
    {"key": "safety_walls",
     "label": "Safety walls and interference zones",
     "set_with": None,
     "why": "the controller's walls and interference zones have no call in "
            "this gateway's command table. The zones this gateway draws are "
            "its own, separate layer",
     "where": WEB_APP},
    {"key": "safe_output_states",
     "label": "Output states on a safety stop",
     "set_with": None,
     "why": "which outputs the controller drives to a safe value on a "
            "safety state has no call in this gateway's command table",
     "where": WEB_APP},
    {"key": "safety_parameter_checksum",
     "label": "Safety parameter checksum",
     "set_with": None,
     "why": "the vendor's SDK has a read for it from robot software 3.9.9 "
            "(GetSafetyParamsCheckSum). This gateway does not send it yet",
     "where": None},
)


def _item(key: str, label: str, state: str, *, read_with: str | None = None,
          value: Any = None, why: str | None = None,
          where: str | None = None, note: str | None = None,
          read_at: float | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"key": key, "label": label, "state": state,
                           "value": value, "read_with": read_with}
    if why:
        out["why"] = why
    if where:
        out["where"] = where
    if note:
        out["note"] = note
    if read_at is not None:
        out["read_at"] = read_at
    return out


def _read(key: str, label: str, method: str, call, shape) -> dict[str, Any]:
    """One getter, into one item. `shape` turns the answer's values into
    the item's value and may raise ValueError when they are not what the
    call is documented to give."""
    try:
        r = call()
    except ControllerFault as e:
        return _item(key, label, NOT_REPORTED, read_with=method,
                     why=f"this robot software does not answer {method} "
                         f"({e})", where=WEB_APP)
    except RobotError as e:
        return _item(key, label, COULD_NOT_READ, read_with=method,
                     why=f"could not ask the controller: {e}")
    if not (isinstance(r, list) and r and r[0] == 0):
        return _item(key, label, COULD_NOT_READ, read_with=method,
                     why=f"the controller answered {r!r}")
    try:
        value, note = shape(r[1:])
    except (ValueError, TypeError, IndexError):
        return _item(key, label, COULD_NOT_READ, read_with=method,
                     why=f"the controller answered {r!r}, which is not the "
                         f"shape {method} is documented to give")
    return _item(key, label, REPORTED, read_with=method, value=value,
                 note=note, read_at=time.time())


def _limits(v: list) -> tuple[list[dict[str, Any]], str]:
    if len(v) < 12:
        raise ValueError("twelve numbers expected")
    return ([{"joint": i + 1, "min_deg": float(v[2 * i]),
              "max_deg": float(v[2 * i + 1])} for i in range(6)],
            "The controller refuses motion past these for every motion "
            "source. Set on the controller, not by this gateway.")


def _mounting(v: list) -> tuple[dict[str, Any], str]:
    if len(v) < 2:
        raise ValueError("two angles expected")
    tilt, turn = float(v[0]), float(v[1])
    return ({"tilt_deg": tilt, "rotation_deg": turn,
             "upright": tilt == 0.0 and turn == 0.0},
            "The mounting the controller was told. It works out gravity "
            "from it, so a wrong value weakens collision detection and "
            "hand guiding. Compare it with how the arm really stands.")


def _safety_inputs(v: list) -> tuple[list[dict[str, Any]], str]:
    codes = [int(c) for c in v]
    rows = [{"input": f"CI{i}", "code": c,
             "function": CI_FUNCTIONS.get(c, f"code {c}")}
            for i, c in enumerate(codes) if c in SAFETY_INPUT_CODES]
    return (rows,
            "Configurable inputs set to a reduced mode, safe speed or an "
            "external E-stop. An empty list means no configurable input is "
            "set to one; it says nothing about the dedicated safety inputs "
            "or about the speeds a reduced mode uses.")


def report(items: list[dict[str, Any]]) -> dict[str, Any]:
    """The document, from the items that were read. Pure, for tests."""
    items = items + [
        _item(s["key"], s["label"], NOT_REPORTED, why=s["why"],
              where=s["where"]) | {"set_with": s["set_with"]}
        for s in NOT_REPORTED_SETTINGS]
    n = {REPORTED: 0, NOT_REPORTED: 0, COULD_NOT_READ: 0}
    for it in items:
        n[it["state"]] += 1
    return {
        "read_only": True,
        "items": items,
        "counts": n,
        "states": {
            REPORTED: "the controller answered, and this is its answer",
            NOT_REPORTED: "the controller has no read for it on this robot "
                          "software, or this gateway does not ask; look "
                          "where the row says",
            COULD_NOT_READ: "the call did not get through or could not be "
                            "read. Not a fact about the setting: ask again",
        },
        "note": ("Read-only: this route sends no write and this gateway "
                 "does not change these settings here. None of it is a "
                 "safety function. A value is what the controller answered, "
                 "not proof of what it enforces; the cell's safety rests on "
                 "its risk assessment and its wired safety devices."),
    }


def build(get_driver, read_watchdog) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["status"])

    def _watchdog() -> dict[str, Any]:
        key, label = "comms_loss_stop", "Stop on lost communication"
        method = "GetRobotStopOnComDisc"
        w = read_watchdog(fresh=True)
        if w.get("supported") is True:
            return _item(key, label, REPORTED, read_with=method, value={
                "port": w["port"], "enabled": w["enabled"],
                "confirm_ms": w["confirm_ms"]}, read_at=time.time(), note=(
                "Whether the controller stops the robot by itself when "
                "this gateway's status connection is gone."))
        if w.get("supported") is False:
            return _item(key, label, NOT_REPORTED, read_with=method,
                         why=w.get("why"), where=WEB_APP)
        return _item(key, label, COULD_NOT_READ, read_with=method,
                     why=w.get("why"))

    @router.get("/safety/settings")
    def settings():
        """The controller's own safety settings, as far as it reports them:
        joint soft limits, mounting, the inputs set to a reduced mode and
        the stop on lost communication. The collision level, the reduced
        speeds, the stop types and the walls are listed as not reported,
        with where to look. Reads only."""
        d = get_driver()
        # Literal names, so tests/test_firmware.py sees every call sent.
        return report([
            _read("joint_soft_limits", "Joint soft limits",
                  "GetJointSoftLimitDeg",
                  lambda: d._call("GetJointSoftLimitDeg", 1, lock_wait_s=1.0),
                  _limits),
            _read("mounting", "Mounting", "GetRobotInstallAngle",
                  lambda: d._call("GetRobotInstallAngle", lock_wait_s=1.0),
                  _mounting),
            _read("safety_inputs", "Inputs set to a reduced mode or E-stop",
                  "GetDIConfig",
                  lambda: d._call("GetDIConfig", lock_wait_s=1.0),
                  _safety_inputs),
            _watchdog(),
        ])

    return router
