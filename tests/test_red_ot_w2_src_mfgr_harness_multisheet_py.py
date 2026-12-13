"""Regression tests for OT-W2-HARNESS-MULTISHEET-PY.

Covers:
  - REM-OT-1344: Space- and slash-separated color aliases normalized cleanly
  - REM-OT-1340: Minimum wrap width floor enforced (rejects narrow columns < MIN_WRAP_MM)
  - REM-OT-1345: paginate_rows returns scrubbed text aligned with height measurement
  - REM-OT-1342: _compact_gauge parses exact RG coax numbers instead of hardcoding 50R RG-316
  - REM-OT-1343: full_connector_pinout_rows accounts for unlisted cavities up to cavity_count
"""

from __future__ import annotations

import pytest

from mfgr.harness.model import Connector, HarnessSpec, Pin, Wire
from mfgr.harness.multisheet import (
    MIN_WRAP_MM,
    _compact_gauge,
    full_connector_pinout_rows,
    measure_wrapped_row,
    normalize_color_code,
    paginate_rows,
)


def test_space_separated_colors_and_coax_gauge():
    assert normalize_color_code("RED WHITE") == "RD-WH"
    assert normalize_color_code("black / green") == "BK-GN"
    assert normalize_color_code("gray") == "GY"

    w_58 = Wire(id="W1", from_ref="J1", from_pin="1", to_ref="J2", to_pin="1",
                spec="MIL-DTL-17 RG-58 50 OHM", length_mm=100.0)
    w_59 = Wire(id="W2", from_ref="J1", from_pin="2", to_ref="J2", to_pin="2",
                spec="RG59 75R COAX", length_mm=100.0)
    assert _compact_gauge(w_58) == "50R RG-58"
    assert _compact_gauge(w_59) == "75R RG-59"


def test_narrow_column_validation_scrubbed_pagination_and_unlisted_cavities():
    bad_cols = [("ID", MIN_WRAP_MM, "middle")]  # width - 2.2 < MIN_WRAP_MM
    with pytest.raises(ValueError, match="wrap width"):
        measure_wrapped_row(bad_cols, ["W01"])

    cols = [("ID", 14.0, "middle"), ("NOTE", 40.0, "start")]
    pages = paginate_rows(
        cols,
        [["1", "RAW_SECRET_A"], ["2", "RAW_SECRET_B"]],
        [20.0],
        scrubber=lambda s: s.replace("RAW_SECRET", "CLEAN"),
    )
    flat_cells = [cell for pg in pages for row in pg for cell in row]
    assert "CLEAN_A" in flat_cells and "CLEAN_B" in flat_cells
    assert "RAW_SECRET_A" not in flat_cells

    spec = HarnessSpec(
        part_number="EX-1",
        connectors=[
            Connector(id="J1", part_number="C1", cavity_count=4, pins=[Pin(pin="1", signal="SIG1")])
        ],
    )
    pin_rows = full_connector_pinout_rows(spec, ["J1"])
    assert len(pin_rows) == 1
    assert "UNLISTED CAVITY: 2, 3, 4" in pin_rows[0][-1]
