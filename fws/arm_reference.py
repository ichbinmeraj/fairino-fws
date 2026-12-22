"""Every FR arm's published geometry, with the source of every number.

WHY. fws/model.py holds chains MEASURED on the two arms this project runs
(FR5 and FR20), and fits any other FR arm from its own controller at
startup. That needs a controller. Someone who wants an FR10 in RViz, a reach
study for an FR30 or a first look at an FR3 has no robot yet -- and the
vendor's own URDF files carry rounded lengths (395.01 for 395), placeholder
limits and, in two cases, numbers that disagree with the vendor's own manual.

WHAT. Per model, the six Denavit-Hartenberg lengths in millimetres

    d1  base to shoulder axis      d4  wrist 1 offset
    a2  upper arm                  d5  wrist 2 offset
    a3  forearm                    d6  wrist 3 to the flange face

where they come from, and how far to trust them (TRUST_LEVELS). The
convention is the manual's: standard (distal) DH, a transform per joint of
Rz(theta) Tz(d) Tx(a) Rx(alpha), with alpha = (pi/2, 0, 0, pi/2, -pi/2, 0) and
a2, a3 negative. That is the same robot as fws.model's chain recipe; a test
multiplies the textbook product out and compares.

SOURCES. FAIRINO's user manual 4.0.2 and FAIRINO's URDF files, both read in
December 2026 (MANUAL, VENDOR_URDF below). Where the two disagree the entry
is marked CONFLICT and shows both values, which one was taken and why. This
project measured two models; the rest are the vendor's numbers, checked
against each other and against the catalogue reach, and nothing more.

NOT THE SAFETY GEOMETRY. reference_arm() never puts a chain in
fws.model.ARMS. The zone check keeps using only a chain measured on, or
fitted to, the connected controller, and refuses when it has none.

Stdlib only.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from . import arms
from . import model as model_mod

MANUAL_URL = ("https://manual.fairino.support/latest/CobotsManual/"
              "robot_brief_introduction.html")
MANUAL_READ = "2026-12-21"
VENDOR_URDF_REPO = "https://github.com/FAIR-INNOVATION/frcobot_ros2"
VENDOR_URDF_COMMIT = "37a337b"
VENDOR_URDF_DATE = "2026-12-15"


def _manual(table: str) -> str:
    return (f"FAIRINO Collaborative Robot User Manual 4.0.2, 'Robot brief "
            f"introduction', table {table} ({MANUAL_URL}, read {MANUAL_READ})")


def _vendor_urdf(name: str) -> str:
    return (f"FAIRINO's URDF {name} ({VENDOR_URDF_REPO}, fairino_description "
            f"at commit {VENDOR_URDF_COMMIT} of {VENDOR_URDF_DATE})")


MEASURED = "measured"
PUBLISHED = "published"
CONFLICT = "conflict"
SINGLE_SOURCE = "single_source"

TRUST_LEVELS: dict[str, str] = {
    MEASURED: "Fitted to the controller of an arm this project runs, from "
              "its own GetForwardKin answers, and equal to FAIRINO's manual.",
    PUBLISHED: "FAIRINO's manual and FAIRINO's URDF give the same lengths. "
               "Not measured by this project.",
    CONFLICT: "FAIRINO's own sources disagree. The entry shows both values, "
              "which one was taken and why. Measure before relying on it.",
    SINGLE_SOURCE: "One FAIRINO source only. Not measured by this project.",
}

#: Where the limits in a URDF made without a robot come from.
CATALOGUE_LIMITS = ("the catalogue's joint ranges and speeds "
                    f"({arms.SOURCE}). A controller's own soft limits are "
                    "the authority; this document was made without one.")
NO_LIMITS = ("no ranges are catalogued for this model: a full turn per joint, "
             "rather than an invented tighter bound.")

#: alpha per joint, radians: the same for every FR arm.
ALPHA = (math.pi / 2, 0.0, 0.0, math.pi / 2, -math.pi / 2, 0.0)

_SWAPPED_HEADERS = ("In the manual's table for this model the a and d "
                    "values sit under each other's headers (as read on "
                    "2026-12-21).")
_SWAPPED = _SWAPPED_HEADERS + " The numbers themselves agree with FAIRINO's URDF."


@dataclass(frozen=True)
class Conflict:
    """Two vendor sources that disagree, and what this module did about it."""

    what: str                       # the lengths concerned, e.g. "a2, a3"
    taken: tuple[float, ...]
    other: tuple[float, ...]
    other_source: str
    why: str

    def as_dict(self) -> dict[str, Any]:
        return {"what": self.what, "taken": list(self.taken),
                "other": list(self.other), "other_source": self.other_source,
                "why": self.why}


@dataclass(frozen=True)
class Reference:
    id: str
    label: str
    # d1, a2, a3, d4, d5, d6 in millimetres, all positive
    lengths_mm: tuple[float, float, float, float, float, float]
    trust: str
    sources: tuple[str, ...]
    notes: tuple[str, ...] = ()
    conflicts: tuple[Conflict, ...] = ()


def _ref(aid: str, label: str, lengths: tuple[float, ...], trust: str,
         sources: tuple[str, ...], notes: tuple[str, ...] = (),
         conflicts: tuple[Conflict, ...] = ()) -> Reference:
    d1, a2, a3, d4, d5, d6 = (float(v) for v in lengths)
    return Reference(aid, label, (d1, a2, a3, d4, d5, d6), trust, sources,
                     notes, conflicts)


REFERENCE: dict[str, Reference] = {r.id: r for r in (
    _ref("fr3", "FR3", (140, 280, 240, 102, 102, 100), PUBLISHED,
         (_manual("2.4-1"), _vendor_urdf("fairino3_v6.urdf")),
         ("The URDF says 240.01 for a3.",)),
    _ref("fr3-wms", "FR3-WMS", (140, 280, 240, 102, 102, 100), PUBLISHED,
         (_manual("2.4-2"), _vendor_urdf("FR3WMS.urdf")),
         (_SWAPPED,
          "The URDF adds a stray offset of (0.653, 0.56) mm at joint 2.")),
    _ref("fr3-wml", "FR3-WML", (140, 425, 395, 102, 102, 100), PUBLISHED,
         (_manual("2.4-3"), _vendor_urdf("FR3WML.urdf")),
         (_SWAPPED,
          "The URDF adds a stray offset of (0.111, -1.049) mm at joint 2.")),
    _ref("fr3-c", "FR3-C", (140, 280, 240, 102, 102, 100), PUBLISHED,
         (_manual("2.4-4"), _vendor_urdf("fr3c.urdf")),
         (_SWAPPED,
          "The URDF carries stray offsets of up to 0.033 mm.")),
    _ref("fr3-mt", "FR3-MT", (140, 280, 240, 102, 102, 100), SINGLE_SOURCE,
         (_vendor_urdf("fr3mt.urdf"),),
         ("Not in the manual's tables. The URDF gives it the FR3-C's "
          "lengths.",)),
    _ref("fr5", "FR5", (152, 425, 395, 102, 102, 100), MEASURED,
         ("Fitted to an FR5's own GetForwardKin over 59 joint sets: 0.0000 "
          "mm RMS (fws/model.py)", _manual("2.4-5"),
          _vendor_urdf("fairino5_v6.urdf")),
         ("The URDF says 395.01 for a3 and 102.1 for d4. The controller's "
          "own answers fit 395 and 102, as the manual prints.",)),
    _ref("fr5-c", "FR5-C", (140, 425, 395, 102, 102, 100), CONFLICT,
         (_vendor_urdf("fr5c.urdf"), _manual("2.4-6")),
         (),
         (Conflict(
             "a2, a3", (425.0, 395.0), (280.0, 240.0), _manual("2.4-6"),
             "The manual's FR5-C table prints the FR3's link lengths. The "
             "same table puts link 2's centre of mass 211 mm along the "
             "link, which fits a 425 mm link and not a 280 mm one, and "
             "FAIRINO's URDF says 425 and 395."),)),
    _ref("fr5-wml", "FR5-WML", (180, 970, 816, 159, 114, 106), CONFLICT,
         (_manual("2.4-7"), _vendor_urdf("FR5WML.urdf")),
         (_SWAPPED_HEADERS + " The first five lengths agree with FAIRINO's "
          "URDF.",
          "The URDF splits d4 into 45 mm and 114 mm and has no flange "
          "frame, so it says nothing about d6."),
         (Conflict(
             "d6", (106.0,), (160.0,), _manual("2.4-7"),
             "The manual prints 160. The wrist is the FR10's and FR16's "
             "(d4 159, d5 114), whose d6 is 106, and FAIRINO's own mesh of "
             "this arm's last link ends 106 mm from joint 6."),)),
    _ref("fr10", "FR10", (180, 700, 586, 159, 114, 106), PUBLISHED,
         (_manual("2.4-8"), _vendor_urdf("fairino10_v6.urdf"))),
    _ref("fr16", "FR16", (180, 520, 400, 159, 114, 106), PUBLISHED,
         (_manual("2.4-9"), _vendor_urdf("fairino16_v6.urdf"))),
    _ref("fr20", "FR20", (215, 1000, 716, 166, 138, 120), MEASURED,
         ("Fitted to an FR20's own GetForwardKin over 63 joint sets: "
          "0.00003 mm RMS (fws/model.py)", _manual("2.4-10"),
          _vendor_urdf("fairino20_v6.urdf")),
         ("The URDF says 166.01 for d4. The controller's own answers fit "
          "166, as the manual prints.",)),
    _ref("fr30", "FR30", (215, 700, 536, 166, 138, 120), PUBLISHED,
         (_manual("2.4-11"), _vendor_urdf("fairino30_v6.urdf")),
         ("The URDF says 166.01 for d4.",
          "Open question: these lengths give a2 + a3 + d5 = 1374 mm, and "
          "the catalogue reach is 1403 mm. On every other model that sum "
          "is the catalogue reach exactly. Not resolved; an FR30 "
          "controller's GetForwardKin would settle it.")),
)}

_LENGTH_NAMES = ("d1", "a2", "a3", "d4", "d5", "d6")


def reference_arm(aid: str) -> model_mod.Arm | None:
    """The chain for a model id, or None when the model is unknown.

    The measured chain for the two arms this project runs; the vendor's
    published lengths, marked as not measured, for every other. Never
    registered in fws.model.ARMS."""
    r = REFERENCE.get(aid)
    if r is None:
        return None
    built_in = model_mod.BUILT_IN.get(aid)
    if built_in is not None:
        return built_in
    d1, a2, a3, d4, d5, d6 = r.lengths_mm
    spec = arms.SPECS.get(aid)
    return model_mod.Arm(
        aid, model_mod.chain_from_lengths(d1, a2, a3, d4, d5),
        (0.0, 0.0, d6), spec.reach_mm if spec else a2 + a3 + d5,
        provenance=f"trust: {r.trust}. Sources: " + "; ".join(r.sources),
        measured=False)


def _reach_check(r: Reference) -> dict[str, Any] | None:
    spec = arms.SPECS.get(r.id)
    if spec is None:
        return None
    _, a2, a3, _, d5, _ = r.lengths_mm
    return {"a2_a3_d5_mm": a2 + a3 + d5,
            "catalogue_reach_mm": float(spec.reach_mm),
            "agrees": a2 + a3 + d5 == float(spec.reach_mm)}


def dh_rows(r: Reference) -> list[dict[str, Any]]:
    """The manual's table: one row per joint, a and d in millimetres."""
    d1, a2, a3, d4, d5, d6 = r.lengths_mm
    a = (0.0, -a2, -a3, 0.0, 0.0, 0.0)
    d = (d1, 0.0, 0.0, d4, d5, d6)
    return [{"joint": i + 1, "a_mm": a[i], "d_mm": d[i],
             "alpha_rad": ALPHA[i]} for i in range(6)]


