"""Wave 2 regression tests for src/mfgr/assembly/ga.py Part 1 (OT-W2-ASSEMBLY-GA-PY-P1)."""

from __future__ import annotations

from unittest.mock import patch

import numpy as np
import pytest

import mfgr.drawing.titleblock as tb
from mfgr.assembly import ga, mesh as M, render as R
from mfgr.assembly.ga import DatumLine, ReferencePoint


def test_project_ortho_handles_empty_vertex_array_and_vectorized_edges_rem_ot_0313_0314() -> None:
    empty_v = M.Mesh(v=np.zeros((0, 3), dtype=float), f=np.array([[0, 0, 0]], dtype=int))
    b_empty = R.Body(empty_v, R.Style())
    b_box = R.Body(M.box(40.0, 20.0, 10.0), R.Style())
    proj = ga.project_ortho_view([b_empty, b_box], "front")
    assert proj.faces_used == 12
    assert len(proj.edges) > 0


def test_principal_data_type_validation_and_degenerate_scale_guard_rem_ot_0312_0311() -> None:
    d, meshes, shop = ga.example_ga_platform()
    with pytest.raises(ValueError, match="principal_data\\[0\\]"):
        ga.general_arrangement_sheet(d, meshes, shop=shop, principal_data=[("ONLY_ONE",)])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="principal_data\\[1\\]"):
        ga.general_arrangement_sheet(d, meshes, shop=shop, principal_data=[("OK", "v"), (123, "bad")])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="scale must be > 0"):
        ga.general_arrangement_sheet(d, meshes, shop=shop, scale=0.0)

    empty_meshes = {k: M.Mesh(v=np.zeros((0, 3), dtype=float), f=np.zeros((0, 3), dtype=int)) for k in meshes}
    res_empty = ga.general_arrangement_sheet(d, empty_meshes, shop=shop)
    assert res_empty.envelope_mm == (100.0, 100.0, 100.0)


def test_ga_datum_refpt_bounds_stacking_and_iso_quadrant_gate_rem_ot_0315_0320_0321_0322() -> None:
    d, meshes, shop = ga.example_ga_platform()
    res = ga.general_arrangement_sheet(
        d,
        meshes,
        shop=shop,
        date="2026-01-01",
        datums=[DatumLine("BAD_X", "x", 99999.0), DatumLine("STA 0", "x", 0.0)],
        reference_points=[
            ReferencePoint("OUTSIDE", (99999.0, 0.0, 0.0)),
            ReferencePoint("RP1", (200.0, 0.0, 100.0)),
            ReferencePoint("RP2", (300.0, 0.0, 120.0)),
            ReferencePoint("RP3", (400.0, 0.0, 140.0)),
        ],
    )
    warns = res.summary.get("warnings", [])
    assert any("BAD_X" in w for w in warns)
    assert any("OUTSIDE" in w for w in warns)
    assert "BAD_X" not in res.summary["texts"]

    fx0, fy0, fx1, fy1 = tb.frame_rect(res.sheet)
    for t in res.sheet.texts():
        if t.kind == "title":
            continue
        bb = t.bbox()
        assert bb[0] >= fx0 and bb[2] <= fx1
        assert bb[1] >= fy0 and bb[3] <= fy1

    # When iso quadrant is forced too small via tiny requested_sheet + huge scale, R.render is not invoked
    with patch.object(ga.R, "render", side_effect=AssertionError("R.render should be skipped when quadrant < 36x30")):
        res_no_iso = ga.general_arrangement_sheet(d, meshes, shop=shop, requested_sheet="A3", scale=1.0, views=("front", "top", "right", "iso"))
    assert "iso" not in res_no_iso.summary["views"]
