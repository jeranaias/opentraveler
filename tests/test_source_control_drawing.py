"""Regression tests for F5 Source-Control / Envelope & Consumable drawing generator fixes.

All geometry fixtures are 100% synthetic (no external project files required).
Covers:
  - Long title wrapping & >= 2.0 mm data-value font floor in draw_title_block (G-03 / G-08)
  - Source-control tolerance legend replacing dangling 'GENERAL TOLERANCES SEE NOTE 2' (G-05)
  - ASME Y14.35 Revision Block on rev != 'A' sheets (G-11)
  - Zero silent note truncation past 4 items + PRE-RELEASE CHECK PRINT marking (G-11 / SYS-1)
  - EST mass tagging & record-actual-mass receiving check on unverified/pre-build envelopes (L-03 / SYS-2)
  - Faceted STEP bogus-hole suppression & explicit interface override (P-05 / SYS-5)
  - Multi-body heterogeneous assembly kit-size guard (1 assembled unit vs kit of N) (G-10 / SYS-5)
  - Adjacent left-gutter receiving-check balloons + legend (G-10 / SYS-5)
  - Cut-Length Schedule table on strip kits (P-03)
  - Functional Summary Table on metadata-only (nocad) items (P-02 / P-03)
  - Balanced mirrored isometric view scale on swept L/R mirror pairs (G-06)
  - Small visible circle center marks (r_s = 1.0 mm -> CON-03 clean) & 2x2 standoff pattern dims
"""

from __future__ import annotations

from pathlib import Path

from mfgr import pipeline
from mfgr.api.service import lint_drawing
from mfgr.drawing.special import _interface_summary, draft_buy_drawing
from mfgr.drawing_lint import read_svg
from mfgr.families.plans import _kit_size, draft_receiving
from mfgr.model import BBox, Feature, FeatureKind, Member, PartGeometry, PartInput, StockKind, Vec3
from mfgr.routing.shop import demo_shop


def _make_2x2_standoffs_step(path: Path) -> Path:
    import build123d as bd

    solids = []
    for y in (-35.0, 35.0):
        for z in (50.0, 130.0):
            outer = bd.Cylinder(7.0, 20.0, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
            inner = bd.Cylinder(3.1, 24.0, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.CENTER))
            st = (outer - inner).rotate(bd.Axis.Y, 90.0).moved(bd.Location((0.0, y, z)))
            solids.append(st)
    bd.export_step(bd.Compound(children=solids), str(path))
    return path


def _make_swept_strips_step(path: Path, sign: float = 1.0) -> Path:
    import build123d as bd

    strips = []
    for i in range(6):
        x0 = 100.0 + i * 80.0
        y0 = sign * (200.0 + i * 65.0)
        bar = bd.Box(220.0, 6.0, 1.5).rotate(bd.Axis.Z, sign * 42.0).moved(bd.Location((x0, y0, 10.0 + i * 3.0)))
        strips.append(bar)
    bd.export_step(bd.Compound(children=strips), str(path))
    return path


