"""Every way out of the gateway is known, and with it what a stop does
about what goes out that way.

A command to the controller goes through one function, RobotDriver._call,
and is held against a stop there: it is not sent while a stop routine runs,
or when one has run since the request that asked for it arrived. A command
that leaves by another way is held against nothing unless whoever sends it
asks (RobotDriver.not_overtaken). Three did not: the start of a sander that
is switched over the network, a write to an output on a Modbus device, and
what goes to the controller's shell and its file service. The third was
found by the list below, the first time it was run.

So the modules that open a connection are listed here, each with what it
sends. A module that is not in the list fails this test, and the person who
adds it reads the question below before the list grows.
"""
from __future__ import annotations

import ast
import pathlib

import fws

PACKAGE = pathlib.Path(fws.__file__).parent

#: Importing one of these is how a module comes to open a connection.
OPENERS = ("socket", "ssl", "http.client", "urllib.request", "xmlrpc.client",
           "websockets", "ftplib", "smtplib", "telnetlib", "requests",
           "httpx", "aiohttp", "paho", "pymodbus", "serial")

#: Module -> what goes out through it, and what holds it against a stop.
WAYS_OUT = {
    "driver.py":
        "The link to the controller. Every command on it is held against "
        "a stop where it is sent (_call).",
    "files.py":
        "File transfers with the controller. Each is opened by a call over "
        "the link, which is held there.",
    "files_wire.py":
        "The same transfers, for the file routes.",
    "backup.py":
        "Downloads of the controller's data, each opened by a call over "
        "the link or over a connection kept for long downloads. Nothing in "
        "them moves the arm or starts a program.",
    "telemetry.py":
        "The controller's status stream. It is read; nothing is sent.",
    "cnde.py":
        "The controller's other status stream. The gateway names the "
        "fields it wants and reads; no command goes this way.",
    "system_api.py":
        "Asks whether a port of the controller is open. Sends nothing.",
    "modbus.py":
        "Machines and tools on Modbus. A write is held against a stop with "
        "the device in hand (signals.py); what a stop writes is not.",
    "onrobot.py":
        "A sander's box on the network. Its start is held against a stop "
        "before it is sent and again after (sanding_api.py); its stop is "
        "not.",
    "services/shell.py":
        "The controller's own shell, off unless the configuration turns it "
        "on. A command, a restart and a reboot are held against a stop "
        "after the login, before they are sent (services_api.py); the list "
        "of processes, a question, is not.",
    "services/ftp.py":
        "The controller's file service, off unless turned on. Writing and "
        "deleting a file are held against a stop after the login "
        "(services_api.py); listing and reading are not.",
    "services/qconn.py":
        "Reads the banner of a service of the controller, off unless "
        "turned on. It starts and ends no process.",
    "services/lua_validate.py":
        "Connects to a port of the controller and closes again, to see "
        "whether it is taken. Sends nothing.",
    "mqtt.py":
        "Publishes the gateway's state to a broker. It subscribes to "
        "nothing, so no command comes or goes this way.",
    "llm.py":
        "Text to a language model, for the prompt routes. No machine is "
        "at the other end.",
    "client.py":
        "The Python client for the gateway's own API. Not part of a "
        "running gateway.",
}

NEW_WAY_OUT = (
    "{module} opens a connection ({how}) and is not in WAYS_OUT. Can it "
    "carry a command to a machine or a tool? Then that command has to be "
    "held against a stop before it is sent: RobotDriver.not_overtaken, and "
    "'What a stop overtakes' in docs/control-and-safety.md for the two "
    "ways there are to do it. Add the module to WAYS_OUT with what it "
    "sends.")


def _opens(source: str) -> set[str]:
    """The modules in OPENERS that this source imports, anywhere in it."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names = [f"{node.module}.{a.name}" for a in node.names]
            names.append(node.module or "")
        else:
            continue
        for name in names:
            found.update(o for o in OPENERS
                         if name == o or name.startswith(o + "."))
    return found


def _ways_out() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        where = path.relative_to(PACKAGE)
        if where.parts[0] == "testing":      # the stand-ins a test talks to
            continue
        how = _opens(path.read_text(encoding="utf-8"))
        if how:
            out[where.as_posix()] = how
    return out


class TestTheWaysOut:
    def test_every_module_that_opens_a_connection_is_listed(self):
        found = _ways_out()
        new = sorted(set(found) - set(WAYS_OUT))
        assert not new, "\n".join(
            NEW_WAY_OUT.format(module=f"fws/{m}", how=", ".join(sorted(
                found[m]))) for m in new)

    def test_and_the_list_names_none_that_is_gone(self):
        gone = sorted(set(WAYS_OUT) - set(_ways_out()))
        assert not gone, f"no longer opening a connection: {gone}"

    def test_the_two_that_carry_a_command_past_the_controller_ask(self):
        """The start of a sander on the network, and a write to a Modbus
        device: the only calls of either are the ones that ask first."""
        sanding = (PACKAGE / "sanding_api.py").read_text(encoding="utf-8")
        assert sanding.count("link.start(") == 1
        before, after = sanding.split("link.start(")
        assert before.rstrip().endswith("try:")
        # A stop is looked for, and after it the sander's own "off":
        # before the start, and again when the box has answered.
        assert ("d.not_overtaken(SANDER_START)\n"
                "        _not_after_an_off()\n"
                "        try:") in before
        assert after.count("d.not_overtaken(SANDER_START)") == 1
        assert after.count("d.not_overtaken(SANDER_START)\n"
                           "            _not_after_an_off()\n") == 1
        signals = (PACKAGE / "signals.py").read_text(encoding="utf-8")
        assert signals.count("client.write(") == 2
        assert signals.count(
            "first=lambda: d.not_overtaken(MODBUS_WRITE)") == 1
        assert signals.count("if stop_path:\n                client.write(") == 1
        for path in sorted(PACKAGE.rglob("*.py")):
            if path.name in ("sanding_api.py", "signals.py", "modbus.py",
                             "onrobot.py"):
                continue
            if path.relative_to(PACKAGE).parts[0] == "testing":
                continue
            text = path.read_text(encoding="utf-8")
            assert "client.write(" not in text, path.name
            assert "link.start(" not in text, path.name

    def test_the_reader_finds_an_import_wherever_it_is(self):
        assert _opens("import socket\n") == {"socket"}
        assert _opens("def f():\n    from websockets.sync.client import "
                      "connect\n") == {"websockets"}
        assert _opens("from urllib import request\n") == {"urllib.request"}
        assert _opens("import urllib.parse\nimport http\n") == set()
        assert _opens("from . import socket\n") == set()
