"""Release one hero part into the Carbon test instance, through the real pipeline.

STEP (examples/hero) -> mfgr.pipeline.run (geometry, routing, inspection, drawing)
-> approved through the API's approve flow (mfgr.api.service.Service.approve) by a named
test approver -> mfgr.carbon.release with DbBackend. The script never stamps an approval
itself: the approver is ``$OT_TEST_APPROVER`` (default "Test Approver"), and lines the
pipeline flagged are accepted only with ``--accept-flags "<reason>"``, each one recorded
with that reason under the approver's name. Without it a flagged draft is not released.

Run in WSL on the test machine (the Carbon Postgres is on 127.0.0.1 there):
    uv run python testbench/carbon/release_hero.py [robot_elbow_bracket] [--accept-flags "<reason>"]
    uv run python testbench/carbon/release_hero.py --dry-run   # approve only, no Carbon write

Prints the part number, the Carbon item id, the ERP path to open, and any open
questions the routing raised (a draft with open questions is not released).
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import inspect
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERO = ROOT / "examples" / "hero"
sys.path.insert(0, str(HERO))


# Reviewer answers for questions the routing raised on a hero part (shop material code; the
# finish spec kept with its anodize call-out so it is not read as a separate finish).
ANSWERS = {
    "robot_elbow_bracket": {"material": "AL6061-T6",
                            "finish": "Clear anodize (MIL-A-8625 Type II Class 1)"},
}


def dsn() -> str:
    if os.environ.get("CARBON_DSN"):
        return os.environ["CARBON_DSN"]
    env = Path(os.environ.get("MFGR_CARBON_STATE", Path.home() / ".mfgr-carbon")) / ".env"
    if not env.exists():
        raise SystemExit("no CARBON_DSN (run testbench/carbon/up.sh first)")
    for line in env.read_text().splitlines():
        if line.startswith("CARBON_DSN="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("no CARBON_DSN (run testbench/carbon/up.sh first)")


DEFAULT_APPROVER = "Test Approver"


def approver_name() -> str:
    return os.environ.get("OT_TEST_APPROVER", "").strip() or DEFAULT_APPROVER


def approve_via_api(draft, approver: str, accept_reason: str | None, store_path: Path,
                    answers: dict | None = None, stages=None, without_drawing: bool = False):
    """``draft`` reviewed and approved by ``approver`` through the API (``Service.answer`` for
    the questions the pipeline raised, then ``Service.approve``): the same flags, reasons and
    confirmations the web review asks for, and the signed content hash. Returns (approved
    draft, None) or (None, what is left open)."""
    import uuid

    from mfgr import pipeline
    from mfgr.api.service import Conflict, Invalid, Service, flags
    from mfgr.api.store import Store
    from mfgr.model import DraftStatus

    store_path.parent.mkdir(parents=True, exist_ok=True)
    unique_store_path = store_path.parent / f"approval-{uuid.uuid4().hex[:8]}.sqlite"
    store = Store(unique_store_path)
    try:
        svc = Service(store=store, data_dir=store_path.parent / "api",
                      stages=stages or pipeline.DEFAULT_STAGES)
        # A new review record each run (the store keeps every approval: who, when, which lines, why).
        fresh = draft.model_copy(update={"id": f"{draft.id}-{uuid.uuid4().hex[:6]}", "status": DraftStatus.in_review,
                                         "approved_by": None, "approved_at": None, "approval_sha256": None})
        svc.store.insert_draft(fresh)
        if fresh.routing.questions and answers:
            print("REVIEWER ANSWERS (not in the part meta; entered through the API's answer flow):")
            for q in fresh.routing.questions:
                print("  ?", q)
            for k, v in answers.items():
                print(f"  = part.{k}: {getattr(fresh.part, k)!r} -> {v!r}")
            try:
                fresh = svc.answer(fresh.id, answers, approver)
            except (Conflict, Invalid) as e:
                print(f"answer refused: {e}")
                return None, list(fresh.routing.questions)
            print(f"redrafted: {len(fresh.routing.operations)} operations, "
                  f"{len(fresh.inspection.characteristics)} characteristics")
        if fresh.routing.questions:
            print("OPEN QUESTIONS (not released):")
            for q in fresh.routing.questions:
                print("  -", q)
            return None, list(fresh.routing.questions)
        open_flags = flags(fresh)
        for f in open_flags:
            print(f"  flagged {f['ref']:<14} {f['label'][:60]}  ({'; '.join(f['reasons'])[:80]})")
        accept = []
        if open_flags:
            if not accept_reason:
                return None, open_flags
            accept = [{"ref": f["ref"], "reason": accept_reason, "confirm": True} for f in open_flags]
        try:
            approved = svc.approve(fresh.id, approver, accept=accept, reason=accept_reason,
                                   without_drawing=without_drawing)
        except (Conflict, Invalid) as e:
            print(f"approval refused: {e}")
            return None, open_flags
        print(f"approved by {approved.approved_by} at {approved.approved_at} "
              f"(sha256 {approved.approval_sha256[:12]}, {len(accept)} flagged line(s) accepted; "
              f"record in {unique_store_path})")
        return approved, None
    finally:
        store.close()


def provenance(name: str, shop) -> dict:
    """Where the draft's inputs came from, printed with every release so the Carbon record can
    be traced to what the product shows. No synthetic history is ever added here."""
    hist = os.environ.get("MFGR_HISTORY_FILE")
    return {"meta": f"examples/hero/{name}.meta.json via pipeline.part_from_meta",
            "shop": f"{shop.name} ({'MFGR_SHOP_CONFIG' if os.environ.get('MFGR_SHOP_CONFIG') else 'demo shop'})",
            "history": f"MFGR_HISTORY_FILE {hist}" if hist else "none (no MFGR_HISTORY_FILE, no synthetic history)",
            "pipeline": "mfgr.pipeline.run, default stages"}


MAPPING = Path(__file__).resolve().parent / "mapping.test-instance.json"


def mapping_path() -> Path:
    """``$MFGR_CARBON_MAPPING``, else the test instance's committed mapping (the demo shop's
    AL6061-T6 -> the AL6061-T6-PLATE Material item that seed_test_material.py creates)."""
    return Path(os.environ.get("MFGR_CARBON_MAPPING") or MAPPING)


def stock_preview(draft, shop, be) -> str:
    """What the release would write as the stock line, read from Carbon without writing."""
    from mfgr.carbon.mapping import stock_quantity, stock_spec

    spec, flag = stock_spec(draft, shop)
    if spec is None:
        return f"no stock line: {flag}"
    readable = be.mapping.materials.get(spec["material_code"])
    if not readable:
        return f"no stock line: material {spec['material_code']} is not mapped in {mapping_path()}"
    with be.tx():
        item, flag = be.material_item(readable)
    if item is None:
        return f"no stock line: {flag}"
    qty = stock_quantity(spec, item["unitOfMeasureCode"])
    if qty is None:
        return f"no stock line: {readable} is counted in {item['unitOfMeasureCode']!r}"
    return (f"stock line: {qty} {item['unitOfMeasureCode']} of {readable} ({item['id']}) per part, "
            f"{spec['stock']} {' x '.join(f'{x:g}' for x in spec['size_mm'])} mm; no stock flag")


def _source_hash(module_name: str) -> str:
    """SHA-256 of the generator module source for staleness detection."""
    mod = importlib.import_module(module_name)
    src = inspect.getsource(mod)
    return hashlib.sha256(src.encode()).hexdigest()


def draft_hero(name: str):
    """(draft, shop) for a hero part through the product path: the real part meta via
    ``pipeline.part_from_meta``, ``pipeline.run`` with the configured (demo) shop and no
    synthetic history. Not approved."""
    from mfgr import pipeline

    meta = json.loads((HERO / f"{name}.meta.json").read_text())
    out = ROOT / "out" / "hero" / name
    out.mkdir(parents=True, exist_ok=True)
    step = out / f"{name}.step"
    hash_file = out / f"{name}.step.hash"
    current_hash = _source_hash(name)
    stale = not step.exists() or not hash_file.exists() or hash_file.read_text().strip() != current_hash
    if stale:
        from _common import save, valid

        shape = importlib.import_module(name).build()
        if not valid(shape):
            raise SystemExit(f"{name}: generated shape is not valid")
        step = save(shape, name, out)
        hash_file.write_text(current_hash)

    part = pipeline.part_from_meta(meta, str(step))
    shop = pipeline.load_shop()
    for k, v in provenance(name, shop).items():
        print(f"input {k}: {v}")
    draft = pipeline.run(part, out / "draft", shop=shop)
    ops = sorted(draft.routing.operations, key=lambda o: o.seq)
    print(f"part {part.part_number} rev {part.revision}: {len(ops)} operations, "
          f"{len(draft.inspection.characteristics)} characteristics")
    for o in ops:
        print(f"  op {o.seq:>3} {o.work_center_id:<10} setup {o.setup_min:6.1f} min  "
              f"run {o.run_min_per_part:6.2f} min/pc  {o.description}")
    return draft, shop


def hero_draft(name: str, approver: str | None = None, accept_reason: str | None = None, drafted=None,
               without_drawing: bool = False):
    """(approved draft, shop): :func:`draft_hero`, then the API's answer and approve flow.
    (None, shop) when questions or flags are left open."""
    draft, shop = drafted or draft_hero(name)
    out = ROOT / "out" / "hero" / name
    approved, left = approve_via_api(draft, approver or approver_name(), accept_reason,
                                     out / "approval.sqlite", answers=ANSWERS.get(name),
                                     without_drawing=without_drawing)
    if approved is None:
        print(f"NOT APPROVED: {len(left or [])} question(s) or flagged line(s) open. Review them, or rerun "
              "with --accept-flags \"<reason>\" to accept flagged lines as drafted under the approver's name.")
    return approved, shop


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("name", nargs="?", default="robot_elbow_bracket")
    ap.add_argument("--accept-flags", metavar="REASON", default=None,
                    help="accept every flagged line as drafted, with this reason, as the named approver")
    ap.add_argument("--without-drawing", action="store_true",
                    help="approve as a release without the drawing (STEP and inspection plan), as the web "
                         "review does when the generated sheet has not passed its checks")
    ap.add_argument("--dry-run", action="store_true", help="draft and approve only; write nothing to Carbon")
    a = ap.parse_args(argv)
    name = a.name

    if not re.fullmatch(r"[a-z0-9_]+", name):
        raise SystemExit(f"invalid part name {name!r}: must match [a-z0-9_]+")

    from mfgr.carbon.db_backend import DbBackend
    from mfgr.carbon.mapping import load_mapping
    from mfgr.carbon.release import release
    from mfgr.model import approval_problems

    # Mapping: $MFGR_CARBON_MAPPING, else the committed test-instance mapping (nothing created;
    # the hero's work centers exist from its first release). Storage: the test instance's own
    # key, so the drawing and STEP land in the item's Files tab.
    mapping = load_mapping(mapping_path())
    print(f"input mapping: {mapping_path()}")
    key_file = Path(os.environ.get("MFGR_CARBON_STATE", Path.home() / ".mfgr-carbon")) / "secrets" / "service_role_key"
    key = key_file.read_text().strip() if key_file.exists() else None

    storage_url = os.environ.get("MFGR_CARBON_STORAGE_URL") or None
    if storage_url and storage_url.startswith("http://"):
        from urllib.parse import urlparse
        parsed = urlparse(storage_url)
        if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise SystemExit(
                f"refusing plaintext (http://) storage URL to non-loopback host {parsed.hostname!r}; "
                "use https:// or set MFGR_CARBON_STORAGE_URL to a loopback address"
            )

    def backend():
        return DbBackend(dsn(), storage_url=storage_url if key else None,
                         service_key=key, test_instance=True, mapping=mapping)

    drafted = draft_hero(name)
    if a.dry_run:
        with backend() as be:  # read only
            print(stock_preview(*drafted, be))
    approved, shop = hero_draft(name, accept_reason=a.accept_flags, drafted=drafted,
                                without_drawing=a.without_drawing)
    if approved is None:
        return 2
    problems = approval_problems(approved)
    if problems:  # release() refuses these too; say so before connecting
        print("approval problems:", problems)
        return 2
    if a.dry_run:
        print("dry run: approved, not released")
        return 0
    part = approved.part
    with backend() as be:
        r = release(approved, be, shop=shop)
    print(json.dumps({"ok": r.ok, "part_number": part.part_number, "item_id": r.carbon_item_id,
                      "make_method_id": r.carbon_make_method_id,
                      "inspection_plan_id": r.carbon_inspection_plan_id,
                      "operations": len(r.carbon_operation_ids), "calls": r.calls,
                      "error": r.error, "readback_diff_count": len(r.readback_diff),
                      "readback_diff": r.readback_diff, "warnings": r.warnings},
                     indent=2))
    if r.ok:
        print(f"ERP path: /x/part/{r.carbon_item_id}")
    if r.readback_diff:
        print(f"read-back verification failed: {len(r.readback_diff)} difference(s)")
        return 1
    if r.warnings:
        print(f"release completed with {len(r.warnings)} warning(s)")
        return 1
    return 0 if r.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
