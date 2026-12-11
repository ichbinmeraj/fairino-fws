"""Regenerate fws/protocol/firmware_wire.py from Fairino's published SDK.

    git clone https://github.com/FAIR-INNOVATION/fairino-python-sdk /tmp/sdk
    python -I tools/gen_firmware_wire.py /tmp/sdk > fws/protocol/firmware_wire.py

Fairino tags one SDK release per robot software release (v2.1.5_robot3.8.5).
For every tag this reads which XML-RPC calls that SDK sends and in what shape,
and writes down only the call names and shapes -- facts about the wire, never
the SDK's source, which must not be committed (see the CI guard).

The SDK checkout is untrusted input: it is parsed with `ast`, never imported
or executed, and read straight from git objects so nothing is checked out.
"""
from __future__ import annotations

import ast
import hashlib
import re
import subprocess
import sys


def git(repo: str, *args: str) -> bytes:
    return subprocess.run(["git", "-C", repo, *args], check=True,
                          capture_output=True).stdout


def key(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


def shape(call: ast.Call) -> str:
    """'12' = twelve arguments, '[33]' = one flat list of 33 values,
    '*' = built at run time."""
    if call.keywords or any(isinstance(a, ast.Starred) for a in call.args):
        return "*"
    if len(call.args) == 1 and isinstance(call.args[0], ast.List):
        if any(isinstance(e, ast.Starred) for e in call.args[0].elts):
            return "*"
        return f"[{len(call.args[0].elts)}]"
    return str(len(call.args))


def calls(source: str) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)):
            continue
        owner = node.func.value
        if (isinstance(owner, ast.Attribute) and owner.attr == "robot"
                and isinstance(owner.value, ast.Name)
                and owner.value.id == "self"):
            found.setdefault(node.func.attr, set()).add(shape(node))
    return found


def shape_order(s: str) -> tuple[int, int]:
    n = re.sub(r"\D", "", s)
    return (0 if s.isdigit() else 1 if s.startswith("[") else 2,
            int(n) if n else 0)


def main(repo: str) -> None:
    releases: dict[str, tuple[str, str, dict[str, set[str]]]] = {}
    for tag in git(repo, "tag").decode().split():
        m = re.fullmatch(r"v?(\d+(?:\.\d+)+)_robot_?v?(\d+(?:\.\d+)+)", tag)
        if not m:
            continue
        sdk, robot = m.group(1), m.group(2)
        paths = [p for p in git(repo, "ls-tree", "-r", "--name-only",
                                tag).decode().splitlines()
                 if re.search(r"(^|/)Robot\.py$", p)]
        if not paths:
            continue
        path = sorted(paths, key=lambda p: ("linux" not in p, p))[0]
        blob = git(repo, "show", f"{tag}:{path}")
        # Two SDK tags can target one robot release; the later SDK wins.
        if robot in releases and key(releases[robot][0]) > key(sdk):
            continue
        releases[robot] = (sdk, hashlib.sha256(blob).hexdigest()[:16],
                           calls(blob.decode("utf-8", "replace")))

    order = sorted(releases, key=key)
    history: dict[str, list[tuple[str, tuple[str, ...]]]] = {}
    for robot in order:
        seen = releases[robot][2]
        for name in sorted(set(history) | set(seen)):
            now = tuple(sorted(seen.get(name, ()), key=shape_order))
            steps = history.setdefault(name, [])
            if (steps[-1][1] if steps else ()) != now:
                steps.append((robot, now))

    w = sys.stdout.write
    w('"""Which XML-RPC calls each Fairino robot software release takes, and '
      'in\nwhat shape -- GENERATED FILE, DO NOT EDIT BY HAND.\n\n'
      'Regenerate with tools/gen_firmware_wire.py (instructions inside).\n\n'
      'Source: the tagged releases of github.com/FAIR-INNOVATION/'
      'fairino-python-sdk,\none tag per robot software release. Only call '
      'names and shapes are recorded.\n\n'
      'A shape is what goes on the wire: "12" is twelve arguments, "[33]" is '
      'one\nflat list of 33 values, "*" is assembled at run time. HISTORY '
      'lists, per\ncall, the release where its shapes first appeared and each '
      'release where they\nchanged; an empty tuple means the SDK stopped '
      'sending it from that release.\n\n'
      'This is what Fairino\'s SDK SENDS, which is evidence about the '
      'firmware and not\na measurement of it. A call the SDK never sends can '
      'still exist on the\ncontroller. fws/firmware.py turns this into '
      'expectations; the live probe in\nfws/capabilities.py stays the '
      'authority.\n"""\n')
    w("from __future__ import annotations\n\n")
    w("# (robot software release, SDK release, sha256 prefix of the SDK "
      "file read)\n")
    w("RELEASES: tuple[tuple[str, str, str], ...] = (\n")
    for robot in order:
        w(f'    ("{robot}", "{releases[robot][0]}", "{releases[robot][1]}"),\n')
    w(")\n\n")
    w("HISTORY: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {\n")
    for name in sorted(history):
        steps = ", ".join(
            f'("{r}", ({"".join(chr(34) + x + chr(34) + "," for x in shapes)}))'
            for r, shapes in history[name])
        w(f'    "{name}": ({steps},),\n')
    w("}\n")


if __name__ == "__main__":
    main(sys.argv[1])
