"""Regression tests for src/mfgr/geometry/_analyze.py Part 1."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.geometry import _analyze as ga  # noqa: E402
from mfgr.geometry._sources import Mesh  # noqa: E402
from mfgr.geometry._step import PmiItem  # noqa: E402
from mfgr.model import Feature, FeatureKind, Vec3  # noqa: E402


def _face_feat(fid: str = "F1", dia: float = 25.4) -> Feature:
    return Feature(
        id=fid,
        kind=FeatureKind.through_hole,
        face_ids=[1, 2],
        params={"diameter": dia},
        location=Vec3(x=0.0, y=0.0, z=0.0),
        axis=Vec3(x=0.0, y=0.0, z=1.0),
    )


def test_attach_pmi_normalizes_inch_units_and_skips_unknown_unit():
    """REM-OT-1195: PMI inch values normalize to mm; unknown units warn and are skipped."""
    feat = _face_feat("H1", dia=25.4)
    pmi = [
        PmiItem(kind="dimension", type_name="Size - Diameter", name="D1",
                value=1.0, plus=0.005, minus=-0.002, unit="in", zone=None, datums=[], face_ids=[1]),
        PmiItem(kind="dimension", type_name="Size - Linear", name="L_BAD",
                value=2.0, plus=0.1, minus=-0.1, unit="furlong", zone=None, datums=[], face_ids=[2]),
    ]
    warns: list[str] = []
    anns = ga._attach_pmi([feat], pmi, warnings=warns)
    assert len(anns) == 1
    assert anns[0].unit == "mm"
    assert anns[0].value == 25.4
    assert feat.tolerance is not None and abs(feat.tolerance.plus - 0.127) < 1e-6
    assert any("unrecognized unit" in w for w in warns)


def test_dominant_cap_pair_guards_zero_norm_sum():
    """REM-OT-1197: opposing planar areas canceling to zero vector do not raise/NaN."""
    recs = [
        SimpleNamespace(stype="plane", area=100.0, normal=np.array([0.0, 0.0, 1.0]), point=np.array([0.0, 0.0, 0.0])),
        SimpleNamespace(stype="plane", area=100.0, normal=np.array([0.0, 0.0, -1.0]), point=np.array([0.0, 0.0, 10.0])),
    ]
    assert ga._dominant_cap_pair(recs) is None


def test_members_emits_warning_when_unreadable_solid_is_skipped(monkeypatch):
    """REM-OT-1196: unreadable solid in multi-body analysis records warning instead of silent skip."""
    monkeypatch.setattr(ga, "sub_shapes", lambda s, t: ["good_sol", "bad_sol"])

    def fake_bbox(sol):
        if sol == "bad_sol":
            raise RuntimeError("corrupt brep")
        return np.array([0.0, 0.0, 0.0]), np.array([50.0, 40.0, 10.0])

    monkeypatch.setattr(ga, "bbox", fake_bbox)
    monkeypatch.setattr(ga, "volume", lambda sol: 20000.0)
    monkeypatch.setattr(ga, "vertices_of", lambda sol: [])

    warns: list[str] = []
    mems = ga._members("compound", warnings=warns)
    assert len(mems) == 1
    assert any("1 solid body unreadable" in w for w in warns)


def test_classify_faceted_and_prismatic_reads_face_list_once(monkeypatch):
    """REM-OT-1198: single OCCT pass counts faces once instead of re-scanning in two helpers."""
    import mfgr.geometry._occ as occ

    calls = [0]

    def fake_faces(shape):
        calls[0] += 1
        return []

    monkeypatch.setattr(occ, "face_list", fake_faces)
    nf, prism = ga._classify_faceted_and_prismatic("shape")
    assert (nf, prism) == (0, False)
    assert calls[0] == 1


def test_faceted_degrades_gracefully_on_mass_glb_and_mesh_failures_and_runs_without_glb(tmp_path, monkeypatch):
    """REM-OT-1194, REM-OT-1193, REM-OT-1201, REM-OT-1202: guarded mass/GLB/holes and GLB-independent OBB/holes."""
    from OCP.BRepGProp import BRepGProp

    monkeypatch.setattr(ga, "volume", lambda s: (_ for _ in ()).throw(RuntimeError("mass err")))
    monkeypatch.setattr(BRepGProp, "SurfaceProperties_s", lambda *a: (_ for _ in ()).throw(RuntimeError("area err")))
    monkeypatch.setattr(ga, "export_glb", lambda s, p: (_ for _ in ()).throw(OSError("read-only out dir")))

    # Tetrahedron mesh to verify OBB, flat axis, and supports run even when GLB export fails or write_glb=False
    v = np.array([[0.0, 0.0, 0.0], [20.0, 0.0, 0.0], [0.0, 20.0, 0.0], [0.0, 0.0, 10.0]], dtype=float)
    f = np.array([[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]], dtype=np.int32)
    monkeypatch.setattr(ga, "_shape_mesh", lambda *a: Mesh(v=v, f=f))

    geo = ga._faceted(
        str(tmp_path / "mesh_part.step"),
        str(tmp_path),
        "shape",
        np.array([0.0, 0.0, 0.0]),
        np.array([20.0, 20.0, 10.0]),
        1,
        50,
        [],
        write_glb=True,
    )
    assert geo.glb_path is None
    assert geo.volume_mm3 == 0.0 and geo.surface_area_mm2 == 0.0
    assert geo.obb_size_mm is not None and geo.largest_flat_axis == "+z"
    assert any("mass properties" in w for w in geo.warnings)
    assert any("GLB export failed" in w for w in geo.warnings)

    # Now trigger >12000 face warning and mesh hole extraction exception path with write_glb=False
    geo_hi = ga._faceted(
        str(tmp_path / "hi.step"),
        str(tmp_path),
        "shape",
        np.array([0.0, 0.0, 0.0]),
        np.array([20.0, 20.0, 10.0]),
        1,
        15000,
        [],
        write_glb=False,
    )
    assert any("> 12000 limit" in w for w in geo_hi.warnings)

    monkeypatch.setattr(ga, "_shape_mesh", lambda *a: (_ for _ in ()).throw(ValueError("bad mesh")))
    geo_err = ga._faceted(
        str(tmp_path / "err.step"),
        str(tmp_path),
        "shape",
        np.array([0.0, 0.0, 0.0]),
        np.array([20.0, 20.0, 10.0]),
        1,
        50,
        [],
        write_glb=False,
    )
    assert any("mesh hole extraction skipped" in w for w in geo_err.warnings)
