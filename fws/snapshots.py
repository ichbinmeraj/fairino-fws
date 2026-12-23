"""Backups you can find again, compare, and put back.

WHY. `GET /backup/{kind}` hands one archive to whoever asks and keeps
nothing. So a backup existed only if somebody remembered to take it and knew
where they saved it, nothing said whether last month's copy differed from
today's, and the only restore was "upload a file you hope is the right one".
A dead controller or SD card should cost an afternoon, not the taught
programs.

WHAT. A snapshot is a directory under server.data_dir/backups/:

    <id>/manifest.json                 what it is, hashes of everything
    <id>/controller/fr_user_data.tar.gz    programs, point tables, user files
    <id>/controller/alldatasource.tar.gz   the controller's configuration
    <id>/gateway/*.json                the gateway's own poses and indexes

Taking one only READS the controller: the same two prepare-and-download
calls `GET /backup/{kind}` has always made. Nothing is written to it.

The archives are opened and every file inside is hashed. Two things follow.
The manifest lists each program and point table with its own sha256, so
"what changed since Tuesday" is a comparison of two small JSON files. And an
unchanged controller is recognised as unchanged even though the archive
bytes differ on every download (tar and gzip stamp the time): no new copy is
stored, the existing snapshot is marked verified again. A year of nightly
backups of a cell nobody edited is one snapshot and 365 verifications.

RESTORE is deliberately narrow and slow. Only Lua programs and point tables
go back, through the same transfer paths the gateway already proves by
reading back; the archives themselves are never pushed to the controller,
because on upload those file types mean firmware. A restore is two calls: a
plan that shows exactly what would be overwritten, and an apply that needs
the plan, a one-time approval code that is written only on the gateway host,
the name of who approved it and why. A fresh snapshot is taken first, so the
state being overwritten is itself recoverable.

None of this is a safety function, and a restore changes what the arm will
do the next time a program runs. Check the restored program before running
it.
"""
from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import hmac
import io
import json
import os
import pathlib
import secrets
import shutil
import tarfile
import threading
import time
from collections.abc import Callable
from typing import Any

from .files_listing import POINT_TABLE_DIR, USER_DIR

FORMAT = 1

# kind -> where it is kept inside a snapshot
BUNDLES = {
    "userdata": "controller/fr_user_data.tar.gz",
    "datasource": "controller/alldatasource.tar.gz",
}

# Left out of the "did anything change" hash: files the controller rewrites
# on its own. What is inside these archives differs by firmware and is not
# documented, so this list is a starting point -- `tree` in the manifest
# shows every member, and [backup] ignore_changes_in overrides it.
DEFAULT_VOLATILE = ("*.log", "*/log/*", "*/logs/*", "*.tmp")

PLAN_TTL_S = 600.0
RETRY_PAUSE_S = 1.0
PLAN_MAX_TRIES = 3

_ID_CHARS = set("0123456789-abcdefghijklmnopqrstuvwxyz")


class SnapshotError(RuntimeError):
    pass


class Busy(SnapshotError):
    """A snapshot or restore is already running."""


class NotFound(SnapshotError):
    pass


class Refused(SnapshotError):
    """A restore step that was refused, with the reason to show."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_tree(blob: bytes) -> list[dict[str, Any]]:
    """Every regular file in a tar.gz, with its own hash."""
    out = []
    with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
        for m in tar.getmembers():
            if not m.isfile():
                continue
            fh = tar.extractfile(m)
            body = fh.read() if fh is not None else b""
            out.append({"path": m.name, "bytes": len(body),
                        "sha256": sha256(body)})
    return sorted(out, key=lambda e: e["path"])


def read_member(blob: bytes, path: str) -> bytes:
    with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
        try:
            fh = tar.extractfile(tar.getmember(path))
        except KeyError as e:
            raise NotFound(f"{path} is not in the archive") from e
        if fh is None:
            raise NotFound(f"{path} is not a file")
        return fh.read()


def classify(tree: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The restorable things in a user-data tree: top-level programs and
    point tables. A program's own history directory is not listed -- it is
    in the archive, and it is the pendant's business."""
    programs, tables = [], []
    for e in tree:
        p = e["path"]
        if p.startswith(USER_DIR) and p.endswith(".lua"):
            name = p[len(USER_DIR):]
            if "/" not in name:
                programs.append({"name": name, "bytes": e["bytes"],
                                 "sha256": e["sha256"], "path": p})
        elif p.startswith(POINT_TABLE_DIR) and p.endswith(".db"):
            name = p[len(POINT_TABLE_DIR):]
            if "/" not in name:
                tables.append({"name": name, "bytes": e["bytes"],
                               "sha256": e["sha256"], "path": p})
    return {"programs": programs, "point_tables": tables}


