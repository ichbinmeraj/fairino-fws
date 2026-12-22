"""`fws --arms` and `fws --urdf <model>`: every FR arm's geometry from the
command line, with no robot, no config and no gateway started."""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET

import pytest

from fws import cli


@pytest.fixture(autouse=True)
def _no_gateway(monkeypatch):
    """These flags print and exit. Starting a server would be a bug."""
    import uvicorn

    def never(*a, **k):
        raise AssertionError("the gateway was started")
    monkeypatch.setattr(uvicorn, "run", never)


class TestUrdf:
    def test_it_prints_a_urdf_for_the_model(self, capsys):
        assert cli.main(["--urdf", "fr10"]) == 0
        root = ET.fromstring(capsys.readouterr().out)
        assert root.get("name") == "fr10"
        j3 = next(j for j in root.findall("joint") if j.get("name") == "j3")
        assert float(j3.find("origin").get("xyz").split()[0]) == -0.7

    def test_the_model_name_is_not_case_sensitive(self, capsys):
        assert cli.main(["--urdf", "FR5-WML"]) == 0
        assert ET.fromstring(capsys.readouterr().out).get("name") == "fr5-wml"

    def test_visuals_can_be_left_out(self, capsys):
        assert cli.main(["--urdf", "fr10", "--visuals", "none"]) == 0
        assert "<visual>" not in capsys.readouterr().out
        assert cli.main(["--urdf", "fr10"]) == 0
        assert "<visual>" in capsys.readouterr().out

    def test_dynamics_adds_what_a_simulator_needs(self, capsys):
        assert cli.main(["--urdf", "fr10", "--dynamics", "published"]) == 0
        root = ET.fromstring(capsys.readouterr().out)
        upper = next(ln for ln in root.findall("link")
                     if ln.get("name") == "j2_link")
        assert float(upper.find("inertial").find("mass").get("value")) == 19.59
        assert cli.main(["--urdf", "fr10"]) == 0
        assert "<inertial>" not in capsys.readouterr().out

    def test_a_model_with_no_usable_dynamics_exits_2_and_says_why(
            self, capsys):
        assert cli.main(["--urdf", "fr5-c", "--dynamics", "published"]) == 2
        cap = capsys.readouterr()
        assert cap.out == "", "nothing half-written on stdout"
        assert "disagree" in cap.err

    def test_an_unknown_model_exits_2_and_names_the_known_ones(self, capsys):
        assert cli.main(["--urdf", "fr99"]) == 2
        cap = capsys.readouterr()
        assert cap.out == "", "nothing half-written on stdout"
        assert "fr99" in cap.err and "fr10" in cap.err

    def test_it_needs_no_config_file(self, capsys):
        """A broken config must not stand between a developer and a URDF."""
        assert cli.main(["--config", "/nonexistent/fws.toml",
                         "--urdf", "fr3"]) == 0
        assert capsys.readouterr().out.startswith("<?xml")


class TestTheList:
    def test_every_model_is_listed_with_its_lengths_and_trust(self, capsys):
        assert cli.main(["--arms"]) == 0
        out = capsys.readouterr().out
        rows = {line.split()[0]: line.split() for line in out.splitlines()
                if line.startswith("fr")}
        assert len(rows) == 12
        assert rows["fr10"][1:7] == ["180", "700", "586", "159", "114", "106"]
        assert rows["fr10"][-1] == "published"
        assert rows["fr5"][-1] == "measured"
        assert rows["fr5-c"][-1] == "conflict"

    def test_it_says_how_to_get_a_urdf(self, capsys):
        cli.main(["--arms"])
        assert "fws --urdf" in capsys.readouterr().out


class TestPipedIntoHead:
    def test_a_reader_that_leaves_early_is_not_an_error(self, monkeypatch):
        """`fws --arms | head -3` must end quietly, not with a traceback."""
        class Gone:
            def write(self, _text):
                raise BrokenPipeError

            def flush(self):
                raise BrokenPipeError

        monkeypatch.setattr(sys, "stdout", Gone())
        assert cli.main(["--arms"]) == 0
        assert cli.main(["--urdf", "fr10"]) == 0
