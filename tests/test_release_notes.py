"""A release is a version number, a dated changelog section and the pins the
docs tell people to copy. They are written by hand in several files; these
tests fail when one of them is left behind."""
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]

#: The pages that tell a reader what to install.
PAGES = [ROOT / "README.md", ROOT / "ros2" / "README.md",
         *sorted((ROOT / "docs").rglob("*.md"))]

PIN = re.compile(r"fairino-fws(?:\[[a-z,]+\])?==([0-9][0-9a-z.]*[0-9a-z])")


def pins():
    found = []
    for page in PAGES:
        for n, line in enumerate(page.read_text().splitlines(), 1):
            found += [(f"{page.relative_to(ROOT)}:{n}", m.group(1))
                      for m in PIN.finditer(line)]
    return found


def test_the_docs_pin_the_release_they_describe():
    stale = [(where, v) for where, v in pins() if v != VERSION]
    assert not stale, f"pins that are not {VERSION}: {stale}"


def test_the_pin_check_reads_the_pages_that_carry_a_pin():
    # A check that finds no pin at all would pass for the wrong reason.
    pages = {where.split(":")[0] for where, _ in pins()}
    assert {"README.md", "docs/quickstart.md", "docs/python-client.md",
            "docs/reference-and-deployment.md", "docs/index.md"} <= pages


def test_the_changelog_has_a_dated_section_for_this_version():
    log = (ROOT / "CHANGELOG.md").read_text()
    heads = re.findall(r"^## \[([^\]]+)\](?: — (\d{4}-\d{2}-\d{2}))?$", log, re.M)
    assert heads[0] == ("Unreleased", ""), heads[:2]
    newest, date = heads[1]
    assert newest == VERSION, (
        f"the newest section is {newest}, pyproject.toml says {VERSION}")
    assert date, f"the section for {VERSION} has no date"


# README.md is also the project page on PyPI, which shows the same text away
# from the repository: a relative link there leads nowhere.
LINK = re.compile(r"\]\(([^)\s]+)\)")
BLOB = "https://github.com/ichbinmeraj/fairino-fws/blob/master/"


def readme_links():
    return LINK.findall((ROOT / "README.md").read_text())


def test_every_link_in_the_readme_works_away_from_the_repository():
    relative = [t for t in readme_links() if not t.startswith(("https://", "#"))]
    assert not relative, f"relative links are dead on PyPI: {relative}"


def test_every_readme_link_into_the_repository_names_a_file_that_exists():
    into_repo = [t[len(BLOB):].split("#")[0] for t in readme_links()
                 if t.startswith(BLOB)]
    assert len(into_repo) >= 10
    missing = [path for path in into_repo if not (ROOT / path).exists()]
    assert not missing, missing
