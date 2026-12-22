"""Which firmware is this, and what does that firmware expect?

The gateway talks raw XML-RPC, so every call it sends has a shape (how many
arguments, or one flat list of how many values) that the controller must
agree with. Fairino changes those shapes between robot software releases:
MoveL took twelve arguments up to 3.8.1, thirteen by 3.8.4, and one flat list
of 33 values from 3.8.5. A call sent in the wrong shape is at best refused by
the controller and at worst read as different numbers.

This module answers three questions from the version string the controller
reports (GetSoftwareVersion):

    how well do we know this firmware?     support level, see LEVELS
    what shape does it expect for a call?  expect()
    may this motion call be sent as built? refusal()

What it knows comes from fws/protocol/firmware_wire.py, generated from the
SDK Fairino publishes for each robot software release. That is evidence, not
a measurement: the live probe in fws/capabilities.py stays the authority on
what a controller actually answers, and nothing here ever overrules it.

Firmware this table has never heard of is not guessed at. A call whose shape
has never changed is assumed to keep it; a call whose shape has changed
before is refused on a firmware outside the table until the table is
regenerated (tools/gen_firmware_wire.py) or the operator accepts the newest
known shape (robot.trust_unlisted_firmware).

Stdlib only: the driver imports this.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .protocol.firmware_wire import HISTORY, RELEASES

# -- support levels ----------------------------------------------------------
#: This exact version has been run against this gateway on a real robot.
VERIFIED = "verified"
#: Fairino published an SDK for this release; nothing was measured here.
DOCUMENTED = "documented"
#: Inside the range Fairino published, but not a release they tagged.
BETWEEN = "between"
#: Newer than anything in the table.
NEWER = "newer"
#: Older than anything in the table.
OLDER = "older"
#: The controller did not report a version, or not one that can be read.
UNKNOWN = "unknown"

LEVELS: dict[str, str] = {
    VERIFIED: "this exact version has run against this gateway on a robot",
    DOCUMENTED: "Fairino published an SDK for this release; call shapes come "
                "from it and were not measured here",
    BETWEEN: "inside the published range but not a release Fairino tagged; "
             "only calls that are the same on both neighbouring releases "
             "are taken as known",
    NEWER: "newer than every release in the table; only calls whose shape "
           "has never changed are taken as known",
    OLDER: "older than every release in the table; only calls whose shape "
           "has never changed are taken as known",
    UNKNOWN: "the controller's version could not be read; only calls whose "
             "shape has never changed are taken as known",
}

# Exact versions exercised on real hardware, with the arm they ran on.
SITE_VERIFIED: dict[str, str] = {
    "3.8.5.1": "FR5",
    "3.8.1.1": "FR20",
}

# Total length of the 8083 status frame, where it is known. The layouts
# themselves live in fws/frames.py; this is only what to expect from a
# version, so that a version and a frame that disagree can be reported.
FRAME_LENGTHS: dict[str, tuple[int, str]] = {
    "3.8.1.1": (429, "seen on site"),
    "3.8.5.1": (433, "seen on site"),
    "3.9.0": (657, "vendor 8083 manual V3.9.0, not seen on site"),
    "3.9.8": (657, "seen on site"),
}

# -- how sure an expectation is ----------------------------------------------
#: Taken from the SDK release that matches this firmware.
BY_RELEASE = "documented"
#: No matching release, but the releases on both sides agree.
BRACKETED = "bracketed"
#: Outside the table, and this call has had one shape for as long as the
#: table goes back.
STABLE = "stable"
#: Outside the table (or between releases that disagree) and this call has
#: changed shape before. Not known.
UNCERTAIN = "uncertain"
#: The matching SDK release does not send this call yet.
NOT_YET = "not_yet"
#: The matching SDK release no longer sends this call.
DROPPED = "dropped"
#: No SDK release sends this call. Says nothing about the controller.
UNDOCUMENTED = "undocumented"


def _key(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in text.split("."))


_RELEASE_KEYS: tuple[tuple[int, ...], ...] = tuple(
    _key(r[0]) for r in RELEASES)
OLDEST, NEWEST = RELEASES[0][0], RELEASES[-1][0]


@dataclass(frozen=True, order=True)
class FirmwareVersion:
    """A robot software version, ordered the way release numbers are."""

    parts: tuple[int, ...]

    @classmethod
    def parse(cls, text: Any) -> FirmwareVersion | None:
        """Read 'v3.8.5.1', 'V3.9.0', '3.8.1.1-rc2'. None if there is no
        dotted number in it -- never a guess."""
        if not isinstance(text, str):
            return None
        m = re.search(r"(?<![\d.])(\d{1,3}(?:\.\d{1,4}){1,4})(?![\d])", text)
        if not m:
            return None
        return cls(_key(m.group(1)))

    def __str__(self) -> str:
        return ".".join(str(p) for p in self.parts)

    # -- where it sits in the table ------------------------------------------
    def _lower(self) -> int | None:
        """Index of the newest release that is not newer than this one."""
        found = None
        for i, k in enumerate(_RELEASE_KEYS):
            if k <= self.parts:
                found = i
        return found

    def _upper(self) -> int | None:
        """Index of the oldest release that is newer than this one."""
        for i, k in enumerate(_RELEASE_KEYS):
            if k > self.parts:
                return i
        return None

    @property
    def release(self) -> str | None:
        """The published release this firmware is a build of: same
        major.minor.patch. '3.8.5.1' is a build of release 3.8.5."""
        i = self._lower()
        if i is None or _RELEASE_KEYS[i][:3] != self.parts[:3]:
            return None
        return RELEASES[i][0]

    @property
    def level(self) -> str:
        if str(self) in SITE_VERIFIED:
            return VERIFIED
        if self.release is not None:
            return DOCUMENTED
        if self._lower() is None:
            return OLDER
        if self._upper() is None:
            return NEWER
        return BETWEEN


def level_of(version: FirmwareVersion | None) -> str:
    return UNKNOWN if version is None else version.level


def _shapes_at(method: str, release_index: int) -> tuple[str, ...] | None:
    """Shapes the SDK for that release sends; () if it does not send the
    call; None if no release ever does."""
    steps = HISTORY.get(method)
    if steps is None:
        return None
    at = _RELEASE_KEYS[release_index]
    shapes: tuple[str, ...] = ()
    for release, s in steps:
        if _key(release) <= at:
            shapes = s
    return shapes


def introduced_in(method: str) -> str | None:
    """The first release whose SDK sends this call, or None."""
    steps = HISTORY.get(method)
    return steps[0][0] if steps else None


def _never_changed(method: str, *, since_oldest: bool) -> bool:
    """True if the call has only ever had one set of shapes. With
    since_oldest it must also go back to the oldest release in the table,
    which is what makes it a fair guess for a firmware older than that."""
    steps = HISTORY.get(method, ())
    if len(steps) != 1 or not steps[0][1]:
        return False
    return steps[0][0] == OLDEST or not since_oldest


@dataclass(frozen=True)
class Expectation:
    method: str
    basis: str
    shapes: tuple[str, ...] = ()
    #: The release the shapes were read from.
    release: str | None = None
    #: First release whose SDK sends the call.
    since: str | None = None

    @property
    def known(self) -> bool:
        """True when the shapes can be relied on to decide what to send."""
        return self.basis in (BY_RELEASE, BRACKETED, STABLE)

    def accepts(self, shape: str) -> bool:
        return _matches(shape, self.shapes)

    def as_dict(self) -> dict[str, Any]:
        return {"method": self.method, "basis": self.basis,
                "shapes": list(self.shapes), "release": self.release,
                "since": self.since}


def expect(method: str, version: FirmwareVersion | None) -> Expectation:
    """What this firmware is expected to take for `method`."""
    since = introduced_in(method)
    if since is None:
        return Expectation(method, UNDOCUMENTED)

    newest = _shapes_at(method, len(RELEASES) - 1) or ()
    if version is None:
        if _never_changed(method, since_oldest=True):
            return Expectation(method, STABLE, newest, NEWEST, since)
        return Expectation(method, UNCERTAIN, since=since)

    lo, hi = version._lower(), version._upper()
    if version.release is not None and lo is not None:
        shapes = _shapes_at(method, lo) or ()
        if shapes:
            return Expectation(method, BY_RELEASE, shapes, RELEASES[lo][0],
                               since)
        basis = NOT_YET if _key(since) > _RELEASE_KEYS[lo] else DROPPED
        return Expectation(method, basis, release=RELEASES[lo][0],
                           since=since)

    if lo is not None and hi is not None:
        below, above = _shapes_at(method, lo), _shapes_at(method, hi)
        if below and below == above:
            return Expectation(method, BRACKETED, below, RELEASES[lo][0],
                               since)
        return Expectation(method, UNCERTAIN, since=since)

    if _never_changed(method, since_oldest=hi is not None):
        return Expectation(method, STABLE, newest, NEWEST, since)
    return Expectation(method, UNCERTAIN, since=since)


# -- shapes of what the gateway is about to send ------------------------------
def shape_of(args: tuple[Any, ...]) -> str:
    """'3' for three arguments, '[33]' for one flat list of 33 values."""
    if len(args) == 1 and isinstance(args[0], list | tuple):
        return f"[{len(args[0])}]"
    return str(len(args))


def _matches(shape: str, shapes: tuple[str, ...]) -> bool:
    if "*" in shapes or shape in shapes:
        return True
    # The SDK passing one list variable is recorded as "1": its length is
    # not visible in the source, so any single list matches it.
    return shape.startswith("[") and "1" in shapes


def refusal(method: str, args: tuple[Any, ...],
            version: FirmwareVersion | None,
            trust_unlisted: bool = False, *,
            moves: bool = True) -> str | None:
    """Why a call must not be sent as built, or None if it may.

    Two rules. A call whose shape is known for this firmware and does not
    match what was built is refused, whatever it does. A call that can move
    something (`moves`) is also refused when its shape for this firmware is
    not known and has changed before. Reads and stops are never passed
    through here: a stop is sent whatever the firmware is.
    """
    e = expect(method, version)
    running = f"v{version}" if version is not None else "an unread version"
    sent = shape_of(args)
    if e.basis == UNDOCUMENTED:
        return None      # nothing to compare with; the other gates apply
    if e.basis in (NOT_YET, DROPPED):
        return None      # the controller's own answer settles it
    if e.known:
        if e.accepts(sent):
            return None
        return (f"{method} not sent: this controller runs {running}, and "
                f"Fairino's SDK for robot software {e.release} sends "
                f"{method} as {_words(e.shapes)}. FWS built it as "
                f"{_words((sent,))}, which that firmware may read as "
                f"different values. See GET /api/v1/system/firmware.")
    if trust_unlisted or not moves:
        return None
    return (f"{method} not sent: this controller runs {running}, which is "
            f"not in FWS's firmware table (robot software {OLDEST} to "
            f"{NEWEST}), and the shape of {method} has changed between "
            f"releases before. Regenerate the table "
            f"(tools/gen_firmware_wire.py) or set "
            f"robot.trust_unlisted_firmware = true to send the newest known "
            f"shape. See GET /api/v1/system/firmware.")


def _words(shapes: tuple[str, ...]) -> str:
    def one(s: str) -> str:
        if s == "*":
            return "a list built at run time"
        if s.startswith("["):
            return f"one list of {s[1:-1]} values"
        return f"{s} argument" + ("" if s == "1" else "s")
    return " or ".join(one(s) for s in shapes)


# -- the 8083 frame -----------------------------------------------------------
def frame_check(version: FirmwareVersion | None,
                seen_len: int | None) -> dict[str, Any]:
    """Does the status frame's length fit the firmware that sent it?"""
    expected = FRAME_LENGTHS.get(str(version)) if version is not None else None
    if expected is None and version is not None and version.release:
        expected = FRAME_LENGTHS.get(version.release)
    out: dict[str, Any] = {
        "seen": seen_len,
        "expected": expected[0] if expected else None,
        "source": expected[1] if expected else None,
    }
    if seen_len is None:
        out["verdict"] = "no frame seen"
    elif expected is None:
        out["verdict"] = "no expectation for this firmware"
    elif expected[0] == seen_len:
        out["verdict"] = "match"
    else:
        out["verdict"] = "mismatch"
        out["detail"] = (
            f"v{version} is expected to send a {expected[0]}-byte frame "
            f"({expected[1]}) but a {seen_len}-byte frame arrived. The "
            f"firmware or the layout table has changed; treat status values "
            f"as unchecked until this is explained.")
    return out


def report(software: str | None,
           version: FirmwareVersion | None) -> dict[str, Any]:
    """The firmware block of GET /api/v1/system/firmware."""
    level = level_of(version)
    return {
        "software": software,
        "version": str(version) if version is not None else None,
        "level": level,
        "meaning": LEVELS[level],
        "release": version.release if version is not None else None,
        "verified_on": SITE_VERIFIED.get(str(version)) if version else None,
        "table": {"oldest": OLDEST, "newest": NEWEST,
                  "releases": [r[0] for r in RELEASES],
                  "source": "github.com/FAIR-INNOVATION/fairino-python-sdk, "
                            "one tag per robot software release"},
    }
