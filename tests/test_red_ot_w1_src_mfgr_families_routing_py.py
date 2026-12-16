"""Regression tests for REM-OT-1167: guard sample_every <= 0 in mfgr.families.routing."""

from __future__ import annotations

import pytest

from mfgr.families import printing as P
from mfgr.families.routing import draft_family_routing
from mfgr.model import (
    BBox,
    Material,
    PartGeometry,
    PartInput,
    PrintShop,
    PrintSpec,
    Printer,
    StockKind,
    Vec3,
    WorkCenter,
)


def _shop(*, sample_every: int = 25) -> object:
    from mfgr.routing.shop import demo_shop

    base = demo_shop()
    wcs = list(base.work_centers) + [
        WorkCenter(
            id="FDM-1",
            name="FDM Printer",
            process_id="P-PRT",
            process_name="FDM",
            kind="print_fdm",
            max_envelope_mm=(250.0, 250.0, 250.0),
            labor_rate_per_hr=40.0,
            machine_rate_per_hr=10.0,
            default_setup_min=10.0,
        ),
        WorkCenter(
            id="PT-1",
            name="Proof Test",
            process_id="P-PT",
            process_name="Proof Test",
            kind="proof_test",
            max_envelope_mm=(500.0, 500.0, 500.0),
            labor_rate_per_hr=55.0,
            machine_rate_per_hr=15.0,
            default_setup_min=15.0,
        ),
    ]
    mats = list(base.materials) + [
        Material(code="PA12-CF", name="PA12-CF filament", density_g_cm3=1.2, machinability=1.0),
    ]
    ps = PrintShop.model_construct(
        printers=[Printer(id="FDM-1", name="FDM", process="FDM", plate_mm=(250.0, 250.0))],
        sample_every=sample_every,
    )
    return base.model_copy(update={"work_centers": wcs, "materials": mats, "printing": ps})


def _geo() -> PartGeometry:
    return PartGeometry(
        source_file="bracket.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=60.0, y=40.0, z=20.0)),
        volume_mm3=24000.0,
        surface_area_mm2=8800.0,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(60.0, 40.0, 20.0),
        removed_volume_mm3=0.0,
        features=[],
        obb_size_mm=(60.0, 40.0, 20.0),
    )


def _structural_part(qty: int = 10) -> PartInput:
    return PartInput(
        part_number="PRT-S1",
        revision="A",
        description="Structural bracket",
        material="PA12-CF",
        quantity=qty,
        process_family="printed",
        print_spec=PrintSpec(orientation="+z", load_direction="x", load_n=250.0, structural=True),
    )


@pytest.mark.parametrize("bad_every", [0, -5])
def test_structural_routing_clamps_invalid_shop_sample_every(bad_every: int) -> None:
    shop = _shop(sample_every=bad_every)
    r = draft_family_routing(_structural_part(qty=10), _geo(), shop, "printed")  # type: ignore[arg-type]
    proof = next(o for o in r.operations if o.work_center_id == "PT-1")
    assert proof.confidence.estimates["tests_per_lot"] == 10.0
    assert proof.machine_min_per_part > 0.0
    assert any("sample_every" in q for q in r.questions)


@pytest.mark.parametrize("bad_every", [0, -3])
def test_structural_routing_guards_zero_sample_every_even_if_resolver_returns_it(
    monkeypatch, bad_every: int
) -> None:
    real_resolve = P.resolve

    def _bad_resolve(part, geo, shop, slicer_min=None):
        res = real_resolve(part, geo, shop, slicer_min=slicer_min)
        res.sample_every = bad_every
        return res

    monkeypatch.setattr(P, "resolve", _bad_resolve)
    shop = _shop(sample_every=25)
    r = draft_family_routing(_structural_part(qty=8), _geo(), shop, "printed")  # type: ignore[arg-type]
    proof = next(o for o in r.operations if o.work_center_id == "PT-1")
    assert proof.confidence.estimates["tests_per_lot"] == 8.0
    assert proof.machine_min_per_part > 0.0
    assert any("sample_every" in reason for reason in proof.confidence.reasons)
    assert any("sample_every" in q for q in r.questions)
