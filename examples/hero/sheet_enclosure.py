"""Bent sheet-metal electronics chassis (5052-H32, 1.5 mm).

Base with four bends: two side walls and two inward top flanges, inside bend
radius 1.5 (1t). Laser-cut vent slots in both walls, an RJ45 cutout, a 40 mm
fan grille with M3 fan holes, four 5.4 holes for M3 PEM standoffs (SO-M3) and
eight 4.22 holes for M3 PEM nuts (CLS-M3) in the top flanges.
Bend lines run the full length along X, so no bend reliefs are needed. Every cut
stays at least 2T + R (4.5) from a bend tangent line; the PEM nut holes sit 10 in
from the outside of the wall on a 16 flange.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

from build123d import (Box, BuildPart, BuildSketch, Circle, Locations, Mode, Plane, Pos,
                       RectangleRounded, SlotCenterToCenter, add, extrude, fillet)

from _common import gtype, near, save as _save_step, try_op

NAME = "sheet_enclosure"
VIEW = (1.0, -1.25, 2.1)

T = 1.5          # sheet
RI = 1.5         # inside bend radius
L, W, H = 200.0, 120.0, 50.0
FL = 16.0        # top flange width
# holes keep 2T + R (4.5) from the bend tangent and PEM edge distance (4.8) from the flange edge
BEND_CLEAR = 2 * T + RI

# REM-OT-2228: unit / coordinate-frame / material metadata emitted next to the STEP file.
META = {"units": "mm", "frame": "Z-up", "material": "5052-H32", "thickness": T}


def save(part, name: str, out_dir) -> Path:
    """Export the STEP file and write its companion ``<name>.meta.json``.

    The metadata file (units, coordinate frame, material, sheet thickness) sits
    next to the geometry export and never enters the geometry pipeline itself.
    """
    step_path = Path(_save_step(part, name, out_dir))
    meta_path = step_path.with_suffix(".meta.json")
    meta_path.write_text(json.dumps(META, indent=2) + "\n", encoding="utf-8")
    return step_path


def _resolve_out_dir(arg: str | None) -> Path:
    """Confine the CLI output directory to the current working directory.

    REM-OT-2230: the argument is operator input and must never be used as an
    arbitrary filesystem path. Absolute paths and anything that resolves
    outside the working directory (``..`` traversal) are rejected.
    """
    base = Path.cwd().resolve()
    raw = Path(arg) if arg else Path("out")
    if raw.is_absolute():
        raise SystemExit(
            f"output path rejected: {arg!r} is absolute; "
            "pass a directory relative to the working directory"
        )
    target = (base / raw).resolve()
    if target != base and base not in target.parents:
        raise SystemExit(
            f"output path rejected: {arg!r} resolves outside the "
            f"working directory {base}"
        )
    return target


def _bend_edges(s):
    y_o, y_i = W / 2, W / 2 - T
    targets = [(y_o, 0.0, RI + T), (y_i, T, RI), (y_o, H, RI + T), (y_i, H - T, RI)]
    sel = {}
    for e in s.edges():
        if gtype(e) != "LINE":
            continue
        c = e.center()
        for y, z, r in targets:
            if near(abs(c.Y), y) and near(c.Z, z) and abs(c.X) < 1.0:
                sel.setdefault(r, []).append(e)
    return sel


def build():
    with BuildPart() as p:
        with Locations(Pos(0, 0, T / 2)):
            Box(L, W, T)
        for sy in (1, -1):
            with Locations(Pos(0, sy * (W / 2 - T / 2), H / 2)):
                Box(L, T, H)
            with Locations(Pos(0, sy * (W / 2 - FL / 2), H - T / 2)):
                Box(L, FL, T)
    part = p.part

    def bends_seq(s):
        # REM-OT-2229: topology changes after the first fillet pass, so every
        # pass must prove it still found the edges it expects instead of
        # silently filleting nothing (or the wrong edges).
        for r in (RI + T, RI):
            edges = _bend_edges(s).get(r, [])
            assert edges, (
                f"no bend edges found for radius {r} — edge identity shifted "
                "on the already-filleted shape"
            )
            s = fillet(edges, r)
        return s
    part = try_op(bends_seq, part, "bend radii")

    with BuildPart() as p:
        add(part)
        # vent slots, 3 x 20, both walls
        for sy in (1, -1):
            with BuildSketch(Plane.XZ.offset(-sy * W / 2)):
                with Locations(*[(x, 25) for x in range(-66, 67, 12)]):
                    SlotCenterToCenter(17, 3, rotation=90)
            extrude(amount=4, both=True, mode=Mode.SUBTRACT)
        # RJ45 cutout in the -Y wall
        with BuildSketch(Plane.XZ.offset(W / 2)):
            with Locations((84, 22)):
                RectangleRounded(16, 13.5, 1.0)
        extrude(amount=4, both=True, mode=Mode.SUBTRACT)
        # 40 mm fan grille (hex pattern of 4.0 holes) and M3 fan holes
        cx = 50.0
        pitch = 5.5
        grille = []
        for j in range(-4, 5):
            for i in range(-4, 5):
                x = (i + 0.5 * (j % 2)) * pitch
                y = j * pitch * math.sqrt(3) / 2
                if math.hypot(x, y) <= 16.5:
                    grille.append((cx + x, y))
        # REM-OT-2227: every cut must stay inside the base plate footprint,
        # hole radius included, before anything is subtracted.
        assert all(abs(px) + 2.0 <= L / 2 and abs(py) + 2.0 <= W / 2 for px, py in grille), (
            "fan grille holes exceed the base plate footprint"
        )
        fan_holes = [(cx + sx * 16, sy * 16) for sx in (1, -1) for sy in (1, -1)]
        assert all(abs(px) + 1.7 <= L / 2 and abs(py) + 1.7 <= W / 2 for px, py in fan_holes), (
            "fan mounting holes exceed the base plate footprint"
        )
        with BuildSketch(Pos(0, 0, T)):
            with Locations(*grille):
                Circle(2.0)
            with Locations(*fan_holes):
                Circle(1.7)
            # SO-M3 standoff holes for a 92 x 72 board pattern
            with Locations(*[(-40 + sx * 46, sy * 36) for sx in (1, -1) for sy in (1, -1)]):
                Circle(2.7)
        extrude(amount=-T, mode=Mode.SUBTRACT)
        # CLS-M3 holes in the top flanges
        yf = 50.0  # hole edge 4.9 from the bend tangent (57.0), centre 6.0 from the flange edge (44.0)
        assert W / 2 - (T + RI) - (yf + 2.11) >= BEND_CLEAR and yf - (W / 2 - FL) >= 4.8
        with BuildSketch(Pos(0, 0, H)):
            with Locations(*[(x, sy * yf) for x in (-80, -27, 27, 80) for sy in (1, -1)]):
                Circle(2.11)
        extrude(amount=-T, mode=Mode.SUBTRACT)
    return p.part


if __name__ == "__main__":
    # REM-OT-2230: never hand the raw argv string to the filesystem.
    out_dir = _resolve_out_dir(sys.argv[1] if len(sys.argv) > 1 else None)
    print(save(build(), NAME, out_dir))
