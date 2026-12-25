"""The bridge's state between messages, with no ROS and no network.

The node feeds it /ws/state messages and the clock; it answers what to
publish. Kept apart from the node so the whole decision path is tested
without ROS.
"""
from __future__ import annotations

import threading
from typing import Any

from . import convert
from .convert import BridgeConfig, DiagStatus, StateOutputs


class BridgeCore:
    def __init__(self, cfg: BridgeConfig,
                 joint_names: tuple[str, ...] = convert.DEFAULT_JOINT_NAMES
                 ) -> None:
        self.cfg = cfg
        self.joint_names = joint_names
        self._lock = threading.Lock()
        self._msg: dict[str, Any] | None = None
        self._received_s: float | None = None
        self._last_key: tuple[Any, Any] | None = None
        self._errors_doc: dict[str, Any] | None = None
        self._socket_error = ""
        self._urdf: str | None = None
        self._last_stamp_s: float | None = None
        self.received = 0
        self.repeats = 0
        self.published = 0
        self.stamps_moved = 0

    # -- from the stream thread -------------------------------------------
    def on_message(self, msg: dict[str, Any], now_s: float
                   ) -> StateOutputs | None:
        """Returns what to publish for this message, or None when it is a
        repeat of the frame before or nothing in it may be published."""
        with self._lock:
            self._msg = msg
            self._received_s = now_s
            self._socket_error = ""
            self.received += 1
            key = convert.frame_key(msg)
            if key == self._last_key:
                self.repeats += 1
                return None
            self._last_key = key
            names = self.joint_names
            last = self._last_stamp_s
        out = convert.convert_state(msg, self.cfg, now_s, names, last)
        if not out.fresh:
            return None
        with self._lock:
            self._last_stamp_s = out.stamp_s
            self.published += 1
            self.stamps_moved += out.stamp_moved
        return out

    def on_socket_status(self, text: str) -> None:
        with self._lock:
            self._socket_error = text

    # -- the model ---------------------------------------------------------
    def set_urdf(self, urdf: str) -> str:
        """Takes the URDF FWS serves now. Returns "first" for the first
        one, "changed" when it differs from the one before (the gateway
        asks the controller after its own start and can correct the model),
        and "same" otherwise. Joint names follow it."""
        with self._lock:
            before = self._urdf
            if urdf == before:
                return "same"
            self._urdf = urdf
            self.joint_names = convert.joint_names_from_urdf(urdf)
        return "first" if before is None else "changed"

    # -- fault text --------------------------------------------------------
    def fault_code(self) -> tuple[int, int] | None:
        """The fault pair in the last message, or None when there is none
        or it is unknown."""
        with self._lock:
            m = self._msg or {}
        main, sub = m.get("error_main"), m.get("error_sub")
        if main is None or sub is None or (main == 0 and sub == 0):
            return None
        return int(main), int(sub)

    def errors_wanted(self) -> bool:
        """True when a fault is latched and the description held is not
        for it. The node then reads GET /api/v1/errors, off its executor."""
        code = self.fault_code()
        if code is None:
            return False
        with self._lock:
            f = (self._errors_doc or {}).get("fault") or {}
        return (f.get("main"), f.get("sub")) != code

    def set_errors(self, doc: dict[str, Any] | None) -> None:
        with self._lock:
            self._errors_doc = doc

    # -- diagnostics -------------------------------------------------------
    def diagnostics(self, now_s: float) -> list[DiagStatus]:
        with self._lock:
            msg, rx = self._msg, self._received_s
            doc, err = self._errors_doc, self._socket_error
            counts = (("messages", str(self.received)),
                      ("repeats_dropped", str(self.repeats)),
                      ("frames_published", str(self.published)),
                      ("stamps_put_in_order", str(self.stamps_moved)))
        out = convert.build_diagnostics(msg, rx, doc, self.cfg, now_s, err)
        first = out[0]
        out[0] = DiagStatus(first.level, first.name, first.message,
                            first.hardware_id, first.values + counts)
        return out
