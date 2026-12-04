"""Tests for multi-view scaled installation drawings, smart z-buffer balloons, ASME title blocks,
paginated wrapped Y14.34 Parts Lists, and TBN-05 no-ellipsis lint rule."""

from __future__ import annotations

from pathlib import Path

from mfgr.assembly import mesh as M
from mfgr.assembly import render as R
from mfgr.assembly.drawing import (
    AlternateStateSpec,
    ComponentBody,
    DetailViewSpec,
    InsetViewSpec,
    InstallationSpec,
    PartsListRow,
    ViewAngleDim,
    ViewDatum,
    ViewDim,
    ViewMarker,
    place_balloons_smart,
    write_installation_drawings,
)
from mfgr.drawing import titleblock as tb
from mfgr.drawing.sheet import Sheet, Text, rects_overlap, text_width, wrap_text
from mfgr.drawing_lint import lint


def test_wrap_text_never_truncates_and_fits_width():
    s = "Pololu 12 V step-up regulator U3V50F12 with over-current protection and high-efficiency boost stage"
    lines = wrap_text(s, 2.5, 48.0)
    assert len(lines) >= 2
    assert "…" not in " ".join(lines)
    assert " ".join(lines) == s
    for ln in lines:
        assert text_width(ln, 2.5) <= 48.0 + 1e-6


def test_asme_title_block_release_gate_and_min_font():
    sh = Sheet(594.0, 420.0, "A2")
    frame = tb.draw_zoned_border(sh, min_font_mm=2.50)
    tb.draw_revision_block(
        sh,
        [{"rev": "B", "zone": "ALL", "description": "Updated mechanism clearances (pending sign-off)",
          "date": "2026-12-02", "appr": ""}],
        frame=frame,
        min_font_mm=2.50,
    )
    tb.draw_asme_title_block(
        sh,
        frame=frame,
        part_number="EX-INS-100",
        revision="B",
        description="SYNTHETIC RETRACTABLE ACTUATOR AND MECHANISM INSTALLATION ASSEMBLY",
        owner="Example Industries",
        project="DEMO-PLATFORM",
        material="SEE PARTS LIST",
        finish="PER SPEC",
        scale="1:5",
        sheet_no="1 OF 3",
        date="2026-12-02",
        size="A2",
        mass="3.418 kg",
        checked_by="",
        approved_by="",
        release_status="ISSUED",  # must be blocked because sign-offs are blank!
        min_font_mm=2.50,
    )
    texts = [t.s for t in sh.texts()]
    assert all(t.size >= 2.50 for t in sh.texts())
    assert all("…" not in s for s in texts)
    assert any("PRE-RELEASE" in s for s in texts)
    assert not any(s == "ISSUED" for s in texts)

    # Signed sheet allows ISSUED status
    sh_ok = Sheet(594.0, 420.0, "A2")
    f_ok = tb.draw_zoned_border(sh_ok, min_font_mm=2.50)
    tb.draw_asme_title_block(
        sh_ok, frame=f_ok, part_number="SMPL-INS-100", revision="B",
        description="SIGNED MECHANISM", owner="Example Industries", project="DEMO-KIT",
        material="AL 7075", finish="ANODISE", scale="1:5", sheet_no="1 OF 1",
        date="2026-12-02", size="A2", mass="1.20 kg",
        checked_by="A. CHECKER", approved_by="B. APPROVER", release_status="ISSUED",
        min_font_mm=2.50,
    )
    assert any(s == "ISSUED" for s in (t.s for t in sh_ok.texts()))


