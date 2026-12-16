"""Regression tests for src/mfgr/geometry/_analyze.py Part 2."""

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


def test_faceted_retains_pmi_and_orientation_fields(tmp_path, monkeypatch):
    """REM-OT-1206 & REM-OT-1203: _faceted keeps mapped PMI annotations and valid AxisSign orientation."""
    v = np.array([[0.0, 0.0, 0.0], [30.0, 0.0, 0.0], [0.0, 30.0, 0.0], [0.0, 0.0, 10.0]], dtype=float)
    f = np.array([[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]], dtype=np.int32)
    monkeypatch.setattr(ga, "_shape_mesh", lambda *a: Mesh(v=v, f=f))
    hole = Feature(id="H1", kind=FeatureKind.through_hole, face_ids=[], params={"diameter": 10.0},
                   location=Vec3(x=10.0, y=10.0, z=5.0), axis=Vec3(x=0.0, y=0.0, z=1.0))
    monkeypatch.setattr("mfgr.geometry._sources.extract_mesh_holes", lambda m: [hole])
    monkeypatch.setattr(ga, "volume", lambda s: 1500.0)
    from OCP.BRepGProp import BRepGProp
    monkeypatch.setattr(BRepGProp, "SurfaceProperties_s", lambda *a: None)

    pmi = [PmiItem(kind="dimension", type_name="Size - Diameter", name="D1",
                   value=10.0, plus=0.1, minus=-0.1, unit="mm", zone=None, datums=[], face_ids=[])]
    geo = ga._faceted(
        str(tmp_path / "faceted.step"),
        str(tmp_path),
        "shape",
        np.array([0.0, 0.0, 0.0]),
        np.array([30.0, 30.0, 10.0]),
        1,
        50,
        [],
        write_glb=False,
        pmi_items=pmi,
    )
    assert geo.has_pmi is True and len(geo.pmi) == 1
    assert geo.largest_flat_axis in {"+x", "-x", "+y", "-y", "+z", "-z"}


def test_analyze_in_process_hardware_warning_and_rotational_empty_pts_fallback(tmp_path, monkeypatch):
    """REM-OT-1200 & REM-OT-1205: hardware exclusion warning discloses metric scope; rotational empty pts uses bbox fallback."""
    from mfgr.geometry import _features as fx
    from mfgr.model import BBox, Member

    fake_step = tmp_path / "shaft.step"
    fake_step.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")

    class FakeLoaded:
        shape = "full_shape"
        solids = ["main_sol", "hw_sol"]
        warnings: list[str] = []
        pmi: list[PmiItem] = []
        pmi_error: str | None = None
        pmi_issues: list[str] = []

    monkeypatch.setattr(ga, "load_step", lambda p: FakeLoaded())
    monkeypatch.setattr(ga, "count_solids", lambda s: 2)
    monkeypatch.setattr(ga, "bbox", lambda s: (np.array([0.0, -5.0, -5.0]), np.array([60.0, 5.0, 5.0])))
    monkeypatch.setattr(ga, "mesh_only_share", lambda s: 0.0)
    monkeypatch.setattr(ga, "_classify_faceted_and_prismatic", lambda s: (0, False))
    members = [
        Member(index=0, kind="bar", bbox=BBox(min=Vec3(x=0, y=-5, z=-5), max=Vec3(x=60, y=5, z=5)),
               volume_mm3=4000.0, thickness_mm=10.0),
        Member(index=1, kind="hardware", bbox=BBox(min=Vec3(x=0, y=-1, z=-1), max=Vec3(x=2, y=1, z=1)),
               volume_mm3=2.0, thickness_mm=2.0),
    ]
    monkeypatch.setattr(ga, "_members", lambda s, warnings=None: members)
    monkeypatch.setattr(ga, "_dominant_solid", lambda s, m: "main_sol")
    monkeypatch.setattr(ga, "volume", lambda s: 4000.0)
    monkeypatch.setattr(ga, "build_records", lambda s: ([], {}))
    monkeypatch.setattr(fx, "rotational_axis", lambda ctx: SimpleNamespace(
        radial=lambda p: p[1:],
        t=lambda p: float(p[0]),
        dv=np.array([1.0, 0.0, 0.0]),
        axis=np.array([1.0, 0.0, 0.0]),
    ))
    monkeypatch.setattr(ga, "vertices_of", lambda s: [])
    monkeypatch.setattr(ga, "_analyze_obb_and_meta", lambda *a: (None, None, False, None, "+z", False))
    for fn_name in (
        "find_holes", "find_turned", "find_chamfers", "find_fillets", "find_planar_extremes",
    ):
        monkeypatch.setattr(fx, fn_name, lambda *a, **k: None)
    monkeypatch.setattr(ga.gv, "find_face_grooves", lambda ctx: None)
    monkeypatch.setattr(ga.gv, "find_keyed_bores", lambda ctx: None)
    monkeypatch.setattr(ga.gv, "find_shaft_keyseats", lambda *a: None)
    monkeypatch.setattr(ga.gv, "find_shaft_flats", lambda *a: None)

    geo = ga.analyze_in_process(str(fake_step), str(tmp_path), write_glb=False)
    assert any("bbox, volume, surface area and stock exclude these 1 hardware body" in w for w in geo.warnings)
    assert any("derived stock bounds from bounding box" in w for w in geo.warnings)
    assert geo.largest_flat_axis == "+z"
