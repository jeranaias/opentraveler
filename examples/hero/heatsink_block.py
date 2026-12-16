"""Machined finned heatsink (6063-T5 or 6061-T6).

14 fins 2.0 thick on a 6.0 pitch, 32 tall, fin roots R2 from a 4 mm ball-nose
end mill; the 8 mm base runs one 4 mm gap past each outer fin, so the pitch
carries to both edges, a 0.5 deep die-pad pocket, four mounting lugs with 3.4 holes and four M3 device holes (tap drill 2.5 x 6) on
the flat underside (flatness 0.05 under the device).
"""

from __future__ import annotations

import sys

from build123d import (Align, Box, BuildPart, BuildSketch, Circle, Hole, Location, Locations, Mode,
                       Plane, Pos, Rectangle, RectangleRounded, add, chamfer, extrude, fillet)

from _common import near, save, try_op

NAME = "heatsink_block"
VIEW = (1.3, -0.62, 1.05)   # along the fins: fin ends, gaps and lugs in view

BASE = 8.0
FIN_H = 32.0
FIN_T, GAP = 2.0, 4.0
NFIN = 14
WID = NFIN * FIN_T + (NFIN - 1) * GAP   # 80
LEN = 80.0
LEDGE = GAP    # base runs one gap past the outer fins: the pitch carries to both edges
LUG, LUG_R, LUG_Y, LUG_T = 6.0, 6.0, 28.0, 6.0
# Hole sizes as documented in the module docstring; Hole() takes a radius, so
# every call site below divides these diameters by 2.
LUG_HOLE_D = 3.4        # mounting lug through-holes
TAP_DRILL_D = 2.5       # M3 device tap drill on the flat underside
TAP_DRILL_DEPTH = 6.0


def build():
    with BuildPart() as p:
        Box(LEN, WID + 2 * LEDGE, BASE, align=(Align.CENTER, Align.CENTER, Align.MIN))
        Box(LEN, WID, BASE + FIN_H, align=(Align.CENTER, Align.CENTER, Align.MIN))
        # four mounting lugs with full-radius ends
        with BuildSketch():
            for sx in (1, -1):
                for sy in (1, -1):
                    with Locations((sx * (LEN / 2 + LUG / 2), sy * LUG_Y)):
                        Rectangle(LUG, 2 * LUG_R)
                    with Locations((sx * (LEN / 2 + LUG), sy * LUG_Y)):
                        Circle(LUG_R)
        extrude(amount=LUG_T)
    part = p.part
    # outer fin roots on the ledge: R2, the same 4 mm ball nose as the gaps
    part = try_op(lambda s: fillet([e for e in s.edges() if near(e.center().Z, BASE) and near(abs(e.center().Y), WID / 2)
                                    and abs(e.center().X) < 1.0], GAP / 2), part, "outer fin roots")
    part = try_op(lambda s: chamfer([e for e in s.edges() if near(e.center().Z, BASE + FIN_H)
                                     and (near(abs(e.center().Y), WID / 2))], 0.5),
                  part, "top chamfer")

    with BuildPart() as p:
        add(part)
        # fin gaps: 4 wide with full-radius root, milled along X
        yz = Plane(origin=(-LEN / 2, 0, 0), x_dir=(0, 1, 0), z_dir=(1, 0, 0))
        with BuildSketch(yz):
            for i in range(NFIN - 1):
                y = -WID / 2 + FIN_T + GAP / 2 + i * (FIN_T + GAP)
                with Locations((y, BASE + GAP / 2)):
                    Circle(GAP / 2)
                with Locations((y, BASE + GAP / 2 + (FIN_H + 2) / 2)):
                    Rectangle(GAP, FIN_H + 2)
        extrude(amount=LEN, mode=Mode.SUBTRACT)
        # ear holes
        with Locations(*[Pos(sx * (LEN / 2 + LUG), sy * LUG_Y, LUG_T) for sx in (1, -1) for sy in (1, -1)]):
            Hole(LUG_HOLE_D / 2, depth=LUG_T)
        # die-pad pocket and device holes on the underside
        with BuildSketch(Pos(0, 0, 0)):
            RectangleRounded(42, 30, 3)
        extrude(amount=0.5, mode=Mode.SUBTRACT)
        up = (180, 0, 0)
        with Locations(*[Location((sx * 27, sy * 20, 0), up) for sx in (1, -1) for sy in (1, -1)]):
            Hole(TAP_DRILL_D / 2, depth=TAP_DRILL_DEPTH)
    return p.part


if __name__ == "__main__":
    print(save(build(), NAME, sys.argv[1] if len(sys.argv) > 1 else "out"))
