"""The console on the simulator, with status frames that can carry NaN.

    python tests/console/browser/poisoned_sim.py PLAN_FILE --port 8000

Runs `fws-console --simulator` with every other argument passed on. Before
each status frame is sent, PLAN_FILE is read (when it changed): a JSON object
that names readings and the value to write over all six of their numbers,

    {"joints": "nan", "ft": "inf"}

or six numbers of its own, `{"ft": [-123.45, 0, 0, 0, 0, 0]}`, and `{}` for
good frames again. The numbers are replaced in the frame the
simulated controller sends, with its checksum made right, as the FR20 did on
16 Dec 2026. Nothing in the gateway is changed: what the console gets is
what the gateway makes of such a frame. Test-only, not in the wheel.
"""
from __future__ import annotations

import json
import os
import struct
import sys

VALUES = {"nan": float("nan"), "inf": float("inf"), "-inf": float("-inf")}


def poison(frame: bytes, plan: dict) -> bytes:
    from fws import frames

    lay = frames.layout_for(len(frame))
    if lay is None or not plan:
        return frame
    buf = bytearray(frame)
    for reading, value in plan.items():
        six = ([float(v) for v in value] if isinstance(value, list)
               else [VALUES[value]] * 6)
        struct.pack_into("<6d", buf, lay.fields[reading].offset, *six)
    declared = struct.unpack_from("<H", buf, 3)[0]
    end = frames.DATA_OFF + declared
    struct.pack_into("<H", buf, end, sum(buf[:end]) & 0xFFFF)
    return bytes(buf)


def main(argv: list[str]) -> int:
    path, rest = argv[0], argv[1:]
    from fws.testing import fake_controller

    build = fake_controller.FakeController.build_frame
    seen = {"mtime": None, "plan": {}}

    def build_frame(self) -> bytes:
        try:
            mtime = os.stat(path).st_mtime_ns
        except FileNotFoundError:
            mtime = None
        if mtime != seen["mtime"]:
            seen["mtime"] = mtime
            try:
                with open(path, encoding="utf-8") as fh:
                    seen["plan"] = json.load(fh)
            except (OSError, ValueError):
                seen["plan"] = {}
        return poison(build(self), seen["plan"])

    fake_controller.FakeController.build_frame = build_frame

    from fws_console.cli import main as console_main
    return console_main(["--simulator", *rest])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
