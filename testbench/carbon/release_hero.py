"""Release one hero part into the Carbon test instance, through the real pipeline.

STEP (examples/hero) -> mfgr.pipeline.run (geometry, routing, inspection, drawing)
-> approved by this script as the reviewer -> mfgr.carbon.release with DbBackend.

Run in WSL on the test machine (the Carbon Postgres is on 127.0.0.1 there):
    uv run python testbench/carbon/release_hero.py [robot_elbow_bracket]

Prints the part number, the Carbon item id, the ERP path to open, and any open
questions the routing raised (a draft with open questions is not released).
"""

from __future__ import annotations

import importlib
import json
import os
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
    for line in env.read_text().splitlines():
        if line.startswith("CARBON_DSN="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("no CARBON_DSN (run testbench/carbon/up.sh first)")


def hero_draft(name: str, approver: str = "testbench/release_hero.py"):
    """(approved draft, shop) for a hero part through the real pipeline, or (None, shop) when
    the routing still has open questions."""
    from mfgr import pipeline
    from mfgr.model import DraftStatus, PartInput

    meta = json.loads((HERO / f"{name}.meta.json").read_text())
    out = ROOT / "out" / "hero" / name
    out.mkdir(parents=True, exist_ok=True)
    step = out / f"{name}.step"
    if not step.exists():
        from _common import save, valid

        shape = importlib.import_module(name).build()
        if not valid(shape):
            raise SystemExit(f"{name}: generated shape is not valid")
        step = save(shape, name, out)

    part = PartInput(part_number=meta["part_number"], revision=meta.get("revision", "A"),
                     description=meta.get("description", ""), material=meta.get("material"),
                     quantity=meta.get("quantity"), finish=meta.get("finish"), step_path=str(step))
    shop = pipeline.load_shop()
    stages = None
    import mfgr.drawing
    if not hasattr(mfgr.drawing, "draft_drawing"):
        # The drawing generator is not on this branch yet. Carbon does not store the drawing,
        # so the release only needs routing + inspection; the drawing record is a marked stub.
        from mfgr.model import Confidence, Drawing

        def no_drawing(p, _step, _geo, _plan, _out):
            return Drawing(part_number=p.part_number, revision=p.revision, views=[], dimensions=[],
                           svg_path="", pdf_path="", dxf_path="", checks={"drawing_generated": False},
                           confidence=Confidence(score=0.0, ready=False,
                                                 reasons=["drawing stage not on this branch"]))
        stages = pipeline.DEFAULT_STAGES.with_(draft_drawing=no_drawing)
        print("note: no drawing generator on this branch; drawing record is a stub")
    draft = pipeline.run(part, out / "draft", stages=stages, shop=shop)
    ops = sorted(draft.routing.operations, key=lambda o: o.seq)
    print(f"part {part.part_number} rev {part.revision}: {len(ops)} operations, "
          f"{len(draft.inspection.characteristics)} characteristics")
    for o in ops:
        print(f"  op {o.seq:>3} {o.work_center_id:<10} setup {o.setup_min:6.1f} min  "
              f"run {o.run_min_per_part:6.2f} min/pc  {o.description}")
    if draft.routing.questions and ANSWERS.get(name):
        # The engineer's answers to the questions (same meaning, in the shop's terms); redraft
        # through the pipeline so routing and inspection are recomputed, not patched.
        print("questions raised, answered as the reviewer:")
        for q in draft.routing.questions:
            print("  ?", q)
        fix = ANSWERS[name]
        for k, v in fix.items():
            print(f"  = {k}: {getattr(part, k)!r} -> {v!r}")
        draft = pipeline.redraft(draft.model_copy(update={"part": part.model_copy(update=fix)}),
                                 out / "draft", stages=stages, shop=shop)
        print(f"redrafted: {len(draft.routing.operations)} operations, "
              f"{len(draft.inspection.characteristics)} characteristics")
    if draft.routing.questions:
        print("OPEN QUESTIONS (not released):")
        for q in draft.routing.questions:
            print("  -", q)
        return None, shop
    return draft.model_copy(update={"status": DraftStatus.approved, "approved_by": approver}), shop


def main(name: str) -> int:
    from mfgr.carbon.db_backend import DbBackend
    from mfgr.carbon.release import release

    approved, shop = hero_draft(name)
    if approved is None:
        return 2
    part = approved.part
    # Mapping: $MFGR_CARBON_MAPPING if set (else nothing mapped, nothing created; the hero's work
    # centers already exist from its first release). Storage: the test instance's own key, so the
    # drawing and STEP land in the item's Files tab.
    key_file = Path(os.environ.get("MFGR_CARBON_STATE", Path.home() / ".mfgr-carbon")) / "secrets" / "service_role_key"
    key = key_file.read_text().strip() if key_file.exists() else None
    with DbBackend(dsn(), storage_url="http://127.0.0.1:54321/storage/v1" if key else None,
                   service_key=key, test_instance=True) as be:
        r = release(approved, be, shop=shop)
        with be.tx():
            scales = be._q("SELECT column_name, numeric_precision, numeric_scale FROM "
                           "information_schema.columns WHERE table_name = 'methodOperation' AND "
                           "column_name IN ('setupTime', 'laborTime', 'machineTime')")
        print("Carbon time columns:", scales)
    print(json.dumps({"ok": r.ok, "part_number": part.part_number, "item_id": r.carbon_item_id,
                      "make_method_id": r.carbon_make_method_id,
                      "inspection_plan_id": r.carbon_inspection_plan_id,
                      "operations": len(r.carbon_operation_ids), "calls": r.calls,
                      "error": r.error, "readback_diff": r.readback_diff[:10], "warnings": r.warnings},
                     indent=2))
    if r.ok:
        print(f"ERP path: /x/part/{r.carbon_item_id}")
    return 0 if r.ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "robot_elbow_bracket"))
