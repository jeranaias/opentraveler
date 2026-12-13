"""Release an approved draft into Carbon and prove it landed (synchronous path).

``release(draft, backend, shop=None)`` runs the same steps, in the same order,
as the durable queue (:data:`mfgr.carbon.queue.STEPS`):

    ensure_shop -> upsert_part -> attach_documents -> check_current -> draft_make_method
    -> replace_inspection_plan -> replace_operations -> activate (last) -> read_back

(``attach_documents`` only on a backend that has it), then
diffs the read-back against the draft with the queue's own
:func:`~mfgr.carbon.queue.diff_readback`, two structural checks, and the checks
on the approval record, stock line, outside-processing terms and documents when
the backend reads those back. An empty diff is the only success. Master-data
differences and open flags go to ``ReleaseResult.warnings``. It works with any :class:`CarbonBackend` whose
``read_back`` has the shared shape (HttpBackend, DbBackend, the API's InMemoryBackend).

Idempotent: ``check_current`` reads what Carbon has live; if that already equals
the draft, no writing step runs. A changed draft goes into a new Draft method
version that then replaces the Active one (the old version is archived, not
edited).

Use :func:`mfgr.carbon.queue.release_via_queue` when a release must survive a
crash mid-way; this function is the in-process equivalent without the queue.
"""

from __future__ import annotations

import math
import threading
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from mfgr.carbon.base import CarbonBackend
from mfgr.carbon import mapping as carbon_mapping
from mfgr.carbon.mapping import (DRAWING_FLAG, STOCK_FLAG, CarbonMapping, approval_record,
                                 mapping_fingerprint, stock_spec, stock_tag, with_shop)
from mfgr.carbon.queue import CARBON_TIME_DP, diff_readback
from mfgr.model import Draft, DraftStatus, ReleaseResult, ShopConfig, approval_problems, open_questions

RELEASABLE = {DraftStatus.approved, DraftStatus.releasing, DraftStatus.released}

_ITEM_LOCKS_GUARD = threading.Lock()
_ITEM_LOCKS: dict[str, threading.RLock] = {}


def _item_lock(item_id: str) -> threading.RLock:
    with _ITEM_LOCKS_GUARD:
        lock = _ITEM_LOCKS.get(item_id)
        if lock is None:
            lock = threading.RLock()
            _ITEM_LOCKS[item_id] = lock
        return lock


_TIME_QUANT = Decimal(10) ** -CARBON_TIME_DP


def _round_carbon_time(value: float | None) -> float | None:
    if value is None:
        return None
    v = float(value)
    if not math.isfinite(v):
        return v
    return float(Decimal(str(v)).quantize(_TIME_QUANT, rounding=ROUND_HALF_UP))


def at_carbon_precision(draft: Draft) -> Draft:
    """The draft as Carbon can store it: operation times rounded half-up to Carbon's scale,
    so a 3-decimal estimate is not reported as a read-back difference (or a needless new version)."""
    ops = []
    for o in draft.routing.operations:
        upd = {}
        for f in ("setup_min", "run_min_per_part", "machine_min_per_part"):
            val = getattr(o, f, None)
            if val is not None:
                upd[f] = _round_carbon_time(val)
        ops.append(o.model_copy(update=upd))
    return draft.model_copy(update={"routing": draft.routing.model_copy(update={"operations": ops})})


