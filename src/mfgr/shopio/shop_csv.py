"""Teach OpenTraveler your shop from two spreadsheets.

work_centers.csv (one row per machine or bench; header names are case-insensitive):

    id,name,kind,process_id,process_name,env_x,env_y,env_z,labor_rate_per_hr,machine_rate_per_hr,default_setup_min

  * ``kind``: saw, mill_3ax, mill_5ax, lathe, laser, brake, weld, deburr, finish, inspect,
    cmm, pack, outside.
  * envelope columns: ``env_x_mm``/``env_x`` (mm) or ``env_x_in`` (inches, converted).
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
from pathlib import Path

from mfgr.model import Material, ShopConfig, WorkCenter

KINDS = ("saw", "mill_3ax", "mill_5ax", "lathe", "laser", "brake", "weld", "deburr", "finish", "inspect",
         "cmm", "pack", "outside", "press")
MM_PER_IN = 25.4
PHYSICS_KEYS = ("spindle_kw", "tool_change_min", "load_unload_min", "fixture_min", "tool_load_min",
                "prove_out_min", "rapid_mm_min", "mrr_factor", "overhead_rate_per_hr")
WC_REQUIRED = ("id", "name", "kind", "process_id", "labor_rate_per_hr", "machine_rate_per_hr", "default_setup_min")
MAT_REQUIRED = ("code", "name", "density_g_cm3", "machinability")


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


def _rows(src: str | Path | io.TextIOBase) -> list[dict[str, str]]:
    if isinstance(src, (str, Path)) and _is_file(src):
        text = Path(src).read_text(encoding="utf-8-sig")
    elif isinstance(src, io.TextIOBase):
        text = src.read()
    else:
        text = str(src)
    rd = csv.DictReader(io.StringIO(text))
    out = []
    for r in rd:
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
        if any(row.values()):
            out.append(row)
    return out


def _num(row: dict, key: str, line: int, problems: list[str], *, positive=False, required=True) -> float | None:
    v = row.get(key, "")
    if v == "":
        if required:
            problems.append(f"line {line}: {key} is empty")
        return None
    try:
        x = float(v.replace(",", "").replace("$", ""))
    except ValueError:
        problems.append(f"line {line}: {key} = {v!r} is not a number")
        return None
    if x < 0 or (positive and x == 0):
        problems.append(f"line {line}: {key} = {v} must be {'> 0' if positive else '>= 0'}")
        return None
    return x


def _envelope(row: dict, line: int, problems: list[str]) -> tuple[float, float, float] | None:
    out = []
    for ax in "xyz":
        if row.get(f"env_{ax}_in"):
            v = _num(row, f"env_{ax}_in", line, problems, positive=True)
            out.append(None if v is None else v * MM_PER_IN)
        else:
            key = f"env_{ax}_mm" if row.get(f"env_{ax}_mm") else f"env_{ax}"
            out.append(_num(row, key, line, problems, positive=True))
    return None if any(v is None for v in out) else (out[0], out[1], out[2])  # type: ignore[return-value]


def parse_work_centers(src) -> tuple[list[WorkCenter], list[str]]:
    problems: list[str] = []
    wcs: list[WorkCenter] = []
    seen: set[str] = set()
    for i, row in enumerate(_rows(src), start=2):
        missing = [k for k in WC_REQUIRED if not row.get(k)]
        if missing:
            problems.append(f"line {i}: missing {', '.join(missing)}")
            continue
        kind = row["kind"].lower()
        from mfgr.families import BUILTIN_KINDS

        if kind not in KINDS and kind not in BUILTIN_KINDS:
            problems.append(f"line {i}: kind {row['kind']!r} is not one of {', '.join([*KINDS, *BUILTIN_KINDS])}")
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
        if (kind not in KINDS and kind not in BUILTIN_KINDS) or env is None or None in (lab, mach, setup):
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
    for i, row in enumerate(_rows(src), start=2):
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


def load_shop_csv(work_centers, materials, name: str = "My shop", rules: list[str] | None = None) -> ShopConfig:
    wcs, p1 = parse_work_centers(work_centers)
    mats, p2 = parse_materials(materials)
    problems = [f"work_centers: {p}" for p in p1] + [f"materials: {p}" for p in p2]
    if not wcs and not p1:
        problems.append("work_centers: no rows")
    if not mats and not p2:
        problems.append("materials: no rows")
    if problems:
        raise ShopCsvError(problems)
    return ShopConfig(name=name, work_centers=wcs, materials=mats, rules=list(rules or []))


def write_shop_json(shop: ShopConfig, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(shop.model_dump_json(indent=2), encoding="utf-8")
    return p
