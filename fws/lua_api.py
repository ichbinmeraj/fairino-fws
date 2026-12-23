"""The Lua catalogue: what a program running on the controller can call.

278 functions with prototypes quoted from the vendor manual, with known manual
errors marked. Not a capability report: the manual documents a later firmware
than v3.8.5.1, so a function appearing here means only that Fairino documented
it. Availability on a given controller is a runtime question.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import Field

from . import firmware as fw
from . import support_matrix
from .finite_model import FiniteModel
from .lua_lint import counts_checked_against, fatal, lint_text
from .protocol.lua_bridge import (
    ARGUMENT_ORDER_CONFLICTS,
    REFUSE_TO_GENERATE,
    both,
    divergence,
    lua_only,
    rpc_only,
    summary,
)
from .protocol.lua_firmware import (
    LUA_FIRMWARE,
    absent_on,
    arity_disagrees_on,
    availability,
    needs_a_taught_point,
    probed_versions,
)
from .protocol.lua_functions import (
    ARITY_CONFLICTS,
    LUA_FUNCTIONS,
    MANUAL_ERRATA,
    by_section,
    resolve,
)

router = APIRouter(prefix="/api/v1/lua", tags=["lua"])

# Firmware whose measurements ship with FWS; other controllers report
# `measured: null`.
PROBED_FIRMWARE = "v3.8.5.1"


def controller_software() -> str | None:
    """The robot software version the connected controller last reported, or
    None while it has not answered. fws.app puts a reader of what the driver
    remembers here; reading it sends nothing to the controller."""
    return None


def _describe(name: str) -> dict:
    f = LUA_FUNCTIONS[name]
    out: dict = {
        "name": name,
        "section": f.section,
        "prototype": f.prototype or None,
        "arity": f.arity,
        "brief": f.brief or None,
        "also_in_rpc": name in set(both()),
    }
    if f.prototype == "":
        out["prototype_note"] = ("the manual's table for this function could "
                                 "not be parsed into a single signature; read "
                                 "the manual directly before calling it")
    if name in ARITY_CONFLICTS:
        out["manual_arity_conflict"] = ARITY_CONFLICTS[name]
    if name in ARGUMENT_ORDER_CONFLICTS:
        out["argument_order_conflict"] = ARGUMENT_ORDER_CONFLICTS[name]
    if name in REFUSE_TO_GENERATE:
        out["refuse_to_generate"] = REFUSE_TO_GENERATE[name]
    # Counts measured on an arm, by build. The manual's count above is not
    # what every robot software takes: MoveL is 33 there, 30 on two builds.
    out["argument_counts"] = {
        build: call.as_dict()
        for build, call in support_matrix.lua_counts_of(name).items()} or None
    a = availability(name, PROBED_FIRMWARE)
    if a is None:
        # Not probed is not absent.
        out["measured"] = None
    else:
        out["measured"] = {
            "firmware": PROBED_FIRMWARE,
            "present": a.present,
            "status": a.status,
            "probed_arity": a.probed_arity,
            "manual_arity_accepted": a.manual_arity_accepted,
            "detail": a.detail,
        }
    return out


@router.get("/functions")
def list_functions(section: str | None = None, q: str | None = None,
                   conflicts_only: bool = False, limit: int = 400):
    """The catalogue, filterable. `section` matches the manual's
    numbering as a prefix."""
    names = sorted(LUA_FUNCTIONS)
    if section:
        names = [n for n in names
                 if LUA_FUNCTIONS[n].section.startswith(section)]
    if q:
        needle = q.lower()
        names = [n for n in names if needle in n.lower()
                 or needle in LUA_FUNCTIONS[n].brief.lower()]
    if conflicts_only:
        flagged = (set(ARITY_CONFLICTS) | set(ARGUMENT_ORDER_CONFLICTS)
                   | set(REFUSE_TO_GENERATE))
        names = [n for n in names if n in flagged]
    return {
        "summary": summary(),
        "matched": len(names),
        "returned": min(len(names), limit),
        "functions": [_describe(n) for n in names[:limit]],
    }


@router.get("/firmware")
def firmware():
    """What one real controller accepts, as opposed to what Fairino documented.

    Measured with the upload validator (a one-line program, no motion or
    execution). `absent` lists documented names that do not exist on this
    firmware.
    """
    return {
        "probed_versions": probed_versions(),
        "firmware": PROBED_FIRMWARE,
        "absent": absent_on(PROBED_FIRMWARE),
        "arity_disagrees_with_manual": arity_disagrees_on(PROBED_FIRMWARE),
        "needs_a_taught_point": needs_a_taught_point(PROBED_FIRMWARE),
        "coverage": "complete: all 282 catalogued names",
        "method": ("the Lua compiler's own verdict, read from the controller "
                   "log via RbLogDownload. Nothing was loaded or executed."),
        "absent_means": ("the compiler said 'attempt to call global X (a nil "
                         "value)'. Names that merely failed a database lookup "
                         "are PRESENT and listed under needs_a_taught_point."),
    }


@router.get("/sections")
def sections():
    """The manual's own grouping -- motion, IO, welding, force, and the rest."""
    return {"sections": by_section()}