def test_smart_balloons_zero_empty_air_zero_foreign_crossing():
    # Two separated servos (same Find 14), a regulator (Find 24), a PCB (Find 23), and a base bar (Find 9)
    bodies = [
        R.Body(M.box(40, 20, 120, center=(0, 0, -60)), key="base"),
        R.Body(M.box(30, 14, 28, center=(85, 22, -20)), key="srv1"),
        R.Body(M.box(30, 14, 28, center=(85, -18, -20)), key="srv2"),
        R.Body(M.box(26, 20, 10, center=(85, -52, 18)), key="reg"),
        R.Body(M.box(56, 40, 14, center=(85, 18, 22)), key="pcb"),
    ]
    zbuf: dict = {}
    cam = R.make_camera((0.8, -0.9, 0.55))
    items = R.render(bodies, resolution=800, camera=cam, zbuffer_out=zbuf)
    box = (20.0, 20.0, 260.0, 260.0)
    s, dx, dy = R.fit(items, box, margin=18.0)
    ex0, ey0, ex1, ey1 = R.extent(items)
    ext = (ex0 * s + dx, ey0 * s + dy, ex1 * s + dx, ey1 * s + dy)

    targets = [
        {"find": 9, "key": "base", "body_ids": [0]},
        {"find": 14, "key": "servos", "body_ids": [1, 2]},  # two disjoint boxes — must NOT land in empty gap!
        {"find": 24, "key": "reg", "body_ids": [3]},
        {"find": 23, "key": "pcb", "body_ids": [4]},
    ]
    placed, audit = place_balloons_smart(targets, zbuf, s, dx, dy, ext, box, 3.6, view_name="test_detail")
    assert len(placed) == 4
    assert audit.empty_air_anchors == 0
    assert audit.overlaps == 0
    assert audit.leader_crossings == 0
    assert audit.balloon_leader_hits == 0
    assert audit.foreign_body_crossings == 0


def test_installation_multiview_details_and_paginated_parts_list(tmp_path: Path):
    # Synthetic 1300 mm long x 800 mm wide x 360 mm tall mechanism -> 1:5 spans >42% >= 40%
    leg_r = M.merge([
        M.cylinder(12, 260, axis="z", center=(1320, 380, -150)),
        M.cylinder(60, 30, axis="y", center=(1240, 350, -300)),
    ])
    leg_l = M.merge([
        M.cylinder(12, 260, axis="z", center=(1320, -380, -150)),
        M.cylinder(60, 30, axis="y", center=(1240, -350, -300)),
    ])
    nose = M.merge([
        M.cylinder(10, 200, axis="z", center=(100, 0, -170)),
        M.cylinder(48, 24, axis="y", center=(115, 0, -310)),
    ])
    ctrl = M.box(90, 40, 25, center=(150, -60, -10))
    # Retracted alternate pose
    leg_r_up = M.cylinder(60, 30, axis="z", center=(1180, 140, -10))
    nose_up = M.cylinder(48, 24, axis="y", center=(310, 0, -80))

    overall = [
        ComponentBody(ctrl, key="EX-CTRL", find=3, rgb=(0.89, 0.93, 0.97)),
        ComponentBody(leg_r, key="EX-LEG-R", find=4),
        ComponentBody(leg_l, key="EX-LEG-L", find=5),
        ComponentBody(nose, key="EX-NOSE", find=6),
    ]
    det_a_bodies = [
        ComponentBody(M.cylinder(12, 260, axis="z", center=(1200, 380, -150)), key="EX-STRUT", find=1),
        ComponentBody(M.cylinder(60, 30, axis="y", center=(1120, 350, -300)), key="EX-WHL", find=2),
        ComponentBody(M.box(60, 12, 60, center=(1200, 410, -20)), key="EX-REF-PLT", find=None, is_reference=True),
    ]
    pl_rows = [
        PartsListRow(1, 2, "EA", "EX-STRUT", "Main strut tube 22 x 1.6 mm", "0.160", "4130 steel tube"),
        PartsListRow(2, 2, "EA", "EX-WHL", "Main wheel assembly 125 x 30 mm", "0.250", "PU wheel, ball bearing"),
        PartsListRow(3, 1, "EA", "EX-CTRL", "Actuation control module", "0.284", "Installed assembly"),
        PartsListRow(4, 1, "EA", "EX-LEG-R", "Main gear leg right", "1.117", "Sub-assembly"),
        PartsListRow(5, 1, "EA", "EX-LEG-L", "Main gear leg left", "1.117", "Sub-assembly"),
        PartsListRow(6, 1, "EA", "EX-NOSE", "Nose gear leg", "0.755", "Sub-assembly"),
        PartsListRow(7, 1, "LOT", "EX-PROC", "Heat treat and zinc plate batch process", "REF",
                     "PROCESS / FINISH — REF (NO BALLOON)", ballooned=False),
    ]
    spec = InstallationSpec(
        part_number="SMPL-INS-001",
        revision="B",
        description="Synthetic Retractable Landing Gear Installation",
        owner="Example Industries",
        project="DEMO-AIRFRAME",
        date="2026-12-02",
        mass_tb="3.418 kg BOM",
        revisions=[
            {"rev": "A", "zone": "ALL", "description": "Initial release baseline", "date": "2026-12-01", "appr": ""},
            {"rev": "B", "zone": "ALL", "description": "Clearance updates (pending sign-off)", "date": "2026-12-02", "appr": ""},
        ],
        sheet_size="A2",
        ortho_scale=0.2,
        scale_text="1:5 (DETAIL A 1:2)",
        overall_bodies=overall,
        alternate_state=AlternateStateSpec("RETRACTED (UP) ENVELOPE", [
            ComponentBody(leg_r_up, key="up_r"),
            ComponentBody(nose_up, key="up_n"),
        ]),
        side_datums=[ViewDatum("GROUND WL -360", "v", -360.0)],
        side_dims=[ViewDim("h", (115, 0, -360), (1120, 0, -360), offset_mm=-9.0, label="1005.0 WB")],
        front_dims=[ViewDim("h", (1120, -350, -360), (1120, 350, -360), offset_mm=-9.0, label="700.0 TRACK")],
        overall_iso_finds=[3, 4, 5, 6],
        principal_data=[("WHEELBASE", "1005.0 mm"), ("TRACK", "700.0 mm")],
        detail_views=[
            DetailViewSpec(
                letter="A",
                title="MAIN GEAR LEG",
                parent_view="side",
                parent_center_mm=(1170, 380, -180),
                parent_radius_mm=160.0,
                bodies=det_a_bodies,
                balloon_finds=[1, 2],
                scale_text="1:2 (ISO)",
            ),
        ],
        parts_list=pl_rows,
        parts_list_summary=["BOM ROLL-UP: 3.683 kg; PROCESS FIND 7 MARKED REF."],
        notes=["ALL DIMENSIONS IN MILLIMETRES.", "CYCLE RETRACT MECHANISM ON TRESTLES BEFORE FLIGHT."],
    )
    res, paths = write_installation_drawings(spec, tmp_path, stem="SMPL-INS-001_B")
    assert len(res.sheets) == 3
    assert res.orphan_details == []
    assert res.detail_callouts_drawn == ["A"]
    assert res.min_font_mm_actual >= 2.50
    assert res.ellipsis_count == 0
    assert res.largest_view_width_share >= 0.40
    assert res.missing_balloon_finds == []
    for ba in res.balloon_audits:
        assert ba.empty_air_anchors == 0
        assert ba.overlaps == 0
        assert ba.leader_crossings == 0
    assert paths["pdf"][0].exists() and paths["pdf"][0].stat().st_size > 2000
    assert len(paths["svg"]) == 3
    for svg_p in paths["svg"]:
        assert svg_p.exists()
        # Run TBN-05 lint rule directly on exported SVG
        viols = lint(str(svg_p))
        tbn05 = [v for v in viols if v.rule == "TBN-05"]
        assert tbn05 == []


