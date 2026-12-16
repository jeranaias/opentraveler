"""Regression tests for Wave 2 gdt.py Pass 1 findings."""

from __future__ import annotations

import logging

import numpy as np

from mfgr.drawing.annotate import Ann, Builder, Orientation, Val
from mfgr.drawing.gdt import DatumBox, Fcf, Gdt, _review_text
from mfgr.drawing.views import View
from mfgr.model import BBox, Characteristic, Confidence, Datum, PartGeometry, SamplingRule, StockKind, Vec3


def _geo() -> PartGeometry:
    return PartGeometry(
        source_file="gdt_test.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=80.0, y=40.0, z=20.0)),
        volume_mm3=64000.0,
        surface_area_mm2=11200.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(80.0, 40.0, 20.0),
        removed_volume_mm3=0.0,
        features=[],
    )


def _builder(geo: PartGeometry | None = None) -> Builder:
    geo = geo or _geo()
    v_front = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
                   bbox=(0.0, 0.0, 80.0, 20.0))
    v_front.lines_v = [(0.0, 0.0, 80.0, 0.0), (0.0, 20.0, 80.0, 20.0), (0.0, 0.0, 0.0, 20.0), (80.0, 0.0, 80.0, 20.0)]
    v_top = View("top", np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, -1.0]),
                 bbox=(0.0, 0.0, 80.0, 40.0))
    return Builder(geo, {"front": v_front, "top": v_top},
                   Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "prismatic"))


def _pos_char(cid: str, refs: list[str]) -> Characteristic:
    return Characteristic(
        id=cid,
        description="Hole true position",
        nominal=0.0,
        plus=0.1,
        minus=0.1,
        unit="mm",
        kind="position",
        gauge="cmm",
        feature_id="F001",
        datum_refs=refs,
        sampling=SamplingRule(kind="first_last"),
        confidence=Confidence(score=0.95, ready=True),
    )


def test_review_text_strips_unicode_minus_and_keeps_reference_size():
    """REM-OT-0774: Unicode minus/en-dash/em-dash tolerance limits are stripped cleanly."""
    c = _pos_char("C001", ["A", "B"])
    out_u = _review_text(c, "Ø20 (+0.02/\u22120.01)")
    out_a = _review_text(c, "Ø20 (-0.05) (20.2)")
    out_dash = _review_text(c, "Ø20 (\u20130.05)")
    assert "\u2212" not in out_u and "Ø20:" in out_u
    assert "-0.05" not in out_a and "(20.2)" in out_a
    assert "\u2013" not in out_dash


def test_flange_face_point_logs_diagnostics_when_missing(caplog):
    """REM-OT-0778: Missing flange face target logs section and vertical line counts."""
    geo = _geo().model_copy(update={"is_rotational": True})
    v_front = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
                   bbox=(0.0, 0.0, 80.0, 20.0))
    v_front.lines_v = [(0.0, 0.0, 80.0, 0.0), (0.0, 20.0, 80.0, 20.0)]
    v_top = View("top", np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, -1.0]),
                 bbox=(0.0, 0.0, 80.0, 40.0))
    b = Builder(geo, {"front": v_front, "top": v_top},
                Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "rotational"))
    g = Gdt(b, b.geo, [], [])
    with caplog.at_level(logging.DEBUG, logger="mfgr.drawing.gdt"):
        assert g._flange_face_point() is None
        c = Characteristic(
            id="C001",
            description="Flange face runout 0.02",
            nominal=0.0,
            plus=0.02,
            minus=0.0,
            unit="mm",
            gauge="dial_indicator",
            sampling=SamplingRule(kind="first_last"),
            confidence=Confidence(score=0.95, ready=True),
        )
        g2 = Gdt(b, b.geo, [c], [])
        g2.apply()
    assert any("flange face point unavailable" in r.message for r in caplog.records)


def test_face_point_skips_single_point_hidden_polylines_with_log(caplog):
    """REM-OT-0775: Degenerate hidden polylines (< 2 points) are skipped cleanly with debug log."""
    b = _builder()
    b.views["front"].hidden = [[(10.0, 20.0)], []]
    g = Gdt(b, b.geo, [], [])
    with caplog.at_level(logging.DEBUG, logger="mfgr.drawing.gdt"):
        pt = g._face_point(low=False)
    assert pt is not None
    assert any("degenerate hidden polyline" in r.message for r in caplog.records)


