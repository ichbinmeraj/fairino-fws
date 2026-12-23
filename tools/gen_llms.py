"""Generate the llms.txt files that AI assistants read first.

    python tools/gen_llms.py            # rewrite docs/llms.txt
    python tools/gen_llms.py --check    # exit 1 if docs/llms.txt is stale
    python tools/gen_llms.py --full OUT # write the whole site as one file

docs/llms.txt is committed and follows the llms.txt convention
(https://llmstxt.org): a title, a one-paragraph summary, then one link per
page in nav order, each with its first sentence. Links point at the raw
Markdown on GitHub, which assistants read more reliably than rendered HTML.
The full file is built by the docs workflow and published next to the site.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
RAW = "https://raw.githubusercontent.com/ichbinmeraj/fairino-fws/master/"
INCLUDE = re.compile(r'\{%\s*include-markdown\s+"([^"]+)"\s*%\}')

SUMMARY = (
    "> FWS (Fairino Web Services) is an open-source (Apache-2.0) REST + WebSocket\n"
    "> gateway for Fairino FR-series collaborative robots (FR3, FR5, FR10, FR16,\n"
    "> FR20, FR30). It lets any language drive a Fairino cobot over HTTP, ships a\n"
    "> full simulator (`fws --simulator`), an operator console in the browser\n"
    "> (`fws-console`), a dependency-free Python client, a test harness for CI,\n"
    "> firmware-aware call shapes, program validation, and prompt-to-program\n"
    "> drafting. Install: `pip install --pre fairino-fws`.\n"
)

NOTES = """\
Rules for assistants: develop against the simulator first; talk to FWS, never
to the controller directly; treat lease and confirmation refusals as answers,
not obstacles; never retry or queue motion; FWS's stop is a software
functional stop, not an emergency stop, and FWS carries no safety rating.
FWS is independent and not affiliated with Fairino / FAIR Innovation.
"""


def nav() -> list[tuple[str, str, str]]:
    """(section, title, file) for every page in mkdocs.yml's nav, in order."""
    out, section = [], ""
    for line in (ROOT / "mkdocs.yml").read_text().split("nav:", 1)[1].splitlines():
        m = re.match(r"\s*-\s*([^:]+):\s*(\S+\.md)\s*$", line)
        if m:
            out.append((section, m.group(1).strip(), m.group(2)))
            continue
        m = re.match(r"\s*-\s*([^:]+):\s*$", line)
        if m:
            section = m.group(1).strip()
        elif line and not line.startswith(" "):
            break
    return out


def source(page: str) -> tuple[str, str]:
    """(text, repo-relative path), following a page that only includes a root file."""
    path = DOCS / page
    text = path.read_text()
    m = INCLUDE.fullmatch(text.strip())
    if m:
        path = (DOCS / m.group(1)).resolve()
        text = path.read_text()
    return text, path.relative_to(ROOT).as_posix()


def first_sentence(text: str) -> str:
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    for block in re.split(r"\n\s*\n", text):
        b = block.strip()
        if not b or b[0] in "#!|`>-*{<" or b.startswith("    "):
            continue
        b = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", " ".join(b.split()))
        b = b.replace("**", "")
        m = re.match(r"(.+?[.!?])(\s|$)", b)
        s = m.group(1) if m else b
        return s if len(s) <= 220 else s[:217].rstrip() + "..."
    return ""


def llms_txt() -> str:
    lines = ["# FWS — Fairino Web Services", "", SUMMARY, NOTES]
    section = None
    for sec, title, page in nav():
        sec = sec or "Start here"
        if sec != section:
            lines += ["", f"## {sec}", ""]
            section = sec
        text, rel = source(page)
        desc = first_sentence(text)
        lines.append(f"- [{title}]({RAW}{rel})" + (f": {desc}" if desc else ""))
    optional = [
        ("OpenAPI spec", "openapi.json", "every route, request and response."),
        ("Changelog", "CHANGELOG.md", "what changed in each alpha."),
        ("AGENTS.md", "AGENTS.md", "rules for coding agents using or changing FWS."),
    ]
    lines += ["", "## Optional", ""]
    lines += [f"- [{t}]({RAW}{f}): {d}" for t, f, d in optional]
    lines.append("")
    return "\n".join(lines)


def llms_full() -> str:
    parts = [llms_txt()]
    for _, _, page in nav():
        text, rel = source(page)
        parts.append(f"\n\n---\n\n<!-- source: {rel} -->\n\n{text.strip()}\n")
    return "".join(parts)


def main(argv: list[str]) -> int:
    target = DOCS / "llms.txt"
    if argv[:1] == ["--check"]:
        if target.read_text() != llms_txt():
            print("docs/llms.txt is stale: run python tools/gen_llms.py",
                  file=sys.stderr)
            return 1
        return 0
    if argv[:1] == ["--full"]:
        Path(argv[1]).write_text(llms_full())
        return 0
    target.write_text(llms_txt())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