def test_rule_tbn05_catches_ellipsis_truncation(tmp_path: Path):
    sh = Sheet(420.0, 297.0, "A3")
    tb.draw_border(sh)
    sh.add(Text(100.0, 100.0, "TRUNCATED CELL VALUE…", 3.0, owner="partslist", kind="label"))
    p = tmp_path / "trunc.svg"
    from mfgr.drawing.export import write_svg
    write_svg(sh, str(p))
    viols = lint(str(p))
    assert any(v.rule == "TBN-05" for v in viols)


def test_installation_zero_decimation_rear_label_hidden_balloon_and_framed_inset(tmp_path: Path):
    """Verify Round-2 general upgrades: 100% ortho/alt face retention, truthful Rear View label
    in third-angle projection, hidden-internal component dashed overlay + balloon qualifier,
    separate framed NTS inset view, EST mass gate, and datum-centreline text avoidance."""
    outer_tube = M.tube(14.0, 10.5, 180.0, axis="z", center=(100.0, 0.0, -140.0), n=24)
    inner_spring = M.tube(7.0, 4.5, 65.0, axis="z", center=(100.0, 0.0, -135.0), n=20)
    wheel = M.cylinder(52.0, 26.0, axis="y", center=(115.0, 0.0, -300.0), n=28)
    main_r = M.cylinder(60.0, 30.0, axis="y", center=(1200.0, 380.0, -300.0), n=28)
    main_l = M.cylinder(60.0, 30.0, axis="y", center=(1200.0, -380.0, -300.0), n=28)
    main_r_up = M.cylinder(60.0, 30.0, axis="z", center=(1200.0, 100.0, -10.0), n=28)
    main_l_up = M.cylinder(60.0, 30.0, axis="z", center=(1200.0, -100.0, -10.0), n=28)

    kit_pcb = M.box(56.0, 40.0, 12.0, center=(0.0, 24.0, 20.0))
    kit_reg = M.box(28.0, 22.0, 10.0, center=(0.0, -34.0, 20.0))

    spec = InstallationSpec(
        part_number="SMPL-INS-200",
        revision="B",
        description="Synthetic Retractable Gear With Hidden Spring And Kit Inset",
        owner="Example Industries",
        project="EX-200 Platform",
        date="2026-12-03",
        mass_tb="3.418 kg BOM",
        mass_is_estimate=True,
        revisions=[{"rev": "B", "zone": "ALL", "description": "Round 2 check print", "date": "2026-12-03", "appr": ""}],
        sheet_size="A2",
        ortho_scale=0.2,
        scale_text="1:5 (DETAILS 1:2)",
        end_view_frame="right",
        overall_bodies=[
            ComponentBody(outer_tube, key="NOSE-TUBE", find=6),
            ComponentBody(wheel, key="NOSE-WHL", find=6),
            ComponentBody(main_r, key="MAIN-R", find=4),
            ComponentBody(main_l, key="MAIN-L", find=5),
        ],
        alternate_state=AlternateStateSpec("RETRACTED UP", [
            ComponentBody(main_r_up, key="UP-R"),
            ComponentBody(main_l_up, key="UP-L"),
        ]),
        side_datums=[
            ViewDatum("WL 0.0", "v", 0.0, label_side="start"),
            ViewDatum("GROUND WL -352.0", "v", -352.0, label_side="mid_above"),
        ],
        top_datums=[ViewDatum("BL 0.0", "v", 0.0, label_side="start")],
        top_dims=[
            ViewDim("v", (1140.0, -40.0, 0.0), (1140.0, 40.0, 0.0),
                    offset_mm=-8.0, label="80.0 STOWED GAP",
                    relative_to_feature=True, text_offset_mm=(-12.0, 12.0)),
        ],
        overall_iso_finds=[4, 5, 6],
        detail_views=[
            DetailViewSpec(
                letter="A",
                title="NOSE LEG",
                parent_view="side",
                parent_center_mm=(105.0, 0.0, -210.0),
                parent_radius_mm=160.0,
                callout_angle_deg=90.0,
                bodies=[
                    ComponentBody(outer_tube, key="OUTER", find=1),
                    ComponentBody(wheel, key="WHEEL", find=2),
                    ComponentBody(inner_spring, key="SPRING", find=17, is_hidden_internal=True),
                ],
                balloon_finds=[1, 2, 17],
                balloon_subtitles={17: "HIDDEN / INTERNAL: COIL SPRING"},
                fixed_scale=0.5,
                scale_text="SCALE 1:2 (ISOMETRIC)",
            ),
        ],
        inset_views=[
            InsetViewSpec(
                title="CONTROL KIT BREAKDOWN",
                subtitle="NTS — SCHEMATIC BREAKDOWN (NOT IN INSTALLED POSITION)",
                bodies=[
                    ComponentBody(kit_pcb, key="PCB", find=23),
                    ComponentBody(kit_reg, key="REG", find=24),
                ],
                balloon_finds=[23, 24],
            ),
        ],
        parts_list=[
            PartsListRow(1, 1, "EA", "EX-TUBE", "Outer strut tube", "0.10", "7075-T6"),
            PartsListRow(2, 1, "EA", "EX-WHL", "Nose wheel", "0.11", "Rubber"),
            PartsListRow(4, 1, "EA", "EX-MR", "Main right", "1.10", "Sub-asm"),
            PartsListRow(5, 1, "EA", "EX-ML", "Main left", "1.10", "Sub-asm"),
            PartsListRow(6, 1, "EA", "EX-NG", "Nose leg", "0.75", "Sub-asm"),
            PartsListRow(7, "0 (SUP.)", "SET", "EX-OLD", "Superseded switches", "0.000 (SUP.)",
                         "SUPERSEDED — DO NOT ORDER", ballooned=False),
            PartsListRow(17, 1, "EA", "EX-SPR", "Internal coil spring", "0.03", "Spring steel"),
            PartsListRow(23, 1, "EA", "EX-PCB", "Control PCB", "IN KIT", "PCBA"),
            PartsListRow(24, 1, "EA", "EX-REG", "12V boost regulator", "IN KIT", "COTS"),
        ],
        parts_list_mass_header="MASS (kg, EST)",
        notes=["ALL DIMENSIONS IN MILLIMETRES."],
    )
    res, paths = write_installation_drawings(spec, tmp_path, stem="SMPL-INS-200_B")
    assert len(res.sheets) == 3
    assert res.ortho_face_retention_ratio == 1.0
    assert res.alt_face_retention_ratio == 1.0
    assert "REAR VIEW (LOOKING FORWARD)" in res.view_labels["end"]
    assert res.missing_balloon_finds == []
    assert res.ellipsis_count == 0
    assert res.min_font_mm_actual >= 2.50
    for ba in res.balloon_audits:
        assert ba.empty_air_anchors == 0
        assert ba.overlaps == 0
        assert ba.leader_crossings == 0
    # Verify EST auto-tag on all 3 sheets and framed inset + hidden subtitle on sheet 2
    for sh in res.sheets:
        assert any("EST" in t.s for t in sh.texts())
    s2_texts = " ".join(t.s for t in res.sheets[1].texts())
    assert "HIDDEN / INTERNAL" in s2_texts
    assert "NOT IN INSTALLED POSITION" in s2_texts
    assert "INSET NTS" in s2_texts
    s3_texts = " ".join(t.s for t in res.sheets[2].texts())
    assert "0 (SUP.)" in s3_texts


