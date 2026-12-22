"""Write docs/data/fairino-arms.json and the tables in docs/arms.md.

    python tools/gen_arm_data.py            # rewrite both
    python tools/gen_arm_data.py --check    # exit 1 if either is stale

The data file is for projects that do not run the gateway or are not written
in Python: a ROS 2 description package, a simulator, a reach study. It holds
what FWS knows about each FR arm's geometry and dynamics, and nothing about
any one site.

Everything is read from fws/arms.py, fws/arm_reference.py and
fws/arm_dynamics.py, so the file and the page cannot drift from what the
gateway serves at GET /api/v1/arms.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fws import arm_dynamics as dyn  # noqa: E402
from fws import arm_reference as ref  # noqa: E402
from fws import arms  # noqa: E402

OUT = ROOT / "docs" / "data" / "fairino-arms.json"
PAGE = ROOT / "docs" / "arms.md"
#: Raised when a key is renamed or removed, never for an added key.
SCHEMA = 1
#: The day the sources were last read against this file.
REVIEWED = "2026-12-22"

MARKS = {
    "models": ("<!-- arms-models:begin (tools/gen_arm_data.py) -->",
               "<!-- arms-models:end -->"),
    "lengths": ("<!-- arms-lengths:begin (tools/gen_arm_data.py) -->",
                "<!-- arms-lengths:end -->"),
    "open": ("<!-- arms-open:begin (tools/gen_arm_data.py) -->",
             "<!-- arms-open:end -->"),
    "masses": ("<!-- arms-masses:begin (tools/gen_arm_data.py) -->",
               "<!-- arms-masses:end -->"),
    "frames": ("<!-- arms-frames:begin (tools/gen_arm_data.py) -->",
               "<!-- arms-frames:end -->"),
    "effort": ("<!-- arms-effort:begin (tools/gen_arm_data.py) -->",
               "<!-- arms-effort:end -->"),
    "dynamics-open": (
        "<!-- arms-dynamics-open:begin (tools/gen_arm_data.py) -->",
        "<!-- arms-dynamics-open:end -->"),
}
#: The arm whose numbers illustrate the two frames on the page.
EXAMPLE = "fr5"


def _arm(aid: str) -> dict[str, Any]:
    d = ref.describe(aid)
    assert d is not None
    d["dynamics"] = dyn.describe(aid)
    d["urdf"] = f"fws --urdf {aid}"
    return d


def build() -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "about": "Geometry and dynamics of FAIRINO FR collaborative robots "
                 "as known to fairino-fws: the six Denavit-Hartenberg "
                 "lengths per model, each link's mass, centre of mass and "
                 "inertia tensor, the catalogue numbers, where each comes "
                 "from and how far to trust it. Evidence, not a "
                 "specification: check it on your own arm.",
        "source": "https://github.com/ichbinmeraj/fairino-fws",
        "licence": "Apache-2.0",
        "reviewed": REVIEWED,
        "units": {"lengths": "mm", "alpha": "rad", "joint_range": "deg",
                  "joint_speed": "deg/s", "payload": "kg", "mass": "kg",
                  "centre_of_mass": "mm", "inertia": "kg m^2",
                  "effort": "N m"},
        "convention": {
            "dh": "standard (distal) Denavit-Hartenberg: one transform per "
                  "joint, Rz(theta) Tz(d) Tx(a) Rx(alpha)",
            "theta": "the joint angle as the controller reports it, with no "
                     "offset",
            "base": "at the mounting face, z up",
            "flange": "the last frame: the flange face, z out of it",
            "alpha_rad": list(ref.ALPHA),
            "dynamics": dyn.FRAME_NOTE,
            "inertia_order": "ixx, ixy, ixz, iyy, iyz, izz, about the "
                             "link's centre of mass",
        },
        "trust_levels": dict(ref.TRUST_LEVELS),
        "arms": [_arm(row["arm"]) for row in ref.summary()],
    }


def text() -> str:
    return json.dumps(build(), indent=1, ensure_ascii=False) + "\n"


# -- the page's tables ---------------------------------------------------------

def _num(v: float) -> str:
    return f"{v:g}"


def models_table() -> str:
    rows = ["| Arm | Payload (rated / max) | Reach | Weight | Repeatability "
            "| J1 to J3 speed | Notes |",
            "|---|---|---|---|---|---|---|"]
    for row in ref.summary():
        s = arms.SPECS.get(row["arm"])
        if s is None:
            rows.append(f"| {row['label']} | not catalogued here | | | | | |")
            continue
        speeds = " / ".join(_num(v) for v in s.joint_speed_deg_s[:3])
        rows.append(
            f"| {s.label} | {_num(s.rated_payload_kg)} kg / "
            f"{_num(s.max_payload_kg)} kg | {_num(s.reach_mm)} mm "
            f"| {_num(s.weight_kg)} kg | ±{_num(s.repeatability_mm)} mm "
            f"| {speeds} °/s | {s.note} |")
    return "\n".join(rows)


def lengths_table() -> str:
    rows = ["| Arm | d1 | a2 | a3 | d4 | d5 | d6 | Trust |",
            "|---|---|---|---|---|---|---|---|"]
    for row in ref.summary():
        v = row["lengths_mm"]
        trust = row["trust"].replace("_", " ")
        if row["trust"] == ref.MEASURED:
            trust = f"**{trust}**"
        rows.append(f"| {row['label']} | " + " | ".join(
            _num(v[k]) for k in ("d1", "a2", "a3", "d4", "d5", "d6"))
            + f" | {trust} |")
    return "\n".join(rows)


def open_points() -> str:
    """Every note and conflict, per model: what a reader should know before
    relying on a row."""
    out = []
    for row in ref.summary():
        r = ref.REFERENCE[row["arm"]]
        items = [f"**{c.what}: {', '.join(_num(v) for v in c.taken)} taken, "
                 f"not {', '.join(_num(v) for v in c.other)}.** {c.why}"
                 for c in r.conflicts]
        items += list(r.notes)
        if items:
            out.append(f"**{r.label}**\n\n"
                       + "\n".join(f"- {i}" for i in items))
    return "\n\n".join(out)


def _vec(v) -> str:
    return "(" + ", ".join(_num(round(x, 2) + 0.0) for x in v) + ")"


def masses_table() -> str:
    rows = ["| Arm | Base | Link 1 | Link 2 | Link 3 | Link 4 | Link 5 "
            "| Link 6 | Links | With base | Catalogue weight | Difference "
            "| Trust |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in ref.summary():
        d = dyn.DYNAMICS.get(row["arm"])
        if d is None:
            continue
        t = dyn.totals(row["arm"])
        # From the number as printed in the row, so that a reader with a
        # calculator gets the same figure.
        total = round(t["with_base_kg"], 2)
        catalogue = t["catalogue_weight_kg"]
        if catalogue is None:
            weight, diff = "not catalogued", ""
        else:
            weight = _num(catalogue)
            diff = f"{(total - catalogue) / catalogue * 100:+.1f} %"
        rows.append(
            f"| {row['label']} | {_num(d.base.mass_kg)} | "
            + " | ".join(_num(k.mass_kg) for k in d.links)
            + f" | {_num(round(t['links_kg'], 2))} | {_num(total)} "
              f"| {weight} | {diff} | {d.trust} |")
    return "\n".join(rows)


def frames_table() -> str:
    """One arm's centres of mass, as printed and in the URDF link frame."""
    rows = ["| Link | As FAIRINO prints it | In the URDF link frame | Apart |",
            "|---|---|---|---|"]
    links = dyn.DYNAMICS[EXAMPLE].links
    for i, (k, p) in enumerate(zip(links, dyn.com_link_mm(EXAMPLE),
                                   strict=True)):
        apart = _num(round(math.dist(k.com_dh_mm, p), 1))
        rows.append(f"| {i + 1} | {_vec(k.com_dh_mm)} | {_vec(p)} "
                    f"| {apart} mm |")
    return "\n".join(rows)


