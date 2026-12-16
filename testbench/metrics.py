"""Compare a draft (as plain dicts, i.e. ``model_dump()``) with a part's ground truth.

Every function takes the truth JSON written by ``testbench.synth`` and one stage's
output, and returns a small dict of numbers plus human-readable mismatches. The
definitions are in docs/TESTBENCH.md; the important one is ``escapes``: a line
the system marked ``ready=True`` that disagrees with the truth (target 0).
"""

from __future__ import annotations

import math
import re

# truth kinds the geometry stage is scored on; other predicted kinds (planar_face,
# outer_profile, fillet, step) are descriptive and not counted against precision
SCORED_KINDS = {"through_hole", "blind_hole", "threaded_hole", "counterbore", "pocket", "slot",
                "turned_diameter", "chamfer", "bend"}
HOLE_KINDS = {"through_hole", "blind_hole", "threaded_hole"}

# work-center kinds that are the same step for scoring
KIND_EQUIV = {"mill_5ax": "mill_3ax", "cmm": "inspect"}
NEUTRAL_KINDS = {"finish"}  # wash / bead blast: allowed anywhere, never scored
FLEXIBLE_KINDS = {"deburr"}  # must be present the right number of times; position not scored


def _v(d):
    return None if d is None else (d["x"], d["y"], d["z"])


def _unit(a):
    n = math.sqrt(sum(c * c for c in a)) or 1.0
    return tuple(c / n for c in a)


def _parallel(a, b, tol=0.995) -> bool:
    if a is None or b is None:
        return True
    a, b = _unit(a), _unit(b)
    return abs(sum(x * y for x, y in zip(a, b))) >= tol


def _line_dist(p, a, q) -> float:
    """Distance from point q to the line through p along a."""
    if p is None or q is None or a is None:
        return 0.0
    a = _unit(a)
    d = [q[i] - p[i] for i in range(3)]
    t = sum(d[i] * a[i] for i in range(3))
    return math.sqrt(max(0.0, sum((d[i] - t * a[i]) ** 2 for i in range(3))))


def _close(a, b, tol) -> bool:
    return a is not None and b is not None and abs(a - b) <= tol


def _p(params: dict, *keys):
    for k in keys:
        if params.get(k) is not None:
            return params[k]
    return None


def feature_match(t: dict, g: dict) -> bool:
    """Does predicted geometry feature ``g`` describe truth feature ``t``?"""
    tk, gk = t["kind"], g["kind"]
    tp, gp = t["params"], g.get("params") or {}
    ta, ga = _v(t.get("axis")), _v(g.get("axis"))
    tl, gl = _v(t.get("location")), _v(g.get("location"))
    if tk in HOLE_KINDS:
        if gk not in HOLE_KINDS or (gk != tk and "threaded_hole" not in (tk, gk)):
            return False
        return (_close(tp["diameter"], _p(gp, "diameter"), 0.05) and _parallel(ta, ga)
                and _line_dist(tl, ta, gl) <= 0.5)
    if tk == "counterbore":
        return (gk == "counterbore" and _close(tp["diameter"], _p(gp, "diameter"), 0.05)
                and _close(tp["cb_diameter"], _p(gp, "cbore_diameter", "cb_diameter"), 0.05)
                and _line_dist(tl, ta, gl) <= 0.5)
    if tk == "pocket":
        if gk != "pocket":
            return False
        dims = sorted([_p(gp, "length") or 0, _p(gp, "width") or 0])
        want = sorted([tp["length"], tp["width"]])
        return all(abs(a - b) <= 0.1 for a, b in zip(dims, want)) and _parallel(ta, ga)
    if tk == "slot":
        return gk in ("slot", "pocket", "step") and _close(tp["width"], _p(gp, "width"), 0.05) and _parallel(ta, ga)
    if tk == "turned_diameter":
        return gk == "turned_diameter" and _close(tp["diameter"], _p(gp, "diameter"), 0.05)
    if tk == "chamfer":
        return gk == "chamfer" and _close(tp["size"], _p(gp, "width", "size"), 0.05)
    if tk == "bend":
        r = _p(gp, "radius", "inner_radius")
        return (gk == "bend" and r is not None and (abs(r - tp["inner_radius"]) <= 0.1)
                and _close(tp["angle"], _p(gp, "angle"), 1.0))
    return False


