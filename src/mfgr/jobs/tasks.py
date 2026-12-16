"""What the worker processes run (see mfgr.jobs.pool): drafting, re-drafting, redrawing,
the checker gate and the view assets. Each handler takes ``(args: dict, progress)`` and
returns plain data; the API process stores it. Nothing here touches the database.

Progress is reported by stage name ("analysing the model", "sectioning", ...), so a crash
can say where it happened.
"""

from __future__ import annotations

import inspect
import logging
import os
import sys
import time
from typing import Callable

log = logging.getLogger(__name__)
Progress = Callable[[str], None]

#: imported once at worker start, before the first task
WARM = ("mfgr.pipeline", "mfgr.geometry._analyze", "mfgr.drawing.draft", "mfgr.drawing_lint")


# ---------- stage reporting inside the drawing module ----------

_current: list[Progress | None] = [None]
_patched = [False]

#: functions of mfgr.drawing.draft that mark a stage of the sheet, wrapped once per worker
DRAWING_STAGES = {
    "project_view": "projecting views",
    "plan_section": "sectioning",
    "apply_section": "sectioning",
    "plan_removed_sections": "sectioning",
    "engineer_dims": "dimensioning",
    "write_svg": "writing the sheet",
    "write_pdf": "writing the PDF",
    "write_dxf": "writing the DXF",
    "lint_file": "checking the sheet",
}


def _report(stage: str) -> None:
    p = _current[0]
    if p is not None:
        p(stage)


def _patch_drawing() -> None:
    """Wrap the drawing module's stage functions so they report progress. Done in the worker
    only, by attribute: the drawing code itself is unchanged."""
    if _patched[0]:
        return
    try:
        from mfgr.drawing import draft as dd
    except Exception as exc:  # noqa: BLE001 - no drawing module, no drawing stages to report
        log.warning("worker drawing progress patch unavailable (%s: %s)", type(exc).__name__, exc)
        return
    for name, stage in DRAWING_STAGES.items():
        fn = getattr(dd, name, None)
        if fn is None or getattr(fn, "_mfgr_stage", None):
            continue

        def wrap(*a, _fn=fn, _stage=stage, **k):
            _report(_stage)
            return _fn(*a, **k)

        wrap._mfgr_stage = stage  # type: ignore[attr-defined]
        setattr(dd, name, wrap)
    _patched[0] = True


# ---------- test hooks ----------

HOOK_MARK = b"MFGR_TEST_HOOK="
_VALID_HOOK_ACTIONS = ("crash", "hang", "oom")


def _hook_env_allowed() -> bool:
    env_mode = (os.environ.get("MFGR_ENV") or os.environ.get("APP_ENV") or "").strip().lower()
    if env_mode in ("prod", "production"):
        return False
    if os.environ.get("MFGR_TEST_HOOKS") != "1":
        return False
    return (
        "pytest" in sys.modules
        or bool(os.environ.get("PYTEST_CURRENT_TEST"))
        or os.environ.get("MFGR_ALLOW_TEST_HOOKS") == "1"
        or env_mode in ("test", "dev", "development", "local")
    )


def _hook(step_path: str | None) -> tuple[str, str] | None:
    """A test fixture asks the worker to crash, hang or run out of memory at a stage:
    ``/* MFGR_TEST_HOOK=crash:sectioning */`` in the STEP header. Honoured only when
    explicitly enabled in a non-production/test environment; ignored otherwise."""
    if not _hook_env_allowed() or not step_path:
        return None
    try:
        with open(step_path, "rb") as fh:
            head = fh.read(4096)
    except OSError:
        return None
    i = head.find(HOOK_MARK)
    if i < 0:
        return None
    parts = head[i + len(HOOK_MARK):].split(None, 1)
    if not parts:
        return None
    word = parts[0].decode("ascii", "replace").strip("*/;")
    if not word:
        return None
    action, _, stage = word.partition(":")
    if action not in _VALID_HOOK_ACTIONS:
        log.warning("ignoring unknown test hook action %r", action)
        return None
    return action, stage or "starting"


def _act(action: str) -> None:  # pragma: no cover - runs in a worker that is about to die
    if action == "crash":
        os.abort()
    elif action == "hang":
        while True:
            time.sleep(3600)
    elif action == "oom":
        hog = []
        while True:
            hog.append(bytearray(256 * 1024 * 1024))


def _progress_with_hook(progress: Progress, step_path: str | None) -> Progress:
    hook = _hook(step_path)
    if hook is None:
        return progress
    action, at = hook

    def p(stage: str) -> None:
        progress(stage)
        if stage == at or stage.startswith(at):
            _act(action)

    return p


# ---------- stages as the worker runs them ----------

def _analyze_faceted(step_path: str, out_dir: str):
    """The faceted fast path chosen by the file pre-check: load, envelope, volume and the GLB;
    no feature recognition (mfgr.geometry._analyze._faceted)."""
    from mfgr.geometry import _analyze as an
    from mfgr.geometry import GeometryError

    try:
        loaded = an.load_step(step_path)
        shape = loaded.shape
        n_solids = an.count_solids(shape)
        if n_solids == 0:
            raise ValueError("STEP file has no solid body")
        lo, hi = an.bbox(shape)
        from mfgr.geometry._occ import face_list

        n = len(face_list(shape))
        bound = inspect.signature(an._faceted).bind(
            step_path=step_path,
            out_dir=out_dir,
            shape=shape,
            lo=lo,
            hi=hi,
            n_solids=n_solids,
            n_faces=n,
            warnings=[],
            write_glb=True,
        )
        return an._faceted(*bound.args, **bound.kwargs)
    except Exception as exc:
        raise GeometryError(f"geometry analysis failed: {type(exc).__name__}: {exc}") from exc


