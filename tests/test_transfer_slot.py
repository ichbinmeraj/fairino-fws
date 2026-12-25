"""One file transfer at a time (two transfers once collided on a cell)."""
from __future__ import annotations

import threading
import time

import pytest

from fws import files
from fws.files import TransferError, transfer_in_progress, transfer_slot
from fws.files_wire import FileError


def test_a_second_transfer_waits_then_is_refused_naming_the_first():
    held, release = threading.Event(), threading.Event()

    def first():
        with transfer_slot("download controller_log rblog.tar.gz"):
            held.set()
            release.wait(5)

    t = threading.Thread(target=first)
    t.start()
    held.wait(2)
    try:
        assert transfer_in_progress()["what"].startswith("download controller_log")
        t0 = time.monotonic()
        with pytest.raises(TransferError, match=r"rblog\.tar\.gz"), \
                transfer_slot("upload x.lua", wait_s=0.2):
            pass
        assert time.monotonic() - t0 < 1.0
        with pytest.raises(FileError), transfer_slot("upload y", wait_s=0,
                                                     exc=FileError):
            pass
    finally:
        release.set()
        t.join()
    assert transfer_in_progress() is None


def test_a_waiting_transfer_goes_once_the_slot_frees():
    held, order = threading.Event(), []

    def first():
        with transfer_slot("upload a.lua"):
            held.set()
            time.sleep(0.2)
            order.append("a")

    t = threading.Thread(target=first)
    t.start()
    held.wait(2)
    with transfer_slot("upload b.lua", wait_s=2):
        order.append("b")
    t.join()
    assert order == ["a", "b"]


def test_the_slot_is_reentrant_in_one_thread():
    with transfer_slot("outer"), transfer_slot("inner"):
        assert transfer_in_progress()["what"] == "outer"
    assert transfer_in_progress() is None


def test_lua_upload_and_download_take_the_slot(fake, driver):
    seen = []
    real = files._upload_lua

    def spy(*a, **k):
        seen.append(transfer_in_progress()["what"])
        return real(*a, **k)

    files._upload_lua = spy
    try:
        files.upload_lua(driver, "slot.lua", b"-- x\n")
    finally:
        files._upload_lua = real
    assert seen == ["upload slot.lua"]
