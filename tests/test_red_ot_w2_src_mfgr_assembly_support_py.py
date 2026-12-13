"""Wave 2 regression tests for src/mfgr/assembly/support.py (OT-W2-ASSEMBLY-SUPPORT-PY)."""

from __future__ import annotations

import numpy as np

from mfgr.assembly import mesh as M
from mfgr.assembly import support
from mfgr.assembly.model import AsmItem, AsmOp, AssemblyDraft, Bom, BomLine, Consume, mat4_translate


def _draft_pair() -> tuple[AssemblyDraft, dict[str, M.Mesh]]:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "P1": AsmItem(part_number="P1", description="Base", mesh="shared.glb"),
            "P2": AsmItem(part_number="P2", description="Bracket", mesh="p2.glb"),
            "FLOOR": AsmItem(part_number="FLOOR", kind="fixture", placement=mat4_translate(0, 0, -20),
                             box_mm=(500.0, 500.0, 20.0), tags=["surface"]),
            "CLAMP": AsmItem(part_number="CLAMP", kind="fixture"),  # unplaced fixture
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="P1", find=1, placement=mat4_translate(0, 0, 0)),
            BomLine(id="L002", parent="TOP", child="P2", find=2, placement=mat4_translate(0, 0, 100)),
        ],
    )
    ops = [
        AsmOp(seq=10, title="Place base", consumes=[Consume(line="L001", qty=1)], fixtures=["FLOOR"]),
        AsmOp(seq=20, title="Clamp bracket", consumes=[Consume(line="L002", qty=1)], fixtures=["FLOOR", "CLAMP"]),
    ]
    meshes = {"P1": M.box(100, 100, 100, (0, 0, 50)), "P2": M.box(50, 50, 50, (0, 0, 25))}
    d = AssemblyDraft(id="s1", root="TOP", ebom=bom, mbom=bom, operations=ops)
    return d, meshes


def test_contacts_key_hashes_mesh_content_and_detects_staleness_rem_ot_0460_0461() -> None:
    d, meshes = _draft_pair()
    m_small = {"P1": M.box(100, 100, 100, (0, 0, 50)), "P2": M.box(50, 50, 50, (0, 0, 25))}
    m_other = {"P1": M.box(120, 100, 100, (0, 0, 50)), "P2": M.box(50, 50, 50, (0, 0, 25))}
    assert support.contacts_key(d, meshes=m_small) != support.contacts_key(d, meshes=m_other)

    d.contacts = support.compute_contacts(d, meshes)
    assert not support.analyse(d).stale

    # Mutate part placement without recomputing contacts
    d.mbom.lines[1].placement = mat4_translate(500, 0, 100)
    rep = support.analyse(d)
    assert rep.stale is True
    assert rep.checked is False
    assert any("stale contacts" in f for f in rep.findings)
    chk = support.check_support(d, rep)
    assert not chk.ok and chk.severity == "major"


def test_cluster_normals_vectorized_clusters_properly_rem_ot_0464() -> None:
    rng = np.random.default_rng(7)
    base_z = np.tile([0.0, 0.0, 1.0], (500, 1)) + rng.normal(0.0, 0.02, (500, 3))
    base_x = np.tile([1.0, 0.0, 0.0], (200, 1)) + rng.normal(0.0, 0.02, (200, 3))
    zeros = np.zeros((10, 3))
    out = support._cluster_normals(np.vstack([base_z, base_x, zeros]))
    assert len(out) == 2
    assert out[0][2] > 0.99
    assert out[1][0] > 0.99


def test_missing_mount_geometry_does_not_format_inf_rem_ot_0463() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "P1": AsmItem(part_number="P1", description="Part", mesh="p1.glb"),
            "NOMESH": AsmItem(part_number="NOMESH", description="Phantom Mount"),
            "FLOOR": AsmItem(part_number="FLOOR", kind="fixture", placement=mat4_translate(0, 0, -20),
                             box_mm=(500.0, 500.0, 20.0), tags=["surface"]),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="P1", find=1, placement=mat4_translate(0, 0, 500)),
            BomLine(id="L002", parent="TOP", child="NOMESH", find=2),
        ],
    )
    ops = [
        AsmOp(seq=10, title="Prep", consumes=[Consume(line="L002", qty=1)], fixtures=["FLOOR"]),
        AsmOp(seq=20, title="Mount", consumes=[Consume(line="L001", qty=1)], mounts={"L001": "L002"}),
    ]
    d = AssemblyDraft(id="s2", root="TOP", ebom=bom, mbom=bom, operations=ops)
    d.contacts = support.compute_contacts(d, {"P1": M.box(50, 50, 50, (0, 0, 25))})
    rep = support.analyse(d)
    assert all("inf" not in f.lower() for f in rep.findings)


def test_resting_check_still_runs_when_unplaced_fixture_active_rem_ot_0465() -> None:
    d, meshes = _draft_pair()
    d.contacts = support.compute_contacts(d, meshes)
    rep = support.analyse(d)
    assert rep.ops[20].resting is True
    # FLOOR supports L001 even though unplaced CLAMP is also active at op 20
    assert rep.ops[20].rests_on == ["FLOOR"]
    assert rep.ops[20].resting_rule == "placed_fixture"


def test_order_by_support_safe_missing_rank_and_no_boxless_ok_rem_ot_0462() -> None:
    d, meshes = _draft_pair()
    d.contacts = support.compute_contacts(d, meshes)
    g = support._graph(d)
    assert g is not None
    order, lost = support.order_by_support(
        ["L001", "L_NO_BOX"],
        {"L001": (1,)},
        g,
        ["FLOOR"],
        support.orientation_matrix("upright"),
        support.TOL_MM,
    )
    assert set(order) == {"L001", "L_NO_BOX"}
    assert "L_NO_BOX" in lost
