"""Regression tests for Wave 2 pattern findings (REM-OT-1359..1363)."""

from __future__ import annotations

import math

import numpy as np

from mfgr.inspection.patterns import _centres, _grid, _signature, find_patterns
from mfgr.model import Feature, FeatureKind, Vec3


def _hole(fid: str, x: float, y: float, z: float = 5.0, dia: float = 8.0, *, axis=None) -> Feature:
    return Feature(
        id=fid,
        kind=FeatureKind.through_hole,
        face_ids=[int(fid[1:])],
        params={"diameter": dia, "depth": 10.0},
        axis=axis if axis is not None else Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=x, y=y, z=z),
    )


def test_signature_handles_non_numeric_and_bool_params():
    """REM-OT-1360: _signature handles booleans, strings, and unhashables without rounding crashes."""
    f = Feature.model_construct(
        id="F001",
        kind=FeatureKind.through_hole,
        face_ids=[1],
        params={"diameter": 10.1234, "through": True, "label": "M10", "meta": {"a": 1}},
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=0.0, y=0.0, z=0.0),
        tolerance=None,
    )
    sig = _signature(f, np.array([0.0, 0.0, 1.0]))
    d = dict(sig[2])
    assert d["diameter"] == 10.123
    assert d["through"] is True
    assert d["label"] == "M10"
    hash(sig)


def test_centres_drops_near_zero_axis_vectors():
    """REM-OT-1361: _centres skips features whose axis norm < 1e-9."""
    good = _hole("F001", 0.0, 0.0, axis=Vec3(x=0.0, y=0.0, z=2.0))
    tiny = _hole("F002", 5.0, 0.0, axis=Vec3(x=1e-12, y=0.0, z=0.0))
    centres = _centres([good, tiny])
    assert len(centres) == 1
    assert np.allclose(centres[0][0], [0.0, 0.0, 5.0])
    assert np.allclose(centres[0][1], [0.0, 0.0, 1.0])


def test_circular_pcd_uses_actual_member_mean_radius():
    """REM-OT-1359: Circular PCD uses mean radius across members, not the bucket seed."""
    bore = _hole("F001", 0.0, 0.0, dia=30.0)
    # Place 4 symmetric holes at r = 49.992, 50.008, 49.992, 50.008 so centroid remains (0, 0):
    # sorted bucket seed would give 2*49.992 = 99.984, whereas actual mean diameter is 100.000.
    radii = [49.992, 50.008, 49.992, 50.008]
    holes = [
        _hole(
            f"F{i + 2:03d}",
            r * math.cos(math.radians(90.0 * i)),
            r * math.sin(math.radians(90.0 * i)),
        )
        for i, r in enumerate(radii)
    ]
    pats = find_patterns([bore] + holes)
    assert len(pats) == 1 and pats[0].kind == "circular"
    expected = round(2.0 * sum(radii) / len(radii), 3)
    assert math.isclose(pats[0].diameter, expected, abs_tol=1e-6)


def test_grid_detects_large_hexagonal_grille_with_kdtree():
    """REM-OT-1363: _grid finds staggered/hexagonal grilles without dense O(n^2) allocation."""
    pitch = 10.0
    dy = pitch * math.sqrt(3.0) / 2.0
    pts_list = []
    feats = []
    idx = 1
    for r in range(6):
        offset = 0.5 * pitch if (r % 2) else 0.0
        for c in range(6):
            x, y = c * pitch + offset, r * dy
            pts_list.append([x, y])
            feats.append(_hole(f"F{idx:03d}", x, y))
            idx += 1
    pts = np.array(pts_list, dtype=float)
    pat = _grid(feats, pts, np.array([0.0, 0.0, 1.0]), min_n=7)
    assert pat is not None and pat.kind == "grid" and pat.hexagonal is True
    assert pat.count == 36
    assert math.isclose(pat.pitch, pitch, abs_tol=0.01)


def test_grid_robust_inlier_filter_keeps_grille_despite_single_outlier():
    """REM-OT-1362: A single displaced outlier among >=80% inliers does not reject the grille."""
    pitch = 12.0
    dy = pitch * math.sqrt(3.0) / 2.0
    pts_list = []
    feats = []
    idx = 1
    for r in range(4):
        offset = 0.5 * pitch if (r % 2) else 0.0
        for c in range(4):
            x, y = c * pitch + offset, r * dy
            if r == 3 and c == 3:
                x += 3.0  # corner outlier pulled away from neighbour
            pts_list.append([x, y])
            feats.append(_hole(f"F{idx:03d}", x, y))
            idx += 1
    pts = np.array(pts_list, dtype=float)
    pat = _grid(feats, pts, np.array([0.0, 0.0, 1.0]), min_n=7)
    assert pat is not None and pat.kind == "grid" and pat.count == 15
    assert "F016" not in pat.ids