def describe(aid: str) -> dict[str, Any] | None:
    """Everything known about one model, for the API and the data file."""
    r = REFERENCE.get(aid)
    if r is None:
        return None
    spec = arms.SPECS.get(aid)
    return {
        "arm": r.id,
        "label": r.label,
        "spec": spec.as_dict() if spec else None,
        "spec_source": arms.SOURCE if spec else None,
        "kinematics": {
            "trust": r.trust,
            "trust_meaning": TRUST_LEVELS[r.trust],
            "lengths_mm": dict(zip(_LENGTH_NAMES, r.lengths_mm, strict=True)),
            "dh": dh_rows(r),
            "sources": list(r.sources),
            "notes": list(r.notes),
            "conflicts": [c.as_dict() for c in r.conflicts],
            "reach_check": _reach_check(r),
        },
        "urdf": f"/api/v1/arms/{r.id}/urdf",
    }


def summary() -> list[dict[str, Any]]:
    """One line per model, by size then variant: what GET /arms lists."""
    def order(r: Reference) -> tuple[int, str]:
        size, _, variant = r.id[2:].partition("-")
        return (int(size), variant)
    return [{"arm": r.id, "label": r.label, "trust": r.trust,
             "lengths_mm": dict(zip(_LENGTH_NAMES, r.lengths_mm,
                                    strict=True)),
             "detail": f"/api/v1/arms/{r.id}",
             "urdf": f"/api/v1/arms/{r.id}/urdf"}
            for r in sorted(REFERENCE.values(), key=order)]


def urdf(aid: str, visuals: str = "primitives",
         name: str | None = None, dynamics: str = "none") -> str:
    """A URDF for a model id, made without a robot.

    Limits and speeds are the catalogue's where the model is catalogued, a
    full turn where it is not. `dynamics="published"` adds the inertials
    and effort limits from fws.arm_dynamics; ValueError, with the reason,
    for a model that has none fit to write. KeyError for an unknown model."""
    arm = reference_arm(aid)
    if arm is None:
        raise KeyError(f"no published geometry for {aid}; known: "
                       + ", ".join(sorted(REFERENCE)))
    if dynamics not in ("none", "published"):
        raise ValueError("dynamics must be 'none' or 'published'")
    inertials = None
    if dynamics == "published":
        from . import arm_dynamics  # it imports this module
        inertials = arm_dynamics.for_urdf(aid)
    spec = arms.SPECS.get(aid)
    return model_mod.urdf(
        name=name or aid, visuals=visuals, arm=arm,
        soft_limits=list(spec.joint_range_deg) if spec else None,
        joint_speed_deg_s=spec.joint_speed_deg_s if spec else None,
        limits_from=CATALOGUE_LIMITS if spec else NO_LIMITS,
        inertials=inertials)
