"""tools/fairino_watch.py: the weekly Fairino release watch. Offline: the
web pages are given as text and the SDK check runs only if a clone is
named in FWS_TEST_SDK.

The watch holds what Fairino publishes against FWS's own tables. These tests
bring tables that end at robot software 4.0.2, so that a page with a 4.0.3
on it stays a page with a new release, whatever Fairino has published and
FWS has described since."""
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



@pytest.fixture(autouse=True)
def tables_to_402(monkeypatch):
    def to_402(version: str) -> bool:
        return watch.key(version) <= watch.key("4.0.2")

    sm = watch.support_matrix
    releases = tuple(r for r in watch.RELEASES if to_402(r[0]))
    monkeypatch.setattr(watch, "RELEASES", releases)
    monkeypatch.setattr(sm, "RELEASES", releases)
    monkeypatch.setattr(sm, "MATRIX", {
        v: r for v, r in sm.MATRIX.items() if to_402(v)})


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


def test_a_release_described_before_the_change_log_listed_it(monkeypatch):
    """An SDK can be out before the change log lists its release (the one
    for 4.0.3 was), so a release can be in the matrix with no date and
    nothing on what the controller itself changes. The change log's entry
    is the first account of that: it is reported when it is there, until
    the matrix has the date."""
    sm = watch.support_matrix
    monkeypatch.setitem(sm.MATRIX, "4.0.3", sm.Release(
        "4.0.3", None, ("known from Fairino's SDKs only",)))
    found = watch.changelog_findings(watch.text_of(PAGE))
    assert [(v, src) for v, src, _ in found] == [("4.0.3", "changelog")]
    body = found[0][2]
    assert "describes it without a date" in body
    assert "> New 8083 status fields" in body
    assert "`8083`" in body and "`sdk`" in body and "`safety`" in body
    assert "Factory reset" not in body
    assert "- [ ] Give 4.0.3 its date in `fws/support_matrix.py`" in body
    assert "Regenerate" not in body      # the call table has it already

    monkeypatch.setitem(sm.MATRIX, "4.0.3", sm.Release(
        "4.0.3", "2027-01-15", ("what the change log says",)))
    assert watch.changelog_findings(watch.text_of(PAGE)) == []


def test_the_to_do_names_both_tables_that_are_built_from_the_sdk():
    """fws/protocol/wire_elements.py is read from the same SDK tags as the
    call table, and no test can tell that it is stale."""
    for found in (watch.changelog_findings(watch.text_of(PAGE)),
                  watch.download_findings("v4.1.0")):
        body = found[0][2]
        assert "`tools/gen_firmware_wire.py`" in body
        assert "`tools/gen_wire_elements.py`" in body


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
    version, source, body = found[0]
    assert (version, source) == ("4.0.2", "sdk")
    assert "`WeaveSetPara` | 14 | 16 |" in body
    # One finding for each release the table does not have, each held
    # against the release before it.
    assert [v for v, _, _ in found[:2]] == ["4.0.2", "4.0.3"]
    after = found[1][2]
    assert "| Call | 4.0.2 | 4.0.3 | |" in after
    assert "| `SetPolishType` | absent | 1 |  |" in after
    assert "WeaveSetPara" not in after and "FWS sends this" not in after
