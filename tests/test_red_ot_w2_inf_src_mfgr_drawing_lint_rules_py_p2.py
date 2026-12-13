"""Regression tests for OT-W2-INF-DRAWING-LINT-RULES-PY-P2.

Covers REM-OT-1041, REM-OT-1042, REM-OT-1043, REM-OT-1044, REM-OT-1045,
REM-OT-1046, REM-OT-1047, and REM-OT-1048.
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


def test_lay02_grid_lay05_id_lay08_zero_denom_and_lay10_zone() -> None:
    """REM-OT-1041, 1045, 1046, 1047: overlap detection, zero scale denom, zone exemption."""
    t1 = sv.Txt("25.0", 50.0, 50.0, 3.0, 0.0, (45.0, 48.0, 55.0, 52.0), idx=1, region="sheet")
    t2 = sv.Txt("30.0", 52.0, 50.0, 3.0, 0.0, (47.0, 48.0, 57.0, 52.0), idx=2, region="sheet")
    # Floating arrow outside any line/circle
    arr = sv.Arrow(tip=(120.0, 120.0), dir=(1.0, 0.0), pts=[(120.0, 120.0), (116.0, 121.0), (116.0, 119.0)])
    # Non-zone short sheet text outside frame should NOT be exempted as a zone label
    oob = sv.Txt("A", 5.0, 50.0, 3.0, 0.0, (3.0, 48.0, 7.0, 52.0), idx=3, region="sheet")
    sm = sv.SheetModel(
        width=297.0, height=210.0, frame=(10.0, 10.0, 287.0, 200.0),
        segs=[], circles=[], texts=[t1, t2, oob], balloons=[], arrows=[arr], scale_text="1:0",
    )
    ctx = _ctx(sm)
    assert any(v.rule == "LAY-02" for v in rl.rule_lay02_overlaps(ctx))
    assert any(v.rule == "LAY-05" for v in rl.rule_lay05_arrows(ctx))
    assert any(v.rule == "LAY-08" for v in rl.rule_lay08_scale(ctx))
    assert any(v.rule == "LAY-10" for v in rl.rule_lay10_inside(ctx))


def test_tbn02_rev_norm_ins_non_numeric_and_ins07_inches() -> None:
    """REM-OT-1042, 1043, 1044, 1048: normalized revision, empty/bad nominal, inch conversion."""
    sm = sv.SheetModel(
        width=297.0, height=210.0, frame=(10.0, 10.0, 287.0, 200.0),
        segs=[], circles=[], arrows=[],
        title={"part_number": "PN-100", "revision": "  rev  a "},
        texts=[
            sv.Txt("PN-100", 240.0, 20.0, 3.0, 0.0, (230.0, 18.0, 250.0, 22.0), region="title"),
            sv.Txt("REV A", 260.0, 20.0, 3.0, 0.0, (255.0, 18.0, 265.0, 22.0), region="title"),
            sv.Txt("1.000", 80.0, 100.0, 3.0, 0.0, (75.0, 98.0, 85.0, 102.0), region="sheet"),
            sv.Txt("ALL DIMENSIONS IN INCHES", 50.0, 18.0, 2.5, 0.0, (20.0, 16.0, 80.0, 20.0), region="notes"),
        ],
        balloons=[sv.Balloon("1", [1], ["C1"], 80.0, 105.0, 4.0, (76.0, 101.0, 84.0, 109.0), True, 1)],
    )
    ctx_rev = _ctx(sm, plan=[
        {"id": "C1", "description": "LENGTH", "nominal": 25.4, "plus": 0.25, "minus": 0.25},
        {"id": "C2", "description": "GDT PROFILE", "nominal": ""},  # empty string nominal must not crash!
    ], drawing={"dimensions": []})
    assert rl.rule_tbn02_identity(ctx_rev) == []
    # C2 with empty nominal should not crash rule_ins or rule_tol09/gdt row classifier
    assert isinstance(rl.rule_ins(ctx_rev), list)
    assert rl._is_gdt_row({"nominal": "", "description": "LENGTH"}) is False
    # INS-07 must recognize 25.4 mm == 1.000 in on inch sheets
    assert rl.rule_ins07_attribution(ctx_rev) == []
