"""RC-CODE-20 tests: print_spec approval unblock, checker failure counts,
host path sanitization, and server-side drawing waiver persistence."""

from __future__ import annotations

import json
import re

from api_fakes import draft_routing as fake_draft_routing
from api_fakes import fake_stages, make_client, upload
from mfgr.api.service import ANSWER_FIELDS, question_field
from mfgr.families import printing as printing_mod

U = {"X-User": "a.reviewer"}
_HOST_PATH_RE = re.compile(r"([A-Za-z]:[\\/]|/(?:Users|home|tmp|var|opt|mnt|private|c|d)/)")


def _structural_print_routing(part, geo, shop, history=None):
    """Synthetic routing stage delegating print_spec questions to real mfgr.families.printing."""
    base = fake_draft_routing(part, geo, shop, history)
    resolved = printing_mod.resolve(part, geo, shop)
    return base.model_copy(update={
        "family": "printed",
        "print_spec": resolved.spec,
        "questions": list(base.questions) + list(resolved.questions),
    })


def test_question_field_maps_print_spec_and_never_falls_back_to_material():
    assert question_field("Structural printed part: state the build orientation (+Z up)") == "orientation"
    assert question_field("Structural printed part: state the main load direction (X, Y or Z)") == "load_direction"
    assert question_field("Structural printed part: state the design load (N) for proof load") == "design_load_n"
    assert question_field("Specify infill percentage for cover") == "infill_pct"
    assert question_field("Specify layer height in mm") == "layer_height_mm"
    assert question_field("Specify perimeter wall count") == "wall_count"
    assert question_field("Lot quantity not given") == "quantity"
    assert question_field("Material not given: choose an alloy") == "material"
    # Unknown prose must NEVER silently fall back to "material"
    assert question_field("Geometry: check undercut clearance manually") is None
    assert question_field("Some completely unrelated custom prompt") is None
    assert {"orientation", "load_direction", "design_load_n", "infill_pct", "layer_height_mm", "wall_count",
            "cut_dxf_path", "ply_schedule", "cure_cycle", "unit_cost", "currency", "facility",
            "kit_qty", "serialized"} <= ANSWER_FIELDS


def test_print_spec_answers_unblock_structural_printed_part_approval(tmp_path):
    stages = fake_stages(draft_routing=_structural_print_routing)
    client, _svc, _backend = make_client(tmp_path, stages=stages)
    with client:
        # Structural carbon-filled nylon part starts blocked on orientation, load_direction, design_load_n
        did = upload(client, tmp_path, part_number="SYN-BLK-101", material="PA12-CF", quantity="10")
        v0 = client.get(f"/drafts/{did}", headers=U).json()
        qs0 = v0["routing"]["questions"]
        assert len(qs0) == 3, qs0
        assert any("build orientation" in q.lower() for q in qs0)
        assert any("load direction" in q.lower() for q in qs0)
        assert any("design load" in q.lower() for q in qs0)

        # Unknown answer field is rejected clearly with 422 (never silently mapped to material)
        bad = client.post(f"/drafts/{did}/answers", json={"answers": {"bogus_key": "x"}}, headers=U)
        assert bad.status_code == 422

        # Answer structured print_spec fields -> re-drafts and clears all 3 questions cleanly
        r = client.post(
            f"/drafts/{did}/answers",
            json={"answers": {
                "orientation": "+z",
                "load_direction": "x",
                "design_load_n": 350.0,
                "infill_pct": 40.0,
                "layer_height_mm": 0.2,
                "wall_count": 4,
            }},
            headers=U,
        )
        assert r.status_code == 200, r.text
        v1 = r.json()
        assert v1["routing"]["questions"] == [], v1["routing"]["questions"]
        ps = v1["part"]["print_spec"]
        assert ps["orientation"] == "+z"
        assert ps["load_direction"] == "x"
        assert ps["load_n"] == 350.0
        assert ps["infill_pct"] == 40.0
        assert ps["layer_mm"] == 0.2
        assert ps["walls"] == 4

        # Extended part fields are also accepted cleanly
        r_ext = client.post(
            f"/drafts/{did}/answers",
            json={"answers": {
                "facility": "CELL-A",
                "unit_cost": 18.5,
                "currency": "USD",
                "ply_schedule": "0/90/0",
                "cure_cycle": "120C 2h",
                "kit_qty": 2,
                "serialized": True,
                "cut_dxf_path": "syn_blk_101_cut.dxf",
            }},
            headers=U,
        )
        assert r_ext.status_code == 200, r_ext.text

        # Confirm the remaining flagged lines and verify approval succeeds (0 deadlock!)
        assert client.patch(f"/drafts/{did}/routing/operations/20", json={"setup_min": 60}, headers=U).status_code == 200
        assert client.patch(f"/drafts/{did}/inspection/C002", json={"plus": 0.25}, headers=U).status_code == 200
        appr = client.post(f"/drafts/{did}/approve", json={}, headers=U)
        assert appr.status_code == 200, appr.text
        assert appr.json()["status"] == "approved"


