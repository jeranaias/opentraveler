"""Drawing linter: the machine half of the drawing checker.

    from mfgr.drawing_lint import lint, verdict
    found = lint("OT-1007_A.svg", plan=plan, meta="examples/hero/pump_hub.meta.json",
                 drawing=drawing, geometry=geo)
    ok, counts = verdict(found)

Inputs other than the SVG are optional; rules that need them are skipped when
they are absent. Each may be a pydantic model, a dict, or a path to JSON. The
plan may also be the `summary.json` the drawing pipeline writes.

Rule ids refer to docs/drawing-checklist.md. A sheet passes only with zero
critical, zero major and at most two minor findings, and the visual review
still applies on top of this.
"""

from __future__ import annotations

import json
import logging
import math
import re
import stat
from pathlib import Path
from typing import Any

from .rules import ALL_RULES, Config, Ctx, Severity, Violation
from .svgsheet import SheetModel, read_svg

_log = logging.getLogger(__name__)

__all__ = ["lint", "lint_text", "lint_sheet", "verdict", "score",
           "Violation", "Severity", "Config", "read_svg", "SheetModel",
           "load_plan", "load_plan_datums", "load_json",
           "convert_length", "MAX_SVG_BYTES", "SCORE_WEIGHTS"]

MAX_MINOR = 2
MAX_SVG_BYTES = 16 * 1024 * 1024
_MM_PER_IN = 25.4
_UNIT_ALIASES = {"inch": "in", "inches": "in"}
_PLAN_ROW_RE = re.compile(
    r"^(\S+)\s+(\S+)\s+(.*?)\s+(-?\d+(?:\.\d+)?)\s+(mm|in|inch|inches|deg|ea|pcs|um|mil|%)"
    r"(?:\s+\[([A-Za-z0-9_-]+)\])?\s*$",
    re.IGNORECASE,
)


def convert_length(value: float, from_unit: str, target_unit: str = "mm") -> float:
    """Convert a scalar length between metric (mm) and imperial (in/inch/inches) units."""
    u_src = _UNIT_ALIASES.get(from_unit.strip().lower(), from_unit.strip().lower())
    u_dst = _UNIT_ALIASES.get(target_unit.strip().lower(), target_unit.strip().lower())
    if u_src == u_dst:
        return float(value)
    if u_src == "in" and u_dst == "mm":
        return float(value) * _MM_PER_IN
    if u_src == "mm" and u_dst == "in":
        return float(value) / _MM_PER_IN
    raise ValueError(f"cannot convert value from {from_unit!r} to {target_unit!r}")


def load_json(x: Any) -> dict | None:
    if x is None:
        return None
    if hasattr(x, "model_dump"):
        return x.model_dump(mode="json")
    if isinstance(x, dict):
        return x
    if not isinstance(x, (str, Path)):
        raise TypeError(f"load_json expected None, model, dict, str, or Path; got {type(x).__name__}")
    p = Path(x)
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise OSError(f"cannot read JSON path {p}: {exc}") from exc
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {p}: {exc}") from exc
    if parsed is not None and not isinstance(parsed, dict):
        raise ValueError(f"expected JSON object in {p}, got {type(parsed).__name__}")
    return parsed


def _enrich_plan_row(row: dict, *, target_unit: str | None = None) -> dict:
    """Normalize critical/class metadata and optional mm/in unit conversions on a plan row."""
    item = dict(row)
    crit = bool(item.get("critical", False))
    cls = item.get("class") or ("critical" if crit else "standard")
    item["critical"] = crit
    item["class"] = str(cls)
    unit_raw = str(item.get("unit") or "").strip().lower()
    norm_u = _UNIT_ALIASES.get(unit_raw, unit_raw)
    if "nominal" in item and item["nominal"] is not None:
        nom = float(item["nominal"])
        if not math.isfinite(nom):
            raise ValueError(f"non-finite nominal in plan row: {row!r}")
        if norm_u in ("mm", "in"):
            item["nominal_mm"] = round(convert_length(nom, norm_u, "mm"), 6)
            item["nominal_in"] = round(convert_length(nom, norm_u, "in"), 6)
            if target_unit is not None:
                tgt_norm = _UNIT_ALIASES.get(target_unit.strip().lower(), target_unit.strip().lower())
                item["nominal"] = round(convert_length(nom, norm_u, tgt_norm), 6)
                item["unit"] = tgt_norm
    return item


