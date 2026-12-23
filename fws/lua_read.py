"""A program read the way Lua reads it.

Every check of a program starts by deciding what in its text is code. Each
reader in the package used to decide that for itself, line by line, and each
way hid something from its reader that Lua goes on to run:

    x = "--" MoveL(...)         a `--` inside a string took the rest of the
                                line for a comment
    --[[ note ]] MoveL(...)     a block comment took the code behind it
    -- note<CR>MoveL(...)       a carriage return ends a comment for Lua, and
                                did not for a reader that splits at line
                                feeds

Run with Lua 5.1, Lua 5.4 and LuaJIT, each of these makes the move, and the
path check listed no motion call at all (23 Dec 2026; no robot was part of
it). So the text is cut into tokens in one place, by Lua's rules, and the
readers ask here.

    tokens(source)        the program as Lua's tokens: names, numbers,
                          strings, comments and signs, each with its place
                          and its line
    uses(source, names)   where the program uses one of `names`, and how: a
                          call with its arguments, a function taken as a
                          value, a name the program gives a meaning of its
                          own

The rules are those of the reference manuals of Lua 5.1 to 5.4, which agree
on all of this:

    a line ends at a line feed, at a carriage return, and at the two together
    in either order, counted as one. Nothing else ends a line: not a vertical
    tab, not a form feed, not U+2028.
    `--` opens a comment up to the end of the line, unless a long bracket
    follows at once (`--[[`, `--[==[`). Then the comment ends at the closing
    bracket of the same level, lines later or on the same line.
    a string in quotes ends at its own quote. A backslash takes the next
    character with it, a line end too. `[[` and `[==[` open a string that
    ends at the closing bracket of the same level, and no backslash counts
    in it.

Which Lua the controller runs is not documented, and nothing here was
measured on one. Two things follow from that, and both lean towards showing
a reader more:

    what stands inside a string or a block comment is read a second time, on
    its own, and a call written there is reported with a mark that says
    where it stands (Use.inside), unless the caller asks for code only. Lua
    runs none of it, so it is no move: the path check takes no target from
    it and names it as written and not run. It is named because text in a
    string can be run with load(), and `--[==[` is a plain line comment to
    a Lua older than 5.1, which then runs the lines after it.
    a program Lua would refuse is still read to its end. A string that is
    never closed ends at its line, not at the end of the file, so the lines
    after it stay in view.

tests/test_pathcheck_reads_like_lua.py asks real Lua what it runs, and holds
the path check to it.
"""
from __future__ import annotations

import re
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from functools import lru_cache
from typing import NamedTuple

NAME = "name"
NUMBER = "number"
STRING = "string"
COMMENT = "comment"
OP = "op"

#: How a name is used (Use.how).
CALL = "call"              # MoveL(1, 2): `args` are its arguments
OPEN_CALL = "open call"    # MoveL(1, 2 and the bracket never closes
BARE_CALL = "bare call"    # MoveL{1, 2} or MoveL"text": Lua calls it
DEFINED = "defined"        # function MoveL(...) end
ASSIGNED = "assigned"      # MoveL = ..., local MoveL, {MoveL = ...}: written
TEST = "test"              # if MoveL then, type(MoveL): asked about only
VALUE = "value"            # anything else: stored, passed, compared, set


class Token(NamedTuple):
    kind: str
    text: str           # as written, with its quotes, brackets or dashes
    start: int          # where it starts in the source
    line: int           # the line it starts on, counted as Lua counts
    head: int = 0       # how long its opening is: 1 for ", 4 for --[[
    tail: int = 0       # how long its closing is; 0 when it never closes
    block: bool = False  # written with long brackets

    @property
    def inner(self) -> str:
        """A string or a comment without what opens and closes it."""
        return self.text[self.head:len(self.text) - self.tail]


@dataclass(frozen=True)
class Use:
    name: str
    how: str
    line: int
    #: The arguments of a call as they are written, without comments and
    #: blanks. For a call that never closes, those read up to the end.
    args: tuple[str, ...] | None = None
    #: Written behind a dot or a colon: a field of some table.
    qualified: bool = False
    #: "" in code, else "string" or "block comment".
    inside: str = ""


