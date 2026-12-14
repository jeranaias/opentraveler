"""Synthetic parts and synthetic shop history for the demo shop.

Ground truth for an op:  actual = physics x per-work-center bias x feature
effects x lognormal noise. The feature effects (lot-size learning, hard-material
slowdown, hole-count handling) are things the physics prior does not model, so
a calibrated model has something real to learn.
"""

from __future__ import annotations

import datetime as _dt
import logging
import math

import numpy as np

from mfgr.model import BBox, Feature, FeatureKind, PartGeometry, PartInput, ShopConfig, StockKind, Tolerance, Vec3

_log = logging.getLogger(__name__)

K = FeatureKind

TRUE_RUN_BIAS = {
    "SAW-01": 1.20, "VMC-01": 1.25, "VMC-02": 1.15, "5AX-01": 1.35, "LATHE-01": 0.90, "LASER-01": 1.10,
    "BRAKE-01": 1.30, "WELD-01": 1.20, "DEBURR-01": 1.50, "FINISH-01": 1.00, "INSP-01": 1.20, "CMM-01": 1.10,
    "PACK-01": 1.30,
}
TRUE_SETUP_BIAS = {
    "SAW-01": 1.00, "VMC-01": 1.30, "VMC-02": 1.20, "5AX-01": 1.40, "LATHE-01": 1.10, "LASER-01": 0.90,
    "BRAKE-01": 1.25, "WELD-01": 1.00, "DEBURR-01": 1.00, "FINISH-01": 1.00, "INSP-01": 1.15, "CMM-01": 1.30,
    "PACK-01": 1.00,
}


def _finite_float(val: object, default: float) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        f = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def true_effect(feats: dict) -> float:
    """Multiplier on run time from effects the physics does not model."""
    q = max(_finite_float(feats.get("quantity"), 25.0), 1.0)
    learning = 1.0 + 0.3 / math.sqrt(q)  # small lots run slower
    mach = max(_finite_float(feats.get("machinability"), 1.0), 0.1)
    hard = 1.0 / (mach ** 0.1)  # tool wear on hard stock
    n_holes = max(_finite_float(feats.get("n_holes"), 0.0), 0.0)
    holes = 1.0 + 0.01 * min(n_holes, 20.0)  # chip clearing / probing
    return learning * hard * holes


def _v(x, y, z) -> Vec3:
    return Vec3(x=float(x), y=float(y), z=float(z))


def _tol(rng: np.random.Generator) -> Tolerance | None:
    r = rng.random()
    if r < 0.12:
        t = float(rng.choice([0.01, 0.0125, 0.02, 0.025]))
        return Tolerance(plus=t, minus=t, source="pmi")
    if r < 0.25:
        t = float(rng.choice([0.05, 0.1]))
        return Tolerance(plus=t, minus=t, source="pmi")
    return None


def prismatic_part(rng: np.random.Generator, n: int = 0) -> tuple[PartInput, PartGeometry]:
    L, W, H = float(rng.uniform(40, 300)), float(rng.uniform(30, 180)), float(rng.uniform(10, 70))
    feats: list[Feature] = []
    fid = iter(range(1, 1000))

    def add(**kw):
        feats.append(Feature(id=f"F{next(fid):03d}", **kw))

    add(kind=K.planar_face, axis=_v(0, 0, 1), params={"length": L, "width": W}, location=_v(L / 2, W / 2, H))
    for _ in range(int(rng.integers(0, 9))):
        d = float(rng.choice([3.3, 5.0, 6.6, 8.5, 10.0, 12.0]))
        ax = [(0, 0, 1), (0, 0, 1), (0, 0, 1), (0, 0, -1), (1, 0, 0)][int(rng.integers(0, 5))]
        kind = K.through_hole if rng.random() < 0.6 else K.threaded_hole
        params = {"diameter": d}
        if kind == K.threaded_hole:
            params = {"diameter": float(rng.choice([4.0, 5.0, 6.0, 8.0, 10.0])), "depth": float(rng.uniform(8, 20))}
        add(kind=kind, axis=_v(*ax), params=params,
            location=_v(rng.uniform(5, L - 5), rng.uniform(5, W - 5), H), tolerance=_tol(rng))
    for _ in range(int(rng.integers(0, 3))):
        pl, pw = float(rng.uniform(10, L * 0.6)), float(rng.uniform(8, W * 0.6))
        add(kind=K.pocket, axis=_v(0, 0, 1), params={"length": pl, "width": pw, "depth": float(rng.uniform(3, H * 0.6))},
            location=_v(L / 2, W / 2, H), tolerance=_tol(rng))
    for _ in range(int(rng.integers(0, 2))):
        add(kind=K.step, axis=_v(0, 0, 1),
            params={"length": W, "width": float(rng.uniform(5, L * 0.3)), "height": float(rng.uniform(2, H * 0.5))},
            location=_v(0, W / 2, H), tolerance=_tol(rng))
    if rng.random() < 0.5:
        add(kind=K.chamfer, axis=_v(0, 0, 1), params={"size": 0.5, "length": 2 * (L + W)})
    stock = (L + 3.0, W + 3.0, H + 3.0)
    vol_feat = sum(math.pi / 4 * f.params.get("diameter", 0) ** 2 * f.params.get("depth", H)
                   for f in feats if f.kind in (K.through_hole, K.threaded_hole))
    vol_feat += sum(f.params["length"] * f.params["width"] * f.params.get("depth", f.params.get("height", 0))
                    for f in feats if f.kind in (K.pocket, K.step))
    volume = max(L * W * H - vol_feat, L * W * H * 0.2)
    removed = stock[0] * stock[1] * stock[2] - volume
    geo = PartGeometry(
        source_file=f"synthetic_prismatic_{n}.step", bbox=BBox(min=_v(0, 0, 0), max=_v(L, W, H)),
        volume_mm3=volume, surface_area_mm2=2 * (L * W + L * H + W * H), face_count=6 + 2 * len(feats),
        is_rotational=False, is_sheet_metal=False, stock=StockKind.plate if H < 25 else StockKind.bar_rect,
        stock_size_mm=stock, removed_volume_mm3=removed, features=feats, has_pmi=any(f.tolerance for f in feats))
    return _part(rng, n, "prismatic", ["AL6061-T6", "AL7075-T6", "SS304", "CS1018", "AS4140", "POM"]), geo


