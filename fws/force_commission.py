"""Commissioning a wrist force sensor: five steps, one record.

A sensor is ready for force work when five things are true, in this order:

1. mount     the gateway knows where the sensor sits (a tool slot of type
             "sensor", PUT /frames/tool/{slot})
2. frame     the frame its numbers use is known (PUT /force/reference)
3. payload   it was told what hangs below it (PUT /force/payload)
4. zero      it was zeroed with the tool free (POST /force/zero)
5. verify    a known weight was hung on it and the reading changed by that
             weight (POST /force/commissioning/verify)

The first four are settings the controller cannot report back, so they are
answered from this gateway's own record of what it wrote. A step done on the
teach pendant does not show here. The fifth is the only one that checks the
sensor against something outside itself.

A step counts only while no earlier step was done again after it: a new
payload makes the zero old, and a new zero makes the check old.

`summary()["sensor"]` is the sensor's settings as one flat record, with
nothing about the steps in it, so that a tool record can carry it.
"""
from __future__ import annotations

import json
import pathlib
import time
from typing import Any

FILENAME = "force_commission.json"

#: Standard gravity, m/s^2.
G = 9.80665
#: The reading may differ from the weight by this much and still pass: the
#: larger of the two. Chosen, not measured on a sensor.
TOLERANCE_N = 0.5
TOLERANCE_FRACTION = 0.05
#: Less than this share of the weight: nothing was seen at all.
NOTHING_FRACTION = 0.2

STEPS = ("mount", "frame", "payload", "zero", "verify")

TITLES = {
    "mount": "Say where the sensor sits",
    "frame": "Choose the frame its numbers use",
    "payload": "Tell it what hangs below it",
    "zero": "Zero it with the tool free",
    "verify": "Check it with a known weight",
}
HOW = {
    "mount": "PUT /api/v1/frames/tool/{slot} with frame_type 1",
    "frame": "PUT /api/v1/force/reference",
    "payload": "PUT /api/v1/force/payload",
    "zero": "POST /api/v1/force/zero",
    "verify": "POST /api/v1/force/commissioning/verify",
}


def check_weight(known_mass_kg: float, before: list[float],
                 after: list[float]) -> dict[str, Any]:
    """Compare the change in the reading with a known weight.

    `before` and `after` are [fx, fy, fz] in N, taken at one pose with the
    arm still. The length of the change is used, so it does not matter which
    way the sensor points or which frame the numbers are in."""
    change = [a - b for a, b in zip(after[:3], before[:3], strict=True)]
    measured = sum(c * c for c in change) ** 0.5
    expected = known_mass_kg * G
    error = measured - expected
    allowed = max(TOLERANCE_N, TOLERANCE_FRACTION * expected)
    if measured < NOTHING_FRACTION * expected:
        verdict = "no_change"
        detail = (f"the reading changed by {measured:.2f} N and the weight "
                  f"is {expected:.2f} N: the sensor did not see it. Is the "
                  f"weight on the tool, is the sensor active, and does the "
                  f"reading follow a push by hand?")
    elif abs(error) <= allowed:
        verdict = "pass"
        detail = (f"the reading changed by {measured:.2f} N for a weight of "
                  f"{expected:.2f} N, within {allowed:.2f} N")
    else:
        verdict = "fail"
        detail = (f"the reading changed by {measured:.2f} N for a weight of "
                  f"{expected:.2f} N, {abs(error):.2f} N "
                  f"{'more' if error > 0 else 'less'} than it should "
                  f"(allowed {allowed:.2f} N). Check that the weight hangs "
                  f"free and that nothing else touches the tool")
    return {
        "verdict": verdict, "detail": detail,
        "known_mass_kg": known_mass_kg,
        "expected_n": round(expected, 3),
        "measured_n": round(measured, 3),
        "error_n": round(error, 3),
        "error_percent": round(100.0 * error / expected, 1),
        "allowed_n": round(allowed, 3),
        "measured_mass_kg": round(measured / G, 4),
        "change_n": {"fx": round(change[0], 3), "fy": round(change[1], 3),
                     "fz": round(change[2], 3)},
        "tolerance_note": (
            f"passes within the larger of {TOLERANCE_N:g} N and "
            f"{TOLERANCE_FRACTION:.0%} of the weight. These limits were "
            f"chosen, not measured on a sensor"),
    }


def record(data_dir: pathlib.Path, check: dict[str, Any],
           joints: list[float] | None, trust: str | None,
           actor: str | None) -> dict[str, Any]:
    rec = {**check, "at": time.time(), "joints": joints, "trust": trust,
           "by": actor}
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


def summary(*, mount: dict[str, Any] | None,
            reference: dict[str, Any] | None,
            payload: dict[str, Any] | None,
            zero: dict[str, Any] | None,
            verify: dict[str, Any] | None) -> dict[str, Any]:
    """The five steps and the sensor's record, from what is on record.

    Each argument is what the gateway holds for that step, with the time it
    was done under `at`, or None."""
    held = {"mount": mount, "frame": reference, "payload": payload,
            "zero": zero, "verify": verify}
    steps: list[dict[str, Any]] = []
    newest_before = 0.0      # the latest time any earlier step was done
    redone = ""              # the earlier step that time belongs to
    for name in STEPS:
        rec = held[name]
        at = float(rec["at"]) if rec and rec.get("at") else None
        step: dict[str, Any] = {"id": name, "title": TITLES[name],
                                "how": HOW[name], "at": at}
        if rec is None:
            step["state"] = "todo"
        elif name == "verify" and rec.get("verdict") != "pass":
            step["state"] = "failed"
            step["detail"] = rec.get("detail")
        elif at is not None and at < newest_before:
            step["state"] = "redo"
            step["detail"] = (f"done before the step \"{TITLES[redone]}\" "
                              f"was done again, so it no longer stands")
        else:
            step["state"] = "done"
        steps.append(step)
        if at is not None and at > newest_before:
            newest_before, redone = at, name
    todo = next((s["id"] for s in steps if s["state"] != "done"), None)
    return {
        "complete": todo is None,
        "next": todo,
        "steps": steps,
        "sensor": {
            "mount": ({k: mount.get(k) for k in
                       ("slot", "offset", "mount_angle_deg", "install")}
                      if mount else None),
            "reference_frame": reference.get("frame") if reference else None,
            "payload_kg": payload.get("mass_kg") if payload else None,
            "payload_cog_mm": payload.get("cog_mm") if payload else None,
            "zero": ({"at": zero.get("at"), "joints": zero.get("joints")}
                     if zero else None),
            "verify": ({k: verify.get(k) for k in
                        ("at", "verdict", "known_mass_kg", "measured_n",
                         "expected_n", "error_n", "joints")}
                       if verify else None),
        },
        "note": ("From this gateway's own record of what it wrote. The "
                 "controller cannot report the sensor's mounting or frame, "
                 "so a step done on the teach pendant or in the vendor's "
                 "web app does not show here."),
    }
