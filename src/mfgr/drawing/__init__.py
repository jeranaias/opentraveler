"""2D drawing generation facade: lazy PEP 562 exports, third-angle HLR views,
rule-based dimensions, balloons, title block, SVG/PDF/DXF output, and sibling
native drawing generators (harness, general arrangement, assembly/installation,
and tooling).

* Scale selection: prefer :func:`recommend_sheet_and_scale` (lint- and
  hard-constraint-gated via :mod:`mfgr.drawing.choose`); :func:`choose_sheet_and_scale`
  remains available as the lower-level layout calculator.
* Geometry analysis (:func:`analyze_cylindrical_shell`, :func:`analyze_cylindrical_segment`):
  accept ``str | Path`` STEP paths or already-loaded OCCT shapes via
  :func:`load_shape_input`.
"""

from __future__ import annotations

import importlib
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # noqa: F401
    from .composite_shell import (
        BoreFeature as BoreFeature,
        CompositeShellGeometry as CompositeShellGeometry,
        CompositeShellResult as CompositeShellResult,
        CompositeShellSpec as CompositeShellSpec,
        CutoutFeature as CutoutFeature,
        LaminateSpecRow as LaminateSpecRow,
        SubComponentRow as SubComponentRow,
    )
    from .cylindrical import (
        CylindricalShellGeometry as CylindricalShellGeometry,
        CylindricalShellResult as CylindricalShellResult,
        CylindricalShellSpec as CylindricalShellSpec,
        HoopBandSpec as HoopBandSpec,
        LaminateRow as LaminateRow,
        RevisionRow as RevisionRow,
        SectionSlice as SectionSlice,
        ShellCutout as ShellCutout,
    )
    from .cylindrical_hatch import (
        CylindricalHatchResult as CylindricalHatchResult,
        CylindricalHatchSpec as CylindricalHatchSpec,
        CylindricalSegmentGeometry as CylindricalSegmentGeometry,
    )
    from .kit import KitGeometry as KitGeometry, KitPiece as KitPiece
    from .nest import (
        CutStep as CutStep,
        NestCheck as NestCheck,
        NestDocument as NestDocument,
        NestInput as NestInput,
        NestMetrics as NestMetrics,
        NestPart as NestPart,
        NestPartRef as NestPartRef,
        NestSheetOut as NestSheetOut,
    )
    from .scale import (
        BreakSpan as BreakSpan,
        BreakSpec as BreakSpec,
        BrokenPartSpec as BrokenPartSpec,
        BrokenSheetResult as BrokenSheetResult,
        BrokenView as BrokenView,
        ScaleChoice as ScaleChoice,
    )