@router.get("/conflicts")
def conflicts():
    """Every place the two APIs, or the manual and itself, disagree."""
    return {
        "argument_order": ARGUMENT_ORDER_CONFLICTS,
        "manual_arity": ARITY_CONFLICTS,
        "refused_for_generation": REFUSE_TO_GENERATE,
        "manual_errata": MANUAL_ERRATA,
        "reading": "argument_order entries run and do the wrong thing. "
                   "manual_arity entries cannot be generated safely. "
                   "manual_errata entries fail loudly as a nil call, which "
                   "of the three is the kind you want.",
    }


@router.get("/functions/{name}")
def get_function(name: str):
    """One function, on both sides, with every caveat attached."""
    canonical = resolve(name)
    if canonical is None:
        if name in MANUAL_ERRATA:
            raise HTTPException(404, {
                "message": f"{name} is a misspelling in the vendor manual",
                "detail": MANUAL_ERRATA[name]})
        raise HTTPException(404, f"no such Lua function: {name}")
    out = _describe(canonical)
    if canonical != name:
        out["requested"] = name
        out["errata"] = MANUAL_ERRATA[name]
    d = divergence(canonical)
    if d and d.get("in_rpc"):
        out["rpc"] = d.get("rpc")
        if "arity_differs" in d:
            out["arity_differs"] = d["arity_differs"]
    return out


@router.get("/bridge")
def bridge():
    """Which side each name lives on: `rpc_only` cannot be called
    from Lua, `lua_only` cannot be reached from the gateway."""
    return {"summary": summary(), "in_both": both(),
            "lua_only": lua_only(), "rpc_only": rpc_only()}


class LintRequest(FiniteModel):
    source: str = Field(
        description="the Lua program text to check",
        max_length=512 * 1024)
    check_known_functions: bool = Field(
        default=True,
        description="also flag global calls that this firmware's measured "
                    "function table does not have. Off if your program calls "
                    "into something FWS has not probed.")
    firmware: str | None = Field(
        default=None, max_length=40,
        description="the robot software the program is for, as the "
                    "controller reports it ('v3.9.8'). Left out, the "
                    "program is checked for the controller this gateway is "
                    "connected to.")


@router.post("/lint")
def lint_lua(req: LintRequest):
    """Check a program against what the controller's robot software will
    accept.

    Static and offline: nothing is uploaded, nothing is run, and the
    controller is asked nothing. Meant to be called BEFORE an upload, because
    the controller's own answer to a bad program is either one line in a log
    you have to fetch over a slow channel, or -- worse -- accepting it and
    then silently refusing to start it.

    The program is checked for the robot software in `firmware`; left out,
    for the one the connected controller last reported (`firmware_from` says
    which). Argument counts depend on it: MoveL takes 30 arguments on 3.8.1.1
    and 3.9.8 and 33 on 3.8.5.1, each measured on an arm
    (GET /api/v1/system/support, `lua_calls`). `argument_counts` says what
    the counts were held to.

    Findings carry a severity:

        error    the program will not run, or is known to break the controller:
                 the '%' and '#' operators this parser predates, os/io/require,
                 a bare PrintMsg (absent on v3.8.5.1), a call whose argument
                 count this robot software refused or that differs from the
                 count measured on it.
        warning  it will probably run, but nobody has proven it here: string.*
                 appears in the programs that have run only inside error paths
                 that never fired, error() raised while a move is executing
                 kills that move, and a count from FAIRINO's manual that was
                 never given to this robot software.

    `ok` is true when nothing fatal was found. Warnings do not clear it on
    their own -- read them and decide.
    """
    if req.firmware is not None:
        if fw.FirmwareVersion.parse(req.firmware) is None:
            raise HTTPException(422, (
                f"firmware {req.firmware!r} has no version number in it; "
                "give it as the controller reports it, for example "
                "'v3.9.8', or leave it out"))
        software, source = req.firmware, "request"
    else:
        software = controller_software()
        source = ("controller"
                  if fw.FirmwareVersion.parse(software) is not None else None)
    version = fw.FirmwareVersion.parse(software)
    key = f"v{version}" if version is not None else None
    # The function table: this robot software's own where one was measured.
    # While the robot software is not known, the one measured table is used,
    # as it always was; a known robot software never borrows another's.
    table = LUA_FIRMWARE.get(key if key is not None else PROBED_FIRMWARE)
    known = None
    if req.check_known_functions and table:
        known = {name: entry.documented_arity
                 for name, entry in table.items() if entry.present}
    findings = lint_text(req.source, known, firmware=version)
    problems = fatal(findings)
    return {
        "ok": not problems,
        "firmware": key,
        "firmware_from": source,
        "argument_counts": counts_checked_against(version),
        "function_table": (
            "measured" if table and key is not None
            else f"measured on {PROBED_FIRMWARE}; the robot software here "
                 "is not known" if table
            else "not measured on this firmware: unknown function names "
                 "were not flagged"),
        "errors": len(problems),
        "warnings": len(findings) - len(problems),
        "findings": [
            {"line": f.line, "severity": f.severity, "rule": f.rule,
             "detail": f.detail, "text": f.text.strip()}
            for f in findings
        ],
        "note": (
            "static check only: a clean result means the program breaks none "
            "of the rules FWS knows about, not that it does what you meant."
        ),
    }
