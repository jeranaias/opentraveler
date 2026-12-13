"""Number and tolerance formatting (ASME metric style: no trailing zeros).

The general-tolerance block printed on the sheet is the same table the
inspection plan uses for its default tolerances (mfgr.inspection.tolerances),
so a dimension shows an explicit tolerance exactly when its characteristic's
tolerance differs from what the block already says.
"""

from __future__ import annotations

import logging
import math

_log = logging.getLogger(__name__)


def _validate_steps(module: object, attr: str) -> tuple[tuple[float, float], ...]:
    """Validate a monotonically increasing (limit, tolerance) table attribute."""
    if not hasattr(module, attr):
        _log.warning("mfgr.inspection.tolerances missing required table %s", attr)
        raise AttributeError(f"mfgr.inspection.tolerances missing required attribute {attr!r}")
    raw = getattr(module, attr)
    if isinstance(raw, (str, bytes)) or not hasattr(raw, "__iter__"):
        _log.warning("mfgr.inspection.tolerances.%s is not a valid step sequence: %r", attr, raw)
        raise TypeError(f"{attr} must be a sequence of (limit, tol) pairs")
    steps: list[tuple[float, float]] = []
    prev_limit = 0.0
    for row in raw:
        if not isinstance(row, (tuple, list)) or len(row) != 2:
            _log.warning("mfgr.inspection.tolerances.%s has malformed row: %r", attr, row)
            raise ValueError(f"{attr} rows must be 2-tuples of numbers")
        lim, tol = row
        if isinstance(lim, bool) or isinstance(tol, bool) or not isinstance(lim, (int, float)) or not isinstance(tol, (int, float)):
            _log.warning("mfgr.inspection.tolerances.%s has non-numeric entry: %r", attr, row)
            raise ValueError(f"{attr} entries must be numeric")
        lim_f, tol_f = float(lim), float(tol)
        if math.isnan(lim_f) or not math.isfinite(tol_f) or lim_f <= prev_limit or tol_f <= 0.0:
            _log.warning("mfgr.inspection.tolerances.%s has invalid step (%r, %r)", attr, lim, tol)
            raise ValueError(f"{attr} step limits must strictly increase and tolerances must be positive")
        prev_limit = lim_f
        steps.append((lim_f, tol_f))
    if not steps:
        _log.warning("mfgr.inspection.tolerances.%s is empty", attr)
        raise ValueError(f"{attr} must not be empty")
    return tuple(steps)


def _validate_bend_deg(module: object) -> float:
    """Validate the positive finite SHEET_BEND_DEG tolerance constant."""
    if not hasattr(module, "SHEET_BEND_DEG"):
        _log.warning("mfgr.inspection.tolerances missing required constant SHEET_BEND_DEG")
        raise AttributeError("mfgr.inspection.tolerances missing required attribute 'SHEET_BEND_DEG'")
    raw = module.SHEET_BEND_DEG
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        _log.warning("mfgr.inspection.tolerances.SHEET_BEND_DEG is non-numeric: %r", raw)
        raise TypeError("SHEET_BEND_DEG must be numeric")
    val = float(raw)
    if not math.isfinite(val) or val <= 0.0:
        _log.warning("mfgr.inspection.tolerances.SHEET_BEND_DEG must be positive and finite: %r", raw)
        raise ValueError("SHEET_BEND_DEG must be positive and finite")
    return val


try:  # the shop's general-tolerance class, shared with the inspection plan
    from mfgr.inspection import tolerances as _shop
