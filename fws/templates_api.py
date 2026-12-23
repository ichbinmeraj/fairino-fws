"""Program templates: one checked program per job type, filled in by a form.

    GET  /api/v1/templates                        the templates and their fields
    GET  /api/v1/templates/{template_id}          one template
    POST /api/v1/templates/{template_id}/build    form values in; plan, checks, Lua
    POST /api/v1/templates/plan/build             a plan in; the same checks
    POST /api/v1/templates/{template_id}/deploy   build again here, then upload
    GET  /api/v1/templates/builds                 what was deployed, newest first

`build` uploads nothing and is open to any reader: it asks the controller for
inverse kinematics, soft limits and the active tool, and sends no motion and
no output. `deploy` never takes program text from the caller. It builds from
the form values again on the gateway, refuses if any check failed, and only
then uploads, under the program lease. Nothing here runs a program: that is
POST /api/v1/execution/run, with its own gate.
"""
from __future__ import annotations

import contextlib
import json
import pathlib
import threading
import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import Field

from . import heartbeat
from .control import LeaseRefused
from .driver import RobotError
from .files import TransferError, upload_lua
from .finite_model import FiniteModel
from .programs_api import MAX_PROGRAM_BYTES, PROGRAM_STATE, program_index
from .templates import (
    Context,
    TemplateError,
    build,
    build_plan,
    get_template,
    list_templates,
)

PREFIX = "/api/v1"
BUILD_LOG = "template_builds.jsonl"
_LOG_LOCK = threading.Lock()


class BuildBody(FiniteModel):
    params: dict[str, Any] = Field(
        description="field values, by field name. A pose is the name of a "
                    "stored pose or {\"tcp\": [x, y, z, rx, ry, rz]}")
    dry_run: bool = Field(
        default=False,
        description="write the program with process outputs (spray, sander, "
                    "blast, dispense) not switched and every move capped at "
                    "10 percent speed")


class PlanBody(FiniteModel):
    steps: list[dict[str, Any]] = Field(
        description="move_j, move_l, set_do, wait_ms, wait_di, repeat and "
                    "comment steps")
    tool: int = Field(default=0, ge=0, le=14)
    wobj: int = Field(default=0, ge=0, le=14)
    dry_run: bool = Field(default=False)
    title: str = Field(default="plan", max_length=80)


class DeployBody(BuildBody):
    name: str = Field(description="program name on the controller, ending "
                                  "in .lua")
    overwrite: bool = Field(default=False)
    accept_warnings: bool = Field(
        default=False,
        description="required when the build has warnings: a person has "
                    "read them")


def _safe_name(name: str) -> str:
    if "/" in name or "\\" in name or ".." in name:
        raise HTTPException(422, "program name must not contain a path")
    if not name.endswith(".lua") or not name[:-4] or len(name) > 100:
        raise HTTPException(422, "program name must end in .lua")
    if not all(c.isalnum() or c in "_-." for c in name):
        raise HTTPException(422, "program name: letters, digits, dash, "
                                 "underscore and dot only")
    return name


def read_builds(data_dir: pathlib.Path, limit: int = 50) -> list[dict]:
    path = pathlib.Path(data_dir) / BUILD_LOG
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines[-limit:]):
        with contextlib.suppress(ValueError):
            out.append(json.loads(line))
    return out


