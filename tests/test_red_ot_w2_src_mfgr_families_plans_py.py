"""Wave 2 regression tests for ``mfgr.families.plans`` (OT-W2-FAMILIES-PLANS-PY)."""

from __future__ import annotations

from types import SimpleNamespace

import mfgr.families.plans as plans_mod
from mfgr.model import (
    BBox,
    Confidence,
    Material,
    Member,
    Operation,
    PartGeometry,
    PartInput,
    PrintSpec,
    Routing,
    ShopConfig,
    StockKind,
    Vec3,
    WorkCenter,
)


def _kit_geo(step_name: str, members: list[Member], vol: float = 2000.0) -> PartGeometry:
    return PartGeometry(
        source_file=step_name,
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=200, y=80, z=10)),
        volume_mm3=vol,
        surface_area_mm2=1500.0,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(200.0, 80.0, 10.0),
        removed_volume_mm3=0.0,
        features=[],
        bodies=len(members),
        members=members,
    )


def _shop(*, rates: list[float | None] | None = None) -> ShopConfig:
    wcs = []
    for i, r in enumerate(rates if rates is not None else [80.0]):
        wcs.append(
            WorkCenter(
                id=f"qc{i}",
                name=f"QC-{i}",
                process_id="p_insp",
                process_name="Inspect",
                kind="inspect",
                max_envelope_mm=(1000.0, 500.0, 500.0),
                labor_rate_per_hr=60.0,
                machine_rate_per_hr=r,  # type: ignore[arg-type]
                default_setup_min=5.0,
            )
        )
    return ShopConfig(
        name="Plan Shop",
        work_centers=wcs,
        materials=[Material(code="AL6061-T6", name="Al 6061-T6", density_g_cm3=2.7, machinability=1.0)],
    )


def test_rem_ot_1156_1157_kit_extraction_mismatch_and_failure_preserve_overall_rows(tmp_path, monkeypatch):
    step_p = tmp_path / "kit.step"
    step_p.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")
    members = [
        Member(
            index=i,
            kind="plate",
            bbox=BBox(min=Vec3(x=i * 30.0, y=0, z=0), max=Vec3(x=i * 30.0 + 10.0, y=50, z=5)),
            volume_mm3=2500.0,
            thickness_mm=5.0,
        )
        for i in range(2)
    ]
    geo = _kit_geo("kit.step", members, vol=5000.0)
    part = PartInput(part_number="KIT-1", material="AL6061-T6", quantity=2, step_path=str(step_p), process_family="routed_panel")
    routing = Routing(
        part_number="KIT-1",
        revision="A",
        family="routed_panel",
        operations=[Operation(seq=10, work_center_id="qc0", process_id="p_insp", description="Route",
                              setup_min=0.0, run_min_per_part=1.0, machine_min_per_part=1.0,
                              confidence=Confidence(score=1.0, ready=True))],
    )

    import mfgr.drawing.kit as kit_mod

    monkeypatch.setattr(kit_mod, "is_disconnected_kit", lambda g: True)

    # Mismatched volume/piece count must refuse kit replacement and keep overall/body rows
    monkeypatch.setattr(
        kit_mod,
        "analyze_kit_solids",
        lambda *a, **kw: SimpleNamespace(pieces=[SimpleNamespace(code="A")], is_z_stacked_plate=False, total_vol_mm3=100.0),
    )
    plan_mismatch = plans_mod.draft_family_plan(part, geo, routing, "routed_panel", _shop())
    assert any(c.measure and c.measure.what == "overall" for c in plan_mismatch.characteristics)
    assert any("does not match analyzed geometry" in n for n in plan_mismatch.notes)

    # Raised exception during extraction must preserve overall rows and add a note
    monkeypatch.setattr(kit_mod, "analyze_kit_solids", lambda *a, **kw: (_ for _ in ()).throw(ValueError("bad solid")))
    plan_err = plans_mod.draft_family_plan(part, geo, routing, "routed_panel", _shop())
    assert any(c.measure and c.measure.what == "overall" for c in plan_err.characteristics)
    assert any("Kit solid inspection skipped" in n for n in plan_err.notes)


def test_rem_ot_1160_dead_kit_touch_and_ws_symbols_removed():
    assert not hasattr(plans_mod, "_touch")
    assert not hasattr(plans_mod, "KIT_GAP_MM")
    assert not hasattr(plans_mod, "_WS")


def test_rem_ot_1154_1155_1159_none_guards_in_kit_receiving_and_wc_picker():
    m1 = Member.model_construct(index=0, kind="plate", bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=10, y=10, z=5)),
                                volume_mm3=500.0, thickness_mm=None)
    m2 = Member.model_construct(index=1, kind="plate", bbox=BBox(min=Vec3(x=20, y=0, z=0), max=Vec3(x=30, y=10, z=5)),
                                volume_mm3=500.0, thickness_mm=None)
    geo = _kit_geo("parts.step", [m1, m2], vol=1000.0)
    assert plans_mod._kit_size(geo) == 1

    part = PartInput(part_number="BUY-1", make_buy="buy", description="Bought widget")
    part_none_rc = part.model_copy(update={"receiving_checks": None})
    checks = plans_mod.receiving_checks(part_none_rc, None)
    assert checks

    s = ShopConfig.model_construct(name="NullRateShop", work_centers=[
        WorkCenter.model_construct(id="qc_unset", name="QC Unset", process_id="p_insp", process_name="Inspect",
                                   kind="inspect", max_envelope_mm=(500.0, 500.0, 500.0),
                                   labor_rate_per_hr=60.0, machine_rate_per_hr=None, default_setup_min=5.0, facility=""),
        WorkCenter.model_construct(id="qc_priced", name="QC Priced", process_id="p_insp", process_name="Inspect",
                                   kind="inspect", max_envelope_mm=(500.0, 500.0, 500.0),
                                   labor_rate_per_hr=60.0, machine_rate_per_hr=40.0, default_setup_min=5.0, facility=""),
    ], materials=[])
    chosen = plans_mod._pick_receiving_wc(part, s)
    assert chosen is not None and chosen.id == "qc_priced"


def test_rem_ot_1158_print_rows_every_part_uses_all_and_structural_keeps_critical():
    sp = PrintSpec(process="FDM", material="PA12-CF", structural=True, orientation="+y", load_direction="x", load_n=300)
    part_std = PartInput(part_number="PRT-1", material="PA12-CF", quantity=40, print_spec=sp)
    routing = Routing(
        part_number="PRT-1",
        revision="A",
        family="printed",
        print_spec=sp,
        operations=[Operation(seq=50, work_center_id="qc0", process_id="p_insp", description="Proof",
                              setup_min=0.0, run_min_per_part=1.0, machine_min_per_part=1.0,
                              confidence=Confidence(score=1.0, ready=True))],
    )
    rows_std = plans_mod._print_rows(part_std, routing, 50, _shop(), every=False)
    proof_std = next(c for c in rows_std if "Coupon" in c.description or "Proof" in c.description)
    assert proof_std.critical is True and proof_std.sampling.kind == "every_n"

    rows_all = plans_mod._print_rows(part_std.model_copy(update={"critical": True}), routing, 50, _shop(), every=True)
    proof_all = next(c for c in rows_all if "Coupon" in c.description or "Proof" in c.description)
    assert proof_all.critical is True and proof_all.sampling.kind == "all"
