"""Every Fairino FR arm this gateway may meet: the vendor's numbers per model.

WHY. The gateway and the console were built on an FR5 and an FR20, and the
FR5's numbers leaked into places that should have asked which arm this is
(the served URDF was always the FR5's). The FR range is one family -- six
joints, the same joint order and the same chain structure -- in sizes from
622 mm to 1903 mm reach and 3 kg to 30 kg payload, so almost everything can
be general if the per-model numbers live in one place.

WHAT. The published specification per model: rated and maximum payload,
reach, repeatability, weight, joint ranges and joint speeds, maximum TCP
speed. These are CATALOGUE numbers. They are used to label, to warn (a
payload above the rating, a target beyond reach) and to sanity-check what
the controller says -- never to override it. The controller's own soft
limits, kinematics and payload stay the authority.

SOURCE. The vendor's spec sheets as compiled by the Benelux distributor
(https://www.fairino.be/cobot-comparison), read 16 Dec 2026. Not checked
against Fairino's own datasheet PDFs; FR5 and FR20 reach and payload agree
with the values this project measured and with fws/cell.py.

MATCHING. A controller names its model in GetSoftwareVersion, e.g.
"FR20-V1-002(V6.0)". The arm id is the size number plus an optional
variant suffix (WML, WMS, C, MT). How the variants spell themselves there is
not confirmed [?]: an unrecognised suffix falls back to the plain size, and
the answer says so. A variant is never read as the plain size when its
suffix IS recognised: an FR5-C is a different arm from an FR5 (140 mm to the
shoulder, not 152 mm) and must not borrow its measured chain.

Stdlib only.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

SOURCE = "https://www.fairino.be/cobot-comparison (vendor specs, read 2026-12-16)"


@dataclass(frozen=True)
class ArmSpec:
    id: str
    label: str
    rated_payload_kg: float
    max_payload_kg: float
    reach_mm: float
    weight_kg: float
    repeatability_mm: float
    # (low, high) degrees per joint, J1..J6, as catalogued
    joint_range_deg: tuple[tuple[float, float], ...]
    # degrees per second per joint, J1..J6
    joint_speed_deg_s: tuple[float, ...]
    max_tcp_speed_m_s: float
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["joint_range_deg"] = [list(r) for r in self.joint_range_deg]
        d["joint_speed_deg_s"] = list(self.joint_speed_deg_s)
        return d


_SHOULDER = (-265.0, 85.0)
_WRIST1 = (-265.0, 85.0)


def _ranges(elbow: float, j6: float = 175.0) -> tuple[tuple[float, float], ...]:
    return ((-175.0, 175.0), _SHOULDER, (-elbow, elbow), _WRIST1,
            (-175.0, 175.0), (-j6, j6))


def _speeds(base: float, elbow: float) -> tuple[float, ...]:
    return (base, base, elbow, 180.0, 180.0, 180.0)


SPECS: dict[str, ArmSpec] = {s.id: s for s in (
    ArmSpec("fr3", "FR3", 3, 5, 622, 15, 0.02, _ranges(150),
            _speeds(180, 180), 1.0, "J6 optionally +-360 deg"),
    ArmSpec("fr3-wms", "FR3-WMS", 3, 3, 622, 10.5, 0.02, _ranges(150, 360),
            _speeds(150, 150), 1.0, "lightweight variant"),
    ArmSpec("fr3-wml", "FR3-WML", 3, 3, 922, 11.25, 0.05, _ranges(150, 360),
            _speeds(150, 150), 1.0, "lightweight long-reach variant"),
    ArmSpec("fr5", "FR5", 5, 7, 922, 22, 0.02, _ranges(160),
            _speeds(180, 180), 1.0, "J6 optionally +-360 deg"),
    ArmSpec("fr5-wml", "FR5-WML", 5, 5, 1900, 45, 0.1, _ranges(170, 360),
            _speeds(120, 180), 2.0, "long-reach variant"),
    ArmSpec("fr10", "FR10", 10, 14, 1400, 40, 0.05, _ranges(160),
            _speeds(120, 180), 1.5, "J6 optionally +-360 deg"),
    ArmSpec("fr16", "FR16", 16, 20, 1034, 40, 0.03, _ranges(160),
            _speeds(120, 180), 1.0, "J6 optionally +-360 deg"),
    ArmSpec("fr20", "FR20", 20, 25, 1854, 85, 0.1, _ranges(160),
            _speeds(120, 120), 2.0),
    ArmSpec("fr30", "FR30", 30, 35, 1403, 85, 0.1, _ranges(160),
            _speeds(120, 120), 2.0),
)}

#: Variants with geometry of their own. The catalogue above has a spec for
#: three of them; fws/arm_reference.py has published lengths for all.
VARIANTS = frozenset({"fr3-wms", "fr3-wml", "fr3-c", "fr3-mt", "fr5-c",
                      "fr5-wml"})

# The suffix must end the word: "FR5C-V1" and "FR5-C" are the compact arm,
# "FR5-Cobot" is not.
_ID_RE = re.compile(r"FR\s*-?(\d+)(?:\s*-?\s*(WML|WMS|MT|C)(?![A-Za-z]))?",
                    re.IGNORECASE)


def arm_id(model_string: str | None) -> str | None:
    """'FR20-V1-002(V6.0)' -> 'fr20'; 'FR3-WML...' -> 'fr3-wml';
    'FR5C-V1' -> 'fr5-c'.

    The plain size when the variant is unknown; None when the string names
    no FR arm at all."""
    m = _ID_RE.search(model_string or "")
    if not m:
        return None
    size = f"fr{int(m.group(1))}"
    if m.group(2):
        variant = f"{size}-{m.group(2).lower()}"
        if variant in SPECS or variant in VARIANTS:
            return variant
    return size


def spec_for(model_string: str | None) -> ArmSpec | None:
    """The catalogue entry for a controller's model string, or None."""
    aid = arm_id(model_string)
    return SPECS.get(aid) if aid else None


def describe(model_string: str | None) -> dict[str, Any]:
    """What the catalogue knows about this arm, for /robot and the console."""
    aid = arm_id(model_string)
    spec = SPECS.get(aid) if aid else None
    out: dict[str, Any] = {"model_string": model_string, "arm": aid,
                           "known": spec is not None, "source": SOURCE}
    if spec is not None:
        out["spec"] = spec.as_dict()
    elif aid:
        out["note"] = (f"{aid.upper()} is not in the catalogue. The gateway "
                       "still works; nothing is checked against a rating.")
    else:
        out["note"] = "the model string names no FR arm"
    return out


def catalogue() -> list[dict[str, Any]]:
    return [s.as_dict() for s in sorted(
        SPECS.values(), key=lambda s: (s.rated_payload_kg, s.reach_mm))]
