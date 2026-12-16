"""Regression tests for OT-W2-DRAWING-NEST-PY-P1.

Covers REM-OT-0879, REM-OT-0880, REM-OT-0881, REM-OT-0882, REM-OT-0883,
REM-OT-0884, REM-OT-0885, and REM-OT-0891.
"""

from __future__ import annotations

import ezdxf
import pytest

from mfgr.drawing import nest


def _sample_nest(parts: list[nest.NestPart] | None = None) -> nest.NestInput:
    p = parts or [
        nest.NestPart(
            nest_id="P1",
            part_number="PN-101",
            revision="A",
            outer=[(10.0, 10.0), (110.0, 10.0), (110.0, 90.0), (10.0, 90.0)],
            drills=[(30.0, 30.0, 6.0)],
            scribes=[[(20.0, 50.0), (80.0, 50.0)]],
        )
    ]
    return nest.NestInput(
        nest_id="NST-101",
        material_code="CF-PREPREG",
        stock_length_mm=500.0,
        stock_width_mm=300.0,
        stock_thickness_mm=2.5,
        parts=p,
    )


def test_fast_dxf_label_point_finds_interior_point() -> None:
    """REM-OT-0882: _fast_dxf_label_point locates an interior point cleanly."""
    part = nest.NestPart(
        nest_id="L_SHAPE",
        outer=[(0.0, 0.0), (120.0, 0.0), (120.0, 30.0), (30.0, 30.0), (30.0, 100.0), (0.0, 100.0)],
    )
    pt = nest._fast_dxf_label_point(part)
    assert nest._point_in_poly(pt, part.outer)


def test_write_nest_dxf_atomic_rollback_on_io_failure(tmp_path, monkeypatch) -> None:
    """REM-OT-0885: DXF export error raises NestDxfWriteError and leaves no partial file."""
    out_dxf = tmp_path / "fail.dxf"

    def _boom(_self, _tw):
        raise OSError("disk full")

    monkeypatch.setattr(ezdxf.document.Drawing, "export_sections", _boom)
    with pytest.raises(nest.NestDxfWriteError):
        nest.write_nest_dxf(_sample_nest(), out_dxf)
    assert not out_dxf.exists()
    assert not list(tmp_path.glob("*.tmp*"))


def test_load_nest_dxf_fails_closed_on_empty_geometry(tmp_path) -> None:
    """REM-OT-0881: Empty DXF rejects instead of fabricating 1000x500 stock dims."""
    dxf_path = tmp_path / "empty.dxf"
    doc = ezdxf.new("R2010")
    doc.saveas(str(dxf_path))
    with pytest.raises(ValueError, match="no SHEET or CUT contour geometry|no closed cut contours|bounds"):
        nest.load_nest_dxf(dxf_path, nest_id="E1", material_code="CF", stock_thickness_mm=2.0)


def test_parse_nest_dxf_zero_len_line_explicit_layers_split_ids_and_ply(tmp_path) -> None:
    """REM-OT-0879, 0880, 0883, 0884: clean DXF entity parsing rules."""
    dxf_path = tmp_path / "parsed.dxf"
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    for lname in ("CUT", "DRILL", "SCRIBE", "TEXT"):
        if lname not in doc.layers:
            doc.layers.add(lname)
    # Part 1 ending in 'A' and strip split ending in 'A', 'B'
    msp.add_lwpolyline([(10, 10), (110, 10), (110, 90), (10, 90)], close=True, dxfattribs={"layer": "CUT"})
    # Large circle on explicit DRILL layer (radius > 12mm must stay drill, not become CUT)
    msp.add_circle((60, 50), radius=15.0, dxfattribs={"layer": "DRILL"})
    # Zero-length LINE on SCRIBE must be ignored, while valid scribe line is kept
    msp.add_line((20, 20), (20, 20), dxfattribs={"layer": "SCRIBE"})
    msp.add_line((20, 25), (80, 25), dxfattribs={"layer": "SCRIBE"})
    # Label ending in 'A' (not split strip suffix false-skip) + parenthetical code without PLY token
    msp.add_text("ALPHA (MOD1)", height=5.0, dxfattribs={"layer": "TEXT", "insert": (40, 60)})
    doc.saveas(str(dxf_path))

    _stock_l, _stock_w, parts = nest.parse_nest_dxf(dxf_path)
    assert len(parts) == 1
    p = parts[0]
    assert len(p["drills"]) == 1
    assert p["drills"][0][2] == pytest.approx(30.0)
    assert len(p["scribes"]) == 1
    assert "ALPHA" in p["nest_id"]

    # Explicit PLY token keeps ply label cleanly; non-PLY parenthetical stays description
    parsed_ply = nest._parse_dxf_label("PN-10 (MOD) PLY 3", set())
    assert parsed_ply[0] == "PN-10"
    parsed_non_ply = nest._parse_dxf_label("RIB-A (REV2)", set())
    assert parsed_non_ply[0] == "RIB-A"
    assert "(REV2)" in (parsed_non_ply[2] or "")

    # Strip pairing allows nest_id ending with 'A'/'B' when matching partners exist
    strip_dxf = tmp_path / "strips.dxf"
    doc2 = ezdxf.new("R2010")
    msp2 = doc2.modelspace()
    for lname in ("CUT", "TEXT"):
        doc2.layers.add(lname)
    msp2.add_lwpolyline([(10, 10), (90, 10), (90, 30), (10, 30)], close=True, dxfattribs={"layer": "CUT"})
    msp2.add_lwpolyline([(120, 10), (200, 10), (200, 30), (120, 30)], close=True, dxfattribs={"layer": "CUT"})
    msp2.add_text("STRIPA", height=4.0, dxfattribs={"layer": "TEXT", "insert": (40, 20)})
    msp2.add_text("STRIPB", height=4.0, dxfattribs={"layer": "TEXT", "insert": (150, 20)})
    doc2.saveas(str(strip_dxf))
    _, _, strip_parts = nest.parse_nest_dxf(strip_dxf)
    assert len(strip_parts) == 2


def test_nst01_catches_oob_drills_and_scribes() -> None:
    """REM-OT-0891: NST-01 flags out-of-margin drills and scribes in addition to outer contour."""
    bad = _sample_nest([
        nest.NestPart(
            nest_id="P1",
            outer=[(10.0, 10.0), (110.0, 10.0), (110.0, 90.0), (10.0, 90.0)],
            drills=[(2.0, 50.0, 4.0)],  # inside 10mm stock margin!
            scribes=[[(2.0, 20.0), (50.0, 20.0)]],
        )
    ])
    res = nest.nest_sheet(bad, requested_sheet="A3")
    nst01 = next(c for c in res.document.checks if c.id == "NST-01")
    assert nst01.ok is False
    assert len(nst01.findings) >= 2
