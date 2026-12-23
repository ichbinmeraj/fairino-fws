"""One install brings the gateway and its console, and the gateway does not
need the console.

`pip install fairino-fws` gives two commands: `fws`, the gateway alone, and
`fws-console`, the same gateway with the operator console mounted at
/console/. The console is built on the gateway and never the other way
round. Nothing under fws/ may import fws_console: `fws` then serves the API
and no page, as it did while the console was a package of its own, and a
change to the page cannot break the gateway.
"""
from __future__ import annotations

import ast
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text())


def test_the_wheel_carries_both_packages():
    packages = PROJECT["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"]
    assert packages == ["fws", "fws_console"]


def test_both_commands_are_installed():
    scripts = PROJECT["project"]["scripts"]
    assert scripts["fws"] == "fws.cli:main"
    assert scripts["fws-console"] == "fws_console.cli:main"


def test_the_page_is_in_the_tree_the_wheel_is_built_from():
    """The wheel takes every file under fws_console/. A page moved out of
    it would leave `fws-console` with nothing to serve."""
    web = ROOT / "fws_console" / "web"
    for name in ("index.html", "css/app.css", "js/main.js", "models/fr5.json"):
        assert (web / name).is_file(), name


def _imported(tree: ast.AST) -> set[str]:
    """Every module a file asks for, by `import`, `from` or by name."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module)
        elif isinstance(node, ast.Call):
            called = node.func
            name = getattr(called, "attr", None) or getattr(called, "id", None)
            if name in ("import_module", "__import__") and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    names.add(first.value)
    return names


def test_nothing_in_the_gateway_imports_the_console():
    asking = []
    files = sorted((ROOT / "fws").rglob("*.py"))
    assert len(files) > 100, "the gateway's own files were not found"
    for path in files:
        tree = ast.parse(path.read_text(), filename=str(path))
        if any(n == "fws_console" or n.startswith("fws_console.")
               for n in _imported(tree)):
            asking.append(str(path.relative_to(ROOT)))
    assert not asking, f"the gateway must not import the console: {asking}"


def test_the_reader_of_imports_sees_every_way_to_ask():
    """The check above is only as good as what it reads."""
    source = (
        "import fws_console\n"
        "import fws_console.cli as c\n"
        "from fws_console import WEB\n"
        "from fws_console.cli import main\n"
        "import importlib\n"
        "importlib.import_module('fws_console.cli')\n"
        "__import__('fws_console')\n"
        "from . import fws_console\n"   # a module of the gateway's own
        "text = 'fws_console'\n"         # a word, not an import
    )
    assert _imported(ast.parse(source)) == {
        "fws_console", "fws_console.cli", "importlib"}


def test_the_gateway_alone_serves_no_page():
    """`fws` is the API and nothing else: no route of the application as it
    is built lies under /console."""
    from fws.app import app

    paths = [getattr(r, "path", "") for r in app.routes]
    assert "/api/v1/system/health" in paths, "the routes were not read"
    assert not [p for p in paths if p.startswith("/console")]
