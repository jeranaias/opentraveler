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
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, localcontext
from typing import Literal

from mfgr.model import Characteristic

Units = Literal["mm", "in"]
MM_PER_IN = 25.4
_DEC_MM_PER_IN = Decimal("25.4")
DECIMALS = {"mm": 3, "in": 4, "deg": 2, "kg": 4, "ea": 0}
LENGTH_INCH_DECIMALS = 3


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
    nominal_clamped: bool = False

    def fmt(self, v: float) -> str:
        if not math.isfinite(v):
            return f"{v:.{self.decimals}f}"
        q = Decimal(str(v)).quantize(Decimal(10) ** -self.decimals, rounding=ROUND_HALF_UP)
        if q == 0:
            q = Decimal(0).quantize(Decimal(10) ** -self.decimals)
        return f"{q:.{self.decimals}f}"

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
    scaled = v * f
    tol = 1e-12 * max(1.0, abs(scaled))
    return math.floor(scaled + tol) / f


def _ceil(v: float, d: int) -> float:
    f = 10 ** d
    scaled = v * f
    tol = 1e-12 * max(1.0, abs(scaled))
    return math.ceil(scaled - tol) / f


def is_attribute(c: Characteristic) -> bool:
    """A pass/fail check: a thread gauge, or a count / visual check with no tolerance (unit "ea")."""
    if c.unit == "ea" and c.plus == 0 and c.minus == 0:
        return True
    gauge = (getattr(c, "gauge", None) or "").strip().lower()
    if gauge == "thread gauge":
        return True
    desc = (getattr(c, "description", None) or "").strip().lower()
    return c.plus == 0 and c.minus == 0 and "thread" in desc and "depth" not in desc and "length" not in desc


def requirement(c: Characteristic, units: Units = "mm") -> Requirement:
    if not (math.isfinite(c.nominal) and math.isfinite(c.plus) and math.isfinite(c.minus)):
        raise UnitsError(f"{c.id}: non-finite nominal or tolerance")
    if c.plus < 0 or c.minus < 0:
        raise UnitsError(f"{c.id}: negative tolerance bounds (+{c.plus}/-{c.minus})")
    if is_attribute(c):
        unit = c.unit if c.unit in ("deg", "kg", "ea") else units
        if unit not in DECIMALS:
            raise UnitsError(f"{c.id}: unsupported display units {units!r}")
        k = 1.0 if unit in ("mm", "deg", "kg", "ea") else 1 / MM_PER_IN
        d = DECIMALS[unit]
        n = round(c.nominal * k, d)
        return Requirement(unit, n, n, n, 0.0, 0.0, d, attribute=True)
    if c.unit in ("kg", "ea", "deg"):  # mass, counts, and angles are never converted to inches
        d = DECIMALS[c.unit]
        return Requirement(
            c.unit,
            round(c.nominal, d),
            round(c.nominal + c.plus, d),
            round(c.nominal - c.minus, d),
            round(c.plus, d),
            round(c.minus, d),
            d,
        )
    if units not in ("mm", "in"):
        raise UnitsError(f"{c.id}: unsupported display units {units!r}")
    d = DECIMALS[units]
    q_step = Decimal(10) ** -d
    with localcontext() as ctx:
        ctx.prec = 50
        nom_dec = Decimal(str(c.nominal))
        up_dec = nom_dec + Decimal(str(c.plus))
        lo_dec = nom_dec - Decimal(str(c.minus))
        if units == "in":
            nom_dec = nom_dec / _DEC_MM_PER_IN
            up_dec = up_dec / _DEC_MM_PER_IN
            lo_dec = lo_dec / _DEC_MM_PER_IN
        upper_d = up_dec.quantize(q_step, rounding=ROUND_FLOOR)
        lower_d = lo_dec.quantize(q_step, rounding=ROUND_CEILING)
        if upper_d < lower_d:
            unit_label = "millimetres" if units == "mm" else "inches"
            raise UnitsError(f"{c.id}: zone {c.plus + c.minus:g} mm closes when rounded to {d} decimals in {unit_label}")
        raw_nom_d = nom_dec.quantize(q_step, rounding=ROUND_HALF_UP)
        clamped_nom_d = min(max(raw_nom_d, lower_d), upper_d)
        clamped = clamped_nom_d != raw_nom_d
        return Requirement(
            units,
            float(clamped_nom_d),
            float(upper_d),
            float(lower_d),
            float(upper_d - clamped_nom_d),
            float(clamped_nom_d - lower_d),
            d,
            nominal_clamped=clamped,
        )


def length(mm: float, units: Units = "mm", decimals: int | None = None) -> str:
    """A plain length (stock size, envelope) in display units.

    Metric values preserve 2 decimal places when the hundredths digit is non-zero
    (e.g. ``6.35`` stays ``6.35``, ``3.175`` rounds half-up to ``3.18``), while
    exact tenths render with 1 decimal (``6.0``, ``105.0``). Inch lengths default
    to ``LENGTH_INCH_DECIMALS`` (3) decimals while toleranced inspection limits
    use ``DECIMALS['in']`` (4).
    """
    if units not in ("mm", "in"):
        raise UnitsError(f"unsupported length units {units!r}")
    if units == "in":
        d = LENGTH_INCH_DECIMALS if decimals is None else decimals
        if not math.isfinite(mm):
            return f"{mm:.{d}f}"
        if decimals is not None:
            return f"{mm / MM_PER_IN:.{d}f}"
        with localcontext() as ctx:
            ctx.prec = 50
            q = (Decimal(str(mm)) / _DEC_MM_PER_IN).quantize(Decimal(10) ** -d, rounding=ROUND_HALF_UP)
        if q == 0:
            q = Decimal(0).quantize(Decimal(10) ** -d)
        return f"{q:.{d}f}"
    if not math.isfinite(mm):
        return f"{mm:.{1 if decimals is None else decimals}f}"
    if decimals is not None:
        return f"{mm:.{decimals}f}"
    q = Decimal(str(mm)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if q == 0:
        return "0.0"
    s = f"{q:.2f}"
    return s[:-1] if s.endswith("0") else s


def requirement_with_mm_fallback(c: Characteristic, units: Units = "mm") -> tuple[Requirement, str | None]:
    """Convert ``c`` in ``units``; on UnitsError fall back to mm (constructing unrounded
    mm limits when a sub-micron zone closes at 3 decimals) and return the original error."""
    try:
        return requirement(c, units), None
    except UnitsError as exc:
        try:
            return requirement(c, "mm"), str(exc)
        except UnitsError:
            d_mm = DECIMALS["mm"]
            return (
                Requirement(
                    "mm",
                    round(c.nominal, d_mm),
                    c.nominal + c.plus,
                    c.nominal - c.minus,
                    c.plus,
                    c.minus,
                    d_mm,
                ),
                str(exc),
            )
