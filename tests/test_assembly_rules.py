"""Assembly rules, one test (or a few) per rule, on the synthetic example cart and small
hand-made BOMs. No real product data: every part here is generated in code."""

from __future__ import annotations

import json

import numpy as np
import pytest

from mfgr.api.carbon import InMemoryBackend
from mfgr.assembly import bom_io, checks, collide, draft as D, example, feasibility, mbom, propose, release as rel, scene, support
from mfgr.assembly import mesh as M
from mfgr.assembly.model import Consume, InspectionPoint, approval_hash, approval_problems

SHOP = example.shop()
MESHES = example.meshes()
BOUNDS = {pn: m.bounds for pn, m in MESHES.items()}
AT = "2026-01-01T00:00:00+00:00"


def ebom():
    return bom_io.load_bom(example.bom_csv().encode(), "bom.csv")


def drafted(sequence: bool = True):
    steps = bom_io.load_sequence(json.dumps(example.sequence())) if sequence else None
    d, seeds = D.draft_assembly("asm_test00", ebom(), SHOP, BOUNDS, steps=steps)
    if not sequence:
        d.contacts = support.compute_contacts(d, MESHES)
        d.operations, d.suggestions, d.access_checks, seeds = propose.propose_assembly(d, MESHES, SHOP, d.contacts)
        D.fill_approach(d, BOUNDS)
    d.collisions = collide.analyse(d, MESHES)
    d.feasibility = feasibility.analyse(d, MESHES)
    D.refresh(d, SHOP, BOUNDS, seeds)
    return d


def check(d, cid):
    return next(c for c in checks.run_checks(d, SHOP) if c.id == cid)


# ---------------------------------------------------------------- import

def test_indented_csv_builds_three_levels_with_repeated_occurrences():
    b = ebom()
    assert b.root == "EX-CART-100"
    assert {pn for pn in b.items if b.is_assembly(pn)} == {"EX-CART-100", "EX-CHS-200", "EX-AXL-300", "EX-CTL-500"}
    axles = [ln for ln in b.lines if ln.child == "EX-AXL-300"]
    assert len(axles) == 2  # two occurrences, children defined once
    assert len(b.children("EX-AXL-300")) == 4  # axle, wheel set, a lock nut at each end
    assert b.units("EX-NUT-903") == 4
    assert b.units("EX-WHL-302") == 4  # 2 per axle x 2 axles
    assert b.items["EX-JIG-800"].kind == "fixture" and not b.parents_of("EX-JIG-800")  # fixtures are items only


@pytest.mark.parametrize("fmt", ["dotted", "dots", "json", "nested"])
def test_level_formats_and_json_shapes(fmt):
    # (dotted level, depth, part, description, qty)
    rows = [("0", 0, "A-1", "Top", 1), ("1", 1, "B-1", "Sub", 2), ("1.1", 2, "C-1", "Leaf", 3), ("1", 1, "D-1", "Bolt", 4)]
    if fmt == "dotted":
        text = "level,part number,description,qty\n" + "\n".join(f"{lv},{pn},{ds},{q}" for lv, _, pn, ds, q in rows)
        b = bom_io.load_bom(text.encode(), "b.csv")
    elif fmt == "dots":
        text = "level,part number,description,qty\n" + "\n".join(
            f"{'.' * n if n else '0'},{pn},{ds},{q}" for _, n, pn, ds, q in rows)
        b = bom_io.load_bom(text.encode(), "b.csv")
    elif fmt == "json":
        b = bom_io.load_bom(json.dumps([{"level": n, "part_number": pn, "description": ds, "qty": q}
                                        for _, n, pn, ds, q in rows]).encode(), "b.json")
    else:
        tree = {"part_number": "A-1", "description": "Top", "children": [
            {"part_number": "B-1", "qty": 2, "children": [{"part_number": "C-1", "qty": 3}]},
            {"part_number": "D-1", "qty": 4}]}
        b = bom_io.load_bom(json.dumps(tree).encode(), "b.json")
    assert b.root == "A-1"
    assert [(ln.parent, ln.child, ln.qty) for ln in b.lines] == [("A-1", "B-1", 2), ("B-1", "C-1", 3), ("A-1", "D-1", 4)]


