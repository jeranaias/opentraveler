"""Regression tests for src/mfgr/carbon/floor.py."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon import floor as fl  # noqa: E402
from mfgr.model import Characteristic, Confidence, Operation, SamplingRule  # noqa: E402
from testbench.carbon_mock.fixtures import draft, shop  # noqa: E402


def test_planned_returns_none_and_flags_planner_failure(monkeypatch, caplog):
    """REM-OT-0529: narrowed planner failure logs warning, returns None, and emits dedicated flag."""
    d = draft("PLN-FAIL")
    s = shop()
    monkeypatch.setattr("mfgr.routing.draft._plan", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad plan")))
    with caplog.at_level(logging.WARNING):
        res = fl._planned(d, s)
    assert res is None
    assert any("routing planner failed" in rec.message for rec in caplog.records)

    fl._VIEWS.clear()
    view = fl.floor_view(d, s)
    assert any("routing planner failed" in flag for flag in view.flags)
    assert not any("changed after drafting" in flag for flag in view.flags)


def test_checks_at_uses_identity_order_without_value_collisions():
    """REM-OT-0530: checks_at preserves original list order for equal-value characteristics by identity."""
    c1 = Characteristic(
        id="C1", feature_id="F1", description="Bore", nominal=10.0, plus=0.1, minus=0.1,
        unit="mm", gauge="pin", sampling=SamplingRule(kind="all"), operation_seq=10,
        critical=False, confidence=Confidence(score=0.9, ready=True),
    )
    c1_dup = c1.model_copy()
    c_crit = c1.model_copy(update={"id": "C2", "critical": True})
    d = draft("CHK-ORD")
    d = d.model_copy(update={"inspection": d.inspection.model_copy(update={"characteristics": [c1, c1_dup, c_crit]})})
    op = Operation(
        seq=10, work_center_id="VMC-01", process_id="P1", description="Mill",
        setup_min=10.0, run_min_per_part=1.0, machine_min_per_part=1.0, labor_min_per_part=1.0,
        confidence=Confidence(score=0.9, ready=True), inspection_characteristic_ids=["C1", "C2"],
    )
    ordered = fl.checks_at(d, op)
    assert ordered[0] is c_crit and ordered[1] is c1 and ordered[2] is c1_dup


def test_floor_view_key_tracks_glb_sha256_and_returns_isolated_deepcopy(tmp_path):
    """REM-OT-0533: _key invalidates on identical-size/mtime GLB edits and floor_view isolates cache."""
    glb = tmp_path / "part.glb"
    glb.write_bytes(b"AAAA")
    d = draft("CACHE-ISO")
    d = d.model_copy(update={"geometry": d.geometry.model_copy(update={"glb_path": str(glb)})})
    s = shop()
    k1 = fl._key(d, s, None)

    st = glb.stat()
    glb.write_bytes(b"BBBB")
    import os
    os.utime(glb, ns=(st.st_atime_ns, st.st_mtime_ns))
    k2 = fl._key(d, s, None)
    assert k1 != k2

    fl._VIEWS.clear()
    v1 = fl.floor_view(d, s)
    v1.flags.append("MUTATED")
    v2 = fl.floor_view(d, s)
    assert "MUTATED" not in v2.flags


def test_machining_setup_index_uses_identity_for_equal_operations(monkeypatch):
    """REM-OT-0532: equal-by-value machining Operation objects get distinct Setup 1 / Setup 2 labels."""
    d = draft("IDENT-OPS")
    s = shop()
    mach_wcs = {w.id for w in s.work_centers if w.kind in fl.MACHINING_KINDS}
    first_mach = next(o for o in d.routing.operations if o.work_center_id in mach_wcs)
    dup_mach = first_mach.model_copy()
    d = d.model_copy(update={"routing": d.routing.model_copy(update={"operations": [first_mach, dup_mach]})})
    fl._VIEWS.clear()
    monkeypatch.setattr(fl, "_planned", lambda _d, _s: None)
    view = fl.floor_view(d, s)
    assert "Setup 2 of 2" in view.ops[first_mach.seq].markdown


def test_floor_files_uses_unique_scratch_and_guards_missing_setup_op(tmp_path, monkeypatch):
    """REM-OT-0531 & REM-OT-0534: unique mkstemp scratch cleanup on error and safe setup filename guards."""
    d = draft("FLOOR-SAFE")
    s = shop()
    assert fl._op_faces(d, 999999) == set()

    bad_view = fl.FloorView(
        ops={},
        labels={},
        flags=[],
        files={"bad_setup_name.png": "setup", "part_op77_setup.png": "setup"},
        traveler_ok=True,
        fai_ok=True,
    )
    monkeypatch.setattr(fl, "floor_view", lambda *a, **k: bad_view)
    out = fl.floor_files(d, s, out_dir=tmp_path)
    assert out == {}
    assert any("could not parse operation sequence" in f for f in bad_view.flags)
    assert any("missing setup orientation" in f for f in bad_view.flags)

    # Now verify _normalize_xlsx cleans temp scratch on write failure without leaving fixed .tmp
    xlsx = tmp_path / "fai.xlsx"
    xlsx.write_bytes(b"not-a-zip")
    with pytest.raises(Exception):
        fl._normalize_xlsx(xlsx, "2026-01-01T00:00:00Z")
    assert not (tmp_path / "fai.tmp").exists()
