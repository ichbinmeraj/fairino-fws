"""What the type check covers, and that its answer is the same in every
checkout.

CI's lint job runs mypy on the protocol layer and on what it loads from the
rest of the package. Two things made its answer something other than it
read:

- `strict = true` in the per-module override turned the strict flags on for
  every module, listed or not (mypy 2.5). The flags are written out now.
- A module the named files import was reported in one checkout and not in
  another. mypy says nothing about such a module when it lies under a
  directory on the Python path of the interpreter it looks at, and CI's
  editable install puts the checkout there. So the lint job passed while the
  same command, run in a git worktree that the installed package did not
  point at, reported 12 errors in fws/frames.py and fws/trust.py, which it
  then only reached by import. `follow_imports = "silent"` now gives every
  checkout CI's answer, and those two files are named in the command.

The list is kept by hand, in six places. Tests hold the six to each
other and the list to what the layer loads: every file
tools/check_protocol_imports.py finds is in it.

The tests run mypy on a copy of the sources in a temporary directory. No
installed package points at that, so it is the worktree's case wherever the
tests run, CI included.
"""
from __future__ import annotations

import ast
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

pytest.importorskip("mypy")

ROOT = Path(__file__).resolve().parent.parent
TARGETS = ["fws/protocol", "fws/driver.py", "fws/telemetry.py",
           "fws/files.py", "fws/firmware.py", "fws/frames.py",
           "fws/trust.py", "fws/access.py", "fws/finite.py",
           "fws/status_loss.py"]
COMMAND = "mypy " + " ".join(TARGETS)
NOT_ANNOTATED = "\n\ndef _not_annotated(a):\n    return a\n"
WRONG_VALUE = '\n\n_wrong_value: int = "x"\n'
# A module no file of the repository is: outside the list, and imported by
# a file in it. answer() returns a bool; mypy knows that only if it read
# the file.
PLANTED = "fws/planted_outside.py"
PLANTED_SOURCE = ("def answer() -> bool:\n    return True\n"
                  + NOT_ANNOTATED + WRONG_VALUE)
WRONG_IMPORTED_VALUE = ("\n\nfrom .planted_outside import answer\n\n"
                        "_wrong_imported_value: str = answer()\n")
ERROR = re.compile(r"^(?P<file>[^:\n]+):\d+: error: .*\[(?P<code>[a-z-]+)\]$",
                   re.M)


def _copy_of_the_sources(dest: Path) -> Path:
    for src in (ROOT / "fws").rglob("*.py"):
        out = dest / src.relative_to(ROOT)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, out)
    shutil.copyfile(ROOT / "pyproject.toml", dest / "pyproject.toml")
    return dest


def _mypy(where: Path, *args: str) -> tuple[int, str]:
    done = subprocess.run(
        [sys.executable, "-m", "mypy", "--config-file", "pyproject.toml",
         "--cache-dir", str(where / ".mypy_cache"), *args],
        cwd=where, capture_output=True, text=True, timeout=600)
    return done.returncode, done.stdout + done.stderr


def _errors(out: str) -> set[tuple[str, str]]:
    return {(m["file"], m["code"]) for m in ERROR.finditer(out)}


@pytest.fixture(scope="module")
def lint(tmp_path_factory):
    """The lint job's command on the sources as they are."""
    return _mypy(_copy_of_the_sources(tmp_path_factory.mktemp("lint")),
                 *TARGETS)


@pytest.fixture(scope="module")
def with_faults(tmp_path_factory):
    """The same command with a fault added at the end of four files, a
    module planted beside them that one of them imports, and one more file
    that is outside the package and named on the command line."""
    where = _copy_of_the_sources(tmp_path_factory.mktemp("faults"))
    for module, fault in (("fws/files.py", NOT_ANNOTATED),
                          ("fws/trust.py", NOT_ANNOTATED),
                          ("fws/access.py", NOT_ANNOTATED),
                          ("fws/driver.py", WRONG_IMPORTED_VALUE)):
        with open(where / module, "a") as f:
            f.write(fault)
    (where / PLANTED).write_text(PLANTED_SOURCE)
    (where / "outside_the_list.py").write_text(NOT_ANNOTATED.lstrip())
    return _mypy(where, *TARGETS, "outside_the_list.py")