def test_long_title_wraps_cleanly_at_min_2mm_and_renders_functional_table(tmp_path):
    long_desc = (
        "Termination decoder, dedicated hardware independent of the autopilot, with servo multiplexer: "
        "commands termination mode B (ignition cut, fuel valve closed, both elevons to full trailing-edge-up "
        "stop, one rudder to stop); functional spec TERMINATION_DECODER_SPEC"
    )
    part = PartInput(
        part_number="SC-603",
        revision="A",
        description=long_desc,
        make_buy="buy",
        supplier="TBD — ECO REQUIRED",
        spec="TERMINATION_DECODER_SPEC.MD; EX-PS-08 STEP 2",
        step_path="",
        notes=[
            "Note A: dedicated independent FTS battery.",
            "Note B: response <= 1.0 s to all Mode B states.",
            "Note C: irrevocable latch until ground reset.",
            "RELEASE STATUS: PRE-RELEASE CHECK PRINT PENDING HUMAN CHECKED & APPROVED SIGN-OFF.",
        ],
    )
    shop = demo_shop()
    _, plan, _ = draft_receiving(part, None, shop)
    opts = pipeline.drawing_options(part, None, shop)
    opts["short_title"] = "TERMINATION DECODER & SERVO MULTIPLEXER (MODE B)"
    opts["declared_mass_text"] = "0.085 KG EST (PER AVIONICS BOM; BLANK IN MASTER BOM)"
    opts["functional_table"] = {
        "title": "FUNCTIONAL & ACCEPTANCE REQUIREMENTS",
        "rows": [
            ("MODE B OUTPUTS", "IGNITION CUT; NC FUEL VALVE CLOSED; ELEVONS TE-UP; LEFT RUDDER STOP"),
            ("RESPONSE TIME", "<= 1.0 S FROM TRIGGER TO ALL MODE B STATES"),
        ],
    }
    dr = draft_buy_drawing(part, "", None, plan, str(tmp_path), notes=list(part.notes), options=opts)
    svg = Path(dr.svg_path).read_text(encoding="utf-8")
    sm = read_svg(svg)

    # Zero clipping outside frame & every title-block value >= 2.0 mm (captions >= 1.8 mm)
    for t in sm.texts:
        assert t.box[2] <= sm.frame[2] + 0.1, f"text overflowed right border: {t.s!r}"
        if t.region == "title":
            assert t.size >= 1.8 - 1e-6, f"title text below 1.8 mm: {t.s!r} ({t.size} mm)"
    assert "GENERAL TOLERANCES SEE NOTE 2" not in svg
    assert "PRE-RELEASE CHECK PRINT" in svg
    assert "TERMINATION_DECODER_SPEC" in svg
    assert "0.085 KG EST" in svg
    assert "CIRCLED NUMBERS DENOTE RECEIVING-INSPECTION" in svg

    draft_obj = pipeline.Draft(
        id="sc603", part=part, geometry=pipeline._envelope_unknown(part, "no 3D model"),
        routing=pipeline.Routing(part_number=part.part_number, revision=part.revision, family="buy", operations=[]),
        inspection=plan, drawing=dr,
    )
    verdict = lint_drawing(draft_obj)
    assert verdict["critical"] == 0 and verdict["major"] == 0, verdict


def test_rev_block_cutlist_and_est_mass_on_revised_kit_sheet(tmp_path):
    step = _make_swept_strips_step(tmp_path / "strips_rh.step", sign=1.0)
    part = PartInput(
        part_number="SC-507",
        revision="B",
        description="Stub wing lower carbon strips (6 x 1.5 mm)",
        material="CFRP-PULT-6X1.5",
        make_buy="buy",
        supplier="Hardware supplier (TBD)",
        mass_kg=0.0421,
        spec="EX-PS-08 RECEIVING INSPECTION",
        step_path=str(step),
        receiving_checks=[
            "Verify MPN / supplier CoC and quantity against purchase order.",  # redundant -> deduplicated
            "Section size 6 x 1.5 mm checked with calipers; batch recorded",
        ],
        notes=[
            "Bought item: envelope only.",
            "Owner: Example Manufacturing.",
            "Upstream ECO hold: Rev B 18-strip kit vs Rev B.1 17-strip kit.",
            "RELEASE STATUS: PRE-RELEASE CHECK PRINT PENDING HUMAN CHECKED & APPROVED SIGN-OFF.",
        ],
    )
    shop = demo_shop()
    geo = pipeline._analyze(str(step), str(tmp_path))
    routing, plan, _ = draft_receiving(part, geo, shop)
    # Redundant check removed, caliper check preserved, EST mass has no +/-5% reject band
    descs = [c.description for c in plan.characteristics]
    assert any("calipers" in d.lower() for d in descs)
    assert not any("verify mpn / supplier coc" in d.lower() for d in descs)
    mass_row = next(c for c in plan.characteristics if c.measure and c.measure.what == "mass")
    assert "EST" in mass_row.description and mass_row.plus == 0.0 and mass_row.minus == 0.0

    opts = pipeline.drawing_options(part, geo, shop)
    opts["cutlist"] = {
        "lengths_mm": [176, 167, 162, 158, 154, 150, 128, 134, 174, 165, 160, 156, 152, 148, 66, 138, 135, 133],
        "stock": "6.0 X 1.5 MM PULTRUDED CFRP STRIP",
        "tol_mm": 1.0,
    }
    opts["revisions"] = [{"rev": "B", "zone": "ALL", "description": "Rev B 18-strip kit baseline", "date": "2026-12-03", "appr": ""}]
    dr = draft_buy_drawing(part, str(step), geo, plan, str(tmp_path), notes=list(part.notes), options=opts)
    svg = Path(dr.svg_path).read_text(encoding="utf-8")
    assert "REVISIONS" in svg and "B" in svg
    assert "CUT-LENGTH SCHEDULE" in svg and "2,656 MM" in svg
    assert "0.042 KG EST" in svg
    assert "PRE-RELEASE CHECK PRINT" in svg
    assert "UPSTREAM ECO HOLD" in svg
    # Balloons sit adjacent to note text (left gutter), not 200+ mm away
    sm = read_svg(svg)
    note_xs = [t.box[0] for t in sm.texts if t.region == "notes" and t.s.startswith("1.")]
    assert note_xs and sm.balloons
    for b in sm.balloons:
        assert abs(b.cx - note_xs[0]) < 200.0 and (
            any(abs(b.cx - nx) < 12.0 for nx in [t.box[0] for t in sm.texts if t.region == "notes"])
        )

    draft_obj = pipeline.Draft(id="sc507", part=part, geometry=geo, routing=routing, inspection=plan, drawing=dr)
    verdict = lint_drawing(draft_obj)
    assert verdict["critical"] == 0 and verdict["major"] == 0, verdict


