"""Installing a robot software package: the guarded half of the update center.

Off by default (`features.enable_controller_updates`). Modelled on
POST /system/shutdown: one opt-in endpoint behind the config lease and a
typed confirmation, which checks the controller is idle and takes a backup
first. Each install needs its own confirmation; nothing is retried.

The wire path is the vendor SDK's SoftwareUpgrade: upload the package as
fileType 1 on the transfer port (the same 46-byte framing as a Lua file),
then call SoftwareUpgrade, then watch the controller's own progress
(software_upgrade_state: 1-100 percent, negative a failure). Robot software
packages carry the QNX parts on QNX control boxes.

Joint drive firmware is not installed here: boot mode (SetSysServoBootMode)
and SlaveFileWrite stay refused in fws/driver.py.
"""
from __future__ import annotations

import hashlib
import pathlib
import re
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

from .files import HEAD, TAIL, TransferError, _connect, transfer_slot

UPGRADE_FILE_TYPE = 1
MAX_PACKAGE_BYTES = 500 * 1024 * 1024 - 50     # the SDK's 500 MB cap
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}\Z")
CHUNK = 2 * 1024 * 1024

# GetSoftwareUpgradeState meanings (Python SDK 2.3.2).
UPGRADE_STATES = {
    0: "idle, or receiving the package",
    -1: "the upgrade failed",
    -2: "the package failed its checksum",
    -3: "the package's version check failed",
    -4: "the package did not unpack",
    -5: "user configuration upgrade failed",
    -6: "peripheral configuration upgrade failed",
    -7: "external axis configuration upgrade failed",
    -8: "robot configuration upgrade failed",
    -9: "DH parameter configuration upgrade failed",
}


class InstallError(RuntimeError):
    pass


def describe_state(state: int | None) -> str:
    if state is None:
        return "not reported (the status channel has no upgrade field)"
    if 1 <= state < 100:
        return f"installing, {state}%"
    if state == 100:
        return "installed; the controller needs a restart"
    return UPGRADE_STATES.get(state, f"unknown state {state}")


class Staging:
    """Packages kept on the gateway, by name, with their checksums."""

    def __init__(self, root: pathlib.Path) -> None:
        self.dir = pathlib.Path(root) / "updates" / "packages"

    def _path(self, name: str) -> pathlib.Path:
        if not NAME.match(name):
            raise InstallError(
                "a package name is letters, digits, dot, dash and "
                "underscore, up to 120 characters")
        return self.dir / name

    def save(self, name: str, chunks: Iterator[bytes]) -> dict[str, Any]:
        path = self._path(name)
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        sha, md5, size = hashlib.sha256(), hashlib.md5(), 0
        try:
            with tmp.open("wb") as f:
                for chunk in chunks:
                    size += len(chunk)
                    if size > MAX_PACKAGE_BYTES:
                        raise InstallError("packages over 500 MB are refused "
                                           "(the controller's limit)")
                    sha.update(chunk)
                    md5.update(chunk)
                    f.write(chunk)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
        return {"name": name, "bytes": size, "sha256": sha.hexdigest(),
                "md5": md5.hexdigest()}

    def info(self, name: str) -> dict[str, Any] | None:
        path = self._path(name)
        if not path.is_file():
            return None
        sha, md5 = hashlib.sha256(), hashlib.md5()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                sha.update(chunk)
                md5.update(chunk)
        return {"name": name, "bytes": path.stat().st_size,
                "sha256": sha.hexdigest(), "md5": md5.hexdigest()}

    def list(self) -> list[dict[str, Any]]:
        if not self.dir.is_dir():
            return []
        return [{"name": p.name, "bytes": p.stat().st_size}
                for p in sorted(self.dir.iterdir())
                if p.is_file() and not p.name.endswith(".part")]

    def delete(self, name: str) -> bool:
        path = self._path(name)
        if path.is_file():
            path.unlink()
            return True
        return False

    def path(self, name: str) -> pathlib.Path:
        return self._path(name)


def upload_package(driver: Any, path: pathlib.Path, md5: str,
                   timeout: float = 60.0) -> None:
    """Stage `path` on the controller as fileType 1, as the SDK's
    SoftwareUpgrade does before it calls the controller."""
    size = path.stat().st_size
    total = size + 46 + 4
    with transfer_slot(f"upgrade package {path.name}"):
        rtn = driver._call("FileUpload", UPGRADE_FILE_TYPE, path.name)
        if rtn != 0:
            raise TransferError(f"FileUpload(1, {path.name}) returned {rtn}")
        s = _connect(driver.ip, getattr(driver, "upload_port", 20010), timeout)
        try:
            header = HEAD + f"{total:10d}".encode() + md5.encode()
            if len(header) != 46:
                raise TransferError(f"header is {len(header)} bytes")
            s.sendall(header)
            with path.open("rb") as f:
                for chunk in iter(lambda: f.read(CHUNK), b""):
                    s.sendall(chunk)
            s.sendall(TAIL)
            reply = s.recv(1024)
        finally:
            s.close()
    if not reply.startswith(b"SUCCESS"):
        raise TransferError(f"the controller rejected the package: "
                            f"{reply[:64]!r}")


class InstallJob:
    """One install, run on its own thread, reported step by step."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.started = time.time()
        self.steps: list[dict[str, Any]] = []
        self.state: int | None = None
        self.done = False
        self.ok: bool | None = None
        self._lock = threading.Lock()

    def step(self, what: str, **detail: Any) -> None:
        with self._lock:
            self.steps.append({"at": time.time(), "step": what, **detail})

    def finish(self, ok: bool, why: str) -> None:
        self.step("finished" if ok else "failed", why=why)
        with self._lock:
            self.done, self.ok = True, ok

    def as_dict(self) -> dict[str, Any]:
        with self._lock:
            return {"package": self.name, "started": self.started,
                    "done": self.done, "ok": self.ok,
                    "upgrade_state": self.state,
                    "upgrade_state_means": describe_state(self.state),
                    "steps": list(self.steps)}


def run_install(job: InstallJob, *, backup: Callable[[], dict[str, Any]],
                upload: Callable[[], None], start: Callable[[], Any],
                progress: Callable[[], int | None],
                timeout_s: float = 1800.0, poll_s: float = 1.0) -> None:
    """The install, in order. Each step must succeed for the next to run;
    nothing is retried. Never raises: the outcome is in `job`."""
    try:
        job.step("backup", **backup())
        job.step("uploading the package to the controller")
        upload()
        job.step("package on the controller")
        rtn = start()
        code = rtn[0] if isinstance(rtn, list) else rtn
        if code != 0:
            job.finish(False, f"SoftwareUpgrade returned {code}")
            return
        job.step("the controller is installing")
        deadline = time.monotonic() + timeout_s
        last = None
        while time.monotonic() < deadline:
            state = progress()
            job.state = state
            if state is not None and state != last:
                last = state
                if state < 0:
                    job.finish(False, describe_state(state))
                    return
                if state >= 100:
                    job.finish(True, "installed. Restart the controller "
                                     "(power cycle), then run the after-"
                                     "upgrade checks in GET /system/updates")
                    return
            time.sleep(poll_s)
        job.finish(False, (
            "no end state within the time limit. Look at the pendant or the "
            "web app before doing anything else"))
    except Exception as e:  # report, never retry
        job.finish(False, str(e))
