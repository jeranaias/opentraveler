"""A synthetic 3-level example product, made entirely in code: an "example cart" with a bonded
chassis, two axle sub-assemblies, a handle and a control box. Round, made-up dimensions;
boxes and cylinders for meshes. Used by the tests, the docs and the review UI's sample data.

    python -m mfgr.assembly.example OUT_DIR    # writes bom.csv, sequence.json, meshes/*.glb, shop.json
"""

from __future__ import annotations

import csv
import io
import json
import sys
from pathlib import Path

from mfgr.model import ShopConfig, WorkCenter

from . import mesh as M

ROOT = "EX-CART-100"
#: the cart's declared (weighed) mass, for the ASM-05 roll-up check
CART_MASS_KG = 15.75

#: (level, part number, description, qty, unit, kind, extra)
ROWS: list[tuple[int, str, str, float, str, str, dict]] = [
    (0, ROOT, "Example cart", 1, "ea", "assembly", {}),
    (1, "EX-CHS-200", "Chassis assembly", 1, "ea", "assembly", {}),
    (2, "EX-RAIL-201", "Side rail", 2, "ea", "part", {"mass_kg": 1.2, "unit_cost": 18.0, "lead_days": 5,
                                                     "tags": "structure"}),
    (2, "EX-XMB-202", "Cross member", 3, "ea", "part", {"mass_kg": 0.6, "unit_cost": 9.0, "lead_days": 5}),
    (2, "EX-DECK-203", "Deck panel", 1, "ea", "part", {"mass_kg": 2.4, "unit_cost": 40.0, "lead_days": 8,
                                                      "family": "routed_panel", "tags": "bonded"}),
    (2, "EX-ADH-901", "Structural adhesive", 40, "g", "consumable", {"consumable_basis": "weight", "unit": "g",
                                                                     "unit_cost": 0.08, "cure_min": 120,
                                                                     "supplier": "Example Supply"}),
    (2, "EX-SCR-902", "Screw M5 x 12", 12, "ea", "buy", {"mass_kg": 0.004, "unit_cost": 0.12, "torque_nm": 4,
                                                         "lead_days": 2}),
    (1, "EX-AXL-300", "Axle assembly", 1, "ea", "assembly", {}),
    (2, "EX-AXLE-301", "Axle shaft", 1, "ea", "part", {"mass_kg": 0.9, "unit_cost": 12.0, "lead_days": 4,
                                                      "tags": "structure"}),
    (2, "EX-WHL-302", "Wheel 200 mm", 2, "ea", "buy", {"mass_kg": 1.1, "unit_cost": 22.0, "lead_days": 10,
                                                       "supplier": "Example Supply", "tags": "mechanical"}),
    (2, "EX-NUT-903", "Lock nut M12", 1, "ea", "buy", {"mass_kg": 0.02, "unit_cost": 0.4, "torque_nm": 40,
                                                       "lead_days": 2}),
    (2, "EX-NUT-903", "Lock nut M12", 1, "ea", "buy", {}),
    (1, "EX-AXL-300", "Axle assembly", 1, "ea", "assembly", {}),
    (2, "EX-AXLE-301", "Axle shaft", 1, "ea", "part", {}),
    (2, "EX-WHL-302", "Wheel 200 mm", 2, "ea", "buy", {}),
    (2, "EX-NUT-903", "Lock nut M12", 1, "ea", "buy", {}),
    (2, "EX-NUT-903", "Lock nut M12", 1, "ea", "buy", {}),
    (1, "EX-HDL-400", "Handle", 1, "ea", "part", {"mass_kg": 1.0, "unit_cost": 25.0, "lead_days": 6,
                                                  "tags": "mechanical"}),
    (1, "EX-CTL-500", "Control box assembly", 1, "ea", "assembly", {}),
    (2, "EX-BOX-501", "Enclosure base", 1, "ea", "part", {"mass_kg": 0.5, "unit_cost": 15.0, "lead_days": 6,
                                                          "tags": "structure"}),
    (2, "EX-PCB-502", "Controller board", 1, "ea", "buy", {"mass_kg": 0.1, "unit_cost": 60.0, "lead_days": 15}),
    (2, "EX-BAT-503", "Battery pack", 1, "ea", "buy", {"mass_kg": 0.8, "unit_cost": 45.0, "lead_days": 12}),
    (2, "EX-HRN-504", "Wiring harness", 1, "ea", "buy", {"mass_kg": 0.15, "unit_cost": 20.0, "lead_days": 7}),
    (2, "EX-LID-505", "Enclosure lid", 1, "ea", "part", {"mass_kg": 0.2, "unit_cost": 8.0, "lead_days": 6}),
    (2, "EX-TIE-904", "Cable tie", 6, "ea", "consumable", {"consumable_basis": "each", "unit_cost": 0.05}),
    (1, "EX-SCR-902", "Screw M5 x 12", 8, "ea", "buy", {}),
    (1, "EX-JIG-800", "Chassis bonding jig", 1, "ea", "fixture", {"fixture_for": ["EX-CHS-200"]}),
    (1, "EX-FLOOR-830", "Shop floor", 1, "ea", "fixture", {"fixture_for": ["EX-AXL-300"], "tags": "surface",
                                                          "box_mm": "1600 1000 20"}),
    (1, "EX-MAT-820", "Kit-out bench mat", 1, "ea", "fixture", {"fixture_for": ["EX-CTL-500"], "tags": "surface",
                                                               "box_mm": "400 300 10"}),
]

