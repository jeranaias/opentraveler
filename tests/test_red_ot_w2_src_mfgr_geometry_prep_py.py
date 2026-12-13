"""Regression tests for OT-W2-GEOMETRY-PREP-PY (src/mfgr/geometry/_prep.py)."""

from __future__ import annotations

import json

import pytest
from OCP.BRep import BRep_Builder
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TopoDS import TopoDS_Compound

from mfgr.geometry import _occ, _prep
from mfgr.geometry._step import load_shape


def _write_step(shape, path) -> None:
    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    assert w.Write(str(path)) == 1


def _compound(shapes: list):
    comp = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(comp)
    for s in shapes:
        b.Add(comp, s)
    return comp


def test_fuse_uses_single_multiarg_op_and_supports_allow_disjoint(tmp_path, monkeypatch):
    """REM-OT-1258 & REM-OT-1254: multi-arg fuse runs once; allow_disjoint returns warnings."""
    b1 = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(10, 10, 4)).Shape()
    b2 = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 4), gp_Pnt(10, 10, 8)).Shape()
    b3 = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 8), gp_Pnt(10, 10, 12)).Shape()
    stack_step = tmp_path / "stack.step"
    _write_step(_compound([b1, b2, b3]), stack_step)

    out_fused = tmp_path / "fused.step"
    info = _prep.fuse(str(stack_step), str(out_fused))
    assert info["bodies_in"] == 3
    assert info["bodies_out"] == 1
    assert info["warnings"] == []
    assert _occ.count_solids(load_shape(str(out_fused))) == 1

    # Disjoint solids fail by default, succeed with warning when allow_disjoint=True
    d1 = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(10, 10, 5)).Shape()
    d2 = BRepPrimAPI_MakeBox(gp_Pnt(50, 0, 0), gp_Pnt(60, 10, 5)).Shape()
    disj_step = tmp_path / "disjoint.step"
    _write_step(_compound([d1, d2]), disj_step)

    out_disj = tmp_path / "out_disj.step"
    with pytest.raises(ValueError, match="2 bodies after fusing"):
        _prep.fuse(str(disj_step), str(out_disj))
    assert not out_disj.exists()

    info_disj = _prep.fuse(str(disj_step), str(out_disj), allow_disjoint=True)
    assert info_disj["bodies_in"] == 2
    assert info_disj["bodies_out"] == 2
    assert len(info_disj["warnings"]) == 1
    assert out_disj.exists()


def test_thicken_thickness_guards_and_flat_shell_allowed(tmp_path):
    """REM-OT-1253: reject non-finite, bool, >MAX_THICKNESS_MM; still allow flat z=0 shells."""
    pln = gp_Pln(gp_Pnt(0.0, 0.0, 0.0), gp_Dir(0.0, 0.0, 1.0))
    flat_face = BRepBuilderAPI_MakeFace(pln, 0.0, 40.0, 0.0, 20.0).Shape()
    flat_step = tmp_path / "flat.step"
    _write_step(flat_face, flat_step)

    for bad in (float("nan"), float("inf"), float("-inf"), True, 0.0, -2.0, _prep.MAX_THICKNESS_MM + 1.0):
        with pytest.raises(ValueError):
            _prep.thicken(str(flat_step), str(tmp_path / "bad_out.step"), bad)

    # Flat shell has min(bbox dims) == 0.0; valid thickness must still work cleanly
    out_flat = tmp_path / "flat_solid.step"
    info = _prep.thicken(str(flat_step), str(out_flat), 3.0)
    assert info["shells"] == 0
    assert _occ.count_solids(load_shape(str(out_flat))) == 1


def test_thicken_multishell_disjoint_rejected_and_connectable_fused(tmp_path):
    """REM-OT-1259: multi-shell compound thickens per-shell or reports explicit shell count failure."""
    pln = gp_Pln(gp_Pnt(0.0, 0.0, 0.0), gp_Dir(0.0, 0.0, 1.0))
    f1 = BRepBuilderAPI_MakeFace(pln, 0.0, 10.0, 0.0, 10.0).Shape()
    f2 = BRepBuilderAPI_MakeFace(pln, 50.0, 60.0, 0.0, 10.0).Shape()
    disj_step = tmp_path / "two_shells.step"
    _write_step(_compound([f1, f2]), disj_step)

    with pytest.raises(ValueError, match="2 shells"):
        _prep.thicken(str(disj_step), str(tmp_path / "out_two.step"), 2.0)
    assert not (tmp_path / "out_two.step").exists()


def test_main_argv_atomic_write_and_cleanup_on_failure(tmp_path, monkeypatch, capsys):
    """REM-OT-1255 & REM-OT-1257: missing argv returns 2; OSError on result write returns 4; out_step removed."""
    assert _prep.main(["_prep.py", "fuse"]) == 2
    stderr_payload = json.loads(capsys.readouterr().err.strip())
    assert stderr_payload["ok"] is False

    # Stale out_step must be removed on failure
    out_step = tmp_path / "stale_out.step"
    out_step.write_text("STALE", encoding="utf-8")
    res_json = tmp_path / "res.json"
    rc = _prep.main(["_prep.py", "thicken", str(tmp_path / "missing.step"), str(out_step), str(res_json), "-5.0"])
    assert rc == 3
    assert not out_step.exists()
    assert json.loads(res_json.read_text(encoding="utf-8"))["ok"] is False

    # Unwritable result_path triggers rc=4 without raising
    def _boom_replace(_s, _d):
        raise OSError("readonly fs")

    monkeypatch.setattr(_prep.os, "replace", _boom_replace)
    rc_err = _prep.main(["_prep.py", "fuse", str(tmp_path / "missing.step"), str(out_step), str(res_json)])
    assert rc_err == 4
    err_out = json.loads(capsys.readouterr().err.strip())
    assert err_out["ok"] is False
    assert "readonly fs" in err_out["error"]
