"""Teach OpenTraveler your shop from two spreadsheets.

work_centers.csv (one row per machine or bench; header names are case-insensitive):

    id,name,kind,process_id,process_name,env_x,env_y,env_z,labor_rate_per_hr,machine_rate_per_hr,default_setup_min

  * ``kind``: saw, mill_3ax, mill_5ax, lathe, laser, brake, weld, deburr, finish, inspect,
    cmm, pack, outside, press, or a built-in family kind.
  * required envelope columns (one per axis): ``env_x_mm``/``env_x`` (mm) or ``env_x_in`` (inches, converted).
  * optional time-model columns, used when present: spindle_kw, tool_change_min,
    load_unload_min, fixture_min, tool_load_min, prove_out_min, rapid_mm_min (or
    rapid_in_min), mrr_factor, overhead_rate_per_hr. They are stored on
    ``WorkCenter.physics``.

materials.csv:

    code,name,density_g_cm3,machinability[,mrr_cm3_per_min_baseline]

  * ``machinability``: 1.0 = 6061-T6; 0.5 = half as fast; 0.2 = hard stainless / titanium.

Every row is validated; all problems are collected and raised together with
their line numbers (``ShopCsvError.problems``), so a shop fixes the sheet in one
pass. ``load_shop_csv`` returns a contract ``ShopConfig``; ``write_shop_json``
writes the JSON that ``MFGR_SHOP_CONFIG`` points at.
"""

from __future__ import annotations

import csv
import io
import math
from pathlib import Path
import re

from mfgr.families import BUILTIN_KINDS
from mfgr.model import Material, ShopConfig, WorkCenter

KINDS = ("saw", "mill_3ax", "mill_5ax", "lathe", "laser", "brake", "weld", "deburr", "finish", "inspect",
         "cmm", "pack", "outside", "press")
ALLOWED_KINDS = tuple(dict.fromkeys([*KINDS, *BUILTIN_KINDS]))
_ALLOWED_KIND_SET = frozenset(ALLOWED_KINDS)
MM_PER_IN = 25.4
MAX_CSV_BYTES = 10 * 1024 * 1024
PHYSICS_KEYS = ("spindle_kw", "tool_change_min", "load_unload_min", "fixture_min", "tool_load_min",
                "prove_out_min", "rapid_mm_min", "mrr_factor", "overhead_rate_per_hr")
WC_REQUIRED = ("id", "name", "kind", "process_id", "labor_rate_per_hr", "machine_rate_per_hr", "default_setup_min")
MAT_REQUIRED = ("code", "name", "density_g_cm3", "machinability")
_THOUSANDS_NUM_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")