def test_loops_and_bad_quantities_are_refused():
    with pytest.raises(bom_io.BomError):
        bom_io.load_bom(b"level,part number,qty\n0,A\n1,B,1\n2,A,1\n", "b.csv")
    with pytest.raises(bom_io.BomError):
        bom_io.load_bom(b"level,part number,qty\n0,A\n1,B,lots\n", "b.csv")


def test_xlsx_import_matches_csv(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    rows = list(__import__("csv").reader(example.bom_csv().splitlines()))
    for r in rows:
        ws.append(r)
    p = tmp_path / "b.xlsx"
    wb.save(p)
    a, b = bom_io.load_bom(p.read_bytes(), "b.xlsx"), ebom()
    assert [(ln.parent, ln.child, ln.qty) for ln in a.lines] == [(ln.parent, ln.child, ln.qty) for ln in b.lines]


def test_fabrication_steps_are_skipped_with_a_note():
    seq = example.sequence()
    seq["steps"].insert(0, {"title": "Cut the rails", "kind": "cut", "consumes": [{"ref": "EX-RAIL-201"}]})
    d, seeds = D.draft_assembly("asm_test01", ebom(), SHOP, BOUNDS, steps=bom_io.load_sequence(json.dumps(seq)))
    assert not any(o.title.startswith("Cut") for o in d.operations)
    assert any("Cut the rails" in n for n in d.notes)


# ---------------------------------------------------------------- drafting

def test_proposed_order_structure_before_bond_then_cure_then_mechanical():
    d = drafted(sequence=False)
    from mfgr.assembly.rollup import op_owner

    own = op_owner(d)
    chs = [o for o in d.ordered_ops() if own[o.seq] == "EX-CHS-200"]
    kinds = [o.kind for o in chs]
    assert kinds.index("bond") < kinds.index("cure")
    assert kinds[0] == "bench"  # structure first
    assert kinds.index("cure") < max(i for i, k in enumerate(kinds) if k == "bench")  # screws after the cure
    # sub-assemblies are built before the top level uses them (inner before outer)
    top = [o.seq for o in d.ordered_ops() if own[o.seq] == d.root]
    assert min(top) > max(o.seq for o in d.ordered_ops() if own[o.seq] != d.root)


def test_proposed_order_asks_only_about_its_guesses():
    d = drafted(sequence=False)
    assert {q.code for q in d.questions} == {"sequence_guess"}
    assert len(d.questions) == len(d.mbom.built_assemblies())


def test_imported_sequence_is_clean_and_consumes_every_line_once():
    d = drafted()
    assert d.questions == []
    assert all(c.ok for c in d.checks if c.severity != "info")
    seen = [c.line for o in d.operations for c in o.consumes if not d.mbom.items[d.mbom.line(c.line).child].kind
            == "consumable"]
    assert len(seen) == len(set(seen))


def test_bond_needs_fixture_question_unless_freehand():
    d = drafted()
    bond = next(o for o in d.operations if o.kind == "bond")
    bond.fixtures = []
    qs = D.questions(d, SHOP)
    assert any(q.code == "no_fixture" and q.ref == f"op:{bond.seq}" for q in qs)
    bond.freehand = True
    assert not any(q.code == "no_fixture" for q in D.questions(d, SHOP))


def test_missing_cure_time_and_work_centre_are_asked():
    b = ebom()
    b.items["EX-ADH-901"].cure_min = None
    shop = SHOP.model_copy(deep=True)
    shop.work_centers = [w for w in shop.work_centers if w.kind not in ("test", "inspect")]
    d, seeds = D.draft_assembly("asm_test02", b, shop, BOUNDS, steps=bom_io.load_sequence(json.dumps(example.sequence())))
    D.refresh(d, shop, BOUNDS, seeds)
    codes = {q.code for q in d.questions}
    assert {"cure_time", "work_center"} <= codes


def test_kits_follow_partners():
    d = drafted()
    ks = D.kits(d)
    partners = {k["partner"] for k in ks}
    assert partners == {"Frame cell", "Kit-out cell"}
    bond = next(k for k in ks if k["kind"] == "bond")
    assert any(r["basis"] == "weight" and r["unit"] == "g" for r in bond["rows"])  # adhesive kitted by weight
    assert bond["fixtures"]


def test_torque_items_get_inspection_points_with_limits():
    d = drafted()
    ips = [ip for o in d.operations for ip in o.inspection if "Torque" in ip.characteristic]
    assert ips and all(ip.has_limit() and ip.method for ip in ips)
    nut = next(ip for ip in ips if "M12" in ip.characteristic)
    assert (nut.nominal, nut.plus, nut.minus) == (40, 4, 4)


# ---------------------------------------------------------------- checks

def test_asm01_every_child_consumed_exactly_once():
    d = drafted()
    assert check(d, "ASM-01").ok
    op = next(o for o in d.operations if o.consumes)
    lost = op.consumes.pop(0)
    assert not check(d, "ASM-01").ok
    op.consumes.append(lost)
    d.operations[-1].consumes.append(Consume(line=lost.line, qty=lost.qty))
    assert not check(d, "ASM-01").ok  # twice


def test_asm01_phantom_children_are_consumed_by_the_parent():
    d = drafted()
    ln = next(x for x in d.mbom.lines if x.child == "EX-CTL-500")
    mbom.set_phantom(d, ln.id, True, "t", AT, "control box goes straight onto the cart")
    d2, seeds = D.draft_assembly("asm_test03", d.mbom, SHOP, BOUNDS)
    D.refresh(d2, SHOP, BOUNDS, seeds)
    assert check(d2, "ASM-01").ok
    assert not any(c.line == ln.id for o in d2.operations for c in o.consumes)


def test_asm02_quantities_balance():
    d = drafted()
    c = next(c for o in d.operations for c in o.consumes if d.mbom.line(c.line).qty > 1)
    c.qty -= 1
    assert not check(d, "ASM-02").ok


def test_asm03_no_part_before_its_sub_assembly_exists():
    d = drafted()
    order = [o.seq for o in d.ordered_ops()]
    from mfgr.assembly.rollup import op_owner

    own = op_owner(d)
    top = next(s for s in order if own[s] == d.root)
    # the top-level mount moved to the front: it now uses sub-assemblies not yet built
    by = {o.seq: o for o in d.operations}
    by[top].seq = 1
    assert not check(d, "ASM-03").ok


def test_asm04_required_fixtures_exist():
    d = drafted()
    next(o for o in d.operations if o.fixtures).fixtures.append("EX-NOPE-999")
    assert not check(d, "ASM-04").ok


def test_asm05_mass_and_cg_against_declared():
    d = drafted()
    assert check(d, "ASM-05").severity == "info"  # nothing declared
    d.declared_mass_kg = d.rollup["mass"]["kg"] * 1.02
    assert check(d, "ASM-05").ok
    d.declared_mass_kg = d.rollup["mass"]["kg"] * 1.2
    assert not check(d, "ASM-05").ok


def test_asm06_every_inspection_point_has_method_and_limit():
    d = drafted()
    d.operations[0].inspection.append(InspectionPoint(id="IPX", characteristic="Looks right", kind="visual"))
    assert not check(d, "ASM-06").ok


def test_asm07_every_op_has_a_work_centre():
    d = drafted()
    d.operations[0].work_center_id = ""
    assert not check(d, "ASM-07").ok


# ---------------------------------------------------------------- roll-up, MBOM, approval

def test_rollup_mass_counts_every_occurrence():
    d = drafted()
    b = d.mbom
    expect = sum((b.items[pn].mass_kg or 0) * b.units(pn) for pn in b.items if not b.is_assembly(pn)
                 and b.items[pn].kind in ("part", "buy") and b.parents_of(pn))
    # consumables kitted by weight add their weight
    expect += sum(ln.qty / 1000 for ln in b.consumable_lines() if ln.unit == "g")
    assert d.rollup["mass"]["kg"] == pytest.approx(expect, rel=1e-6)
    assert d.rollup["hours"]["ASM-OVEN"]["labour_hours"] < d.rollup["hours"]["ASM-OVEN"]["hours"]  # cure is dwell
    assert d.rollup["lead"]["critical_path"][-1] == d.root


def test_mbom_changes_need_a_reason_and_show_in_the_diff():
    d = drafted()
    with pytest.raises(mbom.MbomError):
        mbom.set_qty(d, d.mbom.lines[1].id, 5, "t", AT, "")
    lines = [ln.id for ln in d.mbom.children("EX-CTL-500") if ln.child in ("EX-PCB-502", "EX-BAT-503")]
    mbom.regroup(d, lines, "EX-PWR-600", "Power module", "t", AT, "pre-built on the kit-out bench")
    rows = mbom.diff(d)
    assert any(r["change"] == "added" and r["child"] == "EX-PWR-600" for r in rows)
    assert all(r["reason"] for r in rows)
    assert d.ebom.items.get("EX-PWR-600") is None  # the EBOM is untouched


def test_an_edit_changes_the_approval_hash():
    d = drafted()
    d.status, d.approved_by, d.approved_at = "approved", "a.person", AT
    d.approval_sha256 = approval_hash(d)
    assert approval_problems(d) == []
    d.operations[0].setup_min += 1
    assert approval_problems(d)


# ---------------------------------------------------------------- release

def test_release_plan_and_clean_read_back_on_the_in_memory_backend():
    d = drafted()
    d.status, d.approved_by, d.approved_at = "approved", "a.person", AT
    d.approval_sha256 = approval_hash(d)
    p = rel.plan(d, SHOP)
    assert set(p["methods"]) == {a for a in d.mbom.built_assemblies()}
    # sub-assemblies are released before the assemblies that use them
    assert p["order"][-1] == d.root
    be = InMemoryBackend()
    res = rel.release(d, be, SHOP)
    assert res.ok and res.readback_diff == []
    assert set(res.items) >= set(d.mbom.items)  # fixtures and consumables are items too
    types = {pn: rel.item_spec(d, pn)["type"] for pn in d.mbom.items}
    assert types["EX-JIG-800"] == "Fixture" and types["EX-ADH-901"] == "Consumable"


def test_release_refuses_without_a_valid_approval():
    d = drafted()
    res = rel.release(d, InMemoryBackend(), SHOP)
    assert not res.ok and "approv" in (res.error or "")


def test_read_back_reports_a_changed_method():
    d = drafted()
    d.status, d.approved_by, d.approved_at = "approved", "a.person", AT
    d.approval_sha256 = approval_hash(d)
    be = InMemoryBackend()
    res = rel.release(d, be, SHOP)
    p = rel.plan(d, SHOP)
    iid = res.items[d.root]
    rows = be.item_rows.get(iid) or {}
    if "bom" in rows and rows["bom"]:
        rows["bom"].pop()
    else:  # backends keep BOM rows per make method
        mm = res.methods[d.root]
        be.methods[mm]["bom"] = be.methods[mm].get("bom", [])[:-1]
    assert rel.read_back_diff(d, be, p, res, {w.id: w.id for w in SHOP.work_centers})


# ---------------------------------------------------------------- geometry

def test_scene_places_every_occurrence():
    d = drafted()
    inst = scene.instances(d.mbom)
    axles = [i for i in inst if i.item == "EX-AXLE-301"]
    assert len(axles) == 2
    xs = sorted(round(i.matrix[3]) for i in axles)
    assert xs == [-450, 450]


def test_glb_round_trip_welds_vertices(tmp_path):
    m = MESHES["EX-WHL-302"]
    p = tmp_path / "w.glb"
    M.write_glb(m, p)
    r = M.read_glb(p)
    assert len(r.v) == len(m.v) and len(r.f) == len(m.f)
    assert np.allclose(r.bounds[0], m.bounds[0]) and np.allclose(r.bounds[1], m.bounds[1])


def test_ops_source_and_partner_from_sequence():
    d = drafted()
    assert all(o.source in ("sequence", "proposed") for o in d.operations)
    assert {o.partner for o in d.operations if o.kind == "kit_out"} == {"Kit-out cell"}


def test_example_has_no_names_but_its_own():
    text = example.bom_csv() + json.dumps(example.sequence())
    assert "EX-" in text
    for item in ebom().items.values():
        assert item.part_number.startswith("EX-")


def test_consumable_basis_follows_the_unit_when_not_given():
    rows = ["level,part number,description,qty,unit,kind,basis", "0,A-1,Top,1,ea,assembly,",
            "1,G-1,Glue,40,g,consumable,", "1,T-1,Tie,6,ea,consumable,"]
    b = bom_io.load_bom("\n".join(rows).encode(), "b.csv")
    assert b.items["G-1"].consumable_basis == "weight"
    assert b.items["T-1"].consumable_basis == "each"
    rows[2] = "1,G-1,Glue,40,g,consumable,length"  # a basis given is kept, and must agree with the unit
    with pytest.raises(bom_io.BomError, match="kitted by"):
        bom_io.load_bom("\n".join(rows).encode(), "b.csv")
