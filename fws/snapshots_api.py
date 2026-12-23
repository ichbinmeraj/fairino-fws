"""Kept backups, and a restore that has to be approved every time.

    GET  /api/v1/backups                      what is kept, and the schedule
    POST /api/v1/backups                      take one now (reads the controller)
    GET  /api/v1/backups/{backup_id}                 its manifest: every file, hashed
    GET  /api/v1/backups/{backup_id}/verify          re-hash it on disk
    GET  /api/v1/backups/{backup_id}/diff            what changed against another
    GET  /api/v1/backups/{backup_id}/files/{path}    download one stored file
    GET  /api/v1/backups/{backup_id}/programs/{name} one program's text, as backed up
    PUT  /api/v1/backups/{backup_id}/pin             keep it past the retention limit
    POST /api/v1/backups/{backup_id}/restore/plan    what a restore WOULD do
    POST /api/v1/backups/{backup_id}/restore         do it, with the approval code

`GET /api/v1/backup/{kind}` (singular) is the older one-shot download and is
unchanged. See fws/snapshots.py for what a backup holds and why restore is
shaped the way it is.
"""
from __future__ import annotations

import contextlib
import json
import re
import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import Field

from .backup import (
    BackupError,
    download_backup,
    upload_point_table,
)
from .control import LeaseRefused
from .driver import RobotDriver, RobotError
from .files import TransferError, upload_lua
from .finite_model import FiniteModel
from .programs_api import program_index
from .snapshots import (
    BUNDLES,
    Busy,
    NotFound,
    Refused,
    SnapshotError,
    SnapshotStore,
    classify,
    diff,
    read_member,
    read_tree,
    sha256,
)

PREFIX = "/api/v1"
PROGRAM_STATE = {1: "stopped", 2: "running", 3: "paused"}
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,99}\.(lua|db)\Z")


class TakeBody(FiniteModel):
    reason: str = Field(default="manual", max_length=200)
    while_running: bool = Field(
        default=False,
        description="take it even though a program is running. Building the "
                    "archive loads the controller for several seconds; "
                    "whether that can disturb a running program has not been "
                    "measured")
    force: bool = Field(
        default=False,
        description="store a new copy even when nothing changed")


class PinBody(FiniteModel):
    pinned: bool = True


class PlanBody(FiniteModel):
    programs: list[str] = Field(default_factory=list, max_length=500)
    point_tables: list[str] = Field(default_factory=list, max_length=100)
    everything: bool = Field(
        default=False,
        description="every program and point table in the backup")


class RestoreBody(FiniteModel):
    plan_id: str = Field(min_length=8, max_length=64)
    approval_code: str = Field(
        min_length=6, max_length=6,
        description="the 6-digit code written on the gateway host when the "
                    "plan was made (its log, and backups/restore-approval."
                    "json in the data directory). It is never returned by "
                    "the API")
    approved_by: str = Field(min_length=2, max_length=120,
                             description="who approved this restore")
    reason: str = Field(min_length=5, max_length=500)
    confirm: bool = Field(
        default=False,
        description="required: this overwrites programs or taught points")


def patient_driver(d: Any) -> RobotDriver:
    """A driver of its own with a long timeout: building an archive takes
    ~14 s, and sharing the main driver would hold its lock -- and everything
    queued behind it -- for that long."""
    return RobotDriver(d.ip, timeout=180.0, port=d.port,
                       upload_port=d.upload_port,
                       download_port=d.download_port)


def controller_identity(d: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"address": d.ip}
    try:
        v = d.version()
        out.update(hardware=v.hardware, software=v.software, qnx=v.qnx)
    except Exception as e:
        out["version_unreadable"] = f"{type(e).__name__}: {e}"[:200]
    return out


def program_state(d: Any) -> int | None:
    """1 stopped, 2 running, 3 paused, None when it could not be read."""
    try:
        rtn = d._call("GetProgramState")
    except RobotError:
        return None
    if isinstance(rtn, list) and len(rtn) > 1 and rtn[0] == 0:
        return int(rtn[1])
    return None


def gateway_files(settings: Any) -> dict[str, bytes]:
    """The gateway's own state worth keeping with the controller's: named
    poses and the upload indexes. The settings summary carries no secrets."""
    out: dict[str, bytes] = {
        "settings.json": json.dumps(settings.summary(), indent=1,
                                    default=str).encode()}
    for name in ("poses.json", "programs.json", "force_zero.json"):
        with contextlib.suppress(OSError):
            out[name] = (settings.server.data_dir / name).read_bytes()
    return out


