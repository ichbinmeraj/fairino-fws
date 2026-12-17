"""docs/llms.txt is what AI assistants read first; keep it in step with the docs."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import gen_llms  # noqa: E402


def test_llms_txt_is_current():
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "gen_llms.py"), "--check"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_every_nav_page_is_linked_and_exists():
    text = (ROOT / "docs" / "llms.txt").read_text()
    pages = gen_llms.nav()
    assert len(pages) > 10
    for _, _, page in pages:
        _, rel = gen_llms.source(page)
        assert (ROOT / rel).exists(), rel
        assert gen_llms.RAW + rel in text, rel


def test_full_file_holds_every_page(tmp_path):
    out = tmp_path / "llms-full.txt"
    gen_llms.main(["--full", str(out)])
    full = out.read_text()
    for _, _, page in gen_llms.nav():
        _, rel = gen_llms.source(page)
        assert f"<!-- source: {rel} -->" in full
    assert "{% include-markdown" not in full
