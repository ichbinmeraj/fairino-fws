"""Small JSON stores for the teach-and-release workflow, and its policy.

Everything a person teaches or decides lives here as ordinary files in
`server.data_dir`, next to `poses.json`:

    sequences.json   ordered waypoint lists (fws/sequences.py)
    releases.json    what was checked and approved, per program hash
                     (fws/release.py)
    io_map.json      names for inputs and outputs (fws/iomap.py)
    workflow.json    the policy below

They are plain data on purpose: backed up with the deployment, diffable, and
readable by anything that speaks HTTP, including a local agent that is asked
to write a program for this cell.

THE POLICY has two switches that change what the gateway will do to a robot,
so both default to the cautious side and are changed only through
`PUT /api/v1/workflow/policy` with a config lease, a confirmation and a
written reason:

    release_mode   "advise": a run reports what the release record says and
                   starts anyway (the behaviour before this module existed).
                   "enforce": a program that has not passed lint, path check,
                   preview and approval for its exact bytes does not start.
    goto_enabled   false: `POST /teach/goto` refuses. It is a real move to an
                   absolute target, and the first one on each firmware needs a
                   person watching the arm with a hand on the E-stop.
"""
from __future__ import annotations

import json
import os
import pathlib
import tempfile
import threading
from typing import Any

RELEASE_MODES = ("advise", "enforce")

POLICY_DEFAULTS: dict[str, Any] = {
    "release_mode": "advise",
    # Approval is a named person saying "I looked at the checks and the
    # preview". Off means the three checks alone release a program.
    "require_approval": True,
    "goto_enabled": False,
    # Percent of the controller's configured speed. Deliberately low: a go-to
    # is one uninterrupted joint move from wherever the arm was left.
    "goto_max_speed_pct": 10.0,
    # The pose `POST /teach/return-home` goes to. None until someone picks one.
    "home_pose": None,
    # API key labels that may approve a release. Empty: any caller may, and
    # the record holds the name they typed. Needs [auth] keys to mean anything.
    "approvers": [],
}


class JsonFile:
    """One JSON document on disk, read whole and replaced atomically."""

    def __init__(self, path: pathlib.Path, empty: dict[str, Any]) -> None:
        self.path = pathlib.Path(path)
        self.lock = threading.RLock()
        self.load_error: str | None = None
        self.data: dict[str, Any] = json.loads(json.dumps(empty))
        try:
            raw = json.loads(self.path.read_text())
            if isinstance(raw, dict):
                self.data.update(raw)
            else:
                self.load_error = "top level is not an object"
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            # Keep the bad file, start empty and say so: refusing to start
            # would take the gateway down for a file nothing else needs.
            self.load_error = str(e)[:200]

    def save(self) -> None:
        """Atomic replace: a crash mid-write must not truncate the file."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent),
                                   prefix=f".{self.path.stem}-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(self.data, fh, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


class PolicyError(ValueError):
    """A refused policy change, with a reason a person can read."""


class Policy:
    def __init__(self, path: pathlib.Path) -> None:
        self._file = JsonFile(path, {"version": 1, **POLICY_DEFAULTS,
                                     "changes": []})

    def get(self) -> dict[str, Any]:
        with self._file.lock:
            out = {k: self._file.data.get(k, v)
                   for k, v in POLICY_DEFAULTS.items()}
        if out["release_mode"] not in RELEASE_MODES:
            out["release_mode"] = "advise"
        return out

    def history(self) -> list[dict[str, Any]]:
        with self._file.lock:
            return list(self._file.data.get("changes", []))[-20:]

    def update(self, changes: dict[str, Any], *, by: str, reason: str,
               at: float) -> dict[str, Any]:
        clean: dict[str, Any] = {}
        for key, value in changes.items():
            if value is None:
                continue                  # None means "leave as it is"
            if key not in POLICY_DEFAULTS:
                raise PolicyError(f"unknown policy key {key!r}")
            if key == "release_mode" and value not in RELEASE_MODES:
                raise PolicyError(
                    f"release_mode must be one of {', '.join(RELEASE_MODES)}")
            if key == "goto_max_speed_pct":
                value = float(value)
                if not 0 < value <= 100:
                    raise PolicyError("goto_max_speed_pct must be 0-100")
            if key in ("require_approval", "goto_enabled"):
                value = bool(value)
            if key == "home_pose":
                value = str(value).strip() or None
            if key == "approvers":
                if not isinstance(value, list):
                    raise PolicyError("approvers must be a list of key labels")
                value = sorted({str(v).strip() for v in value if str(v).strip()})
            clean[key] = value
        if not clean:
            raise PolicyError("nothing to change")
        with self._file.lock:
            before = self.get()
            self._file.data.update(clean)
            log = self._file.data.setdefault("changes", [])
            log.append({"at": at, "by": by, "reason": reason,
                        "from": {k: before[k] for k in clean},
                        "to": clean})
            del log[:-50]
            self._file.save()
        return self.get()


# One store object per file, shared by every router. Two objects over one path
# would each cache the file and drift apart on the first write.
_REGISTRY: dict[tuple[str, str], Any] = {}
_REGISTRY_LOCK = threading.Lock()


def shared(data_dir: str | pathlib.Path, filename: str, factory) -> Any:
    key = (str(data_dir), filename)
    with _REGISTRY_LOCK:
        if key not in _REGISTRY:
            _REGISTRY[key] = factory(pathlib.Path(data_dir) / filename)
        return _REGISTRY[key]


def policy(data_dir: str | pathlib.Path) -> Policy:
    return shared(data_dir, "workflow.json", Policy)
