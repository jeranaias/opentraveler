"""Section 8: Synthetic rigor examples, passing & failing case per gate (ASM-08..12 + ACCESS),
builder-view work instructions, traveler actual_min signoff, and golden snapshots for the
DFA report and rigor work instructions."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api_fakes import fake_stages, passing_checker
from mfgr.api.app import create_app
from mfgr.api.carbon import CarbonConfig, InMemoryBackend, basic_release
from mfgr.api.service import Service
from mfgr.api.store import Store
from mfgr.assembly import (
    bom_io,
    checks,
    collide,
    dfa,
    docs,
    draft as D,
    example,
    examples_rigor as exr,
    feasibility,
    mesh as M,
    propose,
    support,
)
from mfgr.assembly.model import AssemblyDraft, GateWaiver

GOLDEN = Path(__file__).parent / "golden" / "assembly"
UPDATE = os.environ.get("MFGR_UPDATE_GOLDEN") == "1"


def _compare_golden(name: str, got: dict) -> None:
    p = GOLDEN / f"{name}.json"
    text = json.dumps(got, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    if UPDATE or not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        if not UPDATE:
            pytest.skip(f"wrote new golden {p.name}")
        return
    want = json.loads(p.read_text(encoding="utf-8"))
    assert got == want, f"{name} differs from tests/golden/assembly/{name}.json (MFGR_UPDATE_GOLDEN=1 to refresh)"


def _build(ex: dict, sequence: dict | None, *, asm_id: str = "asm_rigor") -> AssemblyDraft:
    shop = example.shop()
    ebom = bom_io.load_bom(ex["bom_csv"].encode(), "bom.csv")
    meshes = ex["meshes"]
    bounds = {pn: m.bounds for pn, m in meshes.items()}
    steps = bom_io.load_sequence(json.dumps(sequence)) if sequence is not None else None
    meta = bom_io.sequence_meta(json.dumps(sequence)) if sequence is not None else {}
    d = AssemblyDraft(id=asm_id, root=ebom.root, ebom=ebom, mbom=ebom.model_copy(deep=True),
                      process_pack=meta.get("process_pack") or ex.get("process_pack"),
                      created_at="2026-01-15T09:00:00+00:00")
    d.contacts = support.compute_contacts(d, meshes)
    if steps is not None:
        d, seeds = D.draft_assembly(asm_id, ebom, shop, bounds, steps=steps, contacts=d.contacts,
                                    declared_mass_kg=ex.get("mass_kg"))
        d.process_pack = meta.get("process_pack") or ex.get("process_pack")
        d.tolerances = meta.get("tolerances", {})
        d.allow_overlap = meta.get("allow_overlap", [])
        d.sequence_schema = meta.get("schema")
        d.access_checks = propose.check_access(d, meshes, shop)
    else:
        ops, sugs, acc, seeds = propose.propose_assembly(d, meshes, shop, d.contacts)
        d.operations = ops
        d.suggestions = sugs
        d.access_checks = acc
        d.declared_mass_kg = ex.get("mass_kg")
        D.fill_approach(d, bounds)
        D.assign_work_centres(d, shop)
        D.assign_partners(d)
    d.collisions = collide.analyse(d, meshes)
    d.feasibility = feasibility.analyse(d, meshes)
    D.refresh(d, shop, bounds, seeds)
    return d


def _check(d: AssemblyDraft, gate: str):
    return next(c for c in d.checks if c.id == gate)


def _stl_bytes(m: M.Mesh) -> bytes:
    with tempfile.TemporaryDirectory() as t:
        p = Path(t) / "m.stl"
        M.write_stl(m, p)
        return p.read_bytes()


# ---------------------------------------------------------------- 4 synthetic examples

def test_synthetic_1_slotted_rib_box_pass_fail_and_proposer():
    ex = exr.slotted_rib_box()
    d_ok = _build(ex, ex["pass_sequence"])
    assert checks.blocking(d_ok) == [], checks.blocking(d_ok)
    assert dfa.analyse_dfa(d_ok, ex["meshes"], example.shop()).counts["total"] == 0

    d_bad = _build(ex, ex["fail_sequence"])
    assert not _check(d_bad, "ASM-10").ok

    # Deterministic proposer puts stringer before closing rib, finds notch locators, 0 clashes
    d_prop = _build(ex, None)
    assert _check(d_prop, "ASM-08").ok
    assert _check(d_prop, "ASM-09").ok
    assert _check(d_prop, "ASM-10").ok
    op_of = {d_prop.mbom.line(c.line).child: o.seq for o in d_prop.operations for c in o.consumes}
    assert op_of["SYN-STR-101"] < op_of["SYN-RIB-C"]


def test_synthetic_2_sheet_metal_enclosure_pass_fail_and_proposer():
    ex = exr.sheet_metal_enclosure()
    d_ok = _build(ex, ex["pass_sequence"])
    assert checks.blocking(d_ok) == [], checks.blocking(d_ok)
    assert d_ok.access_checks and all(a.ok for a in d_ok.access_checks)
    assert dfa.analyse_dfa(d_ok, ex["meshes"], example.shop()).counts["total"] == 0

    d_bad = _build(ex, ex["fail_sequence"])
    assert not _check(d_bad, "ASM-10").ok
    assert any(not a.ok for a in d_bad.access_checks)
    rep_bad = dfa.analyse_dfa(d_bad, ex["meshes"], example.shop())
    assert rep_bad.counts["blocked_path"] >= 1 and rep_bad.counts["no_access"] >= 1

    # Deterministic proposer places base + captive nutplates + board + screws BEFORE closing lid
    d_prop = _build(ex, None)
    assert _check(d_prop, "ASM-08").ok
    assert _check(d_prop, "ASM-09").ok
    assert _check(d_prop, "ASM-10").ok
    assert d_prop.access_checks and all(a.ok for a in d_prop.access_checks)
    op_of = {d_prop.mbom.line(c.line).child: o.seq for o in d_prop.operations for c in o.consumes}
    assert op_of["SYN-ENC-BASE"] <= op_of["SYN-ENC-NUT"] <= op_of["SYN-ENC-SCR"] < op_of["SYN-ENC-LID"]


def test_synthetic_3_harness_through_grommets_pass_fail_and_proposer():
    ex = exr.harness_through_grommets()
    d_ok = _build(ex, ex["pass_sequence"])
    assert checks.blocking(d_ok) == [], checks.blocking(d_ok)
    assert dfa.analyse_dfa(d_ok, ex["meshes"], example.shop()).counts["total"] == 0

    d_bad = _build(ex, ex["fail_sequence"])
    assert not _check(d_bad, "ASM-10").ok

    # Deterministic proposer finds coaxial X-axis threading path and 'hole' locator through grommets
    d_prop = _build(ex, None)
    assert _check(d_prop, "ASM-08").ok
    assert _check(d_prop, "ASM-09").ok
    assert _check(d_prop, "ASM-10").ok
    cbl_line = next(ln.id for ln in d_prop.mbom.lines if ln.child == "SYN-HRN-CBL")
    cbl_op = next(o for o in d_prop.operations if any(c.line == cbl_line for c in o.consumes))
    assert cbl_line in cbl_op.paths and abs(cbl_op.paths[cbl_line][0][0]) > 100.0
    assert cbl_line in cbl_op.locate and cbl_op.locate[cbl_line].method == "hole"


def test_synthetic_4_inverted_build_with_flip_pass_fail_and_proposer():
    ex = exr.inverted_build_with_flip()
    d_ok = _build(ex, ex["pass_sequence"])
    assert checks.blocking(d_ok) == [], checks.blocking(d_ok)
    assert any(o.kind == "flip" for o in d_ok.operations)

    d_bad = _build(ex, ex["fail_sequence"])
    assert not _check(d_bad, "ASM-08").ok

    # Deterministic proposer selects inverted orientation on padded board + flip upright onto floor
    d_prop = _build(ex, None)
    assert _check(d_prop, "ASM-08").ok
    assert _check(d_prop, "ASM-09").ok
    assert _check(d_prop, "ASM-10").ok
    assert any(o.orientation == "inverted" for o in d_prop.operations)
    assert any(o.kind == "flip" and o.orientation == "upright" for o in d_prop.operations)


# ---------------------------------------------------------------- passing & failing case per gate

def test_every_gate_has_passing_and_failing_case():
    # ASM-08 (support & gravity)
    inv = exr.inverted_build_with_flip()
    assert _check(_build(inv, inv["pass_sequence"]), "ASM-08").ok
    assert not _check(_build(inv, inv["fail_sequence"]), "ASM-08").ok

    # ASM-09 (interference)
    box_ok = exr.slotted_rib_box(stringer_z=0.0)
    box_ovr = exr.slotted_rib_box(stringer_z=-5.0)
    assert _check(_build(box_ok, box_ok["pass_sequence"]), "ASM-09").ok
    assert not _check(_build(box_ovr, box_ovr["pass_sequence"]), "ASM-09").ok

    # ASM-10 (insertion path)
    assert _check(_build(box_ok, box_ok["pass_sequence"]), "ASM-10").ok
    assert not _check(_build(box_ok, box_ok["fail_sequence"]), "ASM-10").ok

    # ASM-11 (locating method)
    enc = exr.sheet_metal_enclosure()
    assert _check(_build(enc, enc["pass_sequence"]), "ASM-11").ok
    no_loc_seq = json.loads(json.dumps(enc["pass_sequence"]))
    no_loc_seq["steps"][2]["place"]["SYN-ENC-LID"].pop("locate")
    assert not _check(_build(enc, no_loc_seq), "ASM-11").ok

    # ASM-12 (method statement: hold / bond / cure)
    assert _check(_build(box_ok, box_ok["pass_sequence"]), "ASM-12").ok
    no_hold_seq = json.loads(json.dumps(box_ok["pass_sequence"]))
    no_hold_seq["steps"][1]["method"].pop("hold")
    assert not _check(_build(box_ok, no_hold_seq), "ASM-12").ok

    # ACCESS (hand & tool envelope)
    d_acc_ok = _build(enc, enc["pass_sequence"])
    d_acc_bad = _build(enc, enc["fail_sequence"])
    assert d_acc_ok.access_checks and all(a.ok for a in d_acc_ok.access_checks)
    assert any(not a.ok for a in d_acc_bad.access_checks)


# ---------------------------------------------------------------- Section 4: traveler actual_min & builder's view

def test_traveler_actual_time_and_builders_view_instructions(tmp_path):
    ex = exr.slotted_rib_box()
    shop = example.shop()
    svc = Service(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data",
                  stages=fake_stages(shop=lambda: shop), carbon=CarbonConfig(backend="mock"),
                  backend_factory=lambda cfg: InMemoryBackend(), release_impl=basic_release,
                  drawing_checker=passing_checker)
    with TestClient(create_app(svc, web_dist=False)) as client:
        up = [("bom", ("bom.csv", ex["bom_csv"].encode(), "text/csv")),
              ("sequence", ("sequence.json", json.dumps(ex["pass_sequence"]).encode(), "application/json"))]
        for pn, m in ex["meshes"].items():
            up.append(("meshes", (f"{pn}.stl", _stl_bytes(m), "model/stl")))
        r = client.post("/assemblies", files=up, data={"user": "a.engineer", "declared_mass_kg": str(ex["mass_kg"])})
        assert r.status_code == 201, r.text
        aid = r.json()["id"]
        assert client.post(f"/assemblies/{aid}/approve", json={"user": "m.chen"}).status_code == 200
        d_sn = client.post(f"/assemblies/{aid}/serials", json={"serials": ["SN-001"], "user": "a.engineer"}).json()
        op10 = d_sn["operations"][0]["seq"]

        # Negative actual_min refused with 422
        r_bad = client.post(f"/assemblies/{aid}/serials/SN-001/ops/{op10}",
                            json={"status": "done", "actual_min": -3, "user": "a.tech"})
        assert r_bad.status_code == 422

        # Valid actual_min recorded and printed on HTML + PDF traveler
        r_ok = client.post(f"/assemblies/{aid}/serials/SN-001/ops/{op10}",
                           json={"status": "done", "actual_min": 14.5, "user": "a.tech"})
        assert r_ok.status_code == 200, r_ok.text
        sn_op = r_ok.json()["serials"][0]["ops"][str(op10)]
        assert sn_op["actual_min"] == 14.5

        t_html = client.get(f"/assemblies/{aid}/outputs/traveler-SN-001.html").text
        assert "Actual / Plan" in t_html and "14.5" in t_html
        t_pdf = client.get(f"/assemblies/{aid}/outputs/traveler-SN-001.pdf")
        assert t_pdf.status_code == 200 and t_pdf.content[:4] == b"%PDF"

        # Work instructions include orientation, kit list with Location column, and builder's view still
        wi_html = client.get(f"/assemblies/{aid}/outputs/instructions.html").text
        assert "Orientation: Upright" in wi_html
        assert "Kit list" in wi_html and "Location" in wi_html and "tooling" in wi_html
        wi_pdf = client.get(f"/assemblies/{aid}/outputs/instructions.pdf")
        assert wi_pdf.status_code == 200 and wi_pdf.content[:4] == b"%PDF"


# ---------------------------------------------------------------- Golden files

def test_golden_dfa_report_and_change_requests():
    from test_assembly_dfa import _all_five_categories_draft

    d, meshes = _all_five_categories_draft()
    rep = dfa.analyse_dfa(d, meshes, example.shop())
    got = {
        "report": rep.model_dump(mode="json"),
        "change_requests": dfa.change_requests(rep),
    }
    _compare_golden("dfa_report", got)


def test_golden_work_instructions_rigor():
    ex = exr.inverted_build_with_flip()
    d = _build(ex, ex["pass_sequence"], asm_id="asm_golden_rigor")
    # Add an audited waiver on op 20 to verify waiver propagation into work instructions
    d.waivers.append(GateWaiver(
        id="W001", gate="ASM-11", ref="op:20", op=20,
        reason="Scribe lines verified with shop template during first-article build",
        by="m.chen", at="2026-01-15T10:00:00+00:00",
    ))
    D.refresh(d, example.shop(), {pn: m.bounds for pn, m in ex["meshes"].items()})
    steps = []
    for o in d.ordered_ops():
        oname, olabel, _ = docs._op_orientation(d, o.seq)
        vdir = [round(float(x), 3) for x in docs.step_view_dir(d, o.seq)]
        steps.append({
            "seq": o.seq,
            "title": o.title,
            "kind": o.kind,
            "orientation": oname,
            "orientation_label": olabel,
            "camera_dir": vdir,
            "fixtures": o.fixtures,
            "method": [list(r) for r in (o.method.rows() if o.method else [])],
            "waivers": [w.id for w in checks.waivers_for_op(d, o.seq)],
            "kit": [[r["find"], r["part_number"], r["qty"], r["unit"], r["location"], r["located"]]
                    for r in docs.op_rows(d, o.seq)],
        })
    html_out = docs.booklet_html(d, ex["meshes"], example.shop())
    assert "WAIVER W001 (ASM-11)" in html_out
    assert f"Orientation: {support.ORIENTATION_LABEL['inverted']}" in html_out
    assert f"Orientation: {support.ORIENTATION_LABEL['upright']}" in html_out
    _compare_golden("work_instructions_rigor", {"steps": steps})
