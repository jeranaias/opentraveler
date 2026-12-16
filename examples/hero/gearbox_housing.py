"""Two-stage gearbox housing, lower half (A356-T6 casting, machined).

Input and output bearing bores on two parallel axes (6205: 52 H7, 6207: 72 H7)
with external cap bosses and M6 cap holes, a cross bore on a third axis through
the end wall for an idler/sensor (28 H8 with M5 holes), a 12 mm split flange
with 12 x 9 clearance holes and two 8 H7 dowels. Machined in four setups:
flange face, bearing face, end wall, cross-bore face.

Inside, the two bearing bosses (10 mm wall round each bore) stand 14 mm on the
cavity floor, tied together by a 12 x 10 web, all with R3 cast root fillets; each
boss keeps 13.5 mm clear of the cavity end wall.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from build123d import (Align, Box, BuildPart, BuildSketch, Circle, Cylinder, Hole, Location, Locations, Mode,
                       PolarLocations, Pos, RectangleRounded, add, extrude, fillet)

try:
    from _common import near, save, try_op, valid
except ImportError:
    _HERE = str(Path(__file__).resolve().parent)
    if _HERE not in sys.path:
        sys.path.append(_HERE)
    from _common import near, save, try_op, valid

LOG = logging.getLogger(__name__)
NAME = "gearbox_housing"
VIEW = (1.0, -1.25, 1.35)

H = 72.0          # flange top
FLANGE_T = 12.0
FLOOR = 10.0
IN_X, OUT_X = -62.5, 52.5   # 115 apart; bosses centred in the cavity
BOSS_IN, BOSS_OUT, BOSS_H = 36.0, 46.0, 14.0
RIB_W, RIB_H = 12.0, 10.0   # cast web between the bosses, 4 below their faces
CROSS_Z = 34.0


def _rib_ends(s):
    edges = [e for e in s.edges() if abs(abs(e.center().Y) - RIB_W / 2) < 0.01
             and abs(e.start_point().Z - e.end_point().Z) > RIB_H - 0.01 and abs(e.center().X) < 104]
    if len(edges) != 4:
        LOG.warning("rib_ends expected 4 vertical edges, found %d; skipping fillet", len(edges))
        return None
    return fillet(edges, 3.0)


def build():
    with BuildPart() as p:
        with BuildSketch(Pos(0, 0, H - FLANGE_T)):
            RectangleRounded(290, 200, 16)
        extrude(amount=FLANGE_T)
        with BuildSketch():
            RectangleRounded(240, 150, 14)
        extrude(amount=H)
        # external bearing cap bosses
        with BuildSketch():
            with Locations((IN_X, 0)):
                Circle(40)
            with Locations((OUT_X, 0)):
                Circle(50)
        extrude(amount=-8)
    part = p.part

    def flange_root(s):
        edges = [e for e in s.edges() if near(e.center().Z, H - FLANGE_T, 0.01)
                 and abs(e.center().X) < 121 and abs(e.center().Y) < 76]
        return fillet(edges, 3.0) if edges else None
    part = try_op(flange_root, part, "flange root fillet")

    with BuildPart() as p:
        add(part)
        # cross-bore boss on the +X end wall (overlap 4 mm into X=112..120 end wall for solid union)
        with Locations(Location((124, 0, CROSS_Z), (0, 90, 0))):
            Cylinder(24, 16)
    part = p.part

    with BuildPart() as p:
        add(part)
        # gear cavity, R8 corners (16 mm end mill)
        with BuildSketch(Pos(0, 0, FLOOR)):
            RectangleRounded(224, 134, 8)
        extrude(amount=H, mode=Mode.SUBTRACT)
        # internal bearing bosses on the floor, tied by a rib
        with Locations(Pos(IN_X, 0, FLOOR)):
            Cylinder(BOSS_IN, BOSS_H, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations(Pos(OUT_X, 0, FLOOR)):
            Cylinder(BOSS_OUT, BOSS_H, align=(Align.CENTER, Align.CENTER, Align.MIN))
        x0, x1 = IN_X + BOSS_IN - 2.0, OUT_X - BOSS_OUT + 2.0
        with Locations(Pos((x0 + x1) / 2, 0, FLOOR)):
            Box(x1 - x0, RIB_W, RIB_H, align=(Align.CENTER, Align.CENTER, Align.MIN))
    part = p.part

    part = try_op(_rib_ends, part, "rib end fillets")

    def boss_roots(s):
        edges = [e for e in s.edges() if near(e.center().Z, FLOOR, 0.01) and near(e.start_point().Z, FLOOR, 0.01)
                 and abs(e.center().X) < 104 and abs(e.center().Y) < 60]
        return fillet(edges, 3.0) if edges else None
    part = try_op(boss_roots, part, "boss root fillets")

    with BuildPart() as p:
        add(part)
        # bearing bores, through full housing height (Z=-8..H)
        with Locations(Pos(IN_X, 0, H / 2)):
            Cylinder(26, H + 2 * FLANGE_T, mode=Mode.SUBTRACT)
        with Locations(Pos(OUT_X, 0, H / 2)):
            Cylinder(36, H + 2 * FLANGE_T, mode=Mode.SUBTRACT)
        # M6 bearing cap holes from the bearing face (tap drill 5.0 x 14)
        up = (180, 0, 0)
        with Locations(Location((IN_X, 0, -8), up)):
            with PolarLocations(33, 4, start_angle=45):
                Hole(2.5, depth=14)
        with Locations(Location((OUT_X, 0, -8), up)):
            with PolarLocations(43, 6, start_angle=30):
                Hole(2.5, depth=14)
        # cross bore 28 H8 and M5 cover holes (tap drill 4.2 x 10)
        with Locations(Location((132, 0, CROSS_Z), (0, 90, 0))):
            Hole(14, depth=22)
        with Locations(Location((132, 0, CROSS_Z), (0, 90, 0))):
            with PolarLocations(19, 4, start_angle=45):
                Hole(2.1, depth=10)
        # flange clearance holes and dowels
        bolts = [(x, y) for x in (-132.5, -66, 0, 66, 132.5) for y in (-87.5, 87.5)]
        bolts += [(-132.5, 0), (132.5, 0)]
        with Locations(*[Pos(x, y, H) for x, y in bolts]):
            Hole(4.5, depth=FLANGE_T)
        with Locations(Pos(-132.5, 45, H), Pos(132.5, -45, H)):
            Hole(4.0, depth=FLANGE_T)
    out = p.part
    if not valid(out) or out.volume <= 0 or len(out.solids()) != 1:
        raise RuntimeError(f"{NAME}: invalid built solid")
    return out


def _resolve_out_dir(raw: str | None) -> Path:
    base = Path.cwd().resolve()
    raw_path = Path(raw or "out")
    if raw_path.is_absolute() or ".." in raw_path.parts:
        raise SystemExit(f"invalid output directory {raw!r}: must be relative without '..'")
    resolved = (base / raw_path).resolve()
    if not resolved.is_relative_to(base):
        raise SystemExit(f"output directory escapes cwd: {raw!r}")
    return resolved


if __name__ == "__main__":
    print(save(build(), NAME, _resolve_out_dir(sys.argv[1] if len(sys.argv) > 1 else None)))