# One step of the reader: blanks, a line end, a name, a number, or the
# start of something longer. A number is read as Lua reads one: on through
# letters, digits and dots, and through a sign behind an exponent mark. What
# comes of it may be no number, and is still one token.
_STEP = re.compile(r"""
      (?P<blank>[ \t\x0b\x0c]+)
    | (?P<line>\r\n|\n\r|\n|\r)
    | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
    | (?P<number>0[xX](?:[pP][+-]|[0-9A-Za-z_.])*
                |\.?[0-9](?:[eE][+-]|[0-9A-Za-z_.])*)
    | (?P<comment>--)
    | (?P<quote>["'])
    | (?P<long>\[=*\[)
    | (?P<op>\.\.\.|\.\.|==|~=|<=|>=|::|//|<<|>>|.)
    """, re.VERBOSE | re.DOTALL)
_LONG_OPEN = re.compile(r"\[(=*)\[")
_OPENS = {"(": ")", "[": "]", "{": "}"}
_CLOSES = frozenset(_OPENS.values())
_STRING_BLANK = " \t\x0b\x0c\n\r"


def _line_ends(text: str) -> int:
    """How many lines `text` ends, the way Lua counts them."""
    if "\n" not in text and "\r" not in text:
        return 0
    count = i = 0
    while i < len(text):
        c = text[i]
        if c in "\n\r":
            if text[i + 1:i + 2] in ("\n", "\r") and text[i + 1] != c:
                i += 1
            count += 1
        i += 1
    return count


def _long(source: str, at: int) -> tuple[int, int, int] | None:
    """A long bracket that opens at `at`: where it ends, and how long its
    opening and its closing are. None when no long bracket opens there."""
    m = _LONG_OPEN.match(source, at)
    if m is None:
        return None
    close = "]" + m.group(1) + "]"
    found = source.find(close, m.end())
    if found < 0:
        return len(source), m.end() - at, 0
    return found + len(close), m.end() - at, len(close)


def _quoted(source: str, at: int) -> tuple[int, int]:
    """A string in quotes that opens at `at`: where it ends, and how long
    its closing is (0 when the line or the file ends first)."""
    quote = source[at]
    i, n = at + 1, len(source)
    while i < n:
        c = source[i]
        if c == quote:
            return i + 1, 1
        if c in "\n\r":
            return i, 0
        if c == "\\" and i + 1 < n:
            i += 1
            c = source[i]
            if c in "\n\r":
                if source[i + 1:i + 2] in ("\n", "\r") and source[i + 1] != c:
                    i += 1
            elif c == "z":
                while source[i + 1:i + 2] and source[i + 1] in _STRING_BLANK:
                    i += 1
        i += 1
    return n, 0


@lru_cache(maxsize=2)
def _tokens(source: str) -> tuple[Token, ...]:
    out: list[Token] = []
    add = out.append
    step = _STEP.match
    i, n, line = 0, len(source), 1
    while i < n:
        m = step(source, i)
        assert m is not None        # the last alternative takes anything
        what = m.lastgroup
        end = m.end()
        if what == "blank":
            i = end
            continue
        if what == "line":
            line += 1
            i = end
            continue
        if what == "name":
            add(Token(NAME, m.group(), i, line))
        elif what == "number":
            add(Token(NUMBER, m.group(), i, line))
        elif what == "op":
            add(Token(OP, m.group(), i, line))
        else:
            kind, head, tail, block = COMMENT, 2, 0, False
            if what == "comment":
                long = _long(source, end)
                if long is not None:
                    end, head, tail, block = long[0], long[1] + 2, long[2], True
                else:
                    while end < n and source[end] not in "\n\r":
                        end += 1
            elif what == "quote":
                kind, head = STRING, 1
                end, tail = _quoted(source, i)
            else:
                kind, block = STRING, True
                long = _long(source, i)
                assert long is not None
                end, head, tail = long
            text = source[i:end]
            add(Token(kind, text, i, line, head, tail, block))
            line += _line_ends(text)
        i = end
    return tuple(out)


def tokens(source: str) -> list[Token]:
    """The program as Lua's tokens, comments included, in the order they are
    written. Nothing is judged: what Lua would refuse is a token too."""
    return list(_tokens(source))


def _written(arg: list[Token]) -> str:
    """One argument as text: its tokens, with a blank only where two words
    would run together."""
    out: list[str] = []
    for k, token in enumerate(arg):
        if k and token.kind in (NAME, NUMBER) \
                and arg[k - 1].kind in (NAME, NUMBER):
            out.append(" ")
        out.append(token.text)
    return "".join(out)