def build_router(get_driver, get_settings, get_poses, get_control,
                 audit) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["templates"])

    def _ctx() -> Context:
        return Context(driver=get_driver(), settings=get_settings(),
                       poses=get_poses())

    def _template(template_id: str):
        try:
            return get_template(template_id)
        except TemplateError as e:
            raise HTTPException(404, str(e)) from e

    @router.get("/templates")
    def templates():
        s = get_settings()
        return {
            "templates": list_templates(),
            "straight_moves_enabled": bool(s.features.enable_movel),
            "safe_outputs": [
                {"kind": o.kind, "index": o.index,
                 "safe_value": o.safe_value, "name": o.name}
                for o in s.safety.safe_outputs],
            "plan_ops": ["move_j", "move_l", "set_do", "wait_ms", "wait_di",
                         "repeat", "comment"],
            "note": ("Fill a template with POST /templates/{template_id}/build. "
                     "Building sends no motion and uploads nothing."),
        }

    @router.get("/templates/builds")
    def builds(limit: int = 50):
        """Programs deployed from a template: form values, recipe and the
        hash of the exact text, newest first."""
        return {"builds": read_builds(get_settings().server.data_dir,
                                      max(1, min(limit, 500)))}

    @router.post("/templates/plan/build")
    def build_a_plan(body: PlanBody):
        """Check a plan that did not come from a template, and write its
        Lua if nothing blocks. The same checks as a template build."""
        return build_plan(body.steps, _ctx(), tool=body.tool, wobj=body.wobj,
                          dry_run=body.dry_run, title=body.title)

    @router.get("/templates/{template_id}")
    def template(template_id: str):
        return _template(template_id).describe()

    @router.post("/templates/{template_id}/build")
    def build_one(template_id: str, body: BuildBody):
        """Fill a template and check the result. Nothing is uploaded and
        nothing moves. `lua` is null while any check fails."""
        _template(template_id)
        return build(template_id, body.params, _ctx(), dry_run=body.dry_run)

    @router.post("/templates/{template_id}/deploy")
    def deploy(template_id: str, body: DeployBody,
               x_fws_control_token: str | None = Header(default=None)):
        """Build from the form values again, here, and upload the result.

        The program text is never taken from the caller, so what lands on
        the controller is what the checks saw. Uploading does not load or
        run anything.
        """
        _template(template_id)
        try:
            get_control().gate("program", x_fws_control_token)
        except LeaseRefused as e:
            raise HTTPException(e.status, str(e)) from e
        name = _safe_name(body.name)
        settings = get_settings()
        index = program_index(settings.server.data_dir)
        if not body.overwrite and any(p["name"] == name
                                      for p in index.all()):
            raise HTTPException(409, (
                f"{name} already exists in this gateway's index; resend "
                f"with overwrite=true"))

        result = build(template_id, body.params, _ctx(),
                       dry_run=body.dry_run)
        if not result["ok"]:
            raise HTTPException(422, {
                "message": (f"{name} was NOT uploaded: {result['errors']} "
                            f"check(s) failed"),
                "checks": [c for c in result["checks"] if not c["ok"]],
            })
        if result["warnings"] and not body.accept_warnings:
            raise HTTPException(409, {
                "message": (f"{name} was NOT uploaded: the build has "
                            f"{result['warnings']} warning(s). Read them, "
                            f"then resend with accept_warnings=true"),
                "checks": [c for c in result["checks"] if not c["ok"]],
            })
        source = result["lua"].encode()
        if len(source) > MAX_PROGRAM_BYTES:        # pragma: no cover - guard
            raise HTTPException(413, "program too large")

        # Same rule as PUT /programs/{name}: an upload into a live program
        # stops it mid-move on v3.8.5.1.
        d = get_driver()
        code = None
        with contextlib.suppress(RobotError, IndexError, TypeError):
            r = d._call("GetProgramState")
            code = r[1] if isinstance(r, list) and r[0] == 0 else None
        if code in (2, 3):
            raise HTTPException(409, (
                f"a program is {PROGRAM_STATE.get(code, 'active')} on the "
                f"controller; stop it before uploading {name}"))
        try:
            info = upload_lua(d, name, heartbeat.wrap(source))
        except (TransferError, RobotError) as e:
            raise HTTPException(502, f"{name} was not uploaded: {e}") from e

        index.record(name, bytes=info["bytes"], md5=info["md5"],
                     template=template_id, sha256=result["sha256"])
        entry = {"at": time.time(), "name": name, **result["record"],
                 "facts": result["facts"],
                 "warnings": [c["text"] for c in result["checks"]
                              if not c["ok"]]}
        with _LOG_LOCK, contextlib.suppress(OSError):
            path = pathlib.Path(settings.server.data_dir) / BUILD_LOG
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a") as fh:
                fh.write(json.dumps(entry, default=str) + "\n")
        audit("template.deploy", name=name, template=template_id,
              sha256=result["sha256"], dry_run=body.dry_run,
              warnings=result["warnings"])
        return {
            "uploaded": name, "bytes": info["bytes"],
            "sha256": result["sha256"], "dry_run": body.dry_run,
            "checks": result["checks"], "facts": result["facts"],
            "before_first_run": result["before_first_run"],
            "next": ("Nothing was loaded or run. Load it with POST "
                     "/api/v1/programs/{name}/load and start it with POST "
                     "/api/v1/execution/run, cell clear, a person at the "
                     "stop button."),
        }

    return router
