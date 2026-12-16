"""Lua file transfer to and from the controller.

XML-RPC FileUpload/FileDownload makes the controller open the transfer port
(20010 upload, 20011 download), then a raw TCP frame follows:
"/f/b" + %10d total_size + 32-char md5 + bytes + "/b/f". total_size includes
the 46-byte header and 4-byte trailer. fileType 0 = Lua. Upload replies
"SUCCESS" and is finalised with LuaUpLoadUpdate(name).
"""
from __future__ import annotations

import contextlib
import hashlib
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

LUA = 0
HEAD = b"/f/b"
TAIL = b"/b/f"


class TransferError(RuntimeError):
    pass


# The controller has one file-transfer service. Two transfers at once collided
# on site (KB 14 sec. 1), and an upload into a busy service once wedged the
# controller until a reboot. Every transfer in the gateway -- Lua programs,
# point tables, the controller log -- takes this one slot. Re-entrant, so a
# transfer that calls another in the same thread does not deadlock.
_SLOT = threading.RLock()
_HOLDER: dict[str, Any] = {"what": None, "since": None}

#: How long a transfer waits for the slot before it is refused.
TRANSFER_WAIT_S = 15.0


@contextlib.contextmanager
def transfer_slot(what: str, wait_s: float | None = None,
                  exc: type[Exception] | None = None) -> Iterator[None]:
    """Hold the gateway's one file-transfer slot for `what`.

    Waits up to `wait_s` (default TRANSFER_WAIT_S; 0 = do not wait), then
    raises `exc` (TransferError by default) naming what holds it."""
    wait = TRANSFER_WAIT_S if wait_s is None else wait_s
    got = (_SLOT.acquire(blocking=False) if wait <= 0
           else _SLOT.acquire(timeout=wait))
    if not got:
        held, since = _HOLDER["what"], _HOLDER["since"]
        age = f" for {time.monotonic() - since:.0f} s" if since else ""
        raise (exc or TransferError)(
            f"another file transfer is in progress ({held}{age}); the "
            f"controller has one transfer service and two transfers at once "
            f"collide. Try again when it ends")
    outer = _HOLDER["what"] is None
    if outer:
        _HOLDER.update(what=what, since=time.monotonic())
    try:
        yield
    finally:
        if outer:
            _HOLDER.update(what=None, since=None)
        _SLOT.release()


def transfer_in_progress() -> dict[str, Any] | None:
    """What holds the transfer slot now, for health pages."""
    what, since = _HOLDER["what"], _HOLDER["since"]
    if what is None:
        return None
    return {"what": what, "for_s": round(time.monotonic() - (since or 0), 1)}


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def _connect(ip: str, port: int, timeout: float,
             tries: int = 16) -> socket.socket:
    """Connect with retry: FileUpload/FileDownload make the controller
    open the transfer port, which does not appear instantly."""
    import time
    last = None
    for _ in range(tries):
        s = socket.socket()
        s.settimeout(timeout)
        try:
            s.connect((ip, port))
            return s
        except OSError as e:
            last = e
            s.close()
            time.sleep(0.25)
    raise TransferError(f"port {port} never opened: {last}")


def upload_lua(driver: Any, name: str, content: bytes,
               timeout: float = 20.0) -> dict[str, Any]:
    """Upload `content` as `name` (e.g. 'fws_program.lua')."""
    with transfer_slot(f"upload {name}"):
        return _upload_lua(driver, name, content, timeout)


def _upload_lua(driver: Any, name: str, content: bytes,
                timeout: float) -> dict[str, Any]:
    if not name.endswith(".lua"):
        raise TransferError("name must end in .lua")
    total = len(content) + 46 + 4

    rtn = driver._call("FileUpload", LUA, name)
    if rtn != 0:
        raise TransferError(f"FileUpload({name}) returned {rtn}")

    s = _connect(driver.ip, getattr(driver, 'upload_port', 20010), timeout)
    try:
        header = HEAD + f"{total:10d}".encode() + _md5(content).encode()
        if len(header) != 46:
            raise TransferError(f"header is {len(header)} bytes, expected 46")
        s.sendall(header)
        s.sendall(content)
        s.sendall(TAIL)
        reply = s.recv(1024)
    finally:
        s.close()

    if not reply.startswith(b"SUCCESS"):
        raise TransferError(f"controller rejected upload: {reply[:64]!r}")

    rtn = driver._call("LuaUpLoadUpdate", name)
    if isinstance(rtn, list):
        rtn = rtn[0]
    if rtn != 0:
        raise TransferError(f"LuaUpLoadUpdate({name}) returned {rtn}")
    return {"name": name, "bytes": len(content), "md5": _md5(content)}


def delete_lua(driver: Any, name: str) -> None:
    """Delete a Lua file. Wire call is FileDelete(fileType, name);
    LuaDelete is a local SDK wrapper with no wire call."""
    rtn = driver._call("FileDelete", LUA, name)
    if isinstance(rtn, list):
        rtn = rtn[0]
    if rtn != 0:
        raise TransferError(f"FileDelete({name}) returned {rtn}")


def download_lua(driver: Any, name: str, timeout: float = 20.0) -> bytes:
    """Fetch a Lua file from the controller."""
    with transfer_slot(f"download {name}"):
        return _download_lua(driver, name, timeout)


def _download_lua(driver: Any, name: str, timeout: float) -> bytes:
    rtn = driver._call("FileDownload", LUA, name)
    if rtn != 0:
        raise TransferError(f"FileDownload({name}) returned {rtn}")

    s = _connect(driver.ip, getattr(driver, 'download_port', 20011), timeout)
    buf = bytearray()
    try:
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
            if len(buf) > 46 and buf.endswith(TAIL):
                break
    finally:
        s.close()

    if not buf.startswith(HEAD):
        raise TransferError(f"bad header: {bytes(buf[:16])!r}")
    size = int(buf[4:14].decode())
    md5 = buf[14:46].decode()
    body = bytes(buf[46:size - 4]) if size <= len(buf) else bytes(buf[46:-4])
    got = _md5(body)
    if got != md5:
        raise TransferError(f"md5 mismatch: declared {md5}, computed {got}")
    return body
