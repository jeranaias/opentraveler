"""Regression tests for REM-OT-0717, REM-OT-0718, REM-OT-0719, REM-OT-0733, REM-OT-0741 in draft.py."""

from __future__ import annotations

import hashlib
import json
import os
from types import SimpleNamespace

import numpy as np
import pytest

from mfgr.drawing import draft as draft_mod
from mfgr.drawing.annotate import Ann, Val
from mfgr.drawing.sheet import Sheet
from mfgr.drawing.views import View
from mfgr.drawing_lint import Severity, Violation
from mfgr.model import (
    BBox,
    Characteristic,
    Confidence,
    InspectionPlan,
    PartGeometry,
    PartInput,
    SamplingRule,
    StockKind,
    Vec3,
)


def test_resolve_drafting_metric_defaults_iso_and_rejects_unknown_units():
    """REM-OT-0718: metric defaults to ISO 2768-m (hitting ISO branches) and unknown units raise."""
    mm_cfg = draft_mod._resolve_drafting({"units": "mm"})
    assert mm_cfg is not None
    assert mm_cfg["units"] == "mm"
    assert mm_cfg["standard"] == "ISO 2768-m"
    n1, n2, tb = draft_mod.format_drafting_notes({**mm_cfg, "linear": 0.2})
    assert "ISO 2768-M" in n1 and "GENERAL TOLERANCES PER ISO 2768-M" in n2 and "ISO 2768-M" in tb

    in_cfg = draft_mod._resolve_drafting({"units": "in"})
    assert in_cfg is not None and in_cfg["standard"] == "ASME Y14.5-2018"

    with pytest.raises(ValueError, match="Unsupported drafting units"):
        draft_mod._resolve_drafting({"units": "cm"})


