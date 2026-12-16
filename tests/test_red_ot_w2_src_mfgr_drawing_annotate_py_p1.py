"""Regression tests for Wave 2 annotate.py Pass 1 findings."""

from __future__ import annotations

from dataclasses import fields
from types import SimpleNamespace

import numpy as np

from mfgr.drawing.annotate import Ann, Builder, Orientation, Val, fit_of
from mfgr.drawing.views import View
from mfgr.model import BBox, Characteristic, Confidence, Feature, FeatureKind, PartGeometry, SamplingRule, StockKind, Vec3


def _char(desc: str, *, nom: float = 10.0, plus: float = 0.2, minus: float = 0.05) -> Characteristic:
    return Characteristic(
        id="C001",
        description=desc,
        nominal=nom,
        plus=plus,
        minus=minus,
        unit="mm",
        gauge="caliper",
        sampling=SamplingRule(kind="first_last"),
        confidence=Confidence(score=0.95, ready=True),
    )


def _sheet_geo() -> PartGeometry:
    return PartGeometry(
        source_file="sheet.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=100.0, y=50.0, z=1.5)),
        volume_mm3=7500.0,
        surface_area_mm2=10450.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=True,
        sheet_thickness_mm=1.5,
        stock=StockKind.sheet,
        stock_size_mm=(100.0, 50.0, 1.5),
        removed_volume_mm3=0.0,
        features=[],
    )


def test_remain_branch_swaps_tolerance_signs_explicitly():
    """REM-OT-0612: Remain size converts +plus/-minus depth into +minus/-plus on remaining thickness."""
    c = _char("Keyseat depth 10", nom=10.0, plus=0.2, minus=0.05)
    v = Val(10.0, remain=30.0, chars=[c], kind="explicit")
    assert v.render() == "20 +0.05/-0.2"


def test_fit_of_whitelists_iso_fits_and_rejects_radius_chamfer_tokens():
    """REM-OT-0609: Genuine ISO 286 fits match; radius/chamfer/temper/feature tokens do not."""
    assert fit_of(_char("Bearing bore dia 25 H7")) == "H7"
    assert fit_of(_char("Shaft journal dia 30 j5")) == "j5"
    assert fit_of(_char("Keyway width 8 JS9")) == "JS9"
    assert fit_of(_char("Hub bore [25 H8]")) == "H8"

    for desc in (
        "Corner radius R3",
        "Edge chamfer C2",
        "Slot temper T4",
        "Body 6061-T6",
        "Feature F2",
        "Thread M8",
        "Corner fillet R8",
    ):
        assert fit_of(_char(desc)) is None, desc


def test_text_lines_is_pure_and_does_not_mutate_ref_flags():
    """REM-OT-0606: Calling text_lines() repeatedly never mutates Ann.ref or Val.ref."""
    c = _char("Width", nom=20.0, plus=0.1, minus=0.1)
    v = Val(20.0, chars=[c], ref=False)
    ann = Ann("D1", "linear", "front", [[v]], ref=True, basic=True)
    first = ann.text_lines()
    assert ann.ref is True
    assert v.ref is False
    ann.basic = False
    second = ann.text_lines()
    third = ann.text_lines()
    assert second == ["(20)"]
    assert third == second
    assert first == ["20 ±0.1"]
    assert ann.ref is True
    assert v.ref is False


def test_sheet_build_handles_char_with_none_label_and_description(caplog):
    """REM-OT-0610: Empty/None label and description in plan_chars must not crash Builder.build()."""
    geo = _sheet_geo()
    v_front = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
                   bbox=(0.0, 0.0, 100.0, 1.5))
    v_top = View("top", np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, -1.0]),
                 bbox=(0.0, 0.0, 100.0, 50.0))
    b = Builder(geo, {"front": v_front, "top": v_top},
                Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "sheet"))
    b.set_plan([SimpleNamespace(id="C001", feature_id=None, label=None, description=None)])
    b.build()
    assert any("empty label and description" in rec.message for rec in caplog.records)


def test_ann_declares_overall_linear_field():
    """REM-OT-0607: Ann dataclass formally declares overall_linear with default None."""
    assert any(f.name == "overall_linear" for f in fields(Ann))
    assert Ann("D1", "linear", "front", []).overall_linear is None


