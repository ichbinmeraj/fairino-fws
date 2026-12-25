"""A setting the gateway does not know is refused at the start.

The deployment page has said so from the first release: "Unknown keys are
rejected, so a typo is an error at startup rather than a setting that
silently does nothing." It held for a section the gateway does not know and
for nothing inside one. `z_flor_mm = 120` under `[limits]` gave
"configuration OK", and the gateway had no floor at all.

A limit that was typed and is not in force is the worst kind of setting: the
person who wrote it believes the arm is held to it. So the gateway does not
start with a setting it does not know, wherever the setting came from: the
file, an environment variable, or the caller of `config.load`.

What it says matters as much. It names the setting and the nearest one it
does know, and it never repeats the value, which pydantic's own message
would: a mistyped `ftp_pasword` must not put the password in the journal.
"""
from __future__ import annotations

import json
import re
import tomllib
import typing
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from fws import cli
from fws import config as config_mod

ROOT = Path(__file__).resolve().parent.parent

#: Every section of the settings, by the name a file gives it.
SECTIONS = sorted(config_mod.Settings.model_fields)

#: A name no section has, and no section will be given.
NOT_A_SETTING = "no_such_setting_zq"

#: Variables the pages name to show what is refused: a mistyped key and a
#: mistyped section.
SHOWN_AS_MISTAKES = {"FWS_LIMITS__Z_FLOR_MM", "FWS_LIMTS__Z_FLOOR_MM"}

#: The same for a whole section in one variable, shown with its table.
TABLES_SHOWN_AS_MISTAKES = {"FWS_LIMTS"}


