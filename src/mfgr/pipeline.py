"""STEP in -> Draft out.

``run`` chains the four drafting stages from docs/CONTRACTS.md:

    geometry.analyze -> routing.draft_routing -> inspection.draft_plan -> drawing.draft_drawing

Every stage's output is written as JSON into ``out_dir`` so a run can be
inspected (and diffed) stage by stage. Stages are pluggable through
:class:`Stages` so tests and alternative implementations can be injected
without touching the module packages.
"""

from __future__ import annotations

import contextvars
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
    PrintSpec,
    Requirement,
    Routing,
    ShopConfig,
    TitleBlockOptions,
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


#: sheet options from the shop for the drawing stage of the current run (title-block extras,
#: DRAFT watermark, neutral output metadata); set by _finish, read by the default stage
DRAWING_OPTIONS: contextvars.ContextVar[dict] = contextvars.ContextVar("DRAWING_OPTIONS", default={})


def _draft_drawing(part: PartInput, step_path: str, geo: PartGeometry,
                   plan: InspectionPlan, out_dir: str) -> Drawing:
    from mfgr.drawing import draft_drawing

    # the part's own notes (datums, finish, weld) go on the sheet after the general notes
    opts = DRAWING_OPTIONS.get()
    if opts:
        return draft_drawing(part, step_path, geo, plan, out_dir, notes=list(part.notes), options=opts)
    return draft_drawing(part, step_path, geo, plan, out_dir, notes=list(part.notes))


def part_from_meta(meta: dict, step_path: str) -> PartInput:
    """A part meta file (examples/hero/*.meta.json shape) as the PartInput: its print
    tolerances become `requirements`, its notes `notes`."""
    reqs = [Requirement(feature=t["feature"], nominal=float(t["nominal"]), plus=float(t.get("plus", 0.0)),
                        minus=float(t.get("minus", 0.0)), unit=t.get("unit", "mm"), critical=bool(t.get("critical")),
                        note=t.get("note"))
            for t in meta.get("tolerances", []) if t.get("nominal") is not None]
    extra = {}
    if isinstance(meta.get("print"), dict):  # a printed part's print spec (mfgr.families.printing)
        extra["print_spec"] = PrintSpec.model_validate(meta["print"])
    for k in ("process_family", "mass_kg"):
        if meta.get(k) not in (None, ""):
            extra[k] = meta[k]
    return PartInput(part_number=meta["part_number"], revision=meta.get("revision", "A"),
                     description=meta.get("description", ""), material=meta.get("material"),
                     quantity=meta.get("quantity"), finish=meta.get("finish"), step_path=str(step_path),
                     requirements=reqs, notes=[str(n) for n in meta.get("notes", [])], **extra)


def load_print_times() -> dict | None:
    """Imported slicer times (mfgr.families.slicer_times), or None. A file that cannot be
    read is logged and left out: the per-mass estimate stands, and says it is an estimate."""
    from mfgr.families.slicer_times import SlicerTimesError, configured_path, load_configured

    try:
        return load_configured()
    except (OSError, ValueError, SlicerTimesError) as e:
        import logging

        logging.getLogger(__name__).warning("print times file %s not read (%s); per-mass estimates used",
                                            configured_path(), e)
        return None


def load_shop() -> ShopConfig:
    """The configured shop file (``MFGR_SHOP_CONFIG``, else ``$MFGR_DATA_DIR/shop.json``,
    seeded from the demo shop on first use), or the demo shop. See :mod:`mfgr.shopconf.store`."""
    from mfgr.shopconf.store import load_shop as _load

    return _load()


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
    shop = shop or _call("shop", st.shop)
    geo = _geometry(part, out, st, shop)
    _save(out, "geometry", geo)
    return _finish(part, geo, out, st, draft_id or uuid.uuid4().hex[:12], shop)


def _prepare(step_path: str, out: Path, mode: str, thickness: float | None = None) -> str:
    from mfgr.geometry import prepare

    return prepare(step_path, str(out), mode, thickness)