def worker_stages(shop, history, progress: Progress, precheck: dict | None = None,
                  part=None):
    from mfgr import pipeline

    kind = (precheck or {}).get("kind")
    base = pipeline.DEFAULT_STAGES

    def analyze(step_path: str, out_dir: str):
        progress("analysing the model")
        ext = os.path.splitext(step_path or "")[1].lower()
        if kind == "faceted" and ext in (".step", ".stp"):
            return _analyze_faceted(step_path, out_dir)
        from mfgr.geometry import analyze as _an

        return _an(step_path, out_dir, isolate=False,
                   thickness_mm=getattr(part, "shell_thickness_mm", None),
                   material=getattr(part, "material", None))

    def routing(*a, **k):
        progress("routing")
        return base.draft_routing(*a, **k)

    def plan(*a, **k):
        progress("planning inspection")
        return base.draft_plan(*a, **k)

    def drawing(*a, **k):
        progress("drawing")
        return base.draft_drawing(*a, **k)

    return base.with_(analyze=analyze, draft_routing=routing, draft_plan=plan, draft_drawing=drawing,
                      shop=lambda: shop, history=lambda: history)


def _load(args: dict):
    from mfgr.model import ShopConfig

    shop = ShopConfig.model_validate(args["shop"]) if args.get("shop") else None
    return shop, args.get("history")


def _finish(d, args: dict, progress: Progress) -> dict:
    """The checker gate and the view assets of a drafted part, then the result."""
    from mfgr.api.service import lint_drawing
    from mfgr.assets import build_assets

    gate = None
    if d.drawing.required:  # a part with no sheet gets its verdict too ("no drawing sheet to check")
        progress("checking the sheet")
        gate = lint_drawing(d)
    progress("making thumbnails")
    manifest = build_assets(d, args["out_dir"], args["assets_dir"]) if args.get("assets_dir") else {}
    return {"draft": d.model_dump_json(), "gate": gate, "assets": manifest}


def run_task(args: dict, progress: Progress, body: Callable[[Progress], dict]) -> dict:
    _patch_drawing()
    p = _progress_with_hook(progress, args.get("step_path"))
    _current[0] = p
    try:
        p("starting")
        return body(p)
    finally:
        _current[0] = None


# ---------- handlers ----------

def draft(args: dict, progress: Progress) -> dict:
    """A new upload: all four stages, the checker gate and the assets."""
    from mfgr import pipeline
    from mfgr.model import PartInput

    def body(p: Progress) -> dict:
        part = PartInput.model_validate(args["part"])
        shop, history = _load(args)
        st = worker_stages(shop, history, p, args.get("precheck"), part=part)
        d = pipeline.run(part, args["out_dir"], st, draft_id=args["draft_id"], shop=shop)
        return _finish(d, args, p)

    return run_task(args, progress, body)


def redraft(args: dict, progress: Progress) -> dict:
    """Routing, inspection and drawing again for the draft's part (after an answer)."""
    from mfgr import pipeline
    from mfgr.model import Draft

    def body(p: Progress) -> dict:
        d = Draft.model_validate_json(args["draft"])
        shop, history = _load(args)
        new = pipeline.redraft(d, args["out_dir"], worker_stages(shop, history, p, part=d.part), shop=shop)
        return _finish(new, args, p)

    return run_task(args, progress, body)


def redraw(args: dict, progress: Progress) -> dict:
    """The drawing again (after an inspection edit); returns the Drawing and the gate."""
    from mfgr import pipeline
    from mfgr.model import Draft

    def body(p: Progress) -> dict:
        d = Draft.model_validate_json(args["draft"])
        shop, history = _load(args)
        drawing = pipeline.redraw(d, args["out_dir"], worker_stages(shop, history, p))
        out = _finish(d.model_copy(update={"drawing": drawing}), args, p)
        out["drawing"] = drawing.model_dump_json()
        return out

    return run_task(args, progress, body)


def gate(args: dict, progress: Progress) -> dict:
    """The checker gate of a draft's sheet."""
    from mfgr.api.service import lint_drawing
    from mfgr.model import Draft

    def body(p: Progress) -> dict:
        d = Draft.model_validate_json(args["draft"])
        if not d.drawing or not d.drawing.required:
            return {"gate": {"checks_failed": [], "checker": {"ok": True, "critical": 0, "major": 0, "minor": 0,
                                                               "note": "no drawing needed (bought item)"},
                             "attached": None, "not_required": True}}
        p("checking the sheet")
        return {"gate": lint_drawing(d)}

    return run_task(args, progress, body)


def assets(args: dict, progress: Progress) -> dict:
    """Thumbnails, the preview mesh and the content-addressed copies of a draft's files."""
    from mfgr.assets import build_assets
    from mfgr.model import Draft

    def body(p: Progress) -> dict:
        p("making thumbnails")
        d = Draft.model_validate_json(args["draft"])
        assets_dir = args.get("assets_dir")
        if not assets_dir:
            return {"assets": {}}
        return {"assets": build_assets(d, args["out_dir"], assets_dir)}

    return run_task(args, progress, body)


def derive(args: dict, progress: Progress) -> dict:
    """What a stored draft is missing: the checker gate's verdict and the view assets."""
    from mfgr.model import Draft

    def body(p: Progress) -> dict:
        d = Draft.model_validate_json(args["draft"])
        return _finish(d, args, p)

    return run_task(args, progress, body)
