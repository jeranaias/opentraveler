"""Wave 2 regression tests for src/mfgr/assembly/drawing.py Part 2 (OT-W2-ASSEMBLY-DRAWING-PY-P2)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from mfgr.assembly import drawing, example
from mfgr.assembly.model import AsmItem, AssemblyDraft, Bom, BomLine


def test_place_balloons_exits_cleanly_when_points_stuck_at_border_rem_ot_0285() -> None:
    box = (0.0, 0.0, 40.0, 40.0)
    ext = (5.0, 5.0, 35.0, 35.0)
    anchors = [(i, 20.0 + i * 0.1, 20.0, f"L{i}") for i in range(1, 7)]
    placed = drawing.place_balloons(anchors, ext, box, r=4.0, min_sep=10.0, avoid_silhouette=True)
    assert len(placed) == 6
    for _, (bx, by) in placed:
        assert box[0] <= bx <= box[2]
        assert box[1] <= by <= box[3]


def test_standalone_consumable_ready_gating_and_no_demo_shop_fallback_rem_ot_0282_0283(tmp_path: Path) -> None:
    bad_spec = drawing._render_standalone_consumable_sheet(
        pn="ADH-BAD",
        rev="A",
        description="Broken ellipsis description...",
        unit="ml",
        supplier="ChemCo",
        mpn="C-1",
        cure_min=30.0,
        used_ops=["OP 10"],
        out_dir=tmp_path / "bad",
        shop=None,
        date="2026-01-01",
        watermark=None,
    )
    assert bad_spec["ready"] is False

    good_spec = drawing._render_standalone_consumable_sheet(
        pn="ADH-OK",
        rev="A",
        description="Clean Epoxy Adhesive",
        unit="ml",
        supplier="ChemCo",
        mpn="C-2",
        cure_min=30.0,
        used_ops=["OP 10"],
        out_dir=tmp_path / "ok",
        shop=None,
        date="2026-01-01",
        watermark=None,
    )
    assert good_spec["ready"] is True

    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Top"),
            "ADH": AsmItem(part_number="ADH", kind="consumable", description="Epoxy", unit="ml"),
        },
        lines=[BomLine(id="L001", parent="TOP", child="ADH", find=1, unit="ml")],
    )
    d = AssemblyDraft(id="d_con", root="TOP", revision="A", ebom=bom, mbom=bom)
    with patch("mfgr.routing.shop.demo_shop", side_effect=AssertionError("demo_shop must not be called")):
        res = drawing.write_consumable_spec_sheets(d, tmp_path / "out_none", shop=None, date="2026-01-01")
    assert len(res) == 1
    assert res[0]["ready"] is True

    shop = example.shop()
    res_shop = drawing.write_consumable_spec_sheets(d, tmp_path / "out_shop", shop=shop, date="2026-01-01")
    assert len(res_shop) == 1
    assert Path(res_shop[0]["pdf"]).is_file()
