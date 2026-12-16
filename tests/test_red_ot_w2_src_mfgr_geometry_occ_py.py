"""Regression tests for OT-W2-GEOMETRY-OCC-PY (src/mfgr/geometry/_occ.py)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

from mfgr.geometry import _occ


def test_resolve_downcast_accepts_falsy_callable_and_fails_loudly(monkeypatch):
    """REM-OT-1247: downcast shim checks None/callable instead of truthiness."""

    class _FalsyCallable:
        def __bool__(self) -> bool:
            return False

        def __call__(self, x):
            return ("falsy", x)

    falsy = _FalsyCallable()
    fake_topods = type("_FakeTopoDS", (), {"Face_s": falsy, "Face": lambda x: ("plain", x)})()
    monkeypatch.setattr(_occ, "TopoDS", fake_topods)
    fn = _occ._resolve_downcast("Face")
    assert fn is falsy

    empty_topods = type("_EmptyTopoDS", (), {})()
    monkeypatch.setattr(_occ, "TopoDS", empty_topods)
    with pytest.raises(ImportError, match="no callable downcast"):
        _occ._resolve_downcast("Face")


def test_bbox_triangulation_fallback_guards_uncovered_and_nonfinite(monkeypatch):
    """REM-OT-1248: triangulation fallback rejects uncovered mesh-only faces and NaN coords."""
    pln = gp_Pln(gp_Pnt(0.0, 0.0, 0.0), gp_Dir(0.0, 0.0, 1.0))
    face = BRepBuilderAPI_MakeFace(pln, 0.0, 5.0, 0.0, 5.0).Shape()
    monkeypatch.setattr(_occ.BRepBndLib, "AddOptimal_s", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(_occ.BRep_Tool, "Surface_s", staticmethod(lambda _f: None))
    monkeypatch.setattr(_occ.BRep_Tool, "Triangulation_s", staticmethod(lambda _f, _loc: None))

    with pytest.raises(ValueError, match="unmeshed"):
        _occ.bbox(face)

    # Restore Surface_s and test non-finite corners
    monkeypatch.undo()
    box = BRepPrimAPI_MakeBox(10.0, 10.0, 10.0).Shape()
    bad_box = MagicMock()
    bad_box.IsVoid.return_value = False
    bad_box.CornerMin.return_value = gp_Pnt(0.0, 0.0, 0.0)
    bad_box.CornerMax.return_value = gp_Pnt(float("inf"), 10.0, 10.0)
    monkeypatch.setattr(_occ, "Bnd_Box", lambda: bad_box)
    monkeypatch.setattr(_occ.BRepBndLib, "AddOptimal_s", staticmethod(lambda *a, **k: None))
    with pytest.raises(ValueError, match="non-finite"):
        _occ.bbox(box)


def test_edge_samples_zero_length_and_n_one():
    """REM-OT-1250: n=1 keeps returning 1 point (W1) and small n never ZeroDivisions."""
    edge = BRepBuilderAPI_MakeEdge(gp_Pnt(0.0, 0.0, 0.0), gp_Pnt(10.0, 0.0, 0.0)).Edge()
    assert len(_occ.edge_samples(edge, n=1)) == 1
    assert _occ.edge_samples(edge, n=0) == []
    assert _occ.edge_samples(edge, n=-3) == []
    pts = _occ.edge_samples(edge, n=2)
    assert len(pts) == 2


def test_build_records_interior_unknown_and_outer_wire_failure(monkeypatch):
    """REM-OT-1246, REM-OT-1249 & REM-OT-1251: unknown interior & outer wire failures stay safe."""
    box = BRepPrimAPI_MakeBox(10.0, 10.0, 10.0).Shape()
    recs, edges = _occ.build_records(box)
    assert len(recs) == 6
    assert len(edges) == 12
    assert all(len(e.faces) == 2 for e in edges.values())
    assert all(len(r.vertices) == 4 for r in recs)

    monkeypatch.setattr(_occ, "_interior_uv", lambda _f, _ad: None)
    monkeypatch.setattr(
        _occ.BRepTools, "OuterWire_s",
        staticmethod(lambda _f: (_ for _ in ()).throw(RuntimeError("no outer wire"))),
    )
    recs_bad, _ = _occ.build_records(box)
    assert all(r.interior_unknown is True for r in recs_bad)
    assert all(r.plane_d is None and r.concave is None for r in recs_bad)
    assert all(r.outer_edges == [] for r in recs_bad)
    assert all(r.outer_wire_error and "no outer wire" in r.outer_wire_error for r in recs_bad)

    # Non-planar curved face with interior_unknown=True must leave normal undefined
    cyl = BRepPrimAPI_MakeCylinder(5.0, 10.0).Shape()
    recs_cyl, _ = _occ.build_records(cyl)
    cyl_faces = [r for r in recs_cyl if r.stype == "cylinder"]
    assert cyl_faces and all(r.normal is None and r.normal_undefined is True and r.concave is None for r in cyl_faces)

    # Narrowed except must NOT swallow non-OCCT exceptions like AssertionError
    monkeypatch.setattr(
        _occ.BRepTools, "OuterWire_s",
        staticmethod(lambda _f: (_ for _ in ()).throw(AssertionError("unexpected bug"))),
    )
    with pytest.raises(AssertionError, match="unexpected bug"):
        _occ.build_records(box)
