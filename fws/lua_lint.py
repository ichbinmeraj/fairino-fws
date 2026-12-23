"""Firmware-legality linter for controller Lua.

Checks a Lua program against what THIS controller family will actually accept,
before it is uploaded. Static, offline, and a few milliseconds.

The controller's Lua is not the Lua on your laptop. It has no standard
library to speak of, its parser predates operators you will reach for out of
habit, and when it rejects a program it does so by writing a line into a log
you have to fetch over a slow channel -- or, worse, by accepting the program
and then silently refusing to start it.

Every rule below exists because someone was caught by it on real hardware.
The controller answers a bad program either by writing one line into a log you
have to fetch over a slow channel, or -- worse -- by accepting it and then
silently refusing to start it. Neither tells you which line was wrong.

  ASCII only            the compiler rejects anything else outright
  no '%'                this parser predates the modulo operator
  no '#'                the length operator is not reliable here either
  stdlib, by evidence   math.* is PROVEN (math.sqrt ran for 260 s in the
                        production program). string.* is unproven -- it appears
                        in the proven programs only inside error paths that
                        never fired. os/io/coroutine/debug/require are refused.
  PrintMsg only guarded absent on v3.8.5.1 (measured), so a bare call is fatal;
                        the guarded idiom `if type(PrintMsg) == "function"` is
                        how the proven programs log and is allowed
  error() is a warning  the script races ahead of motion, so an error thrown
                        while a move executes kills the program mid-move. Legal
                        before any motion, dangerous after -- flagged, not banned
  no Get/SetSysVarvalue the lower-case-v spellings are absent (measured); the
                        correct Lua spelling is verified separately
  argument counts       follow the robot software, as measured on an arm:
                        MoveL takes 30 arguments on 3.8.1.1 and 3.9.8 and 33
                        on 3.8.5.1; MoveJ takes 29 on all three. The table is
                        fws.support_matrix.LUA_CALLS. Pass `firmware`; without
                        it only what every measured build agrees on is held
  force off first      a program that switches FT_Control on must switch it
                        off before (a warning): the mode outlives the program
  known functions only  every global call is checked against the measured
                        firmware table, at the arity it is called with

Pass `known_functions` to also check that every global call resolves to a name
this firmware really has, at the arity it is called with; fws.protocol.
lua_firmware has the measured table for that.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import firmware as fw
from . import support_matrix
from .force_control import force_argument_problems, force_off_first
from .protocol.lua_functions import ARITY_CONFLICTS, LUA_FUNCTIONS

ERROR = "error"        # will not run, or is known to break the controller
WARNING = "warning"    # runs, but nobody has proven it on this firmware

BANNED_TOKENS: dict[str, tuple[str, str]] = {
    "GetSysVarvalue": (ERROR, "the lower-case-v spelling is absent on this firmware"),
    "SetSysVarvalue": (ERROR, "the lower-case-v spelling is absent on this firmware"),
}

BANNED_PATTERNS: list[tuple[str, str, str, str]] = [
    (r"%", ERROR, "modulo/format '%'",
     "this Lua parser predates the '%' operator; use arithmetic instead"),
    (r"#\s*[A-Za-z_{]", ERROR, "length operator '#'",
     "the '#' operator is not dependable here; carry explicit counts"),
    (r"\b(os|io|coroutine|debug)\s*\.", ERROR, "standard library use",
     "os/io/coroutine/debug are not available in the controller interpreter"),
    (r"\brequire\s*\(", ERROR, "require()",
     "there is no module loader on the controller"),
    (r"\bgoto\b", ERROR, "goto", "not supported by this parser"),
    (r"\bstring\s*\.", WARNING, "string library",
     "string.* is unproven on this firmware: it appears in the programs that "
     "have run only inside error paths that never fired. Avoid it on any path "
     "that executes"),
    (r"\berror\s*\(", WARNING, "error()",
     "the script races ahead of motion, so an error raised while a move is "
     "executing kills that move. Safe before the first motion command, a "
     "hazard after it: prefer returning a status"),
]

#: Every Lua function with an argument count measured on some build
#: (fws/support_matrix.py, LUA_CALLS). The count check covers these.
COUNTED: frozenset[str] = frozenset(
    name for table in support_matrix.LUA_CALLS.values() for name in table)
#: Those measured on every one of the builds: the two moves. Only for these
#: is a count that no build takes an error on a build nobody measured.
ON_EVERY_BUILD: frozenset[str] = frozenset(
    name for name in COUNTED
    if all(name in table for table in support_matrix.LUA_CALLS.values()))


@dataclass
class Finding:
    line: int
    rule: str
    detail: str
    text: str
    severity: str = ERROR

    def __str__(self) -> str:
        return (f"{self.severity.upper():7} line {self.line}: {self.rule} -- "
                f"{self.detail}\n    {self.text.strip()}")


def fatal(findings: list[Finding]) -> list[Finding]:
    """Only the findings that mean 'do not upload this'."""
    return [f for f in findings if f.severity == ERROR]


def _strip_strings_and_comments(line: str) -> str:
    """Blank out string literals and comments so their contents do not trip
    the token rules. A '%' inside a comment is harmless."""
    out = re.sub(r'"[^"]*"', '""', line)
    out = re.sub(r"'[^']*'", "''", out)
    return out.split("--", 1)[0]


def _strip_comments_keeping_lines(source: str) -> str:
    """Remove comments while preserving line numbering.

    Arity counting must run on code only: the proven programs annotate each
    MoveL argument with a trailing comment, and those comments contain commas
    and brackets. Counting them turned a correct 33-argument call into 39.
    """
    out = []
    for line in source.split("\n"):
        blanked = re.sub(r'"[^"]*"',
                         lambda m: '"' + "x" * (len(m.group(0)) - 2) + '"', line)
        blanked = re.sub(r"'[^']*'",
                         lambda m: "'" + "x" * (len(m.group(0)) - 2) + "'", blanked)
        index = blanked.find("--")
        out.append(line if index < 0 else line[:index])
    return "\n".join(out)


def _call_arity(text: str, name: str, start: int) -> int | None:
    """Count top-level arguments of a call to ``name`` beginning at ``start``."""
    i = text.find("(", start)
    if i < 0:
        return None
    depth, args, seen = 0, 1, False
    for ch in text[i:]:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return args if seen else 0
        elif ch == "," and depth == 1:
            args += 1
        elif depth >= 1 and not ch.isspace():
            seen = True
    return None


def _version(firmware: object) -> fw.FirmwareVersion | None:
    """'v3.9.8', 'V3.9.8', '3.9.8' or a parsed version; None for anything
    else. Unknown is unknown: no build is assumed."""
    if isinstance(firmware, fw.FirmwareVersion):
        return firmware
    return fw.FirmwareVersion.parse(firmware)


def _documented(name: str) -> set[int]:
    """The argument counts FAIRINO's Lua manual gives for a function: its
    prototype's, and those of its examples where they differ."""
    out: set[int] = set()
    entry = LUA_FUNCTIONS.get(name)
    if entry is not None and entry.arity is not None:
        out.add(entry.arity)
    conflict = ARITY_CONFLICTS.get(name) or {}
    out.update(conflict.get("example_arities") or ())  # type: ignore[arg-type]
    return out


