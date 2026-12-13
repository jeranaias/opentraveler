"""Surface texture symbols (ASME Y14.36 / ISO 1302) on the surfaces they control.

A part note or finish such as "Journals ground Ra 0.4; elsewhere Ra 1.6" becomes a
symbol leadered to each journal, and the remainder ("elsewhere Ra 1.6") the general
symbol in the title block's finish field. A requirement whose surface cannot be found
stays a note, and the sheet says why.
"""

from __future__ import annotations

import math
import re

from .annotate import Ann, Builder
from .gdt import Gdt

SURF = "√"  # drawn as the surface texture symbol (sheet.symbol_strokes "surface")
RA = re.compile(
    r"\bRa\s*(\d+(?:\.\d+)?)(?:\s*(µm|um|µin|uin|microinch(?:es)?))?(?=\b|\s|$|[;,)])",
    re.I,
)
_BAD_RA_RE = re.compile(
    r"\bRa\s*(?:-\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*(?:mm|cm|nm|rms|rz|inches?|ft)\b)",
    re.I,
)
_GENERAL_SURFACE_RE = re.compile(
    r"\b(?:elsewhere|general|all\s+over|unless(?:\s+otherwise)?\s+specified|remaining|other|u\.?o\.?s\.?)\b",
    re.I,
)
_SPECIFIC_SURFACE_RE = re.compile(
    r"\b(?:journals?|grooves?|device\s+faces?|pads?|undersides?|bottom\s+faces?|base\s+faces?|mounting\s+faces?)\b",
    re.I,
)


def _sym(ra: str) -> list:
    return [SURF, f" Ra {ra}"]


def _format_ra(num_str: str, unit_str: str | None) -> str | None:
    try:
        val = float(num_str)
    except ValueError:
        return None
    if not math.isfinite(val) or val <= 0:
        return None
    if not unit_str:
        return num_str
    u = unit_str.strip().lower()
    if u in ("um", "µm"):
        return num_str
    if u in ("uin", "µin", "microinch", "microinches"):
        return f"{num_str} µin"
    return None


