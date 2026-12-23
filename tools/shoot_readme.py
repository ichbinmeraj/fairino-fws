"""Take the picture at the top of the README: the console on the simulator.

    python tools/shoot_readme.py                 # docs/img/console-operate.png
    python tools/shoot_readme.py --arm fr20 --out /tmp/fr20.png

Starts `fws-console --simulator` on a free port in a scratch directory, opens
the Operate tab in Chromium, waits until the arm's body has been fetched and
the model badge has its verdict, and saves the page as it stands. Nothing is
staged or retouched: the picture is what the command in the README opens with.

Run it again when the Operate tab changes. It needs Playwright with Chromium
(as tests/console/browser does; FWS_CHROMIUM names a Chromium to use in place of the
one Playwright installs) and fairino-fws 0.1.0a17 or newer, whose simulator
moves a real FR arm. With an older gateway the simulator's arm is a stick
arm, and the script stops there.

Not part of the wheel.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "img" / "console-operate.png"
#: CSS pixels. Saved at twice that, so the picture stays sharp where the
#: README is shown wider than it is on GitHub.
VIEWPORT = {"width": 1440, "height": 900}
SCALE = 2


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def shoot(out: pathlib.Path, arm: str | None) -> None:
    import playwright.sync_api as pw

    port = _free_port()
    args = ["--arm", arm] if arm else []
    with tempfile.TemporaryDirectory() as scratch:
        # In a scratch directory: the gateway writes its data files where it
        # runs.
        proc = subprocess.Popen(
            [sys.executable, "-m", "fws_console.cli", "--simulator", *args,
             "--port", str(port)],
            cwd=scratch, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        try:
            deadline = time.time() + 30
            while True:
                try:
                    with socket.create_connection(("127.0.0.1", port), 0.5):
                        break
                except OSError:
                    pass
                if time.time() > deadline:
                    raise SystemExit("the simulator gateway did not start")
                time.sleep(0.3)
            with pw.sync_playwright() as p:
                browser = p.chromium.launch(
                    executable_path=os.environ.get("FWS_CHROMIUM") or None)
                page = browser.new_page(viewport=VIEWPORT,
                                        device_scale_factor=SCALE)
                bodies: list[str] = []
                page.on("response", lambda r: bodies.append(r.url)
                        if "/console/models/" in r.url and r.ok else None)
                page.goto(f"http://127.0.0.1:{port}/console/")
                page.wait_for_function(
                    "document.getElementById('sc-stream-text').textContent"
                    " === 'live'", timeout=15000)
                page.wait_for_function(
                    "document.getElementById('model-badge').textContent"
                    ".startsWith('matches simulator')", timeout=15000)
                deadline = time.time() + 10
                while not bodies and time.time() < deadline:
                    page.wait_for_timeout(200)
                if not bodies:
                    raise SystemExit(
                        "the page asked for no arm body: this gateway's "
                        "simulator does not move a real FR arm "
                        "(fairino-fws 0.1.0a17 does)")
                page.wait_for_timeout(2500)     # the body drawn, the view fitted
                out.parent.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(out))
                browser.close()
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
    print(f"{out}: {out.stat().st_size} bytes, the body was {bodies[0]}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--arm", help="the FR arm the simulator moves "
                                 "(the gateway's default, the FR5, if left out)")
    p.add_argument("--out", type=pathlib.Path, default=OUT,
                   help=f"where to save the picture (default {OUT.relative_to(ROOT)})")
    a = p.parse_args(argv)
    shoot(a.out, a.arm)
    return 0


if __name__ == "__main__":
    sys.exit(main())
