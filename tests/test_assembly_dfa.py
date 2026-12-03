"""Section 3: Design-for-assembly (DFA) report — lists overlaps, blocked paths, no access,
no locator, and parts needing hold/clamp with no fixture; suggests CAD/process fixes
(scribe/engrave line on routed cut file, notch, pin hole, tab and slot, placement template,
re-sequence); exports Datum-importable change-request JSON per finding and PDF/HTML reports."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from api_fakes import fake_stages, passing_checker
from mfgr.api.app import create_app
from mfgr.api.carbon import CarbonConfig, InMemoryBackend, basic_release
from mfgr.api.service import Service
from mfgr.api.store import Store
from mfgr.assembly import collide, dfa, example, mesh as M, propose, support
from mfgr.assembly.model import AsmItem, AsmOp, AssemblyDraft, Bom, BomLine, Consume, Locate, MethodStatement, mat4_translate


def _stl_bytes(m: M.Mesh) -> bytes:
    with tempfile.TemporaryDirectory() as t:
        p = Path(t) / "m.stl"
        M.write_stl(m, p)
        return p.read_bytes()


def _all_five_categories_draft() -> tuple[AssemblyDraft, dict[str, M.Mesh]]:
    """Synthetic assembly intentionally containing all 5 DFA categories:
    1. overlap: SYN-OVR overlaps SYN-BASE by 10 mm (ASM-09)
    2. blocked_path: SYN-STR lowered through closed rib SYN-RIBC (ASM-10)
    3. no_access: SYN-SCR screw inside closed enclosure SYN-ENC with lid already on (ACCESS)
    4. no_locator: SYN-PNL routed flat panel with no locate feature (ASM-11)
    5. no_fixture_hold: SYN-OVR / SYN-PNL added with no fixture and no hold statement (ASM-08/ASM-12)
    """
    base = M.merge([
        M.box(200, 140, 8, (0, 0, 4)),
        M.box(200, 8, 80, (0, -66, 40)), M.box(200, 8, 80, (0, 66, 40)),
        M.box(8, 140, 80, (-96, 0, 40)), M.box(8, 140, 80, (96, 0, 40)),
    ])
    lid = M.box(200, 140, 8, (0, 0, 84))
    screw = M.cylinder(3, 14, "z", (0, 0, 15), n=12)
    # Routed flat deck panel sitting beside the enclosure at x = 260, z = 0..8
    routed_panel = M.box(120, 100, 8, (260, 0, 4))
    # Overlapping block cutting 10 mm into the enclosure wall
    overlap_blk = M.box(40, 40, 30, (-90, 0, 40))
    # Closed window rib + stringer lowered straight down through it at x = 440
    rib_c = M.merge([
        M.box(8, 50, 90, (440, -45, 45)), M.box(8, 50, 90, (440, 45, 45)),
        M.box(8, 40, 50, (440, 0, 25)), M.box(8, 40, 20, (440, 0, 80)),
    ])
    stringer = M.box(120, 20, 20, (440, 0, 60))

    items = {
        "SYN-DFA-ROOT": AsmItem(part_number="SYN-DFA-ROOT", kind="assembly", description="Synthetic DFA showcase"),
        "SYN-BASE": AsmItem(part_number="SYN-BASE", description="Enclosure housing", tags=["structure"],
                            mesh="SYN-BASE.glb", mass_kg=0.8),
        "SYN-LID": AsmItem(part_number="SYN-LID", description="Top lid", tags=["closure"],
                           mesh="SYN-LID.glb", mass_kg=0.3),
        "SYN-SCR": AsmItem(part_number="SYN-SCR", description="Captive screw M4", kind="buy", torque_nm=2.0,
                           mesh="SYN-SCR.glb", mass_kg=0.01),
        "SYN-PNL": AsmItem(part_number="SYN-PNL", description="Routed deck panel", family="routed_panel",
                           tags=["routed", "bonded"], mesh="SYN-PNL.glb", mass_kg=0.4),
        "SYN-OVR": AsmItem(part_number="SYN-OVR", description="Interfering bracket", tags=["structure"],
                           mesh="SYN-OVR.glb", mass_kg=0.2),
        "SYN-RIBC": AsmItem(part_number="SYN-RIBC", description="Closed window rib", tags=["structure"],
                            mesh="SYN-RIBC.glb", mass_kg=0.2),
        "SYN-STR": AsmItem(part_number="SYN-STR", description="Longitudinal stringer", tags=["structure"],
                           mesh="SYN-STR.glb", mass_kg=0.2),
        "SYN-FLOOR": AsmItem(part_number="SYN-FLOOR", kind="fixture", description="Assembly bench",
                             tags=["surface"], placement=mat4_translate(200, 0, -20), box_mm=(900, 400, 20)),
    }
    lines = [
        BomLine(id="L001", parent="SYN-DFA-ROOT", child="SYN-BASE", find=1, placement=mat4_translate(0, 0, 0)),
        BomLine(id="L002", parent="SYN-DFA-ROOT", child="SYN-LID", find=2, placement=mat4_translate(0, 0, 0)),
        BomLine(id="L003", parent="SYN-DFA-ROOT", child="SYN-SCR", find=3, placement=mat4_translate(0, 0, 0)),
        BomLine(id="L004", parent="SYN-DFA-ROOT", child="SYN-PNL", find=4, placement=mat4_translate(0, 0, 0)),
        BomLine(id="L005", parent="SYN-DFA-ROOT", child="SYN-OVR", find=5, placement=mat4_translate(0, 0, 0)),
        BomLine(id="L006", parent="SYN-DFA-ROOT", child="SYN-RIBC", find=6, placement=mat4_translate(0, 0, 0)),
        BomLine(id="L007", parent="SYN-DFA-ROOT", child="SYN-STR", find=7, placement=mat4_translate(0, 0, 0)),
    ]
    bom = Bom(root="SYN-DFA-ROOT", items=items, lines=lines)
    meshes = {
        "SYN-BASE": base, "SYN-LID": lid, "SYN-SCR": screw, "SYN-PNL": routed_panel,
        "SYN-OVR": overlap_blk, "SYN-RIBC": rib_c, "SYN-STR": stringer,
    }
    ops = [
        AsmOp(seq=10, title="Place base and closing rib", kind="bench",
              consumes=[Consume(line="L001", qty=1), Consume(line="L006", qty=1)],
              fixtures=["SYN-FLOOR"],
              locate={"L001": Locate(method="jig_stop", features="bench stop"),
                      "L006": Locate(method="jig_stop", features="bench stop")},
              method=MethodStatement(hold="rests on bench")),
        AsmOp(seq=20, title="Close lid early", kind="bench", consumes=[Consume(line="L002", qty=1)],
              locate={"L002": Locate(method="mate", features="base rim")},
              method=MethodStatement(hold="rests on base")),
        AsmOp(seq=30, title="Fasten internal screw", kind="bench", consumes=[Consume(line="L003", qty=1)],
              paths={"L003": [[0, 0, 120], [0, 0, 0]]},
              locate={"L003": Locate(method="hole", features="boss hole")},
              method=MethodStatement(hold="threaded in place")),
        AsmOp(seq=40, title="Lower stringer into closed rib", kind="bench", consumes=[Consume(line="L007", qty=1)],
              paths={"L007": [[0, 0, 120], [0, 0, 0]]},
              locate={"L007": Locate(method="slot", features="rib window")},
              method=MethodStatement(hold="clamped")),
        AsmOp(seq=50, title="Bond routed panel and bracket without fixture or locator", kind="bond",
              consumes=[Consume(line="L004", qty=1), Consume(line="L005", qty=1)],
              fixtures=[],  # intentionally cleared: no fixture!
              held=["L005"]),
    ]
    d = AssemblyDraft(id="asm_dfa_all", root="SYN-DFA-ROOT", ebom=bom, mbom=bom, operations=ops,
                      process_pack="flat_cut_composite", created_at="2026-01-15T09:00:00+00:00")
    d.contacts = support.compute_contacts(d, meshes)
    d.collisions = collide.analyse(d, meshes)
    d.access_checks = propose.check_access(d, meshes)
    return d, meshes


def test_dfa_covers_all_five_categories_and_expected_suggested_fixes(tmp_path):
    d, meshes = _all_five_categories_draft()
    rep = dfa.analyse_dfa(d, meshes, example.shop())

    for cat in dfa.DFA_CATEGORIES:
        assert rep.counts[cat] >= 1, f"missing category {cat}: {rep.counts}"
    assert rep.counts["total"] == len(rep.findings)
    # Deterministic IDs
    assert [f.id for f in rep.findings] == [f"DFA-{i:03d}" for i in range(1, len(rep.findings) + 1)]

    # Verify routed part with no locator suggests scribe/engrave line at no added cost + notch + pin_hole + tab_and_slot + placement_template
    no_loc_pnl = next(f for f in rep.findings if f.category == "no_locator" and f.part_number == "SYN-PNL")
    fix_kinds = {fx.kind for fx in no_loc_pnl.suggested_fixes}
    assert {"scribe_line", "tab_and_slot", "notch", "pin_hole", "placement_template"} <= fix_kinds
    scribe = next(fx for fx in no_loc_pnl.suggested_fixes if fx.kind == "scribe_line")
    assert scribe.cost_impact == "none" and "routed" in scribe.cost_note.lower()

    # Blocked path suggests re-sequence and notch
    blk = next(f for f in rep.findings if f.category == "blocked_path" and f.part_number == "SYN-STR")
    assert {"resequence", "notch"} <= {fx.kind for fx in blk.suggested_fixes}

    # No access suggests re-sequence and tool_access_cutout
    no_acc = next(f for f in rep.findings if f.category == "no_access" and f.part_number == "SYN-SCR")
    assert {"resequence", "tool_access_cutout"} <= {fx.kind for fx in no_acc.suggested_fixes}

    # No fixture / hold suggests placement_template, tab_and_slot, pin_hole
    no_fx = next(f for f in rep.findings if f.category == "no_fixture_hold")
    assert {"placement_template", "tab_and_slot", "pin_hole"} <= {fx.kind for fx in no_fx.suggested_fixes}

    # Change-request JSON export (bundle + single finding)
    bundle = dfa.change_requests(rep)
    assert bundle["schema"] == "opentraveler.change_request_bundle/1"
    assert len(bundle["change_requests"]) == len(rep.findings)
    cr1 = dfa.change_request_for(rep, "DFA-001")
    assert cr1 is not None and cr1["schema"] == "opentraveler.change_request/1"
    assert cr1["id"] == "CR-DFA-001" and cr1["issue_type"] == "design_for_assembly"
    assert cr1["suggested_fixes"] and "dfa" in cr1["labels"]
    assert dfa.change_request_for(rep, "DFA-999") is None

    # HTML & PDF generation
    html_out = dfa.dfa_html(d, rep, example.shop())
    assert "Design-for-assembly report" in html_out
    assert "Scribe / engrave line on cut file" in html_out
    assert "DFA-001" in html_out

    pdf_path = dfa.dfa_pdf(d, rep, tmp_path / "dfa.pdf", example.shop())
    assert pdf_path.is_file() and pdf_path.read_bytes()[:4] == b"%PDF"


def test_dfa_clean_assembly_has_zero_findings(tmp_path):
    from mfgr.assembly import bom_io, draft as D

    shop = example.shop()
    meshes = example.meshes()
    bounds = {pn: m.bounds for pn, m in meshes.items()}
    ebom = bom_io.load_bom(example.bom_csv().encode(), "bom.csv")
    d, seeds = D.draft_assembly("asm_clean", ebom, shop, bounds,
                                steps=bom_io.load_sequence(json.dumps(example.sequence())))
    d.contacts = support.compute_contacts(d, meshes)
    d.collisions = collide.analyse(d, meshes)
    d.access_checks = propose.check_access(d, meshes, shop)
    D.refresh(d, shop, bounds, seeds)

    rep = dfa.analyse_dfa(d, meshes, shop)
    assert rep.counts["total"] == 0, rep.findings
    assert dfa.change_requests(rep)["change_requests"] == []
    assert "No design-for-assembly issues" in dfa.dfa_html(d, rep, shop)
    p = dfa.dfa_pdf(d, rep, tmp_path / "clean_dfa.pdf", shop)
    assert p.read_bytes()[:4] == b"%PDF"


def test_dfa_rest_api_endpoints_and_outputs(tmp_path):
    from test_assembly_collide import MESHES as BOX_MESHES, ribs_step, seq, stringer_step
    from test_assembly_gates import _box_bom_csv

    shop = example.shop()
    svc = Service(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data",
                  stages=fake_stages(shop=lambda: shop), carbon=CarbonConfig(backend="mock"),
                  backend_factory=lambda cfg: InMemoryBackend(), release_impl=basic_release,
                  drawing_checker=passing_checker)
    with TestClient(create_app(svc, web_dist=False)) as client:
        # Bad sequence: closing rib installed BEFORE stringer lowered straight down, plus missing locator
        bad_str = stringer_step()
        bad_str["place"]["STR-1"].pop("locate", None)
        sequence = seq([ribs_step(("RIB-N", "RIB-C")), bad_str])
        up = [("bom", ("bom.csv", _box_bom_csv().encode(), "text/csv")),
              ("sequence", ("sequence.json", json.dumps(sequence).encode(), "application/json"))]
        for pn, m in BOX_MESHES.items():
            up.append(("meshes", (f"{pn}.stl", _stl_bytes(m), "model/stl")))
        r = client.post("/assemblies", files=up, data={"user": "a.engineer", "declared_mass_kg": "1.5"})
        assert r.status_code == 201, r.text
        view = r.json()
        aid = view["id"]
        assert view["dfa"]["counts"]["blocked_path"] >= 1
        assert view["dfa"]["counts"]["no_locator"] >= 1

        # Dedicated DFA endpoint
        rep = client.get(f"/assemblies/{aid}/dfa").json()
        assert rep["counts"]["total"] == view["dfa"]["counts"]["total"]
        fid = rep["findings"][0]["id"]

        # Change-request bundle and single finding endpoints
        bundle = client.get(f"/assemblies/{aid}/dfa/change-requests")
        assert bundle.status_code == 200 and bundle.headers["content-type"].startswith("application/json")
        assert len(bundle.json()["change_requests"]) == rep["counts"]["total"]

        one = client.get(f"/assemblies/{aid}/dfa/change-requests/{fid}")
        assert one.status_code == 200 and one.json()["finding_id"] == fid
        assert client.get(f"/assemblies/{aid}/dfa/change-requests/DFA-999").status_code == 404

        # Output routes: dfa.html, dfa.pdf, dfa-change-requests.json
        r_html = client.get(f"/assemblies/{aid}/outputs/dfa.html")
        assert r_html.status_code == 200 and "Design-for-assembly report" in r_html.text
        r_pdf = client.get(f"/assemblies/{aid}/outputs/dfa.pdf")
        assert r_pdf.status_code == 200 and r_pdf.content[:4] == b"%PDF"
        r_cr = client.get(f"/assemblies/{aid}/outputs/dfa-change-requests.json")
        assert r_cr.status_code == 200 and r_cr.json()["schema"] == "opentraveler.change_request_bundle/1"
