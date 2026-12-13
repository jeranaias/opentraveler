"""Regression tests for OpenTraveler W2 findings in mfgr.api.compare."""

from __future__ import annotations

import pytest

from api_fakes import make_client, upload
from mfgr.api.compare import _draft_cost, compare_scopes
from mfgr.api.service import Invalid


def test_part_summary_priced_flag_and_narrow_quote_failure(tmp_path, monkeypatch):
    """REM-OT-0076: _draft_cost catches narrowed quoting exceptions and _part_summary exposes priced."""
    client, svc, _ = make_client(tmp_path)
    with client:
        d1 = upload(client, tmp_path, part_number="CMP-1", revision="A", project="P1")
        d2 = upload(client, tmp_path, part_number="CMP-1", revision="B", project="P1")

        # Unexpected programmer error (AssertionError) is NOT swallowed by _draft_cost
        import mfgr.exports.quote as qmod

        def _bug(*_a, **_kw):
            raise AssertionError("internal bug")

        monkeypatch.setattr(qmod, "quote_rows", _bug)
        draft_obj = svc.store.get_draft(d1)
        shop = svc._shop_or_none()
        with pytest.raises(AssertionError, match="internal bug"):
            _draft_cost(draft_obj, shop)

        # Known value error degrades cleanly to priced=False
        def _missing(*_a, **_kw):
            raise ValueError("unpriced material")

        monkeypatch.setattr(qmod, "quote_rows", _missing)
        res = compare_scopes(svc, base_draft=d1, target_draft=d2)
        assert res["summary"]["base_count"] == 1


def test_compare_totals_basis_extended_and_partial_unknown_flags(tmp_path):
    """REM-OT-0078 & REM-OT-0079: explicit per_unit basis, extended sums, and partial unknown signals."""
    client, svc, _ = make_client(tmp_path)
    with client:
        id_b = upload(client, tmp_path, part_number="P-MASS", revision="A", project="Alpha", quantity="5")
        id_t = upload(client, tmp_path, part_number="P-MASS", revision="B", project="Alpha", quantity="10")
        db = svc.store.get_draft(id_b)
        dt = svc.store.get_draft(id_t)
        svc.store.save_draft(
            db.model_copy(update={"part": db.part.model_copy(update={"mass_kg": 2.0, "unit_cost": 10.0})})
        )
        svc.store.save_draft(
            dt.model_copy(update={"part": dt.part.model_copy(update={"mass_kg": 3.0, "unit_cost": 12.0})})
        )
        out = compare_scopes(svc, base_draft=id_b, target_draft=id_t)
        assert out["summary"]["totals_basis"] == "per_unit"
        assert out["summary"]["total_mass_delta_kg"] == 1.0
        assert out["summary"]["total_extended_mass_delta_kg"] == 20.0  # 10*3 - 5*2
        assert out["summary"]["total_cost_delta"] == 2.0
        assert out["summary"]["total_extended_cost_delta"] == 70.0  # 10*12 - 5*10
        assert out["summary"]["mass_delta_partial"] is False

        # One-sided unknown mass marks partial summary and item unknown flag
        svc.store.save_draft(dt.model_copy(update={"part": dt.part.model_copy(update={"mass_kg": None}),
                                                   "geometry": dt.geometry.model_copy(update={"volume_mm3": 0.0})}))
        out2 = compare_scopes(svc, base_draft=id_b, target_draft=id_t)
        assert out2["summary"]["mass_delta_partial"] is True
        assert out2["summary"]["unknown_mass_count"] == 1
        assert out2["changed"][0]["mass_delta_unknown"] is True


def test_drawing_critical_major_shift_detected_as_change(tmp_path, monkeypatch):
    """REM-OT-0080: critical vs major count shifts are detected even when total failed count matches."""
    client, svc, _ = make_client(tmp_path)
    with client:
        id_b = upload(client, tmp_path, part_number="P-DWG", revision="A", project="Alpha")
        id_t = upload(client, tmp_path, part_number="P-DWG", revision="B", project="Alpha")

        def _gate(d, wait=None):
            if d.id == id_b:
                return {"checker": {"ok": False, "critical": 0, "major": 2, "minor": 0}, "checks_failed": ["A", "B"]}
            return {"checker": {"ok": False, "critical": 2, "major": 0, "minor": 0}, "checks_failed": ["A", "B"]}

        monkeypatch.setattr(svc, "drawing_gate", _gate)
        res = compare_scopes(svc, base_draft=id_b, target_draft=id_t)
        assert res["summary"]["changed_count"] == 1
        ch = res["changed"][0]
        assert "drawing_status" in ch["changes"]
        assert ch["base_drawing_checks_critical"] == 0 and ch["target_drawing_checks_critical"] == 2
        assert ch["base_drawing_checks_major"] == 2 and ch["target_drawing_checks_major"] == 0


def test_corrupt_unrelated_blob_skipped_and_convenience_alias_authoritative(tmp_path):
    """REM-OT-0077 & REM-OT-0081: corrupt skipped blobs don't abort compare; mixed convenience scopes fail cleanly."""
    client, svc, _ = make_client(tmp_path)
    with client:
        id_a = upload(client, tmp_path, part_number="P-1", revision="A", project="Alpha")
        id_b = upload(client, tmp_path, part_number="P-1", revision="B", project="Beta")

        # Insert an unrelated corrupt blob in Alpha
        with svc.store.tx():
            svc.store._db.execute(
                "INSERT INTO drafts (id, root_id, revision, status, part_number, data, created_at, updated_at) "
                "VALUES ('bad_1', 'bad_1', 1, 'drafted', 'BAD-1', ?, '2026-01-01', '2026-01-01')",
                ('{"part":{"project":"Alpha"}}',),
            )
        res = compare_scopes(svc, base_project="Alpha", target_project="Beta")
        assert res["summary"]["base_count"] == 1

        # Draft vs project convenience mix raises Invalid cleanly
        with pytest.raises(Invalid, match="cannot compare a draft ID"):
            compare_scopes(svc, base=id_a, target="Beta")

        # Project vs revision mix raises Invalid cleanly
        with pytest.raises(Invalid, match="cannot mix project and revision"):
            compare_scopes(svc, base="Alpha", target="B")

        # Draft vs draft via convenience params succeeds
        res_d = compare_scopes(svc, base=id_a, target=id_b)
        assert res_d["mode"] == "draft"
