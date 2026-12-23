"""Every arm kin.js says has a body ships one the viewer can draw."""
import json
import re
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "fws_console" / "web"
LINKS = ["base_link"] + [f"j{i}_Link" for i in range(1, 7)]


def meshed_ids():
    src = (WEB / "js" / "kin.js").read_text()
    block = re.search(r"export const MESHED = new Set\(\[(.*?)\]\)", src, re.S)
    assert block, "kin.js must declare MESHED"
    return re.findall(r"'([a-z0-9-]+)'", block.group(1))


def test_every_meshed_arm_has_a_file_with_seven_links():
    ids = meshed_ids()
    assert {"fr5", "fr20", "fr10", "fr30"} <= set(ids)
    for aid in ids:
        data = json.loads((WEB / "models" / f"{aid}.json").read_text())
        assert set(LINKS) <= set(data), aid
        for name in LINKS:
            v, f = data[name]["v"], data[name]["f"]
            assert v and f, (aid, name)
            assert all(len(p) == 3 for p in v), (aid, name)
            ok = all(len(t) == 3 and min(t) >= 0 and max(t) < len(v) for t in f)
            assert ok, (aid, name)
            # Accent faces (the joint-cap rings) come last, from face k on.
            if "k" in data[name]:
                assert 0 < data[name]["k"] < len(f), (aid, name)
                assert len(data[name]["a"]) == 3 and "c" in data[name], (aid, name)


def test_every_arm_has_its_six_joint_cap_rings():
    """One ring a joint: the shoulder's top and side, the elbow, the forearm's
    end and the two wrists. A rebuild that loses one shows here."""
    for aid in meshed_ids():
        data = json.loads((WEB / "models" / f"{aid}.json").read_text())
        ring_faces = sum(len(m["f"]) - m["k"] for name, m in data.items()
                         if "k" in m and name != "j6_Link")
        per_ring = 40 * 10 * 2          # ring_mesh: 40 segments, 10 strips
        assert ring_faces == 6 * per_ring, (aid, ring_faces)
        # The last link's accent is the metal tool flange, not a ring.
        assert "k" in data["j6_Link"], aid


def test_no_model_file_without_an_entry():
    files = {p.stem for p in (WEB / "models").glob("*.json")}
    assert files == set(meshed_ids())


def test_notice_names_the_mesh_source():
    notice = (WEB.parent.parent / "NOTICE").read_text()
    assert "fairino_gazebo" in notice and "4dd54d3" in notice
