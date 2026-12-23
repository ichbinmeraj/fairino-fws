"""Write docs/data/fairino-firmware.json: the firmware table as plain data.

    python tools/gen_firmware_data.py            # rewrite the file
    python tools/gen_firmware_data.py --check    # exit 1 if it is stale

The file is for projects that are not written in Python, or that do not want
to install the gateway: a ROS 2 driver, a Go module, a test rig. It carries
what FWS knows about each robot software release and nothing about any one
site: releases, call shapes per release, the 8083 status frame layouts, and
the Lua argument counts measured on an arm.

Everything in it is read from fws/firmware.py, fws/support_matrix.py,
fws/frames.py and fws/protocol/firmware_wire.py, so it cannot drift from
what the gateway itself uses.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fws import firmware as fw  # noqa: E402
from fws import frames  # noqa: E402
from fws import support_matrix as sm  # noqa: E402
from fws.protocol.firmware_wire import HISTORY, RELEASES  # noqa: E402

OUT = ROOT / "docs" / "data" / "fairino-firmware.json"
#: Raised when a key is renamed or removed, never for an added key.
SCHEMA = 1


def _verified(version: str) -> list[dict[str, str]]:
    return [{"build": build, "arm": arm}
            for build, arm in sorted(fw.SITE_VERIFIED.items())
            if build == version or build.startswith(version + ".")]


def _frame_lengths(version: str) -> list[dict[str, Any]]:
    return [{"build": build, "bytes": n, "source": source}
            for build, (n, source) in sorted(fw.FRAME_LENGTHS.items())
            if build == version or build.startswith(version + ".")]


def _releases() -> list[dict[str, Any]]:
    sdk = {r[0]: r[1] for r in RELEASES}
    out = []
    for r in sm._RELEASES:
        v = fw.FirmwareVersion.parse(r.version)
        verified = _verified(r.version)
        out.append({
            "version": r.version,
            "released": r.date,
            "vendor_python_sdk": sdk.get(r.version),
            "status": ("verified" if verified else
                       "upgrade_target" if r.version == sm.UPGRADE_TARGET
                       else "documented"),
            "verified_on": verified,
            "comms_loss_stop": sm._at_least(r.version, sm.COMMS_LOSS_STOP_FROM),
            "program_load": sm.program_load_form(v),
            "status_frame": _frame_lengths(r.version),
            "notes": list(r.for_fws),
        })
    return out


def _calls() -> dict[str, list[dict[str, Any]]]:
    return {name: [{"from": since, "shapes": list(shapes)}
                   for since, shapes in history]
            for name, history in sorted(HISTORY.items())}


def _layouts() -> list[dict[str, Any]]:
    out = []
    for n in sorted(frames.LAYOUTS):
        lay = frames.LAYOUTS[n]
        out.append({
            "bytes": n,
            "seen_on": lay.label,
            "note": lay.note,
            "byte_order": "little",
            "fields": [{**f, "trust": lay.base_trust(f["trust_key"])}
                       for f in lay.describe()],
        })
    return out


def _lua_counts() -> dict[str, dict[str, Any]]:
    return {build: {name: call.as_dict()
                    for name, call in sorted(table.items())}
            for build, table in sorted(sm.LUA_CALLS.items(),
                                       key=lambda kv: fw._key(kv[0]))}


def build() -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "about": "What each FAIRINO robot software release sends and "
                 "accepts, as known to fairino-fws. Evidence, not a "
                 "specification: check it on your own controller.",
        "source": "https://github.com/ichbinmeraj/fairino-fws",
        "licence": "Apache-2.0",
        "reviewed": sm.REVIEWED,
        "status_levels": dict(sm.STATUSES),
        "shape_notation": {
            "12": "twelve positional arguments",
            "[33]": "one argument: a flat list of 33 values",
            "*": "assembled at run time",
            "[]": "an empty list in 'shapes' means the vendor SDK stopped "
                  "sending the call from that release",
        },
        "field_trust": {
            frames.CHECKED: "compared with the controller's own Get* calls "
                            "on a real arm",
            frames.DOCUMENTED: "from the vendor's manual or SDK, not "
                               "compared on an arm",
            frames.CONTRADICTED: "compared on a real arm and found NOT to "
                                 "match; do not use",
        },
        "releases": _releases(),
        "status_frame_layouts": _layouts(),
        "calls": _calls(),
        "lua_argument_counts": _lua_counts(),
    }


def text() -> str:
    return json.dumps(build(), indent=1, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    new = text()
    if "--check" in argv:
        if not OUT.exists() or OUT.read_text() != new:
            print(f"{OUT.relative_to(ROOT)} is stale: run "
                  "python tools/gen_firmware_data.py")
            return 1
        print(f"{OUT.relative_to(ROOT)} is current")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(new)
    print(f"wrote {OUT.relative_to(ROOT)} ({len(new)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
