"""Regression tests for Wave 2 draft.py Pass 3 findings."""

from __future__ import annotations

from unittest.mock import patch

import numpy as np

from mfgr.drawing import draft
from mfgr.drawing.annotate import Ann, Builder, Orientation, Val
from mfgr.drawing.views import View
from mfgr.model import (BBox, Characteristic, Confidence, Datum, Drawing, Feature, FeatureKind, InspectionPlan,
                        PartGeometry, PartInput, SamplingRule, StockKind, Vec3)


def _geo(*, features=None) -> PartGeometry:
    return PartGeometry(
        source_file="p3.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=100.0, y=60.0, z=10.0)),
        volume_mm3=60000.0,
        surface_area_mm2=15200.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(100.0, 60.0, 10.0),
        removed_volume_mm3=0.0,
        features=list(features or []),
    )


def _view(name: str = "front") -> View:
    return View(name, np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
                bbox=(0.0, 0.0, 100.0, 10.0))


def test_panel_with_end_view_cleans_stale_artifacts_and_handles_none_paths(tmp_path):
    """REM-OT-0737/0735/0743: None paths skipped and stale dxf/stamped files removed on alt promotion."""
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    svg0 = out_dir / "P1_A.svg"
    dxf0 = out_dir / "P1_A.dxf"
    dxf0_stamp = out_dir / "P1_A.draft.dxf"
    svg0.write_text("<svg/>", encoding="utf-8")
    dxf0.write_text("OLD_DXF", encoding="utf-8")
    dxf0_stamp.write_text("OLD_STAMP_DXF", encoding="utf-8")

    dr = Drawing.model_construct(
        part_number="P1", revision="A", sheet="A3", views=["front", "top"],
        dimensions=[], svg_path=str(svg0), pdf_path=None, dxf_path=str(dxf0),
        checks={}, confidence=Confidence(score=0.5, ready=False),
    )

    def _fake_draft(part, step, geo, plan, tmp_out, *_args, **_kw):
        alt_svg = f"{tmp_out}/P1_A.svg"
        with open(alt_svg, "w", encoding="utf-8") as fh:
            fh.write("<svg>ALT</svg>")
        # Notice alt intentionally produces NO pdf and NO dxf (stale dxf0/dxf0_stamp must be removed!)
        return Drawing.model_construct(
            part_number="P1", revision="A", sheet="A3", views=["front", "top", "right"],
            dimensions=[], svg_path=alt_svg, pdf_path=None, dxf_path=None,
            checks={}, confidence=Confidence(score=1.0, ready=True),
        )

    scores = iter([250, 0])
    with patch.object(draft, "_layout_score", side_effect=lambda *_a: next(scores)), \
         patch.object(draft, "_draft_drawing", side_effect=_fake_draft):
        res = draft._panel_with_end_view_if_better(
            dr,
            (PartInput(part_number="P1", revision="A"), "", _geo(),
             InspectionPlan(part_number="P1", revision="A", characteristics=[]), str(out_dir)),
        )
    assert res.views == ["front", "top", "right"]
    assert svg0.read_text(encoding="utf-8") == "<svg>ALT</svg>"
    assert not dxf0.exists() and not dxf0_stamp.exists()


def test_draft_drawing_parses_json_ply_schedule_and_full_string_note_dedup(tmp_path):
    """REM-OT-0744/0740/0742/0746: JSON ply_schedule parsed to list and full normalized note dedupe used."""
    chamf = Feature(id="F001", kind=FeatureKind.chamfer, face_ids=[1], params={"angle": 45.0})
    geo = _geo(features=[chamf])
    # All 23 section letters used as datums to test non-reuse / explicit reason (REM-OT-0742)
    datums = [Datum(letter=ch, kind="plane", source="engineer") for ch in "ABCDEFGHJKLMNPRSTUVWXYZ"]
    plan = InspectionPlan(part_number="CMP-1", revision="A", datums=datums, characteristics=[])
    part = PartInput(
        part_number="CMP-1",
        revision="A",
        ply_schedule='[{"ply": 1, "material": "Carbon", "angle_deg": 0}]',
        cure_cycle="2h at 120C ramped 2C/min — stage 2 hold 60min",
    )
    # Existing note shares exact first 24 chars of cure_cycle but differs at the end -> MUST NOT dedupe
    notes = ["CURE: 2h at 120C ramped 2C/min — stage 1 only"]
    vf = _view("front")
    vt = _view("top")
    vr = _view("right")
    vi = _view("iso")
    vf.visible = [[(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0), (0.0, 0.0)]]

    captured = {}

    def _spy_render(*args, **kwargs):
        captured["notes"] = args[4]
        captured["render_opts"] = kwargs.get("render_opts") or {}
        captured["b"] = args[3]
        raise RuntimeError("stop after prep")

    def _spy_build(self):
        self.anns.append(Ann("D_neg", "linear", "front", [[Val(-1.0)]], omittable=True))
        self.anns.append(Ann("D_tail", "linear", "front", [[Val(5.0)]], omittable=True))

    with patch.object(draft, "_project_source_views",
                      return_value=(None, {"front": vf, "top": vt, "right": vr, "iso": vi}, "brep", None,
                                    Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "prismatic"))), \
         patch.object(draft, "_extra_views", return_value=[]), \
         patch.object(draft, "plan_section", return_value=(None, None, "front", (0.0, 0.0), (1.0, 0.0))), \
         patch.object(draft, "sheet_candidates", return_value=["A3"]), \
         patch.object(Builder, "build", _spy_build), \
         patch.object(draft, "_render", side_effect=_spy_render):
        try:
            draft._draft_drawing(part, "", geo, plan, str(tmp_path), notes=notes, family="composite_shell")
        except RuntimeError:
            pass
        assert isinstance(captured["render_opts"]["ply_schedule"], list)
        assert any(a.id == "D_neg" for a in captured["b"].anns)

        # Free-text ply_schedule lets cure_summary_note run full-string dedup (non-prefix)
        part_txt = PartInput(
            part_number="CMP-1",
            revision="A",
            ply_schedule="[0/90]s Carbon laminate — panel B",
            cure_cycle="2h at 120C ramped 2C/min — stage 2 hold 60min",
        )
        try:
            draft._draft_drawing(part_txt, "", geo, plan, str(tmp_path), notes=notes, family="composite_shell")
        except RuntimeError:
            pass
    assert any("STAGE 2 HOLD 60MIN" in txt.upper() for txt, _ann in captured["notes"])


def test_angle_rows_skips_excluded_ids_without_redundant_filter():
    """REM-OT-0745: _angle_rows respects skip_ids cleanly."""
    vf = _view("front")
    b = Builder(_geo(), {"front": vf}, Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "prismatic"))
    b.angle_dims.append(("top", 0.0, 0.0, 0.0, 45.0, 10.0, ("F001",)))
    c1 = Characteristic(
        id="C001", description="Hole angle 45", nominal=45.0, plus=0.5, minus=0.5, unit="deg",
        kind="angle", feature_id="F001", gauge="protractor", sampling=SamplingRule(kind="first_last"),
        confidence=Confidence(score=0.95, ready=True),
    )
    c2 = Characteristic(
        id="C002", description="Hole angle 45 dup", nominal=45.0, plus=0.5, minus=0.5, unit="deg",
        kind="angle", feature_id="F001", gauge="protractor", sampling=SamplingRule(kind="first_last"),
        confidence=Confidence(score=0.95, ready=True),
    )
    placed = draft._angle_rows(b, [c1, c2], skip_ids={"C001"})
    assert placed == [c2]