def _or(values) -> str:
    return " or ".join(str(v) for v in sorted(values))


def _and(names) -> str:
    names = list(names)
    return names[0] if len(names) == 1 else (
        ", ".join(names[:-1]) + " and " + names[-1])


def _n_calls(lines_hit: list[int]) -> str:
    return "1 call" if len(lines_hit) == 1 else f"{len(lines_hit)} calls"


def _what_is_measured(name: str, count: int) -> str:
    """'30 on 3.8.1.1 and 3.9.8, 33 on 3.8.5.1; 3.8.1.1 refused 33'."""
    per_build = support_matrix.lua_counts_of(name)
    by_count: dict[tuple[int, ...], list[str]] = {}
    for build, call in per_build.items():
        by_count.setdefault(call.accepted, []).append(build)
    text = ", ".join(f"{_or(counts)} on {_and(builds)}"
                     for counts, builds in sorted(by_count.items()))
    refusers = [b for b, call in per_build.items() if count in call.refused]
    if refusers:
        text += f"; {_and(refusers)} refused {count}"
    return text


def _count_findings(code_only: str, lines: list[str],
                    version: fw.FirmwareVersion | None) -> list[Finding]:
    """Argument counts, held to what was measured.

    On a build with measurements (support_matrix.LUA_CALLS) a program is
    held to that build's own table and to nothing else. On any other build,
    and when the build is not known, all that can be said is what the
    measured builds and the manual say, so only a count none of them has is
    an error, and only for a function measured on every one of them.

    An error is reported at every call. A warning about a count is reported
    once, at the first call, with the number of calls: a program has
    hundreds of moves, and hundreds of identical lines bury the errors.
    """
    table = support_matrix.lua_calls(version)
    out: list[Finding] = []

    def add(line_no: int, name: str, detail: str, severity: str) -> None:
        out.append(Finding(
            line_no, f"{name} arity", detail,
            lines[line_no - 1] if line_no <= len(lines) else "", severity))

    for name in sorted(COUNTED if table is None else table):
        calls: list[tuple[int, int]] = []
        for match in re.finditer(rf"\b{name}\s*\(", code_only):
            arity = _call_arity(code_only, name, match.start())
            if arity is not None:
                calls.append((code_only[: match.start()].count("\n") + 1,
                              arity))
        if not calls:
            continue
        documented = _documented(name)
        once: dict[int, list[int]] = {}        # count -> lines, for warnings

        if table is not None:
            call, build = table[name], str(version)
            takes = _or(call.accepted)
            for line_no, n in calls:
                if n in call.accepted:
                    continue
                if n in call.refused:
                    add(line_no, name, (
                        f"robot software {build} refuses {name} with {n} "
                        f"arguments; it takes {takes}. Measured: "
                        f"{call.known_by}"), ERROR)
                elif n in documented:
                    once.setdefault(n, []).append(line_no)
                else:
                    add(line_no, name, (
                        f"found {n} arguments; {name} takes {takes} on "
                        f"robot software {build}. Measured: "
                        f"{call.known_by}"), ERROR)
            for n, hit in once.items():
                add(hit[0], name, (
                    f"{name} with {n} arguments is a count from FAIRINO's "
                    f"Lua manual, but on robot software {build} only "
                    f"{takes} has been measured. Whether {build} accepts "
                    f"{n} is not known. Measured: {call.known_by} "
                    f"({_n_calls(hit)})"), WARNING)
            continue

        per_build = support_matrix.lua_counts_of(name)
        unchecked = (f"robot software {version} has not been measured"
                     if version is not None
                     else "the robot software was not given")
        nowhere: dict[int, list[int]] = {}
        for line_no, n in calls:
            takers = [b for b, c in per_build.items() if n in c.accepted]
            if len(takers) == len(per_build):
                continue                       # every measured build agrees
            if takers or n in documented:
                once.setdefault(n, []).append(line_no)
            elif name in ON_EVERY_BUILD:
                add(line_no, name, (
                    f"found {n} arguments; no measured robot software takes "
                    f"{name} with {n} ({_what_is_measured(name, n)}), and "
                    f"it is not a count from FAIRINO's Lua manual"), ERROR)
            else:
                nowhere.setdefault(n, []).append(line_no)
        for n, hit in once.items():
            add(hit[0], name, (
                f"{name} with {n} arguments: the count depends on the robot "
                f"software ({_what_is_measured(name, n)}), and {unchecked}, "
                f"so {n} was not checked against one ({_n_calls(hit)})"),
                WARNING)
        for n, hit in nowhere.items():
            add(hit[0], name, (
                f"{name} with {n} arguments: no measured robot software "
                f"takes that ({_what_is_measured(name, n)}), and {unchecked} "
                f"({_n_calls(hit)})"), WARNING)
    return sorted(out, key=lambda f: f.line)


