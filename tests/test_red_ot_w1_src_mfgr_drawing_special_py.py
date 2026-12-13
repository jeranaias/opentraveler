"""Regression tests for OT-W1-DRAWING-SPECIAL-PY (REM-OT-0948, 0956, 0958, 0964, 0965)."""

from __future__ import annotations

from types import SimpleNamespace

from mfgr.drawing.sheet import BORDER, Line, Poly, Sheet
from mfgr.drawing.special import (
    _fmt_char_tol,
    _load_buy_views,
    _write_and_verify,
    draft_buy_drawing,
    draft_consumable_drawing,
)
from mfgr.model import BBox, Characteristic, Confidence, InspectionPlan, PartInput, SamplingRule, Vec3


def test_load_buy_views_handles_missing_right_or_front_view(monkeypatch, tmp_path):
    class _V:
        visible = [[(0.0, 0.0), (10.0, 0.0)]]
        size = (10.0, 5.0)

    monkeypatch.setattr(
        "mfgr.drawing.special.choose_orientation",
        lambda *a, **kw: SimpleNamespace(A=(0.0, 0.0, 1.0), V=(0.0, 1.0, 0.0)),
    )
    monkeypatch.setattr("mfgr.geometry._sources.mesh_from_geo", lambda *a, **kw: object())
    monkeypatch.setattr("mfgr.drawing.special.project_mesh_views", lambda *a, **kw: {"front": _V(), "top": _V()})
    monkeypatch.setattr("mfgr.drawing.special._is_faceted_geo", lambda g: True)

    views, names, ok = _load_buy_views(
        PartInput(part_number="P1", revision="A", material="AL"),
        str(tmp_path / "dummy.step"),
        None,
        str(tmp_path),
    )
    # geo is None -> False cleanly
    assert ok is False

    geo_fake = SimpleNamespace(
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=10.0, y=10.0, z=10.0)),
        features=[],
        is_planar_constant_thickness=True,
        largest_flat_axis="+z",
        glb_path=None,
    )
    views, names, ok = _load_buy_views(
        PartInput(part_number="P1", revision="A", material="AL"),
        str(tmp_path / "dummy.step"),
        geo_fake,
        str(tmp_path),
    )
    assert ok is True
    assert names == ["front", "top"]


def test_erp_numbers_preserved_and_null_safe_tol_without_dash_zero(tmp_path):
    assert _fmt_char_tol(SimpleNamespace(plus=None, minus=0.2, unit="mm")) == " (0/-0.2 MM)"
    assert _fmt_char_tol(SimpleNamespace(plus=0.2, minus=0.0, unit=None)) == " (+0.2/0)"
    assert _fmt_char_tol(SimpleNamespace(plus=0.2, minus=None, unit="mm")) == " (+0.2/0 MM)"

    c_asym = Characteristic.model_construct(
        id="C1",
        feature_id=None,
        description="Thread engagement",
        nominal=10.0,
        plus=0.25,
        minus=0.0,
        unit="mm",
        gauge="caliper",
        sampling=SamplingRule(kind="all"),
        critical=False,
        confidence=Confidence(score=1.0, ready=True),
    )
    part = PartInput(
        part_number="../../bad/PN-99",
        revision="../R2",
        description="Valve assembly",
        material="AMS-4928.005",
        mpn="MPN-123.4567",
        supplier="ACME 1.0025 CORP",
        spec="MIL-STD-883.1234",
    )
    plan = InspectionPlan(part_number=part.part_number, revision=part.revision, characteristics=[c_asym])

    out_buy = tmp_path / "buy"
    dwg_buy = draft_buy_drawing(part, "", None, plan, str(out_buy), options={"watermark": "DRAFT"})
    assert dwg_buy.checks["no_overlaps"] is True
    assert dwg_buy.checks["fits_sheet"] is True
    assert dwg_buy.checks["views_present"] is True
    assert dwg_buy.confidence.ready is True
    svg_buy = open(dwg_buy.svg_path, encoding="utf-8").read()
    assert "MPN-123.4567" in svg_buy
    assert "MIL-STD-883.1234" in svg_buy
    assert "ACME 1.0025 CORP" in svg_buy
    assert "/-0)" not in svg_buy
    assert "+0.25/0 MM" in svg_buy
    from pathlib import Path

    assert Path(dwg_buy.svg_path).resolve().is_relative_to(out_buy.resolve())
    assert ".." not in Path(dwg_buy.svg_path).name

    out_con = tmp_path / "con"
    dwg_con = draft_consumable_drawing(part, None, plan, str(out_con))
    svg_con = open(dwg_con.svg_path, encoding="utf-8").read()
    assert "AMS-4928.005" in svg_con
    assert "MPN-123.4567" in svg_con
    assert "/-0)" not in svg_con


def test_write_and_verify_computes_real_fits_sheet_and_views_present(tmp_path):
    sh = Sheet(width=420.0, height=297.0, size_name="A3")
    sh.add(Poly([(10, 10), (410, 10), (410, 287), (10, 287)], layer=BORDER, style="border", closed=True))
    sh.add(Line(50.0, 50.0, 500.0, 50.0, owner="view:front"))  # spills past width 420 -> fits_sheet=False
    part = PartInput(part_number="OVF-1", revision="A", material="AL")
    plan = InspectionPlan(part_number="OVF-1", revision="A", characteristics=[])
    dwg = _write_and_verify(sh, part, plan, [], [], str(tmp_path / "ver"), "A3", 1.0, None, None)
    assert dwg.checks["fits_sheet"] is False
    assert dwg.checks["views_present"] is False
    assert dwg.confidence.ready is False
    assert dwg.confidence.score < 1.0
