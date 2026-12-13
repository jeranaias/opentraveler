"""Regression tests for testbench/golden/score.py (REM-OT-2499..2505)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.golden import score  # noqa: E402


def test_malformed_measure_and_gdt_filter():
    """REM-OT-2499 & 2505: malformed measure skips cleanly; non-GD&T _TOLERANCE ignored."""
    step = """ISO-10303-21;
HEADER;
ENDSEC;
DATA;
#1=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(1e9999),#9);
#2=TOLERANCE_VALUE(#1,#1);
#3=CUSTOM_FOO_TOLERANCE('x','',#1,#2);
#4=FLATNESS_TOLERANCE('f','',#10,#11);
#10=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(0.05));
ENDSEC;
END-ISO-10303-21;
"""
    p = Path(__file__).with_name("_tmp_pmi_check.stp")
    try:
        p.write_text(step, encoding="utf-8")
        res = score.pmi_dimensions(p)
        assert [g["type"] for g in res["gdt"]] == ["FLATNESS_TOLERANCE"]
        assert score._measure({"1": "LENGTH_MEASURE(not_num)"}, "1") is None
    finally:
        p.unlink(missing_ok=True)


def test_score_pmi_handles_incomplete_chars_and_tolerance_sign(tmp_path, monkeypatch):
    """REM-OT-2500 & 2501: missing char fields skipped cleanly; minus magnitude vs signed lower checked."""
    pmi_dir = tmp_path / "pmi" / "nist-pmi-step-files"
    pmi_dir.mkdir(parents=True)
    f = pmi_dir / "ctc01_ap242.stp"
    f.write_text("ISO-10303-21;\nDATA;\nENDSEC;\n", encoding="latin-1")

    monkeypatch.setattr(score, "pmi_dimensions", lambda _p: {
        "dimensions": [{"id": "#1", "type": "DIM", "name": "D", "nominal": 10.0, "unit": "mm", "lower": -0.2, "upper": 0.1}],
        "gdt": [],
    })
    monkeypatch.setattr(score, "draft", lambda *_a, **_kw: (
        {"has_pmi": True},
        {},
        {"characteristics": [
            {"id": "C_PARTIAL", "nominal": 10.0},
            {"id": "C_BAD_SIGN", "nominal": 10.0, "plus": 0.1, "minus": -0.2, "unit": "mm", "confidence": {"ready": True}},
        ]},
        None,
    ))
    res = score.score_pmi(tmp_path, tmp_path / "work")
    assert res["totals"]["tol_ok"] == 0 and res["totals"]["escapes"] == 1


def test_program_blocks_mixed_tz_and_mtc_glob_case_insensitive(tmp_path, monkeypatch):
    """REM-OT-2503, 2504, 2502: handles Z + offset timestamps, *of*.txt, and lowercase plate step."""
    pdata = (
        "2026-01-01T10:00:00Z|Program_Status|ACTIVE\n"
        "2026-01-01T12:05:00+02:00|Program_Status|PROGRAM_COMPLETED\n"
    )
    f = tmp_path / "Box-01of10.txt"
    f.write_text(pdata, encoding="utf-8")
    blocks = score.program_blocks(f)
    assert len(blocks) == 1 and abs(blocks[0]["wall_s"] - 300.0) < 1e-6

    mtc_root = tmp_path / "mtc" / "nist-mtc-assembly_tdp"
    (mtc_root / "PartData").mkdir(parents=True)
    (mtc_root / "NC-Code").mkdir(parents=True)
    (mtc_root / "CAD").mkdir(parents=True)
    with pytest.raises(FileNotFoundError, match="no PartData files"):
        score.score_mtc(tmp_path, tmp_path / "work")

    for name in ("Box", "Cover", "Plate"):
        (mtc_root / "PartData" / f"{name}-01of10.txt").write_text(pdata, encoding="utf-8")
    # Put an unrelated box STEP ahead of lowercase plate step
    (mtc_root / "CAD" / "A_Unrelated.step").write_text("dummy", encoding="utf-8")
    plate_stp = mtc_root / "CAD" / "nist_mtc_plate.step"
    plate_stp.write_text("dummy", encoding="utf-8")
    seen_drafts = []
    monkeypatch.setattr(score, "draft", lambda p, pn, _o: (seen_drafts.append((p.name, pn)) or ({}, {}, {}, "ok")))
    res = score.score_mtc(tmp_path, tmp_path / "work2")
    assert seen_drafts == [("nist_mtc_plate.step", "NIST-MTC-PLATE")]
    assert "box and cover" in res["missing"]
