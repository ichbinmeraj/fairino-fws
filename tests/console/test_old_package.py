"""`fws-console` says so when the old console package is still installed.

Until 0.1.0a5 the console was a package of its own, fairino-fws-console,
and it installed the same files this package installs now: fws_console/ and
the `fws-console` command. pip does not know that two packages write the
same files. With both installed, the page on disk is the one that was
installed last, and removing the old package afterwards removes the files of
this one. `fws-console` cannot tell which page it is about to serve, so it
says what is installed and how to put it right, and starts all the same.

From 0.1.0a6 the old package is empty and only points here; that one is
left alone.
"""
from __future__ import annotations

import pytest

from fws_console import cli


class _Dist:
    def __init__(self, version: str):
        self.version = version


def _installed(version: str | None):
    def lookup(name: str):
        assert name == "fairino-fws-console"
        if version is None:
            raise cli.PackageNotFoundError(name)
        return _Dist(version)
    return lookup


def test_nothing_to_say_when_the_old_package_is_not_installed():
    assert cli.old_package_notice(_installed(None)) is None


@pytest.mark.parametrize("version", [
    "0.1.0a0", "0.1.0a1", "0.1.0a2", "0.1.0a3", "0.1.0a4", "0.1.0a5"])
def test_every_release_that_carried_the_page_is_named(version):
    notice = cli.old_package_notice(_installed(version))
    assert notice is not None
    assert f"fairino-fws-console {version}" in notice
    # The two commands that put it right, in the order that works: removing
    # the old package takes this package's page with it, so the page is
    # installed again afterwards.
    remove = notice.index("pip uninstall fairino-fws-console")
    again = notice.index("pip install --force-reinstall --no-deps fairino-fws")
    assert remove < again


@pytest.mark.parametrize("version", ["0.1.0a6", "0.1.0a7", "0.1.0", "1.0"])
def test_the_empty_package_that_points_here_is_left_alone(version):
    assert cli.old_package_notice(_installed(version)) is None


def test_the_command_prints_the_notice_and_still_starts(monkeypatch, capsys):
    started = {}

    def gateway_main(argv, configure_app=None, **named):
        started["argv"] = argv
        started["hook"] = configure_app
        return 0

    import fws.cli
    monkeypatch.setattr(fws.cli, "main", gateway_main)
    monkeypatch.setattr(cli, "distribution", _installed("0.1.0a5"))

    assert cli.main(["--simulator", "--check"]) == 0
    assert started["argv"] == ["--simulator", "--check"]
    assert started["hook"] is cli.configure_app
    err = capsys.readouterr().err
    assert "fairino-fws-console 0.1.0a5" in err
    assert "pip uninstall fairino-fws-console" in err


def test_the_command_is_quiet_on_a_clean_install(monkeypatch, capsys):
    import fws.cli
    monkeypatch.setattr(fws.cli, "main", lambda argv, configure_app=None, **named: 0)
    monkeypatch.setattr(cli, "distribution", _installed(None))

    assert cli.main(["--simulator", "--check"]) == 0
    assert capsys.readouterr().err == ""
