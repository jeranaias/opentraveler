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
import re
from pathlib import Path
from typing import Any

from .rules import ALL_RULES, Config, Ctx, Severity, Violation
from .svgsheet import SheetModel, read_svg

__all__ = ["lint", "lint_text", "lint_sheet", "verdict", "score",
           "Violation", "Severity", "Config", "read_svg", "SheetModel",
           "load_plan", "load_plan_datums", "load_json"]

MAX_MINOR = 2


def load_json(x: Any) -> dict | None:
    if x is None:
        return None
    if hasattr(x, "model_dump"):
        return x.model_dump(mode="json")
    if isinstance(x, dict):
        return x
    p = Path(str(x))
    return json.loads(p.read_text(encoding="utf-8"))


def load_plan(x: Any) -> list[dict] | None:
    """InspectionPlan (model/dict/path), a list of characteristics, or summary.json."""
    if x is None:
        return None
    if isinstance(x, list):
        return [load_json(c) for c in x]  # type: ignore[misc]
    d = load_json(x)
    if d is None:
        return None
    if "characteristics" in d and isinstance(d["characteristics"], list):
        return d["characteristics"]
    if "plan" in d and isinstance(d["plan"], list):  # drawing pipeline summary.json
        out = []
        for row in d["plan"]:
            m = re.match(r"^(\S+)\s+(\S+)\s+(.*)\s+(-?[\d.]+)\s+(mm|deg)$", row)
            if m:
                out.append({"id": m.group(1), "feature_id": None if m.group(2) == "None" else m.group(2),
                            "description": m.group(3), "nominal": float(m.group(4)), "unit": m.group(5),
                            "critical": False})
        return out
    return None


def load_plan_datums(x: Any) -> list[dict] | None:
    """The plan's datum reference frame (InspectionPlan.datums), when the plan carries one."""
    if x is None or isinstance(x, list):
        return None
    d = load_json(x)
    if not d or not isinstance(d.get("datums"), list):
        return None
    return [load_json(r) or {} for r in d["datums"]]


def lint_sheet(sheet: SheetModel, *, plan=None, meta=None, drawing=None, geometry=None,
               config: Config | None = None) -> list[Violation]:
    ctx = Ctx(sheet, load_plan(plan), None, load_json(meta), load_json(drawing), load_json(geometry),
              config or Config())
    ctx.plan_datums = load_plan_datums(plan)
    out: list[Violation] = []
    for rule in ALL_RULES:
        try:
            out.extend(rule(ctx))
        except Exception as e:  # a broken rule must never pass a sheet silently
            out.append(Violation("LINT", Severity.major, f"rule {rule.__name__} failed: {type(e).__name__}: {e}"))
    order = {Severity.critical: 0, Severity.major: 1, Severity.minor: 2}
    out.sort(key=lambda v: (order[v.severity], v.rule))
    return out


def lint(svg: str | Path | None = None, *, plan=None, meta=None, drawing=None, geometry=None,
         config: Config | None = None) -> list[Violation]:
    """Lint one drawing. `svg` defaults to the drawing record's svg_path."""
    d = load_json(drawing)
    if svg is None:
        if not d or not d.get("svg_path"):
            raise ValueError("no SVG given and the drawing record has no svg_path")
        svg = d["svg_path"]
    sheet = read_svg(str(svg))
    return lint_sheet(sheet, plan=plan, meta=meta, drawing=d, geometry=geometry, config=config)


def lint_text(svg_text: str, *, plan=None, meta=None, drawing=None, geometry=None,
              config: Config | None = None) -> list[Violation]:
    """Lint a drawing held in memory as SVG text (no file needed)."""
    if not svg_text.lstrip().startswith("<"):
        raise ValueError("lint_text takes SVG text; use lint() for a path")
    sheet = read_svg(svg_text)
    return lint_sheet(sheet, plan=plan, meta=meta, drawing=load_json(drawing), geometry=geometry, config=config)


SCORE_WEIGHTS = {Severity.critical: 1000, Severity.major: 100, Severity.minor: 1}


def score(found: list[Violation]) -> int:
    """One number to rank candidate sheets: 1000 per critical, 100 per major, 1 per minor.

    Lower is better; a passing sheet scores at most MAX_MINOR."""
    return sum(SCORE_WEIGHTS[v.severity] for v in found)


def verdict(found: list[Violation], max_minor: int = MAX_MINOR) -> tuple[bool, dict[str, int]]:
    counts = {s.value: 0 for s in Severity}
    for v in found:
        counts[v.severity.value] += 1
    ok = counts["critical"] == 0 and counts["major"] == 0 and counts["minor"] <= max_minor
    return ok, counts
