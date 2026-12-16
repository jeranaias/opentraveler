"""Adversarial reproducer tests for ``src/mfgr/exports/_common.py``.

Each test below asserts the *safe* behaviour the export helpers are expected to
have. They fail against the current implementation and pass once the shared
export lookups are hardened.
"""

from __future__ import annotations

import pytest

from mfgr.exports import _common
from mfgr.exports._common import (
    PrintInfo,
    balloons,
    char_number,
    is_batch_cure,
    is_outside,
    lookup_material,
    outside_ops,
    wc_name,
)
from mfgr.model import (
    BBox,
    Characteristic,
    Confidence,
    Draft,
    DraftStatus,
    Drawing,
    DrawingDimension,
    InspectionPlan,
    Material,
    Operation,
    PartGeometry,
    PartInput,
    Routing,
    SamplingRule,
    StockKind,
    Vec3,
)
from mfgr.routing.shop import demo_shop


# ---------------------------------------------------------------------------
# builders
# ---------------------------------------------------------------------------

def _geometry() -> PartGeometry:
    return PartGeometry(
        source_file="part.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=10.0, y=10.0, z=10.0)),
        volume_mm3=1000.0,
        surface_area_mm2=600.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(10.0, 10.0, 10.0),
        removed_volume_mm3=0.0,
        features=[],
    )


def _characteristic(cid: str, **kwargs) -> Characteristic:
    return Characteristic(
        id=cid,
        description=f"dia {cid}",
        nominal=10.0,
        plus=0.1,
        minus=0.1,
        gauge="caliper",
        sampling=SamplingRule(kind="all"),
        confidence=Confidence(score=0.9, ready=True),
        **kwargs,
    )


def _draft(characteristics: list[Characteristic], dimensions: list[DrawingDimension]) -> Draft:
    return Draft.model_construct(
        id="D-1",
        part=PartInput(part_number="P-1"),
        geometry=_geometry(),
        routing=Routing(part_number="P-1", revision="A", operations=[]),
        inspection=InspectionPlan(
            part_number="P-1", revision="A", characteristics=characteristics
        ),
        drawing=Drawing(
            part_number="P-1",
            revision="A",
            views=["front"],
            dimensions=dimensions,
            svg_path="p.svg",
            pdf_path="p.pdf",
            dxf_path="p.dxf",
        ),
        status=DraftStatus.drafted,
    )


def _operation(seq: int = 10, work_center_id=None, description=None) -> Operation:
    """An operation whose string fields are deliberately left unset/None.

    ``model_construct`` bypasses validation so a draft that reached the export
    layer through an older or hand-edited store can be exercised here.
    """
    return Operation.model_construct(
        seq=seq,
        work_center_id=work_center_id,
        process_id="PRC-MILL",
        description=description,
        setup_min=0.0,
        run_min_per_part=0.0,
        machine_min_per_part=0.0,
        feature_ids=[],
        inspection_characteristic_ids=[],
        confidence=Confidence(score=0.5, ready=False),
    )


def _operation_with_estimates(estimates: dict) -> Operation:
    op = _operation()
    op.confidence = Confidence.model_construct(
        score=0.5, ready=False, reasons=[], estimates=estimates
    )
    return op


# ---------------------------------------------------------------------------
# REM-OT-1089: balloon numbering must stay injective
# ---------------------------------------------------------------------------

def test_char_number_keeps_distinct_characteristics_distinct():
    """Two ballooned rows sharing one balloon number must not collapse to one ERP number."""
    draft = _draft(
        [_characteristic("C001"), _characteristic("C002")],
        [
            DrawingDimension(characteristic_id="C001", view="front", text="10.0", balloon=7),
            DrawingDimension(characteristic_id="C002", view="front", text="20.0", balloon=7),
        ],
    )

    numbers = char_number(draft)

    assert len(numbers) == 2
    assert len(set(numbers.values())) == 2, (
        f"balloon numbers collapsed: {numbers}"
    )


def test_char_number_does_not_collide_with_a_characteristic_id():
    """A balloon number equal to another row's characteristic id must not alias."""
    draft = _draft(
        [_characteristic("C001"), _characteristic("7")],
        [
            DrawingDimension(characteristic_id="C001", view="front", text="10.0", balloon=7),
            DrawingDimension(characteristic_id="7", view="front", text="20.0", balloon=None),
        ],
    )

    numbers = char_number(draft)

    assert len(set(numbers.values())) == 2, (
        f"balloon number and characteristic id collided: {numbers}"
    )


def test_balloons_still_maps_every_ballooned_characteristic():
    """Backwards compatibility: the happy path keeps working."""
    draft = _draft(
        [_characteristic("C001"), _characteristic("C002")],
        [
            DrawingDimension(characteristic_id="C001", view="front", text="10.0", balloon=1),
            DrawingDimension(characteristic_id="C002", view="top", text="20.0", balloon=2),
        ],
    )

    assert balloons(draft) == {"C001": (1, "front"), "C002": (2, "top")}
    assert char_number(draft) == {"C001": "1", "C002": "2"}


# ---------------------------------------------------------------------------
# REM-OT-1088: outside-process fallback must tolerate unset fields
# ---------------------------------------------------------------------------