def _arguments(code: list[Token], at: int) -> tuple[tuple[str, ...], bool]:
    """The arguments of the call whose `(` is `code[at]`, and whether the
    call closes. A bracket closed by one of another kind does not close."""
    args: list[list[Token]] = []
    current: list[Token] = []
    stack: list[str] = []
    for k in range(at, len(code)):
        token = code[k]
        if token.kind == OP:
            if token.text in _OPENS:
                stack.append(_OPENS[token.text])
                if len(stack) == 1:
                    continue
            elif token.text in _CLOSES:
                if not stack or stack.pop() != token.text:
                    break
                if not stack:
                    if current or args:
                        args.append(current)
                    return tuple(_written(a) for a in args), True
            elif token.text == "," and len(stack) == 1:
                args.append(current)
                current = []
                continue
        current.append(token)
    if current:
        args.append(current)
    return tuple(_written(a) for a in args), False


def _is(token: Token | None, kind: str, *texts: str) -> bool:
    return token is not None and token.kind == kind and token.text in texts


def _type_is_luas(code: list[Token]) -> bool:
    """Whether `type` in this program can only be Lua's own function: the
    name stands nowhere but in front of a call's bracket. Any way to give
    the name another meaning (an assignment, a local, a parameter, a loop
    variable, a function) writes it some other way."""
    for k, token in enumerate(code):
        if token.text != "type" or token.kind != NAME:
            continue
        before = code[k - 1] if k else None
        after = code[k + 1] if k + 1 < len(code) else None
        if _is(before, OP, ".", ":"):
            continue                  # a field of some table, not the name
        if not _is(after, OP, "(") or _is(before, NAME, "local", "function"):
            return False
    return True


def _asked_only(code: list[Token], k: int, luas_type: bool) -> bool:
    """Whether the name at `code[k]` is only asked about: what comes of it
    is true, false or a word, never the function itself."""
    before = code[k - 1] if k else None
    after = code[k + 1] if k + 1 < len(code) else None
    if _is(after, OP, "==", "~=") or _is(after, NAME, "then"):
        return True
    if _is(before, NAME, "not"):
        # `not _G.x` and `not _G[name](...)` ask about what the name leads
        # to, and reach it on the way.
        return not _is(after, OP, ".", "[", ":")
    return (luas_type and _is(before, OP, "(") and _is(after, OP, ")")
            and k >= 2 and _is(code[k - 2], NAME, "type")
            and not (k >= 3 and _is(code[k - 3], OP, ".", ":")))


def _found(source: str, names: Collection[str], inside_too: bool,
           offset: int, first_line: int,
           inside: str) -> Iterator[tuple[int, Use]]:
    every = _tokens(source)
    code = [t for t in every if t.kind != COMMENT]
    luas_type: bool | None = None
    for k, token in enumerate(code):
        if token.kind != NAME or token.text not in names:
            continue
        if luas_type is None:
            luas_type = _type_is_luas(code)
        before = code[k - 1] if k else None
        after = code[k + 1] if k + 1 < len(code) else None
        args: tuple[str, ...] | None = None
        if _is(before, NAME, "function"):
            how = DEFINED
        elif _is(after, OP, "("):
            args, closed = _arguments(code, k + 1)
            how = CALL if closed else OPEN_CALL
        elif after is not None and (after.kind == STRING
                                    or _is(after, OP, "{")):
            how = BARE_CALL
        elif _is(after, OP, "=") or _is(before, NAME, "local"):
            how = ASSIGNED
        elif _asked_only(code, k, luas_type):
            how = TEST
        else:
            how = VALUE
        if inside and how not in (CALL, OPEN_CALL):
            continue        # a message that names a move is not a move
        yield offset + token.start, Use(
            token.text, how, first_line + token.line - 1, args,
            _is(before, OP, ".", ":"), inside)
    if not inside_too:
        return
    for token in every:
        if token.kind == STRING or (token.kind == COMMENT and token.block):
            where = inside or ("string" if token.kind == STRING
                               else "block comment")
            yield from _found(token.inner, names, True,
                              offset + token.start + token.head,
                              first_line + token.line - 1, where)


def uses(source: str, names: Collection[str], *,
         inside_too: bool = True) -> list[Use]:
    """Every place where the program uses one of `names`, in the order they
    are written, each with how it is used.

    In code that is every place the name stands as a word of its own. What
    stands inside a string or a block comment is read on its own (see the
    module's text), and only a call written there is reported, with
    `inside` saying where; `inside_too=False` leaves those out. A line
    comment holds nothing.
    """
    found = sorted(_found(source, names, inside_too, 0, 1, ""),
                   key=lambda pair: pair[0])
    return [use for _, use in found]