def _parse_summary_plan_row(row: Any, idx: int, *, target_unit: str | None = None) -> dict:
    if isinstance(row, dict):
        if "id" not in row or "nominal" not in row or "unit" not in row:
            raise ValueError(f"malformed plan dict at index {idx}: {row!r}")
        return _enrich_plan_row(row, target_unit=target_unit)
    if not isinstance(row, str) or not row.strip():
        raise ValueError(f"unparseable plan row at index {idx}: {row!r}")
    m = _PLAN_ROW_RE.match(row.strip())
    if not m:
        raise ValueError(f"unparseable plan row at index {idx}: {row!r}")
    desc = m.group(3).strip()
    try:
        nom = float(m.group(4))
    except ValueError as exc:
        raise ValueError(f"malformed nominal at index {idx}: {m.group(4)!r}") from exc
    unit = m.group(5).lower()
    tag = (m.group(6) or "").upper()
    crit = False
    cls = "standard"
    for suffix in ("[CRITICAL]", "[CRIT]", "(CRITICAL)", "(CRIT)"):
        if desc.upper().endswith(suffix):
            desc = desc[:-len(suffix)].strip()
            crit = True
            cls = "critical"
    if desc.startswith("*"):
        desc = desc.lstrip("*").strip()
        crit = True
        cls = "critical"
    if tag in ("CRIT", "CRITICAL"):
        crit = True
        cls = "critical"
    elif tag:
        cls = tag.lower()
    raw = {
        "id": m.group(1),
        "feature_id": None if m.group(2) == "None" else m.group(2),
        "description": desc,
        "nominal": nom,
        "unit": unit,
        "critical": crit,
        "class": cls,
    }
    return _enrich_plan_row(raw, target_unit=target_unit)


def load_plan(x: Any, *, target_unit: str | None = None) -> list[dict] | None:
    """InspectionPlan (model/dict/path), a list of characteristics, or summary.json."""
    if x is None:
        return None
    if isinstance(x, list):
        out = []
        for idx, c in enumerate(x):
            loaded = load_json(c)
            if not isinstance(loaded, dict):
                raise ValueError(f"malformed characteristic entry at index {idx}: {c!r}")
            out.append(_enrich_plan_row(loaded, target_unit=target_unit))
        return out
    d = load_json(x)
    if d is None:
        return None
    if "characteristics" in d and isinstance(d["characteristics"], list):
        return [_enrich_plan_row(c, target_unit=target_unit) for c in d["characteristics"]]
    if "plan" in d and isinstance(d["plan"], list):  # drawing pipeline summary.json
        return [_parse_summary_plan_row(row, idx, target_unit=target_unit) for idx, row in enumerate(d["plan"])]
    return None


def load_plan_datums(x: Any) -> list[dict] | None:
    """The plan's datum reference frame (InspectionPlan.datums), when the plan carries one."""
    if x is None or isinstance(x, list):
        return None
    d = load_json(x)
    if not d or "datums" not in d or d["datums"] is None:
        return None
    raw_datums = d["datums"]
    if not isinstance(raw_datums, list):
        raise ValueError(f"malformed inspection plan 'datums' (expected list, got {type(raw_datums).__name__})")
    cleaned: list[dict] = []
    for r in raw_datums:
        item = load_json(r)
        if isinstance(item, dict):
            cleaned.append(item)
    return cleaned


def lint_sheet(sheet: SheetModel, *, plan=None, meta=None, drawing=None, geometry=None,
               config: Config | None = None) -> list[Violation]:
    out: list[Violation] = []
    parsed_plan: list[dict] | None = None
    parsed_datums: list[dict] | None = None
    try:
        parsed_plan = load_plan(plan)
        parsed_datums = load_plan_datums(plan)
    except (ValueError, TypeError) as exc:
        out.append(Violation("PLAN", Severity.major, f"malformed inspection plan: {exc}"))
    ctx = Ctx(sheet, parsed_plan, parsed_datums, load_json(meta), load_json(drawing), load_json(geometry),
              config or Config())
    for rule in ALL_RULES:
        try:
            out.extend(rule(ctx))
        except Exception as e:  # a broken rule must never pass a sheet silently
            rule_name = getattr(rule, "__name__", "LINT")
            _log.exception("rule %s failed", rule_name)
            out.append(Violation(rule_name, Severity.major, f"rule {rule_name} failed: {type(e).__name__}: {e}"))
    order = {s: i for i, s in enumerate(Severity)}
    out.sort(key=lambda v: (order.get(v.severity, len(order)), v.rule))
    return out


