"""The console on a simulator whose tool a weight can be hung on.

    python tests/console/browser/weight_sim.py weight.txt --port 8000

Runs `fws-console --simulator` with every other argument passed on. The
simulated controller reads the file named, ten times a second, and hangs
that many kilograms on its tool: `echo 2 > weight.txt` hangs 2 kg, and
`echo 0 > weight.txt` takes them off. A file that is missing or holds no
number is no weight.

The simulator's force reading is still (zeros) and nothing in the gateway
can change it, so the last step of "Commission the sensor" has nothing to
see there. This is how a test, or a person trying the page, hangs the
weight. What the simulated weight does and does not model is said at
`RobotState.ft_reading`. Nothing in the gateway is changed.
Test-only, not in the wheel.
"""
from __future__ import annotations

import pathlib
import sys
import threading
import time


def main(argv: list[str]) -> int:
    weight_file, rest = pathlib.Path(argv[0]), argv[1:]
    from fws.testing import fake_controller

    real = fake_controller.FakeController

    def watched(*a, **kw):
        fake = real(*a, **kw)

        def watch():
            while True:
                try:
                    kg = float(weight_file.read_text().strip())
                except (OSError, ValueError):
                    kg = 0.0
                fake.hang_weight(kg)
                time.sleep(0.1)

        threading.Thread(target=watch, daemon=True).start()
        return fake

    fake_controller.FakeController = watched

    from fws_console.cli import main as console_main
    return console_main(["--simulator", *rest])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
