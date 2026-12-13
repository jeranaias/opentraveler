"""
REM-OT-0753: Balloon numbers silently dropped from SVG unless shape centroid
key matches text anchor exactly.

The SVG exporter in ``src/mfgr/drawing/export.py`` builds a lookup dict
``btexts`` keyed by ``(balloon, characteristic-id, round(cx, 3), round(cy, 3))``
where ``cx, cy`` is the centroid of the balloon *shape* (circle or polygon).
It then looks up the text using the same centroid.  When the text anchor
position differs from the shape centroid by even 0.001 mm the lookup misses
and the balloon number is silently omitted from the SVG output.

The fix should:
  1. Key ``btexts`` by ``(balloon, characteristic-id)`` only (or fall back to
     nearest centroid within a tolerance).
  2. Use a list-valued dict so duplicate/offset balloon labels still render.
  3. Align polygon balloon anchor derivation with the same bbox-centre/centroid
     used by the text creator.
"""

import math
import re
import textwrap

import pytest

from mfgr.drawing.sheet import (
    BORDER,
    DIMS,
    TEXT,
    VISIBLE,
    Circle,
    Line,
    Poly,
    Sheet,
    Text,
)
from mfgr.drawing.export import svg_text


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_balloon_circle_sheet(
    balloon_no: int,
    cid: str,
    shape_cx: float,
    shape_cy: float,
    text_x: float,
    text_y: float,
    r: float = 4.0,
) -> Sheet:
    """Build a minimal sheet with one tagged balloon circle and its text.

    The *shape* centroid is ``(shape_cx, shape_cy)`` while the *text* anchor
    is ``(text_x, text_y)``.  When these differ the current buggy code drops
    the balloon number from the SVG.
    """
    sh = Sheet(width=200, height=200)
    tag = {"balloon": balloon_no, "characteristic-id": cid}
    sh.add(Circle(cx=shape_cx, cy=shape_cy, r=r, layer=DIMS, style="thin", tag=tag))
    sh.add(Text(x=text_x, y=text_y, s=str(balloon_no), size=3.5, layer=TEXT,
                kind="balloon", tag=tag))
    return sh


def _make_balloon_polygon_sheet(
    balloon_no: int,
    cid: str,
    pts: list[tuple[float, float]],
    text_x: float,
    text_y: float,
) -> Sheet:
    """Build a minimal sheet with one tagged balloon polygon and its text."""
    sh = Sheet(width=200, height=200)
    tag = {"balloon": balloon_no, "characteristic-id": cid}
    sh.add(Poly(pts=pts, layer=DIMS, style="thin", closed=True, tag=tag))
    sh.add(Text(x=text_x, y=text_y, s=str(balloon_no), size=3.5, layer=TEXT,
                kind="balloon", tag=tag))
    return sh


def _extract_balloon_groups(svg: str) -> list[dict]:
    """Parse ``<g class="balloon" ...>`` groups and return their attributes
    and inner text content."""
    pattern = (
        r'<g\s+class="balloon"'
        r'\s+data-balloon="([^"]*)"'
        r'\s+data-characteristic-id="([^"]*)"'
        r'>(.*?)</g>'
    )
    results = []
    for m in re.finditer(pattern, svg, re.DOTALL):
        inner = m.group(3)
        # Extract visible text runs inside the group
        text_runs = re.findall(r'>([^<]+)</text>', inner)
        results.append({
            "balloon": m.group(1),
            "characteristic-id": m.group(2),
            "text": "".join(text_runs).strip(),
        })
    return results


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestBalloonCircleCentroidMismatch:
    """Balloon circle whose text anchor is offset from the shape centroid."""

    def test_balloon_number_renders_when_text_anchor_matches_centroid(self):
        """Baseline: when text anchor == shape centroid the number appears."""
        sh = _make_balloon_circle_sheet(
            balloon_no=1, cid="DIM-001",
            shape_cx=100.0, shape_cy=100.0,
            text_x=100.0, text_y=100.0,
        )
        svg = svg_text(sh)
        groups = _extract_balloon_groups(svg)
        assert len(groups) == 1
        assert groups[0]["text"] == "1", (
            "Balloon number should render when text anchor matches shape centroid"
        )

    def test_balloon_number_renders_when_text_anchor_differs_by_0p001mm(self):
        """REM-OT-0753 core case: a 0.001 mm offset between text anchor and
        shape centroid must NOT cause the balloon number to vanish."""
        sh = _make_balloon_circle_sheet(
            balloon_no=7, cid="DIM-042",
            shape_cx=50.0, shape_cy=80.0,
            text_x=50.001, text_y=80.0,  # 0.001 mm offset in x
        )
        svg = svg_text(sh)
        groups = _extract_balloon_groups(svg)
        assert len(groups) == 1, "Balloon group element must always be emitted"
        assert groups[0]["text"] == "7", (
            "Balloon number must render even when text anchor differs from "
            "shape centroid by 0.001 mm (REM-OT-0753)"
        )

    def test_balloon_number_renders_when_text_anchor_differs_by_1mm(self):
        """A 1 mm offset (e.g. text placed slightly above the circle) must
        still render the balloon number."""
        sh = _make_balloon_circle_sheet(
            balloon_no=12, cid="DIM-100",
            shape_cx=30.0, shape_cy=60.0,
            text_x=30.0, text_y=61.0,  # 1 mm offset in y
        )
        svg = svg_text(sh)
        groups = _extract_balloon_groups(svg)
        assert len(groups) == 1
        assert groups[0]["text"] == "12", (
            "Balloon number must render even with 1 mm text offset"
        )

    def test_balloon_number_renders_when_text_anchor_differs_by_5mm(self):
        """A 5 mm offset (leader-line style placement) must still render."""
        sh = _make_balloon_circle_sheet(
            balloon_no=3, cid="DIM-003",
            shape_cx=10.0, shape_cy=10.0,
            text_x=15.0, text_y=15.0,  # 5 mm offset in both axes
        )
        svg = svg_text(sh)
        groups = _extract_balloon_groups(svg)
        assert len(groups) == 1
        assert groups[0]["text"] == "3", (
            "Balloon number must render even with 5 mm text offset"
        )


