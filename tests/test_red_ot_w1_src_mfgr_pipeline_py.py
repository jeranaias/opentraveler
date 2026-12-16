"""Regression tests for REM-OT-1465, REM-OT-1463, REM-OT-1464, REM-OT-1462 in mfgr.pipeline."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mfgr import pipeline
from mfgr.model import (
    BBox,
    Confidence,
    DraftStatus,
    Drawing,
    Feature,
    FeatureKind,
    PartGeometry,
    PartInput,
    ShopConfig,
    StockKind,
    TitleBlockOptions,
    Vec3,
    WorkCenter,
    approval_hash,
)


def _shop() -> ShopConfig:
    return ShopConfig(
        name="pipe-shop",
        work_centers=[
            WorkCenter(
                id="RTR-1",
                name="Router",
                process_id="P-RTR",
                process_name="Route",
                kind="router",
                max_envelope_mm=(2000.0, 1000.0, 200.0),
                labor_rate_per_hr=60.0,
                machine_rate_per_hr=25.0,
                default_setup_min=10.0,
            ),
            WorkCenter(
                id="INSP-1",
                name="Inspect",
                process_id="P-INSP",
                process_name="Inspect",
                kind="inspect",
                max_envelope_mm=(2000.0, 1000.0, 200.0),
                labor_rate_per_hr=50.0,
                machine_rate_per_hr=5.0,
                default_setup_min=5.0,
            ),
            WorkCenter(
                id="PACK-1",
                name="Pack",
                process_id="P-PACK",
                process_name="Pack",
                kind="pack",
                max_envelope_mm=(2000.0, 1000.0, 200.0),
                labor_rate_per_hr=40.0,
                machine_rate_per_hr=2.0,
                default_setup_min=5.0,
            ),
        ],
        materials=[],
    )


def _geo_with_weldment(step_path: str) -> PartGeometry:
    conf = Confidence(score=0.95, ready=True)
    _ = conf
    return PartGeometry(
        source_file=step_path,
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=120.0, y=60.0, z=6.0)),
        volume_mm3=43200.0,
        surface_area_mm2=16560.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=True,
        sheet_thickness_mm=6.0,
        stock=StockKind.plate,
        stock_size_mm=(126.0, 66.0, 8.0),
        removed_volume_mm3=23328.0,
        features=[
            Feature(id="F001", kind=FeatureKind.gusset, params={"thickness": 6.0}),
            Feature(id="F002", kind=FeatureKind.through_hole, params={"diameter": 5.0, "count": 1}),
        ],
        obb_size_mm=(120.0, 60.0, 6.0),
    )


# ---------- REM-OT-1465: cut_dxf_path / cut_dxf containment in part_from_meta ----------


@pytest.mark.parametrize(
    "bad_val",
    [
        "../../etc/passwd",
        "sub/../../secret.dxf",
        "/etc/passwd",
        r"C:\Windows\System32\evil.dxf",
    ],
)
def test_part_from_meta_rejects_escaping_cut_dxf_paths(tmp_path: Path, bad_val: str) -> None:
    up_dir = tmp_path / "uploads" / "job1"
    up_dir.mkdir(parents=True)
    step = up_dir / "part.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")

    with pytest.raises(ValueError, match="escapes|traversal"):
        pipeline.part_from_meta({"part_number": "P-1", "cut_dxf_path": bad_val}, str(step))

    with pytest.raises(ValueError, match="escapes|traversal"):
        pipeline.part_from_meta({"part_number": "P-1", "cut_dxf": bad_val}, str(step))


def test_part_from_meta_allows_upload_contained_cut_dxf_paths(tmp_path: Path) -> None:
    up_dir = tmp_path / "uploads" / "job2"
    (up_dir / "nested").mkdir(parents=True)
    step = up_dir / "part.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")

    p_rel = pipeline.part_from_meta({"part_number": "P-1", "cut_dxf_path": "nested/cut.dxf"}, str(step))
    assert p_rel.cut_dxf_path == "nested/cut.dxf"

    in_root_abs = str((up_dir / "in_root.dxf").resolve())
    p_abs = pipeline.part_from_meta({"part_number": "P-1", "cut_dxf": in_root_abs}, str(step))
    assert p_abs.cut_dxf_path == "in_root.dxf"


# ---------- REM-OT-1463: redraw keeps draft.json in sync with drawing.json ----------


def test_redraw_updates_draft_json_and_voids_stale_approval(tmp_path: Path) -> None:
    up = tmp_path / "part.step"
    up.write_text("ISO-10303-21;", encoding="utf-8")
    out = tmp_path / "out"
    shop = _shop()
    part = PartInput(part_number="RDR-1", revision="A", description="Panel", material="Glass/foam", quantity=4,
                     step_path=str(up), process_family="routed_panel")
    counter = {"n": 0}

    def _analyze(sp, od):
        return _geo_with_weldment(sp)

    def _draw(p, sp, g, plan, od, notes=None, options=None):
        counter["n"] += 1
        return Drawing(
            part_number=p.part_number,
            revision=p.revision,
            views=["front"] if counter["n"] == 1 else ["front", "top"],
            dimensions=[],
            svg_path=str(Path(od) / f"dwg_{counter['n']}.svg"),
            pdf_path=str(Path(od) / f"dwg_{counter['n']}.pdf"),
            dxf_path=str(Path(od) / f"dwg_{counter['n']}.dxf"),
            confidence=Confidence(score=0.95, ready=True),
        )

    stages = pipeline.Stages(analyze=_analyze, draft_drawing=_draw, shop=lambda: shop, history=lambda: None)
    d = pipeline.run(part, out, stages=stages, shop=shop)
    signed = d.model_copy(
        update={
            "status": DraftStatus.approved,
            "approved_by": "j.engineer",
            "approved_at": "2026-12-01T10:00:00Z",
        }
    )
    signed = signed.model_copy(update={"approval_sha256": approval_hash(signed)})

    new_drw = pipeline.redraw(signed, out, stages=stages)
    assert new_drw.views == ["front", "top"]

    disk_draft = json.loads((out / "draft.json").read_text(encoding="utf-8"))
    disk_drawing = json.loads((out / "drawing.json").read_text(encoding="utf-8"))
    assert disk_draft["drawing"] == disk_drawing
    assert disk_draft["drawing"]["svg_path"] == "dwg_2.svg"
    assert disk_draft["drawing"]["views"] == ["front", "top"]
    # Changing drawing on an approved draft must not keep the stale signature bound to the old drawing
    assert disk_draft["status"] == "in_review"
    assert disk_draft["approval_sha256"] is None


# ---------- REM-OT-1464: drawing_options with shop=None ----------


def test_drawing_options_with_shop_none_and_show_mass_does_not_crash(monkeypatch) -> None:
    monkeypatch.setattr(pipeline, "TitleBlockOptions", lambda: TitleBlockOptions(show_mass=True))
    part = PartInput(part_number="NOM-1", revision="A", description="Bracket", material="6061-T6")
    geo = _geo_with_weldment("part.step")

    opts = pipeline.drawing_options(part, geo, None)
    assert ("MASS", "-") in opts["title_extra"]

    part_with_mass = part.model_copy(update={"mass_kg": 0.25})
    opts2 = pipeline.drawing_options(part_with_mass, geo, None)
    assert ("MASS", "0.250 kg") in opts2["title_extra"]


# ---------- REM-OT-1462: geometry.json matches Draft.geometry after family transform ----------


def test_geometry_json_matches_draft_geometry_after_family_transform(tmp_path: Path) -> None:
    step = tmp_path / "panel.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")
    out = tmp_path / "out"
    shop = _shop()
    part = PartInput(part_number="FAM-1", revision="A", description="Panel", material="Glass/foam", quantity=4,
                     step_path=str(step), process_family="routed_panel")

    def _draw(p, sp, g, plan, od, notes=None, options=None):
        return Drawing(
            part_number=p.part_number,
            revision=p.revision,
            views=["front"],
            dimensions=[],
            svg_path=str(Path(od) / "d.svg"),
            pdf_path=str(Path(od) / "d.pdf"),
            dxf_path=str(Path(od) / "d.dxf"),
            confidence=Confidence(score=0.95, ready=True),
        )

    stages = pipeline.Stages(
        analyze=lambda sp, od: _geo_with_weldment(sp),
        draft_drawing=_draw,
        shop=lambda: shop,
        history=lambda: None,
    )
    d = pipeline.run(part, out, stages=stages, shop=shop)

    geo_stage = json.loads((out / "geometry.json").read_text(encoding="utf-8"))
    draft_disk = json.loads((out / "draft.json").read_text(encoding="utf-8"))
    assert geo_stage == draft_disk["geometry"]
    # Confirm the family transform (gusset stripped, removed_volume_mm3 == 0, stock == sheet) is in geometry.json
    assert [f["id"] for f in geo_stage["features"]] == ["F002"]
    assert geo_stage["removed_volume_mm3"] == 0.0
    assert geo_stage["stock"] == "sheet"
    assert d.geometry.stock == StockKind.sheet
