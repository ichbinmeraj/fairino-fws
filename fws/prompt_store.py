"""Drafts made from a prompt: what was asked, what the model answered, what
the checks said, and the program text that came out.

One JSON file per draft under <data_dir>/prompt_drafts/. A draft is a record,
not a program: nothing here is on the controller, and nothing here can be
run. It is kept because the pairing of request, answer, check result and the
person's decision is exactly the data a later, better local model is tuned
on, and because whoever approves a generated program must be able to see
where it came from.
"""
from __future__ import annotations

import contextlib
import json
import os
import pathlib
import re
import secrets
import tempfile
import threading
import time
from typing import Any

_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{6}\Z")

# ready: the build passed and there is program text. failed: a check failed
# after every repair round. cannot: the model said the request cannot be met.
# deployed: the program text was uploaded (never run) under a name.
STATES = ("ready", "failed", "cannot", "deployed")


class DraftError(ValueError):
    pass


class DraftStore:
    def __init__(self, directory: pathlib.Path, keep: int = 200) -> None:
        self.dir = pathlib.Path(directory)
        self.keep = keep
        self._lock = threading.Lock()

    def _path(self, draft_id: str) -> pathlib.Path:
        if not _ID.match(draft_id):
            raise DraftError(f"not a draft id: {draft_id!r}")
        return self.dir / f"{draft_id}.json"

    def _write(self, draft: dict[str, Any]) -> None:
        """Atomic replace, as in fws/poses.py: never a half-written record."""
        self.dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.dir), prefix=".draft-",
                                   suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(draft, fh, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self._path(draft["id"]))
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def create(self, **fields: Any) -> dict[str, Any]:
        if fields.get("state") not in STATES:
            raise DraftError(f"unknown draft state {fields.get('state')!r}")
        now = time.time()
        draft = {
            # Sorts by time of creation, also inside one second: four hex
            # digits of the fraction of the second, then two random ones.
            "id": time.strftime("%Y%m%d-%H%M%S", time.gmtime(now))
                  + f"-{int(now % 1 * 65536):04x}" + secrets.token_hex(1),
            "created_at": now,
            **fields,
        }
        with self._lock:
            self._write(draft)
            self._prune()
        return draft

    def get(self, draft_id: str) -> dict[str, Any]:
        path = self._path(draft_id)
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            raise DraftError(f"no draft {draft_id}") from None
        except (OSError, ValueError) as e:
            raise DraftError(f"draft {draft_id} cannot be read: {e}") from e

    def update(self, draft_id: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            draft = self.get(draft_id)
            draft.update(fields)
            self._write(draft)
        return draft

    def _ids(self) -> list[str]:
        if not self.dir.is_dir():
            return []
        return sorted((p.stem for p in self.dir.glob("*.json")
                       if _ID.match(p.stem)), reverse=True)

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        """Newest first, without the bulky parts."""
        out = []
        for draft_id in self._ids()[:limit]:
            with contextlib.suppress(DraftError):
                d = self.get(draft_id)
                out.append({k: d.get(k) for k in (
                    "id", "created_at", "state", "origin", "prompt", "summary",
                    "dry_run", "sha256", "deployed")})
        return out

    def _prune(self) -> None:
        """Drop the oldest beyond `keep`. A deployed draft is the record of a
        program that is on the controller, so it stays."""
        for draft_id in self._ids()[self.keep:]:
            with contextlib.suppress(DraftError, OSError):
                if self.get(draft_id).get("state") != "deployed":
                    self._path(draft_id).unlink()