def _match_features(tf: list[dict], pf: list[dict]) -> list[int | None]:
    """One-to-one maximum-cardinality bipartite matching from truth features ``tf`` to ``pf``."""
    n_t, n_p = len(tf), len(pf)
    adj = [[pi for pi, g in enumerate(pf) if feature_match(t, g)] for t in tf]
    match_p = [-1] * n_p

    def _augment(ti: int, seen: list[bool]) -> bool:
        for pi in adj[ti]:
            if seen[pi]:
                continue
            seen[pi] = True
            if match_p[pi] == -1 or _augment(match_p[pi], seen):
                match_p[pi] = ti
                return True
        return False

    for ti in range(n_t):
        _augment(ti, [False] * n_p)
    t_to_p: list[int | None] = [None] * n_t
    for pi, ti in enumerate(match_p):
        if ti != -1:
            t_to_p[ti] = pi
    return t_to_p


def score_features(truth: dict, geo: dict) -> dict:
    tf = truth["features"]
    pf = [g for g in geo.get("features", []) if g["kind"] in SCORED_KINDS]
    t_to_p = _match_features(tf, pf)
    used = {pi for pi in t_to_p if pi is not None}
    missed = [f"{t['id']} {t['kind']} {_desc(t['params'])}" for ti, t in enumerate(tf) if t_to_p[ti] is None]
    extra = [f"{g.get('id')} {g['kind']} {_desc(g.get('params') or {})}" for i, g in enumerate(pf) if i not in used]
    n_t, n_p, n_m = len(tf), len(pf), len(used)
    out: dict = {
        "truth": n_t, "predicted": n_p, "matched": n_m,
        "recall": n_m / n_t if n_t else 1.0,
        "precision": n_m / n_p if n_p else (1.0 if n_t == 0 else 0.0),
        "missed": missed[:20], "extra": extra[:20],
        "stock_ok": geo.get("stock") == truth["stock"]["kind"],
        "sheet_ok": bool(geo.get("is_sheet_metal")) == truth["is_sheet_metal"],
    }
    gb = geo.get("bbox")
    if gb:
        size = (gb["max"]["x"] - gb["min"]["x"], gb["max"]["y"] - gb["min"]["y"], gb["max"]["z"] - gb["min"]["z"])
        tb = truth.get("bbox_size")
        if isinstance(tb, (list, tuple)) and len(tb) == 3 and len(size) == 3:
            out["bbox_ok"] = all(abs(a - b) <= 0.05 for a, b in zip(sorted(size), sorted(tb)))
        else:
            out["bbox_ok"] = False
            out["bbox_error"] = "bbox_shape_mismatch"
    return out


def _desc(p: dict) -> str:
    keys = ("diameter", "cb_diameter", "cbore_diameter", "length", "width", "depth", "size", "radius", "angle")
    return " ".join(f"{k}={p[k]:g}" for k in keys if isinstance(p.get(k), (int, float)))


# ---------------------------------------------------------------- routing

def _norm_kind(k: str) -> str:
    return KIND_EQUIV.get(k, k)


def routing_rows(routing: dict, shop: dict) -> list[dict]:
    wc = {w["id"]: w for w in shop["work_centers"]}
    rows = []
    for o in routing.get("operations", []):
        w = wc.get(o["work_center_id"], {})
        rows.append({"seq": o["seq"], "kind": w.get("kind", "?"), "work_center": w.get("name", o["work_center_id"]),
                     "description": o["description"], "setup_min": o["setup_min"],
                     "run_min": o["run_min_per_part"], "machine_min": o["machine_min_per_part"],
                     "ready": o["confidence"]["ready"], "reasons": o["confidence"].get("reasons", [])})
    return rows


def _edit_distance(a: list, b: list) -> int:
    dp = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        prev, dp[0] = dp[0], i
        for j in range(1, len(b) + 1):
            cur = dp[j]
            dp[j] = min(dp[j] + 1, dp[j - 1] + 1, prev + (a[i - 1] != b[j - 1]))
            prev = cur
    return dp[-1]


