"""Four synthetic assembly examples for testing and demonstrating assembly rigor (public repo:
100 % code-generated round geometry and SYN-* part numbers, zero real product data):

1. ``slotted_rib_box`` (SYN-BOX-100): slotted-rib box with a stringer that must go in before
   the closing rib (or slide in from the end).
2. ``sheet_metal_enclosure`` (SYN-ENC-200): sheet-metal enclosure with captive nutplates,
   internal board, screws and top lid (open-top access vs blocked-lid failure).
3. ``harness_through_grommets`` (SYN-HRN-300): cable harness threading coaxially through two
   rubber grommets seated in structural bulkheads.
4. ``inverted_build_with_flip`` (SYN-INV-400): frame built upside-down on a padded board and
   turned upright onto the shop floor.

Each builder returns ``{"root", "bom_csv", "meshes", "pass_sequence", "fail_sequence",
"mass_kg", "process_pack"}``.
"""

from __future__ import annotations

import copy

from . import mesh as M


# ---------------------------------------------------------------- 1. Slotted-rib box

def _rib(closed: bool) -> M.Mesh:
    """6 mm rib, 200 mm wide: 20 x 20 open top notch, or a closed window under a 20 mm top bar."""
    h = 120.0 if closed else 100.0
    parts = [
        M.box(6, 90, h, (0, -55, h / 2)),
        M.box(6, 90, h, (0, 55, h / 2)),
        M.box(6, 20, 80, (0, 0, 40)),
    ]
    if closed:
        parts.append(M.box(6, 20, 20, (0, 0, 110)))
    return M.merge(parts)


def slotted_rib_box(stringer_z: float = 0.0) -> dict:
    """Slotted-rib box with a stringer that must go in before the closing rib."""
    root = "SYN-BOX-100"
    meshes = {
        "SYN-RIB-N": _rib(False),
        "SYN-RIB-C": _rib(True),
        "SYN-STR-101": M.box(600, 20, 20, (0, 0, 90)),
    }
    bom_csv = "\n".join([
        "level,part_number,description,qty,unit,kind,family,mass_kg,torque_nm,tags,fixture_for,mesh,box_mm,x,y,z",
        f"0,{root},Synthetic slotted-rib box,1,ea,assembly,,,,,,,,,,",
        "1,SYN-RIB-N,Notched rib,1,ea,part,routed_panel,0.30,,structure,,SYN-RIB-N.glb,,-200,0,0",
        "1,SYN-RIB-N,Notched rib,1,ea,part,routed_panel,0.30,,structure,,SYN-RIB-N.glb,,0,0,0",
        "1,SYN-RIB-C,Closing rib,1,ea,part,routed_panel,0.35,,closure,,SYN-RIB-C.glb,,200,0,0",
        f"1,SYN-STR-101,Longitudinal stringer,1,ea,part,routed_panel,0.55,,structure,,SYN-STR-101.glb,,0,0,{stringer_z}",
        f"1,SYN-JIG-B,Flat-cut build board,1,ea,fixture,,,,,{root},,600 240 20,0,0,-20",
    ]) + "\n"
    down = {"dir": [0, 0, -1], "distance_mm": 120}
    loc_rib = {"method": "jig_stop", "features": "slots in the build board", "by": ["SYN-JIG-B"]}
    loc_str = {"method": "notch", "features": "open notches in both notched ribs", "by": ["SYN-RIB-N"],
               "text": "seat fully onto the notch floors"}
    method = {"tools": ["spring clamps"], "hold": "spring clamp at every rib"}
    pass_seq = {
        "schema": "opentraveler.sequence/3",
        "process_pack": "flat_cut_composite",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 5},
        "steps": [
            {"title": "Seat notched ribs into the build board", "kind": "place", "parts": ["SYN-RIB-N"],
             "fixtures": ["SYN-JIG-B"],
             "place": {"SYN-RIB-N": {"approach": down, "locate": loc_rib}},
             "method": method},
            {"title": "Lower stringer into open rib notches", "kind": "place", "parts": ["SYN-STR-101"],
             "place": {"SYN-STR-101": {"approach": down, "locate": loc_str}},
             "method": method},
            {"title": "Slide closing rib onto stringer end", "kind": "place", "parts": ["SYN-RIB-C"],
             "camera": {"side": "right"},
             "place": {"SYN-RIB-C": {"path": [[160, 0, 0], [0, 0, 0]], "locate": loc_rib}},
             "method": method},
        ],
    }
    fail_seq = {
        "schema": "opentraveler.sequence/3",
        "process_pack": "flat_cut_composite",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 5},
        "steps": [
            {"title": "Seat all ribs including closing rib", "kind": "place",
             "parts": ["SYN-RIB-N", "SYN-RIB-C"], "fixtures": ["SYN-JIG-B"],
             "place": {"SYN-RIB-N": {"approach": down, "locate": loc_rib},
                       "SYN-RIB-C": {"approach": down, "locate": loc_rib}},
             "method": method},
            {"title": "Lower stringer straight down (blocked by closing rib)", "kind": "place",
             "parts": ["SYN-STR-101"],
             "place": {"SYN-STR-101": {"approach": down, "locate": loc_str}},
             "method": method},
        ],
    }
    return {
        "root": root, "bom_csv": bom_csv, "meshes": meshes, "pass_sequence": pass_seq,
        "fail_sequence": fail_seq, "mass_kg": 1.50, "process_pack": "flat_cut_composite",
    }


