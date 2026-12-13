"""Deterministic revision / project / draft comparison for OpenTraveler.

Compares two scopes — ``(base_project, target_project)``, ``(base_rev, target_rev)``,
``(base_draft, target_draft)``, or convenience ``(base, target)`` — and returns a
deterministic JSON diff of added, removed, and changed parts (mass delta, revision
change, process-family change, cost delta, drawing status delta) plus assembly gate
and clash deltas where assemblies exist in the compared scopes.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from contextlib import ExitStack
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from mfgr.api.auth import REVIEWER, Identity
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


def quote_row_key(qty: int) -> str:
    """Column key produced by ``mfgr.exports.quote.quote_rows`` for per-part cost at ``qty``."""
    return f"per_part_{qty}"


def _draft_cost(
    d: Draft,
    shop: ShopConfig | None,
    *,
    quote_cache: dict[str, float | None] | None = None,
) -> float | None:
    if quote_cache is not None and d.id in quote_cache:
        return quote_cache[d.id]
    uc = getattr(d.part, "unit_cost", None)
    if uc is not None:
        val_uc = round(float(uc), 4)
        if quote_cache is not None:
            quote_cache[d.id] = val_uc
        return val_uc
    for e in reversed(d.edits or []):
        if e.get("kind") == "part_field" and e.get("field") == "part.unit_cost" and e.get("new") is not None:
            try:
                val_edit = round(float(e["new"]), 4)
                if quote_cache is not None:
                    quote_cache[d.id] = val_edit
                return val_edit
            except (TypeError, ValueError):
                break
    if shop is None:
        if quote_cache is not None:
            quote_cache[d.id] = None
        return None
    out: float | None = None
    try:
        from mfgr.exports.quote import quote_rows

        qty = max(int(d.part.quantity or 1), 1)
        rows = quote_rows(d, shop, quantities=(qty,))
        if rows:
            val = rows[-1].get(quote_row_key(qty))
            if val is not None:
                out = round(float(val), 4)
    except (ImportError, KeyError, TypeError, ValueError, ArithmeticError, AttributeError, OSError) as exc:
        log.warning("compare: quote estimate failed for %s: %s", d.id, exc)
    if quote_cache is not None:
        quote_cache[d.id] = out
    return out


def _drawing_status(
    svc: Service,
    d: Draft,
    *,
    gate_cache: dict[str, dict[str, Any]] | None = None,
) -> tuple[str, int, int, int]:
    gate = gate_cache.get(d.id) if gate_cache is not None else None
    if gate is None:
        gate = svc.drawing_gate(d, wait=None)
        if gate_cache is not None:
            gate_cache[d.id] = gate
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


def _part_summary(
    svc: Service,
    d: Draft,
    shop: ShopConfig | None,
    *,
    summary_cache: dict[str, dict[str, Any]] | None = None,
    gate_cache: dict[str, dict[str, Any]] | None = None,
    quote_cache: dict[str, float | None] | None = None,
) -> dict[str, Any]:
    if summary_cache is not None and d.id in summary_cache:
        return summary_cache[d.id]
    dwg_status, crit, maj, failed = _drawing_status(svc, d, gate_cache=gate_cache)
    cost = _draft_cost(d, shop, quote_cache=quote_cache)
    res = {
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
        "cost": cost,
        "priced": cost is not None,
        "status": d.status.value,
        "drawing_status": dwg_status,
        "drawing_checks_critical": crit,
        "drawing_checks_major": maj,
        "drawing_checks_failed": failed,
    }
    if summary_cache is not None:
        summary_cache[d.id] = res
    return res


def _batch_fetch_rows(store, table: str, ids: list[str]) -> dict[str, str]:
    """Fetch ``data`` JSON blobs for ``ids`` in bounded SQL IN batches."""
    out: dict[str, str] = {}
    if not ids:
        return out
    chunk_size = 400
    for i in range(0, len(ids), chunk_size):
        chunk = ids[i : i + chunk_size]
        marks = ",".join("?" * len(chunk))
        for r in store._q(f"SELECT id, data FROM {table} WHERE id IN ({marks})", tuple(chunk)):
            out[r["id"]] = r["data"]
    return out


def _latest_drafts_by_part(
    svc: Service,
    *,
    project: str | None = None,
    revision: str | None = None,
    allowed_projects: Collection[str] | None = None,
) -> dict[str, Draft]:
    """Latest non-withdrawn draft per part_number matching SQL-pushed project/revision filters."""
    where = ["status != ?"]
    args: list[Any] = [DraftStatus.withdrawn.value]
    if project is not None:
        where.append("COALESCE(CAST(json_extract(data, '$.part.project') AS TEXT), '') = ?")
        args.append(project)
    if allowed_projects is not None:
        allowed = sorted(set(allowed_projects))
        if not allowed:
            return {}
        marks = ",".join("?" * len(allowed))
        where.append(f"COALESCE(CAST(json_extract(data, '$.part.project') AS TEXT), '') IN ({marks})")
        args.extend(allowed)
    if revision is not None:
        where.append("COALESCE(CAST(json_extract(data, '$.part.revision') AS TEXT), '') = ?")
        args.append(revision)
    rows = svc.store._q(
        f"SELECT id, part_number FROM drafts WHERE {' AND '.join(where)} ORDER BY updated_at ASC, id ASC",
        tuple(args),
    )
    latest_ids: dict[str, str] = {}
    for r in rows:
        pn = r["part_number"]
        if pn:
            latest_ids[pn] = r["id"]
    if not latest_ids:
        return {}
    blobs = _batch_fetch_rows(svc.store, "drafts", list(latest_ids.values()))
    by_part: dict[str, Draft] = {}
    for pn, did in sorted(latest_ids.items()):
        raw = blobs.get(did)
        if not raw:
            continue
        try:
            by_part[pn] = Draft.model_validate_json(raw)
        except (ValidationError, ValueError) as exc:
            log.warning("compare: skipping corrupt draft %s (%s: %s)", did, type(exc).__name__, exc)
    return by_part


def _assemblies_by_root(
    asm_svc,
    *,
    project: str | None = None,
    revision: str | None = None,
    allowed_projects: Collection[str] | None = None,
) -> dict[str, Any]:
    if asm_svc is None:
        return {}
    rows = asm_svc.store._q("SELECT name FROM sqlite_master WHERE type='table' AND name='assemblies'")
    if not rows:
        return {}
    where: list[str] = []
    args: list[Any] = []
    if project is not None:
        where.append("COALESCE(CAST(json_extract(data, '$.project') AS TEXT), '') = ?")
        args.append(project)
    if allowed_projects is not None:
        allowed = sorted(set(allowed_projects))
        if not allowed:
            return {}
        marks = ",".join("?" * len(allowed))
        where.append(f"COALESCE(CAST(json_extract(data, '$.project') AS TEXT), '') IN ({marks})")
        args.extend(allowed)
    if revision is not None:
        where.append("COALESCE(CAST(json_extract(data, '$.revision') AS TEXT), '') = ?")
        args.append(revision)
    clause = f" WHERE {' AND '.join(where)}" if where else ""
    id_rows = asm_svc.store._q(
        f"SELECT id, root FROM assemblies{clause} ORDER BY created_at ASC, id ASC",
        tuple(args),
    )
    latest_ids: dict[str, str] = {}
    for r in id_rows:
        root = r["root"]
        if root:
            latest_ids[root] = r["id"]
    if not latest_ids:
        return {}
    from mfgr.assembly.model import AssemblyDraft

    blobs = _batch_fetch_rows(asm_svc.store, "assemblies", list(latest_ids.values()))
    out: dict[str, Any] = {}
    for root, aid in sorted(latest_ids.items()):
        raw = blobs.get(aid)
        if not raw:
            continue
        try:
            out[root] = AssemblyDraft.model_validate_json(raw)
        except (ValidationError, ValueError) as exc:
            log.warning("compare: skipping corrupt assembly %s (%s: %s)", aid, type(exc).__name__, exc)
    return out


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
    identity: Identity | None = None,
    allowed_projects: Collection[str] | None = None,
) -> dict[str, Any]:
    """Build a deterministic comparison payload between two projects, revisions, or drafts."""
    if identity is not None and not identity.has(REVIEWER):
        raise HTTPException(
            403,
            f"compare needs the {REVIEWER} role; {identity.user or 'this request'} has "
            f"{', '.join(sorted(identity.roles)) or 'no role'}",
        )
    effective_allowed: set[str] | None = None
    if allowed_projects is not None:
        effective_allowed = {str(p) for p in allowed_projects}
    elif identity is not None:
        id_projs = getattr(identity, "allowed_projects", None)
        if id_projs is None:
            id_projs = getattr(identity, "projects", None)
        if id_projs is not None:
            effective_allowed = {str(p) for p in id_projs}

    def _require_project_allowed(proj_name: str | None) -> None:
        if effective_allowed is not None and (proj_name or "") not in effective_allowed:
            raise HTTPException(403, f"access denied for project {proj_name!r}")

    def _known_projects() -> set[str]:
        projs = {
            str(r["proj"])
            for r in svc.store._q(
                "SELECT DISTINCT COALESCE(CAST(json_extract(data, '$.part.project') AS TEXT), '') AS proj "
                "FROM drafts WHERE status != ?",
                (DraftStatus.withdrawn.value,),
            )
            if r["proj"]
        }
        if asm_svc is not None and asm_svc.store._q(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='assemblies'"
        ):
            projs.update(
                str(r["proj"])
                for r in asm_svc.store._q(
                    "SELECT DISTINCT COALESCE(CAST(json_extract(data, '$.project') AS TEXT), '') AS proj "
                    "FROM assemblies"
                )
                if r["proj"]
            )
        return projs

    def _has_revision(rev: str) -> bool:
        return bool(
            svc.store._q(
                "SELECT 1 FROM drafts WHERE status != ? "
                "AND COALESCE(CAST(json_extract(data, '$.part.revision') AS TEXT), '') = ? LIMIT 1",
                (DraftStatus.withdrawn.value, rev),
            )
        )

    with ExitStack() as stack:
        stack.enter_context(svc.store.tx())
        if asm_svc is not None and asm_svc.store is not svc.store:
            stack.enter_context(asm_svc.store.tx())

        # Resolve convenience base/target aliases against authoritative DB tables
        if (base is not None or target is not None) and not any(
            x is not None for x in (base_project, target_project, base_rev, target_rev, base_draft, target_draft)
        ):
            if not base or not target:
                raise Invalid("provide both base and target")
            has_b = bool(svc.store._q("SELECT 1 FROM drafts WHERE id=?", (base,)))
            has_t = bool(svc.store._q("SELECT 1 FROM drafts WHERE id=?", (target,)))
            if has_b and has_t:
                base_draft, target_draft = base, target
            elif has_b or has_t:
                raise Invalid("cannot compare a draft ID with a project or revision")
            else:
                projects = _known_projects()
                if base in projects and target in projects:
                    base_project, target_project = base, target
                elif base in projects or target in projects:
                    other = target if base in projects else base
                    if _has_revision(other):
                        raise Invalid("cannot mix project and revision scopes")
                    base_project, target_project = base, target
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
            _require_project_allowed(bd.part.project)
            _require_project_allowed(td.part.project)
            if project is not None:
                _require_project_allowed(project)
                if (bd.part.project or "") != project or (td.part.project or "") != project:
                    raise Invalid("base_draft and target_draft must belong to the requested project")
            mode = "draft"
            base_label, target_label = base_draft, target_draft
            base_parts = {bd.part.part_number: bd}
            target_parts = {td.part.part_number: td}
        elif base_project is not None or target_project is not None:
            if not base_project or not target_project:
                raise Invalid("provide both base_project and target_project")
            _require_project_allowed(base_project)
            _require_project_allowed(target_project)
            if project is not None:
                _require_project_allowed(project)
                if base_project != project or target_project != project:
                    raise Invalid("base_project and target_project must match the requested project")
            mode = "project"
            base_label, target_label = base_project, target_project
            base_parts = _latest_drafts_by_part(svc, project=base_project, allowed_projects=effective_allowed)
            target_parts = _latest_drafts_by_part(svc, project=target_project, allowed_projects=effective_allowed)
            base_asms = _assemblies_by_root(asm_svc, project=base_project, allowed_projects=effective_allowed)
            target_asms = _assemblies_by_root(asm_svc, project=target_project, allowed_projects=effective_allowed)
        elif base_rev is not None or target_rev is not None:
            if not base_rev or not target_rev:
                raise Invalid("provide both base_rev and target_rev")
            if project is not None:
                _require_project_allowed(project)
            mode = "revision"
            base_label, target_label = base_rev, target_rev
            base_parts = _latest_drafts_by_part(
                svc, project=project, revision=base_rev, allowed_projects=effective_allowed
            )
            target_parts = _latest_drafts_by_part(
                svc, project=project, revision=target_rev, allowed_projects=effective_allowed
            )
            base_asms = _assemblies_by_root(
                asm_svc, project=project, revision=base_rev, allowed_projects=effective_allowed
            )
            target_asms = _assemblies_by_root(
                asm_svc, project=project, revision=target_rev, allowed_projects=effective_allowed
            )
        else:
            raise Invalid(
                "specify one comparison pair: (base_project, target_project), "
                "(base_rev, target_rev), (base_draft, target_draft), or (base, target)"
            )

    shop = svc._shop_or_none()
    base_keys = set(base_parts)
    target_keys = set(target_parts)
    summary_cache: dict[str, dict[str, Any]] = {}
    gate_cache: dict[str, dict[str, Any]] = {}
    quote_cache: dict[str, float | None] = {}

    def _summarize(draft: Draft) -> dict[str, Any]:
        return _part_summary(
            svc,
            draft,
            shop,
            summary_cache=summary_cache,
            gate_cache=gate_cache,
            quote_cache=quote_cache,
        )

    added = [_summarize(target_parts[pn]) for pn in sorted(target_keys - base_keys)]
    removed = [_summarize(base_parts[pn]) for pn in sorted(base_keys - target_keys)]
    changed: list[dict[str, Any]] = []
    unchanged: list[str] = []

    # Per-unit deltas preserve existing API summary contracts; extended sums multiply by lot quantity.
    total_mass_delta = 0.0
    mass_delta_known = False
    total_cost_delta = 0.0
    cost_delta_known = False
    total_ext_mass_delta = 0.0
    ext_mass_known = False
    total_ext_cost_delta = 0.0
    ext_cost_known = False
    unknown_mass_count = 0
    unknown_cost_count = 0

    for a in added:
        qty = max(int(a.get("quantity") or 1), 1)
        if a["mass_kg"] is not None:
            total_mass_delta += a["mass_kg"]
            mass_delta_known = True
            total_ext_mass_delta += a["mass_kg"] * qty
            ext_mass_known = True
        else:
            unknown_mass_count += 1
        if a["cost"] is not None:
            total_cost_delta += a["cost"]
            cost_delta_known = True
            total_ext_cost_delta += a["cost"] * qty
            ext_cost_known = True
        else:
            unknown_cost_count += 1
    for r in removed:
        qty = max(int(r.get("quantity") or 1), 1)
        if r["mass_kg"] is not None:
            total_mass_delta -= r["mass_kg"]
            mass_delta_known = True
            total_ext_mass_delta -= r["mass_kg"] * qty
            ext_mass_known = True
        else:
            unknown_mass_count += 1
        if r["cost"] is not None:
            total_cost_delta -= r["cost"]
            cost_delta_known = True
            total_ext_cost_delta -= r["cost"] * qty
            ext_cost_known = True
        else:
            unknown_cost_count += 1

    for pn in sorted(base_keys & target_keys):
        bs = _summarize(base_parts[pn])
        ts = _summarize(target_parts[pn])
        fields_changed: list[str] = []
        if bs["revision"] != ts["revision"]:
            fields_changed.append("revision")
        if bs["family"] != ts["family"]:
            fields_changed.append("family")
        if bs["material"] != ts["material"]:
            fields_changed.append("material")
        b_qty = max(int(bs.get("quantity") or 1), 1)
        t_qty = max(int(ts.get("quantity") or 1), 1)
        mass_delta = None
        mass_unknown = bs["mass_kg"] is None or ts["mass_kg"] is None
        if not mass_unknown:
            mass_delta = round(ts["mass_kg"] - bs["mass_kg"], 6)
            if abs(mass_delta) > 1e-9:
                fields_changed.append("mass_kg")
                total_mass_delta += mass_delta
                mass_delta_known = True
            ext_m = (ts["mass_kg"] * t_qty) - (bs["mass_kg"] * b_qty)
            if abs(ext_m) > 1e-9:
                total_ext_mass_delta += ext_m
                ext_mass_known = True
        else:
            unknown_mass_count += 1
            if bs["mass_kg"] != ts["mass_kg"]:
                fields_changed.append("mass_kg")
        cost_delta = None
        cost_unknown = bs["cost"] is None or ts["cost"] is None
        if not cost_unknown:
            cost_delta = round(ts["cost"] - bs["cost"], 4)
            if abs(cost_delta) > 1e-6:
                fields_changed.append("cost")
                total_cost_delta += cost_delta
                cost_delta_known = True
            ext_c = (ts["cost"] * t_qty) - (bs["cost"] * b_qty)
            if abs(ext_c) > 1e-6:
                total_ext_cost_delta += ext_c
                ext_cost_known = True
        else:
            unknown_cost_count += 1
            if bs["cost"] != ts["cost"]:
                fields_changed.append("cost")
        if (
            bs["drawing_status"] != ts["drawing_status"]
            or bs["drawing_checks_failed"] != ts["drawing_checks_failed"]
            or bs["drawing_checks_critical"] != ts["drawing_checks_critical"]
            or bs["drawing_checks_major"] != ts["drawing_checks_major"]
        ):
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
                "mass_delta_unknown": mass_unknown,
                "base_cost": bs["cost"],
                "target_cost": ts["cost"],
                "cost_delta": cost_delta,
                "cost_delta_unknown": cost_unknown,
                "base_drawing_status": bs["drawing_status"],
                "target_drawing_status": ts["drawing_status"],
                "base_drawing_checks_failed": bs["drawing_checks_failed"],
                "target_drawing_checks_failed": ts["drawing_checks_failed"],
                "base_drawing_checks_critical": bs["drawing_checks_critical"],
                "target_drawing_checks_critical": ts["drawing_checks_critical"],
                "base_drawing_checks_major": bs["drawing_checks_major"],
                "target_drawing_checks_major": ts["drawing_checks_major"],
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
            "totals_basis": "per_unit",
            "total_mass_delta_kg": round(total_mass_delta, 6) if mass_delta_known else None,
            "total_cost_delta": round(total_cost_delta, 4) if cost_delta_known else None,
            "total_extended_mass_delta_kg": round(total_ext_mass_delta, 6) if ext_mass_known else None,
            "total_extended_cost_delta": round(total_ext_cost_delta, 4) if ext_cost_known else None,
            "mass_delta_partial": unknown_mass_count > 0,
            "cost_delta_partial": unknown_cost_count > 0,
            "unknown_mass_count": unknown_mass_count,
            "unknown_cost_count": unknown_cost_count,
        },
        "added": added,
        "removed": removed,
        "changed": changed,
        "unchanged": unchanged,
        "assemblies": _compare_assemblies(base_asms, target_asms),
    }
    return sanitize_payload(payload)
