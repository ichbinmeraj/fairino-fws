#!/usr/bin/env python3
"""Check a release that is started by hand, before anything is built.

    python -I tools/check_release.py --version 0.1.0a29 --commit <40 hex> \\
        [--repo src] [--notes notes.md] [--output "$GITHUB_OUTPUT"]

The release workflow (.github/workflows/release.yml) runs this when it is
started by hand, from the branch the run was started on and against a
checkout of the commit that was named (--repo). A tag is made by somebody
who has the commit in front of them. A run that is started by hand has two
texts typed into a form, and what it publishes to PyPI stays there: a file
name is taken for good. So each text is held against the repository first:

  * the version looks like one, and the commit is a full commit id;
  * the checkout is that commit, and the commit is on master;
  * pyproject.toml at that commit has that version, and CHANGELOG.md has a
    section for it;
  * the repository has no tag v<version>, and PyPI has no such release;
  * master has the notes for the GitHub release,
    .github/release-notes/<version>.md. They are read from master and not
    from the commit: they say what the release did on a real arm, and that
    is known after the commit that is released.

Says what it found. With no problem it writes the notes to --notes and the
line `prerelease=true` or `prerelease=false` to --output, and exits 0. With
one it says each, writes nothing and exits 1. It changes nothing in the
repository and sends nothing but one question to PyPI.

Both texts come from outside: they are matched against a pattern before
anything else is done with them, and git is given them as arguments, never
as a command line.
"""
from __future__ import annotations

import argparse
import pathlib
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable

#: The versions this project gives its releases (VERSIONING.md): three
#: numbers, and for a pre-release an a, b or rc with a number. `\Z`, because
#: `$` also matches before a line feed at the end.
VERSION = re.compile(r"\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?\Z")
COMMIT = re.compile(r"[0-9a-f]{40}\Z")
MASTER = "origin/master"
PYPI = "https://pypi.org/pypi/{name}/{version}/json"
PYPI_TIMEOUT_S = 20.0


def notes_path(version: str) -> str:
    return f".github/release-notes/{version}.md"


def _git(repo: pathlib.Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True,
                          text=True, check=False)


def _show(repo: pathlib.Path, rev: str, path: str) -> str | None:
    """The file at that revision, or None when it has none."""
    done = _git(repo, "show", f"{rev}:{path}")
    return done.stdout if done.returncode == 0 else None


def is_prerelease(version: str) -> bool:
    return re.search(r"(?:a|b|rc)\d+\Z", version) is not None


def notes(version: str, *, repo: pathlib.Path) -> str | None:
    """The notes master has for that release, or None."""
    return _show(repo, MASTER, notes_path(version))


def pypi_has(name: str, version: str) -> bool | None:
    """Whether PyPI has that release: True, False, or None when it could not
    be asked or answered something else."""
    url = PYPI.format(name=name, version=version)
    try:
        with urllib.request.urlopen(url, timeout=PYPI_TIMEOUT_S) as answer:
            return True if answer.status == 200 else None
    except urllib.error.HTTPError as e:
        return False if e.code == 404 else None
    except (urllib.error.URLError, OSError, TimeoutError):
        return None


def problems(version: str, commit: str, *, repo: pathlib.Path,
             pypi_has: Callable[[str, str], bool | None] = pypi_has
             ) -> list[str]:
    """What speaks against publishing that version from that commit; an
    empty list when nothing does."""
    if not VERSION.match(version):
        return [f"{version!r} is no version of this project: it takes three "
                f"numbers and, for a pre-release, a, b or rc with a number "
                f"(0.1.0a29)"]
    if not COMMIT.match(commit):
        return [f"{commit!r} is no full commit id: it takes the 40 "
                f"characters of one, in small letters"]
    found: list[str] = []

    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    if head != commit:
        found.append(f"the commit that is checked out is {head or 'unknown'}, "
                     f"not {commit}")
    on_master = _git(repo, "merge-base", "--is-ancestor", commit, MASTER)
    if on_master.returncode != 0:
        found.append(f"commit {commit} is not on master: a release is made "
                     f"from a commit that was merged")

    name = None
    pyproject = _show(repo, commit, "pyproject.toml")
    if pyproject is None:
        found.append(f"commit {commit} has no pyproject.toml, or does not "
                     f"exist")
    else:
        try:
            project = tomllib.loads(pyproject).get("project", {})
        except tomllib.TOMLDecodeError as e:
            project = {}
            found.append(f"pyproject.toml at {commit} cannot be read: {e}")
        name = project.get("name")
        held = project.get("version")
        if held != version:
            found.append(f"pyproject.toml at {commit} has version {held!r}, "
                         f"not {version}")
        changelog = _show(repo, commit, "CHANGELOG.md") or ""
        section = re.compile(rf"^## \[{re.escape(version)}\]", re.MULTILINE)
        if not section.search(changelog):
            found.append(f"CHANGELOG.md at {commit} has no section "
                         f"## [{version}]")

    tag = _git(repo, "ls-remote", "--tags", "origin", f"refs/tags/v{version}")
    if tag.returncode != 0:
        found.append(f"the repository could not be asked for the tag "
                     f"v{version}: {tag.stderr.strip() or tag.returncode}")
    elif tag.stdout.strip():
        found.append(f"the tag v{version} exists already: that version is "
                     f"released")

    if isinstance(name, str) and name:
        there = pypi_has(name, version)
        if there:
            found.append(f"PyPI has {name} {version} already")
        elif there is None:
            found.append(f"PyPI could not be asked whether it has {name} "
                         f"{version}, so nothing is published")

    text = notes(version, repo=repo)
    if text is None:
        found.append(f"master has no notes for this release: "
                     f"{notes_path(version)}")
    elif not text.strip():
        found.append(f"the notes for this release are empty: "
                     f"{notes_path(version)} on master")
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--version", required=True)
    ap.add_argument("--commit", required=True)
    ap.add_argument("--repo", type=pathlib.Path, default=pathlib.Path("."),
                    help="the checkout of that commit (default: here)")
    ap.add_argument("--notes", type=pathlib.Path,
                    help="write the release's notes to this file")
    ap.add_argument("--output", type=pathlib.Path,
                    help="append prerelease=true|false to this file")
    args = ap.parse_args(argv)

    repo = args.repo.resolve()
    found = problems(args.version, args.commit, repo=repo, pypi_has=pypi_has)
    if found:
        for problem in found:
            print(f"not released: {problem}", file=sys.stderr)
        return 1
    pre = is_prerelease(args.version)
    print(f"{args.version} at {args.commit}: on master, not tagged, not on "
          f"PyPI, notes on master. "
          f"{'A pre-release.' if pre else 'A release.'}")
    if args.notes is not None:
        args.notes.write_text(notes(args.version, repo=repo) or "",
                              encoding="utf-8")
    if args.output is not None:
        with args.output.open("a", encoding="utf-8") as out:
            out.write(f"prerelease={'true' if pre else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