DEFAULT_PNG_DPI: int = 200
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "BoreFeature": (".composite_shell", "BoreFeature"),
    "CompositeShellGeometry": (".composite_shell", "CompositeShellGeometry"),
    "CompositeShellResult": (".composite_shell", "CompositeShellResult"),
    "CompositeShellSpec": (".composite_shell", "CompositeShellSpec"),
    "CutoutFeature": (".composite_shell", "CutoutFeature"),
    "LaminateSpecRow": (".composite_shell", "LaminateSpecRow"),
    "SubComponentRow": (".composite_shell", "SubComponentRow"),
    "draft_composite_shell_drawing": (".composite_shell", "draft_composite_shell_drawing"),
    "CylindricalShellGeometry": (".cylindrical", "CylindricalShellGeometry"),
    "CylindricalShellResult": (".cylindrical", "CylindricalShellResult"),
    "CylindricalShellSpec": (".cylindrical", "CylindricalShellSpec"),
    "HoopBandSpec": (".cylindrical", "HoopBandSpec"),
    "LaminateRow": (".cylindrical", "LaminateRow"),
    "RevisionRow": (".cylindrical", "RevisionRow"),
    "SectionSlice": (".cylindrical", "SectionSlice"),
    "ShellCutout": (".cylindrical", "ShellCutout"),
    "draft_cylindrical_shell_sheet": (".cylindrical", "draft_cylindrical_shell_sheet"),
    "extract_section_edges": (".cylindrical", "extract_section_edges"),
    "CylindricalHatchResult": (".cylindrical_hatch", "CylindricalHatchResult"),
    "CylindricalHatchSpec": (".cylindrical_hatch", "CylindricalHatchSpec"),
    "CylindricalSegmentGeometry": (".cylindrical_hatch", "CylindricalSegmentGeometry"),
    "draft_cylindrical_hatch_from_part": (".cylindrical_hatch", "draft_cylindrical_hatch_from_part"),
    "draft_cylindrical_hatch_sheet": (".cylindrical_hatch", "draft_cylindrical_hatch_sheet"),
    "is_cylindrical_segment": (".cylindrical_hatch", "is_cylindrical_segment"),
    "sanitize_drawing_title": (".cylindrical_hatch", "sanitize_drawing_title"),
    "draft_drawing_full": (".draft", "_draft_drawing"),
    "_draft_drawing_compat": (".draft", "draft_drawing"),
    "draft_buy_drawing": (".special", "draft_buy_drawing"),
    "draft_consumable_drawing": (".special", "draft_consumable_drawing"),
    "KitGeometry": (".kit", "KitGeometry"),
    "KitPiece": (".kit", "KitPiece"),
    "analyze_kit_solids": (".kit", "analyze_kit_solids"),
    "draft_kit_drawing": (".kit", "draft_kit_drawing"),
    "is_disconnected_kit": (".kit", "is_disconnected_kit"),
    "CutStep": (".nest", "CutStep"),
    "NestCheck": (".nest", "NestCheck"),
    "NestDocument": (".nest", "NestDocument"),
    "NestInput": (".nest", "NestInput"),
    "NestMetrics": (".nest", "NestMetrics"),
    "NestPart": (".nest", "NestPart"),
    "NestPartRef": (".nest", "NestPartRef"),
    "NestSheetOut": (".nest", "NestSheetOut"),
    "check_nest": (".nest", "check_nest"),
    "check_nest_set": (".nest", "check_nest_set"),
    "check_nest_thickness": (".nest", "check_nest_thickness"),
    "check_nest_warp": (".nest", "check_nest_warp"),
    "compute_nest_metrics": (".nest", "compute_nest_metrics"),
    "load_nest_dxf": (".nest", "load_nest_dxf"),
    "nest_sheet": (".nest", "nest_sheet"),
    "parse_nest_dxf": (".nest", "parse_nest_dxf"),
    "plan_cut_order": (".nest", "plan_cut_order"),
    "repack_nest_to_bed": (".nest", "repack_nest_to_bed"),
    "write_nest_dxf": (".nest", "write_nest_dxf"),
    "write_nest_layout": (".nest", "write_nest_layout"),
    "BreakSpan": (".scale", "BreakSpan"),
    "BreakSpec": (".scale", "BreakSpec"),
    "BrokenPartSpec": (".scale", "BrokenPartSpec"),
    "BrokenSheetResult": (".scale", "BrokenSheetResult"),
    "BrokenView": (".scale", "BrokenView"),
    "ISO_SHEETS": (".scale", "ISO_SHEETS"),
    "MIN_VIEW_WIDTH_SHARE": (".scale", "MIN_VIEW_WIDTH_SHARE"),
    "STANDARD_SCALES": (".scale", "STANDARD_SCALES"),
    "ScaleChoice": (".scale", "ScaleChoice"),
    "apply_broken_view": (".scale", "apply_broken_view"),
    "broken_part_sheet": (".scale", "broken_part_sheet"),
    "choose_sheet_and_scale": (".scale", "choose_sheet_and_scale"),
    "detect_break_spans": (".scale", "detect_break_spans"),
    "draw_break_symbols": (".scale", "draw_break_symbols"),
    "scale_label": (".scale", "scale_label"),
    "write_broken_part_sheet": (".scale", "write_broken_part_sheet"),
    "choose": (".choose", "choose"),
    "hard_failures": (".choose", "hard_failures"),
    "recommend_sheet_and_scale": (".choose", "recommend_sheet_and_scale"),
    "sheet_candidates": (".choose", "sheet_candidates"),
    "weld_symbols": (".weld", "weld_symbols"),
    "harness_sheets": ("mfgr.harness.drawing", "harness_sheets"),
    "write_harness_drawings": ("mfgr.harness.drawing", "write_harness_drawings"),
    "general_arrangement_sheet": ("mfgr.assembly.ga", "general_arrangement_sheet"),
    "write_general_arrangement": ("mfgr.assembly.ga", "write_general_arrangement"),
    "assembly_sheet": ("mfgr.assembly.drawing", "assembly_sheet"),
    "assembly_sheets": ("mfgr.assembly.drawing", "assembly_sheets"),
    "write_installation_drawings": ("mfgr.assembly.drawing", "write_installation_drawings"),
    "load_tooling_step_solids": ("mfgr.assembly.tooling", "load_tooling_step_solids"),
    "audit_fixture_holds": ("mfgr.assembly.tooling", "audit_fixture_holds"),
    "build_tooling_nest_notes": ("mfgr.assembly.tooling", "build_tooling_nest_notes"),
    "build_tooling_installation_spec": ("mfgr.assembly.tooling", "build_tooling_installation_spec"),
}

