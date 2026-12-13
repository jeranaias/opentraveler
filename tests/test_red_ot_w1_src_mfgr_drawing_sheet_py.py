"""Empty-polyline handling in ``mfgr.drawing.sheet``.

``Poly`` is the shared primitive behind every exporter (SVG, PDF, DXF), so the
geometry helpers have to tolerate a degenerate polyline that carries no points:
a hidden face that resolved to nothing, an empty section outline, or a leader
whose anchors were never filled in.  Both helpers currently assume ``pts`` is
non-empty:

* ``prim_bbox`` reduces ``min()``/``max()`` over an empty sequence -> ``ValueError``
* ``segments`` appends ``p.pts[0]`` to close a closed polyline -> ``IndexError``

The contract pinned down here is "an empty polyline draws nothing":
``prim_bbox`` reports ``None`` or a zero-area rect, ``segments`` reports ``[]``,
and every non-empty primitive keeps exactly the geometry it has today.
"""

from __future__ import annotations

import pytest

from mfgr.drawing.sheet import Circle, Line, Poly, Sheet, prim_bbox, segments


def _is_zero_area_rect(box: tuple[float, float, float, float]) -> bool:
    """True for a degenerate rect: no width and no height."""
    x0, y0, x1, y1 = box
    return x0 == x1 and y0 == y1


def _is_safe_empty_bbox(box) -> bool:
    """An empty polyline may report ``None`` or a zero-area rect; both are safe."""
    return box is None or _is_zero_area_rect(box)


def _empty_poly(closed: bool) -> Poly:
    return Poly(pts=[], closed=closed)


class TestPrimBboxWithEmptyPolyline:
    """``prim_bbox`` must not reduce over an empty point list."""

    @pytest.mark.parametrize("closed", [True, False], ids=["closed", "open"])
    def test_empty_polyline_reports_a_safe_bbox(self, closed):
        assert _is_safe_empty_bbox(prim_bbox(_empty_poly(closed)))

    def test_bbox_of_mixed_primitive_list_is_computable(self):
        # One degenerate primitive used to abort the whole sheet pass instead of
        # only contributing nothing to the drawing.
        prims = [
            Line(0.0, 0.0, 10.0, 0.0),
            _empty_poly(closed=True),
            Circle(5.0, 5.0, 2.0),
            Poly(pts=[(0.0, 0.0), (4.0, 0.0), (4.0, 3.0)]),
        ]
        boxes = [prim_bbox(p) for p in prims]
        assert len(boxes) == len(prims)


class TestSegmentsWithEmptyPolyline:
    """``segments`` must yield no geometry for a point-less polyline."""

    @pytest.mark.parametrize("closed", [True, False], ids=["closed", "open"])
    def test_empty_polyline_contributes_no_segments(self, closed):
        # Regression: closing an empty polyline indexed ``p.pts[0]`` and raised
        # IndexError before a single segment could be emitted.
        assert segments(_empty_poly(closed)) == []

    def test_empty_polyline_is_invisible_in_a_mixed_primitive_list(self):
        with_empty = [Line(0.0, 0.0, 1.0, 1.0), _empty_poly(closed=True), Circle(0.0, 0.0, 1.0)]
        without_empty = [Line(0.0, 0.0, 1.0, 1.0), Circle(0.0, 0.0, 1.0)]
        assert [s for p in with_empty for s in segments(p)] == [
            s for p in without_empty for s in segments(p)
        ]


class TestNonEmptyPrimitivesAreUnchanged:
    """The guard must not perturb any primitive that does carry geometry."""

    def test_open_polyline_segments(self):
        poly = Poly(pts=[(0.0, 0.0), (10.0, 0.0), (10.0, 5.0)])
        assert segments(poly) == [(0.0, 0.0, 10.0, 0.0), (10.0, 0.0, 10.0, 5.0)]

    def test_closed_polyline_repeats_its_first_point(self):
        poly = Poly(pts=[(0.0, 0.0), (10.0, 0.0), (10.0, 5.0)], closed=True)
        assert segments(poly) == [
            (0.0, 0.0, 10.0, 0.0),
            (10.0, 0.0, 10.0, 5.0),
            (10.0, 5.0, 0.0, 0.0),
        ]

    def test_single_point_closed_polyline_still_closes_on_itself(self):
        poly = Poly(pts=[(1.0, 2.0)], closed=True)
        assert segments(poly) == [(1.0, 2.0, 1.0, 2.0)]

    def test_polyline_bbox_spans_its_points(self):
        poly = Poly(pts=[(0.0, 0.0), (10.0, 0.0), (10.0, 5.0)])
        assert prim_bbox(poly) == (0.0, 0.0, 10.0, 5.0)

    def test_line_bbox_is_ordered(self):
        assert prim_bbox(Line(1.0, 2.0, -3.0, 4.0)) == (-3.0, 2.0, 1.0, 4.0)

    def test_circle_is_tessellated(self):
        assert len(segments(Circle(0.0, 0.0, 1.0))) == 24

    def test_empty_polyline_is_still_a_constructible_sheet_primitive(self):
        # Construction and sheet assembly are not the failure point; only the
        # bbox/segment analysis is, so this must keep working either way.
        sheet = Sheet()
        sheet.add(_empty_poly(closed=True))
        assert len(sheet.prims) == 1
        assert sheet.texts() == []
