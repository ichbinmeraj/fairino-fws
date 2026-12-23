"""Release records: what was checked and approved, for which exact bytes.

Before this module a program was a file pushed by hand. The gateway could
lint it, solve its targets and keep versions, and the console could animate
it, but nothing connected those steps and nothing remembered that they had
happened. A program could be edited after its check and run all the same.

A release record is keyed by the program's NAME and the SHA-256 of its
source as it sits on the controller. It holds three checks and one decision:

    lint      the static firmware-legality check (fws/lua_lint.py)
    path      every literal motion target solved backwards through the
              controller's kinematics, against soft limits and the floor
              (fws/pathcheck.py)
    preview   a named person says they watched the 3D preview of this
              version. The gateway cannot watch a screen; it records who did.
    approval  a named person releases this version, optionally with a speed
              cap for it

A record can also carry an ORIGIN. A program written by a model is registered
as `generated` (register_origin). Such a version never runs on advice alone:
it needs every check and an approval whatever the policy says, and the key
that generated it cannot be the key that approves it.

Change one byte and the hash changes, so the record no longer applies and
the program is a draft again. That is the whole mechanism.

WHAT A RELEASE DOES NOT MEAN. Not that the cell is clear, not that the path
between two checked points is free, not that the program does what its
author meant. It means the listed checks ran on these bytes and a named
person accepted the result. It is an operational control. It is not a safety
function.
"""
from __future__ import annotations

import hashlib
import pathlib
import re
import time
from typing import Any

from . import lua_read
from .finite import finite
from .workflow import JsonFile, shared

KEEP_VERSIONS = 20
CHECKS = ("lint", "path", "preview")

_NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?\Z")


class ReleaseError(ValueError):
    """A refusal with a reason the caller can show a person."""


def sha256(source: bytes) -> str:
    return hashlib.sha256(source).hexdigest()


def preview_waypoints(source: str, limit: int = 400) -> list[list[float]]:
    """Literal joint targets of MoveJ/MoveL calls, in file order.

    For the 3D preview only. It reads what is written, so a loop is shown
    once and a computed pose not at all. The text is read as the path check
    reads it (fws/lua_read.py): a move behind a string or a block comment
    is drawn. One written inside either is not, because Lua does not run
    it: a waypoint that is commented out is not part of the path. Nor is a
    waypoint with a joint that is no finite number: `1e400` is infinity to
    Lua and to float(), and there is no such place to draw.
    """
    out: list[list[float]] = []
    for use in lua_read.uses(source, ("MoveJ", "MoveL"), inside_too=False):
        args = use.args or ()
        # Six numbers and something after them, as the calls are written.
        if use.how not in (lua_read.CALL, lua_read.OPEN_CALL) \
                or len(args) < 7 or not all(_NUM.match(a) for a in args[:6]):
            continue
        joints = [float(a) for a in args[:6]]
        if not all(finite(j) for j in joints):
            continue
        out.append(joints)
        if len(out) >= limit:
            break
    return out


def missing(record: dict[str, Any] | None, *,
            require_approval: bool) -> list[str]:
    """What still stands between this version and a release, in words."""
    record = record or {}
    todo = []
    if record.get("revoked"):
        todo.append(f"this version was revoked by {record['revoked']['by']}; "
                    f"it needs a new approval")
    lint = record.get("lint")
    if not lint:
        todo.append("lint has not been run on this version")
    elif not lint.get("ok"):
        todo.append(f"lint found {lint.get('errors', '?')} error(s)")
    path = record.get("path")
    if not path:
        todo.append("the path check has not been run on this version")
    elif path.get("failed"):
        todo.append(f"the path check failed on {path['failed']} target(s)")
    elif not path.get("complete") and not record.get("unchecked_accepted"):
        todo.append(
            f"{path.get('unchecked', '?')} motion call(s) could not be "
            f"checked, and nobody has accepted that for this version")
    if not record.get("preview"):
        todo.append("nobody has confirmed watching the 3D preview")
    if (require_approval or is_generated(record)) \
            and not record.get("approval"):
        todo.append("it has not been approved")
    return todo


def is_generated(record: dict[str, Any] | None) -> bool:
    return ((record or {}).get("origin") or {}).get("kind") == "generated"


def status_of(record: dict[str, Any] | None, *,
              require_approval: bool) -> str:
    if not record:
        return "draft"
    if record.get("revoked"):
        return "revoked"
    todo = missing(record, require_approval=require_approval)
    if not todo:
        return "released"
    if todo == ["it has not been approved"]:
        return "checked"
    return "draft"


