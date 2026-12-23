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

import threading
import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import Field

from . import firmware as fw
from . import support_matrix as sm
from . import update_install as ui
from .control import LeaseRefused
from .driver import RobotError
from .finite_model import FiniteModel


class InstallRequest(FiniteModel):
    package: str = Field(description="a package staged with "
                                     "PUT /system/updates/packages/{name}")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$",
                        description="the package's sha256, as published by "
                                    "Fairino; must match the staged file")
    confirm_text: str = Field(description='exactly "install <package>"')
    arm_disabled: bool = Field(
        default=False,
        description="required: the arm is disabled (pendant or web app)")
    reason: str = Field(min_length=3, max_length=200,
                        description="recorded in the audit log")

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


def build(get_driver, get_settings=None, get_control=None, audit=None,
          get_telemetry=None) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["system"])
    jobs: dict[str, ui.InstallJob | None] = {"last": None}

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
                    "POST /system/updates/install, off unless "
                    "features.enable_controller_updates; one typed "
                    "confirmation per install"),
                "joint_drive_firmware": (
                    "not from FWS: boot-mode flashing (SetSysServoBootMode) "
                    "stays refused, because a failed flash can leave a joint "
                    "dead. Use Fairino's own tool"),
            },
        }

    # ----------------------------------------------------------- installing
    def _staging() -> ui.Staging:
        return ui.Staging(get_settings().server.data_dir)

    def _enabled() -> None:
        if not get_settings().features.enable_controller_updates:
            raise HTTPException(403, (
                "installing controller software is off "
                "(features.enable_controller_updates = false). Turn it on "
                "only on a gateway whose operators may upgrade the robot"))

    def _lock(token: str | None) -> None:
        """The config lease, held by a named client even where leases are
        optional: an install must always point at someone."""
        try:
            get_control().gate("config", token)
        except LeaseRefused as e:
            raise HTTPException(e.status, str(e)) from e
        if get_control().held_by("config") is None:
            raise HTTPException(428, (
                "installing controller software needs the 'config' control "
                "lease. Take control first (POST /api/v1/control with "
                "domains ['config'])"))

    @router.get("/system/updates/packages")
    def packages():
        """Packages staged on this gateway."""
        return {"packages": _staging().list(),
                "enabled": get_settings().features.enable_controller_updates}

    @router.put("/system/updates/packages/{name}")
    async def stage_package(name: str, request: Request,
                            x_fws_control_token: str | None = Header(
                                default=None)):
        """Stage a robot software package on the gateway (the request body
        is the file). Nothing reaches the controller until an install."""
        _enabled()
        _lock(x_fws_control_token)
        import asyncio
        import queue

        q: queue.Queue[bytes | None] = queue.Queue(maxsize=8)
        st = _staging()

        def chunks():
            while (c := q.get()) is not None:
                yield c

        result: dict[str, Any] = {}

        def save():
            try:
                result["ok"] = st.save(name, chunks())
            except Exception as e:
                result["error"] = e
                while q.get() is not None:   # drain so the reader ends
                    pass

        t = threading.Thread(target=save, daemon=True)
        t.start()
        try:
            async for chunk in request.stream():
                if chunk:
                    await asyncio.to_thread(q.put, chunk)
        finally:
            await asyncio.to_thread(q.put, None)
            await asyncio.to_thread(t.join)
        if "error" in result:
            e = result["error"]
            raise HTTPException(
                422 if isinstance(e, ui.InstallError) else 500, str(e))
        audit("updates.package_staged", **result["ok"])
        return result["ok"]

    @router.delete("/system/updates/packages/{name}")
    def delete_package(name: str, x_fws_control_token: str | None = Header(
            default=None)):
        _lock(x_fws_control_token)
        try:
            gone = _staging().delete(name)
        except ui.InstallError as e:
            raise HTTPException(422, str(e)) from e
        if not gone:
            raise HTTPException(404, f"no staged package {name!r}")
        audit("updates.package_deleted", name=name)
        return {"deleted": name}

    @router.get("/system/updates/install")
    def install_state():
        """The running or last install, step by step."""
        job = jobs["last"]
        return {"install": job.as_dict() if job else None}

    def _upgrade_state() -> int | None:
        snap = get_telemetry().snapshot()
        v = (snap.get("status") or {}).get("software_upgrade_state")
        return None if v is None else int(v)

    @router.post("/system/updates/install")
    def install(req: InstallRequest,
                x_fws_control_token: str | None = Header(default=None)):
        """Install a staged robot software package on the controller.

        Off by default. Needs the config lease, the package's sha256, the
        typed confirmation `install <package>`, a disabled arm, an idle
        controller with no fault, and the CNDE status channel (it carries
        the install's progress). Backs up the controller first. Runs once:
        a failure is reported, never retried."""
        _enabled()
        _lock(x_fws_control_token)
        if req.confirm_text != f"install {req.package}":
            raise HTTPException(422, (
                f'confirm_text must be exactly "install {req.package}"'))
        if not req.arm_disabled:
            raise HTTPException(422, (
                "disable the arm first (pendant or web app) and say so with "
                "arm_disabled: true"))
        if jobs["last"] is not None and not jobs["last"].done:
            raise HTTPException(409, "an install is already running")
        staging = _staging()
        try:
            info = staging.info(req.package)
        except ui.InstallError as e:
            raise HTTPException(422, str(e)) from e
        if info is None:
            raise HTTPException(404, f"no staged package {req.package!r}")
        if info["sha256"] != req.sha256:
            raise HTTPException(409, (
                f"the staged package's sha256 is {info['sha256']}, not the "
                f"one given. Stage the right file again"))
        snap = get_telemetry().snapshot()
        status = snap.get("status") or {}
        if snap.get("source") != "cnde" or not snap.get("fresh") \
                or "software_upgrade_state" not in status:
            raise HTTPException(409, (
                "the install's progress comes from the CNDE status channel, "
                "which is not live here (robot.telemetry_source cnde or "
                "auto, robot software 3.9.5 or later)"))
        if status.get("enabled") == 1:
            raise HTTPException(409, "the controller reports the arm "
                                     "enabled; disable it first")
        d = get_driver()
        try:
            prog = d._ok(d._call("GetProgramState", lock_wait_s=2.0),
                         "GetProgramState")[0]
            err = d._ok(d._call("GetRobotErrorCode", lock_wait_s=2.0),
                        "GetRobotErrorCode")
            still = d.motion_done()
        except RobotError as e:
            raise HTTPException(503, f"cannot confirm the controller is "
                                     f"idle: {e}") from e
        if int(prog) in (2, 3):
            raise HTTPException(409, "a program is running or paused")
        if any(int(c) for c in err[:2]):
            raise HTTPException(409, f"a fault is latched ({err[0]}/"
                                     f"{err[1]}); clear it first")
        if not still:
            raise HTTPException(409, "the arm is moving")

        settings = get_settings()
        job = ui.InstallJob(req.package)
        jobs["last"] = job
        audit("updates.install_started", package=req.package,
              sha256=req.sha256, reason=req.reason)

        def backup() -> dict[str, Any]:
            from .backup import download_backup
            from .driver import RobotDriver
            patient = RobotDriver(d.ip, timeout=180.0, port=d.port,
                                  upload_port=d.upload_port,
                                  download_port=d.download_port)
            folder = (settings.server.data_dir / "updates" / "backups"
                      / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
            folder.mkdir(parents=True, exist_ok=True)
            saved = {}
            for kind in ("datasource", "userdata"):
                got = download_backup(patient, kind)
                (folder / got["filename"]).write_bytes(got["content"])
                saved[kind] = {"file": got["filename"], "md5": got["md5"]}
            return {"folder": str(folder), "saved": saved}

        def upload() -> None:
            from .driver import RobotDriver
            patient = RobotDriver(d.ip, timeout=180.0, port=d.port,
                                  upload_port=d.upload_port,
                                  download_port=d.download_port)
            ui.upload_package(patient, staging.path(req.package), info["md5"])

        def start() -> Any:
            # The one place that passes allow_refused; every guard above ran.
            return d._call("SoftwareUpgrade", allow_refused=True,
                           priority=True)

        def run() -> None:
            ui.run_install(job, backup=backup, upload=upload, start=start,
                           progress=_upgrade_state)
            audit("updates.install_finished", package=req.package,
                  ok=job.ok, last=job.steps[-1] if job.steps else None)

        threading.Thread(target=run, daemon=True).start()
        return {"install": job.as_dict(),
                "follow": "GET /api/v1/system/updates/install"}

    return router
