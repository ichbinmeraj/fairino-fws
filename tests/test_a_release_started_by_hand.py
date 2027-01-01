"""A release that is started by hand: tools/check_release.py and the release
workflow.

The release workflow publishes what a pushed tag names. It can also be
started by hand, with a version and a commit typed into a form, and then
those two texts are all it has. A tag is made by somebody who has the
commit in front of them; a text in a form can name a commit that is on no
branch, a version that the commit does not hold, or one that is out
already. And what is published to PyPI stays there: a file name is taken
for good.

So these tests hold two things. The check that runs before anything is
built refuses each of those, and it is a dry run unless that is switched
off. And the workflow keeps the order in which a mistake is not published:
the check, the build, the upload, and the tag last, made at the commit that
was built.
"""
from __future__ import annotations

import importlib.util
import pathlib
import re
import subprocess
import urllib.error

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
_PATH = ROOT / "tools" / "check_release.py"
_spec = importlib.util.spec_from_file_location("check_release", _PATH)
assert _spec and _spec.loader
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
VERSION = "0.1.0a7"
NOTES = ".github/release-notes/0.1.0a7.md"


def git(cwd: pathlib.Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false",
         "-c", "init.defaultBranch=master", "-c", "protocol.file.allow=always",
         *args],
        cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def commit(work: pathlib.Path, files: dict[str, str], message: str) -> str:
    for name, text in files.items():
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", message)
    return git(work, "rev-parse", "HEAD")


PYPROJECT = '[project]\nname = "fairino-fws"\nversion = "{version}"\n'
CHANGELOG = ("# Changelog\n\n## [Unreleased]\n\n## [{version}] \u2014 2026-01-01\n\n"
             "A change.\n\n## [0.1.0a6] \u2014 2025-12-01\n\nAn older one.\n")