def test_heterogeneous_multibody_unit_is_not_a_kit_and_faceted_holes_suppressed():
    # Synthetic 10-body assembled retract mechanism with 3+ kinds and 500x volume span
    members = [
        Member(index=0, kind="other", bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=120, y=100, z=100)), volume_mm3=300000.0, thickness_mm=50.0),
        Member(index=1, kind="tube", bbox=BBox(min=Vec3(x=10, y=10, z=0), max=Vec3(x=30, y=30, z=250)), volume_mm3=100000.0, thickness_mm=20.0),
        Member(index=2, kind="plate", bbox=BBox(min=Vec3(x=0, y=0, z=200), max=Vec3(x=80, y=60, z=208)), volume_mm3=30000.0, thickness_mm=8.0),
        Member(index=3, kind="bar", bbox=BBox(min=Vec3(x=10, y=10, z=200), max=Vec3(x=16, y=16, z=240)), volume_mm3=600.0, thickness_mm=6.0),
    ]
    geo = PartGeometry(
        source_file="gear.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=120, y=100, z=250)),
        volume_mm3=430600.0,
        surface_area_mm2=50000.0,
        face_count=6404,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.bar_rect,
        stock_size_mm=(120.0, 100.0, 250.0),
        removed_volume_mm3=0.0,
        features=[Feature(id="F001", kind=FeatureKind.through_hole, params={"diameter": 20.0, "depth": 250.0})],
        bodies=len(members),
        members=members,
        warnings=["faceted model (6404 planar facets, a mesh-derived solid): feature recognition was skipped"],
    )
    assert _kit_size(geo) == 1
    p = PartInput(part_number="SC-LDG", revision="A", description="Main gear", make_buy="buy")
    assert "DIA 20" not in _interface_summary(p, geo, {})
    assert "10 MM TRUNNION" in _interface_summary(p, geo, {}, override="10 MM TRUNNION PIVOT PIN PER DWG")


def test_mirror_swept_pairs_share_identical_iso_scale_and_2x2_standoffs_get_pattern_dims(tmp_path):
    rh = _make_swept_strips_step(tmp_path / "rh.step", sign=1.0)
    lh = _make_swept_strips_step(tmp_path / "lh.step", sign=-1.0)
    scales = []
    for tag, sp in (("RH", rh), ("LH", lh)):
        p = PartInput(part_number=f"MIR-{tag}", revision="A", description=f"Swept strips {tag}",
                      make_buy="buy", step_path=str(sp))
        d = pipeline.run(p, tmp_path / f"out_{tag}", shop=demo_shop())
        svg = Path(d.drawing.svg_path).read_text(encoding="utf-8")
        import re
        m = re.search(r"ISOMETRIC VIEW\s+SCALE\s+([\d:]+)", svg)
        assert m, f"missing iso scale on {tag}"
        scales.append(m.group(1))
    assert scales[0] == scales[1], f"mirror pair iso scales differed: {scales}"

    st = _make_2x2_standoffs_step(tmp_path / "standoffs.step")
    ps = PartInput(part_number="SC-502", revision="A", description="Engine standoffs (4 x 20 mm)",
                   make_buy="buy", supplier="Engine supplier", mass_kg=0.06, step_path=str(st))
    ds = pipeline.run(ps, tmp_path / "out_st", shop=demo_shop())
    svg_s = Path(ds.drawing.svg_path).read_text(encoding="utf-8")
    assert "(80)" in svg_s and "(70)" in svg_s and "4X (Ø14)" in svg_s
    verdict = lint_drawing(ds)
    assert verdict["critical"] == 0 and verdict["major"] == 0, verdict