def _models(annotation) -> list[type[BaseModel]]:
    """The settings models named in an annotation, however it wraps them."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    found: list[type[BaseModel]] = []
    for arg in typing.get_args(annotation):
        found += _models(arg)
    return found


def _every_model(model: type[BaseModel], seen: set | None = None
                 ) -> set[type[BaseModel]]:
    """`model` and every model a field of it holds, all the way down."""
    seen = set() if seen is None else seen
    if model in seen:
        return seen
    seen.add(model)
    for field in model.model_fields.values():
        for inner in _models(field.annotation):
            _every_model(inner, seen)
    return seen


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "fws.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _refusal(tmp_path: Path, text: str) -> str:
    """What `config.load` says when it refuses the file `text`."""
    with pytest.raises(config_mod.UnknownSetting) as caught:
        config_mod.load(_write(tmp_path, text))
    return str(caught.value)


# ------------------------------------------------------------ every section
class TestEverySection:
    def test_the_sections_are_found(self):
        assert len(SECTIONS) >= 16, SECTIONS
        assert {"robot", "limits", "safety", "zones", "services"} <= set(SECTIONS)

    @pytest.mark.parametrize("section", SECTIONS)
    def test_a_key_it_does_not_have_is_refused(self, section, tmp_path):
        said = _refusal(tmp_path, f"[{section}]\n{NOT_A_SETTING} = 1\n")
        assert f"[{section}]" in said, said
        assert NOT_A_SETTING in said, said

    def test_every_model_of_the_settings_refuses_what_it_does_not_know(self):
        """A model inside a section (a Modbus device, a safe output) is read
        from the same file. One that takes anything would be the hole a
        section added later falls into, so each is asked."""
        models = _every_model(config_mod.Settings)
        assert len(models) > len(SECTIONS), sorted(m.__name__ for m in models)
        lenient = sorted(m.__name__ for m in models
                         if m.model_config.get("extra") != "forbid")
        assert not lenient, f"these take a key they do not know: {lenient}"

    def test_a_table_inside_a_section_is_held_to_it_too(self, tmp_path):
        said = _refusal(tmp_path, (
            "[[modbus.devices]]\n"
            'name = "sander"\n'
            'host = "192.168.57.9"\n'
            f"{NOT_A_SETTING} = 1\n"))
        assert NOT_A_SETTING in said, said
        assert "[modbus] devices, entry 1, has no setting" in said, said

    def test_a_section_it_does_not_know_is_still_refused(self, tmp_path):
        said = _refusal(tmp_path, '[robots]\nip = "192.168.57.2"\n')
        assert "[robots]" in said, said


# ------------------------------------------------------- the case it is for
class TestAFloorThatWasMistyped:
    """`limits.z_floor_mm` refuses any commanded pose below a height, and
    unset means no floor. Mistyped, it used to mean no floor as well."""

    def test_it_is_not_taken_for_no_floor(self, tmp_path):
        said = _refusal(tmp_path, "[limits]\nz_flor_mm = 120\n")
        assert "z_flor_mm" in said and "z_floor_mm" in said, said

    def test_typed_right_it_is_the_floor(self, tmp_path):
        settings = config_mod.load(_write(tmp_path, "[limits]\nz_floor_mm = 120\n"))
        assert settings.limits.z_floor_mm == 120


# ------------------------------------------------- the three ways it comes in
class TestWhereItCameFrom:
    def test_the_file_is_named(self, tmp_path):
        path = _write(tmp_path, "[limits]\nz_flor_mm = 120\n")
        with pytest.raises(config_mod.UnknownSetting) as caught:
            config_mod.load(path)
        assert str(path) in str(caught.value)

    def test_an_environment_variable_is_refused_and_named(self, monkeypatch):
        """A drop-in's `Environment=FWS_...` wins over the file, so a typo
        there undoes a limit just the same."""
        monkeypatch.setenv("FWS_LIMITS__Z_FLOR_MM", "120")
        with pytest.raises(config_mod.UnknownSetting) as caught:
            config_mod.load()
        said = str(caught.value)
        assert "FWS_LIMITS__Z_FLOR_MM" in said, said
        assert "z_floor_mm" in said, said

    def test_a_variable_whose_section_is_mistyped_is_refused(self, monkeypatch):
        """pydantic-settings looks a variable up by its section, so one in a
        section that does not exist is never looked at: the floor it sets
        would not be in force, and nothing would say so."""
        monkeypatch.setenv("FWS_LIMTS__Z_FLOOR_MM", "120")
        with pytest.raises(config_mod.UnknownSetting) as caught:
            config_mod.load()
        said = str(caught.value)
        assert "FWS_LIMTS__Z_FLOOR_MM" in said, said
        assert "FWS_LIMITS__Z_FLOOR_MM" in said, said
        assert "120" not in said, said

    def test_a_section_given_in_one_variable_is_held_to_it(self, monkeypatch):
        """A whole section can stand in one variable, as a table. Its names
        are the section's names, and the variable is the place to look."""
        monkeypatch.setenv("FWS_LIMITS", '{"z_flor_mm": 120}')
        with pytest.raises(config_mod.UnknownSetting) as caught:
            config_mod.load()
        said = str(caught.value)
        assert caught.value.names == ["limits.z_flor_mm"]
        assert "in the environment variable FWS_LIMITS)" in said, said
        assert "Did you mean z_floor_mm?" in said, said
        assert "120" not in said, said

    def test_a_table_in_such_a_variable_is_held_to_it(self, monkeypatch):
        monkeypatch.setenv(
            "FWS_MODBUS__DEVICES",
            '[{"name": "press", "host": "10.0.0.5", "readonly": true}]')
        with pytest.raises(config_mod.UnknownSetting) as caught:
            config_mod.load()
        said = str(caught.value)
        assert "in the environment variable FWS_MODBUS__DEVICES)" in said, said
        assert "Did you mean read_only?" in said, said

    def test_a_variable_is_not_named_for_what_the_file_holds(
            self, monkeypatch, tmp_path):
        """The variable gives the section too, with a name that is right.
        The mistyped one is the file's, and only the file is named."""
        monkeypatch.setenv("FWS_LIMITS", '{"jog_max_deg": 5}')
        path = _write(tmp_path, "[limits]\nz_flor_mm = 120\n")
        with pytest.raises(config_mod.UnknownSetting) as caught:
            config_mod.load(path)
        said = str(caught.value)
        assert str(path) in said, said
        assert "FWS_LIMITS" not in said, said

    def test_a_mistyped_section_given_in_one_variable_is_refused(
            self, monkeypatch):
        """No double underscore, and still a floor that would not be in
        force: the value is a table, which is how a section is given."""
        monkeypatch.setenv("FWS_LIMTS", '{"z_floor_mm": 120}')
        with pytest.raises(config_mod.UnknownSetting) as caught:
            config_mod.load()
        said = str(caught.value)
        assert caught.value.names == ["FWS_LIMTS"]
        assert "The environment variable FWS_LIMTS names no section." in said, said
        assert "Did you mean FWS_LIMITS?" in said, said
        assert "120" not in said, said

    @pytest.mark.parametrize("name, value", [
        ("FWS_CONFIG", "/etc/fws/fws.toml"),
        ("FWS_URL", "http://127.0.0.1:8080"),
        ("FWS_API_KEY", "x"),
        ("FWS_CHROMIUM", "/usr/bin/chromium"),
        ("FWS_PANEL_PORT", "8100"),
        ("FWS_BROWSER_REQUIRED", "1"),
        ("FWS_TEST_SDK", "1"),
        ("FWS_CELL_IS_CLEAR", "yes"),
        # Not a table, so not a section: a list, a number, a word in braces.
        ("FWS_NOTES", "[1, 2]"),
        ("FWS_COUNT", "7"),
        ("FWS_TITLE", "{not a table"),
    ])
    def test_a_variable_that_is_no_setting_is_left_alone(
            self, name, value, monkeypatch):
        """The command, the client, the tests and other programs have
        variables of their own under the same prefix. None has a double
        underscore, and none holds a table."""
        monkeypatch.setenv(name, value)
        config_mod.load()

    def test_a_variable_in_small_letters_is_held_to_it_too(self, monkeypatch):
        monkeypatch.setenv("fws_limits__z_flor_mm", "120")
        with pytest.raises(config_mod.UnknownSetting) as caught:
            config_mod.load()
        assert "fws_limits__z_flor_mm" in str(caught.value)

    def test_a_variable_that_is_a_setting_is_still_read(self, monkeypatch):
        monkeypatch.setenv("FWS_LIMITS__Z_FLOOR_MM", "120")
        assert config_mod.load().limits.z_floor_mm == 120

    def test_the_caller_of_load_is_held_to_it(self):
        with pytest.raises(config_mod.UnknownSetting) as caught:
            config_mod.load(**{"limits.z_flor_mm": 120})
        assert "z_flor_mm" in str(caught.value)

    def test_what_is_right_loads_as_before(self, tmp_path):
        settings = config_mod.load(_write(
            tmp_path, '[robot]\nip = "192.168.58.2"\n\n[limits]\nz_floor_mm = 120\n'))
        assert settings.robot.ip == "192.168.58.2"
        assert settings.limits.z_floor_mm == 120