def test_drawing_checker_failures_reported_on_list_detail_and_summary(tmp_path):
    failing = {"ok": False, "critical": 0, "major": 1, "minor": 0}
    client, _svc, _backend = make_client(tmp_path, checker=lambda _d: dict(failing))
    with client:
        did = upload(client, tmp_path, part_number="SYN-DWG-201", material="6061-T6", quantity="25")

        detail = client.get(f"/drafts/{did}", headers=U).json()
        assert detail["drawing_checks_critical"] == 0
        assert detail["drawing_checks_major"] == 1
        assert detail["drawing_checks_failed"] >= 1

        listed = client.get("/drafts", headers=U).json()
        row = next(r for r in listed["drafts"] if r["id"] == did)
        assert row["drawing_checks_critical"] == 0
        assert row["drawing_checks_major"] == 1
        assert row["drawing_checks_failed"] >= 1

        # Filter pills work accurately
        only_failed = client.get("/drafts?drawing_failed=true", headers=U).json()
        assert [r["id"] for r in only_failed["drafts"]] == [did]
        only_ok = client.get("/drafts?drawing_failed=false", headers=U).json()
        assert only_ok["drafts"] == []

        summary = client.get("/drafts/summary", headers=U).json()
        assert summary["drawing_checks_failed"] >= 1
        assert summary["drawing_checks_major"] >= 1


def test_serialized_draft_and_audit_sanitize_host_os_paths(tmp_path):
    client, _svc, _backend = make_client(tmp_path)
    with client:
        did = upload(client, tmp_path, part_number="SYN-PATH-301", material="6061-T6", quantity="10")
        detail = client.get(f"/drafts/{did}", headers=U).json()
        listed = client.get("/drafts", headers=U).json()
        audit = client.get(f"/drafts/{did}/audit", headers=U).json()

        for label, payload in (("detail", detail), ("list", listed), ("audit", audit)):
            raw = json.dumps(payload)
            hits = _HOST_PATH_RE.findall(raw)
            assert not hits, f"host path leaked in {label}: {hits} -> {raw[:400]}"
        assert "/" not in detail["part"]["step_path"] and "\\" not in detail["part"]["step_path"]
        assert "/" not in detail["geometry"]["source_file"] and "\\" not in detail["geometry"]["source_file"]


def test_drawing_waiver_requires_20_chars_and_persists_in_approval_and_audit(tmp_path):
    failing = {"ok": False, "critical": 1, "major": 1, "minor": 0}
    client, _svc, _backend = make_client(tmp_path, checker=lambda _d: dict(failing))
    with client:
        did = upload(client, tmp_path, part_number="SYN-WAV-401", material="6061-T6", quantity="10")
        client.patch(f"/drafts/{did}/routing/operations/20", json={"setup_min": 60}, headers=U)
        client.patch(f"/drafts/{did}/inspection/C002", json={"plus": 0.3}, headers=U)

        # Too-short waiver rationale rejected with 422
        r_short = client.post(
            f"/drafts/{did}/approve",
            json={"without_drawing": True, "waiver_reason": "too short"},
            headers=U,
        )
        assert r_short.status_code == 422, r_short.text

        # Substantive rationale (>= 20 chars) persists in approval & audit
        why = "Prototype lot manufactured directly from approved 3D STEP geometry; CMM verified"
        r_ok = client.post(
            f"/drafts/{did}/approve",
            json={"without_drawing": True, "waiver_reason": why},
            headers=U,
        )
        assert r_ok.status_code == 200, r_ok.text
        v = r_ok.json()
        assert v["status"] == "approved"
        assert v["release_without_drawing"] is True
        assert v["drawing_waiver"]["waiver_reason"] == why
        assert v["drawing_waiver"]["waived_by"] == "a.reviewer"
        assert v["drawing_waiver"]["waived_at"]
        assert v["approval"]["waiver_reason"] == why
        assert v["approval"]["waived_by"] == "a.reviewer"
        assert v["approval"]["waived_at"]

        trail = client.get(f"/drafts/{did}/audit", headers=U).json()["audit"]
        w_rows = [row for row in trail if row["action"] == "release_without_drawing"]
        assert len(w_rows) == 1
        assert w_rows[0]["reason"] == why
        assert w_rows[0]["new"]["waiver_reason"] == why
        assert w_rows[0]["new"]["waived_by"] == "a.reviewer"
