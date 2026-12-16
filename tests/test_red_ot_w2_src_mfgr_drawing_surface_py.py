"""Regression tests for OT-W2-DRAWING-SURFACE-PY.

Covers:
  - REM-OT-0976: Inch/µin Ra specs preserve µin unit instead of emitting unitless metric Ra
  - REM-OT-0977: _leader validates view existence while respecting delayed detail view when groove_geom set
  - REM-OT-0973: Duplicate journal sections only receive one surface texture leader
  - REM-OT-0979: Malformed or non-finite groove_geom recorded safely without unpack ValueError
  - REM-OT-0978: Idempotent groove callout append avoids duplicating surface finish lines
  - REM-OT-0974: Multi-clause surface notes process all Ra specs and only consume note if all succeed
  - REM-OT-0975: Specific surface clauses never misclassified as general; conflicting general finishes warn
"""

from __future__ import annotations

from types import SimpleNamespace

from mfgr.drawing.annotate import Ann, Val
from mfgr.drawing.surface import SURF, apply_surface
from mfgr.model import BBox, Feature, FeatureKind, Vec3


class _StubBuilder:
    def __init__(self, views=None, family="rotational", groove_geom=None, geo=None):
        self.o = SimpleNamespace(family=family)
        self.views = views if views is not None else {"front": SimpleNamespace(bbox=(0.0, -20.0, 80.0, 20.0), lines_v=[], hidden=[], project=lambda p: (p[0], p[1]))}
        self.groove_geom = groove_geom
        self.anns = []
        self._n = 0
        self.geo = geo

    def nid(self, pfx):
        self._n += 1
        return f"{pfx}{self._n}"

    def add(self, a):
        self.anns.append(a)


def test_uin_units_preserved_and_missing_view_handled():
    b = _StubBuilder(views={"top": SimpleNamespace(bbox=(0.0, 0.0, 10.0, 10.0))}, groove_geom=(0.0, 2.0, 5.0, 9.0))
    from mfgr.drawing.surface import Surface
    s = Surface(b, SimpleNamespace(features=[]), [], [], "")
    s._leader((2.0, 7.0), "32 µin", view="detail")
    assert b.anns[-1].view == "detail"  # delayed detail allowed with valid groove_geom
    assert b.anns[-1].lines == [[SURF, " Ra 32 µin"]]

    s._leader((5.0, 5.0), "1.6", view="missing_view")
    assert b.anns[-1].view == "top"
    assert any("not found" in r for r in s.reasons)


def test_duplicate_journals_bad_groove_geom_and_idempotent_groove_append():
    geo = SimpleNamespace(
        bbox=BBox(min=Vec3(x=0, y=-10, z=-10), max=Vec3(x=80, y=10, z=10)),
        features=[Feature(id="J1", kind=FeatureKind.turned_diameter, location=Vec3(x=20, y=0, z=0), params={"diameter": 20.0, "length": 15.0})],
    )
    b = _StubBuilder(groove_geom=(1.0, 2.0), geo=geo)  # wrong arity (2 instead of 4)
    from mfgr.drawing.surface import Surface
    s = Surface(b, geo, [], [], "")
    s.g._journals = lambda: [geo.features[0], geo.features[0]]
    s.g._sections = lambda: [(geo.features[0], 12.5, 27.5, 10.0), (geo.features[0], 12.5, 27.5, 10.0)]
    assert s._place("journal", "0.4") is True
    assert len(b.anns) == 1  # deduplicated to 1 leader

    # Invalid groove_geom logs reason and falls back cleanly to GROOVE callout without duplicating
    groove_ann = Ann("C1", "callout", "front", [[Val(3.0), " GROOVE"]])
    b.anns.append(groove_ann)
    assert s._place("groove", "0.8") is True
    assert s._place("groove", "0.8") is True
    assert sum(1 for ln in groove_ann.lines if ln and ln[0] == SURF) == 1
    assert any("groove_geom" in r for r in s.reasons)


def test_multi_ra_note_and_specific_vs_general_classification():
    groove_ann = Ann("C1", "callout", "front", [["GROOVE"]])
    b = _StubBuilder(groove_geom=(0.0, 4.0, 6.0, 10.0))
    b.anns.append(groove_ann)
    geo = SimpleNamespace(features=[])
    used, fin, reasons, gen = apply_surface(
        b,
        geo,
        [],
        notes=["Groove Ra 0.8; missing widget Ra 3.2"],
        finish="Other groove Ra 0.4; elsewhere Ra 1.6; general Ra 3.2",
    )
    # Only partial placement in note -> note NOT dropped from notes list
    assert used == []
    assert any("missing widget" in r for r in reasons)
    # "Other groove Ra 0.4" was NOT misclassified as general (groove leader placed on detail)
    assert any(a.view == "detail" and "0.4" in str(a.lines) for a in b.anns)
    assert gen == "3.2"
    assert any("conflicting general surface texture" in r for r in reasons)
    assert "UOS" in fin