# ---------------------------------------------------------------- 2. Sheet-metal enclosure with captive fasteners

def sheet_metal_enclosure() -> dict:
    """Bent sheet-metal enclosure with captive clinch nutplates, internal PCB, screws and lid."""
    root = "SYN-ENC-200"
    base = M.merge([
        M.box(180, 130, 6, (0, 0, 3)),
        M.box(180, 6, 76, (0, -62, 38)),
        M.box(180, 6, 76, (0, 62, 38)),
        M.box(6, 130, 76, (-87, 0, 38)),
        M.box(6, 130, 76, (87, 0, 38)),
    ])
    # Two captive nutplates/standoffs pressed into the floor (r_out=10, r_in=3.2, z=6..18)
    nutplates = M.merge([
        M.tube(10.0, 3.2, 12.0, "z", (-40, 0, 12), n=20),
        M.tube(10.0, 3.2, 12.0, "z", (40, 0, 12), n=20),
    ])
    # Internal PCB (z=18..22) resting on the nutplate rims with open slots around x=±40, y=0 for screws
    pcb = M.merge([
        M.box(64, 70, 4, (0, 0, 20)),
        M.box(100, 27, 4, (0, 21.5, 20)),
        M.box(100, 27, 4, (0, -21.5, 20)),
    ])
    # Two M5 captive screws (r=2.8, z=6..24) passing cleanly into the r_in=3.2 nutplate bores
    screws = M.merge([
        M.cylinder(2.8, 18.0, "z", (-40, 0, 15), n=16),
        M.cylinder(2.8, 18.0, "z", (40, 0, 15), n=16),
    ])
    lid = M.box(180, 130, 6, (0, 0, 79))
    meshes = {
        "SYN-ENC-BASE": base,
        "SYN-ENC-NUT": nutplates,
        "SYN-ENC-PCB": pcb,
        "SYN-ENC-SCR": screws,
        "SYN-ENC-LID": lid,
    }
    bom_csv = "\n".join([
        "level,part_number,description,qty,unit,kind,family,mass_kg,torque_nm,tags,fixture_for,mesh,box_mm,x,y,z",
        f"0,{root},Synthetic sheet-metal enclosure,1,ea,assembly,,,,,,,,,,",
        "1,SYN-ENC-BASE,Enclosure base,1,ea,part,sheet_metal,0.60,,structure,,SYN-ENC-BASE.glb,,0,0,0",
        "1,SYN-ENC-NUT,Captive clinch nutplate,2,ea,buy,,0.04,,mount;captive,,SYN-ENC-NUT.glb,,0,0,0",
        "1,SYN-ENC-PCB,Controller board,1,ea,buy,,0.12,,electrical,,SYN-ENC-PCB.glb,,0,0,0",
        "1,SYN-ENC-SCR,Captive screw M5,2,ea,buy,,0.02,1.8,fastener,,SYN-ENC-SCR.glb,,0,0,0",
        "1,SYN-ENC-LID,Top cover lid,1,ea,part,sheet_metal,0.22,,closure,,SYN-ENC-LID.glb,,0,0,0",
        f"1,SYN-ENC-MAT,Assembly bench mat,1,ea,fixture,,,,surface,{root},,320 240 10,0,0,-10",
    ]) + "\n"
    down = {"dir": [0, 0, -1], "distance_mm": 120}
    pass_seq = {
        "schema": "opentraveler.sequence/3",
        "process_pack": "sheet_metal",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 5},
        "steps": [
            {"title": "Stage enclosure base and press captive nutplates", "kind": "place",
             "parts": ["SYN-ENC-BASE", "SYN-ENC-NUT"], "fixtures": ["SYN-ENC-MAT"],
             "place": {
                 "SYN-ENC-BASE": {"approach": down, "locate": {"method": "mark", "features": "bench mat outline",
                                                               "by": ["SYN-ENC-MAT"]}},
                 "SYN-ENC-NUT": {"approach": down, "locate": {"method": "hole", "features": "2 punched clinch holes",
                                                              "by": ["SYN-ENC-BASE"]}},
             },
             "method": {"tools": ["arbor press"], "hold": "base flat on bench mat; clinch nutplates flush"}},
            {"title": "Seat controller board and drive captive screws", "kind": "fasten",
             "parts": ["SYN-ENC-PCB", "SYN-ENC-SCR"],
             "place": {
                 "SYN-ENC-PCB": {"approach": down, "locate": {"method": "notch", "features": "2 edge slots on nutplates",
                                                              "by": ["SYN-ENC-NUT"]}},
                 "SYN-ENC-SCR": {"approach": down, "locate": {"method": "hole", "features": "2 captive nutplate threads",
                                                              "by": ["SYN-ENC-NUT"]}},
             },
             "method": {"tools": ["torque driver 1.8 N.m"], "hold": "retained by captive screws"}},
            {"title": "Close enclosure with top lid", "kind": "place", "parts": ["SYN-ENC-LID"],
             "place": {"SYN-ENC-LID": {"approach": down, "locate": {"method": "mate", "features": "enclosure rim",
                                                                    "by": ["SYN-ENC-BASE"]}}},
             "method": {"tools": ["hex driver"], "hold": "perimeter cover screws"}},
        ],
    }
    fail_seq = {
        "schema": "opentraveler.sequence/3",
        "process_pack": "sheet_metal",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 5},
        "steps": [
            {"title": "Stage base, nutplates and board", "kind": "place",
             "parts": ["SYN-ENC-BASE", "SYN-ENC-NUT", "SYN-ENC-PCB"], "fixtures": ["SYN-ENC-MAT"],
             "place": {
                 "SYN-ENC-BASE": {"approach": down, "locate": {"method": "mark", "features": "bench mat outline",
                                                               "by": ["SYN-ENC-MAT"]}},
                 "SYN-ENC-NUT": {"approach": down, "locate": {"method": "hole", "features": "clinch holes",
                                                              "by": ["SYN-ENC-BASE"]}},
                 "SYN-ENC-PCB": {"approach": down, "locate": {"method": "notch", "features": "edge slots",
                                                              "by": ["SYN-ENC-NUT"]}},
             },
             "method": {"hold": "base flat on mat"}},
            {"title": "Close lid before fastening internal screws", "kind": "place", "parts": ["SYN-ENC-LID"],
             "place": {"SYN-ENC-LID": {"approach": down, "locate": {"method": "mate", "features": "enclosure rim",
                                                                    "by": ["SYN-ENC-BASE"]}}},
             "method": {"hold": "lid seated on rim"}},
            {"title": "Drive captive screws (blocked by lid)", "kind": "fasten", "parts": ["SYN-ENC-SCR"],
             "place": {"SYN-ENC-SCR": {"approach": down, "locate": {"method": "hole", "features": "nutplate bores",
                                                                    "by": ["SYN-ENC-NUT"]}}},
             "method": {"tools": ["torque driver"], "hold": "threaded"}},
        ],
    }
    return {
        "root": root, "bom_csv": bom_csv, "meshes": meshes, "pass_sequence": pass_seq,
        "fail_sequence": fail_seq, "mass_kg": 1.06, "process_pack": "sheet_metal",
    }


