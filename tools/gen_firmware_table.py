"""Write the per-release table in docs/firmware-support.md.

    python tools/gen_firmware_table.py            # rewrite the table
    python tools/gen_firmware_table.py --check    # exit 1 if it is stale

The table is built from fws/support_matrix.py, the one place firmware facts
live, so the page cannot drift from what the gateway serves at
GET /api/v1/system/support.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fws import firmware as fw  # noqa: E402
from fws import support_matrix as sm  # noqa: E402

PAGE = ROOT / "docs" / "firmware-support.md"
BEGIN = "<!-- firmware-table:begin (tools/gen_firmware_table.py) -->"
END = "<!-- firmware-table:end -->"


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


def render(page: str) -> str:
    a, b = page.index(BEGIN), page.index(END)
    return page[:a] + BEGIN + "\n" + table() + "\n" + page[b:]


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
