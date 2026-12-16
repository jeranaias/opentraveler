"""Regression tests for Wave 2 draft.py Pass 1 findings."""

from __future__ import annotations

import logging
from unittest.mock import patch

import numpy as np
import pytest

from mfgr.drawing import draft
from mfgr.drawing.annotate import Builder, Orientation
from mfgr.drawing.sheet import Sheet
from mfgr.drawing.titleblock import frame_rect, title_rect
from mfgr.drawing.views import View
from mfgr.model import BBox, InspectionPlan, PartGeometry, PartInput, StockKind, Vec3


def _geo() -> PartGeometry:
    return PartGeometry(
        source_file="part.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=50.0, y=30.0, z=10.0)),
        volume_mm3=15000.0,
        surface_area_mm2=4600.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(50.0, 30.0, 10.0),
        removed_volume_mm3=0.0,
        features=[],
    )


def test_fmt_tol_val_preserves_nonzero_micro_tolerances():
    """REM-OT-0721: Tiny positive tolerances never collapse to '0'."""
    assert draft._fmt_tol_val(0.0) == "0"
    assert draft._fmt_tol_val(1e-5) == "0.00001"
    assert draft._fmt_tol_val(1e-8) == "1.00e-08"
    assert draft._fmt_tol_val(0.1) == "0.10"


def test_linear_bands_and_resolve_drafting_validate_shapes(caplog):
    """REM-OT-0722: Invalid linear specs reject early in _resolve_drafting or warn cleanly."""
    with pytest.raises(ValueError, match="Unsupported drafting linear"):
        draft._resolve_drafting({"drafting": {"units": "mm", "linear": True}})

    with caplog.at_level(logging.WARNING, logger="mfgr.drawing.draft"):
        out = draft._linear_bands_text([(10, "bad"), {"up_to_mm": 30, "plus_minus": 0.15}, True], "mm")
    assert "0-30 ±0.15 mm" in out
    assert any("skipping" in r.message for r in caplog.records)


def test_angular_text_supports_aliases_stepped_bands_and_warns_on_unknown(caplog):
    """REM-OT-0723: _angular_text handles stepped/dict aliases and logs unrecognized shapes."""
    assert draft._angular_text([{"tol": 0.25}]) == "±0.25°"
    stepped = draft._angular_text([{"up_to_mm": 10, "plus": 1.0}, {"up_to_mm": 50, "tolerance": 0.5}])
    assert stepped == "0-10 ±1.00°, 10-50 ±0.50°"

    with caplog.at_level(logging.WARNING, logger="mfgr.drawing.draft"):
        fallback = draft._angular_text({"unexpected": "shape"})
    assert fallback == "±0.5°"
    assert any("unrecognized angular tolerance" in r.message for r in caplog.records)


def test_project_source_views_records_hlr_fallback_warning():
    """REM-OT-0720: HLR exception records HLR_FAILED_MESH_FALLBACK warning in geo.warnings."""
    geo = _geo()
    part = PartInput(part_number="DR-1", revision="A")
    v = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
             bbox=(0.0, 0.0, 50.0, 10.0))
    dummy_views = {"front": v, "top": v, "right": v, "iso": v}
    with patch.object(draft, "_load_shape", side_effect=RuntimeError("brep corrupt")), \
         patch("mfgr.geometry._sources.mesh_from_geo", return_value=object()), \
         patch("mfgr.drawing.meshviews.project_mesh_views", return_value=dummy_views):
        _, views, kind, _, _ = draft._project_source_views(
            part, "bad.step", geo, ".", orient=Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "prismatic")
        )
    assert kind == "mesh"
    assert any(w.startswith("HLR_FAILED_MESH_FALLBACK: RuntimeError: brep corrupt") for w in geo.warnings)


def test_add_detail_handles_exhausted_letters_and_empty_datum_letter(caplog):
    """REM-OT-0724/0725: Exhausted letters skip cleanly without StopIteration."""
    geo = _geo()
    vf = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
              bbox=(0.0, 0.0, 50.0, 10.0))
    b = Builder(geo, {"front": vf}, Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "prismatic"))
    b.groove_geom = (1.0, 3.0, 2.0, 4.0)
    notes = [f"Datum {ch} =" for ch in "ABCDEFGHJKLMNPRSTUVWXYZ"] + ["Datum  ="]
    views = {"front": vf}
    names = ["front"]
    with caplog.at_level(logging.WARNING, logger="mfgr.drawing.draft"):
        draft._add_detail(views, names, b, notes, None)
    assert "detail" not in views
    assert any("letters exhausted" in r for r in b.reasons)

    # _add_fill_detail returns None when letters are exhausted
    assert draft._add_fill_detail({"front": vf}, ["front"], notes, None, ("front", 10.0, 5.0, 4.0), 1.0) is None


def test_fill_with_detail_captures_render_exception_diagnostics(monkeypatch):
    """REM-OT-0732: _fill_with_detail records failure repr in est when candidate render raises."""
    geo = _geo()
    vf = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
              bbox=(0.0, 0.0, 50.0, 10.0))
    sh = Sheet(420.0, 297.0, "A3")
    best = draft.Attempt(1.0)
    best.sheet = sh
    plan = InspectionPlan(part_number="FD-1", revision="A", datums=[], characteristics=[])
    est: dict[str, float] = {}
    waivers: list[str] = []

    monkeypatch.setattr("mfgr.drawing_lint.read_svg", lambda _t: object())
    monkeypatch.setattr("mfgr.drawing_lint.rules.sheet_fill", lambda _sm: 0.30)
    monkeypatch.setattr(draft, "svg_text", lambda _s: "<svg/>")
    monkeypatch.setattr(draft, "_densest_spot", lambda *_a: ("front", 10.0, 5.0, 4.0))
    monkeypatch.setattr(draft, "_render", lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("bad scale")))

    out_best, *_ = draft._fill_with_detail(
        PartInput(part_number="FD-1", revision="A"), best, "A3", {"front": vf},
        Builder(geo, {"front": vf}, Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "prismatic")),
        [], {}, ["front"], lambda *_a: [], [], plan, None, est, waivers,
    )
    assert out_best is best
    assert any(v == -4.0 for v in est.values())
    assert any("detail errors:" in w and "ValueError" in w for w in waivers)


def test_place_removed_validates_env_and_guards_zero_width_right_view():
    """REM-OT-0726: _place_removed rejects incomplete env and skips beside when right view omitted."""
    vf = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
              bbox=(0.0, 0.0, 50.0, 10.0))
    vs = View("sec1", np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]),
              bbox=(0.0, 0.0, 10.0, 10.0))
    sh = Sheet(420.0, 297.0, "A3")
    at = draft.Attempt(1.0)
    at.sheet = sh
    with pytest.raises(KeyError):
        draft._place_removed({"front": vf, "sec1": vs}, ["sec1"], {"front": (20.0, 80.0, 70.0, 90.0)},
                             frame_rect(sh), title_rect(sh), 1.0, at)

    env = {"front": (20.0, 80.0, 70.0, 90.0), "right": (70.0, 80.0, 70.0, 80.0)}
    draft._place_removed({"front": vf, "sec1": vs}, ["sec1"], env, frame_rect(sh), title_rect(sh), 1.0, at)
    assert vs.oy < 80.0  # placed below front, never beside omitted zero-width right view
