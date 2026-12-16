"""Gauge selection by characteristic type and tolerance band.

Rule: pick the simplest gauge suited to the characteristic type whose accuracy
is at most one tenth of the total tolerance band (10:1). If none qualifies, the
most accurate suitable gauge is returned with a reason, and the characteristic
stays not ready. Accuracies are typical shop values for each gauge class.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

RATIO = 10.0


@dataclass(frozen=True)
class Gauge:
    name: str
    accuracy: float  # in `unit` (mm, or degrees for angle gauges)
    max_size: float = float("inf")  # largest nominal it measures
    min_size: float = 0.0
    unit: str = "mm"


CALIPER = Gauge("caliper", 0.02, max_size=300.0)
MICROMETER = Gauge("micrometer", 0.002, max_size=300.0)
DEPTH_MIC = Gauge("depth micrometer", 0.003, max_size=150.0)
HEIGHT = Gauge("height gauge", 0.005, max_size=600.0)
PIN = Gauge("pin gauge", 0.0025, max_size=25.0, min_size=0.5)
BORE = Gauge("bore gauge", 0.002, max_size=300.0, min_size=6.0)
CMM = Gauge("CMM", 0.003, max_size=1000.0)
TAPE = Gauge("tape measure", 0.5)
PROTRACTOR = Gauge("protractor", 0.1, unit="deg")
CMM_ANGLE = Gauge("CMM (angle)", 0.01, unit="deg")
RADIUS = Gauge("radius gauge", 0.04, max_size=25.0)  # leaf comparator
CHAMFER = Gauge("chamfer gauge", 0.02, max_size=10.0)  # dial chamfer gauge
THREAD = Gauge("thread gauge", 0.0)
WELD = Gauge("fillet weld gauge", 0.5, max_size=25.0)

GAUGES_BY_NAME: dict[str, Gauge] = {
    g.name: g
    for g in (
        CALIPER, MICROMETER, DEPTH_MIC, HEIGHT, PIN, BORE, CMM, TAPE,
        PROTRACTOR, CMM_ANGLE, RADIUS, CHAMFER, THREAD, WELD,
    )
}

# simplest first
BY_TYPE: dict[str, tuple[Gauge, ...]] = {
    "hole_diameter": (CALIPER, PIN, BORE, CMM),
    "outside_diameter": (CALIPER, MICROMETER, CMM),
    "inside_size": (CALIPER, CMM),  # pocket / slot width and length
    "outside_size": (CALIPER, MICROMETER, HEIGHT, CMM, TAPE),
    "depth": (CALIPER, DEPTH_MIC, HEIGHT, CMM),
    "height": (CALIPER, HEIGHT, CMM),
    "position": (CMM,),
    "profile": (CMM,),
    "angle": (PROTRACTOR, CMM_ANGLE),
    "radius": (RADIUS, CMM),
    "chamfer": (CHAMFER, CMM),
    "thread": (THREAD,),
    "weld": (WELD,),
}


def gauge_unit(name: str) -> str:
    """Return the measurement unit ('mm' or 'deg') for a registered gauge name."""
    g = GAUGES_BY_NAME.get(name)
    return g.unit if g is not None else "mm"


def select_with_unit(char_type: str, nominal: float, band: float) -> tuple[str, str, str | None]:
    """-> (gauge name, gauge unit, reason or None). `band` is plus + minus."""
    name, reason = select(char_type, nominal, band)
    return name, gauge_unit(name), reason


def select(char_type: str, nominal: float, band: float) -> tuple[str, str | None]:
    """-> (gauge name, reason or None). `band` is plus + minus.

    An unmapped `char_type` never raises: it falls back to the CMM with a
    reason naming the unmapped type so the inspection plan can continue and
    the characteristic stays flagged for a gauge study.
    """
    if not math.isfinite(nominal) or not math.isfinite(band):
        return CMM.name, (f"gauge: non-finite nominal ({nominal}) or tolerance band ({band}); "
                          f"gauge study required (defaulted to {CMM.name})")
    mapped = BY_TYPE.get(char_type)
    if not mapped:
        label = char_type if char_type else "<empty>"
        return CMM.name, (f"gauge: no gauge class mapped for '{label}'; "
                          f"gauge study required (defaulted to {CMM.name})")
    if char_type == "thread":
        if band < 0:
            return THREAD.name, f"gauge: tolerance band invalid ({band:g} < 0); choose the gauge or run a gauge study"
        return THREAD.name, None
    if char_type == "weld":  # throat and leg by fillet weld gauge, accepted to the weld class
        if band < 0:
            return WELD.name, f"gauge: tolerance band invalid ({band:g} < 0); choose the gauge or run a gauge study"
        return WELD.name, None
    if band <= 0:
        return CMM.name, (f"gauge: tolerance band invalid ({band:g} <= 0); "
                          "choose the gauge or run a gauge study")
    options = [g for g in mapped if g.min_size <= abs(nominal) <= g.max_size] or list(mapped)
    for g in options:
        if band >= RATIO * g.accuracy - 1e-12:
            return g.name, None
    best = min(options, key=lambda g: g.accuracy)
    ratio = band / best.accuracy
    return best.name, (f"gauge: no listed gauge reaches 10:1 on the {band:g} band (best {best.name}, "
                       f"{ratio:.1f}:1): choose the gauge or run a gauge study")
