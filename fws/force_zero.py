"""How far the force sensor has drifted since it was zeroed.

On 16 Dec 2026 the FR20's sensor drifted 0.8 N in about two hours while
the arm stood idle in the air, most likely from temperature (the sander's
box had gone offline and the tool cooled). Force control holds its force
relative to the zero, so a drift becomes a force error.

The tool's weight is in the reading and turns with the wrist, so a drift
can only be told apart from gravity at the pose the sensor was zeroed in.
At zero time the gateway keeps the joints and the reading just after; later,
at the same pose with the arm still, the difference is drift. Anywhere else
it says "not comparable" rather than guess.
"""
from __future__ import annotations

import json
import pathlib
import time
from typing import Any

from .finite import finite

FILENAME = "force_zero.json"

#: The pose counts as the same within this, per joint (deg).
SAME_POSE_DEG = 0.5
#: Drift worth a look, and drift worth a new zero before contact (N).
WARN_N = 1.0
REZERO_N = 2.0


def _mag(v: list[float]) -> float:
    return round(sum(x * x for x in v[:3]) ** 0.5, 3)


def record(data_dir: pathlib.Path, joints: list[float] | None,
           reading: list[float] | None, trust: str | None) -> dict[str, Any]:
    rec = {"at": time.time(), "joints": joints, "reading": reading,
           "trust": trust}
    path = pathlib.Path(data_dir) / FILENAME
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec))
    tmp.replace(path)
    return rec


def load(data_dir: pathlib.Path) -> dict[str, Any] | None:
    try:
        d = json.loads((pathlib.Path(data_dir) / FILENAME).read_text())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def drift(zero: dict[str, Any] | None, joints: list[float] | None,
          reading: list[float] | None, still: bool,
          trust: str | None) -> dict[str, Any]:
    """Compare a reading with the one taken at zero time."""
    if zero is None:
        return {"state": "no_zero",
                "detail": "no zero is on record from this gateway"}
    out: dict[str, Any] = {"zeroed_at": zero.get("at"),
                           "zero_age_s": round(time.time() - zero["at"], 1),
                           "trust": trust}
    zj, zr = zero.get("joints"), zero.get("reading")
    if not zj or not zr:
        return {**out, "state": "not_comparable",
                "detail": "the zero was recorded without a pose or reading"}
    if not joints or reading is None:
        return {**out, "state": "unknown",
                "detail": "no live joints or force reading"}
    if not finite([joints, reading]):
        # NaN is neither far from the zero pose nor at or above a warning
        # level: every comparison below would answer no, and the drift
        # would read "ok". The readers withhold such a reading; this is
        # for a caller that has the numbers from elsewhere.
        return {**out, "state": "unknown",
                "detail": "the live joints or force reading hold a value "
                          "that is not a finite number"}
    off = max(abs(a - b) for a, b in zip(joints, zj, strict=False))
    if off > SAME_POSE_DEG:
        return {**out, "state": "not_comparable",
                "detail": (f"the arm is {off:.1f} deg from the pose it was "
                           f"zeroed in; the tool's weight turns with the "
                           f"wrist, so a difference here is not drift. Come "
                           f"back to that pose to measure it"),
                "zero_joints": zj}
    if not still:
        return {**out, "state": "not_comparable",
                "detail": "the arm is moving or a program runs"}
    d = [round(a - b, 3) for a, b in zip(reading, zr, strict=False)]
    m = _mag(d)
    state = ("rezero" if m >= REZERO_N else "warn" if m >= WARN_N else "ok")
    return {**out, "state": state, "drift_n": m,
            "drift": {"fx": d[0], "fy": d[1], "fz": d[2],
                      "tx": d[3], "ty": d[4], "tz": d[5]},
            "detail": {
                "ok": f"{m:g} N since the zero, at the zero pose",
                "warn": (f"{m:g} N since the zero, at the zero pose. Force "
                         f"control holds force relative to the zero, so "
                         f"this is a force error"),
                "rezero": (f"{m:g} N since the zero: zero again in the air "
                           f"before any contact. More than {REZERO_N:g} N "
                           f"between zeros: check the sensor cable and mount"),
            }[state]}
