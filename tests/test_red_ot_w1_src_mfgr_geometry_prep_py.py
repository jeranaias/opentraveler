from __future__ import annotations

import math

import pytest
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepPrimAPI import BRepPrimAPI_MakeSphere
from OCP.GProp import GProp_GProps
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
from OCP.TopoDS import TopoDS

from mfgr.geometry import _occ, _prep
from mfgr.geometry._step import load_shape


def _write_step(shape, path) -> None:
    writer = STEPControl_Writer()
    writer.Transfer(shape, STEPControl_AsIs)
    assert writer.Write(str(path)) == 1


def _hemisphere_face(radius: float = 60.0):
    sphere = BRepPrimAPI_MakeSphere(radius, 0.0, math.pi / 2.0).Shape()
    faces = _occ.sub_shapes(sphere, TopAbs_FACE)
    # Largest curved spherical cap face
    return max(faces, key=lambda f: _occ.area_and_centroid(f)[0])


def _solid_volume_and_valid(step_path) -> tuple[float, bool]:
    shape = load_shape(str(step_path))
    sols = _occ.sub_shapes(shape, TopAbs_SOLID)
    assert len(sols) == 1
    cast_solid = getattr(TopoDS, "Solid_s", None) or TopoDS.Solid
    solid = cast_solid(sols[0])
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, props)
    return float(props.Mass()), bool(BRepCheck_Analyzer(solid).IsValid())


def test_thicken_inward_on_both_normal_and_reversed_curved_shells(tmp_path):
    face = _hemisphere_face(radius=60.0)
    rev_face = face.Reversed()

    normal_in = tmp_path / "dome_norm.step"
    rev_in = tmp_path / "dome_rev.step"
    normal_out = tmp_path / "solid_norm.step"
    rev_out = tmp_path / "solid_rev.step"
    _write_step(face, normal_in)
    _write_step(rev_face, rev_in)

    info_norm = _prep.thicken(str(normal_in), str(normal_out), 2.0)
    info_rev = _prep.thicken(str(rev_in), str(rev_out), 2.0)

    vol_norm, valid_norm = _solid_volume_and_valid(normal_out)
    vol_rev, valid_rev = _solid_volume_and_valid(rev_out)

    assert valid_norm is True
    assert valid_rev is True
    assert vol_norm > 0.0
    assert vol_rev > 0.0
    # Hemisphere R=60 thickened inward by t=2 gives ~43747.7 mm^3 (vs outward ~46736 mm^3)
    expected_inward = (2.0 / 3.0) * math.pi * (60.0**3 - 58.0**3)
    assert vol_norm == pytest.approx(expected_inward, rel=0.01)
    assert vol_rev == pytest.approx(expected_inward, rel=0.01)
    assert info_norm["offset_mm"] == -2.0
    assert info_rev["offset_mm"] == 2.0

    lo, hi = _occ.bbox(load_shape(str(rev_out)))
    max_extent = max(abs(float(x)) for x in (*lo, *hi))
    assert max_extent <= 60.05


def test_thicken_rejects_bad_thickness_and_cleans_stale_result_on_error(tmp_path):
    empty_step = tmp_path / "missing.step"
    res_json = tmp_path / "res.json"
    res_json.write_text('{"ok": true, "info": {"stale": true}}', encoding="utf-8")

    with pytest.raises(ValueError, match="positive thickness"):
        _prep.thicken(str(empty_step), str(tmp_path / "out.step"), -1.0)

    rc = _prep.main(["_prep.py", "thicken", str(empty_step), str(tmp_path / "out.step"), str(res_json), "-1.0"])
    assert rc == 3
    assert not (tmp_path / "res.json.tmp").exists()
    data = res_json.read_text(encoding="utf-8")
    assert '"ok": false' in data.lower()