def controller_setup(d: Any) -> dict[str, Any]:
    """What the vendor backup archive leaves out and a robot software
    upgrade can reset: the tool table and the force sensor's settings.
    Measured on the FR20's upgrade to 3.9.8 (17 Dec 2026): the tool slots
    and the F/T settings (now in dynamic.config) came back with defaults,
    and neither file is in the archive. Reads only; each value says where
    it came from, and an unreadable one is None, not zero."""
    def read(method: str, *args: Any) -> list | None:
        try:
            r = d._call(method, *args)
        except Exception:
            return None
        return r[1:] if isinstance(r, list) and r and r[0] == 0 else None

    num = read("GetActualTCPNum", 0)
    out: dict[str, Any] = {
        "read_at": time.time(),
        "active_tool": int(num[0]) if num else None,
        "active_tool_offset": read("GetTCPOffset", 0),
        "tool_slots": {}, "tool_slots_source": None,
        "ft_config": read("FT_GetConfig"),
        "note": ("a record to put back by hand after an upgrade; FWS does "
                 "not restore it"),
    }
    first = read("GetToolCoordWithID", 0)
    if first is not None:
        out["tool_slots_source"] = "GetToolCoordWithID (by number)"
        out["tool_slots"] = {"0": first}
        for n in range(1, 15):
            out["tool_slots"][str(n)] = read("GetToolCoordWithID", n)
    else:
        out["tool_slots_source"] = ("this firmware cannot read a slot by "
                                    "number; only the active tool is kept")
    return out


def take_snapshot(store: SnapshotStore, driver: Any, settings: Any, *,
                  reason: str, actor: str, pinned: bool = False,
                  force: bool = False) -> dict[str, Any]:
    patient = patient_driver(driver)
    return store.take(
        lambda kind: download_backup(patient, kind)["content"],
        reason=reason, actor=actor, pinned=pinned, force=force,
        controller=controller_identity(driver),
        gateway_files={**gateway_files(settings),
                       "controller_setup.json": json.dumps(
                           controller_setup(driver), indent=1,
                           default=str).encode()})


