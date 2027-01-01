"""FWS command-line entry point."""
from __future__ import annotations

import argparse
import contextlib
import os
import pathlib
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING

from . import config as config_mod

if TYPE_CHECKING:
    from fastapi import FastAPI

    from .config import Settings


def _version_line() -> str:
    """'fws 0.1.0a15'. Read from the installed package, without importing the
    gateway: asking for the version must not open a port or a file."""
    from importlib.metadata import PackageNotFoundError, version
    try:
        return f"fws {version('fairino-fws')}"
    except PackageNotFoundError:  # a checkout that was never installed
        return "fws 0.0.0+dev"


def build_parser(prog: str = "fws",
                 description: str = "REST + WebSocket gateway for Fairino "
                                    "collaborative robots.",
                 ) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=prog,
        description=description,
        epilog="FWS is not a safety device. No endpoint is an emergency stop. "
               "See SAFETY.md.",
    )
    p.add_argument("--version", action="version", version=_version_line(),
                   help="Print the installed version and exit.")
    p.add_argument("--config", type=pathlib.Path,
                   default=os.environ.get("FWS_CONFIG"),
                   help="path to fws.toml")
    p.add_argument("--robot-ip", dest="robot.ip",
                   help="controller address (default 192.168.57.2; the teach "
                        "port is 192.168.58.2)")
    p.add_argument("--bind", dest="server.bind_host",
                   help="bind address (default 127.0.0.1)")
    p.add_argument("--port", dest="server.port", type=int,
                   help="listen port (default 8000)")
    p.add_argument("--read-only", dest="server.read_only",
                   action="store_const", const=True, default=None,
                   help="serve observation only: every non-GET operation is "
                        "refused, including stop. The gateway cannot command "
                        "the arm at all in this mode")
    p.add_argument("--full-access", dest="features.full_access",
                   action="store_true", default=None,
                   help="DEVELOPER MODE: turn off every software guard -- "
                        "leases, confirmations, jog bounds, refused commands, "
                        "disabled features and the startup safety checks. A "
                        "wrong command can then brick or power off the "
                        "controller. Only on a cell you control physically.")
    p.add_argument("--simulator", "--sim", action="store_true",
                   help="run against a built-in simulated controller instead "
                        "of a robot. Needs no hardware; reproduces the "
                        "firmware quirks FWS was built against and moves the "
                        "gateway's own model of a real FR arm (--arm, FR5 by "
                        "default)")
    p.add_argument("--arms", action="store_true",
                   help="list every FR arm the gateway has geometry for, "
                        "with its link lengths and how far to trust them, "
                        "and exit. Needs no robot")
    p.add_argument("--urdf", metavar="ARM",
                   help="print a URDF for an FR arm (fr3, fr5, fr10, fr16, "
                        "fr20, fr30, fr5-wml, ...) and exit. Needs no robot: "
                        "fws --urdf fr10 > fr10.urdf")
    p.add_argument("--visuals", choices=("primitives", "none"),
                   default="primitives",
                   help="with --urdf: 'primitives' draws stand-in cylinders "
                        "(default), 'none' is pure kinematics")
    p.add_argument("--dynamics", choices=("none", "published"),
                   default="none",
                   help="with --urdf: 'published' adds a mass, centre of "
                        "mass and inertia tensor per link and an effort "
                        "limit per joint, for a simulator. 'none' (default) "
                        "leaves them out")
    p.add_argument("--check-urdf", metavar="FILE",
                   help="compare someone else's URDF of an FR arm with the "
                        "reference and exit: link lengths, and each link's "
                        "centre of mass. Needs --arm. Exits 0 when they "
                        "agree and 1 when they do not. Needs no robot: "
                        "fws --check-urdf fairino5_v6.urdf --arm fr5")
    p.add_argument("--arm", metavar="ARM",
                   help="with --simulator: the FR arm it moves (fr5, the "
                        "default, fr20, fr10, ...; see --arms). With "
                        "--check-urdf: the FR arm the file describes")
    p.add_argument("--check", action="store_true",
                   help="validate configuration and exit without starting")
    p.add_argument("--print-config", action="store_true",
                   help="print the resolved configuration and exit")
    return p


