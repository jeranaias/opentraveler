"""Text matching against the shop file, with no routing imports (routing imports this)."""

from __future__ import annotations

import functools
import logging
import re
import unicodedata

from mfgr.model import Finish, ShopConfig

log = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


class AmbiguousFinishError(ValueError):
    """Raised when ``shop_finish(..., strict=True)`` encounters a keyword tie."""

    def __init__(self, clause: str, finishes: list[Finish]):
        self.clause = clause
        self.finishes = list(finishes)
        ids = ", ".join(str(getattr(f, "id", None) or getattr(f, "name", "")) for f in self.finishes)
        super().__init__(f"ambiguous finish match for {clause!r}: tied between {ids}")


@functools.lru_cache(maxsize=2048)
def words(s: str) -> str:
    """Casefold and fold accents, turning every run of non-alphanumerics into one space."""
    normed = unicodedata.normalize("NFKD", s or "")
    stripped = "".join(ch for ch in normed if unicodedata.category(ch) != "Mn")
    return " ".join(_TOKEN_RE.findall(stripped.casefold()))


@functools.lru_cache(maxsize=128)
def _finish_index(sig: tuple[tuple[object, str, tuple[str, ...], int], ...]) -> tuple[tuple[str, int, int], ...]:
    entries: list[tuple[str, int, int]] = []
    for idx, (_fid, name, keywords, _words_id) in enumerate(sig):
        for raw_kw in (name, *keywords):
            if not raw_kw:
                continue
            kw = words(raw_kw)
            if kw:
                entries.append((kw, len(kw), idx))
    entries.sort(key=lambda t: -t[1])
    return tuple(entries)


def _finish_key(f: Finish) -> object:
    fid = getattr(f, "id", None)
    return fid if fid is not None else getattr(f, "name", "")


def resolve_finish(shop: ShopConfig, clause: str) -> tuple[Finish | None, list[Finish]]:
    """Resolve ``clause`` against ``shop.finishes`` as ``(winner, tied_finishes)``.

    Returns ``(winner, [])`` for a unique longest-keyword match, ``(None, [])`` when
    nothing matches, and ``(None, tied)`` when multiple distinct finishes tie.
    """
    finishes = list(getattr(shop, "finishes", None) or ())
    if not finishes:
        return None, []
    text = f" {words(clause)} "
    if text == "  ":
        return None, []
    sig = tuple(
        (
            getattr(f, "id", None),
            getattr(f, "name", None) or "",
            tuple(getattr(f, "keywords", None) or ()),
            id(words),
        )
        for f in finishes
    )
    index = _finish_index(sig)
    best_len: int | None = None
    matched: list[Finish] = []
    for kw, kw_len, f_idx in index:
        if best_len is not None and kw_len < best_len:
            break
        if f" {kw} " in text:
            best_len = kw_len
            matched.append(finishes[f_idx])
    if not matched:
        return None, []
    unique: list[Finish] = []
    seen_keys: set[object] = set()
    for f in matched:
        k = _finish_key(f)
        if k not in seen_keys:
            seen_keys.add(k)
            unique.append(f)
    if len(unique) == 1:
        return unique[0], []
    return None, unique


def shop_finish(shop: ShopConfig, clause: str, *, strict: bool = False) -> Finish | None:
    """The shop finish whose keyword appears in ``clause`` (whole words), the longest
    keyword winning; logs and returns None (or raises ``AmbiguousFinishError`` when
    ``strict=True``) when two distinct finishes tie."""
    winner, ties = resolve_finish(shop, clause)
    if ties:
        ids = ", ".join(str(_finish_key(f)) for f in ties)
        log.warning("Ambiguous finish match for %r: tied between %s", clause, ids)
        if strict:
            raise AmbiguousFinishError(clause, ties)
        return None
    return winner
