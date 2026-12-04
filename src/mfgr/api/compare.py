"""Deterministic revision / project / draft comparison for OpenTraveler.

Compares two scopes — ``(base_project, target_project)``, ``(base_rev, target_rev)``,
``(base_draft, target_draft)``, or convenience ``(base, target)`` — and returns a
deterministic JSON diff of added, removed, and changed parts (mass delta, revision
change, process-family change, cost delta, drawing status delta) plus assembly gate
and clash deltas where assemblies exist in the compared scopes.
"""

from __future__ import annotations

import logging
from typing import Any

from mfgr.api.service import Invalid, Service, drawing_checker_counts, sanitize_payload
from mfgr.model import Draft, DraftStatus, ShopConfig

log = logging.getLogger(__name__)


def _material_density(d: Draft, shop: ShopConfig | None) -> float | None:
    if shop is None or not d.part.material:
        return None
    want = d.part.material.strip().lower()
    for m in shop.materials:
        if m.code.lower() == want or m.name.lower() == want:
            return m.density_g_cm3
        if any(a.lower() == want for a in (m.aliases or [])):
            return m.density_g_cm3
    return None


def _draft_mass_kg(d: Draft, shop: ShopConfig | None) -> float | None:
    if d.part.mass_kg is not None:
        return round(float(d.part.mass_kg), 6)
    vol_mm3 = getattr(d.geometry, "volume_mm3", None)
    if vol_mm3 and vol_mm3 > 0:
        dens = _material_density(d, shop)
        if dens and dens > 0:
            # mm3 -> cm3 (1e-3), g -> kg (1e-3) => 1e-6
            return round(float(vol_mm3) * float(dens) * 1e-6, 6)
    return None


def _draft_cost(d: Draft, shop: ShopConfig | None) -> float | None:
    uc = getattr(d.part, "unit_cost", None)
    if uc is not None:
        return round(float(uc), 4)
    for e in reversed(d.edits or []):
        if e.get("kind") == "part_field" and e.get("field") == "part.unit_cost" and e.get("new") is not None:
            try:
                return round(float(e["new"]), 4)
            except (TypeError, ValueError):
                break
    if shop is None:
        return None
    try:
        from mfgr.exports.quote import quote_rows

        qty = d.part.quantity or 1
        rows = quote_rows(d, shop, quantities=(qty,))
        if rows:
            val = rows[-1].get(f"per_part_{qty}")
            if val is not None:
                return round(float(val), 4)
    except Exception as exc:  # noqa: BLE001 - comparison still succeeds if quote cannot price a part
        log.warning("compare: quote estimate failed for %s: %s", d.id, exc)
    return None


def _drawing_status(svc: Service, d: Draft) -> tuple[str, int, int, int]:
    gate = svc.drawing_gate(d, wait=None)
    crit, maj, failed = drawing_checker_counts(gate)
    if gate.get("not_required"):
        return ("not_required", 0, 0, 0)
    if gate.get("attached"):
        return ("attached", 0, 0, 0)
    if (gate.get("checker") or {}).get("pending"):
        return ("pending", crit, maj, failed)
    if failed > 0 or (gate.get("checker") or {}).get("ok") is not True:
        return ("failed", crit, maj, failed)
    return ("passed", 0, 0, 0)


def _part_summary(svc: Service, d: Draft, shop: ShopConfig | None) -> dict[str, Any]:
    dwg_status, crit, maj, failed = _drawing_status(svc, d)
    return {
        "part_number": d.part.part_number,
        "draft_id": d.id,
        "revision": d.part.revision,
        "description": d.part.description,
        "project": d.part.project,
        "make_buy": d.part.make_buy,
        "family": d.routing.family,
        "material": d.part.material,
        "quantity": d.part.quantity,
        "mass_kg": _draft_mass_kg(d, shop),
        "cost": _draft_cost(d, shop),
        "status": d.status.value,
        "drawing_status": dwg_status,
        "drawing_checks_critical": crit,
        "drawing_checks_major": maj,
        "drawing_checks_failed": failed,
    }