def _print_arms() -> int:
    """Every FR arm with published geometry: one line each."""
    from . import arm_reference as ref
    from . import arms
    print(f"{'arm':<9}{'d1':>6}{'a2':>6}{'a3':>6}{'d4':>6}{'d5':>6}{'d6':>6}"
          f"{'reach':>8}{'payload':>9}  trust")
    for row in ref.summary():
        spec = arms.SPECS.get(row["arm"])
        reach = f"{spec.reach_mm:g}" if spec else "-"
        payload = f"{spec.rated_payload_kg:g}kg" if spec else "-"
        lengths = "".join(f"{v:>6g}" for v in row["lengths_mm"].values())
        print(f"{row['arm']:<9}{lengths}{reach:>8}{payload:>9}  "
              f"{row['trust']}")
    print()
    print("Lengths in mm, from FAIRINO's manual and URDF files; reach and "
          "payload from the catalogue.")
    for level, meaning in ref.TRUST_LEVELS.items():
        print(f"  {level:<14}{meaning}")
    print()
    print("fws --urdf <arm> prints a URDF. GET /api/v1/arms/<arm> on a "
          "running gateway gives the source of every number.")
    return 0


def _print_urdf(arm: str, visuals: str, dynamics: str) -> int:
    from . import arm_reference as ref
    try:
        body = ref.urdf(arm.lower(), visuals=visuals, dynamics=dynamics)
    except KeyError:
        print(f"fws: no FR arm called {arm!r}. Known: "
              + ", ".join(sorted(ref.REFERENCE)), file=sys.stderr)
        return 2
    except ValueError as e:
        print(f"fws: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(body)
    return 0


def _check_urdf(path: str, arm: str | None) -> int:
    """0: the file agrees with the reference. 1: it does not. 2: not run."""
    from . import arm_reference as ref
    from . import urdf_check
    if not arm:
        print("fws: --check-urdf needs --arm, the FR arm the file "
              "describes. Known: " + ", ".join(sorted(ref.REFERENCE)),
              file=sys.stderr)
        return 2
    if arm.lower() not in ref.REFERENCE:
        print(f"fws: no FR arm called {arm!r}. Known: "
              + ", ".join(sorted(ref.REFERENCE)), file=sys.stderr)
        return 2
    try:
        report = urdf_check.check(path, arm.lower())
    except OSError as e:
        print(f"fws: cannot read {path}: {e.strerror or e}", file=sys.stderr)
        return 2
    except ValueError as e:
        print(f"fws: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(report.text())
    return 1 if report.problems() else 0


def _discard_stdout() -> None:
    """After a broken pipe: stop the interpreter's own flush at exit from
    raising a second time."""
    with contextlib.suppress(OSError, ValueError, AttributeError):
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


FULL_ACCESS_BANNER = """
  ┌────────────────────────────────────────────────────────────┐
  │  FULL ACCESS.  Every software guard is OFF.                │
  │                                                            │
  │  No control lease is required. No confirmation is asked.   │
  │  Jog bounds and the soft-limit pre-flight are lifted. All  │
  │  594 commands are callable raw, including the ones that    │
  │  write firmware, wedge the RPC channel, or power the       │
  │  controller off one-way with no remote way back.           │
  │                                                            │
  │  A wrong argument can now brick this controller, and a     │
  │  runaway move is stopped only by the physical E-stop.      │
  │  Stand where you can reach it.                             │
  └────────────────────────────────────────────────────────────┘
"""

SIM_BANNER = """
  ┌────────────────────────────────────────────────────────────┐
  │  SIMULATOR.  No robot is connected and nothing will move.   │
  │                                                            │
  │  This is fws.testing.fake_controller: the same double the   │
  │  test suite runs against. It reproduces the quirks that     │
  │  actually bite -- StartJOG's wire argument order, the       │
  │  >270 ms jog start latency, error 14 while faulted, the     │
  │  433-byte telemetry frame, and a Lua compiler that rejects  │
  │  what this firmware really rejects.                         │
  │                                                            │
  │  It is deliberately STRICTER than the robot in one place:   │
  │  it checks argument counts, so a client that gets MoveL     │
  │  wrong fails here instead of moving a real arm 300 mm.      │
  │                                                            │
  │  The arm moves on the gateway's own model of a real FR arm, │
  │  so anything checked here agrees with that model by         │
  │  construction. That proves nothing about a real robot.      │
  └────────────────────────────────────────────────────────────┘
"""


def main(
    argv: list[str] | None = None,
    *,
    configure_app: Callable[[FastAPI, Settings], None] | None = None,
    prog: str = "fws",
    description: str | None = None,
) -> int:
    """Run the gateway.

    `configure_app` is called with the built application and the resolved
    settings, after every safety check has passed and immediately before the
    server starts. It exists so another module can add routes -- the console
    (`fws_console`, the `fws-console` command) mounts an operator UI this way
    -- without having to reimplement argument parsing, simulator wiring and the
    startup checks.
    Its correctness is the caller's business; the gateway does not inspect
    what gets mounted.
    """
    args = (build_parser(prog, description) if description
            else build_parser(prog)).parse_args(argv)
    # Reference data: printed and done, before any config is read or any
    # simulator started. A broken config must not stand in the way.
    if args.check_urdf or args.urdf or args.arms:
        try:
            if args.check_urdf:
                return _check_urdf(args.check_urdf, args.arm)
            return (_print_urdf(args.urdf, args.visuals, args.dynamics)
                    if args.urdf else _print_arms())
        except BrokenPipeError:
            # `fws --arms | head`: the reader left early. Not an error.
            _discard_stdout()
            return 0
    overrides = {k: v for k, v in vars(args).items() if "." in k}
    # Whatever --simulator starts is stopped when this call ends, however it
    # ends. The returns that serve nothing (--check, --print-config, settings
    # that do not load, a refused start) left it running.
    started: list = []
    try:
        return _serve(args, overrides, configure_app, started)
    finally:
        for thing in started:
            thing.stop()


def _serve(args, overrides: dict, configure_app, started: list) -> int:
    """The rest of main(). A simulator or Modbus device started here is
    added to `started`, and main() stops it."""
    simulator = None
    sim_device = None
    if args.simulator:
        # Started BEFORE the settings load, because it binds ephemeral ports
        # and the gateway has to be pointed at them.
        from .testing import kinematics
        from .testing.fake_controller import FakeController
        try:
            sim_arm = kinematics.arm(args.arm or "fr5")
        except ValueError as e:
            print(f"fws: --arm: {e}", file=sys.stderr)
            return 2
        simulator = FakeController(arm=sim_arm.aid)
        simulator.start()
        started.append(simulator)
        overrides.update({
            "robot.ip": simulator.host,
            "robot.rpc_port": simulator.rpc_port,
            "robot.telemetry_port": simulator.stream_port,
            "robot.cnde_port": simulator.cnde_port,
            "robot.upload_port": simulator.upload_port,
            "robot.download_port": simulator.download_port,
        })
        if not args.config:
            # A machine to shake hands with, so signals and a signals
            # gripper can be tried with nothing connected. Only without a
            # config file: a file's own device list is never replaced.
            from .testing.fake_modbus import FakeModbusDevice
            sim_device = FakeModbusDevice().start()
            started.append(sim_device)
            overrides["modbus.devices"] = [{
                "name": "sim_machine", "host": sim_device.host,
                "port": sim_device.port, "read_only": False}]
        print(SIM_BANNER)
        # Named from the started simulator, not from --arm, so the line
        # cannot name an arm other than the one moving.
        moving = simulator.arm
        chain = ("measured chain" if moving.measured
                 else "published lengths, not measured")
        print(f"  simulator        {moving.label} ({chain}); --arm picks "
              f"another")

    try:
        settings = config_mod.load(
            pathlib.Path(args.config) if args.config else None, **overrides
        )
    except Exception as e:  # config errors must be legible, not tracebacks
        print(f"fws: configuration error: {e}", file=sys.stderr)
        return 2

    if args.print_config:
        # Redact the controller-service passwords: --print-config output is
        # exactly what gets pasted into a bug report, and these are
        # root-shell / FTP credentials. summary() already omits secrets; this
        # is the other dump path.
        import json

        data = settings.model_dump(mode="json")
        svc = data.get("services", {})
        for field in ("ftp_password", "shell_password"):
            if svc.get(field):
                svc[field] = "***redacted***"
        print(json.dumps(data, indent=2))
        return 0

    problems = settings.check_safe_to_start()
    if problems:
        print("fws: refusing to start:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 3

    if settings.features.full_access:
        print(FULL_ACCESS_BANNER, file=sys.stderr)
        for w in settings.startup_warnings():
            print(f"  would normally refuse: {w}", file=sys.stderr)

    if args.check:
        print("configuration OK")
        for k, v in settings.summary_lines():
            print(f"  {k:16s} {v}")
        return 0

    for k, v in settings.summary_lines():
        print(f"  {k:16s} {v}")
    if not settings.auth.enabled:
        print("  note             loopback only; tunnel with "
              "'ssh -L 8000:localhost:8000 <host>'")

    if simulator is not None:
        print(f"  simulator        rpc {simulator.rpc_port}, "
              f"telemetry {simulator.stream_port}")
        if sim_device is not None:
            print(f"  simulator        Modbus device 'sim_machine' on port "
                  f"{sim_device.port}")
        print(f"  try              curl localhost:{settings.server.port}"
              f"/api/v1/state")
        print(f"  docs             http://localhost:{settings.server.port}/docs")

    import uvicorn

    from .app import create_app

    application = create_app(settings)
    if configure_app is not None:
        configure_app(application, settings)

    # The lines above stand in a buffer when the output is a pipe, as it is
    # under systemd. The server's first request line used to flush it a
    # moment later; with no line for a read that went well (server.access_log)
    # nothing does until something changes. So they go out here.
    sys.stdout.flush()
    uvicorn.run(application,
                host=settings.server.bind_host,
                port=settings.server.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
