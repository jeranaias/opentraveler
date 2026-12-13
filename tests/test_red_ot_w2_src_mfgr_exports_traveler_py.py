"""Wave 2 regression tests for ``mfgr.exports.traveler`` (OT-W2-EXPORTS-TRAVELER-PY)."""

from __future__ import annotations

import hashlib
from pathlib import Path
import pytest

from mfgr.exports._common import is_batch_cure
from mfgr.exports.traveler import (
    _StepProxy,
    _print_signoff_headers,
    control_text,
    stock_block,
    write_traveler,
)
from mfgr.model import (
    BBox,
    Confidence,
    Draft,
    DraftStatus,
    Drawing,
    InspectionPlan,
    PartGeometry,
    PartInput,
    PrintSpec,
    Routing,
    StockKind,
    Vec3,
    WorkCenter,
)


def _draft(
    *,
    family: str = "machined",
    stock: StockKind | None = StockKind.plate,
    stock_size: tuple[float, float, float] = (100.0, 50.0, 10.0),
    mass_kg: float | None = None,
    print_spec: PrintSpec | None = None,
    cure_min: str | float | None = None,
) -> Draft:
    p = PartInput(
        part_number="TRV-1",
        revision="A",
        description="Traveler test part",
        material="PETG" if family == "printed" else "AL6061-T6",
        quantity=10,
        mass_kg=mass_kg,
        process_family=family,  # type: ignore[arg-type]
        print_spec=print_spec,
    )
    if cure_min is not None:
        object.__setattr__(p, "cure_min", cure_min)
    g = PartGeometry.model_construct(
        source_file="t.step",
        units="mm",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=50, z=10)),
        volume_mm3=50000.0,
        surface_area_mm2=13000.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=stock,
        stock_size_mm=stock_size,
        removed_volume_mm3=0.0,
        features=[],
        has_pmi=False,
        glb_path=None,
        pmi=[],
        bodies=1,
        members=[],
        warnings=[],
    )
    return Draft(
        id="d-trv",
        part=p,
        geometry=g,
        routing=Routing(part_number="TRV-1", revision="A", family=family, operations=[], print_spec=print_spec),
        inspection=InspectionPlan(part_number="TRV-1", revision="A", characteristics=[]),
        drawing=Drawing(part_number="TRV-1", revision="A", views=[], dimensions=[], svg_path="", pdf_path="", dxf_path="",
                        confidence=Confidence(score=1.0, ready=True)),
        status=DraftStatus.drafted,
    )


def test_rem_ot_1128_step_proxy_supports_full_batch_cure_probe():
    proxy = _StepProxy(0.0, 60.0)
    wc = WorkCenter(
        id="cure1",
        name="Oven",
        process_id="p_cure",
        process_name="Cure",
        kind="cure",
        max_envelope_mm=(1000, 1000, 1000),
        labor_rate_per_hr=50.0,
        machine_rate_per_hr=40.0,
        default_setup_min=10.0,
    )
    is_batch, cap = is_batch_cure(proxy, wc, 10)
    assert is_batch is True and cap is None
    assert proxy.confidence is None and proxy.batch_mode is False


def test_rem_ot_1127_signoff_mass_header_matches_part_mass_unit():
    light = _draft(family="printed", mass_kg=0.25, print_spec=PrintSpec(process="FDM", material="PETG"))
    heavy = _draft(family="printed", mass_kg=2.5, print_spec=PrintSpec(process="FDM", material="PETG"))
    assert "Mass (g)" in _print_signoff_headers(light)
    assert "Mass (kg)" in _print_signoff_headers(heavy)


def test_rem_ot_1126_printed_block_does_not_fabricate_fdm_and_respects_inch_units():
    sp = PrintSpec.model_construct(process=None, material="PETG", layer_mm=0.254)
    d = _draft(family="printed", print_spec=sp)
    lbl, val = stock_block(d, units="in")
    assert lbl == "Print Spec"
    assert "Process: TBD (Hold)" in val
    assert "FDM" not in val
    assert "Layer 0.010 in" in val


def test_rem_ot_1124_non_numeric_cure_min_does_not_crash():
    d = _draft(family="moulded_shell", cure_min="12h @ 80C")
    lbl, val = stock_block(d)
    assert "Cure: 12h @ 80C" in val and lbl


def test_rem_ot_1123_invalid_machined_stock_emits_tbd_hold():
    d_none = _draft(family="machined", stock=None, stock_size=())  # type: ignore[arg-type]
    lbl, val = stock_block(d_none)
    assert lbl == "Stock Blank" and "TBD (Hold)" in val


def test_rem_ot_1125_footer_prints_full_64_char_sha256():
    d = _draft()
    full_sha = hashlib.sha256(b"approved-content").hexdigest()
    ctl = control_text(d, content_sha256=full_sha)
    assert f"sha256 {full_sha}" in ctl["footer"]


def test_rem_ot_1129_write_traveler_enforces_containment_and_atomic_write(tmp_path: Path):
    d = _draft()
    root = tmp_path / "out"
    root.mkdir()
    outside = tmp_path / "escape.pdf"
    with pytest.raises(ValueError):
        write_traveler(d, "../escape.pdf", root=root)
    with pytest.raises(ValueError):
        write_traveler(d, outside, root=root)
    ok_pdf = write_traveler(d, "sub/trv.pdf", root=root, invariant=True)
    assert ok_pdf.resolve() == (root / "sub/trv.pdf").resolve() and ok_pdf.is_file()
    assert not any(p.suffix == ".tmp" for p in ok_pdf.parent.iterdir())