class ReleaseStore:
    def __init__(self, path: pathlib.Path) -> None:
        self._file = JsonFile(path, {"version": 1, "programs": {}})

    @property
    def load_error(self) -> str | None:
        return self._file.load_error

    def get(self, name: str, digest: str) -> dict[str, Any] | None:
        with self._file.lock:
            rec = self._file.data["programs"].get(name, {}).get(digest)
            return dict(rec) if rec else None

    def versions(self, name: str) -> list[dict[str, Any]]:
        with self._file.lock:
            recs = self._file.data["programs"].get(name, {})
            return sorted((dict(r) for r in recs.values()),
                          key=lambda r: r.get("updated_at", 0), reverse=True)

    def names(self) -> list[str]:
        with self._file.lock:
            return sorted(self._file.data["programs"])

    def _update(self, name: str, digest: str, **fields: Any) -> dict[str, Any]:
        with self._file.lock:
            recs = self._file.data["programs"].setdefault(name, {})
            rec = recs.setdefault(digest, {"program": name, "sha256": digest,
                                           "created_at": time.time()})
            rec.update(fields)
            rec["updated_at"] = time.time()
            # Keep the newest few versions; an old hash that is no longer on
            # the controller cannot be run and need not be kept for ever.
            if len(recs) > KEEP_VERSIONS:
                for old in sorted(recs, key=lambda d: recs[d]["updated_at"]
                                  )[:-KEEP_VERSIONS]:
                    del recs[old]
            self._file.save()
            return dict(rec)

    def record_checks(self, name: str, digest: str, *, lint: dict[str, Any],
                      path: dict[str, Any], size: int) -> dict[str, Any]:
        # A new check run replaces the old results and clears what was
        # decided on top of them: limits, zones or the firmware table may
        # have changed since.
        return self._update(name, digest, lint=lint, path=path, bytes=size,
                            checked_at=time.time(), approval=None,
                            unchecked_accepted=None)

    def register_origin(self, name: str, digest: str, *, origin: str,
                        ref: str | None = None,
                        key: str | None = None) -> dict[str, Any]:
        """Say where this version came from. origin "generated" marks a
        program written by a model; the mark cannot be removed or changed to
        something milder once set."""
        if origin not in ("generated", "template", "sequence", "manual"):
            raise ReleaseError(f"unknown origin {origin!r}")
        old = (self.get(name, digest) or {}).get("origin") or {}
        if old.get("kind") == "generated" and origin != "generated":
            raise ReleaseError(
                "this version is marked as generated by a model; that mark "
                "stays")
        return self._update(name, digest, origin={
            "kind": origin, "ref": ref, "key": key, "at": time.time()})

    def record_preview(self, name: str, digest: str, *, by: str,
                       key: str | None) -> dict[str, Any]:
        self._need(name, digest)
        return self._update(name, digest, preview={
            "by": by, "key": key, "at": time.time()})

    def approve(self, name: str, digest: str, *, by: str, key: str | None,
                note: str, speed_cap_pct: float | None,
                accept_unchecked: bool) -> dict[str, Any]:
        rec = self._need(name, digest)
        origin = rec.get("origin") or {}
        if is_generated(rec) and origin.get("key") and origin["key"] == key:
            raise ReleaseError(
                "this version was generated with the same API key that is "
                "trying to approve it. A person with their own key approves "
                "a generated program.")
        fields: dict[str, Any] = {}
        path = rec.get("path") or {}
        if accept_unchecked and not path.get("complete"):
            if not note.strip():
                raise ReleaseError(
                    "accepting motion calls the path check could not solve "
                    "needs a note saying why that is acceptable")
            fields["unchecked_accepted"] = {
                "by": by, "at": time.time(), "note": note,
                "unchecked": path.get("unchecked")}
        todo = missing({**rec, **fields, "approval": {"by": by}},
                       require_approval=True)
        if todo:
            raise ReleaseError(
                "cannot approve this version yet: " + "; ".join(todo))
        fields["approval"] = {"by": by, "key": key, "at": time.time(),
                              "note": note, "speed_cap_pct": speed_cap_pct}
        fields["revoked"] = None
        return self._update(name, digest, **fields)

    def revoke(self, name: str, digest: str, *, by: str,
               reason: str) -> dict[str, Any]:
        self._need(name, digest)
        return self._update(name, digest, approval=None, revoked={
            "by": by, "at": time.time(), "reason": reason})

    def _need(self, name: str, digest: str) -> dict[str, Any]:
        rec = self.get(name, digest)
        if rec is None or not rec.get("lint"):
            raise ReleaseError(
                f"{name} has no check results for this version "
                f"({digest[:12]}); run the checks first")
        return rec


def store(data_dir: str | pathlib.Path) -> ReleaseStore:
    return shared(data_dir, "releases.json", ReleaseStore)


def register_origin(data_dir: str | pathlib.Path, name: str, digest: str, *,
                    origin: str, ref: str | None = None,
                    key: str | None = None) -> dict[str, Any]:
    """For other routers: mark where an uploaded version came from."""
    return store(data_dir).register_origin(name, digest, origin=origin,
                                           ref=ref, key=key)
