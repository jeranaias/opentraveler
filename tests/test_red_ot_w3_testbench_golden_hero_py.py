"""Regression tests for testbench/golden/hero.py (REM-OT-2494, 2495, 2498)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.golden import hero  # noqa: E402


def test_step_cli_rejects_missing_equals_and_validates_meta():
    """REM-OT-2494 & 2495: invalid --step exits cleanly; default meta checks shop stock."""
    with pytest.raises(SystemExit):
        hero.main(["--no-hero", "--step", "bad_without_equals"])

    fake_shop = SimpleNamespace(materials=[SimpleNamespace(code="AL6061-T6")])
    ok_meta = hero._validate_default_meta({"part_number": "X", "material": "AL6061-T6"}, fake_shop)
    assert ok_meta["material"] == "AL6061-T6"
    with pytest.raises(ValueError, match="not stocked"):
        hero._validate_default_meta({"part_number": "X", "material": "UNOBTANIUM"}, fake_shop)


def test_requirement_carried_normalizes_units():
    """REM-OT-2498: inch-to-mm normalization matches while deg-vs-mm mismatch does not."""
    req_in = SimpleNamespace(feature="bore", plus=1.0, minus=0.0, unit="in")
    req_mm = SimpleNamespace(feature="angle_feat", plus=1.0, minus=0.0, unit="deg")
    chars = [
        SimpleNamespace(requirement="bore", plus=25.4, minus=0.0, unit="mm"),
        SimpleNamespace(requirement="angle_feat", plus=1.0, minus=0.0, unit="mm"),
    ]
    assert hero._requirement_carried(req_in, chars) is True
    assert hero._requirement_carried(req_mm, chars) is False