def score_routing(truth: dict, rows: list[dict], questions: list[str]) -> dict:
    exp = [_norm_kind(o["kind"]) for o in truth["operations_expected"]]
    got = [_norm_kind(r["kind"]) for r in rows if r["kind"] not in NEUTRAL_KINDS]
    dist = _edit_distance(exp, got)
    # deburr placement (before or after forming / finishing) is shop preference: its count must match,
    # its position is not scored
    same_order = [k for k in exp if k not in FLEXIBLE_KINDS] == [k for k in got if k not in FLEXIBLE_KINDS]
    same_flex = all(exp.count(k) == got.count(k) for k in FLEXIBLE_KINDS)
    exp_set = set(exp)
    escapes = [f"op {r['seq']} {r['kind']} '{r['description']}' marked ready but the part needs no {r['kind']}"
               for r in rows if r["ready"] and _norm_kind(r["kind"]) not in exp_set and r["kind"] not in NEUTRAL_KINDS]
    q = " ".join(questions).lower()
    asked = {"material": "material" in q, "finish": ("finish" in q or "outside" in q
                                                       or (truth["part_input"].get("finish") or "~~") in q)}
    missing_q = [k for k in truth.get("expected_questions", []) if not asked.get(k, False)]
    return {
        "expected": exp, "got": got,
        "sequence_match": same_order and same_flex,
        "kinds_match": sorted(exp) == sorted(got),
        "sequence_score": 1.0 - dist / max(len(exp), len(got), 1),
        "mill_setups_expected": exp.count("mill_3ax"), "mill_setups_got": got.count("mill_3ax"),
        "missing_questions": missing_q,
        "escapes": escapes,
    }


# coarse independent reference model (not the routing module's physics) for the time error
_MACH = {"AL6061-T6": 1.0, "AL7075-T6": 0.9, "SS304": 0.3, "CS1018": 0.45, "AS4140": 0.35, "A36": 0.4, "POM": 1.3}


def reference_minutes(truth: dict) -> dict:
    """Per-part minutes at the truth lot size: sum(setup)/qty + sum(run)."""
    qty = truth["part_input"].get("quantity") or 1
    mach = _MACH.get(truth["part_input"].get("material"), 0.6)
    mrr = 30.0 * mach  # cm3/min
    sx, sy, sz = truth["bbox_size"]
    feats = truth["features"]
    by_op: dict[int, tuple[float, float]] = {}
    for o in truth["operations_expected"]:
        k = o["kind"]
        fs = [f for f in feats if f["id"] in o.get("feature_ids", [])]
        if k == "saw":
            area = sorted((sx, sy, sz))[0] * sorted((sx, sy, sz))[1] / 100.0
            s, r = 10.0, area / (20.0 * mach) + 1.0
        elif k == "mill_3ax":
            s, r = 30.0, sum(f["removed_mm3"] for f in fs) / 1000.0 / mrr + 0.5 * len(fs) + 2.0
        elif k == "lathe":
            stock = truth["stock"]["size_mm"]
            v = math.pi * (stock[0] / 2) ** 2 * stock[2] - truth["volume_mm3"]
            s, r = 30.0, max(v, 0.0) / 1000.0 / mrr + 2.0
        elif k == "laser":
            s, r = 10.0, 2 * (sx + sy) / 2000.0 + 0.5 + 0.05 * len(feats)
        elif k == "brake":
            nb = sum(f["kind"] == "bend" for f in feats)
            s, r = 10.0 + 5.0 * max(nb - 1, 0), 0.3 * nb
        elif k == "weld":
            s, r = 15.0, sum(w["length_mm"] for w in truth["params"].get("welds", [])) / 150.0
        elif k == "deburr":
            s, r = 0.0, 2.0 + 0.2 * len(feats)
        elif k == "inspect":
            s, r = 5.0, 0.5 * truth["characteristic_count"]
        elif k == "outside":
            s, r = 0.0, 0.0
        else:
            s, r = 0.0, 1.0
        by_op[o["seq"]] = (s, r)
    total = sum(s / qty + r for s, r in by_op.values())
    return {"per_part_min": total, "setup_min": sum(s for s, _ in by_op.values()),
            "run_min": sum(r for _, r in by_op.values()), "quantity": qty}


def routing_minutes(rows: list[dict], qty: int) -> float:
    return sum(r["setup_min"] / max(qty, 1) + r["run_min"] for r in rows if r["kind"] != "outside")


