"""Synthetic tests for prismatic polygonal extrusion detection (non-faceted B-rep preservation),
polygonalized circular through-bore promotion, and slot physical-depth/concave-wall guards."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

import family_parts as fp
from mfgr import pipeline
from mfgr.geometry import analyze, load_shape
from mfgr.geometry._analyze import faceted_faces, is_prismatic_polygonal
from mfgr.model import FeatureKind, PartInput
from mfgr.routing.shop import demo_shop


def _ngon_points(cx: float, cy: float, radius: float, n: int) -> list[tuple[float, float]]:
    return [
        (cx + radius * math.cos(2.0 * math.pi * i / n), cy + radius * math.sin(2.0 * math.pi * i / n))
        for i in range(n)
    ]


def _prismatic_polygonal_link_step(path: Path, n_outer: int = 24, n_bore: int = 16,
                                   thickness: float = 8.0, bore_dia: float = 10.0) -> Path:
    """Build a synthetic 100 x 60 x 8 mm prismatic link with a polygonalized outer contour
    (including a slight concave waist so convex-cap false slots would trigger without the guard)
    and two polygonalized N-gon through-bores of diameter `bore_dia`."""
    from build123d import Polygon, export_step, extrude

    # Closed polygonal contour spanning ~100 mm x ~60 mm with a gentle concave waist
    outer_pts = []
    for i in range(n_outer):
        th = 2.0 * math.pi * i / n_outer
        # Dog-bone / waisted link envelope (~100 x 60 mm)
        rx = 50.0
        ry = 30.0 * (0.78 + 0.22 * math.cos(2.0 * th))
        outer_pts.append((rx * math.cos(th), ry * math.sin(th)))

    body = extrude(Polygon(*outer_pts), thickness)
    for cx in (-25.0, 25.0):
        hole_pts = _ngon_points(cx, 0.0, bore_dia / 2.0, n_bore)
        hole_solid = extrude(Polygon(*hole_pts), thickness + 4.0).translate((0.0, 0.0, -2.0))
        body = body - hole_solid
    export_step(body, str(path))
    return path


def test_prismatic_polygonal_link_preserves_bores_and_rejects_deep_slots(tmp_path):
    step = _prismatic_polygonal_link_step(tmp_path / "poly_link.step", n_outer=24, n_bore=16,
                                          thickness=8.0, bore_dia=10.0)
    shape = load_shape(str(step))
    assert faceted_faces(shape) == 0
    assert is_prismatic_polygonal(shape) is True

    geo = analyze(str(step), str(tmp_path / "geo"), isolate=False)
    assert geo.prismatic_polygonal is True
    assert not any(w.startswith("faceted model") for w in geo.warnings)

    # Both 16-gon through-bores promoted to recognized circular through_hole features
    holes = [f for f in geo.features if f.kind == FeatureKind.through_hole]
    assert len(holes) == 2, [(f.kind, f.params) for f in geo.features]
    for h in holes:
        assert h.params["diameter"] == pytest.approx(10.0, abs=0.1)
        assert h.params["depth"] == pytest.approx(8.0, abs=0.1)
    # Not misclassified as rectangular pockets / cutouts
    pockets = [f for f in geo.features if f.kind == FeatureKind.pocket]
    assert len(pockets) == 0

    # Zero hallucinated slots deeper than the 8.0 mm link thickness
    deep_slots = [f for f in geo.features if f.kind == FeatureKind.slot and f.params.get("depth", 0.0) > 8.05]
    assert deep_slots == [], [(f.kind, f.params) for f in deep_slots]


def test_high_face_count_prismatic_extrusion_not_flagged_as_opaque_mesh(tmp_path):
    """A 1,000+ face 2.5D prismatic extrusion with polygonalized contour & bores must stay
    on the B-rep path (faceted_faces == 0) so circular bores and thickness are preserved."""
    step = _prismatic_polygonal_link_step(tmp_path / "rib_1060.step", n_outer=1020, n_bore=24,
                                          thickness=6.0, bore_dia=12.0)
    shape = load_shape(str(step))
    assert faceted_faces(shape) == 0
    assert is_prismatic_polygonal(shape) is True

    geo = analyze(str(step), str(tmp_path / "geo"), isolate=False)
    assert geo.face_count >= 1000
    assert geo.prismatic_polygonal is True
    assert not any(w.startswith("faceted model") for w in geo.warnings)
    holes = [f for f in geo.features if f.kind == FeatureKind.through_hole]
    assert len(holes) == 2
    assert all(abs(h.params["diameter"] - 12.0) <= 0.1 for h in holes)


def test_true_organic_mesh_still_uses_drawfix_mesh_drafting(tmp_path):
    """True 3D triangulated organic meshes still trigger faceted_faces > 0 and receive
    projected orthographic drawings via drawfix's mesh fallback."""
    step = fp.faceted_strip(tmp_path / "organic.step", n_u=40, n_v=20)
    shape = load_shape(str(step))
    assert is_prismatic_polygonal(shape) is False
    assert faceted_faces(shape) >= 1000

    part = PartInput(part_number="ORG-1", revision="A", description="Organic mesh fairing",
                     material="PETG", quantity=5, step_path=str(step))
    draft = pipeline.run(part, tmp_path / "out", shop=demo_shop())
    assert any(w.startswith("faceted model") for w in draft.geometry.warnings)
    assert draft.drawing.required is True
    assert Path(draft.drawing.svg_path).is_file()
    assert Path(draft.drawing.pdf_path).is_file()
    assert Path(draft.drawing.dxf_path).is_file()
