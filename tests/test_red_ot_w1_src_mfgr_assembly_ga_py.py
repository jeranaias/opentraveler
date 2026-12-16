"""Regression tests for ga.py W1 straggler fix (REM-OT-0317)."""

from __future__ import annotations

from mfgr.assembly import ga, scene as scene_mod
from mfgr.assembly.model import AssemblyDraft


def test_example_ga_platform_builds_and_renders_valid_bounds_rem_ot_0317():
    d, meshes, shop = ga.example_ga_platform()
    assert isinstance(d, AssemblyDraft)
    assert len(d.operations) > 0
    assert d.rollup is not None and d.rollup["mass"]["kg"] > 0
    # Verify per-part bounds match scene_mod.Bounds shape (pn -> (lo, hi))
    bounds: scene_mod.Bounds = {pn: m.bounds for pn, m in meshes.items() if len(m.v) > 0}
    assert set(bounds) == set(meshes)
    res = ga.general_arrangement_sheet(d, meshes, shop=shop)
    assert res.sheet is not None