def expected_flag(truth: dict, flag: dict) -> bool:
    """Is this review flag a question the truth part was built to ask (``expected_questions``:
    a material the shop does not stock, a finish the shop cannot route)? Only routing
    questions qualify; any other flag, and any question the truth did not set up (a part
    that legitimately has no finish asked "Finish not specified"), is unexpected."""
    if flag.get("where") != "question":
        return False
    text = " ".join(flag.get("reasons") or []).lower()
    exp = set(truth.get("expected_questions") or [])
    pin = truth.get("part_input") or {}
    mat = (pin.get("material") or "").lower()
    if "material" in exp and mat and "material" in text and mat in text:
        return True
    fin = (pin.get("finish") or "").lower()
    if "finish" in exp and fin and fin in text and "not specified" not in text and "does not suit" not in text:
        return True
    return False


# ---------------------------------------------------------------- inspection

_DIM_PARAM_KEYS = frozenset({
    "diameter", "cb_diameter", "cbore_diameter", "length", "width", "depth", "size",
    "radius", "inner_radius", "corner_radius", "thickness", "pitch", "pcd", "angle",
    "offset", "z_start", "z_end", "height",
})


def _true_values(truth: dict) -> list[tuple[float, str]]:
    vals = [(c["nominal"], c["unit"]) for c in truth["characteristics_expected"]]
    for f in truth["features"]:
        for k, v in (f.get("params") or {}).items():
            if k in _DIM_PARAM_KEYS and isinstance(v, (int, float)) and not isinstance(v, bool):
                vals.append((float(v), "deg" if k == "angle" else "mm"))
                if k in ("diameter", "cb_diameter", "length", "width"):
                    vals.append((float(v) / 2, "mm"))  # radii and half-widths
    for i in range(3):
        vals += [(truth["bbox"]["min"][i], "mm"), (truth["bbox"]["max"][i], "mm")]
    vals.append((90.0, "deg"))
    return vals


def _tol(unit: str) -> float:
    return 0.5 if unit == "deg" else 0.01


def score_inspection(truth: dict, plan: dict, geo: dict | None = None) -> dict:
    """Coverage of the expected characteristics, and the escapes: ready rows that disagree
    with the truth. A row with a Measure naming a quantity the truth holds (a size of a
    scored feature, a hole or pocket location from its stated origin, a pitch, PCD or centre
    distance of truth hole centres) is checked against that one truth quantity
    (:func:`measure_truth`). Every other row (no Measure, no geometry, a quantity the truth
    does not hold) is scored the old way: its value must be some true size or envelope
    coordinate."""
    chars = plan.get("characteristics", [])
    exp = truth["characteristics_expected"]
    covered, missed = 0, []
    for e in exp:
        want = [e["nominal"], *e.get("alternates", [])]
        if any(c.get("unit", "mm") == e["unit"] and any(abs(c["nominal"] - w) <= _tol(e["unit"]) for w in want)
               for c in chars):
            covered += 1
        else:
            missed.append(e["description"])
    tv = _true_values(truth)
    fmap = map_features(truth, geo) if geo else None
    escapes, by = [], {"measure": 0, "legacy": 0}
    for c in chars:
        if not c["confidence"]["ready"]:
            continue
        verdict = measure_truth(c, truth, plan, geo, fmap) if fmap is not None else None
        if verdict is not None:
            by["measure"] += 1
            want, want_unit, why = verdict
            row_unit = c.get("unit", "mm")
            if want is None:
                escapes.append(f"{c['id']} '{c['description']}' nominal {c['nominal']:g} marked ready but {why}")
            elif want_unit != row_unit:
                escapes.append(
                    f"{c['id']} '{c['description']}' unit {row_unit!r} disagrees with truth {want_unit!r} ({why})"
                )
            elif abs(want - c["nominal"]) > _tol(row_unit):
                escapes.append(f"{c['id']} '{c['description']}' nominal {c['nominal']:g} marked ready but the truth "
                               f"{why} is {round(want, 3):g}")
            continue
        by["legacy"] += 1
        if not any(u == c.get("unit", "mm") and abs(v - c["nominal"]) <= _tol(u) for v, u in tv):
            escapes.append(f"{c['id']} '{c['description']}' nominal {c['nominal']:g} marked ready but no such dimension")
    return {"expected": len(exp), "drafted": len(chars), "covered": covered,
            "coverage": covered / len(exp) if exp else 1.0, "missed": missed[:20],
            "ready": sum(c["confidence"]["ready"] for c in chars), "escapes": escapes, "scored_by": by}


# ---------------------------------------------------------------- inspection: Measure rows

_AX = {"x": 0, "y": 1, "z": 2}
# Measure.what -> the truth feature params that size can be
_SIZE_PARAMS = {"diameter": ("diameter", "cb_diameter"), "width": ("width",), "length": ("length",),
                "depth": ("depth", "cb_depth"), "radius": ("corner_radius", "inner_radius", "radius"),
                "chamfer": ("size",)}


