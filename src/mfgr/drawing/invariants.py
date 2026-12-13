"""Drawing v2 invariants: what the sheet must say about the plan, checked on the built
annotations and the drawing record. Each finding is a not-ready reason, never silent.

I1 each characteristic on exactly one annotation
I2 no printed requirement without a plan row (an uninspected value is reference or basic)
I3 one printed value for several features only with an nX count (locations excepted)
I4 basics are boxed: a basic value carries no tolerance
I5 frames cite datums the plan has, and inside a frame none is a draft
I6 at most 2 decimals on metric printed values (3 on inch values)
I7 no inspected row on a dimension that closes a chain (that link is reference), also a
   chain that closes through the stock (inside + 2 x thickness = overall)
I8 a feature with a true position row has no +/- location rows
I9 one row per (surface, quantity)
I10 every bend flange and every weldment member has a size row
"""

from __future__ import annotations

import re

from .annotate import Ann, Val
from .dimmap import designation_part, val_kind

_COUNT = re.compile(r"^\s*\d+\s*[xX×]")
_LOC = re.compile(r"\bposition\b|\bfrom\b|\bpitch\b|\bPCD\b", re.I)
_MODIFIER_RE = re.compile(r"(?:\([MLS]\)|[ⓂⓁⓈ])+$")
_DATUM_TOKEN_RE = re.compile(r"^[A-Z](?:-[A-Z])*$")


def _datum_letters(raw: str) -> list[str]:
    """Extract datum letters from delimited FCF datum strings, ignoring free prose."""
    letters: list[str] = []
    for tok in re.split(r"[│|,;\s]+", raw):
        cell = _MODIFIER_RE.sub("", tok.strip())
        if cell and _DATUM_TOKEN_RE.fullmatch(cell):
            for part in cell.split("-"):
                if part not in letters:
                    letters.append(part)
    return letters


def _dir_key(raw_dir):
    """Normalize Measure.direction to a hashable key for I9 deduplication."""
    if raw_dir is None or isinstance(raw_dir, str):
        return raw_dir
    if hasattr(raw_dir, "x") and hasattr(raw_dir, "y") and hasattr(raw_dir, "z"):
        return (round(float(raw_dir.x), 3), round(float(raw_dir.y), 3), round(float(raw_dir.z), 3))
    try:
        return tuple(round(float(x), 3) for x in raw_dir)
    except (TypeError, ValueError):
        try:
            hash(raw_dir)
            return raw_dir
        except TypeError:
            return repr(raw_dir)


def _fids(c) -> set:
    return set(c.feature_ids or ([c.feature_id] if c.feature_id else []))


def _located(c) -> bool:
    m = c.measure
    if m is not None and m.quantity in ("location", "pitch", "position"):
        return True
    return bool(_LOC.search(c.description or ""))


_DECIMALS = {"mm": 2, "in": 3}
_MAX_STOCK_FINDINGS = 20


def _first_line(a: Ann) -> str:
    lines = a.text_lines()
    return lines[0] if lines else "<unnamed>"