def test_is_outside_tolerates_missing_work_center_and_description():
    op = _operation(work_center_id=None, description=None)

    assert is_outside(op, None) is False


def test_is_outside_treats_blank_fields_as_in_house():
    op = _operation(work_center_id="", description="")

    assert is_outside(op, None) is False


def test_is_outside_still_detects_an_outside_work_center():
    op = _operation(work_center_id="OSP-ANOD", description=None)

    assert is_outside(op, None) is True


def test_is_outside_still_detects_outside_prose():
    op = _operation(work_center_id="VMC-01", description="Outside vendor heat treat")

    assert is_outside(op, None) is True


def test_outside_ops_does_not_raise_on_unset_fields():
    draft = _draft([], [])
    draft.routing = Routing.model_construct(
        part_number="P-1",
        revision="A",
        operations=[
            _operation(seq=10, work_center_id=None, description=None),
            _operation(seq=20, work_center_id="OSP-HT", description=None),
        ],
    )

    ops = outside_ops(draft, None)

    assert [o.seq for o in ops] == [20]


def test_wc_name_does_not_raise_on_unset_fields():
    op = _operation(work_center_id=None, description=None)

    assert wc_name(op, None) is not None


# ---------------------------------------------------------------------------
# REM-OT-1091: lookup_material must not raise
# ---------------------------------------------------------------------------

def test_lookup_material_resolves_a_known_material():
    shop = demo_shop()

    resolved = lookup_material(PartInput(part_number="P-1", material="6061-T6"), shop)

    assert isinstance(resolved, Material)
    assert resolved.code == "AL6061-T6"


def test_lookup_material_returns_none_when_the_resolver_fails(monkeypatch):
    """The docstring promises no raise, so a resolver fault must degrade to None."""
    import mfgr.routing.shop as shop_module

    def _boom(*args, **kwargs):
        raise RuntimeError("material resolver exploded")

    monkeypatch.setattr(shop_module, "resolve_material", _boom)

    assert lookup_material(PartInput(part_number="P-1", material="6061-T6"), demo_shop()) is None


def test_lookup_material_returns_none_without_a_shop():
    assert lookup_material(PartInput(part_number="P-1", material="6061-T6"), None) is None


# ---------------------------------------------------------------------------
# REM-OT-1086: non-finite capacities must not escape as OverflowError
# ---------------------------------------------------------------------------

def test_pos_int_rejects_infinite_values():
    assert _common._pos_int(float("inf")) is None
    assert _common._pos_int(float("-inf")) is None
    assert _common._pos_int(float("nan")) is None


def test_pos_int_still_accepts_ordinary_values():
    assert _common._pos_int(4) == 4
    assert _common._pos_int(4.9) == 4
    assert _common._pos_int(0) is None
    assert _common._pos_int(True) is None


def test_is_batch_cure_survives_an_infinite_capacity_estimate():
    op = _operation_with_estimates({"cure_batch_capacity": float("inf")})

    is_batch, capacity = is_batch_cure(op)

    assert capacity is None
    assert is_batch in (True, False)


# ---------------------------------------------------------------------------
# REM-OT-1090: string booleans in estimates must be normalised
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw", ["false", "False", "FALSE", "0", "no", "", None])
def test_falsy_estimate_strings_do_not_force_batch_mode(raw):
    op = _operation_with_estimates({"batch_mode": raw})

    is_batch, capacity = is_batch_cure(op)

    assert is_batch is False, f"batch_mode={raw!r} was read as truthy"
    assert capacity is None


@pytest.mark.parametrize("raw", ["true", "True", "1", "yes", True])
def test_truthy_estimate_strings_still_enable_batch_mode(raw):
    op = _operation_with_estimates({"batch_mode": raw})

    is_batch, _capacity = is_batch_cure(op)

    assert is_batch is True


def test_batch_capacity_still_drives_batch_mode():
    op = _operation_with_estimates({"cure_batch_capacity": 12})

    is_batch, capacity = is_batch_cure(op)

    assert is_batch is True
    assert capacity == 12


# ---------------------------------------------------------------------------
# REM-OT-1092: print provenance must never be silent or ambiguous
# ---------------------------------------------------------------------------

def test_print_line_carries_the_superseded_banner():
    info = PrintInfo(
        printed_by="A. Engineer",
        printed_at="2026-01-01T09:00:00",
        superseded_by="REV B",
    )

    line = info.line().upper()

    assert "SUPERSEDED" in line
    assert "REV B" in line
    assert "DO NOT USE" in line


def test_print_line_marks_absent_provenance_explicitly():
    bare = PrintInfo().line()

    assert bare.strip() != "printed", "a bare 'printed' stamp hides who and when"
    upper = bare.upper()
    assert "UNKNOWN" in upper or "UNTIMED" in upper


def test_print_line_marks_a_missing_timestamp():
    line = PrintInfo(printed_by="A. Engineer").line().upper()

    assert "UNTIMED" in line or "UNKNOWN" in line


def test_print_line_keeps_complete_provenance_readable():
    line = PrintInfo(printed_by="A. Engineer", printed_at="2026-01-01T09:00:00").line()

    assert "A. Engineer" in line
    assert "2026-01-01T09:00:00" in line
    assert "SUPERSEDED" not in line.upper()
