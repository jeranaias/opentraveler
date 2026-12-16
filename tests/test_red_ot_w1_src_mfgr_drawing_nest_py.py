"""Regression tests for OT-W1-DRAWING-NEST-PY (REM-OT-0886..0889, 0894, 0902)."""

from __future__ import annotations

import pytest

from mfgr.drawing.nest import (
    NestInput,
    NestPart,
    _rotate_part_dict,
    check_nest,
    compute_nest_content_hash,
    nest_sheet,
    repack_nest_to_bed,
    write_nest_layout,
)


def _rect_poly(w: float, h: float, ox: float = 0.0, oy: float = 0.0):
    return [(ox, oy), (ox + w, oy), (ox + w, oy + h), (ox, oy + h), (ox, oy)]


def test_rotate_part_dict_refreshes_bbox_and_accumulates_angle():
    p = {
        "nest_id": "P1",
        "outer": _rect_poly(100.0, 40.0),
        "bbox": (0.0, 0.0, 100.0, 40.0),
        "rotated_deg": 30.0,
    }
    rot = _rotate_part_dict(p, 90.0)
    assert rot["w"] == pytest.approx(40.0)
    assert rot["h"] == pytest.approx(100.0)
    assert rot["bbox"] == pytest.approx((0.0, 0.0, 40.0, 100.0))
    assert rot["rotated_deg"] == pytest.approx(120.0)


def test_repack_twin_alignment_is_order_independent_and_updates_placed_bbox():
    p_tall = {"nest_id": "T1", "outer": _rect_poly(120.0, 200.0)}
    p_wide = {"nest_id": "W1", "outer": _rect_poly(200.0, 120.0)}

    res_ab = repack_nest_to_bed([p_tall, p_wide], align_symmetric_twins=True)
    res_ba = repack_nest_to_bed([p_wide, p_tall], align_symmetric_twins=True)

    by_id_ab = {d["nest_id"]: d for sh in res_ab for d in sh}
    by_id_ba = {d["nest_id"]: d for sh in res_ba for d in sh}
    assert by_id_ab["T1"]["w"] == pytest.approx(200.0)
    assert by_id_ba["T1"]["w"] == pytest.approx(200.0)
    x0, y0, x1, y1 = by_id_ab["T1"]["bbox"]
    assert (x0, y0) != (0.0, 0.0)
    assert x1 - x0 == pytest.approx(200.0)
    assert y1 - y0 == pytest.approx(120.0)

    with pytest.raises(ValueError, match="missing valid outer polygon"):
        repack_nest_to_bed([{"nest_id": "EMPTY", "outer": []}])


def test_check_nest_guards_empty_outer_and_gates_unverified_release(tmp_path):
    empty_p = NestPart(nest_id="BAD", part_number="EX-1", revision="A", outer=[])
    ni_empty = NestInput(
        nest_id="NS-EMPTY",
        material_code="AL-3",
        stock_length_mm=1000.0,
        stock_width_mm=500.0,
        stock_thickness_mm=3.0,
        parts=[empty_p],
    )
    chks = {c.id: c for c in check_nest(ni_empty, [empty_p], [])}
    assert not chks["NST-01"].ok and chks["NST-01"].severity == "critical"

    # Unverified RELEASED status or dummy signers must be downgraded to CHECK PRINT
    ni_unv = NestInput(
        nest_id="../../esc/NS-01",
        revision="../B",
        material_code="AL-3",
        stock_length_mm=1000.0,
        stock_width_mm=500.0,
        stock_thickness_mm=3.0,
        status="RELEASED",
        checked_by="Alice",
        approved_by="Bob",
        parts=[NestPart(nest_id="P1", part_number="EX-1", revision="A", outer=_rect_poly(100.0, 80.0, 20.0, 20.0))],
    )
    out = tmp_path / "nest_out"
    res_unv, paths = write_nest_layout(ni_unv, out)
    svg_unv = paths["svg"].read_text(encoding="utf-8")
    assert "CHECK PRINT" in svg_unv
    for p in paths.values():
        assert p.resolve().is_relative_to(out.resolve())
        assert ".." not in p.name

    # Verified SHA-256 + signer record unlocks RELEASED
    ni_ok = ni_unv.model_copy(update={"nest_id": "NS-01", "revision": "B", "status": None})
    h = compute_nest_content_hash(ni_ok)
    ni_ok = ni_ok.model_copy(update={
        "content_hash": h,
        "signer_record": {"checked_by": "Alice", "approved_by": "Bob", "rev": "B", "content_hash": h},
    })
    res_ok = nest_sheet(ni_ok)
    assert any("RELEASED" == t.s for t in res_ok.sheet.texts())
