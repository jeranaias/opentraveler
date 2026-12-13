"""Gauge selection by characteristic type and tolerance band.

Rule: pick the simplest gauge suited to the characteristic type whose accuracy
is at most one tenth of the total tolerance band (10:1). If none qualifies, the
most accurate suitable gauge is returned with a reason, and the characteristic
stays not ready. Accuracies are typical shop values for each gauge class.
"""

from __future__ import annotations

from dataclasses import dataclass

RATIO = 10.0


@dataclass(frozen=True)
class Gauge:
    name: str
    accuracy: float  # mm, or degrees for angle gauges
    max_size: float = float("inf")  # largest nominal it measures
    min_size: float = 0.0


CALIPER = Gauge("caliper", 0.02, max_size=300.0)
MICROMETER = Gauge("micrometer", 0.002, max_size=300.0)
DEPTH_MIC = Gauge("depth micrometer", 0.003, max_size=150.0)
HEIGHT = Gauge("height gauge", 0.005, max_size=600.0)
PIN = Gauge("pin gauge", 0.0025, max_size=25.0, min_size=0.5)
BORE = Gauge("bore gauge", 0.002, max_size=300.0, min_size=6.0)
CMM = Gauge("CMM", 0.003, max_size=1000.0)
TAPE = Gauge("tape measure", 0.5)
PROTRACTOR = Gauge("protractor", 0.1)  # degrees
CMM_ANGLE = Gauge("CMM", 0.01)  # degrees
RADIUS = Gauge("radius gauge", 0.04, max_size=25.0)  # leaf comparator
CHAMFER = Gauge("chamfer gauge", 0.02, max_size=10.0)  # dial chamfer gauge
THREAD = Gauge("thread gauge", 0.0)
WELD = Gauge("fillet weld gauge", 0.5, max_size=25.0)

# simplest first
BY_TYPE: dict[str, tuple[Gauge, ...]] = {
    "hole_diameter": (CALIPER, PIN, BORE, CMM),
    "outside_diameter": (CALIPER, MICROMETER, CMM),
    "inside_size": (CALIPER, CMM),  # pocket / slot width and length
    "outside_size": (CALIPER, MICROMETER, HEIGHT, CMM, TAPE),
    "depth": (CALIPER, DEPTH_MIC, HEIGHT, CMM),
    "height": (CALIPER, HEIGHT, CMM),
    "position": (CALIPER, HEIGHT, CMM),
    "profile": (CMM,),
    "angle": (PROTRACTOR, CMM_ANGLE),
    "radius": (RADIUS, CMM),
    "chamfer": (CHAMFER, CMM),
    "thread": (THREAD,),
    "weld": (WELD,),
}


def select(char_type: str, nominal: float, band: float) -> tuple[str, str | None]:
    """-> (gauge name, reason or None). `band` is plus + minus.

    An unmapped `char_type` never raises: it falls back to the CMM with a
    reason naming the unmapped type so the inspection plan can continue and
    the characteristic stays flagged for a gauge study.
    """
    mapped = BY_TYPE.get(char_type)
    if not mapped:
        label = char_type if char_type else "<empty>"
        return CMM.name, (f"gauge: no gauge class mapped for '{label}'; "
                          f"gauge study required (defaulted to {CMM.name})")
    options = [g for g in mapped if g.min_size <= abs(nominal) <= g.max_size] or list(mapped)
    if char_type == "thread":
        return THREAD.name, None
    if char_type == "weld":  # throat and leg by fillet weld gauge, accepted to the weld class
        return WELD.name, None
    for g in options:
        if band >= RATIO * g.accuracy - 1e-12:
            return g.name, None
    best = min(options, key=lambda g: g.accuracy)
    ratio = band / best.accuracy if best.accuracy > 0 else float("inf")
    return best.name, (f"gauge: no listed gauge reaches 10:1 on the {band:g} band (best {best.name}, "
                       f"{ratio:.1f}:1): choose the gauge or run a gauge study")
