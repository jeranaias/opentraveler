"""Regression tests for OT-W1-API-PROJECTS-PY (REM-OT-0112)."""

from __future__ import annotations

import gc
import json

from mfgr.api.carbon import CarbonConfig
from mfgr.api.projects import _cache_key, projects_overview
from mfgr.api.service import Service
from mfgr.api.store import Store, now
from mfgr.assembly.model import AsmItem, AssemblyDraft, Bom
from mfgr.assembly.service import AssemblyService
from mfgr.model import PartInput

from api_fakes import STEP_BYTES, fake_stages, passing_checker


def _make_svc(root):
    store = Store(root / "db.sqlite3")
    svc = Service(
        store=store,
        data_dir=root / "data",
        stages=fake_stages(),
        carbon=CarbonConfig(backend="mock"),
        drawing_checker=passing_checker,
        use_pool=False,
    )
    asm_svc = AssemblyService(store=store, data_dir=root / "data", shop_fn=svc._shop_or_none)
    return svc, asm_svc


def _seed_part(svc: Service, draft_id: str, part_number: str, project: str) -> None:
    step = svc.upload_path(draft_id, f"{part_number}.step")
    step.write_bytes(STEP_BYTES)
    svc.run_submission(
        draft_id,
        PartInput(part_number=part_number, revision="A", description="Plate", project=project, step_path=str(step)),
        "alice",
    )


def test_projects_cache_invalidates_on_submissions_jobs_assemblies_and_gate_cache(tmp_path):
    """REM-OT-0112: dashboard cache key must change on in-place table updates."""
    svc, asm_svc = _make_svc(tmp_path / "one")
    _seed_part(svc, "d-prj-1", "PRJ-1", "Apollo")
    svc.store.add_submission("sub-1", "plate.step", {"project": "Apollo", "part_number": "PRJ-1"})
    job_id = svc.store.add_job("d-prj-1", "mock", "alice")

    bom = Bom(
        root="ASM-APOLLO",
        items={"ASM-APOLLO": AsmItem(part_number="ASM-APOLLO", revision="A", kind="assembly")},
        lines=[],
    )
    asm = AssemblyDraft(
        id="asm-1",
        root="ASM-APOLLO",
        project="Apollo",
        revision="A",
        ebom=bom,
        mbom=bom,
    )
    t0 = now()
    with svc.store.tx():
        svc.store._db.execute(
            "INSERT INTO assemblies (id, root, status, data, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?)",
            ("asm-1", "ASM-APOLLO", "drafted", asm.model_dump_json(), t0, t0),
        )

    ov1 = projects_overview(svc, asm_svc, project="Apollo")
    assert ov1["selected"]["assemblies"]["total"] == 1
    assert ov1["selected"]["assemblies"]["released"] == 0
    k1 = _cache_key(svc)

    # 1. Update submission state without changing COUNT(*)
    svc.store.set_submission("sub-1", "failed", error="bad step")
    k2 = _cache_key(svc)
    assert k2 != k1

    # 2. Update job state without changing COUNT(*)
    svc.store.set_job(job_id, "failed", error="oops")
    k3 = _cache_key(svc)
    assert k3 != k2

    # 3. Direct SQLite mutation to assemblies (same row count, no kv bump) invalidates cache
    asm_rel = asm.model_copy(update={"status": "released"})
    with svc.store.tx():
        svc.store._db.execute(
            "UPDATE assemblies SET status=?, data=?, updated_at=? WHERE id=?",
            ("released", asm_rel.model_dump_json(), now() + "z", "asm-1"),
        )
    k4 = _cache_key(svc)
    assert k4 != k3
    ov4 = projects_overview(svc, asm_svc, project="Apollo")
    assert ov4["selected"]["assemblies"]["released"] == 1

    # 4. gate_cache mutation invalidates cache key even with identical row count
    with svc.store.tx():
        svc.store._db.execute(
            "INSERT OR REPLACE INTO gate_cache (key, result, at) VALUES (?,?,?)",
            ("gk-1", json.dumps({"ok": True, "critical": 0, "major": 0, "minor": 0}), now()),
        )
    k5 = _cache_key(svc)
    assert k5 != k4
    with svc.store.tx():
        svc.store._db.execute(
            "INSERT OR REPLACE INTO gate_cache (key, result, at) VALUES (?,?,?)",
            ("gk-1", json.dumps({"ok": False, "critical": 2, "major": 1, "minor": 0}), now() + "z"),
        )
    k6 = _cache_key(svc)
    assert k6 != k5


def test_projects_cache_weakref_avoids_store_id_reuse_collision(tmp_path):
    """REM-OT-0112: _Cache keys by weakref so recycled Python object ids never leak across Stores."""
    svc1, asm1 = _make_svc(tmp_path / "s1")
    _seed_part(svc1, "d-1", "P1", "Alpha")
    assert [p["name"] for p in projects_overview(svc1, asm1)["projects"]] == ["Alpha"]

    svc1.store.close()
    del asm1
    del svc1
    gc.collect()

    svc2, asm2 = _make_svc(tmp_path / "s2")
    assert projects_overview(svc2, asm2)["projects"] == []
