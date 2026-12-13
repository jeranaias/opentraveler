"""Wave 2 regression tests for ``mfgr.api.service`` pass 1 (OT-W2-API-SERVICE-PY-P1)."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import pytest

from mfgr.api.service import Conflict, Invalid, Service, question_covers, question_field, sanitize_path_value
from mfgr.api.store import Store
from mfgr.model import DraftStatus
from tests.api_fakes import STEP_BYTES, fake_stages


def _make_svc(tmp_path: Path, **kw) -> Service:
    return Service(
        store=Store(tmp_path / "db.sqlite3"),
        data_dir=tmp_path / "data",
        stages=fake_stages(),
        use_pool=False,
        **kw,
    )


def test_rem_ot_0130_sanitize_path_value_allowlists_http_https_only():
    assert sanitize_path_value("https://cad.example.com/models/part.step") == "https://cad.example.com/models/part.step"
    assert sanitize_path_value("file:///C:/Users/alice/secret/bracket.step") == "bracket.step"
    assert sanitize_path_value("s3://private-bucket/host/dir/cut.dxf") == "cut.dxf"
    assert sanitize_path_value("http://host/C:/Users/bob/leak.step") == "leak.step"


def test_rem_ot_0134_question_field_and_covers_cached():
    question_field.cache_clear()
    question_covers.cache_clear()
    assert question_field("What is the build orientation?") == "orientation"
    assert question_field("What is the build orientation?") == "orientation"
    assert question_field.cache_info().hits >= 1
    assert question_covers("Material not specified", "Material unknown; add to shop") is True
    assert question_covers("Material not specified", "Material unknown; add to shop") is True
    assert question_covers.cache_info().hits >= 1


def test_rem_ot_0142_upload_path_rejects_traversal(tmp_path: Path):
    svc = _make_svc(tmp_path)
    for bad in ("", "..", "../escape", "sub/nested", "sub\\nested", "bad.id"):
        with pytest.raises(Invalid):
            svc.upload_path(bad, "part.step")
    ok = svc.upload_path("sub123", "../part.step")
    assert ok.parent.name == "sub123" and ok.name == "part.step"


def test_rem_ot_0132_startup_recovers_releasing_drafts_transactionally(tmp_path: Path):
    svc = _make_svc(tmp_path)
    step = tmp_path / "p.step"
    step.write_bytes(STEP_BYTES)
    from mfgr.model import PartInput

    svc.store.add_submission("sub-rel", "p.step", {})
    svc.run_submission("sub-rel", PartInput(part_number="REL-1", step_path=str(step)), "eng")
    d = svc.store.get_draft("sub-rel")
    svc.store.save_draft(d.model_copy(update={"status": DraftStatus.releasing}))

    svc.startup()
    recovered = svc.store.get_draft("sub-rel")
    assert recovered.status == DraftStatus.failed
    actions = [r["action"] for r in svc.store.audit_trail("sub-rel")]
    assert "release_failed" in actions


def test_rem_ot_0135_run_submission_logs_traceback_tail_on_failure(tmp_path: Path, caplog):
    def boom(*_a, **_kw):
        raise RuntimeError("broken step geometry")

    svc = Service(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data", stages=fake_stages(analyze=boom), use_pool=False)
    from mfgr.model import PartInput

    svc.store.add_submission("sub-err", "p.step", {})
    with caplog.at_level(logging.ERROR):
        svc.run_submission("sub-err", PartInput(part_number="ERR-1", step_path="p.step"), "eng")
    sub = svc.store.get_submission("sub-err")
    assert sub["state"] == "failed"
    assert "PipelineError: geometry stage failed: broken step geometry" in sub["error"]
    assert "pipeline.py" in sub["error"]
    assert "drafting failed for submission sub-err" in caplog.text


def test_rem_ot_0137_approve_rejects_withdrawn_draft_after_re_read(tmp_path: Path):
    svc = _make_svc(tmp_path)
    step = tmp_path / "w.step"
    step.write_bytes(STEP_BYTES)
    from mfgr.model import PartInput

    svc.store.add_submission("sub-w", "w.step", {})
    svc.run_submission("sub-w", PartInput(part_number="WD-1", step_path=str(step)), "eng")
    svc.withdraw("sub-w", "eng", "duplicate upload no longer required")
    with pytest.raises(Conflict, match="withdrawn"):
        svc.approve("sub-w", "approver", [], "checked")


def test_rem_ot_0139_answer_rejects_escaping_cut_dxf_paths(tmp_path: Path):
    svc = _make_svc(tmp_path)
    step = tmp_path / "c.step"
    step.write_bytes(STEP_BYTES)
    from mfgr.model import PartInput

    svc.store.add_submission("sub-c", "c.step", {})
    svc.run_submission("sub-c", PartInput(part_number="CUT-1", step_path=str(step)), "eng")
    for bad in ("/etc/passwd", "C:\\Windows\\system.dxf", "file:///etc/passwd", "../outside.dxf"):
        with pytest.raises(Invalid):
            svc.answer("sub-c", {"cut_dxf_path": bad}, "eng")

    ext = tmp_path / "outside_target.dxf"
    ext.write_text("DXF", encoding="utf-8")
    link = svc.data_dir / "sym_cut.dxf"
    try:
        os.symlink(ext, link)
    except (OSError, NotImplementedError):
        pass
    else:
        with pytest.raises(Invalid):
            svc.answer("sub-c", {"cut_dxf_path": "sym_cut.dxf"}, "eng")


def test_rem_ot_0140_answer_on_released_draft_branches_new_rev_and_refreshes_index(tmp_path: Path):
    called: list[str] = []
    svc = _make_svc(tmp_path, after_draft=[called.append])
    step = tmp_path / "r.step"
    step.write_bytes(STEP_BYTES)
    from mfgr.model import PartInput

    svc.store.add_submission("sub-r", "r.step", {})
    svc.run_submission("sub-r", PartInput(part_number="REV-1", material="6061-T6", quantity=10, step_path=str(step)), "eng")
    d0 = svc.store.get_draft("sub-r")
    svc.store.save_draft(d0.model_copy(update={"status": DraftStatus.released}))

    new_d = svc.answer("sub-r", {"material": "7075-T6"}, "eng")
    assert new_d.id != "sub-r"
    assert new_d.id in called
    assert new_d.id in svc.store.draft_meta("sub-r")["superseded_by"]