class Surface:
    def __init__(self, b: Builder, geo, chars, notes: list[str], finish: str):
        self.b, self.geo, self.notes, self.finish = b, geo, notes, finish or ""
        self.g = Gdt(b, geo, chars, notes, chars)
        self.used: list[str] = []
        self.reasons: list[str] = []
        self.general: str | None = None

    def _leader(self, pt, ra: str, view: str = "front") -> None:
        views = getattr(self.b, "views", None)
        target_view = view
        # NOTE: draft.py calls apply_surface before _add_detail creates views['detail'],
        # so view=='detail' is valid when builder carries a validated groove_geom.
        if views and target_view not in views:
            if not (target_view == "detail" and getattr(self.b, "groove_geom", None) is not None):
                fallback = "front" if "front" in views else next(iter(views))
                self.reasons.append(f"surface texture view {view!r} not found; placed on {fallback!r}")
                target_view = fallback
        self.b.add(Ann(self.b.nid("S"), "callout", target_view, [_sym(ra)], target=pt, target_r=0.0, edge_snap=False))

    def _valid_groove_geom(self) -> tuple[float, float, float, float] | None:
        gg = getattr(self.b, "groove_geom", None)
        if gg is None:
            return None
        if not isinstance(gg, (tuple, list)) or len(gg) != 4:
            self.reasons.append("surface texture groove skipped: groove_geom must be a 4-tuple")
            return None
        try:
            vals = (float(gg[0]), float(gg[1]), float(gg[2]), float(gg[3]))
        except (TypeError, ValueError):
            self.reasons.append("surface texture groove skipped: non-numeric groove_geom")
            return None
        if not all(math.isfinite(v) for v in vals):
            self.reasons.append("surface texture groove skipped: non-finite groove_geom")
            return None
        return vals

    def _place(self, what: str, ra: str) -> bool:
        w = what.lower()
        rot = self.b.o.family == "rotational"
        if "journal" in w and rot:
            js = self.g._journals()
            sections = self.g._sections()
            seen_ids: set[str] = set()
            done = False
            for ft in js:
                if ft.id in seen_ids:
                    continue
                seen_ids.add(ft.id)
                for s in sections:
                    if len(s) >= 4 and s[0].id == ft.id:
                        # a quarter along the journal, clear of its size and frame leaders
                        self._leader((s[1] + 0.25 * (s[2] - s[1]), self.g._axis_y() + s[3]), ra)
                        done = True
                        break
            return done
        if "groove" in w and getattr(self.b, "groove_geom", None) is not None:
            gg = self._valid_groove_geom()
            if gg is not None:
                _, fl, yi, yo = gg
                self._leader((fl, (yi + yo) / 2), ra, view="detail")
                return True
        if "groove" in w:
            for a in self.b.anns:
                if a.kind == "callout" and any("GROOVE" in str(p) for ln in a.lines for p in ln):
                    sym = _sym(ra)
                    if sym not in a.lines and not any(ln and ln[0] == SURF for ln in a.lines):
                        a.lines.append(sym)
                    return True
            return False
        if any(k in w for k in ("device face", "pad", "underside", "bottom face", "base face", "mounting face")):
            pt = self.g._face_point(True, rank=1)  # the other stretch of the face: clear of the flatness leader
            if pt is None:
                return False
            self._leader(pt, ra)
            return True
        return False

    def apply(self) -> str:
        for n in self.notes:
            if _BAD_RA_RE.search(n):
                self.reasons.append(f"surface texture in note '{n}': invalid or unsupported roughness value/unit")
                continue
            matches = list(RA.finditer(n))
            if not matches:
                continue
            clauses = [c.strip() for c in re.split(r"[;\n]+", n) if c.strip()] or [n]
            sub_items: list[tuple[str, str]] = []
            for cl in clauses:
                cl_matches = list(RA.finditer(cl))
                if not cl_matches:
                    continue
                prev = 0
                for m in cl_matches:
                    seg = cl[prev:m.end()].strip() or cl
                    prev = m.end()
                    ra_val = _format_ra(m.group(1), m.group(2))
                    if ra_val is not None:
                        sub_items.append((seg, ra_val))
                    else:
                        self.reasons.append(f"surface texture in note '{n}': invalid roughness '{m.group(0)}'")
            if not sub_items:
                continue
            all_placed = True
            any_placed = False
            for seg, ra_val in sub_items:
                if self._place(seg, ra_val):
                    any_placed = True
                else:
                    all_placed = False
                    self.reasons.append(f"surface texture in note '{seg}': the surface was not found; kept as a note")
            if all_placed and any_placed:
                self.used.append(n)
        fin = self.finish
        parts = [p.strip() for p in re.split(r"[;,]", fin) if p.strip()]
        keep = []
        for p in parts:
            if _BAD_RA_RE.search(p):
                keep.append(p)
                self.reasons.append(f"surface texture '{p}': invalid or unsupported roughness value/unit")
                continue
            m = RA.search(p)
            if not m:
                keep.append(p)
                continue
            ra_val = _format_ra(m.group(1), m.group(2))
            if ra_val is None:
                keep.append(p)
                self.reasons.append(f"surface texture '{p}': invalid roughness value '{m.group(0)}'")
                continue
            pl = p.lower()
            if _GENERAL_SURFACE_RE.search(pl) and not _SPECIFIC_SURFACE_RE.search(pl):
                if self.general is not None and self.general != ra_val:
                    self.reasons.append(
                        f"conflicting general surface texture '{p}' (Ra {ra_val}) vs previous Ra {self.general}"
                    )
                self.general = ra_val
                continue
            if self._place(p, ra_val):
                rest = RA.sub("", p).strip()
                if rest:
                    keep.append(rest)
            else:
                keep.append(p)
                self.reasons.append(f"surface texture '{p}': the surface was not found; left in the title block")
        out = "; ".join(keep)
        if self.general:
            g = f"{SURF} Ra {self.general} ({SURF}) UOS"
            out = f"{g}; {out}" if out else g
        return out


def apply_surface(b: Builder, geo, chars, notes: list[str], finish: str):
    s = Surface(b, geo, chars, notes, finish)
    fin = s.apply()
    return s.used, fin, s.reasons, s.general
