"""The motion limits the gateway holds a request to, shown where a person
looks before a start: `fws --check`, the lines at a start, and
`GET /api/v1/system/health`.

None of the three named a limit. A file whose floor read 12 where 120 was
meant passed the check with "configuration OK", and the only way to see the
number in force was to read the file again. A setting that is mistyped is
refused (tests/test_a_setting_the_gateway_does_not_know.py); this is for
the value that is typed right and is not the one that was meant.

Full access lifts every one of these limits (fws/access.py), so what is
shown says whether they are in force, not only what they are.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from fws import cli
from fws import config as config_mod
from fws.testing.harness import gateway

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS = ("jog step 15 deg (joint), 50 mm (linear), 15 deg (rotation); "
            "speed up to 30 %; 0.5 deg inside the joint limits; "
            "no floor (limits.z_floor_mm is not set)")


def _printed(out: str) -> str:
    """The `limits` line of what the command printed, as it was printed."""
    found = [line for line in out.splitlines() if line.startswith("  limits ")]
    assert len(found) == 1, f"{len(found)} limits lines in:\n{out}"
    return found[0]


def _line(out: str) -> str:
    """What that line says, after its name."""
    printed = _printed(out)
    key, text = printed[2:18], printed[19:]
    assert key == "limits".ljust(16), printed
    return text


# -------------------------------------------------------------- for a program
class TestTheSummary:
    def test_it_holds_the_six_limits(self):
        settings = config_mod.load(**{"limits.z_floor_mm": 120,
                                      "limits.jog_max_vel_pct": 10})
        assert settings.summary()["limits"] == {
            "in_force": True,
            "jog_max_deg": 15.0,
            "jog_max_mm": 50.0,
            "rotation_max_deg": 15.0,
            "jog_max_vel_pct": 10.0,
            "limit_margin_deg": 0.5,
            "z_floor_mm": 120.0,
        }

    def test_every_setting_of_the_section_is_in_it(self):
        """A limit added to the section later is shown without being
        remembered here."""
        shown = config_mod.load().summary()["limits"]
        for name in config_mod.LimitSettings.model_fields:
            assert name in shown, f"limits.{name} is not shown"

    def test_no_floor_is_null_and_not_a_height(self):
        assert config_mod.load().summary()["limits"]["z_floor_mm"] is None

    def test_under_full_access_they_are_not_in_force(self):
        settings = config_mod.load(**{"features.full_access": True})
        assert settings.summary()["limits"]["in_force"] is False

    def test_it_is_what_the_requests_are_held_to(self):
        """The same object the routes read: not a copy that could differ."""
        settings = config_mod.load(**{"limits.jog_max_deg": 7})
        assert settings.summary()["limits"]["jog_max_deg"] == \
            settings.limits.jog_max_deg == 7


# --------------------------------------------------------------- for a person
class TestTheLine:
    def test_it_names_every_limit_with_its_unit(self):
        assert config_mod.load().limits_text() == DEFAULTS

    def test_a_floor_is_shown_with_its_height(self):
        text = config_mod.load(**{"limits.z_floor_mm": 120}).limits_text()
        assert text.endswith("; floor z 120 mm"), text
        assert "no floor" not in text

    def test_a_floor_at_zero_is_a_floor(self):
        """0 is a height. Only a floor that is not set is no floor."""
        text = config_mod.load(**{"limits.z_floor_mm": 0}).limits_text()
        assert text.endswith("; floor z 0 mm"), text
        assert "no floor" not in text

    def test_a_floor_below_the_base_is_shown_with_its_sign(self):
        text = config_mod.load(**{"limits.z_floor_mm": -50}).limits_text()
        assert text.endswith("; floor z -50 mm"), text

    def test_a_fraction_is_not_rounded_away(self):
        text = config_mod.load(**{"limits.jog_max_deg": 2.5,
                                  "limits.z_floor_mm": 120.25}).limits_text()
        assert text.startswith("jog step 2.5 deg (joint), "), text
        assert text.endswith("; floor z 120.25 mm"), text

    def test_a_long_fraction_is_shown_whole(self):
        """Six significant digits would show 1234.57 for this floor."""
        text = config_mod.load(**{"limits.z_floor_mm": 1234.5678}).limits_text()
        assert text.endswith("; floor z 1234.5678 mm"), text

    def test_each_value_stands_where_its_name_does(self):
        """Six different numbers, so one that is shown under another's name
        cannot pass."""
        text = config_mod.load(**{
            "limits.jog_max_deg": 11, "limits.jog_max_mm": 22,
            "limits.rotation_max_deg": 33, "limits.jog_max_vel_pct": 44,
            "limits.limit_margin_deg": 5.5, "limits.z_floor_mm": 66,
        }).limits_text()
        assert text == ("jog step 11 deg (joint), 22 mm (linear), "
                        "33 deg (rotation); speed up to 44 %; "
                        "5.5 deg inside the joint limits; floor z 66 mm")

    def test_under_full_access_it_says_they_are_not_in_force(self):
        text = config_mod.load(**{"features.full_access": True}).limits_text()
        assert text == "NOT IN FORCE under full access: " + DEFAULTS


# --------------------------------------------------------------- the command
class TestTheCommand:
    def test_check_shows_them(self, capsys):
        assert cli.main(["--check"]) == 0
        assert _line(capsys.readouterr().out) == DEFAULTS

    def test_check_shows_the_floor_the_file_gives(self, tmp_path, capsys):
        """12 where 120 was meant: the check passes, and now says 12."""
        path = tmp_path / "fws.toml"
        path.write_text("[limits]\nz_floor_mm = 12\n", encoding="utf-8")
        assert cli.main(["--config", str(path), "--check"]) == 0
        assert _line(capsys.readouterr().out).endswith("; floor z 12 mm")

    def test_a_start_shows_them_too(self, capsys, monkeypatch):
        import uvicorn
        monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: None)
        assert cli.main(["--simulator"]) == 0
        assert _line(capsys.readouterr().out) == DEFAULTS

    def test_no_other_line_of_the_check_changed(self, capsys):
        """The limits at the end, `ask_payload_during_program` before them,
        and the rest as it was: an installer compares the lines of
        `fws --check` before and after an update.

        `access_log` came in after `mqtt` when a site could choose which
        requests get a line in the log
        (tests/test_what_the_request_log_keeps.py). Every other line is
        where it was."""
        assert cli.main(["--check"]) == 0
        lines = capsys.readouterr().out.splitlines()
        keys = [line.split()[0] for line in lines[1:]]
        assert lines[0] == "configuration OK"
        assert keys == ["robot", "telemetry", "bind", "loopback_only",
                        "read_only", "auth", "full_access", "movel",
                        "passthrough", "controller_services", "mqtt",
                        "access_log",
                        "ask_payload_during_program", "limits"], keys
        for line in lines[1:]:
            assert "{" not in line, f"a table printed as it is: {line}"


# ----------------------------------------------------------------- the health
class TestHealth:
    def test_health_names_the_limits_in_force(self):
        with gateway(**{"limits.z_floor_mm": 120,
                        "limits.jog_max_mm": 20}) as g:
            config = g.get("/api/v1/system/health").json()["config"]
        assert config["limits"] == {
            "in_force": True,
            "jog_max_deg": 15.0,
            "jog_max_mm": 20.0,
            "rotation_max_deg": 15.0,
            "jog_max_vel_pct": 30.0,
            "limit_margin_deg": 0.5,
            "z_floor_mm": 120.0,
        }

    def test_health_says_null_for_no_floor(self):
        with gateway() as g:
            config = g.get("/api/v1/system/health").json()["config"]
        assert config["limits"]["z_floor_mm"] is None
        assert config["limits"]["in_force"] is True


# ------------------------------------------------------------------ the pages
class TestThePages:
    def test_the_deployment_page_shows_the_line_as_it_is(self, tmp_path, capsys):
        """The page quotes the line for a floor of 120. A reader compares
        it with their own, so it is the line the command prints."""
        path = tmp_path / "fws.toml"
        path.write_text("[limits]\nz_floor_mm = 120\n", encoding="utf-8")
        assert cli.main(["--config", str(path), "--check"]) == 0
        printed = _printed(capsys.readouterr().out)
        page = (ROOT / "docs" / "reference-and-deployment.md").read_text(
            encoding="utf-8")
        assert printed in page, f"the page does not have:\n{printed}"

    def test_the_page_names_the_field_of_health(self):
        page = (ROOT / "docs" / "reference-and-deployment.md").read_text(
            encoding="utf-8")
        assert re.search(r"`config\.limits`", page), \
            "the page does not say where health shows them"


@pytest.fixture(autouse=True)
def _no_settings_from_the_shell(monkeypatch):
    """A limit set in the shell that runs the tests would be the one shown."""
    import os
    for name in list(os.environ):
        if name.upper().startswith("FWS_LIMITS"):
            monkeypatch.delenv(name)
