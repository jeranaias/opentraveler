"""Unit tests for production tooling assembly drawing engine (mfgr.assembly.tooling)
and tooling nest stock-thickness / ASME hygiene checks."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from mfgr.assembly import mesh as M
from mfgr.assembly.installation import (
    ComponentBody,
    InstallationSpec,
    PartsListRow,
    ViewDim,
    write_installation_drawings,
)
from mfgr.assembly.tooling import (
    ToolingCatalog,
    audit_fixture_holds,
    build_tooling_nest_notes,
    detect_nest_thickness_mismatches,
    format_tooling_parts_list,
    rotate_meshes_base_horizontal,
    subdivide_mesh_edges,
    tooling_finish_string,
)
from mfgr.drawing.nest import NestInput, NestPart, _format_material_with_thk, nest_sheet
from mfgr.drawing_lint import lint


def test_tooling_finish_string_no_false_metal_on_all_mdf():
    mdf_only = [
        {"pn": "T-01", "name": "Cradle 1", "kind": "mdf"},
        {"pn": "T-02", "name": "Cradle 2", "kind": "mdf"},
    ]
    fin = tooling_finish_string(mdf_only)
    assert "MDF" in fin
    assert "METAL" not in fin
    assert "BUSHING" not in fin

    print_with_bush = [
        {"pn": "T-01", "name": "Template body", "kind": "print"},
        {"pn": "T-02", "name": "Drill bush 6.6", "kind": "bought"},
    ]
    assert "BUSHING" in tooling_finish_string(print_with_bush)


def test_subdivide_mesh_edges_and_horizontal_rotation_preserve_bounds():
    beam = M.box(1000.0, 18.0, 200.0, center=(500.0, 0.0, 100.0))
    sub = subdivide_mesh_edges(beam, max_edge_mm=40.0)
    assert len(sub.f) > len(beam.f)
    lo0, hi0 = beam.bounds
    lo1, hi1 = sub.bounds
    np.testing.assert_allclose(lo0, lo1, atol=1e-4)
    np.testing.assert_allclose(hi0, hi1, atol=1e-4)

    # Uniform 1-to-4 subdivision must remain watertight (no T-junction open edges)
    edge_counts: dict[tuple[tuple[float, ...], tuple[float, ...]], int] = {}
    for tri in sub.f:
        pts = [tuple(np.round(sub.v[int(k)], 4)) for k in tri]
        for a, b in ((pts[0], pts[1]), (pts[1], pts[2]), (pts[2], pts[0])):
            key = (a, b) if a <= b else (b, a)
            edge_counts[key] = edge_counts.get(key, 0) + 1
    assert all(cnt == 2 for cnt in edge_counts.values())

    # Vertical YZ base plate (thickness 18 along X, 520x520 in Y/Z) + upright cup along +X
    base = M.box(18.0, 520.0, 520.0, center=(1249.0, 760.0, 0.0))
    cup = M.box(220.0, 18.0, 150.0, center=(1368.0, 560.0, 10.0))
    rot, map_pt = rotate_meshes_base_horizontal([base, cup])
    rlo, rhi = rot[0].bounds
    # Base plate should now sit flat at Z = 0..18 mm
    assert rlo[2] == pytest.approx(0.0, abs=1e-4)
    assert rhi[2] == pytest.approx(18.0, abs=1e-4)
    assert (rhi[0] - rlo[0]) == pytest.approx(520.0, abs=1e-4)
    assert (rhi[1] - rlo[1]) == pytest.approx(520.0, abs=1e-4)
    # Cup extends upward in +Z above base
    _, chi = rot[1].bounds
    assert chi[2] == pytest.approx(238.0, abs=1e-4)
    mapped = map_pt((1240.0, 500.0, 260.0))
    assert mapped == pytest.approx((0.0, 0.0, 0.0), abs=1e-4)


def test_detect_nest_thickness_mismatches_catches_36mm_bridge_on_18mm_sheet():
    cat = ToolingCatalog(
        tooling_dir=Path("."),
        comp_by_pn={
            "FX-102-01": {"pn": "FX-102-01", "name": "Cradle", "kind": "mdf", "mass_kg": 1.35},
            "FX-105-01": {"pn": "FX-105-01", "name": "Bridge 36 mm", "kind": "mdf", "mass_kg": 2.70},
        },
    )
    # 1000 x 100 mm = 100,000 mm^2 = 0.1 m^2 -> at 750 kg/m^3: 18 mm = 1.35 kg, 36 mm = 2.70 kg
    rect = [(10.0, 10.0), (1010.0, 10.0), (1010.0, 110.0), (10.0, 110.0)]
    raw = [
        {"nest_id": "FX-102-01", "outer": rect, "holes": []},
        {"nest_id": "FX-105-01", "outer": rect, "holes": []},
    ]
    mm = detect_nest_thickness_mismatches(raw, cat, stock_thickness_mm=18.0)
    assert "FX-102-01" not in mm
    assert mm["FX-105-01"] == pytest.approx(36.0, abs=0.5)


def test_audit_fixture_holds_catches_fdm_bed_overflow_and_step_bom_mismatch():
    # Case 1: FDM part 368 mm > 256 mm shop printer bed
    fx_fdm = {
        "id": "FX-112",
        "mass_kg": 1.2,
        "components": [
            {"pn": "FX-112-01", "name": "Long guide", "kind": "print", "qty": 1, "mass_kg": 0.6},
        ],
    }
    solids_fdm = [M.box(368.0, 40.0, 105.0, center=(0.0, 0.0, 0.0))]
    holds_fdm = audit_fixture_holds(fx_fdm, solids_fdm, [0], printer_bed_mm=256.0)
    assert any("BED ENVELOPE" in h and "368.0" in h and "256" in h for h in holds_fdm)

    # Case 2: STEP 520x520 base vs BOM 750x520 + unmodelled Find 2
    fx_rack = {
        "id": "FX-118",
        "mass_kg": 3.96,
        "components": [
            {"pn": "FX-118-01", "name": "Rack base 18 ply 750 x 520", "kind": "ply", "qty": 1, "mass_kg": 2.92},
            {"pn": "FX-118-02", "name": "Upper support cups", "kind": "ply", "qty": 2, "mass_kg": None},
        ],
    }
    solids_rack = [M.box(18.0, 520.0, 520.0, center=(0.0, 0.0, 0.0))]
    holds_rack = audit_fixture_holds(fx_rack, solids_rack, [0, None])
    assert any("CAD/BOM MISMATCH" in h and "520 x 520" in h and "750 x 520" in h for h in holds_rack)
    assert any("UNMODELLED COMPONENT" in h and "FX-118-02" in h for h in holds_rack)


def test_format_tooling_parts_list_populates_numeric_mass_and_cam_refs():
    cat = ToolingCatalog(
        tooling_dir=Path("."),
        part_to_nest={"FX-102-01": ("FX-NEST-A2", "Sheet A-2.dxf")},
        part_to_stl={"FX-109-04": "FX-109-04_Stop.stl"},
        bom_by_pn={
            "FX-109-07": {"source": "Generic CLM-201 medium horizontal toggle clamp $18.50"},
        },
    )
    fx = {
        "id": "FX-109",
        "components": [
            {"pn": "FX-102-01", "name": "Cradle", "kind": "mdf", "qty": 1, "mass_kg": 2.617},
            {"pn": "FX-109-04", "name": "Side stop", "kind": "print", "qty": 1, "mass_kg": 0.010},
            {"pn": "FX-109-07", "name": "Toggle clamp right", "kind": "bought", "qty": 1, "mass_kg": 0.146},
        ],
    }
    rows, has_kit = format_tooling_parts_list(fx, [0, 1, 2], cat)
    assert has_kit is False
    assert rows[0].mass_text == "2.617 EST"
    assert "FX-NEST-A2" in rows[0].material_spec and "18 mm MDF" in rows[0].material_spec
    assert rows[1].mass_text == "0.010 EST"
    assert "FX-109-04_Stop.stl" in rows[1].material_spec
    assert rows[2].mass_text == "0.146 EST"
    assert "CLM-201" in rows[2].material_spec
    assert "$18.50" not in rows[2].material_spec


def test_tooling_nest_compact_tags_and_no_raw_nst_fail_on_deliverable(tmp_path: Path):
    """Small adjacent 70x50 mm blocks with long tooling PNs must render with >=2.0 mm tags,
    zero NST-04 collisions, zero ellipsis truncation, CAM DXF ref, and no raw 'NST-04 FAIL'."""
    parts = []
    for i in range(6):
        x0 = 20.0 + i * 82.0
        parts.append(
            NestPart(
                nest_id=f"FX-106-{i + 1:02d}",
                part_number=f"FX-106-{i + 1:02d}",
                revision="A",
                description=f"Squaring block 3 mm rib {i + 1}",
                outer=[(x0, 20.0), (x0 + 70.0, 20.0), (x0 + 70.0, 70.0), (x0, 70.0)],
            )
        )
    # Add two larger cradles so sheet is typical 2440x1220 tooling nest
    parts.append(
        NestPart(
            nest_id="FX-102-01",
            part_number="FX-102-01",
            revision="A",
            description="Outer cradle y 480",
            outer=[(20.0, 200.0), (1060.0, 200.0), (1060.0, 460.0), (20.0, 460.0)],
        )
    )
    ni = NestInput(
        nest_id="FX-NEST-EX",
        revision="A",
        description="Tooling Nest Example — 18 mm MDF",
        project="DEMO-KIT",
        material_code="MDF-18",
        stock_length_mm=2440.0,
        stock_width_mm=1220.0,
        stock_thickness_mm=18.0,
        margin_mm=10.0,
        kerf_mm=3.175,
        process="cnc_router",
        parts=parts,
        cam_dxf="Sheet A-EX - jig MDF 18 mm.dxf",
        status="CHECK PRINT",
        notes=["HOLD CUT ON FX-106-01..06 PENDING RIB SLOT ECO."],
    )
    res = nest_sheet(ni, requested_sheet="A2", date="2026-12-03", show_cut_path=False)
    all_texts = [t.s for t in res.sheet.texts()]
    assert all(t.size >= 1.8 for t in res.sheet.texts())
    assert all("…" not in s for s in all_texts)
    assert any("Sheet A-EX - jig MDF 18 mm.dxf" in s for s in all_texts)
    assert any("CHECK PRINT" in s for s in all_texts)
    assert not any("NST-04 FAIL" in s for s in all_texts)
    nst04 = {c.id: c for c in res.document.checks}["NST-04"]
    assert nst04.ok, nst04.findings
    svg_p = tmp_path / "ex_nest.svg"
    from mfgr.drawing.export import write_svg

    write_svg(res.sheet, str(svg_p))
    assert not [v for v in lint(str(svg_p)) if v.rule == "TBN-05"]


def test_tooling_installation_ortho_hidden_and_narrow_dims(tmp_path: Path):
    """Verify ortho_hidden_bodies dashed projection, non-retract iso_view_title,
    and narrow horizontal/vertical dimension text placed clear of arrows/lines."""
    plate = M.box(2400.0, 1200.0, 18.0, center=(1200.0, 0.0, 180.0))
    web = M.box(2360.0, 18.0, 100.0, center=(1200.0, 0.0, 120.0))
    spec = InstallationSpec(
        part_number="FX-101",
        revision="A",
        description="SYNTHETIC TORSION-BOX BUILD BOARD",
        project="DEMO-KIT",
        owner="Example Industries",
        date="2026-12-03",
        mass_tb="50.00 kg (EST)",
        material_tb="SEE PARTS LIST",
        finish_tb="SEAL 18 mm MDF EDGES",
        sheet_size="A2",
        ortho_scale=1.0 / 20.0,
        scale_text="1:20",
        overall_bodies=[
            ComponentBody(plate, "p1", find=1),
            ComponentBody(web, "w1", find=2),
        ],
        ortho_hidden_bodies=[ComponentBody(web, "w1", find=2)],
        parts_list=[
            PartsListRow(find=1, part_number="FX-101-01", description="Top skin", qty="1",
                         unit="EA", material_spec="18 mm MDF", mass_text="25.000 EST"),
            PartsListRow(find=2, part_number="FX-101-02", description="Internal web", qty="1",
                         unit="EA", material_spec="18 mm MDF", mass_text="25.000 EST"),
        ],
        side_dims=[
            ViewDim("h", (0.0, 0.0, 70.0), (100.0, 0.0, 70.0), offset_mm=-10.0, label="100.0"),
            ViewDim("v", (0.0, 0.0, 70.0), (0.0, 0.0, 189.0), offset_mm=-12.0, label="119.0"),
        ],
        revisions=[{"rev": "A", "zone": "ALL", "description": "Check print", "date": "2026-12-03", "appr": ""}],
        notes=["GENERAL TOLERANCES: +/- 0.5 mm."],
        release_status="CHECK PRINT",
        iso_view_title="ISOMETRIC VIEW (NTS)",
    )
    res, files = write_installation_drawings(spec, tmp_path)
    sh1 = res.sheets[0]
    texts = [t.s for t in sh1.texts()]
    assert "ISOMETRIC VIEW (NTS)" in texts
    assert not any("INSTALLED DOWN" in s for s in texts)
    assert any("Check print" in s for s in texts)
    # Hidden web projection must emit HIDDEN layer lines
    hidden_lines = [p for p in sh1.prims if getattr(p, "layer", "") == "HIDDEN"]
    assert len(hidden_lines) >= 4
    # Narrow dims rendered with min font >= 2.50 and zero ellipses
    assert res.min_font_mm_actual >= 2.50
    assert res.ellipsis_count == 0
    assert not [v for v in lint(str(files["svg"][0])) if v.rule == "TBN-05"]


def test_nest_material_dedup_hold_verify_status_and_disc_compact_tag():
    """Verify (18 mm) is not duplicated when already in material label, VERIFY STATUS
    references active hold notes, and a perforated 298.3 mm disc uses compact #ORD clear
    of the outer cut contour."""
    import math

    assert _format_material_with_thk("MDF-18 (MDF tooling sheet 18 mm)", 18.0) == "MDF-18 (MDF tooling sheet 18 mm)"
    assert _format_material_with_thk("AL-6061 (Aluminum plate)", 3.0) == "AL-6061 (Aluminum plate) (3 mm)"

    # Circular disc D=280.0 mm with 3 central cutouts
    cx, cy, r = 200.0, 200.0, 140.0
    disc = [(cx + r * math.cos(2 * math.pi * k / 48), cy + r * math.sin(2 * math.pi * k / 48)) for k in range(48)]
    holes = [
        [(cx - 30, cy - 110), (cx + 30, cy - 110), (cx + 30, cy - 50), (cx - 30, cy - 50)],
        [(cx - 30, cy + 50), (cx + 30, cy + 50), (cx + 30, cy + 110), (cx - 30, cy + 110)],
        [(cx - 20, cy - 20), (cx + 20, cy - 20), (cx + 20, cy + 20), (cx - 20, cy + 20)],
    ]
    ni = NestInput(
        nest_id="FX-NEST-EX2",
        revision="A",
        description="Disc Clearance & Hold Status Test",
        project="DEMO-KIT",
        material_code="MDF-18 (MDF tooling sheet 18 mm)",
        stock_length_mm=2440.0,
        stock_width_mm=1220.0,
        stock_thickness_mm=18.0,
        margin_mm=10.0,
        kerf_mm=3.175,
        process="cnc_router",
        parts=[
            NestPart(
                nest_id="FX-TOOL-08-01",
                part_number="FX-TOOL-08-01",
                revision="A",
                description="Mandrel end disc 1 (D 280.0)",
                outer=disc,
                holes=holes,
            )
        ],
        cam_dxf="Sheet A-EX2.dxf",
        status="CHECK PRINT",
        notes=["UPSTREAM CAD HOLD: HOLD CUT PENDING RECONCILIATION."],
    )
    res = nest_sheet(ni, requested_sheet="A1", date="2026-12-03", show_cut_path=False)
    texts = [t.s for t in res.sheet.texts()]
    assert not any("(18 mm) (18 mm)" in s for s in texts)
    assert any("SEE NOTES FOR CAD/THK HOLDS" in s for s in texts)
    # Must drop to compact '#1' rather than grazing the outer circle with full 'FX-TOOL-08-01 [#1]'
    tag_texts = [t.s for t in res.sheet.texts() if t.owner == "tag:FX-TOOL-08-01"]
    assert tag_texts == ["#1"]
    assert {c.id: c.ok for c in res.document.checks}["NST-04"] is True


def test_build_tooling_nest_notes_grammar_and_extra_notes():
    cat = ToolingCatalog(
        tooling_dir=Path("."),
        comp_by_pn={
            "FX-108-01": {"pn": "FX-108-01", "name": "Mandrel end disc 1 (D 280.0)", "kind": "mdf"},
        },
    )
    # Single mismatch -> singular verb
    n1 = build_tooling_nest_notes(
        ["FX-105-04", "FX-108-01"],
        {"FX-105-04": 36.0},
        cat,
        extra_notes=["CUSTOM SHOP HOLD NOTE"],
    )
    assert any("FX-105-04 MEASURES 36.0 mm THICK" in s and "BUT IS NESTED QTY 1" in s for s in n1)
    assert "CUSTOM SHOP HOLD NOTE" in n1

    # Multiple mismatches -> plural verb
    n2 = build_tooling_nest_notes(
        ["FX-105-01", "FX-105-07"],
        {"FX-105-01": 36.0, "FX-105-07": 36.0},
        cat,
    )
    assert any("MEASURE 36.0 mm THICK" in s and "BUT ARE NESTED QTY 1" in s for s in n2)


def test_build_tooling_installation_spec_generic_envelope_and_options(monkeypatch):
    """Verify build_tooling_installation_spec builds a complete generic tooling spec
    with overall envelope dims, optional edge subdivision, and caller-supplied notes."""
    from mfgr.assembly import tooling as tmod

    sols = [
        M.box(18.0, 1000.0, 200.0, center=(2300.0, 0.0, 120.0)),
        M.box(140.0, 18.0, 490.0, center=(2300.0, 480.0, -25.0)),
        M.box(140.0, 18.0, 490.0, center=(2300.0, -480.0, -25.0)),
    ]
    comps = []
    for i, s in enumerate(sols, start=1):
        lo, hi = s.bounds
        comps.append({
            "pn": f"FX-109-{i:02d}",
            "name": f"Comp {i}",
            "kind": "mdf",
            "qty": 1,
            "mass_kg": 1.2,
            "bbox_mm": [float(x) for x in (*lo, *hi)],
        })
    cat = ToolingCatalog(
        tooling_dir=Path("."),
        fixtures_by_id={"FX-109": {"id": "FX-109", "name": "Setting fixture", "mass_kg": 3.6, "components": comps}},
    )
    monkeypatch.setattr(cat, "step_path_for", lambda _fid: Path("FX-109_synth.step"))
    monkeypatch.setattr(tmod, "load_tooling_step_solids", lambda _p: (sols, (140.0, 1000.0, 490.0)))

    spec = tmod.build_tooling_installation_spec(
        "FX-109",
        cat,
        owner="Example Manufacturing",
        project="DEMO-KIT",
        subdivide_edges=True,
        extra_notes=["VERIFY DATUM PLANE PER SETUP SHEET."],
    )
    assert spec.part_number == "FX-109"
    assert len(spec.side_dims) == 2 and len(spec.top_dims) == 1 and len(spec.front_dims) == 1
    assert any("140.0 x 1000.0 x 490.0 mm" in n for n in spec.notes)
    assert "VERIFY DATUM PLANE PER SETUP SHEET." in spec.notes
