"""Regression tests for src/mfgr/carbon/base.py (Wave 2: REM-OT-0498..REM-OT-0504)."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from mfgr.carbon.base import (
    BOM_METHOD_TYPES,
    ITEM_TYPES,
    REPLENISHMENT_MODES,
    CarbonBackend,
    CarbonBomLine,
    CarbonCapabilityError,
    CarbonItemSpec,
    normalize_bom_readback,
    normalize_op_tools,
    resolved_version_ids,
    validate_bom_lines,
    validate_item_payload,
    validate_operations_contract,
)
from mfgr.model import Confidence, Operation


class _MinimalBackend(CarbonBackend):
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def ensure_shop(self, shop):
        return {}

    def upsert_part(self, part):
        return "item-1"

    def draft_make_method(self, item_id):
        return "mm-1"

    def replace_operations(self, make_method_id, ops, wc_map):
        return []

    def replace_inspection_plan(self, item_id, chars):
        return "ip-1"

    def activate(self, make_method_id, inspection_plan_id):
        return None

    def read_back(self, item_id):
        return {"make_method_id": "mm-1", "inspection_plan_id": "ip-1"}


def _op(seq: int, setup: float = 5.0) -> Operation:
    return Operation(
        seq=seq,
        work_center_id="VMC-01",
        process_id="PRC-MILL",
        description=f"Op {seq}",
        setup_min=setup,
        run_min_per_part=1.0,
        machine_min_per_part=1.0,
        confidence=Confidence(score=1.0, ready=True),
    )


def test_context_manager_calls_close_on_exit_and_error():
    """REM-OT-0498: CarbonBackend supports close() and context-manager teardown."""
    be = _MinimalBackend()
    with be as entered:
        assert entered is be
        assert not be.closed
    assert be.closed

    be2 = _MinimalBackend()
    with pytest.raises(RuntimeError):
        with be2:
            raise RuntimeError("boom")
    assert be2.closed


def test_capability_properties_and_typed_refusal():
    """REM-OT-0502: Backends expose capability flags and raise CarbonCapabilityError(NotImplementedError)."""
    be = _MinimalBackend()
    assert be.supports_assemblies is False
    assert be.supports_documents is False
    assert be.supports_release_context is False
    assert be.capabilities() == {"assemblies": False, "documents": False, "release_context": False}
    with pytest.raises(CarbonCapabilityError):
        be.upsert_item({"part_number": "A-1"})
    with pytest.raises(NotImplementedError):
        be.replace_bom("mm-1", [])


def test_item_and_bom_payload_validation_and_enum_constants():
    """REM-OT-0503: Enum literals are bound constants and payloads reject invalid values."""
    assert set(ITEM_TYPES) == {"Part", "Consumable", "Fixture"}
    assert set(REPLENISHMENT_MODES) == {"Make", "Buy"}
    assert set(BOM_METHOD_TYPES) == {"Make to Order", "Pull from Inventory"}

    item = validate_item_payload({"part_number": "BRK-1", "type": "Fixture", "replenishment": "Buy", "unit": "ea"})
    assert isinstance(item, CarbonItemSpec)
    with pytest.raises(ValidationError):
        validate_item_payload({"part_number": "BRK-1", "type": "UnknownType"})
    with pytest.raises(ValidationError):
        validate_item_payload({"part_number": "  "})

    lines = validate_bom_lines(
        [{"item_id": "item-2", "quantity": 2.0, "unit": "ea", "method_type": "Pull from Inventory", "operation_seq": 10}]
    )
    assert isinstance(lines[0], CarbonBomLine)
    with pytest.raises(ValidationError):
        validate_bom_lines([{"item_id": "item-2", "quantity": 0.0}])
    with pytest.raises(ValidationError):
        validate_bom_lines([{"item_id": "item-2", "quantity": 1.0, "method_type": "BadMethod"}])


def test_op_tools_roundtrip_normalizes_json_string_keys():
    """REM-OT-0501: JSON string seq keys normalize cleanly back to int seq keys."""
    encoded = json.dumps({"tools": {"20": ["t2", "t1"], "10": ["t0"]}, "materials": []})
    decoded = json.loads(encoded)
    norm = normalize_bom_readback(decoded)
    assert norm["tools"] == {10: ["t0"], 20: ["t1", "t2"]}
    assert normalize_op_tools({"10": ["b", "a"], 20: ["c"]}) == {10: ["a", "b"], 20: ["c"]}
    with pytest.raises(ValueError):
        normalize_op_tools({"not-an-int": ["t1"]})


def test_operations_contract_and_version_binding_docs():
    """REM-OT-0499, REM-OT-0500, REM-OT-0504: Operations order/units, Draft determinism, and version link."""
    ordered = validate_operations_contract([_op(20), _op(10)])
    assert [o.seq for o in ordered] == [10, 20]

    with pytest.raises(ValueError, match="duplicate"):
        validate_operations_contract([_op(10), _op(10)])
    with pytest.raises(ValueError, match="minutes"):
        validate_operations_contract([_op(10, setup=-1.0)])

    assert "deterministic" in (CarbonBackend.draft_make_method.__doc__ or "").lower()
    assert "minutes" in (CarbonBackend.replace_operations.__doc__ or "").lower()
    assert resolved_version_ids({"make_method_id": "mm-9", "inspection_plan_id": "ip-3"}) == ("mm-9", "ip-3")
