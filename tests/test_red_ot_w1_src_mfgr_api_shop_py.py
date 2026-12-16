"""Regression tests for OT-W1-API-SHOP-PY (REM-OT-0152, REM-OT-0154, REM-OT-0153)."""

from __future__ import annotations

from pathlib import Path

import pytest

from mfgr import pipeline
from mfgr.api.shop import SHOP_ID, ShopApi
from mfgr.api.store import content_hash
from mfgr.model import DraftStatus
from test_routing_parts import bracket

from api_fakes import fake_stages, make_client, upload


def _shop_ctx(tmp_path, monkeypatch):
    monkeypatch.delenv("MFGR_SHOP_CONFIG", raising=False)
    monkeypatch.delenv("MFGR_HISTORY_FILE", raising=False)

    def _analyze(step_path: str, out_dir: str):
        return bracket()[1].model_copy(update={"source_file": step_path})

    stages = fake_stages(
        analyze=_analyze,
        draft_routing=pipeline._draft_routing,
        shop=pipeline.load_shop,
        history=pipeline.load_history,
    )
    return make_client(tmp_path, stages=stages)


def test_shop_commit_rolls_back_file_and_audit_when_affected_or_audit_fails(tmp_path, monkeypatch):
    """REM-OT-0152: failing affected() or audit write must leave shop file and audit table unmodified."""
    client, svc, _ = _shop_ctx(tmp_path, monkeypatch)
    api = ShopApi(svc)
    with client:
        old_shop = api.shop()
        old_bytes = Path(svc.shop_file.path).read_bytes()
        old_audits = svc.store.audit_trail(SHOP_ID)
        mats = [m.model_dump() for m in old_shop.materials] + [
            {"code": "NEW-BAD", "name": "Temp alloy", "density_g_cm3": 2.7, "machinability": 1.0}
        ]

        # 1. affected() failure before write leaves shop file + audit completely intact.
        monkeypatch.setattr(api, "affected", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("affected boom")))
        with pytest.raises(RuntimeError, match="affected boom"):
            api.save_section("alice", "materials", mats)
        assert Path(svc.shop_file.path).read_bytes() == old_bytes
        assert svc.store.audit_trail(SHOP_ID) == old_audits

        # 2. audit() failure after shop_file.write restores prior shop bytes and rolls back DB tx.
        monkeypatch.undo()
        monkeypatch.setattr(
            svc.store,
            "audit",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("audit boom")),
        )
        with pytest.raises(RuntimeError, match="audit boom"):
            api.save_section("alice", "materials", mats)
        assert Path(svc.shop_file.path).read_bytes() == old_bytes
        assert svc.store.audit_trail(SHOP_ID) == old_audits


def test_shop_redraft_tracks_status_transition_and_sha256_provenance(tmp_path, monkeypatch):
    """REM-OT-0154: redraft records prior status/SHA-256 and post-carry SHA-256 provenance."""
    client, svc, _ = _shop_ctx(tmp_path, monkeypatch)
    api = ShopApi(svc)
    with client:
        did = upload(client, tmp_path, material="6061-T6")
        before = svc.store.get_draft(did)
        assert before.status == DraftStatus.drafted
        prior_sha = content_hash(before)

        out = api.redraft(did, "alice")
        assert out["draft_id"] == did
        after = svc.store.get_draft(did)
        assert after.status == DraftStatus.in_review
        after_sha = content_hash(after)

        redraft_rows = [a for a in svc.store.audit_trail(did) if a["action"] == "redraft"]
        assert redraft_rows
        row = redraft_rows[-1]
        assert row["old"]["status"] == "drafted"
        assert row["old"]["content_sha256"] == prior_sha
        assert row["new"]["status"] == "in_review"
        assert row["new"]["content_sha256"] == after_sha


def test_import_history_reads_shop_under_lock_and_rolls_back_atomically(tmp_path, monkeypatch):
    """REM-OT-0153: history import reads shop inside lock and rolls back file + audit atomically."""
    client, svc, _ = _shop_ctx(tmp_path, monkeypatch)
    api = ShopApi(svc)
    with client:
        did = upload(client, tmp_path, material="6061-T6", quantity="5")
        d = svc.store.get_draft(did)
        op = d.routing.operations[0]
        csv_text = (
            "part_number,revision,op_seq,work_center_id,actual_setup_min,actual_run_min,qty,date\n"
            f"{d.part.part_number},{d.part.revision},{op.seq},{op.work_center_id},20,5,5,2026-11-01\n"
        )
        hist_p = Path(svc.history_path)
        hist_p.parent.mkdir(parents=True, exist_ok=True)
        seed_bytes = b'{"seed": 1}\n'
        hist_p.write_bytes(seed_bytes)

        orig_audit = svc.store.audit
        monkeypatch.setattr(
            svc.store,
            "audit",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("audit write failed")),
        )
        with pytest.raises(RuntimeError, match="audit write failed"):
            api.import_history("alice", csv_text)

        assert hist_p.read_bytes() == seed_bytes
        assert not list(hist_p.parent.glob(".hist_*.tmp"))
        assert svc.store.audit_trail(SHOP_ID) == []

        # Restore audit and assert valid import reads shop inside lock cleanly and appends atomically.
        monkeypatch.setattr(svc.store, "audit", orig_audit)
        res = api.import_history("alice", csv_text)
        assert res["imported"] == 1
        assert b'"seed": 1' in hist_p.read_bytes()
        assert len(hist_p.read_text(encoding="utf-8").splitlines()) == 2
        assert any(a["action"] == "history_import" for a in svc.store.audit_trail(SHOP_ID))