def test_installation_kit_only_single_sheet(tmp_path: Path):
    """Non-CAD hardware/consumables kits (empty overall_bodies) render as a single-sheet
    ASME Y14.24 Kit Parts List without fake 4-view orthographic geometry."""
    pl_rows = [
        PartsListRow(1, 1, "SET", "EX-HWK-601", "Fastener kit", "REF", "HARDWARE [KIT/REF]", ballooned=False),
        PartsListRow(2, 0.6, "KG", "EX-HWK-602", "Structural epoxy paste", "REF", "CONSUMABLE [KIT/REF]", ballooned=False),
    ]
    spec = InstallationSpec(
        part_number="EX-HWK-001",
        revision="A",
        description="Hardware and Consumables Kit",
        owner="Example Industries",
        project="EX-200 Platform",
        date="2026-12-03",
        mass_tb="1.85 kg ALLOWANCE (EST)",
        mass_is_estimate=True,
        scale_text="N/A",
        drawing_type="KIT / PARTS LIST",
        revisions=[{"rev": "A", "zone": "ALL", "description": "Initial kit spec", "date": "2026-12-03", "appr": ""}],
        overall_bodies=[],
        parts_list=pl_rows,
        parts_list_summary=["TOTAL LINES: 2 | ALLOWANCE MASS: 1.85 kg (EST)"],
        notes=["NON-CAD BULK KIT GOVERNED BY INDIVIDUAL SPEC SHEETS."],
    )
    res, paths = write_installation_drawings(spec, tmp_path, stem="EX-HWK-001_A")
    assert len(res.sheets) == 1
    assert res.largest_view_width_share == 0.0
    assert res.ellipsis_count == 0
    assert res.min_font_mm_actual >= 2.50
    all_s = " ".join(t.s for t in res.sheets[0].texts())
    assert "INSTALLED DOWN" not in all_s
    assert "EX-HWK-601" in all_s and "EX-HWK-602" in all_s
    assert "Initial kit spec" in all_s
    assert paths["pdf"][0].exists()


