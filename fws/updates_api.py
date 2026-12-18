"""GET /api/v1/system/updates: the update center's read-and-plan half.

Everything a person needs before upgrading a Fairino controller, in one
place: every version the controller reports (robot software, QNX, the
control board, each joint drive, the end board), the release path to a
target with Fairino's stepping rules, what each release on that path changes
for FWS, and the checks that the last upgrade showed are needed afterwards.

Read-only. Installing packages is a separate, guarded step. Joint drive
firmware (boot mode, SetSysServoBootMode) stays refused in fws/driver.py:
a failed drive flash can leave a joint dead, so it is done only with
Fairino's own tool.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from . import firmware as fw
from . import support_matrix as sm
from .driver import RobotError

# GetSlaveFirmVersion / GetSlaveHardVersion answer eight values in this order
# (Python SDK 2.3.2: ctrlBox, driver1..6, endBoard).
BOARDS = ("control_box", "joint_1", "joint_2", "joint_3", "joint_4",
          "joint_5", "joint_6", "end_board")

# Fairino's stepping rule: from 3.7.8-3.8.1 go to 3.8.2 at most first
# ("How to update Fairino Robot Software"; the FR20 did 3.8.1.1 -> 3.8.2.1
# -> 3.9.8 on 17 Dec 2026).
STEP_FROM = ((3, 7, 8), (3, 8, 1))
STEP_TO = "3.8.2"

# Found after the FR20's 3.9.8 upgrade (17 Dec 2026): what to look at once
# the controller is back, each with the route that answers it.
AFTER_UPGRADE = (
    {"check": "tool table agrees with the active tool",
     "why": "3.9.8 reset the per-slot tool table; the planner used it",
     "route": "GET /api/v1/frames/tool-table"},
    {"check": "force sensor active and zeroed",
     "why": "3.9.8 reinstalled the sensor settings with defaults (off)",
     "route": "GET /api/v1/sensors/force"},
    {"check": "status stream fresh, joints confirmed",
     "why": "3.9.8 changed the status frame and the stream handshake",
     "route": "GET /api/v1/system/health"},
    {"check": "comms-loss stop as intended",
     "why": "a controller setting from 3.9.4; an upgrade may reset it",
     "route": "GET /api/v1/safety/controller-watchdog"},
    {"check": "power-up program and start inputs",
     "why": "the auto-load setting lives in a file an upgrade rewrites",
     "route": "GET /api/v1/robot/power-up?read_settings=true"},
)

BEFORE_UPGRADE = (
    "no program running or paused, and no fault latched",
    "a full backup: GET /api/v1/backup/datasource and /backup/userdata "
    "(FWS backups also keep the tool slots and the force sensor settings, "
    "which the vendor backup leaves out)",
    "the package's checksum matches the one Fairino publishes",
    "someone at the cell for the restart: the controller reboots",
)


def _key(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in v.split("."))


def plan(current: tuple[int, ...] | None, target: str) -> dict[str, Any]:
    """The steps from `current` to `target`, and what each release between
    them changes for FWS. Pure, for tests."""
    t = _key(target)
    if current is None:
        return {"steps": [], "why": "the controller's version is unknown"}
    if current[:len(t)] >= t:
        return {"steps": [], "why": "already at or past the target"}
    steps: list[str] = []
    if STEP_FROM[0] <= current[:3] <= STEP_FROM[1] and t > _key(STEP_TO):
        steps.append(STEP_TO)
    steps.append(target)
    between = [r.as_dict() for r in sm._RELEASES
               if current[:3] < _key(r.version)[:3] <= t[:3]]
    return {
        "steps": steps,
        "why": (f"Fairino allows no jump from 3.7.8-3.8.1 past {STEP_TO}"
                if len(steps) > 1 else None),
        "changes_on_the_way": [r for r in between if r["for_fws"]],
    }


def boards(values: list | None) -> dict[str, str | None] | None:
    if not values:
        return None
    return {name: (str(v) if v not in (None, "", "/") else None)
            for name, v in zip(BOARDS, values, strict=False)}


def build(get_driver) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["system"])

    def _read(which: str) -> list | None:
        d = get_driver()
        calls = {  # literal names, for tests/test_firmware.py
            "GetSoftwareVersion": lambda: d._call("GetSoftwareVersion",
                                                  lock_wait_s=1.0),
            "GetSlaveFirmVersion": lambda: d._call("GetSlaveFirmVersion",
                                                   lock_wait_s=1.0),
            "GetSlaveHardVersion": lambda: d._call("GetSlaveHardVersion",
                                                   lock_wait_s=1.0),
        }
        try:
            r = calls[which]()
        except RobotError:
            return None
        if isinstance(r, list) and r and r[0] == 0:
            return r[1:]
        return None

    @router.get("/system/updates")
    def updates(target: str | None = Query(
            default=None, pattern=r"^\d+(\.\d+){1,3}$",
            description="the release to plan for; the site's upgrade target "
                        "when left out")):
        """Every version the controller reports, the release path to a
        target, what changes on the way, and the checks to run before and
        after. Read-only: nothing is installed from here."""
        sw = _read("GetSoftwareVersion")
        model, software, qnx = (sw + [None] * 3)[:3] if sw else (None,) * 3
        version = fw.FirmwareVersion.parse(software)
        goal = target or sm.UPGRADE_TARGET
        newest = sm._RELEASES[-1].version
        return {
            "versions": {
                "model": model,
                "robot_software": software,
                "qnx": qnx,
                "firmware": boards(_read("GetSlaveFirmVersion")),
                "hardware": boards(_read("GetSlaveHardVersion")),
            },
            "support": sm.status_of(version),
            "target": goal,
            "newest_known": newest,
            "path": plan(version.parts if version else None, goal),
            "before_upgrade": list(BEFORE_UPGRADE),
            "after_upgrade": list(AFTER_UPGRADE),
            "installing": {
                "robot_software_and_qnx": (
                    "planned: a guarded install step, one OK per install"),
                "joint_drive_firmware": (
                    "not from FWS: boot-mode flashing (SetSysServoBootMode) "
                    "stays refused, because a failed flash can leave a joint "
                    "dead. Use Fairino's own tool"),
            },
        }

    return router
