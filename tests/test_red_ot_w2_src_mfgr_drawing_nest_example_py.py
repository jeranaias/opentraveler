"""Regression tests for OT-W2-DRAWING-NEST-EXAMPLE-PY.

Covers:
  - REM-OT-0912: _gusset rejects degenerate dimensions or flat >= min(w, h) to avoid self-intersection
  - REM-OT-0911: P05/P06 share EX-GUS-105 while keyed uniquely by nest_id with distinct descriptions
  - REM-OT-0910: verify_nest_schema_fields validates NestInput/NestPart/NestPartRef dataclasses
"""

from __future__ import annotations

import pytest

from mfgr.drawing.nest_example import _gusset, example_nest, verify_nest_schema_fields


def test_gusset_validates_non_self_intersecting_geometry():
    pts = _gusset(0.0, 0.0, 100.0, 100.0, flat=20.0)
    assert len(pts) == 5
    with pytest.raises(ValueError, match="positive"):
        _gusset(0.0, 0.0, -10.0, 50.0)
    with pytest.raises(ValueError, match="flat"):
        _gusset(0.0, 0.0, 30.0, 30.0, flat=30.0)
    with pytest.raises(ValueError, match="flat"):
        _gusset(0.0, 0.0, 15.0, 50.0, flat=20.0)


def test_example_nest_schema_and_unique_nest_keys():
    verify_nest_schema_fields()
    nest = example_nest()
    assert len(nest.parts) == 8
    assert len({p.nest_id for p in nest.parts}) == 8
    assert nest.part_map["P05"].part_number == nest.part_map["P06"].part_number == "EX-GUS-105"
    assert nest.part_map["P05"].description != nest.part_map["P06"].description