def counts_checked_against(firmware: object) -> str:
    """One line for a report: what the argument counts were held to."""
    version = _version(firmware)
    builds = _and(sorted(support_matrix.LUA_CALLS, key=fw._key))
    if version is None:
        return ("robot software not known: counts were held only to what "
                f"every measured robot software agrees on ({builds})")
    if support_matrix.lua_calls(version) is None:
        return (f"not measured on robot software {version}: counts were "
                "held only to what every measured robot software agrees on "
                f"({builds})")
    return "measured on this robot software"


def lint_text(source: str,
              known_functions: dict[str, int] | None = None,
              firmware: object = None) -> list[Finding]:
    """Findings for a program, for the robot software it is meant for.

    `firmware` is the robot software version as the controller reports it
    ('v3.9.8', any spelling) or a parsed FirmwareVersion. Argument counts
    are held to what was measured on exactly that build; without it, or on
    a build nobody measured, only to what every measured build agrees on.
    """
    findings: list[Finding] = []
    lines = source.splitlines()

    try:
        source.encode("ascii")
    except UnicodeEncodeError as e:
        bad = source[e.start:e.end]
        line_no = source[: e.start].count("\n") + 1
        findings.append(Finding(line_no, "non-ASCII", f"byte {bad!r} is not ASCII",
                                lines[line_no - 1] if line_no <= len(lines) else "",
                                ERROR))

    for number, raw in enumerate(lines, start=1):
        code = _strip_strings_and_comments(raw)
        for token, (severity, why) in BANNED_TOKENS.items():
            if token in code:
                findings.append(
                    Finding(number, f"banned call {token}", why, raw, severity))
        # PrintMsg is absent, so calling it unguarded is fatal -- but the
        # guarded idiom is exactly how the proven programs log and must pass.
        # Checked against the RAW line: stripping string literals would erase
        # the "function" in the guard and make every guarded call look bare.
        if "PrintMsg" in code and not re.search(
            r'type\s*\(\s*PrintMsg\s*\)\s*==\s*"function"', raw
        ):
            findings.append(Finding(
                number, "unguarded PrintMsg",
                "PrintMsg is absent on this firmware (measured). Call it only "
                'behind `if type(PrintMsg) == "function" then ... end`',
                raw, ERROR))
        for pattern, severity, rule, why in BANNED_PATTERNS:
            if re.search(pattern, code):
                findings.append(Finding(number, rule, why, raw, severity))

    # Arity checks run on the whole text (these calls span many lines) but on
    # code with comments removed -- see _strip_comments_keeping_lines.
    code_only = _strip_comments_keeping_lines(source)
    findings.extend(_count_findings(code_only, lines, _version(firmware)))

    for line_no, rule, detail, severity in force_argument_problems(code_only):
        findings.append(Finding(
            line_no, rule, detail,
            lines[line_no - 1] if line_no <= len(lines) else "",
            ERROR if severity == "error" else WARNING))

    force = force_off_first(code_only)
    if force is not None:
        problem, line_no = force
        findings.append(Finding(
            line_no, "force control not switched off first",
            f"this program {problem}. FT_Control stays on in the controller "
            "until FT_Control(0, ...) runs, so a program that ended early "
            "can leave it on for the next one, and robot software 3.8 cannot "
            "read it back. Call the off form before the first move",
            lines[line_no - 1] if line_no <= len(lines) else "", WARNING))

    if known_functions:
        declared = set(re.findall(r"\blocal\s+function\s+([A-Za-z_][\w]*)", code_only))
        declared |= set(re.findall(r"\bfunction\s+([A-Za-z_][\w]*)", code_only))
        declared |= set(re.findall(r"\blocal\s+([A-Za-z_][\w]*)\s*=", code_only))
        for match in re.finditer(r"\b([A-Z][A-Za-z_0-9]*)\s*\(", code_only):
            name = match.group(1)
            if name in declared or name in ON_EVERY_BUILD:
                continue
            if name not in known_functions:
                line_no = code_only[: match.start()].count("\n") + 1
                findings.append(Finding(
                    line_no, f"unknown function {name}",
                    "not present in the measured firmware function table",
                    lines[line_no - 1] if line_no <= len(lines) else "", WARNING))
    return findings


def lint_syntax(path: Path) -> list[Finding]:
    """Run luac -p if it is available. Catches plain syntax errors offline."""
    luac = shutil.which("luac5.1") or shutil.which("luac")
    if not luac:
        return []
    result = subprocess.run(
        [luac, "-p", str(path)], capture_output=True, text=True, timeout=20
    )
    if result.returncode == 0:
        return []
    message = (result.stderr or result.stdout).strip()
    line_no = 0
    match = re.search(r":(\d+):", message)
    if match:
        line_no = int(match.group(1))
    return [Finding(line_no, "syntax error", message, "", ERROR)]


def lint_file(path: Path,
              known_functions: dict[str, int] | None = None,
              firmware: object = None) -> list[Finding]:
    source = Path(path).read_text("utf-8", errors="replace")
    return (lint_text(source, known_functions, firmware)
            + lint_syntax(Path(path)))
