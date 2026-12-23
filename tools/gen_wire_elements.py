"""Regenerate fws/protocol/wire_elements.py from Fairino's published SDK.

    git clone https://github.com/FAIR-INNOVATION/fairino-python-sdk /tmp/sdk
    python -I tools/gen_wire_elements.py /tmp/sdk > fws/protocol/wire_elements.py

The command registry (fws/protocol/commands.py) types an argument 'any' or
'list' where the SDK hands a whole list to the wire call. The SDK does say
what is in such a list: it coerces it first, `x = list(map(float, x))`, and
the controller's command channel is typed (an FR20 on 3.9.8 answered an
integer in a list of doubles with fault -501). This reads those coercions
and writes down, per argument, a type and nothing else -- never the SDK's
source, which must not be committed (see the CI guard).

Rules, each one chosen so that a doubt leaves the argument out:

  - a list counts only when every binding of its name in the method is the
    same coercion, and the coercion is an earlier statement of a block the
    wire call sits in, so it has always run by then;
  - the same wire call sent with the same argument uncoerced anywhere else
    under that method's name (another branch, a second definition) leaves
    it out;
  - the registry's own SDK release is the one that is read for the table;
    every other tagged release is read too, and an argument that any two
    releases coerce differently is left out and listed under DISAGREE;
  - only commands the registry calls 'simple' (one wire call) are written,
    and only for arguments it types 'any' or 'list'.

The SDK checkout is untrusted input: it is parsed with `ast`, never imported
or executed, and read straight from git objects so nothing is checked out.
"""
from __future__ import annotations

import ast
import hashlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (method, wire call, position in the wire call, the argument as written)
Key = tuple[str, str, int, str]

ELEMENT_TYPES = ("float", "int")


def git(repo: str, *args: str) -> bytes:
    return subprocess.run(["git", "-C", repo, *args], check=True,
                          capture_output=True).stdout


def key(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


def _coercion(node: ast.AST) -> tuple[str, str] | None:
    """('x', 'float') for `x = list(map(float, x))`, else None."""
    if not (isinstance(node, ast.Assign) and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)):
        return None
    name, value = node.targets[0].id, node.value
    if not (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
            and value.func.id == "list" and len(value.args) == 1
            and not value.keywords):
        return None
    inner = value.args[0]
    if not (isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name)
            and inner.func.id == "map" and len(inner.args) == 2
            and not inner.keywords):
        return None
    how, what = inner.args
    if (isinstance(how, ast.Name) and how.id in ELEMENT_TYPES
            and isinstance(what, ast.Name) and what.id == name):
        return name, how.id
    return None


def _bound_names(node: ast.AST) -> list[str]:
    """Every name this node binds, however it does it."""
    targets: list[ast.AST] = []
    if isinstance(node, ast.Assign):
        targets = list(node.targets)
    elif isinstance(node, (ast.AugAssign, ast.AnnAssign, ast.NamedExpr,
                           ast.For, ast.AsyncFor)):
        targets = [node.target]
    elif isinstance(node, (ast.With, ast.AsyncWith)):
        targets = [i.optional_vars for i in node.items if i.optional_vars]
    return [n.id for t in targets for n in ast.walk(t)
            if isinstance(n, ast.Name)]


def _one_kind(fn: ast.FunctionDef) -> dict[str, str]:
    """name -> element type, for the names the method never binds in any
    way but one and the same coercion."""
    kinds: dict[str, set[str]] = {}
    for node in ast.walk(fn):
        found = _coercion(node)
        if found:
            kinds.setdefault(found[0], set()).add(found[1])
            continue
        for name in _bound_names(node):
            kinds.setdefault(name, set()).add("?")
    return {name: next(iter(how)) for name, how in kinds.items()
            if len(how) == 1 and "?" not in how}


def _blocks_in(stmt: ast.stmt) -> list[list[ast.stmt]]:
    """The statement lists nested directly in a compound statement."""
    blocks = [getattr(stmt, field, None)
              for field in ("body", "orelse", "finalbody")]
    blocks += [h.body for h in getattr(stmt, "handlers", ())]
    blocks += [c.body for c in getattr(stmt, "cases", ())]
    return [b for b in blocks if isinstance(b, list) and b
            and all(isinstance(x, ast.stmt) for x in b)]


