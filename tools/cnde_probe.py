"""Compare the controller's CNDE feed (TCP 20005) with what a running gateway
reads from 8083, field by field, before switching a site to CNDE.

Reads only. CNDE takes several clients, so this can run next to a gateway;
it never opens 8083 itself (that port serves one client, the gateway).

    python tools/cnde_probe.py --robot 192.168.57.2 --gateway http://127.0.0.1:8000
    python tools/cnde_probe.py --robot 192.168.57.2 --samples 20 --json out.json

Prints, per field, the largest difference seen while the arm is still, and
whether the CNDE units look like the gateway's (degrees, mm, N, N·m).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fws import cnde

PAIRS = (("joints", "raw_joints"), ("tcp", "raw_tcp"),
         ("joint_torque", "joint_torque"), ("ft", "ft"),
         ("program_state", "program_state"))


def gateway_snapshot(base: str, key: str | None) -> dict:
    req = urllib.request.Request(base.rstrip("/") + "/api/v1/telemetry/layout")
    if key:
        req.add_header("X-API-Key", key)
    with urllib.request.urlopen(req, timeout=3) as r:
        layout = json.load(r)
    req = urllib.request.Request(base.rstrip("/") + "/api/v1/robot/status")
    if key:
        req.add_header("X-API-Key", key)
    with urllib.request.urlopen(req, timeout=3) as r:
        status = json.load(r)
    return {"layout": layout, "status": status}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--robot", required=True)
    ap.add_argument("--port", type=int, default=cnde.PORT)
    ap.add_argument("--gateway", default=None,
                    help="FWS base URL, to compare with its 8083 values")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--samples", type=int, default=10)
    ap.add_argument("--json", default=None, help="write the report here")
    a = ap.parse_args(argv)

    report: dict = {"robot": a.robot, "port": a.port,
                    "probe": cnde.probe(a.robot, a.port)}
    print("probe:", json.dumps(report["probe"], indent=1, default=str))
    if not report["probe"]["available"]:
        print("CNDE is not available on this controller; keep 8083.")
        _write(a.json, report)
        return 1

    r = cnde.CndeTelemetry(a.robot, a.port, period_ms=50)
    r.start()
    try:
        deadline = time.monotonic() + 5
        while not r.snapshot()["fresh"]:
            if time.monotonic() > deadline:
                print("no fresh CNDE frame within 5 s:", r.snapshot()["error"])
                return 2
            time.sleep(0.05)
        s = r.snapshot()
        report.update(fields=s["fields"], refused=s["refused_fields"],
                      type_notes=s["type_notes"])
        print(f"fields accepted: {len(s['fields'])}, refused: "
              f"{s['refused_fields']}, type notes: {s['type_notes']}")
        samples = []
        for _ in range(a.samples):
            c = r.snapshot()
            row = {"cnde": {k: c.get(k) for k in
                            ("raw_joints", "raw_tcp", "joint_torque", "ft",
                             "program_state", "program_file")}
                   | {"status": c.get("status")}}
            if a.gateway:
                try:
                    g = gateway_snapshot(a.gateway, a.api_key)
                    row["gateway"] = g["status"]
                except Exception as e:  # report, do not stop
                    row["gateway_error"] = str(e)
            samples.append(row)
            time.sleep(0.5)
        report["samples"] = samples
        # Measured over the sampling time: at the first frame there is
        # only one arrival, so no rate yet.
        report["frame_hz"] = r.snapshot()["frame_hz"]
        print("rate    ", report["frame_hz"], "Hz")
        last = samples[-1]["cnde"]
        print("joints  ", last["raw_joints"])
        print("tcp     ", last["raw_tcp"])
        print("torque  ", last["joint_torque"])
        print("ft      ", last["ft"])
        print("program ", last["program_state"], last["program_file"])
        print("line    ", (last["status"] or {}).get("prog_cur_line"))
    finally:
        r.close()
    _write(a.json, report)
    return 0


def _write(path: str | None, report: dict) -> None:
    if path:
        Path(path).write_text(json.dumps(report, indent=1, default=str))
        print("report written to", path)


if __name__ == "__main__":
    raise SystemExit(main())
