"""Clean-room tests for hardened Harness, Nest, Scale/Broken-View, and GA checks:
  - HAR-07 (critical): connector terminated conductor count <= pin_count
  - HAR-08 (critical): bulkhead/partition pass-through routing continuity
  - HAR-09 (major): 100% formboard BOM ballooning (connectors, splices, fuses, relays)
  - NST-06 (critical): cross-sheet cut-list bijection (0 missing, 0 duplicates)
  - NST-07 (critical): nested part thickness matches stock thickness
  - NST-08 (major): composite ply warp/grain orientation within tolerance
  - Scale broken-view aspect >= 6:1 and GA strict sheet-border keep-out margins
"""

from __future__ import annotations

from mfgr.assembly.ga import DatumLine, ReferencePoint, example_ga_platform, general_arrangement_sheet
from mfgr.drawing import titleblock as tb
from mfgr.drawing.nest import (
    NestInput,
    NestPart,
    check_nest,
    check_nest_set,
    nest_sheet,
)
from mfgr.drawing.scale import DEFAULT_BREAK_ASPECT, choose_sheet_and_scale
from mfgr.harness.checks import check_harness
from mfgr.harness.drawing import harness_sheets
from mfgr.harness.example import example_harness
from mfgr.harness.model import (
    Bulkhead,
    Bundle,
    BundleBranch,
    Connector,
    HarnessComponent,
    HarnessSpec,
    Wire,
)
from mfgr.routing.shop import demo_shop


def test_har07_catches_connector_pin_overflow():
    # 20-pin connector receiving 32 wires -> HAR-07 critical (catches 32->20P overflow)
    c1 = Connector(id="J1", part_number="EX-CON-20P", cavity_count=20, formboard_xy=(0.0, 0.0))
    c2 = Connector(id="J2", part_number="EX-CON-40P", cavity_count=40, formboard_xy=(200.0, 0.0))
    wires = [
        Wire(id=f"W{i:02d}", from_ref="J1", from_pin=str(i), to_ref="J2", to_pin=str(i),
             gauge_awg=22, color="WH", spec="M22759/32", length_mm=220.0)
        for i in range(1, 33)
    ]
    spec = HarnessSpec(part_number="EX-HAR-OVF", connectors=[c1, c2], wires=wires)
    chk = {c.id: c for c in check_harness(spec)}["HAR-07"]
    assert not chk.ok and chk.severity == "critical"
    assert any("32 terminated conductors" in f and "20-pin" in f for f in chk.findings)

    # Clean harness passes HAR-07
    ok_chk = {c.id: c for c in check_harness(example_harness())}["HAR-07"]
    assert ok_chk.ok


def test_har08_catches_bulkhead_teleport_and_passes_feedthrough_path():
    # Bulkhead BH1 separates 'fwd' and 'aft' bays with named pass-through FT1
    c_fwd = Connector(id="J_FWD", part_number="EX-CON-4A", cavity_count=4, bay="fwd", formboard_xy=(0.0, 0.0))
    c_aft = Connector(id="J_AFT", part_number="EX-CON-4B", cavity_count=4, bay="aft", formboard_xy=(300.0, 0.0))
    bh = Bulkhead(id="BH1", name="Main Bulkhead", from_bay="fwd", to_bay="aft", pass_through_nodes=["FT1"])

    # Teleporting wire W10B jumps directly across BH1 with no feedthrough path
    bad_spec = HarnessSpec(
        part_number="EX-HAR-BH-BAD",
        connectors=[c_fwd, c_aft],
        bulkheads=[bh],
        wires=[Wire(id="W10B", from_ref="J_FWD", from_pin="1", to_ref="J_AFT", to_pin="1",
                    gauge_awg=20, color="RD", spec="M22759/32", length_mm=320.0)],
        bundles=[Bundle(id="B1", branches=[
            BundleBranch(id="BR1", from_node="J_FWD", to_node="J_AFT",
                         points_xy=[(0.0, 0.0), (300.0, 0.0)], wire_ids=["W10B"])
        ])],
    )
    bad08 = {c.id: c for c in check_harness(bad_spec)}["HAR-08"]
    assert not bad08.ok and bad08.severity == "critical"
    assert any("W10B" in f and "BH1" in f for f in bad08.findings)

    # Connected path through named pass-through FT1 passes HAR-08
    good_spec = bad_spec.model_copy(deep=True)
    good_spec.bundles = [Bundle(id="B1", branches=[
        BundleBranch(id="BR1", from_node="J_FWD", to_node="FT1",
                     points_xy=[(0.0, 0.0), (150.0, 0.0)], wire_ids=["W10B"]),
        BundleBranch(id="BR2", from_node="FT1", to_node="J_AFT",
                     points_xy=[(150.0, 0.0), (300.0, 0.0)], wire_ids=["W10B"]),
    ])]
    good08 = {c.id: c for c in check_harness(good_spec)}["HAR-08"]
    assert good08.ok, good08.findings


