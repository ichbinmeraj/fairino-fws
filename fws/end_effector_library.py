"""A library of end effectors people put on FAIRINO arms, from data sheets.

Picking an entry fills an end effector record (fws/end_effectors.py) with
what the maker's data sheet says: mass, centre of gravity, tool point and a
shape. It saves typing; it does not replace looking at the tool.

HOW TO READ AN ENTRY. Every number names the document it was read from
(`sources`, by key). A value that no document gave is `None` and listed in
`not_in_data_sheet`: the record cannot be saved until a person gives it.
Nothing here is filled in from memory or guessed.

WHAT WAS AND WAS NOT CHECKED. The numbers were read on 23 Dec 2026 from the
text extracted from each document, not compared with the printed page by
eye, and none was measured on a tool. Check mass and centre of gravity
against your own data sheet, or weigh the tool, before the first mount on a
real arm.

MASS IS THE TOOL ALONE unless `mass_includes` says more. A flange adapter,
a quick changer, fingers, suction cups, hoses and the part being carried
all add to it, and the payload sent to the controller must be the total.

CENTRE OF GRAVITY AND TOOL POINT are from the tool's own mounting face,
along the tool's axis (z). The makers show their axes only in a figure, so
x and y depend on how the tool is turned on the flange; where the data
sheet gives x or y other than 0, the entry says so.

THE SHAPE IS DERIVED, not from a data sheet: one capsule that encloses the
maker's outer dimensions whichever way the tool is turned about the flange
axis. It is larger than the tool. Replace it with boxes and capsules that
fit once the tool is on the arm.

`fairino_gripper` is the pair of numbers the controller's own gripper
commands take for this make (SetGripperConfig company and device), where
FAIRINO's SDK manual lists the make. It says the controller has a driver
for the family; it is not a test of this model.
"""
from __future__ import annotations

import math
from typing import Any

READ_ON = "2026-12-23"
HOW_READ = ("read from the text extracted from the document on "
            f"{READ_ON}; not compared with the printed page by eye, and "
            "not measured on a tool")