def effort_table() -> str:
    rows = ["| Arm | J1 | J2 | J3 | J4 | J5 | J6 |",
            "|---|---|---|---|---|---|---|"]
    for row in ref.summary():
        d = dyn.DYNAMICS.get(row["arm"])
        if d is None:
            continue
        rows.append(f"| {row['label']} | "
                    + " | ".join(_num(v) for v in d.effort_nm) + " |")
    return "\n".join(rows)


def dynamics_open_points() -> str:
    out = []
    for row in ref.summary():
        d = dyn.DYNAMICS.get(row["arm"])
        if d is None:
            continue
        items = [f"**{c.what}: {', '.join(_num(v) for v in c.taken)} in the "
                 f"manual, {', '.join(_num(v) for v in c.other)} in "
                 f"FAIRINO's Gazebo URDF.** {c.why}"
                 for c in d.conflicts]
        items += list(d.notes)
        if items:
            out.append(f"**{row['label']}**\n\n"
                       + "\n".join(f"- {i}" for i in items))
    return "\n\n".join(out)


def render(page: str) -> str:
    for key, body in (("models", models_table()), ("lengths", lengths_table()),
                      ("open", open_points()), ("masses", masses_table()),
                      ("frames", frames_table()), ("effort", effort_table()),
                      ("dynamics-open", dynamics_open_points())):
        begin, end = MARKS[key]
        a, b = page.index(begin), page.index(end)
        page = page[:a] + begin + "\n" + body + "\n" + page[b:]
    return page


def main(argv: list[str]) -> int:
    new = text()
    page = PAGE.read_text()
    new_page = render(page)
    if "--check" in argv:
        stale = [p.relative_to(ROOT) for p, want in
                 ((OUT, new), (PAGE, new_page))
                 if not p.exists() or p.read_text() != want]
        if stale:
            print(", ".join(str(p) for p in stale)
                  + " stale: run python tools/gen_arm_data.py")
            return 1
        print("docs/data/fairino-arms.json and docs/arms.md are current")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(new)
    PAGE.write_text(new_page)
    print(f"wrote {OUT.relative_to(ROOT)} ({len(new)} bytes) and the tables "
          f"in {PAGE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
