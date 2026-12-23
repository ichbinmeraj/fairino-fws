"""Text that is written into a program the gateway generates.

A generated program is lines of calls the gateway builds itself, and
comments that carry the names and the notes people gave. Lua ends a `--`
comment where the line ends. So text with a line break in it puts what
follows on a line of its own, and that line is code: a pose's note of

    left)
    SetDO(3, 1, 0, 0)
    -- (

wrote `SetDO(3, 1, 0, 0)` into the program of every sequence that moved to
the pose (the simulator, 23 Dec 2026).

Two functions keep text from becoming code, and every program writer in the
package uses them:

    comment(text)   the text as a comment: two dashes, a space, and one line
                    of printable ASCII. Every other character is written as
                    `?`. That covers the two line ends Lua knows (\\n, \\r),
                    the eight more that str.splitlines knows, at which the
                    gateway's own readers of a program split it, and all
                    that is not ASCII, which the controller's compiler
                    refuses. Text that was one line of printable ASCII is
                    written as it was, blanks included: a program is
                    released by its exact bytes, and this must not change
                    one.
    join(lines)     the lines as program text. A line that holds a line end
                    is refused: the writer took it for one line, and it
                    would reach the controller as two.

A name needs neither, because a name check takes letters, digits and a few
signs and nothing else. It has to be written with `\\Z`: Python's `$` also
matches before a line break at the end.

tests/test_text_is_not_code.py reads the package for a comment written any
other way.
"""
from __future__ import annotations

from collections.abc import Iterable

#: Every character str.splitlines splits at. Lua ends a line at the first
#: and the fourth.
LINE_ENDS = "\n\x0b\x0c\r\x1c\x1d\x1e\x85\u2028\u2029"


def plain(text: object) -> str:
    """`text` with every character that is not printable ASCII written as
    `?`. One line, whatever was in it."""
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in str(text))


def one_line(text: object) -> str:
    """`plain(text)` without the blanks at its ends. For a title, and for a
    field that is stored and written into a comment later."""
    return plain(text).strip()


def comment(text: object) -> str:
    """A Lua comment that holds `text`, whatever is in it. The dashes are
    followed by a space, so the text cannot open a long comment (`--[[`)."""
    return "-- " + plain(text)


def join(lines: Iterable[str]) -> str:
    """The lines of a program as its text, with no line end after the last.
    """
    out = list(lines)
    for number, line in enumerate(out, start=1):
        if any(c in LINE_ENDS for c in line):
            raise RuntimeError(
                f"a line of a generated program holds a line break, so the "
                f"program is not written: line {number}: {line!r}")
    return "\n".join(out)