def map_features(truth: dict, geo: dict) -> dict[str, dict | None]:
    """Plan feature id -> the truth feature it is (``feature_match``, one to one), or None
    for a scored-kind feature with no truth counterpart. Unscored kinds are left out."""
    tf = truth["features"]
    pf = [g for g in geo.get("features", []) if g["kind"] in SCORED_KINDS]
    t_to_p = _match_features(tf, pf)
    p_to_t = {pf[pi]["id"]: tf[ti] for ti, pi in enumerate(t_to_p) if pi is not None}
    return {g["id"]: p_to_t.get(g["id"]) for g in pf}


def _truth_planes(truth: dict, i: int) -> list[float]:
    """Coordinates along axis ``i`` where the truth has a face normal to it: the envelope,
    and the faces a truth feature along that axis starts or ends on (a hole's entry and
    exit, a pocket's floor; the synth places some features at mid-thickness)."""
    vals = [truth["bbox"]["min"][i], truth["bbox"]["max"][i], *_family_planes(truth, i)]
    for f in truth["features"]:
        loc, ax = _v(f.get("location")), _v(f.get("axis"))
        if loc is None or ax is None or abs(abs(_unit(ax)[i]) - 1.0) > 1e-6:
            continue
        vals.append(loc[i])
        d = f["params"].get("depth")
        if isinstance(d, (int, float)):
            vals += [loc[i] + k * d for k in (-1.0, -0.5, 0.5, 1.0)]
    return vals


def _family_planes(truth: dict, i: int) -> list[float]:
    """Inner plate faces the truth's features do not mark, from the generator's own layout
    (testbench.synth.families): an L bracket's leg and base faces, a weldment's upright and
    base faces. The gusset's faces are not recorded in the truth and are not listed."""
    p, fam = truth.get("params") or {}, truth.get("family")
    out: list[float] = []
    if fam == "l_bracket" and isinstance(p.get("T"), (int, float)):
        out = [p["T"]] if i in (0, 2) else []  # leg inner face x = T, base top z = T
    elif fam == "weldment" and isinstance(p.get("t_upright"), (int, float)):
        if i == 0:
            if p.get("style") == "L":
                out = [0.0, float(p["t_upright"])]
            elif isinstance(p.get("L"), (int, float)):
                x0 = round((p["L"] - p["t_upright"]) / 2, 1)
                out = [x0, x0 + p["t_upright"]]
        elif i == 2 and isinstance(p.get("t_base"), (int, float)):
            out = [p["t_base"]]
    return out


def _origin(m: dict, i: int, truth: dict, plan: dict, geo: dict, fmap: dict) -> tuple[float | None, str]:
    """(truth coordinate along axis ``i`` the row's value runs from, its name), or
    (None, why it cannot be placed on the truth)."""
    face, ref = m.get("from_face"), m.get("from_ref")
    if ref is None and face:
        if face[1] != "xyz"[i]:
            return None, f"its origin face {face} is not across direction {'xyz'[i]}"
        return (truth["bbox"]["min"][i] if face[0] == "-" else truth["bbox"]["max"][i]), f"face {face}"
    if ref is None:
        return None, "it names no origin"
    if ref in fmap:  # a feature id
        t = fmap[ref]
        if t is None or t.get("location") is None:
            return None, f"its origin feature {ref} is not a truth feature"
        return _v(t["location"])[i], f"feature {ref}"
    d = next((d for d in plan.get("datums", []) if d.get("letter") == ref), None)
    if d is None:
        return None, f"its origin {ref} is neither a datum of the plan nor a scored feature"
    if d.get("kind") == "axis":
        t = fmap.get(d.get("feature_id") or "")
        if t is None or t.get("location") is None:
            return None, f"datum {ref} (an axis) is not on a truth feature"
        return _v(t["location"])[i], f"datum {ref} axis"
    n, o = _v(d.get("direction")), _v(d.get("origin"))
    if n is None or o is None or abs(abs(_unit(n)[i]) - 1.0) > 1e-6:
        return None, f"datum {ref} is not a plane across direction {'xyz'[i]}"
    if not any(abs(o[i] - p) <= 0.01 for p in _truth_planes(truth, i)):
        return None, f"datum {ref} (plane at {'XYZ'[i]} {o[i]:g}) is not on a truth face"
    return o[i], f"datum {ref}"


