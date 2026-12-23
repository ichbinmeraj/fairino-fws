"""The console on a simulator of one robot software release.

    python tests/console/browser/release_sim.py v3.9.8 cnde --port 8000

Runs `fws-console --simulator` with every other argument passed on, and with
the simulated controller built for the release named
(`FakeController.for_release`): its status frame, and CNDE where the release
has it. The second word is the source the gateway reads, `8083` or `cnde`.

`fws-console --simulator` alone is an FR5 on 3.8.5.1, whose readings were
all compared on site. This is for what a newer release looks like before
anything has been confirmed on it. Nothing in the gateway is changed.
Test-only, not in the wheel.
"""
from __future__ import annotations

import sys


def main(argv: list[str]) -> int:
    release, source, rest = argv[0], argv[1], argv[2:]
    from fws import config
    from fws.testing import fake_controller

    real = fake_controller.FakeController
    fake_controller.FakeController = (
        lambda **kw: real.for_release(release, **kw))

    load = config.load

    def load_reading(path=None, **overrides):
        return load(path, **{**overrides, "robot.telemetry_source": source})

    config.load = load_reading

    from fws_console.cli import main as console_main
    return console_main(["--simulator", *rest])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
