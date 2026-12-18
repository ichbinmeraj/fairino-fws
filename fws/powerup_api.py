"""GET /api/v1/robot/power-up: what the controller does by itself.

After a power cycle a Fairino controller can load a "default program" on
its own (the web app's auto-load setting, LoadDefaultProgConfig), and its
configurable inputs (CI0-CI7) can be set to start, resume or enable. Put
together, a power-up can leave a program loaded that one button or one
input runs. On the FR5 the default program was `force_test.lua`, which
moves the arm and runs a 5 N force search (knowledge base 02 §5).

This reports the loaded program, the program state and the CI functions.
The auto-load flag has a setter in the SDK but no getter; on request it is
read from the controller's user data package, where the FR20 keeps it in
robotcfg/ex_device.config [TM_INIT] (3.8.1.1 and 3.9.8). Read-only: FWS
never sets it.
"""
from __future__ import annotations

import io
import re
import tarfile
import time
from typing import Any

from fastapi import APIRouter, HTTPException

from .driver import RobotError

# Where the controller keeps the auto-load setting inside the user data
# package (fr_user_data.tar.gz), measured on the FR20 on 3.8.1.1 and 3.9.8.
EX_DEVICE = "robotcfg/ex_device.config"

# CI0-CI7 function codes, from the Fairino C++ SDK 4.0.2 robot.h GetDIConfig.
CI_FUNCTIONS: dict[int, str] = {
    0: "none", 1: "arc started", 2: "welder ready", 3: "conveyor detection",
    4: "pause", 5: "resume", 6: "start", 7: "stop", 8: "pause/resume",
    9: "start/stop", 10: "foot pedal drag", 11: "move to operation origin",
    12: "manual/automatic switch", 13: "wire search done",
    14: "motion interrupted", 15: "start main program", 16: "start rewind",
    17: "start confirmation", 18: "photoelectric X", 19: "photoelectric Y",
    20: "external E-stop input 1", 21: "external E-stop input 2",
    22: "reduced mode level 1", 23: "reduced mode level 2",
    24: "reduced mode level 3 (stop)", 25: "resume welding",
    26: "terminate welding", 27: "auxiliary drag enable",
    28: "auxiliary drag disable", 29: "auxiliary drag enable/disable",
    30: "clear all errors", 31: "manual/automatic switch (level)",
    32: "enable", 33: "disable", 34: "enable/disable (edge)",
    35: "fixed point tracking", 36: "safe speed movement",
    37: "current loop drag lock", 38: "force sensor assisted lock",
}

# Functions that can set a loaded program going, or power the arm for it.
STARTS: frozenset[int] = frozenset({5, 6, 8, 9, 15, 16, 32, 34})

PROGRAM_STATES = {1: "stopped", 2: "running", 3: "paused"}


def ci_rows(codes: list[int]) -> list[dict[str, Any]]:
    """One row per configurable input, with whether it can start motion."""
    return [{"input": f"CI{i}", "code": c,
             "function": CI_FUNCTIONS.get(c, f"code {c} (not in the SDK list)"),
             "can_start": c in STARTS}
            for i, c in enumerate(codes)]


def parse_ex_device(text: str) -> dict[str, Any]:
    """The [TM_INIT] auto-load keys from ex_device.config."""
    section = None
    keys: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        m = re.fullmatch(r"\[(.+)\]", line)
        if m:
            section = m.group(1)
            continue
        if section == "TM_INIT" and "=" in line:
            k, _, v = line.partition("=")
            keys[k.strip()] = v.strip()
    if "TM_AUTO_LOAD_PROG_FLAG" not in keys:
        return {"known": False,
                "why": "ex_device.config has no TM_AUTO_LOAD_PROG_FLAG"}
    on = keys["TM_AUTO_LOAD_PROG_FLAG"] == "1"
    return {"known": True, "enabled": on,
            "program": keys.get("TM_AUTO_LOAD_PROG_NAME") or None,
            "last_program": keys.get("TM_LAST_PROG_NAME") or None,
            "power_on_do_level": keys.get("POWER_ON_DO_LEVEL")}


def auto_load_from_archive(archive: bytes) -> dict[str, Any]:
    """The auto-load setting from a user data package, or why not."""
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for m in tar.getmembers():
                if m.isfile() and m.name.endswith(EX_DEVICE):
                    f = tar.extractfile(m)
                    if f is not None:
                        return parse_ex_device(
                            f.read().decode("utf-8", "replace"))
    except (tarfile.TarError, OSError, EOFError) as e:
        return {"known": False, "why": f"the package did not open: {e}"}
    return {"known": False, "why": f"the package has no {EX_DEVICE}"}


