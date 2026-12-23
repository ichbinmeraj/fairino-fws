"""Operator console for FWS.

Ships with `fairino-fws`. `fws` runs the gateway and serves no page;
`fws-console` runs the same gateway with this console mounted at /console/.
The gateway imports nothing from here.
"""
from __future__ import annotations

__all__ = ["MOUNT", "WEB", "configure_app"]

from .cli import MOUNT, WEB, configure_app
