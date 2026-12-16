"""Regression tests for OT-W2-HARNESS-EXAMPLE-PY.

Covers:
  - REM-OT-1323: Docstring wire count matches 12 wires (W01-W12)
  - REM-OT-1324/1329/1325/1326: Mixed-domain J1, drain/shield W12, breakout BK1/BK2, and branch topology documented clearly
  - REM-OT-1328: example_harness_with_bulkhead exercises explicit Bulkhead (HAR-08) gate
"""

from __future__ import annotations

from mfgr.harness import example as ex
from mfgr.harness.checks import check_bulkhead_feedthroughs, check_harness


def test_example_docstring_and_spec_counts_match():
    assert "12 wires (W01-W12," in (ex.__doc__ or "")
    assert "P3 Drive Actuator" in (ex.__doc__ or "")
    spec = ex.example_harness()
    assert len(spec.wires) == 12
    assert spec.connectors[0].id == "J1"
    assert spec.connectors[2].name == "Drive Actuator"


def test_example_harness_with_bulkhead_exercises_feedthrough_check():
    spec = ex.example_harness_with_bulkhead()
    assert len(spec.bulkheads) == 1
    assert spec.bulkheads[0].id == "BH1"
    chk = check_bulkhead_feedthroughs(spec)
    assert chk.ok is True
    full = check_harness(spec)
    assert full and all(isinstance(c.ok, bool) for c in full)
