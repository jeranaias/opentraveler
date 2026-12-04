"""Clean-room tests for Assembly Drawing multi-sheet Parts List & Note overflow,
general tolerances matching shop.drafting, real assembly revision, draft_watermark=False,
iso vs scaled ortho views, >= 10 mm balloon separation, consumable 'NOT SHOWN' &
standalone spec sheets, and strict exact PN-to-body lookup."""

from __future__ import annotations

import math
from pathlib import Path

from mfgr.assembly import drawing, mesh as M
from mfgr.assembly.model import AsmItem, AsmOp, AssemblyDraft, Bom, BomLine, Consume
from mfgr.drawing.sheet import Circle
from mfgr.model import DraftingProfile, ShopConfig, TitleBlockOptions, ToleranceStep
from mfgr.routing.shop import demo_shop


def _complex_assembly(n_notes: int = 35, revision: str = "B.1"):
    root = "EX-MAIN-900"
    items = {
        root: AsmItem(part_number=root, revision=revision, description="Main Airframe Structure", kind="assembly"),
        "EX-FRM-101": AsmItem(part_number="EX-FRM-101", revision=revision, description="Forward Bulkhead", kind="part"),
        "EX-FRM-102": AsmItem(part_number="EX-FRM-102", revision=revision, description="Aft Bulkhead", kind="part"),
        "EX-SKN-103": AsmItem(part_number="EX-SKN-103", revision=revision, description="Upper Shell Panel", kind="part"),
        "EX-ADH-901": AsmItem(part_number="EX-ADH-901", revision=revision, description="Structural Epoxy Adhesive",
                              kind="consumable", cure_min=180.0, supplier="BondCo", mpn="EPX-900"),
    }
    lines = [
        BomLine(id="L01", parent=root, child="EX-FRM-101", find=1, qty=1.0, unit="ea"),
        BomLine(id="L02", parent=root, child="EX-FRM-102", find=2, qty=1.0, unit="ea"),
        BomLine(id="L03", parent=root, child="EX-SKN-103", find=3, qty=1.0, unit="ea"),
        BomLine(id="L04", parent=root, child="EX-ADH-901", find=4, qty=65.0, unit="g"),
    ]
    bom = Bom(root=root, items=items, lines=lines)
    callouts = [f"Inspect bond gap and alignment at station {k * 25} mm per QA spec" for k in range(1, n_notes + 1)]
    op = AsmOp(
        seq=10, title="Bond primary structure", kind="bond",
        consumes=[Consume(line="L01", qty=1.0), Consume(line="L02", qty=1.0),
                  Consume(line="L03", qty=1.0), Consume(line="L04", qty=65.0)],
        callouts=callouts,
    )
    draft = AssemblyDraft(id="asm_rc11", root=root, revision=revision, ebom=bom, mbom=bom, operations=[op])
    meshes = {
        "EX-FRM-101": M.box(20, 140, 100, (10, 0, 50)),
        "EX-FRM-102": M.box(20, 140, 100, (310, 0, 50)),
        "EX-SKN-103": M.box(320, 140, 10, (160, 0, 105)),
    }
    return draft, meshes


def test_assembly_notes_overflow_eliminates_10_note_cap_and_truncation():
    d, meshes = _complex_assembly(n_notes=35, revision="B.1")
    shop = demo_shop()
    sheets = drawing.assembly_sheets(d, d.root, meshes, shop=shop, date="2026-01-01")
    assert len(sheets) >= 2, "35 notes must overflow cleanly onto continuation Sheet 2+"
    all_texts = [t.s for so in sheets for t in so.sheet.texts()]
    joined = " ".join(all_texts)
    # Every single one of the 35 operation callouts must be present (zero dropped notes!)
    for k in (1, 10, 11, 25, 35):
        assert f"station {k * 25} mm" in joined, f"Note {k} dropped!"
    # Zero ellipsis truncation anywhere & >= 2.50 mm minimum font
    for so in sheets:
        for t in so.sheet.texts():
            assert "…" not in t.s and "..." not in t.s, f"Truncated text: {t.s}"
            assert t.size >= 2.5 - 1e-6, f"Undersized text {t.size} mm: {t.s}"