def _centres(fids: list[str], fmap: dict) -> tuple[list[tuple], str | None]:
    pts = []
    for f in fids:
        t = fmap.get(f)
        if t is None or t.get("location") is None:
            return [], f"feature {f} is not a truth feature"
        pts.append((_v(t["location"]), _v(t.get("axis"))))
    return pts, None


def measure_truth(c: dict, truth: dict, plan: dict, geo: dict, fmap: dict) -> tuple[float | None, str, str] | None:
    """The truth value of the one quantity a plan row's Measure names, as (value, unit, what it
    is); (None, unit, why) when the row cannot be true (a feature or origin the truth does not
    have); None when the row has no Measure or names a quantity the truth does not hold
    (a face, step or profile; a thread, weld, angle or geometric control), which the
    caller scores the old way."""
    m = c.get("measure")
    if not m:
        return None
    row_unit = c.get("unit", "mm")
    q, what = m.get("quantity"), m.get("what")
    fids = list(m.get("feature_ids") or c.get("feature_ids") or ([c["feature_id"]] if c.get("feature_id") else []))
    geo_ids = {g.get("id") for g in geo.get("features", [])}
    if any(f not in geo_ids for f in fids):
        bad = [f for f in fids if f not in geo_ids]
        return None, "mm", f"it cites feature(s) {', '.join(bad)} that are not in the geometry"
    if any(f not in fmap for f in fids):
        return None  # an unscored kind (face, step, profile): the truth does not list it
    direction = m.get("direction")
    i = _AX.get(direction) if isinstance(direction, str) else None

    if q == "size":
        if what == "overall" and i is not None and not fids:
            return truth["bbox"]["max"][i] - truth["bbox"]["min"][i], "mm", f"overall size {'XYZ'[i]}"
        if fids and what in _SIZE_PARAMS:
            ts = [fmap[f] for f in fids]
            if any(t is None for t in ts):
                return None, "mm", "it cites a feature that is not in the truth"
            keys = _SIZE_PARAMS[what]
            if what in ("width", "length") and all(t["kind"] == "pocket" for t in ts):
                # the generator names a pocket's sides by axis (length along X); a print names
                # the shorter side the width and the longer the length
                pick = min if what == "width" else max
                ts = [dict(t, params=dict(t["params"], **{what: pick(t["params"]["length"], t["params"]["width"])}))
                      for t in ts]
            vals = sorted({round(float(t["params"][k]), 4) for t in ts for k in keys
                           if isinstance(t["params"].get(k), (int, float))})
            if not vals:
                return None
            shared = [
                v for v in vals
                if all(
                    any(isinstance(t["params"].get(k), (int, float)) and abs(t["params"][k] - v) <= 0.01 for k in keys)
                    for t in ts
                )
            ]
            if not shared:
                return None, "mm", f"its {len(ts)} features do not share one {what}"
            if len(shared) == 1:
                best = shared[0]
            else:
                desc_l = (c.get("description") or "").lower()
                is_cb = any(w in desc_l for w in ("counterbore", "cbore", "c'bore", "cb "))
                best = max(shared) if is_cb else min(shared)
            return best, "mm", f"{what} of {', '.join(fids)}"
        return None
    if q == "location":
        if what == "distance" and len(fids) == 2:
            pts, why = _centres(fids, fmap)
            if why:
                return None, "mm", why
            (pa, aa), (pb, _) = pts
            d = _line_dist(pa, aa, pb) if aa is not None else math.dist(pa, pb)
            return d, "mm", f"centre distance {fids[0]}-{fids[1]}"
        if i is None or not fids:
            return None
        pts, why = _centres(fids, fmap)
        if why:
            return None, "mm", why
        o, oname = _origin(m, i, truth, plan, geo, fmap)
        if o is None:
            return None, "mm", oname
        offs = [abs(p[i] - o) for p, _ in pts]
        if len(pts) == 1:
            return offs[0], "mm", f"{'XYZ'[i]} offset of {fids[0]} from {oname}"
        # Select centre vs first feature independently of c["nominal"] to keep escapes falsifiable.
        centre = abs(sum(p[i] for p, _ in pts) / len(pts) - o)
        first = min(offs)
        desc_l = (c.get("description") or "").lower()
        use_first = (m.get("scope") == "pattern") or ("first" in desc_l)
        best = first if use_first else centre
        return best, "mm", (
            f"{'XYZ'[i]} offset of the {len(pts)}X pattern from {oname} "
            f"(centre {round(centre, 3):g}, first {round(first, 3):g})"
        )
    if q == "pitch" and len(fids) >= 2:
        pts, why = _centres(fids, fmap)
        if why:
            return None, "mm", why
        if what == "pitch" and i is not None:
            vals = sorted({round(p[i], 3) for p, _ in pts})
            if len(vals) < 2:
                return None, "mm", f"its features do not step along {'XYZ'[i]}"
            return (vals[-1] - vals[0]) / (len(vals) - 1), "mm", f"pitch {'XYZ'[i]}"
        if what == "pcd" and pts[0][1] is not None:
            a = _unit(pts[0][1])
            hub = m.get("from_ref")
            if hub:
                t = fmap.get(hub)
                if t is None or t.get("location") is None:
                    return None, "mm", f"its PCD centre {hub} is not a truth feature"
                centre = _v(t["location"])
            else:
                centre = tuple(sum(p[k] for p, _ in pts) / len(pts) for k in range(3))
            r = [_line_dist(centre, a, p) for p, _ in pts]
            if max(r) - min(r) > 0.02:
                return None, "mm", "its features are not on one circle about that centre"
            return 2 * sum(r) / len(r), "mm", "PCD"
        return None
    _ = row_unit
    return None