SOURCES: dict[str, dict[str, str]] = {
    "fairino-accessories": {
        "title": "FAIRINO Accessories Ecosystem (PDF)",
        "url": "https://fairino-doc-de.readthedocs.io/latest/_downloads/"
               "b8fd15d7a4823ab1118491fb2aed476a/"
               "FAIRINO%20Accessories%20Ecosystem.pdf",
    },
    "fairino-sdk-peripherals": {
        "title": "FAIRINO Python SDK manual 3.9.4, robot peripherals "
                 "(SetGripperConfig company and device numbers)",
        "url": "https://fairino-doc-de.readthedocs.io/3.9.4/_sources/"
               "SDKManual/PythonRobotPeripherals.rst.txt",
    },
    "dh-pge": {
        "title": "DH-Robotics PGE series catalogue EN 2307, p. 18 "
                 "(distributor's copy)",
        "url": "https://cdn.robotshop.com/rbm/"
               "fa7958c3-1c24-4759-ab50-8fbc7f818297/8/"
               "8defec2c-d210-4af8-b5f0-b379daeee77f/"
               "f1a386df_pge-series-servo-electric-gripper_dh-robotics_"
               "en2307.pdf",
    },
    "dh-catalogue": {
        "title": "DH-Robotics servo electric gripper catalogue EN 2407, "
                 "pp. 72-73 and 78 (distributor's copy)",
        "url": "https://cdn.robotshop.com/rbm/"
               "fa7958c3-1c24-4759-ab50-8fbc7f818297/0/"
               "0ac975f2-c501-4e67-bf43-cb6ef6f72704/"
               "593788a6_servo-electric-gripper_dh-robotics_en.2407.pdf",
    },
    "onrobot-rg2": {
        "title": "OnRobot RG2 data sheet v1.8",
        "url": "https://onrobot.com/storage/datasheets/rg2/"
               "datasheet_rg2_v1.8_en.pdf",
    },
    "onrobot-rg6": {
        "title": "OnRobot RG6 data sheet v2.0",
        "url": "https://onrobot.com/storage/datasheets/rg6/"
               "datasheet_rg6_v2.0_en.pdf",
    },
    "onrobot-2fg7": {
        "title": "OnRobot 2FG7 data sheet v2.0",
        "url": "https://onrobot.com/storage/datasheets/2fg7/"
               "datasheet_2fg7_v2.0_en.pdf",
    },
    "onrobot-vg10": {
        "title": "OnRobot VG10 data sheet v2.6",
        "url": "https://onrobot.com/storage/datasheets/vg10/"
               "datasheet_vg10_v2.6_en.pdf",
    },
    "onrobot-vgc10": {
        "title": "OnRobot VGC10 data sheet v1.7",
        "url": "https://onrobot.com/storage/datasheets/vgc10/"
               "datasheet_vgc10_v1.7_en.pdf",
    },
    "onrobot-sander": {
        "title": "OnRobot Sander data sheet v1.5",
        "url": "https://onrobot.com/storage/datasheets/sander/"
               "datasheet_sander_v1.5_en.pdf",
    },
    "onrobot-hex": {
        "title": "OnRobot HEX-E/H QC data sheet v1.5",
        "url": "https://onrobot.com/storage/datasheets/hex/"
               "datasheet_hex-e_h_qc_v1.5_en.pdf",
    },
    "onrobot-manual-1.05": {
        "title": "OnRobot User Manual for UR Robots v1.05, section 7.3 "
                 "(TCP and centre of gravity, single devices without "
                 "mounting), pp. 194-195 (third-party copy)",
        "url": "https://www.manualslib.com/manual/2937874/"
               "Onrobot-Vgc10.html?page=194",
    },
    "onrobot-hex-manual": {
        "title": "OnRobot User Manual for UR Robots, HEX-E/H QC, v1.17.0, "
                 "section 8.3 (third-party copy)",
        "url": "https://media.ecosphere-solutions.de/instructions/de/"
               "onrobot/HEX/"
               "User_Manual_For_UR_Robots_HEX-E_H_QC_v1.17.0_EN.pdf",
    },
    "robotiq-2f-2021": {
        "title": "Robotiq 2F-85 & 2F-140 instruction manual, 2021-06-23, "
                 "p. 82 (centre of mass and tool centre point)",
        "url": "https://blog.robotiq.com/hubfs/support-files/"
               "2F-85_2F-140_General_PDF_20210623.pdf",
    },
    "robotiq-hand-e": {
        "title": "Robotiq Hand-E instruction manual for Universal Robots, "
                 "2020-05-28, table 5-1, p. 108",
        "url": "https://assets.robotiq.com/website-assets/"
               "support_documents/document/"
               "Hand-E_Manual_UniversalRobots_PDF_20200528.pdf",
    },
    "robotiq-epick": {
        "title": "Robotiq EPick instruction manual for e-Series, "
                 "2021-07-09, table 6-4, p. 85",
        "url": "https://blog.robotiq.com/hubfs/support-files/"
               "EPick_Instruction_Manual_e-Series_PDF_20210709.pdf",
    },
    "schunk-egp-c-40": {
        "title": "SCHUNK Co-act EGP-C 40-N-N-URID product page "
                 "(id 1326455)",
        "url": "https://schunk.com/de/en/gripping-systems/parallel-gripper/"
               "co-act-egp-c/co-act-egp-c-40-n-n-urid/p/"
               "000000000001326455",
    },
    "schmalz-ecbpi": {
        "title": "Schmalz ECBPi vacuum generator data sheet, pp. 1-4 "
                 "(ECBPi 12 24V-DC M12-8, part 10.03.01.00314)",
        "url": "https://pimmedia.schmalz.com/MAM_Library/Dokumente/"
               "Datenblatt_Produktfamilie/0_/054/05463/"
               "Datasheet_Vacuum%20Generators%20ECBPi_en-EN.pdf",
    },
}


