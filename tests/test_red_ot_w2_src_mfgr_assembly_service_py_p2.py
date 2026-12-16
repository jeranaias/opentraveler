"""Wave 2 regression tests for src/mfgr/assembly/service.py Part 2 (OT-W2-ASSEMBLY-SERVICE-PY-P2)."""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest

from mfgr.api.store import Store
from mfgr.assembly import example
from mfgr.assembly.model import InspectionPoint, approval_hash
from mfgr.assembly.service import MAX_SERIALS_PER_CALL, AsmInvalid, AssemblyService


def _approved_svc(tmp_path: Path):
    files = example.write(tmp_path / "ex")
    store = Store(tmp_path / "db.sqlite3")
    svc = AssemblyService(store=store, data_dir=tmp_path / "data", shop_fn=example.shop)
    d = svc.create(
        files["bom"].read_bytes(),
        "bom.csv",
        "alice",
        sequence=files["sequence"].read_bytes(),
        meshes={p.name: p.read_bytes() for p in sorted(files["meshes"].glob("*.glb"))},
        project="Proj",
    )
    svc.approve(d.id, "alice", "Ready")
    return svc, svc.get(d.id)


def test_add_serials_cap_atomic_and_numeric_dedup_rem_ot_0456_0449(tmp_path: Path) -> None:
    svc, d = _approved_svc(tmp_path)

    with pytest.raises(AsmInvalid, match="between 1"):
        svc.add_serials(d.id, "alice", count=0)
    with pytest.raises(AsmInvalid, match=str(MAX_SERIALS_PER_CALL)):
        svc.add_serials(d.id, "alice", count=MAX_SERIALS_PER_CALL + 1)
    with pytest.raises(AsmInvalid, match="empty"):
        svc.add_serials(d.id, "alice", serials=[])

    # Atomic rejection: valid SN-A followed by invalid "bad/sn" adds nothing
    with pytest.raises(AsmInvalid, match="not valid"):
        svc.add_serials(d.id, "alice", serials=["SN-A", "bad/sn"])
    assert svc.get(d.id).serials == []

    # Numeric duplicate rejection: "001" then "1"
    svc.add_serials(d.id, "alice", serials=["001"])
    with pytest.raises(AsmInvalid, match="collides numerically"):
        svc.add_serials(d.id, "alice", serials=["1"])


def test_signoff_rejects_nonfinite_and_enforces_ncr_ordering_and_limits_rem_ot_0453_0454(tmp_path: Path) -> None:
    svc, d = _approved_svc(tmp_path)
    # Plant a numeric inspection point on first and second op
    ops = d.ordered_ops()
    first_seq, second_seq = ops[0].seq, ops[1].seq
    with svc._asm_lock(d.id):
        cur, ver = svc._get_versioned(d.id)
        cur.op(first_seq).inspection = [
            InspectionPoint(id="IP-LEN", characteristic="Span", nominal=100.0, plus=1.0, minus=1.0, unit="mm"),
        ]
        cur.op(second_seq).inspection = [
            InspectionPoint(id="IP-GAP", characteristic="Gap", nominal=2.0, plus=0.2, minus=0.2, unit="mm"),
        ]
        cur.approval_sha256 = approval_hash(cur)
        svc._save(cur, expected_updated_at=ver)

    svc.add_serials(d.id, "alice", serials=["SN-10"])

    # NaN / Inf actual_min rejected
    for bad_t in (float("nan"), float("inf")):
        with pytest.raises(AsmInvalid, match="finite"):
            svc.signoff(d.id, "SN-10", first_seq, "alice", "done", values={"IP-LEN": "100.0"}, actual_min=bad_t)

    # Prior-op check also blocks status="ncr" on second op while first op is still open
    with pytest.raises(AsmInvalid, match="not signed off yet"):
        svc.signoff(
            d.id, "SN-10", second_seq, "alice", "ncr",
            values={"IP-GAP": "3.0"}, ncr="NCR-001",
        )

    # status="ncr" without NCR reference rejected, and missing nominal value rejected
    with pytest.raises(AsmInvalid, match="NCR"):
        svc.signoff(d.id, "SN-10", first_seq, "alice", "ncr", values={"IP-LEN": "999.0"}, ncr="")
    with pytest.raises(AsmInvalid, match="IP-LEN"):
        svc.signoff(d.id, "SN-10", first_seq, "alice", "ncr", values={}, ncr="NCR-002")

    # Valid NCR sign-off succeeds cleanly
    done_d = svc.signoff(d.id, "SN-10", first_seq, "alice", "ncr", values={"IP-LEN": "105.0"}, ncr="NCR-002")
    assert done_d.serials[0].ops[str(first_seq)].ncr == "NCR-002"


def test_preview_label_validation_and_kits_csv_formula_guard_rem_ot_0457_0455(tmp_path: Path) -> None:
    svc, d = _approved_svc(tmp_path)

    with pytest.raises(AsmInvalid, match="serial_label"):
        svc.preview_traveler_html(d.id, serial_label="<script>alert(1)</script>")

    # Formula injection neutralized in kits_csv
    with svc._asm_lock(d.id):
        cur, ver = svc._get_versioned(d.id)
        cur.operations[0].partner = "=CMD|' /C calc'!A0"
        cur.approval_sha256 = approval_hash(cur)
        svc._save(cur, expected_updated_at=ver)

    csv_text = svc.kits_csv(d.id)
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert len(rows) >= 1
    assert any(r["partner"].startswith("'=CMD") for r in rows)
