"""Number and tolerance formatting (ASME metric style: no trailing zeros).

The general-tolerance block printed on the sheet is the same table the
inspection plan uses for its default tolerances (mfgr.inspection.tolerances),
so a dimension shows an explicit tolerance exactly when its characteristic's
tolerance differs from what the block already says.
"""

from __future__ import annotations

try:  # the shop's general-tolerance class, shared with the inspection plan
    from mfgr.inspection import tolerances as _shop

    LINEAR_STEPS = tuple(_shop.LINEAR_STEPS)
    EDGE_STEPS = tuple(_shop.EDGE_STEPS)
    BEND_DEG = float(_shop.SHEET_BEND_DEG)
    ANGLE_STEPS = tuple(_shop.ANGLE_STEPS)
except Exception:  # pragma: no cover - inspection module absent
    LINEAR_STEPS = ((6.0, 0.10), (30.0, 0.15), (120.0, 0.25), (400.0, 0.40), (1000.0, 0.70), (2000.0, 1.10),
                    (float("inf"), 1.80))
    EDGE_STEPS = ((3.0, 0.20), (6.0, 0.50), (float("inf"), 1.00))
    BEND_DEG = 1.0
    ANGLE_STEPS = ((10.0, 1.0), (50.0, 0.5), (120.0, 0.3), (400.0, 0.2), (float("inf"), 0.1))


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
    return [
        "UNLESS OTHERWISE SPECIFIED, TOLERANCES:",
        "  LINEAR " + _steps_text(LINEAR_STEPS[:4]) + ",",
        "    " + _steps_text(LINEAR_STEPS[4:], LINEAR_STEPS[3][0]) + ".",
        "  RADII AND CHAMFERS " + _steps_text(EDGE_STEPS) + ".",
        # machined angles by the shorter leg (the plan's own table), formed angles flat
        "  ANGLES, SHORTER LEG " + _steps_text(ANGLE_STEPS).replace(", ", "°, ") + "°. FORMED ANGLES ±"
        + num(BEND_DEG) + "°.",
    ]


GENERAL_TOL_NAME = "SEE NOTE 2"
