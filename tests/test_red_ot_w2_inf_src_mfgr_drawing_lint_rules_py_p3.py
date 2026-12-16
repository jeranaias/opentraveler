"""Regression tests for OT-W2-INF-DRAWING-LINT-RULES-PY-P3.

Covers REM-OT-1050, REM-OT-1051, REM-OT-1053, REM-OT-1054, and REM-OT-1055.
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


def test_simultaneous_modifier_and_tol17_datum_box_and_dedups() -> None:
    """REM-OT-1050, 1051, 1053, 1054, 1055: Ⓢ datum accepted; single-space TOL-17; no dupe rules."""
    # Single-space separator catches self-referencing datum while 4-datum frame does NOT false fire
    bad_ctx = _ctx(drawing={"dimensions": [{"text": "│ ⟂ │ 0.2 │ A │ │ A │"}]})
    assert len(rl.rule_tol17_self_referencing_datum(bad_ctx)) == 1

    good_four = _ctx(drawing={"dimensions": [{"text": "12X Ø9 THRU │ ⌖ │ Ø0.8 │ A │ B │ C │ D │"}]})
    assert rl.rule_tol17_self_referencing_datum(good_four) == []

    # Ⓢ Simultaneous modifier accepted in _frame_refs
    refs = rl._frame_refs("│ ⌖ │ Ø0.2 │ A Ⓢ │ B │")
    assert any("AⓈ" in grp for grp in refs)

    # Ellipsis on title/notes caught once by TBN-05, not double-flagged on title by LAY-14
    sm_ell = sv.SheetModel(
        width=297.0, height=210.0, frame=(10.0, 10.0, 287.0, 200.0),
        segs=[], circles=[], balloons=[], arrows=[],
        texts=[sv.Txt("SHORTENED\u2026", 240.0, 20.0, 3.0, 0.0, (220.0, 18.0, 260.0, 22.0), region="title")],
    )
    assert len(rl.rule_tbn05_no_ellipsis(_ctx(sm_ell))) >= 1
    assert rl.rule_lay14_no_ellipsis(_ctx(sm_ell)) == []

    # Floating FCF on sheet deduplicated between TOL-16 and TOL-18
    fcf_txts = [
        sv.Txt("⌖", 100.0, 100.0, 3.0, 0.0, (98.0, 98.0, 102.0, 102.0), region="sheet"),
        sv.Txt("0.1", 108.0, 100.0, 3.0, 0.0, (105.0, 98.0, 111.0, 102.0), region="sheet"),
    ]
    fcf_segs = [
        sv.Seg(96.0, 97.0, 113.0, 97.0, "thin", 1),
        sv.Seg(96.0, 103.0, 113.0, 103.0, "thin", 2),
        sv.Seg(96.0, 97.0, 96.0, 103.0, "thin", 3),
        sv.Seg(104.0, 97.0, 104.0, 103.0, "thin", 4),
        sv.Seg(113.0, 97.0, 113.0, 103.0, "thin", 5),
    ]
    sm_fcf = sv.SheetModel(
        width=297.0, height=210.0, frame=(10.0, 10.0, 287.0, 200.0),
        circles=[], texts=fcf_txts, segs=fcf_segs, balloons=[], arrows=[],
    )
    v16 = rl.rule_tol16_fcf_attached(_ctx(sm_fcf))
    v18 = rl.rule_tol18_fcf_attached(_ctx(sm_fcf))
    if v16:
        assert v18 == []