# ------------------------------------------------------------- what it says
class TestWhatItSays:
    def test_it_names_the_setting_that_was_meant(self, tmp_path):
        said = _refusal(tmp_path, "[limits]\nz_flor_mm = 120\n")
        assert "[limits] has no setting z_flor_mm" in said, said
        assert "Did you mean z_floor_mm?" in said, said

    def test_it_names_the_section_that_was_meant(self, tmp_path):
        said = _refusal(tmp_path, "[limts]\nz_floor_mm = 120\n")
        assert "[limits]" in said, said

    def test_it_makes_no_guess_when_nothing_is_near(self, tmp_path):
        """It lists what the section has, so the right name is on the page."""
        said = _refusal(tmp_path, f"[limits]\n{NOT_A_SETTING} = 1\n")
        assert "did you mean" not in said.lower(), said
        assert "Its settings are:" in said and "z_floor_mm" in said, said

    def test_it_never_repeats_the_value(self, tmp_path):
        """pydantic's message prints `input_value=...`. A mistyped password
        setting would put the password into the journal and into whatever
        the message is pasted into."""
        secret = "hunter2-not-a-real-one"
        said = _refusal(tmp_path, f'[services]\nftp_pasword = "{secret}"\n')
        assert "ftp_pasword" in said
        assert secret not in said, said

    def test_nor_the_values_of_a_section_it_does_not_know(self, tmp_path):
        secret = "hunter2-not-a-real-one"
        said = _refusal(tmp_path, f'[servces]\nftp_password = "{secret}"\n')
        assert secret not in said, said

    def test_every_one_is_named_at_once(self, tmp_path):
        """So a file is put right in one go, not one start at a time."""
        said = _refusal(tmp_path, (
            "[limits]\nz_flor_mm = 120\n\n"
            '[robot]\ntelemetry_souce = "cnde"\n'))
        assert "z_flor_mm" in said and "telemetry_souce" in said, said

    def test_it_says_why_it_does_not_start(self, tmp_path):
        said = _refusal(tmp_path, "[limits]\nz_flor_mm = 120\n")
        assert "does not start" in said, said

    def test_a_wrong_value_beside_it_is_reported_as_well(self, tmp_path):
        said = _refusal(tmp_path, (
            "[limits]\nz_flor_mm = 120\n\n"
            '[server]\nport = "not a number"\n'))
        assert "z_flor_mm" in said
        assert "server.port" in said, said
        assert "not a number" not in said, said


