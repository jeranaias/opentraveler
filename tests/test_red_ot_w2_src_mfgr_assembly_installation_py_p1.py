"""Wave 2 regression tests for src/mfgr/assembly/installation.py Part 1 (OT-W2-ASSEMBLY-INSTALLATION-PY-P1)."""

from __future__ import annotations

import numpy as np
import pytest

from mfgr.assembly import installation as inst, mesh as M
from mfgr.assembly.installation import ComponentBody, InstallationSpec


def test_unit_system_mass_header_validation_and_imperial_derivation_rem_ot_0329() -> None:
    spec_imp = InstallationSpec(
        part_number="IMP-1", revision="A", description="Imperial", owner="Eng", project="P",
        date="2026-01-01", mass_tb="12.5 lb (EST)", unit_system="imperial",
    )
    assert spec_imp.parts_list_mass_header == "MASS (lb)"

    with pytest.raises(ValueError, match="conflicts"):
        InstallationSpec(
            part_number="BAD-1", revision="A", description="Bad", owner="Eng", project="P",
            date="2026-01-01", mass_tb="12.5 lb", parts_list_mass_header="MASS (kg)",
        )


def test_segments_intersect_scale_normalized_and_text_clamp_inverted_frame_rem_ot_0328_0331() -> None:
    # Long segments separated by 1e-4 mm near collinear must NOT be falsely classified as intersecting
    assert inst._segments_intersect((0.0, 0.0), (5000.0, 0.0), (2500.0, 1e-4), (2500.0, -1e-4)) is False
    # True clear crossing on long segments MUST still intersect
    assert inst._segments_intersect((0.0, 0.0), (5000.0, 0.0), (2500.0, 5.0), (2500.0, -5.0)) is True

    # _place_text_clear on narrow frame (fy1 - fy0 < h + 4) stays centered without clamp inversion
    placed: list = []
    cx, cy = inst._place_text_clear(100.0, 50.0, "LBL", 3.0, "middle", False, (0.0, 48.0, 200.0, 52.0), placed)
    assert 48.0 <= cy <= 52.0
    assert placed[-1][1] <= placed[-1][3]


def test_place_balloons_smart_total_unique_slots_and_audit_thresholds_rem_ot_0330_0327_0326() -> None:
    zbuf = {"idbuf": np.full((8, 8), -1, dtype=np.int64), "lo": np.zeros(2), "px": 1.0, "shape": (8, 8), "body_samples": {}}
    # All targets empty-air -> total must reflect len(targets), NOT 0
    placed, audit = inst.place_balloons_smart(
        [{"find": 1, "key": "k1", "body_ids": [0]}, {"find": 2, "key": "k2", "body_ids": [1]}],
        zbuf, 1.0, 0.0, 0.0, (20.0, 20.0, 60.0, 60.0), (0.0, 0.0, 100.0, 100.0), 3.6, view_name="v",
    )
    assert placed == []
    assert audit.total == 2 and audit.empty_air_anchors == 2

    # Tiny perimeter slots with many close targets -> no duplicate slot coordinates assigned
    zbuf_ok = {"idbuf": np.zeros((20, 20), dtype=np.int64), "lo": np.zeros(2), "px": 1.0, "shape": (20, 20), "body_samples": {0: [(10.0, 10.0)]}}
    targets = [{"find": i, "key": f"k{i}", "body_ids": [0], "explicit_anchors_view": [(10.0 + i * 0.2, 10.0)]} for i in range(1, 9)]
    placed2, audit2 = inst.place_balloons_smart(
        targets, zbuf_ok, 1.0, 0.0, 0.0, (20.0, 20.0, 60.0, 60.0), (15.0, 15.0, 65.0, 65.0), 3.6, view_name="crowded",
    )
    coords = {pt for _, _, _, pt in placed2}
    assert len(coords) == len(placed2)
    assert audit2.total == len(targets)


def test_no_unused_angle_wrapper_and_fixed_scale_deviation_flag_rem_ot_0345_0342() -> None:
    assert not hasattr(inst, "_draw_angle_dim")

    from mfgr.drawing.sheet import Sheet
    sh = Sheet(width=420.0, height=297.0, size_name="A3")
    bodies = [ComponentBody(M.box(400.0, 100.0, 80.0), "b1", find=1)]
    audit, _ = inst._render_shaded_view_with_balloons(
        sh, bodies, (20.0, 20.0, 140.0, 110.0),
        view_name="det", title="DETAIL A", balloon_finds={1}, camera=None,
        bal_r=3.6, max_faces_per_body=None, callouts=(), frame=(10.0, 10.0, 410.0, 287.0),
        placed=[], fixed_scale=10.0,  # exceeds s_fit -> must flag scale_deviation
    )
    assert audit.scale_deviation is True
    assert audit.requested_scale == 10.0
    assert audit.effective_scale is not None and audit.effective_scale < 10.0
