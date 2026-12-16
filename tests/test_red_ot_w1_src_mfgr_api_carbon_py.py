"""Regression tests for OT-W1-API-CARBON-PY (REM-OT-0067, REM-OT-0068)."""

from __future__ import annotations

import logging

from mfgr.api.carbon import CarbonConfig, InMemoryBackend, basic_release, redact_error
from mfgr.api.store import content_hash
from mfgr.model import (
    BBox,
    Characteristic,
    Confidence,
    Draft,
    DraftStatus,
    Drawing,
    InspectionPlan,
    Operation,
    PartGeometry,
    PartInput,
    Routing,
    SamplingRule,
    StockKind,
    Vec3,
)

from api_fakes import shop


def _approved_draft() -> Draft:
    c = Confidence(score=0.95, ready=True)
    part = PartInput(part_number="CRB-10", revision="A", description="Mount", material="6061-T6")
    geo = PartGeometry(
        source_file="mount.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=50, y=40, z=10)),
        volume_mm3=10000,
        surface_area_mm2=5000,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(55, 45, 15),
        removed_volume_mm3=14750,
        features=[],
    )
    routing = Routing(
        part_number="CRB-10",
        revision="A",
        operations=[
            Operation(
                seq=10,
                work_center_id="vmc1",
                process_id="p_mill",
                description="Mill profile",
                setup_min=15.0,
                run_min_per_part=4.0,
                machine_min_per_part=4.0,
                confidence=c,
            )
        ],
    )
    plan = InspectionPlan(
        part_number="CRB-10",
        revision="A",
        characteristics=[
            Characteristic(
                id="C001",
                description="Width",
                nominal=40.0,
                plus=0.1,
                minus=0.1,
                gauge="caliper",
                sampling=SamplingRule(kind="first_last"),
                operation_seq=10,
                confidence=c,
            )
        ],
    )
    drawing = Drawing(
        part_number="CRB-10",
        revision="A",
        views=["front"],
        dimensions=[],
        svg_path="",
        pdf_path="",
        dxf_path="",
        confidence=c,
    )
    d = Draft(
        id="d-carbon-1",
        part=part,
        geometry=geo,
        routing=routing,
        inspection=plan,
        drawing=drawing,
        status=DraftStatus.approved,
        approved_by="boss",
        approved_at="2026-01-01T00:00:00Z",
    )
    return d.model_copy(update={"approval_sha256": content_hash(d)})


def test_basic_release_deactivates_on_readback_mismatch():
    """REM-OT-0067: mismatched read-back must compensate by deactivating activated entities."""

    class MismatchBackend(InMemoryBackend):
        def read_back(self, item_id):
            super().read_back(item_id)
            return {
                "operations": [
                    {
                        "seq": 10,
                        "work_center_id": "vmc1",
                        "setup_min": 99.0,
                        "run_min_per_part": 4.0,
                        "machine_min_per_part": 4.0,
                    }
                ],
                "characteristics": [],
            }

    d = _approved_draft()
    backend = MismatchBackend()
    res = basic_release(d, backend, shop())
    assert res.ok is False
    assert res.readback_diff
    assert backend.methods and all(not m["active"] for m in backend.methods.values())
    assert backend.plans and all(not p["active"] for p in backend.plans.values())
    assert "deactivate" in backend.calls
    assert res.carbon_make_method_id is None
    assert res.carbon_inspection_plan_id is None
    assert res.carbon_operation_ids == []
    assert any("rollback_performed" in w for w in res.warnings)
    assert "rollback performed" in (res.error or "").lower()


def test_basic_release_deactivates_when_readback_raises_after_activate():
    """REM-OT-0067: exception in read_back after activate triggers compensating rollback."""

    class ExplodingReadback(InMemoryBackend):
        def read_back(self, item_id):
            raise RuntimeError("transient read-back timeout")

    d = _approved_draft()
    backend = ExplodingReadback()
    res = basic_release(d, backend, shop())
    assert res.ok is False
    assert backend.methods and all(not m["active"] for m in backend.methods.values())
    assert backend.plans and all(not p["active"] for p in backend.plans.values())
    assert "deactivate" in backend.calls
    assert any("rollback_performed" in w for w in res.warnings)


def test_basic_release_redacts_dsn_api_key_and_logs_exception(caplog):
    """REM-OT-0068: stored errors strip DSN/URL credentials and API keys; traceback is logged."""

    class SecretCrashBackend(InMemoryBackend):
        def upsert_part(self, part):
            raise RuntimeError(
                "failed against postgresql://admin:SuperSecretPass9@db.local:5432/prod?sslmode=require "
                "with key=crbn_live_secret_xyz Bearer tok12345 "
                "at https://svc:pw@erp.example/api?api_key=k99"
            )

    d = _approved_draft()
    backend = SecretCrashBackend()
    with caplog.at_level(logging.ERROR, logger="mfgr.api.carbon"):
        res = basic_release(d, backend, shop())
    assert res.ok is False
    assert res.error
    for secret in ("SuperSecretPass9", "crbn_live_secret_xyz", "tok12345", "pw", "k99"):
        assert secret not in res.error
    assert "[redacted]" in res.error or "postgresql://db.local:5432/prod" in res.error
    assert any("Carbon release failed" in rec.message for rec in caplog.records)

    cfg = CarbonConfig(
        backend="http",
        api_url="https://user:urlpass@carbon.internal:8443/api?token=raw",
        api_key="my_custom_key_value",
        db_url="postgresql://dbu:dbpass@pg.local:5432/carbon",
    )
    scrubbed = redact_error(
        "err my_custom_key_value postgresql://dbu:dbpass@pg.local:5432/carbon "
        "https://user:urlpass@carbon.internal:8443/api?token=raw",
        cfg,
    )
    for secret in ("my_custom_key_value", "dbpass", "urlpass", "token=raw"):
        assert secret not in scrubbed