def build(get_driver, get_settings, get_control, get_store, audit) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["backup"])

    def _store() -> SnapshotStore:
        return get_store()

    def _guard(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except NotFound as e:
            raise HTTPException(404, str(e)) from e
        except Busy as e:
            raise HTTPException(409, str(e)) from e
        except Refused as e:
            raise HTTPException(e.status, str(e)) from e
        except (SnapshotError, BackupError, RobotError) as e:
            raise HTTPException(502, str(e)) from e

    def _summary(m: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in m.items() if k != "tree"}

    @router.get("/backups")
    def list_backups():
        """The backups kept on this gateway, newest first, and whether the
        schedule is keeping up."""
        cfg = get_settings().backup
        store = _store()
        return {
            "schedule": {
                "enabled": cfg.enabled, "every_hours": cfg.every_hours,
                "keep": cfg.keep,
                "skips_while_a_program_runs": True,
            },
            "status": store.health(),
            "backups": store.list(),
            "holds": {
                "userdata": "programs, point tables and user files",
                "datasource": "the controller's configuration",
                "gateway": "this gateway's poses, indexes and settings "
                           "(no secrets)",
                "never": "firmware, the OS, API keys or passwords",
            },
        }

    @router.post("/backups", status_code=201)
    def take_backup(body: TakeBody | None = None):
        """Take a backup now. Reads the controller; writes nothing to it."""
        body = body or TakeBody()
        d = get_driver()
        state = program_state(d)
        if state in (2, 3) and not body.while_running:
            raise HTTPException(409, (
                f"a program is {PROGRAM_STATE[state]}. Building the archive "
                f"loads the controller for several seconds and its effect on "
                f"a running program has not been measured; wait for it to "
                f"finish, or resend with while_running=true"))
        out = _guard(take_snapshot, _store(), d, get_settings(),
                     reason=body.reason, actor="api", force=body.force)
        m = out["manifest"]
        audit("backup.snapshot", id=out["id"], stored=out["stored"],
              complete=m["complete"], content_hash=m["content_hash"],
              reason=body.reason)
        return {"id": out["id"], "stored": out["stored"],
                "unchanged": out["unchanged"],
                "means": ("nothing on the controller differs from this "
                          "backup, so no new copy was stored; it was marked "
                          "verified again" if out["unchanged"] else
                          "a new backup was stored"),
                "manifest": _summary(m)}

    @router.get("/backups/{backup_id}")
    def get_backup(backup_id: str, tree: bool = False):
        """The manifest. `tree=true` adds every file inside the archives."""
        m = _guard(_store().manifest, backup_id)
        return m if tree else _summary(m)

    @router.get("/backups/{backup_id}/verify")
    def verify_backup(backup_id: str):
        """Re-hash the stored files against the manifest."""
        return _guard(_store().verify, backup_id)

    @router.get("/backups/{backup_id}/diff")
    def diff_backup(backup_id: str,
                    against: str | None = Query(default=None, description=(
                        "another backup id; the one before this by default"))):
        """Which files were added, removed or changed between two backups."""
        store = _store()
        new = _guard(store.manifest, backup_id)
        if against is None:
            ids = store.ids()
            i = ids.index(backup_id)
            if i == 0:
                raise HTTPException(404, "this is the oldest backup; there "
                                         "is nothing before it to compare")
            against = ids[i - 1]
        return diff(_guard(store.manifest, against), new)

    @router.get("/backups/{backup_id}/files/{path:path}")
    def download(backup_id: str, path: str):
        """One stored file, byte for byte. Its sha256 is in the manifest and
        in the X-Content-SHA256 header."""
        store = _store()
        target = _guard(store.file, backup_id, path)
        m = store.manifest(backup_id)
        digest = next(f["sha256"] for f in m["files"] if f["path"] == path)
        return FileResponse(target, media_type="application/octet-stream",
                            filename=target.name,
                            headers={"X-Content-SHA256": digest})

    @router.get("/backups/{backup_id}/programs/{name}")
    def backed_up_program(backup_id: str, name: str):
        """A program's text as it was when the backup was taken."""
        store = _store()
        m = _guard(store.manifest, backup_id)
        entry = next((p for p in m.get("programs") or []
                      if p["name"] == name), None)
        if entry is None:
            raise HTTPException(404, f"backup {backup_id} has no program "
                                     f"{name!r}")
        blob = _guard(store.file, backup_id, BUNDLES["userdata"]).read_bytes()
        body = _guard(read_member, blob, entry["path"])
        return {"name": name, "bytes": len(body), "sha256": entry["sha256"],
                "backup": backup_id, "taken_at": m["taken_at"],
                "content": body.decode("utf-8", "replace")}

    @router.put("/backups/{backup_id}/pin")
    def pin(backup_id: str, body: PinBody):
        """Keep a backup past the retention limit, or release it."""
        m = _guard(_store().pin, backup_id, body.pinned)
        audit("backup.pin", id=backup_id, pinned=m["pinned"])
        return {"id": backup_id, "pinned": m["pinned"]}

    # ------------------------------------------------------------ restore
    def _restore_allowed() -> None:
        if not get_settings().backup.restore_enabled:
            raise HTTPException(403, (
                "restore is switched off on this gateway "
                "([backup] restore_enabled = false)"))

    @router.post("/backups/{backup_id}/restore/plan")
    def plan_restore(backup_id: str, body: PlanBody):
        """Say exactly what a restore would overwrite. Changes nothing on
        the controller. Also writes a one-time approval code on the gateway
        host, which the apply call needs."""
        _restore_allowed()
        d = get_driver()
        from . import app as gw
        loaded = gw.telemetry.snapshot().get("loaded_program_truncated")
        try:
            current = download_backup(patient_driver(d), "userdata")["content"]
        except (BackupError, RobotError) as e:
            raise HTTPException(502, (
                f"could not read what the controller holds now, so a plan "
                f"cannot say what would be overwritten: {e}")) from e
        plan = _guard(_store().plan, backup_id, current,
                      programs=body.programs, point_tables=body.point_tables,
                      everything=body.everything,
                      loaded_program=loaded if isinstance(loaded, str)
                      else None)
        audit("backup.restore_planned", backup=backup_id,
              plan=plan["plan_id"], writes=plan["writes"])
        return {**plan, "next": (
            "nothing has changed. To apply: read the approval code on the "
            "gateway host (its log, or backups/restore-approval.json in the "
            "data directory), hold the 'config' and 'program' control locks, "
            f"and POST {PREFIX}/backups/{backup_id}/restore with plan_id, "
            "approval_code, approved_by, reason and confirm=true")}

    @router.post("/backups/{backup_id}/restore")
    def restore(backup_id: str, body: RestoreBody,
                x_fws_control_token: str | None = Header(default=None)):
        """Write the planned programs and point tables back to the
        controller. Needs the plan's approval code every time, takes a
        backup of the current state first, and reads everything back."""
        _restore_allowed()
        store = _store()
        for domain in ("config", "program"):
            try:
                get_control().gate(domain, x_fws_control_token)
            except LeaseRefused as e:
                raise HTTPException(e.status, str(e)) from e
        if not body.confirm:
            raise HTTPException(400, (
                "a restore overwrites programs and taught points on the "
                "controller. The arm will follow the restored versions the "
                "next time they run. Resend with confirm=true"))
        d = get_driver()
        state = program_state(d)
        if state is None:
            raise HTTPException(409, (
                "the program state could not be read, so it is not known "
                "that the controller is idle. A restore is refused until it "
                "is"))
        if state in (2, 3):
            raise HTTPException(409, (
                f"a program is {PROGRAM_STATE[state]}; uploading into a "
                f"live program stops it mid-move. Stop it first"))

        plan = _guard(store.approve, body.plan_id, body.approval_code)
        if plan["backup"] != backup_id:
            raise HTTPException(409, (
                f"that plan was made for backup {plan['backup']}, not "
                f"{backup_id}; make a new plan"))

        # The way back: what the controller holds right now, kept and pinned.
        try:
            before = take_snapshot(store, d, get_settings(),
                                   reason=f"before restore {plan['plan_id']}",
                                   actor=body.approved_by, pinned=True,
                                   force=True)
        except (SnapshotError, BackupError, RobotError) as e:
            raise HTTPException(502, (
                f"could not back up the controller's current state first, "
                f"so nothing was restored (there would be no way back): "
                f"{e}")) from e
        if "userdata" not in before["manifest"]["tree"]:
            raise HTTPException(502, (
                "the controller would not hand over its user data just now, "
                "so its current programs could not be kept first. Nothing "
                "was restored"))
        now = classify(before["manifest"]["tree"]["userdata"])
        current = {("program", e["name"]): e["sha256"]
                   for e in now["programs"]}
        current |= {("point_table", e["name"]): e["sha256"]
                    for e in now["point_tables"]}
        moved = [f"{s['kind']} {s['name']}" for s in plan["steps"]
                 if current.get((s["kind"], s["name"]))
                 != s["controller_sha256"]]
        if moved:
            raise HTTPException(409, {
                "message": ("the controller changed after the plan was made, "
                            "so the plan no longer describes what would be "
                            "overwritten. Nothing was restored; make a new "
                            "plan"),
                "changed": moved,
                "state_kept_as": before["id"]})

        archive = store.file(backup_id, BUNDLES["userdata"]).read_bytes()
        results: list[dict[str, Any]] = []
        failed = False
        for step in plan["steps"]:
            entry = {"kind": step["kind"], "name": step["name"]}
            if not step["writes"]:
                results.append({**entry, "result": "skipped: identical"})
                continue
            if failed:
                results.append({**entry, "result": "not attempted"})
                continue
            try:
                if not _SAFE_NAME.match(step["name"]):
                    raise SnapshotError("name is not a plain file name")
                content = read_member(archive, step["path"])
                if sha256(content) != step["backup_sha256"]:
                    raise SnapshotError("the stored copy does not match "
                                        "the manifest")
                if step["kind"] == "program":
                    info = upload_lua(d, step["name"], content)
                    program_index(get_settings().server.data_dir).record(
                        step["name"], bytes=info["bytes"], md5=info["md5"])
                else:
                    upload_point_table(d, step["name"], content)
                results.append({**entry, "result": "written"})
            except (SnapshotError, TransferError, BackupError,
                    RobotError) as e:
                failed = True
                results.append({**entry,
                                "result": f"FAILED: {type(e).__name__}: {e}"})

        # Read back what the controller holds now. `written` only means the
        # controller accepted the bytes.
        verified: str
        try:
            after = classify(read_tree(download_backup(
                patient_driver(d), "userdata")["content"]))
            got = {("program", e["name"]): e["sha256"]
                   for e in after["programs"]}
            got |= {("point_table", e["name"]): e["sha256"]
                    for e in after["point_tables"]}
            wrong = 0
            for step, res in zip(plan["steps"], results, strict=True):
                if res["result"] != "written":
                    continue
                ok = got.get((step["kind"], step["name"])) == step[
                    "backup_sha256"]
                res["read_back"] = "confirmed" if ok else "MISMATCH"
                wrong += not ok
            verified = "confirmed" if not wrong else "MISMATCH"
        except (BackupError, RobotError, SnapshotError, OSError) as e:
            verified = f"NOT VERIFIED: {type(e).__name__}: {e}"

        ok = not failed and verified == "confirmed"
        audit("backup.restore", backup=backup_id, plan=plan["plan_id"],
              approved_by=body.approved_by, reason=body.reason,
              results=results, read_back=verified, ok=ok,
              state_before=before["id"])
        answer = {
            "ok": ok, "backup": backup_id, "results": results,
            "read_back": verified,
            "state_before_restore": before["id"],
            "undo": (f"backup {before['id']} holds what the controller had "
                     f"before this restore and is pinned; restore from it "
                     f"to go back"),
            "approved_by": body.approved_by, "at": time.time(),
            "next": ("check each restored program before running it: "
                     "validate it, and run it slowly the first time"),
        }
        if not ok:
            raise HTTPException(502, answer)
        return answer

    return router
