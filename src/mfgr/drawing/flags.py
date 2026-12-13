"""Switches for the drawing v2 work.

MFGR_DRAWING_V2 is a comma list of v2 parts to turn on, for example "bind,weldsec".
Precedence order (strict, highest to lowest):
  1. Explicit negation ``-name`` disables ``name`` (overrides ``all`` and ``name``).
  2. Explicit ``name`` or ``all`` enables ``name`` (overrides ``v1``).
  3. ``v1`` disables all defaults.
  4. Otherwise enabled iff ``name`` is in the lane's default set.

The variable is read on each call so tests can set it dynamically.
"""

from __future__ import annotations

import logging
import os

_log = logging.getLogger(__name__)

# Feature-lane parts that made no sheet's lint score worse and are on by default
DEFAULT_ON: frozenset[str] = frozenset({"ordtext", "weldcount", "weldsec", "angleleader"})

# Sheet-lane parts on by default (shared env var MFGR_DRAWING_V2; kept in sync with choose.py)
SHEET_DEFAULT_ON: frozenset[str] = frozenset({"datums", "choose", "order", "lift", "bind", "origin"})

# All recognized v2 flags across both lanes (including opt-in flags like "viewscale")
KNOWN_FLAGS: frozenset[str] = DEFAULT_ON | SHEET_DEFAULT_ON | frozenset({"viewscale"})


def parse_v2_flag(part: str, *, defaults: frozenset[str] = DEFAULT_ON, strict: bool = False) -> bool:
    """Resolve one MFGR_DRAWING_V2 switch against ``defaults`` with explicit precedence."""
    part = part.strip().lower()
    raw_toks = [p.strip().lower() for p in os.environ.get("MFGR_DRAWING_V2", "").split(",") if p.strip()]
    toks = set(raw_toks)
    unknown = [
        t for t in raw_toks
        if t not in ("all", "v1") and t.lstrip("-") not in KNOWN_FLAGS
    ]
    if unknown:
        msg = f"unknown MFGR_DRAWING_V2 token(s): {', '.join(unknown)}"
        if strict:
            raise ValueError(msg)
        _log.warning(msg)
    if f"-{part}" in toks:
        return False
    if part in toks or "all" in toks:
        return True
    return part in defaults and "v1" not in toks


def v2(part: str) -> bool:
    """Resolve a feature-lane drawing v2 switch from MFGR_DRAWING_V2."""
    return parse_v2_flag(part, defaults=DEFAULT_ON)
