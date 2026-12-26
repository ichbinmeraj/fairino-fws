"""A notice on the start of a program.

A client that has plans for a program leaves a short text on it: its own
checks are not on yet, or a person is to start the run from another
page. While the notice stands, a start of that program through the
gateway is refused with the text, and is carried out when it is sent
again and names the notice that was seen. `GET /api/v1/execution` shows
the notice of the loaded program, so that a page can show it before
anyone presses Run.

Why it exists: a client loads a program and gives control back, so that
a person can jog or hand-guide the arm before the run. From then on
nothing says that the client still has something to do before the start,
and whoever takes control next can start the program in good faith.

It is a notice and no lock:

- whoever has read it can start all the same, by naming it;
- a start from the pendant or from the controller's own web interface
  does not pass through the gateway and never meets it;
- it is kept in memory, so a restart of the gateway forgets it;
- it lapses by itself, so that a client that went away does not leave
  a program marked for good.

What keeps a start from happening is control (the lease) and the release
record. Neither fits the time in between: the client cannot keep control
while a person is to jog or hand-guide the arm, and the release record
says whether a version of a program is released, not whether this is the
moment to start it.
"""
from __future__ import annotations

import secrets
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

#: The longest text. A notice is read at the moment of a start: it is a
#: sentence or two, not a document.
MAX_TEXT = 300
#: How long a notice stands unless its client says otherwise.
DEFAULT_TTL_S = 900.0
#: The longest a notice can stand: a day. What should hold longer than a
#: shift belongs in the release record, which is kept.
MAX_TTL_S = 86400.0
#: How many are kept. A client that leaves one on every program it names
#: does not fill the gateway: the oldest goes.
MAX_NOTICES = 32
#: The longest id a start can name as seen. The ids made here are shorter.
MAX_ID = 64

# Control characters, and the two separators that end a line or a paragraph
# without being one: a notice is shown as one line of plain text, and what
# cannot be seen in it should not be in it.
_NOT_PLAIN = ("Cc", "Cs", "Zl", "Zp")


def plain_line(text: str) -> str:
    """`text` without the blanks around it, if it is one line of plain
    text of 1 to MAX_TEXT characters. Raises ValueError with the reason."""
    text = text.strip()
    if not text:
        raise ValueError("the notice has no text")
    if len(text) > MAX_TEXT:
        raise ValueError(
            f"the notice is {len(text)} characters long; "
            f"{MAX_TEXT} is the most")
    for ch in text:
        if unicodedata.category(ch) in _NOT_PLAIN:
            raise ValueError(
                f"the notice is one line of plain text: no line break, tab "
                f"or other control character (found U+{ord(ch):04X})")
    return text


def _new_id() -> str:
    return secrets.token_hex(6)


@dataclass(frozen=True)
class Notice:
    """One notice: on which program, what it says, who left it, and from
    when until when it stands (seconds since the epoch).

    `id` is what a start names to say which notice was seen. A notice
    that is left again while it stands, with the same text from the same
    client, keeps it: whoever has read the one has read the other.

    `renewed` says that it was left again in that way. That is for the
    audit log, where a page reads which line names a new notice; it is no
    part of what a client reads of a notice.
    """

    program: str
    text: str
    by: str
    set_at: float
    expires_at: float
    id: str = field(default_factory=_new_id)
    renewed: bool = False

    def as_dict(self, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        return {
            "id": self.id,
            "program": self.program,
            "text": self.text,
            "by": self.by,
            "set_at": self.set_at,
            "expires_at": self.expires_at,
            "expires_in_s": round(max(0.0, self.expires_at - now), 1),
        }


def file_name(loaded: str | None) -> str:
    """The file name in what a controller reports as loaded: it gives the
    path (/fruser/name.lua) or the bare name, by robot software."""
    return (loaded or "").rsplit("/", 1)[-1]


class StartNotices:
    """The notices of one run of the gateway, by program file name."""

    def __init__(self, clock: Callable[[], float] = time.time,
                 limit: int = MAX_NOTICES) -> None:
        self._clock = clock
        self._limit = limit
        self._lock = threading.Lock()
        self._items: OrderedDict[str, Notice] = OrderedDict()

    def _drop_lapsed(self, now: float) -> None:
        for name in [n for n, item in self._items.items()
                     if item.expires_at <= now]:
            del self._items[name]

    def set(self, program: str, text: str, by: str,
            ttl_s: float = DEFAULT_TTL_S) -> Notice:
        """Leave a notice on `program`, in place of one that stood there.

        The same text from the same client, while its notice stands, renews
        that notice: it keeps its id and stands since it was first left,
        and its end is `ttl_s` from now, nearer or further than before. So
        a client can keep the time short and leave its notice again while
        it waits, and a client that went away does not leave a program
        marked for long.
        """
        text = plain_line(text)
        if not 0 < ttl_s <= MAX_TTL_S:
            raise ValueError(
                f"a notice stands for more than 0 and at most "
                f"{MAX_TTL_S:g} s")
        now = self._clock()
        notice = Notice(program, text, by, now, now + ttl_s)
        with self._lock:
            self._drop_lapsed(now)
            was = self._items.pop(program, None)
            if was is not None and (was.text, was.by) == (text, by):
                notice = Notice(program, text, by, was.set_at, now + ttl_s,
                                id=was.id, renewed=True)
            while len(self._items) >= self._limit:
                self._items.popitem(last=False)
            self._items[program] = notice
        return notice

    def get(self, program: str) -> Notice | None:
        """The notice that stands on `program`, or None."""
        now = self._clock()
        with self._lock:
            self._drop_lapsed(now)
            return self._items.get(program)

    def on_loaded(self, loaded: str | None) -> Notice | None:
        """The notice on the program a controller reports as loaded."""
        name = file_name(loaded)
        return self.get(name) if name else None

    def clear(self, program: str) -> Notice | None:
        """Take the notice off `program`. Returns what stood there."""
        now = self._clock()
        with self._lock:
            self._drop_lapsed(now)
            return self._items.pop(program, None)

    def passed(self, notice: Notice) -> None:
        """A start went out over `notice`: it has done its work and goes,
        renewed in the meantime or not. A notice that took its place in the
        meantime, with another text or from another client, was not seen by
        whoever started, and stays."""
        with self._lock:
            there = self._items.get(notice.program)
            if there is not None and there.id == notice.id:
                del self._items[notice.program]
