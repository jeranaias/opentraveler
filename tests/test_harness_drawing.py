"""Tests and golden snapshot for ASME Y14.44 wire harness drawings (mfgr.harness).

Refresh the golden after an intended change with:
    MFGR_UPDATE_GOLDEN=1 pytest tests/test_harness_drawing.py
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from mfgr.drawing.export import read_dxf_texts
from mfgr.drawing_lint import read_svg
from mfgr.drawing_lint.rules import largest_view_width_share
from mfgr.harness import (
    ExclusionZone,
    Splice,
    Wire,
    check_harness,
    estimate_mass_kg,
    harness_bom,
    load_harness,
    save_harness,
    write_harness_drawings,
)
from mfgr.harness.example import example_harness
from mfgr.routing.shop import demo_shop

GOLDEN = Path(__file__).parent / "golden" / "harness" / "example_harness.json"
UPDATE = os.environ.get("MFGR_UPDATE_GOLDEN") == "1"


def test_harness_json_roundtrip_and_bom_mass(tmp_path):
    spec = example_harness()
    p = save_harness(spec, tmp_path / "harness.json")
    loaded = load_harness(p)
    assert loaded == spec
    bom = harness_bom(loaded)
    cats = {b.category for b in bom}
    assert {"connector", "backshell", "contact", "seal", "splice", "wire", "protection", "clamp"} <= cats
    assert [b.find for b in bom] == list(range(1, len(bom) + 1))
    mass = estimate_mass_kg(loaded)
    assert 0.05 < mass < 1.0


def test_harness_3_sheet_drawing_outputs_and_golden(tmp_path):
    spec = example_harness()
    res, paths = write_harness_drawings(spec, tmp_path, shop=demo_shop(), date="2026-01-01")

    assert len(res.sheets) == 3
    assert res.sheet_names == ["wiring_diagram", "formboard", "wire_list_bom"]
    assert all(c.ok for c in res.checks), [(c.id, c.findings) for c in res.checks if not c.ok]

    # Formboard obeys the >= 40% sheet width view-scale rule
    assert res.formboard_choice.meets_width_rule
    assert res.formboard_choice.width_share >= 0.40
    sm2 = read_svg(str(paths["svg"][1]))
    assert largest_view_width_share(sm2) >= 0.40

    # Multi-page PDF has 3 pages; every SVG & DXF exists and round-trips key strings
    pdf_data = paths["pdf"].read_bytes()
    assert pdf_data.startswith(b"%PDF")
    assert len(re.findall(rb"/Type\s*/Page\b", pdf_data)) == 3
    for p_svg, p_dxf in zip(paths["svg"], paths["dxf"]):
        assert p_svg.is_file() and p_dxf.is_file()
        assert len(read_dxf_texts(str(p_dxf))) > 20

    # Required ASME Y14.44 content on each sheet
    s1_txt = " ".join(res.summary["sheets"][0]["texts"])
    for tok in ("WIRING DIAGRAM", "CONNECTOR PIN-OUT TABLES", "J1 [KEY A]", "P2 [KEY B]", "P3 [KEY C]",
                "P4 [KEY D]", "SP1", "SHLD SH1", "VBAT_24V", "CAN_H"):
        assert tok in s1_txt, tok

    s2_txt = " ".join(res.summary["sheets"][1]["texts"])
    for tok in ("FORMBOARD ASSEMBLY VIEW", "BR1 SEG: 180 mm", "BR1=265 mm", "BR3: 300 mm", "CL1 (P CLAMP) STA 140",
                "CL5 (GROMMET) STA 390", "OVERALL 560 mm", "KEEP-OUT: DRIVE MOTOR HEAT SINK"):
        assert tok in s2_txt, tok

    s3_txt = " ".join(res.summary["sheets"][2]["texts"])
    for tok in ("WIRE LIST", "HARNESS BILL OF MATERIALS", "W01", "W12", "M22759/32", "M27500-22TG2T14",
                "EX-CON-DT12A", "EX-SPL-16B", "ALL PASS"):
        assert tok in s3_txt, tok

    # Golden comparison
    got = res.summary
    text = json.dumps(got, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    if UPDATE or not GOLDEN.exists():
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(text, encoding="utf-8")
        if not UPDATE:
            pytest.skip(f"wrote new golden {GOLDEN.name}")
        return
    assert json.loads(text) == json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_harness_checks_catch_faults():
    # HAR-02: unknown node & duplicate pin termination & single-wire splice
    bad02 = example_harness().model_copy(deep=True)
    bad02.wires.append(Wire(id="W99", from_ref="J1", from_pin="1", to_ref="NO_SUCH", to_pin="1",
                            gauge_awg=20, color="WH", spec="M22759/32", length_mm=100.0))
    bad02.splices.append(Splice(id="SP_ORPHAN", part_number="EX-SPL-20", splice_type="butt"))
    c02 = {c.id: c for c in check_harness(bad02)}["HAR-02"]
    assert not c02.ok and any("NO_SUCH" in f for f in c02.findings)
    assert any("J1:1" in f for f in c02.findings) and any("SP_ORPHAN" in f for f in c02.findings)

    # HAR-03: duplicate key code on non-mating connectors of the same family
    bad03 = example_harness().model_copy(deep=True)
    bad03.connectors[2].key_code = "B"  # collides with P2 KEY B
    c03 = {c.id: c for c in check_harness(bad03)}["HAR-03"]
    assert not c03.ok and any("share key code 'B'" in f for f in c03.findings)

    # HAR-04: segregated domain separation violation & exclusion zone crossing
    bad04 = example_harness().model_copy(deep=True)
    bad04.bundles[1].branches[0].points_xy = [(0.0, 100.0), (80.0, 115.0), (260.0, 115.0)]  # 5 mm from B1 (< 25 mm)
    bad04.exclusion_zones.append(ExclusionZone(id="EZ_HIT", name="BLOCK", rect_xy=(100.0, 110.0, 200.0, 130.0)))
    c04 = {c.id: c for c in check_harness(bad04)}["HAR-04"]
    assert not c04.ok
    assert any("within" in f for f in c04.findings)
    assert any("intersects exclusion zone EZ_HIT" in f for f in c04.findings)

    # HAR-05: invalid length & missing gauge
    bad05 = example_harness().model_copy(deep=True)
    bad05.wires[0].length_mm = 0.0
    bad05.wires[1].gauge_awg = None
    bad05.wires[1].gauge_mm2 = None
    c05 = {c.id: c for c in check_harness(bad05)}["HAR-05"]
    assert not c05.ok and len(c05.findings) >= 2

    # HAR-06: mass budget mismatch against parent assembly
    c06 = {c.id: c for c in check_harness(example_harness(), parent_mass_budget_kg=2.0, mass_tol_pct=10.0)}["HAR-06"]
    assert not c06.ok and any("differs from assembly budget" in f for f in c06.findings)


def test_harness_checks_catch_pin_overflow_and_plugged_wire():
    """HAR-02 must fail Critical when pin count / pin number exceeds physical cavity_count or wires land on plugged spares."""
    from mfgr.harness import Pin

    # Case 1: pin table / wired pin exceeds cavity_count (e.g. 32 pins in a 20P housing)
    overflow = example_harness().model_copy(deep=True)
    c0 = overflow.connectors[0]
    c0.cavity_count = 4  # smaller than its 12-pin table and wired pins
    res = {c.id: c for c in check_harness(overflow)}["HAR-02"]
    assert not res.ok and res.severity == "critical"
    assert any("exceeding physical cavity_count=4" in f for f in res.findings)
    assert any("exceeds physical cavity_count=4" in f for f in res.findings)

    # Case 2: wire terminated on a pin marked plugged=True
    plugged = example_harness().model_copy(deep=True)
    plugged.connectors[0].pins.append(Pin(pin="13", signal="SPARE_PLUG", plugged=True))
    plugged.connectors[0].cavity_count = 13
    plugged.wires.append(Wire(id="W_PLUG", from_ref=plugged.connectors[0].id, from_pin="13",
                              to_ref="SP1", to_pin="", gauge_awg=22, color="WH", spec="M22759/32", length_mm=100.0))
    res2 = {c.id: c for c in check_harness(plugged)}["HAR-02"]
    assert not res2.ok and any("plugged/spare" in f for f in res2.findings)


def test_harness_f8_generator_guards_and_multisheet_primitives():
    """Verify F8 round-2 generator upgrades: revision desc fallback, Molex gender/MPN check,
    clamp-pitch check, accessories BOM, BOM Find lookup, zero-truncation tables, and callouts."""
    from mfgr.drawing import titleblock as tb
    from mfgr.drawing.sheet import Sheet
    from mfgr.harness import (
        HarnessAccessory,
        bom_find_for_ref,
        bom_table_rows,
        draw_cutting_plane,
        draw_detail_callout,
        full_connector_pinout_rows,
        individual_wire_list_rows,
        normalize_color_code,
        paginate_rows,
    )

    # 1. Revision block accepts both "description" and legacy "desc" keys without blank cells
    sh_rev = Sheet(width=594.0, height=420.0, size_name="A2")
    frame = tb.draw_zoned_border(sh_rev)
    tb.draw_revision_block(
        sh_rev,
        frame=frame,
        revisions=[
            {"rev": "A", "zone": "ALL", "desc": "Initial baseline", "date": "2026-12-01", "appr": ""},
            {"rev": "B", "zone": "ALL", "description": "Updated harness netlist", "date": "2026-12-03", "appr": ""},
        ],
    )
    rev_texts = " ".join(t.s for t in sh_rev.texts() if t.owner == "revblock")
    assert "Initial baseline" in rev_texts
    assert "Updated harness netlist" in rev_texts

    # 2. Molex Micro-Fit 3.0 & Deutsch DTM catalog gender parity checks in HAR-02
    #    (Molex 43025 = receptacle, 43020 = plug; Deutsch DTM04 = receptacle, DTM06 = plug)
    bad_mpn = example_harness().model_copy(deep=True)
    bad_mpn.connectors[0].gender = "plug"
    bad_mpn.connectors[0].mpn = "Molex 43025-0800-GRN"
    c02 = {c.id: c for c in check_harness(bad_mpn)}["HAR-02"]
    assert not c02.ok and any("43025-" in f for f in c02.findings)

    bad_dtm = example_harness().model_copy(deep=True)
    bad_dtm.connectors[0].gender = "plug"
    bad_dtm.connectors[0].mpn = "Deutsch DTM04-12PA"
    c02_dtm = {c.id: c for c in check_harness(bad_dtm)}["HAR-02"]
    assert not c02_dtm.ok
    assert any("DTM04-" in f and "receptacle" in f for f in c02_dtm.findings)
    assert any("wedgelock_pn" in f for f in c02_dtm.findings)

    # 3. Bundle max_clamp_pitch_mm enforcement in HAR-04
    bad_pitch = example_harness().model_copy(deep=True)
    bad_pitch.bundles[0].max_clamp_pitch_mm = 150.0
    bad_pitch.bundles[0].clamps = bad_pitch.bundles[0].clamps[:1]
    c04 = {c.id: c for c in check_harness(bad_pitch)}["HAR-04"]
    assert not c04.ok and any("exceeds max_clamp_pitch_mm=150" in f for f in c04.findings)

    # 4. Accessories roll-up into harness_bom + estimate_mass_kg + exact BOM Find lookup
    spec = example_harness().model_copy(deep=True)
    base_mass = estimate_mass_kg(spec)
    spec.accessories.append(
        HarnessAccessory(
            id="F1", part_number="EX-FUS-20A", description="20A Mini-ATO Fuse",
            spec_or_mpn="Littelfuse 0297020", qty=2.0, unit="ea", category="fuse",
            mass_g=3.0, ref_des="F1, F2",
        )
    )
    bom = harness_bom(spec)
    assert any(b.category == "fuse" and b.part_number == "EX-FUS-20A" and b.qty == 2.0 for b in bom)
    assert estimate_mass_kg(spec) > base_mass
    f_j1 = bom_find_for_ref(bom, "J1")
    f_f1 = bom_find_for_ref(bom, "F1")
    assert f_j1 is not None and bom[f_j1 - 1].ref_des.startswith("J1")
    assert f_f1 is not None and "F1" in bom[f_f1 - 1].ref_des

    # 5. Zero-truncation multisheet helpers (individual wire rows, full pinouts, color norm, BOM pagination, callouts)
    assert normalize_color_code("RD/OG") == "RD-OG"
    assert normalize_color_code("YL") == "YE"
    assert normalize_color_code("BL") == "BU"
    w_rows = individual_wire_list_rows(spec)
    assert len(w_rows) == len(spec.wires)
    p_rows = full_connector_pinout_rows(spec, [c.id for c in spec.connectors], include_mating=True)
    assert len(p_rows) == len(spec.connectors)
    assert all("FULL MAP IN NETLIST JSON" not in r[-1] for r in p_rows)
    b_rows = bom_table_rows(bom)
    assert len(b_rows) == len(bom)
    b_cols = [("F", 12.0, "middle"), ("Q", 14.0, "end"), ("U", 12.0, "middle"), ("PN", 40.0, "start"), ("D", 90.0, "start"), ("M", 50.0, "start")]
    pages = paginate_rows(b_cols, b_rows, [45.0, 45.0])
    assert sum(len(p) for p in pages) == len(bom)

    draw_cutting_plane(sh_rev, 120.0, 200.0, 260.0, label="A")
    draw_detail_callout(sh_rev, 220.0, 220.0, 12.0, "DETAIL D", 260.0, 250.0)
    all_txt = [t.s for t in sh_rev.texts()]
    assert "A" in all_txt and "DETAIL D" in all_txt


def test_harness_f8_round3_bom_hygiene_and_guards():
    """Verify Round 3 generator guards: wedgelock BOM roll-up, contacts_included kit suppression,
    ClampPoint.mpn, fake 43030-0000 & cross-family cavity-plug rejection, redundant 2-wire splice guard,
    OPEN vs SEALED spare pin formatting, and draw_text_with_halo."""
    from mfgr.drawing.sheet import Sheet
    from mfgr.harness import Pin, draw_text_with_halo, full_connector_pinout_rows

    # 1. Wedgelocks, contacts_included, and ClampPoint.mpn roll up cleanly in harness_bom()
    spec = example_harness().model_copy(deep=True)
    spec.connectors[0].mpn = "Deutsch DTM06-12SA"
    spec.connectors[0].gender = "plug"
    spec.connectors[0].wedgelock_pn = "Deutsch WM-12S"
    spec.connectors[1].contacts_included = True
    spec.bundles[1].clamps[1].mpn = "MS35489-14X"
    bom = harness_bom(spec)
    assert any(b.category == "wedgelock" and b.spec_or_mpn == "Deutsch WM-12S" and b.qty == 1.0 for b in bom)
    p2_row = next(b for b in bom if b.ref_des == "P2")
    assert "[CONTACTS INCL.]" in p2_row.description
    # P2's 2 pins should NOT be counted in EX-CNT-16P (only P3 has 3 of EX-CNT-16P)
    cnt16p = next(b for b in bom if b.part_number == "EX-CNT-16P")
    assert cnt16p.qty == 3.0 and "P2" not in cnt16p.ref_des
    grm_row = next(b for b in bom if "CL5" in b.ref_des)
    assert grm_row.spec_or_mpn == "MS35489-14X"

    # 2. Fake cavity plug 43030-0000 and cross-family cavity plug bundling are rejected by HAR-02
    bad_plug = example_harness().model_copy(deep=True)
    bad_plug.connectors[0].pins[-1].seal_pn = "43030-0000"
    bad_plug.connectors[3].family = "MF3-6P"
    bad_plug.connectors[3].pins[-1].seal_pn = "EX-PLG-DT"
    c02 = {c.id: c for c in check_harness(bad_plug)}["HAR-02"]
    assert not c02.ok
    assert any("43030-0000" in f for f in c02.findings)
    assert any("incompatible connector families" in f for f in c02.findings)

    # 3. Redundant 2-wire identical-spec solder_sleeve splice is caught by HAR-02
    bad_sp = example_harness().model_copy(deep=True)
    bad_sp.splices.append(Splice(id="SP_REDUND", part_number="EX-SPL-20", splice_type="solder_sleeve"))
    bad_sp.wires[0].to_ref = "SP_REDUND"
    bad_sp.wires[0].to_pin = ""
    bad_sp.wires.append(
        Wire(id="W01B", from_ref="SP_REDUND", from_pin="", to_ref="P2", to_pin="1",
             domain="PWR_24V", signal="VBAT_24V", gauge_awg=16, color="RD", spec="M22759/32", length_mm=100.0)
    )
    c02_sp = {c.id: c for c in check_harness(bad_sp)}["HAR-02"]
    assert not c02_sp.ok and any("SP_REDUND" in f and "zero branch leg" in f for f in c02_sp.findings)

    # 4. OPEN SPARE PINS vs PLUGGED SPARE PINS (SEALED)
    spec.connectors[1].pins.append(Pin(pin="3", signal="SPARE_OPEN", plugged=True, seal_pn=None))
    spec.connectors[1].cavity_count = 3
    rows = full_connector_pinout_rows(spec, ["J1", "P2"])
    assert "PLUGGED SPARE PINS (SEALED): 11, 12" in rows[0][-1]
    assert "OPEN SPARE PINS: 3" in rows[1][-1]

    # 5. draw_text_with_halo places opaque white polygon behind text
    sh = Sheet(width=200.0, height=200.0, size_name="A4")
    draw_text_with_halo(sh, 100.0, 100.0, "Ø100 REF", border=False)
    assert any(t.s == "Ø100 REF" for t in sh.texts())
    assert any(getattr(p, "fill_rgb", None) == (1.0, 1.0, 1.0) for p in sh.prims)


def test_harness_f8_round4_datasheet_guards_and_bom_export(tmp_path):
    """Verify Round 4 datasheet-backed generator guards in HAR-02 & BOM export in save_harness():
    contact AWG compatibility, non-catalog color suffixes, PCB RF jacks & PCB pin headers,
    TE MiniSeal D-436 CMA splice capacity, 12V relay coil vs 6.6V FTS domain, and include_bom=True."""
    from mfgr.harness import Domain, HarnessAccessory, lookup_contact_awg_spec

    # 1. Contact AWG lookup & catalog description enrichment
    assert lookup_contact_awg_spec("Molex 43030-0007") == (20, 24, "Micro-Fit 3.0 female")
    assert lookup_contact_awg_spec("Molex 43030-0038") == (18, 18, "Micro-Fit 3.0 female")
    assert lookup_contact_awg_spec("Molex 43030-0010") == (26, 30, "Micro-Fit 3.0 female")
    assert lookup_contact_awg_spec("JST SSHL-002T-P0.2") == (26, 30, "JST-GH female")
    assert lookup_contact_awg_spec("Molex 39-00-0079") == (16, 16, "Mini-Fit Jr. female")

    # 2. Wire-gauge-vs-contact mismatch + non-catalog suffix + PCB RF jack + PCB header phantom contacts
    bad = example_harness().model_copy(deep=True)
    # Assign 16 AWG wire to 20-24 AWG Micro-Fit 43030-0007 and append fake -RED suffix
    bad.connectors[0].mpn = "Molex 43025-1200-RED"
    bad.connectors[0].gender = "receptacle"
    bad.connectors[0].pins[0].contact_pn = "Molex 43030-0007"
    bad.wires[0].gauge_awg = 16
    # Assign PCB RF jack 132289-RP on connector 1
    bad.connectors[1].mpn = "Amphenol 132289-RP"
    # Assign PCB header B3B-XH-A with loose crimp contacts on connector 2
    bad.connectors[2].mpn = "JST B3B-XH-A"
    bad.connectors[2].contacts_included = False
    bad.connectors[2].pins[0].contact_pn = "JST SXH-001T-P0.6"
    # Undersized MiniSeal D-436-37 splice on 14 AWG wires (3831 CMA > 2680 CMA max)
    bad.splices[0].mpn = "TE D-436-37"
    bad.splices[0].splice_type = "crimp_seal"
    for w in bad.wires:
        if w.from_ref == bad.splices[0].id or w.to_ref == bad.splices[0].id:
            w.gauge_awg = 14
    # 12 VDC automotive relay on 6.6 V FTS Domain 4
    bad.domains.append(Domain(id="D4", name="Independent FTS Domain 4", nominal_voltage_v=6.6))
    bad.accessories.append(
        HarnessAccessory(
            id="K1", part_number="EX-RLY-K1", description="FTS Relay K1",
            spec_or_mpn="TE V23074-A1001-A403 + VCF4-1000", qty=1.0, category="relay",
        )
    )

    c02 = {c.id: c for c in check_harness(bad)}["HAR-02"]
    assert not c02.ok and c02.severity == "critical"
    assert any("non-catalog color/cap suffix" in f for f in c02.findings)
    assert any("PCB-mount RF female jack" in f for f in c02.findings)
    assert any("solid-pin PCB header" in f for f in c02.findings)
    assert any("incompatible with" in f and "43030-0007" in f for f in c02.findings)
    assert any("D-436-37" in f and "CMA" in f for f in c02.findings)
    assert any("V23074-A1001" in f and "6 VDC" in f for f in c02.findings)

    # 3. save_harness(..., include_bom=True) exports machine-readable bom array while remaining load_harness()-compatible
    spec = example_harness().model_copy(deep=True)
    out_p = save_harness(spec, tmp_path / "netlist_with_bom.json", include_bom=True)
    raw = json.loads(out_p.read_text(encoding="utf-8"))
    assert "bom" in raw and len(raw["bom"]) == len(harness_bom(spec))
    assert load_harness(out_p) == spec



