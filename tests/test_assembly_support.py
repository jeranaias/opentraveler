"""ASM-08, physical support: contacts from placed meshes, gravity per op orientation, fixtures
and build surfaces, the support-ordered proposal, and a synthetic table built inverted and
turned over (with a golden)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest

from mfgr.assembly import bom_io, draft as draft_mod, example, support
from mfgr.assembly import mesh as M
from mfgr.assembly.model import AsmItem, AsmOp, AssemblyDraft, Bom, BomLine, Consume, mat4_translate

GOLDEN = Path(__file__).parent / "golden" / "assembly"


def _bom(parts: dict[str, tuple[float, float, float]], fixtures: dict[str, tuple] | None = None) -> Bom:
    items = {"ROOT": AsmItem(part_number="ROOT", kind="assembly", description="Test product")}
    lines = []
    for i, (pn, xyz) in enumerate(parts.items(), start=1):
        items[pn] = AsmItem(part_number=pn, description=pn.title(), mesh=f"{pn}.glb", tags=["structure"])
        lines.append(BomLine(id=f"L{i:03d}", parent="ROOT", child=pn, find=i, placement=mat4_translate(*xyz)))
    for pn, (xyz, size) in (fixtures or {}).items():
        items[pn] = AsmItem(part_number=pn, kind="fixture", description=pn.title(), placement=mat4_translate(*xyz),
                            box_mm=size, tags=["surface"], fixture_for=["ROOT"])
    return Bom(root="ROOT", items=items, lines=lines)


def _draft(bom: Bom, ops: list[AsmOp], meshes: dict[str, M.Mesh]) -> AssemblyDraft:
    d = AssemblyDraft(id="t", root="ROOT", ebom=bom, mbom=bom, operations=ops)
    d.contacts = support.compute_contacts(d, meshes)
    return d


CUBE = M.box(100, 100, 100, (0, 0, 50))  # 100 mm cube standing on its own z = 0
FLOOR = {"FLOOR": ((0, 0, -20), (1000, 1000, 20))}  # top face at z = 0


def test_point_triangle_distance():
    a, b, c = np.array([[0, 0, 0.0]]), np.array([[10, 0, 0.0]]), np.array([[0, 10, 0.0]])
    pts = np.array([[2, 2, 5.0], [20, 0, 0.0], [-3, -4, 0.0], [5, 5, 0.0]])
    d = [float(support.point_triangle_distance(p[None], a, b, c)[0]) for p in pts]
    assert d == pytest.approx([5.0, 10.0, 5.0, 0.0])


def test_contacts_touching_stacked_cubes_and_not_across_a_gap():
    bom = _bom({"lower": (0, 0, 0), "upper": (0, 0, 100), "apart": (300, 0, 3)}, FLOOR)
    d = _draft(bom, [], {"lower": CUBE, "upper": CUBE, "apart": CUBE})
    pairs = {frozenset((p.a, p.b)) for p in d.contacts.pairs}
    assert frozenset(("L001", "L002")) in pairs  # stacked: touching
    assert frozenset(("L001", "fx:FLOOR")) in pairs
    assert frozenset(("L003", "fx:FLOOR")) not in pairs  # 3 mm above the floor: not touching
    assert frozenset(("L001", "L003")) not in pairs


def _ops(*consumes: list[str], fixtures=("FLOOR",), orientation=None) -> list[AsmOp]:
    out = []
    for i, lids in enumerate(consumes):
        out.append(AsmOp(seq=10 * (i + 1), title=f"op {i}", consumes=[Consume(line=x, qty=1) for x in lids],
                         fixtures=list(fixtures) if i == 0 else [], orientation=orientation if i == 0 else None))
    return out


def test_a_part_on_what_is_installed_passes_and_a_floating_part_fails():
    bom = _bom({"lower": (0, 0, 0), "upper": (0, 0, 100)}, FLOOR)
    meshes = {"lower": CUBE, "upper": CUBE}
    ok = _draft(bom, _ops(["L001"], ["L002"]), meshes)
    r = support.check_support(ok)
    assert r.ok, r.findings
    assert support.analyse(ok).ops[20].supported_by == {"L002": ["Lower"]}
    bad = _draft(bom, _ops(["L002"], ["L001"]), meshes)  # the top cube first: nothing holds it
    r = support.check_support(bad)
    assert not r.ok and r.severity == "major"
    assert r.findings[0].startswith("Op 10 adds Upper but nothing it touches is installed yet")
    assert "op 20" in r.findings[0]  # says what would hold it


def test_gravity_follows_the_op_orientation():
    """The upper cube only touches the lower one from above when the work is inverted."""
    bom = _bom({"lower": (0, 0, 0), "upper": (0, 0, 100)}, {"BOARD": ((0, 0, 200), (1000, 1000, 20))})
    meshes = {"lower": CUBE, "upper": CUBE}
    inverted = _draft(bom, _ops(["L002"], ["L001"], fixtures=("BOARD",), orientation="inverted"), meshes)
    assert support.check_support(inverted).ok, support.check_support(inverted).findings
    upright = _draft(bom, _ops(["L002"], ["L001"], fixtures=("BOARD",)), meshes)
    f = support.check_support(upright).findings
    assert any("only touches Board from above" in x for x in f), f
    assert any("rests on nothing" in x for x in f), f


def test_held_confirmation_and_unplaced_fixture_hold_a_part():
    bom = _bom({"lower": (0, 0, 0), "upper": (0, 0, 100)}, FLOOR)
    meshes = {"lower": CUBE, "upper": CUBE}
    ops = _ops(["L002"], ["L001"])
    ops[0].held = ["L002"]
    assert support.check_support(_draft(bom, ops, meshes)).findings == []
    bom.items["JIG"] = AsmItem(part_number="JIG", kind="fixture")  # no placement: holds what its ops add
    ops = _ops(["L002"], ["L001"], fixtures=("JIG",))
    assert support.check_support(_draft(bom, ops, meshes)).ok


def test_no_meshes_is_not_checked():
    bom = _bom({"lower": (0, 0, 0)})
    d = AssemblyDraft(id="t", root="ROOT", ebom=bom, mbom=bom, operations=_ops(["L001"]))
    r = support.check_support(d)
    assert r.ok and r.severity == "info"


def test_orientation_names():
    assert support.normal_orientation("Inverted") == "inverted"
    assert support.normal_orientation("-z_up") == "inverted"
    R = support.orientation_matrix("x_up")
    assert np.allclose(R @ [1, 0, 0], [0, 0, 1])
    with pytest.raises(ValueError):
        support.orientation_matrix("sideways")


def _table(tmp_path, sequence: bool) -> AssemblyDraft:
    from mfgr.api.store import Store
    from mfgr.assembly.service import AssemblyService

    files = example.write_table(tmp_path / "table")
    svc = AssemblyService(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data", shop_fn=example.shop)
    meshes = {p.name: p.read_bytes() for p in files["meshes"].glob("*.glb")}
    return svc.create(files["bom"].read_bytes(), "bom.csv", "j.engineer",
                      sequence=files["sequence"].read_bytes() if sequence else None, meshes=meshes)


def test_table_built_inverted_then_turned_over(tmp_path):
    d = _table(tmp_path, sequence=True)
    asm08 = next(c for c in d.checks if c.id == "ASM-08")
    assert asm08.ok and asm08.severity == "major", asm08.findings
    rep = support.analyse(d)
    first, flip = d.ordered_ops()[0], next(o for o in d.ordered_ops() if o.kind == "flip")
    assert rep.ops[first.seq].orientation == "inverted" and rep.ops[flip.seq].orientation == "upright"
    assert rep.ops[flip.seq].rests_on == ["Shop floor"]
    # parts come in from above in the shop: product -Z while the table is inverted
    assert first.approach["L001"][2] < 0
    golden = {"ops": [{"seq": o.seq, "title": o.title, "kind": o.kind, "orientation": rep.ops[o.seq].orientation,
                       "fixtures": rep.ops[o.seq].fixtures, "rests_on": rep.ops[o.seq].rests_on,
                       "supported_by": rep.ops[o.seq].supported_by} for o in d.ordered_ops()],
              "contacts": sorted(sorted((p.a, p.b)) for p in d.contacts.pairs)}
    path = GOLDEN / "support_table.json"
    if os.environ.get("MFGR_UPDATE_GOLDEN") or not path.is_file():
        path.write_text(json.dumps(golden, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    assert golden == json.loads(path.read_text(encoding="utf-8")), \
        "support differs from tests/golden/assembly/support_table.json (MFGR_UPDATE_GOLDEN=1 to refresh)"


def test_proposed_order_builds_the_table_inverted_and_turns_it_onto_the_floor(tmp_path):
    d = _table(tmp_path, sequence=False)
    assert next(c for c in d.checks if c.id == "ASM-08").ok
    ops = d.ordered_ops()
    assert ops[0].orientation == "inverted" and ops[0].fixtures == ["EX-BOARD-660"]
    assert ops[0].consumes[0].line == "L001"  # the top goes down first
    flip = next(o for o in ops if o.kind == "flip")
    assert flip.orientation == "upright" and flip.fixtures == ["EX-FLOOR-670"]


def test_cart_proposed_order_is_supported_and_stands_on_the_floor(tmp_path):
    from mfgr.api.store import Store
    from mfgr.assembly.service import AssemblyService

    files = example.write(tmp_path / "cart")
    svc = AssemblyService(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data", shop_fn=example.shop)
    meshes = {p.name: p.read_bytes() for p in files["meshes"].glob("*.glb")}
    d = svc.create(files["bom"].read_bytes(), "bom.csv", "j.engineer", meshes=meshes)
    assert next(c for c in d.checks if c.id == "ASM-08").ok
    root_ops = [o for o in d.ordered_ops() if support.op_owners(d)[o.seq] == example.ROOT and o.consumes]
    assert root_ops[0].fixtures == ["EX-FLOOR-830"]
    first = d.mbom.line(root_ops[0].consumes[0].line).child
    assert first == "EX-AXL-300"  # the axles stand on the floor before the chassis goes on them


def test_a_violation_is_a_question_and_its_answer_clears_it(tmp_path):
    from mfgr.api.store import Store
    from mfgr.assembly.service import AssemblyService

    files = example.write_table(tmp_path / "table")
    seq = example.table_sequence()
    seq["steps"].insert(0, seq["steps"].pop(3))  # the foot pads first: nothing holds them
    svc = AssemblyService(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data", shop_fn=example.shop)
    meshes = {p.name: p.read_bytes() for p in files["meshes"].glob("*.glb")}
    d = svc.create(files["bom"].read_bytes(), "bom.csv", "j.engineer", sequence=json.dumps(seq).encode(),
                   meshes=meshes)
    q = next(q for q in d.questions if q.code == "unsupported")
    assert q.ref == "op:10:L004" and "Foot pad" in q.text
    assert not next(c for c in d.checks if c.id == "ASM-08").ok
    d = svc.answer(d.id, q.id, {"op": 50}, "j.engineer", "pads go on after the legs")
    assert not [x for x in d.questions if x.code == "unsupported" and x.status != "answered"]


def test_sequence_orientation_and_flip_are_read():
    steps = bom_io.load_sequence(json.dumps(example.table_sequence()))
    assert steps[-1]["kind"] == "flip"
    bom = bom_io.load_bom(example.table_bom_csv().encode(), "bom.csv")
    assert bom.items["EX-BOARD-660"].placement[11] == 720 and bom.items["EX-BOARD-660"].box_mm == (1000, 700, 20)
    ops, _seeds, notes = draft_mod.ops_from_sequence(bom, steps, None, {})
    assert ops[0].orientation == "inverted" and ops[4].orientation == "upright" and ops[4].kind == "flip"
    assert not notes


def test_a_declared_mount_holds_a_part_with_a_small_gap():
    """A bracket that is not modelled: the part sits a few mm off its mount, and the sequence says so."""
    bom = _bom({"lower": (0, 0, 0), "upper": (0, 0, 105)}, FLOOR)  # 5 mm gap: no contact
    meshes = {"lower": CUBE, "upper": CUBE}
    bare = _draft(bom, _ops(["L001"], ["L002"]), meshes)
    assert not support.check_support(bare).ok
    ops = _ops(["L001"], ["L002"])
    ops[1].mounts = {"L002": "L001"}
    d = _draft(bom, ops, meshes)
    assert support.check_support(d).ok, support.check_support(d).findings
    assert support.analyse(d).ops[20].supported_by == {"L002": ["Lower (mount not modelled)"]}
    early = _ops(["L002"], ["L001"])  # the mount is not in yet
    early[0].mounts = {"L002": "L001"}
    f = support.check_support(_draft(bom, early, meshes)).findings
    assert f and "not in yet" in f[0], f
    far = _bom({"lower": (0, 0, 0), "upper": (0, 0, 100 + support.MOUNT_GAP_MM + 50)}, FLOOR)
    ops = _ops(["L001"], ["L002"])
    ops[1].mounts = {"L002": "L001"}
    f = support.check_support(_draft(far, ops, meshes)).findings
    assert f and "mm apart" in f[0], f


def test_json_bom_list_cells_for_fixture_for_and_tags():
    bom = bom_io.from_json([
        {"level": 0, "part_number": "ROOT", "kind": "assembly"},
        {"level": 1, "part_number": "A", "qty": 1, "tags": ["Structure", "late"]},
        {"level": 1, "part_number": "JIG", "kind": "fixture", "fixture_for": ["ROOT", "A"]},
    ])
    assert bom.items["JIG"].fixture_for == ["ROOT", "A"]
    assert bom.items["A"].tags == ["structure", "late"]
