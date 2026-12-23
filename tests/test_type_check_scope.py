"""What the type check covers, and that its answer is the same in every
checkout.

CI's lint job runs mypy on the modules that reach the wire, and on the two
that decide how far the status frame can be trusted. Two things made its
answer something other than it read:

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

The tests run mypy on a copy of the sources in a temporary directory. No
installed package points at that, so it is the worktree's case wherever the
tests run, CI included.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("mypy")

ROOT = Path(__file__).resolve().parent.parent
TARGETS = ["fws/protocol", "fws/driver.py", "fws/telemetry.py",
           "fws/files.py", "fws/firmware.py", "fws/frames.py",
           "fws/trust.py"]
COMMAND = "mypy " + " ".join(TARGETS)
NOT_ANNOTATED = "\n\ndef _not_annotated(a):\n    return a\n"
WRONG_VALUE = '\n\n_wrong_value: int = "x"\n'
# full_access() returns a bool in fws/access.py; mypy knows that only if it
# read the file.
WRONG_IMPORTED_VALUE = "\n\n_wrong_imported_value: str = full_access()\n"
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
    """The same command with a fault added at the end of three files, and
    one more file that is outside the package and named on the command
    line."""
    where = _copy_of_the_sources(tmp_path_factory.mktemp("faults"))
    for module, fault in (("fws/files.py", NOT_ANNOTATED),
                          ("fws/trust.py", NOT_ANNOTATED),
                          ("fws/driver.py", WRONG_IMPORTED_VALUE),
                          ("fws/access.py", NOT_ANNOTATED + WRONG_VALUE)):
        with open(where / module, "a") as f:
            f.write(fault)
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

    def test_it_passes_where_no_installed_package_points(self, lint):
        code, out = lint
        assert code == 0, out

    def test_every_listed_module_is_in_it(self, lint):
        """warn_unused_configs names a listed module the command does not
        reach, as after a rename."""
        _, out = lint
        assert "unused section" not in out, out


class TestWhereTheStrictFlagsApply:
    @pytest.mark.parametrize("module", ["fws/files.py", "fws/trust.py"])
    def test_in_a_listed_module(self, with_faults, module):
        _, out = with_faults
        assert (module, "no-untyped-def") in _errors(out), out

    def test_not_in_a_module_outside_the_list(self, with_faults):
        """`strict = true` in the override reached this one too."""
        _, out = with_faults
        assert not [e for e in _errors(out)
                    if e[0] == "outside_the_list.py"], out


class TestAModuleTheNamedFilesImport:
    """fws/driver.py imports fws/access.py, which is not in the list."""

    def test_a_fault_in_it_is_not_this_checks_to_report(self, with_faults):
        _, out = with_faults
        assert not [e for e in _errors(out) if e[0] == "fws/access.py"], out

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
                            ("fws/driver.py", "assignment")}, out
