"""Regression tests for OT-W1-API-COMPARE-PY (REM-OT-0075, REM-OT-0074)."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from mfgr.api.auth import REVIEWER, Identity
from mfgr.api.carbon import CarbonConfig
from mfgr.api.compare import compare_scopes
from mfgr.api.service import Invalid, Service
from mfgr.api.store import Store
from mfgr.model import PartInput

from api_fakes import STEP_BYTES, fake_stages, passing_checker


class _ScopedIdentity(Identity):
    allowed_projects: frozenset[str] | None = None


def _seed_part(svc: Service, draft_id: str, part_number: str, rev: str, project: str) -> None:
    step = svc.upload_path(draft_id, f"{part_number}.step")
    step.write_bytes(STEP_BYTES)
    part = PartInput(
        part_number=part_number,
        revision=rev,
        description=f"{part_number} rev {rev}",
        project=project,
        material="6061-T6",
        quantity=10,
        step_path=str(step),
    )
    svc.run_submission(draft_id, part, "alice")


def test_compare_enforces_identity_role_project_acl_and_mismatch(tmp_path):
    """REM-OT-0074: compare_scopes validates caller role, project ACLs, and project scope."""
    svc = Service(
        store=Store(tmp_path / "db.sqlite3"),
        data_dir=tmp_path / "data",
        stages=fake_stages(),
        carbon=CarbonConfig(backend="mock"),
        drawing_checker=passing_checker,
        use_pool=False,
    )
    _seed_part(svc, "d-a1", "PN-A", "A", "ProjA")
    _seed_part(svc, "d-a2", "PN-A", "B", "ProjA")
    _seed_part(svc, "d-b1", "PN-B", "A", "ProjB")

    no_role = Identity(user="viewer", roles=frozenset(), mode="proxy")
    with pytest.raises(HTTPException) as exc_role:
        compare_scopes(svc, project="ProjA", base_rev="A", target_rev="B", identity=no_role)
    assert exc_role.value.status_code == 403

    scoped = _ScopedIdentity(user="rev", roles=frozenset({REVIEWER}), mode="proxy")
    scoped.projects = ("ProjA",)  # type: ignore[attr-defined]
    res_ok = compare_scopes(svc, project="ProjA", base_rev="A", target_rev="B", identity=scoped)
    assert res_ok["mode"] == "revision"

    with pytest.raises(HTTPException) as exc_proj:
        compare_scopes(svc, base_project="ProjA", target_project="ProjB", identity=scoped)
    assert exc_proj.value.status_code == 403

    with pytest.raises(HTTPException) as exc_draft:
        compare_scopes(svc, base_draft="d-a1", target_draft="d-b1", identity=scoped)
    assert exc_draft.value.status_code == 403

    with pytest.raises(Invalid):
        compare_scopes(svc, project="ProjA", base_draft="d-a1", target_draft="d-b1")


def test_compare_pushes_sql_filters_and_avoids_n_plus_one_get_draft(tmp_path, monkeypatch):
    """REM-OT-0075: compare queries push project/rev filters to SQL and batch-load rows."""
    svc = Service(
        store=Store(tmp_path / "db.sqlite3"),
        data_dir=tmp_path / "data",
        stages=fake_stages(),
        carbon=CarbonConfig(backend="mock"),
        drawing_checker=passing_checker,
        use_pool=False,
    )
    _seed_part(svc, "pa-1", "P-100", "A", "Alpha")
    _seed_part(svc, "pa-2", "P-100", "B", "Alpha")
    for i in range(6):
        _seed_part(svc, f"pb-{i}", f"B-{i}", "A", "Beta")

    get_calls: list[str] = []
    orig_get = svc.store.get_draft

    def spy_get(draft_id: str):
        get_calls.append(draft_id)
        return orig_get(draft_id)

    monkeypatch.setattr(svc.store, "get_draft", spy_get)

    sql_seen: list[str] = []
    orig_q = svc.store._q

    def spy_q(sql: str, params=()):
        sql_seen.append(sql)
        return orig_q(sql, params)

    monkeypatch.setattr(svc.store, "_q", spy_q)

    res = compare_scopes(svc, project="Alpha", base_rev="A", target_rev="B")
    assert len(res["changed"]) == 1 and res["changed"][0]["part_number"] == "P-100"
    assert get_calls == []
    assert any("json_extract" in s and "WHERE" in s for s in sql_seen)
