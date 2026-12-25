"""The forms a reader meets when they open an issue or a pull request.

GitHub shows an issue form only if it can use the file. A form it cannot use
is left out of the chooser, and nothing tells the author. These tests hold the
files to the rules GitHub documents ("Syntax for issue forms", "Syntax for
GitHub's form schema" and "Common validation errors when creating issue
forms"). They read the files with a YAML 1.1 reader, as GitHub does, so an
unquoted `Yes` is the boolean here that it would be there.

They also hold what this project needs from a report: which arm, which robot
software and which FWS, and that a way to move a robot is not posted in
public.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
FORMS_DIR = ROOT / ".github" / "ISSUE_TEMPLATE"
CONFIG = FORMS_DIR / "config.yml"
PR_TEMPLATE = ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md"
REPO_URL = "https://github.com/ichbinmeraj/fairino-fws"

#: The forms this repository has, by file name.
FORMS = ("bug_report.yml", "controller_report.yml", "feature_request.yml",
         "question.yml")

TOP_KEYS = {"name", "description", "title", "labels", "assignees",
            "projects", "type", "body"}
BLOCK_KEYS = {"type", "id", "attributes", "validations"}
#: Per element type: the attributes and the validations GitHub permits.
ELEMENTS = {
    "markdown": ({"value"}, set()),
    "textarea": ({"label", "description", "placeholder", "value", "render"},
                 {"required", "min_length"}),
    "input": ({"label", "description", "placeholder", "value"},
              {"required", "min_length"}),
    "dropdown": ({"label", "description", "multiple", "options", "default"},
                 {"required"}),
    "checkboxes": ({"label", "description", "options"}, {"required"}),
    "upload": ({"label", "description"}, {"required", "accept"}),
}
#: GitHub refuses some words in the label of an input or a textarea, so that
#: nobody is asked to post a credential. Its list is not published; "password"
#: is the one it names. These are kept out as well.
FORBIDDEN_IN_LABELS = ("password", "passwd", "secret", "token", "credential",
                       "api key", "apikey")
#: A label a form names is put on the issue only if the repository has it; a
#: label it does not have is dropped without a word. These are the labels
#: every GitHub repository starts with, which this one has kept.
REPO_LABELS = {"bug", "documentation", "duplicate", "enhancement",
               "good first issue", "help wanted", "invalid", "question",
               "wontfix"}


def load(name: str) -> dict:
    return yaml.safe_load((FORMS_DIR / name).read_text(encoding="utf-8"))


def fields(form: dict) -> list[dict]:
    """The blocks a reader fills in: everything but the markdown."""
    return [b for b in form["body"] if b["type"] != "markdown"]


def by_id(form: dict) -> dict[str, dict]:
    return {b["id"]: b for b in fields(form) if "id" in b}


def required(block: dict) -> bool:
    return block.get("validations", {}).get("required") is True


def normal(label: str) -> str:
    """A label as GitHub compares it: letters and digits only."""
    return re.sub(r"[^a-z0-9]", "", label.lower())


class TestTheChooser:
    def test_the_forms_are_the_ones_named_here(self):
        """A form added without a place in this list is a form no test reads."""
        found = sorted(p.name for p in FORMS_DIR.glob("*.y*ml")
                       if p.name != CONFIG.name)
        assert found == sorted(FORMS)

    def test_a_reader_has_to_pick_a_form(self):
        config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
        assert config["blank_issues_enabled"] is False

    def test_every_link_has_what_github_shows_of_it(self):
        config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
        links = config["contact_links"]
        assert links
        for link in links:
            assert set(link) == {"name", "url", "about"}, link
            for key in ("name", "url", "about"):
                assert isinstance(link[key], str) and link[key].strip(), link

    def test_the_links_stay_with_this_project(self):
        """The repository's own pages and its documentation site, which is
        the `site_url` of mkdocs.yml."""
        site = re.search(r"^site_url:\s*(\S+)", (ROOT / "mkdocs.yml").read_text(),
                         re.M).group(1)
        config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
        for link in config["contact_links"]:
            assert link["url"].startswith((REPO_URL + "/", site)), link["url"]

    def test_a_security_report_is_sent_the_private_way(self):
        """The chooser names the security policy, and the policy still asks
        for no public issue."""
        config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
        urls = [link["url"] for link in config["contact_links"]]
        assert REPO_URL + "/security/policy" in urls
        policy = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
        assert "Do not open a public issue" in policy

    def test_the_policy_has_a_way_when_the_private_form_is_off(self):
        """Private reporting is a setting of the repository, and a setting
        can be off. The policy then still has a way, and that way puts no
        detail in public."""
        policy = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
        section = policy.split("## Reporting a vulnerability")[1].split("\n## ")[0]
        assert "If that button is not there" in section
        assert "without the details" in section


@pytest.mark.parametrize("name", FORMS)
class TestEveryForm:
    def test_it_has_the_top_level_keys_github_wants(self, name):
        form = load(name)
        assert isinstance(form, dict)
        assert set(form) <= TOP_KEYS, set(form) - TOP_KEYS
        # Every key is a string: `on:` or `yes:` would be a boolean here.
        assert all(isinstance(k, str) for k in form)
        assert isinstance(form["name"], str) and len(form["name"].strip()) > 3
        assert isinstance(form["description"], str) and form["description"].strip()
        assert isinstance(form["body"], list) and form["body"]

    def test_its_labels_are_labels_the_repository_has(self, name):
        labels = load(name).get("labels", [])
        assert isinstance(labels, list)
        assert set(labels) <= REPO_LABELS, set(labels) - REPO_LABELS

    def test_every_block_is_one_github_can_draw(self, name):
        for i, block in enumerate(load(name)["body"]):
            where = f"{name} body[{i}]"
            assert isinstance(block, dict), where
            assert set(block) <= BLOCK_KEYS, (where, set(block) - BLOCK_KEYS)
            assert block.get("type") in ELEMENTS, (where, block.get("type"))
            attributes, validations = ELEMENTS[block["type"]]
            attrs = block.get("attributes")
            assert isinstance(attrs, dict), where
            assert set(attrs) <= attributes, (where, set(attrs) - attributes)
            assert set(block.get("validations", {})) <= validations, where
            if block["type"] == "markdown":
                assert "id" not in block, where
                value = attrs.get("value")
                assert isinstance(value, str) and value.strip(), where
                continue
            # A label YAML reads as a number or a boolean is refused.
            assert isinstance(attrs.get("label"), str) and attrs["label"].strip(), where
            for key in ("description", "placeholder", "value", "render"):
                if key in attrs:
                    text = attrs[key]
                    assert isinstance(text, str) and text.strip(), (where, key)
            if "required" in block.get("validations", {}):
                assert isinstance(block["validations"]["required"], bool), where

    def test_it_asks_for_something(self, name):
        """"Body must contain at least one non-markdown field"."""
        assert fields(load(name))

    def test_ids_are_plain_and_no_two_are_the_same(self, name):
        ids = [b["id"] for b in fields(load(name)) if "id" in b]
        for one in ids:
            assert isinstance(one, str) and re.fullmatch(r"[A-Za-z0-9_-]+", one), one
        assert len(ids) == len(set(ids)), ids

    def test_no_two_labels_are_the_same_to_github(self, name):
        """"Body must have unique labels" and "Labels are too similar": the
        labels of the fields and of every checkbox, compared on their letters
        and digits."""
        labels = []
        for block in fields(load(name)):
            labels.append(block["attributes"]["label"])
            if block["type"] == "checkboxes":
                labels += [o["label"] for o in block["attributes"]["options"]]
        normals = [normal(label) for label in labels]
        assert all(normals), labels
        assert len(normals) == len(set(normals)), labels

    def test_no_typed_field_is_labelled_with_a_word_github_refuses(self, name):
        for block in fields(load(name)):
            if block["type"] in ("input", "textarea"):
                label = block["attributes"]["label"].lower()
                assert not any(w in label for w in FORBIDDEN_IN_LABELS), label

    def test_a_dropdown_offers_strings_and_each_once(self, name):
        for block in fields(load(name)):
            if block["type"] != "dropdown":
                continue
            options = block["attributes"].get("options")
            assert isinstance(options, list) and options
            # An unquoted Yes, No, On or Off is a boolean, and GitHub wants
            # strings. "None" is its own word for no choice.
            assert all(isinstance(o, str) and o.strip() for o in options), options
            assert len(options) == len(set(options)), options
            assert not any(o.strip().lower() == "none" for o in options), options
            if "default" in block["attributes"]:
                default = block["attributes"]["default"]
                assert isinstance(default, int) and not isinstance(default, bool)
                assert 0 <= default < len(options)
                assert not any(o.strip().lower() == "n/a" for o in options)
            if "multiple" in block["attributes"]:
                assert isinstance(block["attributes"]["multiple"], bool)

    def test_a_checkbox_has_a_label_and_says_whether_it_must_be_ticked(self, name):
        for block in fields(load(name)):
            if block["type"] != "checkboxes":
                continue
            options = block["attributes"].get("options")
            assert isinstance(options, list) and options
            for option in options:
                assert set(option) <= {"label", "required"}, option
                assert isinstance(option["label"], str) and option["label"].strip()
                assert isinstance(option.get("required", False), bool)

    def test_it_asks_which_fws_and_which_arm(self, name):
        """CONTRIBUTING.md tells a reader that every form asks for the FWS
        version and for the arm. A form that drops either makes that false."""
        asked = by_id(load(name))
        assert "fws-version" in asked, f"{name} does not ask for the FWS version"
        assert "arm" in asked, f"{name} does not ask for the arm"

    def test_nobody_is_asked_to_post_a_way_to_move_a_robot(self, name):
        """Every form has a box that must be ticked, and it names the policy
        for what does not belong in a public issue."""
        boxes = [o for block in fields(load(name)) if block["type"] == "checkboxes"
                 for o in block["attributes"]["options"]]
        assert any(o.get("required") is True and "SECURITY.md" in o["label"]
                   for o in boxes), name


class TestWhatAReportSays:
    """A fault or a controller's answer means little without the arm, its
    robot software and the FWS that met it."""

    def test_a_bug_report_says_which_fws_and_where_it_ran(self):
        form = by_id(load("bug_report.yml"))
        assert required(form["what-happened"])
        assert required(form["fws-version"])
        assert required(form["ran-on"])
        assert form["ran-on"]["type"] == "dropdown"
        # A fault on the simulator has no arm, so these two are asked for
        # and not demanded.
        assert "arm" in form and "robot-software" in form

    def test_a_controller_report_names_the_arm_its_software_and_the_answer(self):
        form = by_id(load("controller_report.yml"))
        for field in ("arm", "robot-software", "fws-version", "seen"):
            assert required(form[field]), field

    def test_a_controller_report_is_first_hand(self):
        """The record takes what someone saw on a controller, so the form asks
        the reporter to say that they did."""
        form = load("controller_report.yml")
        boxes = [o for block in fields(form) if block["type"] == "checkboxes"
                 for o in block["attributes"]["options"]]
        assert any(o.get("required") is True and "myself" in o["label"]
                   for o in boxes)

    def test_the_way_to_read_the_robot_software_is_one_the_gateway_has(self):
        """The forms say where the version is read. That route has to exist."""
        import json
        paths = json.loads((ROOT / "openapi.json").read_text())["paths"]
        for name in ("bug_report.yml", "controller_report.yml"):
            text = (FORMS_DIR / name).read_text(encoding="utf-8")
            routes = set(re.findall(r"GET (/api/v1/[a-z0-9_/-]+)", text))
            assert "/api/v1/system/version" in routes, name
            for route in routes:
                assert "get" in paths[route], (name, route)

    def test_a_feature_request_says_whether_it_moves_the_arm(self):
        form = by_id(load("feature_request.yml"))
        assert required(form["goal"])
        assert required(form["reach"])
        assert form["reach"]["type"] == "dropdown"


class TestThePullRequestTemplate:
    HEADINGS = ("What", "Why", "Safety note", "Not in this change", "Checks")

    def text(self) -> str:
        return PR_TEMPLATE.read_text(encoding="utf-8")

    def test_it_has_the_five_headings_in_order(self):
        found = re.findall(r"^## (.+)$", self.text(), re.M)
        assert tuple(found) == self.HEADINGS

    def test_every_command_it_names_is_one_the_guide_gives(self):
        """A template that names a command of its own goes stale alone. Each
        command in it is in CONTRIBUTING.md or AGENTS.md, word for word."""
        guides = ((ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
                  + (ROOT / "AGENTS.md").read_text(encoding="utf-8"))
        commands = re.findall(r"`([^`\n]+)`", self.text())
        assert commands
        for command in commands:
            assert command in guides, command

    def test_the_safety_note_points_at_what_needs_one(self):
        section = self.text().split("## Safety note")[1].split("## ")[0]
        assert "CONTRIBUTING.md" in section
        guide = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
        assert "## Safety review" in guide

    def test_it_asks_what_ran_on_the_simulator_and_what_on_an_arm(self):
        section = self.text().split("## Checks")[1]
        assert "simulator" in section and "real arm" in section