#: placements (translation, mm) per (parent, child, occurrence)
PLACE: dict[tuple[str, str, int], tuple[float, float, float]] = {
    (ROOT, "EX-CHS-200", 0): (0, 0, 0),
    (ROOT, "EX-AXL-300", 0): (-450, 0, 118),
    (ROOT, "EX-AXL-300", 1): (450, 0, 118),
    (ROOT, "EX-HDL-400", 0): (0, 0, 0),
    (ROOT, "EX-CTL-500", 0): (200, 0, 180),
    ("EX-CHS-200", "EX-RAIL-201", 0): (0, -280, 150),
    ("EX-CHS-200", "EX-XMB-202", 0): (0, 0, 150),
    ("EX-CHS-200", "EX-DECK-203", 0): (0, 0, 175),
    ("EX-CHS-200", "EX-SCR-902", 0): (450, 0, 186),
    (ROOT, "EX-SCR-902", 0): (-460, 250, 186),
    (ROOT, "EX-JIG-800", 0): (0, 0, 0),
    (ROOT, "EX-FLOOR-830", 0): (0, 0, -2),
    (ROOT, "EX-MAT-820", 0): (200, 0, 170),
    ("EX-AXL-300", "EX-AXLE-301", 0): (0, 0, 0),
    ("EX-AXL-300", "EX-WHL-302", 0): (0, -340, 0),
    ("EX-AXL-300", "EX-NUT-903", 0): (0, -392, 0),
    ("EX-AXL-300", "EX-NUT-903", 1): (0, 392, 0),
    ("EX-CTL-500", "EX-BOX-501", 0): (0, 0, 0),
    ("EX-CTL-500", "EX-PCB-502", 0): (-30, 0, 8),
    ("EX-CTL-500", "EX-BAT-503", 0): (50, 0, 26),
    ("EX-CTL-500", "EX-HRN-504", 0): (10, 55, 10),
    ("EX-CTL-500", "EX-LID-505", 0): (0, 0, 103),
}