_LOCAL_EXPORTS = (
    "DEFAULT_PNG_DPI",
    "analyze_composite_shell",
    "analyze_cylindrical_segment",
    "analyze_cylindrical_shell",
    "cutout_chord_width_mm",
    "cutout_length_mm",
    "draft_drawing",
    "load_shape_input",
    "sanitize_output_name",
    "write_cylindrical_hatch_drawing",
    "write_cylindrical_shell_drawing",
)

__all__ = sorted(
    set(_LOCAL_EXPORTS) | (set(_LAZY_EXPORTS) - {"_draft_drawing_compat"})
)


def _attach_shell_cutout_mm_aliases() -> None:
    cyl_mod = importlib.import_module(".cylindrical", __name__)
    cutout_cls = getattr(cyl_mod, "ShellCutout", None)
    if cutout_cls is None:
        return
    if not hasattr(cutout_cls, "length_mm"):
        cutout_cls.length_mm = property(lambda self: self.length)
    if not hasattr(cutout_cls, "chord_width_mm"):
        cutout_cls.chord_width_mm = property(lambda self: self.chord_width)


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    mod = importlib.import_module(mod_name, __name__ if mod_name.startswith(".") else None)
    val = getattr(mod, attr_name)
    if mod_name == ".cylindrical":
        _attach_shell_cutout_mm_aliases()
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


def sanitize_output_name(name: str, *, fallback: str = "drawing") -> str:
    """Validate an output stem or title component against path traversal and control bytes."""
    s = str(name or "").strip()
    if _CONTROL_CHARS_RE.search(s):
        raise ValueError(f"output name contains control characters: {name!r}")
    if ".." in s or "/" in s or "\\" in s:
        raise ValueError(f"output name contains unsafe path characters: {name!r}")
    return s or fallback


def load_shape_input(step_or_shape: str | os.PathLike[str] | Any) -> Any:
    """Resolve ``str | PathLike | OCCT shape`` uniformly to a CAD shape object."""
    if isinstance(step_or_shape, (str, os.PathLike)):
        raw = os.fspath(step_or_shape)
        if not str(raw).strip():
            raise ValueError("STEP path must not be empty")
        step_mod = importlib.import_module("mfgr.geometry._step")
        return step_mod.load_shape(str(raw))
    if step_or_shape is None or isinstance(step_or_shape, (bool, int, float, bytes, dict, list, tuple, set)):
        raise TypeError(
            f"expected STEP path (str | PathLike) or CAD shape, got {type(step_or_shape).__name__}"
        )
    return step_or_shape


def cutout_length_mm(cutout: Any) -> float:
    """Return axial cutout length in millimetres."""
    val = getattr(cutout, "length_mm", None)
    if val is None:
        val = getattr(cutout, "length")
    return float(val)


