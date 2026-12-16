"""Synthetic printed parts: a load-bearing angle bracket and a cover with no load.

Made-up round sizes, built in code (no customer data). ``python examples/printed/parts.py``
writes the STEP files to ``examples/printed/out/``; :func:`print_shop` is the demo shop with
one FDM work center and the printing setup in ``shop_printing.json``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
ALLOWED_PARTS = frozenset({"bracket", "cover"})
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _assert_single_solid(shape, name: str) -> None:
    v = shape.is_valid
    is_valid = bool(v() if callable(v) else v)
    solids = shape.solids() if hasattr(shape, "solids") else []
    if not is_valid or len(solids) != 1 or shape.volume <= 0.0:
        raise RuntimeError(
            f"{name}: invalid exported solid (valid={is_valid}, solids={len(solids)}, volume={shape.volume})"
        )


def _export_step_atomic(shape, path: Path) -> Path:
    from build123d import export_step

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.stem}.{os.getpid()}.tmp.step")
    try:
        export_step(shape, str(tmp))
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return path


def bracket(path: Path) -> Path:
    """An angle bracket: an 80 x 40 x 6 base with two insert holes and an 8 mm upright,
    50 mm tall, with one bolt hole. The side load pushes on the upright along X."""
    from build123d import Box, Cylinder, Location

    base = Box(80.0, 40.0, 6.0).moved(Location((0.0, 0.0, 3.0)))
    upright = Box(8.0, 40.0, 44.0).moved(Location((-36.0, 0.0, 28.0)))
    b = base + upright
    for x in (-5.0, 25.0):
        b = b - Cylinder(2.8, 20.0).moved(Location((x, 0.0, 3.0)))
    b = b - Cylinder(3.25, 20.0).moved(Location((-36.0, 0.0, 35.0), (0, 1, 0), 90))
    _assert_single_solid(b, "bracket")
    return _export_step_atomic(b, path)


def cover(path: Path) -> Path:
    """A 100 x 60 x 20 open cover with 2 mm walls and four screw holes in the floor."""
    from build123d import Box, Cylinder, Location

    c = Box(100.0, 60.0, 20.0).moved(Location((0.0, 0.0, 10.0)))
    c = c - Box(96.0, 56.0, 18.0).moved(Location((0.0, 0.0, 11.0)))  # open at the top, a 2 mm floor
    for x in (-42.0, 42.0):
        for y in (-22.0, 22.0):
            c = c - Cylinder(1.7, 10.0).moved(Location((x, y, 1.0)))
    _assert_single_solid(c, "cover")
    return _export_step_atomic(c, path)


def print_shop():
    """The demo shop with an FDM printer work center and the example printing setup."""
    from mfgr.model import PrintShop, ShopConfig, WorkCenter
    from mfgr.routing.shop import demo_shop

    s = demo_shop()
    wc = WorkCenter(id="FDM-01", name="Enclosed FDM printer", process_id="PRC-PRINT", process_name="3D printing",
                    kind="print_fdm", max_envelope_mm=(250.0, 250.0, 250.0), labor_rate_per_hr=25.0,
                    machine_rate_per_hr=8.0, default_setup_min=10.0)
    if any(existing.id == wc.id for existing in s.work_centers):
        raise ValueError(f"duplicate work center id in demo_shop(): {wc.id}")
    printing = PrintShop.model_validate(json.loads((HERE / "shop_printing.json").read_text(encoding="utf-8")))
    data = s.model_dump()
    data["work_centers"] = [*data["work_centers"], wc.model_dump()]
    data["printing"] = printing.model_dump()
    return ShopConfig.model_validate(data)


def meta(name: str) -> dict:
    if not isinstance(name, str) or not name or not _SAFE_NAME_RE.fullmatch(name) or ".." in name:
        raise ValueError(f"invalid printed part name: {name!r}")
    if name not in ALLOWED_PARTS:
        raise ValueError(f"unknown printed part {name!r}; expected one of {sorted(ALLOWED_PARTS)}")
    mp = (HERE / f"{name}.meta.json").resolve()
    if not mp.is_relative_to(HERE.resolve()):
        raise ValueError(f"metadata path escapes {HERE}: {mp}")
    return json.loads(mp.read_text(encoding="utf-8"))


def main(out: Path = HERE / "out") -> dict[str, Path]:
    out.mkdir(parents=True, exist_ok=True)
    steps = {"bracket": bracket(out / "bracket.step"), "cover": cover(out / "cover.step")}
    shop = print_shop()
    provenance: dict[str, dict] = {}
    for name, step_path in steps.items():
        digest = hashlib.sha256(step_path.read_bytes()).hexdigest()
        (out / f"{name}.step.sha256").write_text(f"{digest}  {step_path.name}\n", encoding="utf-8")
        part_meta = meta(name)
        provenance[name] = {
            "step": step_path.name,
            "sha256": digest,
            "units": "mm",
            "part_number": part_meta.get("part_number"),
            "shop": shop.name,
        }
    (out / "shop_printing.json").write_text(
        json.dumps({"shop": shop.model_dump(mode="json"), "parts": provenance}, indent=2) + "\n",
        encoding="utf-8",
    )
    return steps


if __name__ == "__main__":
    for k, v in main().items():
        print(f"{k}: {v}")
