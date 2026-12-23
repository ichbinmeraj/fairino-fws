#!/usr/bin/env python3
"""The MCP demo: what an AI assistant sees of a Fairino cell, read-only.

    python examples/05_mcp_demo.py       # starts its own read-only simulator

or, the way an assistant is really set up, in two terminals:

    fws --simulator --read-only
    python examples/05_mcp_demo.py --url http://127.0.0.1:8000

This script is the MCP client an assistant would be. It starts `fws-mcp`
over stdio, lists the tools the server offers, then calls the tool an
assistant reaches for on each question and prints the part of the answer
that matters. Every value printed comes from the running gateway; nothing is
canned. `--raw` prints the full tool results instead.

The last question asks the cell to move. There is no MCP tool for that, and
the script then sends the same request straight to the gateway's HTTP API to
show the second layer: a read-only gateway refuses it with 403. If the
gateway at `--url` is not read-only, the script stops there and sends
nothing.

Unlike examples 02 to 04, nothing here commands the arm, so it is safe to
point at a gateway in front of a real controller. Start that gateway with
`--read-only` too.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import textwrap
import urllib.error
import urllib.request

QUESTIONS = [
    ("What is the arm doing right now?", "fws_robot_state", {}),
    ("Is anything faulted?", "fws_current_faults", {}),
    ("Which firmware is this, and what changes if we upgrade?",
     "fws_firmware_support", {}),
    ("What are this arm's link lengths, and where do they come from?",
     "fws_arm_model", {}),
    ("Is the cell set up safely for unattended work?", "fws_overview", {}),
    ("The pendant showed fault 1/117 earlier. What does it mean?",
     "fws_explain_fault", {"main_code": 1, "sub_code": 117}),
    ("How many arguments does MoveL take in a Lua program here?",
     "fws_lua_function", {"name": "MoveL"}),
]
MOVE_QUESTION = "Jog joint 1 by five degrees."


def _wrap(text: str, indent: str = "      ") -> str:
    return textwrap.fill(str(text), width=88, initial_indent=indent,
                         subsequent_indent=indent)


def _bullet(text: str, mark: str = "-") -> str:
    return textwrap.fill(str(text), width=88, initial_indent=f"      {mark} ",
                         subsequent_indent="        ")


def _line(label: str, value) -> None:
    print(f"    {label:<24} {value}")


# -- what to print from each tool -------------------------------------------

def _state(d: dict) -> None:
    st, s, ex = d["state"], d["status"], d["execution"]
    _line("telemetry age", f"{st['telemetry']['age_s']} s "
                           f"(stale: {st['telemetry']['stale']})")
    _line("program", f"{st['program']['name']} "
                     f"(trust: {st['program']['trust']}); "
                     f"loaded: {ex.get('loaded') or 'none'}")
    for key in ("moving", "mode"):
        _line(key, f"{s[key]['value']} (trust: {s[key]['trust']})")
    _line("joints (deg)", st["joints_deg"])
    _line("TCP (mm, deg)", st["tcp_pose"])
    if s["enabled"]["value"] is None:
        print(_wrap("enabled: unknown -- " + s["enabled"]["why"]))
    else:
        _line("enabled", s["enabled"]["value"])


def _faults(d: dict) -> None:
    f = d["fault"]
    _line("faulted", d["faulted"])
    _line("code", f"{f['code']}: {f['description']}")
    print(_wrap("caveat: " + d["caveat"]))


def _firmware(d: dict) -> None:
    this = d["this_controller"]
    target = d["upgrade_target"]
    SEEN["version"] = this["version"]
    _line("this controller", f"{this['version']} ({this['status']}, "
                             f"arm on site: {this.get('arm_on_site')})")
    _line("comms-loss stop", f"{this['comms_loss_stop']} "
                             f"(available from {d['comms_loss_stop_from']})")
    _line("upgrade target", target)
    pl = this["facts"]["program_load"]
    _line("program loading", f"{pl['value']}, changes from {pl['from']}")
    heading = (f"what changes on the way to {target}"
               if this["version"] != target else "what newer releases change")
    print(f"    {heading} (first note per release; --raw shows all):")
    for rel in this.get("newer_releases", []):
        if rel["for_fws"]:
            print(_bullet(f"{rel['version']}: {rel['for_fws'][0]}"))
        if rel["version"] == target:
            break


def _model(d: dict) -> None:
    _line("model", f"{d['model']}, reach {d['reach_mm']} mm")
    print(_wrap(f"how the chain was measured: {d['measured_how']} "
                f"({d['samples']} samples, worst case "
                f"{d['worst_case_mm']} mm)"))
    fit = d.get("fit")
    print(_wrap("on this controller: "
                + (fit["verdict"] if fit else "not compared yet")))
    for link in d["chain"]:
        _line(link["joint"], f"xyz {link['xyz_mm']} mm")
    _line("flange", f"{d['flange_mm']} mm")
    flange = (fit or {}).get("flange")
    if flange:
        _line("flange on this arm", f"{flange['mm']} mm, from "
                                    f"{flange['from']}")
    _line("joint limits from", d["joint_limits_source"])
    print(_wrap("note: " + d["note"]))


def _overview(d: dict) -> None:
    cfg = d["health"]["config"]
    _line("read-only", cfg["read_only"])
    _line("bound to", f"{cfg['bind']} (loopback only: {cfg['loopback_only']})")
    _line("who holds control", d["control"].get("holders") or "nobody")
    for w in d["health"]["warnings"]:
        print(_bullet(w, "!"))


def _fault(d: dict) -> None:
    _line("code", f"{d['code']} (resettable: {d['resettable']})")
    print(_wrap("meaning: " + d["description"]))
    print(_wrap("what to do: " + d["what_to_do"]))


def _lua(d: dict) -> None:
    counts = d.get("argument_counts") or {}
    here = SEEN.get("version")
    _line("section", d["section"])
    mine = counts.get(here)
    if mine:
        _line(f"on this {here}", f"accepts {mine['accepted']}, "
                                 f"refuses {mine['refused'] or 'none known'}")
        print(_wrap("known by: " + mine["known_by"]))
    else:
        print(_wrap(f"no count has been measured for this controller's "
                    f"software ({here}); the manual gives {d['arity']}, "
                    f"which is documented, not measured"))
    for version, c in counts.items():
        if version != here:
            _line(f"on {version}", f"accepts {c['accepted']}, "
                                   f"refuses {c['refused'] or 'none known'}")

#: What an earlier answer said, for a later answer to be read against.
SEEN: dict = {}

SHOW = {"fws_robot_state": _state, "fws_current_faults": _faults,
        "fws_firmware_support": _firmware, "fws_arm_model": _model,
        "fws_overview": _overview, "fws_explain_fault": _fault,
        "fws_lua_function": _lua}


def _show(tool: str, text: str, raw: bool = False) -> None:
    """Print one tool answer: its summary, or the answer in full when it is
    a refusal, when --raw asks for it, or when the summary does not fit."""
    data = json.loads(text)
    if raw or (isinstance(data, dict) and data.get("ok") is False):
        print(textwrap.indent(text, "    "))
        return
    try:
        SHOW[tool](data)
    except (KeyError, TypeError, AttributeError) as e:
        # An older gateway answers in an older shape. Show what it said
        # instead of failing on the summary.
        print(f"    (no summary: this gateway's answer is not in the shape "
              f"this script expects [{type(e).__name__}: {e}]; the full "
              f"answer follows)")
        print(textwrap.indent(text, "    "))


# -- the run ----------------------------------------------------------------

async def run(url: str, raw: bool) -> int:
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ImportError:
        raise SystemExit('needs the MCP SDK: pip install --pre '
                         '"fairino-fws[mcp]"') from None

    env = dict(os.environ, FWS_URL=url)
    params = StdioServerParameters(command=sys.executable,
                                   args=["-m", "fws.mcp_server"], env=env)
    async with stdio_client(params) as (read, write), \
            ClientSession(read, write) as session:
        init = await session.initialize()
        # by_alias: the same field names on mcp 1.x and 2.x
        name = init.model_dump(by_alias=True)["serverInfo"]["name"]
        print(f"Connected to MCP server '{name}' over stdio; "
              f"gateway {url}\n")
        tools = (await session.list_tools()).tools
        writes = [t.name for t in tools if not t.annotations.model_dump(
            by_alias=True)["readOnlyHint"]]
        print(f"{len(tools)} tools. The only "
              f"one that writes anything: {', '.join(writes) or 'none'}")

        for n, (question, tool, args) in enumerate(QUESTIONS, 1):
            print(f"\n[{n}] {question}")
            shown = ", ".join(f"{k}={v!r}" for k, v in args.items())
            print(f"    -> {tool}({shown})")
            result = await session.call_tool(tool, args)
            _show(tool, result.content[0].text, raw)

        n = len(QUESTIONS) + 1
        print(f"\n[{n}] {MOVE_QUESTION}")
        motion = sorted(t.name for t in tools
                        if any(w in t.name for w in ("jog", "move", "run",
                                                     "enable", "stop")))
        _line("MCP tools that move", motion or "none")
        # The key, when there is one, goes on this read only. The request
        # below is sent without it, so a gateway that asks for a key could
        # never act on it.
        key = os.environ.get("FWS_API_KEY")
        root = urllib.request.Request(
            url + "/", headers={"X-API-Key": key} if key else {})
        try:
            with urllib.request.urlopen(root, timeout=5) as r:
                read_only = json.loads(r.read()).get("read_only") is True
        except (urllib.error.URLError, ValueError) as e:
            print(f"    could not confirm that this gateway is read-only "
                  f"({e}), so the demo stops\n    here and sends nothing.")
            return 2
        if not read_only:
            print("    this gateway is not read-only, so the demo stops "
                  "here and sends nothing.\n    Start it with "
                  "--read-only to see the refusal.")
            return 2
        print("    -> the same request straight to the gateway: "
              "POST /api/v1/motion/jog")
        body = json.dumps({"joint": 1, "direction": 1, "step": 5}).encode()
        req = urllib.request.Request(
            url + "/api/v1/motion/jog", data=body, method="POST",
            headers={"content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                _line("gateway answered", f"{r.status} (it was NOT refused)")
                return 1
        except urllib.error.HTTPError as e:
            detail = json.loads(e.read() or b"{}").get("detail")
            _line("gateway answered", f"HTTP {e.code}")
            print(_wrap(f"detail: {detail}"))
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--url", help="a gateway you started yourself; omit to "
                                 "run against a simulated read-only one")
    p.add_argument("--raw", action="store_true",
                   help="print each tool's full result")
    args = p.parse_args()
    if args.url:
        return asyncio.run(run(args.url.rstrip("/"), args.raw))
    from fws.testing import gateway
    print("· no --url given: starting a simulated read-only gateway "
          "(nothing will move)\n")
    with gateway(**{"server.read_only": True}) as g:
        return asyncio.run(run(g.url.rstrip("/"), args.raw))


if __name__ == "__main__":
    sys.exit(main())
