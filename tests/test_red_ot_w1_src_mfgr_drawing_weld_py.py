"""Regression tests for OT-W1-DRAWING-WELD-PY (REM-OT-1004, REM-OT-1006)."""

from __future__ import annotations

from types import SimpleNamespace

from mfgr.drawing.weld import weld_symbols
from mfgr.model import BBox, Feature, FeatureKind, PartGeometry, StockKind, Vec3


class _DummyView:
    def __init__(self, axis=(0.0, 0.0, 1.0), scale=1.0, name="front"):
        self._axis = axis
        self.scale = scale
        self.name = name

    def looks_along(self, v):
        return abs(v[0] * self._axis[0] + v[1] * self._axis[1] + v[2] * self._axis[2]) > 0.99

    def project(self, v):
        return (v[0] * 10.0, v[1] * 10.0)


class _DummyBuilder:
    def __init__(self, geo: PartGeometry, views: dict):
        self.geo = geo
        self.views = views
        self.anns = []
        self.reasons = []
        self._seq = 0

    def nid(self, prefix="N"):
        self._seq += 1
        return f"{prefix}{self._seq}"

    def add(self, ann):
        self.anns.append(ann)


def _geo(features: list[Feature]) -> PartGeometry:
    return PartGeometry(
        source_file="weld.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=100.0, y=100.0, z=10.0)),
        volume_mm3=10000.0,
        surface_area_mm2=2000.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(100.0, 100.0, 10.0),
        removed_volume_mm3=0.0,
        features=features,
    )


def test_weld_symbols_handles_none_plus_or_minus_without_crash():
    f1 = Feature(
        id="F01", kind=FeatureKind.weld, location=Vec3(x=10.0, y=10.0, z=0.0),
        axis=Vec3(x=0.0, y=0.0, z=1.0), params={"leg_x": 5.0, "length": 30.0},
    )
    f2 = Feature(
        id="F02", kind=FeatureKind.weld, location=Vec3(x=80.0, y=80.0, z=0.0),
        axis=Vec3(x=0.0, y=0.0, z=1.0), params={"leg_x": 5.0, "length": 30.0},
    )
    c1 = SimpleNamespace(id="C01", kind="weld", feature_id="F01", feature_ids=[], description="Fillet weld z5",
                         plus=None, minus=0.5)
    c2 = SimpleNamespace(id="C02", kind="weld", feature_id="F02", feature_ids=[], description="Fillet weld z5",
                         plus=1.0, minus=None)
    b = _DummyBuilder(_geo([f1, f2]), {"front": _DummyView()})
    placed = weld_symbols(b, [c1, c2], ["front"])
    assert len(placed) == 2
    texts = [str(part) for ann in b.anns for row in ann.lines for part in row]
    assert any("+0/-0.5" in t for t in texts)
    assert any("+1/0" in t for t in texts)


def test_weld_symbols_records_skipped_welds_and_reasons():
    f_noloc = Feature(
        id="F_NOLOC", kind=FeatureKind.weld, location=None,
        axis=Vec3(x=0.0, y=0.0, z=1.0), params={"leg_x": 4.0, "length": 20.0},
    )
    f_nosize = Feature(
        id="F_NOSIZE", kind=FeatureKind.weld, location=Vec3(x=5.0, y=5.0, z=0.0),
        axis=Vec3(x=0.0, y=0.0, z=1.0), params={"length": 20.0},
    )
    f_noaxis = Feature(
        id="F_NOAXIS", kind=FeatureKind.weld, location=Vec3(x=15.0, y=5.0, z=0.0),
        axis=None, params={"leg_x": 4.0, "length": 20.0},
    )
    f_noview = Feature(
        id="F_NOVIEW", kind=FeatureKind.weld, location=Vec3(x=25.0, y=5.0, z=0.0),
        axis=Vec3(x=1.0, y=0.0, z=0.0), params={"leg_x": 4.0, "length": 20.0},
    )
    chars = [
        SimpleNamespace(id="C_NOLOC", kind="weld", feature_id="F_NOLOC", feature_ids=[], description="Fillet",
                        plus=1.0, minus=0.0),
        SimpleNamespace(id="C_NOSIZE", kind="weld", feature_id="F_NOSIZE", feature_ids=[], description="Fillet",
                        plus=1.0, minus=0.0),
        SimpleNamespace(id="C_NOAXIS", kind="weld", feature_id="F_NOAXIS", feature_ids=[], description="Fillet z4",
                        plus=1.0, minus=0.0),
        SimpleNamespace(id="C_NOVIEW", kind="weld", feature_id="F_NOVIEW", feature_ids=[], description="Fillet z4",
                        plus=1.0, minus=0.0),
    ]
    b = _DummyBuilder(_geo([f_noloc, f_nosize, f_noaxis, f_noview]), {"front": _DummyView((0.0, 0.0, 1.0))})
    placed = weld_symbols(b, chars, ["front"])
    assert placed == []
    assert len(b.skipped_welds) == 4
    reasons_joined = " | ".join(b.reasons)
    for cid in ("C_NOLOC", "C_NOSIZE", "C_NOAXIS", "C_NOVIEW"):
        assert cid in reasons_joined
