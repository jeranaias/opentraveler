"""Regression tests for Wave 2 gdt.py Pass 2 findings."""

from __future__ import annotations

import numpy as np

from mfgr.drawing.annotate import Ann, Builder, Orientation, Val
from mfgr.drawing.gdt import Fcf, Gdt
from mfgr.drawing.views import View
from mfgr.model import BBox, Datum, PartGeometry, StockKind, Vec3


def _geo() -> PartGeometry:
    return PartGeometry(
        source_file="gdt_p2.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=100.0, y=60.0, z=20.0)),
        volume_mm3=120000.0,
        surface_area_mm2=18400.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(100.0, 60.0, 20.0),
        removed_volume_mm3=0.0,
        features=[],
    )


def _builder(geo: PartGeometry | None = None) -> Builder:
    geo = geo or _geo()
    v_front = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
                   bbox=(0.0, 0.0, 100.0, 20.0))
    v_front.lines_v = [(0.0, 0.0, 100.0, 0.0), (0.0, 20.0, 100.0, 20.0), (0.0, 0.0, 0.0, 20.0),
                       (100.0, 0.0, 100.0, 20.0)]
    v_top = View("top", np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, -1.0]),
                 bbox=(0.0, 0.0, 100.0, 60.0))
    v_top.lines_v = [(0.0, 0.0, 100.0, 0.0), (0.0, 60.0, 100.0, 60.0), (0.0, 0.0, 0.0, 60.0),
                     (100.0, 0.0, 100.0, 60.0)]
    return Builder(geo, {"front": v_front, "top": v_top},
                   Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "prismatic"))


def test_ordinate_datums_uses_preindexed_ordinates_without_quadratic_scan():
    """REM-OT-0785: _ordinate_datums places datum boxes cleanly using per-(view, axis) index."""
    b = _builder()
    b.datum_faces = [("top", "x", 0.0), ("top", "y", 0.0)]
    for i in range(40):
        b.add(Ann(b.nid("O"), "ordinate", "top", [[Val(float(i + 1))]], axis="y", datum=0.0,
                  p1=(2.0 * (i + 1), 30.0)))
    b.add(Ann(b.nid("O"), "ordinate", "top", [[Val(0.0)]], axis="x", datum=0.0, p1=(0.0, 30.0)))
    g = Gdt(b, b.geo, [], [])
    g._ordinate_datums()
    boxes = [p.letter for a in b.anns for ln in a.lines for p in ln if hasattr(p, "letter")]
    assert boxes == ["A", "B"]


def test_ensure_primary_datum_a_respects_plan_defined_datum_a():
    """REM-OT-0786: TOL-15 fallback does not relocate Datum A to front bottom when plan defines A."""
    b = _builder()
    b.add(Ann("L1", "callout", "top", [[Fcf(0.0, unit="gdt", sym="⌖", tol=0.1, datums="A")]]))
    plan_a = Datum(letter="A", kind="axis", source="engineer", feature_id="F999")
    g = Gdt(b, b.geo, [], [], datums=[plan_a])
    g._ensure_primary_datum_a()
    placed_a = [a for a in b.anns for ln in a.lines for p in ln if getattr(p, "letter", None) == "A"]
    assert placed_a == []
