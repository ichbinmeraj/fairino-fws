"""The release flow for programs, and the workflow policy.

    GET  /api/v1/workflow/policy                    the policy
    PUT  /api/v1/workflow/policy                    change it (lease, reason)

    GET  /api/v1/release/programs                   programs with a record
    GET  /api/v1/release/programs/{name}            status of the version on
                                                    the controller now
    POST /api/v1/release/programs/{name}/check      run lint and path check
    POST /api/v1/release/programs/{name}/preview    "I watched the preview"
    POST /api/v1/release/programs/{name}/approve    release this version
    POST /api/v1/release/programs/{name}/revoke     withdraw the approval

Every step names the SHA-256 it applies to, and the server compares it with
what is on the controller at that moment. Approving bytes that changed while
you were reading them is refused, not silently accepted.

The run gate at the bottom is what `POST /execution/run` asks before it
starts a program (fws/programs_api.RUN_GATES). In "advise" mode it reports and
lets the run go ahead; in "enforce" mode an unreleased version does not start.
See fws/release.py for what a release means and does not mean.
"""
from __future__ import annotations

import time
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import Field

from . import programs_api, release, workflow
from .access import full_access
from .control import LeaseRefused
from .driver import RobotError
from .files import TransferError, download_lua
from .finite_model import FiniteModel
from .lua_lint import counts_checked_against, fatal, lint_text
from .protocol.lua_firmware import LUA_FIRMWARE
from .sequences import normalise_firmware

PREFIX = "/api/v1"


class PolicyBody(FiniteModel):
    release_mode: Literal["advise", "enforce"] | None = None
    require_approval: bool | None = None
    goto_enabled: bool | None = None
    goto_max_speed_pct: float | None = Field(default=None, gt=0, le=100)
    home_pose: str | None = Field(
        default=None, description="pose name; an empty string clears it")
    approvers: list[str] | None = Field(
        default=None,
        description="API key labels that may approve a release; an empty "
                    "list lets any caller approve")
    by: str = Field(min_length=2, max_length=80,
                    description="who is changing the policy")
    reason: str = Field(min_length=5, max_length=500)
    confirm: bool = False


class ShaBody(FiniteModel):
    sha256: str = Field(min_length=64, max_length=64,
                        description="the version this applies to")
    by: str = Field(min_length=2, max_length=80)


class ApproveBody(ShaBody):
    note: str = Field(default="", max_length=500)
    speed_cap_pct: float | None = Field(
        default=None, gt=0, le=100,
        description="highest speed override this version was approved for")
    accept_unchecked: bool = Field(
        default=False,
        description="release although some motion calls could not be solved "
                    "by the path check; needs a note")


class RevokeBody(ShaBody):
    reason: str = Field(min_length=5, max_length=500)