# ---------------------------------------------------------------- 3. Harness through grommets

def _bulkhead_with_opening() -> M.Mesh:
    """10 mm thick x 180 mm wide x 120 mm tall bulkhead with a 40 x 40 mm pass-through at z=40..80."""
    return M.merge([
        M.box(10, 70, 120, (0, -55, 60)),
        M.box(10, 70, 120, (0, 55, 60)),
        M.box(10, 40, 40, (0, 0, 20)),
        M.box(10, 40, 40, (0, 0, 100)),
    ])


def harness_through_grommets() -> dict:
    """Wiring harness threading coaxially along X through two bulkhead grommets."""
    root = "SYN-HRN-300"
    bh = _bulkhead_with_opening()
    # Rubber grommet seated in the 40x40 opening (r_out=20, r_in=11, axis X)
    grommet = M.tube(20.0, 11.0, 14.0, "x", (0, 0, 60), n=24)
    # Cable bundle (r=10.5 -> 0.5 mm clearance inside r_in=11.0, within contact tol, zero overlap)
    cable = M.cylinder(10.5, 280.0, "x", (0, 0, 60), n=24)
    meshes = {
        "SYN-HRN-BH": bh,
        "SYN-HRN-GRM": grommet,
        "SYN-HRN-CBL": cable,
    }
    bom_csv = "\n".join([
        "level,part_number,description,qty,unit,kind,family,mass_kg,torque_nm,tags,fixture_for,mesh,box_mm,x,y,z",
        f"0,{root},Synthetic harness through grommets,1,ea,assembly,,,,,,,,,,",
        "1,SYN-HRN-BH,Front bulkhead,1,ea,part,routed_panel,0.25,,structure,,SYN-HRN-BH.glb,,-80,0,0",
        "1,SYN-HRN-BH,Rear bulkhead,1,ea,part,routed_panel,0.25,,structure,,SYN-HRN-BH.glb,,80,0,0",
        "1,SYN-HRN-GRM,Rubber grommet,1,ea,buy,,0.02,,grommet,,SYN-HRN-GRM.glb,,-80,0,0",
        "1,SYN-HRN-GRM,Rubber grommet,1,ea,buy,,0.02,,grommet,,SYN-HRN-GRM.glb,,80,0,0",
        "1,SYN-HRN-CBL,Wiring harness bundle,1,ea,buy,,0.16,,electrical,,SYN-HRN-CBL.glb,,0,0,0",
        f"1,SYN-HRN-JIG,Harness assembly board,1,ea,fixture,,,,surface,{root},,400 260 20,0,0,-20",
    ]) + "\n"
    down = {"dir": [0, 0, -1], "distance_mm": 120}
    pass_seq = {
        "schema": "opentraveler.sequence/3",
        "process_pack": "wiring_harness",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 5},
        "steps": [
            {"title": "Stage bulkheads on harness board", "kind": "place", "parts": ["SYN-HRN-BH"],
             "fixtures": ["SYN-HRN-JIG"],
             "place": {"SYN-HRN-BH": {"approach": down, "locate": {"method": "jig_stop",
                                                                   "features": "bulkhead slots on harness board",
                                                                   "by": ["SYN-HRN-JIG"]}}},
             "method": {"hold": "seated in board slots"}},
            {"title": "Press rubber grommets into bulkhead openings", "kind": "place", "parts": ["SYN-HRN-GRM"],
             "place": {"SYN-HRN-GRM": [
                 {"path": [[-80, 0, 0], [0, 0, 0]], "locate": {"method": "slot", "features": "front bulkhead opening",
                                                               "by": ["SYN-HRN-BH"]}},
                 {"path": [[80, 0, 0], [0, 0, 0]], "locate": {"method": "slot", "features": "rear bulkhead opening",
                                                              "by": ["SYN-HRN-BH"]}},
             ]},
             "method": {"hold": "press-fit flange retained in bulkhead opening"}},
            {"title": "Thread wiring harness through both grommets", "kind": "install", "parts": ["SYN-HRN-CBL"],
             "camera": {"side": "left"},
             "place": {"SYN-HRN-CBL": {"path": [[-320, 0, 0], [0, 0, 0]],
                                       "locate": {"method": "hole", "features": "2 coaxial grommet bores",
                                                  "by": ["SYN-HRN-GRM"],
                                                  "text": "feed straight through from front to rear"}}},
             "method": {"tools": ["cable-tie gun"], "hold": "retained by grommets; dress leads clear"}},
        ],
    }
    fail_seq = {
        "schema": "opentraveler.sequence/3",
        "process_pack": "wiring_harness",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 5},
        "steps": [
            *copy.deepcopy(pass_seq["steps"][:2]),
            {"title": "Lower harness straight down (hits grommets)", "kind": "install", "parts": ["SYN-HRN-CBL"],
             "place": {"SYN-HRN-CBL": {"approach": down,
                                       "locate": {"method": "hole", "features": "2 coaxial grommet bores",
                                                  "by": ["SYN-HRN-GRM"]}}},
             "method": {"hold": "retained by grommets"}},
        ],
    }
    return {
        "root": root, "bom_csv": bom_csv, "meshes": meshes, "pass_sequence": pass_seq,
        "fail_sequence": fail_seq, "mass_kg": 0.70, "process_pack": "wiring_harness",
    }