class TestAnyOtherRefusalOfTheSettings:
    """A value of the wrong kind is refused by pydantic, in pydantic's own
    words, and those repeat the input unless they are told not to."""

    def test_a_password_of_the_wrong_kind_is_not_repeated(self, tmp_path):
        with pytest.raises(Exception) as caught:
            config_mod.load(_write(tmp_path, "[services]\nftp_password = 4815162342\n"))
        said = str(caught.value)
        assert "ftp_password" in said, said
        assert "4815162342" not in said, said

    def test_the_command_does_not_repeat_it_either(self, tmp_path, capsys):
        path = _write(tmp_path, "[services]\nftp_password = 4815162342\n")
        assert cli.main(["--config", str(path), "--check"]) == 2
        said = capsys.readouterr().err
        assert "ftp_password" in said and "4815162342" not in said, said

    def test_a_section_built_on_its_own_does_not_repeat_it_either(self):
        """A test or a tool can build one section without the rest."""
        with pytest.raises(ValidationError) as caught:
            config_mod.ControllerServicesSettings(ftp_password=918273645)
        assert "918273645" not in str(caught.value), str(caught.value)

    def test_what_was_wrong_is_still_said(self, tmp_path):
        with pytest.raises(Exception) as caught:
            config_mod.load(_write(tmp_path, '[server]\nport = "not a number"\n'))
        said = str(caught.value)
        assert "server" in said and "port" in said, said
        assert "integer" in said, said
        assert "not a number" not in said, said


# -------------------------------------------------------------- the command
class TestTheCommand:
    def test_check_refuses_the_file_and_says_which_setting(self, tmp_path, capsys):
        path = _write(tmp_path, "[limits]\nz_flor_mm = 120\n")
        assert cli.main(["--config", str(path), "--check"]) == 2
        said = capsys.readouterr().err
        assert "z_flor_mm" in said and "z_floor_mm" in said, said
        assert "Traceback" not in said

    def test_check_passes_a_file_that_is_right(self, tmp_path, capsys):
        path = _write(tmp_path, "[limits]\nz_floor_mm = 120\n")
        assert cli.main(["--config", str(path), "--check"]) == 0
        assert "configuration OK" in capsys.readouterr().out


# --------------------------------------- what this project's own pages write
def _toml_blocks(text: str) -> list[str]:
    return re.findall(r"```toml\n(.*?)```", text, flags=re.S)


def _pages() -> list[Path]:
    return [*sorted((ROOT / "docs").glob("*.md")), ROOT / "README.md",
            ROOT / "SAFETY.md", ROOT / "AGENTS.md", ROOT / "CONTRIBUTING.md"]


def _unknown_in(data: dict) -> list[str]:
    """The settings in `data` the gateway does not know, as dotted names.
    Values are not judged: an example may name a file that is not there."""
    return config_mod.unknown_settings(data)


