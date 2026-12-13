"""Regression tests for REM-OT-1358 in src/mfgr/inspection/patterns.py."""

from __future__ import annotations

import math

import numpy as np

from mfgr.inspection.patterns import _circles_about, find_patterns
from mfgr.model import Feature, FeatureKind, Vec3


def _hole(fid: str, x: float, y: float, z: float = 5.0, dia: float = 11.0) -> Feature:
    return Feature(
        id=fid,
        kind=FeatureKind.through_hole,
        face_ids=[int(fid[1:])],
        params={"diameter": dia, "depth": 10.0},
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=x, y=y, z=z),
    )


def test_circles_about_real_centre_rejects_non_centred_subset():
    """REM-OT-1358: 3+ holes about a real bore whose centroid drifts > TOL must NOT emit a false PCD."""
    bore = Feature(
        id="F001",
        kind=FeatureKind.through_hole,
        face_ids=[1],
        params={"diameter": 40.0, "depth": 10.0},
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=0.0, y=0.0, z=5.0),
    )
    # 3 holes at radius ~50 mm about bore (0, 0), within ANG_TOL=0.2 deg of 120 deg spacing,
    # but skewed toward +X so centroid drifts ~0.16 mm (> TOL=0.02 mm) off the bore centre.
    angles_deg = [0.0, 120.18, 239.82]
    holes = [_hole(f"F{i + 2:03d}", 50.0 * math.cos(math.radians(a)), 50.0 * math.sin(math.radians(a)))
             for i, a in enumerate(angles_deg)]

    pts = np.array([[h.location.x, h.location.y] for h in holes])
    ax = np.array([0.0, 0.0, 1.0])
    u = np.array([1.0, 0.0, 0.0])
    v = np.array([0.0, 1.0, 0.0])
    pats_direct = _circles_about(holes, pts, ax, u, v, 5.0, np.array([0.0, 0.0]), real=True, taken=set())
    assert pats_direct == []
    assert find_patterns([bore] + holes) == []


def test_circles_about_real_centre_accepts_true_centred_circle():
    """Genuine centred 3-hole bolt circle around a bore still classifies as circular."""
    bore = Feature(
        id="F001",
        kind=FeatureKind.through_hole,
        face_ids=[1],
        params={"diameter": 40.0, "depth": 10.0},
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=0.0, y=0.0, z=5.0),
    )
    holes = [_hole(f"F{i + 2:03d}", 47.5 * math.cos(math.radians(120.0 * i)),
                   47.5 * math.sin(math.radians(120.0 * i)))
             for i in range(3)]
    pats = find_patterns([bore] + holes)
    assert len(pats) == 1 and pats[0].kind == "circular"
    assert math.isclose(pats[0].diameter, 95.0, abs_tol=0.01)
