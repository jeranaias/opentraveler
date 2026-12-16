"""Regression tests for src/mfgr/families/geometry.py (Wave 2: REM-OT-1146..REM-OT-1152)."""

from __future__ import annotations

import logging
import math

from mfgr.families.geometry import (
    WELDMENT_FAMILIES,
    _is_bore,
    family_geometry,
    obb_dims,
    obb_dims_with_source,
)
from mfgr.model import BBox, Feature, FeatureKind, PartGeometry, StockKind, Vec3


def _geo(**overrides) -> PartGeometry:
    defaults = dict(
        source_file="part.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=50, z=10)),
        volume_mm3=45_000.0,
        surface_area_mm2=13_000.0,
        face_count=10,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(106.0, 56.0, 12.0),
        removed_volume_mm3=15_000.0,
        features=[],
        obb_size_mm=(100.0, 50.0, 10.0),
    )
    defaults.update(overrides)
    return PartGeometry(**defaults)


def test_obb_dims_validates_bad_entries_and_reports_aabb_fallback(caplog):
    """REM-OT-1152: Malformed obb_size_mm falls back safely to AABB and reports fallback source."""
    bad = _geo().model_copy(update={"obb_size_mm": (100.0, None, math.nan)})  # type: ignore[arg-type]
    with caplog.at_level(logging.WARNING, logger="mfgr.families.geometry"):
        dims, source = obb_dims_with_source(bad)
    assert source == "aabb"
    assert dims == (100.0, 50.0, 10.0)
    assert obb_dims(bad) == (100.0, 50.0, 10.0)
    assert "falling back to AABB" in caplog.text

    good_dims, good_src = obb_dims_with_source(_geo(obb_size_mm=(80.0, 40.0, 6.0)))
    assert good_src == "obb" and good_dims == (80.0, 40.0, 6.0)


def test_weldment_kinds_kept_for_weldment_families_and_stripped_elsewhere():
    """REM-OT-1146: WELDMENT_KINDS are preserved for weldment families and stripped for laminates/panels."""
    feats = [
        Feature(id="F1", kind=FeatureKind.gusset, params={"thickness": 6.0}),
        Feature(id="F2", kind=FeatureKind.weld, params={"length": 40.0}),
        Feature(id="F3", kind=FeatureKind.through_hole, params={"diameter": 8.0}),
    ]
    g = _geo(features=feats)
    assert "weldment" in WELDMENT_FAMILIES and "machined" in WELDMENT_FAMILIES
    g_weld = family_geometry(g, "weldment")
    assert [f.id for f in g_weld.features] == ["F1", "F2", "F3"]

    g_panel = family_geometry(g, "routed_panel")
    assert [f.id for f in g_panel.features] == ["F3"]


def test_turned_diameter_filter_handles_none_and_non_numeric_length():
    """REM-OT-1150: turned_diameter suppression guards None/invalid length params without TypeError."""
    feats = [
        Feature(id="F1", kind=FeatureKind.turned_diameter, params={"diameter": 50.0, "length": 10.0}),
        Feature(id="F2", kind=FeatureKind.turned_diameter, params={"diameter": 30.0}),
    ]
    g = _geo(features=feats)
    # Inject None explicitly to simulate untyped external data
    feats[1].params["length"] = None  # type: ignore[assignment]
    res = family_geometry(g, "routed_panel")
    assert [f.id for f in res.features] == ["F2"]


def test_removed_volume_preserved_for_machining_families_and_zeroed_for_non_stock():
    """REM-OT-1148: removed_volume_mm3 is preserved for machined/weldment families, zeroed for non-stock."""
    g = _geo(removed_volume_mm3=12_345.0)
    assert family_geometry(g, "machined").removed_volume_mm3 == 12_345.0
    assert family_geometry(g, "moulded_shell").removed_volume_mm3 == 0.0
    assert family_geometry(g, "routed_panel").removed_volume_mm3 == 0.0


def test_stock_kind_normalized_alongside_stock_size_mm():
    """REM-OT-1151: Non-sheet family branches normalize StockKind to match stock_size_mm."""
    g_bar = _geo(stock=StockKind.bar_round, is_rotational=True, arc_sweep_deg=360.0)
    assert family_geometry(g_bar, "wound_tube").stock == StockKind.tube
    assert family_geometry(g_bar, "moulded_shell").stock == StockKind.plate
    assert family_geometry(g_bar, "cored_control_surface").stock == StockKind.plate
    assert family_geometry(g_bar, "printed").stock == StockKind.plate
    assert family_geometry(g_bar, "routed_panel").stock == StockKind.sheet


def test_is_bore_rejects_zero_diameter_or_zero_cross_and_uses_obb_cross():
    """REM-OT-1149: _is_bore rejects zero diameter/cross-section and sizes cross via OBB."""
    zero_hole = Feature(id="F1", kind=FeatureKind.through_hole, axis=Vec3(x=1, y=0, z=0), params={"diameter": 0.0})
    zero_geo = _geo(
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=0, z=0)),
        obb_size_mm=None,
    )
    assert _is_bore(zero_hole, zero_geo) is False

    # Tilted tube: AABB cross-section appears huge (100x100), while true OBB cross-section is 20 mm
    bore = Feature(id="F2", kind=FeatureKind.through_hole, axis=Vec3(x=1, y=1, z=0), params={"diameter": 15.0})
    tilted_geo = _geo(
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=140, y=140, z=20)),
        obb_size_mm=(200.0, 20.0, 20.0),
    )
    assert _is_bore(bore, tilted_geo) is True