# ---------------------------------------------------------------- 4. Inverted build with flip

def inverted_build_with_flip() -> dict:
    """Frame deck built inverted on a padded build board, then flipped upright onto the floor."""
    root = "SYN-INV-400"
    corners = [(x, y) for x in (-170, 170) for y in (-100, 100)]
    meshes = {
        "SYN-INV-DECK": M.box(400, 260, 16, (0, 0, 208)),
        "SYN-INV-LEG": M.merge([M.box(30, 30, 190, (x, y, 105)) for x, y in corners]),
        "SYN-INV-FOOT": M.merge([M.cylinder(15, 10, "z", (x, y, 5), n=16) for x, y in corners]),
    }
    bom_csv = "\n".join([
        "level,part_number,description,qty,unit,kind,family,mass_kg,torque_nm,tags,fixture_for,mesh,box_mm,x,y,z",
        f"0,{root},Synthetic inverted frame,1,ea,assembly,,,,,,,,,,",
        "1,SYN-INV-DECK,Frame deck,1,ea,part,machined,3.00,,structure,,SYN-INV-DECK.glb,,0,0,0",
        "1,SYN-INV-LEG,Corner leg set,4,ea,part,machined,0.40,,structure,,SYN-INV-LEG.glb,,0,0,0",
        "1,SYN-INV-FOOT,Leveling foot set,4,ea,buy,,0.05,,mechanical,,SYN-INV-FOOT.glb,,0,0,0",
        f"1,SYN-INV-BOARD,Padded build board,1,ea,fixture,,,,,{root},,520 360 20,0,0,216",
        "1,SYN-INV-FLOOR,Shop floor,1,ea,fixture,,,,surface,,,640 460 20,0,0,-20",
    ]) + "\n"
    down = {"dir": [0, 0, -1], "distance_mm": 120}
    pass_seq = {
        "schema": "opentraveler.sequence/3",
        "process_pack": "default",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 5},
        "steps": [
            {"title": "Lay frame deck upside down on padded board", "kind": "place", "orientation": "inverted",
             "parts": ["SYN-INV-DECK"], "fixtures": ["SYN-INV-BOARD"],
             "place": {"SYN-INV-DECK": {"approach": down, "locate": {"method": "jig_stop",
                                                                     "features": "board corner stops",
                                                                     "by": ["SYN-INV-BOARD"]}}},
             "method": {"fixture": "padded build board", "hold": "deck lies face down on board"}},
            {"title": "Fasten legs onto deck underside", "kind": "fasten", "parts": ["SYN-INV-LEG"],
             "place": {"SYN-INV-LEG": {"approach": down, "locate": {"method": "scribe",
                                                                    "features": "corner scribe marks on deck",
                                                                    "by": ["SYN-INV-DECK"]}}},
             "method": {"tools": ["10 mm socket"], "hold": "hold each leg square until torqued"}},
            {"title": "Fit leveling feet onto leg ends", "kind": "place", "parts": ["SYN-INV-FOOT"],
             "place": {"SYN-INV-FOOT": {"approach": down, "locate": {"method": "pin",
                                                                     "features": "threaded stud in each leg",
                                                                     "by": ["SYN-INV-LEG"]}}},
             "method": {"hold": "threaded onto leg ends"}},
            {"title": "Flip frame upright onto shop floor", "kind": "flip", "orientation": "upright",
             "parts": [], "fixtures": ["SYN-INV-FLOOR"],
             "method": {"safety": "two-person lift to turn frame onto feet"}},
        ],
    }
    fail_seq = {
        "schema": "opentraveler.sequence/3",
        "process_pack": "default",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 5},
        "steps": [
            {"title": "Place deck upright (nothing below it)", "kind": "place", "orientation": "upright",
             "parts": ["SYN-INV-DECK"], "fixtures": ["SYN-INV-FLOOR"],
             "place": {"SYN-INV-DECK": {"approach": down, "locate": {"method": "mark", "features": "floor mark"}}},
             "method": {"hold": "none"}},
            {"title": "Attach legs underneath (unsupported upright)", "kind": "fasten", "parts": ["SYN-INV-LEG"],
             "place": {"SYN-INV-LEG": {"approach": down, "locate": {"method": "scribe", "features": "deck marks"}}},
             "method": {"hold": "none"}},
            {"title": "Attach feet underneath", "kind": "place", "parts": ["SYN-INV-FOOT"],
             "place": {"SYN-INV-FOOT": {"approach": down, "locate": {"method": "pin", "features": "leg studs"}}},
             "method": {"hold": "threaded"}},
        ],
    }
    return {
        "root": root, "bom_csv": bom_csv, "meshes": meshes, "pass_sequence": pass_seq,
        "fail_sequence": fail_seq, "mass_kg": 4.80, "process_pack": "default",
    }
