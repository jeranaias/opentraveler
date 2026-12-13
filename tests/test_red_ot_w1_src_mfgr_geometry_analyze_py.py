from __future__ import annotations

import logging

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

from mfgr.geometry import _analyze, _occ
from mfgr.geometry._step import PmiItem
from mfgr.model import Feature, FeatureKind


def _write_holed_block_step(path) -> None:
    block = BRepPrimAPI_MakeBox(40.0, 30.0, 10.0).Shape()
    hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20.0, 15.0, -1.0), gp_Dir(0.0, 0.0, 1.0)), 4.0, 12.0).Shape()
    part = BRepAlgoAPI_Cut(block, hole).Shape()
    writer = STEPControl_Writer()
    writer.Transfer(part, STEPControl_AsIs)
    assert writer.Write(str(path)) == 1


def test_attach_pmi_skips_unknown_kind_and_preserves_valid_items(caplog):
    feat = Feature(
        id="F001",
        kind=FeatureKind.through_hole,
        face_ids=[1],
        params={"diameter": 8.0, "depth": 10.0},
    )
    pmi = [
        PmiItem(
            kind="dimension",
            value=8.0,
            plus=0.05,
            minus=-0.05,
            type_name="Size:Diameter",
            name="D8",
            face_ids=[1],
        ),
        PmiItem(
            kind="weld_symbol",
            value=3.0,
            type_name="Weld:Fillet",
            name="M8 thread note should be ignored",
            face_ids=[1],
        ),
        PmiItem(
            kind="datum",
            value=None,
            type_name="Datum",
            name="A",
            face_ids=[1],
        ),
    ]
    warnings: list[str] = []
    with caplog.at_level(logging.WARNING):
        annotations = _analyze._attach_pmi([feat], pmi, warnings=warnings)

    assert [a.kind for a in annotations] == ["dimension", "datum"]
    assert feat.kind == FeatureKind.through_hole  # unknown PMI must not mutate feature kind
    assert feat.tolerance is not None and feat.tolerance.plus == 0.05
    assert any("weld_symbol" in w for w in warnings)
    assert any("weld_symbol" in rec.message for rec in caplog.records)


def test_analyze_in_process_survives_undefined_face_normal(tmp_path, monkeypatch):
    step_path = tmp_path / "holed.step"
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    _write_holed_block_step(step_path)

    real_normal = _occ._normal
    calls = 0

    def _undef_first(ad, face, u, v):
        nonlocal calls
        calls += 1
        if calls == 1:
            return None
        return real_normal(ad, face, u, v)

    monkeypatch.setattr(_occ, "_normal", _undef_first)
    geo = _analyze.analyze_in_process(str(step_path), str(out_dir), write_glb=False)

    assert geo.volume_mm3 > 0
    assert any("undefined surface normals" in w for w in geo.warnings)