def content_hash(trees: dict[str, list[dict[str, Any]]],
                 volatile: tuple[str, ...]) -> str:
    """One hash over what the controller holds, ignoring archive framing
    and the files it rewrites by itself."""
    h = hashlib.sha256()
    for kind in sorted(trees):
        for e in trees[kind]:
            if any(fnmatch.fnmatch(e["path"], g) for g in volatile):
                continue
            h.update(f"{kind}\0{e['path']}\0{e['sha256']}\n".encode())
    return h.hexdigest()


def diff(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """What differs between two manifests, by file."""
    def index(m: dict[str, Any]) -> dict[str, str]:
        return {f"{k}:{e['path']}": e["sha256"]
                for k, tree in (m.get("tree") or {}).items() for e in tree}
    a, b = index(old), index(new)
    return {
        "from": old["id"], "to": new["id"],
        "same": old.get("content_hash") == new.get("content_hash"),
        "added": sorted(k for k in b if k not in a),
        "removed": sorted(k for k in a if k not in b),
        "changed": sorted(k for k in b if k in a and a[k] != b[k]),
    }


class SnapshotStore:
    def __init__(self, data_dir: pathlib.Path | str, *, keep: int = 30,
                 volatile: tuple[str, ...] = DEFAULT_VOLATILE) -> None:
        self.dir = pathlib.Path(data_dir) / "backups"
        self.keep = keep
        self.volatile = tuple(volatile)
        self._busy = threading.Lock()
        self._plans: dict[str, dict[str, Any]] = {}
        self._plan_lock = threading.Lock()

    # -- reading -----------------------------------------------------------
    def _path(self, snap_id: str) -> pathlib.Path:
        if not snap_id or set(snap_id) - _ID_CHARS or len(snap_id) > 40:
            raise NotFound(f"no backup {snap_id!r}")
        p = self.dir / snap_id
        if not (p / "manifest.json").is_file():
            raise NotFound(f"no backup {snap_id!r}")
        return p

    def manifest(self, snap_id: str) -> dict[str, Any]:
        try:
            return json.loads((self._path(snap_id) / "manifest.json")
                              .read_text())
        except (OSError, ValueError) as e:
            raise SnapshotError(f"backup {snap_id} is unreadable: {e}") from e

    def ids(self) -> list[str]:
        """Oldest first. The id is a UTC timestamp, so name order is time
        order."""
        if not self.dir.is_dir():
            return []
        return sorted(p.name for p in self.dir.iterdir()
                      if (p / "manifest.json").is_file())

    def list(self) -> list[dict[str, Any]]:
        out = []
        for snap_id in reversed(self.ids()):
            try:
                m = self.manifest(snap_id)
            except SnapshotError as e:
                out.append({"id": snap_id, "unreadable": str(e)})
                continue
            out.append({k: m.get(k) for k in (
                "id", "taken_at", "reason", "actor", "complete", "missing",
                "content_hash", "bytes", "pinned", "last_verified_at",
                "verified_count", "controller")}
                | {"programs": len(m.get("programs") or []),
                   "point_tables": len(m.get("point_tables") or [])})
        return out

    def latest(self, complete_only: bool = True) -> dict[str, Any] | None:
        for snap_id in reversed(self.ids()):
            with contextlib.suppress(SnapshotError):
                m = self.manifest(snap_id)
                if m.get("complete") or not complete_only:
                    return m
        return None

    def file(self, snap_id: str, rel: str) -> pathlib.Path:
        """A stored file, only if the manifest lists it: the name comes from
        a URL."""
        m = self.manifest(snap_id)
        if rel not in {f["path"] for f in m["files"]}:
            raise NotFound(f"backup {snap_id} has no file {rel!r}")
        return self._path(snap_id) / rel

    def verify(self, snap_id: str) -> dict[str, Any]:
        """Re-hash what is on disk against the manifest. A backup that rots
        on an SD card is found here, not on the day it is needed."""
        m = self.manifest(snap_id)
        base = self._path(snap_id)
        bad = []
        for f in m["files"]:
            try:
                got = sha256((base / f["path"]).read_bytes())
            except OSError as e:
                bad.append({"path": f["path"], "problem": f"unreadable: {e}"})
                continue
            if got != f["sha256"]:
                bad.append({"path": f["path"], "problem": "hash differs",
                            "expected": f["sha256"], "found": got})
        return {"id": snap_id, "files": len(m["files"]), "intact": not bad,
                "problems": bad}

    # -- status ------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        try:
            return json.loads((self.dir / "status.json").read_text())
        except (OSError, ValueError):
            return {}

    def _set_status(self, **fields: Any) -> None:
        with contextlib.suppress(OSError):
            self.dir.mkdir(parents=True, exist_ok=True)
            cur = self.status()
            cur.update(fields)
            self._write_json(self.dir / "status.json", cur)

    @staticmethod
    def _write_json(path: pathlib.Path, doc: Any) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(doc, indent=1, default=str))
        os.replace(tmp, path)

    # -- taking ------------------------------------------------------------
    def take(self, fetch: Callable[[str], bytes], *, reason: str,
             actor: str = "gateway",
             controller: dict[str, Any] | None = None,
             gateway_files: dict[str, bytes] | None = None,
             pinned: bool = False, force: bool = False) -> dict[str, Any]:
        """Read the controller and keep the result.

        `fetch(kind)` returns one archive or raises. A kind the controller
        will not produce does not fail the snapshot: it is stored without
        it, marked incomplete, and says why -- a firmware that lacks one of
        the two bundles should still get the other backed up.
        """
        if not self._busy.acquire(blocking=False):
            raise Busy("a backup or restore is already running")
        try:
            return self._take(fetch, reason, actor, controller or {},
                              gateway_files or {}, pinned, force)
        finally:
            self._busy.release()

    def _take(self, fetch, reason, actor, controller, gateway_files,
              pinned, force) -> dict[str, Any]:
        now = time.time()
        # A backup that is tried ends a run of passes the schedule skipped.
        self._set_status(last_attempt_at=now, skipped=None)
        blobs: dict[str, bytes] = {}
        trees: dict[str, list[dict[str, Any]]] = {}
        missing = []
        for kind in BUNDLES:
            # One more try before a bundle is called missing: a transfer
            # that collides with someone else's, or a port slow to open, is
            # not a firmware that lacks the bundle.
            for attempt in (1, 2):
                try:
                    blob = fetch(kind)
                    trees[kind] = read_tree(blob)
                    blobs[kind] = blob
                    break
                except Exception as e:
                    if attempt == 1:
                        time.sleep(RETRY_PAUSE_S)
                        continue
                    missing.append({"what": kind, "tries": 2,
                                    "why": f"{type(e).__name__}: {e}"[:300]})
        if not blobs:
            why = "; ".join(f"{m['what']}: {m['why']}" for m in missing)
            self._set_status(last_error=why, last_error_at=now)
            raise SnapshotError(
                f"the controller produced no backup at all ({why})")

        chash = content_hash(trees, self.volatile)
        complete = not missing
        prev = self.latest()
        if (complete and prev is not None and not force and not pinned
                and prev.get("content_hash") == chash):
            prev["last_verified_at"] = now
            prev["verified_count"] = int(prev.get("verified_count") or 0) + 1
            self._write_json(self.dir / prev["id"] / "manifest.json", prev)
            self._set_status(last_ok_at=now, last_error=None,
                             last_result="unchanged", last_id=prev["id"])
            return {"stored": False, "unchanged": True, "id": prev["id"],
                    "manifest": prev}

        snap_id = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now))
        n = 0
        while (self.dir / snap_id).exists():      # two in the same second
            n += 1
            snap_id = (time.strftime("%Y%m%d-%H%M%S", time.gmtime(now))
                       + f"-{n}")
        tmp = self.dir / f".{snap_id}.partial"
        files = []
        try:
            for kind, blob in blobs.items():
                self._store(tmp, BUNDLES[kind], blob, files)
            for name, body in sorted(gateway_files.items()):
                self._store(tmp, f"gateway/{name}", body, files)
            found = classify(trees.get("userdata", []))
            manifest = {
                "format": FORMAT, "id": snap_id, "taken_at": now,
                "reason": reason, "actor": actor, "controller": controller,
                "complete": complete, "missing": missing,
                "content_hash": chash,
                "ignored_for_changes": list(self.volatile),
                "bytes": sum(f["bytes"] for f in files),
                "files": files, "tree": trees,
                "programs": found["programs"],
                "point_tables": found["point_tables"],
                "pinned": pinned,
                "last_verified_at": now, "verified_count": 1,
                "changes_since_previous": None,
            }
            if prev is not None:
                d = diff(prev, manifest)
                manifest["changes_since_previous"] = {
                    k: d[k] for k in ("from", "added", "removed", "changed")}
            self._write_json(tmp / "manifest.json", manifest)
            os.replace(tmp, self.dir / snap_id)
        except OSError as e:
            shutil.rmtree(tmp, ignore_errors=True)
            self._set_status(last_error=f"could not store: {e}",
                             last_error_at=now)
            raise SnapshotError(f"could not store the backup: {e}") from e
        self._set_status(
            last_ok_at=now if complete else self.status().get("last_ok_at"),
            last_error=None if complete else "incomplete: " + "; ".join(
                f"{m['what']}: {m['why']}" for m in missing),
            last_result="stored" if complete else "stored incomplete",
            last_id=snap_id)
        self.prune()
        return {"stored": True, "unchanged": False, "id": snap_id,
                "manifest": manifest}

    @staticmethod
    def _store(base: pathlib.Path, rel: str, body: bytes,
               files: list[dict[str, Any]]) -> None:
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        files.append({"path": rel, "bytes": len(body),
                      "sha256": sha256(body)})

    def prune(self) -> list[str]:
        """Drop the oldest snapshots past `keep`. Pinned ones (taken before
        a restore, or pinned by hand) are never dropped and do not count."""
        loose = []
        for snap_id in self.ids():
            with contextlib.suppress(SnapshotError):
                if not self.manifest(snap_id).get("pinned"):
                    loose.append(snap_id)
        gone = loose[:-self.keep] if len(loose) > self.keep else []
        for snap_id in gone:
            shutil.rmtree(self.dir / snap_id, ignore_errors=True)
        return gone

    def pin(self, snap_id: str, pinned: bool) -> dict[str, Any]:
        m = self.manifest(snap_id)
        m["pinned"] = bool(pinned)
        self._write_json(self._path(snap_id) / "manifest.json", m)
        return m

    # -- restore -----------------------------------------------------------
    def plan(self, snap_id: str, current_userdata: bytes, *,
             programs: list[str] | None, point_tables: list[str] | None,
             everything: bool = False,
             loaded_program: str | None = None) -> dict[str, Any]:
        """Compare a backup with the controller as it is now and say exactly
        what applying it would do. Changes nothing."""
        m = self.manifest(snap_id)
        if "controller/fr_user_data.tar.gz" not in {
                f["path"] for f in m["files"]}:
            raise Refused(
                f"backup {snap_id} holds no user-data archive, so there are "
                f"no programs or point tables in it to restore", 422)
        check = self.verify(snap_id)
        if not check["intact"]:
            raise Refused(
                f"backup {snap_id} is damaged on disk and will not be "
                f"restored from: {check['problems']}", 409)
        now = classify(read_tree(current_userdata))
        steps: list[dict[str, Any]] = []
        unknown: list[str] = []
        for kind, wanted in (("programs", programs),
                             ("point_tables", point_tables)):
            have = {e["name"]: e for e in m.get(kind) or []}
            cur = {e["name"]: e for e in now[kind]}
            names = sorted(have) if everything else list(wanted or [])
            for name in names:
                if name not in have:
                    unknown.append(f"{kind}: {name}")
                    continue
                b, c = have[name], cur.get(name)
                steps.append({
                    "kind": kind[:-1], "name": name, "path": b["path"],
                    "backup_sha256": b["sha256"], "backup_bytes": b["bytes"],
                    "controller_sha256": c["sha256"] if c else None,
                    "controller_bytes": c["bytes"] if c else None,
                    "action": ("nothing: already identical" if c and
                               c["sha256"] == b["sha256"]
                               else "OVERWRITE what the controller has now"
                               if c else "create: not on the controller"),
                    "writes": not (c and c["sha256"] == b["sha256"]),
                })
        if unknown:
            raise Refused(f"not in backup {snap_id}: {', '.join(unknown)}",
                          422)
        if not steps:
            raise Refused("nothing was named to restore: list programs "
                          "and/or point_tables, or set everything=true", 422)
        writes = [s for s in steps if s["writes"]]
        warnings = []
        loaded = (loaded_program or "").strip("\x00 ")
        for s in writes:
            if (s["kind"] == "program" and loaded
                    and s["name"].startswith(loaded[:19])):
                warnings.append(
                    f"{s['name']} looks like the program loaded on the "
                    f"controller now ({loaded!r}); the next run will execute "
                    f"the restored version")
            if s["kind"] == "point_table":
                warnings.append(
                    f"{s['name']}: programs that move between named points "
                    f"will go to the restored positions")
        plan_id = secrets.token_hex(8)
        code = f"{secrets.randbelow(10**6):06d}"
        plan = {
            "plan_id": plan_id, "backup": snap_id,
            "backup_taken_at": m["taken_at"],
            "created_at": time.time(),
            "expires_at": time.time() + PLAN_TTL_S,
            "steps": steps, "writes": len(writes), "warnings": warnings,
            "never_deleted": ("a restore only writes the files listed; "
                              "anything else on the controller is left "
                              "alone"),
        }
        with self._plan_lock:
            self._plans = {plan_id: {**plan, "code": code, "tries": 0}}
        # The code goes to the host only -- never into an API answer. Reading
        # it takes access to the cell's own computer, which is the approval.
        with contextlib.suppress(OSError):
            self.dir.mkdir(parents=True, exist_ok=True)
            path = self.dir / "restore-approval.json"
            self._write_json(path, {
                "plan_id": plan_id, "approval_code": code, "backup": snap_id,
                "expires_at": plan["expires_at"],
                "writes": [f"{s['kind']} {s['name']}" for s in writes]})
            os.chmod(path, 0o600)
        print(f"[backup] restore plan {plan_id} for backup {snap_id}: "
              f"{len(writes)} file(s) would be written. "
              f"Approval code: {code} (valid 10 minutes)", flush=True)
        return plan

    def approve(self, plan_id: str, code: str) -> dict[str, Any]:
        """Check and consume a plan. One plan, one apply."""
        with self._plan_lock:
            plan = self._plans.get(plan_id)
            if plan is None:
                raise Refused("no such restore plan (only the most recent "
                              "plan is kept, and each is used once); make a "
                              "new one", 404)
            if time.time() > plan["expires_at"]:
                self._plans.pop(plan_id, None)
                raise Refused("this restore plan has expired; the controller "
                              "may have changed since. Make a new one", 410)
            if not hmac.compare_digest(str(code), plan["code"]):
                plan["tries"] += 1
                left = PLAN_MAX_TRIES - plan["tries"]
                if left <= 0:
                    self._plans.pop(plan_id, None)
                    raise Refused("wrong approval code too many times; this "
                                  "plan is cancelled. Make a new one", 403)
                raise Refused(f"wrong approval code ({left} "
                              f"attempt(s) left)", 403)
            self._plans.pop(plan_id, None)
        with contextlib.suppress(OSError):
            (self.dir / "restore-approval.json").unlink()
        return plan

    def cancel_plans(self) -> None:
        with self._plan_lock:
            self._plans.clear()
        with contextlib.suppress(OSError):
            (self.dir / "restore-approval.json").unlink()

    def health(self) -> dict[str, Any]:
        ids = self.ids()
        return {"dir": str(self.dir), "count": len(ids),
                "latest": ids[-1] if ids else None, "keep": self.keep,
                **{k: self.status().get(k) for k in (
                    "last_attempt_at", "last_ok_at", "last_result",
                    "last_error", "last_id", "skipped")}}
