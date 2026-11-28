"""STEP in -> Draft out.

``run`` chains the four drafting stages from docs/CONTRACTS.md:

    geometry.analyze -> routing.draft_routing -> inspection.draft_plan -> drawing.draft_drawing

Every stage's output is written as JSON into ``out_dir`` so a run can be
inspected (and diffed) stage by stage. Stages are pluggable through
:class:`Stages` so tests and alternative implementations can be injected
without touching the module packages.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from pydantic import BaseModel

from mfgr.model import (
    Draft,
    DraftStatus,
    Drawing,
    InspectionPlan,
    PartGeometry,
    PartInput,
    Requirement,
    Routing,
    ShopConfig,
)

AnalyzeFn = Callable[[str, str], PartGeometry]
RoutingFn = Callable[..., Routing]  # (part, geo, shop, history=None)
InspectionFn = Callable[[PartInput, PartGeometry, Routing], InspectionPlan]
DrawingFn = Callable[[PartInput, str, PartGeometry, InspectionPlan, str], Drawing]
ShopFn = Callable[[], ShopConfig]

#: stage name -> output file name inside out_dir
STAGE_FILES = {
    "geometry": "geometry.json",
    "routing": "routing.json",
    "inspection": "inspection.json",
    "drawing": "drawing.json",
}
STAGE_ORDER = ("geometry", "routing", "inspection", "drawing")


class PipelineError(RuntimeError):
    """A stage failed. ``stage`` names which one."""

    def __init__(self, stage: str, cause: BaseException):
        super().__init__(f"{stage} stage failed: {cause}")
        self.stage = stage
        self.cause = cause


# ---------- default stage implementations (imported lazily) ----------

def _analyze(step_path: str, out_dir: str) -> PartGeometry:
    from mfgr.geometry import analyze

    return analyze(step_path, out_dir)


def _draft_routing(part: PartInput, geo: PartGeometry, shop: ShopConfig,
                   history: list[dict] | None = None) -> Routing:
    from mfgr.routing import draft_routing

    return draft_routing(part, geo, shop, history)


def _draft_plan(part: PartInput, geo: PartGeometry, routing: Routing) -> InspectionPlan:
    from mfgr.inspection import draft_plan

    return draft_plan(part, geo, routing)


def _draft_drawing(part: PartInput, step_path: str, geo: PartGeometry,
                   plan: InspectionPlan, out_dir: str) -> Drawing:
    from mfgr.drawing import draft_drawing

    # the part's own notes (datums, finish, weld) go on the sheet after the general notes
    return draft_drawing(part, step_path, geo, plan, out_dir, notes=list(part.notes))


def part_from_meta(meta: dict, step_path: str) -> PartInput:
    """A part meta file (examples/hero/*.meta.json shape) as the PartInput: its print
    tolerances become `requirements`, its notes `notes`."""
    reqs = [Requirement(feature=t["feature"], nominal=float(t["nominal"]), plus=float(t.get("plus", 0.0)),
                        minus=float(t.get("minus", 0.0)), unit=t.get("unit", "mm"), critical=bool(t.get("critical")),
                        note=t.get("note"))
            for t in meta.get("tolerances", []) if t.get("nominal") is not None]
    return PartInput(part_number=meta["part_number"], revision=meta.get("revision", "A"),
                     description=meta.get("description", ""), material=meta.get("material"),
                     quantity=meta.get("quantity"), finish=meta.get("finish"), step_path=str(step_path),
                     requirements=reqs, notes=[str(n) for n in meta.get("notes", [])])


def load_shop() -> ShopConfig:
    """The configured shop: ``MFGR_SHOP_CONFIG`` (a ShopConfig JSON file) or the demo shop."""
    path = os.environ.get("MFGR_SHOP_CONFIG")
    if path:
        return ShopConfig.model_validate_json(Path(path).read_text(encoding="utf-8"))
    from mfgr.routing.shop import demo_shop

    return demo_shop()


def load_history() -> list[dict] | None:
    """Calibration history: ``MFGR_HISTORY_FILE`` (JSONL written by ``python -m mfgr.shopio history``)
    or None. Rows marked ``source: engineer_edit`` are used only with ``MFGR_HISTORY_EDITS=1``."""
    path = os.environ.get("MFGR_HISTORY_FILE")
    if not path:
        return None
    from mfgr.shopio.history_csv import load_history as _load

    rows = _load(path, include_edits=os.environ.get("MFGR_HISTORY_EDITS") == "1")
    return rows or None


@dataclass
class Stages:
    """The pluggable stage functions. Replace any field to inject a fake."""

    analyze: AnalyzeFn = _analyze
    draft_routing: RoutingFn = _draft_routing
    draft_plan: InspectionFn = _draft_plan
    draft_drawing: DrawingFn = _draft_drawing
    shop: ShopFn = load_shop
    history: Callable[[], list[dict] | None] = load_history

    def with_(self, **kw) -> "Stages":
        return replace(self, **kw)


DEFAULT_STAGES = Stages()


def _save(out: Path, stage: str, obj: BaseModel) -> None:
    (out / STAGE_FILES[stage]).write_text(obj.model_dump_json(indent=2), encoding="utf-8")


def _call(stage: str, fn, *args):
    try:
        return fn(*args)
    except PipelineError:
        raise
    except Exception as e:  # noqa: BLE001 - re-raised with the stage name
        raise PipelineError(stage, e) from e


def run(part: PartInput, out_dir: str | os.PathLike, stages: Stages | None = None,
        draft_id: str | None = None, shop: ShopConfig | None = None) -> Draft:
    """Draft a part from scratch: all four stages."""
    st = stages or DEFAULT_STAGES
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    geo = _call("geometry", st.analyze, part.step_path, str(out))
    _save(out, "geometry", geo)
    return _finish(part, geo, out, st, draft_id or uuid.uuid4().hex[:12], shop)


def redraft(draft: Draft, out_dir: str | os.PathLike, stages: Stages | None = None,
            shop: ShopConfig | None = None) -> Draft:
    """Re-run routing, inspection and drawing for ``draft.part`` (e.g. after the engineer
    answered a question). Geometry does not depend on the answers, so it is reused."""
    st = stages or DEFAULT_STAGES
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    new = _finish(draft.part, draft.geometry, out, st, draft.id, shop)
    return new.model_copy(update={"edits": list(draft.edits)})


def redraw(draft: Draft, out_dir: str | os.PathLike, stages: Stages | None = None) -> Drawing:
    """Re-run only the drawing stage (after the inspection plan changed)."""
    st = stages or DEFAULT_STAGES
    out = Path(out_dir)
    drawing = _call("drawing", st.draft_drawing, draft.part, draft.part.step_path,
                    draft.geometry, draft.inspection, str(out))
    _save(out, "drawing", drawing)
    return drawing


def _finish(part: PartInput, geo: PartGeometry, out: Path, st: Stages, draft_id: str,
            shop: ShopConfig | None) -> Draft:
    shop = shop or _call("shop", st.shop)
    routing = _call("routing", st.draft_routing, part, geo, shop, st.history())
    _save(out, "routing", routing)
    plan = _call("inspection", st.draft_plan, part, geo, routing)
    _save(out, "inspection", plan)
    drawing = _call("drawing", st.draft_drawing, part, part.step_path, geo, plan, str(out))
    _save(out, "drawing", drawing)
    draft = Draft(id=draft_id, part=part, geometry=geo, routing=routing, inspection=plan,
                  drawing=drawing, status=DraftStatus.drafted)
    (out / "draft.json").write_text(draft.model_dump_json(indent=2), encoding="utf-8")
    return draft


def load_stage(out_dir: str | os.PathLike, stage: str) -> dict:
    return json.loads((Path(out_dir) / STAGE_FILES[stage]).read_text(encoding="utf-8"))
