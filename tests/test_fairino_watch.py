"""tools/fairino_watch.py: the weekly Fairino release watch. Offline: the
web pages are given as text and the SDK check runs only if a clone is
named in FWS_TEST_SDK."""
from __future__ import annotations

import importlib.util
import os
import pathlib

import pytest

_PATH = pathlib.Path(__file__).resolve().parent.parent / "tools" / "fairino_watch.py"
_spec = importlib.util.spec_from_file_location("fairino_watch", _PATH)
assert _spec and _spec.loader
watch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(watch)

PAGE = """<html><body><h1>Version introduction</h1>
<h2>V4.0.3</h2><ul><li>New 8083 status fields; SDK adds a safety call.</li>
<li>Welding tweaks.</li></ul>
<h2>V4.0.2</h2><ul><li>Factory reset needs the safety password.</li></ul>
<h2>V3.9.8</h2><p>Old news.</p><script>V9.9.9 not a version</script>
</body></html>"""


def test_change_log_reports_only_versions_newer_than_the_matrix():
    found = watch.changelog_findings(watch.text_of(PAGE))
    assert [(v, src) for v, src, _ in found] == [("4.0.3", "changelog")]
    body = found[0][2]
    assert "> New 8083 status fields" in body
    assert "`8083`" in body and "`sdk`" in body and "`safety`" in body
    assert "Factory reset" not in body


def test_download_list():
    text = watch.text_of("<a>v4.0.2</a> <a>v4.1.0</a> <a>v3.9.8 (latest)</a>")
    assert [(v, src) for v, src, _ in watch.download_findings(text)] == [
        ("4.1.0", "download")]


def test_output_files(tmp_path, monkeypatch):
    monkeypatch.setattr(watch, "fetch", lambda url: PAGE)
    monkeypatch.setattr("sys.argv", ["w", "--out", str(tmp_path)])
    assert watch.main() == 0
    f = tmp_path / "4.0.3__changelog.md"
    lines = f.read_text().splitlines()
    assert lines[0] == "Fairino robot software 4.0.3: review for FWS"
    assert lines[1] == "<!-- fairino-watch:4.0.3:changelog -->"


def test_nothing_new_is_quiet():
    assert watch.changelog_findings(watch.text_of(
        "<h2>V4.0.2</h2><p>x</p><h2>V3.9.8</h2>")) == []


@pytest.mark.skipif(not os.environ.get("FWS_TEST_SDK"),
                    reason="set FWS_TEST_SDK to a fairino-python-sdk clone")
def test_sdk_diff_against_a_table_one_release_short(monkeypatch):
    monkeypatch.setattr(watch, "RELEASES", watch.RELEASES[:-1])
    found = watch.sdk_findings(os.environ["FWS_TEST_SDK"])
    assert len(found) == 1
    version, source, body = found[0]
    assert (version, source) == ("4.0.2", "sdk")
    assert "`WeaveSetPara` | 14 | 16 |" in body
