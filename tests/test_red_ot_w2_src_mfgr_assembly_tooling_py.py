"""Wave 2 regression tests for src/mfgr/assembly/tooling.py (OT-W2-ASSEMBLY-TOOLING-PY)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from mfgr.assembly import mesh as M, tooling as tmod
from mfgr.assembly.tooling import FixtureNotFoundError, ToolingCatalog


def test_rotate_meshes_empty_and_doc_mapping_rem_ot_0476_0477() -> None:
    empty = M.Mesh(v=np.zeros((0, 3), dtype=float), f=np.zeros((0, 3), dtype=int))
    out_e, pt_fn = tmod.rotate_meshes_base_horizontal([empty])
    assert len(out_e) == 1 and len(out_e[0].v) == 0
    assert pt_fn((1.0, 2.0, 3.0)) == (1.0, 2.0, 3.0)

    box = M.box(10.0, 20.0, 30.0, center=(5.0, 10.0, 15.0))
    rot, map_pt = tmod.rotate_meshes_base_horizontal([box])
    assert "(x, y, z) -> (z_max - z, y - y_min, x - x_min)" in (tmod.rotate_meshes_base_horizontal.__doc__ or "")
    p = map_pt((2.0, 4.0, 6.0))
    assert np.allclose(p, (30.0 - 6.0, 4.0 - 0.0, 2.0 - 0.0))
    assert np.allclose(rot[0].v.min(axis=0), [0.0, 0.0, 0.0])


def test_match_solids_no_arbitrary_fallback_and_scaled_tol_rem_ot_0480() -> None:
    small_solid = M.box(20.0, 20.0, 20.0, center=(500.0, 500.0, 500.0))
    far_comp = {"pn": "C-FAR", "kind": "mdf", "bbox_mm": [0.0, 0.0, 0.0, 20.0, 20.0, 20.0]}
    matched = tmod.match_solids_to_components([small_solid], [far_comp])
    assert matched == [None]

    dup_solids = [M.box(40.0, 40.0, 10.0), M.box(40.0, 40.0, 10.0)]
    ambig = {"pn": "C-DUP", "kind": "mdf", "bbox_mm": [-20.0, -20.0, -5.0, 20.0, 20.0, 5.0]}
    assert tmod.match_solids_to_components(dup_solids, [ambig]) == [None]


def test_detect_thickness_validation_and_grouped_nest_notes_rem_ot_0478_0479() -> None:
    cat = ToolingCatalog(
        tooling_dir=Path("."),
        comp_by_pn={
            "PN-36": {"pn": "PN-36", "mass_kg": 2.7},
            "PN-54": {"pn": "PN-54", "mass_kg": 4.05},
        },
    )
    with pytest.raises(ValueError, match="stock_thickness_mm"):
        tmod.detect_nest_thickness_mismatches([], cat, stock_thickness_mm=0.0)
    with pytest.raises(ValueError, match="density_kg_m3"):
        tmod.detect_nest_thickness_mismatches([], cat, stock_thickness_mm=18.0, density_kg_m3=-1.0)
    with pytest.raises(ValueError, match="ratio_threshold"):
        tmod.detect_nest_thickness_mismatches([], cat, stock_thickness_mm=18.0, ratio_threshold=0.0)

    notes = tmod.build_tooling_nest_notes(
        ["PN-36", "PN-54"],
        {"PN-36": 36.0, "PN-54": 54.0},
        cat,
        stock_thickness_mm=18.0,
    )
    assert any("PN-36 MEASURES 36.0 mm" in n and "2x18 mm" in n for n in notes)
    assert any("PN-54 MEASURES 54.0 mm" in n and "3x18 mm" in n for n in notes)


def test_build_spec_typed_missing_fixture_mass_suppression_and_no_dead_locals_rem_ot_0481_0486_0487() -> None:
    cat = ToolingCatalog(
        tooling_dir=Path("."),
        fixtures_by_id={
            "FX-EMPTY": {
                "id": "FX-EMPTY",
                "name": "Zero Mass Fixture",
                "mass_kg": 0.0,
                "components": [{"pn": "C1", "kind": "alu", "mass_kg": "bad"}],
            }
        },
    )
    with pytest.raises(FixtureNotFoundError, match="NOPE"):
        tmod.build_tooling_installation_spec("NOPE", cat)

    spec = tmod.build_tooling_installation_spec("FX-EMPTY", cat)
    assert spec.mass_tb == "SEE WEIGHT NOTE (EST)"
    assert "0.00 kg" not in spec.parts_list_summary[0]
    assert "FIXTURE MASS: SEE WEIGHT NOTE" in spec.parts_list_summary[0]
