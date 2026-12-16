"""Regression tests for src/mfgr/carbon/floor.py (REM-OT-0527, REM-OT-0528)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon import floor as fl  # noqa: E402
from mfgr.model import Characteristic, Confidence, SamplingRule  # noqa: E402
from testbench.carbon_mock.fixtures import draft, shop  # noqa: E402


def _char(*, unit: str = "mm", gauge: str | None = "caliper", kind: str | None = None) -> Characteristic:
    return Characteristic.model_construct(
        id="C001",
        feature_id="F001",
        description="Test dim",
        nominal=10.0,
        plus=0.1,
        minus=0.1,
        unit=unit,
        gauge=gauge,
        sampling=SamplingRule(kind="all"),
        operation_seq=10,
        critical=False,
        confidence=Confidence(score=0.95, ready=True),
        kind=kind,
        label="Test dim",
    )


@pytest.mark.parametrize("bad_unit", ["in", "ft", "psi", "", None])
def test_check_text_rejects_unknown_units_instead_of_relabelling_mm(bad_unit):
    """REM-OT-0528: unknown units must raise ValueError, never silently print 'mm'."""
    c = _char(unit=bad_unit)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unsupported characteristic unit"):
        fl.check_text(c, "1")


@pytest.mark.parametrize("gauge", [None, "", "   "])
def test_check_text_omits_blank_or_none_gauge_without_printing_none(gauge):
    """REM-OT-0528: None or blank gauge never renders literal 'None' in either branch."""
    meas = fl.check_text(_char(unit="mm", gauge=gauge), "1")
    attr = fl.check_text(_char(unit="ea", gauge=gauge, kind="visual"), "2")
    assert "None" not in meas and "9.9 to 10.1 mm" in meas and not meas.endswith(", )")
    assert "None" not in attr and "pass/fail" in attr and ", )" not in attr


def test_file_base_sanitizes_separators_drive_letters_and_dotdot():
    """REM-OT-0527: backslash, drive letter, and '..' segments cannot escape out_dir."""
    d = draft("..\\..\\C:\\evil/../../part")
    d = d.model_copy(update={"part": d.part.model_copy(update={"revision": "..\\..\\rev"})})
    base = fl.file_base(d)
    assert "/" not in base and "\\" not in base and ".." not in base and ":" not in base
    assert Path(base).name == base


def test_floor_files_rejects_unsafe_file_names_and_escape(tmp_path, monkeypatch):
    """REM-OT-0527: floor_files rejects path traversal filenames before writing."""
    d = draft("SAFE-1")
    view = fl.FloorView(
        ops={},
        labels={},
        flags=[],
        files={"..\\escape_traveler.pdf": "traveler"},
        traveler_ok=True,
        fai_ok=False,
    )
    monkeypatch.setattr(fl, "floor_view", lambda *_a, **_kw: view)
    with pytest.raises(ValueError, match="unsafe floor file name"):
        fl.floor_files(d, shop(), out_dir=tmp_path)
