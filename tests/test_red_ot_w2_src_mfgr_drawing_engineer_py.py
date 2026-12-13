"""Wave 2 regression tests for engineer.py (OT-W2-DRAWING-ENGINEER-PY)."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import numpy as np

from test_drawing_parts import V, ch, hole

from mfgr.drawing.annotate import Builder, Orientation
from mfgr.drawing.engineer import _find, _from_min_face, _span_of, measure_dims, plate_dims
from mfgr.drawing.views import View
from mfgr.model import BBox, Characteristic, Feature, FeatureKind, Measure, PartGeometry, SamplingRule, Confidence, StockKind


def _ortho_views() -> dict[str, View]:
    front = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]))
    front.bbox = (0.0, 0.0, 120.0, 40.0)
    front.lines_v = [(0.0, 0.0, 120.0, 0.0), (0.0, 40.0, 120.0, 40.0)]
    top = View("top", np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]))
    top.bbox = (0.0, 0.0, 120.0, 80.0)
    top.lines_v = [(0.0, 0.0, 120.0, 0.0), (0.0, 80.0, 120.0, 80.0)]
    right = View("right", np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]))
    right.bbox = (0.0, 0.0, 80.0, 40.0)
    right.lines_v = [(0.0, 0.0, 80.0, 0.0), (0.0, 40.0, 80.0, 40.0)]
    return {"front": front, "top": top, "right": right}


def _builder(feats: list[Feature]) -> Builder:
    geo = PartGeometry(
        source_file="part.step",
        bbox=BBox(min=V(0.0, 0.0, 0.0), max=V(120.0, 80.0, 40.0)),
        volume_mm3=1000.0,
        surface_area_mm2=800.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(120.0, 80.0, 40.0),
        removed_volume_mm3=0.0,
        features=feats,
    )
    orient = Orientation(A=np.array([1.0, 0.0, 0.0]), V=np.array([0.0, 1.0, 0.0]), family="prismatic")
    return Builder(geo, _ortho_views(), orient)


def _ch_with_measure(cid: str, desc: str, nom: float, measure: Measure, *, unit: str = "mm", fids: list[str] | None = None):
    c = Characteristic.model_construct(
        id=cid,
        feature_id=(fids[0] if fids else None),
        feature_ids=list(fids or []),
        description=desc,
        nominal=nom,
        plus=0.1,
        minus=0.1,
        unit=unit,
        gauge="caliper",
        sampling=SamplingRule(kind="first_last"),
        confidence=Confidence(score=0.9, ready=True),
        measure=measure,
    )
    return c


def test_rem_ot_0752_span_of_and_plate_dims_reject_degenerate_and_overlapping_spans(caplog):
    p_bad = Feature(
        id="F001",
        kind=FeatureKind.plate,
        axis=V(0.0, 0.0, 1.0),
        location=V(60.0, 40.0, 10.0),
        params={"face_lo": 15.0, "face_hi": 10.0},
    )
    p_a = Feature(
        id="F002",
        kind=FeatureKind.plate,
        axis=V(0.0, 0.0, 1.0),
        location=V(60.0, 40.0, 10.0),
        params={"face_lo": 0.0, "face_hi": 12.0},
    )
    p_b = Feature(
        id="F003",
        kind=FeatureKind.plate,
        axis=V(0.0, 0.0, 1.0),
        location=V(60.0, 40.0, 14.0),
        params={"face_lo": 10.0, "face_hi": 22.0},
    )
    b = _builder([p_bad, p_a, p_b])
    m_bad = Measure(quantity="size", what="thickness", feature_ids=["F001"], direction="z")
    c_bad = _ch_with_measure("C001", "Degenerate plate", 5.0, m_bad, fids=["F001"])
    with caplog.at_level(logging.WARNING):
        assert _span_of(b, c_bad) is None
    assert "degenerate" in caplog.text.lower() or "invalid" in caplog.text.lower()

    m_gap = Measure(quantity="size", what="gap", feature_ids=["F002", "F003"], direction="z")
    c_gap = _ch_with_measure("C002", "Overlapping gap", 2.0, m_gap, fids=["F002", "F003"])
    assert _span_of(b, c_gap) is None

    before_anns = len(b.anns)
    plate_dims(b, [c_gap], ["front", "right"])
    assert len(b.anns) == before_anns


def test_rem_ot_0751_measure_dims_inch_conversion_and_unsupported_unit_diagnostics():
    p_ok = Feature(
        id="F001",
        kind=FeatureKind.plate,
        axis=V(1.0, 0.0, 0.0),
        location=V(25.4, 40.0, 0.0),
        params={"face_lo": 0.0, "face_hi": 50.8, "extent_z": 40.0},
    )
    b = _builder([p_ok])
    b.reasons = []
    m = Measure(quantity="size", what="thickness", feature_ids=["F001"], direction="x")
    c_in = _ch_with_measure("C001", "Plate span 2.00 in", 2.0, m, unit="in", fids=["F001"])
    c_kg = _ch_with_measure("C002", "Invalid kg span", 2.0, m, unit="kg", fids=["F001"])
    placed = measure_dims(b, [c_in, c_kg], ["front", "top"])
    assert c_in in placed
    assert c_kg not in placed
    assert any("unsupported unit" in r.lower() and "C002" in r for r in b.reasons)


def test_rem_ot_0750_from_min_face_oblique_datum_logs_and_records_reason():
    hole_f = hole("F011", FeatureKind.through_hole, 25.0, 40.0, 20.0, 6.0)
    b = _builder([hole_f])
    b.reasons = []
    b.plan_datums = [
        SimpleNamespace(letter="A", kind="plane", origin=(0.0, 0.0, 0.0), direction=(0.57735, 0.57735, 0.57735)),
    ]
    b.hole_pts = {"front": [(25.0, 20.0, 3.0, "F011")]}
    c_dat = ch("C011", "Hole 1 position X 25.00 from datum A", 25.0, fid="F011")
    c_dat.feature_ids = ["F011"]
    out = _from_min_face(b, c_dat, ["front"])
    assert out is None
    assert any("oblique to all views" in r.lower() for r in b.reasons)


def test_rem_ot_0749_find_rule3_sorted_bisect_finds_offset_within_tolerance():
    b = _builder([])
    # Build >150 parallel horizontal edges in view.lines_v including pair separated by 84.0 mm
    lines = [(0.0, float(i) * 2.0, 100.0, float(i) * 2.0) for i in range(160)]
    lines.append((0.0, 400.0, 100.0, 400.0))
    lines.append((0.0, 484.0, 100.0, 484.0))
    b.views["front"].lines_v = lines
    hit = _find(b, 84.0, ["front"], rules=(3,))
    assert hit is not None
    assert _find(b, 999.5, ["front"], rules=(3,)) is None