except ModuleNotFoundError as exc:  # pragma: no cover - inspection module absent
    if exc.name not in (None, "mfgr", "mfgr.inspection", "mfgr.inspection.tolerances"):
        raise
    _log.warning("mfgr.inspection.tolerances not installed (%s); using built-in ISO 2768-m defaults", exc)
    LINEAR_STEPS = ((6.0, 0.10), (30.0, 0.15), (120.0, 0.25), (400.0, 0.40), (1000.0, 0.70), (2000.0, 1.10),
                    (float("inf"), 1.80))
    EDGE_STEPS = ((3.0, 0.20), (6.0, 0.50), (float("inf"), 1.00))
    BEND_DEG = 1.0
    ANGLE_STEPS = ((10.0, 1.0), (50.0, 0.5), (120.0, 0.3), (400.0, 0.2), (float("inf"), 0.1))
else:
    LINEAR_STEPS = _validate_steps(_shop, "LINEAR_STEPS")
    EDGE_STEPS = _validate_steps(_shop, "EDGE_STEPS")
    BEND_DEG = _validate_bend_deg(_shop)
    ANGLE_STEPS = _validate_steps(_shop, "ANGLE_STEPS")


def _lookup(steps, x: float) -> float:
    for upper, dev in steps:
        if abs(x) <= upper:
            return dev
    return steps[-1][1]


def general_tol(nominal: float, unit: str, kind: str = "linear") -> float | None:
    """+/- the general block gives this value, or None if it does not cover it."""
    if unit == "deg":
        return BEND_DEG if kind == "bend" else None
    if kind == "edge":
        return _lookup(EDGE_STEPS, nominal)
    return _lookup(LINEAR_STEPS, nominal)


def num(v: float) -> str:
    if not math.isfinite(v):
        raise ValueError(f"non-finite numeric value: {v!r}")
    if abs(v) < 1e-12:
        return "0"
    if abs(v) < 0.0005:
        s = f"{v:.6f}".rstrip("0").rstrip(".")
        if s in ("-0", ""):
            s = f"{v:.6g}"
        return "0" if s in ("-0", "") else s
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def tol_suffix(nominal: float, plus: float, minus: float, unit: str, kind: str = "linear") -> str:
    """'' when the general tolerance applies exactly, else the explicit tolerance."""
    g = None if kind == "explicit" else general_tol(nominal, unit, kind)
    if g is not None and abs(plus - g) < 1e-9 and abs(minus - g) < 1e-9:
        return ""
    deg = "°" if unit == "deg" else ""
    if abs(plus - minus) < 1e-9:
        return f" ±{num(plus)}{deg}"
    p = "0" if abs(plus) < 1e-12 else f"+{num(plus)}"
    m = "0" if abs(minus) < 1e-12 else f"-{num(minus)}"
    return f" {p}/{m}{deg}"


def value_text(nominal: float, unit: str) -> str:
    return num(nominal) + ("°" if unit == "deg" else "")


def _steps_text(steps, lo: float = 0.0) -> str:
    parts = []
    for upper, dev in steps:
        if upper == float("inf"):
            parts.append(f">{num(lo)} ±{num(dev)}")
        else:
            parts.append(f"{num(lo)}-{num(upper)} ±{num(dev)}")
        lo = upper
    return ", ".join(parts)


def general_block_lines() -> list[str]:
    """The general-tolerance note, in our own words."""
    if len(LINEAR_STEPS) <= 4:
        linear_lines = ["  LINEAR " + _steps_text(LINEAR_STEPS) + "."]
    else:
        linear_lines = [
            "  LINEAR " + _steps_text(LINEAR_STEPS[:4]) + ",",
            "    " + _steps_text(LINEAR_STEPS[4:], LINEAR_STEPS[3][0]) + ".",
        ]
    return [
        "UNLESS OTHERWISE SPECIFIED, TOLERANCES:",
        *linear_lines,
        "  RADII AND CHAMFERS " + _steps_text(EDGE_STEPS) + ".",
        # machined angles by the shorter leg (the plan's own table), formed angles flat
        "  ANGLES, SHORTER LEG " + _steps_text(ANGLE_STEPS).replace(", ", "°, ") + "°. FORMED ANGLES ±"
        + num(BEND_DEG) + "°.",
    ]


GENERAL_TOL_NAME = "SEE NOTE 2"
