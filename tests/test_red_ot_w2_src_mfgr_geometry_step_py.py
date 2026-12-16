"""Regression tests for OT-W2-GEOMETRY-STEP-PY (src/mfgr/geometry/_step.py)."""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

import pytest
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDocStd import TDocStd_Document
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.UnitsMethods import UnitsMethods_LengthUnit
from OCP.XCAFDoc import XCAFDoc_DocumentTool

from mfgr.geometry import _step
from mfgr.geometry._occ import sub_shapes


def _write_box_step(path) -> None:
    w = STEPControl_Writer()
    w.Transfer(BRepPrimAPI_MakeBox(20.0, 12.0, 8.0).Shape(), STEPControl_AsIs)
    assert w.Write(str(path)) == 1


def test_doc_length_scale_to_mm_queries_xcaf_unit_and_flags_missing():
    """REM-OT-1279: XCAFDoc_LengthUnit converts document length unit to mm and flags missing."""
    issues: list[str] = []
    doc_in = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
    XCAFDoc_DocumentTool.SetLengthUnit_s(doc_in, 0.0254, UnitsMethods_LengthUnit.UnitsMethods_LengthUnit_Meter)
    assert _step._doc_length_scale_to_mm(doc_in, issues) == pytest.approx(25.4)
    assert issues == []

    doc_empty = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
    assert _step._doc_length_scale_to_mm(doc_empty, issues) == 1.0
    assert any("missing" in x for x in issues)


def test_read_pmi_scales_units_guards_nonfinite_and_datum_name(monkeypatch):
    """REM-OT-1279, REM-OT-1282 & REM-OT-1278: scales non-mm PMI, rejects NaN/Inf, survives datum GetName errors."""
    doc = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
    XCAFDoc_DocumentTool.SetLengthUnit_s(doc, 0.0254, UnitsMethods_LengthUnit.UnitsMethods_LengthUnit_Meter)
    box = BRepPrimAPI_MakeBox(10.0, 10.0, 10.0).Shape()
    faces = sub_shapes(box, TopAbs_FACE)

    dim_ok = MagicMock()
    dim_ok.GetType.return_value = "XCAFDimTolObjects_DimensionType_Size_Diameter"
    dim_ok.GetValue.return_value = 1.0  # 1 inch -> 25.4 mm
    dim_ok.IsDimWithPlusMinusTolerance.return_value = True
    dim_ok.GetUpperTolValue.return_value = 0.01
    dim_ok.GetLowerTolValue.return_value = -0.005

    dim_nan = MagicMock()
    dim_nan.GetType.return_value = "XCAFDimTolObjects_DimensionType_Location_Linear_Distance"
    dim_nan.GetValue.return_value = float("nan")
    dim_nan.IsDimWithPlusMinusTolerance.return_value = True
    dim_nan.GetUpperTolValue.return_value = float("inf")
    dim_nan.GetLowerTolValue.return_value = 0.0

    ang_dim = MagicMock()
    ang_dim.GetType.return_value = "XCAFDimTolObjects_DimensionType_Location_Angular"
    ang_dim.GetValue.return_value = 45.0
    ang_dim.IsDimWithPlusMinusTolerance.return_value = False
    ang_dim.IsDimWithRange.return_value = False

    bad_datum = MagicMock()
    bad_datum.GetName.side_effect = RuntimeError("datum name boom")

    dtool = MagicMock()
    dim_labs = [MagicMock(), MagicMock(), MagicMock()]
    gt_labs: list = []
    dt_labs = [MagicMock()]

    class _FakeSeq:
        def __init__(self, items=()):
            self._items = list(items)

        def Length(self):
            return len(self._items)

        def Value(self, idx):
            return self._items[idx - 1]

    dtool.GetDimensionLabels.side_effect = lambda seq: seq._items.extend(dim_labs)
    dtool.GetGeomToleranceLabels.side_effect = lambda seq: seq._items.extend(gt_labs)
    dtool.GetDatumLabels.side_effect = lambda seq: seq._items.extend(dt_labs)

    monkeypatch.setattr(_step, "_label_sequence", lambda: _FakeSeq)
    monkeypatch.setattr(XCAFDoc_DocumentTool, "DimTolTool_s", staticmethod(lambda _main: dtool))
    attr_map = {
        dim_labs[0]: dim_ok,
        dim_labs[1]: dim_nan,
        dim_labs[2]: ang_dim,
        dt_labs[0]: bad_datum,
    }
    monkeypatch.setattr(_step, "_attr", lambda _cls, lab: MagicMock(GetObject=lambda l=lab: attr_map[l]))
    monkeypatch.setattr(_step, "_label_name", lambda *a, **k: "D1")
    monkeypatch.setattr(_step, "_ref_faces", lambda *a, **k: [0])

    issues: list[str] = []
    items = _step._read_pmi(doc, MagicMock(), box, issues)
    assert len(items) == 3  # 3 dimensions; unnamed datum skipped cleanly without aborting pass
    assert items[0].unit == "mm"
    assert items[0].value == pytest.approx(25.4)
    assert items[0].plus == pytest.approx(0.254)
    assert items[0].minus == pytest.approx(0.127)
    assert items[1].value is None
    assert items[1].plus is None
    assert items[2].unit == "deg"
    assert items[2].value == pytest.approx(45.0)
    assert any("non-finite" in msg for msg in issues)
    assert any("datum 1: name" in msg for msg in issues)
    assert len(faces) == 6


def test_face_indexer_handles_reversed_faces_and_edges_and_records_shape_miss():
    """REM-OT-1280 & REM-OT-1283: O(1) indexer handles face/edge refs; _get_shape misses emit issues."""
    box = BRepPrimAPI_MakeBox(10.0, 10.0, 10.0).Shape()
    faces = _step.face_list(box)
    edges = sub_shapes(box, TopAbs_EDGE)
    index_of = _step._build_face_indexer(box)

    assert index_of(faces[2].Reversed()) == [2]
    assert len(index_of(edges[0])) == 2

    issues: list[str] = []
    bad_stool = MagicMock()
    bad_stool.GetShape.side_effect = RuntimeError("shape lookup failed")
    res = _step._get_shape(bad_stool, MagicMock(), issues, "test ref")
    assert res is None
    assert any("shape lookup failed" in m for m in issues)


def test_with_pmi_false_preserves_and_logs_xcaf_issues(monkeypatch, tmp_path, caplog):
    """REM-OT-1281: with_pmi=False retains _xcaf_read issues on LoadedStep and logs warnings."""
    step_path = tmp_path / "box.step"
    _write_box_step(step_path)

    box = BRepPrimAPI_MakeBox(10.0, 10.0, 10.0).Shape()
    monkeypatch.setattr(_step, "_xcaf_read", lambda _p: (MagicMock(), MagicMock(), box, ["gdt mode disabled"]))

    with caplog.at_level(logging.WARNING):
        loaded = _step.load_step(str(step_path), with_pmi=False)
    assert loaded.pmi_issues == ["gdt mode disabled"]
    assert "PMI partly read: gdt mode disabled" in caplog.text
