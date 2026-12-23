"""The protocol layer runs on the standard library alone, and a tool holds
it to that: tools/check_protocol_imports.py.

CI had a grep for this, over a list of files kept by hand. The list named
the files of the layer and not what they import, so fws/access.py,
fws/frames.py and fws/trust.py were never looked at (23 Dec 2026), and the
grep looked for four web packages while its message said "stdlib only".

The tool starts from the layer's files, follows every import that stays
inside the package, and looks at every import of every file it reaches.
Each test here plants one fault in a copy of the sources and runs the tool
on the copy.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "check_protocol_imports.py"
REASON = "    {} is in the protocol layer because {} imports it\n"


def _run(root: Path, *args: str, actions: bool = False
         ) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
    if actions:
        env["GITHUB_ACTIONS"] = "true"
    done = subprocess.run(
        [sys.executable, str(TOOL), "--root", str(root), *args],
        capture_output=True, text=True, timeout=120, env=env)
    return done.returncode, done.stdout + done.stderr


@pytest.fixture
def copy(tmp_path):
    """The package's sources, to plant a fault in."""
    shutil.copytree(ROOT / "fws", tmp_path / "fws",
                    ignore=shutil.ignore_patterns("__pycache__"))
    return tmp_path


def _add(root: Path, file: str, text: str) -> int:
    """Append text to a file of the copy. Returns the line it starts on."""
    path = root / file
    before = path.read_text() if path.exists() else ""
    path.write_text(before + text)
    return before.count("\n") + 1 + (len(text) - len(text.lstrip("\n")))


class TestTheRepository:
    def test_the_layer_imports_only_the_standard_library(self):
        code, out = _run(ROOT)
        assert code == 0, out

    def test_ci_runs_the_tool(self):
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
        assert "run: python tools/check_protocol_imports.py\n" in ci

    def test_the_copy_is_clean_before_a_fault_is_planted(self, copy):
        code, out = _run(copy)
        assert code == 0, out


class TestAnImportFromOutsideIsFound:
    def test_in_a_file_of_the_layer(self, copy):
        line = _add(copy, "fws/driver.py", "\nimport fastapi\n")
        code, out = _run(copy)
        assert code == 1
        assert f"fws/driver.py:{line}: imports fastapi" in out

    @pytest.mark.parametrize("file", ["fws/access.py", "fws/frames.py",
                                      "fws/trust.py"])
    def test_in_a_file_the_layer_imports(self, copy, file):
        """The three the grep's list never named."""
        line = _add(copy, file, "\nfrom pydantic import BaseModel\n")
        code, out = _run(copy)
        assert code == 1
        assert f"{file}:{line}: imports pydantic" in out

    def test_two_imports_away(self, copy):
        _add(copy, "fws/telemetry.py", "\nfrom . import planted_near\n")
        _add(copy, "fws/planted_near.py", "from .planted_far import X\n")
        _add(copy, "fws/planted_far.py", "import starlette\nX = 1\n")
        code, out = _run(copy)
        assert code == 1
        assert "fws/planted_far.py:1: imports starlette" in out

    def test_inside_a_function(self, copy):
        """An import that runs only when the function is called is still
        what the layer needs."""
        line = _add(copy, "fws/trust.py",
                    "\n\ndef _late():\n    import uvicorn\n    return uvicorn\n")
        code, out = _run(copy)
        assert code == 1
        assert f"fws/trust.py:{line + 1}: imports uvicorn" in out

    def test_in_the_package_file_every_module_loads(self, copy):
        """Importing fws.driver runs fws/__init__.py first."""
        line = _add(copy, "fws/__init__.py", "\nimport fastapi\n")
        code, out = _run(copy)
        assert code == 1
        assert f"fws/__init__.py:{line}: imports fastapi" in out

    def test_in_the_package_file_above_a_module_it_imports(self, copy):
        """Importing fws.planted.inner runs fws/planted/__init__.py first,
        though no import names that file."""
        _add(copy, "fws/telemetry.py", "\nfrom .planted.inner import X\n")
        (copy / "fws" / "planted").mkdir()
        _add(copy, "fws/planted/inner.py", "X = 1\n")
        _add(copy, "fws/planted/__init__.py", "import fastapi\n")
        code, out = _run(copy)
        assert code == 1
        assert "fws/planted/__init__.py:1: imports fastapi" in out
        assert REASON.format("fws/planted/__init__.py",
                             "fws/telemetry.py") in out

    def test_when_it_is_no_web_framework(self, copy):
        """The grep looked for fastapi, pydantic, uvicorn and starlette, and
        said "stdlib only"."""
        line = _add(copy, "fws/files.py", "\nimport requests\n")
        code, out = _run(copy)
        assert code == 1
        assert f"fws/files.py:{line}: imports requests" in out

    def test_through_a_module_of_the_package_outside_the_layer(self, copy):
        """fws/app.py imports fastapi, rightly. Once a file of the layer
        imports fws/app.py, that is the layer's import too."""
        _add(copy, "fws/driver.py",
             "\n\ndef _late():\n    from . import app\n    return app\n")
        code, out = _run(copy)
        assert code == 1
        assert "fws/app.py:" in out and "imports fastapi" in out
        assert "fws/driver.py" in out.split("fws/app.py:", 1)[1]

    def test_every_one_is_named(self, copy):
        a = _add(copy, "fws/access.py", "\nimport fastapi\n")
        b = _add(copy, "fws/frames.py", "\nimport pydantic\n")
        code, out = _run(copy)
        assert code == 1
        assert f"fws/access.py:{a}: imports fastapi" in out
        assert f"fws/frames.py:{b}: imports pydantic" in out


