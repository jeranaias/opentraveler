"""Slicer-reported print times: a generic "print time per part" file the time model reads
in place of its per-mass estimate.

Any slicer can produce it (one row per part, by hand or from the slicer's own report).
CSV, with a header row::

    part_number,revision,print_time,parts
    BRK-100,A,1h 32m,1
    CVR-200,,00:41:30,2

JSON: a list of the same objects, or ``{"BRK-100": 92.0, ...}`` (minutes).

Columns: ``part_number`` (or ``part``); ``revision`` (optional: blank applies to every
revision); the time as ``minutes`` / ``print_time_min``, ``seconds`` / ``print_time_s``,
or ``print_time`` ("1h 32m 10s", "01:32:10", "92" minutes); ``parts`` (optional, default
1): how many copies the time covers (a full plate sliced at once), so the time per part
is the time over ``parts``.

The pipeline reads ``MFGR_PRINT_TIMES`` (a path), else ``$MFGR_DATA_DIR/print_times.csv``
or ``.json`` when present. A part's own ``print_spec.slicer_min`` wins over the file.
"""

from __future__ import annotations

import csv
import json
import os
import re
from pathlib import Path

from mfgr.model import PartInput

Key = tuple[str, str]  # (part number, revision or "")


class SlicerTimesError(ValueError):
    pass


def parse_duration(v) -> float:
    """Minutes from "1h 32m 10s", "01:32:10", "32:10" (mm:ss), or a bare number (minutes)."""
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).strip().lower()
    if not t:
        raise SlicerTimesError("empty print time")
    if re.fullmatch(r"\d+(?:\.\d+)?", t):
        return float(t)
    if re.fullmatch(r"\d+(?::\d{1,2}){1,2}", t):
        parts = [int(x) for x in t.split(":")]
        if len(parts) == 2:
            parts = [0, *parts]
        h, m, s = parts
        return h * 60 + m + s / 60.0
    m = re.fullmatch(r"(?:(\d+(?:\.\d+)?)\s*d)?\s*(?:(\d+(?:\.\d+)?)\s*h)?\s*(?:(\d+(?:\.\d+)?)\s*m(?:in)?)?\s*"
                     r"(?:(\d+(?:\.\d+)?)\s*s)?", t)
    if m and any(m.groups()):
        d, h, mi, s = (float(x) if x else 0.0 for x in m.groups())
        return d * 1440 + h * 60 + mi + s / 60.0
    raise SlicerTimesError(f"print time '{v}' is not a duration (use 1h 32m, 01:32:10 or minutes)")


def _row_minutes(r: dict) -> float:
    low = {str(k).strip().lower(): v for k, v in r.items() if v not in (None, "")}
    if "minutes" in low or "print_time_min" in low:
        mins = parse_duration(low.get("minutes", low.get("print_time_min")))
    elif "seconds" in low or "print_time_s" in low:
        mins = float(low.get("seconds", low.get("print_time_s"))) / 60.0
    elif "print_time" in low:
        mins = parse_duration(low["print_time"])
    else:
        raise SlicerTimesError(f"row {r} has no print time (minutes, seconds or print_time)")
    n = float(low.get("parts", 1) or 1)
    if n <= 0 or mins <= 0:
        raise SlicerTimesError(f"row {r}: print time and parts must be positive")
    return mins / n


def _key(r: dict) -> Key:
    low = {str(k).strip().lower(): v for k, v in r.items()}
    pn = str(low.get("part_number") or low.get("part") or "").strip()
    if not pn:
        raise SlicerTimesError(f"row {r} has no part_number")
    return pn, str(low.get("revision") or "").strip()


def load(path: str | os.PathLike) -> dict[Key, float]:
    """The file as {(part number, revision or ""): minutes per part}."""
    p = Path(path)
    out: dict[Key, float] = {}
    if p.suffix.lower() == ".json":
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for pn, v in data.items():
                out[(str(pn).strip(), "")] = parse_duration(v)
            return out
        rows = data
    else:
        with p.open(newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
    for r in rows:
        if not isinstance(r, dict):
            raise SlicerTimesError(f"row {r!r} is not an object")
        out[_key(r)] = _row_minutes(r)
    return out


def lookup(times: dict[Key, float] | None, part: PartInput) -> float | None:
    """The part's slicer time: its own revision's row, else a row for every revision."""
    if not times:
        return None
    return times.get((part.part_number, part.revision)) or times.get((part.part_number, ""))


def configured_path() -> Path | None:
    env = os.environ.get("MFGR_PRINT_TIMES")
    if env:
        return Path(env)
    data = os.environ.get("MFGR_DATA_DIR")
    if data:
        for name in ("print_times.csv", "print_times.json"):
            if (Path(data) / name).is_file():
                return Path(data) / name
    return None


def load_configured() -> dict[Key, float] | None:
    p = configured_path()
    return load(p) if p is not None and p.is_file() else None
