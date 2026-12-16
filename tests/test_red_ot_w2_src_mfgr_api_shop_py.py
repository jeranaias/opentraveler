"""Regression tests for OpenTraveler W2 findings in mfgr.api.shop."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from api_fakes import make_client, upload
from mfgr.api.auth import APPROVER, REVIEWER, Identity
from mfgr.api.shop import ShopApi, meta
from mfgr.routing import shop as rshop


def test_meta_classifies_dict_bool_map_and_default_factory():
    """REM-OT-0155: meta() properly classifies dict[...] as map (even dict[str, bool]) and supports default_factory."""
    orig_wc = rshop.WorkCenterData
    from dataclasses import dataclass, field

    @dataclass
    class CustomWCData:
        enabled: bool = True
        flags_map: dict[str, bool] = field(default_factory=dict)
        rate: float = 1.5

    rshop.WorkCenterData = CustomWCData
    try:
        m = meta()
        by_key = {item["key"]: item for item in m["physics"]}
        assert by_key["enabled"]["type"] == "bool" and by_key["enabled"]["default"] is True
        assert by_key["flags_map"]["type"] == "map" and by_key["flags_map"]["default"] is None
        assert by_key["rate"]["type"] == "number" and by_key["rate"]["default"] == 1.5
    finally:
        rshop.WorkCenterData = orig_wc


def test_open_drafts_uses_sql_without_n_plus_one_and_import_history_prefilters(tmp_path, monkeypatch):
    """REM-OT-0156 & REM-OT-0159: _open_drafts avoids list_drafts/draft_meta/get_draft loops; import_history prefilters CSV keys."""
    client, svc, _ = make_client(tmp_path)
    with client:
        d1 = upload(client, tmp_path, part_number="PN-KEEP", revision="A", project="P1")
        d2 = upload(client, tmp_path, part_number="PN-OTHER", revision="A", project="P2")
        api = ShopApi(svc)

        monkeypatch.setattr(svc.store, "list_drafts", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("N+1")))
        monkeypatch.setattr(svc.store, "draft_meta", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("N+1")))
        monkeypatch.setattr(svc.store, "get_draft", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("N+1")))

        opened = list(api._open_drafts(project="P1"))
        assert [d.id for d in opened] == [d1]
        assert d2 not in [d.id for d in opened]

    client2, svc2, _ = make_client(tmp_path / "hist")
    with client2:
        k_id = upload(client2, tmp_path / "hist", part_number="HIST-WANT", revision="A")
        skip_id = upload(client2, tmp_path / "hist", part_number="HIST-SKIP", revision="A")
        api2 = ShopApi(svc2)

        hydrated = []
        orig_get = svc2.store.get_draft
        monkeypatch.setattr(svc2.store, "get_draft", lambda did: hydrated.append(did) or orig_get(did))
        csv_text = "part_number,revision,op_seq,work_center_id,actual_setup_min,actual_run_min,qty\n" \
                   "HIST-WANT,A,10,VMC-01,15,2,5\n"
        api2.import_history("j.engineer", csv_text, dry_run=True)
        assert k_id in hydrated
        assert skip_id not in hydrated


def test_redraft_requires_approver_to_drop_confirmations_and_time_history_counts_unknown(tmp_path):
    """REM-OT-0157 & REM-OT-0158: dropping confirmations on redraft requires APPROVER; time_history reports unknown WC rows."""
    client, svc, _ = make_client(tmp_path)
    with client:
        did = upload(client, tmp_path, part_number="RED-CONF", material="6061-T6", quantity="25")
        d = svc.store.get_draft(did)
        # Confirm op:10 (reviewed, ready=True), then re-draft moves op:10 setup_min -> carried["unconfirmed"]
        ops_conf = [
            o.model_copy(
                update={
                    "confidence": o.confidence.model_copy(
                        update={"ready": True, "reasons": ["engineer confirmed"]}
                    )
                }
            )
            if o.seq == 10
            else o
            for o in d.routing.operations
        ]
        svc.store.save_draft(
            d.model_copy(update={"routing": d.routing.model_copy(update={"operations": ops_conf})})
        )
        orig_redraft = svc.redraft_draft

        def moved_op_redraft(draft):
            nd = orig_redraft(draft)
            new_ops = [
                o.model_copy(update={"setup_min": o.setup_min + 25.0}) if o.seq == 10 else o
                for o in nd.routing.operations
            ]
            return nd.model_copy(update={"routing": nd.routing.model_copy(update={"operations": new_ops})})

        svc.redraft_draft = moved_op_redraft
        api = ShopApi(svc)
        reviewer = Identity(user="rev_only", roles=frozenset({REVIEWER}), mode="proxy")
        with pytest.raises(HTTPException) as exc_info:
            api.redraft(did, reviewer)
        assert exc_info.value.status_code == 403

        approver = Identity(user="appr_user", roles=frozenset({REVIEWER, APPROVER}), mode="proxy")
        api.redraft(did, approver)
        redraft_row = [a for a in svc.store.audit_trail(did) if a["action"] == "redraft"][-1]
        assert redraft_row["new"]["actor_roles"] == ["approver", "reviewer"]

        # Unknown WC history rows appear in rows and used_total
        svc.history_path.parent.mkdir(parents=True, exist_ok=True)
        svc.history_path.write_text('{"work_center_id":"RETIRED-WC","source":"actual","date":"2026-01-02"}\n')
        th = api.time_history()
        unk = next(w for w in th["work_centers"] if w["work_center_id"] == "RETIRED-WC")
        assert unk["unknown"] is True and unk["rows"] == 1
        assert th["used"] == 1 and th["unknown_rows"] == 1
