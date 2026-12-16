"""Tests and golden snapshot for manufacturing nest layout drawings (mfgr.drawing.nest).

Refresh the golden after an intended change with:
    MFGR_UPDATE_GOLDEN=1 pytest tests/test_nest_drawing.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from mfgr.drawing.export import read_dxf_texts
from mfgr.drawing.nest import (
    CutStep,
    NestDocument,
    NestInput,
    NestPart,
    check_nest,
    load_nest_dxf,
    nest_sheet,
    parse_nest_dxf,
    plan_cut_order,
    repack_nest_to_bed,
    write_nest_dxf,
    write_nest_layout,
)
from mfgr.drawing.nest_example import example_nest
from mfgr.drawing_lint import Config, lint, read_svg
from mfgr.drawing_lint.rules import largest_view_width_share
from mfgr.model import Drawing
from mfgr.routing.shop import demo_shop

GOLDEN = Path(__file__).parent / "golden" / "nest" / "example_nest.json"
UPDATE = os.environ.get("MFGR_UPDATE_GOLDEN") == "1"


def test_nest_document_is_separate_from_part_drawing():
    res = nest_sheet(example_nest(), shop=demo_shop())
    assert isinstance(res.document, NestDocument)
    assert not isinstance(res.document, Drawing)
    assert res.document.doc_type == "nest_layout"


def test_nest_dxf_write_and_roundtrip_ingest(tmp_path):
    import ezdxf

    src = example_nest()
    dxf_path = write_nest_dxf(src, tmp_path / "master_nest.dxf", saved_by="Example Manufacturing")
    assert dxf_path.is_file()
    raw_dxf = dxf_path.read_text(encoding="utf-8", errors="ignore")
    assert "ezdxf" not in raw_dxf.lower(), "Client CAM DXF must not leak third-party ezdxf metadata"
    doc_check = ezdxf.readfile(str(dxf_path))
    assert doc_check.header.get("$LASTSAVEDBY") == "Example Manufacturing"
    assert not doc_check.audit().errors

    loaded = load_nest_dxf(
        dxf_path,
        nest_id=src.nest_id,
        material_code=src.material_code,
        stock_thickness_mm=src.stock_thickness_mm,
        revision=src.revision,
        description=src.description,
        margin_mm=src.margin_mm,
        kerf_mm=src.kerf_mm,
        process=src.process,
        part_map=src.part_map,
    )
    assert loaded.stock_length_mm == pytest.approx(src.stock_length_mm, abs=0.5)
    assert loaded.stock_width_mm == pytest.approx(src.stock_width_mm, abs=0.5)
    assert len(loaded.parts) == len(src.parts)
    by_id = {p.nest_id: p for p in loaded.parts}
    assert set(by_id) == {p.nest_id for p in src.parts}
    # Interior holes, drills and scribes attached to their parent part
    assert len(by_id["P01"].holes) == 2 and len(by_id["P01"].drills) == 4 and len(by_id["P01"].scribes) == 1
    assert by_id["P03"].part_number == "EX-BRK-103" and by_id["P03"].revision == "B"

    # Generating sheet directly from dxf_path works identically
    res = nest_sheet(loaded, shop=demo_shop())
    assert all(c.ok for c in res.document.checks), [(c.id, c.findings) for c in res.document.checks]


def test_nest_layout_outputs_checks_lint_and_golden(tmp_path):
    nest = example_nest()
    res, paths = write_nest_layout(nest, tmp_path, shop=demo_shop(), date="2026-01-01")
    doc = res.document

    assert all(c.ok for c in doc.checks), [(c.id, c.findings) for c in doc.checks if not c.ok]
    assert doc.meets_width_rule and doc.width_share >= 0.40
    assert doc.metrics.part_count == 8
    assert 35.0 < doc.metrics.gross_utilisation_pct < 45.0
    assert 50.0 < doc.metrics.used_utilisation_pct < 60.0
    assert doc.metrics.used_length_mm == pytest.approx(870.0, abs=1.0)
    assert doc.metrics.remnant_length_mm == pytest.approx(330.0, abs=1.0)
    assert doc.metrics.min_part_gap_mm is not None and doc.metrics.min_part_gap_mm >= nest.kerf_mm

    # Inside-before-outside cut order verified
    kinds = [st.kind for st in doc.cut_order]
    assert kinds.index("drill") < kinds.index("scribe") < kinds.index("cutout") < kinds.index("profile")

    # Outputs exist and pass drawing_lint geometry/layout/view-scale checks
    assert paths["svg"].is_file() and paths["pdf"].is_file() and paths["dxf"].is_file()
    assert paths["master_dxf"].is_file() and paths["json"].is_file()
    assert paths["pdf"].read_bytes().startswith(b"%PDF")
    dxf_txt = {t[1] for t in read_dxf_texts(str(paths["dxf"]))}
    assert "EX-NEST-101" in dxf_txt and "STOCK LENGTH 1200" in dxf_txt

    sm = read_svg(str(paths["svg"]))
    assert largest_view_width_share(sm) >= 0.40
    found = lint(str(paths["svg"]), config=Config(view_width_share_min=0.40))
    bad = {v.rule for v in found if v.severity.value in ("critical", "major")}
    assert not bad & {"LAY-13", "LAY-02", "LAY-03", "LAY-04", "LAY-05", "LAY-10", "CON-02"}, found

    # Golden snapshot (strip transient file paths before comparing)
    got = dict(res.summary)
    for k in ("svg_path", "pdf_path", "dxf_path"):
        got[k] = ""
    got.pop("master_dxf_path", None)
    text = json.dumps(got, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    if UPDATE or not GOLDEN.exists():
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(text, encoding="utf-8")
        if not UPDATE:
            pytest.skip(f"wrote new golden {GOLDEN.name}")
        return
    assert json.loads(text) == json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_nest_checks_catch_margin_kerf_mapping_and_order_violations():
    # NST-01: contour violates 10 mm stock margin
    bad01 = example_nest().model_copy(deep=True)
    bad01.parts[0].outer = [(2.0, 2.0), (100.0, 2.0), (100.0, 100.0), (2.0, 100.0)]
    c01 = {c.id: c for c in nest_sheet(bad01).document.checks}["NST-01"]
    assert not c01.ok and any("P01" in f for f in c01.findings)

    # NST-02: two parts closer than 6 mm kerf
    bad02 = example_nest().model_copy(deep=True)
    bad02.parts[1].outer = [(15.0, 277.0), (355.0, 277.0), (355.0, 560.0), (15.0, 560.0)]  # 2 mm from P01 top 275
    c02 = {c.id: c for c in nest_sheet(bad02).document.checks}["NST-02"]
    assert not c02.ok and any("P01" in f and "P02" in f for f in c02.findings)

    # NST-03: unmapped part with no released part number / revision
    bad03 = example_nest().model_copy(deep=True)
    bad03.part_map.pop("P08")
    c03 = {c.id: c for c in nest_sheet(bad03).document.checks}["NST-03"]
    assert not c03.ok and any("P08" in f for f in c03.findings)

    # NST-05: interior cutout scheduled after outer profile
    src = example_nest()
    parts = [p.model_copy(update={"part_number": src.part_map[p.nest_id].part_number,
                                  "revision": src.part_map[p.nest_id].revision}) for p in src.parts]
    steps, _ = plan_cut_order(parts)
    # Swap first cutout and last profile to break inside-before-outside
    bad_steps = [
        CutStep(order=1, kind="profile", nest_id="P01", part_number="EX-PLT-101", start_xy=(15.0, 15.0)),
        CutStep(order=2, kind="cutout", nest_id="P01", part_number="EX-PLT-101", start_xy=(65.0, 65.0)),
    ]
    c05 = {c.id: c for c in check_nest(src, [parts[0]], bad_steps)}["NST-05"]
    assert not c05.ok and any("scheduled after outer profile" in f for f in c05.findings)


def test_parse_nest_dxf_split_strip_pairing_and_warp_alignment(tmp_path):
    """Two-pass spatial point-in-polygon matching pairs split strips (G10A/G10B) without
    stealing neighbour labels, and repack aligns oblique spar scribes to 0 deg sheet +X."""
    import math

    import ezdxf

    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (3000, 0), (3000, 1500), (0, 1500)], close=True, dxfattribs={"layer": "SHEET"})
    # Oblique wing skin rotated +45 deg with a 700 mm spar scribe line
    c45, s45 = math.cos(math.radians(45)), math.sin(math.radians(45))
    skin_local = [(0, 0), (800, 0), (800, 300), (0, 300)]
    skin_pts = [(400 + x * c45 - y * s45, 200 + x * s45 + y * c45) for x, y in skin_local]
    msp.add_lwpolyline(skin_pts, close=True, dxfattribs={"layer": "CUT"})
    sc_pts = [(400 + x * c45 - 150 * s45, 200 + x * s45 + 150 * c45) for x in (50, 750)]
    msp.add_lwpolyline(sc_pts, close=False, dxfattribs={"layer": "SCRIBE"})
    msp.add_text("G01 Wing skin R", height=10, dxfattribs={"layer": "LABEL", "insert": (400 + 300 * c45 - 150 * s45, 200 + 300 * s45 + 150 * c45)})

    # Split narrow cap strip (fwd unlabeled 500x17 + aft labeled 540x17 at same Y) + nearby neighbor strip
    msp.add_lwpolyline([(1500, 200), (2000, 200), (2000, 217), (1500, 217)], close=True, dxfattribs={"layer": "CUT"})
    msp.add_lwpolyline([(2120, 200), (2660, 200), (2660, 217), (2120, 217)], close=True, dxfattribs={"layer": "CUT"})
    msp.add_text("G10 Stub rib cap L", height=8, dxfattribs={"layer": "LABEL", "insert": (2300, 208)})
    msp.add_lwpolyline([(1500, 232), (2400, 232), (2400, 249), (1500, 249)], close=True, dxfattribs={"layer": "CUT"})
    msp.add_text("G28 Joint rib cap L", height=8, dxfattribs={"layer": "LABEL", "insert": (1800, 240)})

    # Symmetric twin pair where one is rotated 90 deg
    msp.add_lwpolyline([(1500, 400), (1830, 400), (1830, 728), (1500, 728)], close=True, dxfattribs={"layer": "CUT"})
    msp.add_text("G33 Tip fin R", height=8, dxfattribs={"layer": "LABEL", "insert": (1660, 560)})
    msp.add_lwpolyline([(1900, 400), (2228, 400), (2228, 730), (1900, 730)], close=True, dxfattribs={"layer": "CUT"})
    msp.add_text("G35 Tip fin L", height=8, dxfattribs={"layer": "LABEL", "insert": (2060, 560)})

    dxf_p = tmp_path / "g1_synth.dxf"
    doc.saveas(str(dxf_p))

    _, _, parsed = parse_nest_dxf(dxf_p, prefix="G")
    by_id = {p["nest_id"]: p for p in parsed}
    assert set(by_id) == {"G01", "G10A", "G10B", "G28", "G33", "G35"}
    assert by_id["G10A"]["base_code"] == "G10" and "fwd seg" in by_id["G10A"]["label_desc"]
    assert by_id["G10B"]["base_code"] == "G10" and "aft seg" in by_id["G10B"]["label_desc"]

    packed = repack_nest_to_bed(parsed, stock_length_mm=2500.0, stock_width_mm=1250.0,
                                align_warp_by_scribes=True, align_symmetric_twins=True)
    flat = {p["nest_id"]: p for sh in packed for p in sh}
    # Oblique skin rotated ~-45 deg so bbox shrinks to ~800x300 aligned with sheet +X
    assert abs(flat["G01"]["w"] - 800.0) < 2.0 and abs(flat["G01"]["h"] - 300.0) < 2.0
    # G35 rotated 90 deg to match G33 (330 x 328)
    assert abs(flat["G35"]["w"] - 330.0) < 1.0 and abs(flat["G35"]["h"] - 328.0) < 1.0


def test_asme_nest_sheet_dense_narrow_strips_passes_nst04_and_rubric_blocks(tmp_path):
    """Dense narrow strips on an ASME Rev B composite nest must pass NST-04 with external
    leaders, >= 2.50 mm font everywhere, zero ellipsis, Revision block, Notes, Legend, and Warp."""
    import re

    parts = [
        NestPart(
            nest_id=f"G{i + 1:02d}",
            part_number=f"SMPL-STR-20{i + 1}-F",
            revision="A" if i % 2 == 0 else "B",
            description=f"Rib {i + 1} cap strip (0.68 mm for SMPL-STR-20{i + 1}-F)",
            outer=[(20.0, 20.0 + i * 32.0), (420.0, 20.0 + i * 32.0),
                   (420.0, 37.0 + i * 32.0), (20.0, 37.0 + i * 32.0)],
            scribes=[[(40.0, 28.5 + i * 32.0), (400.0, 28.5 + i * 32.0)]] if i == 0 else [],
            drills=[(60.0, 28.5 + i * 32.0, 3.2)] if i == 0 else [],
        )
        for i in range(6)
    ]
    ni = NestInput(
        nest_id="SMPL-NEST-TEST",
        revision="B",
        description="CNC Nest Layout Test — 0.68 mm Composite Strips",
        project="DEMO-AIRFRAME",
        material_code="EX-MAT-102",
        stock_length_mm=2500.0,
        stock_width_mm=1250.0,
        stock_thickness_mm=0.68,
        margin_mm=10.0,
        kerf_mm=3.175,
        parts=parts,
        cam_dxf="SMPL-NEST-TEST_B.dxf",
        warp_direction="0° WARP (SHEET +X, ±3°)",
        status="CHECK PRINT",
        notes=["PEEL PLY ON INNER BOND FACE ONLY. RELEASE STATUS: CHECK PRINT."],
    )
    res, paths = write_nest_layout(ni, tmp_path, shop=demo_shop(), requested_sheet="A2", date="2026-12-03")
    assert all(c.ok for c in res.document.checks), [(c.id, c.findings) for c in res.document.checks if not c.ok]
    svg_txt = paths["svg"].read_text(encoding="utf-8")
    assert "REVISIONS" in svg_txt
    assert "CHECK PRINT" in svg_txt
    assert "TOOLPATH / LAYER LEGEND" in svg_txt
    assert "0° WARP (SHEET +X, ±3°)" in svg_txt
    assert "NOTES:" in svg_txt
    assert "SMPL-NEST-TEST_B.dxf" in svg_txt
    assert "…" not in svg_txt
    sizes = [float(m) for m in re.findall(r'font-size="([0-9.]+)"', svg_txt)]
    assert sizes and min(sizes) >= 2.50, f"Found font below 2.50 mm: {min(sizes)}"