def _extras_diff(draft: Draft, rb: dict, shop: ShopConfig | None,
                 documents: dict[str, int] | None, mapping: CarbonMapping | None = None) -> list[str]:
    """Checks on what only some backends read back (each runs only when its key is present):
    the approval record, the stock line, outside-processing terms, the mapping the version
    was resolved with, and attached documents."""
    out: list[str] = []
    flags = list(rb.get("flags") or [])
    if "mapping" in rb and mapping is not None:
        want_map = mapping_fingerprint(mapping, draft, shop)
        if rb.get("mapping") != want_map:
            out.append(f"released with Carbon mapping {rb.get('mapping')!r}, the mapping is now {want_map!r}")
    if "approval" in rb:
        want = approval_record(draft)
        if rb.get("approval") != want:
            out.append(f"approval record in Carbon {rb.get('approval')!r} != {want!r}")
    if "materials" in rb and shop is not None:
        ours = [m for m in rb.get("materials") or [] if (m.get("mfgr") or {}).get("stock")]
        spec, _ = stock_spec(draft, shop)
        if len(ours) > 1:
            out.append(f"{len(ours)} stock lines on the make method, expected at most 1")
        elif ours:
            if spec is None or ours[0].get("mfgr") != stock_tag(spec):
                out.append(f"stock line {ours[0].get('mfgr')!r} != {stock_tag(spec) if spec else None!r}")
            elif not ours[0].get("quantity") or ours[0]["quantity"] <= 0:
                out.append(f"stock line quantity {ours[0].get('quantity')!r} is not positive")
        elif not any(f.startswith(STOCK_FLAG) for f in flags):
            out.append("no stock line and no flag saying why")
    for o in rb.get("operations") or []:
        if o.get("operation_type") != "Outside Processing" or "lead_time_days" not in o:
            continue
        mine = [f for f in flags if f.startswith(f"op {o.get('seq')} outside processing")]
        # 0 days is never a lead time we write. Over the API an unknown number cannot be sent
        # empty, so Carbon's default 0 shows; that is only acceptable with a flag saying so.
        if o.get("lead_time_days") == 0 and not any("lead time" in f and "Carbon shows 0" in f for f in mine):
            out.append(f"op {o.get('seq')}: outside processing lead time written as 0")
        complete = o.get("supplier_process_id") and o.get("lead_time_days") and o.get("unit_cost") is not None
        if not complete and not mine:
            out.append(f"op {o.get('seq')}: outside processing terms incomplete and not flagged")
    if "approval" in rb and rb.get("approval") is not None:  # the backend writes a release record
        passed, why = carbon_mapping.drawing_review(draft)
        flagged = any(f.startswith(DRAWING_FLAG) for f in flags)
        if passed and flagged:
            out.append("drawing passed review but the release is flagged as not attaching it")
        elif not passed and not flagged:
            out.append(f"drawing not attached and no flag saying why ({why})")
    if documents and rb.get("documents") is not None:
        for name, size in documents.items():
            have = rb["documents"].get(name)
            if have != size:
                out.append(f"document {name}: Carbon has {have!r} bytes, expected {size}")
    return out


def diff(draft: Draft, readback: dict, wc_map: dict[str, str], shop: ShopConfig | None = None,
         documents: dict[str, int] | None = None, mapping: CarbonMapping | None = None) -> list[str]:
    """Differences between the draft and Carbon's read-back. Empty == identical."""
    from mfgr.carbon.floor import diff_floor

    # Keep the unrounded signed draft for approval_record / approval_problems checks inside
    # _extras_diff and diff_floor (neither reads operation times); round only for diff_readback.
    extras = _extras_diff(draft, readback, shop, documents, mapping) + diff_floor(draft, readback, shop, mapping)
    draft = at_carbon_precision(draft)
    rb_diff = diff_readback(draft, readback, wc_map)
    out = rb_diff + extras
    if not rb_diff:
        raw_ops = readback.get("operations") or []
        seqs: list[int | None] = []
        for o in raw_ops if isinstance(raw_ops, list) else []:
            raw_seq = o.get("seq") if isinstance(o, dict) else None
            if raw_seq is not None and not isinstance(raw_seq, bool):
                try:
                    seqs.append(int(raw_seq))
                except (TypeError, ValueError):
                    seqs.append(None)
            else:
                seqs.append(None)
        want = sorted(o.seq for o in draft.routing.operations)
        if seqs != want:
            out.append(f"operation order {seqs} != {want}")
    plan_id = readback.get("inspection_plan_id")
    for o in readback.get("operations") or []:
        if o.get("operation_type") == "Inspection" and (
            not o.get("inspection_document_id") or o.get("inspection_document_id") != plan_id
        ):
            out.append(f"op {o.get('seq')}: inspection operation not linked to the Active inspection plan")
    return out


