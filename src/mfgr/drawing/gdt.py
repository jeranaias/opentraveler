"""Geometric tolerances as feature control frames and datum feature symbols
(ASME Y14.5-2018), attached to the features they control.

An engineer tolerance such as "Flange face runout to bore" with the note "axial
runout 0.02 to datum A" becomes a frame ``| ↗ | 0.02 | A |`` leadered to the
flange face; "Datum A = 25 H7 bore" becomes a datum feature symbol under the bore's
size callout. A tolerance or datum whose feature cannot be found stays a ballooned
note, and the sheet says why (never silently).

Frames and datum boxes are text lines drawn with frame glyphs: the layout boxes
every line that contains "│" (layout.Layout.frame_text).
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass

import numpy as np

from mfgr.model import FeatureKind

from .annotate import DIA, Ann, Builder, Val, _extreme_point, _vec, fit_of
from .choose import v2
from .fmt import num

log = logging.getLogger(__name__)

SYM = {"total runout": "⌰", "runout": "↗", "flatness": "⏥", "perpendicular": "⟂", "parallel": "∥",
       "position": "⌖", "profile": "⌓"}
SPACER = " "


@dataclass
class Fcf(Val):
    sym: str = ""
    tol: float = 0.0
    datums: str = ""
    dia: bool = False  # cylindrical tolerance zone

    def render(self) -> str:
        cells = [self.sym, (DIA if self.dia else "") + num(self.tol)] + ([self.datums] if self.datums else [])
        return "│ " + " │ ".join(cells) + " │"


@dataclass
class DatumBox(Val):
    letter: str = "A"

    def render(self) -> str:
        return f"│ {self.letter} │"


def is_self_referencing_datum(fcf_datums: str, attached_datum: str | None) -> bool:
    """True when an FCF datum reference string cites `attached_datum` as a single datum
    (e.g. '| ⟂ | 0.2 | A |' placed on Datum A itself — ASME Y14.5 violation).
    Compound common datums such as 'A-B' on Datum A are valid and return False."""
    if not fcf_datums or not attached_datum:
        return False
    target = attached_datum.strip().upper()
    if len(target) != 1 or not target.isalpha():
        return False
    for raw in re.split(r"[│|,;\s]+", fcf_datums):
        cell = re.sub(r"[ⓂⓁⓈ]", "", raw.strip().upper())
        if not cell or "-" in cell:
            continue
        if cell == target:
            return True
    return False


def _ann_datum_letters(ann: Ann) -> set[str]:
    return {p.letter.strip().upper() for ln in ann.lines for p in ln if isinstance(p, DatumBox) and p.letter}


def _ann_has_self_ref_fcf(ann: Ann, datum_letter: str) -> bool:
    return any(isinstance(p, Fcf) and is_self_referencing_datum(p.datums, datum_letter)
               for ln in ann.lines for p in ln)


def _kind(text: str) -> str | None:
    t = text.lower()
    for k in ("total runout", "runout", "flatness", "perpendicular", "parallel"):
        if k in t:
            return k
    return None


def parse(c) -> tuple[str, float, str] | None:
    """(kind, tolerance, datum reference) of a geometric-tolerance characteristic."""
    if abs(c.nominal) > 1e-9:
        return None
    if c.feature_id is not None and not (c.kind == "profile" and "journal" in c.description.lower()):
        return None  # a runout row the plan put on one journal (one row per frame) is still parsed
    k = _kind(c.description)
    if k is None:
        return None
    tol = c.plus + c.minus
    m = re.search(r"\(([^()]*)\)\s*$", c.description)
    inner = m.group(1) if m else c.description
    num_m = re.search(r"\d+(?:\.\d+)?", inner)
    after = inner[num_m.end():] if num_m else ""
    refs = re.findall(r"\b([A-Z](?:-[A-Z])*)\b", after)
    return k, tol, (refs[0] if refs else "")


def _target_words(c) -> str:
    d = c.description
    return d[:d.index("(")].lower() if "(" in d else d.lower()


# a plan row's reasons that make its frame a draft (not merely a default zone to confirm)
FLAGGED = ("not a design dimension", "not a clean design value", "no datum reference frame", "chosen by the draft",
           "assumed", "not found on the model", "no clocking", "do not fix every basic",
           "needs datums on the print")


def _flagged(c) -> list[str]:
    return [r for r in c.confidence.reasons if any(w in r for w in FLAGGED)]


_TOL_PAREN_RE = re.compile(r"\s*\((?=[^()]*(?:[+±/\u2212\u2013\u2014]|(?<![A-Za-z0-9])-\d))[^()]*\)")
_DATUM_SEP_RE = re.compile(r"[-│|,;\s]+")
_MODIFIER_RE = re.compile(r"[ⓂⓁⓈ]+$")
_FRAME_DATUM_TOKEN_RE = re.compile(r"^[A-Z]$")


def _strip_tol_parens(text: str) -> str:
    return _TOL_PAREN_RE.sub("", text).strip()


def _split_datum_tokens(refs) -> list[str]:
    tokens: list[str] = []
    for ref in refs:
        for raw in _DATUM_SEP_RE.split(str(ref or "")):
            tok = _MODIFIER_RE.sub("", raw.strip().upper())
            if tok and tok not in tokens:
                tokens.append(tok)
    return tokens


def _review_text(c, callout: str | None = None) -> str:
    """The note for a drafted true-position row: the callout it belongs to and that it
    waits on the engineer, with no zone or datum letters an inspector could take for a
    requirement."""
    if callout:
        # the callout without its limits ("(+0.027/0)"); a reference size "(20.2)" stays,
        # or the note would name no pocket ("2X X POCKET")
        name = _strip_tol_parens(callout)
        return f"{name}: LOCATION TOLERANCE AND DATUMS ARE A DRAFT, ENGINEER TO CONFIRM"
    d = c.description
    i = d.lower().find(" true position")
    lead = (d[:i] if i > 0 else "feature").strip()
    lead = re.sub(r"\s+around F\d+", "", re.sub(r"^F\d+(?:\.\.F\d+)?\s+", "", lead))
    # no geometric-tolerance word either: the note asks for a frame, it is not one
    return f"{lead.upper()}: LOCATION TOLERANCE AND DATUMS ARE A DRAFT, ENGINEER TO CONFIRM"


class Gdt:
    def __init__(self, b: Builder, geo, chars, part_notes: list[str], all_chars=None, datums=None):
        self.b, self.geo, self.chars, self.notes = b, geo, chars, part_notes
        self.datums = list(datums or [])  # the plan's datum reference frame
        self.referenced: set[str] = set()  # datum letters the frames placed here refer to
        self.all_chars = list(all_chars) if all_chars is not None else list(chars)
        self.reasons: list[str] = []
        self.placed: list = []
        self.used_notes: list[str] = []
        self.surface_anns: dict[str, Ann] = {}  # target key -> its frame callout
        self.from_print: set[str] = set()  # print datum letters the plan places on their feature

    # ---------- targets ----------
    def _front(self):
        return self.b.views["front"]

    def _sections(self):
        """Turned diameters as (feature, x0, x1, r) in the front view."""
        f = self._front()
        out = []
        for ft in self.geo.features:
            if ft.kind != FeatureKind.turned_diameter or ft.location is None:
                continue
            d = ft.params.get("diameter") or 0
            L = ft.params.get("length") or 0
            xc, _ = f.project(_vec(ft.location))
            out.append((ft, xc - L / 2, xc + L / 2, d / 2))
        return out

    def _axis_y(self) -> float:
        f = self._front()
        bb = f.bbox
        return (bb[1] + bb[3]) / 2

    def _journals(self) -> list:
        """Turned diameters with the tightest fit that appears on two or more of them."""
        fits: dict[str, list] = {}
        for c in self.all_chars:
            if c.feature_id is None:
                continue
            ft = next((x for x in self.geo.features if x.id == c.feature_id), None)
            if ft is None or ft.kind != FeatureKind.turned_diameter:
                continue
            fit = fit_of(c)
            if fit and "thread" not in c.description.lower():
                fits.setdefault(fit, []).append(ft)
        grp = [v for v in fits.values() if len(v) >= 2]
        if not grp:
            return []
        best = min(grp, key=lambda v: min((x.params.get("diameter") or 0) for x in v))
        return sorted(best, key=lambda x: self._front().project(_vec(x.location))[0])

    def _journal_point(self, ft):
        for s in self._sections():
            if s[0].id == ft.id:
                return ((s[1] + s[2]) / 2, self._axis_y() + s[3])
        return None

    def _flange_face_point(self):
        secs = self._sections()
        if not secs:
            log.debug("_flange_face_point: no turned sections (vlines=%d)", len(self._front().lines_v))
            return None
        fl = max(secs, key=lambda s: s[3])
        ya = self._axis_y()
        f = self._front()
        groove = next((x for x in self.geo.features if x.kind == FeatureKind.slot and x.params.get("groove")
                       and x.location is not None), None)
        xs = (fl[1], fl[2])
        if groove is not None:
            gx, _ = f.project(_vec(groove.location))
            x = min(xs, key=lambda q: abs(q - gx))
        else:
            bb = f.bbox
            x = min(xs, key=lambda q: min(abs(q - bb[0]), abs(q - bb[2])))
        # the face line itself (the cylinder ends short of it by the chamfer)
        outward = -1.0 if x == fl[1] else 1.0
        self._face_out = outward
        self._face_top = ya + fl[3]
        best = None
        for x1, y1, x2, y2 in f.lines_v:
            if abs(x1 - x2) > 1e-6 or max(y1, y2) <= ya + 1e-3:
                continue
            d = (x1 - x) * outward
            if not (-0.01 <= d <= 3.0) or max(y1, y2) < ya + 0.6 * fl[3]:
                continue
            lo, hi = max(min(y1, y2), ya), max(y1, y2)
            key = (-round(d, 3), -(hi - lo))  # the outermost line: the face, not a chamfer edge
            if best is None or key < best[0]:
                best = (key, x1, lo, hi)
        if best is None:
            log.debug(
                "_flange_face_point: no candidate face line (sections=%d, vlines=%d, groove=%s)",
                len(secs),
                len(f.lines_v),
                groove is not None,
            )
            return None
        y = (best[2] + best[3]) / 2
        if groove is not None:
            # the face between the groove and the rim (the groove is open in the section)
            go = (groove.params.get("outer_diameter") or 0) / 2
            if ya + go < best[3]:
                y = (max(best[2], ya + go) + best[3]) / 2
        return (best[1], y)

    def _face_point(self, low: bool, frac: float = 0.5, rank: int = 0):
        """A point on the face the tolerance controls, seen edge-on in the front view: the
        middle of the `rank`-th longest visible stretch of the top (or bottom) line, so a
        leader never ends at a pocket or step edge."""
        f = self._front()
        bb = f.bbox
        y = bb[1] if low else bb[3]
        ivs = sorted((min(x1, x2), max(x1, x2)) for x1, y1, x2, y2 in f.lines_v
                     if abs(y1 - y) < 1e-3 and abs(y2 - y) < 1e-3 and abs(x2 - x1) > 1e-3)
        merged = []
        for a, c in ivs:
            if merged and a <= merged[-1][1] + 1e-3:
                merged[-1] = (merged[-1][0], max(merged[-1][1], c))
            else:
                merged.append((a, c))
        if not merged:
            return None
        # a recess in the face (a pocket seen edge-on, hidden) breaks the stretch: the
        # face is only where the material is
        hs = []
        for pl in f.hidden:
            if len(pl) < 2:
                log.debug("_face_point: skipping degenerate hidden polyline with %d point(s)", len(pl))
                continue
            hs.extend(zip(pl, pl[1:]))
        cuts = sorted({round(a[0], 3) for a, c in hs if abs(a[0] - c[0]) < 1e-6
                       and min(abs(a[1] - y), abs(c[1] - y)) < 1e-3})
        recess = [(min(a[0], c[0]), max(a[0], c[0])) for a, c in hs if abs(a[1] - c[1]) < 1e-6
                  and 1e-3 < abs(a[1] - y) < 3.0]
        pieces = []
        for a, c in merged:
            xs = [a] + [x for x in cuts if a + 1e-3 < x < c - 1e-3] + [c]
            for p0, p1 in zip(xs, xs[1:]):
                m = (p0 + p1) / 2
                if not any(r0 - 1e-3 <= m <= r1 + 1e-3 for r0, r1 in recess):
                    pieces.append((p0, p1))
        merged = pieces or merged
        # the body's face, not a lug standing out of it
        try:
            from .bodyfaces import body_datums
            lo, hi = body_datums(self.geo)
            j = int(np.argmax(np.abs(f.xdir)))
            b0, b1 = sorted((lo[j] * f.xdir[j], hi[j] * f.xdir[j]))
            body = [(max(a, b0), min(c, b1)) for a, c in merged if min(c, b1) - max(a, b0) > 1.0]
            merged = body or merged
        except (ImportError, ValueError, IndexError, TypeError, AttributeError) as exc:
            # the point goes on the face's longest run instead of the body's part of it
            log.warning("face point in the front view: body extent not found (%s: %s); the whole face is used",
                        type(exc).__name__, exc)
        merged.sort(key=lambda iv: -(iv[1] - iv[0]))
        a, c = merged[min(rank, len(merged) - 1)]
        return (a + frac * (c - a), y)

    def _journal_size_callout(self, ft):
        """The diameter callout of journal `ft` (its size characteristic is bound to it)."""
        for a in self.b.anns:
            if a.kind != "callout" or a.view != "front":
                continue
            for v in a.values():
                if ft.id in v.feature_ids or any(getattr(c, "feature_id", None) == ft.id for c in v.chars):
                    return a
        return None

    def _size_callouts(self, pred) -> list[Ann]:
        out = []
        for a in self.b.anns:
            if a.kind != "callout":
                continue
            for v in a.values():
                if any(pred(c) for c in v.chars):
                    out.append(a)
                    break
        return out

    # ---------- placing ----------
    def _frame_callout(self, view: str, pt, lines, key: str) -> Ann:
        a = Ann(self.b.nid("G"), "callout", view, lines, target=pt, target_r=0.0, edge_snap=False)
        self.b.add(a)
        self.surface_anns[key] = a
        return a

    def _to_base(self, c, kind: str, tol: float, words: str) -> bool:
        """'Upright perpendicularity to base': the requirement names its own datum. The
        base's underside becomes datum feature A (a symbol on it in the front view) and
        the frame '⟂ tol A' is leadered to the upright's outer face."""
        if " to " not in words:
            return False
        tgt, base = words.split(" to ", 1)
        if not any(w in base for w in ("base", "bottom", "floor", "plate")):
            return False
        if not any(w in tgt for w in ("upright", "wall", "web", "leg", "side")):
            return False
        f = self.b.views.get("front")
        if f is None or not f.bbox:
            return False
        low = self._face_point(True)
        if low is None:
            return False
        b = f.bbox
        # the upright's outer face: the longest vertical visible line on either side
        best = None
        for x1, y1, x2, y2 in f.lines_v:
            if abs(x1 - x2) > 1e-6:
                continue
            for xe in (b[0], b[2]):
                if abs(x1 - xe) < 0.05:
                    L = abs(y2 - y1)
                    if best is None or L > best[0]:
                        best = (L, x1, min(y1, y2), max(y1, y2))
        if best is None or best[0] < 0.5 * (b[3] - b[1]):
            return False
        used = {v.letter for a in self.b.anns for ln in a.lines for v in ln if isinstance(v, DatumBox)}
        letter = next(ch for ch in "ABCDEFGHJKLMNPRSTUVWXYZ" if ch not in used)
        da = self.surface_anns.get("low")
        if da is not None:
            da.lines += [[SPACER], [DatumBox(0.0, unit="gdt", letter=letter)]]
        else:
            # under the base, away from the upright: the symbol does not crowd the frame
            x = b[0] + 0.7 * (b[2] - b[0]) if abs(best[1] - b[0]) < 1e-3 else b[0] + 0.3 * (b[2] - b[0])
            da = Ann(self.b.nid("G"), "callout", "front", [[DatumBox(0.0, unit="gdt", letter=letter)]],
                     target=(x, low[1]), target_r=0.0)
            da.notes.append("datum-tip")
            da.face_dir = (1.0, 0.0)
            self.b.add(da)
        val = Fcf(0.0, unit="gdt", sym=SYM[kind], tol=tol, datums=letter, chars=[c])
        y = best[2] + 0.92 * (best[3] - best[2])
        a = self._frame_callout("front", (best[1], y), [[val]], "upright")
        # from outside the part, never through the section
        a.cone = (-0.6 if abs(best[1] - b[0]) < 1e-3 else 0.6, 0.8, 60.0)
        return True

    def apply(self) -> None:
        rot = self.b.o.family == "rotational"
        for c in self.chars:
            p = parse(c)
            if p is None:
                continue
            kind, tol, ref = p
            if not ref and c.datum_refs:
                ref = " │ ".join(c.datum_refs)  # the plan's own datum reference
            words = _target_words(c)
            sym = SYM[kind]
            if kind in ("perpendicular", "parallel") and ref and self._on_named_face(c, kind, tol, ref, words):
                self.placed.append(c)
                if c.requirement in self.notes:
                    self.used_notes.append(c.requirement)  # the print note is now the frame
                continue
            if kind in ("perpendicular", "parallel") and not ref and not rot and self._to_base(c, kind, tol, words):
                self.placed.append(c)
                continue
            if kind in ("perpendicular", "parallel", "position") and not ref:
                self.reasons.append(f"{c.id} '{c.description}': a {kind} tolerance needs a datum reference; "
                                    "shown as a note")
                continue
            if kind in ("runout", "total runout") and rot:
                if "journal" in words:
                    js = self._journals()
                    own = set(c.feature_ids or [])
                    if own:
                        js = [ft for ft in js if ft.id in own]  # the plan's row for this journal's frame
                    if not js:
                        continue
                    for k, ft in enumerate(js):
                        val = Fcf(0.0, unit="gdt", sym=sym, tol=tol, datums=ref)
                        if k == 0 or own:
                            val.chars.append(c)
                        # under the journal's own size callout: the frame (and the datum
                        # below it) then applies to the journal axis (Y14.5 7.11)
                        size = self._journal_size_callout(ft)
                        if size is not None:
                            size.lines.append([val])
                            self.surface_anns[f"journal:{ft.id}"] = size
                            continue
                        pt = self._journal_point(ft)
                        if pt is None:
                            continue
                        self._frame_callout("front", pt, [[val]], f"journal:{ft.id}")
                    self.placed.append(c)
                    continue
                if "face" not in words:
                    log.debug("skipping %s %s: no 'face' keyword in description/note", c.id, kind)
                    continue
                pt = self._flange_face_point()
                if pt is None:
                    log.debug(
                        "skipping %s %s: flange face point unavailable (sections=%d, vlines=%d)",
                        c.id,
                        kind,
                        len(self._sections()),
                        len(self._front().lines_v),
                    )
                    continue
                val = Fcf(0.0, unit="gdt", sym=sym, tol=tol, datums=ref, chars=[c])
                top = getattr(self, "_face_top", None)
                if top is not None:
                    # on an extension line of the face, beyond the rim: it reads as the face,
                    # never as the outside diameter at the corner (Y14.5 7.4)
                    # carried up past the overall-length dimension above the flange, so the
                    # leader meets it clear of that dimension's extension line
                    self.b.thread_lines.append(("front", (pt[0], top + 1.0), (pt[0], top + 27.0)))
                    pt = (pt[0], top + 24.0)
                a = self._frame_callout("front", pt, [[val]], "face")
                # in at about 45 degrees from the inboard side, never along the line
                a.cone = (-0.7 * getattr(self, "_face_out", -1.0), 0.7, 20.0)
                self.placed.append(c)
                continue
            if kind == "flatness":
                low = any(w in words for w in ("device", "under", "bottom", "base", "pad"))
                pt = self._face_point(low)
                if pt is None:
                    continue
                val = Fcf(0.0, unit="gdt", sym=sym, tol=tol, chars=[c])
                self._frame_callout("front", pt, [[val]], "low" if low else "high")
                self.placed.append(c)
                continue
            if kind in ("perpendicular", "parallel") and "bore" in words:
                bores = self._size_callouts(lambda ch: ch.feature_id is not None and fit_of(ch) is not None
                                            and "hole dia" in ch.description)
                if not bores:
                    continue
                for k, a in enumerate(bores):
                    if any(is_self_referencing_datum(ref, L) for L in _ann_datum_letters(a)):
                        self.reasons.append(f"{c.id} '{c.description}': refused self-referencing datum frame "
                                            f"citing {ref} on its own datum feature")
                        continue
                    val = Fcf(0.0, unit="gdt", sym=sym, tol=tol, datums=ref)
                    if k == 0:
                        val.chars.append(c)
                    a.lines.append([val])
                self.placed.append(c)
                continue
        self._datums()
        self._positions()
        if v2("origin"):
            self._ordinate_origins()
        self._plan_datums()
        self._ensure_primary_datum_a()
        self._verify_frame_datums()
        self._ensure_fcfs_attached()

    # ---------- the plan's true positions and datum reference frame ----------
    def _feature_callout(self, fids: set[str]) -> Ann | None:
        for a in self.b.anns:
            if a.kind == "callout" and any(fids & set(v.feature_ids) for v in a.values()):
                return a
        return None

    def _positions(self) -> None:
        """A true-position row of the plan (zone, datum references, basic location)
        becomes a frame under the size callout of the features it controls."""
        by_letter = {d.letter: d for d in self.datums}
        review = self.b.__dict__.setdefault("review_text", {})
        for c in self.chars:
            if c in self.placed or c.kind not in ("position", "profile") or abs(c.nominal) > 1e-9:
                continue
            if not c.datum_refs:
                if c.kind == "profile" and "outline profile" in c.description and _flagged(c):
                    # an outline to the model with no confirmed datums: a flagged review note
                    # naming the callout, never a tolerance an inspector would measure to
                    fids = set(c.feature_ids or ([c.feature_id] if c.feature_id else []))
                    own = self._feature_callout(fids) if fids else None
                    if own is not None and own.lines:
                        name = _strip_tol_parens(own.text_lines()[0])
                        review[c.id] = f"{name}: OUTLINE TOLERANCE TO THE MODEL AND DATUMS ARE A DRAFT, " \
                                       "ENGINEER TO CONFIRM"
                        self.reasons.append(f"{c.id} '{c.description}': the plan flags it ({_flagged(c)[0]}); "
                                            "shown as a review note until the engineer confirms the datums")
                elif "true position" in c.description.lower() and (c.plus + c.minus) <= 1e-9:
                    # never emit unvalued 'TRUE POSITION' prose with no zone or datums into notes
                    fids = set(c.feature_ids or ([c.feature_id] if c.feature_id else []))
                    own = self._feature_callout(fids) if fids else None
                    review[c.id] = _review_text(c, own.text_lines()[0] if own is not None and own.lines else None)
                    self.reasons.append(f"{c.id} '{c.description}': no tolerance zone or datums; "
                                        "shown as a review note until the engineer confirms the datums")
                continue
            sym = SYM["profile"] if "outline profile" in c.description else SYM["position"]
            tol = c.plus + c.minus
            fids = set(c.feature_ids or ([c.feature_id] if c.feature_id else []))
            letters = _split_datum_tokens(c.datum_refs)
            draft = [r for r in letters if r not in by_letter or by_letter[r].source == "draft"]
            flags = _flagged(c)
            if draft or flags:
                # a drafted datum reference frame or basic location is not a requirement yet:
                # a flagged review note naming the feature's callout, never a frame an
                # inspector would measure to
                own = self._feature_callout(fids) if fids else None
                review[c.id] = _review_text(c, own.text_lines()[0] if own is not None and own.lines else None)
                why = (f"its datum reference frame ({', '.join(c.datum_refs)}) is a draft" if draft
                       else f"the plan flags it ({flags[0]})")
                self.reasons.append(f"{c.id} '{c.description}': {why}; shown as a review note until the engineer "
                                    "confirms the datums and the zone")
                continue
            a = self._feature_callout(fids) if fids and tol > 0 else None
            if a is None:
                continue
            ref_str = " │ ".join(c.datum_refs)
            if any(is_self_referencing_datum(ref_str, L) for L in _ann_datum_letters(a)):
                self.reasons.append(f"{c.id} '{c.description}': refused self-referencing datum frame "
                                    f"citing {ref_str} on its own datum feature")
                continue
            a.lines.append([Fcf(0.0, unit="gdt", sym=sym, tol=tol, datums=ref_str,
                                dia=c.zone == "diameter", chars=[c])])
            self.placed.append(c)
            self.referenced.update(_split_datum_tokens(c.datum_refs))
            self.b.positioned = getattr(self.b, "positioned", set()) | set(fids)
            for o in self.b.anns:
                if not any(fids & set(v.feature_ids) for v in o.values()):
                    continue
                if o.kind in ("linear", "ordinate") and not o.ref:
                    if o.char_ids:
                        # an engineer +/- on a location the position also controls: located twice.
                        # An ordinate shared with another feature (the pattern centre is the
                        # seat's centre) locates that feature, not the positioned members.
                        twice = [x.id for v in o.values() for x in v.chars
                                 if set(x.feature_ids or ([x.feature_id] if x.feature_id else [])) & fids
                                 and ((x.measure.quantity == "location") if getattr(x, "measure", None) is not None
                                      else x.kind not in ("depth", "diameter", "width", "length", "radius", "size"))]
                        if twice:
                            self.reasons.append(f"{c.id} positions {', '.join(sorted(fids))}, which "
                                                f"{', '.join(dict.fromkeys(twice))} also locates with +/- limits; the "
                                                "plan must make the location basic or drop the position row")
                    elif any(not v.chars and v.unit == "mm" and v.nominal is not None
                             and abs(v.nominal * 100 - round(v.nominal * 100)) > 1e-6 for v in o.values()):
                        continue  # a computed coordinate prints rounded, for reference: never basic (exact)
                    else:
                        o.basic = True  # its untoleranced location dimensions are basic
                        for v in o.values():
                            v.ref = False  # basic, not reference: the frame controls it
                        self._from_datum(o, c, [by_letter[r] for r in letters if r in by_letter])
                elif o.kind == "callout":
                    for v in o.values():
                        if v.role in ("pcd", "pitch", "pattern", "angle") and fids & set(v.feature_ids):
                            if v.chars:
                                self.reasons.append(f"{c.id} positions {', '.join(sorted(fids))}, whose pattern "
                                                    f"{v.chars[0].id} also tolerates with +/- limits; the plan must "
                                                    "make it basic or drop the position row")
                            else:
                                v.basic = True  # the bolt circle, pitch or square of a positioned pattern

    def _from_datum(self, o: Ann, c, datums: list) -> None:
        """A basic location runs from the datum plane the frame cites, not from whatever
        face the annotator chose: when a cited plane datum is seen edge-on across the
        dimension, the end that is not on the feature moves onto that plane and the value
        is the plan's basic along the datum normal (Y14.5: basic dimensions originate at
        the datums). A plan basic the model does not show is reported, never printed.

        An ordinate is one of a set: its zero moves for the whole set at once, after every
        frame is placed (_ordinate_origins)."""
        if o.kind == "ordinate":
            self.__dict__.setdefault("ord_rows", []).append((o, c, datums))
            return
        if o.kind != "linear":
            return
        v = self.b.views.get(o.view)
        if v is None:
            return
        k = 0 if o.orient == "h" else 1
        vals = o.values()
        if len(vals) != 1:
            return
        if v2("origin") and not vals[0].chars and o.rank == 0 and vals[0].quantity == "location":
            org = self._origin_of(v, k, c, datums)
            if org is not None and abs(o.p2[k] - org[1]) < 1e-3 and abs(o.p1[k] - org[1]) > 1e-3:
                # the feature sits on the datum axis its frame locates it from (a bolt circle
                # around datum bore B): its basic location is zero, implied by the frame; a
                # basic from the part's edge would bypass the datum
                self.__dict__.setdefault("zero_basics", []).append(o)  # removed after the loop
                return
        for d in datums:
            if d.kind != "plane" or d.origin is None or d.direction is None:
                continue
            dv = _vec(d.direction)
            dn = float(np.linalg.norm(dv))
            if dn <= 1e-12:
                log.warning("skipping datum %s in _from_datum: degenerate direction vector", getattr(d, "letter", "?"))
                continue
            n = v.project_dir(dv)
            if abs(abs(n[k]) - 1.0) > 1e-3:
                continue  # not seen edge-on across this dimension
            at = v.project(_vec(d.origin))[k]
            ends = [o.p1, o.p2]
            # the plan's basic value along the datum normal: the number the sheet prints
            from mfgr.inspection.plan import _drf_origin

            fid = set(vals[0].feature_ids)
            bl = [b for b in (c.basic or []) if b.feature_id in fid] or list(c.basic or [])
            nrm = dv / dn
            bb_min = (self.geo.bbox.min.x, self.geo.bbox.min.y, self.geo.bbox.min.z)
            drf_org = np.array(_drf_origin(self.datums, bb_min), dtype=float)
            plan_v = (abs(float((drf_org + np.array([bl[0].x, bl[0].y, bl[0].z]) - _vec(d.origin)) @ nrm))
                      if len(bl) == 1 else None)
            if any(abs(e[k] - at) < 1e-3 for e in ends):
                j = None  # already from the datum
                other = max(ends, key=lambda e: abs(e[k] - at))
            else:
                j = min((0, 1), key=lambda i: abs(ends[i][k] - at))  # the end nearer the plane
                other = ends[1 - j]
                if (other[k] - at) * (other[k] - ends[j][k]) <= 0:
                    return  # the plane is not on that end's side of the feature
            seen = abs(other[k] - at)
            if plan_v is not None and abs(plan_v - seen) > 0.01:
                self.reasons.append(f"{c.id}: the plan's basic {num(plan_v)} from datum {d.letter} does not match "
                                    f"the model ({num(seen)}); the dimension is left as drawn")
                return
            if j is not None:
                e = list(ends[j])
                e[k] = at
                ends[j] = (e[0], e[1])
                o.p1, o.p2 = ends
                if j == 0:
                    o.r1 = 0.0
                else:
                    o.r2 = 0.0
            vals[0].nominal = plan_v if plan_v is not None else round(seen, 6)
            return

    @staticmethod
    def _origin_of(v, k: int, c, datums: list):
        """(letter, view coordinate) of the datum feature the row's basics run from along
        view axis k: the datum its measure cites (from_ref), else the first datum of its
        frame that fixes that coordinate: an axis seen end-on (both coordinates) or lying
        across k, a plane seen edge-on across k. The primary face seen flat fixes none."""
        m = getattr(c, "measure", None)
        first = getattr(m, "from_ref", None) if m is not None else None
        order = sorted(datums, key=lambda d: d.letter != first)
        for d in order:
            if d.origin is None or d.direction is None:
                continue
            dv = _vec(d.direction)
            nn = float(np.linalg.norm(dv))
            if nn <= 1e-12:
                log.warning("skipping datum %s in _origin_of: degenerate direction vector", getattr(d, "letter", "?"))
                continue
            nd = v.project_dir(dv)
            nd = (nd[0] / nn, nd[1] / nn)
            if d.kind == "axis":
                ok = math.hypot(*nd) < 1e-3 or abs(nd[k]) < 1e-3
            else:
                ok = abs(abs(nd[k]) - 1.0) < 1e-3
            if ok:
                return d.letter, float(v.project(_vec(d.origin))[k])
        return None

    def _ordinate_origins(self) -> None:
        """An ordinate set's zero sits on the datum feature its basic rows cite, never on
        an arbitrary face (Y14.5: basic dimensions originate at the datums). Per set:
        - the rows' datum feature is the zero; rows citing two different ones leave it;
        - a positioned value centred on its own datum axis (a bolt circle around a datum
          bore) is located by that axis: it needs no ordinate, and one on another datum
          than the zero is dropped;
        - the value at the new zero becomes the zero; if a plan row locates that datum
          feature from the old zero face ('X 36 from the left end face'), the row becomes
          a linear dimension from that face to the datum, toleranced and ballooned;
        - an overall size folded into the set goes back to a linear dimension;
        - the old zero face, located by no row, stays as a reference ordinate;
        - a set holding any other row measured from the old face is left as drawn."""
        for o in self.__dict__.get("zero_basics") or []:
            if o in self.b.anns:
                self.b.anns.remove(o)
        rows = self.__dict__.get("ord_rows") or []
        sets: dict = {}
        for o, c, datums in rows:
            v = self.b.views.get(o.view)
            if v is None:
                continue
            k = 0 if o.axis == "x" else 1
            org = self._origin_of(v, k, c, datums)
            if org is None:
                continue
            sets.setdefault((o.view, o.axis, round(o.datum, 6)), []).append((o, c, org))
        for (vname, axis, old), ents in sets.items():
            v = self.b.views[vname]
            k = 0 if axis == "x" else 1
            on_own = [(o, c, org) for o, c, org in ents if abs(o.p1[k] - org[1]) < 1e-3]
            needs = {(org[0], round(org[1], 4)) for o, c, org in ents if (o, c, org) not in on_own}
            if len(needs) > 1:
                self.reasons.append(f"{vname} {axis.upper()} ordinates: the basics run from datums "
                                    f"{', '.join(sorted(n[0] for n in needs))} at once; the zero is left on the face")
                continue
            if needs:
                letter, at = next(iter(needs))
            elif on_own:
                letter, at = min(((org[0], round(org[1], 4)) for _, _, org in on_own))
            else:
                continue
            drop = [o for o, c, org in on_own if org[0] != letter]
            if any(x.chars for o in drop for x in o.values()):
                continue  # a plan row on that value: never dropped
            bb = v.bbox
            if abs(at - old) < 1e-3 or not (bb[k] - 1e-3 <= at <= bb[k + 2] + 1e-3):
                continue
            same = [o for o in self.b.anns if o.kind == "ordinate" and o.view == vname and o.axis == axis
                    and abs(o.datum - old) < 1e-6 and o not in drop]
            zero = next((o for o in same if not o.values()), None)
            if zero is None:
                continue
            here = next((o for o in same if o.values() and abs(o.p1[k] - at) < 1e-3
                         and getattr(o, "overall_linear", None) is None), None)
            overall = [o for o in same if getattr(o, "overall_linear", None) is not None]
            others = [o for o in same if o is not zero and o is not here and o not in overall]
            if any(val.chars for o in others for val in o.values()):
                self.reasons.append(f"{vname} {axis.upper()} ordinates: a plan row runs from the old zero face; "
                                    f"the zero is left there, not on datum {letter}")
                continue
            for o in drop:
                self.b.anns.remove(o)
            for o in overall:
                self.b.anns.remove(o)
                self.b.add(o.overall_linear)
            jw = int(np.argmax(np.abs(v.xdir if axis == "x" else v.ydir)))
            face = zero.p1
            if here is not None:
                self.b.anns.remove(here)
                zero.p1, zero.r1 = here.p1, here.r1
            else:
                zero.p1, zero.r1 = _extreme_point(v, at, zero.side, axis), 0.0
            zero.datum = at
            if here is not None and any(val.chars for val in here.values()):
                # the row locating the datum feature from the old face: a linear dimension,
                # its tolerance stated (the basics around it run from the feature it locates)
                for val in here.values():
                    val.kind = "explicit"
                    val.ref = False
                self.b.add(Ann(self.b.nid("D"), "linear", vname, here.lines, orient="h" if k == 0 else "v",
                               side=here.side, p1=face, p2=here.p1, r2=here.r1, rank=0))
            else:
                self.b.add(Ann(self.b.nid("O"), "ordinate", vname,
                               [[Val(round(abs(face[k] - at), 4), waxis="XYZ"[jw], quantity="location",
                                     what="offset", from_ref=letter, unplanned=True)]],
                               axis=axis, side=zero.side, datum=at, p1=face, rank=0))
            zero.zero_moved = True  # layout: its values step off the linears' extension lines
            for o in others:
                o.datum = at
                o.zero_moved = True
                for val in o.values():
                    val.nominal = round(abs(o.p1[k] - at), 4)
                    val.from_ref = letter

    def _on_named_face(self, c, kind: str, tol: float, ref: str, words: str) -> bool:
        """'Motor seat parallelism 0.1 to datum A': the face the row names is a plane
        datum of the plan ("Datum B = motor seat face"): the frame is leadered to that
        face where it is seen edge-on."""
        subj = words.split(f" {kind}")[0]
        sw = {w for w in re.split(r"[^a-z]+", subj) if len(w) >= 3} - {"face", "the", "surface"}
        if not sw:
            return False
        for d in self.datums:
            if d.kind != "plane" or d.origin is None or d.direction is None or is_self_referencing_datum(ref, d.letter):
                continue
            dw = set(re.split(r"[^a-z]+", (d.note or "").lower()))
            if not sw <= dw:
                continue
            hit = self._plane_point(_vec(d.direction), _vec(d.origin))
            if hit is None:
                return False
            vn, pt, _ = hit
            val = Fcf(0.0, unit="gdt", sym=SYM[kind], tol=tol, datums=ref, chars=[c])
            self._frame_callout(vn, pt, [[val]], f"face:{d.letter}")
            self.referenced |= {x for r in ref.split(" │ ") for x in r.split("-")}
            return True
        return False

    def _plane_point(self, n, origin):
        """(view, point) on a visible edge of the datum plane, seen edge-on."""
        n = np.asarray(n, dtype=float)
        o = np.asarray(origin, dtype=float)
        for vn in ("front", "top", "right"):
            v = self.b.views.get(vn)
            if v is None or abs(float(n @ v.zdir)) > 1e-3:
                continue
            dx, dy = v.project_dir(n)
            ox, oy = v.project(o)
            best = None
            # the face line itself, or the nearest one parallel to it within an edge break
            # (a plan face plane carried out over a chamfer sits a fraction off the line)
            for x1, y1, x2, y2 in v.lines_v:
                if abs(dx) > 0.99 and abs(x1 - x2) < 1e-6 and abs(x1 - ox) < 1.5:
                    off, L, p = abs(x1 - ox), abs(y2 - y1), (x1, min(y1, y2) + 0.25 * abs(y2 - y1))
                elif abs(dy) > 0.99 and abs(y1 - y2) < 1e-6 and abs(y1 - oy) < 1.5:
                    off, L, p = abs(y1 - oy), abs(x2 - x1), (min(x1, x2) + 0.25 * abs(x2 - x1), y1)
                else:
                    continue
                key = (round(off, 2), -L)
                if best is None or key < best[0]:
                    best = (key, p, (0.0, 1.0) if abs(dx) > 0.99 else (1.0, 0.0))
            if best is not None:
                return vn, best[1], best[2]
        return None

    def _seat_datum_tip(self, d, ft, a: Ann, box) -> Ann | None:
        """A callout giving several diameters of one feature (a through hole and its
        counterbore seat): a datum symbol hung under it reads as its first line's hole.
        When the plan's datum names one of those diameters (its note gives the size), the
        symbol gets its own leader to that diameter's circle instead."""
        dias = [v for v in a.values() if v.prefix.startswith(DIA) and ft.id in v.feature_ids and v.nominal]
        if len(dias) < 2:
            return None
        m = re.search(r"\b(\d+(?:\.\d+)?)\b", d.note or "")
        if m is None:
            return None
        size = float(m.group(1))
        if not any(abs(v.nominal - size) < 0.01 for v in dias) or ft.location is None:
            return None
        r = size / 2
        for vname in ("top", "front", "right"):
            v = self.b.views.get(vname)
            if v is None:
                continue
            cx, cy = v.project(_vec(ft.location))
            if not any(k.visible and abs(k.r - r) < 0.02 and math.hypot(k.cx - cx, k.cy - cy) < 0.05
                       for k in v.circles):
                continue
            # on the seat circle, off the quadrant points the size callout's leader takes
            # (it would read as that callout's), where the view's other circles leave room
            best = None
            for ang in (300.0, 240.0, 30.0, 150.0, 330.0, 210.0, 60.0, 120.0):
                t = math.radians(ang)
                px, py = cx + r * math.cos(t), cy + r * math.sin(t)
                clear = min((abs(math.hypot(k.cx - px, k.cy - py) - k.r) for k in v.circles
                             if abs(k.r - r) > 0.02 or math.hypot(k.cx - cx, k.cy - cy) > 0.05), default=1e9)
                if clear >= 2.0:
                    best = (clear, px, py, t)
                    break
                if best is None or clear > best[0]:
                    best = (clear, px, py, t)
            _, px, py, t = best
            tip = Ann(self.b.nid("G"), "callout", vname, [[box]], target=(px, py), target_r=0.0,
                      edge_dir=(-math.sin(t), math.cos(t)), edge_snap=False)
            tip.notes.append("datum-tip")
            return tip
        return None

    def _face_frame(self, hit) -> Ann | None:
        """The frame callout already on the top or bottom face of the front view, when
        the datum plane is that face."""
        if hit is None or hit[0] != "front" or hit[2] != (1.0, 0.0):
            return None
        bb = self._front().bbox
        y = hit[1][1]
        key = "low" if abs(y - bb[1]) < 1e-3 else "high" if abs(y - bb[3]) < 1e-3 else None
        return self.surface_anns.get(key) if key else None

    def _plan_datums(self) -> None:
        """A datum feature symbol for every DRF letter a placed frame refers to and the
        sheet does not show yet; one that cannot be placed is said, never dropped."""
        shown = {p.letter for a in self.b.anns for ln in a.lines for p in ln if isinstance(p, DatumBox)}
        # a datum the plan locates from ('position Y 12 from datum B') is on the print too:
        # the inspector needs the face the dimension starts at
        cited = {m.upper() for c in self.all_chars
                 for m in re.findall(r"\b(?:from|below|above|outside|inside) datum ([A-Z])\b", c.description, re.I)}
        for d in self.datums:
            if d.letter in shown:
                continue
            if d.letter not in self.referenced and d.letter not in cited and \
                    not (d.source != "draft" and d.letter in self.from_print):
                continue
            box = DatumBox(0.0, unit="gdt", letter=d.letter)
            done = False
            ft = next((x for x in self.geo.features if x.id == d.feature_id), None)
            if d.kind == "axis" and ft is not None:
                a = self._feature_callout({ft.id})
                seat = self._seat_datum_tip(d, ft, a, box) if a is not None else None
                if seat is not None:
                    self.b.add(seat)
                    done = True
                elif a is not None and not _ann_has_self_ref_fcf(a, d.letter):
                    a.lines += [[SPACER], [box]]
                    done = True
                elif ft.kind == FeatureKind.turned_diameter and self.b.o.family == "rotational":
                    pt = self._journal_point(ft)
                    if pt is not None:
                        a = Ann(self.b.nid("G"), "callout", "front", [[box]], target=pt, target_r=0.0,
                                edge_dir=(1.0, 0.0))
                        a.notes.append("datum-tip")
                        self.b.add(a)
                        done = True
            elif d.kind == "plane" and ft is not None and ft.kind == FeatureKind.slot and \
                    self._feature_callout({ft.id}) is not None:
                # a centre plane (a keyway's): the symbol goes on the width callout of the
                # feature it is the centre plane of (Y14.5 3.3.2, a feature of size)
                a = self._feature_callout({ft.id})
                a.lines += [[SPACER], [box]]
                done = True
            elif d.kind == "plane" and d.direction is not None and d.origin is not None:
                hit = self._plane_point(_vec(d.direction), _vec(d.origin))
                fr = self._face_frame(hit)
                if fr is not None and not _ann_has_self_ref_fcf(fr, d.letter):
                    fr.lines += [[SPACER], [box]]  # the face already carries a frame: the datum stands on it
                    done = True
                elif hit is not None:
                    tgt, cone = hit[1], None
                    v = self.b.views[hit[0]]
                    bb = v.bbox
                    if hit[2] == (0.0, 1.0):
                        # an end face of the outline: the symbol stands on an extension line of
                        # the face beyond the part, its leader square to it (short, crossing nothing)
                        on = [(y1, y2) for x1, y1, x2, y2 in v.lines_v
                              if abs(x1 - tgt[0]) < 1e-3 and abs(x2 - tgt[0]) < 1e-3]
                        top = max(max(p) for p in on) if on else bb[3]
                        bot = min(min(p) for p in on) if on else bb[1]
                        flag_ends = [(tgt[0], top, 1.0), (tgt[0], bot, -1.0)]
                        cone = (1.0 if tgt[0] > (bb[0] + bb[2]) / 2 else -1.0, 0.0, 35.0)
                    a = Ann(self.b.nid("G"), "callout", hit[0], [[box]], target=tgt, target_r=0.0,
                            edge_dir=hit[2])
                    if cone is not None:
                        a.cone = cone
                        a.flag = cone[0]  # box straight beside an extension line of the face, where it has room
                        a.flag_ends = flag_ends
                    a.notes.append("datum-tip")
                    self.b.add(a)
                    done = True
            if done:
                shown.add(d.letter)
            else:
                self.reasons.append(f"datum {d.letter} ({d.note or d.kind}): its feature is not on a view; add the "
                                    "datum feature symbol")

    def _datums(self) -> None:
        if self.datums and v2("datums"):
            self._note_datums_from_plan()
            return
        rot = self.b.o.family == "rotational"
        for note in self.notes:
            m = re.match(r"^\s*datums?\s+([A-Z](?:\s*(?:,|and)\s*[A-Z])*)\s*=\s*(.+)$", note, re.I)
            if not m:
                continue
            letters = re.findall(r"[A-Z]", m.group(1))
            what = m.group(2).lower()
            done = 0
            plan_planes = {d.letter for d in self.datums if d.source != "draft" and d.kind == "plane"
                           and d.origin is not None and d.direction is not None}
            if ("face" in what or "plane" in what) and letters and set(letters) <= plan_planes:
                # the plan found the named face (a flange face, an end face): its symbol goes
                # on that face, never on whichever face is on top of the view
                self.from_print |= set(letters)
                self.used_notes.append(note)
                continue
            if "journal" in what and rot:
                js = self._journals()
                if len(js) < len(letters):
                    missing = ", ".join(letters[len(js):])
                    self.reasons.append(f"datum note '{note}': no journal found for {missing}; kept as a note")
                for letter, ft in zip(letters, js):  # front journal first
                    a = self.surface_anns.get(f"journal:{ft.id}")
                    if a is None:
                        pt = self._journal_point(ft)
                        if pt is None:
                            continue
                        a = Ann(self.b.nid("G"), "callout", "front", [], target=pt, target_r=0.0,
                                edge_dir=(1.0, 0.0))
                        a.notes.append("datum-tip")
                        self.b.add(a)
                    else:
                        a.lines.append([SPACER])
                    a.lines.append([DatumBox(0.0, unit="gdt", letter=letter)])
                    done += 1
            elif "bore" in what:
                dm = re.search(r"(\d+(?:\.\d+)?)", what)
                dia = float(dm.group(1)) if dm else None
                cs = self._size_callouts(lambda ch: ch.feature_id is not None and "hole dia" in ch.description
                                         and (dia is None or abs(ch.nominal - dia) < 0.01))
                if cs and letters:
                    cs[0].lines += [[SPACER], [DatumBox(0.0, unit="gdt", letter=letters[0])]]
                    done = 1
                elif letters and set(letters) <= {d.letter for d in self.datums
                                                  if d.source != "draft" and d.feature_id}:
                    # the plan names the bore (a counterbore's seat): the plan's datum
                    # symbol goes on that feature's callout and the note is spent
                    self.from_print |= set(letters)
                    self.used_notes.append(note)
                    continue
            elif "face" in what and letters:
                low = any(w in what for w in ("device", "under", "bottom", "base"))
                a = self.surface_anns.get("low" if low else "high")
                if a is not None and not _ann_has_self_ref_fcf(a, letters[0]):
                    a.lines += [[SPACER], [DatumBox(0.0, unit="gdt", letter=letters[0])]]
                    done = 1
                else:
                    pt = self._face_point(low)
                    if pt is not None:
                        a = Ann(self.b.nid("G"), "callout", "front", [[DatumBox(0.0, unit="gdt",
                                                                                letter=letters[0])]],
                                target=pt, target_r=0.0, edge_dir=(1.0, 0.0))
                        a.notes.append("datum-tip")
                        self.b.add(a)
                        done = 1
            if done and done >= len(letters):
                self.used_notes.append(note)
            elif "journal" in what and rot and len(js) < len(letters):
                pass  # missing journal letter(s) already recorded above; note stays kept
            elif letters:
                self.reasons.append(f"datum note '{note}': the datum feature was not found; kept as a note")
        self._ordinate_datums()

    def _note_datums_from_plan(self) -> None:
        """MFGR_DRAWING_V2=datums: the plan's datum reference frame is the one source of
        datum letters. A 'Datum A = ...' note the plan covers is spent (its symbol goes on
        the plan's feature in _plan_datums); one naming a letter the plan has not is kept
        and said. No letter is invented for an ordinate zero face."""
        letters_plan = {d.letter for d in self.datums}
        for note in self.notes:
            m = re.match(r"^\s*datums?\s+([A-Z](?:\s*(?:,|and)\s*[A-Z])*)\s*=\s*(.+)$", note, re.I)
            if not m:
                continue
            letters = set(re.findall(r"[A-Z]", m.group(1)))
            if letters and letters <= letters_plan:
                self.from_print |= letters
                self.used_notes.append(note)
            else:
                miss = ", ".join(sorted(letters - letters_plan))
                self.reasons.append(f"datum note '{note}': the plan has no datum {miss}; kept as a note")

    def _ordinate_datums(self) -> None:
        """Where ordinates run from body faces rather than from the part's extremes (lugs
        stand out of the body), the zero faces are named datum features: the face the
        flatness controls first, then each ordinate zero face, so the inspector sets up
        on the faces the drawing measures from."""
        if not getattr(self.b, "datum_faces", None):
            return
        used = {v.letter for a in self.b.anns for ln in a.lines for v in ln if isinstance(v, DatumBox)}
        free = iter(ch for ch in "ABCDEFGHJKLMNPRSTUVWXYZ" if ch not in used)
        if not used:
            for key in ("low", "high"):
                a = self.surface_anns.get(key)
                if a is not None:
                    ltr = next(free, None)
                    if ltr is None:
                        self.reasons.append(f"ordinate datum {key}: no datum letter available")
                    else:
                        a.lines += [[SPACER], [DatumBox(0.0, unit="gdt", letter=ltr)]]
                        used.add(ltr)
                    break
        ordinates_by_view_other: dict[tuple[str | None, str], list[float]] = {}
        ordin_anns: list[Ann] = []
        for q in self.b.anns:
            if q.kind == "ordinate":
                ordin_anns.append(q)
                if q.p1 is not None:
                    coord = q.p1[0] if q.axis == "x" else q.p1[1]
                    ordinates_by_view_other.setdefault((q.view, q.axis), []).append(coord)
        seen = set()
        for o in ordin_anns:
            if o.datum is None:
                continue
            v = self.b.views.get(o.view)
            if v is None:
                continue
            d = v.xdir if o.axis == "x" else v.ydir
            j = int(np.argmax(np.abs(d)))
            key = (j, round(float(o.datum * d[j]), 3))
            if key in seen:
                continue
            seen.add(key)
            k = 0 if o.axis == "x" else 1
            segs = [(x1, y1, x2, y2) for x1, y1, x2, y2 in v.lines_v
                    if abs((x1, y1)[k] - o.datum) < 1e-3 and abs((x2, y2)[k] - o.datum) < 1e-3]
            if not segs:
                continue
            s = max(segs, key=lambda q: abs(q[3 - k] - q[1 - k]))
            # along the face, clear of the other axis' ordinate extension lines (the
            # triangle on one of them would name the plane at that ordinate instead)
            j2 = 1 - k
            lo2, hi2 = sorted((s[j2], s[j2 + 2]))
            other_axis = "y" if o.axis == "x" else "x"
            taken = ordinates_by_view_other.get((o.view, other_axis), ())
            best_t, best_d = 0.5, -1.0
            for t in (0.5, 0.4, 0.6, 0.3, 0.7, 0.25, 0.75):
                c2 = lo2 + t * (hi2 - lo2)
                dmin = min((abs(c2 - y) for y in taken), default=1e9)
                if dmin > best_d + 1e-6:
                    best_t, best_d = t, dmin
            c2 = lo2 + best_t * (hi2 - lo2)
            pt = (o.datum, c2) if k == 0 else (c2, o.datum)
            ltr = next(free, None)
            if ltr is None:
                self.reasons.append(f"ordinate datum {o.view or 'sheet'} {o.axis}={o.datum:g}: no datum letter available")
                continue
            used.add(ltr)
            a = Ann(self.b.nid("G"), "callout", o.view, [[DatumBox(0.0, unit="gdt", letter=ltr)]],
                    target=pt, target_r=0.0, edge_snap=False)
            a.notes.append("datum-tip")
            a.face_dir = (0.0, 1.0) if k == 0 else (1.0, 0.0)
            if k == 0:
                # an upright face: the symbol may stand on an extension line of it beyond the part
                bb = v.bbox
                a.flag = 1.0 if o.datum > (bb[0] + bb[2]) / 2 else -1.0
                a.flag_ends = [(o.datum, hi2, 1.0), (o.datum, lo2, -1.0)]
            self.b.add(a)

    def _ensure_primary_datum_a(self) -> None:
        """TOL-15 safeguard: whenever any GD&T frame on the sheet references Datum A and no
        Datum A feature symbol has been placed yet, emit Datum A on the primary mounting /
        reference plane seen edge-on in the front view (never self-referencing an FCF on A)."""
        if any(getattr(d, "letter", "").upper() == "A" for d in self.datums):
            return
        shown = {p.letter.upper() for a in self.b.anns for ln in a.lines for p in ln if isinstance(p, DatumBox)}
        if "A" in shown:
            return
        cited_a = "A" in self.referenced or any(
            isinstance(p, Fcf) and "A" in _split_datum_tokens([p.datums])
            for a in self.b.anns for ln in a.lines for p in ln
        )
        if not cited_a:
            return
        pt = self._face_point(True) or self._face_point(False)
        if pt is None:
            return
        a = Ann(self.b.nid("G"), "callout", "front", [[DatumBox(0.0, unit="gdt", letter="A")]],
                target=pt, target_r=0.0, edge_dir=(1.0, 0.0))
        a.notes.append("datum-tip")
        a.face_dir = (1.0, 0.0)
        self.b.add(a)

    def _verify_frame_datums(self) -> None:
        """Verify every datum letter cited by any placed FCF has a placed DatumBox on the sheet."""
        placed = {p.letter.strip().upper() for a in self.b.anns for ln in a.lines for p in ln
                  if isinstance(p, DatumBox) and p.letter}
        cited: list[str] = []
        for a in self.b.anns:
            for ln in a.lines:
                for p in ln:
                    if isinstance(p, Fcf) and p.datums:
                        for tok in _split_datum_tokens([p.datums]):
                            if _FRAME_DATUM_TOKEN_RE.fullmatch(tok) and tok not in cited:
                                cited.append(tok)
        for letter in cited:
            if letter not in placed:
                msg = f"frame cites datum {letter}, which has no placed datum feature symbol on the sheet"
                if not any(f"datum {letter}" in r.lower() or f"datum {letter.lower()}" in r.lower()
                           for r in self.reasons):
                    self.reasons.append(msg)

    def _ensure_fcfs_attached(self) -> None:
        """Ensure every Feature Control Frame belongs to a leadered callout whose
        target sits on a visible feature edge, never floating unattached in whitespace."""
        for a in self.b.anns:
            has_fcf = any(isinstance(p, Fcf) for ln in a.lines for p in ln)
            if not has_fcf:
                continue
            if a.kind != "callout":
                a.kind = "callout"
            v = self.b.views.get(a.view) if a.view else self.b.views.get("front")
            if v is None:
                continue
            a.view = v.name
            tx, ty = a.target
            if a.target_r > 0 or getattr(a, "targets", None):
                continue  # circle- or multi-target callout — leader already terminates on feature geometry
            bx0, by0, bx1, by1 = v.bbox
            if (bx0 - 1.5 <= tx <= bx1 + 1.5) and (by0 - 1.5 <= ty <= by1 + 1.5):
                continue  # target lies inside the projected view silhouette (e.g. pocket/face callout)
            if v.visible:
                a.target = self.b._snap_to_geometry(v, tx, ty)


def apply_gdt(b: Builder, geo, chars, part_notes: list[str], all_chars=None, datums=None):
    g = Gdt(b, geo, chars, part_notes, all_chars, datums)
    g.apply()
    return g.placed, g.used_notes, g.reasons


__all__ = ["Fcf", "DatumBox", "apply_gdt", "parse", "DIA", "is_self_referencing_datum"]
