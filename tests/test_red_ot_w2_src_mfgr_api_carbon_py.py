"""Regression tests for OpenTraveler W2 findings in mfgr.api.carbon."""

from __future__ import annotations

import inspect
import pytest

from mfgr.api import carbon
from mfgr.api.carbon import CarbonConfig, InMemoryBackend, _construct, open_backend, readback_diff
from mfgr.model import (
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
)
from mfgr.routing.shop import demo_shop


def _sample_draft() -> Draft:
    return Draft(
        id="d_c1",
        part=PartInput(part_number="BRK-10", revision="A", description="Bracket", step_path="b.step"),
        geometry=PartGeometry.model_construct(),
        routing=Routing(
            part_number="BRK-10",
            revision="A",
            operations=[
                Operation(
                    seq=10,
                    work_center_id="vmc1",
                    process_id="mill",
                    description="Rough & finish",
                    setup_min=12.5,
                    run_min_per_part=2.5,
                    machine_min_per_part=2.5,
                    confidence=Confidence(score=0.95, ready=True),
                )
            ],
        ),
        inspection=InspectionPlan(
            part_number="BRK-10",
            revision="A",
            characteristics=[
                Characteristic(
                    id="C001",
                    description="Bore dia",
                    nominal=10.0,
                    plus=0.05,
                    minus=0.05,
                    unit="mm",
                    gauge="caliper",
                    sampling=SamplingRule(kind="every_n", n=5),
                    confidence=Confidence(score=0.95, ready=True),
                )
            ],
        ),
        drawing=Drawing(
            part_number="BRK-10",
            revision="A",
            views=["front"],
            dimensions=[],
            svg_path="",
            pdf_path="",
            dxf_path="",
        ),
        status=DraftStatus.drafted,
    )


def test_in_memory_backend_avoids_driver_module_imports():
    """REM-OT-0069: InMemoryBackend must not import db_backend or http_backend."""
    src = inspect.getsource(InMemoryBackend)
    assert "db_backend" not in src
    assert "http_backend" not in src

    b = InMemoryBackend()
    shop = demo_shop()
    wc_map = b.ensure_shop(shop)
    d = _sample_draft()
    b.set_release_context(draft=d)
    iid = b.upsert_part(d.part)
    mm = b.draft_make_method(iid)
    b.replace_operations(mm, d.routing.operations, wc_map)
    pid = b.replace_inspection_plan(iid, d.inspection.characteristics)
    b.activate(mm, pid)
    rb = b.read_back(iid)
    assert rb["operations"][0]["operation_type"] == "Process"
    assert rb["characteristics"][0]["sampling"]["samplingPlanType"] == "Percentage"


def test_in_memory_backend_close_and_open_backend_context_manager():
    """REM-OT-0070: InMemoryBackend implements close/enter/exit and open_backend always closes."""
    closed = []

    class ClosableBackend:
        def close(self) -> None:
            closed.append(True)

    with InMemoryBackend() as mem:
        assert mem.items == {}

    cfg = CarbonConfig(backend="mock")
    with pytest.raises(RuntimeError, match="boom"):
        with open_backend(cfg, factory=lambda _c: ClosableBackend()):
            raise RuntimeError("boom")
    assert closed == [True]


def test_construct_binds_signature_and_surfaces_missing_or_init_errors():
    """REM-OT-0071: _construct never falls back silently to cls() on missing required params or init TypeError."""

    class HttpTarget:
        def __init__(self, base_url: str, api_key: str | None = None):
            self.base_url = base_url
            self.api_key = api_key

    inst = _construct(HttpTarget, CarbonConfig(backend="http", api_url="https://carbon.test", api_key="crbn_1"))
    assert inst.base_url == "https://carbon.test"
    assert inst.api_key == "crbn_1"

    with pytest.raises(ValueError, match="base_url"):
        _construct(HttpTarget, CarbonConfig(backend="http", api_url=None))

    class BrokenInit:
        def __init__(self, base_url: str):
            raise TypeError("internal init type bug")

    with pytest.raises(TypeError, match="internal init type bug"):
        _construct(BrokenInit, CarbonConfig(backend="http", api_url="https://carbon.test"))


def test_readback_diff_handles_none_fields_and_wc_map():
    """REM-OT-0072: readback_diff handles None numerics cleanly and supports wc_map IDs in bare dicts."""
    d = _sample_draft()
    wc_map = {"vmc1": "C-vmc1"}
    back_none = {
        "operations": [{"seq": 10, "work_center_id": "vmc1", "setup_min": None,
                        "run_min_per_part": 2.5, "machine_min_per_part": 2.5}],
        "characteristics": [{"id": "C001", "nominal": None, "plus": 0.05, "minus": 0.05}],
    }
    diff_none = readback_diff(d, back_none, wc_map)
    assert len(diff_none) == 2

    back_mapped = {
        "operations": [{"seq": 10, "work_center_id": "C-vmc1", "setup_min": 12.5,
                        "run_min_per_part": 2.5, "machine_min_per_part": 2.5}],
        "characteristics": [{"id": "C001", "nominal": 10.0, "plus": 0.05, "minus": 0.05}],
    }
    assert readback_diff(d, back_mapped, wc_map) == []

    back_wrong_wc = {
        "operations": [{"seq": 10, "work_center_id": "C-other", "setup_min": 12.5,
                        "run_min_per_part": 2.5, "machine_min_per_part": 2.5}],
        "characteristics": [],
    }
    assert readback_diff(d, back_wrong_wc, wc_map)


def test_in_memory_upsert_normalizes_revisions_consistently():
    """REM-OT-0073: upsert_part and upsert_item share revision normalization including None/blank."""
    b = InMemoryBackend()
    p_blank = PartInput.model_construct(part_number=" PN-1 ", revision="", description="Part", step_path="a.step")
    id1 = b.upsert_part(p_blank)
    id2 = b.upsert_item({"part_number": "PN-1", "revision": None})
    id3 = b.upsert_item({"part_number": "PN-1", "revision": "  A  "})
    assert id1 == id2 == id3
    assert b.item_rows[id2]["revision"] == "A"
    assert hasattr(carbon, "_norm_revision") or b.items[("PN-1", "A")] == id1