def _geometry(part: PartInput, out: Path, st: Stages, shop: ShopConfig) -> PartGeometry:
    """Analyse the model as its family needs it (mfgr.families): a shell modelled as a surface
    is thickened to its declared laminate thickness first; a stacked sandwich routed as a panel
    is fused into the one panel it is; a bought item whose model cannot be analysed still gets
    its receiving plan (with the envelope unknown)."""
    from mfgr.families import resolve_family, stacked_bodies

    try:
        geo = st.analyze(part.step_path, str(out))
    except Exception as e:  # noqa: BLE001 - families recover two cases below, the rest re-raise
        if part.shell_thickness_mm and "no solid body" in str(e):
            thick = _call("geometry", _prepare, part.step_path, out, "thicken", part.shell_thickness_mm)
            return _call("geometry", st.analyze, thick, str(out))
        if part.make_buy == "buy":
            return _envelope_unknown(part, str(e))
        raise PipelineError("geometry", e) from e
    family, _ = resolve_family(part, geo, shop)
    if family == "routed_panel" and geo.bodies > 1 and stacked_bodies(geo):
        try:
            fused = _prepare(part.step_path, out, "fuse")
            fgeo = st.analyze(fused, str(out))
            return fgeo.model_copy(update={"members": geo.members})
        except Exception as e:  # noqa: BLE001 - the stack is drafted as it is, and says so
            return geo.model_copy(update={"warnings": geo.warnings + [
                f"the stacked bodies could not be fused into one panel ({e}); holes may be read once per layer"]})
    return geo


def _envelope_unknown(part: PartInput, why: str) -> PartGeometry:
    from mfgr.model import BBox, StockKind, Vec3

    zero = Vec3(x=0.0, y=0.0, z=0.0)
    return PartGeometry(source_file=part.step_path, bbox=BBox(min=zero, max=zero), volume_mm3=0.0,
                        surface_area_mm2=0.0, face_count=0, is_rotational=False, is_sheet_metal=False,
                        stock=StockKind.bar_rect, stock_size_mm=(0.0, 0.0, 0.0), removed_volume_mm3=0.0,
                        features=[], warnings=[f"bought item: the model could not be analysed ({why}); "
                                               "the receiving plan does not need it"])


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
    if not draft.drawing.required:  # a bought item has no drawing
        return draft.drawing
    fac = faceted_drawing(draft.part, draft.geometry)
    if fac is not None:
        _save(out, "drawing", fac)
        return fac
    sheet_part, step = drawing_inputs(draft.part, draft.geometry, draft.routing)
    try:
        shop = st.shop()
    except Exception:  # noqa: BLE001 - the sheet is redrawn without the shop's extras, and the log says so
        import logging

        logging.getLogger(__name__).warning("redraw of %s: shop not loaded; title-block extras left out", draft.id)
        shop = None
    token = DRAWING_OPTIONS.set(drawing_options(draft.part, draft.geometry, shop))
    try:
        drawing = _call("drawing", st.draft_drawing, sheet_part, step, draft.geometry, draft.inspection, str(out))
    finally:
        DRAWING_OPTIONS.reset(token)
    _save(out, "drawing", drawing)
    return drawing


FACETED_NO_SHEET = ("faceted model: no sheet is drafted from mesh facets (every triangle edge would print as "
                    "a line); attach the shop's drawing, or submit the native CAD model")


def faceted_drawing(part: PartInput, geo: PartGeometry) -> Drawing | None:
    """A mesh-derived solid gets no generated sheet: projecting thousands of facets is slow
    and the result is unreadable. The drawing is left not ready, with the way out."""
    from mfgr.model import Confidence

    if not any(w.startswith("faceted model") for w in geo.warnings):
        return None
    return Drawing(part_number=part.part_number, revision=part.revision, views=[], dimensions=[], svg_path="",
                   pdf_path="", dxf_path="", checks={"sheet_drafted": False},
                   confidence=Confidence(score=0.0, ready=False, reasons=[FACETED_NO_SHEET]))


def layer_stack_note(geo: PartGeometry) -> str | None:
    """A fused sandwich panel's layers from the model's bodies, outside in: the stack a full
    section at the sheet scale is too thin to show. None when the part is not a stack."""
    from mfgr.families import stacked_bodies

    if len(geo.members) < 2 or not stacked_bodies(geo):
        return None
    s = geo.bbox.size
    ax = min(range(3), key=lambda k: s[k])
    key = "xyz"[ax]
    layers = sorted(geo.members, key=lambda m: getattr(m.bbox.min, key))
    ts = [f"{m.thickness_mm:.2f}".rstrip("0").rstrip(".") for m in layers]
    names = ["SKIN" if i in (0, len(layers) - 1) else "CORE" for i in range(len(layers))]
    return "PANEL LAYERS PER MODEL: " + " / ".join(f"{t} {n}" for t, n in zip(ts, names))


