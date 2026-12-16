"""Regression tests for OT-W1-API-SERVICE-PY (REM-OT-0128, REM-OT-0129, REM-OT-0136, REM-OT-0145, REM-OT-0144)."""

from __future__ import annotations

import hashlib
import logging
import os
import threading

import pytest

from mfgr.api.carbon import CarbonConfig, basic_release
from mfgr.api.service import (
    _MAX_FILES_HASH_MEMO,
    Conflict,
    Service,
    _files_hash_lock,
    _files_hash_memo,
    _single_file_digest,
    drawing_files_hash,
    flags,
)
from mfgr.api.store import Store
from mfgr.model import DraftStatus, PartInput

from api_fakes import STEP_BYTES, FakeBackend, fake_stages, passing_checker


def _make_svc(tmp_path, backend=None, independent_approval=False):
    backend = backend or FakeBackend()
    svc = Service(
        store=Store(tmp_path / "db.sqlite3"),
        data_dir=tmp_path / "data",
        stages=fake_stages(),
        carbon=CarbonConfig(
            backend="http",
            api_url="https://user:secretpass@carbon.internal:8443/api?token=secretquery",
            api_key="crbn_live_secret_token",
        ),
        backend_factory=lambda cfg: backend,
        release_impl=basic_release,
        drawing_checker=passing_checker,
        independent_approval=independent_approval,
        use_pool=False,
    )
    return svc, backend


def _seed_draft(svc: Service, draft_id: str, part_number: str, **part_kw):
    step = svc.upload_path(draft_id, f"{part_number}.step")
    step.write_bytes(STEP_BYTES)
    svc.run_submission(
        draft_id,
        PartInput(part_number=part_number, revision="A", step_path=str(step), **part_kw),
        "creator",
    )
    return svc.store.get_draft(draft_id)


def test_drawing_files_hash_bounded_lru_and_same_stat_content_change(tmp_path):
    """REM-OT-0128/0129: _files_hash_memo is bounded and same-size/same-mtime edits invalidate digest."""
    with _files_hash_lock:
        _files_hash_memo.clear()

    # Large files (>1 MiB) populate _files_hash_memo with strict LRU bound.
    big_chunk = b"X" * (1024 * 1024 + 64)
    for i in range(_MAX_FILES_HASH_MEMO + 30):
        f = tmp_path / f"big_{i}.pdf"
        f.write_bytes(big_chunk + str(i).encode("ascii"))
        _single_file_digest(str(f))
    with _files_hash_lock:
        assert len(_files_hash_memo) <= _MAX_FILES_HASH_MEMO
        _files_hash_memo.clear()

    svc, _ = _make_svc(tmp_path / "svc")
    d = _seed_draft(svc, "d-hash", "H-1", material="6061-T6", quantity=5)
    svg = tmp_path / "svc" / "data" / "drafts" / "d-hash" / "drawing.svg"
    ts_ns = 1_700_000_000_000_000_000
    b1 = b"<svg>CONTENT-A</svg>"
    b2 = b"<svg>CONTENT-B</svg>"
    assert len(b1) == len(b2)
    svg.write_bytes(b1)
    os.utime(svg, ns=(ts_ns, ts_ns))
    h1 = drawing_files_hash(d)

    svg.write_bytes(b2)
    os.utime(svg, ns=(ts_ns, ts_ns))
    h2 = drawing_files_hash(d)
    assert h1 != h2
    assert len(h2) == 64 and hashlib.sha256(b"dummy").hexdigest() != h2


def test_independent_approval_blocks_question_and_drawing_authors_case_insensitively(tmp_path):
    """REM-OT-0136: question_answered and drawing_attached count as authorship and match case-insensitively."""
    svc, _ = _make_svc(tmp_path, independent_approval=True)
    _seed_draft(svc, "d-ind", "IND-1")

    # Answering questions counts as authoring this revision (matched case-insensitively).
    svc.answer("d-ind", {"material": "6061-T6", "quantity": 10}, "Alice")
    # Attaching shop drawing counts as authoring this revision.
    svc.attach_drawing("d-ind", b"%PDF-1.4\n%%EOF\n", "shop.pdf", "Bob")

    d = svc.store.get_draft("d-ind")
    accept = [{"ref": f["ref"], "confirm": True, "reason": "verified"} for f in flags(d) if f["acceptable"]]

    with pytest.raises(Conflict):
        svc.approve("d-ind", "  alice ", accept=accept, reason="self-approve answer")
    with pytest.raises(Conflict):
        svc.approve("d-ind", "BOB", accept=accept, reason="self-approve drawing")

    # Independent third reviewer succeeds.
    approved = svc.approve("d-ind", "Carol", accept=accept, reason="independent peer review")
    assert approved.status == DraftStatus.approved
    assert approved.approved_by == "Carol"


def test_run_release_idempotent_closes_backend_and_redacts_error(tmp_path, caplog):
    """REM-OT-0145/0144: concurrent run_release pushes once, always closes backend, and scrubs secrets."""

    class ClosingSpyBackend(FakeBackend):
        def __init__(self, fail=None):
            super().__init__(fail=fail)
            self.closed = 0

        def close(self):
            self.closed += 1

    backend_ok = ClosingSpyBackend()
    svc, _ = _make_svc(tmp_path / "ok", backend=backend_ok)
    d = _seed_draft(svc, "d-rel", "REL-1", material="6061-T6", quantity=10)
    accept = [{"ref": f["ref"], "confirm": True, "reason": "verified"} for f in flags(d) if f["acceptable"]]
    svc.approve("d-rel", "boss", accept=accept, reason="good")
    job_id = svc.request_release("d-rel", "boss")

    barrier = threading.Barrier(2)

    def _run():
        barrier.wait()
        svc.run_release(job_id)

    t1 = threading.Thread(target=_run)
    t2 = threading.Thread(target=_run)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    # Second concurrent caller must skip once claim_job flips queued -> running.
    assert backend_ok.calls.count("activate") == 1
    assert backend_ok.closed == 1
    assert svc.store.get_draft("d-rel").status == DraftStatus.released

    class ExplodingClosingBackend(ClosingSpyBackend):
        def upsert_part(self, part):
            raise RuntimeError(
                "HTTP error from https://user:secretpass@carbon.internal:8443/api?token=secretquery "
                "using crbn_live_secret_token"
            )

    backend_err = ExplodingClosingBackend()
    svc2, _ = _make_svc(tmp_path / "err", backend=backend_err)
    d2 = _seed_draft(svc2, "d-err", "REL-2", material="6061-T6", quantity=10)
    accept2 = [{"ref": f["ref"], "confirm": True, "reason": "verified"} for f in flags(d2) if f["acceptable"]]
    svc2.approve("d-err", "boss", accept=accept2, reason="good")
    job2 = svc2.request_release("d-err", "boss")

    with caplog.at_level(logging.ERROR):
        svc2.run_release(job2)

    assert backend_err.closed == 1
    job_rec = svc2.store.get_job(job2)
    assert job_rec["state"] == "failed"
    assert job_rec["error"]
    for secret in ("secretpass", "secretquery", "crbn_live_secret_token"):
        assert secret not in job_rec["error"]
