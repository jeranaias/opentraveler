"""Routing: rules-based operation selection, physics/standard-data times,
calibration against shop history, and per-line confidence.

Entry points:
    draft_routing(part, geo, shop, history=None) -> Routing
    demo_shop() -> ShopConfig
    operation_features(part, geo, shop) -> {seq: features}   # store with released ops
    synthetic_history(shop, ...) -> history rows   # for tests / demos
"""

from mfgr.model import PartInput, PartGeometry, ShopConfig, Routing
from .draft import draft_routing, operation_features
from .shop import demo_shop
from .synthetic import synthetic_history


def validate_history_row(row):
    """Validate a calibration history row and return a list of error strings.

    An empty list means the row is well-formed.  Required keys:
    ``work_center_id``, ``features`` (dict with ``physics_setup_min`` and
    ``physics_run_min``), ``actual_setup_min``, ``actual_run_min``.
    """
    errors: list[str] = []
    if not isinstance(row, dict):
        return [f"expected a dict, got {type(row).__name__}"]
    if "work_center_id" not in row:
        errors.append("missing required key: work_center_id")
    feats = row.get("features")
    if not isinstance(feats, dict):
        errors.append("missing or non-dict 'features'")
    else:
        for fk in ("physics_setup_min", "physics_run_min"):
            if fk not in feats:
                errors.append(f"missing required key in features: {fk}")
    for ak in ("actual_setup_min", "actual_run_min"):
        if ak not in row:
            errors.append(f"missing required key: {ak}")
        else:
            v = row[ak]
            if v is None or not isinstance(v, (int, float)):
                errors.append(f"{ak} must be numeric, got {type(v).__name__}: {v!r}")
    return errors


_LAZY_ATTRS = {
    "Calibrator": ".calibration",
}


def __getattr__(name):
    if name in _LAZY_ATTRS:
        import importlib
        mod = importlib.import_module(_LAZY_ATTRS[name], package=__name__)
        return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "Calibrator",
    "PartInput",
    "PartGeometry",
    "ShopConfig",
    "Routing",
    "draft_routing",
    "operation_features",
    "demo_shop",
    "synthetic_history",
    "validate_history_row",
]
