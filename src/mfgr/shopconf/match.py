"""Text matching against the shop file, with no routing imports (routing imports this)."""

from __future__ import annotations

import re

from mfgr.model import Finish, ShopConfig


def words(s: str) -> str:
    """Lower case, every run of non-alphanumerics one space: 'Chem-film, Cl.3' -> 'chem film cl 3'."""
    return " ".join(re.findall(r"[a-z0-9]+", (s or "").lower()))


def shop_finish(shop: ShopConfig, clause: str) -> Finish | None:
    """The shop finish whose keyword appears in ``clause`` (whole words), the longest
    keyword winning; None when no keyword matches or two finishes tie."""
    text = f" {words(clause)} "
    best: list[tuple[int, Finish]] = []
    for f in getattr(shop, "finishes", None) or []:
        for k in [f.name, *f.keywords]:
            kw = words(k)
            if kw and f" {kw} " in text:
                best.append((len(kw), f))
    if not best:
        return None
    best.sort(key=lambda t: -t[0])
    top = [f for n, f in best if n == best[0][0]]
    return top[0] if len({f.id for f in top}) == 1 else None