def test_installation_single_sheet_ga_with_angle_dims_markers_and_clear_titles(tmp_path: Path):
    """General Arrangement (parts_list=[]) suppresses empty Parts List Sheet 2, renders Notes
    beside Principal Data on Sheet 1, draws true ViewAngleDim/ViewMarker primitives, uses custom
    iso_view_title, and prevents Rear View title vs dimension text overlaps."""
    body = M.merge([
        M.box(2600.0, 300.0, 260.0, center=(1300.0, 0.0, 0.0)),
        M.box(600.0, 2200.0, 60.0, center=(1800.0, 0.0, 0.0)),
        M.cylinder(60.0, 25.0, axis="y", center=(1650.0, 380.0, -310.0)),
        M.cylinder(60.0, 25.0, axis="y", center=(1650.0, -380.0, -310.0)),
        M.cylinder(50.0, 25.0, axis="y", center=(620.0, 0.0, -320.0)),
    ])
    spec = InstallationSpec(
        part_number="EX-000-000",
        revision="B",
        description="Synthetic General Arrangement",
        owner="Example Industries",
        project="EX-200 Platform",
        date="2026-12-03",
        mass_tb="29.70 kg MTOW (EST)",
        mass_is_estimate=True,
        material_tb="SEE TOP-LEVEL BOM",
        drawing_type="GENERAL ARRANGEMENT",
        revisions=[{"rev": "B", "zone": "ALL", "description": "Rev B baseline GA", "date": "2026-12-03", "appr": ""}],
        sheet_size="A2",
        ortho_scale=0.10,
        scale_text="1:10",
        iso_view_title="ISOMETRIC VIEW — GEAR EXTENDED (NTS)",
        overall_bodies=[ComponentBody(body, key="airframe", feature_deg=45.0)],
        side_datums=[ViewDatum("GROUND WL -370", "v", -370.0, "end"), ViewDatum("STA 0", "u", 0.0, "end", label_offset_mm=(-6.0, 0.0))],
        side_dims=[ViewDim("h", (620.0, 0.0, -370.0), (1650.0, 0.0, -370.0), offset_mm=-9.0, label="1030.0 WB")],
        side_angle_dims=[
            ViewAngleDim((1650.0, 0.0, -370.0), (2500.0, 0.0, -370.0), (2500.0, 0.0, -215.0),
                         arc_radius_mm=34.0, label="10.37 DEG PROP STRIKE"),
        ],
        side_markers=[
            ViewMarker((1506.0, 0.0, 0.0), "CG 1506.0", symbol="cg", label_dx_mm=-18.0, label_dy_mm=18.0),
            ViewMarker((1584.0, 0.0, 0.0), "NP 1584.0", symbol="target", label_dx_mm=16.0, label_dy_mm=18.0),
        ],
        front_dims=[ViewDim("h", (1650.0, -380.0, -370.0), (1650.0, 380.0, -370.0), offset_mm=-11.0, label="760 TRACK")],
        principal_data=[("SPAN", "2200 mm"), ("LENGTH", "2600 mm")],
        notes=["DIMENSIONS IN MILLIMETRES.", "SINGLE-SHEET GENERAL ARRANGEMENT."],
    )
    res, paths = write_installation_drawings(spec, tmp_path, stem="SMPL-000-000_B")
    assert len(res.sheets) == 1
    assert res.ellipsis_count == 0
    assert res.min_font_mm_actual >= 2.50
    texts = res.sheets[0].texts()
    joined = " ".join(t.s for t in texts)
    assert "ISOMETRIC VIEW — GEAR EXTENDED (NTS)" in joined
    assert "INSTALLED DOWN" not in joined
    assert "10.37 DEG PROP STRIKE" in joined
    assert "CG 1506.0" in joined and "NP 1584.0" in joined
    assert "SINGLE-SHEET GENERAL ARRANGEMENT." in joined
    assert "PARTS LIST" not in joined
    # Verify 760 TRACK does NOT overlap REAR VIEW title
    trk = [t for t in texts if "760 TRACK" in t.s][0]
    vt = [t for t in texts if "REAR VIEW" in t.s][0]
    assert not rects_overlap(trk.bbox(), vt.bbox())


