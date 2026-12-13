"""Release an approved assembly to the ERP: every item (parts, bought items, consumables,
fixtures, sub-assemblies), then per built assembly (deepest first) a make method with its
operations, its BOM lines (each tied to the op that consumes it), the fixtures per op and an
inspection plan from the op inspection points. Activate last, read everything back and
compare. Phantom sub-assemblies are flattened into their parent, as the MBOM builds them.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, Field

from mfgr.model import Characteristic, Confidence, Operation, SamplingRule, ShopConfig

from .model import AssemblyDraft, approval_problems
from .rollup import op_owner

TIME_DP = 2  # Carbon keeps operation times to 2 decimals


class AssemblyReleaseBackend(Protocol):
    def ensure_shop(self, shop: ShopConfig) -> dict[str, str]: ...


def _validate_wc_map(wc_map: object) -> dict[str, str]:
    """Verify ``ensure_shop`` returned a flat ``dict[str, str]`` with non-empty ids."""
    if not isinstance(wc_map, dict):
        raise ValueError(f"ensure_shop must return dict[str, str], got {type(wc_map).__name__}")
    out: dict[str, str] = {}
    for k, v in wc_map.items():
        if not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip():
            raise ValueError(f"invalid work-centre map entry {k!r}: {v!r}")
        out[k] = v
    return out


class AssemblyRelease(BaseModel):
    assembly_id: str
    ok: bool
    items: dict[str, str] = Field(default_factory=dict)  # part number -> ERP item id
    methods: dict[str, str] = Field(default_factory=dict)  # assembly -> make method id
    operations: dict[str, list[str]] = Field(default_factory=dict)  # assembly -> op ids
    bom_lines: dict[str, list[str]] = Field(default_factory=dict)  # assembly -> BOM line ids
    calls: int = 0
    readback_diff: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    release_summary: dict = Field(default_factory=dict)
    error: str | None = None


def item_spec(d: AssemblyDraft, pn: str) -> dict:
    it = d.mbom.items[pn]
    typ = {"consumable": "Consumable", "fixture": "Fixture"}.get(it.kind, "Part")
    return {"part_number": pn, "revision": it.revision, "description": it.description or pn, "type": typ,
            "replenishment": "Buy" if it.make_buy == "buy" else "Make", "unit": it.unit if it.kind == "consumable"
            else "ea"}


def plan(d: AssemblyDraft, shop: ShopConfig | None) -> dict:
    """What the release writes, in our ids (also what the read-back is compared with)."""
    bom = d.mbom
    owner = op_owner(d)
    built = bom.built_assemblies()
    wc_proc = {w.id: w.process_id for w in (shop.work_centers if shop else [])}
    first_op: dict[str, int] = {}
    for op in d.ordered_ops():
        for c in op.consumes:
            first_op.setdefault(c.line, op.seq)
    items: set[str] = set(built)
    out: dict[str, dict] = {}
    for a in built:
        lines = bom.direct_lines(a)
        ops = [o for o in d.ordered_ops() if owner[o.seq] == a]
        mats = []
        for ln in lines:
            it = bom.items[ln.child]
            items.add(ln.child)
            mats.append({"part_number": ln.child, "quantity": ln.qty, "unit": ln.unit,
                         "method_type": "Make to Order" if it.make_buy == "make" else "Pull from Inventory",
                         "operation_seq": first_op.get(ln.id), "find": ln.find})
        tools: dict[int, list[str]] = {}
        for o in ops:
            if o.fixtures:
                tools[o.seq] = sorted(o.fixtures)
                items.update(o.fixtures)
        rops = [Operation(seq=o.seq, work_center_id=o.work_center_id, process_id=wc_proc.get(o.work_center_id, ""),
                          description=o.title + (f": {o.text}" if o.text else ""),
                          setup_min=round(o.setup_min, TIME_DP),
                          run_min_per_part=round(o.labour_min(bom), TIME_DP),
                          machine_min_per_part=round(o.run_min(bom), TIME_DP),
                          confidence=Confidence(score=1.0, ready=True)) for o in ops]
        chars = []
        for o in ops:
            for ip in o.inspection:
                numeric = ip.nominal is not None and ip.plus is not None and ip.minus is not None
                chars.append(Characteristic(
                    id=ip.id, description=f"{ip.characteristic} ({ip.limit_label()})", nominal=ip.nominal or 0.0,
                    plus=ip.plus or 0.0, minus=ip.minus or 0.0, unit="kg" if ip.unit == "kg" else "mm" if numeric
                    and ip.unit in (None, "mm") else "ea", gauge=ip.method or "visual",
                    sampling=SamplingRule(kind="all"), operation_seq=o.seq, confidence=Confidence(score=1.0, ready=True)))
        out[a] = {"operations": rops, "materials": mats, "tools": tools, "characteristics": chars}
    return {"items": sorted(items), "methods": out, "order": built}


def release(d: AssemblyDraft, backend: AssemblyReleaseBackend, shop: ShopConfig | None) -> AssemblyRelease:
    from . import checks as checks_mod

    problems = approval_problems(d)
    if problems:
        return AssemblyRelease(assembly_id=d.id, ok=False, error="approval: " + "; ".join(problems))
    if shop is None:
        from mfgr.pipeline import load_shop

        shop = load_shop()
    current = checks_mod.run_checks(d, shop)
    d_chk = d.model_copy(update={"checks": current})
    summary = checks_mod.release_summary(d_chk, shop)
    blk = checks_mod.blocking(d_chk)
    if blk:
        return AssemblyRelease(assembly_id=d.id, ok=False, release_summary=summary,
                               error="release gates failing: " + ", ".join(c.id for c in blk))
    res = AssemblyRelease(assembly_id=d.id, ok=False, release_summary=summary)
    try:
        p = plan(d, shop)
        raw_wc_map = backend.ensure_shop(shop); res.calls += 1
        wc_map = _validate_wc_map(raw_wc_map)
        for pn in p["items"]:
            res.items[pn] = backend.upsert_item(item_spec(d, pn)); res.calls += 1
        for a in p["order"]:
            m = p["methods"][a]
            item_id = res.items[a]
            mm = backend.draft_make_method(item_id); res.calls += 1
            res.methods[a] = mm
            res.operations[a] = backend.replace_operations(mm, m["operations"], wc_map); res.calls += 1
            lines = [{**x, "item_id": res.items[x["part_number"]]} for x in m["materials"]]
            res.bom_lines[a] = backend.replace_bom(mm, lines); res.calls += 1
            backend.replace_op_tools(mm, {s: [res.items[f] for f in fs] for s, fs in m["tools"].items()})
            res.calls += 1
            plan_id = None
            if m["characteristics"]:
                plan_id = backend.replace_inspection_plan(item_id, m["characteristics"]); res.calls += 1
            backend.activate(mm, plan_id); res.calls += 1
        res.readback_diff = read_back_diff(d, backend, p, res, wc_map)
        res.calls += 2 * len(p["order"])
        res.ok = not res.readback_diff
        if res.readback_diff:
            res.error = "read-back differs from the release"
    except NotImplementedError as e:
        res.error = str(e)
    except Exception as e:  # noqa: BLE001 - reported on the job
        res.error = f"{type(e).__name__}: {e}"
    return res


def read_back_diff(d: AssemblyDraft, backend, p: dict, res: AssemblyRelease, wc_map: dict[str, str]) -> list[str]:
    wc_map = _validate_wc_map(wc_map)
    out: list[str] = []
    for a in p["order"]:
        m = p["methods"][a]
        iid = res.items[a]
        back = backend.read_back(iid)
        if not back.get("make_method_id"):
            out.append(f"{a}: no active make method after release")
            continue
        want_ops = [(o.seq, wc_map.get(o.work_center_id), round(o.setup_min, TIME_DP), round(o.run_min_per_part, TIME_DP),
                     round(o.machine_min_per_part, TIME_DP)) for o in m["operations"]]
        got_ops = [(int(round(float(o.get("seq") or o.get("order") or 0))), o.get("work_center_id"),
                    round(float(o.get("setup_min") or 0), TIME_DP), round(float(o.get("run_min_per_part") or 0), TIME_DP),
                    round(float(o.get("machine_min_per_part") or 0), TIME_DP)) for o in back.get("operations", [])]
        if sorted(want_ops) != sorted(got_ops):
            out.append(f"{a}: operations differ: want {sorted(want_ops)} got {sorted(got_ops)}")
        bb = backend.read_back_bom(iid)
        want_m = sorted((res.items[x["part_number"]], round(float(x["quantity"]), 6), x["unit"], x["method_type"],
                         x["operation_seq"]) for x in m["materials"])
        got_m = sorted((x.get("item_id"), round(float(x.get("quantity") or 0), 6), x.get("unit"), x.get("method_type"),
                        x.get("operation_seq")) for x in bb.get("materials", []))
        if want_m != got_m:
            missing = [w for w in want_m if w not in got_m]
            extra = [g for g in got_m if g not in want_m]
            out.append(f"{a}: BOM lines differ: missing {missing} extra {extra}")
        want_t = {int(s): sorted(res.items[f] for f in fs) for s, fs in m["tools"].items()}
        got_t = {int(s): sorted(v) for s, v in (bb.get("tools") or {}).items()}
        if want_t != got_t:
            out.append(f"{a}: op fixtures differ: want {want_t} got {got_t}")
        for iid2, row in (bb.get("items") or {}).items():
            pn = next((k for k, v in res.items.items() if v == iid2), None)
            if pn and row:
                spec = item_spec(d, pn)
                for k in ("type", "replenishment", "unit"):
                    if row.get(k) is not None and str(row.get(k)).lower() != str(spec[k]).lower():
                        out.append(f"item {pn}: {k} is {row.get(k)!r} in the ERP, {spec[k]!r} in the MBOM")
    return out