def _latest_drafts_by_part(svc: Service, *, project: str | None = None,
                           revision: str | None = None) -> dict[str, Draft]:
    """Latest non-withdrawn draft per part_number matching optional project/revision filters."""
    rows = svc.store._q(
        "SELECT id, root_id, revision, status, updated_at FROM drafts"
        " WHERE status != ? ORDER BY updated_at ASC, id ASC",
        (DraftStatus.withdrawn.value,),
    )
    by_part: dict[str, Draft] = {}
    for r in rows:
        d = svc.store.get_draft(r["id"])
        if project is not None and (d.part.project or "") != project:
            continue
        if revision is not None and (d.part.revision or "") != revision:
            continue
        by_part[d.part.part_number] = d
    return dict(sorted(by_part.items()))


def _assemblies_by_root(asm_svc, *, project: str | None = None,
                        revision: str | None = None) -> dict[str, Any]:
    if asm_svc is None:
        return {}
    rows = asm_svc.store._q("SELECT name FROM sqlite_master WHERE type='table' AND name='assemblies'")
    if not rows:
        return {}
    out: dict[str, Any] = {}
    for r in asm_svc.store._q("SELECT id FROM assemblies ORDER BY created_at ASC, id ASC"):
        d = asm_svc.get(r["id"])
        if project is not None and (d.project or "") != project:
            continue
        if revision is not None and (d.revision or "") != revision:
            continue
        out[d.root] = d
    return dict(sorted(out.items()))


def _asm_clash_count(d) -> int:
    total = 0
    for c in d.checks or []:
        if c.id in ("ASM-09", "ASM-10") and not c.ok:
            total += len(c.findings or []) or 1
    return total


def _asm_mass_kg(d) -> float | None:
    if d.rollup and isinstance(d.rollup, dict):
        m = (d.rollup.get("mass") or {}).get("kg")
        if m is not None:
            return round(float(m), 6)
    if d.declared_mass_kg is not None:
        return round(float(d.declared_mass_kg), 6)
    return None


def _asm_gates(d) -> dict[str, dict[str, Any]]:
    return {
        c.id: {
            "ok": bool(c.ok),
            "waived": bool(getattr(c, "waived", False)),
            "findings": len(c.findings or []),
        }
        for c in sorted(d.checks or [], key=lambda x: x.id)
    }


def _compare_assemblies(base_asms: dict[str, Any], target_asms: dict[str, Any]) -> dict[str, Any]:
    base_roots = set(base_asms)
    target_roots = set(target_asms)
    added = [
        {"root": k, "assembly_id": target_asms[k].id, "revision": target_asms[k].revision,
         "mass_kg": _asm_mass_kg(target_asms[k]), "clashes": _asm_clash_count(target_asms[k]),
         "gates": _asm_gates(target_asms[k])}
        for k in sorted(target_roots - base_roots)
    ]
    removed = [
        {"root": k, "assembly_id": base_asms[k].id, "revision": base_asms[k].revision,
         "mass_kg": _asm_mass_kg(base_asms[k]), "clashes": _asm_clash_count(base_asms[k]),
         "gates": _asm_gates(base_asms[k])}
        for k in sorted(base_roots - target_roots)
    ]
    changed = []
    for k in sorted(base_roots & target_roots):
        b, t = base_asms[k], target_asms[k]
        bg, tg = _asm_gates(b), _asm_gates(t)
        bm, tm = _asm_mass_kg(b), _asm_mass_kg(t)
        bc, tc = _asm_clash_count(b), _asm_clash_count(t)
        gate_deltas = {}
        for gid in sorted(set(bg) | set(tg)):
            if bg.get(gid) != tg.get(gid):
                gate_deltas[gid] = {"base": bg.get(gid), "target": tg.get(gid)}
        mass_delta = round(tm - bm, 6) if (bm is not None and tm is not None) else None
        clash_delta = tc - bc
        ops_delta = len(t.operations) - len(b.operations)
        if b.revision != t.revision or mass_delta or clash_delta or ops_delta or gate_deltas:
            changed.append({
                "root": k,
                "base_assembly_id": b.id,
                "target_assembly_id": t.id,
                "base_revision": b.revision,
                "target_revision": t.revision,
                "base_mass_kg": bm,
                "target_mass_kg": tm,
                "mass_delta_kg": mass_delta,
                "base_clashes": bc,
                "target_clashes": tc,
                "clash_delta": clash_delta,
                "ops_delta": ops_delta,
                "gate_deltas": gate_deltas,
            })
    return {"added": added, "removed": removed, "changed": changed}