def cutout_chord_width_mm(cutout: Any) -> float:
    """Return circumferential chord width of a cutout in millimetres."""
    val = getattr(cutout, "chord_width_mm", None)
    if val is None:
        val = getattr(cutout, "chord_width")
    return float(val)


def analyze_composite_shell(step_path: str | os.PathLike[str]):
    """Analyze a composite shell STEP file (``str | Path``) cleanly."""
    if not isinstance(step_path, (str, os.PathLike)):
        raise TypeError(f"analyze_composite_shell expects a STEP path (str | Path), got {type(step_path).__name__}")
    raw = str(os.fspath(step_path))
    if not raw.strip():
        raise ValueError("STEP path must not be empty")
    mod = importlib.import_module(".composite_shell", __name__)
    return mod.analyze_composite_shell(raw)


def analyze_cylindrical_shell(step_or_shape: str | os.PathLike[str] | Any):
    """Analyze a cylindrical shell from ``str | Path`` STEP path or OCCT shape."""
    _attach_shell_cutout_mm_aliases()
    mod = importlib.import_module(".cylindrical", __name__)
    return mod.analyze_cylindrical_shell(load_shape_input(step_or_shape))


def analyze_cylindrical_segment(step_or_shape: str | os.PathLike[str] | Any):
    """Analyze a cylindrical shell segment from ``str | Path`` STEP path or OCCT shape."""
    mod = importlib.import_module(".cylindrical_hatch", __name__)
    return mod.analyze_cylindrical_segment(load_shape_input(step_or_shape))


def write_cylindrical_shell_drawing(
    spec,
    out_dir: str | Path,
    *,
    png_dpi: int | None = DEFAULT_PNG_DPI,
):
    """Generate SVG, PDF, DXF, and optional PNG using canonical ``DEFAULT_PNG_DPI`` (200)."""
    mod = importlib.import_module(".cylindrical", __name__)
    return mod.write_cylindrical_shell_drawing(spec, out_dir, png_dpi=png_dpi)


def write_cylindrical_hatch_drawing(
    spec,
    out_dir: str | Path,
    *,
    png_dpi: int | None = DEFAULT_PNG_DPI,
):
    """Generate hatched cylindrical drawing and PNG using canonical ``DEFAULT_PNG_DPI`` (200)."""
    mod = importlib.import_module(".cylindrical_hatch", __name__)
    return mod.write_cylindrical_hatch_drawing(spec, out_dir, png_dpi=png_dpi)


def draft_drawing(
    part,
    step_path: str,
    geo,
    plan,
    out_dir: str,
    sheet_size: str = "A3",
    notes: list[str] | None = None,
    options: dict | None = None,
    *,
    metadata: dict | None = None,
    watermark: str | None = None,
    family: str | None = None,
    keep_end_view: bool | None = None,
):
    """Draft a drawing sheet, forwarding both options dicts and explicit keyword flags."""
    if hasattr(part, "part_number") and part.part_number is not None:
        sanitize_output_name(str(part.part_number), fallback="part")
    clean_meta = dict(metadata) if metadata is not None else None
    if clean_meta and isinstance(clean_meta.get("title"), str):
        sanitize = __getattr__("sanitize_drawing_title")
        clean_meta["title"] = sanitize(clean_meta["title"])
    merged = dict(options) if options is not None else {}
    if clean_meta is not None:
        merged["metadata"] = clean_meta
    if watermark is not None:
        merged["watermark"] = watermark
    if family is not None:
        merged["family"] = family
    if keep_end_view is not None:
        merged["keep_end_view"] = keep_end_view
    compat = globals().get("_draft_drawing_compat")
    if compat is None:
        compat = __getattr__("_draft_drawing_compat")
    return compat(
        part,
        step_path,
        geo,
        plan,
        out_dir,
        sheet_size=sheet_size,
        notes=notes,
        options=merged if (options is not None or merged) else None,
    )
