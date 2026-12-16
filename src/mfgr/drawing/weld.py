"""Fillet weld symbols (AWS A2.4) for the plan's weld joints.

Each weld row of the plan is a modelled fillet bead (feature kind ``weld``: its legs, its
length and the two plate faces it joins). A bead is called out in the view that looks
along it, where the joint shows end-on: an arrow to the bead, a reference line, the
fillet triangle under the line (arrow side) with the leg size to its left and the length
to its right. Two like beads either side of one plate are one symbol with a triangle on
both sides of the line; like pairs close together share the symbol by a second arrow.
A bead no view shows end-on stays a flagged note (draft.py), never a borrowed dimension.
A symbol shared by several joints carries "nX" in its tail (MFGR_DRAWING_V2=-weldcount turns it off).
"""

from __future__ import annotations

from collections import Counter
import math
import re

from mfgr.model import FeatureKind

from .annotate import Ann, Builder, _vec
from .flags import v2
from .fmt import num

PAIR_MM = 20.0  # two beads this close (either side of one plate) are one both-sides weld
SHARE_MM = 45.0  # like welds this close share one symbol (a second arrow)


def _size(c, f) -> float | None:
    desc = getattr(c, "description", None) or ""
    m = re.search(r"(?<![A-Za-z0-9])z(\d+(?:\.\d+)?)\b", desc)
    if m:
        val = float(m.group(1))
        if val > 0:
            return val
    params = getattr(f, "params", None) or {}
    legs = [float(v) for k, v in params.items() if re.fullmatch(r"leg_[xyz]", k) and v is not None and float(v) > 0]
    return min(legs) if legs else None


def _tol_pair(c) -> tuple[float, float]:
    """Coerce nullable plus/minus limits on a weld characteristic to floats."""
    return (float(c.plus or 0.0), float(c.minus or 0.0))


def _record_skip(b: Builder, c, reason: str) -> None:
    """Record an unplaceable weld characteristic on the Builder instead of dropping it silently."""
    skipped = getattr(b, "skipped_welds", None)
    if skipped is None:
        skipped = []
        b.skipped_welds = skipped
    skipped.append((c, reason))
    reasons = getattr(b, "reasons", None)
    if reasons is None:
        reasons = []
        b.reasons = reasons
    msg = f"weld {c.id} ({c.feature_id}) skipped: {reason}"
    if msg not in reasons:
        reasons.append(msg)


def weld_symbols(b: Builder, chars: list, names: list[str]) -> list:
    """Adds a weld symbol callout for each group of like beads; returns the rows placed."""
    all_feats = {f.id: f for f in b.geo.features if f.kind == FeatureKind.weld}
    feats = {fid: f for fid, f in all_feats.items() if f.location is not None}
    rows = [c for c in chars if c.kind == "weld" and c.feature_id in all_feats]
    order = sorted(names, key=lambda n: n != getattr(b, "section_view", None))
    items = []
    for c in rows:
        f = all_feats[c.feature_id]
        if f.location is None:
            _record_skip(b, c, "missing weld location")
            continue
        size = _size(c, f)
        if size is None:
            _record_skip(b, c, "missing weld leg size")
            continue
        if f.axis is None:
            _record_skip(b, c, "missing weld axis")
            continue
        v = next((b.views[n] for n in order if b.views[n].looks_along(_vec(f.axis))), None)
        if v is None:
            _record_skip(b, c, "no view looking along weld axis")
            continue
        x, y = v.project(_vec(f.location))
        # a plan row per joint: both beads of a both-sides joint on one row, one symbol
        joint = len([fid for fid in (c.feature_ids or []) if fid in feats]) == 2
        items.append({"c": c, "v": v, "pt": (x, y), "size": size, "len": float(f.params.get("length") or 0.0),
                      "joint": joint})
    placed = []
    # AWS A2.4: the symbol carries the bare size; the limits most rows share go in one
    # note ("FILLET WELD SIZES +1/0 UNLESS OTHERWISE SPECIFIED."), any other row's stay
    # with its size as the exception the note allows
    lims = Counter(_tol_pair(it["c"]) for it in items if _tol_pair(it["c"]) != (0.0, 0.0))
    general = min(lims, key=lambda l: (-lims[l], l)) if lims else None
    used: set[int] = set()
    for i, it in enumerate(items):
        if i in used:
            continue
        used.add(i)
        like = [j for j, o in enumerate(items) if j not in used and o["v"] is it["v"] and not it["joint"]
                and not o["joint"] and abs(o["size"] - it["size"]) < 1e-6 and abs(o["len"] - it["len"]) < 0.5]

        def dist(j, k=i):
            return math.hypot(items[j]["pt"][0] - items[k]["pt"][0], items[j]["pt"][1] - items[k]["pt"][1])
        partner = min((j for j in like if dist(j) <= PAIR_MM), key=dist, default=None)
        group = [i]
        if partner is not None:
            used.add(partner)
            group.append(partner)
        # like welds nearby (the same joint on the other gusset): a second arrow from the
        # same reference line, to one bead of each further pair
        arrows = []
        for j in sorted(like, key=dist):
            if j in used or dist(j) > SHARE_MM:
                continue
            mate = min((k for k in like if k not in used and k != j and dist(k, j) <= PAIR_MM),
                       key=lambda k: dist(k, j), default=None)
            if (partner is None) != (mate is None):
                continue  # a single and a pair are not the same weld
            used.add(j)
            group.append(j)
            arrows.append(items[j]["pt"])
            if mate is not None:
                used.add(mate)
                group.append(mate)
        size, length = it["size"], it["len"]
        c0 = it["c"]
        sz = num(size)
        plus, minus = _tol_pair(c0)
        if (plus, minus) != (0.0, 0.0) and (plus, minus) != general:
            p_str = f"+{num(plus)}" if plus else "+0"
            m_str = f"-{num(minus)}" if minus else "0"
            sz += f" {p_str}/{m_str}"
        # the text line is the symbol's width: size, the triangle's room, length
        a = Ann(b.nid("W"), "callout", it["v"].name, [[f"{sz}      {num(length)}"]], target=it["pt"],
                target_r=0.0)
        # Contract: Ann.weld['tol'] remains "" here because exception limits sit directly in
        # sz / ann.lines (read by drawing_lint & tests) while shared limits go into the general
        # note; layout._weld_tail reads 'tol' only for tail-placed exceptions.
        a.weld = {"size": sz, "length": num(length), "both": partner is not None or it["joint"], "tol": ""}
        if v2("weldcount") and arrows:
            # one symbol for several like joints (a second arrow to each): the tail says how
            # many joints it covers, as "2X" does on a dimension, so each joint's rows are
            # read as their own beads, not borrowed from the first joint
            a.weld["count"] = len(arrows) + 1
        a.extra_targets = arrows
        a.extra_chars = [items[j]["c"] for j in group]
        b.add(a)
        placed += a.extra_chars
    if general is not None:
        plus, minus = general
        p_str = f"+{num(plus)}" if plus else "+0"
        m_str = f"-{num(minus)}" if minus else "0"
        b.add(Ann(b.nid("N"), "note", None, [[f"FILLET WELD SIZES {p_str}/{m_str} UNLESS OTHERWISE SPECIFIED."]]))
    return placed


__all__ = ["weld_symbols"]