def _wire_calls(stmt: ast.stmt) -> list[ast.Call]:
    """`self.robot.X(...)` calls in the statement itself, not in the
    statements nested in it."""
    found = []
    todo = [c for c in ast.iter_child_nodes(stmt)
            if not isinstance(c, ast.stmt)]
    while todo:
        node = todo.pop()
        todo.extend(c for c in ast.iter_child_nodes(node)
                    if not isinstance(c, ast.stmt))
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)):
            continue
        owner = node.func.value
        if (isinstance(owner, ast.Attribute) and owner.attr == "robot"
                and isinstance(owner.value, ast.Name)
                and owner.value.id == "self"):
            found.append(node)
    return found


def stated(source: str) -> dict[Key, str]:
    """What the SDK says it sends, for the arguments it says it for:
    '[float]' or '[int]' for a coerced list handed over whole, 'float' or
    'int' for one element of such a list (`pos[0]`).

    A coercion speaks for a wire call when it is an earlier statement of a
    block the call sits in, however deep, so it has always run by then."""
    out: dict[Key, str] = {}
    unstated: set[Key] = set()

    def block(fn: ast.FunctionDef, kinds: dict[str, str],
              stmts: list[ast.stmt], coerced: frozenset[str]) -> None:
        done = set(coerced)
        for stmt in stmts:
            found = _coercion(stmt)
            if found and found[0] in kinds:
                done.add(found[0])
                continue
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                continue        # read on its own, with nothing coerced
            for call in _wire_calls(stmt):
                if call.keywords or any(isinstance(a, ast.Starred)
                                        for a in call.args):
                    continue
                for index, arg in enumerate(call.args):
                    one = (isinstance(arg, ast.Subscript)
                           and isinstance(arg.slice, ast.Constant)
                           and type(arg.slice.value) is int)
                    name = arg.value if one else arg
                    if not isinstance(name, ast.Name):
                        continue
                    k = (fn.name, call.func.attr, index, ast.unparse(arg))
                    if name.id not in done:
                        unstated.add(k)
                        continue
                    spec = kinds[name.id] if one else f"[{kinds[name.id]}]"
                    if out.setdefault(k, spec) != spec:
                        unstated.add(k)
            for nested in _blocks_in(stmt):
                block(fn, kinds, nested, frozenset(done))

    for fn in ast.walk(ast.parse(source)):
        if isinstance(fn, ast.FunctionDef):
            block(fn, _one_kind(fn), fn.body, frozenset())
    return {k: spec for k, spec in out.items() if k not in unstated}


def agreed(base: str, stated: dict[str, dict[Key, str]],
           ) -> tuple[dict[Key, str], dict[Key, dict[str, list[str]]]]:
    """(kept, dropped): the base release's arguments that no other release
    coerces differently, and for the others who says what."""
    kept: dict[Key, str] = {}
    dropped: dict[Key, dict[str, list[str]]] = {}
    for k, spec in stated[base].items():
        says: dict[str, list[str]] = {}
        for release in sorted(stated, key=key):
            other = stated[release].get(k)
            if other is not None:
                says.setdefault(other, []).append(release)
        if len(says) == 1:
            kept[k] = spec
        else:
            dropped[k] = says
    return kept, dropped


def _spans(releases: list[str], order: list[str]) -> str:
    """'3.8.5 to 3.9.6' for releases that follow each other in `order`."""
    runs: list[list[str]] = []
    for release in sorted(releases, key=key):
        if runs and order.index(release) == order.index(runs[-1][-1]) + 1:
            runs[-1].append(release)
        else:
            runs.append([release])
    return ", ".join(r[0] if len(r) == 1 else f"{r[0]} to {r[-1]}"
                     for r in runs)


