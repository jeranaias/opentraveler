"""Calibration of physics times against shop actuals.

History row format (one row per executed operation):

    {
      "part_number": "P-1001",           # optional
      "work_center_id": "VMC-01",
      "date": "2026-03-04",              # optional; rows are time-ordered if present
      "features": {...},                 # the op feature dict from `operation_features`
                                          # (must include physics_setup_min, physics_run_min)
      "actual_setup_min": 41.0,
      "actual_run_min": 7.9,             # per part
    }

Three independent estimates per operation and target (setup / run):
  * physics_cal - physics x the work center's median actual/physics ratio
  * model       - gradient boosting on log(actual/physics) over the op features,
                  with split-conformal P10-P90 (MAPIE when available)
  * nearest     - ratio of the most similar past ops at the same work center
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import math
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

MIN_ROWS_MODEL = 40  # rows overall before the boosted model is fitted
MIN_ROWS_WC = 8  # rows at a work center before it counts as "has history"
CONFIDENCE_LEVEL = 0.80  # P10-P90
NEAREST_K = 3

# numeric features the model uses (missing -> NaN, which the model handles)
FEATURE_KEYS = (
    "physics_setup_min", "physics_run_min", "n_features", "n_holes", "n_threads", "n_pockets", "n_tools",
    "removed_cm3", "cut_length_mm", "n_bends", "edge_length_mm", "n_checks", "bbox_max", "bbox_mid", "bbox_min",
    "mass_kg", "machinability", "quantity", "part_features", "tightest_half_band",
)
TARGETS = ("setup", "run")


def _feats(row: dict) -> dict:
    return row.get("features") if isinstance(row.get("features"), dict) else row


def _vec(f: dict) -> list[float]:
    out = []
    for k in FEATURE_KEYS:
        v = f.get(k)
        try:
            out.append(float(v) if v is not None else math.nan)
        except (TypeError, ValueError):
            out.append(math.nan)
    return out


@dataclass
class Estimate:
    physics: float
    n_wc_rows: int = 0
    physics_cal: float | None = None
    wc_ratio: float | None = None
    model: float | None = None
    p10: float | None = None
    p90: float | None = None
    nearest: float | None = None
    nearest_dist: float | None = None
    notes: list[str] = field(default_factory=list)


def _norm_wc(wc: str) -> str:
    return str(wc).strip().upper()


def _parse_date(raw: Any) -> float | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    dt: _dt.datetime | None = None
    try:
        dt = _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d-%b-%Y"):
            try:
                dt = _dt.datetime.strptime(s, fmt)
                break
            except ValueError:
                dt = None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_dt.timezone.utc)
    return dt.timestamp()


def _safe_physics(val: Any) -> float:
    if val is None or isinstance(val, bool):
        return 0.0
    try:
        f = float(val)
    except (TypeError, ValueError):
        return 0.0
    return f if math.isfinite(f) else 0.0


class _Target:
    """Model for one target (setup or run)."""

    def __init__(self, name: str):
        self.name = name
        self.wc_rows: dict[str, list[tuple[list[float], float, float]]] = {}  # wc -> (x, physics, actual)
        self.wc_aliases: dict[str, str] = {}  # normalized wc -> canonical wc key
        self.model = None
        self.q_log: float | None = None  # conformal half-width in log space
        self.wc_index: list[str] = []
        self.conformal_impl = "none"
        self.ordering_mode = "random"
        self.mapie = None
        self._alpha = 1.0 - CONFIDENCE_LEVEL
        self.wc_scaler: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        self.wc_X: dict[str, np.ndarray] = {}
        self.wc_sd: dict[str, np.ndarray] = {}
        self.wc_log_ratios: dict[str, np.ndarray] = {}
        self.wc_ratio: dict[str, float] = {}

    # -- fitting --------------------------------------------------------
    def fit(self, rows: list[dict], seed: int = 0) -> None:
        data: list[tuple[str, list[float], float, float, float | None, int]] = []
        bad_dates = False
        for idx_row, r in enumerate(rows):
            if not isinstance(r, dict):
                log.warning("calibration %s: skipping non-dict history row %s", self.name, idx_row)
                continue
            f = _feats(r)
            if not isinstance(f, dict):
                log.warning("calibration %s: skipping malformed history row %s", self.name, r.get("part_number", idx_row))
                continue
            phys = f.get(f"physics_{self.name}_min")
            act = r.get(f"actual_{self.name}_min")
            raw_wc = r.get("work_center_id")
            if raw_wc is None or phys is None or act is None:
                continue
            wc = str(raw_wc).strip()
            if not wc:
                continue
            try:
                phys, act = float(phys), float(act)
            except (TypeError, ValueError):
                row_id = r.get("id") or r.get("part_number") or idx_row
                log.warning(
                    "calibration %s: skipping history row %s (%s) with non-numeric times (%r, %r)",
                    self.name, row_id, wc, phys, act,
                )
                continue
            if not (phys > 0 and act > 0 and math.isfinite(phys) and math.isfinite(act)):
                continue
            raw_date = r.get("date")
            ts = _parse_date(raw_date)
            if raw_date not in (None, "") and ts is None:
                bad_dates = True
            canon_wc = self.wc_aliases.setdefault(_norm_wc(wc), wc)
            data.append((canon_wc, _vec(f), phys, act, ts, idx_row))
        if not data:
            return
        # Time-order only when every row carries a parseable timestamp; otherwise fall back to seeded permutation.
        time_ordered = all(d[4] is not None for d in data)
        if time_ordered:
            data.sort(key=lambda d: (float(d[4]), d[5]))  # type: ignore[arg-type]
            self.ordering_mode = "time"
        else:
            if bad_dates or any(d[4] is not None for d in data):
                log.warning("calibration %s: mixed or unparseable dates; falling back to seeded permutation", self.name)
            self.ordering_mode = "random"
        for wc, x, p, a, _, _ in data:
            self.wc_rows.setdefault(wc, []).append((x, p, a))
        for wc, rs in self.wc_rows.items():
            self.wc_ratio[wc] = float(np.median([a / p for _, p, a in rs]))
            X_wc = np.log1p(np.abs(np.nan_to_num(np.array([x for x, _, _ in rs], dtype=float), nan=0.0)))
            sd = X_wc.std(axis=0)
            sd[sd < 1e-9] = 1.0
            self.wc_X[wc] = X_wc
            self.wc_sd[wc] = sd
            self.wc_scaler[wc] = (X_wc.mean(axis=0), sd)
            self.wc_log_ratios[wc] = np.log(np.array([a / p for _, p, a in rs], dtype=float))
        self.wc_index = sorted(self.wc_rows)
        if len(data) < MIN_ROWS_MODEL:
            return
        X = np.array([self._design(wc, x) for wc, x, _, _, _, _ in data])
        y = np.log(np.array([a / p for _, _, p, a, _, _ in data]))
        if time_ordered:
            idx = np.arange(len(data))
        else:
            idx = np.random.default_rng(seed).permutation(len(data))
        n_cal = max(int(round(len(data) * 0.25)), 10)
        tr, cal = idx[:-n_cal], idx[-n_cal:]
        from sklearn.ensemble import HistGradientBoostingRegressor

        est = HistGradientBoostingRegressor(max_iter=300, learning_rate=0.05, max_leaf_nodes=15,
                                            min_samples_leaf=5, l2_regularization=1.0, random_state=seed)
        X_tr = X[tr]
        all_nan = np.isnan(X_tr).all(axis=0)
        if all_nan.any():
            # sklearn HistGradientBoostingRegressor raises ValueError on 100%-NaN columns.
            X_tr = X_tr.copy()
            X_tr[:, all_nan] = 0.0
        est.fit(X_tr, y[tr])
        self.model = est
        self._conformalize(est, X[cal], y[cal])

    def _conformalize(self, est, Xc: np.ndarray, yc: np.ndarray) -> None:
        alpha = self._alpha
        # Always compute split-conformal half-width as fallback in case MAPIE predict fails.
        res = np.sort(np.abs(yc - est.predict(Xc)))
        n = len(res)
        k = min(int(math.ceil((n + 1) * (1 - alpha))), n)
        self.q_log = float(res[k - 1])
        try:  # MAPIE >= 1.0
            from mapie.regression import SplitConformalRegressor  # type: ignore

            m = SplitConformalRegressor(estimator=est, confidence_level=CONFIDENCE_LEVEL, prefit=True)
            m.conformalize(Xc, yc)
            self.mapie, self.conformal_impl = m, "mapie>=1"
            return
        except ImportError:
            log.debug("MAPIE >= 1.0 not installed: trying MAPIE 0.x")
        except (TypeError, ValueError, AttributeError) as exc:  # an API the installed MAPIE does not have
            log.warning("MAPIE >= 1.0 conformalisation failed (%s: %s): trying MAPIE 0.x", type(exc).__name__, exc)
        try:  # MAPIE 0.x
            from mapie.regression import MapieRegressor  # type: ignore

            m = MapieRegressor(estimator=est, cv="prefit", method="base")
            m.fit(Xc, yc)
            self.mapie, self.conformal_impl = m, "mapie<1"
            return
        except ImportError:
            log.debug("MAPIE 0.x not installed: plain split conformal")
        except (TypeError, ValueError, AttributeError) as exc:
            log.warning("MAPIE 0.x conformalisation failed (%s: %s): plain split conformal", type(exc).__name__, exc)
        self.conformal_impl = "split"

    def _design(self, wc: str, x: list[float]) -> list[float]:
        onehot = [1.0 if wc == w else 0.0 for w in self.wc_index]
        return onehot + x

    # -- predicting -----------------------------------------------------
    def estimate(self, wc: str, feats: dict, physics: float) -> Estimate:
        canon_wc = self.wc_aliases.get(_norm_wc(wc), wc)
        rs = self.wc_rows.get(canon_wc, [])
        e = Estimate(physics=physics, n_wc_rows=len(rs))
        if isinstance(physics, bool) or not (math.isfinite(physics) and physics > 0):
            e.notes.append("calibration skipped: non-positive or non-finite physics time")
            return e
        if not rs:
            e.notes.append(f"calibration skipped: work center {wc!r} not in shop history")
            return e
        if len(rs) < MIN_ROWS_WC:
            e.notes.append(f"calibration skipped: only {len(rs)} history rows for {canon_wc!r} (need {MIN_ROWS_WC})")
            return e
        e.notes.append(f"ordering={self.ordering_mode}")
        e.wc_ratio = self.wc_ratio[canon_wc]
        e.physics_cal = physics * e.wc_ratio
        # nearest neighbours at this work center (using fit-time cached X_wc, sd, and log ratios)
        X_wc = self.wc_X[canon_wc]
        sd = self.wc_sd[canon_wc]
        q = np.log1p(np.abs(np.nan_to_num(np.array(_vec(feats), dtype=float), nan=0.0)))
        d = np.sqrt((((X_wc - q) / sd) ** 2).mean(axis=1))
        order = np.argsort(d)[:NEAREST_K]
        w = 1.0 / (d[order] + 0.05)
        log_ratios = self.wc_log_ratios[canon_wc][order]
        e.nearest = physics * float(np.exp(np.sum(w * log_ratios) / np.sum(w)))
        e.nearest_dist = float(d[order[0]])
        if self.model is not None and canon_wc in self.wc_index:
            X = np.array([self._design(canon_wc, _vec(feats))])
            mid = lo = hi = math.nan
            used_fallback = False
            if self.mapie is not None:
                try:
                    if self.conformal_impl == "mapie>=1":
                        pred, pis = self.mapie.predict_interval(X)
                    else:
                        pred, pis = self.mapie.predict(X, alpha=self._alpha)
                    pred_flat = np.ravel(pred)
                    pis_flat = np.ravel(pis)
                    if pred_flat.size < 1 or pis_flat.size < 2:
                        raise ValueError(f"unexpected MAPIE output shapes {pred_flat.shape}, {pis_flat.shape}")
                    mid = float(pred_flat[0])
                    lo, hi = float(pis_flat[0]), float(pis_flat[1])
                    if not (math.isfinite(mid) and math.isfinite(lo) and math.isfinite(hi)) or lo > hi:
                        raise ValueError(f"invalid MAPIE interval ({lo}, {mid}, {hi})")
                except Exception as exc:  # noqa: BLE001 - fall back to split-conformal bounds
                    log.warning("MAPIE predict failed (%s: %s); falling back to split conformal", type(exc).__name__, exc)
                    e.notes.append("mapie predict failed; split-conformal fallback used")
                    used_fallback = True
            if self.mapie is None or used_fallback:
                mid = float(self.model.predict(X)[0])
                q_log = self.q_log or 0.0
                lo, hi = mid - q_log, mid + q_log
            e.model = physics * math.exp(mid)
            e.p10 = physics * math.exp(lo)
            e.p90 = physics * math.exp(hi)
        return e


class Calibrator:
    """Fitted once on a history; reused for every operation of every draft."""

    def __init__(self, rows: list[dict] | None, seed: int = 0):
        self.rows = list(rows or [])
        self.targets = {t: _Target(t) for t in TARGETS}
        for t in self.targets.values():
            t.fit(self.rows, seed=seed)

    @property
    def conformal_impl(self) -> str:
        return self.targets["run"].conformal_impl

    def estimate(self, wc: str, feats: dict) -> dict[str, Estimate]:
        return {
            name: t.estimate(wc, feats, _safe_physics(feats.get(f"physics_{name}_min")))
            for name, t in self.targets.items()
        }


_CAL_CACHE_MAXSIZE = 8
_CAL_CACHE_LOCK = threading.Lock()
_CAL_CACHE: OrderedDict[str, Calibrator] = OrderedDict()


def as_calibrator(history) -> Calibrator | None:
    if history is None:
        return None
    if isinstance(history, Calibrator):
        return history
    rows = list(history)
    try:
        key = hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    except (TypeError, ValueError):
        return Calibrator(rows)
    with _CAL_CACHE_LOCK:
        cached = _CAL_CACHE.get(key)
        if cached is not None:
            _CAL_CACHE.move_to_end(key)
            return cached
    cal = Calibrator(rows)
    with _CAL_CACHE_LOCK:
        _CAL_CACHE[key] = cal
        _CAL_CACHE.move_to_end(key)
        while len(_CAL_CACHE) > _CAL_CACHE_MAXSIZE:
            _CAL_CACHE.popitem(last=False)
    return cal


def mape(pred: list[float], actual: list[float]) -> float:
    p, a = np.asarray(pred, float), np.asarray(actual, float)
    return float(np.mean(np.abs(p - a) / a))
