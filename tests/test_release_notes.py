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


# ── a release without the alpha label ───────────────────────────────────────
#
# 0.1.0 was the first. The words that were right for an alpha are wrong
# beside it: `--pre` in an install line, "Alpha" as the classifier, a badge
# that shows pre-releases.

PRE_RELEASE = re.compile(r"(a|b|rc|\.dev)\d+$")

#: Everything that tells a reader, an assistant or a script how to install.
INSTALL_WORDS = [*PAGES, ROOT / "AGENTS.md", ROOT / "VERSIONING.md",
                 ROOT / "examples" / "README.md", ROOT / "tools" / "gen_llms.py",
                 ROOT / "docs" / "llms.txt", ROOT / "fws" / "mcp_server.py",
                 *sorted((ROOT / "examples").glob("*.py"))]


def install_lines_with_pre():
    return [f"{page.relative_to(ROOT)}:{n}"
            for page in INSTALL_WORDS
            for n, line in enumerate(page.read_text().splitlines(), 1)
            if "pip install" in line and "--pre" in line]


def test_a_final_release_is_installed_without_pre():
    # `--pre` makes pip take a pre-release. While every release was an alpha
    # an install line needed it. After a final release it hands the reader
    # the next alpha or release candidate in place of that release.
    if PRE_RELEASE.search(VERSION):
        return
    stale = install_lines_with_pre()
    assert not stale, f"{VERSION} is a final release, and these say --pre: {stale}"


def test_the_install_check_reads_the_pages_with_an_install_line():
    # A check that finds no install line at all would pass for the wrong
    # reason.
    with_install = {page.relative_to(ROOT).as_posix() for page in INSTALL_WORDS
                    if "pip install" in page.read_text()}
    assert {"README.md", "AGENTS.md", "docs/quickstart.md", "docs/index.md",
            "docs/llms.txt", "examples/README.md",
            "examples/_common.py"} <= with_install


def test_the_classifier_fits_the_version():
    # PyPI shows the classifier beside the version. "Alpha" beside a release
    # without the alpha label says two things at once.
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    status = [c for c in project["classifiers"]
              if c.startswith("Development Status ::")]
    assert len(status) == 1, status
    assert ("Alpha" in status[0]) == bool(re.search(r"a\d+$", VERSION)), (
        VERSION, status[0])


def test_the_badge_shows_the_release_that_pip_installs():
    # With `include_prereleases` the badge shows the newest upload, which
    # after a final release can be an alpha that pip does not install.
    shows_pre = "include_prereleases" in (ROOT / "README.md").read_text()
    assert shows_pre == bool(PRE_RELEASE.search(VERSION))


def test_each_experimental_part_says_so_on_its_page():
    # VERSIONING.md names the experimental parts and sends the reader to
    # their pages for what has run on real hardware.
    text = (ROOT / "VERSIONING.md").read_text()
    assert "## Experimental parts" in text
    section = text[text.index("## Experimental parts"):]
    section = section[:section.index("\n## ", 1)]
    pages = sorted(set(re.findall(re.escape(BLOB) + r"(docs/[a-z-]+\.md)\)",
                                  section)))
    assert pages == ["docs/end-effectors.md", "docs/io.md", "docs/sanding.md"]
    for page in pages:
        assert '!!! note "Experimental in the 0.1 line"' in (
            ROOT / page).read_text(), page