def test_assembly_general_tolerances_real_rev_and_draft_watermark_false(tmp_path):
    d, meshes = _complex_assembly(n_notes=4, revision="B.1")
    base = demo_shop()
    shop = ShopConfig(
        name=base.name,
        work_centers=base.work_centers,
        materials=base.materials,
        title_block=TitleBlockOptions(owner="TEST CORP", draft_watermark=True),
        drafting=DraftingProfile(
            standard="ISO 2768-mK",
            units="mm",
            linear=[ToleranceStep(up_to_mm=30.0, plus_minus=0.10), ToleranceStep(up_to_mm=120.0, plus_minus=0.25)],
            angles=[ToleranceStep(up_to_mm=None, plus_minus=0.5)],
        ),
    )
    out = drawing.write_drawings(d, meshes, tmp_path, shop=shop, date="2026-01-01", draft_watermark=False)
    svg_txt = out["svg"][0].read_text(encoding="utf-8")
    assert "B.1" in svg_txt  # real assembly revision stamped (never hardcoded 'A')
    assert "ISO 2768-MK" in svg_txt
    assert "±0.10 mm" in svg_txt and "±0.25 mm" in svg_txt
    assert ">DRAFT<" not in svg_txt  # draft_watermark=False honored cleanly


def test_assembly_iso_omits_projection_symbol_and_ortho_draws_scaled_sta_wl_bl():
    d, meshes = _complex_assembly(n_notes=3, revision="B")
    shop = demo_shop()

    # Isometric-only sheet: MUST NOT emit 3rd-angle orthographic projection cone
    iso_sheets = drawing.assembly_sheets(d, d.root, meshes, shop=shop, date="2026-01-01", projection="iso")
    assert not any(isinstance(p, Circle) and p.owner == "title" for p in iso_sheets[0].sheet.prims)

    # Orthographic sheet: scaled views + STA 0 / WL 0 / BL 0 datum axes + 3rd-angle projection symbol
    ortho_sheets = drawing.assembly_sheets(d, d.root, meshes, shop=shop, date="2026-01-01", projection="ortho")
    sh = ortho_sheets[0].sheet
    txts = {t.s for t in sh.texts()}
    assert {"STA 0", "WL 0", "BL 0"} <= txts
    assert any(isinstance(p, Circle) and p.owner == "title" for p in sh.prims)
    assert any("ORTHOGRAPHIC VIEWS  SCALE 1:" in s for s in txts)


def test_balloon_min_10mm_separation_zero_silhouette_overlap_and_consumables(tmp_path):
    # Crowded anchors near one corner -> place_balloons must keep all centers >= 10 mm apart & outside silhouette
    anchors = [(i, 120.0 + i * 0.5, 120.0 + i * 0.3, f"L{i}") for i in range(1, 9)]
    ext = (100.0, 100.0, 180.0, 160.0)
    box = (20.0, 20.0, 240.0, 260.0)
    placed = drawing.place_balloons(anchors, ext, box, r=4.0, min_sep=10.0, avoid_silhouette=True)
    pts = [p for _, p in placed]
    for i in range(len(pts)):
        # Outside silhouette box (ext)
        bx, by = pts[i]
        inside_sil = (ext[0] - 3.9 < bx < ext[2] + 3.9) and (ext[1] - 3.9 < by < ext[3] + 3.9)
        assert not inside_sil, f"balloon {i + 1} overlaps silhouette at {(bx, by)}"
        for j in range(i + 1, len(pts)):
            dist = math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
            assert dist >= 10.0 - 1e-2, f"balloons {i + 1} and {j + 1} only {dist:.2f} mm apart (< 10 mm)"

    # Consumables marked 'NOT SHOWN' in Parts List AND standalone spec sheets generated
    d, meshes = _complex_assembly(n_notes=2, revision="B")
    sheets = drawing.assembly_sheets(d, d.root, meshes, shop=demo_shop(), date="2026-01-01")
    pl_descs = [r["description"] for r in sheets[0].lines if r["part_number"] == "EX-ADH-901"]
    assert pl_descs and "NOT SHOWN" in pl_descs[0]

    specs = drawing.write_consumable_spec_sheets(d, tmp_path, shop=demo_shop(), date="2026-01-01")
    assert len(specs) == 1 and specs[0]["part_number"] == "EX-ADH-901"
    assert Path(specs[0]["svg"]).is_file() and Path(specs[0]["pdf"]).is_file() and Path(specs[0]["dxf"]).is_file()


def test_strict_pn_to_body_lookup_rejects_substring_injection():
    m_wrong1 = M.box(50, 50, 50)
    m_wrong2 = M.box(80, 80, 80)
    m_exact = M.box(10, 10, 10)
    # Substring-only keys MUST NOT match!
    assert drawing.match_body_for_pn("SMPL-100", {"SMPL-100-ALT": m_wrong1, "SUB-SMPL-100": m_wrong2}) is None
    # Exact canonical key matches cleanly
    assert drawing.match_body_for_pn("SMPL-100", {"SMPL-100-ALT": m_wrong1, "SMPL-100": m_exact}) is m_exact