def drawing_inputs(part: PartInput, geo: PartGeometry, routing: Routing | None = None) -> tuple[PartInput, str]:
    """The part as the sheet prints it (a DXF-controlled outline adds its note; a printed
    part its print-settings block) and the model the sheet is drawn from (the prepared one:
    a fused panel or a thickened shell)."""
    from mfgr.families.plans import outline_note

    notes = list(part.notes)
    if routing is not None and routing.print_spec is not None:
        from mfgr.families.printing import print_note

        notes.append(print_note(routing))
    stack = layer_stack_note(geo)
    if stack:
        notes.append(stack)
    if part.dxf_controlled:
        notes.append(outline_note(part))
    sheet_part = part if notes == list(part.notes) else part.model_copy(update={"notes": notes})
    src = Path(geo.source_file or "")
    step = str(src) if src.name.startswith("prepared_") and src.is_file() else part.step_path
    return sheet_part, step


def drawing_options(part: PartInput, geo: PartGeometry, shop: ShopConfig | None) -> dict:
    """The shop's sheet options for this part: extra title-block fields (owner / IP holder,
    mass, variant, project), the DRAFT watermark and neutral PDF metadata. Empty == none."""
    from mfgr.families import is_machined, resolve_family

    family, _ = resolve_family(part, geo, shop)
    base: dict = {} if is_machined(family, shop) else {"family": family}
    tb = (shop.title_block if shop is not None else None) or TitleBlockOptions()
    extra: list[tuple[str, str]] = []
    if tb.owner:
        extra.append(("OWNER / IP", tb.owner))
    if tb.show_project and part.project:
        extra.append(("PROJECT", part.project))
    if tb.show_variant:
        extra.append(("VARIANT", part.variant or "-"))
    if tb.show_mass:
        mass = part.mass_kg
        if mass is None and geo.volume_mm3 > 0 and part.material:
            from mfgr.routing.shop import resolve_material

            m = resolve_material(part.material, shop)
            mass = geo.volume_mm3 / 1e6 * m.density_g_cm3 if m is not None else None
        extra.append(("MASS", f"{mass:.3f} kg" if mass else "-"))
    meta = {k: v for k, v in (("creator", tb.pdf_creator), ("producer", tb.pdf_producer),
                              ("author", tb.pdf_author)) if v}
    out: dict = dict(base)
    if extra:
        out["title_extra"] = extra
    if tb.draft_watermark:
        out["watermark"] = "DRAFT"
    if meta:
        out["metadata"] = meta
    return out


def _finish(part: PartInput, geo: PartGeometry, out: Path, st: Stages, draft_id: str,
            shop: ShopConfig | None) -> Draft:
    from mfgr import families
    from mfgr.families.geometry import family_geometry
    from mfgr.families.plans import draft_family_plan, draft_receiving
    from mfgr.families.routing import draft_family_routing

    shop = shop or _call("shop", st.shop)
    family, why = families.resolve_family(part, geo, shop)
    token = DRAWING_OPTIONS.set(drawing_options(part, geo, shop))
    try:
        if family == families.BUY:
            routing, plan, drawing = _call("routing", draft_receiving, part, geo, shop)
            _save(out, "routing", routing)
            _save(out, "inspection", plan)
            _save(out, "drawing", drawing)
        elif not families.is_machined(family, shop):
            geo = family_geometry(geo, family)
            routing = _call("routing", draft_family_routing, part, geo, shop, family, why, load_print_times())
            _save(out, "routing", routing)
            plan = _call("inspection", draft_family_plan, part, geo, routing, family, shop)
            _save(out, "inspection", plan)
            sheet_part, step = drawing_inputs(part, geo, routing)
            drawing = faceted_drawing(part, geo) or _call("drawing", st.draft_drawing, sheet_part, step, geo, plan,
                                                          str(out))
            _save(out, "drawing", drawing)
        else:
            routing = _call("routing", st.draft_routing, part, geo, shop, st.history())
            _save(out, "routing", routing)
            plan = _call("inspection", st.draft_plan, part, geo, routing)
            _save(out, "inspection", plan)
            drawing = faceted_drawing(part, geo) or _call("drawing", st.draft_drawing, part, part.step_path, geo,
                                                          plan, str(out))
            _save(out, "drawing", drawing)
    finally:
        DRAWING_OPTIONS.reset(token)
    draft = Draft(id=draft_id, part=part, geometry=geo, routing=routing, inspection=plan,
                  drawing=drawing, status=DraftStatus.drafted)
    (out / "draft.json").write_text(draft.model_dump_json(indent=2), encoding="utf-8")
    return draft


def load_stage(out_dir: str | os.PathLike, stage: str) -> dict:
    return json.loads((Path(out_dir) / STAGE_FILES[stage]).read_text(encoding="utf-8"))