def check_ir(anns: list[Ann], plan, dims, placed: set | None = None, geo=None) -> list[str]:
    """Findings (strings, 'I<n>: ...') on the final annotations and drawing dimensions
    (I10 reads the part's features from geo when given)."""
    out: list[str] = []
    rows: dict = {}
    row_counts: dict[str, int] = {}
    for c in plan.characteristics:
        row_counts[c.id] = row_counts.get(c.id, 0) + 1
        rows[c.id] = c
    for cid, cnt in row_counts.items():
        if cnt > 1:
            out.append(f"I1: duplicate characteristic id {cid} ({cnt} rows); keeps only last row")
    shown = [a for a in anns if placed is None or a.id in placed]

    # I1: each row on exactly one annotation (the record lists one entry per printed place)
    where: dict[str, set[int]] = {}
    for idx, d in enumerate(dims):
        if d.characteristic_id:
            where.setdefault(d.characteristic_id, set()).add(idx)
    for cid, c in rows.items():
        n = len(where.get(cid, ()))
        if n == 0:
            out.append(f"I1: {cid} '{c.description}' is on no annotation of the sheet")
        elif n > 1:
            out.append(f"I1: {cid} '{c.description}' is on {n} annotations; one row, one place")

    # I2: a printed requirement nobody inspects
    from .gdt import DatumBox, Fcf

    loose = []
    for a in shown:
        if a.kind not in ("linear", "ordinate", "callout") or a.ref or a.basic:
            continue
        for ln in a.lines:
            for i, v in enumerate(ln):
                if (not isinstance(v, Val) or isinstance(v, (Fcf, DatumBox)) or v.chars or v.no_tol or v.basic
                        or v.ref or v.shares):
                    continue
                t = a._part(v)
                if t.startswith("(") or designation_part(*val_kind(a, ln, i, v)):
                    continue  # reference, or part of a designation ('R2', '1 X 45°')
                loose.append(f"{a.id} '{t}'")
    if loose:
        out.append(f"I2: {len(loose)} printed value(s) with no plan row and not reference or basic: "
                   + ", ".join(loose[:12]))

    # I3: one printed value standing for several features (a range balloon) needs an nX count
    for a in shown:
        counted = bool(a.lines and a.lines[0] and isinstance(a.lines[0][0], str) and _COUNT.match(a.lines[0][0]))
        for v in a.values():
            cs = [c for c in v.chars if c.id in rows]
            if (len(cs) < 2 or counted or _COUNT.match(v.prefix or "") or isinstance(v, (Fcf, DatumBox))
                    or any(_located(c) for c in cs)):
                continue
            fs = [_fids(c) for c in cs]
            if not all(fs) or any(fs[i] & fs[j] for i in range(len(fs)) for j in range(i + 1, len(fs))):
                continue
            out.append(f"I3: {a.id} '{a._part(v)}' carries {', '.join(c.id for c in cs)} of different features "
                       "with no nX count")

    # I4: basics boxed (a basic carries no tolerance)
    for a in shown:
        for v in a.values():
            if isinstance(v, (Fcf, DatumBox)):
                continue
            if (v.basic or (a.basic and a.kind in ("linear", "ordinate"))) and v.chars:
                ids = ", ".join(c.id for c in v.chars)
                out.append(f"I4: {a.id} '{a._part(v)}' is basic yet carries the tolerance of {ids}")

    # I5: datums cited inside frames exist and are not drafts
    letters = {d.letter: d for d in plan.datums}
    for a in shown:
        for v in a.values():
            if not isinstance(v, Fcf) or not v.datums:
                continue
            for x in _datum_letters(v.datums):
                d = letters.get(x)
                who = ", ".join(c.id for c in v.chars) or a.id
                if d is None:
                    out.append(f"I5: {who} frame cites datum {x}, which the plan does not have")
                elif d.source == "draft":
                    out.append(f"I5: {who} frame cites datum {x}, a draft datum the engineer has not confirmed")

    # I6: a printed design value has at most 2 decimals (3 for inch) (tolerance limits may have more)
    for a in shown:
        if a.kind not in ("linear", "ordinate", "callout"):
            continue
        for v in a.values():
            if isinstance(v, (Fcf, DatumBox)) or not v.chars or v.remain is not None:
                continue
            max_dp = _DECIMALS.get(v.unit, 2)
            shown_v = v.chars[0].nominal if abs(v.chars[0].nominal - v.nominal) < 0.006 else v.nominal
            if abs(round(shown_v, max_dp) - shown_v) > 1e-6:
                out.append(f"I6: {a.id} '{a._part(v)}' gives {shown_v:g}: more than {max_dp} decimals")

    # I7: no inspected row on a dimension that closes a chain (a reference, or the last of a
    # chain whose every link and overall are requirements)
    for a in shown:
        if a.kind != "linear":
            continue
        for v in a.values():
            tol = [c for c in v.chars if c.id in rows and (c.plus or c.minus)]
            if tol and (a.ref or v.ref):
                out.append(f"I7: {a.id} '{a._part(v)}' is a reference dimension yet inspects "
                           f"{', '.join(c.id for c in tol)}: one chain link has no row, the overall keeps it")
    chains: dict = {}
    for a in shown:
        if a.kind == "linear" and a.omittable:
            chains.setdefault((a.view, a.side), []).append(a)
    for (vname, side), links in chains.items():
        val_links = [x for x in links if x.values()]
        if not val_links:
            continue
        tops = [o for o in shown if o.kind == "linear" and o.rank == 2 and o.view == vname and o.side == side
                and not o.ref and o.char_ids]
        total = sum(x.values()[0].nominal for x in val_links)
        tops = [o for o in tops if o.values() and abs(o.values()[0].nominal - total) < 0.01]
        if tops and all(x.char_ids and not x.ref for x in val_links):
            out.append(f"I7: the chain {' + '.join(_first_line(x) for x in val_links)} closes on "
                       f"{_first_line(tops[0])} and every link is inspected: one link must be reference")

    # I7 through the stock: an inspected inside size + 2 x the inspected sheet thickness
    # is an inspected overall (one of the two widths is reference)
    def _size(c) -> bool:
        m = getattr(c, "measure", None)
        return m is not None and m.quantity == "size" and not _fids(c) and bool(c.plus or c.minus)

    stock = [c for c in rows.values() if _size(c) and c.measure.what == "thickness"]
    overalls = [c for c in rows.values() if _size(c) and c.measure.what == "overall"]
    excluded_ids = {id(c) for c in stock} | {id(c) for c in overalls}
    insides = [c for c in rows.values() if _size(c) and id(c) not in excluded_ids]
    overall_buckets: dict[int, list] = {}
    for o in overalls:
        overall_buckets.setdefault(round(o.nominal * 100), []).append(o)
    stock_hits = 0
    for c in insides:
        if stock_hits >= _MAX_STOCK_FINDINGS:
            break
        matched = False
        for t in stock:
            target = c.nominal + 2 * t.nominal
            bucket = round(target * 100)
            for bk in range(bucket - 2, bucket + 3):
                for o in overall_buckets.get(bk, ()):
                    if abs(target - o.nominal) < 0.01:
                        out.append(f"I7: {c.id} ({c.nominal:g}) + 2 x {t.id} ({t.nominal:g}) closes on {o.id} "
                                   f"({o.nominal:g}) and all are inspected: one width must be reference")
                        stock_hits += 1
                        matched = True
                        break
                if matched:
                    break
            if matched:
                break

    # I8: a feature located by a true position has no +/- location row as well
    positioned: dict[str, str] = {}
    for c in rows.values():
        if c.kind == "position" and c.datum_refs and not c.nominal:
            for f in _fids(c):
                positioned.setdefault(f, c.id)
    for c in rows.values():
        m = getattr(c, "measure", None)
        if m is None or m.quantity != "location" or not (c.plus or c.minus):
            continue
        hit = sorted(f for f in _fids(c) if f in positioned)
        if hit:
            out.append(f"I8: {c.id} locates {', '.join(hit)} with +/- limits, which "
                       f"{positioned[hit[0]]} already positions: located twice")

    # I9: one row per (surface, quantity): no two size rows on the same features, axis/ref and value,
    # and no part-level diameter that is a turned diameter's own row. Distinct axes (e.g. square or
    # symmetric stepped blocks with Overall X == Overall Y) are distinct surfaces and allowed.
    seen: dict = {}
    for c in rows.values():
        m = getattr(c, "measure", None)
        if m is None or m.quantity != "size" or not m.what:
            continue
        raw_dir = getattr(m, "direction", None)
        dir_key = _dir_key(raw_dir)
        key = (frozenset(_fids(c)), m.what, dir_key, getattr(m, "from_ref", None),
               getattr(m, "from_face", None), round(c.nominal, 3))
        if key in seen:
            out.append(f"I9: {seen[key]} and {c.id} are two rows on one surface ({m.what} {c.nominal:g})")
        seen.setdefault(key, c.id)
    for c in rows.values():
        m = getattr(c, "measure", None)
        if m is None or _fids(c) or m.what != "diameter":
            continue
        twin = next((x.id for x in rows.values() if x is not c and x.kind == "outside_diameter" and _fids(x)
                     and abs(x.nominal - c.nominal) < 0.005), None)
        if twin:
            out.append(f"I9: {c.id} (overall dia {c.nominal:g}) and {twin} are two rows on one surface")

    # I10: every bend's free flange (a return lip) and every weldment member (plate,
    # gusset) has a size row on it: otherwise the part can lint clean undimensioned
    if geo is not None:
        sized = {f for c in rows.values() if getattr(c, "measure", None) is not None
                 and c.measure.quantity == "size" for f in _fids(c)}
        for f in geo.features:
            kind = getattr(f.kind, "value", f.kind)
            if kind in ("plate", "gusset") and f.id not in sized:
                out.append(f"I10: weldment member {f.id} ({kind}) has no size row")
            elif kind == "bend":
                params = f.params or {}
                flange = params.get("flange") if hasattr(params, "get") else None
                if flange and f.id not in sized:
                    if isinstance(flange, bool):
                        flange_txt = str(flange)
                    else:
                        try:
                            flange_txt = f"{float(flange):g}"
                        except (TypeError, ValueError):
                            flange_txt = str(flange)
                    out.append(f"I10: the free flange on bend {f.id} ({flange_txt}) has no size row")
    return out
