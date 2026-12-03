"""Golden snapshots for the synthetic example cart: the assembly drawing (per sheet: parts
list, balloons and where they sit, notes, title block text) and the work instructions (per
op: text, parts, callouts, fixtures, checks and which parts the step picture adds).

Refresh after an intended change with  MFGR_UPDATE_GOLDEN=1 pytest tests/test_assembly_golden.py
and review the diff of tests/golden/assembly/*.json."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from mfgr.assembly import bom_io, docs, draft as D, drawing, example
from mfgr.drawing.sheet import Circle

GOLDEN = Path(__file__).parent / "golden" / "assembly"
UPDATE = os.environ.get("MFGR_UPDATE_GOLDEN") == "1"


@pytest.fixture(scope="module")
def cart():
    shop = example.shop()
    meshes = example.meshes()
    bounds = {pn: m.bounds for pn, m in meshes.items()}
    ebom = bom_io.load_bom(example.bom_csv().encode(), "bom.csv")
    d, seeds = D.draft_assembly("asm_golden", ebom, shop, bounds,
                                steps=bom_io.load_sequence(json.dumps(example.sequence())))
    D.refresh(d, shop, bounds, seeds)
    d.created_at = "2026-01-01T00:00:00+00:00"
    return d, meshes, shop


def _compare(name: str, got: dict) -> None:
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


def test_assembly_drawing_golden(cart):
    d, meshes, shop = cart
    out = []
    asms = [a for a in d.mbom.built_assemblies()]
    for i, a in enumerate(asms, start=1):
        so = drawing.assembly_sheet(d, a, meshes, shop, sheet_no=f"{i}/{len(asms)}", date="2026-01-01")
        sh = so.sheet
        balloons = sorted([int(p.tag["balloon"]), round(p.cx / 5) * 5, round(p.cy / 5) * 5]
                          for p in sh.prims if isinstance(p, Circle) and p.tag and "balloon" in p.tag)
        texts = sorted({p.s for p in sh.texts() if getattr(p, "kind", None) != "balloon"})
        out.append({"assembly": a, "size": sh.size_name,
                    "parts_list": [[r["find"], r["part_number"], r["qty"], r["unit"]] for r in so.lines],
                    "balloons": balloons, "texts": texts})
        # every row of the parts list that has a model is ballooned exactly once
        finds = [b[0] for b in balloons]
        assert len(finds) == len(set(finds))
        modelled = {r["find"] for r in so.lines if r["part_number"] in meshes or d.mbom.is_assembly(r["part_number"])}
        assert modelled <= set(finds), (a, modelled - set(finds))
    _compare("drawing", {"sheets": out})


def test_work_instructions_golden(cart):
    d, meshes, shop = cart
    steps = []
    for o in d.ordered_ops():
        bodies, arrows = docs.step_bodies(d, o.seq, meshes)
        finds = {ln.id: ln.find for ln in d.mbom.lines}
        steps.append({
            "seq": o.seq, "title": o.title, "text": o.text, "kind": o.kind, "work_center": o.work_center_id,
            "partner": o.partner, "fixtures": o.fixtures, "callouts": o.callouts,
            "parts": [[r["find"], r["part_number"], r["qty"], r["unit"]] for r in docs.op_rows(d, o.seq)],
            "checks": [[ip.id, ip.characteristic, ip.method, ip.limit_label()] for ip in o.inspection],
            "picture": {"bodies": len(bodies), "adds": sorted({finds[k] for _, _, k in arrows})},
        })
    html = docs.booklet_html(d, meshes, shop)
    assert html.count('class="page"') == len(steps) + 1
    assert "NOT APPROVED" in html
    _compare("work_instructions", {"steps": steps})