def test_installation_conceptual_phantom_and_full_width_aux_sheets(tmp_path: Path):
    """Conceptual no-CAD stand-ins render with phantom leaders, default iso title omits
    landing-gear boilerplate, and inset_views without detail_views expand across full sheets."""
    real_box = M.box(160.0, 120.0, 80.0, center=(0.0, 0.0, 0.0))
    con_box = M.box(60.0, 40.0, 30.0, center=(140.0, 0.0, 10.0))
    inner_box = M.box(40.0, 40.0, 40.0, center=(0.0, 0.0, 0.0))
    spec = InstallationSpec(
        part_number="EX-ASM-300",
        revision="A",
        description="Synthetic Assembly With Conceptual And Auxiliary Cutaway Views",
        owner="Example Industries",
        project="EX-200 Platform",
        date="2026-12-03",
        mass_tb="1.20 kg BOM (EST)",
        mass_is_estimate=True,
        revisions=[{"rev": "A", "zone": "ALL", "description": "Initial release", "date": "2026-12-03", "appr": ""}],
        ortho_scale=0.5,
        scale_text="1:2",
        overall_bodies=[
            ComponentBody(real_box, key="HOUSING", find=1),
            ComponentBody(con_box, key="CONCEPT", find=2, is_conceptual=True),
        ],
        overall_iso_finds=[1, 2],
        overall_iso_balloon_subtitles={2: "CONCEPTUAL REF — NO CAD STEP"},
        inset_views=[
            InsetViewSpec(
                title="INTERNAL STRUCTURE (HOUSING HIDDEN)",
                subtitle="NTS — AUXILIARY CUTAWAY VIEW",
                bodies=[
                    ComponentBody(real_box, key="HOUSING-REF", find=None, is_reference=True),
                    ComponentBody(inner_box, key="CORE", find=3),
                ],
                balloon_finds=[3],
                full_sheet=True,
            ),
        ],
        parts_list=[
            PartsListRow(1, 1, "EA", "EX-HSG", "Outer housing", "0.80", "Composite"),
            PartsListRow(2, 1, "EA", "EX-CON", "Throttle servo envelope", "REF", "COTS [CONCEPTUAL REF — NO CAD STEP]"),
            PartsListRow(3, 1, "EA", "EX-CORE", "Internal core block", "0.40", "Al 6061"),
        ],
        notes=["CONCEPTUAL ITEMS SHOWN IN PHANTOM LINE."],
    )
    res, _ = write_installation_drawings(spec, tmp_path, stem="EX-ASM-300_A")
    assert len(res.sheets) == 3  # S1 ortho+iso, S2 full-width aux cutaway, S3 parts list
    assert res.missing_balloon_finds == []
    s1_txt = " ".join(t.s for t in res.sheets[0].texts())
    assert "ISOMETRIC VIEW (NTS)" in s1_txt
    assert "INSTALLED DOWN" not in s1_txt
    assert "CONCEPTUAL REF" in s1_txt
    s2_txt = " ".join(t.s for t in res.sheets[1].texts())
    assert "INTERNAL STRUCTURE (HOUSING HIDDEN)" in s2_txt
    for ba in res.balloon_audits:
        assert ba.empty_air_anchors == 0
        assert ba.overlaps == 0
        assert ba.leader_crossings == 0


