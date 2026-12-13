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

import logging
import math
from dataclasses import dataclass, field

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


class _Target:
    """Model for one target (setup or run)."""

    def __init__(self, name: str):
        self.name = name
        self.wc_rows: dict[str, list[tuple[list[float], float, float]]] = {}  # wc -> (x, physics, actual)
        self.model = None
        self.q_log: float | None = None  # conformal half-width in log space
        self.wc_index: list[str] = []
        self.conformal_impl = "none"
        self.mapie = None
        self._alpha = 1.0 - CONFIDENCE_LEVEL
        self.wc_scaler: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        self.wc_ratio: dict[str, float] = {}

    # -- fitting --------------------------------------------------------
    def fit(self, rows: list[dict], seed: int = 0) -> None:
        data = []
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
            wc = r.get("work_center_id")
            if wc is None or phys is None or act is None:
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
            data.append((str(wc), _vec(f), phys, act, str(r.get("date") or "")))
        if not data:
            return
        # time order if dates are present (train on older, conformalize on newer)
        if any(d[4] for d in data):
            data.sort(key=lambda d: d[4])
        for wc, x, p, a, _ in data:
            self.wc_rows.setdefault(wc, []).append((x, p, a))
        for wc, rs in self.wc_rows.items():
            self.wc_ratio[wc] = float(np.median([a / p for _, p, a in rs]))
            X = np.log1p(np.abs(np.nan_to_num(np.array([x for x, _, _ in rs], dtype=float), nan=0.0)))
            mu, sd = X.mean(axis=0), X.std(axis=0)
            sd[sd < 1e-9] = 1.0
            self.wc_scaler[wc] = (mu, sd)
        self.wc_index = sorted(self.wc_rows)
        if len(data) < MIN_ROWS_MODEL:
            return
        X = np.array([self._design(wc, x) for wc, x, _, _, _ in data])
        y = np.log(np.array([a / p for _, _, p, a, _ in data]))
        if any(d[4] for d in data):
            idx = np.arange(len(data))
        else:
            idx = np.random.default_rng(seed).permutation(len(data))
        n_cal = max(int(round(len(data) * 0.25)), 10)
        tr, cal = idx[:-n_cal], idx[-n_cal:]
        from sklearn.ensemble import HistGradientBoostingRegressor

        est = HistGradientBoostingRegressor(max_iter=300, learning_rate=0.05, max_leaf_nodes=15,
                                            min_samples_leaf=5, l2_regularization=1.0, random_state=seed)
        est.fit(X[tr], y[tr])
        self.model = est
        self._conformalize(est, X[cal], y[cal])

    def _conformalize(self, est, Xc: np.ndarray, yc: np.ndarray) -> None:
        alpha = self._alpha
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
        # plain split conformal (same math MAPIE uses for prefit/base)
        res = np.sort(np.abs(yc - est.predict(Xc)))
        n = len(res)
        k = min(int(math.ceil((n + 1) * (1 - alpha))), n)
        self.q_log = float(res[k - 1])
        self.conformal_impl = "split"

    def _design(self, wc: str, x: list[float]) -> list[float]:
        onehot = [1.0 if wc == w else 0.0 for w in self.wc_index]
        return onehot + x

    # -- predicting -----------------------------------------------------
    def estimate(self, wc: str, feats: dict, physics: float) -> Estimate:
        e = Estimate(physics=physics)
        rs = self.wc_rows.get(wc, [])
        e.n_wc_rows = len(rs)
        if physics <= 0:
            return e
        if rs:
            e.wc_ratio = self.wc_ratio[wc]
            e.physics_cal = physics * e.wc_ratio
            # nearest neighbours at this work center (ratio transfer)
            mu, sd = self.wc_scaler[wc]
            X = np.log1p(np.abs(np.nan_to_num(np.array([x for x, _, _ in rs], dtype=float), nan=0.0)))
            q = np.log1p(np.abs(np.nan_to_num(np.array(_vec(feats), dtype=float), nan=0.0)))
            d = np.sqrt((((X - q) / sd) ** 2).mean(axis=1))
            order = np.argsort(d)[:NEAREST_K]
            w = 1.0 / (d[order] + 0.05)
            ratios = np.array([rs[i][2] / rs[i][1] for i in order])
            e.nearest = physics * float(np.exp(np.sum(w * np.log(ratios)) / np.sum(w)))
            e.nearest_dist = float(d[order[0]])
        if self.model is not None and wc in self.wc_index:
            X = np.array([self._design(wc, _vec(feats))])
            if self.mapie is not None and self.conformal_impl == "mapie>=1":
                pred, pis = self.mapie.predict_interval(X)
                lo, hi = float(np.ravel(pis)[0]), float(np.ravel(pis)[1])
                mid = float(np.ravel(pred)[0])
            elif self.mapie is not None:
                pred, pis = self.mapie.predict(X, alpha=self._alpha)
                lo, hi = float(np.ravel(pis)[0]), float(np.ravel(pis)[1])
                mid = float(np.ravel(pred)[0])
            else:
                mid = float(self.model.predict(X)[0])
                lo, hi = mid - (self.q_log or 0.0), mid + (self.q_log or 0.0)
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
            name: t.estimate(wc, feats, float(feats.get(f"physics_{name}_min") or 0.0))
            for name, t in self.targets.items()
        }


def as_calibrator(history) -> Calibrator | None:
    if history is None:
        return None
    if isinstance(history, Calibrator):
        return history
    return Calibrator(history)


def mape(pred: list[float], actual: list[float]) -> float:
    p, a = np.asarray(pred, float), np.asarray(actual, float)
    return float(np.mean(np.abs(p - a) / a))