def test_har09_formboard_balloons_all_connectors_fuses_relays_and_catches_missing():
    spec = example_harness().model_copy(deep=True)
    spec.components.extend([
        HarnessComponent(id="F1", name="Main Bus Fuse 30A", part_number="EX-FUS-30A",
                         category="fuse", formboard_xy=(180.0, 140.0)),
        HarnessComponent(id="K1", name="Master Power Relay", part_number="EX-RLY-24V",
                         category="relay", formboard_xy=(260.0, 140.0)),
    ])
    res = harness_sheets(spec, shop=demo_shop(), date="2026-01-01")
    chk = {c.id: c for c in res.checks}["HAR-09"]
    assert chk.ok, chk.findings

    # Remove the fuse's balloon circle from Sheet 2 -> HAR-09 major catches the unballooned fuse
    s2_tampered = res.sheets[1]
    fuse_find = next(b.find for b in res.bom if b.category == "fuse")
    s2_tampered.prims = [
        p for p in s2_tampered.prims
        if not (getattr(p, "tag", None) and p.tag.get("balloon") == fuse_find)
    ]
    bad09 = {c.id: c for c in check_harness(spec, res.sheets)}["HAR-09"]
    assert not bad09.ok and bad09.severity == "major"
    assert any(f"find {fuse_find}" in f.lower() for f in bad09.findings)


def _rect_part(nid: str, pn: str, x0: float, y0: float, w: float, h: float, **kw) -> NestPart:
    return NestPart(
        nest_id=nid, part_number=pn, revision="A",
        outer=[(x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h), (x0, y0)],
        **kw,
    )


def test_nst06_cross_sheet_bijection_catches_duplicates_and_missing_cuts():
    sh1 = NestInput(
        nest_id="NS-01", material_code="AL-3MM", stock_length_mm=1200, stock_width_mm=600,
        stock_thickness_mm=3.0,
        parts=[_rect_part("G33", "EX-RIB-33", 20, 20, 100, 80), _rect_part("G34", "EX-RIB-34", 150, 20, 100, 80)],
    )
    sh2_dup = NestInput(
        nest_id="NS-02", material_code="AL-3MM", stock_length_mm=1200, stock_width_mm=600,
        stock_thickness_mm=3.0,
        parts=[_rect_part("G33", "EX-RIB-33", 20, 20, 100, 80)],  # duplicate G33, missing G35
    )
    checks_bad = {c.id: c for c in check_nest_set([sh1, sh2_dup], expected_cut_list=["G33", "G34", "G35"])}
    c06 = checks_bad["NST-06"]
    assert not c06.ok and c06.severity == "critical"
    assert any("G33" in f and "duplicate" in f.lower() for f in c06.findings)
    assert any("G35" in f and "missing" in f.lower() for f in c06.findings)

    # Exact 1-to-1 bijection across both sheets passes NST-06
    sh2_ok = sh2_dup.model_copy(update={"parts": [_rect_part("G35", "EX-RIB-35", 20, 20, 100, 80)]})
    checks_ok = {c.id: c for c in check_nest_set([sh1, sh2_ok], expected_cut_list=["G33", "G34", "G35"])}
    assert checks_ok["NST-06"].ok


