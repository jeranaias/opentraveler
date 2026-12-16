"""Wire harness data model, automated checks (HAR-01..HAR-09), and ASME Y14.44 drawing sheets.

All mass fields on individual model entities (`mass_g`) are in grams (g); summary
helpers provide both `estimate_mass_g` (grams) and `estimate_mass_kg` (kilograms).
`load_harness` and `save_harness` accept an optional `root` directory to enforce
path confinement and reject traversal escapes; `save_harness` persists atomically.

Produces a multi-sheet harness drawing set:
  Sheet 1: Logical wiring diagram with connector symbols, pin numbers, splice/shield symbols,
           and connector pin-out tables.
  Sheet 2: True-scale formboard assembly view with branch lengths, clamp points, BOM balloons,
           and ASME Y14.44 general notes.
  Sheet 3: Wire list (from/to/gauge/colour/spec/length) and harness BOM.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

from .model import (
    AWG_TO_CMA,
    CONTACT_AWG_SPECS,
    BomItem,
    Bulkhead,
    Bundle,
    BundleBranch,
    ClampPoint,
    Connector,
    Domain,
    ExclusionZone,
    HarnessAccessory,
    HarnessCheck,
    HarnessComponent,
    HarnessSpec,
    Pin,
    Splice,
    Wire,
    bom_find_for_ref,
    estimate_mass_g,
    estimate_mass_kg,
    harness_bom,
    harness_sha256,
    load_harness,
    lookup_contact_awg_spec,
    resolve_harness_path,
    save_harness,
    total_wire_length_m,
)

if TYPE_CHECKING:
    from .checks import (
        check_bulkhead_feedthroughs,
        check_connector_pin_capacity,
        check_formboard_bom_balloons,
        check_harness,
    )
    from .drawing import HarnessDrawingOut, write_harness_drawings
    from .example import example_harness, example_harness_with_bulkhead
    from .multisheet import (
        bom_table_rows,
        connector_pin_usage,
        draw_cutting_plane,
        draw_detail_callout,
        draw_text_with_halo,
        draw_wrapped_table,
        format_length_with_tol,
        full_connector_pinout_rows,
        individual_wire_list_rows,
        measure_wrapped_row,
        normalize_color_code,
        paginate_rows,
        rect_box,
    )


def harness_sheets(
    spec: HarnessSpec,
    shop=None,
    *,
    date: str = "2026-01-01",
    parent_mass_budget_kg: float | None = None,
    include_all_checks: bool = True,
    include_extended: bool | None = None,
):
    """Package entry point aligning extended-check default (`True`) with `check_harness`."""
    from .drawing import harness_sheets as _harness_sheets

    ext = include_all_checks if include_extended is None else include_extended
    return _harness_sheets(
        spec,
        shop=shop,
        date=date,
        parent_mass_budget_kg=parent_mass_budget_kg,
        include_all_checks=ext,
    )


_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "check_harness": (".checks", "check_harness"),
    "check_connector_pin_capacity": (".checks", "check_connector_pin_capacity"),
    "check_bulkhead_feedthroughs": (".checks", "check_bulkhead_feedthroughs"),
    "check_formboard_bom_balloons": (".checks", "check_formboard_bom_balloons"),
    "HarnessDrawingOut": (".drawing", "HarnessDrawingOut"),
    "write_harness_drawings": (".drawing", "write_harness_drawings"),
    "example_harness": (".example", "example_harness"),
    "example_harness_with_bulkhead": (".example", "example_harness_with_bulkhead"),
    "bom_table_rows": (".multisheet", "bom_table_rows"),
    "connector_pin_usage": (".multisheet", "connector_pin_usage"),
    "draw_cutting_plane": (".multisheet", "draw_cutting_plane"),
    "draw_detail_callout": (".multisheet", "draw_detail_callout"),
    "draw_text_with_halo": (".multisheet", "draw_text_with_halo"),
    "draw_wrapped_table": (".multisheet", "draw_wrapped_table"),
    "format_length_with_tol": (".multisheet", "format_length_with_tol"),
    "full_connector_pinout_rows": (".multisheet", "full_connector_pinout_rows"),
    "individual_wire_list_rows": (".multisheet", "individual_wire_list_rows"),
    "measure_wrapped_row": (".multisheet", "measure_wrapped_row"),
    "normalize_color_code": (".multisheet", "normalize_color_code"),
    "paginate_rows": (".multisheet", "paginate_rows"),
    "rect_box": (".multisheet", "rect_box"),
}


def __getattr__(name: str):
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = spec
    mod = importlib.import_module(mod_name, __name__)
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "AWG_TO_CMA",
    "CONTACT_AWG_SPECS",
    "BomItem",
    "Bulkhead",
    "Bundle",
    "BundleBranch",
    "ClampPoint",
    "Connector",
    "Domain",
    "ExclusionZone",
    "HarnessAccessory",
    "HarnessCheck",
    "HarnessComponent",
    "HarnessDrawingOut",
    "HarnessSpec",
    "Pin",
    "Splice",
    "Wire",
    "bom_find_for_ref",
    "bom_table_rows",
    "check_bulkhead_feedthroughs",
    "check_connector_pin_capacity",
    "check_formboard_bom_balloons",
    "check_harness",
    "connector_pin_usage",
    "draw_cutting_plane",
    "draw_detail_callout",
    "draw_text_with_halo",
    "draw_wrapped_table",
    "estimate_mass_g",
    "estimate_mass_kg",
    "example_harness",
    "example_harness_with_bulkhead",
    "format_length_with_tol",
    "full_connector_pinout_rows",
    "harness_bom",
    "harness_sha256",
    "harness_sheets",
    "individual_wire_list_rows",
    "load_harness",
    "lookup_contact_awg_spec",
    "measure_wrapped_row",
    "normalize_color_code",
    "paginate_rows",
    "rect_box",
    "resolve_harness_path",
    "save_harness",
    "total_wire_length_m",
    "write_harness_drawings",
]
