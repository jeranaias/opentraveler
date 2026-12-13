"""Default (general) tolerances for dimensions that carry no explicit tolerance.

This is our shop's own general-tolerance class, in the style of a "medium"
general-tolerance standard: the allowed deviation grows with the nominal size.
The steps and values below were chosen for this project; they are not copied
from any standard. A default tolerance is only a proposal: characteristics
that use it are never marked ready until an engineer confirms them.
"""

from __future__ import annotations

import math

# (upper bound of nominal size in mm, +/- deviation in mm)
LINEAR_STEPS: tuple[tuple[float, float], ...] = (
    (6.0, 0.10),
    (30.0, 0.15),
    (120.0, 0.25),
    (400.0, 0.40),
    (1000.0, 0.70),
    (2000.0, 1.10),
    (float("inf"), 1.80),
)

# radii and chamfer sizes
EDGE_STEPS: tuple[tuple[float, float], ...] = (
    (3.0, 0.20),
    (6.0, 0.50),
    (float("inf"), 1.00),
)

# angles: (upper bound of the shorter leg length in mm, +/- degrees)
ANGLE_STEPS: tuple[tuple[float, float], ...] = (
    (10.0, 1.00),
    (50.0, 0.50),
    (120.0, 0.30),
    (400.0, 0.20),
    (float("inf"), 0.10),
)

SHEET_BEND_DEG = 1.0  # formed angles on a press brake (fixed regardless of leg length)
DEFAULT_ANGLE_LEG_MM = 50.0  # nominal shorter-leg fallback when CAD leg length is unavailable


def _validate_step_table(name: str, steps: tuple[tuple[float, float], ...]) -> None:
    """Verify a tolerance table is non-empty, strictly ascending, and ends with +inf."""
    if not steps:
        raise ValueError(f"{name} must not be empty")
    prev = 0.0
    for idx, (upper, dev) in enumerate(steps):
        if not math.isfinite(dev) or dev <= 0.0:
            raise ValueError(f"{name}[{idx}] deviation must be positive and finite: {dev!r}")
        if idx < len(steps) - 1:
            if not math.isfinite(upper) or upper <= prev:
                raise ValueError(f"{name}[{idx}] upper bound must be finite and strictly ascending: {upper!r}")
            prev = upper
        else:
            if not (math.isinf(upper) and upper > 0.0):
                raise ValueError(f"{name} must end with float('inf') upper bound, got {upper!r}")


_validate_step_table("LINEAR_STEPS", LINEAR_STEPS)
_validate_step_table("EDGE_STEPS", EDGE_STEPS)
_validate_step_table("ANGLE_STEPS", ANGLE_STEPS)


def _lookup(steps: tuple[tuple[float, float], ...], x: float) -> float:
    if not math.isfinite(x):
        raise ValueError("non-finite nominal")
    x = abs(x)  # signed coordinates/deltas are abs-normalized before lookup
    for upper, dev in steps:
        if x <= upper:
            return dev
    raise ValueError("step table missing inf terminator")


def linear(nominal: float) -> float:
    """General linear tolerance (+/- mm) for `abs(nominal)`."""
    return _lookup(LINEAR_STEPS, nominal)


def edge(nominal: float) -> float:
    """General radius/chamfer tolerance (+/- mm) for `abs(nominal)`."""
    return _lookup(EDGE_STEPS, nominal)


def angle(leg_mm: float | None, sheet: bool = False) -> float:
    """General angular tolerance (+/- deg).

    Press-brake sheet bends (`sheet=True`) intentionally use fixed `SHEET_BEND_DEG`
    regardless of flange leg length. For machined angles (`sheet=False`), when the
    shorter leg length is unknown (`leg_mm is None`), `DEFAULT_ANGLE_LEG_MM` (50 mm)
    is used explicitly. Non-finite `leg_mm` always raises ValueError.
    """
    if leg_mm is not None and not math.isfinite(leg_mm):
        raise ValueError("non-finite nominal")
    if sheet:
        return SHEET_BEND_DEG
    return _lookup(ANGLE_STEPS, leg_mm if leg_mm is not None else DEFAULT_ANGLE_LEG_MM)


# ---------------------------------------------------------------- design values
# One rounding source for every model-measured size, shared by the inspection plan and the
# drawing: a value within SNAP_MM of a 0.5 mm step is that step (22.99 -> 23, 120.495 ->
# 120.5); anything else keeps NOMINAL_DP decimals. Internal storage is always mm; inch
# exports convert limits once at presentation boundaries (mfgr.exports.units) rather than
# double-rounding through intermediate inch steps.
SNAP_MM = 0.01
SNAP_STEP = 0.5
NOMINAL_DP = 2

SNAP_IN = 0.001
SNAP_STEP_IN = 0.0625
NOMINAL_DP_IN = 4


def _unit_snap_params(unit: str) -> tuple[float, float, int]:
    u = (unit or "mm").strip().lower()
    if u in ("mm", "millimeter", "millimeters"):
        return SNAP_MM, SNAP_STEP, NOMINAL_DP
    if u in ("in", "inch", "inches"):
        return SNAP_IN, SNAP_STEP_IN, NOMINAL_DP_IN
    raise ValueError(f"unsupported design-value unit: {unit!r}")


def snap(v: float, unit: str = "mm") -> float:
    """Snap `v` onto the grid step for `unit` ('mm' or 'in') when within tolerance."""
    if not math.isfinite(v):
        raise ValueError("non-finite nominal")
    tol, step, _ = _unit_snap_params(unit)
    s = round(v / step) * step
    return s if abs(v - s) <= tol + 1e-12 else v


def design_value(v: float, unit: str = "mm") -> float:
    """The nominal a model size is drafted at (plan and drawing alike)."""
    _, _, dp = _unit_snap_params(unit)
    return round(snap(float(v), unit=unit), dp)


def restate(description: str, old: float | None, new: float) -> str:
    """The description's number re-written at the final nominal (the plan drafts the text
    from the raw model value, then snaps the nominal).

    Binds only via an explicit ``{nominal}`` placeholder; never guesses by
    numeric proximity in free text.
    """
    if old is None or abs(old - new) < 1e-12:
        return description
    if "{nominal}" not in description:
        return description
    return description.replace("{nominal}", f"{new:.{NOMINAL_DP}f}")