def build(get_driver, get_settings, get_control, audit) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["release"])

    def data_dir():
        return get_settings().server.data_dir

    def _policy() -> workflow.Policy:
        return workflow.policy(data_dir())

    def _store() -> release.ReleaseStore:
        return release.store(data_dir())

    def _gate(domain: str, token: str | None) -> None:
        try:
            get_control().gate(domain, token)
        except LeaseRefused as e:
            raise HTTPException(e.status, str(e)) from e

    def _key(request: Request) -> str | None:
        return getattr(request.state, "api_key_label", None)

    def _name(name: str) -> str:
        if "/" in name or "\\" in name or ".." in name \
                or not name.endswith(".lua") or len(name) > 100:
            raise HTTPException(422, "program name must be a plain .lua name")
        return name

    def _source(name: str) -> bytes:
        try:
            return download_lua(get_driver(), name)
        except (TransferError, RobotError) as e:
            raise HTTPException(502, (
                f"{name} could not be read back from the controller ({e}). "
                f"A release is about the bytes on the controller, so nothing "
                f"can be decided without them.")) from e

    def _current(name: str, expect: str) -> str:
        digest = release.sha256(_source(name))
        if digest != expect:
            raise HTTPException(409, (
                f"{name} on the controller is version {digest[:12]}, not "
                f"{expect[:12]}: it changed since you looked. Reload and "
                f"check the new version."))
        return digest

    def _view(name: str, digest: str) -> dict[str, Any]:
        pol = _policy().get()
        rec = _store().get(name, digest)
        need = pol["require_approval"]
        todo = release.missing(rec, require_approval=need)
        return {
            "program": name,
            "sha256": digest,
            "status": release.status_of(rec, require_approval=need),
            "released": not todo,
            "missing": todo,
            "generated": release.is_generated(rec),
            "record": rec,
            "policy": {"release_mode": pol["release_mode"],
                       "require_approval": need},
        }

    # -------------------------------------------------------------- policy
    @router.get("/workflow/policy")
    def get_policy():
        p = _policy()
        return {**p.get(), "recent_changes": p.history()}

    @router.put("/workflow/policy")
    def put_policy(body: PolicyBody, request: Request,
                   x_fws_control_token: str | None = Header(default=None)):
        """Change the workflow policy.

        These switches decide whether an unchecked program may start and
        whether the gateway may send an absolute move, so a change needs the
        config lease, confirm=true, a name and a reason, and is written to
        the audit trail and to the policy file itself.
        """
        _gate("config", x_fws_control_token)
        if not (body.confirm or full_access()):
            raise HTTPException(400, (
                "this changes what the gateway will let a robot do. Resend "
                "with confirm=true"))
        changes = body.model_dump(
            exclude={"by", "reason", "confirm"}, exclude_none=True)
        try:
            new = _policy().update(changes, by=body.by, reason=body.reason,
                                   at=time.time())
        except workflow.PolicyError as e:
            raise HTTPException(422, str(e)) from e
        audit("workflow.policy", by=body.by, key=_key(request),
              reason=body.reason, changes=changes)
        return new

    # ------------------------------------------------------------- release
    @router.get("/release/programs")
    def list_releases():
        """Programs that have a release record, newest version first.

        This lists records, not the controller's directory: a program that
        was never checked is not here.
        """
        need = _policy().get()["require_approval"]
        out = []
        for name in _store().names():
            versions = _store().versions(name)
            out.append({
                "program": name,
                "versions": [{
                    "sha256": v["sha256"],
                    "status": release.status_of(v, require_approval=need),
                    "updated_at": v.get("updated_at"),
                    "approved_by": (v.get("approval") or {}).get("by"),
                } for v in versions]})
        return {"programs": out, "policy": _policy().get()}

    @router.get("/release/programs/{name}")
    def get_release(name: str):
        """The release status of the version on the controller right now."""
        name = _name(name)
        src = _source(name)
        view = _view(name, release.sha256(src))
        view["bytes"] = len(src)
        view["preview_waypoints"] = release.preview_waypoints(
            src.decode("utf-8", "replace"))
        return view

    @router.post("/release/programs/{name}/check")
    def check(name: str,
              x_fws_control_token: str | None = Header(default=None)):
        """Run lint and the path check on the controller's copy and record
        the result for that exact version. Sends no motion."""
        _gate("program", x_fws_control_token)
        name = _name(name)
        src = _source(name)
        digest = release.sha256(src)
        text = src.decode("utf-8", "replace")

        fw = None
        try:
            fw = normalise_firmware(get_driver().version().software)
        except (RobotError, ValueError, TypeError):
            fw = None
        table = LUA_FIRMWARE.get(fw or "")
        known = ({n: e.documented_arity for n, e in table.items() if e.present}
                 if table else None)
        findings = lint_text(text, known, firmware=fw)
        problems = fatal(findings)
        lint = {
            "ok": not problems,
            "errors": len(problems),
            "warnings": len(findings) - len(problems),
            "firmware": fw,
            "argument_counts": counts_checked_against(fw),
            "function_table": "measured" if table else (
                "not measured on this firmware: unknown function names were "
                "not flagged"),
            "findings": [{"line": f.line, "severity": f.severity,
                          "rule": f.rule, "detail": f.detail}
                         for f in findings[:100]],
        }

        check_path = programs_api.HOOKS["check_path"]
        report = check_path(name)
        # The path check read the file again. If it changed in between, the
        # two results describe different programs.
        if release.sha256(_source(name)) != digest:
            raise HTTPException(409, (
                f"{name} changed on the controller while it was being "
                f"checked; run the check again"))
        path = {k: report[k] for k in (
            "motion_calls_found", "checked", "passed", "failed", "unchecked",
            "complete", "safe_to_run", "verdict", "failures",
            "unchecked_detail", "opening_transit", "written_not_run")}

        _store().record_checks(name, digest, lint=lint, path=path,
                               size=len(src))
        audit("release.check", program=name, sha256=digest,
              lint_ok=lint["ok"], path_failed=path["failed"],
              path_unchecked=path["unchecked"])
        view = _view(name, digest)
        view["preview_waypoints"] = release.preview_waypoints(text)
        return view

    @router.post("/release/programs/{name}/preview")
    def preview(name: str, body: ShaBody, request: Request,
                x_fws_control_token: str | None = Header(default=None)):
        """Record that a named person watched the 3D preview of this version.

        The gateway cannot see a screen. This is a statement by a person, kept
        with their name, and it is worth exactly as much as that.
        """
        _gate("program", x_fws_control_token)
        name = _name(name)
        digest = _current(name, body.sha256)
        try:
            _store().record_preview(name, digest, by=body.by,
                                    key=_key(request))
        except release.ReleaseError as e:
            raise HTTPException(409, str(e)) from e
        audit("release.preview", program=name, sha256=digest, by=body.by)
        return _view(name, digest)

    @router.post("/release/programs/{name}/approve")
    def approve(name: str, body: ApproveBody, request: Request,
                x_fws_control_token: str | None = Header(default=None)):
        """Release this version. Refused until lint, path check and preview
        are done for these exact bytes."""
        _gate("program", x_fws_control_token)
        name = _name(name)
        approvers = _policy().get()["approvers"]
        if approvers and _key(request) not in approvers \
                and not full_access():
            raise HTTPException(403, (
                "this API key may not approve a release. The workflow policy "
                "lists the keys that may (approvers)."))
        digest = _current(name, body.sha256)
        try:
            _store().approve(name, digest, by=body.by, key=_key(request),
                             note=body.note, speed_cap_pct=body.speed_cap_pct,
                             accept_unchecked=body.accept_unchecked)
        except release.ReleaseError as e:
            raise HTTPException(409, str(e)) from e
        audit("release.approve", program=name, sha256=digest, by=body.by,
              key=_key(request), note=body.note,
              speed_cap_pct=body.speed_cap_pct,
              accept_unchecked=body.accept_unchecked)
        return _view(name, digest)

    @router.post("/release/programs/{name}/revoke")
    def revoke(name: str, body: RevokeBody, request: Request):
        """Withdraw a release. Needs no lease, like a stop: taking a program
        out of use must never wait for someone else to let go."""
        name = _name(name)
        try:
            _store().revoke(name, body.sha256, by=body.by, reason=body.reason)
        except release.ReleaseError as e:
            raise HTTPException(404, str(e)) from e
        audit("release.revoke", program=name, sha256=body.sha256, by=body.by,
              key=_key(request), reason=body.reason)
        return _view(name, body.sha256)

    # ------------------------------------------------------------ run gate
    def run_gate(name: str) -> dict[str, Any]:
        """Asked by /execution/run and /programs/{name}/select before a
        start. Returns what goes into the audit line and the answer."""
        pol = _policy().get()
        enforce = pol["release_mode"] == "enforce" and not full_access()
        try:
            digest = release.sha256(download_lua(get_driver(), name))
        except (TransferError, RobotError) as e:
            if enforce:
                raise HTTPException(409, (
                    f"{name} was NOT started: its source could not be read "
                    f"back to compare with the release record ({e})")) from e
            return {"release": {"status": "unknown", "mode": "advise",
                                "note": f"source not readable: {e}"}}
        rec = _store().get(name, digest)
        todo = release.missing(rec, require_approval=pol["require_approval"])
        if release.is_generated(rec) and not full_access():
            # A program written by a model never runs on advice alone.
            enforce = True
        info: dict[str, Any] = {
            "status": release.status_of(
                rec, require_approval=pol["require_approval"]),
            "mode": pol["release_mode"],
            "sha256": digest,
            "generated": release.is_generated(rec),
        }
        approval = (rec or {}).get("approval") or {}
        if approval:
            info["approved_by"] = approval.get("by")
            info["speed_cap_pct"] = approval.get("speed_cap_pct")
        if todo:
            info["missing"] = todo
            if enforce:
                raise HTTPException(409, {
                    "message": (f"{name} was NOT started: this version "
                                f"({digest[:12]}) is not released"),
                    "missing": todo,
                    "next": (f"POST /api/v1/release/programs/{name}/check, "
                             f"then preview and approve"),
                })
        return {"release": info}

    # One gate per process: create_app() can be called again in tests, and a
    # second registration would run the check twice.
    programs_api.RUN_GATES[:] = [g for g in programs_api.RUN_GATES
                                 if getattr(g, "_fws_release", False) is False]
    run_gate._fws_release = True          # type: ignore[attr-defined]
    programs_api.RUN_GATES.append(run_gate)

    return router
