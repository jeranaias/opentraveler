"""Regression tests for installation.py W1 straggler fixes (REM-OT-0324, 0325, 0338, 0339, 0346)."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest

from mfgr.assembly import ga as ga_mod, installation as inst, mesh as mesh_mod
from mfgr.drawing.sheet import Sheet


def _base_body(find: int = 1, *, hidden: bool = False) -> inst.ComponentBody:
    return inst.ComponentBody(
        mesh=mesh_mod.box(60.0, 40.0, 20.0, (0.0, 0.0, 0.0)),
        key=f"L{find}",
        find=find,
        is_hidden_internal=hidden,
    )


def test_scale_text_derived_and_verified_at_init_and_render_rem_ot_0324():
    spec = inst.InstallationSpec(
        part_number="INS-001",
        revision="A",
        description="Test Installation",
        owner="Test",
        project="Proj",
        date="2026-01-01",
        mass_tb="1.0 kg",
        ortho_scale=0.2,
        scale_text="",
        overall_bodies=[_base_body(1)],
    )
    assert spec.scale_text == "1:5"

    # Detail specifier with parenthesized qualifier matching base ratio is permitted
    spec_ok = inst.InstallationSpec(
        part_number="INS-001",
        revision="A",
        description="Test Installation",
        owner="Test",
        project="Proj",
        date="2026-01-01",
        mass_tb="1.0 kg",
        ortho_scale=0.2,
        scale_text="1:5 (DETAILS 1:2)",
        overall_bodies=[_base_body(1)],
    )
    assert spec_ok.scale_text == "1:5 (DETAILS 1:2)"

    # Mismatched scale_text rejected at construction
    with pytest.raises(ValueError, match="scale"):
        inst.InstallationSpec(
            part_number="INS-001",
            revision="A",
            description="Test Installation",
            owner="Test",
            project="Proj",
            date="2026-01-01",
            mass_tb="1.0 kg",
            ortho_scale=0.2,
            scale_text="1:10",
            overall_bodies=[_base_body(1)],
        )

    # Post-init mutation also caught at render_installation_sheets()
    spec.ortho_scale = 0.5
    with pytest.raises(ValueError, match="scale"):
        inst.render_installation_sheets(spec)

    # DetailViewSpec scale verification
    dv_auto = inst.DetailViewSpec(
        letter="A",
        title="Detail A",
        parent_view="side",
        parent_center_mm=(0.0, 0.0, 0.0),
        parent_radius_mm=30.0,
        bodies=[_base_body(1)],
        fixed_scale=0.5,
    )
    assert dv_auto.scale_text == "1:2 (ISOMETRIC)"

    with pytest.raises(ValueError, match="scale"):
        inst.DetailViewSpec(
            letter="B",
            title="Detail B",
            parent_view="side",
            parent_center_mm=(0.0, 0.0, 0.0),
            parent_radius_mm=30.0,
            bodies=[_base_body(1)],
            fixed_scale=0.5,
            scale_text="1:5 (ISOMETRIC)",
        )


def test_place_balloons_smart_incremental_eval_fast_and_valid_rem_ot_0325():
    n_t = 24
    targets = [
        {
            "find": i + 1,
            "key": f"K{i + 1}",
            "body_ids": [i],
            "explicit_anchors_view": [(float((i % 6) * 20 - 50), float((i // 6) * 20 - 30))],
            "pref_deg": None,
            "is_hidden": False,
        }
        for i in range(n_t)
    ]
    zbuf = {
        "body_samples": {},
        "idbuf": np.full((64, 64), -1, dtype=np.int32),
        "lo": np.array([-80.0, -80.0], dtype=float),
        "px": 2.5,
        "shape": (64, 64),
    }
    t0 = time.monotonic()
    placed, audit = inst.place_balloons_smart(
        targets,
        zbuf,
        s=1.0,
        dx=150.0,
        dy=120.0,
        ext=(80.0, 60.0, 220.0, 180.0),
        box=(20.0, 20.0, 280.0, 220.0),
        bal_r=3.2,
        view_name="bench",
    )
    elapsed = time.monotonic() - t0
    assert len(placed) == n_t
    assert audit.total == n_t
    assert elapsed < 5.0


def test_draw_ortho_datums_and_dims_skips_v_dim_missing_p2_without_desync_rem_ot_0338():
    sh = Sheet(width=420.0, height=297.0, size_name="A3")
    proj = ga_mod.OrthoProjection(
        name="side",
        view_dir=np.array([0.0, 1.0, 0.0]),
        right=np.array([1.0, 0.0, 0.0]),
        up=np.array([0.0, 0.0, 1.0]),
        edges=[((0.0, 0.0), (100.0, 0.0)), ((0.0, 0.0), (0.0, 80.0))],
        bbox=(0.0, 0.0, 100.0, 80.0),
    )
    dims = [
        inst.ViewDim(kind="v", p1_mm=(0.0, 0.0, 0.0), p2_mm=None, offset_mm=10.0, label="SKIP"),
        inst.ViewDim(kind="v", p1_mm=(10.0, 0.0, 0.0), p2_mm=(10.0, 0.0, 50.0), offset_mm=12.0, label="50.0"),
    ]
    placed: list[tuple[float, float, float, float]] = []
    inst._draw_ortho_datums_and_dims(
        sh,
        proj,
        ox=100.0,
        oy=100.0,
        scale=1.0,
        view_box=(100.0, 100.0, 200.0, 180.0),
        datums=[],
        dims=dims,
        frame=(10.0, 10.0, 410.0, 287.0),
        placed=placed,
        owner="side_test",
    )
    assert any(t.s == "50.0" for t in sh.texts())


def test_render_shaded_view_with_balloons_keeps_hidden_only_bodies_rem_ot_0339():
    sh = Sheet(width=420.0, height=297.0, size_name="A3")
    placed: list[tuple[float, float, float, float]] = []
    hidden_body = _base_body(find=7, hidden=True)
    audit, _xform = inst._render_shaded_view_with_balloons(
        sh,
        [hidden_body],
        (40.0, 40.0, 220.0, 180.0),
        view_name="iso_hidden",
        title="HIDDEN ONLY VIEW",
        balloon_finds={7},
        camera=None,
        bal_r=3.4,
        max_faces_per_body=None,
        callouts=(),
        frame=(10.0, 10.0, 410.0, 287.0),
        placed=placed,
    )
    assert audit.total == 1
    assert audit.finds_placed == [7]


def test_write_installation_drawings_blocks_path_traversal_rem_ot_0346(tmp_path):
    spec = inst.InstallationSpec(
        part_number="..",
        revision="..",
        description="Traversal Test",
        owner="Test",
        project="Proj",
        date="2026-01-01",
        mass_tb="1.0 kg",
        scale_text="N/A",
        parts_list=[inst.PartsListRow(find=1, part_number="KIT-1", description="Kit", qty="1", unit="ea")],
    )
    out_dir = tmp_path / "inst_out"
    with pytest.raises(ValueError, match="invalid output stem"):
        inst.write_installation_drawings(spec, out_dir, stem="../escape")
    with pytest.raises(ValueError, match="invalid output stem"):
        inst.write_installation_drawings(spec, out_dir, stem="sub/dir")

    # Even with hostile '..' part_number/revision and stem=None, files stay safely inside out_dir
    _res, files = inst.write_installation_drawings(spec, out_dir)
    out_resolved = out_dir.resolve()
    for paths in files.values():
        for p in paths:
            assert Path(p).resolve().is_relative_to(out_resolved)
