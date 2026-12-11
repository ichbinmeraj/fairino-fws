"""Keep credentials out of the server's logs.

The access log prints the request line, query string included, and a journal
is kept for weeks and read by more people than hold a key. A credential in a
URL therefore ends up somewhere it does not belong. Clients no longer put
one there (see `ws_credentials`), but an older client or a hand-typed URL
still can, so the value is struck out before a line is written.
"""
from __future__ import annotations

import base64
import binascii
import logging
import re
from collections.abc import Iterable

# Query parameters whose value is a credential.
SECRET_PARAMS = ("key", "api_key", "apikey", "token", "access_token",
                 "control_token", "password", "secret")
REDACTED = "REDACTED"

_SECRET = re.compile(
    r"(?i)([?&](?:" + "|".join(SECRET_PARAMS) + r")=)[^&\s\"']*")

# Loggers that print a request path: HTTP requests, and WebSocket opens.
ACCESS_LOGGERS = ("uvicorn.access", "uvicorn.error")

# WebSocket subprotocols. A browser cannot set a header on a WebSocket, but
# it can offer subprotocols, and those travel in a header, not in the URL.
WS_PROTOCOL = "fws.v1"
WS_KEY_PREFIX = "fws.key."


def redact(text: str) -> str:
    """`text` with the value of every credential query parameter replaced."""
    return _SECRET.sub(r"\1" + REDACTED, text)


class RedactQuery(logging.Filter):
    """Strike credential values out of a log record's message and arguments."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(redact(a) if isinstance(a, str) else a
                                for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: redact(v) if isinstance(v, str) else v
                           for k, v in record.args.items()}
        return True


def install(names: Iterable[str] = ACCESS_LOGGERS) -> None:
    """Attach the filter to the access loggers and their handlers, once.

    Called at import and again at startup: the server configures its logging
    after the app is imported and replaces the handlers when it does.
    """
    for name in names:
        logger = logging.getLogger(name)
        for target in (logger, *logger.handlers):
            if not any(isinstance(f, RedactQuery) for f in target.filters):
                target.addFilter(RedactQuery())


def encode_ws_key(key: str) -> str:
    """The subprotocol a client offers to present `key`."""
    raw = base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")
    return WS_KEY_PREFIX + raw


def ws_credentials(offered: Iterable[str]) -> tuple[str | None, str | None]:
    """(key, subprotocol to select) from the subprotocols a client offered.

    The key is None when none was offered or it does not decode. The
    subprotocol is `fws.v1` when the client offered it: a browser drops the
    connection if it offered subprotocols and the server selects none.
    """
    key = None
    selected = None
    for proto in offered:
        if proto == WS_PROTOCOL:
            selected = WS_PROTOCOL
        elif proto.startswith(WS_KEY_PREFIX) and key is None:
            raw = proto[len(WS_KEY_PREFIX):]
            try:
                key = base64.urlsafe_b64decode(
                    raw + "=" * (-len(raw) % 4)).decode()
            except (binascii.Error, UnicodeDecodeError, ValueError):
                key = None
    return key, selected