def _enclosing(length: float, across_a: float, across_b: float | None = None
               ) -> list[dict[str, Any]]:
    """One capsule along the flange axis around a body `length` long and
    `across_a` by `across_b` (or `across_a` in diameter) across."""
    radius = (across_a / 2.0 if across_b is None
              else math.hypot(across_a, across_b) / 2.0)
    return [{"type": "capsule", "a": [0.0, 0.0, 0.0],
             "b": [0.0, 0.0, float(length)],
             "radius": float(math.ceil(radius)),
             "label": "encloses the data sheet's outer dimensions"}]


def _entry(id_: str, vendor: str, name: str, kind: str, *, mass_kg: float,
           mass_source: str, mass_includes: str, envelope_mm: str,
           envelope_source: str, shape: list[dict[str, Any]],
           shape_note: str, drive: str, drive_source: str | None = None,
           cog_mm: list[float] | None = None, cog_source: str | None = None,
           tcp_mm: list[float] | None = None, tcp_source: str | None = None,
           tcp_note: str = "", fairino_gripper: dict[str, Any] | None = None,
           force_sensor: bool = False, notes: tuple[str, ...] = ()
           ) -> dict[str, Any]:
    missing = [label for label, v in (
        ("centre of gravity", cog_mm), ("tool point", tcp_mm)) if v is None]
    used = [s for s in (mass_source, cog_source, tcp_source, envelope_source,
                        drive_source) if s]
    return {
        "id": id_, "vendor": vendor, "name": name, "kind": kind,
        "mass_kg": {"value": mass_kg, "source": mass_source,
                    "includes": mass_includes},
        "cog_mm": {"value": cog_mm, "source": cog_source},
        "tcp_mm": {"value": tcp_mm, "source": tcp_source, "note": tcp_note},
        "envelope_mm": {"value": envelope_mm, "source": envelope_source},
        "shape": {"value": shape, "source": None,
                  "note": "derived from the outer dimensions, not from a "
                          "data sheet. " + shape_note},
        "drive": {"value": drive, "source": drive_source or mass_source},
        "fairino_gripper": fairino_gripper,
        "is_force_sensor": force_sensor,
        "not_in_data_sheet": missing,
        "notes": list(notes),
        "sources": {k: SOURCES[k] for k in dict.fromkeys(used)},
        "how_read": HOW_READ,
    }


_AXIS_ASSUMED = ("Which of the outer dimensions lies along the flange axis "
                 "is not stated in the text that was read: the longest was "
                 "taken, and the capsule is wide enough for the other two "
                 "at any turn.")
_ROUND = "Encloses the body at any turn about the flange axis."
_NO_ADAPTER = "the tool alone; no flange adapter"
_ONROBOT_NO_QC = ("the tool alone; OnRobot's quick changer and a flange "
                  "adapter are not included")
_ONROBOT_DRIVE = ("RS-485 (Modbus RTU) on the quick changer's M8 "
                  "connector, or Modbus TCP through an OnRobot Compute Box")
_ROBOTIQ_DRIVE = "RS-485 (Modbus RTU), 115200 baud, device id 9"
_DH_DRIVE = "RS-485 (Modbus RTU) and digital I/O"
_GRIPPER_DRIVER_NOTE = (
    "FAIRINO's SDK manual lists this make for the controller's own gripper "
    "commands; that the driver works with this model was not tested here")