def main(repo: str) -> None:
    sys.path.insert(0, str(ROOT))
    from fws.protocol.commands import COMMANDS

    header = (ROOT / "fws" / "protocol" / "commands.py").read_text(
        encoding="utf-8")[:1200]
    m = re.search(r"sha256: ([0-9a-f]{64})", header)
    if not m:
        raise SystemExit("commands.py does not name the SDK file it was "
                         "extracted from")
    registry_digest = m.group(1)

    # robot release -> (SDK release, sha256 of the file, what it states)
    releases: dict[str, tuple[str, str, dict[Key, str]]] = {}
    for tag in git(repo, "tag").decode().split():
        t = re.fullmatch(r"v?(\d+(?:\.\d+)+)_robot_?v?(\d+(?:\.\d+)+)", tag)
        if not t:
            continue
        sdk, robot = t.group(1), t.group(2)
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
        releases[robot] = (sdk, hashlib.sha256(blob).hexdigest(),
                           stated(blob.decode("utf-8", "replace")))

    base = [r for r, (_, digest, _) in releases.items()
            if digest == registry_digest]
    if len(base) != 1:
        raise SystemExit(
            f"{len(base)} tagged releases carry the file the registry was "
            f"extracted from (sha256 {registry_digest[:16]}); expected one")
    order = sorted(releases, key=key)
    kept, dropped = agreed(base[0], {r: releases[r][2] for r in order})

    elements: dict[str, tuple[str, ...]] = {}
    disagree: list[tuple[str, str, str]] = []
    for name in sorted(COMMANDS):
        cmd = COMMANDS[name]
        if cmd.kind != "simple" or len(cmd.wire_types) != cmd.arity:
            continue
        specs = []
        for index, (arg, declared) in enumerate(
                zip(cmd.wire_args, cmd.wire_types, strict=True)):
            k = (cmd.python_name, cmd.wire_name, index, arg)
            if declared not in ("any", "list"):
                specs.append("")
                continue
            specs.append(kept.get(k, ""))
            if k in dropped:
                disagree.append((name, arg, "; ".join(
                    f"{spec} in {_spans(who, order)}"
                    for spec, who in sorted(
                        dropped[k].items(),
                        key=lambda item: key(item[1][0])))))
        if any(specs):
            elements[name] = tuple(specs)

    w = sys.stdout.write
    w('"""What Fairino\'s SDK sends inside the list arguments of a wire call '
      '--\nGENERATED FILE, DO NOT EDIT BY HAND.\n\n'
      'Regenerate with tools/gen_wire_elements.py (instructions inside).\n\n'
      'The command registry types an argument "any" or "list" where the SDK '
      'hands a\nwhole list to the wire call. The SDK coerces such a list '
      'first, and the\ncontroller\'s command channel is typed: an FR20 on '
      'robot software 3.9.8\nanswered an integer in a list of doubles with '
      'fault -501. ELEMENTS keeps,\nper command and parallel to its wire '
      'arguments, what that coercion says:\n\n'
      '    "[float]"  a list of doubles         "[int]"  a list of integers\n'
      '    "float"    one element of a list of doubles, sent on its own\n'
      '    "int"      one element of a list of integers, sent on its own\n'
      '    ""         nothing recorded: the registry\'s own type stands\n\n'
      'Only commands with one wire call are listed, and only arguments the '
      'registry\ntypes "any" or "list". A list the SDK assembles value by '
      'value at the call\n(SetAdmittanceParams, for one) is not recorded '
      'here: it goes out as the\ncaller wrote it.\n\n'
      'Source: the SDK release the registry itself was extracted from '
      '(SOURCE), in\nthe tagged releases of github.com/FAIR-INNOVATION/'
      'fairino-python-sdk. Every\nother tagged release was read as well; an '
      'argument that two releases coerce\ndifferently is left out and listed '
      'under DISAGREE.\n\n'
      'This is what Fairino\'s SDK SENDS, which is evidence about the '
      'controller and\nnot a measurement of it.\n"""\n')
    w("from __future__ import annotations\n\n")
    w("# (robot software release, SDK release, sha256 prefix of the SDK "
      "file read)\n")
    w(f'SOURCE: tuple[str, str, str] = ("{base[0]}", '
      f'"{releases[base[0]][0]}", "{registry_digest[:16]}")\n\n')
    w("ELEMENTS: dict[str, tuple[str, ...]] = {\n")
    for name, specs in elements.items():
        inner = ", ".join(f'"{s}"' for s in specs)
        w(f'    "{name}": ({inner}{"," if len(specs) == 1 else ""}),\n')
    w("}\n\n")
    w("# (command, argument, what the releases coerce it to)\n")
    w("DISAGREE: tuple[tuple[str, str, str], ...] = (\n")
    for name, arg, text in disagree:
        w(f'    ("{name}", "{arg}", "{text}"),\n')
    w(")\n")


if __name__ == "__main__":
    main(sys.argv[1])
