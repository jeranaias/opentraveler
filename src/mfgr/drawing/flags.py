"""Switches for the drawing v2 work. MFGR_DRAWING_V2 is a comma list of the v2
parts to turn on (for example "bind,ordtext"); empty means every sheet is drawn
the v1 way. The variable is read on each call so a test can set it."""

from __future__ import annotations

import os


def v2(part: str) -> bool:
    on = {p.strip().lower() for p in os.environ.get("MFGR_DRAWING_V2", "").split(",") if p.strip()}
    return part.lower() in on or "all" in on