class Repo:
    """A checkout as the workflow has it: every branch and tag of `origin`
    fetched, and one commit checked out."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.origin = tmp_path / "origin.git"
        self.work = tmp_path / "work"
        self.origin.mkdir()
        git(self.origin, "init", "-q", "--bare")
        self.work.mkdir()
        git(self.work, "init", "-q")
        git(self.work, "remote", "add", "origin", str(self.origin))
        self.release = commit(self.work, {
            "pyproject.toml": PYPROJECT.format(version=VERSION),
            "CHANGELOG.md": CHANGELOG.format(version=VERSION),
            NOTES: "What the release does.\n"}, "Release 0.1.0a7")
        self.push()

    def push(self) -> None:
        git(self.work, "push", "-q", "origin", "HEAD:master")
        git(self.work, "fetch", "-q", "--tags", "origin")

    def at(self, sha: str) -> None:
        git(self.work, "checkout", "-q", "--detach", sha)

    def problems(self, version: str = VERSION, sha: str | None = None,
                 pypi_has=lambda name, version: False) -> list[str]:
        return check.problems(version, sha or self.release, repo=self.work,
                              pypi_has=pypi_has)


@pytest.fixture
def repo(tmp_path) -> Repo:
    return Repo(tmp_path)


class TestWhatTheCheckLetsThrough:
    def test_a_commit_on_master_that_holds_a_version_nobody_has_yet(self, repo):
        assert repo.problems() == []

    def test_pypi_is_asked_for_the_project_of_pyproject_and_that_version(
            self, repo):
        asked = []
        repo.problems(pypi_has=lambda name, version: asked.append(
            (name, version)) or False)
        assert asked == [("fairino-fws", VERSION)]

    def test_an_older_commit_on_master_when_master_has_gone_on(self, repo):
        commit(repo.work, {"README.md": "more\n"}, "Something later")
        repo.push()
        repo.at(repo.release)
        assert repo.problems() == []


class TestATextThatIsNoVersion:
    @pytest.mark.parametrize("typed", [
        "", "0.1", "v0.1.0a7", "0.1.0a7\n", "0.1.0a7 ", " 0.1.0a7",
        "0.1.0-a7", "0.1.0a", "0.1.0a7; echo", "0.1.0a7$(id)", "../0.1.0a7",
        "0.1.0.a7", "0.1.0a7.dev1", "1.0.0rc"])
    def test_is_refused_and_nothing_else_is_looked_at(self, repo, typed):
        asked = []
        found = repo.problems(version=typed, pypi_has=lambda *a: asked.append(
            a) or False)
        assert len(found) == 1 and "version" in found[0], found
        assert repr(typed) in found[0]
        assert asked == []

    @pytest.mark.parametrize("typed", ["0.1.0a7", "1.2.3", "0.10.0b2",
                                       "2.0.0rc1", "10.20.30"])
    def test_these_are_versions(self, typed):
        assert check.VERSION.match(typed)


class TestATextThatIsNoCommit:
    NO_ID = "is no full commit id"

    @pytest.mark.parametrize("typed", [
        "", "master", "HEAD", "origin/master", "v0.1.0a7"])
    def test_a_name_is_refused(self, repo, typed):
        found = repo.problems(sha=typed) if typed else check.problems(
            VERSION, typed, repo=repo.work, pypi_has=lambda *a: False)
        assert len(found) == 1 and self.NO_ID in found[0], found

    def test_a_short_id_is_refused(self, repo):
        found = repo.problems(sha=repo.release[:12])
        assert len(found) == 1 and self.NO_ID in found[0], found
        assert "40" in found[0]

    def test_an_id_with_a_line_feed_after_it_is_refused(self, repo):
        found = repo.problems(sha=repo.release + "\n")
        assert len(found) == 1 and self.NO_ID in found[0], found

    def test_capital_letters_are_refused(self, repo):
        """git takes them; the tag is made with the text as it was typed,
        and the check compares it with what git prints."""
        typed = repo.release.upper()
        if typed == repo.release:                # an id of digits only
            typed = "A" * 40
        found = repo.problems(sha=typed)
        assert len(found) == 1 and self.NO_ID in found[0], found


class TestACommitThatIsNotTheOneToPublish:
    def test_the_checkout_is_another_commit(self, repo):
        later = commit(repo.work, {"README.md": "more\n"}, "Something later")
        repo.push()
        repo.at(repo.release)
        found = repo.problems(sha=later)
        assert any("checked out" in p for p in found), found

    def test_a_commit_that_is_on_no_branch_of_the_repository(self, repo):
        git(repo.work, "checkout", "-q", "-b", "side")
        side = commit(repo.work, {"fws.py": "print('not reviewed')\n"},
                      "Not on master")
        found = repo.problems(sha=side)
        assert any("not on master" in p for p in found), found

    def test_a_commit_of_a_branch_that_was_pushed_but_not_merged(self, repo):
        git(repo.work, "checkout", "-q", "-b", "side")
        side = commit(repo.work, {"fws.py": "print('not reviewed')\n"},
                      "Not on master")
        git(repo.work, "push", "-q", "origin", "side")
        git(repo.work, "fetch", "-q", "origin")
        found = repo.problems(sha=side)
        assert any("not on master" in p for p in found), found

    def test_a_commit_that_does_not_exist(self, repo):
        found = repo.problems(sha="0" * 40)
        assert found and all("commit" in p or "checked out" in p
                             for p in found), found


class TestAVersionThatTheCommitDoesNotHold:
    def test_pyproject_has_another_version(self, repo):
        found = repo.problems(version="0.1.0a8")
        assert any("pyproject.toml" in p and "0.1.0a7" in p and "0.1.0a8" in p
                   for p in found), found

    def test_the_changelog_has_no_section_for_it(self, repo):
        sha = commit(repo.work, {
            "pyproject.toml": PYPROJECT.format(version="0.1.0a8"),
            ".github/release-notes/0.1.0a8.md": "Notes.\n"}, "Bump only")
        repo.push()
        found = repo.problems(version="0.1.0a8", sha=sha)
        assert len(found) == 1 and "CHANGELOG.md" in found[0], found

    def test_a_section_of_a_longer_version_is_not_its_section(self, repo):
        sha = commit(repo.work, {
            "CHANGELOG.md": CHANGELOG.format(version="0.1.0a70")}, "a70 only")
        repo.push()
        found = repo.problems(sha=sha)
        assert len(found) == 1 and "CHANGELOG.md" in found[0], found


class TestAVersionThatIsOutAlready:
    def test_the_tag_exists(self, repo):
        git(repo.work, "tag", "v" + VERSION, repo.release)
        git(repo.work, "push", "-q", "origin", "v" + VERSION)
        found = repo.problems()
        assert len(found) == 1 and "v0.1.0a7" in found[0], found
        assert "tag" in found[0]

    def test_the_tag_exists_at_the_repository_and_not_in_the_checkout(
            self, repo):
        git(repo.work, "tag", "v" + VERSION, repo.release)
        git(repo.work, "push", "-q", "origin", "v" + VERSION)
        git(repo.work, "tag", "-d", "v" + VERSION)
        found = repo.problems()
        assert len(found) == 1 and "tag" in found[0], found

    def test_a_tag_of_a_longer_version_is_not_its_tag(self, repo):
        git(repo.work, "tag", "v0.1.0a70", repo.release)
        git(repo.work, "push", "-q", "origin", "v0.1.0a70")
        assert repo.problems() == []

    def test_pypi_has_it(self, repo):
        found = repo.problems(pypi_has=lambda name, version: True)
        assert len(found) == 1 and "PyPI" in found[0], found
        assert "already" in found[0]

    def test_pypi_could_not_be_asked(self, repo):
        found = repo.problems(pypi_has=lambda name, version: None)
        assert len(found) == 1 and "PyPI" in found[0], found
        assert "could not be asked" in found[0]


class TestTheNotesOfTheRelease:
    def test_master_has_none(self, repo):
        sha = commit(repo.work, {
            "pyproject.toml": PYPROJECT.format(version="0.1.0a8"),
            "CHANGELOG.md": CHANGELOG.format(version="0.1.0a8")}, "No notes")
        repo.push()
        found = repo.problems(version="0.1.0a8", sha=sha)
        assert len(found) == 1, found
        assert ".github/release-notes/0.1.0a8.md" in found[0]

    def test_empty_notes_are_none(self, repo):
        sha = commit(repo.work, {
            "pyproject.toml": PYPROJECT.format(version="0.1.0a8"),
            "CHANGELOG.md": CHANGELOG.format(version="0.1.0a8"),
            ".github/release-notes/0.1.0a8.md": " \n\n"}, "Empty notes")
        repo.push()
        found = repo.problems(version="0.1.0a8", sha=sha)
        assert len(found) == 1 and "empty" in found[0], found

    def test_they_are_read_from_master_and_not_from_the_commit(self, repo):
        """The notes say what the release did on a real arm, and that is
        known after the commit that is released."""
        sha = commit(repo.work, {
            "pyproject.toml": PYPROJECT.format(version="0.1.0a8"),
            "CHANGELOG.md": CHANGELOG.format(version="0.1.0a8")}, "Release a8")
        commit(repo.work, {".github/release-notes/0.1.0a8.md":
                           "It ran on an arm.\n"}, "Notes for a8")
        repo.push()
        repo.at(sha)
        assert repo.problems(version="0.1.0a8", sha=sha) == []
        assert check.notes("0.1.0a8", repo=repo.work) == "It ran on an arm.\n"

    def test_notes_that_are_only_in_the_checkout_do_not_count(self, repo):
        (repo.work / ".github/release-notes/0.1.0a8.md").write_text("x\n")
        assert check.notes("0.1.0a8", repo=repo.work) is None


class TestWhatKindOfRelease:
    @pytest.mark.parametrize("version, pre", [
        ("0.1.0a7", True), ("0.1.0b1", True), ("1.0.0rc2", True),
        ("1.0.0", False), ("0.2.10", False)])
    def test_an_alpha_a_beta_and_a_candidate_are_prereleases(self, version,
                                                             pre):
        assert check.is_prerelease(version) is pre


class TestAskingPyPI:
    def _answers(self, monkeypatch, outcome):
        asked = []

        def urlopen(url, timeout=None):
            asked.append((url, timeout))
            if isinstance(outcome, Exception):
                raise outcome

            class Answer:
                status = outcome

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def read(self, n=-1):
                    return b"{}"
            return Answer()
        monkeypatch.setattr(check.urllib.request, "urlopen", urlopen)
        return asked

    def test_an_answer_means_it_is_there(self, monkeypatch):
        asked = self._answers(monkeypatch, 200)
        assert check.pypi_has("fairino-fws", VERSION) is True
        assert asked[0][0] == "https://pypi.org/pypi/fairino-fws/0.1.0a7/json"
        assert asked[0][1], "asked without a timeout"

    def test_not_found_means_it_is_not(self, monkeypatch):
        self._answers(monkeypatch, urllib.error.HTTPError(
            "u", 404, "Not Found", None, None))
        assert check.pypi_has("fairino-fws", VERSION) is False

    @pytest.mark.parametrize("outcome", [
        urllib.error.HTTPError("u", 503, "Unavailable", None, None),
        urllib.error.HTTPError("u", 403, "Forbidden", None, None),
        urllib.error.URLError("no route"), TimeoutError("slow"),
        OSError("reset"), 204])
    def test_anything_else_says_nothing(self, monkeypatch, outcome):
        self._answers(monkeypatch, outcome)
        assert check.pypi_has("fairino-fws", VERSION) is None


class TestTheCommand:
    def _run(self, repo, monkeypatch, *more: str, has=False, version=VERSION):
        monkeypatch.setattr(check, "pypi_has", lambda name, version: has)
        monkeypatch.chdir(repo.work)
        return check.main(["--version", version, "--commit", repo.release,
                           *more])

    def test_a_good_release_writes_the_notes_and_what_kind_it_is(
            self, repo, monkeypatch, tmp_path, capsys):
        notes, out = tmp_path / "notes.md", tmp_path / "out.txt"
        out.write_text("kept=1\n")
        assert self._run(repo, monkeypatch, "--notes", str(notes),
                         "--output", str(out)) == 0
        assert notes.read_text() == "What the release does.\n"
        assert out.read_text() == "kept=1\nprerelease=true\n"
        said = capsys.readouterr().out
        assert VERSION in said and repo.release in said

    def test_a_problem_is_said_and_nothing_is_written(
            self, repo, monkeypatch, tmp_path, capsys):
        notes, out = tmp_path / "notes.md", tmp_path / "out.txt"
        assert self._run(repo, monkeypatch, "--notes", str(notes),
                         "--output", str(out), has=True) == 1
        assert not notes.exists() and not out.exists()
        said = capsys.readouterr()
        assert "PyPI" in said.err and "already" in said.err

    def test_the_checkout_can_be_named(self, repo, monkeypatch, tmp_path,
                                       capsys):
        monkeypatch.setattr(check, "pypi_has", lambda name, version: False)
        monkeypatch.chdir(tmp_path)
        assert check.main(["--repo", str(repo.work), "--version", VERSION,
                           "--commit", repo.release]) == 0
        assert check.main(["--version", VERSION,
                           "--commit", repo.release]) == 1
        assert "not released" in capsys.readouterr().err

    def test_every_problem_is_said_not_only_the_first(
            self, repo, monkeypatch, capsys):
        git(repo.work, "tag", "v" + VERSION, repo.release)
        git(repo.work, "push", "-q", "origin", "v" + VERSION)
        assert self._run(repo, monkeypatch, has=True) == 1
        err = capsys.readouterr().err
        assert "tag" in err and "PyPI" in err


# -- the workflow -------------------------------------------------------------
def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _triggers(flow: dict) -> dict:
    # YAML 1.1, as PyYAML reads it: the key `on` is the boolean true.
    return flow[True] if True in flow else flow["on"]


def _steps(job: dict) -> list[dict]:
    return job["steps"]


class TestTheWorkflowStartedByHand:
    def test_a_pushed_tag_still_publishes(self):
        assert _triggers(_workflow())["push"] == {"tags": ["v*"]}

    def test_it_asks_for_a_version_and_a_commit(self):
        inputs = _triggers(_workflow())["workflow_dispatch"]["inputs"]
        assert inputs["version"]["required"] is True
        assert inputs["commit"]["required"] is True

    def test_it_is_a_dry_run_unless_that_is_switched_off(self):
        dry = _triggers(_workflow())["workflow_dispatch"]["inputs"]["dry_run"]
        assert dry["type"] == "boolean" and dry["default"] is True

    def test_nothing_typed_into_the_form_reaches_a_shell_as_code(self):
        """A text from the form is put into the environment of a step and
        read there as a value. Written into the script itself, it would be
        run: `0.1.0a7; curl ...` is a text like any other."""
        for name, job in _workflow()["jobs"].items():
            for step in _steps(job):
                assert "${{" not in step.get("run", ""), (name, step)

    def test_the_check_runs_before_anything_is_built(self):
        steps = _steps(_workflow()["jobs"]["build"])
        runs = [s.get("run", "") for s in steps]
        checked = next(i for i, r in enumerate(runs)
                       if "tools/check_release.py" in r)
        built = next(i for i, r in enumerate(runs) if "python -m build" in r)
        assert checked < built
        assert steps[checked]["if"] == "github.event_name == 'workflow_dispatch'"
        env = steps[checked]["env"]
        assert env["VERSION"] == "${{ inputs.version }}"
        assert env["COMMIT"] == "${{ inputs.commit }}"
        assert '"$VERSION"' in runs[checked] and '"$COMMIT"' in runs[checked]

    def test_what_is_built_is_the_commit_that_was_named(self):
        first = _steps(_workflow()["jobs"]["build"])[0]
        assert first["uses"].startswith("actions/checkout@")
        assert first["with"] == {
            "ref": "${{ inputs.commit || github.ref }}", "fetch-depth": 0,
            "path": "src"}
        runs = [s.get("run", "") for s in _steps(_workflow()["jobs"]["build"])]
        assert "python -m build src" in runs

    def test_the_check_comes_from_the_branch_the_run_was_started_on(self):
        """Not from the commit that is released: that one can be older
        than the check, and it does not bring its own judge."""
        steps = _steps(_workflow()["jobs"]["build"])
        own = [s for s in steps if s.get("uses", "").startswith(
            "actions/checkout@") and s.get("with", {}).get("path") == "self"]
        assert len(own) == 1 and "ref" not in own[0]["with"]
        assert own[0]["if"] == "github.event_name == 'workflow_dispatch'"
        checked = next(s for s in steps
                       if "tools/check_release.py" in s.get("run", ""))
        assert "python -I self/tools/check_release.py --repo src" in (
            checked["run"])
        assert steps.index(own[0]) < steps.index(checked)

    def test_the_order_is_build_publish_tag(self):
        jobs = _workflow()["jobs"]
        assert list(jobs) == ["build", "publish", "tag"]
        assert jobs["publish"]["needs"] == "build"
        assert jobs["tag"]["needs"] == ["build", "publish"]

    def test_a_dry_run_publishes_nothing_and_makes_no_tag(self):
        jobs = _workflow()["jobs"]
        assert jobs["publish"]["if"] == (
            "github.event_name == 'push' || inputs.dry_run == false")
        assert jobs["tag"]["if"] == (
            "github.event_name == 'workflow_dispatch' && "
            "inputs.dry_run == false")

    def test_only_the_publish_can_ask_pypi_for_a_token(self):
        flow = _workflow()
        assert flow["permissions"] == {"contents": "read"}
        jobs = flow["jobs"]
        assert "permissions" not in jobs["build"]
        assert jobs["publish"]["permissions"] == {"id-token": "write"}
        assert jobs["publish"]["environment"] == "pypi"
        assert jobs["tag"]["permissions"] == {"contents": "write"}
        assert "environment" not in jobs["tag"]

    def test_the_tag_is_made_at_the_commit_that_was_built(self):
        tag = _workflow()["jobs"]["tag"]
        made = next(s for s in _steps(tag)
                    if "gh release create" in s.get("run", ""))
        assert made["env"]["VERSION"] == "${{ inputs.version }}"
        assert made["env"]["COMMIT"] == "${{ inputs.commit }}"
        run = made["run"]
        assert '"v$VERSION"' in run and '--target "$COMMIT"' in run
        assert "--notes-file" in run
        # No checkout in this job: it runs nothing from the repository
        # with the token that can write to it.
        assert not any(s.get("uses", "").startswith("actions/checkout")
                       for s in _steps(tag))

    def test_one_release_at_a_time(self):
        assert _workflow()["concurrency"] == {
            "group": "release", "cancel-in-progress": False}

    def test_the_contributing_guide_names_both_ways(self):
        text = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
        releasing = text.split("## Releasing", 1)[1].split("\n## ", 1)[0]
        assert "git push origin v" in releasing
        assert "Run workflow" in releasing and "dry run" in releasing
        assert re.search(r"\.github/release-notes/", releasing)