LIBRARY: tuple[dict[str, Any], ...] = (
    # ------------------------------------------------------------ FAIRINO
    _entry("fairino-fr-6f-75mm", "FAIRINO", "FR-6F-75MM force/torque sensor",
           "force_sensor", mass_kg=0.200, mass_source="fairino-accessories",
           mass_includes="what the mass includes is not stated",
           envelope_mm="diameter 75 x 30.5", tcp_mm=[0.0, 0.0, 30.5],
           tcp_source="fairino-accessories",
           tcp_note="the sensor's height: the face the tool bolts to",
           envelope_source="fairino-accessories",
           shape=_enclosing(30.5, 75.0), shape_note=_ROUND,
           drive="RS-485 or industrial Ethernet", force_sensor=True,
           notes=("ranges on the same page: Fx, Fy 100 N, Fz 200 N, "
                  "Mx, My, Mz 5 Nm",
                  "a sensor is not a tool: the tool below it needs its own "
                  "mass, centre of gravity and tool point added")),
    _entry("jodell-epg40-050", "Jodell", "EPG40-050 electric gripper",
           "gripper", mass_kg=0.36, mass_source="fairino-accessories",
           mass_includes=_NO_ADAPTER, envelope_mm="40 x 24 x 87",
           envelope_source="fairino-accessories",
           shape=_enclosing(87.0, 40.0, 24.0), shape_note=_AXIS_ASSUMED,
           drive="RS-485 (Modbus RTU) and digital I/O",
           notes=("listed in FAIRINO's accessories catalogue",
                  "stroke 0-40 mm, grip force 2-50 N on the same page",
                  "one distributor's page gives 0.4 kg; Jodell's own data "
                  "sheet was not reached")),
    _entry("jodell-rg75-300", "Jodell", "RG75-300 electric gripper",
           "gripper", mass_kg=1.5, mass_source="fairino-accessories",
           mass_includes=_NO_ADAPTER, envelope_mm="131.5 x 100 x 75",
           envelope_source="fairino-accessories",
           shape=_enclosing(131.5, 100.0, 75.0), shape_note=_AXIS_ASSUMED,
           drive="RS-485 (Modbus RTU)",
           notes=("listed in FAIRINO's accessories catalogue",
                  "stroke 0-75 mm, grip force 40-300 N on the same page")),
    # -------------------------------------------------------- DH-Robotics
    _entry("dh-pge-15-26", "DH-Robotics", "PGE-15-26 electric gripper",
           "gripper", mass_kg=0.33, mass_source="dh-pge",
           mass_includes=_NO_ADAPTER, envelope_mm="86.5 x 55 x 26",
           envelope_source="dh-pge",
           shape=_enclosing(86.5, 55.0, 26.0), shape_note=_AXIS_ASSUMED,
           drive=_DH_DRIVE,
           fairino_gripper={"company": 4, "company_name": "Dahuan",
                            "device": None,
                            "source": "fairino-sdk-peripherals",
                            "note": "the manual names device 0 as the "
                                    "PGI-140; no number is given for this "
                                    "model"},
           notes=("stroke 26 mm, 6-15 N per jaw",)),
    _entry("dh-pgc-140-50", "DH-Robotics", "PGC-140-50 electric gripper",
           "gripper", mass_kg=1.0, mass_source="dh-catalogue",
           mass_includes=_NO_ADAPTER, envelope_mm="138.5 x 75 x 75",
           envelope_source="dh-catalogue",
           shape=_enclosing(138.5, 75.0, 75.0), shape_note=_AXIS_ASSUMED,
           drive=_DH_DRIVE,
           fairino_gripper={"company": 4, "company_name": "Dahuan",
                            "device": None,
                            "source": "fairino-sdk-peripherals",
                            "note": "the manual names device 0 as the "
                                    "PGI-140; no number is given for this "
                                    "model"},
           notes=("stroke 50 mm, 40-140 N",)),
    _entry("dh-ag-160-95", "DH-Robotics", "AG-160-95 (AG-95) adaptive "
           "gripper", "gripper", mass_kg=1.0, mass_source="dh-catalogue",
           mass_includes=_NO_ADAPTER, envelope_mm="184.6 x 162.3 x 67",
           envelope_source="dh-catalogue",
           shape=_enclosing(184.6, 162.3, 67.0), shape_note=_AXIS_ASSUMED,
           drive=_DH_DRIVE,
           fairino_gripper={"company": 4, "company_name": "Dahuan",
                            "device": None,
                            "source": "fairino-sdk-peripherals",
                            "note": "the manual names device 0 as the "
                                    "PGI-140; no number is given for this "
                                    "model"},
           notes=("stroke 95 mm, 45-160 N",)),
    # ------------------------------------------------------------ OnRobot
    _entry("onrobot-rg2", "OnRobot", "RG2 gripper", "gripper",
           mass_kg=0.78, mass_source="onrobot-rg2",
           mass_includes=_ONROBOT_NO_QC,
           cog_mm=[0.0, 0.0, 64.0], cog_source="onrobot-manual-1.05",
           tcp_mm=[0.0, 0.0, 200.0], tcp_source="onrobot-manual-1.05",
           tcp_note="mounted at 0 degrees",
           envelope_mm="213 x 149 x 36", envelope_source="onrobot-rg2",
           shape=_enclosing(213.0, 149.0, 36.0), shape_note=_AXIS_ASSUMED,
           drive=_ONROBOT_DRIVE,
           notes=("stroke 0-110 mm, 3-40 N",)),
    _entry("onrobot-rg6", "OnRobot", "RG6 gripper", "gripper",
           mass_kg=1.25, mass_source="onrobot-rg6",
           mass_includes=_ONROBOT_NO_QC,
           cog_mm=[0.0, 0.0, 90.0], cog_source="onrobot-manual-1.05",
           tcp_mm=[0.0, 0.0, 250.0], tcp_source="onrobot-manual-1.05",
           tcp_note="mounted at 0 degrees",
           envelope_mm="262 x 212 x 42", envelope_source="onrobot-rg6",
           shape=_enclosing(262.0, 212.0, 42.0), shape_note=_AXIS_ASSUMED,
           drive=_ONROBOT_DRIVE,
           notes=("stroke 0-160 mm, 25-120 N",)),
    _entry("onrobot-2fg7", "OnRobot", "2FG7 parallel gripper", "gripper",
           mass_kg=1.1, mass_source="onrobot-2fg7",
           mass_includes=_ONROBOT_NO_QC,
           envelope_mm="144 x 90 x 71", envelope_source="onrobot-2fg7",
           shape=_enclosing(144.0, 90.0, 71.0), shape_note=_AXIS_ASSUMED,
           drive=_ONROBOT_DRIVE,
           notes=("stroke 38 mm, 20-140 N",)),
    _entry("onrobot-vg10", "OnRobot", "VG10 vacuum gripper", "vacuum",
           mass_kg=1.62, mass_source="onrobot-vg10",
           mass_includes=_ONROBOT_NO_QC,
           cog_mm=[15.0, 0.0, 54.0], cog_source="onrobot-manual-1.05",
           tcp_mm=[0.0, 0.0, 105.0], tcp_source="onrobot-manual-1.05",
           tcp_note="arms folded back",
           envelope_mm="105 x 146 x 146 folded, 105 x 390 x 390 unfolded",
           envelope_source="onrobot-vg10",
           shape=_enclosing(105.0, 146.0, 146.0),
           shape_note="For the arms FOLDED. With the arms out the tool is "
                      "390 mm across: widen the shape before relying on it.",
           drive=_ONROBOT_DRIVE,
           notes=("the centre of gravity is 15 mm off the axis in x: which "
                  "way that is on the flange depends on how the gripper is "
                  "turned",)),
    _entry("onrobot-vgc10", "OnRobot", "VGC10 vacuum gripper", "vacuum",
           mass_kg=0.814, mass_source="onrobot-vgc10",
           mass_includes=_ONROBOT_NO_QC + "; no attachments",
           cog_mm=[-1.0, -1.0, 37.0], cog_source="onrobot-manual-1.05",
           envelope_mm="101 x 100 x 100", envelope_source="onrobot-vgc10",
           shape=_enclosing(101.0, 100.0, 100.0), shape_note=_ROUND,
           drive=_ONROBOT_DRIVE,
           tcp_note="the manual text that was read gave 7 mm for a body "
                    "101 mm tall, which does not fit; left out until "
                    "someone reads the page",
           notes=("the tool point depends on the cups fitted",)),
    _entry("onrobot-sander", "OnRobot", "Sander", "sander",
           mass_kg=1.2, mass_source="onrobot-sander",
           mass_includes="with the sanding pad (0.1 kg); OnRobot's quick "
                         "changer and a flange adapter are not included",
           envelope_mm="87 x 123 x 255 (v2), 87 x 123 x 214 (v1)",
           envelope_source="onrobot-sander",
           shape=_enclosing(255.0, 123.0, 87.0), shape_note=_AXIS_ASSUMED,
           drive="through an OnRobot Compute Box; tool connector 24 V, "
                 "its own 36 V supply (v2) or 30 V (v1)",
           notes=("pad diameter 127 mm, 1,000-10,000 rpm",
                  "the tool point is the pad face: teach it, it is not in "
                  "the data sheet")),
    _entry("onrobot-hex-e-qc", "OnRobot", "HEX-E QC force/torque sensor",
           "force_sensor", mass_kg=0.347, mass_source="onrobot-hex",
           mass_includes="with its built-in adapter plates",
           cog_mm=[0.0, 5.0, 20.0], cog_source="onrobot-hex-manual",
           tcp_mm=[0.0, 0.0, 50.0], tcp_source="onrobot-hex-manual",
           envelope_mm="50 x 71 x 93 (height x width x length)",
           envelope_source="onrobot-hex",
           shape=_enclosing(50.0, 71.0, 93.0),
           shape_note="50 mm along the flange axis, as the data sheet "
                      "labels its height.",
           drive="Modbus TCP through an OnRobot Compute Box",
           force_sensor=True,
           notes=("ranges: 200 N, 10 Nm (Tx, Ty), 6.5 Nm (Tz)",
                  "the centre of gravity is 5 mm off the axis in y",
                  "the FAIRINO controller does not read this sensor "
                  "itself: its values come through the Compute Box",
                  "a sensor is not a tool: the tool below it needs its own "
                  "mass, centre of gravity and tool point added")),
    # ------------------------------------------------------------ Robotiq
    _entry("robotiq-2f-85", "Robotiq", "2F-85 adaptive gripper", "gripper",
           mass_kg=0.921, mass_source="robotiq-2f-2021",
           mass_includes="as in the manual's centre of mass table; its "
                         "specification table gives 0.925 kg with the "
                         "coupling and fingertips",
           cog_mm=[0.0, 0.0, 60.0], cog_source="robotiq-2f-2021",
           tcp_mm=[0.0, 0.0, 174.0], tcp_source="robotiq-2f-2021",
           envelope_mm="162.8 high, 148.6 wide at most",
           envelope_source="robotiq-2f-2021",
           shape=_enclosing(174.0, 148.6), shape_note=_ROUND,
           drive=_ROBOTIQ_DRIVE,
           fairino_gripper={"company": 1, "company_name": "Robotiq",
                            "device": 0,
                            "source": "fairino-sdk-peripherals",
                            "note": _GRIPPER_DRIVER_NOTE},
           notes=("stroke 85 mm, 20-235 N",)),
    _entry("robotiq-2f-140", "Robotiq", "2F-140 adaptive gripper", "gripper",
           mass_kg=1.013, mass_source="robotiq-2f-2021",
           mass_includes="as in the manual's centre of mass table; its "
                         "specification table gives 1.025 kg with the "
                         "coupling and fingertips",
           cog_mm=[0.0, 0.0, 75.5], cog_source="robotiq-2f-2021",
           tcp_mm=[0.0, 0.0, 244.0], tcp_source="robotiq-2f-2021",
           envelope_mm="232.8 high, 202.1 wide at most",
           envelope_source="robotiq-2f-2021",
           shape=_enclosing(244.0, 202.1), shape_note=_ROUND,
           drive=_ROBOTIQ_DRIVE,
           fairino_gripper={"company": 1, "company_name": "Robotiq",
                            "device": None,
                            "source": "fairino-sdk-peripherals",
                            "note": "the manual names device 0 as the "
                                    "2F-85 series; no number is given for "
                                    "the 2F-140"},
           notes=("stroke 140 mm, 10-125 N",)),
    _entry("robotiq-hand-e", "Robotiq", "Hand-E gripper", "gripper",
           mass_kg=1.07, mass_source="robotiq-hand-e",
           mass_includes="with its coupling",
           envelope_mm="diameter 75 x 112, 157 with fingertips",
           envelope_source="robotiq-hand-e",
           shape=_enclosing(157.0, 75.0), shape_note=_ROUND,
           drive=_ROBOTIQ_DRIVE,
           notes=("stroke 50 mm, 20-185 N",
                  "the manual gives the centre of mass only as a picture")),
    _entry("robotiq-epick", "Robotiq", "EPick vacuum gripper (no cups)",
           "vacuum", mass_kg=0.706, mass_source="robotiq-epick",
           mass_includes="with its coupling, without suction cups",
           cog_mm=[0.0, 0.0, 51.5], cog_source="robotiq-epick",
           tcp_mm=[0.0, 0.0, 113.0], tcp_source="robotiq-epick",
           envelope_mm="not in the text of the manual (drawing only)",
           envelope_source="robotiq-epick",
           shape=[], shape_note="No outer dimensions were read, so there "
                                "is no shape: draw one.",
           drive=_ROBOTIQ_DRIVE,
           notes=("with one cup the same table gives 0.741 kg, centre of "
                  "gravity z 55.2, tool point z 145.0; with four cups "
                  "1.341 kg, z 92.0, tool point z 196.0",)),
    # ------------------------------------------------------------- SCHUNK
    _entry("schunk-co-act-egp-c-40", "SCHUNK", "Co-act EGP-C 40 gripper",
           "gripper", mass_kg=0.59, mass_source="schunk-egp-c-40",
           mass_includes="what the mass includes is not stated; this is "
                         "the variant with a flange for UR arms",
           envelope_mm="93.8 x 90.2 x 123.0 (x, y, z)",
           envelope_source="schunk-egp-c-40",
           shape=_enclosing(123.0, 93.8, 90.2), shape_note=_ROUND,
           drive="digital I/O: 2 inputs, 2 outputs",
           notes=("stroke 6 mm per jaw, 35-140 N",
                  "fingers up to 50 mm long are extra: add them to the "
                  "shape and the tool point")),
    # ------------------------------------------------------------ Schmalz
    _entry("schmalz-ecbpi-12", "Schmalz", "ECBPi 12 cobot vacuum pump",
           "vacuum", mass_kg=0.775, mass_source="schmalz-ecbpi",
           mass_includes="what the mass includes is not stated; no "
                         "suction cups or gripper below it",
           envelope_mm="151.5, 76 and 88.6 in the data sheet's table "
                       "(columns D, D2, L; what each measures is in a "
                       "drawing that was not read)",
           envelope_source="schmalz-ecbpi",
           shape=_enclosing(151.5, 88.6), shape_note=_AXIS_ASSUMED,
           drive="M12 8-pin; IO-Link",
           notes=("12 l/min, 24 V",
                  "the tool point depends on the cups or the gripper "
                  "fitted below")),
)

