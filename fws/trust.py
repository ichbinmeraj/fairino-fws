"""How far each field of the status frame can be trusted, from evidence.

fws/frames.py says where the manual puts each field. This module watches the
running system and decides whether the controller agrees:

* A field the gateway can command (the mode, a digital output) is CONFIRMED
  once the frame has followed commands to two different values. A byte that is
  stuck at 0 follows every "set to 0" and proves nothing, so one value is not
  enough.
* A field the controller also answers over RPC (joints, TCP, fault codes) is
  CONFIRMED after repeated matches on values that carry information. Zero
  fault codes matching zero is not information.
* Joint torque is compared with the RPC too, and the matches are kept as
  agreement (agrees()) and confirm nothing: the RPC answers the same number,
  and what that number measures is the open question
  (frames.RPC_IS_NOT_PROOF). A person confirms it.
* A field only a person can exercise (the physical E-stop) is CONFIRMED when
  someone at the cell attests that the display followed the button.

Three misses or mismatches in a row make a field CONTRADICTED, whatever it
was before, including a field that was checked by hand on site: a firmware
update that moves a field must not leave the gateway reading the wrong bytes
with a clear conscience.

Evidence is kept per frame length and written to disk, so a restart does not
forget it. It is discarded when the frame length changes hands to a different
firmware version string.
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import frames

# Evidence needed. Small on purpose: these are exact comparisons, not
# statistics, and a mismatch streak overrides them at any time.
MATCHES_TO_CONFIRM = 3
MISSES_TO_CONTRADICT = 3
EXPECT_WITHIN_S = 1.5        # frames arrive every 0.1 s by default

#: What the matches of a frames.RPC_IS_NOT_PROOF key are called on disk,
#: in this store's file and in the CNDE store's. Up to 0.1.0a20 they were
#: kept as "matches" like every other key's, and those builds took three of
#: them for a confirmation. This gateway counts a match from a smaller
#: reading than they did, so its three are kept under a name they do not
#: read: a build of then, started again on the same data directory to undo
#: an install, gets no confirmed joint torque out of them.
AGREED = "agreed"


def kept_count(rec: Any, *names: str) -> int:
    """The counts a kept record holds under `names`, added up. Whatever is
    not a whole number above zero counts as nothing: the file is read at
    startup, and a damaged one must not stop the gateway."""
    if not isinstance(rec, dict):
        return 0
    total = 0
    for name in names:
        n = rec.get(name, 0)
        if isinstance(n, int) and not isinstance(n, bool) and n > 0:
            total += n
    return total


def _records_of(data: dict[str, Any], keys: frozenset[str]) -> list[Any]:
    """The kept records of `keys`, for every frame length in `data`."""
    found = []
    for entry in data.values():
        kept = entry.get("keys") if isinstance(entry, dict) else None
        if isinstance(kept, dict):
            found += [kept[k] for k in keys if isinstance(kept.get(k), dict)]
    return found


class FieldTrust:
    def __init__(self, path: Path | None = None):
        self.path = path
        self._lock = threading.Lock()
        # {str(frame_len): {"software": str|None, "keys": {key: record}}}
        self._data: dict[str, dict[str, Any]] = {}
        # key -> (value, bit, set_at, deadline)
        self._pending: dict[str, tuple[int, int | None, float, float]] = {}
        self._load()

    # ------------------------------------------------------------ storage
    def _load(self) -> None:
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text())
            if isinstance(data, dict):
                self._data = data
        except (OSError, ValueError):
            self._data = {}
        # In memory a match is a match for every key, and level() and
        # agrees() say what it is worth. Only the file tells them apart
        # (AGREED). Matches an older build left there count as well.
        for rec in _records_of(self._data, frames.RPC_IS_NOT_PROOF):
            if AGREED in rec:
                rec["matches"] = kept_count(rec, AGREED, "matches")
                del rec[AGREED]

    def _save(self) -> None:
        if self.path is None:
            return
        out: dict[str, Any] = json.loads(json.dumps(self._data))
        for rec in _records_of(out, frames.RPC_IS_NOT_PROOF):
            agreed = kept_count(rec, "matches")
            if agreed:
                rec[AGREED] = agreed
            # Still there, because an older build reads it without asking
            # whether it is.
            rec["matches"] = 0
        with contextlib.suppress(OSError):
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(out, indent=1, sort_keys=True))
            os.replace(tmp, self.path)

    def _rec(self, frame_len: int, key: str) -> dict[str, Any]:
        entry = self._data.setdefault(
            str(frame_len), {"software": None, "keys": {}})
        rec: dict[str, Any] = entry["keys"].setdefault(key, {
            "followed": {}, "misses": 0, "matches": 0, "mismatches": 0,
            "attested": None, "last": None})
        return rec

    def set_software(self, frame_len: int, software: str | None) -> None:
        """Tie the evidence for a frame length to a firmware version string.
        A different string discards it: same length, different firmware, is
        exactly the case evidence must not survive."""
        if not software:
            return
        with self._lock:
            entry = self._data.setdefault(
                str(frame_len), {"software": None, "keys": {}})
            if entry["software"] not in (None, software):
                entry["keys"] = {}
            if entry["software"] != software:
                entry["software"] = software
                self._save()

    # -------------------------------------------------------------- levels
    def level(self, frame_len: int | None, key: str) -> str | None:
        """checked, confirmed, documented or contradicted. None when the
        frame length has no layout or the layout has no such field."""
        lay = frames.layout_for(frame_len) if frame_len else None
        if lay is None or key not in lay.trust_keys():
            return None
        return self._level_in(lay, frame_len, key)

    def _level_in(self, lay: frames.Layout, frame_len: int | None,
                  key: str) -> str:
        """The level of `key`, which is one of this layout's own keys."""
        base = lay.base_trust(key)
        with self._lock:
            rec = (self._data.get(str(frame_len), {}).get("keys", {})
                   .get(key))
        if rec is None:
            return base
        if (rec["misses"] >= MISSES_TO_CONTRADICT
                or rec["mismatches"] >= MISSES_TO_CONTRADICT):
            return frames.CONTRADICTED
        if base == frames.CONTRADICTED:
            return base
        if (len(rec["followed"]) >= 2
                or (rec["matches"] >= MATCHES_TO_CONFIRM
                    and key not in frames.RPC_IS_NOT_PROOF)
                or rec["attested"]):
            return frames.CONFIRMED
        return base

    def trusted(self, frame_len: int | None, key: str) -> bool:
        return self.level(frame_len, key) in frames.TRUSTED

    def agrees(self, frame_len: int | None, key: str) -> bool:
        """Whether the frame's `key` holds what the controller's own RPC
        answers: compared on site for this layout, or matched by the
        gateway as often as confirms another field. For a key of
        frames.RPC_IS_NOT_PROOF this is all a comparison can say, and it is
        not trust."""
        lay = frames.layout_for(frame_len) if frame_len else None
        if lay is None or key not in lay.trust_keys():
            return False
        if self._level_in(lay, frame_len, key) == frames.CONTRADICTED:
            return False
        if key in lay.checked:
            return True
        with self._lock:
            rec = (self._data.get(str(frame_len), {}).get("keys", {})
                   .get(key))
        return rec is not None and rec["matches"] >= MATCHES_TO_CONFIRM

    def levels(self, frame_len: int | None) -> dict[str, str]:
        lay = frames.layout_for(frame_len) if frame_len else None
        if lay is None:
            return {}
        return {k: self._level_in(lay, frame_len, k)
                for k in lay.trust_keys()}

    def evidence(self, frame_len: int | None) -> dict[str, Any]:
        with self._lock:
            entry = self._data.get(str(frame_len), {})
            out: dict[str, Any] = json.loads(json.dumps(entry))
            return out

    # ------------------------------------------------------------ evidence
    def _note(self, frame_len: int, key: str,
              change: Callable[[dict[str, Any]], None], why: str) -> None:
        def taken_for() -> tuple[str | None, bool]:
            return self.level(frame_len, key), self.agrees(frame_len, key)

        before = taken_for()
        with self._lock:
            rec = self._rec(frame_len, key)
            change(rec)
            rec["last"] = {"at": round(time.time(), 1), "what": why}
        if taken_for() != before:
            with self._lock:
                self._save()

    def expect(self, key: str, value: int, *, bit: int | None = None,
               within_s: float = EXPECT_WITHIN_S) -> None:
        """The gateway just commanded `key` to `value`; a frame should show
        it shortly. A newer command for the same key replaces an unresolved
        one without counting it either way."""
        now = time.time()
        with self._lock:
            self._pending[key] = (int(value), bit, now, now + within_s)

    def on_frame(self, frame_len: int, values: dict[str, Any],
                 now: float | None = None) -> None:
        """Resolve pending expectations against a frame that just arrived."""
        if not self._pending:
            return
        now = time.time() if now is None else now
        with self._lock:
            pending = list(self._pending.items())
        for key, (want, bit, set_at, deadline) in pending:
            if now <= set_at:
                continue
            raw = values.get(key)
            if raw is None:
                continue
            got = (int(raw) >> bit) & 1 if bit is not None else int(raw)
            change: Callable[[dict[str, Any]], None]
            if got == want:
                def followed(rec: dict[str, Any], want: int = want) -> None:
                    rec["followed"][str(want)] = (
                        rec["followed"].get(str(want), 0) + 1)
                    rec["misses"] = 0
                change = followed
                why = f"followed a command to {want}"
            elif now > deadline:
                def missed(rec: dict[str, Any]) -> None:
                    rec["misses"] += 1
                change = missed
                why = (f"did not follow a command to {want} "
                       f"within {deadline - set_at:.1f} s")
            else:
                continue
            with self._lock:
                if self._pending.get(key, (None,))[0:3] == (want, bit, set_at):
                    del self._pending[key]
            self._note(frame_len, key, change, why)

    def compare(self, frame_len: int, key: str, matches: bool, *,
                informative: bool = True, detail: str = "") -> None:
        """Record a comparison of the frame with the controller's RPC answer."""
        if matches and not informative:
            return
        if matches:
            def change(rec: dict[str, Any]) -> None:
                rec["matches"] += 1
                rec["mismatches"] = 0
        else:
            def change(rec: dict[str, Any]) -> None:
                rec["mismatches"] += 1
        self._note(frame_len, key, change,
                   ("matched the RPC" if matches else "did NOT match the RPC")
                   + (f": {detail}" if detail else ""))

    def attest(self, frame_len: int, key: str, who: str, note: str) -> None:
        """A person at the cell saw the display follow the real thing."""
        def change(rec: dict[str, Any]) -> None:
            rec["attested"] = {"by": who, "note": note,
                               "at": round(time.time(), 1)}
        self._note(frame_len, key, change, f"attested by {who}")

    def forget(self, frame_len: int, key: str) -> None:
        """Drop the evidence for one key, back to what the layout says."""
        with self._lock:
            self._data.get(str(frame_len), {}).get("keys", {}).pop(key, None)
            self._save()

    # ----------------------------------------------- commands the gateway sent
    def observe_command(self, method: str, args: tuple[Any, ...],
                        result: Any) -> None:
        """Driver hook: called after a wire call returned. Never raises."""
        try:
            code = result[0] if isinstance(result, list) else result
            if code != 0:
                return
            if method == "Mode" and args:
                self.expect("robot_mode", int(args[0]))
            elif method == "SetDO" and len(args) >= 2 and 0 <= int(args[0]) <= 15:
                self.expect("digital_out", 1 if int(args[1]) else 0,
                            bit=int(args[0]))
            elif method == "SetToolDO" and len(args) >= 2 and 0 <= int(args[0]) <= 1:
                self.expect("tool_do", 1 if int(args[1]) else 0,
                            bit=int(args[0]))
        except (TypeError, ValueError, IndexError):
            pass
