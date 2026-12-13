"""Regression tests for OT-W2-DRAWING-FMT-PY.

Covers:
  - REM-OT-0769: Sub-millimetre tolerances (0.0002 / 0.00005) preserved without collapsing to '0'/'±0'
  - REM-OT-0768: general_block_lines handles <5 step tables dynamically without IndexError
"""

from __future__ import annotations

import pytest

from mfgr.drawing import fmt


def test_subresolution_tolerances_do_not_collapse_to_zero():
    assert fmt.num(0.0002) == "0.0002"
    assert fmt.num(-0.0002) == "-0.0002"
    assert fmt.num(0.00005) == "0.00005"
    assert fmt.tol_suffix(10.0, 0.0002, 0.0002, "mm", "explicit") == " ±0.0002"
    assert fmt.tol_suffix(10.0, 0.0002, 0.0, "mm", "explicit") == " +0.0002/0"
    with pytest.raises(ValueError, match="non-finite"):
        fmt.num(float("nan"))


@pytest.mark.parametrize(
    "short_steps",
    [
        ((10.0, 0.1), (float("inf"), 0.5)),
        ((6.0, 0.1), (30.0, 0.15), (float("inf"), 0.4)),
    ],
)
def test_general_block_lines_handles_short_step_tables(monkeypatch, short_steps):
    monkeypatch.setattr(fmt, "LINEAR_STEPS", short_steps)
    lines = fmt.general_block_lines()
    assert lines and any("TOLERANCES" in ln for ln in lines)
    assert any("LINEAR " in ln for ln in lines)
    assert any(f">{int(short_steps[-2][0])}" in ln for ln in lines)