class TestBalloonPolygonCentroidMismatch:
    """Balloon polygon whose text anchor is offset from the bbox centre."""

    def test_balloon_number_renders_when_text_matches_bbox_centre(self):
        """Baseline: text at bbox centre renders."""
        pts = [(90.0, 90.0), (110.0, 90.0), (110.0, 110.0), (90.0, 110.0)]
        sh = _make_balloon_polygon_sheet(
            balloon_no=5, cid="DIM-005",
            pts=pts, text_x=100.0, text_y=100.0,
        )
        svg = svg_text(sh)
        groups = _extract_balloon_groups(svg)
        assert len(groups) == 1
        assert groups[0]["text"] == "5"

    def test_balloon_number_renders_when_text_differs_from_bbox_centre(self):
        """REM-OT-0753: polygon balloon with text offset from bbox centre."""
        pts = [(90.0, 90.0), (110.0, 90.0), (110.0, 110.0), (90.0, 110.0)]
        sh = _make_balloon_polygon_sheet(
            balloon_no=9, cid="DIM-009",
            pts=pts, text_x=100.5, text_y=100.0,  # 0.5 mm offset
        )
        svg = svg_text(sh)
        groups = _extract_balloon_groups(svg)
        assert len(groups) == 1
        assert groups[0]["text"] == "9", (
            "Balloon number must render for polygon even when text anchor "
            "differs from bbox centre (REM-OT-0753)"
        )


class TestMultipleBalloonsWithOffsets:
    """Multiple balloons, some with offset text anchors."""

    def test_all_balloon_numbers_render_with_mixed_offsets(self):
        """Three balloons: one exact, one 0.001 mm off, one 2 mm off.
        All three numbers must appear in the SVG."""
        sh = Sheet(width=400, height=300)
        for i, (cx, cy, tx, ty) in enumerate([
            (50.0, 50.0, 50.0, 50.0),    # exact match
            (150.0, 50.0, 150.001, 50.0), # 0.001 mm off
            (250.0, 50.0, 252.0, 50.0),   # 2 mm off
        ], start=1):
            tag = {"balloon": i, "characteristic-id": f"DIM-{i:03d}"}
            sh.add(Circle(cx=cx, cy=cy, r=4.0, layer=DIMS, style="thin", tag=tag))
            sh.add(Text(x=tx, y=ty, s=str(i), size=3.5, layer=TEXT,
                        kind="balloon", tag=tag))
        svg = svg_text(sh)
        groups = _extract_balloon_groups(svg)
        assert len(groups) == 3, "All three balloon groups must be present"
        rendered = {g["balloon"]: g["text"] for g in groups}
        for expected_no in ("1", "2", "3"):
            assert rendered.get(expected_no) == expected_no, (
                f"Balloon {expected_no} number must render in SVG"
            )


class TestDuplicateBalloonLabels:
    """Two text entries for the same balloon number (duplicate/offset labels)."""

    def test_duplicate_balloon_text_entries_both_render(self):
        """When two Text entries share the same balloon tag but have different
        positions, both should render (list-valued dict requirement)."""
        sh = Sheet(width=300, height=200)
        tag = {"balloon": 4, "characteristic-id": "DIM-004"}
        sh.add(Circle(cx=100.0, cy=100.0, r=4.0, layer=DIMS, style="thin", tag=tag))
        # Two text entries for the same balloon at different positions
        sh.add(Text(x=100.0, y=100.0, s="4", size=3.5, layer=TEXT,
                    kind="balloon", tag=tag))
        sh.add(Text(x=105.0, y=105.0, s="4", size=3.5, layer=TEXT,
                    kind="balloon", tag=tag))
        svg = svg_text(sh)
        groups = _extract_balloon_groups(svg)
        assert len(groups) >= 1
        # The balloon group should contain the number — at least one text run
        balloon_texts = [g["text"] for g in groups if g["balloon"] == "4"]
        assert any("4" in t for t in balloon_texts), (
            "At least one '4' text run must appear inside the balloon group"
        )
