"""The console on a simulator whose controller can be told to refuse calls.

    python tests/console/browser/refusing_sim.py plan.json --port 8000

Runs `fws-console --simulator` with every other argument passed on. The
simulated controller reads the file named, ten times a second. It holds a
JSON object:

    {"program": 2, "refuse": ["ProgramStop", "ImmStopJOG", "StopMotion"]}

`program` is set as the controller's program state when what the file says
of it changes: 2 is a running program, 3 a paused one, as in
running_sim.py. So a stop that the controller takes still stops it.

Each call named in `refuse` is answered with a fault from the moment the
file names it, for the rest of the run (FakeController.fail_once). The call
is recorded and changes nothing: a program that a refused ProgramStop was
meant for runs on. That is what a stop meets whose calls the controller
does not take, and what no test reaches through the shipped simulator.

No file, or one that cannot be read, is an empty plan. Nothing in the
gateway is changed. Test-only, not in the wheel.
"""
from __future__ import annotations

import json
import pathlib
import sys
import threading
import time

#: More calls than any run of the tests makes.
FOR_GOOD = 1_000_000


def main(argv: list[str]) -> int:
    plan_file, rest = pathlib.Path(argv[0]), argv[1:]
    from fws.testing import fake_controller

    real = fake_controller.FakeController

    def watched(*a, **kw):
        fake = real(*a, **kw)

        def watch():
            program, refused = None, set()
            while True:
                try:
                    plan = json.loads(plan_file.read_text("utf-8"))
                except (OSError, ValueError):
                    plan = {}
                if not isinstance(plan, dict):
                    plan = {}
                says = plan.get("program")
                if says not in (2, 3):
                    says = 1
                if says != program:
                    fake.state.program_state = says
                    program = says
                for call in plan.get("refuse") or []:
                    if call not in refused:
                        fake.fail_once(call, times=FOR_GOOD)
                        refused.add(call)
                time.sleep(0.1)

        threading.Thread(target=watch, daemon=True).start()
        return fake

    fake_controller.FakeController = watched

    from fws_console.cli import main as console_main
    return console_main(["--simulator", *rest])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
