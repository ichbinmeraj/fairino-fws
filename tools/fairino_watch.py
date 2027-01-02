#!/usr/bin/env python3
"""Watch Fairino for new robot software and SDK releases, and say what each
one changes for FWS.

    git clone https://github.com/FAIR-INNOVATION/fairino-python-sdk /tmp/sdk
    python -I tools/fairino_watch.py --sdk /tmp/sdk --out /tmp/findings

Three sources, each checked against what FWS already describes:

  1. SDK tags (one per robot software release). New tags are run through
     tools/gen_firmware_wire.py and the call shapes are diffed against the
     committed fws/protocol/firmware_wire.py. This is the part that matters
     most: a changed shape for a call FWS sends breaks that call.
  2. Fairino's change log (CobotsManual/version_intro). Versions not in
     fws/support_matrix.py are reported with their notes, and the words in
     them that usually touch FWS are pointed out. So is a version the
     matrix describes without a date: it got there from the SDK, before
     the change log had it, and the entry is reported once it is there.
  3. The distributor's download list. Versions offered for download that the
     matrix does not describe are reported.

Writes one Markdown file per release and source into --out; the first line
is the issue title (one per release), the second a marker naming the
source. The weekly workflow (.github/workflows/fairino-watch.yml) opens the
release's issue, or adds a comment when a source reports a release whose
issue exists but does not carry that source's marker yet. A source that
cannot be reached is reported as a warning and does not fail the run.

The SDK checkout and the web pages are untrusted input: the SDK is parsed by
gen_firmware_wire.py with `ast`, never imported; the generated table is read
with ast.literal_eval; page text is only matched with regular expressions and
quoted, never executed.
"""
from __future__ import annotations

import argparse
import ast
import html
import pathlib
import re
import subprocess
import sys
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fws import support_matrix  # noqa: E402
from fws.firmware_api import GATEWAY_SENDS  # noqa: E402
from fws.protocol.firmware_wire import HISTORY, RELEASES  # noqa: E402

CHANGE_LOG = ("https://fairino-doc-en.readthedocs.io/latest/CobotsManual/"
              "version_intro.html")
DOWNLOADS = "https://www.welectron.com/Fairino-Download-Center_EN"

#: Calls FWS does not send today but plans around (upgrade plan).
WATCHED = {"SetRobotStopOnComDisc", "GetRobotStopOnComDisc",
           "GetToolCoordWithID", "GetWObjCoordWithID", "GetTargetPayloadWithID",
           "FT_Control", "FT_Guard", "FT_FindSurface", "MoveL", "MoveJ",
           "ProgramLoad", "SetOutputResetCtlBoxDO", "GetSafetyCode"}

#: Words in a change-log entry that usually mean FWS, the console or the
#: program generator must look again.
TOUCHES = ("8080", "8083", "20003", "20004", "20005", "sdk", "xml", "lua",
           "status", "feedback", "safety", "stop", "collision", "force",
           "ft_", "torque", "backup", "upgrade", "downgrade", "https",
           "certificate", "password", "port", "frame", "payload", "tool",
           "coordinate", "error", "alarm", "fault", "io", "do ", "di ",
           "drag", "speed")


def key(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in v.split("."))


# -- 1. SDK tags -------------------------------------------------------------
def regenerate(sdk: str) -> tuple[tuple, dict]:
    out = subprocess.run(
        [sys.executable, "-I", str(ROOT / "tools" / "gen_firmware_wire.py"),
         sdk], check=True, capture_output=True, text=True).stdout
    releases = history = None
    for node in ast.parse(out).body:
        target = (node.target if isinstance(node, ast.AnnAssign)
                  else node.targets[0] if isinstance(node, ast.Assign)
                  else None)
        if isinstance(target, ast.Name) and node.value is not None:
            if target.id == "RELEASES":
                releases = ast.literal_eval(node.value)
            elif target.id == "HISTORY":
                history = ast.literal_eval(node.value)
    if releases is None or history is None:
        raise RuntimeError("generator output has no RELEASES/HISTORY")
    return releases, history


def shapes_at(history: dict, method: str, version: str):
    cur = None
    for rel, shapes in history.get(method, ()):
        if key(rel) <= key(version):
            cur = tuple(shapes)
    return cur


def sdk_findings(sdk: str) -> list[tuple[str, str, str]]:
    releases, history = regenerate(sdk)
    known = {r[0] for r in RELEASES}
    findings = []
    previous = RELEASES[-1][0]
    for robot, sdk_version, _ in releases:
        if robot in known:
            previous = robot
            continue
        rows = []
        for method in sorted(set(history) | set(HISTORY)):
            before = shapes_at(HISTORY, method, previous)
            after = shapes_at(history, method, robot)
            if before == after:
                continue
            who = ("**FWS sends this**" if method in GATEWAY_SENDS
                   else "watched" if method in WATCHED else "")
            rows.append((0 if who.startswith("**") else 1 if who else 2,
                         f"| `{method}` | {_shape(before)} | {_shape(after)} "
                         f"| {who} |"))
        rows.sort()
        table = "\n".join(r for _, r in rows) or "| (none) | | | |"
        body = (
            f"Fairino published Python SDK {sdk_version} for robot software "
            f"**{robot}**. FWS's call table ends at {RELEASES[-1][0]}.\n\n"
            f"Call shapes that differ from {previous}, calls FWS sends "
            f"first:\n\n| Call | {previous} | {robot} | |\n|---|---|---|---|\n"
            f"{table}\n\n" + _todo(robot))
        findings.append((robot, "sdk", body))
        previous = robot
    return findings