class TestWhyAFileIsLookedAt:
    """A fault in a file that is not the layer's own says which file brought
    it in. The first version said it of the layer's own files too, of any
    that another one imports (seen in review, 23 Dec 2026)."""

    def test_a_file_the_layer_imports_names_the_file_that_imports_it(
            self, copy):
        _add(copy, "fws/files.py", "\nfrom . import planted\n")
        _add(copy, "fws/planted.py", "import fastapi\n")
        code, out = _run(copy)
        assert code == 1
        assert REASON.format("fws/planted.py", "fws/files.py") in out

    def test_a_file_of_the_layer_is_given_no_reason(self, copy):
        """fws/driver.py imports fws/protocol/commands.py, and that is not
        why the file is looked at."""
        line = _add(copy, "fws/protocol/commands.py", "\nimport fastapi\n")
        code, out = _run(copy)
        assert code == 1
        assert f"fws/protocol/commands.py:{line}: imports fastapi" in out
        assert "because" not in out

    def test_nor_is_the_package_file_above_the_layer(self, copy):
        """Whatever a file of the layer imports from the package, fws/
        __init__.py has run before it."""
        line = _add(copy, "fws/__init__.py", "\nimport fastapi\n")
        code, out = _run(copy)
        assert code == 1
        assert f"fws/__init__.py:{line}: imports fastapi" in out
        assert "because" not in out

    def test_the_file_named_is_the_nearest_to_the_layer(self, copy):
        """A file of the layer imports it, and so does a file that only
        another one brought in. The reader is told of the first."""
        _add(copy, "fws/firmware.py", "\nfrom . import planted_between\n")
        _add(copy, "fws/planted_between.py", "from . import planted\n")
        _add(copy, "fws/driver.py", "\nfrom . import planted\n")
        _add(copy, "fws/planted.py", "import fastapi\n")
        code, out = _run(copy)
        assert code == 1
        assert REASON.format("fws/planted.py", "fws/driver.py") in out
        assert "planted_between.py imports it" not in out


class TestWhatIsNotAFault:
    def test_the_standard_library(self, copy):
        _add(copy, "fws/trust.py",
             "\nimport sqlite3\nfrom concurrent.futures import Future\n")
        code, out = _run(copy)
        assert code == 0, out

    def test_the_package_by_its_full_name(self, copy):
        _add(copy, "fws/trust.py",
             "\nimport fws.frames\nfrom fws import access\n")
        code, out = _run(copy)
        assert code == 0, out

    def test_a_web_framework_outside_the_layer(self, copy):
        """Nothing of the layer imports this file."""
        _add(copy, "fws/planted_alone.py", "import fastapi\n")
        code, out = _run(copy)
        assert code == 0, out


class TestWhatTheLayerLoads:
    def test_the_files_are_listed(self):
        code, out = _run(ROOT, "--list")
        assert code == 0, out
        files = out.split()
        assert "fws/driver.py" in files and "fws/__init__.py" in files
        assert "fws/protocol/__init__.py" in files
        assert "fws/app.py" not in files
        assert files == sorted(files)

    def test_a_module_a_file_of_the_layer_starts_to_import_is_listed(
            self, copy):
        _add(copy, "fws/telemetry.py", "\nfrom .planted import X\n")
        _add(copy, "fws/planted.py", "X = 1\n")
        code, out = _run(copy, "--list")
        assert code == 0, out
        assert "fws/planted.py" in out.split()

    def test_an_import_of_the_package_that_names_no_file_is_an_error(
            self, copy):
        """The tool cannot vouch for a module it cannot find."""
        line = _add(copy, "fws/telemetry.py", "\nfrom .not_there import X\n")
        code, out = _run(copy)
        assert code == 1
        assert f"fws/telemetry.py:{line}: imports fws.not_there" in out


class TestInGitHubActions:
    def test_a_fault_is_an_annotation_too(self, copy):
        """A job's log needs a sign-in to read. An annotation does not."""
        line = _add(copy, "fws/access.py", "\nimport fastapi\n")
        code, out = _run(copy, actions=True)
        assert code == 1
        assert f"::error file=fws/access.py,line={line}::" in out

    def test_no_annotation_elsewhere(self, copy):
        _add(copy, "fws/access.py", "\nimport fastapi\n")
        _, out = _run(copy)
        assert "::error" not in out
