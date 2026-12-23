"""docs/console.md is the console's page. What it says about the 3D view and
about the pages is read here against the files that ship. (The console's
README, while it was a repository of its own.)"""
import re
from pathlib import Path

from test_arm_models import meshed_ids

ROOT = Path(__file__).resolve().parents[2]
README = (ROOT / "docs" / "console.md").read_text()


def _section(title_start: str) -> str:
    """The text under the heading that starts so, up to the next heading."""
    m = re.search(rf"^##+ {re.escape(title_start)}.*?$(.*?)(?=^##+ |\Z)",
                  README, re.M | re.S)
    assert m, f"no section starting with {title_start!r}"
    return m.group(1)


def _rail() -> dict[str, list[str]]:
    """Section name -> the names of its pages, from the page's own table."""
    main = (ROOT / "fws_console" / "web" / "js" / "main.js").read_text()
    table = main[main.index("const SECTIONS = ["):]
    table = table[:table.index("\n];")]
    rail = {}
    for section in re.finditer(
            r"\['[\w-]+', '([^']+)', '[\w-]+', \[(.*?)\]\]", table, re.S):
        # The lazy match above stops at the first "]]", inside the last page.
        rail[section.group(1)] = re.findall(
            r"\['[\w-]+', '([^']+)'", section.group(2))
    return rail


def test_the_reader_of_the_rail_finds_six_sections_and_their_pages():
    rail = _rail()
    assert list(rail) == ["Operate", "Programs", "Teach", "Setup",
                          "Diagnose", "Developer"]
    assert rail["Operate"] == ["Operate"]
    assert rail["Programs"] == ["Programs", "Templates"]
    assert rail["Diagnose"][0] == "Overview" and rail["Diagnose"][-1] == "Audit"
    assert sum(len(pages) for pages in rail.values()) == 20


def test_the_page_names_every_section_and_exactly_its_pages():
    """A page added to the console and left out of the docs, or one that
    moved to another section, fails here."""
    for section, pages in _rail().items():
        under = re.search(
            rf"^### {re.escape(section)}$(.*?)(?=^##+ |\Z)", README,
            re.M | re.S)
        assert under, f"no heading for the {section} section"
        rows = re.findall(r"^\| \*\*([^*|]+)\*\* \|", under.group(1), re.M)
        assert rows == pages, section


def test_the_3d_section_names_exactly_the_arms_with_a_body():
    """An arm added to models/ and left out here, or named here without a
    file, fails."""
    named = set(re.findall(r"\bFR\d+(?:-[A-Z]+)?\b", _section("The 3D view")))
    assert named == {aid.upper() for aid in meshed_ids()}
