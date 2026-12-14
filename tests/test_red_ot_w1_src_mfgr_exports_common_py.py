"""Regression tests for REM-OT-1087 and REM-OT-1085 in mfgr.exports._common."""

from __future__ import annotations

import pytest

from mfgr.exports._common import approval_stamp, is_batch_cure
from mfgr.model import (
    BBox,
    Confidence,
    Draft,
    DraftStatus,
    Drawing,
    InspectionPlan,
    Operation,
    PartGeometry,
    PartInput,
    Routing,
    StockKind,
    Vec3,
    WorkCenter,
    approval_hash,
)


def _draft(
    *,
    status: DraftStatus = DraftStatus.approved,
    approved_by: str | None = "j.engineer",
    approved_at: str | None = "2026-12-01T10:00:00Z",
    sign: bool = True,
) -> Draft:
    conf = Confidence(score=0.95, ready=True)
    d = Draft(
        id="d-common-1",
        part=PartInput(part_number="COM-100", revision="A", description="Common test part", quantity=20),
        geometry=PartGeometry(
            source_file="part.step",
            bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=100.0, y=50.0, z=20.0)),
            volume_mm3=10000.0,
            surface_area_mm2=4000.0,
            face_count=6,
            is_rotational=False,
            is_sheet_metal=False,
            stock=StockKind.plate,
            stock_size_mm=(105.0, 55.0, 25.0),
            removed_volume_mm3=1000.0,
            features=[],
        ),
        routing=Routing(part_number="COM-100", revision="A", operations=[]),
        inspection=InspectionPlan(part_number="COM-100", revision="A", characteristics=[]),
        drawing=Drawing(
            part_number="COM-100",
            revision="A",
            views=["front"],
            dimensions=[],
            svg_path="d.svg",
            pdf_path="d.pdf",
            dxf_path="d.dxf",
            confidence=conf,
        ),
        status=status,
        approved_by=approved_by,
        approved_at=approved_at,
    )
    if sign:
        d = d.model_copy(update={"approval_sha256": approval_hash(d)})
    return d


def _cure_wc(capacity: int = 10) -> WorkCenter:
    return WorkCenter(
        id="OVEN-1",
        name="Cure Oven",
        process_id="P-CURE",
        process_name="Cure",
        kind="cure",
        max_envelope_mm=(1000.0, 1000.0, 1000.0),
        labor_rate_per_hr=60.0,
        machine_rate_per_hr=15.0,
        default_setup_min=10.0,
        cure_batch_capacity=capacity,
    )


def _cure_op(mach_min: float, estimates: dict[str, float]) -> Operation:
    return Operation(
        seq=20,
        work_center_id="OVEN-1",
        process_id="P-CURE",
        description="Oven cure",
        setup_min=10.0,
        run_min_per_part=0.0,
        machine_min_per_part=mach_min,
        confidence=Confidence(score=0.9, ready=True, estimates=estimates),
    )


# ---------- REM-OT-1087: is_batch_cure provenance gate ----------


def test_is_batch_cure_not_disabled_by_numeric_coincidence_without_provenance() -> None:
    wc = _cure_wc(capacity=10)
    # 240 * 10 == 2 * 1200 coincidence, but NO batch_amortized provenance flag.
    op = _cure_op(240.0, {"batches": 2.0, "cycle_min": 1200.0})
    is_batch, cap = is_batch_cure(op, wc, qty=10)
    assert is_batch is True
    assert cap == 10


def test_is_batch_cure_rejects_inconsistent_batch_amortized_metadata() -> None:
    wc = _cure_wc(capacity=10)
    # qty=20 with cap=10 requires 2 batches, not 1; and mach*qty != batches*cycle_min.
    op = _cure_op(240.0, {"batch_amortized": 1.0, "batches": 1.0, "cycle_min": 4800.0})
    is_batch, cap = is_batch_cure(op, wc, qty=20)
    assert is_batch is True
    assert cap == 10


def test_is_batch_cure_suppresses_with_valid_provenance_and_consistent_math() -> None:
    wc = _cure_wc(capacity=10)
    # qty=20, cap=10 -> 2 batches * 240 min = 480 min total -> 24 min/part already amortized.
    op = _cure_op(24.0, {"batch_amortized": 1.0, "batches": 2.0, "cycle_min": 240.0})
    is_batch, cap = is_batch_cure(op, wc, qty=20)
    assert (is_batch, cap) == (False, None)

    op_flag_only = _cure_op(24.0, {"batch_amortized": 1.0})
    assert is_batch_cure(op_flag_only, wc, qty=20) == (False, None)


# ---------- REM-OT-1085: approval_stamp hardening ----------


@pytest.mark.parametrize(
    "actor",
    ["system", "unknown", "scripts/approve.py", "anonymous", "/opt/sign"],
)
def test_approval_stamp_rejects_placeholder_and_script_actors(actor: str) -> None:
    d = _draft(approved_by=actor)
    approved, stamp = approval_stamp(d)
    assert approved is False
    assert stamp.startswith("NOT APPROVED")


@pytest.mark.parametrize("person", ["System Safety Engineer", "Botha", "Bot Hansen", "Ci Wang"])
def test_approval_stamp_does_not_guess_machines_from_a_name(person: str) -> None:
    approved, stamp = approval_stamp(_draft(approved_by=person))
    assert approved is True, stamp


@pytest.mark.parametrize("bad_ts", [None, "", "   ", "not-a-timestamp"])
def test_approval_stamp_requires_valid_approved_at(bad_ts: str | None) -> None:
    d = _draft(approved_at=bad_ts)
    approved, stamp = approval_stamp(d)
    assert approved is False
    assert stamp.startswith("NOT APPROVED")


def test_approval_stamp_emits_full_sha256_and_detects_tampering() -> None:
    d = _draft(sign=True)
    expected_sha = d.approval_sha256
    assert expected_sha is not None and len(expected_sha) == 64

    approved, stamp = approval_stamp(d, expected_sha)
    assert approved is True
    assert f"sha256 {expected_sha}" in stamp
    assert "j.engineer" in stamp
    assert "2026-12-01T10:00:00Z" in stamp

    # Tampered draft content invalidates signed hash
    tampered = d.model_copy(update={"part": d.part.model_copy(update={"description": "Tampered"})})
    ok_tampered, msg_tampered = approval_stamp(tampered)
    assert ok_tampered is False
    assert msg_tampered.startswith("NOT APPROVED")

    # Mismatched explicit sha rejected
    ok_mismatch, msg_mismatch = approval_stamp(d, "0" * 64)
    assert ok_mismatch is False
    assert msg_mismatch.startswith("NOT APPROVED")

    # Truncated/invalid explicit sha rejected
    ok_short, msg_short = approval_stamp(d, expected_sha[:12])
    assert ok_short is False
    assert msg_short.startswith("NOT APPROVED")
