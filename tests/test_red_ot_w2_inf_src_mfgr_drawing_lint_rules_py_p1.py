"""Regression tests for OT-W2-INF-DRAWING-LINT-RULES-PY-P1.

Covers REM-OT-1029, REM-OT-1030, REM-OT-1031, REM-OT-1032, REM-OT-1033,
REM-OT-1034, REM-OT-1036, and REM-OT-1038.
"""

from __future__ import annotations

from mfgr.drawing_lint import rules as rl
from mfgr.drawing_lint import svgsheet as sv


def _ctx(sm: sv.SheetModel | None = None, **kw) -> rl.Ctx:
    if sm is None:
        sm = sv.SheetModel(
            width=297.0, height=210.0, frame=(10.0, 10.0, 287.0, 200.0),
            segs=[], circles=[], texts=[], balloons=[], arrows=[],
        )
    return rl.Ctx(
        sheet=sm,
        plan=kw.get("plan", {"characteristics": [], "datums": []}),
        plan_datums=kw.get("plan_datums", set()),
        meta=kw.get("meta", {}),
        drawing=kw.get("drawing", {}),
        geometry=kw.get("geometry", {}),
        cfg=rl.Config(),
    )


def test_numbers_boundary_and_tol01_safe_float_and_segs_digest() -> None:
    """REM-OT-1031, 1032, 1033: boundary numbers, malformed meta tolerances, value-based cache."""
    # Thread designation M6x1.0 pitch shouldn't pollute unrelated fit tokens
    toks = rl.numbers("M6x1.0 2X Ø8.5 H7")
    assert any(t.value == 8.5 for t in toks)

    # Malformed meta tolerances must not crash rule_tol01
    ctx = _ctx(meta={"tolerances": [{"nominal": "N/A", "plus": "bad", "minus": "0.1"}]})
    assert rl.rule_tol01(ctx) == []

    # Value-based _segs_digest distinguishes different segment contents reliably
    s1 = [sv.Seg(0.0, 0.0, 10.0, 0.0, "thin", 1)]
    s2 = [sv.Seg(0.0, 0.0, 20.0, 0.0, "thin", 1)]
    assert rl._segs_digest(s1) != rl._segs_digest(s2)


def test_cmp01_schema_validation_and_zero_length_seg_guards_and_pcd() -> None:
    """REM-OT-1029, 1030, 1034, 1036, 1038: schema guard, zero-len guards, clean PCD."""
    # Missing geometry contract in turned length rule must not KeyError
    ctx_bad_geo = _ctx(geometry={"is_rotational": True, "features": [{"kind": "step"}]})
    assert rl.rule_cmp01_turned_lengths(ctx_bad_geo) == []

    # Zero-length segment in centerlines/features must not ZeroDivisionError
    z_seg = sv.Seg(50.0, 50.0, 50.0, 50.0, "center", 1)
    assert rl._axis_of_other_feature(z_seg, [z_seg]) is False
    sm = sv.SheetModel(
        width=297.0, height=210.0, frame=(10.0, 10.0, 287.0, 200.0),
        segs=[z_seg, sv.Seg(20.0, 20.0, 80.0, 20.0, "hidden", 2)],
        circles=[], texts=[], balloons=[], arrows=[],
        views=[sv.View(box=(15.0, 15.0, 90.0, 90.0), segs=[z_seg], circles=[], pictorial=False)],
    )
    assert isinstance(rl.rule_con04_overrun(_ctx(sm)), list)
    assert isinstance(rl.rule_cmp03_hidden(_ctx(sm)), list)
    assert isinstance(rl.rule_con07_pcd(_ctx(sm)), list)
