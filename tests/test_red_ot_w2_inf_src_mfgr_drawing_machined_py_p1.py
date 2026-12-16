"""Wave 2 regression tests for machined.py (OT-W2-INF-DRAWING-MACHINED-PY-P1)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from mfgr.drawing.machined import (
    FaiCharacteristic,
    MachinedPlateSpec,
    _balloon_group_width,
    _char_id_map,
    _draw_aligned_dim,
    _draw_leader_callout,
    _draw_profile_fcf,
    _resolve_title_extra,
    _scale_label,
    load_fai_csv,
)
from mfgr.drawing.sheet import Circle, Line, Sheet
from mfgr.model import PartInput


def test_rem_ot_0851_duplicate_fai_balloons_and_char_ids_rejected(tmp_path: Path):
    csv_dup_bal = tmp_path / "dup_bal.csv"
    csv_dup_bal.write_text(
        "char,characteristic,nominal,plus,minus,unit,method,critical\n"
        "C001-A,Len,10,0.1,0.1,mm,CMM,N\n"
        "C001-B,Wid,20,0.1,0.1,mm,CMM,N\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate"):
        load_fai_csv(csv_dup_bal)

    with pytest.raises(ValueError, match="Duplicate"):
        _char_id_map([
            FaiCharacteristic("C001", 1, "Len", 10.0, 0.1, 0.1),
            FaiCharacteristic("C002", 1, "Wid", 20.0, 0.1, 0.1),
        ])


def test_rem_ot_0853_scale_label_validates_positive_and_formats_exact_ratios():
    assert _scale_label(1.0) == "1:1"
    assert _scale_label(2.0) == "2:1"
    assert _scale_label(0.5) == "1:2"
    with pytest.raises(ValueError):
        _scale_label(0.0)
    with pytest.raises(ValueError):
        _scale_label(-2.0)


def test_rem_ot_0855_resolve_title_extra_preserves_custom_and_appends_mass():
    part = PartInput(part_number="M-1", revision="A", description="Plate", material="7075")
    spec = MachinedPlateSpec(mass_text="0.45 kg")
    extra = _resolve_title_extra(part, spec, {"title_extra": [("PROJECT", "X1")]})
    keys = [k for k, _ in extra]
    assert "PROJECT" in keys
    assert "MASS" in keys
    assert dict(extra)["MASS"] == "0.45 kg"


def test_rem_ot_0850_0856_0857_0852_0854_balloon_width_unmapped_tag_and_callout_guards(caplog):
    assert _balloon_group_width([]) == 0.0
    w1 = _balloon_group_width([1])
    w2 = _balloon_group_width([1, 3])
    assert abs((w2 - 2.0 * w1) - 1.2) < 1e-6

    sh = Sheet(420.0, 297.0, "A3")
    with caplog.at_level(logging.WARNING):
        _draw_aligned_dim(
            sh,
            (50.0, 50.0),
            (100.0, 50.0),
            offset_mm=4.0,  # < gap1 (7.5) exercises backwards extension guard!
            label="50.00",
            owner="front",
            fai_nums=[99],  # unmapped in empty cid_by_no!
            cid_by_no={},
        )
    tags = [c.tag for c in sh.prims if isinstance(c, Circle) and c.tag]
    assert any("UNMAPPED:99" in t.get("characteristic-id", "") for t in tags)

    # Empty lines in _draw_leader_callout does not raise IndexError
    sh_l = Sheet(420.0, 297.0, "A3")
    r_empty = _draw_leader_callout(sh_l, (10.0, 10.0), (20.0, 20.0), [], owner="top")
    assert len(r_empty) == 4
    assert any(isinstance(p, Line) for p in sh_l.prims)

    # _draw_profile_fcf rejects empty tol or empty datums
    with pytest.raises(ValueError):
        _draw_profile_fcf(sh_l, (10.0, 10.0), (20.0, 20.0), "", ["A"], "top")
    with pytest.raises(ValueError):
        _draw_profile_fcf(sh_l, (10.0, 10.0), (20.0, 20.0), "0.20", [], "top")
