"""One download that holds what a bug report needs.

When something goes wrong at a cell, the person who can fix it is rarely
standing next to the robot. This collects the gateway's own read-only
answers (health, firmware, profile, status, faults, the controller's kept
logs), the configuration with its secrets struck out, and the tail of the
audit log, into a single zip. Nothing here writes to the controller: every
entry is a GET this gateway already serves, asked of itself.
"""
from __future__ import annotations

import asyncio
import io
import json
import pathlib
import time
import zipfile
from collections.abc import Callable, Iterable
from typing import Any

from .logsafe import REDACTED
from .logsafe import redact as scrub_text

# What the bundle asks this gateway for. Each answer is saved as JSON under
# its file name; a route this build or firmware lacks is noted, not fatal.
ROUTES: tuple[tuple[str, str], ...] = (
    ("health.json", "/api/v1/system/health"),
    ("version.json", "/api/v1/system/version"),
    ("firmware.json", "/api/v1/system/firmware"),
    ("support.json", "/api/v1/system/support"),
    ("profile.json", "/api/v1/system/profile"),
    ("status.json", "/api/v1/robot/status"),
    ("telemetry-layout.json", "/api/v1/telemetry/layout"),
    ("errors.json", "/api/v1/errors"),
    ("faults.json", "/api/v1/errors/faults"),
    ("fault-logs.json", "/api/v1/errors/logs"),
)

# Configuration keys whose value is a credential, matched anywhere in a key.
SECRET_WORDS = ("password", "secret", "token", "api_key", "apikey")

AUDIT_TAIL_LINES = 500
ROUTE_TIMEOUT_S = 8.0


def redact(data: Any) -> Any:
    """A copy of `data` with every credential-looking value struck out."""
    if isinstance(data, dict):
        out: dict[str, Any] = {}
        for k, v in data.items():
            if (isinstance(k, str) and any(w in k.lower() for w in SECRET_WORDS)
                    and v not in (None, "", [], {})
                    and not k.lower().endswith(("_file", "_path"))):
                out[k] = REDACTED
            else:
                out[k] = redact(v)
        return out
    if isinstance(data, list):
        return [redact(v) for v in data]
    return data


def audit_tail(path: pathlib.Path | None,
               lines: int = AUDIT_TAIL_LINES) -> str | None:
    """The last `lines` lines of the audit log, credentials struck out."""
    if path is None or not path.is_file():
        return None
    with path.open("rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 512 * 1024))
        text = f.read().decode("utf-8", "replace")
    kept = text.splitlines()[-lines:]
    if size > 512 * 1024 and kept:
        kept = kept[1:]  # the first line was cut part-way through
    return "".join(_scrub_line(line) + "\n" for line in kept)


def _scrub_line(line: str) -> str:
    try:
        data = json.loads(line)
    except ValueError:
        return scrub_text(line)
    return scrub_text(json.dumps(redact(data), separators=(",", ":")))


async def ask(app: Callable, path: str, headers: Iterable[tuple[str, str]],
              timeout_s: float = ROUTE_TIMEOUT_S) -> tuple[int, bytes]:
    """GET `path` from this same app, in process, with the caller's
    headers (so the caller's key and access apply). Returns the status and
    body; a timeout is status 0."""
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "GET", "scheme": "http", "path": path, "raw_path":
        path.encode(), "query_string": b"", "root_path": "",
        "headers": [(k.lower().encode("latin-1"), v.encode("latin-1"))
                    for k, v in headers],
        "client": ("127.0.0.1", 0), "server": ("127.0.0.1", 80),
    }
    sent = False
    status = 0
    body = bytearray()

    async def receive() -> dict[str, Any]:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = int(message["status"])
        elif message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

    try:
        await asyncio.wait_for(app(scope, receive, send), timeout_s)
    except TimeoutError:
        return 0, b""
    return status, bytes(body)


# Headers worth passing on: who is asking, nothing else.
PASS_HEADERS = ("x-api-key", "x-fws-control-token")


async def build(app: Callable, request_headers: Iterable[tuple[str, str]],
                settings_dump: dict[str, Any],
                audit_path: pathlib.Path | None,
                version: str) -> bytes:
    """The zip, as bytes."""
    headers = [(k, v) for k, v in request_headers
               if k.lower() in PASS_HEADERS]
    manifest: dict[str, Any] = {
        "made_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "fws_version": version,
        "note": ("Read-only answers from this gateway. Credentials in the "
                 "configuration and audit log are struck out; serial numbers "
                 "and IP addresses are kept, as they help find the fault."),
        "files": {},
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, path in ROUTES:
            status, body = await ask(app, path, headers)
            entry: dict[str, Any] = {"route": path, "status": status}
            if status == 0:
                entry["problem"] = f"no answer in {ROUTE_TIMEOUT_S:.0f} s"
            elif status >= 400:
                entry["problem"] = body.decode("utf-8", "replace")[:300]
            if status == 200:
                z.writestr(name, body)
            manifest["files"][name] = entry
        z.writestr("config.json",
                   json.dumps(redact(settings_dump), indent=2))
        manifest["files"]["config.json"] = {"status": 200,
                                            "note": "secrets struck out"}
        tail = audit_tail(audit_path)
        if tail is not None:
            z.writestr("audit-tail.jsonl", tail)
        manifest["files"]["audit-tail.jsonl"] = (
            {"status": 200, "lines": tail.count("\n")} if tail is not None
            else {"status": 0, "problem": "no audit log on this gateway"})
        z.writestr("MANIFEST.json", json.dumps(manifest, indent=2))
    return buf.getvalue()
