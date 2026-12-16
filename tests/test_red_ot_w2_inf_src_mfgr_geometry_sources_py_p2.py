"""Regression tests for src/mfgr/geometry/_sources.py Part 2."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import ezdxf
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.geometry import _sources as src  # noqa: E402


def test_classify_loops_uses_bbox_culling_and_bulge_arc_handles_small_angle():
    """REM-OT-1275 & REM-OT-1272: bbox culling skips distant circles; small bulge preserves endpoints without ZeroDivision."""
    outer = [(0.0, 0.0), (100.0, 0.0), (100.0, 100.0), (0.0, 100.0)]
    c_in = src.Circle2D(cx=50.0, cy=50.0, r=5.0)
    c_out = src.Circle2D(cx=300.0, cy=300.0, r=10.0)
    o_loops, _, holes = src._classify_loops([outer], [c_in, c_out])
    assert len(o_loops) == 2 and len(holes) == 1 and holes[0].cx == 50.0

    p0, p1 = (0.0, 0.0), (20.0, 0.0)
    arc = src._bulge_arc(p0, p1, 1e-3)
    assert arc[0] == p0 and arc[-1] == p1
    assert all(math.isfinite(x) and math.isfinite(y) for x, y in arc)


def test_parse_dxf_handles_dxf_error_and_invalid_insunits_and_svg_guards(tmp_path, monkeypatch):
    """REM-OT-1269, REM-OT-1271, REM-OT-1268: DXFError wrapped in ValueError, bad $INSUNITS defaults to mm with warning, SVG size/DTD blocked."""
    bad_dxf = tmp_path / "corrupt.dxf"
    bad_dxf.write_text("NOT_A_VALID_DXF", encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt.dxf"):
        src.parse_dxf_profile(bad_dxf)

    # Valid DXF with unknown $INSUNITS=99
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 99
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (50, 0), (50, 30), (0, 30)], close=True)
    dxf_u = tmp_path / "weird_units.dxf"
    doc.saveas(str(dxf_u))
    prof = src.parse_dxf_profile(dxf_u, thickness_mm=2.0)
    assert any("unsupported/unitless $INSUNITS=99" in w for w in prof.warnings)

    # SVG DOCTYPE rejected and size cap enforced
    dtd_svg = tmp_path / "xxe.svg"
    dtd_svg.write_text('<!DOCTYPE svg><svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8")
    with pytest.raises(ValueError, match="DTD/ENTITY"):
        src.parse_svg_profile(dtd_svg)

    monkeypatch.setattr(src, "_MAX_SVG_BYTES", 10)
    big_svg = tmp_path / "big.svg"
    big_svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>', encoding="utf-8")
    with pytest.raises(ValueError, match="exceeds max size"):
        src.parse_svg_profile(big_svg)


def test_extrude_profile_mesh_bridges_holes_and_analyze_profile_warns_open_and_clamped(tmp_path):
    """REM-OT-1273 & REM-OT-1274: hole-bridged cap triangles never span across hole centers; open lines & area clamps warn cleanly."""
    outer = [(0.0, 0.0), (100.0, 0.0), (100.0, 80.0), (0.0, 80.0)]
    hole_sq = [(40.0, 30.0), (60.0, 30.0), (60.0, 50.0), (40.0, 50.0)]
    bridged = src._bridge_holes(outer, [hole_sq])
    assert len(bridged) == len(outer) + len(hole_sq) + 2

    prof_hole = src.Profile2D(
        source_kind="dxf",
        source_name="plate.dxf",
        thickness_mm=4.0,
        thickness_assumed=False,
        outer_loops=[outer],
        inner_loops=[hole_sq],
        circles=[src.Circle2D(cx=20.0, cy=40.0, r=6.0)],
    )
    mesh = src.extrude_profile_mesh(prof_hole)
    # Check that top cap (+Z = 4.0) has no triangle covering hole centers (50, 40) or (20, 40)
    top_tris = [f for f in mesh.f if all(abs(mesh.v[idx][2] - 4.0) < 1e-6 for idx in f)]
    assert top_tris
    for pt_x, pt_y in ((50.0, 40.0), (20.0, 40.0)):
        for i0, i1, i2 in top_tris:
            tri2d = [(float(mesh.v[i][0]), float(mesh.v[i][1])) for i in (i0, i1, i2)]
            assert not src._point_in_poly(pt_x, pt_y, tri2d)

    svg = tmp_path / "plate_with_open_and_oversized_cut.svg"
    # Outer 20x20 plus a circular hole r=5 (contained) + open polyline + big inner circle that doesn't exceed outer
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="100mm" viewBox="0 0 100 100">'
        '<rect x="0" y="0" width="20" height="20"/>'
        '<circle cx="10" cy="10" r="15"/>'
        '<polyline points="25,0 35,0" fill="none"/>'
        '</svg>',
        encoding="utf-8",
    )
    geo = src.analyze_profile(str(svg), str(tmp_path), thickness_mm=3.0, write_glb=False)
    assert geo.surface_area_mm2 > 2 * geo.volume_mm3 / 3.0
    assert any("open polyline" in w for w in geo.warnings)
    assert any("clamped net area" in w for w in geo.warnings)