class TestThePagesOfThisProject:
    """With a typo refused, a typo in an example stops a reader's gateway.
    So every example is asked the same question a start asks."""

    def test_every_settings_example_in_the_pages_holds_only_settings(self):
        bad, asked = [], 0
        for page in _pages():
            for block in _toml_blocks(page.read_text(encoding="utf-8")):
                try:
                    data = tomllib.loads(block)
                except tomllib.TOMLDecodeError:
                    continue  # a fragment with "..." in it, not a file
                if not set(data) & set(SECTIONS):
                    continue  # TOML for something else
                asked += 1
                for name in _unknown_in(data):
                    bad.append(f"{page.name}: {name}")
        assert asked >= 8, f"only {asked} settings examples were found"
        assert not bad, "examples with a setting the gateway does not know:\n" \
            + "\n".join(bad)

    @pytest.mark.parametrize("name", ["fws.toml.example",
                                      "fws-live.toml.example"])
    def test_the_example_files_hold_only_settings(self, name):
        data = tomllib.loads((ROOT / name).read_text(encoding="utf-8"))
        assert data, f"{name} sets nothing"
        assert not _unknown_in(data)

    def test_the_settings_a_commented_line_of_an_example_offers_exist(self):
        """Most of an example file is commented out: `# z_floor_mm = 120`,
        or a whole `# [[modbus.devices]]` table. A reader removes the `#`,
        so those names are held to the same."""
        bad, asked = [], 0
        for name in ("fws.toml.example", "fws-live.toml.example"):
            path: list[str] = []
            table_of_many = False
            for line in (ROOT / name).read_text(encoding="utf-8").splitlines():
                header = re.match(
                    r"^#?\s*(\[\[?)([a-z_]+(?:\.[a-z_]+)*)\]\]?\s*$", line)
                if header:
                    path = header.group(2).split(".")
                    table_of_many = header.group(1) == "[["
                    continue
                offered = re.match(r"^#\s*([a-z_][a-z0-9_]*)\s*=\s*\S", line)
                if not (offered and path):
                    continue
                asked += 1
                probe: dict = {offered.group(1): 0}
                if table_of_many:
                    probe = {path[-1]: [probe]}
                    outer = path[:-1]
                else:
                    outer = path
                for part in reversed(outer):
                    probe = {part: probe}
                if _unknown_in(probe):
                    bad.append(f"{name}: [{'.'.join(path)}] {offered.group(1)}")
        assert asked > 20, f"only {asked} commented settings were found"
        assert not bad, "\n".join(bad)

    def test_the_deployment_page_shows_the_refusal_as_it_is(self, tmp_path):
        """The page quotes the message for `z_flor_mm`. A reader looks for
        those words in a journal, so they are the words the gateway uses."""
        path = _write(tmp_path, "[limits]\nz_flor_mm = 120\n")
        with pytest.raises(config_mod.UnknownSetting) as caught:
            config_mod.load(path)
        said = str(caught.value).replace(str(path), "/etc/fws/fws.toml")
        page = (ROOT / "docs" / "reference-and-deployment.md").read_text(
            encoding="utf-8")
        for line in said.splitlines():
            assert line in page, f"the page does not have: {line}"

    def test_every_variable_the_pages_name_is_a_setting(self):
        """`FWS_SECTION__KEY`, in the pages and in the files a deployment
        copies from. The two the pages show as mistakes are the exception,
        and they have to be mistakes."""
        files = [*_pages(), ROOT / "Dockerfile", ROOT / "compose.yaml",
                 ROOT / "deploy" / "fws.service", ROOT / "CHANGELOG.md"]
        variable = re.compile(r"\bFWS_([A-Z]+(?:_[A-Z]+)*?)__([A-Z0-9_]+)\b")
        bad, asked, shown = [], 0, set()
        for file in files:
            for section, key in variable.findall(file.read_text(encoding="utf-8")):
                name = f"FWS_{section}__{key}"
                unknown = bool(_unknown_in({section.lower(): {key.lower(): 0}}))
                if name in SHOWN_AS_MISTAKES:
                    shown.add(name)
                    assert unknown, f"{name} is a setting, so no mistake"
                    continue
                asked += 1
                if unknown:
                    bad.append(f"{file.name}: {name}")
        assert asked >= 5, f"only {asked} variables were found"
        assert shown == SHOWN_AS_MISTAKES, SHOWN_AS_MISTAKES - shown
        assert not bad, ("variables that name no setting:\n"
                         + "\n".join(sorted(set(bad))))

    def test_every_section_the_pages_give_in_one_variable_is_right(self):
        """`FWS_SECTION='{"key": value}'`: the section is one, and every
        name in the table is a setting of it."""
        files = [*_pages(), ROOT / "CHANGELOG.md"]
        table = re.compile(r"""\bFWS_([A-Z]+(?:_[A-Z]+)*)='(\{[^'\n]*\})'""")
        bad, asked, shown = [], 0, set()
        for file in files:
            for section, text in table.findall(file.read_text(encoding="utf-8")):
                name = f"FWS_{section}"
                unknown = _unknown_in({section.lower(): json.loads(text)})
                if name in TABLES_SHOWN_AS_MISTAKES:
                    shown.add(name)
                    assert unknown, f"{name} is a section, so no mistake"
                    continue
                asked += 1
                if unknown:
                    bad.append(f"{file.name}: {name}={text} ({', '.join(unknown)})")
        assert asked >= 1, "no page shows a section in one variable"
        assert shown == TABLES_SHOWN_AS_MISTAKES, TABLES_SHOWN_AS_MISTAKES - shown
        assert not bad, "\n".join(sorted(set(bad)))
