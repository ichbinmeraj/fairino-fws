"""Write the generated tables in docs/firmware-support.md: one row per
release, and the Lua argument counts measured on an arm.

    python tools/gen_firmware_table.py            # rewrite the tables
    python tools/gen_firmware_table.py --check    # exit 1 if they are stale

Both are built from fws/support_matrix.py, the one place firmware facts
live, so the page cannot drift from what the gateway serves at
GET /api/v1/system/support.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fws import firmware as fw  # noqa: E402
from fws import lua_lint  # noqa: E402
from fws import support_matrix as sm  # noqa: E402

PAGE = ROOT / "docs" / "firmware-support.md"
BEGIN = "<!-- firmware-table:begin (tools/gen_firmware_table.py) -->"
END = "<!-- firmware-table:end -->"
LUA_BEGIN = "<!-- lua-counts:begin (tools/gen_firmware_table.py) -->"
LUA_END = "<!-- lua-counts:end -->"


def _status(version: str) -> str:
    builds = [f"{arm}, build {build}"
              for build, arm in sorted(fw.SITE_VERIFIED.items())
              if build == version or build.startswith(version + ".")]
    if builds:
        return "**verified** (" + "; ".join(builds) + ")"
    if version == sm.UPGRADE_TARGET:
        return "upgrade target"
    return "documented"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def table() -> str:
    rows = ["| Robot software | Released | Status | Comms-loss stop "
            "| What it changes for FWS |",
            "|---|---|---|---|---|"]
    for r in reversed(sm._RELEASES):
        d = r.as_dict()
        notes = "<br>".join(_cell(n[0].upper() + n[1:]) + "."
                            for n in r.for_fws) or "Nothing FWS depends on."
        rows.append(f"| {r.version} | {r.date or 'not dated'} "
                    f"| {_status(r.version)} "
                    f"| {'yes' if d['comms_loss_stop'] else 'no'} "
                    f"| {notes} |")
    return "\n".join(rows)


def _counts(values) -> str:
    return ", ".join(str(v) for v in sorted(values))


def lua_table() -> str:
    """One row per build and Lua function: what that build took, what it
    refused, what FAIRINO's Lua manual gives, and how the row is known."""
    rows = ["| Robot software | Lua function | Takes | Refused "
            "| FAIRINO's Lua manual | How it is known |",
            "|---|---|---|---|---|---|"]
    for build, calls in sorted(sm.LUA_CALLS.items(),
                               key=lambda kv: fw._key(kv[0])):
        for name, call in sorted(calls.items()):
            rows.append(
                f"| {build} | `{name}` | {_counts(call.accepted)} "
                f"| {_counts(call.refused) or '-'} "
                f"| {_counts(lua_lint._documented(name)) or 'no count given'} "
                f"| {_cell(call.known_by)}. |")
    return "\n".join(rows)


def _between(page: str, begin: str, end: str, body: str) -> str:
    a, b = page.index(begin), page.index(end)
    return page[:a] + begin + "\n" + body + "\n" + page[b:]


def render(page: str) -> str:
    page = _between(page, BEGIN, END, table())
    return _between(page, LUA_BEGIN, LUA_END, lua_table())


def main(argv: list[str]) -> int:
    page = PAGE.read_text()
    new = render(page)
    if "--check" in argv:
        if new != page:
            print("docs/firmware-support.md is stale: run "
                  "python tools/gen_firmware_table.py")
            return 1
        return 0
    PAGE.write_text(new)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
