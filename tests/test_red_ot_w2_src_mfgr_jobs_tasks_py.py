"""Regression tests for OpenTraveler W2 findings in mfgr.jobs.tasks."""

from __future__ import annotations

import logging

from api_fakes import STEP_BYTES
from mfgr.jobs import tasks
from mfgr.model import Draft, DraftStatus, Drawing, InspectionPlan, PartGeometry, PartInput, Routing


def test_patch_drawing_tracks_patched_only_on_success_and_logs(monkeypatch, caplog):
    """REM-OT-1440: _patch_drawing only sets _patched after import succeeds and logs on ImportError."""
    monkeypatch.setattr(tasks, "_patched", [False])
    orig_import = __import__

    def fail_drawing_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "mfgr.drawing" or "draft" in (fromlist or ()):
            raise ImportError("missing drawing pkg")
        return orig_import(name, globals, locals, fromlist, level)

    with caplog.at_level(logging.WARNING, logger="mfgr.jobs.tasks"):
        monkeypatch.setattr("builtins.__import__", fail_drawing_import)
        tasks._patch_drawing()
    assert tasks._patched[0] is False
    assert any("unavailable" in rec.message for rec in caplog.records)


def test_hook_requires_non_prod_and_survives_malformed_marker(tmp_path, monkeypatch):
    """REM-OT-1441: _hook ignores MFGR_TEST_HOOKS=1 in prod env and safely parses empty/unknown markers."""
    p_valid = tmp_path / "h.step"
    p_valid.write_bytes(STEP_BYTES.replace(b"HEADER;", b"HEADER;\n/* MFGR_TEST_HOOK=crash:sectioning */"))
    monkeypatch.setenv("MFGR_TEST_HOOKS", "1")
    monkeypatch.setenv("MFGR_ENV", "production")
    assert tasks._hook(str(p_valid)) is None

    monkeypatch.delenv("MFGR_ENV", raising=False)
    p_empty = tmp_path / "empty.step"
    p_empty.write_bytes(STEP_BYTES + b"\nMFGR_TEST_HOOK=")
    assert tasks._hook(str(p_empty)) is None

    p_bad_act = tmp_path / "bad_act.step"
    p_bad_act.write_bytes(STEP_BYTES + b"\n/* MFGR_TEST_HOOK=exec_shell:routing */")
    assert tasks._hook(str(p_bad_act)) is None


def test_analyze_faceted_binds_signature_keywords(tmp_path, monkeypatch):
    """REM-OT-1442: _analyze_faceted inspects signature and binds named parameters cleanly."""
    from mfgr.geometry import _analyze as an
    from mfgr.geometry import _occ

    called = {}

    class _FakeLoaded:
        shape = object()

    monkeypatch.setattr(an, "load_step", lambda _p: _FakeLoaded())
    monkeypatch.setattr(an, "count_solids", lambda _s: 1)
    monkeypatch.setattr(an, "bbox", lambda _s: ([0.0, 0.0, 0.0], [10.0, 10.0, 10.0]))
    monkeypatch.setattr(_occ, "face_list", lambda _s: [1, 2])

    def spy_faceted(step_path, out_dir, shape, lo, hi, n_solids, n_faces, warnings, write_glb):
        called.update({"step_path": step_path, "n_faces": n_faces, "write_glb": write_glb})
        return PartGeometry.model_construct()

    monkeypatch.setattr(an, "_faceted", spy_faceted)
    tasks._analyze_faceted(str(tmp_path / "x.step"), str(tmp_path))
    assert called == {"step_path": str(tmp_path / "x.step"), "n_faces": 2, "write_glb": True}


def test_gate_skips_not_required_and_assets_handles_missing_dir(tmp_path, monkeypatch):
    """REM-OT-1443, REM-OT-1444, REM-OT-1445: gate handles required=False; assets handles missing assets_dir; redraft passes part."""
    from mfgr import pipeline

    buy_part = PartInput(part_number="BUY-1", revision="A", description="Bolt", make_buy="buy", step_path="")
    d_buy = Draft(
        id="d_buy",
        part=buy_part,
        geometry=pipeline._envelope_unknown(buy_part, "test"),
        routing=Routing(part_number="BUY-1", revision="A", operations=[]),
        inspection=InspectionPlan(part_number="BUY-1", revision="A", characteristics=[]),
        drawing=Drawing(
            part_number="BUY-1",
            revision="A",
            views=[],
            dimensions=[],
            svg_path="",
            pdf_path="",
            dxf_path="",
            required=False,
        ),
        status=DraftStatus.drafted,
    )
    import mfgr.api.service as svc_mod

    monkeypatch.setattr(svc_mod, "lint_drawing", lambda _d: (_ for _ in ()).throw(AssertionError("should not lint")))
    res = tasks.gate({"draft": d_buy.model_dump_json()}, lambda _s: None)
    assert res["gate"]["not_required"] is True and res["gate"]["checker"]["ok"] is True

    res_assets = tasks.assets({"draft": d_buy.model_dump_json(), "out_dir": str(tmp_path)}, lambda _s: None)
    assert res_assets == {"assets": {}}

    seen_part = []
    import mfgr.pipeline as pl_mod

    monkeypatch.setattr(tasks, "worker_stages", lambda shop, hist, p, part=None: seen_part.append(part) or pl_mod.DEFAULT_STAGES)
    monkeypatch.setattr(pl_mod, "redraft", lambda d, od, st, shop=None: d)
    tasks.redraft({"draft": d_buy.model_dump_json(), "out_dir": str(tmp_path)}, lambda _s: None)
    assert len(seen_part) == 1 and seen_part[0].part_number == "BUY-1"
