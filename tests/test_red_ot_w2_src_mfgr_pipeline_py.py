"""Regression tests for OpenTraveler W2 findings in mfgr.pipeline."""

from __future__ import annotations

from pathlib import Path
import pytest

from mfgr import pipeline
from mfgr.model import Drawing, PartInput
from mfgr.routing.shop import demo_shop


def _shop():
    return demo_shop()


def test_geometry_consumable_narrows_fallback_exceptions(tmp_path):
    """REM-OT-1466: buy/consumable recovers from ValueError/OSError, not programming TypeError bugs."""
    step = tmp_path / "part.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")
    p = PartInput(part_number="CON-1", revision="A", description="Sealant", make_buy="consumable", step_path=str(step))

    st_val_err = pipeline.Stages(
        analyze=lambda _s, _o: (_ for _ in ()).throw(ValueError("STEP has no solid")),
        shop=_shop,
    )
    geo = pipeline._geometry(p, tmp_path / "o1", st_val_err, _shop())
    assert geo.warnings and "consumable item" in geo.warnings[0]

    st_bug = pipeline.Stages(
        analyze=lambda _s, _o: (_ for _ in ()).throw(TypeError("unexpected internal bug")),
        shop=_shop,
    )
    with pytest.raises(pipeline.PipelineError) as exc_info:
        pipeline._geometry(p, tmp_path / "o2", st_bug, _shop())
    assert isinstance(exc_info.value.cause, TypeError)


def test_consumable_run_and_redraw_apply_drawing_inputs(tmp_path, monkeypatch):
    """REM-OT-1467: consumable _finish and redraw pass sanitized drawing_inputs to draft_consumable_drawing."""
    import mfgr.drawing as dwg_mod

    seen = []

    def fake_consumable_drawing(part, geo, plan, out_dir, sheet_size, notes, opts):
        seen.append({"notes": list(notes), "step_path": part.step_path, "drawing_pdf": part.drawing_pdf})
        return Drawing(
            part_number=part.part_number,
            revision=part.revision,
            views=["spec"],
            dimensions=[],
            svg_path=str(Path(out_dir) / "c.svg"),
            pdf_path="",
            dxf_path="",
        )

    monkeypatch.setattr(dwg_mod, "draft_consumable_drawing", fake_consumable_drawing)

    step = tmp_path / "tube.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")
    part = PartInput(
        part_number="CON-2",
        revision="A",
        description="Loctite 243",
        make_buy="consumable",
        step_path=str(step),
        cad_controlled=True,
        notes=["Original Note"],
    )
    st = pipeline.Stages(
        analyze=lambda _s, _o: pipeline._envelope_unknown(part, "no 3D model"),
        shop=_shop,
    )
    out = tmp_path / "run_out"
    d = pipeline.run(part, out, stages=st, shop=_shop())
    assert len(seen) == 1
    assert "Original Note" in seen[0]["notes"]
    assert any("3D CAD MASTER AUTHORITY" in n for n in seen[0]["notes"])
    pipeline.redraw(d, out, stages=st)
    assert len(seen) == 2
    assert "Original Note" in seen[1]["notes"]
    assert any("3D CAD MASTER AUTHORITY" in n for n in seen[1]["notes"])


def test_load_stage_typed_errors_and_service_compatibility(tmp_path):
    """REM-OT-1468: load_stage validates stage names, missing files, corrupt JSON, and non-object JSON."""
    with pytest.raises(pipeline.UnknownStageError) as exc_u:
        pipeline.load_stage(tmp_path, "nonexistent")
    assert isinstance(exc_u.value, pipeline.PipelineError) and isinstance(exc_u.value, KeyError)

    with pytest.raises(pipeline.StageMissingError) as exc_m:
        pipeline.load_stage(tmp_path, "routing")
    assert isinstance(exc_m.value, pipeline.PipelineError) and isinstance(exc_m.value, FileNotFoundError)

    (tmp_path / "routing.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(pipeline.StageCorruptError) as exc_c1:
        pipeline.load_stage(tmp_path, "routing")
    assert isinstance(exc_c1.value, pipeline.PipelineError) and isinstance(exc_c1.value, ValueError)

    (tmp_path / "routing.json").write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(pipeline.StageCorruptError) as exc_c2:
        pipeline.load_stage(tmp_path, "routing")
    assert "expected JSON object" in str(exc_c2.value)