def meshes() -> dict[str, M.Mesh]:
    """Item meshes in their own frames (mm). Multi-piece lines (2 rails, 3 cross members) are
    modelled as the set, placed once."""
    rails = M.merge([M.box(1000, 40, 40, (0, 0, 0)), M.box(1000, 40, 40, (0, 560, 0))])
    xm = M.merge([M.box(40, 520, 40, (x, 0, 0)) for x in (-450, 0, 450)])
    # wheels and nuts have their bores: the axle passes through them, it does not overlap them (ASM-09)
    wheel = M.merge([M.tube(100, 12.5, 50, "y", (0, 0, 0), n=32), M.tube(100, 12.5, 50, "y", (0, 680, 0), n=32)])
    handle = M.merge([M.cylinder(14, 700, "z", (-480, -200, 530)), M.cylinder(14, 700, "z", (-480, 200, 530)),
                      M.cylinder(14, 428, "y", (-480, 0, 880))])
    return {
        "EX-RAIL-201": rails,
        "EX-XMB-202": xm,
        "EX-DECK-203": M.box(1000, 600, 10),
        "EX-AXLE-301": M.cylinder(12, 800, "y", n=24),
        "EX-WHL-302": wheel,
        "EX-NUT-903": M.tube(19, 14.2, 12, "y", n=6),
        "EX-HDL-400": handle,
        "EX-BOX-501": M.merge([M.box(200, 150, 6, (0, 0, 3)), M.box(200, 6, 100, (0, -72, 50)),
                               M.box(200, 6, 100, (0, 72, 50)), M.box(6, 150, 100, (-97, 0, 50)),
                               M.box(6, 150, 100, (97, 0, 50))]),
        "EX-PCB-502": M.box(80, 60, 4),
        "EX-BAT-503": M.box(60, 90, 40),
        "EX-HRN-504": M.cylinder(4, 120, "x", n=12),
        "EX-LID-505": M.box(200, 150, 6),
        "EX-SCR-902": M.cylinder(2.5, 12, "z", n=8),
        "EX-JIG-800": M.merge([M.box(1100, 80, 30, (0, -280, 115)), M.box(1100, 80, 30, (0, 280, 115))]),
    }


def bom_rows() -> list[dict]:
    out = []
    count: dict[tuple[str, str], int] = {}
    stack: list[tuple[int, str]] = []
    _meshes = meshes()
    for lvl, pn, desc, qty, unit, kind, extra in ROWS:
        while stack and stack[-1][0] >= lvl:
            stack.pop()
        parent = stack[-1][1] if stack else None
        row = {"level": lvl, "part_number": pn, "description": desc, "qty": qty, "unit": unit, "kind": kind,
               **{k: v for k, v in extra.items()}}
        if parent:
            k = (parent, pn)
            occ = count.get(k, 0)
            count[k] = occ + 1
            xyz = PLACE.get((parent, pn, occ))
            if xyz:
                row["x"], row["y"], row["z"] = xyz
        if kind in ("part", "buy", "fixture") and pn in _meshes:
            row["mesh"] = f"{pn}.glb"
        out.append(row)
        stack.append((lvl, pn))
    return out