def test_project_source_views_rejects_stale_profile_cache_and_records_sha256(tmp_path, monkeypatch):
    """REM-OT-0719: stale profile_2d.json is ignored when source SHA/type differs; source_sha256 recorded."""
    import ezdxf

    dxf1 = tmp_path / "p1.dxf"
    doc = ezdxf.new("R2010")
    doc.units = ezdxf.units.MM
    doc.modelspace().add_lwpolyline([(0, 0), (40, 0), (40, 20), (0, 20)], close=True)
    doc.saveas(str(dxf1))
    out = tmp_path / "out"
    out.mkdir()
    stale_prof = {
        "source_kind": "dxf",
        "source_name": "old.dxf",
        "thickness_mm": 3.0,
        "thickness_assumed": True,
        "outer_loops": [[(0.0, 0.0), (999.0, 0.0), (999.0, 999.0), (0.0, 999.0)]],
        "inner_loops": [],
        "open_polylines": [],
        "circles": [],
        "source_sha256": "0" * 64,
    }
    (out / "profile_2d.json").write_text(json.dumps(stale_prof), encoding="utf-8")

    geo = PartGeometry(
        source_file="p1.dxf",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=40.0, y=20.0, z=3.0)),
        volume_mm3=2400.0,
        surface_area_mm2=1960.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(40.0, 20.0, 3.0),
        removed_volume_mm3=0.0,
        features=[],
    )
    part = PartInput(part_number="P1", revision="A", description="Plate", material="AL6061-T6",
                     quantity=1, step_path=str(dxf1))
    _, views, kind, _, _ = draft_mod._project_source_views(part, str(dxf1), geo, str(out))
    assert kind == "profile"
    fw, fh = views["front"].size
    tw, th = views["top"].size
    assert abs(fw - 40.0) < 0.5 and abs(fh - 3.0) < 0.5
    assert abs(tw - 40.0) < 0.5 and abs(th - 20.0) < 0.5

    # Refreshed profile_2d.json carries the true SHA-256 of dxf1
    cached = json.loads((out / "profile_2d.json").read_text(encoding="utf-8"))
    expected_sha = hashlib.sha256(dxf1.read_bytes()).hexdigest()
    assert cached["source_sha256"] == expected_sha

    # Subsequent call with matching source_sha256 hits the cache without re-parsing
    monkeypatch.setattr("mfgr.geometry._sources.parse_dxf_profile",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should use cache")))
    _, views_cached, kind_cached, _, _ = draft_mod._project_source_views(part, str(dxf1), geo, str(out))
    assert kind_cached == "profile" and abs(views_cached["top"].size[0] - 40.0) < 0.5

    # Stale profile_2d.json must NOT hijack a non-profile (.stl) source file
    stl = tmp_path / "box.stl"
    stl.write_text("solid s\nendsolid s\n", encoding="utf-8")
    called = {}
    monkeypatch.setattr(
        "mfgr.geometry._sources.mesh_from_geo",
        lambda path, g: called.setdefault("mesh", SimpleNamespace(v=np.zeros((0, 3)), f=np.zeros((0, 3)))),
    )
    monkeypatch.setattr(
        "mfgr.drawing.meshviews.project_mesh_views",
        lambda m, o: {"front": View("front", np.array([1, 0, 0]), np.array([0, 1, 0]), np.array([0, 0, 1]))},
    )
    _, _, kind_stl, _, _ = draft_mod._project_source_views(part, str(stl), geo, str(out))
    assert kind_stl == "mesh" and "mesh" in called


def test_fill_with_detail_passes_render_opts_and_logs_failures(monkeypatch):
    """REM-OT-0717: _fill_with_detail passes render_opts (never invalid sheet_opts kwarg) and logs failures."""
    seen_opts = []
    calls = {"n": 0}

    def fake_render(part, sheet_size, views, b, notes, balloon_no, scale, names,
                    iso_max=0.5, iso_top=False, render_opts=None):
        calls["n"] += 1
        seen_opts.append(render_opts)
        if calls["n"] == 1:
            raise RuntimeError("detail projection failed")
        sh = Sheet(420.0, 297.0, "A3")
        return SimpleNamespace(sheet=sh, scale=scale, problems=[], overlaps=[], fits=[])

    monkeypatch.setattr(draft_mod, "_render", fake_render)
    monkeypatch.setattr(draft_mod, "_densest_spot", lambda views, names, s: ("front", 20.0, 20.0, 8.0))
    monkeypatch.setattr(draft_mod, "_add_fill_detail", lambda views, names, notes, sp, spot, s: views.__setitem__(
        "detail_A", View("detail_A", np.array([1, 0, 0]), np.array([0, 1, 0]), np.array([0, 0, 1]))
    ) or names.append("detail_A") or "detail_A")
    monkeypatch.setattr(draft_mod, "_check_overlaps", lambda sh, fr, tbr: [])
    monkeypatch.setattr(draft_mod, "_check_fits", lambda sh, fr: [])
    monkeypatch.setattr("mfgr.drawing_lint.read_svg", lambda txt: SimpleNamespace())
    fill_vals = iter([0.30, 0.55])
    monkeypatch.setattr("mfgr.drawing_lint.rules.sheet_fill", lambda sm: next(fill_vals))

    v_front = View("front", np.array([1, 0, 0]), np.array([0, 1, 0]), np.array([0, 0, 1]),
                   bbox=(0.0, 0.0, 50.0, 50.0))
    views = {"front": v_front}
    names = ["front"]
    best = SimpleNamespace(sheet=Sheet(420.0, 297.0, "A3"), scale=1.0, problems=[], overlaps=[], fits=[])
    plan = InspectionPlan(part_number="P", revision="A", characteristics=[])
    part = PartInput(part_number="P", revision="A", description="P", material="AL6061-T6", quantity=1)
    b = SimpleNamespace(anns=[])
    est: dict = {}
    waivers: list[str] = []
    lint_calls = iter([
        [Violation("LAY-07", Severity.major, "low fill")],
        [],
    ])
    opts_in = {"tol_note": "SEE NOTE 2", "date": "2026-01-01"}
    out_best, *_ = draft_mod._fill_with_detail(
        part, best, "A3", views, b, [], {}, names,
        lambda at, sz: next(lint_calls), [], plan, None, est, waivers, sheet_opts=opts_in,
    )
    assert calls["n"] >= 2
    assert all(o == opts_in for o in seen_opts)
    assert any(v == -4.0 for k, v in est.items() if k.startswith("fill_detail:"))
    assert out_best is not best and est["fill_detail"] == 0.55


def test_nominal_token_and_rounding_strip_count_prefix_and_threads():
    """REM-OT-0733: '4X Ø6.56' extracts '6.56' (not '4') and threads like 'M4X0.7-6H' return None."""
    assert draft_mod._rendered_nominal_token("4X Ø6.56") == "6.56"
    assert draft_mod._rendered_nominal_token("(4X Ø6.6)") == "6.6"
    assert draft_mod._rendered_nominal_token("2X R3.25") == "3.25"
    assert draft_mod._rendered_nominal_token("│ 4X 12.50 │") == "12.50"
    assert draft_mod._rendered_nominal_token("M4X0.7-6H") is None
    assert draft_mod._rendered_nominal_token("4X M4X0.7-6H") is None

    c = Characteristic(
        id="C001",
        description="Hole dia",
        nominal=6.56,
        plus=0.1,
        minus=0.1,
        unit="mm",
        gauge="caliper",
        sampling=SamplingRule(kind="first_last"),
        confidence=Confidence(score=0.95, ready=True),
    )
    a_ok = Ann("L1", "callout", "front", [[Val(6.564, prefix="4X Ø", chars=[c])]])
    assert draft_mod.decimal_reasons([a_ok], {"L1"}) == []

    # Wrong rendered nominal under a count prefix must still fail rounding check (never grab '4')
    fake_ann = SimpleNamespace(_part=lambda _v: "4X Ø9.99")
    assert not draft_mod._rounds_to_print(fake_ann, Val(4.123, prefix="4X Ø"))
    assert draft_mod._rounds_to_print(a_ok, Val(6.564, prefix="4X Ø"))


def test_dxf_malformed_balloon_range_does_not_abort_roundtrip_check(tmp_path, monkeypatch):
    """REM-OT-0741: a malformed balloon like '5-REF' records a specific reason without crashing DXF/PDF checks."""
    step = tmp_path / "plate.step"
    from build123d import Box, export_step

    export_step(Box(60.0, 40.0, 10.0), str(step))
    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.routing import draft_routing
    from mfgr.routing.shop import demo_shop

    geo = analyze(str(step), str(tmp_path / "geo"), isolate=False)
    part = PartInput(part_number="BAL-1", revision="A", description="Plate", material="AL6061-T6",
                     quantity=1, step_path=str(step))
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()))
    orig_read = draft_mod.read_dxf_texts

    def fake_read(path):
        rows = list(orig_read(path))
        rows.append(("TEXT", "5-REF", (0.0, 0.0), "balloon"))
        return rows

    monkeypatch.setattr(draft_mod, "read_dxf_texts", fake_read)
    seen_meta = {}
    orig_write_pdf = draft_mod.write_pdf

    def spy_write_pdf(sheet, path, title="", metadata=None, watermark=None):
        seen_meta["metadata"] = metadata
        return orig_write_pdf(sheet, path, title=title, metadata=metadata, watermark=watermark)

    monkeypatch.setattr(draft_mod, "write_pdf", spy_write_pdf)
    dwg = draft_mod.draft_drawing(part, str(step), geo, plan, str(tmp_path / "dwg"))
    assert seen_meta.get("metadata", {}).get("source_sha256") == hashlib.sha256(step.read_bytes()).hexdigest()
    assert dwg.checks["outputs_valid"] is True
    assert any("malformed balloon label '5-REF'" in r for r in dwg.confidence.reasons), dwg.confidence.reasons
    assert not any("output re-read failed" in r for r in dwg.confidence.reasons)
    assert os.path.isfile(dwg.pdf_path)