def test_positions_splits_multi_separator_datum_refs():
    """REM-OT-0777: Comma/pipe/space-separated datum_refs detect drafts and track referenced datums."""
    b = _builder()
    b.add(Ann("L1", "callout", "top", [[Val(10.0, feature_ids=("F001",))]]))
    datums = [
        Datum(letter="A", kind="plane", source="engineer", origin=Vec3(x=0.0, y=0.0, z=0.0),
              direction=Vec3(x=0.0, y=0.0, z=1.0)),
        Datum(letter="B", kind="plane", source="engineer", origin=Vec3(x=0.0, y=0.0, z=0.0),
              direction=Vec3(x=1.0, y=0.0, z=0.0)),
    ]
    c = _pos_char("C001", ["A, B"])
    g = Gdt(b, b.geo, [c], [], datums=datums)
    g._positions()
    assert {"A", "B"} <= g.referenced

    c_draft = _pos_char("C002", ["A │ Z"])
    g2 = Gdt(b, b.geo, [c_draft], [], datums=datums)
    g2._positions()
    assert any("is a draft" in r for r in g2.reasons)


def test_origin_of_skips_degenerate_zero_direction_axis_datum(caplog):
    """REM-OT-0773: Zero-direction axis datum must not match math.hypot(nd) < 1e-3."""
    b = _builder()
    bad_d = Datum(letter="B", kind="axis", source="engineer", origin=Vec3(x=10.0, y=0.0, z=0.0),
                  direction=Vec3(x=0.0, y=0.0, z=0.0))
    good_d = Datum(letter="C", kind="plane", source="engineer", origin=Vec3(x=20.0, y=0.0, z=0.0),
                   direction=Vec3(x=1.0, y=0.0, z=0.0))
    c = _pos_char("C001", ["B", "C"])
    with caplog.at_level(logging.WARNING, logger="mfgr.drawing.gdt"):
        res = Gdt._origin_of(b.views["top"], 0, c, [bad_d, good_d])
    assert res == ("C", 20.0)
    assert any("degenerate direction vector" in r.message for r in caplog.records)


def test_journal_datum_note_reports_unplaced_letters_when_journals_short():
    """REM-OT-0783: Fewer journals than note datum letters records missing letters explicitly."""
    geo = _geo().model_copy(update={"is_rotational": True})
    v_front = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
                   bbox=(0.0, 0.0, 80.0, 20.0))
    b = Builder(geo, {"front": v_front},
                Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "rotational"))
    g = Gdt(b, geo, [], ["Datums A, B = shaft journals"])
    g._journals = lambda: []
    g._datums()
    assert any("no journal found for A, B" in r for r in g.reasons)
    assert not g.used_notes


def test_verify_frame_datums_flags_unplaced_cited_letter():
    """REM-OT-0782: Placed FCF referencing an unplaced datum letter adds an explicit reason."""
    b = _builder()
    b.add(Ann("L1", "callout", "top", [[Fcf(0.0, unit="gdt", sym="⌖", tol=0.1, datums="A │ D")]]))
    g = Gdt(b, b.geo, [], [])
    g._verify_frame_datums()
    assert any("datum D" in r and "no placed datum feature symbol" in r for r in g.reasons)


def test_ordinate_datums_degrades_gracefully_when_letters_exhausted():
    """REM-OT-0781: Exhausting datum letters A..Z in _ordinate_datums logs reason instead of StopIteration."""
    b = _builder()
    b.views["top"].lines_v = [(0.0, 0.0, 0.0, 40.0), (80.0, 0.0, 80.0, 40.0)]
    b.datum_faces = [("top", "x", 0.0)]
    for ch in "ABCDEFGHJKLMNPRSTUVWXYZ":
        b.add(Ann(b.nid("G"), "callout", "top", [[DatumBox(0.0, unit="gdt", letter=ch)]], target=(10.0, 10.0)))
    b.add(Ann(b.nid("O"), "ordinate", "top", [[Val(0.0)]], axis="x", datum=0.0, p1=(0.0, 20.0)))
    g = Gdt(b, b.geo, [], [])
    g._ordinate_datums()
    assert any("no datum letter available" in r for r in g.reasons)
