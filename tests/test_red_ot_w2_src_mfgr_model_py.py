"""Wave 2 regression tests for ``mfgr.model`` (OT-W2-MODEL-PY)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from mfgr.model import (
    BBox,
    Characteristic,
    Confidence,
    Drawing,
    InspectionPlan,
    Material,
    PartGeometry,
    PartInput,
    PmiAnnotation,
    PrintShop,
    Requirement,
    ReviewRule,
    Routing,
    SamplingRule,
    StockKind,
    Tolerance,
    ToleranceStep,
    Vec3,
    approval_hash,
    approval_problems,
    Draft,
    DraftStatus,
)


def _sample_draft(tmp_path, *, step_path: str = "a/part.step", edits: list[dict] | None = None) -> Draft:
    part = PartInput(
        part_number="W2-MOD-1",
        revision="A",
        description="Test model draft",
        material="AL6061-T6",
        quantity=10,
        step_path=step_path,
        cut_dxf_path=str(tmp_path / "cut.dxf"),
        drawing_pdf=str(tmp_path / "shop.pdf"),
    )
    geo = PartGeometry(
        source_file=step_path,
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=50, z=10)),
        volume_mm3=50000.0,
        surface_area_mm2=13000.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(105.0, 55.0, 12.0),
        removed_volume_mm3=19300.0,
        features=[],
        glb_path=str(tmp_path / "part.glb"),
    )
    return Draft(
        id="d-w2-mod",
        part=part,
        geometry=geo,
        routing=Routing(part_number="W2-MOD-1", revision="A", operations=[]),
        inspection=InspectionPlan(part_number="W2-MOD-1", revision="A", characteristics=[]),
        drawing=Drawing(
            part_number="W2-MOD-1",
            revision="A",
            views=[],
            dimensions=[],
            svg_path=str(tmp_path / "dwg.svg"),
            pdf_path=str(tmp_path / "dwg.pdf"),
            dxf_path=str(tmp_path / "dwg.dxf"),
            confidence=Confidence(score=1.0, ready=True),
        ),
        edits=edits or [],
    )


def test_rem_ot_1458_rejects_negative_and_non_finite_deviations():
    with pytest.raises(ValidationError):
        Tolerance(plus=-0.01, minus=0.05)
    with pytest.raises(ValidationError):
        Tolerance(plus=0.05, minus=-0.01)
    with pytest.raises(ValidationError):
        Tolerance(plus=float("nan"), minus=0.05)
    with pytest.raises(ValidationError):
        PmiAnnotation(kind="dimension", value=10.0, plus=-0.1, minus=0.1)
    with pytest.raises(ValidationError):
        PmiAnnotation(kind="dimension", value=10.0, plus=0.1, minus=-0.1)
    with pytest.raises(ValidationError):
        Requirement(feature="Bore", nominal=10.0, plus=0.1, minus=-0.02)
    with pytest.raises(ValidationError):
        Characteristic(
            id="C001",
            description="Dia",
            nominal=10.0,
            plus=0.1,
            minus=-0.05,
            gauge="pin",
            sampling=SamplingRule(kind="all"),
            confidence=Confidence(score=1.0, ready=True),
        )
    with pytest.raises(ValidationError):
        ToleranceStep(up_to_mm=30.0, plus_minus=-0.1)


def test_rem_ot_1461_requirement_supports_kg_and_ea_units():
    r_kg = Requirement(feature="Final mass", nominal=0.5, plus=0.02, minus=0.02, unit="kg")
    r_ea = Requirement(feature="Pieces per kit", nominal=4.0, plus=0.0, minus=0.0, unit="ea")
    assert r_kg.unit == "kg"
    assert r_ea.unit == "ea"


def test_rem_ot_1457_material_printshop_and_sampling_reject_non_positive():
    with pytest.raises(ValidationError):
        Material(code="BAD", name="Bad", density_g_cm3=0.0, machinability=1.0)
    with pytest.raises(ValidationError):
        Material(code="BAD", name="Bad", density_g_cm3=2.7, machinability=-0.5)
    with pytest.raises(ValidationError):
        Material(code="BAD", name="Bad", density_g_cm3=2.7, machinability=1.0, mrr_cm3_per_min_baseline=0.0)
    with pytest.raises(ValidationError):
        PrintShop(sample_every=0)
    with pytest.raises(ValidationError):
        SamplingRule(kind="every_n", n=0)
    with pytest.raises(ValidationError):
        SamplingRule(kind="every_n")
    with pytest.raises(ValidationError):
        SamplingRule(kind="aql", aql=0.0)
    with pytest.raises(ValidationError):
        SamplingRule(kind="aql")


def test_rem_ot_1460_review_rule_validates_estimate_gap_bounds():
    with pytest.raises(ValidationError):
        ReviewRule(id="r1", name="R1", cause="estimate_gap", max_gap_pct=None, created_by="eng", created_at="2026-01-01T00:00:00Z")
    with pytest.raises(ValidationError):
        ReviewRule(id="r2", name="R2", cause="estimate_gap", max_gap_pct=0.0, created_by="eng", created_at="2026-01-01T00:00:00Z")
    with pytest.raises(ValidationError):
        ReviewRule(id="r3", name="R3", cause="estimate_gap", max_gap_pct=150.0, created_by="eng", created_at="2026-01-01T00:00:00Z")
    with pytest.raises(ValidationError):
        ReviewRule(id="r4", name="R4", cause="general_tolerance", max_gap_pct=10.0, created_by="eng", created_at="2026-01-01T00:00:00Z")
    ok = ReviewRule(id="r5", name="R5", cause="estimate_gap", max_gap_pct=15.0, created_by="eng", created_at="2026-01-01T00:00:00Z")
    assert ok.max_gap_pct == 15.0


def test_rem_ot_1459_approval_hash_binds_edits_and_detects_post_approval_mutation(tmp_path):
    d = _sample_draft(
        tmp_path,
        edits=[{"kind": "question_answer", "text": "Z-tension ok?", "reason": "Verified", "by": "alice"}],
    )
    signed = d.model_copy(
        update={
            "status": DraftStatus.approved,
            "approved_by": "bob",
            "approved_at": "2026-01-01T00:00:00Z",
            "approval_sha256": approval_hash(d),
        }
    )
    assert approval_problems(signed) == []

    tampered = signed.model_copy(
        update={
            "edits": [
                *signed.edits,
                {"kind": "question_answer", "text": "Post-hoc bypass", "reason": "injected", "by": "mallory"},
            ]
        }
    )
    assert approval_hash(tampered) != signed.approval_sha256
    assert approval_problems(tampered)


def test_rem_ot_1456_approval_hash_invariant_across_regenerated_artifact_paths(tmp_path):
    d1 = _sample_draft(tmp_path / "run_a", step_path="/tmp/host_a/part.step")
    d2 = d1.model_copy(
        update={
            "part": d1.part.model_copy(
                update={
                    "step_path": "/tmp/host_b/renamed_part.step",
                    "cut_dxf_path": "/tmp/host_b/other_cut.dxf",
                    "drawing_pdf": "/tmp/host_b/other_shop.pdf",
                }
            ),
            "geometry": d1.geometry.model_copy(
                update={
                    "source_file": "/tmp/host_b/renamed_part.step",
                    "glb_path": "/tmp/host_b/regenerated.glb",
                }
            ),
            "drawing": d1.drawing.model_copy(
                update={
                    "svg_path": "/tmp/host_b/sheet_2.svg",
                    "pdf_path": "/tmp/host_b/sheet_2.pdf",
                    "dxf_path": "/tmp/host_b/sheet_2.dxf",
                }
            ),
        }
    )
    assert approval_hash(d1) == approval_hash(d2)
