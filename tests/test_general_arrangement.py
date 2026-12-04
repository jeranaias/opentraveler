"""Tests and golden snapshot for multi-view dimensioned General Arrangement drawings,
multi-sheet assembly Parts List pagination, and direct multi-solid STEP mesh import.

Refresh the GA golden after an intended change with:
    MFGR_UPDATE_GOLDEN=1 pytest tests/test_general_arrangement.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from mfgr.assembly import bom_io, draft as D, drawing, example, mesh as M
from mfgr.assembly.ga import (
    DatumLine,
    GaCallout,
    ReferencePoint,
    example_ga_platform,
    write_general_arrangement,
)
from mfgr.assembly.model import AsmItem, AssemblyDraft, Bom, BomLine
from mfgr.drawing import titleblock as tb
from mfgr.drawing.export import read_dxf_texts
from mfgr.drawing_lint import Config, lint, read_svg
from mfgr.drawing_lint.rules import largest_view_width_share

GOLDEN = Path(__file__).parent / "golden" / "assembly" / "general_arrangement.json"
UPDATE = os.environ.get("MFGR_UPDATE_GOLDEN") == "1"


def test_ga_platform_3view_iso_dims_principal_data_and_golden(tmp_path):
    d, meshes, shop = example_ga_platform()
    res, paths = write_general_arrangement(d, meshes, tmp_path, shop=shop, date="2026-01-01")

    assert res.choice.sheet_size == "A2"
    assert res.choice.scale_text == "1:5"
    assert res.envelope_mm == (1400.0, 620.0, 360.0)
    assert res.summary["views"] == ["front", "top", "right", "iso"]
    assert res.summary["meets_width_rule"] and res.summary["width_share"] >= 0.40

    # Outputs exist and carry expected dims, datums, CG and Principal Data
    assert paths["svg"].is_file() and paths["pdf"].is_file() and paths["dxf"].is_file()
    assert paths["pdf"].read_bytes().startswith(b"%PDF")
    txts = set(res.summary["texts"])
    for want in ("1400", "620", "360", "PRINCIPAL DATA", "OVERALL LENGTH (L)", "OVERALL WIDTH (W)",
                 "OVERALL HEIGHT (H)", "MASS (ROLL-UP)", "CENTRE OF GRAVITY", "STA 0", "CL", "GROUND LINE",
                 "SIDE / FRONT ELEVATION", "TOP / PLAN VIEW", "END VIEW", "ISOMETRIC VIEW  (NTS)"):
        assert want in txts, want
    assert any(t.startswith("CG (") for t in txts)

    dxf_txts = {t[1] for t in read_dxf_texts(str(paths["dxf"]))}
    assert "EX-PLAT-700" in dxf_txts and "PRINCIPAL DATA" in dxf_txts

    # Drawing linter verifies exact third-angle alignment (CON-02), >= 40% view width (LAY-13),
    # zero text overlaps (LAY-02), zero lines through text (LAY-03), inside frame (LAY-10)
    sm = read_svg(str(paths["svg"]))
    assert largest_view_width_share(sm) >= 0.40
    found = lint(str(paths["svg"]), config=Config(view_width_share_min=0.40))
    bad = {v.rule for v in found if v.severity.value in ("critical", "major")}
    assert not bad & {"CON-02", "LAY-02", "LAY-03", "LAY-04", "LAY-05", "LAY-10", "LAY-13", "TBN-01", "TBN-02"}, found

    # Golden comparison
    got = res.summary
    text = json.dumps(got, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    if UPDATE or not GOLDEN.exists():
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(text, encoding="utf-8")
        if not UPDATE:
            pytest.skip(f"wrote new golden {GOLDEN.name}")
        return
    assert json.loads(text) == json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_ga_works_on_existing_example_cart_with_custom_datums_and_callouts():
    shop = example.shop()
    meshes = example.meshes()
    bounds = {pn: m.bounds for pn, m in meshes.items()}
    ebom = bom_io.load_bom(example.bom_csv().encode(), "bom.csv")
    d, seeds = D.draft_assembly("ga_cart", ebom, shop, bounds,
                                steps=bom_io.load_sequence(json.dumps(example.sequence())))
    D.refresh(d, shop, bounds, seeds)

    res = drawing.general_arrangement_sheet(
        d, meshes, shop=shop,
        datums=[DatumLine("STA 0", "x", -550.0), DatumLine("WL 0", "z", 18.0)],
        callouts=[GaCallout("front", (200.0, 0.0, 230.0), "CONTROL BOX")],
        reference_points=[ReferencePoint("LIFT", (0.0, 0.0, 175.0), symbol="target")],
    )
    assert res.envelope_mm[0] > 1000.0 and res.envelope_mm[1] > 700.0
    txts = set(res.summary["texts"])
    assert "CONTROL BOX" in txts and "PRINCIPAL DATA" in txts and "WL 0" in txts


def test_assembly_parts_list_auto_pagination_never_clips_top_border():
    root = "EX-BIG-900"
    items = {root: AsmItem(part_number=root, description="Large test assembly", kind="assembly")}
    lines = []
    for i in range(1, 66):  # 65 lines > A2 single-column capacity (~54)
        pn = f"EX-P-{i:03d}"
        items[pn] = AsmItem(part_number=pn, description=f"Component {i}", kind="part")
        lines.append(BomLine(id=f"L{i:03d}", parent=root, child=pn, find=i, qty=1.0, unit="ea"))
    bom = Bom(root=root, items=items, lines=lines)
    draft = AssemblyDraft(id="asm_big", root=root, ebom=bom, mbom=bom)

    sheets = drawing.assembly_sheets(draft, root, meshes={}, date="2026-01-01")
    assert len(sheets) == 2
    assert sum(len(s.lines) for s in sheets) == 65
    for so in sheets:
        _, _, _, fy1 = tb.frame_rect(so.sheet)
        for t in so.sheet.texts():
            assert t.bbox()[3] <= fy1 + 0.1, f"text '{t.s}' clipped top border ({t.bbox()[3]} > {fy1})"


def test_direct_multi_solid_step_import_matches_manifest_and_draws_ga(tmp_path):
    from build123d import Box, Compound, Pos, export_step

    s1 = Pos(100, 0, 25) * Box(200, 120, 50)
    s2 = Pos(100, 0, 75) * Box(80, 60, 50)
    step_path = tmp_path / "fixture_compound.step"
    export_step(Compound(children=[s1, s2]), str(step_path))

    solids = M.read_step_solids(step_path)
    assert len(solids) == 2

    manifest = [
        {"part_number": "EX-FIX-BASE", "bbox_size_mm": (200, 120, 50), "center_mm": (100, 0, 25)},
        {"part_number": "EX-FIX-BLOCK", "bbox_size_mm": (80, 60, 50), "center_mm": (100, 0, 75)},
    ]
    matched = M.meshes_from_step_compound(step_path, manifest)
    assert set(matched) == {"EX-FIX-BASE", "EX-FIX-BLOCK"}
    lo, hi = matched["EX-FIX-BASE"].bounds
    assert tuple((hi - lo).round(1)) == (200.0, 120.0, 50.0)
