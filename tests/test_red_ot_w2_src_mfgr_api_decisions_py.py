"""Regression tests for OpenTraveler W2 findings in mfgr.api.decisions."""

from __future__ import annotations

import pytest

from api_fakes import make_client, upload
from mfgr.api.decisions import Decisions
from mfgr.api.service import Conflict


def test_add_rule_rolls_back_shop_file_and_audit_on_failure(tmp_path, monkeypatch):
    """REM-OT-0084 & REM-OT-0088: add_rule atomically rolls back shop.json and DB audit if apply_all fails."""
    client, svc, _ = make_client(tmp_path)
    with client:
        upload(client, tmp_path, material="6061-T6", quantity="25")
        api = Decisions(svc)
        assert svc.shop_file.load().review_rules == []

        def boom(*_a, **_kw):
            raise RuntimeError("db outage during apply_all")

        monkeypatch.setattr(api, "apply_all", boom)
        with pytest.raises(RuntimeError, match="db outage"):
            api.add_rule("j.engineer", "estimate_gap", 50, "shop standard")

        # Both shop.json and SQLite audit must be rolled back
        assert svc.shop_file.load().review_rules == []
        assert svc.store.audit_trail("shop") == []


def test_add_rule_audits_apply_and_loads_rules_once_in_apply_all(tmp_path, monkeypatch):
    """REM-OT-0086, REM-OT-0087, REM-OT-0088: single rules load across batch and shop-scope audit recorded."""
    client, svc, _ = make_client(tmp_path)
    with client:
        d1 = upload(client, tmp_path, part_number="PN-1", material="6061-T6", quantity="25")
        d2 = upload(client, tmp_path, part_number="PN-2", material="6061-T6", quantity="25")
        api = Decisions(svc)

        loads = 0
        orig_load = svc.shop_file.load

        def counted_load():
            nonlocal loads
            loads += 1
            return orig_load()

        monkeypatch.setattr(svc.shop_file, "load", counted_load)
        res = api.add_rule("j.engineer", "estimate_gap", 50, "shop standard")
        assert len(res["applied"]) == 2
        assert {x["draft_id"] for x in res["applied"]} == {d1, d2}
        # Only 1 load inside add_rule (not per draft in apply_all/apply)
        assert loads == 1

        shop_trail = svc.store.audit_trail("shop")
        actions = [a["action"] for a in shop_trail]
        assert "review_rule_add" in actions and "review_rule_apply" in actions
        apply_row = [a for a in shop_trail if a["action"] == "review_rule_apply"][-1]
        assert apply_row["new"]["scope"] == "shop"


def test_bulk_confirm_verifies_ready_and_rejects_unconfirmed_edit(tmp_path, monkeypatch):
    """REM-OT-0085: _confirm_one verifies confidence.ready after edit and fails closed on non-ready."""
    client, svc, _ = make_client(tmp_path)
    with client:
        did = upload(client, tmp_path, material="6061-T6", quantity="25")
        api = Decisions(svc)
        d = svc.store.get_draft(did)
        flagged = next(o for o in d.routing.operations if not o.confidence.ready)

        def fake_edit_no_confirm(draft_id, seq, _patch, _actor, _reason):
            return svc.store.get_draft(draft_id)

        monkeypatch.setattr(svc, "edit_operation", fake_edit_no_confirm)
        with pytest.raises(Conflict, match="could not be confirmed"):
            api._confirm_one(did, f"op:{flagged.seq}", "looks right", "j.engineer")