def _resolve_lint_svg_path(
    svg: str | Path | None,
    *,
    drawing: Any,
    drawing_dict: dict | None,
    root: str | Path | None,
    max_bytes: int,
) -> Path:
    drawing_dir = Path(drawing).resolve().parent if isinstance(drawing, (str, Path)) else None
    if svg is None:
        if not drawing_dict or not drawing_dict.get("svg_path"):
            raise ValueError("no SVG given and the drawing record has no svg_path")
        raw_svg = Path(str(drawing_dict["svg_path"]))
        base_dir = Path(root).resolve() if root is not None else (drawing_dir or Path.cwd().resolve())
        svg_path = (base_dir / raw_svg).resolve() if not raw_svg.is_absolute() else raw_svg.resolve()
        if not svg_path.is_relative_to(base_dir):
            raise ValueError(f"svg_path {raw_svg!s} escapes allowed root {base_dir!s}")
    else:
        raw_svg = Path(svg)
        if root is not None:
            base_dir = Path(root).resolve()
            svg_path = (base_dir / raw_svg).resolve() if not raw_svg.is_absolute() else raw_svg.resolve()
            if not svg_path.is_relative_to(base_dir):
                raise ValueError(f"svg path {raw_svg!s} escapes allowed root {base_dir!s}")
        elif not raw_svg.is_absolute():
            base_dir = Path.cwd().resolve()
            svg_path = (base_dir / raw_svg).resolve()
            if not svg_path.is_relative_to(base_dir):
                raise ValueError(f"relative svg path {raw_svg!s} escapes working root {base_dir!s}")
        else:
            svg_path = raw_svg.resolve()

    st = svg_path.stat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"svg path is not a regular file: {svg_path}")
    if st.st_size > max_bytes:
        raise ValueError(f"svg file size {st.st_size} bytes exceeds limit {max_bytes}")
    return svg_path


def lint(svg: str | Path | None = None, *, plan=None, meta=None, drawing=None, geometry=None,
         config: Config | None = None, root: str | Path | None = None,
         max_bytes: int = MAX_SVG_BYTES) -> list[Violation]:
    """Lint one drawing. `svg` defaults to the drawing record's svg_path."""
    d = load_json(drawing)
    svg_path = _resolve_lint_svg_path(svg, drawing=drawing, drawing_dict=d, root=root, max_bytes=max_bytes)
    sheet = read_svg(str(svg_path))
    return lint_sheet(sheet, plan=plan, meta=meta, drawing=d, geometry=geometry, config=config)


def lint_text(svg_text: str, *, plan=None, meta=None, drawing=None, geometry=None,
              config: Config | None = None) -> list[Violation]:
    """Lint a drawing held in memory as SVG text (no file needed)."""
    if not svg_text.lstrip().startswith("<"):
        raise ValueError("lint_text takes SVG text; use lint() for a path")
    sheet = read_svg(svg_text)
    return lint_sheet(sheet, plan=plan, meta=meta, drawing=load_json(drawing), geometry=geometry, config=config)


_DEFAULT_SCORE_WEIGHTS: dict[Severity, int] = {
    Severity.critical: 1000,
    Severity.major: 100,
    Severity.minor: 1,
}
SCORE_WEIGHTS: dict[Severity, int] = {s: _DEFAULT_SCORE_WEIGHTS.get(s, 1) for s in Severity}


def score(found: list[Violation]) -> int:
    """One number to rank candidate sheets: 1000 per critical, 100 per major, 1 per minor.

    Lower is better; a passing sheet scores at most MAX_MINOR."""
    return sum(SCORE_WEIGHTS.get(v.severity, 1) for v in found)


def verdict(found: list[Violation], max_minor: int = MAX_MINOR) -> tuple[bool, dict[str, int]]:
    counts = {s.value: 0 for s in Severity}
    for v in found:
        key = v.severity.value
        counts[key] = counts.get(key, 0) + 1
    ok = (
        counts.get(Severity.critical.value, 0) == 0
        and counts.get(Severity.major.value, 0) == 0
        and counts.get(Severity.minor.value, 0) <= max_minor
    )
    return ok, counts
