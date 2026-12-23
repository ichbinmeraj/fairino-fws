#!/usr/bin/env python3
"""Keep the protocol layer on the standard library. Run from CI and by hand.

    python tools/check_protocol_imports.py          # fail on an import from outside
    python tools/check_protocol_imports.py --list   # the files the layer loads

The protocol layer is the part of FWS that speaks to the controller: the
files in ROOTS below. It must stay usable with nothing installed but Python,
so that a script, a test bench or another program can talk to a Fairino
controller without a web framework.

A grep over a list of files held this before, and could not:

  * The list named the layer's own files and not what they import.
    fws/driver.py imports fws/access.py, and fws/telemetry.py imports
    fws/frames.py and fws/trust.py. None of the three was looked at.
  * It looked for four packages by name and called the result "stdlib only".

So this starts from the layer's files, follows every import that stays inside
the package, and looks at every import in every file it reaches. An import
counts wherever it stands: at the top of a file, inside a function, in a
`try`, under `TYPE_CHECKING`. Importing a module runs the `__init__.py` of
each package above it, so those files belong to the layer too.

What it cannot see is a module loaded by name at run time
(`importlib.import_module`). The layer has none.

Exit 0 clean, 1 on an import from outside or one the tool cannot follow.
"""
from __future__ import annotations

import argparse
import ast
import collections
import os
import pathlib
import sys

PACKAGE = "fws"

# The layer's own files. What they import from the package is found, not
# listed.
ROOTS = ("fws/protocol", "fws/driver.py", "fws/telemetry.py", "fws/files.py",
         "fws/firmware.py")

Fault = tuple[str, int, str]            # file, line, the module it imports


def _file_of(root: pathlib.Path, module: str) -> pathlib.Path | None:
    """The file a module of the package is loaded from, if there is one."""
    base = root.joinpath(*module.split("."))
    for path in (base.with_suffix(".py"), base / "__init__.py"):
        if path.is_file():
            return path
    return None


def _module_of(root: pathlib.Path, path: pathlib.Path) -> str:
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imports(module: str, is_package: bool, tree: ast.AST,
             ) -> list[tuple[int, str, list[str]]]:
    """Every import in a file as (line, module, names taken from it), with
    relative imports made absolute."""
    package = module if is_package else module.rpartition(".")[0]
    found: list[tuple[int, str, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(node.lineno, alias.name, []) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            target = node.module or ""
            if node.level:
                above = package.split(".")
                above = above[:len(above) - (node.level - 1)]
                target = ".".join(above + ([target] if target else []))
            found.append((node.lineno, target,
                          [alias.name for alias in node.names]))
    return found


def survey(root: pathlib.Path) -> tuple[dict[str, str | None], list[Fault]]:
    """The files the layer loads, each with the file that led to it (None
    for the layer's own and the package files above them), and the imports
    that leave the standard library and the package."""
    reached: dict[str, str | None] = {}
    faults: list[Fault] = []
    waiting: collections.deque[pathlib.Path] = collections.deque()

    def reach(module: str, through: str | None) -> bool:
        """Queue a module of the package and the packages above it. A file
        keeps the first file that led to it."""
        if _file_of(root, module) is None:
            return False
        parts = module.split(".")
        for n in range(1, len(parts) + 1):
            above = _file_of(root, ".".join(parts[:n]))
            if above is None:
                continue
            name = above.relative_to(root).as_posix()
            if name not in reached:
                reached[name] = through
                waiting.append(above)
        return True

    # All of the layer's own before any import is followed, so that none of
    # them is put down to another that imports it.
    for entry in ROOTS:
        path = root / entry
        files = sorted(path.rglob("*.py")) if path.is_dir() else [path]
        for file in files:
            reach(_module_of(root, file), None)

    # Oldest first: a file is put down to the nearest file that imports it.
    while waiting:
        path = waiting.popleft()
        name = path.relative_to(root).as_posix()
        module = _module_of(root, path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=name)
        for line, target, names in _imports(
                module, path.name == "__init__.py", tree):
            top = target.partition(".")[0]
            if top == PACKAGE:
                if not reach(target, name):
                    faults.append((name, line, target))
                for taken in names:     # `from . import frames`
                    reach(f"{target}.{taken}", name)
            elif top not in sys.stdlib_module_names:
                faults.append((name, line, target))
    return reached, sorted(faults)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=pathlib.Path,
                        default=pathlib.Path(__file__).resolve().parent.parent,
                        help="the checkout to look at (default: this one)")
    parser.add_argument("--list", action="store_true",
                        help="print the files the layer loads and stop")
    args = parser.parse_args(argv[1:])

    reached, faults = survey(args.root)
    if args.list:
        print("\n".join(sorted(reached)))
        return 0
    annotate = os.environ.get("GITHUB_ACTIONS") == "true"
    for file, line, target in faults:
        what = (f"imports {target}, which is neither the standard library "
                f"nor a module of this package")
        print(f"{file}:{line}: {what}")
        if reached[file] is not None:
            print(f"    {file} is in the protocol layer because "
                  f"{reached[file]} imports it")
        if annotate:
            print(f"::error file={file},line={line}::{what}")
    if faults:
        print(f"\n{len(faults)} import(s) from outside. The protocol layer "
              f"must run on the standard library alone.")
        return 1
    print(f"protocol layer imports only the standard library "
          f"({len(reached)} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
