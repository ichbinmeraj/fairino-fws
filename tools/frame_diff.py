#!/usr/bin/env python3
"""Find which bytes of the status frame change between two known states.

For a firmware whose frame has no layout, or to check a documented field:

    curl -s $GW/api/v1/telemetry/raw?n=30 > auto.json      # robot in auto
    curl -s $GW/api/v1/telemetry/raw?n=30 > manual.json    # robot in manual
    python tools/frame_diff.py auto.json manual.json

Prints every byte that is constant inside each capture and different between
them, with the field the layout table puts there. Keep the arm still for both
captures, or the position bytes drown the one you are looking for. Reads
files only; it never talks to a robot.
"""
from __future__ import annotations

import json
import sys


def _frames(path: str) -> list[bytes]:
    with open(path) as fh:
        return [bytes.fromhex(f["hex"]) for f in json.load(fh)["frames"]]


def _constant(frames: list[bytes]) -> dict[int, int]:
    n = min(len(f) for f in frames)
    # Bytes 2 (counter) and the last two (checksum) change by design.
    return {i: frames[0][i] for i in range(5, n - 2)
            if all(f[i] == frames[0][i] for f in frames)}


def _field_at(total: int, offset: int) -> str:
    try:
        from fws import frames as table
    except ImportError:
        return ""
    lay = table.layout_for(total)
    if lay is None:
        return "(no layout for this length)"
    for f in lay.fields.values():
        if f.offset <= offset < f.offset + f.size:
            return f"{f.name}+{offset - f.offset}" if f.size > 1 else f.name
    return ""


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    a, b = _frames(argv[1]), _frames(argv[2])
    if not a or not b:
        print("a capture is empty")
        return 1
    ca, cb = _constant(a), _constant(b)
    total = len(a[0])
    print(f"{len(a)} and {len(b)} frames of {total} and {len(b[0])} bytes")
    hits = [(i, ca[i], cb[i]) for i in sorted(ca.keys() & cb.keys())
            if ca[i] != cb[i]]
    if not hits:
        print("no byte is steady in both captures and different between them")
        return 0
    print(f"{'byte':>5}  {'first':>5}  {'second':>6}  field in the table")
    for i, x, y in hits:
        print(f"{i:>5}  {x:>5}  {y:>6}  {_field_at(total, i)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