class TestTheLintJobsCommand:
    def test_ci_runs_the_command_checked_here(self):
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
        assert f"run: {COMMAND}\n" in ci

    @pytest.mark.parametrize("guide", ["AGENTS.md", "CONTRIBUTING.md"])
    def test_a_guide_names_the_command_ci_runs(self, guide):
        """Neither guide named it, so a change could pass every command a
        guide gave and still fail the lint job."""
        assert f"\n{COMMAND}\n" in (ROOT / guide).read_text()

    def test_the_pull_request_template_names_the_command_ci_runs(self):
        """Its checklist names what a change is to pass before its pull
        request is opened. No test held it, so the list could grow and the
        template keep the shorter one."""
        template = (ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text()
        assert f"- [ ] `{COMMAND}`\n" in template

    def test_it_passes_where_no_installed_package_points(self, lint):
        code, out = lint
        assert code == 0, out

    def test_every_listed_module_is_in_it(self, lint):
        """warn_unused_configs names a listed module the command does not
        reach, as after a rename."""
        _, out = lint
        assert "unused section" not in out, out

    def test_every_file_of_it_is_a_listed_module(self):
        """The other way round has no warning: a file in the command and
        not in the override is checked, and not strictly. A trial that left
        a new file out of the override passed every test (23 Dec 2026)."""
        overrides = tomllib.loads(
            (ROOT / "pyproject.toml").read_text())["tool"]["mypy"]["overrides"]
        assert len(overrides) == 1, "which of them holds the strict flags?"
        named = [t[:-3].replace("/", ".") if t.endswith(".py")
                 else t.replace("/", ".") + ".*" for t in TARGETS]
        assert sorted(overrides[0]["module"]) == sorted(named)


class TestTheListCoversTheProtocolLayer:
    def test_every_file_the_layer_loads_is_in_the_list(self):
        """The list is kept by hand, and what the layer's files import was
        not in it: fws/driver.py imports fws/access.py, which nothing
        checked strictly (23 Dec 2026). What the layer loads is found by
        tools/check_protocol_imports.py. A package file that holds no code
        needs no check."""
        done = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "check_protocol_imports.py"),
             "--list"], capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stdout + done.stderr

        def holds_code(file: str) -> bool:
            return any(not (isinstance(node, ast.Expr)
                            and isinstance(node.value, ast.Constant))
                       for node in ast.parse((ROOT / file).read_text()).body)

        outside = [f for f in done.stdout.split() if holds_code(f)
                   and not any(f == t or f.startswith(t + "/")
                               for t in TARGETS)]
        assert not outside, (
            f"the protocol layer loads {outside}; add them to TARGETS here, "
            "to the override in pyproject.toml, and to the mypy command in "
            "ci.yml, AGENTS.md, CONTRIBUTING.md and the pull request "
            "template")


class TestWhereTheStrictFlagsApply:
    @pytest.mark.parametrize("module", ["fws/files.py", "fws/trust.py",
                                        "fws/access.py"])
    def test_in_a_listed_module(self, with_faults, module):
        _, out = with_faults
        assert (module, "no-untyped-def") in _errors(out), out

    def test_not_in_a_module_outside_the_list(self, with_faults):
        """`strict = true` in the override reached this one too."""
        _, out = with_faults
        assert not [e for e in _errors(out)
                    if e[0] == "outside_the_list.py"], out


class TestAModuleTheNamedFilesImport:
    """In the copy, fws/driver.py imports a module planted beside it that
    is not in the list. The repository has no such module: a test above
    holds the list to everything the layer loads."""

    def test_a_fault_in_it_is_not_this_checks_to_report(self, with_faults):
        _, out = with_faults
        assert not [e for e in _errors(out) if e[0] == PLANTED], out

    def test_its_types_are_still_read(self, with_faults):
        """Silent, not skipped: a named file that misuses something it
        imports is still caught."""
        _, out = with_faults
        assert ("fws/driver.py", "assignment") in _errors(out), out


def test_the_planted_faults_are_all_that_is_reported(with_faults):
    code, out = with_faults
    assert code == 1, out
    assert _errors(out) == {("fws/files.py", "no-untyped-def"),
                            ("fws/trust.py", "no-untyped-def"),
                            ("fws/access.py", "no-untyped-def"),
                            ("fws/driver.py", "assignment")}, out