def test_installation_ortho_annotation_collision_guards(tmp_path: Path):
    """Generator guards prevent dim-line/text strikes, left-border datum clamping onto
    centrelines, view-outline vertical-dim bleed, callout/extension-line hits, and nested
    angular-dimension arc/ray text crossings."""
    body = M.box(1200.0, 200.0, 420.0, center=(600.0, 0.0, 0.0))
    spec = InstallationSpec(
        part_number="EX-CLN-001",
        revision="A",
        description="Orthographic Annotation Guard Verification",
        owner="Example Industries",
        project="EX-200 Platform",
        date="2026-12-03",
        mass_tb="2.50 kg BOM (EST)",
        mass_is_estimate=True,
        revisions=[{"rev": "A", "zone": "ALL", "description": "Initial release", "date": "2026-12-03", "appr": ""}],
        sheet_size="A2",
        ortho_scale=0.10,
        scale_text="1:10",
        overall_bodies=[ComponentBody(body, key="BODY", find=1)],
        side_datums=[
            ViewDatum("WL 0", "v", 0.0, "start", extend_mm=4.0),
            ViewDatum("BL +1096.0 LONG START DATUM", "v", 150.0, "start", extend_mm=4.0),
            ViewDatum("B1 332", "u", 332.0, "end", extend_mm=4.5),
            ViewDatum("B2 550", "u", 550.0, "end", extend_mm=4.5),
        ],
        side_dims=[
            ViewDim("h", (332.0, 0.0, 210.0), (550.0, 0.0, 210.0), offset_mm=10.0, label="218.0 BAY"),
            # Wide left-side vertical label forces frame clamping -> dim line must still knock out around text
            ViewDim("v", (0.0, 0.0, -210.0), (0.0, 0.0, 210.0), offset_mm=-10.0, label="420.0 (INCL. PHANTOM ANT)"),
            # Callout aimed near B1/B2 centrelines & 218.0 extension line -> must steer clear
            ViewDim("callout", (440.0, 0.0, 50.0), label="INTERNAL LRU CALLOUT", callout_dx_mm=-10.0, callout_dy_mm=22.0),
        ],
        side_angle_dims=[
            ViewAngleDim((400.0, 0.0, -210.0), (1200.0, 0.0, -210.0), (1200.0, 0.0, -60.0),
                         arc_radius_mm=34.0, label="10.62 DEG INNER RAY", draw_ray1=False, draw_ray2=True),
            ViewAngleDim((400.0, 0.0, -210.0), (1200.0, 0.0, -210.0), (1200.0, 0.0, 0.0),
                         arc_radius_mm=45.0, label="14.71 DEG OUTER RAY", draw_ray1=False, draw_ray2=True),
        ],
        top_dims=[
            # Right-side vertical dim with narrow offset and wide label -> must not bleed left into view outline
            ViewDim("v", (1200.0, -100.0, 0.0), (1200.0, 100.0, 0.0), offset_mm=10.0, label="200.0 WIDE TUBE ID LABEL"),
        ],
        parts_list=[PartsListRow(1, 1, "EA", "EX-001", "Body", "2.50", "Al 6061")],
        notes=["ANNOTATION GUARD UNIT TEST."],
    )
    res, _ = write_installation_drawings(spec, tmp_path, stem="EX-CLN-001_A")
    sh = res.sheets[0]
    from mfgr.drawing.sheet import CENTER, DIMS, HIDDEN, Line, seg_hits_rect

    # 1. Left-side wide vertical dim line must NOT cross its own clamped label OR the WL 0 datum label
    v_lbl = [t for t in sh.texts() if "420.0 (INCL. PHANTOM ANT)" in t.s][0]
    wl_lbl = [t for t in sh.texts() if t.s == "WL 0"][0]
    dim_side_vlines = [
        p for p in sh.prims
        if isinstance(p, Line) and p.owner == "dim_side" and p.layer == DIMS and abs(p.x1 - p.x2) < 1e-4
    ]
    for ln in dim_side_vlines:
        assert not seg_hits_rect(ln.x1, ln.y1, ln.x2, ln.y2, v_lbl.bbox())
        assert not seg_hits_rect(ln.x1, ln.y1, ln.x2, ln.y2, wl_lbl.bbox())

    # 2. Long start-side datum label must NOT collide with its own dashed centreline
    long_dat = [t for t in sh.texts() if "BL +1096.0 LONG START DATUM" in t.s][0]
    center_lines = [p for p in sh.prims if isinstance(p, Line) and p.owner == "dim_side" and p.layer == CENTER]
    for ln in center_lines:
        assert not seg_hits_rect(ln.x1, ln.y1, ln.x2, ln.y2, long_dat.bbox())

    # 3. Right-side top vertical dim wide label must be left-aligned clear right of its dim line
    top_v_lbl = [t for t in sh.texts() if "200.0 WIDE TUBE ID LABEL" in t.s][0]
    assert top_v_lbl.anchor == "start"

    # 4. Nested angle dim labels must NOT be crossed by any angle arc or phantom ray
    ang_lbls = [t for t in sh.texts() if "INNER RAY" in t.s or "OUTER RAY" in t.s]
    assert len(ang_lbls) == 2
    assert not rects_overlap(ang_lbls[0].bbox(), ang_lbls[1].bbox())
    ray_lines = [p for p in sh.prims if isinstance(p, Line) and p.owner == "dim_side" and p.layer == HIDDEN]
    for al in ang_lbls:
        for rl in ray_lines:
            assert not seg_hits_rect(rl.x1, rl.y1, rl.x2, rl.y2, al.bbox())

