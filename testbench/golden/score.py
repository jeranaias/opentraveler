"""Score the pipeline against NIST real-world data and write golden_results.json
(read by the gallery's "Real-world golden" section).

    python -m testbench.golden.score --data <dir written by fetch.py> [--out <dir>]

1. NIST MTC box assembly: real cycle times per operation from the MTConnect part
   data (20 instances per part), the NC programs per operation, and the first-article
   QIF results. Parts that ship a neutral STEP model are run through the pipeline and
   their routing (setups, machine minutes) and inspection characteristics are compared
   with the actuals; parts that ship only native CAD are reported with their actuals.
2. NIST MBE PMI test cases (CTC/FTC/STC): the AP242 semantic PMI dimensions and
   tolerances are read straight from the STEP text (independently of the geometry
   module's XCAF reader) and compared with the drafted inspection characteristics.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------- STEP Part 21 PMI reader

_ENT = re.compile(r"#(\d+)\s*=\s*(.*?);\s*(?=#\d+\s*=|ENDSEC)", re.S)
_MEAS = re.compile(
    r"(LENGTH_MEASURE|POSITIVE_LENGTH_MEASURE|PLANE_ANGLE_MEASURE|POSITIVE_PLANE_ANGLE_MEASURE)"
    r"\(\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[Ee][-+]?\d+)?)\s*\)"
)
_GDT_TYPES = frozenset({
    "GEOMETRIC_TOLERANCE",
    "ANGULARITY_TOLERANCE",
    "CIRCULAR_RUNOUT_TOLERANCE",
    "CONCENTRICITY_TOLERANCE",
    "CYLINDRICITY_TOLERANCE",
    "FLATNESS_TOLERANCE",
    "LINE_PROFILE_TOLERANCE",
    "PARALLELISM_TOLERANCE",
    "PERPENDICULARITY_TOLERANCE",
    "POSITION_TOLERANCE",
    "PROFILE_TOLERANCE",
    "ROUNDNESS_TOLERANCE",
    "STRAIGHTNESS_TOLERANCE",
    "SURFACE_PROFILE_TOLERANCE",
    "SYMMETRY_TOLERANCE",
    "TOTAL_RUNOUT_TOLERANCE",
})


def read_p21(path: Path) -> dict[str, str]:
    s = path.read_text(encoding="latin-1")
    i = s.find("DATA;")
    body = s[i + 5:] if i >= 0 else s
    return {k: " ".join(v.split()) for k, v in _ENT.findall(body)}


def _etype(text: str) -> str:
    t = text.lstrip("( ")
    return t.split("(", 1)[0].strip()


def _refs(text: str) -> list[str]:
    return re.findall(r"#(\d+)", text)


def _scale(ents: dict, unit_ref: str | None, angle: bool) -> float:
    """Factor to mm (lengths) or degrees (angles) for a unit entity."""
    if not unit_ref:
        return 1.0
    seen, todo, txt = set(), [unit_ref], ""
    while todo and len(seen) < 8:  # the unit and a couple of levels of what it refers to
        r = todo.pop()
        if r in seen or r not in ents:
            continue
        seen.add(r)
        txt += " " + ents[r]
        todo += _refs(ents[r])
    up = txt.upper()
    if angle:
        return 1.0 if "DEGREE" in up else 57.29577951308232
    if "INCH" in up:
        return 25.4
    if ".MILLI." in up:
        return 1.0
    if ".CENTI." in up:
        return 10.0
    if ".METRE." in up:
        return 1000.0
    return 1.0


def _measure(ents: dict, ref: str):
    """(value in mm or deg, is_angle, representation-item name) of a measure entity."""
    t = ents.get(ref, "")
    m = _MEAS.search(t)
    if not m:
        return None
    try:
        raw_val = float(m.group(2))
    except ValueError:
        return None
    if not math.isfinite(raw_val):
        return None
    angle = "ANGLE" in m.group(1)
    unit = None
    tail = t[m.end():]
    r = re.search(r"#(\d+)", tail)
    if r:
        unit = r.group(1)
    name = re.search(r"REPRESENTATION_ITEM\('([^']*)'\)", t)
    return raw_val * _scale(ents, unit, angle), angle, (name.group(1) if name else "")


def pmi_dimensions(path: Path) -> dict:
    ents = read_p21(path)
    tol_by_dim: dict[str, tuple[float, float]] = {}
    for k, t in ents.items():
        if _etype(t) == "PLUS_MINUS_TOLERANCE":
            r = _refs(t)
            if len(r) >= 2 and _etype(ents.get(r[0], "")) == "TOLERANCE_VALUE":
                lo_up = _refs(ents[r[0]])
                if len(lo_up) >= 2:
                    lo, up = _measure(ents, lo_up[0]), _measure(ents, lo_up[1])
                    if lo and up:
                        tol_by_dim[r[1]] = (lo[0], up[0])
    dims = []
    for k, t in ents.items():
        if _etype(t) != "DIMENSIONAL_CHARACTERISTIC_REPRESENTATION":
            continue
        r = _refs(t)
        if len(r) < 2:
            continue
        dim_id, sdr = r[0], r[1]
        dtext = ents.get(dim_id, "")
        names = re.findall(r"'([^']*)'", dtext)
        vals = [m for m in (_measure(ents, x) for x in _refs(ents.get(sdr, ""))) if m]
        if not vals:
            continue
        nominal = next((v for v in vals if v[2] == "nominal value"), None)
        if nominal is None:
            lims = {v[2]: v for v in vals}
            if "upper limit" in lims and "lower limit" in lims:
                nominal = ((lims["upper limit"][0] + lims["lower limit"][0]) / 2, lims["upper limit"][1], "limits")
            else:
                nominal = vals[0]
        tol = tol_by_dim.get(dim_id)
        dims.append({"id": f"#{dim_id}", "type": _etype(dtext), "name": next((n for n in names if n), ""),
                     "nominal": round(nominal[0], 5), "unit": "deg" if nominal[1] else "mm",
                     "lower": None if tol is None else round(tol[0], 5),
                     "upper": None if tol is None else round(tol[1], 5)})
    gdt = []
    for k, t in ents.items():
        et = _etype(t)
        if et in _GDT_TYPES:
            mag = None
            for x in _refs(t)[:2]:
                m = _measure(ents, x)
                if m:
                    mag = round(m[0], 5)
                    break
            gdt.append({"id": f"#{k}", "type": et, "magnitude": mag})
        elif t.startswith("(") and "GEOMETRIC_TOLERANCE" in t:
            kinds = [w for w in re.findall(r"([A-Z_]+_TOLERANCE)\(", t) if w in _GDT_TYPES and w != "GEOMETRIC_TOLERANCE"]
            gdt.append({"id": f"#{k}", "type": "+".join(kinds) or "GEOMETRIC_TOLERANCE", "magnitude": None})
    return {"dimensions": dims, "gdt": gdt}


# ---------------------------------------------------------------- pipeline helper

def draft(step: Path, part_number: str, out: Path, material: str = "AL6061-T6", qty: int = 20):
    """Run geometry -> routing -> inspection (drawing replaced if not merged). Returns
    (geometry, routing, inspection, error) as dicts."""
    from mfgr.model import PartInput
    from mfgr.pipeline import PipelineError, Stages, run

    from testbench.e2e import _placeholder_drawing
    from testbench.stages import NOT_MERGED, probe

    part = PartInput(part_number=part_number, revision="A", material=material, quantity=qty, step_path=str(step))
    st = Stages()
    if probe("drawing")[1]:
        st = st.with_(draft_drawing=lambda p, *_a: _placeholder_drawing(p, f"drawing {NOT_MERGED}"))
    err = None
    try:
        run(part, str(out), stages=st, draft_id=f"golden-{part_number}")
    except PipelineError as e:
        err = f"stopped at {e.stage}: {e.cause}"[:400]
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {e}"[:400]

    def ld(n):
        p = out / n
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    return ld("geometry.json"), ld("routing.json"), ld("inspection.json"), err


def _chars(plan: dict | None) -> list[dict]:
    return (plan or {}).get("characteristics", [])


# ---------------------------------------------------------------- PMI section

def score_pmi(data: Path, work: Path) -> dict:
    root = data / "pmi" / "nist-pmi-step-files"
    files = sorted(p for p in root.rglob("*_ap242*.stp"))
    rows, tot_dims, tot_cov, tot_tol, tot_tol_ok, tot_esc, tot_gdt = [], 0, 0, 0, 0, 0, 0
    details = []
    for f in files:
        name = f.stem.replace("_asme1", "").replace("_ap242", "").replace("-e1", "").replace("-e2", "")
        pmi = pmi_dimensions(f)
        geo, rout, plan, err = draft(f, name.upper(), work / name)
        chars = _chars(plan)
        cov = tol_n = tol_ok = esc = 0
        missed = []
        valid_chars = []
        for c in chars:
            nom = c.get("nominal")
            plus = c.get("plus")
            minus = c.get("minus")
            if isinstance(nom, (int, float)) and isinstance(plus, (int, float)) and isinstance(minus, (int, float)):
                valid_chars.append({
                    **c,
                    "nominal": float(nom),
                    "plus": float(plus),
                    "minus": float(minus),
                    "unit": c.get("unit") or "mm",
                    "ready": bool((c.get("confidence") or {}).get("ready")),
                })
        for d in pmi["dimensions"]:
            tl = 0.1 if d["unit"] == "deg" else 0.01
            hits = [c for c in valid_chars if c["unit"] == d["unit"] and abs(c["nominal"] - d["nominal"]) <= tl]
            if hits:
                cov += 1
            else:
                missed.append(f"{d['name'] or d['type']} {d['nominal']:g}{' deg' if d['unit'] == 'deg' else ''}")
            if d["upper"] is not None and d["lower"] is not None and hits:
                tol_n += 1
                # STEP stores signed lower limit (e.g. -0.2); drafted minus is non-negative magnitude (0.2).
                good = [
                    c for c in hits
                    if c["minus"] >= 0
                    and abs(c["plus"] - float(d["upper"])) <= 1e-4
                    and abs((-c["minus"]) - float(d["lower"])) <= 1e-4
                ]
                if good:
                    tol_ok += 1
        # escaped: a ready characteristic whose tolerance is none of the PMI tolerances
        # given for its value (two PMI dimensions can share a nominal with different
        # tolerances; a ready row matching either one is not an escape)
        for c in valid_chars:
            if not c["ready"]:
                continue
            tl = 0.1 if c["unit"] == "deg" else 0.01
            same = [d for d in pmi["dimensions"] if d["upper"] is not None and d["lower"] is not None
                    and d["unit"] == c["unit"] and abs(c["nominal"] - d["nominal"]) <= tl]
            if same and not (
                c["minus"] >= 0
                and any(abs(c["plus"] - float(d["upper"])) <= 1e-4
                        and abs((-c["minus"]) - float(d["lower"])) <= 1e-4
                        for d in same)
            ):
                esc += 1
        n = len(pmi["dimensions"])
        tot_dims += n
        tot_cov += cov
        tot_tol += tol_n
        tot_tol_ok += tol_ok
        tot_esc += esc
        tot_gdt += len(pmi["gdt"])
        rows.append([name, n, f"{cov}/{n}", f"{tol_ok}/{tol_n}", len(pmi["gdt"]), len(chars),
                     sum(c["ready"] for c in valid_chars), esc, "yes" if (geo or {}).get("has_pmi") else "no",
                     err or ""])
        details.append({"file": f.name, "pmi": pmi, "missed": missed[:30], "error": err,
                        "has_pmi": (geo or {}).get("has_pmi")})
    return {
        "title": "NIST MBE PMI test cases: drafted inspection plan vs AP242 semantic PMI",
        "note": ("PMI dimensions and +/- tolerances are read from the STEP text by the testbench "
                 "(not by the geometry module). Covered = a drafted characteristic with the same nominal "
                 "(0.01 mm / 0.1 deg). Tolerance ok = its +/- equals the PMI. Escaped = a ready characteristic "
                 "on a PMI dimension whose tolerance disagrees."),
        "kpis": [
            {"label": "PMI dimensions covered", "value": f"{tot_cov}/{tot_dims}"},
            {"label": "PMI tolerances carried over", "value": f"{tot_tol_ok}/{tot_tol}"},
            {"label": "geometric tolerances in the PMI", "value": tot_gdt},
            {"label": "escaped (ready, wrong tolerance)", "value": tot_esc, "cls": "good" if tot_esc == 0 else "badk"},
            {"label": "test-case files", "value": len(files)},
        ],
        "table": {"columns": ["case", "PMI dims", "covered", "tolerance ok", "GD&T", "drafted chars", "ready",
                              "escaped", "geometry saw PMI", "error"], "rows": rows},
        "details": details,
        "totals": {"dims": tot_dims, "covered": tot_cov, "tol": tot_tol, "tol_ok": tot_tol_ok, "escapes": tot_esc,
                   "gdt": tot_gdt},
    }


# ---------------------------------------------------------------- MTC section

def program_blocks(path: Path) -> list[dict]:
    """ACTIVE -> PROGRAM_COMPLETED blocks in one MTConnect part-data file, with the
    program runtime (max Program_Runtime_Seconds in the block) and wall time."""
    def ts(s: str) -> datetime:
        norm = s.strip()
        if norm.endswith("Z"):
            norm = norm[:-1] + "+00:00"
        dt = datetime.fromisoformat(norm)
        return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)

    blocks, cur, prog = [], None, None
    for line in path.read_text(encoding="latin-1").splitlines():
        p = line.split("|")
        if len(p) < 3:
            continue
        t, key, val = p[0], p[1], p[2]
        if key in ("Program_Name_Running", "Program_Name_Editing"):
            prog = val
            if cur is not None and key == "Program_Name_Running":
                cur["program"] = val
        elif key == "Program_Status":
            if val == "ACTIVE":
                if cur is None:
                    cur = {"start": t, "runtime_s": 0.0, "program": prog}
            elif val == "PROGRAM_COMPLETED" and cur is not None:
                cur["end"] = t
                try:
                    cur["wall_s"] = (ts(t) - ts(cur["start"])).total_seconds()
                except (ValueError, TypeError):
                    cur["wall_s"] = None
                blocks.append(cur)
                cur = None
        elif key == "Program_Runtime_Seconds" and cur is not None:
            try:
                cur["runtime_s"] = float(val)  # counts up from 0; the first sample can be the last program's
            except ValueError:
                pass
    return blocks


def nc_programs(nc_dir: Path, prefix: str) -> list[dict]:
    out = []
    for f in sorted(nc_dir.glob(f"{prefix}*.NC")):
        txt = f.read_text(encoding="latin-1")
        tools = re.findall(r"^\(T(\d+)\|\s*([^|)]*)", txt, re.M)
        out.append({"file": f.name, "op": (re.search(r"OP(\d)", f.name) or [None, None])[1],
                    "setup": (re.search(r"\(([^)]*)\)\.NC$", f.name) or [None, ""])[1],
                    "tools": [f"T{a} {b.strip()}" for a, b in tools],
                    "tool_changes": len(re.findall(r"M0?6\b", txt)), "inch": "G20" in txt[:2000]})
    return out


def qif_characteristics(path: Path) -> list[dict]:
    import xml.etree.ElementTree as ET

    root = ET.parse(path).getroot()

    def local(t):
        return t.rsplit("}", 1)[-1]

    defs, out = {}, []
    for el in root.iter():
        tag = local(el.tag)
        if tag.endswith("CharacteristicDefinition"):
            name = next((c.text for c in el if local(c.tag) == "Name"), "")
            tol = {local(c.tag): c.text for t in el if local(t.tag) == "Tolerance" for c in t}
            defs[el.get("id")] = (name, tol)
    for el in root.iter():
        tag = local(el.tag)
        if tag.endswith("CharacteristicNominal"):
            did = next((c.text for c in el if local(c.tag) == "CharacteristicDefinitionId"), None)
            tv = next((c.text for c in el if local(c.tag) == "TargetValue"), None)
            name, tol = defs.get(did, ("", {}))
            out.append({"type": tag.replace("CharacteristicNominal", ""), "name": name,
                        "nominal": float(tv) if tv not in (None, "") else None,
                        "max": float(tol["MaxValue"]) if tol.get("MaxValue") else None,
                        "min": float(tol["MinValue"]) if tol.get("MinValue") else None})
    return out


def _med(xs):
    xs = [x for x in xs if x]
    return round(statistics.median(xs), 1) if xs else None


def summarize_part(instances: list[Path], progs: list[dict]) -> dict:
    """Program names in the logs are often stale, so a block's operation is its position.
    Setups = the most common block count (short blocks under 0.5 min, such as spot-drill
    touch-ups, are dropped); per-setup medians use only instances with that count."""
    runs = []
    for f in instances:
        mins = [b["runtime_s"] / 60 for b in program_blocks(f)]
        runs.append([m for m in mins if m >= 0.5])
    counts = [len(r) for r in runs if r]
    setups = statistics.mode(counts) if counts else 0
    clean = [r for r in runs if len(r) == setups]
    totals = [sum(r) for r in runs if r]
    return {"instances": len(instances), "setups": setups, "clean_instances": len(clean),
            "per_setup_median_min": [_med([r[i] for r in clean]) for i in range(setups)],
            "total_median_min": _med(totals),
            "total_min_range": [round(min(totals), 1), round(max(totals), 1)] if totals else [None, None],
            "nc": progs}


def score_mtc(data: Path, work: Path) -> dict:
    root = data / "mtc" / "nist-mtc-assembly_tdp"
    pd = root / "PartData"
    nc = root / "NC-Code"
    rows, parts = [], {}
    for part, prefix, nc_prefix in (("Box", "Box-", "NIST_MTC_CRADA_BOX"), ("Cover", "Cover-", "NIST_MTC_CRADA_COVER"),
                                    ("Plate", "Plate-", "NIST_MTC_CRADA_PLATE-1.")):
        inst = sorted(pd.glob(f"{prefix}*of*.txt"))
        if not inst:
            raise FileNotFoundError(f"no PartData files matching {prefix}*of*.txt in {pd}")
        parts[part] = summarize_part(inst, nc_programs(nc, nc_prefix))
        P = parts[part]
        for i, m in enumerate(P["per_setup_median_min"], 1):
            prog = P["nc"][i - 1] if len(P["nc"]) == P["setups"] else None
            rows.append([part, i, (prog or {}).get("setup") or "", P["clean_instances"], m,
                         (prog or {}).get("tool_changes", ""), len((prog or {}).get("tools", []))])
        rows.append([part, "total", f"{P['setups']} setups (most common)", P["instances"], P["total_median_min"],
                     "", f"range {P['total_min_range'][0]}-{P['total_min_range'][1]} min"])
    # our draft for parts with a neutral model
    ours = []
    cad_root = root / "CAD"
    cad_steps = sorted(
        p for p in cad_root.rglob("*")
        if p.is_file() and p.suffix.lower() in (".step", ".stp")
    )
    plate_steps = [
        p for p in cad_steps
        if re.search(r"(?:^|[^a-z0-9])plate(?:$|[^a-z0-9])", p.stem.lower())
    ]
    if plate_steps:
        step = plate_steps[0]
    elif len(cad_steps) == 1 and "box" not in cad_steps[0].stem.lower() and "cover" not in cad_steps[0].stem.lower():
        step = cad_steps[0]
    else:
        step = None
    cad_note = []
    for part in ("box", "cover"):
        if not any(part in p.stem.lower() for p in cad_steps):
            cad_note.append(part)
    kpis = [{"label": "box operations (NC programs)", "value": len(parts["Box"]["nc"])},
            {"label": "box actual cutting time, median min", "value": parts["Box"]["total_median_min"]}]
    plate_cmp = None
    if step is not None:
        geo, rout, plan, err = draft(step, "NIST-MTC-PLATE", work / "mtc_plate")
        from mfgr.pipeline import load_shop

        from testbench.metrics import routing_rows

        rr = routing_rows(rout, load_shop().model_dump(mode="json")) if rout else []
        mills = [r for r in rr if r["kind"] in ("mill_3ax", "mill_5ax")]
        act_total = parts["Plate"]["total_median_min"] or 0
        act_setups = parts["Plate"]["setups"]
        our_machine = sum(r["machine_min"] for r in mills)
        qif = next(iter(sorted((root / "FAIR").glob("*Plate*.qif"))), None)
        qchars = qif_characteristics(qif) if qif else []
        chars = _chars(plan)
        lin = [q for q in qchars if q["nominal"] is not None]
        covered = [q for q in lin if any(abs(c["nominal"] - q["nominal"]) <= (0.1 if q["type"] == "Angle" else 0.01)
                                         for c in chars)]
        plate_cmp = {"error": err, "our_ops": [f"{r['seq']} {r['kind']} {r['description']}" for r in rr],
                     "our_mill_setups": len(mills), "actual_setups": act_setups,
                     "our_mill_machine_min": round(our_machine, 1), "actual_median_min": round(act_total, 1),
                     "time_rel_error": round((our_machine - act_total) / act_total, 3) if act_total else None,
                     "qif_characteristics": len(lin), "qif_covered": len(covered),
                     "qif_missed": [f"{q['name']} {q['nominal']:g}" for q in lin if q not in covered][:30],
                     "drafted_chars": len(chars)}
        kpis += [{"label": "plate: our mill setups vs actual", "value": f"{len(mills)} vs {act_setups}",
                  "cls": "good" if len(mills) == act_setups else "badk"},
                 {"label": "plate: our machine min vs actual median", "value": f"{our_machine:.1f} vs {act_total:.1f}"},
                 {"label": "plate: QIF characteristics covered", "value": f"{len(covered)}/{len(lin)}"}]
        ours.append(["Plate", ", ".join(plate_cmp["our_ops"]) or (err or "no routing"), plate_cmp["our_mill_setups"],
                     plate_cmp["our_mill_machine_min"], plate_cmp["actual_median_min"],
                     f"{len(covered)}/{len(lin)}"])
    missing = None
    if cad_note:
        missing = (f"The TDP ships the {' and '.join(cad_note)} only as SolidWorks / ACIS (SAT) files, which OCCT "
                   "cannot read, so their routing is not scored yet; their real cycle times are shown above. "
                   "A STEP export of box rev D and cover rev B would close this.")
    return {
        "title": "NIST MTC box assembly: routing and times vs shop-floor actuals",
        "note": ("Actuals: median program runtime per operation over 20 instances (MTConnect part data, "
                 "Hurco VMCs). NC programs from the TDP. Our draft uses the demo shop."),
        "kpis": kpis,
        "table": {"columns": ["part", "op", "setup", "instances", "actual median min", "tool changes", "tools"],
                  "rows": rows},
        "ours": {"columns": ["part", "our routing", "our mill setups", "our machine min", "actual median min",
                             "QIF chars covered"], "rows": ours},
        "plate": plate_cmp,
        "parts": parts,
        "missing": missing,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m testbench.golden.score")
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", help="where golden_results.json goes (default: --data)")
    a = ap.parse_args(argv)
    data = Path(a.data)
    out = Path(a.out or a.data)
    t0 = time.time()
    sections = []
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for fn in (score_mtc, score_pmi):
            try:
                sections.append(fn(data, work))
            except Exception as e:  # noqa: BLE001 - one section failing must not hide the other
                import traceback

                sections.append({"title": fn.__name__, "missing": f"{type(e).__name__}: {e}",
                                 "trace": traceback.format_exc()[-2000:]})
    res = {"sections": sections, "seconds": round(time.time() - t0, 1)}
    # the gallery renders "ours" as a second table
    for s in sections:
        if s.get("ours"):
            s["table2"] = s["ours"]
    (out / "golden_results.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    for s in sections:
        print(s["title"])
        for k in s.get("kpis", []):
            print(f"  {k['label']}: {k['value']}")
        if s.get("missing"):
            print("  note:", s["missing"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