def test_nst07_thickness_mismatch_and_nst08_composite_warp_angle():
    # 60 mm block nested on 18 mm stock sheet -> NST-07 critical
    bad_thk = NestInput(
        nest_id="NS-MDF", material_code="MDF-18", stock_length_mm=1200, stock_width_mm=600,
        stock_thickness_mm=18.0,
        parts=[_rect_part("P01", "EX-BLK-60", 20, 20, 150, 100, thickness_mm=60.0)],
    )
    c07 = {c.id: c for c in nest_sheet(bad_thk).document.checks}["NST-07"]
    assert not c07.ok and c07.severity == "critical"
    assert any("60 mm" in f and "18 mm" in f for f in c07.findings)

    # Composite ply with warp=45 deg placed at 0 deg -> NST-08 major; placed at 45 or 225 deg -> OK
    bad_warp = NestInput(
        nest_id="NS-PLY", material_code="CF-200", stock_length_mm=1200, stock_width_mm=600,
        stock_thickness_mm=0.25, warp_tol_deg=2.0,
        parts=[_rect_part("PLY1", "EX-SKIN-P1", 20, 20, 200, 120,
                          thickness_mm=0.25, warp_angle_deg=45.0, placed_angle_deg=0.0)],
    )
    c08_bad = {c.id: c for c in nest_sheet(bad_warp).document.checks}["NST-08"]
    assert not c08_bad.ok and c08_bad.severity == "major"
    assert any("45" in f and "0" in f for f in c08_bad.findings)

    ok_warp = bad_warp.model_copy(update={
        "parts": [_rect_part("PLY1", "EX-SKIN-P1", 20, 20, 200, 120,
                             thickness_mm=0.25, warp_angle_deg=45.0, placed_angle_deg=225.0)],
    })
    c08_ok = {c.id: c for c in check_nest(ok_warp, ok_warp.parts, [])}["NST-08"]
    assert c08_ok.ok, c08_ok.findings


def test_scale_broken_aspect_6_to_1_and_ga_strict_border_keepout():
    assert DEFAULT_BREAK_ASPECT == 6.0
    # 720 x 100 beam (aspect 7.2:1 >= 6:1) triggers broken view when unbroken height < 12 mm or width rule fails
    ch = choose_sheet_and_scale(
        {"front": (900.0, 120.0), "right": (60.0, 120.0)},
        layout="three_view", requested_sheet="A3", candidate_sheets=("A3",),
        allow_break=True, min_section_mm=45.0,
    )
    assert ch.broken is not None and ch.meets_width_rule and ch.width_share >= 0.40

    # GA strict border keep-out margins with extreme datum and reference point labels
    d, meshes, shop = example_ga_platform()
    res = general_arrangement_sheet(
        d, meshes, shop=shop, date="2026-01-01",
        datums=[DatumLine("STA 0 FORWARD BULKHEAD", "x", 0.0), DatumLine("GROUND LINE REFERENCE", "z", 0.0)],
        reference_points=[ReferencePoint("AFT_NP_LIMIT", (1380.0, 0.0, 340.0), symbol="target")],
    )
    fx0, fy0, fx1, fy1 = tb.frame_rect(res.sheet)
    for t in res.sheet.texts():
        if t.kind == "title":
            continue
        bb = t.bbox()
        assert bb[0] >= fx0 + 1.0 and bb[2] <= fx1 - 1.0, f"GA text '{t.s}' clipped left/right border: {bb}"
        assert bb[1] >= fy0 + 1.0 and bb[3] <= fy1 - 1.0, f"GA text '{t.s}' clipped top/bottom border: {bb}"
