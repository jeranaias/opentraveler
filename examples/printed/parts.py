"""Synthetic printed parts: a load-bearing angle bracket and a cover with no load.

Made-up round sizes, built in code (no customer data). ``python examples/printed/parts.py``
writes the STEP files to ``examples/printed/out/``; :func:`print_shop` is the demo shop with
one FDM work center and the printing setup in ``shop_printing.json``.
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def bracket(path: Path) -> Path:
    """An angle bracket: an 80 x 40 x 6 base with two insert holes and an 8 mm upright,
    50 mm tall, with one bolt hole. The side load pushes on the upright along X."""
    from build123d import Box, Cylinder, Location, export_step

    base = Box(80.0, 40.0, 6.0).moved(Location((0.0, 0.0, 3.0)))
    upright = Box(8.0, 40.0, 44.0).moved(Location((-36.0, 0.0, 28.0)))
    b = base + upright
    for x in (-5.0, 25.0):
        b = b - Cylinder(2.8, 20.0).moved(Location((x, 0.0, 3.0)))
    b = b - Cylinder(3.25, 20.0).moved(Location((-36.0, 0.0, 35.0), (0, 1, 0), 90))
    export_step(b, str(path))
    return path


def cover(path: Path) -> Path:
    """A 100 x 60 x 20 open cover with 2 mm walls and four screw holes in the floor."""
    from build123d import Box, Cylinder, Location, export_step

    c = Box(100.0, 60.0, 20.0).moved(Location((0.0, 0.0, 10.0)))
    c = c - Box(96.0, 56.0, 18.0).moved(Location((0.0, 0.0, 11.0)))  # open at the top, a 2 mm floor
    for x in (-42.0, 42.0):
        for y in (-22.0, 22.0):
            c = c - Cylinder(1.7, 10.0).moved(Location((x, y, 1.0)))
    export_step(c, str(path))
    return path


def print_shop():
    """The demo shop with an FDM printer work center and the example printing setup."""
    from mfgr.model import PrintShop, WorkCenter
    from mfgr.routing.shop import demo_shop

    s = demo_shop()
    wc = WorkCenter(id="FDM-01", name="Enclosed FDM printer", process_id="PRC-PRINT", process_name="3D printing",
                    kind="print_fdm", max_envelope_mm=(250.0, 250.0, 250.0), labor_rate_per_hr=25.0,
                    machine_rate_per_hr=8.0, default_setup_min=10.0)
    printing = PrintShop.model_validate(json.loads((HERE / "shop_printing.json").read_text(encoding="utf-8")))
    return s.model_copy(update={"work_centers": s.work_centers + [wc], "printing": printing})


def meta(name: str) -> dict:
    return json.loads((HERE / f"{name}.meta.json").read_text(encoding="utf-8"))


def main(out: Path = HERE / "out") -> dict[str, Path]:
    out.mkdir(parents=True, exist_ok=True)
    return {"bracket": bracket(out / "bracket.step"), "cover": cover(out / "cover.step")}


if __name__ == "__main__":
    for k, v in main().items():
        print(f"{k}: {v}")
