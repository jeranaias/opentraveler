"""Sheet, scale and pictorial chosen by the drawing linter.

Hard constraints first: a standard scale, the views plus their annotation bands
inside the frame, and the pictorial at no less than half the sheet scale. The
first few layouts that meet them (largest scale first) are rendered and linted;
the lowest lint score wins, ties going to the larger scale, then to the
requested sheet size.

On by default (DEFAULT_V2); MFGR_DRAWING_V2 without "choose" keeps the v1 sheet.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Callable

TOP_N = 4  # candidates linted
MAX_RENDERS = 18  # renders spent looking for them (three sheet sizes)
# the principal views' share of the drawing area, by the linter's view_share (LAY-12 fires
# below 10%): a margin above it, so a chosen sheet never sits on the rule's edge
VIEW_SHARE_FLOOR = 0.12
# LAY-07's band (sheet use 40-80 %, the checker's own limits) as a hard constraint: the
# chooser measures each candidate the way the linter will, so a part is never left on a
# mostly empty sheet while a smaller sheet or the next standard scale would fill it
FILL_FLOOR = 0.40
FILL_CEIL = 0.80
# LAY-13 view-scale rule: largest principal view >= 40% of sheet width (opt-in via v2("viewscale")
# for part drawings; always enforced by mfgr.drawing.scale.choose_sheet_and_scale)
VIEW_WIDTH_SHARE_FLOOR = 0.40
# the sheets a drawing may use, smallest first (ISO A series for metric; ANSI B/C for imperial)
ISO_ORDER = ("A4", "A3", "A2")
ANSI_ORDER = ("B", "C")
SHEET_ORDER = ISO_ORDER


def sheet_candidates(requested: str, units: str | None = None) -> list[str]:
    """The requested sheet first, then the other sheets of the same unit series, smallest first.
    A small part goes on A4 at a readable scale, a long part on A2 rather than at 1:10 on A3.
    When `units == 'mm'`, strictly stays on ISO A-series (never falls back to imperial ANSI 'C');
    when `units == 'in'`, strictly stays on ANSI series."""
    u = (units or "").strip().lower()
    if u in ("in", "inch", "inches"):
        series = ANSI_ORDER
        out = [requested] if requested in series else []
        out += [s for s in series if s != requested]
        return out
    if u in ("mm", "millimeter", "millimeters"):
        series = ISO_ORDER
        out = [requested] if requested in series else []
        out += [s for s in series if s != requested]
        return out
    # No unit hint: resolve the series from the requested sheet itself.
    if requested in ANSI_ORDER:
        series = ANSI_ORDER
    else:
        series = ISO_ORDER
    out = [requested]
    out += [s for s in series if s != requested]
    return out


# parts on by default (no hero sheet scores worse): "-bind" or "v1" turns bind-by-measure off
DEFAULT_V2: frozenset[str] = frozenset({"datums", "choose", "order", "lift", "bind", "origin"})


def v2(flag: str) -> bool:
    """The sheet-lane switches, read the way flags.v2 reads MFGR_DRAWING_V2 (one variable,
    one meaning): a listed part is on, "-name" turns one off, "v1" turns every default off,
    "all" turns every part on; otherwise DEFAULT_V2 decides."""
    toks = {p.strip().lower() for p in os.environ.get("MFGR_DRAWING_V2", "").split(",") if p.strip()}
    flag = flag.lower()
    if f"-{flag}" in toks:
        return False
    if flag in toks or "all" in toks:
        return True
    return flag in DEFAULT_V2 and "v1" not in toks


def half_scale(s: float, scales: list[float]) -> float:
    """The largest standard scale at or below half of s (5:1 -> 2:1, 1:1 -> 1:2)."""
    return max([c for c in scales if c <= s / 2 + 1e-9], default=s / 2)


def recommend_sheet_and_scale(
    view_sizes: dict[str, tuple[float, float]],
    *,
    requested_sheet: str = "A3",
    units: str | None = None,
    allow_break: bool = True,
    break_aspect_ratio: float = 6.0,
):
    """Bridge choose.py and scale.py: compute the ISO/ANSI sheet size, ISO 5455 scale
    meeting the 40% view-width target, and optional broken-view plan for slender parts
    (aspect >= 6:1)."""
    from .scale import choose_sheet_and_scale

    cands = sheet_candidates(requested_sheet, units=units)
    layout = "three_view" if len(view_sizes) > 1 else "single"
    return choose_sheet_and_scale(
        view_sizes,
        layout=layout,
        requested_sheet=cands[0] if cands else requested_sheet,
        candidate_sheets=cands,
        min_width_share=VIEW_WIDTH_SHARE_FLOOR,
        allow_break=allow_break,
        break_aspect_ratio=break_aspect_ratio,
        units=units,
    )


@dataclass
class Cand:
    size: str
    scale: float
    iso_max: float
    iso_top: bool
    attempt: Any = None
    hard: list[str] = field(default_factory=list)
    found: list | None = None
    score: int | None = None

    def log(self) -> dict:
        return {"sheet": self.size, "scale": self.scale, "iso": getattr(self.attempt, "iso_scale", None),
                "iso_max": self.iso_max, "iso_top": self.iso_top, "hard": self.hard[:10],
                "problems": list(getattr(self.attempt, "problems", []))[:10], "lint_score": self.score,
                "lint": [f"{v.severity.value} {v.rule} {v.message}" for v in (self.found or [])][:20]}


def hard_failures(at: Any, fits: list[str], s: float, scales: list[float]) -> list[str]:
    out = list(fits)
    out += [p for p in at.problems if "fit" in p or "no room" in p]
    iso = getattr(at, "iso_scale", None)
    if iso is not None and iso < half_scale(s, scales) - 1e-9:
        out.append(f"pictorial at {iso:g} is below half the sheet scale {s:g}")
    share = getattr(at, "view_share", None)
    if share is not None and share < VIEW_SHARE_FLOOR:
        out.append(f"views span {100 * share:.1f}% of the drawing area, under {100 * VIEW_SHARE_FLOOR:.0f}%")
    wshare = getattr(at, "view_width_share", None)
    if wshare is not None and wshare < VIEW_WIDTH_SHARE_FLOOR - 1e-9:
        out.append(f"largest view spans {100 * wshare:.1f}% of sheet width, under {100 * VIEW_WIDTH_SHARE_FLOOR:.0f}%")
    fill = getattr(at, "fill", None)
    if fill is not None and fill < FILL_FLOOR:
        out.append(f"sheet use {100 * fill:.0f}% is under {100 * FILL_FLOOR:.0f}%")
    elif fill is not None and fill > FILL_CEIL:
        out.append(f"sheet use {100 * fill:.0f}% is over {100 * FILL_CEIL:.0f}%")
    return out


def _soft(h: str) -> bool:
    """A failure the linter can still rank (legibility, sheet use): the layout is kept as
    a fallback when no candidate meets every constraint."""
    return h.startswith(("views span", "largest view spans", "sheet use"))


def choose(sizes: list[str], scales: list[float], prefits: Callable[[str, float], bool],
           render: Callable[[str, float, float, bool], Any], fits: Callable[[Any, str], list[str]],
           lint: Callable[[Any, str], list], top_n: int = TOP_N,
           max_renders: int = MAX_RENDERS) -> tuple[Cand | None, list[dict]]:
    """Return the winning candidate (None when no layout meets the hard constraints)
    and a log of every candidate tried."""
    from mfgr.drawing_lint import score

    tried: list[Cand] = []
    ok: list[Cand] = []
    renders = 0
    too_small: set[str] = set()
    small: list[Cand] = []
    for s in sorted(scales, reverse=True):
        for size in sizes:
            if len(ok) >= top_n or renders >= max_renders:
                break
            if size in too_small:
                continue  # a smaller scale only shrinks the views further
            if not prefits(size, s):
                tried.append(Cand(size, s, 0.0, False, hard=["views and their annotation bands exceed the frame"]))
                continue
            # the default pictorial; at the top of its space when the notes are short of room;
            # full size when the sheet scale allows it (the linter judges an empty sheet)
            variants = [(0.5, False)]
            for iso_max, iso_top in variants:
                if len(ok) >= top_n or renders >= max_renders:
                    break
                c = Cand(size, s, iso_max, iso_top)
                c.attempt = render(size, s, iso_max, iso_top)
                renders += 1
                c.hard = hard_failures(c.attempt, fits(c.attempt, size), s, scales)
                tried.append(c)
                if not c.hard:
                    ok.append(c)
                elif all(_soft(h) for h in c.hard):
                    small.append(c)  # the fallback when no sheet makes the views legible
                    if any(h.startswith("views span") or "under" in h for h in c.hard):
                        too_small.add(size)  # a smaller scale on this sheet only gets emptier
                if (iso_max, iso_top) == (0.5, False):
                    if any("notes" in p or "isometric" in p for p in c.attempt.problems):
                        variants.append((0.5, True))
                    # below 1:1 the default already draws the pictorial at the sheet scale
                    if s >= 1.0 and (not c.hard or c in small):
                        variants.append((1.0, False))
        if len(ok) >= top_n or renders >= max_renders:
            break
    if not ok:
        # no sheet makes the views legible: the linter (LAY-12 among its rules) ranks the
        # layouts that fail only that, and the caller still keeps v1 unless one beats it
        ok = small[:top_n]
    for c in ok:
        c.found = lint(c.attempt, c.size)
        c.score = score(c.found)
    if not ok:
        return None, [c.log() for c in tried]
    best = min(ok, key=lambda c: (c.score, -c.scale, c.size != sizes[0], c.iso_top, -c.iso_max))
    return best, [c.log() for c in tried]