def compare_scopes(
    svc: Service,
    asm_svc: Any = None,
    *,
    base_project: str | None = None,
    target_project: str | None = None,
    base_rev: str | None = None,
    target_rev: str | None = None,
    base_draft: str | None = None,
    target_draft: str | None = None,
    project: str | None = None,
    base: str | None = None,
    target: str | None = None,
) -> dict[str, Any]:
    """Build a deterministic comparison payload between two projects, revisions, or drafts."""
    # Resolve convenience base/target aliases
    if (base is not None or target is not None) and not any(
        x is not None for x in (base_project, target_project, base_rev, target_rev, base_draft, target_draft)
    ):
        if not base or not target:
            raise Invalid("provide both base and target")
        projects = set(svc.index.projects())
        if base in projects or target in projects:
            base_project, target_project = base, target
        else:
            # Check if they are draft IDs
            has_b = bool(svc.store._q("SELECT 1 FROM drafts WHERE id=?", (base,)))
            has_t = bool(svc.store._q("SELECT 1 FROM drafts WHERE id=?", (target,)))
            if has_b and has_t:
                base_draft, target_draft = base, target
            else:
                base_rev, target_rev = base, target

    mode: str
    base_label: str
    target_label: str
    base_asms: dict[str, Any] = {}
    target_asms: dict[str, Any] = {}

    if base_draft is not None or target_draft is not None:
        if not base_draft or not target_draft:
            raise Invalid("provide both base_draft and target_draft")
        bd = svc.store.get_draft(base_draft)
        td = svc.store.get_draft(target_draft)
        mode = "draft"
        base_label, target_label = base_draft, target_draft
        base_parts = {bd.part.part_number: bd}
        target_parts = {td.part.part_number: td}
    elif base_project is not None or target_project is not None:
        if not base_project or not target_project:
            raise Invalid("provide both base_project and target_project")
        mode = "project"
        base_label, target_label = base_project, target_project
        base_parts = _latest_drafts_by_part(svc, project=base_project)
        target_parts = _latest_drafts_by_part(svc, project=target_project)
        base_asms = _assemblies_by_root(asm_svc, project=base_project)
        target_asms = _assemblies_by_root(asm_svc, project=target_project)
    elif base_rev is not None or target_rev is not None:
        if not base_rev or not target_rev:
            raise Invalid("provide both base_rev and target_rev")
        mode = "revision"
        base_label, target_label = base_rev, target_rev
        base_parts = _latest_drafts_by_part(svc, project=project, revision=base_rev)
        target_parts = _latest_drafts_by_part(svc, project=project, revision=target_rev)
        base_asms = _assemblies_by_root(asm_svc, project=project, revision=base_rev)
        target_asms = _assemblies_by_root(asm_svc, project=project, revision=target_rev)
    else:
        raise Invalid(
            "specify one comparison pair: (base_project, target_project), "
            "(base_rev, target_rev), (base_draft, target_draft), or (base, target)"
        )

    shop = svc._shop_or_none()
    base_keys = set(base_parts)
    target_keys = set(target_parts)

    added = [_part_summary(svc, target_parts[pn], shop) for pn in sorted(target_keys - base_keys)]
    removed = [_part_summary(svc, base_parts[pn], shop) for pn in sorted(base_keys - target_keys)]
    changed: list[dict[str, Any]] = []
    unchanged: list[str] = []

    total_mass_delta = 0.0
    mass_delta_known = False
    total_cost_delta = 0.0
    cost_delta_known = False

    for a in added:
        if a["mass_kg"] is not None:
            total_mass_delta += a["mass_kg"]
            mass_delta_known = True
        if a["cost"] is not None:
            total_cost_delta += a["cost"]
            cost_delta_known = True
    for r in removed:
        if r["mass_kg"] is not None:
            total_mass_delta -= r["mass_kg"]
            mass_delta_known = True
        if r["cost"] is not None:
            total_cost_delta -= r["cost"]
            cost_delta_known = True

    for pn in sorted(base_keys & target_keys):
        bs = _part_summary(svc, base_parts[pn], shop)
        ts = _part_summary(svc, target_parts[pn], shop)
        fields_changed: list[str] = []
        if bs["revision"] != ts["revision"]:
            fields_changed.append("revision")
        if bs["family"] != ts["family"]:
            fields_changed.append("family")
        if bs["material"] != ts["material"]:
            fields_changed.append("material")
        mass_delta = None
        if bs["mass_kg"] is not None and ts["mass_kg"] is not None:
            mass_delta = round(ts["mass_kg"] - bs["mass_kg"], 6)
            if abs(mass_delta) > 1e-9:
                fields_changed.append("mass_kg")
                total_mass_delta += mass_delta
                mass_delta_known = True
        elif bs["mass_kg"] != ts["mass_kg"]:
            fields_changed.append("mass_kg")
        cost_delta = None
        if bs["cost"] is not None and ts["cost"] is not None:
            cost_delta = round(ts["cost"] - bs["cost"], 4)
            if abs(cost_delta) > 1e-6:
                fields_changed.append("cost")
                total_cost_delta += cost_delta
                cost_delta_known = True
        elif bs["cost"] != ts["cost"]:
            fields_changed.append("cost")
        if bs["drawing_status"] != ts["drawing_status"] or bs["drawing_checks_failed"] != ts["drawing_checks_failed"]:
            fields_changed.append("drawing_status")
        if bs["status"] != ts["status"]:
            fields_changed.append("status")

        if fields_changed:
            changed.append({
                "part_number": pn,
                "base_draft_id": bs["draft_id"],
                "target_draft_id": ts["draft_id"],
                "base_revision": bs["revision"],
                "target_revision": ts["revision"],
                "revision_changed": bs["revision"] != ts["revision"],
                "base_family": bs["family"],
                "target_family": ts["family"],
                "family_changed": bs["family"] != ts["family"],
                "base_material": bs["material"],
                "target_material": ts["material"],
                "base_mass_kg": bs["mass_kg"],
                "target_mass_kg": ts["mass_kg"],
                "mass_delta_kg": mass_delta,
                "base_cost": bs["cost"],
                "target_cost": ts["cost"],
                "cost_delta": cost_delta,
                "base_drawing_status": bs["drawing_status"],
                "target_drawing_status": ts["drawing_status"],
                "base_drawing_checks_failed": bs["drawing_checks_failed"],
                "target_drawing_checks_failed": ts["drawing_checks_failed"],
                "drawing_checks_delta": ts["drawing_checks_failed"] - bs["drawing_checks_failed"],
                "base_status": bs["status"],
                "target_status": ts["status"],
                "changes": fields_changed,
            })
        else:
            unchanged.append(pn)

    payload = {
        "mode": mode,
        "base": base_label,
        "target": target_label,
        "project": project,
        "summary": {
            "base_count": len(base_parts),
            "target_count": len(target_parts),
            "added_count": len(added),
            "removed_count": len(removed),
            "changed_count": len(changed),
            "unchanged_count": len(unchanged),
            "total_mass_delta_kg": round(total_mass_delta, 6) if mass_delta_known else None,
            "total_cost_delta": round(total_cost_delta, 4) if cost_delta_known else None,
        },
        "added": added,
        "removed": removed,
        "changed": changed,
        "unchanged": unchanged,
        "assemblies": _compare_assemblies(base_asms, target_asms),
    }
    return sanitize_payload(payload)