def test_turned_thread_skips_non_positive_minor_radius(caplog):
    """REM-OT-0613: Impossible pitch yielding rmin <= 0 skips minor thread line instead of flipping."""
    ft = Feature(
        id="F001",
        kind=FeatureKind.turned_diameter,
        face_ids=[1],
        params={"diameter": 2.0, "length": 10.0},
        axis=Vec3(x=1.0, y=0.0, z=0.0),
        location=Vec3(x=5.0, y=0.0, z=0.0),
    )
    geo = PartGeometry(
        source_file="shaft.step",
        bbox=BBox(min=Vec3(x=0.0, y=-1.0, z=-1.0), max=Vec3(x=10.0, y=1.0, z=1.0)),
        volume_mm3=31.4,
        surface_area_mm2=70.0,
        face_count=3,
        is_rotational=True,
        is_sheet_metal=False,
        stock=StockKind.bar_round,
        stock_size_mm=(10.0, 2.0, 2.0),
        removed_volume_mm3=0.0,
        features=[ft],
    )
    v_front = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
                   bbox=(0.0, -1.0, 10.0, 1.0))
    v_front.lines_v = [(0.0, 1.0, 10.0, 1.0), (0.0, -1.0, 10.0, -1.0), (0.0, -1.0, 0.0, 1.0), (10.0, -1.0, 10.0, 1.0)]
    v_right = View("right", np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]),
                   bbox=(-1.0, -1.0, 1.0, 1.0))
    b = Builder(geo, {"front": v_front, "right": v_right},
                Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "rotational"))
    c = Characteristic(
        id="C001",
        description="External thread M2x2.0",
        nominal=2.0,
        plus=0.0,
        minus=0.0,
        unit="mm",
        gauge="ring_gauge",
        feature_id="F001",
        sampling=SamplingRule(kind="first_last"),
        confidence=Confidence(score=0.95, ready=True),
    )
    b.plan_chars = [c]
    b.turned()
    assert b.thread_lines == []
    assert any("invalid pitch/minor radius" in rec.message for rec in caplog.records)


def test_hole_lines_logs_blind_hole_without_depth_and_marks_thru(caplog):
    """REM-OT-0617: _hole_lines documents & logs blind_hole with depth=None rather than failing."""
    geo = _sheet_geo()
    v_top = View("top", np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, -1.0]),
                 bbox=(0.0, 0.0, 100.0, 50.0))
    b = Builder(geo, {"top": v_top}, Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "sheet"))
    ft = Feature(
        id="F001",
        kind=FeatureKind.blind_hole,
        face_ids=[1],
        params={"diameter": 6.0},
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=10.0, y=10.0, z=0.0),
    )
    lines = b._hole_lines(ft, 1)
    assert any("THRU" in str(p) for ln in lines for p in ln)
    assert any("through-hole semantics" in rec.message for rec in caplog.records)


def test_keyway_gap_handles_wide_keyway_without_asin_domain_error():
    """REM-OT-0614: Wide keyway width >= bore diameter must not trigger math.asin domain errors."""
    bore = Feature(
        id="F001",
        kind=FeatureKind.through_hole,
        face_ids=[1],
        params={"diameter": 10.0, "keyed": 1.0},
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=0.0, y=0.0, z=0.0),
    )
    kw = Feature(
        id="F002",
        kind=FeatureKind.slot,
        face_ids=[2],
        params={"keyway": 1.0, "internal": 1.0, "width": 25.0},
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=5.0, y=0.0, z=0.0),
    )
    geo = PartGeometry(
        source_file="hub.step",
        bbox=BBox(min=Vec3(x=-20.0, y=-20.0, z=-5.0), max=Vec3(x=20.0, y=20.0, z=5.0)),
        volume_mm3=5000.0,
        surface_area_mm2=2500.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.bar_round,
        stock_size_mm=(40.0, 40.0, 10.0),
        removed_volume_mm3=500.0,
        features=[bore, kw],
    )
    v_top = View("top", np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, -1.0]),
                 bbox=(-20.0, -20.0, 20.0, 20.0))
    v_front = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
                   bbox=(-20.0, -5.0, 20.0, 5.0))
    b = Builder(geo, {"top": v_top, "front": v_front},
                Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "prismatic"))
    b.holes_and_pockets()
    callouts = [a for a in b.anns if a.kind == "callout" and "F001" in [fid for v in a.values() for fid in v.feature_ids]]
    assert callouts and callouts[0].gap is not None and callouts[0].gap[2] == 98.0