def bom_csv() -> str:
    rows = bom_rows()
    cols = ["level", "part_number", "description", "qty", "unit", "kind", "family", "consumable_basis", "mass_kg",
            "unit_cost", "lead_days", "supplier", "cure_min", "torque_nm", "tags", "fixture_for", "box_mm", "mesh",
            "x", "y", "z"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in rows:
        flat = {k: (";".join(str(x) for x in v) if isinstance(v, (list, tuple)) else v) for k, v in r.items()}
        w.writerow(flat)
    return buf.getvalue()


def sequence() -> dict:
    """A build sequence for the example, in the import format (v3: steps with the parts added,
    how each part moves in and is located, and each op's method statement)."""
    down = {"dir": [0, 0, -1], "distance_mm": 120}
    return {"schema": "opentraveler.sequence/3", "tolerances": {"interference_mm": 0.2, "path_step_mm": 5},
            "steps": [
        {"title": "Lay the rails and cross members on the jig", "kind": "place", "partner": "Frame cell",
         "parts": ["EX-RAIL-201", "EX-XMB-202"], "fixtures": ["EX-JIG-800"],
         "place": {
             "EX-RAIL-201": {"approach": down, "locate": {
                 "method": "jig_stop", "features": "the jig's two rail seats and their end stops", "by": ["EX-JIG-800"],
                 "text": "push each rail into its seat and against the end stop"}},
             "EX-XMB-202": {"approach": down, "locate": {
                 "method": "scribe", "features": "scribed lines on both rails at 50, 500 and 950 mm",
                 "by": ["EX-RAIL-201"], "text": "centre each member on its pair of lines, ends against the rails"}}},
         "method": {"tools": ["try square", "4 spring clamps"], "fixture": "chassis jig, rail seats clean",
                    "hold": "spring clamp each cross member to both rails",
                    "inspect": "diagonals equal within 1 mm"}},
        {"title": "Bond the deck panel to the frame", "kind": "bond", "partner": "Frame cell",
         "text": "Abrade and clean both faces; bead along every member; weight the panel down.",
         "parts": ["EX-DECK-203", "EX-ADH-901"], "fixtures": ["EX-JIG-800"],
         "place": {"EX-DECK-203": {"approach": down, "locate": {
             "method": "hole", "features": "2 corner holes over pins in the rail ends",
             "by": ["EX-RAIL-201"], "text": "lower it over the pins until it sits flat on every member"}}},
         "method": {"tools": ["abrasive pad", "solvent wipe", "50 ml bead gun", "10 kg weights"],
                    "fixture": "chassis jig", "hold": "a 10 kg weight over each cross member",
                    "bond": {"adhesive": "Structural adhesive EX-ADH-901", "bead": "4 mm bead along every member",
                             "open_time_min": 20},
                    "cure": {"min": 120, "temp_c": 23}, "inspect": "squeeze-out along every member",
                    "safety": "nitrile gloves"},
         "inspection": [{"characteristic": "Deck flat to the frame", "kind": "alignment", "method": "feeler gauge",
                         "nominal": 0, "plus": 0.5, "minus": 0, "unit": "mm"}]},
        {"title": "Cure the deck bond", "kind": "cure", "partner": "Frame cell", "parts": [],
         "fixtures": ["EX-JIG-800"],
         "method": {"cure": {"min": 120, "temp_c": 23, "note": "leave the weights on"}}},
        {"title": "Screw the deck to the cross members", "kind": "fasten", "partner": "Frame cell",
         "parts": ["EX-SCR-902"], "qty": {"EX-SCR-902": 12},
         "place": {"EX-SCR-902": {"approach": {"dir": [0, 0, -1], "distance_mm": 40}, "locate": {
             "method": "hole", "features": "12 pre-drilled holes on the cross-member centre lines",
             "text": "drive to 4 N·m"}}},
         "method": {"tools": ["4 mm hex driver", "torque driver set to 4 N·m"]}},
        {"title": "Fit the wheels to the axle", "kind": "place", "partner": "Frame cell",
         "parts": ["EX-WHL-302", "EX-AXLE-301", "EX-NUT-903"], "fixtures": ["EX-FLOOR-830"],
         "place": {
             "EX-WHL-302": {"approach": {"dir": [0, 0, -1], "distance_mm": 80}, "locate": {
                 "method": "mark", "features": "two floor marks 680 mm apart", "by": ["EX-FLOOR-830"],
                 "text": "stand each wheel on its mark, bore across the marks"}},
             "EX-AXLE-301": {"path": [[0, -900, 0], [0, 0, 0]], "locate": {
                 "method": "datum_measure", "features": "equal stand-out past both wheels", "datum": "wheel outer face",
                 "distance_mm": 35, "text": "slide it through both bores from the left"}},
             "EX-NUT-903": [
                 {"path": [[0, -80, 0], [0, 0, 0]], "locate": {
                     "method": "pin", "features": "the left axle end", "text": "run it on and torque to 40 N·m"}},
                 {"path": [[0, 80, 0], [0, 0, 0]], "locate": {
                     "method": "pin", "features": "the right axle end", "text": "run it on and torque to 40 N·m"}}]},
         "method": {"tools": ["19 mm socket", "torque wrench 40 N·m"], "fixture": "shop floor, wheel marks",
                    "hold": "the wheels stand on the floor; hold the axle level while the nuts go on",
                    "inspect": "wheels turn freely, no end float"}},
        {"title": "Build the control box", "kind": "install", "partner": "Kit-out cell",
         "parts": ["EX-BOX-501", "EX-PCB-502", "EX-BAT-503", "EX-HRN-504", "EX-TIE-904"], "fixtures": ["EX-MAT-820"],
         "place": {
             "EX-BOX-501": {"approach": down, "locate": {
                 "method": "mark", "features": "the outline on the bench mat", "by": ["EX-MAT-820"]}},
             "EX-PCB-502": {"approach": down, "locate": {
                 "method": "pin", "features": "4 standoff pins in the base", "by": ["EX-BOX-501"],
                 "text": "press it down onto the standoffs, connector to the left"}},
             "EX-BAT-503": {"approach": down, "locate": {
                 "method": "mate", "features": "the base, right of the board", "by": ["EX-BOX-501"],
                 "text": "label up, leads towards the board"}},
             "EX-HRN-504": {"approach": down, "locate": {
                 "method": "mate", "features": "along the back wall", "by": ["EX-BOX-501"],
                 "text": "plug both ends, tie every 40 mm"}}},
         "method": {"tools": ["cable-tie gun"], "fixture": "bench mat",
                    "hold": "the board on its standoffs, the battery in its strap, the harness tied down",
                    "safety": "battery isolated until the test"}},
        {"title": "Power-on test of the control box", "kind": "test", "partner": "Kit-out cell", "parts": [],
         "method": {"tools": ["bench supply", "test procedure"], "inspect": "controller boots and reads the battery"},
         "inspection": [{"characteristic": "Controller boots and reads the battery", "kind": "function",
                         "method": "test procedure", "limit": "pass"}]},
        {"title": "Close the control box", "kind": "place", "partner": "Kit-out cell", "parts": ["EX-LID-505"],
         "place": {"EX-LID-505": {"approach": down, "locate": {
             "method": "hole", "features": "4 holes over the corner bosses", "by": ["EX-BOX-501"],
             "text": "screw down evenly"}}},
         "method": {"tools": ["2.5 mm hex driver"]}},
        {"title": "Mount the axles, handle and control box on the chassis", "kind": "place",
         "partner": "Kit-out cell", "parts": ["EX-AXL-300", "EX-CHS-200", "EX-HDL-400", "EX-CTL-500", "EX-SCR-902"],
         "fixtures": ["EX-FLOOR-830"],
         "place": {
             "EX-AXL-300": {"approach": {"dir": [0, 0, -1], "distance_mm": 60}, "locate": {
                 "method": "mark", "features": "floor marks 900 mm apart", "by": ["EX-FLOOR-830"]}},
             "EX-CHS-200": {"approach": {"dir": [0, 0, -1], "distance_mm": 150}, "locate": {
                 "method": "mate", "features": "rails across both axles, wheels outside the deck",
                 "by": ["EX-AXL-300"], "text": "lower it between the wheels until the rails sit on the axles"}},
             "EX-HDL-400": {"approach": {"dir": [0, 0, -1], "distance_mm": 100}, "locate": {
                 "method": "hole", "features": "2 sockets at the left end of the deck", "by": ["EX-DECK-203"]}},
             "EX-CTL-500": {"approach": down, "locate": {
                 "method": "hole", "features": "4 holes in the deck", "by": ["EX-DECK-203"]}},
             "EX-SCR-902": {"approach": {"dir": [0, 0, -1], "distance_mm": 40}, "locate": {
                 "method": "hole", "features": "the control box flange holes", "text": "drive to 4 N·m"}}},
         "method": {"tools": ["axle U-bolt kit", "13 mm socket", "torque driver set to 4 N·m"],
                    "fixture": "shop floor, axle marks", "hold": "U-bolts over each axle, then the screws",
                    "inspect": "cart stands level on all four wheels"}},
    ]}


def shop(base: ShopConfig | None = None) -> ShopConfig:
    """The demo shop plus an assembly cell: bench, bonding, oven, kit-out and test."""
    from mfgr.routing.shop import demo_shop

    s = (base or demo_shop()).model_copy(deep=True)
    add = [("ASM-BENCH", "Assembly bench", "bench", 32.0), ("ASM-BOND", "Bonding bench", "bond", 34.0),
           ("ASM-OVEN", "Cure oven 2 x 1 m", "cure", 12.0), ("ASM-KIT", "Kit-out bench", "kit_out", 36.0),
           ("ASM-TEST", "Test station", "test", 36.0)]
    have = {w.id for w in s.work_centers}
    for wid, name, kind, rate in add:
        if wid not in have:
            s.work_centers.append(WorkCenter(id=wid, name=name, process_id=f"PRC-{wid}", process_name=name, kind=kind,
                                             max_envelope_mm=(2000.0, 1200.0, 1000.0), labor_rate_per_hr=rate,
                                             machine_rate_per_hr=rate, default_setup_min=5.0))
    return s


FIXTURE = {"part_number": "EX-JIG-800", "description": "Chassis bonding jig", "kind": "fixture",
           "fixture_for": ["EX-CHS-200"], "mesh": "EX-JIG-800.glb"}


def write(out: str | Path) -> dict[str, Path]:
    out = Path(out)
    (out / "meshes").mkdir(parents=True, exist_ok=True)
    (out / "bom.csv").write_text(bom_csv(), encoding="utf-8")
    (out / "sequence.json").write_text(json.dumps(sequence(), indent=1), encoding="utf-8")
    for pn, m in meshes().items():
        M.write_glb(m, out / "meshes" / f"{pn}.glb")
    (out / "shop.json").write_text(shop().model_dump_json(indent=1), encoding="utf-8")
    return {"bom": out / "bom.csv", "sequence": out / "sequence.json", "meshes": out / "meshes",
            "shop": out / "shop.json"}


if __name__ == "__main__":
    print(write(sys.argv[1] if len(sys.argv) > 1 else "out/example_cart"))


# ---------------------------------------------------------------- a table, built inverted

TABLE = "EX-TABLE-600"
TABLE_MASS_KG = 12.08

#: a small table built the way a shop builds one: top face down on a padded board, the aprons
#: and legs onto its underside, the feet on, then turned over onto the floor. Product frame:
#: +Z up when the table stands; the top is 800 x 500 x 20 at 700 - 720 mm.
TABLE_ROWS: list[tuple[int, str, str, float, str, str, dict]] = [
    (0, TABLE, "Example table", 1, "ea", "assembly", {}),
    (1, "EX-TOP-610", "Table top", 1, "ea", "part", {"mass_kg": 6.0, "tags": "structure"}),
    (1, "EX-APR-620", "Apron", 4, "ea", "part", {"mass_kg": 0.6, "tags": "structure"}),
    (1, "EX-LEG-630", "Leg", 4, "ea", "part", {"mass_kg": 0.9, "tags": "structure"}),
    (1, "EX-FOOT-640", "Foot pad", 4, "ea", "buy", {"mass_kg": 0.02, "tags": "mechanical"}),
    (1, "EX-BOARD-660", "Padded build board", 1, "ea", "fixture", {"fixture_for": TABLE, "box_mm": "1000 700 20"}),
    (1, "EX-FLOOR-670", "Shop floor", 1, "ea", "fixture", {"tags": "surface", "box_mm": "1400 1000 20"}),
]

TABLE_PLACE: dict[str, tuple[float, float, float]] = {
    "EX-TOP-610": (0, 0, 0), "EX-APR-620": (0, 0, 0), "EX-LEG-630": (0, 0, 0), "EX-FOOT-640": (0, 0, 0),
    "EX-BOARD-660": (0, 0, 720), "EX-FLOOR-670": (0, 0, -20),
}


def table_meshes() -> dict[str, M.Mesh]:
    corners = [(x, y) for x in (-360, 360) for y in (-210, 210)]
    return {
        "EX-TOP-610": M.box(800, 500, 20, (0, 0, 710)),
        "EX-APR-620": M.merge([M.box(680, 20, 80, (0, -230, 660)), M.box(680, 20, 80, (0, 230, 660)),
                               M.box(20, 380, 80, (-370, 0, 660)), M.box(20, 380, 80, (370, 0, 660))]),
        "EX-LEG-630": M.merge([M.box(40, 40, 680, (x, y, 360)) for x, y in corners]),
        "EX-FOOT-640": M.merge([M.cylinder(20, 20, "z", (x, y, 10), n=16) for x, y in corners]),
    }


def table_bom_csv() -> str:
    cols = ["level", "part_number", "description", "qty", "unit", "kind", "mass_kg", "tags", "fixture_for", "box_mm",
            "mesh", "x", "y", "z"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    _tm = table_meshes()
    for lvl, pn, desc, qty, unit, kind, extra in TABLE_ROWS:
        row = {"level": lvl, "part_number": pn, "description": desc, "qty": qty, "unit": unit, "kind": kind, **extra}
        if lvl:
            row["x"], row["y"], row["z"] = TABLE_PLACE[pn]
        if pn in _tm:
            row["mesh"] = f"{pn}.glb"
        w.writerow(row)
    return buf.getvalue()


def table_sequence() -> dict:
    """Inverted on the board, then turned upright onto the floor (schema 3: paths are in the
    shop frame, so "down" is down while the table is upside down)."""
    down = {"dir": [0, 0, -1], "distance_mm": 120}
    hold = "a person holds each piece until its screws are in"
    return {"schema": "opentraveler.sequence/3", "tolerances": {"interference_mm": 0.2, "path_step_mm": 5},
            "steps": [
        {"title": "Lay the top face down on the padded board", "kind": "place", "orientation": "inverted",
         "parts": ["EX-TOP-610"], "fixtures": ["EX-BOARD-660"],
         "place": {"EX-TOP-610": {"approach": down, "locate": {
             "method": "jig_stop", "features": "the board's two corner stops", "by": ["EX-BOARD-660"],
             "text": "slide it into the corner, face down"}}},
         "method": {"fixture": "padded build board, clean", "hold": "the top lies on the board under its own weight"}},
        {"title": "Screw the aprons to the underside of the top", "kind": "fasten", "parts": ["EX-APR-620"],
         "place": {"EX-APR-620": {"approach": down, "locate": {
             "method": "scribe", "features": "pencil lines 40 mm in from the edges of the top", "by": ["EX-TOP-610"],
             "text": "outer face on the line"}}},
         "method": {"tools": ["pocket-screw driver"], "hold": hold, "inspect": "aprons square to each other"}},
        {"title": "Fit the legs into the apron corners", "kind": "fasten", "parts": ["EX-LEG-630"],
         "place": {"EX-LEG-630": {"approach": {"dir": [0, 0, -1], "distance_mm": 200}, "locate": {
             "method": "mate", "features": "the inside corner of the aprons", "by": ["EX-APR-620"],
             "text": "push it into the corner until it stands on the top"}}},
         "method": {"tools": ["13 mm socket"], "hold": "one corner bolt per leg, finger tight, then torqued",
                    "inspect": "legs square to the top"}},
        {"title": "Press the foot pads onto the legs", "kind": "place", "parts": ["EX-FOOT-640"],
         "place": {"EX-FOOT-640": {"approach": {"dir": [0, 0, -1], "distance_mm": 60}, "locate": {
             "method": "pin", "features": "the pin in each leg end", "text": "press until it seats"}}},
         "method": {"tools": ["soft mallet"], "hold": "press fit"}},
        {"title": "Turn the table over onto its feet", "kind": "flip", "orientation": "upright", "parts": [],
         "fixtures": ["EX-FLOOR-670"], "method": {"safety": "two people turn it"}},
    ]}


def write_table(out: str | Path) -> dict[str, Path]:
    out = Path(out)
    (out / "meshes").mkdir(parents=True, exist_ok=True)
    (out / "bom.csv").write_text(table_bom_csv(), encoding="utf-8")
    (out / "sequence.json").write_text(json.dumps(table_sequence(), indent=1), encoding="utf-8")
    for pn, m in table_meshes().items():
        M.write_glb(m, out / "meshes" / f"{pn}.glb")
    (out / "shop.json").write_text(shop().model_dump_json(indent=1), encoding="utf-8")
    return {"bom": out / "bom.csv", "sequence": out / "sequence.json", "meshes": out / "meshes",
            "shop": out / "shop.json"}
