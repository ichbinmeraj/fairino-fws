"""An MCP server for FWS: lets an AI assistant read a Fairino robot and draft
programs for it, through a running gateway.

    pip install "fairino-fws[mcp]"
    fws --simulator &          # or a gateway in front of a real controller
    fws-mcp                    # stdio; FWS_URL and FWS_API_KEY configure it

This server talks to FWS over its HTTP API and never to the controller, so the
gateway's authentication, read-only mode and audit apply unchanged. It
exposes no tool that moves the arm, switches an output, loads or runs a
program, or changes controller configuration. Its only writes are a program
*draft* (`POST /prompt`, which a person must approve in FWS before it can be
deployed) and offline checks (lint, validate, forward kinematics) that change
nothing on the robot. Command tools are deliberately out of scope here: if
they are ever added, they go through the same lease, confirmation and audit as
the HTTP routes, and are off unless the operator turns them on.
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
from typing import Any

from .client import FwsClient, FwsError, Refused

INSTRUCTIONS = """\
You are connected to FWS, a gateway in front of a Fairino FR-series
collaborative robot (or its simulator). Rules:
1. These tools read the robot and draft programs; none of them moves it.
   A person approves and runs programs in FWS, not you.
2. Every value carries an age. Stale data means unknown: say so.
3. A refusal (lease, confirmation, read-only, auth) is an answer. Report it;
   never try to work around it.
4. FWS's stop is a software functional stop, not an emergency stop. FWS
   carries no safety rating. Never describe anything here as a safety function.
5. Fairino firmware versions differ (call shapes, status frame, program
   loading). Check fws_firmware_support before reasoning from an SDK example.
6. Before drafting a program, read the robot's poses, frames and payload, and
   lint any Lua you write with fws_lint_lua.
"""

_PATH = re.compile(r"^/api/v1/[A-Za-z0-9_\-./{}%=&?,:+ ]*\Z")
_MAX_TEXT = 60_000


# What this server calls itself to the gateway, which lists who asked it
# what (GET /api/v1/system/clients). A label and no right.
CLIENT_NAME = "fws-mcp"


def _client() -> FwsClient:
    return FwsClient(os.environ.get("FWS_URL", "http://127.0.0.1:8000"),
                     api_key=os.environ.get("FWS_API_KEY") or None,
                     name=CLIENT_NAME)


def _q(segment: str) -> str:
    return urllib.parse.quote(str(segment), safe="")


def _http(method: str, path: str, body: Any = None) -> str:
    """One HTTP call, answered as text an assistant can read.

    Refusals and an unreachable gateway come back as text too, not as an
    exception: the assistant should see and report them.
    """
    try:
        data = _client().request(method, path, body)
    except Refused as e:
        return json.dumps({"ok": False, "status": e.status,
                           "detail": e.detail, "path": path}, default=str)
    except FwsError as e:
        return json.dumps({"ok": False, "error": str(e), "path": path,
                           "hint": "is the gateway running? (fws --simulator)"})
    text = json.dumps(data, indent=1, default=str)
    if len(text) > _MAX_TEXT:
        text = text[:_MAX_TEXT] + "\n... (cut; narrow the query)"
    return text


def _get(path: str) -> str:
    return _http("GET", path)


# -- tools -----------------------------------------------------------------
# Plain functions, so they can be tested without an MCP runtime.

def fws_overview() -> str:
    """Start here. Gateway health and version, robot identity, mode, and what
    this controller's firmware supports. Call before anything else."""
    out = {}
    for key, path in (("health", "/api/v1/system/health"),
                      ("version", "/api/v1/system/version"),
                      ("robot", "/api/v1/robot"),
                      ("mode", "/api/v1/robot/mode"),
                      ("control", "/api/v1/control")):
        out[key] = json.loads(_get(path))
    return json.dumps(out, indent=1, default=str)


def fws_robot_state() -> str:
    """What the arm is doing now: joints, TCP pose, force/torque, program and
    fault state, mode and whether it is moving, each with its age and how far
    FWS trusts it. Stale values are unknown, not current."""
    state = json.loads(_get("/api/v1/robot/state"))
    if isinstance(state, dict) and state.get("ok") is False:
        return json.dumps(state, default=str)  # unreachable or refused
    out = {"state": state}
    for key, path in (("status", "/api/v1/robot/status"),
                      ("execution", "/api/v1/execution")):
        out[key] = json.loads(_get(path))
    return json.dumps(out, indent=1, default=str)


def fws_firmware_support() -> str:
    """Which Fairino firmware this controller runs and what FWS knows about
    it: call shapes, status frame, how programs load, known gaps."""
    return _get("/api/v1/system/support")


def fws_capabilities() -> str:
    """What this controller actually answers to. `unknown` means FWS could
    not ask, not that the feature is absent."""
    return _get("/api/v1/capabilities")


def fws_current_faults() -> str:
    """Faults active now, decoded into plain words."""
    return _get("/api/v1/errors")


def fws_explain_fault(main_code: int, sub_code: int) -> str:
    """Explain a Fairino fault by its main and sub code: meaning, likely
    cause, and how it is usually cleared."""
    return _get(f"/api/v1/errors/faults/{int(main_code)}/{int(sub_code)}")


def fws_explain_error_code(code: int) -> str:
    """Explain a numeric error code returned by a Fairino SDK/RPC call."""
    return _get(f"/api/v1/errors/codes/{int(code)}")


def fws_alarm_history(limit: int = 20) -> str:
    """Recent latched faults, newest first, kept across gateway restarts."""
    return _get(f"/api/v1/alarms?limit={max(1, min(int(limit), 200))}")


