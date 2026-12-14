"""Regression tests for testbench/carbon_mock/fixtures.py (REM-OT-2454, 2455, 2456, 2458, 2461)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.model import approval_hash  # noqa: E402
from testbench.carbon_mock import fixtures as fx  # noqa: E402
from testbench.carbon_mock.app import CarbonMock  # noqa: E402


def test_signed_gates_agent_actors_and_clears_hash():
    """REM-OT-2455 & REM-OT-2454: rejects placeholder approvers, strict checks blank, hashes cleanly."""
    d = fx.draft(approved=False)
    for bad in ("system", "anonymous", "unknown", " System "):
        with pytest.raises(ValueError, match="placeholder"):
            fx.signed(d, by=bad)
    assert fx.signed(d, by="System Safety Engineer", strict=True).approved_by == "System Safety Engineer"
    assert fx.signed(d, by="Botha", strict=True).approved_by == "Botha"
    with pytest.raises(ValueError, match="invalid approver"):
        fx.signed(d, by="", strict=True)

    s1 = fx.signed(d, by="Alice Qa")
    tampered = s1.model_copy(update={"approval_sha256": "deadbeef"})
    resigned = fx.signed(tampered, by="Alice Qa")
    expected = approval_hash(resigned.model_copy(update={"approval_sha256": None}))
    assert resigned.approval_sha256 == expected and resigned.approval_sha256 != "deadbeef"


def test_draft_bounds_and_explicit_units_and_seed_shop():
    """REM-OT-2456, 2458, 2461: rejects out-of-range counts, uses explicit units, seeds all shop kinds."""
    with pytest.raises(ValueError, match="n_ops"):
        fx.draft(n_ops=99)
    with pytest.raises(ValueError, match="n_chars"):
        fx.draft(n_chars=99)

    d7 = fx.draft(n_chars=7)
    sweep = d7.inspection.characteristics[6]
    assert "angle" not in sweep.description.lower()
    assert sweep.unit == "deg"

    mock = CarbonMock()
    fx.seed_shop(mock.state, "co_test")
    co = mock.state.company("co_test")
    assert len(co.processes) == len(fx._WCS)
    assert len(co.work_centers) == len(fx._WCS)