def preflight(draft: Draft, shop: ShopConfig | None) -> list[str]:
    """Reasons the draft must not be released yet. Empty == releasable."""
    errs: list[str] = []
    retry = draft.status == DraftStatus.failed and draft.approved_by
    if draft.status not in RELEASABLE and not retry:
        errs.append(f"draft status is {draft.status.value}; only an approved draft is released")
    errs += [f"approval: {e}" for e in approval_problems(draft)]
    if open_questions(draft):
        errs.append("routing has open questions: " + "; ".join(open_questions(draft)))
    if not draft.routing.operations:
        errs.append("routing has no operations")
    if (draft.routing.part_number, draft.routing.revision) != (draft.part.part_number, draft.part.revision):
        errs.append("routing is for a different part/revision")
    if (draft.inspection.part_number, draft.inspection.revision) != (draft.part.part_number, draft.part.revision):
        errs.append("inspection plan is for a different part/revision")
    if shop is None:
        errs.append("no shop config given")
    else:
        wcs = {wc.id: wc for wc in shop.work_centers}
        for op in draft.routing.operations:
            wc = wcs.get(op.work_center_id)
            if wc is None:
                errs.append(f"op {op.seq}: work center {op.work_center_id!r} is not in the shop")
            elif wc.process_id != op.process_id:
                errs.append(f"op {op.seq}: process {op.process_id!r} is not run at {op.work_center_id!r}")
    return errs


def _shop_for(backend: CarbonBackend, shop: ShopConfig | None) -> ShopConfig | None:
    if shop is not None:
        return shop
    shop = getattr(backend, "shop", None)
    if shop is not None:
        return shop
    try:
        from mfgr.pipeline import load_shop

        return load_shop()
    except Exception:  # noqa: BLE001 - reported by preflight as "no shop config"
        return None


def _reset_warnings(backend: CarbonBackend) -> None:
    if hasattr(backend, "warnings"):
        try:
            backend.warnings = []  # type: ignore[attr-defined]
        except AttributeError:
            # Read-only warnings property on a custom backend; leave untouched.
            return


def _warnings(backend: CarbonBackend, readback: dict) -> list[str]:
    """What the reviewer and the ERP admin must look at: master-data differences the backend
    saw (never written) plus the flags Carbon carries on the released make method."""
    seen: list[str] = []
    for w in list(getattr(backend, "warnings", None) or []) + list(readback.get("flags") or []):
        if w not in seen:
            seen.append(w)
    return seen


