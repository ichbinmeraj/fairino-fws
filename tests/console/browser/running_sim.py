"""The console on a simulator whose program can be set running from outside.

    python tests/console/browser/running_sim.py program.txt --port 8000

Runs `fws-console --simulator` with every other argument passed on. The
simulated controller reads the file named, ten times a second: `2` in it is
a running program, `3` a paused one, and anything else, or no file, none.
The state is set when what the file says changes, so a stop sent through
the gateway still stops the program.

The arm carries 2.5 kg at (1, 2, 30) mm, and the force sensor is told the
same mass, so the pages have a payload to show.

Starting a program on the simulator takes an upload and the steps of the
Programs page. A test of what a page shows during a run needs none of them,
only the state. Nothing in the gateway is changed.
Test-only, not in the wheel.
"""
from __future__ import annotations

import pathlib
import sys
import threading
import time


def main(argv: list[str]) -> int:
    state_file, rest = pathlib.Path(argv[0]), argv[1:]
    from fws.testing import fake_controller

    real = fake_controller.FakeController

    def watched(*a, **kw):
        fake = real(*a, **kw)
        fake.state.payload_kg = 2.5
        fake.state.payload_cog = [1.0, 2.0, 30.0]
        fake.state.ft_payload_kg = 2.5

        def watch():
            said = None
            while True:
                try:
                    says = int(state_file.read_text().strip())
                except (OSError, ValueError):
                    says = 1
                if says not in (2, 3):
                    says = 1
                if says != said:
                    fake.state.program_state = says
                    said = says
                time.sleep(0.1)

        threading.Thread(target=watch, daemon=True).start()
        return fake

    fake_controller.FakeController = watched

    from fws_console.cli import main as console_main
    return console_main(["--simulator", *rest])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