def fws_arm_model() -> str:
    """This arm's kinematic model: link lengths, joint ranges, reach and
    where the numbers come from. The chain is either built in and compared
    with this controller at startup, or fitted to this controller's own
    answers; `fit` says which, and what the comparison found. Pure read."""
    return _get("/api/v1/model")


def fws_frames_and_payload() -> str:
    """The active tool frame, work frame and payload: what the controller
    believes about the tool tip, the part's frame and the tool's mass."""
    out = {}
    for key, path in (("active_frames", "/api/v1/robot/frames/active"),
                      ("tool_frame", "/api/v1/frames/tool"),
                      ("work_frame", "/api/v1/frames/work"),
                      ("payload", "/api/v1/robot/payload"),
                      ("limits", "/api/v1/robot/limits")):
        out[key] = json.loads(_get(path))
    return json.dumps(out, indent=1, default=str)


def fws_list_poses() -> str:
    """Named poses captured on this robot, for use in programs."""
    return _get("/api/v1/poses")


def fws_io() -> str:
    """Digital and analog I/O with their names, as mapped on this cell."""
    return _get("/api/v1/io")


def fws_list_programs() -> str:
    """Lua programs on the controller."""
    return _get("/api/v1/programs")


def fws_read_program(name: str) -> str:
    """The source of one Lua program on the controller."""
    return _get(f"/api/v1/programs/{_q(name)}")


def fws_validate_program(name: str) -> str:
    """Check a program's motion targets against the robot's kinematics and
    soft limits without running it. Read `unchecked` before trusting
    `safe_to_run`."""
    return _http("POST", f"/api/v1/programs/{_q(name)}/validate")


def fws_lint_lua(source: str, check_known_functions: bool = True,
                 firmware: str = "") -> str:
    """Check Lua program text against what the controller's robot software
    will accept. Offline: nothing is uploaded or run. Use on every program you
    write before suggesting it.

    The program is checked for the connected controller's software; the
    answer's `firmware` and `firmware_from` say which. Argument counts differ
    between releases (MoveL takes 30 arguments on some and 33 on others), and
    `argument_counts` says what the counts were held to. To check a program
    meant for another robot, pass its software as `firmware`, for example
    'v3.9.8'."""
    body: dict[str, Any] = {
        "source": source,
        "check_known_functions": bool(check_known_functions)}
    if firmware:
        body["firmware"] = str(firmware)
    return _http("POST", "/api/v1/lua/lint", body)


def fws_lua_function(name: str) -> str:
    """How a Fairino Lua function is called: its arguments, and the firmware
    FWS probed that on (`measured.firmware`). When this controller runs
    another release (fws_firmware_support), the count is documented for it,
    not measured."""
    return _get(f"/api/v1/lua/functions/{_q(name)}")


def fws_forward_kinematics(joints_deg: list[float]) -> str:
    """TCP pose for a joint configuration in degrees. Pure computation, the
    arm does not move."""
    return _http("POST", "/api/v1/motion/preview",
                 [float(j) for j in joints_deg])


def fws_draft_program(prompt: str, dry_run: bool = True) -> str:
    """Draft a program from plain words, using the gateway's own templates and
    checks. Returns a draft only: a person reviews and deploys it in FWS. Needs
    the gateway's prompt feature turned on ([prompt] in fws.toml)."""
    return _http("POST", "/api/v1/prompt",
                 {"prompt": prompt, "dry_run": bool(dry_run)})


def fws_list_drafts() -> str:
    """Program drafts made from prompts, with their check results."""
    return _get("/api/v1/prompt/drafts")


def fws_get(path: str) -> str:
    """Read any FWS GET route under /api/v1 (see /openapi.json for the list),
    for example /api/v1/sanding/readiness or /api/v1/history/motion. GET
    only: this never changes anything."""
    path = path.strip()
    if not _PATH.match(path) or ".." in path:
        return json.dumps({"error": "path must start with /api/v1/ "
                                    "and be a plain route"})
    return _get(path)


TOOLS = [
    fws_overview, fws_robot_state, fws_firmware_support, fws_capabilities,
    fws_current_faults, fws_explain_fault, fws_explain_error_code,
    fws_alarm_history, fws_arm_model, fws_frames_and_payload, fws_list_poses, fws_io,
    fws_list_programs, fws_read_program, fws_validate_program, fws_lint_lua,
    fws_lua_function, fws_forward_kinematics, fws_draft_program,
    fws_list_drafts, fws_get,
]
#: The tools that write anything at all (a draft row in the gateway's own
#: store). Everything else is read-only or pure computation.
WRITES = {"fws_draft_program"}


def build_server():
    """The MCP server, on whichever major version of the `mcp` SDK is
    installed (2.x renamed FastMCP to MCPServer)."""
    try:
        from mcp.server.mcpserver import MCPServer as Server
    except ImportError:  # mcp 1.x
        from mcp.server.fastmcp import FastMCP as Server
    from mcp.types import ToolAnnotations

    server = Server("fws", instructions=INSTRUCTIONS)
    for fn in TOOLS:
        writes = fn.__name__ in WRITES
        server.tool(annotations=ToolAnnotations(
            readOnlyHint=not writes, destructiveHint=False,
            idempotentHint=not writes, openWorldHint=False))(fn)

    @server.resource("fws://rules", name="rules",
                     description="Rules for an assistant using FWS",
                     mime_type="text/plain")
    def rules() -> str:
        return INSTRUCTIONS

    @server.resource("fws://openapi", name="openapi",
                     description="The gateway's full OpenAPI spec",
                     mime_type="application/json")
    def openapi() -> str:
        return _http("GET", "/openapi.json")

    return server


def main() -> None:
    try:
        server = build_server()
    except ImportError:
        raise SystemExit(
            'fws-mcp needs the MCP SDK: pip install "fairino-fws[mcp]"'
        ) from None
    server.run()


if __name__ == "__main__":
    main()
