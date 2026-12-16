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
import math
import os
import re
from pathlib import Path

from mfgr.model import PartInput

Key = tuple[str, str]  # (part number, revision or "")
MAX_SLICER_BYTES = 10 * 1024 * 1024


class SlicerTimesError(ValueError):
    pass


def parse_duration(v) -> float:
    """Minutes from "1h 32m 10s", "01:32:10", "32:10" (mm:ss), or a bare number (minutes)."""
    if isinstance(v, bool):
        raise SlicerTimesError("print time cannot be a boolean")
    if isinstance(v, (int, float)):
        f = float(v)
        if not math.isfinite(f):
            raise SlicerTimesError("print time must be finite")
        return f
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


def _parse_seconds(v) -> float:
    if isinstance(v, bool):
        raise SlicerTimesError("seconds value cannot be a boolean")
    try:
        secs = float(v)
    except (TypeError, ValueError) as exc:
        raise SlicerTimesError("seconds value must be numeric") from exc
    if not math.isfinite(secs):
        raise SlicerTimesError("seconds value must be finite")
    return secs / 60.0


def _row_minutes(r: dict, row_label: str = "row") -> float:
    low = {str(k).strip().lower(): v for k, v in r.items() if v not in (None, "")}
    min_keys = [k for k in ("minutes", "print_time_min") if k in low]
    sec_keys = [k for k in ("seconds", "print_time_s") if k in low]
    has_pt = "print_time" in low
    groups = int(bool(min_keys)) + int(bool(sec_keys)) + int(has_pt)
    if groups > 1:
        raise SlicerTimesError(f"{row_label}: conflicting print time columns present")
    if min_keys:
        mins = parse_duration(low[min_keys[0]])
    elif sec_keys:
        mins = _parse_seconds(low[sec_keys[0]])
    elif has_pt:
        mins = parse_duration(low["print_time"])
    else:
        raise SlicerTimesError(f"{row_label} has no print time (minutes, seconds or print_time)")
    raw_parts = low.get("parts", 1)
    if isinstance(raw_parts, bool):
        raise SlicerTimesError(f"{row_label}: parts must be numeric")
    try:
        n = float(raw_parts)
    except (TypeError, ValueError) as exc:
        raise SlicerTimesError(f"{row_label}: invalid parts value") from exc
    if not (math.isfinite(n) and math.isfinite(mins)) or n <= 0 or mins <= 0:
        raise SlicerTimesError(f"{row_label}: print time and parts must be positive")
    return mins / n


def _key(r: dict, row_label: str = "row") -> Key:
    low = {str(k).strip().lower(): v for k, v in r.items()}
    pn = str(low.get("part_number") or low.get("part") or "").strip()
    if not pn:
        raise SlicerTimesError(f"{row_label} has no part_number")
    return pn, str(low.get("revision") or "").strip()


def load(path: str | os.PathLike) -> dict[Key, float]:
    """The file as {(part number, revision or ""): minutes per part}."""
    p = Path(path)
    out: dict[Key, float] = {}
    if p.suffix.lower() == ".json":
        try:
            with p.open("rb") as fh:
                raw = fh.read(MAX_SLICER_BYTES + 1)
            if len(raw) > MAX_SLICER_BYTES:
                raise SlicerTimesError(f"print times file {p} exceeds {MAX_SLICER_BYTES} bytes")
            data = json.loads(raw.decode("utf-8"))
        except SlicerTimesError:
            raise
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise SlicerTimesError(f"cannot load print times from {p}: {exc}") from exc
        if isinstance(data, dict):
            for idx, (pn, v) in enumerate(data.items(), start=1):
                part_no = str(pn).strip()
                if not part_no:
                    raise SlicerTimesError(f"entry {idx} in {p} has empty part_number")
                if isinstance(v, dict):
                    row = {"part_number": part_no, **v}
                    key = _key(row, f"entry {idx}")
                    mins = _row_minutes(row, f"entry {idx} ({key[0]})")
                else:
                    key = (part_no, "")
                    mins = parse_duration(v)
                    if not (math.isfinite(mins) and mins > 0):
                        raise SlicerTimesError(f"entry {idx} ({part_no}): print time must be positive")
                if key in out:
                    raise SlicerTimesError(f"duplicate print time entry for {key[0]!r} rev {key[1]!r}")
                out[key] = mins
            return out
        if not isinstance(data, list):
            raise SlicerTimesError(f"cannot load print times from {p}: expected JSON array or object")
        rows = data
    else:
        try:
            with p.open("rb") as fh:
                raw = fh.read(MAX_SLICER_BYTES + 1)
            if len(raw) > MAX_SLICER_BYTES:
                raise SlicerTimesError(f"print times file {p} exceeds {MAX_SLICER_BYTES} bytes")
            text = raw.decode("utf-8-sig")
            rows = list(csv.DictReader(text.splitlines()))
        except SlicerTimesError:
            raise
        except (OSError, UnicodeDecodeError, csv.Error, ValueError) as exc:
            raise SlicerTimesError(f"cannot load print times from {p}: {exc}") from exc
    for idx, r in enumerate(rows, start=1):
        if not isinstance(r, dict):
            raise SlicerTimesError(f"row {idx} in {p} is not an object")
        key = _key(r, f"row {idx}")
        if key in out:
            raise SlicerTimesError(f"duplicate print time row for {key[0]!r} rev {key[1]!r}")
        out[key] = _row_minutes(r, f"row {idx} ({key[0]})")
    return out


def lookup(times: dict[Key, float] | None, part: PartInput) -> float | None:
    """The part's slicer time: its own revision's row, else a row for every revision."""
    if not times:
        return None
    return times.get((part.part_number, part.revision)) or times.get((part.part_number, ""))


def _validate_configured_path(raw: str, root: str | None) -> Path:
    if "\x00" in raw:
        raise SlicerTimesError("MFGR_PRINT_TIMES path must not contain null bytes")
    p = Path(raw)
    if ".." in p.parts:
        raise SlicerTimesError("MFGR_PRINT_TIMES path must not contain parent traversal")
    if p.suffix.lower() not in (".csv", ".json"):
        raise SlicerTimesError("MFGR_PRINT_TIMES must reference a .csv or .json file")
    resolved = p.resolve()
    if root:
        root_dir = Path(root).resolve()
        if not resolved.is_relative_to(root_dir):
            raise SlicerTimesError(f"MFGR_PRINT_TIMES path {raw!r} escapes configured data directory")
    return resolved


def configured_path() -> Path | None:
    env = os.environ.get("MFGR_PRINT_TIMES")
    data = os.environ.get("MFGR_DATA_DIR")
    if env:
        return _validate_configured_path(env, data)
    if data:
        root = Path(data).resolve()
        for name in ("print_times.csv", "print_times.json"):
            cand = (root / name).resolve()
            if cand.is_relative_to(root) and cand.is_file():
                return cand
    return None


def load_configured() -> dict[Key, float] | None:
    p = configured_path()
    if p is None:
        return None
    if not p.is_file():
        raise SlicerTimesError(f"configured print times file does not exist: {p}")
    return load(p)