def release(draft: Draft, backend: CarbonBackend, shop: ShopConfig | None = None) -> ReleaseResult:
    shop = _shop_for(backend, shop)
    res = ReleaseResult(draft_id=draft.id, ok=False)
    errs = preflight(draft, shop)
    if errs:
        res.error = "; ".join(errs)
        return res
    hook = getattr(backend, "set_release_context", None)
    calls = 0
    out: dict[str, Any] = {}
    step = "ensure_shop"
    docs: dict[str, int] | None = None
    after: dict[str, Any] = {}
    mm_id: str | None = None
    plan_id: str | None = None
    activated = False
    raw_mapping = getattr(backend, "mapping", None)
    mapping = with_shop(raw_mapping, shop) if isinstance(raw_mapping, CarbonMapping) else None
    try:
        _reset_warnings(backend)
        if hook is not None:
            hook(draft_id=draft.id, shop=shop, inspection_plan_id=None, draft=draft)
        wc_map = backend.ensure_shop(shop); calls += 1
        step = "upsert_part"
        item_id = backend.upsert_part(draft.part); calls += 1
        res.carbon_item_id = item_id
        with _item_lock(item_id):
            attach = getattr(backend, "attach_documents", None)
            if attach is not None:  # item files, not versioned: safe before check_current
                step = "attach_documents"
                docs = attach(item_id, draft); calls += 1

            step = "check_current"
            live = backend.read_back(item_id); calls += 1
            prev_mm = live.get("make_method_id")
            if prev_mm and not diff(draft, live, wc_map, shop, docs, mapping):
                res.carbon_make_method_id = prev_mm
                res.carbon_operation_ids = list(live.get("operation_ids") or [])
                res.carbon_inspection_plan_id = live.get("inspection_plan_id")
                res.warnings = _warnings(backend, live)
                res.documents = docs
                res.calls, res.ok = calls, True
                return res

            step = "draft_make_method"
            mm_id = backend.draft_make_method(item_id); calls += 1
            res.carbon_make_method_id = mm_id
            step = "replace_inspection_plan"
            plan_id = backend.replace_inspection_plan(item_id, list(draft.inspection.characteristics)); calls += 1
            res.carbon_inspection_plan_id = plan_id
            if hook is not None:
                hook(draft_id=draft.id, shop=shop, inspection_plan_id=plan_id, draft=draft)
            step = "replace_operations"
            ops = sorted(draft.routing.operations, key=lambda o: o.seq)
            out["op_ids"] = backend.replace_operations(mm_id, ops, wc_map); calls += 1
            res.carbon_operation_ids = list(out["op_ids"] or [])
            step = "pre_activate_check"
            live_now = backend.read_back(item_id); calls += 1
            if live_now.get("make_method_id") and not diff(draft, live_now, wc_map, shop, docs, mapping):
                res.carbon_make_method_id = live_now.get("make_method_id")
                res.carbon_operation_ids = list(live_now.get("operation_ids") or [])
                res.carbon_inspection_plan_id = live_now.get("inspection_plan_id")
                res.warnings = _warnings(backend, live_now)
                res.documents = docs
                res.calls, res.ok = calls, True
                return res
            if live_now.get("make_method_id") != prev_mm:
                raise RuntimeError(
                    f"active make method changed from {prev_mm!r} to {live_now.get('make_method_id')!r} before activate"
                )
            step = "activate"
            backend.activate(mm_id, plan_id); calls += 1
            activated = True
            step = "read_back"
            after = backend.read_back(item_id); calls += 1
            step = "verify_readback"
            res.calls = calls
            res.carbon_make_method_id = after.get("make_method_id")
            res.carbon_operation_ids = list(after.get("operation_ids") or out.get("op_ids") or [])
            res.carbon_inspection_plan_id = after.get("inspection_plan_id")
            res.warnings = _warnings(backend, after)
            res.documents = docs
            res.readback_diff = diff(draft, after, wc_map, shop, docs, mapping)
            res.ok = not res.readback_diff
            if not res.ok:
                res.error = f"read-back differs from the draft ({len(res.readback_diff)} differences)"
    except Exception as e:  # surfaced to the reviewer, never swallowed
        if mm_id and not res.carbon_make_method_id:
            res.carbon_make_method_id = mm_id
        if plan_id and not res.carbon_inspection_plan_id:
            res.carbon_inspection_plan_id = plan_id
        if out.get("op_ids") and not res.carbon_operation_ids:
            res.carbon_operation_ids = list(out["op_ids"])
        warnings = _warnings(backend, after if isinstance(after, dict) else {})
        if activated and mm_id:
            deact = getattr(backend, "deactivate", None) or getattr(backend, "rollback", None)
            if callable(deact):
                try:
                    try:
                        deact(mm_id, plan_id)
                    except TypeError:
                        deact(mm_id)
                    calls += 1
                    warnings.append(f"rollback_performed: deactivated ({mm_id}, {plan_id}) after {step} failure")
                except Exception as rb_exc:  # noqa: BLE001 - preserve primary release error
                    warnings.append(f"rollback_failed: {type(rb_exc).__name__}: {rb_exc}")
            else:
                warnings.append(
                    f"partial_state: activated make_method={mm_id!r} inspection_plan={plan_id!r} before {step} failure"
                )
        elif mm_id or plan_id:
            warnings.append(
                f"partial_state: orphaned Draft make_method={mm_id!r} inspection_plan={plan_id!r} "
                f"left unactivated after {step} failure"
            )
        res.calls = calls
        res.error = f"{step}: {type(e).__name__}: {e}"
        res.warnings = warnings
        res.documents = docs
        return res
    return res