def turned_part(rng: np.random.Generator, n: int = 0) -> tuple[PartInput, PartGeometry]:
    D, L = float(rng.uniform(15, 120)), float(rng.uniform(30, 300))
    feats: list[Feature] = []
    fid = iter(range(1, 1000))

    def add(**kw):
        feats.append(Feature(id=f"F{next(fid):03d}", **kw))

    ax = _v(1, 0, 0)
    for i in range(int(rng.integers(1, 4))):
        d = D * float(rng.uniform(0.5, 1.0)) if i else D
        add(kind=K.turned_diameter, axis=ax, params={"diameter": d, "length": L * float(rng.uniform(0.2, 0.8))},
            location=_v(L / 2, 0, 0), tolerance=_tol(rng))
    add(kind=K.planar_face, axis=ax, params={"area": math.pi / 4 * D * D}, location=_v(L, 0, 0))
    if rng.random() < 0.6:
        add(kind=K.blind_hole, axis=ax, params={"diameter": float(rng.choice([5.0, 6.8, 8.5, 10.2])),
                                                "depth": float(rng.uniform(10, 30))}, location=_v(L, 0, 0))
    if rng.random() < 0.3:
        add(kind=K.through_hole, axis=_v(0, 0, 1), params={"diameter": float(rng.choice([4.0, 6.0, 8.0]))},
            location=_v(L * 0.3, 0, 0), tolerance=_tol(rng))
    add(kind=K.chamfer, axis=ax, params={"size": 1.0, "diameter": D})
    stock = (L + 5.0, D + 3.0, D + 3.0)
    volume = math.pi / 4 * D * D * L * 0.85
    removed = math.pi / 4 * (D + 3) ** 2 * (L + 5) - volume
    geo = PartGeometry(
        source_file=f"synthetic_turned_{n}.step",
        bbox=BBox(min=_v(0, -D / 2, -D / 2), max=_v(L, D / 2, D / 2)), volume_mm3=volume,
        surface_area_mm2=math.pi * D * L + math.pi / 2 * D * D, face_count=4 + 2 * len(feats),
        is_rotational=True, is_sheet_metal=False, stock=StockKind.bar_round, stock_size_mm=stock,
        removed_volume_mm3=removed, features=feats, has_pmi=any(f.tolerance for f in feats))
    return _part(rng, n, "turned", ["AL6061-T6", "SS304", "CS1018", "AS4140", "POM"]), geo