def _shape(s) -> str:
    if s is None:
        return "absent"
    if s == ():
        return "dropped"
    return " or ".join(s)


def _todo(version: str) -> str:
    return (
        "To do:\n"
        "- [ ] Regenerate `fws/protocol/firmware_wire.py` "
        "(`tools/gen_firmware_wire.py`) and `fws/protocol/wire_elements.py` "
        "(`tools/gen_wire_elements.py`), and run the tests\n"
        f"- [ ] Add {version} to `fws/support_matrix.py` with what it changes "
        "for FWS (the test suite fails until you do)\n"
        "- [ ] Check the change log entry for status-frame, Lua, fault-table "
        "and safety changes\n"
        "- [ ] Decide whether it changes the upgrade target\n\n"
        "Nothing is sent to a robot by this check.")


def _todo_once_listed(version: str) -> str:
    return (
        "To do:\n"
        f"- [ ] Give {version} its date in `fws/support_matrix.py`\n"
        "- [ ] Check the change log entry for status-frame, Lua, fault-table "
        "and safety changes, and write what it changes for FWS\n"
        "- [ ] Decide whether it changes the upgrade target\n\n"
        "Nothing is sent to a robot by this check.")


# -- 2. change log -----------------------------------------------------------
def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": "fws-release-watch/1 (+https://github.com)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read(2_000_000).decode("utf-8", "replace")


def text_of(page: str) -> str:
    page = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", page)
    page = re.sub(r"(?i)<br\s*/?>|</(p|li|h\d|tr|div)>", "\n", page)
    page = html.unescape(re.sub(r"<[^>]+>", " ", page))
    return re.sub(r"[ \t]+", " ", page)


VERSION_HEAD = re.compile(r"(?m)^\s*V(\d+\.\d+\.\d+(?:\.\d+)?)\b")


def changelog_sections(text: str) -> dict[str, str]:
    heads = list(VERSION_HEAD.finditer(text))
    out: dict[str, str] = {}
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        v = m.group(1)
        if v not in out:
            out[v] = re.sub(r"\n\s*\n+", "\n", text[m.end():end]).strip()
    return out


def changelog_findings(text: str) -> list[tuple[str, str, str]]:
    """Releases the change log lists and the matrix does not describe, and
    releases the matrix describes without a date. An SDK can be out before
    the change log lists its release (4.0.3 was), so the matrix can have a
    release from the SDK alone; the entry that comes later is the first
    account of what the controller itself changes."""
    newest = max(support_matrix.MATRIX, key=key)
    findings = []
    for v, notes in changelog_sections(text).items():
        described = support_matrix.MATRIX.get(v)
        if described is not None and described.date is None:
            lead = (f"Fairino's change log lists robot software **{v}**. "
                    f"`fws/support_matrix.py` describes it without a date: "
                    f"it was written before the change log had the "
                    f"release.")
            todo = _todo_once_listed(v)
        elif described is not None or key(v) <= key(newest):
            continue
        else:
            lead = (f"Fairino's change log lists robot software **{v}**, "
                    f"which `fws/support_matrix.py` does not describe "
                    f"(newest there: {newest}).")
            todo = _todo(v)
        notes = notes[:6000]
        hits = sorted({w.strip() for w in TOUCHES if w in notes.lower()})
        body = (
            f"{lead}\n\nWords in the entry that usually touch FWS: "
            f"{', '.join(f'`{h}`' for h in hits) or 'none'}\n\n"
            f"Change log entry, as published ({CHANGE_LOG}):\n\n"
            + "\n".join(f"> {line}" for line in notes.splitlines()
                        if line.strip())
            + "\n\n" + todo)
        findings.append((v, "changelog", body))
    return findings


# -- 3. download list --------------------------------------------------------
def download_findings(text: str) -> list[tuple[str, str, str]]:
    newest = max(support_matrix.MATRIX, key=key)
    seen = {m for m in re.findall(r"\bv(\d+\.\d+\.\d+(?:\.\d+)?)\b", text)}
    new = sorted((v for v in seen if key(v) > key(newest)), key=key)
    return [(v, "download",
             f"The distributor's download list ({DOWNLOADS}) offers "
             f"robot software **{v}**; `fws/support_matrix.py` ends at "
             f"{newest}.\n\n" + _todo(v)) for v in new]


def title(version: str) -> str:
    return f"Fairino robot software {version}: review for FWS"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sdk", help="a clone of fairino-python-sdk with tags")
    ap.add_argument("--out", required=True)
    ap.add_argument("--no-web", action="store_true")
    args = ap.parse_args()
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    findings: list[tuple[str, str, str]] = []
    if args.sdk:
        findings += sdk_findings(args.sdk)
    if not args.no_web:
        for name, url, fn in (("change log", CHANGE_LOG, changelog_findings),
                              ("download list", DOWNLOADS, download_findings)):
            try:
                findings += fn(text_of(fetch(url)))
            except Exception as e:
                print(f"::warning::{name} not read: {e}")
    stale = support_matrix.unlisted_in_matrix()
    if stale:
        print(f"::warning::support matrix misses {', '.join(stale)}")

    for version, source, body in findings:
        # One issue per release; each source adds to it once, marked so a
        # later run can tell it was already reported.
        (out / f"{version}__{source}.md").write_text(
            f"{title(version)}\n<!-- fairino-watch:{version}:{source} -->\n"
            f"{body}\n")
        print(f"finding: {version} ({source})")
    print(f"{len(findings)} finding(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