class ShopCsvError(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__(f"{len(problems)} problem(s) in the shop sheets:\n  " + "\n  ".join(problems))
        self.problems = problems


def _is_file(src) -> bool:
    if isinstance(src, str) and (chr(10) in src or ("," in src and len(src) > 255)):
        return False
    try:
        return Path(src).is_file()
    except OSError:
        return False


def _decode_csv_bytes(raw: bytes | bytearray) -> str:
    if len(raw) > MAX_CSV_BYTES:
        raise ShopCsvError([f"line 1: CSV input exceeds maximum allowed size ({MAX_CSV_BYTES} bytes)"])
    try:
        return bytes(raw).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ShopCsvError([f"line 1: invalid UTF-8 byte sequence in CSV ({exc})"]) from exc


def _read_csv_text(src) -> str:
    if isinstance(src, Path):
        if not src.is_file():
            raise ShopCsvError([f"line 1: CSV file not found: {src}"])
        try:
            if src.stat().st_size > MAX_CSV_BYTES:
                raise ShopCsvError([f"line 1: CSV file exceeds maximum allowed size ({MAX_CSV_BYTES} bytes)"])
            with src.open("rb") as fh:
                raw = fh.read(MAX_CSV_BYTES + 1)
        except OSError as exc:
            raise ShopCsvError([f"line 1: cannot read CSV file {src}: {exc}"]) from exc
        return _decode_csv_bytes(raw)
    if isinstance(src, str):
        if _is_file(src):
            return _read_csv_text(Path(src))
        if len(src.encode("utf-8")) > MAX_CSV_BYTES:
            raise ShopCsvError([f"line 1: CSV input exceeds maximum allowed size ({MAX_CSV_BYTES} bytes)"])
        return src[1:] if src.startswith("\ufeff") else src
    if isinstance(src, (bytes, bytearray)):
        return _decode_csv_bytes(src)
    if isinstance(src, (io.BufferedIOBase, io.RawIOBase)):
        raw = src.read(MAX_CSV_BYTES + 1)
        return _decode_csv_bytes(raw)
    if isinstance(src, io.TextIOBase):
        text = src.read(MAX_CSV_BYTES + 1)
        if len(text.encode("utf-8")) > MAX_CSV_BYTES:
            raise ShopCsvError([f"line 1: CSV input exceeds maximum allowed size ({MAX_CSV_BYTES} bytes)"])
        return text[1:] if text.startswith("\ufeff") else text
    if hasattr(src, "read"):
        data = src.read(MAX_CSV_BYTES + 1)
        if isinstance(data, (bytes, bytearray)):
            return _decode_csv_bytes(data)
        if isinstance(data, str):
            if len(data.encode("utf-8")) > MAX_CSV_BYTES:
                raise ShopCsvError([f"line 1: CSV input exceeds maximum allowed size ({MAX_CSV_BYTES} bytes)"])
            return data[1:] if data.startswith("\ufeff") else data
        raise TypeError(f"readable CSV stream must yield str or bytes, got {type(data).__name__}")
    raise TypeError(f"CSV source must be str, Path, bytes, or readable stream, got {type(src).__name__}")


def _rows_with_lines(src) -> list[tuple[dict[str, str], int]]:
    text = _read_csv_text(src)
    rd = csv.DictReader(io.StringIO(text))
    out: list[tuple[dict[str, str], int]] = []
    try:
        for r in rd:
            if None in r:
                raise ShopCsvError([f"line {rd.line_num}: malformed CSV row (more fields than header columns)"])
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
            if any(row.values()):
                out.append((row, rd.line_num))
    except csv.Error as exc:
        raise ShopCsvError([f"line {max(1, rd.line_num)}: {exc}"]) from exc
    return out


def _rows(src: str | Path | bytes | io.IOBase) -> list[dict[str, str]]:
    return [row for row, _ in _rows_with_lines(src)]


_ORIG_ROWS = _rows


def _iter_rows_with_lines(src) -> list[tuple[dict[str, str], int]]:
    if _rows is _ORIG_ROWS:
        return _rows_with_lines(src)
    return [(row, idx) for idx, row in enumerate(_rows(src), start=2)]


def _num(row: dict, key: str, line: int, problems: list[str], *, positive=False, required=True) -> float | None:
    v = row.get(key, "")
    if v == "":
        if required:
            problems.append(f"line {line}: {key} is empty")
        return None
    cleaned = v.strip()
    if cleaned.startswith("$"):
        cleaned = cleaned[1:].strip()
    if "," in cleaned:
        if not _THOUSANDS_NUM_RE.fullmatch(cleaned):
            problems.append(f"line {line}: {key} = {v!r} is not a number")
            return None
        cleaned = cleaned.replace(",", "")
    try:
        x = float(cleaned)
    except ValueError:
        problems.append(f"line {line}: {key} = {v!r} is not a number")
        return None
    if not math.isfinite(x):
        problems.append(f"line {line}: {key} = {v!r} must be a finite number")
        return None
    if x < 0 or (positive and x == 0):
        problems.append(f"line {line}: {key} = {v} must be {'> 0' if positive else '>= 0'}")
        return None
    return x


def _envelope(row: dict, line: int, problems: list[str]) -> tuple[float, float, float] | None:
    out = []
    for ax in "xyz":
        k_in, k_mm, k_plain = f"env_{ax}_in", f"env_{ax}_mm", f"env_{ax}"
        if row.get(k_in):
            v = _num(row, k_in, line, problems, positive=True)
            out.append(None if v is None else v * MM_PER_IN)
        elif row.get(k_mm):
            out.append(_num(row, k_mm, line, problems, positive=True))
        elif row.get(k_plain):
            out.append(_num(row, k_plain, line, problems, positive=True))
        else:
            key = next((k for k in (k_in, k_mm, k_plain) if k in row), None)
            if key is not None:
                out.append(_num(row, key, line, problems, positive=True))
            else:
                problems.append(f"line {line}: missing {k_plain} (or {k_mm} / {k_in})")
                out.append(None)
    return None if any(v is None for v in out) else (out[0], out[1], out[2])  # type: ignore[return-value]


def parse_work_centers(src) -> tuple[list[WorkCenter], list[str]]:
    problems: list[str] = []
    wcs: list[WorkCenter] = []
    seen: set[str] = set()
    try:
        row_items = _iter_rows_with_lines(src)
    except ShopCsvError as exc:
        return [], list(exc.problems)
    for i, row in ((line_no, r) for r, line_no in row_items):
        missing = [k for k in WC_REQUIRED if not row.get(k)]
        if missing:
            problems.append(f"line {i}: missing {', '.join(missing)}")
            continue
        kind = row["kind"].lower()
        if kind not in _ALLOWED_KIND_SET:
            problems.append(f"line {i}: kind {row['kind']!r} is not one of {', '.join(ALLOWED_KINDS)}")
        if row["id"] in seen:
            problems.append(f"line {i}: duplicate work center id {row['id']!r}")
        seen.add(row["id"])
        env = _envelope(row, i, problems)
        lab = _num(row, "labor_rate_per_hr", i, problems)
        mach = _num(row, "machine_rate_per_hr", i, problems)
        setup = _num(row, "default_setup_min", i, problems)
        phys: dict[str, float] = {}
        for k in PHYSICS_KEYS:
            if k == "rapid_mm_min" and row.get("rapid_in_min"):
                v = _num(row, "rapid_in_min", i, problems, positive=True)
                if v is not None:
                    phys[k] = v * MM_PER_IN
            elif row.get(k):
                v = _num(row, k, i, problems)
                if v is not None:
                    phys[k] = v
        if kind in ("mill_3ax", "mill_5ax", "lathe") and "spindle_kw" not in phys:
            problems.append(f"line {i}: {row['id']} is a cutting machine; give spindle_kw "
                            "(the time model limits roughing by spindle power)")
        if kind not in _ALLOWED_KIND_SET or env is None or None in (lab, mach, setup):
            continue
        wcs.append(WorkCenter(id=row["id"], name=row["name"], process_id=row["process_id"],
                              process_name=row.get("process_name") or row["process_id"], kind=kind,  # type: ignore[arg-type]
                              max_envelope_mm=env, labor_rate_per_hr=lab, machine_rate_per_hr=mach,
                              default_setup_min=setup, physics=phys or None))
    by_proc: dict[str, set[str]] = {}
    for w in wcs:
        by_proc.setdefault(w.process_id, set()).add(w.kind)
    for proc, kinds in by_proc.items():
        if len(kinds) > 1:
            problems.append(f"process {proc!r} is used by work centers of different kinds ({', '.join(sorted(kinds))})")
    return wcs, problems


def parse_materials(src) -> tuple[list[Material], list[str]]:
    problems: list[str] = []
    mats: list[Material] = []
    seen: set[str] = set()
    try:
        row_items = _iter_rows_with_lines(src)
    except ShopCsvError as exc:
        return [], list(exc.problems)
    for i, row in ((line_no, r) for r, line_no in row_items):
        missing = [k for k in MAT_REQUIRED if not row.get(k)]
        if missing:
            problems.append(f"line {i}: missing {', '.join(missing)}")
            continue
        if row["code"] in seen:
            problems.append(f"line {i}: duplicate material code {row['code']!r}")
        seen.add(row["code"])
        dens = _num(row, "density_g_cm3", i, problems, positive=True)
        mach = _num(row, "machinability", i, problems, positive=True)
        mrr = _num(row, "mrr_cm3_per_min_baseline", i, problems, positive=True, required=False)
        if dens is not None and not (0.5 <= dens <= 25):
            problems.append(f"line {i}: density {dens} g/cm3 is not plausible (0.5-25); is it in lb/in3?")
            dens = None
        if mach is not None and mach > 5:
            problems.append(f"line {i}: machinability {mach} is a ratio to 6061-T6 (1.0), not a percent")
            mach = None
        if dens is None or mach is None:
            continue
        kw = {} if mrr is None else {"mrr_cm3_per_min_baseline": mrr}
        mats.append(Material(code=row["code"], name=row["name"], density_g_cm3=dens, machinability=mach, **kw))
    return mats, problems


def _fmt_problem(p: dict) -> str:
    row = f"{p['row']}: " if p.get("row") else ""
    return f"{p['section']}: {row}{p['message']}"


def load_shop_csv(work_centers, materials, name: str = "My shop", rules: list[str] | None = None) -> ShopConfig:
    from mfgr.shopconf.store import normalize
    from mfgr.shopconf.validate import problems as validate_problems

    wcs, p1 = parse_work_centers(work_centers)
    mats, p2 = parse_materials(materials)
    problems = [f"work_centers: {p}" for p in p1] + [f"materials: {p}" for p in p2]
    if not wcs and not p1:
        problems.append("work_centers: no rows")
    if not mats and not p2:
        problems.append("materials: no rows")
    if problems:
        raise ShopCsvError(problems)
    shop = normalize(ShopConfig(name=name, work_centers=wcs, materials=mats, rules=list(rules or [])))
    val_probs = validate_problems(shop)
    if val_probs:
        raise ShopCsvError([_fmt_problem(p) for p in val_probs])
    return shop


def write_shop_json(shop: ShopConfig, path: str | Path) -> Path:
    from mfgr.shopconf.store import shop_file
    from mfgr.shopconf.validate import problems as validate_problems

    val_probs = validate_problems(shop)
    if val_probs:
        raise ShopCsvError([_fmt_problem(p) for p in val_probs])
    p = Path(path)
    shop_file(p).write(shop)
    return p