def sheet_part(rng: np.random.Generator, n: int = 0) -> tuple[PartInput, PartGeometry]:
    t = float(rng.choice([1.0, 1.5, 2.0, 3.0, 4.0, 6.0]))
    L, W = float(rng.uniform(100, 900)), float(rng.uniform(50, 500))
    feats: list[Feature] = []
    fid = iter(range(1, 1000))

    def add(**kw):
        feats.append(Feature(id=f"F{next(fid):03d}", **kw))

    add(kind=K.outer_profile, axis=_v(0, 0, 1), params={"length": 2 * (L + W)})
    for _ in range(int(rng.integers(0, 12))):
        add(kind=K.through_hole, axis=_v(0, 0, 1), params={"diameter": float(rng.choice([4.5, 6.6, 9.0, 11.0]))},
            location=_v(rng.uniform(10, L - 10), rng.uniform(10, W - 10), 0))
    for _ in range(int(rng.integers(0, 3))):
        add(kind=K.slot, axis=_v(0, 0, 1), params={"length": float(rng.uniform(15, 60)), "width": 6.0, "depth": t},
            location=_v(rng.uniform(20, L - 20), rng.uniform(20, W - 20), 0))
    nb = int(rng.integers(0, 5))
    for i in range(nb):
        add(kind=K.bend, axis=_v(0, 1, 0),
            location=_v(L * (i + 1) / (nb + 1), W / 2.0, t),
            params={"angle": float(rng.choice([90.0, 90.0, 45.0, 135.0])), "radius": t, "length": W},
            tolerance=None)
    hole_vol = sum(math.pi / 4.0 * f.params["diameter"] ** 2 * t for f in feats if f.kind == K.through_hole)
    slot_vol = sum(f.params["length"] * f.params["width"] * t for f in feats if f.kind == K.slot)
    raw_vol = L * W * t
    volume = max(raw_vol - (hole_vol + slot_vol), raw_vol * 0.2)
    removed = raw_vol - volume
    geo = PartGeometry(
        source_file=f"synthetic_sheet_{n}.step",
        bbox=BBox(min=_v(0, 0, 0), max=_v(L, W, t)),
        volume_mm3=volume, surface_area_mm2=2.0 * (L * W + L * t + W * t), face_count=6 + 2 * len(feats),
        is_rotational=False, is_sheet_metal=True, sheet_thickness_mm=t, stock=StockKind.sheet,
        stock_size_mm=(L, W, t), removed_volume_mm3=removed, features=feats)
    return _part(rng, n, "sheet", ["AL6061-T6", "SS304", "A36", "CS1018"]), geo


def _part(rng: np.random.Generator, n: int, family: str, mats: list[str]) -> PartInput:
    return PartInput(part_number=f"SYN-{family[:2].upper()}-{n:04d}", revision="A",
                     material=str(rng.choice(mats)),
                     quantity=int(rng.choice([1, 5, 10, 25, 50, 100, 250])),
                     finish="none", step_path=f"synthetic_{family}_{n}.step")


def random_part(rng: np.random.Generator, n: int = 0) -> tuple[PartInput, PartGeometry]:
    r = rng.random()
    if r < 0.5:
        return prismatic_part(rng, n)
    if r < 0.75:
        return turned_part(rng, n)
    return sheet_part(rng, n)


def synthetic_history(shop: ShopConfig, n_parts: int = 200, seed: int = 0, noise_run: float = 0.08,
                      noise_setup: float = 0.12, run_bias: dict[str, float] | None = None,
                      setup_bias: dict[str, float] | None = None, parts=None,
                      start: str = "2025-01-01") -> list[dict]:
    """History rows for `n_parts` random parts (or the given `(part, geo)` list)."""
    from .draft import operation_features

    part_rng = np.random.default_rng(seed)
    noise_rng = np.random.default_rng(seed ^ 0x5EED)
    rb = {**TRUE_RUN_BIAS, **(run_bias or {})}
    sb = {**TRUE_SETUP_BIAS, **(setup_bias or {})}
    # work-center kind map: outside-processing centres have no internal time and are
    # excluded; every other centre gets a bias (1.0 when not in the hardcoded dicts).
    kinds = {wc.id: wc.kind for wc in shop.work_centers}
    day0 = _dt.date.fromisoformat(start)
    parts = list(parts) if parts is not None else [random_part(part_rng, i) for i in range(n_parts)]
    rows: list[dict] = []
    unknown: set[str] = set()
    for i, (part, geo) in enumerate(parts):
        date = (day0 + _dt.timedelta(days=i)).isoformat()
        for seq, f in operation_features(part, geo, shop).items():
            wc = f["work_center_id"]
            ps, pr = f["physics_setup_min"], f["physics_run_min"]
            if kinds.get(wc) == "outside" or (ps <= 0 and pr <= 0):
                continue  # outside processing / no internal setup or run time
            if wc not in rb:
                unknown.add(wc)
            r_bias = rb.get(wc, 1.0)
            s_bias = sb.get(wc, 1.0)
            actual_setup = ps * s_bias * math.exp(noise_rng.normal(0, noise_setup)) if ps > 0 else 0.0
            actual_run = pr * r_bias * true_effect(f) * math.exp(noise_rng.normal(0, noise_run)) if pr > 0 else 0.0
            rows.append({
                "part_number": part.part_number, "seq": seq, "work_center_id": wc, "date": date,
                "material": part.material, "quantity": part.quantity,
                "features": {k: v for k, v in f.items() if k != "work_center_id"},
                "actual_setup_min": actual_setup,
                "actual_run_min": actual_run,
            })
    if unknown:
        _log.warning(
            "synthetic_history: %d work-center id(s) not in the bias dicts, defaulted to bias 1.0: %s",
            len(unknown), sorted(unknown),
        )
    if not rows:
        _log.warning("synthetic_history: produced 0 history rows for shop %r", shop.name)
    return rows