def report(loaded: str | None, state: int | None,
           codes: list[int] | None) -> dict[str, Any]:
    """The power-up document, from what was read. Pure, for tests."""
    rows = ci_rows(codes) if codes is not None else None
    starters = [r for r in rows or [] if r["can_start"]]
    warnings: list[str] = []
    if loaded:
        warnings.append(
            f"{loaded} is loaded. Start on the pendant or web app runs it"
            + (", and so does " + ", ".join(
                f"{r['input']} ({r['function']})" for r in starters)
               if starters else "")
            + ". If this program was loaded at power-up, make sure it is one "
              "that is safe to start from wherever the arm stands")
    elif starters:
        warnings.append(
            "no program is loaded now, but " + ", ".join(
                f"{r['input']} ({r['function']})" for r in starters)
            + " can start or enable one")
    return {
        "loaded_program": loaded,
        "program_state": PROGRAM_STATES.get(state)
        if state is not None else None,
        "auto_load": {
            "known": False,
            "why": ("the controller has no direct read for the power-up "
                    "default program (only the setter LoadDefaultProgConfig). "
                    "Ask with ?read_settings=true: FWS then reads it from "
                    "the controller's user data package (about 15 s)"),
        },
        "configurable_inputs": rows,
        "inputs_that_can_start": [r["input"] for r in starters],
        "warnings": warnings,
        "note": ("Read-only. FWS does not change the default program or "
                 "the input functions; both are controller settings."),
    }


def build(get_driver) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["robot"])

    def _read(method: str) -> list | None:
        # Literal names, so tests/test_firmware.py sees every call sent.
        d = get_driver()
        calls = {
            "GetLoadedProgram": lambda: d._call("GetLoadedProgram",
                                                lock_wait_s=1.0),
            "GetProgramState": lambda: d._call("GetProgramState",
                                               lock_wait_s=1.0),
            "GetDIConfig": lambda: d._call("GetDIConfig", lock_wait_s=1.0),
        }
        try:
            r = calls[method]()
        except RobotError:
            return None
        if isinstance(r, list) and r and r[0] == 0:
            return r[1:]
        return None

    last: dict[str, Any] = {}

    def _auto_load() -> dict[str, Any]:
        from .backup import BackupError, download_backup
        from .driver import RobotDriver
        state = _read("GetProgramState")
        if state and int(state[0]) in (2, 3):
            raise HTTPException(409, (
                "a program is running or paused; the settings are read from "
                "a controller archive, which is not built during a run"))
        d = get_driver()
        # Its own driver: building the archive takes ~14 s, and the main
        # driver's lock must stay free for a stop.
        patient = RobotDriver(d.ip, timeout=180.0, port=d.port,
                              upload_port=d.upload_port,
                              download_port=d.download_port)
        try:
            got = download_backup(patient, "userdata")
        except (BackupError, RobotError) as e:
            return {"known": False, "why": f"the package was not read: {e}"}
        out = auto_load_from_archive(got["content"])
        out["read_at"] = time.time()
        out["source"] = "fr_user_data.tar.gz: " + EX_DEVICE
        return out

    @router.get("/robot/power-up")
    def power_up(read_settings: bool = False):
        """What the controller can do by itself after a power cycle: the
        program it has loaded, its state, and which configurable inputs
        (CI0-CI7) can start, resume or enable. The auto-load setting has no
        read on the controller, so it is reported as unknown. Read-only."""
        loaded = _read("GetLoadedProgram")
        state = _read("GetProgramState")
        codes = _read("GetDIConfig")
        out = report(
            (loaded[0] or None) if loaded else None,
            int(state[0]) if state else None,
            [int(c) for c in codes[:8]] if codes and len(codes) >= 8 else None)
        if codes is None:
            out["configurable_inputs_note"] = (
                "this controller did not answer GetDIConfig")
        if read_settings:
            last["auto_load"] = _auto_load()
        if "auto_load" in last:
            al = out["auto_load"] = last["auto_load"]
            if al.get("known") and al.get("enabled"):
                out["warnings"].insert(0, (
                    f"the controller loads {al.get('program')} by itself at "
                    f"power-up. Make sure it is safe to start from wherever "
                    f"the arm stands"))
        return out

    return router