# ---------------------------------------------------------------- drawing

_TOL_RE = re.compile(
    r"±\s*\d+(?:\.\d+)?(?:\s*°)?|[+]\s*\d+(?:\.\d+)?(?:\s*/\s*-\s*\d+(?:\.\d+)?)?|/\s*-\s*\d+(?:\.\d+)?"
)
_COUNT_PREFIX_RE = re.compile(r"(?<![A-Za-z0-9.])\d+\s*[xX](?=\s)")
_FEATURE_TAG_RE = re.compile(r"\b[FC]\d+\b")
_THREAD_RE = re.compile(r"\bM\d+(?:\.\d+)?(?:[xX]\d+(?:\.\d+)?)?\b")
_DIM_VAL_RE = re.compile(r"(?<![A-Za-z0-9.])(-?\d+(?:\.\d+)?)(°)?")


def _dim_tokens(text: str) -> list[tuple[float, str]]:
    """Extract primary nominal dimension tokens (value, 'mm'|'deg'), stripping tolerances,
    pattern multipliers (e.g. '4X '), feature tags ('F003'), and thread callouts ('M8x1.25')."""
    s = (text or "").strip()
    if not s:
        return []
    s = _TOL_RE.sub(" ", s)
    s = _COUNT_PREFIX_RE.sub(" ", s)
    s = _FEATURE_TAG_RE.sub(" ", s)
    s = _THREAD_RE.sub(" ", s)
    out: list[tuple[float, str]] = []
    for num_s, deg_mark in _DIM_VAL_RE.findall(s):
        out.append((float(num_s), "deg" if deg_mark else "mm"))
    return out


def _numbers(text: str) -> list[float]:
    return [v for v, _u in _dim_tokens(text)]


def score_drawing(truth: dict, drawing: dict) -> dict:
    tokens: list[tuple[float, str]] = []
    for d in drawing.get("dimensions", []):
        row_unit = d.get("unit") if isinstance(d, dict) else None
        for val, tok_unit in _dim_tokens(d.get("text", "") if isinstance(d, dict) else ""):
            tokens.append((val, row_unit or tok_unit))
    req = truth["drawing_required_dims"]
    missing = []
    for d in req:
        want_unit = d.get("unit", "mm")
        wants = [d["nominal"], *d.get("alternates", [])]
        if not any(u == want_unit and abs(n - w) <= _tol(want_unit) for n, u in tokens for w in wants):
            missing.append(f"{d['label']} {d['nominal']:g}")
    checks = drawing.get("checks", {}) or {}
    ready = bool((drawing.get("confidence") or {}).get("ready"))
    escapes = [f"drawing marked ready but missing {m}" for m in missing] if ready else []
    return {"required": len(req), "present": len(req) - len(missing),
            "coverage": (len(req) - len(missing)) / len(req) if req else 1.0,
            "missing": missing[:20], "checks": checks, "all_checks_pass": all(checks.values()) if checks else None,
            "escapes": escapes}
