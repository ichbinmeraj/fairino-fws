"""The README is the PyPI page. What it says about the 3D view is read here
against the files that ship."""
import re
from pathlib import Path

from test_arm_models import meshed_ids

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text()


def _section(title_start: str) -> str:
    m = re.search(rf"^### {re.escape(title_start)}.*?$(.*?)(?=^##+ )",
                  README, re.M | re.S)
    assert m, f"no section starting with {title_start!r}"
    return m.group(1)


def test_the_3d_section_names_exactly_the_arms_with_a_body():
    """An arm added to models/ and left out here, or named here without a
    file, fails."""
    named = set(re.findall(r"\bFR\d+(?:-[A-Z]+)?\b", _section("The 3D view")))
    assert named == {aid.upper() for aid in meshed_ids()}
