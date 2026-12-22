"""A key in a URL is written to access logs, by the gateway and by any proxy
in front of it (CHANGELOG 0.1.0a15, Security). The gateway still reads
`?key=` so a console from before that release keeps working. No page may
tell a new client to send its key that way."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGES = [ROOT / "README.md", ROOT / "WEBSOCKETS.md", ROOT / "SAFETY.md",
         ROOT / "AGENTS.md", ROOT / "ros2" / "README.md",
         *sorted((ROOT / "docs").rglob("*.md")),
         *sorted((ROOT / "examples").glob("*.md"))]


def paragraphs_naming_the_query_key():
    found = []
    for page in PAGES:
        for para in re.split(r"\n\s*\n", page.read_text()):
            if "?key=" in para:
                found.append((page.relative_to(ROOT).as_posix(),
                              " ".join(para.split())))
    return found


def test_no_page_tells_a_client_to_put_its_key_in_the_url():
    # The one reason to name `?key=` is to say why it is still read.
    telling = [(page, para[:100]) for page, para in paragraphs_naming_the_query_key()
               if "older console" not in para]
    assert not telling, telling


def test_the_warning_itself_is_found():
    # A scan that finds nothing would pass for the wrong reason.
    pages = {page for page, _ in paragraphs_naming_the_query_key()}
    assert "docs/events-and-observability.md" in pages
