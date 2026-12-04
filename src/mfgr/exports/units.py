"""Display units for exports: millimetres (the model's unit) or inches.

The model is millimetres everywhere. Exports may show inches for shops that
work in inches. Conversion rules:

* 1 in = 25.4 mm exactly.
* Limits, not +/- values, are converted. The upper limit is rounded DOWN and the
  lower limit rounded UP at the display precision, so a converted tolerance
  zone is never wider than the original. A part accepted on the inch figures
  is therefore always inside the millimetre requirement.
* Precision: 4 decimals in inches (0.0001 in = 2.5 um), 3 in millimetres.
  A zone that rounding would close (upper < lower) is reported as an error,
  never silently printed.
* Angles (unit "deg") are not converted.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from mfgr.model import Characteristic

Units = Literal["mm", "in"]
MM_PER_IN = 25.4
DECIMALS = {"mm": 3, "in": 4, "deg": 2, "kg": 4, "ea": 0}


class UnitsError(ValueError):
    """A requirement cannot be shown in the requested units without loosening it."""


@dataclass(frozen=True)
class Requirement:
    """A characteristic's requirement in display units."""

    unit: str  # "mm", "in" or "deg"
    nominal: float
    upper: float  # upper limit
    lower: float  # lower limit
    plus: float  # upper - nominal (>= 0 unless the zone sits off nominal)
    minus: float  # nominal - lower
    decimals: int
    attribute: bool = False  # go/no-go (thread): no variable limits

    def fmt(self, v: float) -> str:
        return f"{v:.{self.decimals}f}"

    def text(self) -> str:
        """``30.000 +0.021/-0.000 mm`` or ``30.000 +/-0.150 mm``."""
        if self.attribute:
            return "GO / NO-GO"
        u = "°" if self.unit == "deg" else f" {self.unit}"
        if abs(self.plus - self.minus) < 10 ** -(self.decimals + 1):
            return f"{self.fmt(self.nominal)} ±{self.fmt(self.plus)}{u}"
        return f"{self.fmt(self.nominal)} +{self.fmt(self.plus)}/-{self.fmt(self.minus)}{u}"

    def limits_text(self) -> str:
        if self.attribute:
            return "GO / NO-GO"
        u = "°" if self.unit == "deg" else f" {self.unit}"
        return f"{self.fmt(self.lower)} - {self.fmt(self.upper)}{u}"


def _floor(v: float, d: int) -> float:
    f = 10 ** d
    return math.floor(v * f + 1e-9) / f


def _ceil(v: float, d: int) -> float:
    f = 10 ** d
    return math.ceil(v * f - 1e-9) / f


def is_attribute(c: Characteristic) -> bool:
    """A pass/fail check: a thread gauge, or a count / visual check with no tolerance (unit "ea")."""
    if c.unit == "ea" and c.plus == 0 and c.minus == 0:
        return True
    return c.gauge == "thread gauge" or (c.plus == 0 and c.minus == 0 and "thread" in c.description.lower())


def requirement(c: Characteristic, units: Units = "mm") -> Requirement:
    if is_attribute(c):
        unit = c.unit if c.unit in ("deg", "kg", "ea") else units
        k = 1.0 if unit in ("mm", "deg", "kg", "ea") else 1 / MM_PER_IN
        d = DECIMALS[unit]
        n = round(c.nominal * k, d)
        return Requirement(unit, n, n, n, 0.0, 0.0, d, attribute=True)
    if c.unit in ("kg", "ea"):  # mass and counts are never converted to inches
        d = DECIMALS[c.unit]
        return Requirement(c.unit, round(c.nominal, d), round(c.nominal + c.plus, d), round(c.nominal - c.minus, d),
                           round(c.plus, d), round(c.minus, d), d)
    if c.unit == "deg":
        d = DECIMALS["deg"]
        return Requirement("deg", round(c.nominal, d), round(c.nominal + c.plus, d), round(c.nominal - c.minus, d),
                           round(c.plus, d), round(c.minus, d), d)
    if units == "mm":
        d = DECIMALS["mm"]
        up, lo = c.nominal + c.plus, c.nominal - c.minus
        return Requirement("mm", round(c.nominal, d), _floor(up, d), _ceil(lo, d),
                           round(c.plus, d), round(c.minus, d), d)
    d = DECIMALS["in"]
    up_in, lo_in = (c.nominal + c.plus) / MM_PER_IN, (c.nominal - c.minus) / MM_PER_IN
    upper, lower = _floor(up_in, d), _ceil(lo_in, d)
    if upper < lower:
        raise UnitsError(f"{c.id}: zone {c.plus + c.minus:g} mm closes when rounded to {d} decimals in inches")
    nominal = round(c.nominal / MM_PER_IN, d)
    nominal = min(max(nominal, lower), upper)
    return Requirement("in", nominal, upper, lower, round(upper - nominal, d), round(nominal - lower, d), d)


def length(mm: float, units: Units = "mm", decimals: int | None = None) -> str:
    """A plain length (stock size, envelope) in display units.

    Metric values preserve 2 decimal places when the hundredths digit is non-zero
    (e.g. ``6.35`` stays ``6.35``, ``3.175`` rounds half-up to ``3.18``), while
    exact tenths render with 1 decimal (``6.0``, ``105.0``).
    """
    if units == "in":
        return f"{mm / MM_PER_IN:.{3 if decimals is None else decimals}f}"
    if decimals is not None:
        return f"{mm:.{decimals}f}"
    if not math.isfinite(mm):
        return f"{mm:.1f}"
    q = Decimal(str(mm)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if q == 0:
        return "0.0"
    s = f"{q:.2f}"
    return s[:-1] if s.endswith("0") else s