BY_ID: dict[str, dict[str, Any]] = {e["id"]: e for e in LIBRARY}

#: The makes FAIRINO's SDK manual lists for the controller's own gripper
#: commands, as SetGripperConfig(company, device).
FAIRINO_GRIPPER_COMPANIES = {
    "source": SOURCES["fairino-sdk-peripherals"],
    "companies": [
        {"company": 1, "name": "Robotiq", "devices": {"0": "2F-85 series"}},
        {"company": 2, "name": "Huiling",
         "devices": {"0": "NK series", "1": "Z-EFG-100"}},
        {"company": 3, "name": "Tianji", "devices": {"0": "TEG-110"}},
        {"company": 4, "name": "Dahuan", "devices": {"0": "PGI-140"}},
        {"company": 5, "name": "Zhixing", "devices": {"0": "CTPM2F20"}},
    ],
    "note": "read from the manual's text; the gateway's own gripper "
            "commands are documented, not measured, on any robot software",
}


def summary() -> list[dict[str, Any]]:
    """One line per entry, for a pick list."""
    return [{"id": e["id"], "vendor": e["vendor"], "name": e["name"],
             "kind": e["kind"], "mass_kg": e["mass_kg"]["value"],
             "not_in_data_sheet": e["not_in_data_sheet"]}
            for e in LIBRARY]
