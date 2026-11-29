"""Switches for the drawing v2 work.

MFGR_DRAWING_V2 is a comma list of v2 parts to turn on, for example "bind,weldsec".
Parts in DEFAULT_ON are on unless the list turns them off with "-name" (for example
"-ordtext"); "v1" turns every default off, and "all" turns every part on. The variable
is read on each call so a test can set it."""

from __future__ import annotations

import os

# parts that made no sheet's lint score worse and are on by default
DEFAULT_ON = frozenset({"ordtext", "weldcount", "weldsec", "angleleader"})


def v2(part: str) -> bool:
    toks = {p.strip().lower() for p in os.environ.get("MFGR_DRAWING_V2", "").split(",") if p.strip()}
    part = part.lower()
    if f"-{part}" in toks:
        return False
    if part in toks or "all" in toks:
        return True
    return part in DEFAULT_ON and "v1" not in toks
