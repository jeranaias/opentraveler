"""Flanged pump coupling hub (316 stainless).

120 flange with six 11 holes on a 95 PCD and two M10 jacking holes, 60 h7
spigot, a face O-ring groove for a 2.62 section ring (ID 66.0, width 3.6,
depth 2.0), 25 H7 bore with an 8 JS9 keyway (t2 3.3), M8 set screw over the key,
70 hub with chamfers. Turned in two operations, holes and keyway on a mill/broach.
"""

from __future__ import annotations

import math
import sys

from build123d import (Align, Axis, Box, BuildPart, BuildSketch, Hole, Location, Locations, Mode,
                       Plane, Polygon, Pos, add, revolve)

from _common import save

NAME = "pump_hub"
VIEW = (0.3, -1.0, 1.7)  # keyway on the far side of the bore, seen end-on
RENDER_ROTATE = [(Axis.X, 180.0)]  # show the sealing face

BORE_R = 12.5
PROFILE = [  # (r, z): spigot at z<0, flange 0..14, hub to z=54
    (13.5, -4.0), (29.0, -4.0), (30.0, -3.0), (30.0, 0.0),
    (33.0, 0.0), (33.0, 2.0), (36.6, 2.0), (36.6, 0.0),       # O-ring groove
    (59.0, 0.0), (60.0, 1.0), (60.0, 13.0), (59.0, 14.0),
    (36.0, 14.0), (35.0, 15.0), (35.0, 53.0), (34.0, 54.0),
    (13.5, 54.0), (BORE_R, 53.0), (BORE_R, -3.0),
]


def build():
    with BuildPart() as p:
        with BuildSketch(Plane.XZ):
            Polygon(*PROFILE, align=None)
        revolve(axis=Axis.Z)
    hub = p.part

    with BuildPart() as p:
        add(hub)
        # keyway 8 wide, to r = 12.5 + 3.3, full length (broached), on -Y between bolts
        with Locations(Pos(0, -(BORE_R + 3.3 - 8), 25)):
            Box(8, 16, 60, mode=Mode.SUBTRACT)
        # bolt holes from the hub side of the flange
        with Locations(*[Pos(47.5 * math.cos(math.radians(a)), 47.5 * math.sin(math.radians(a)), 14)
                         for a in range(0, 360, 60)]):
            Hole(5.5, depth=14)
        # M10 jacking holes (tap drill 8.5), between bolts
        with Locations(*[Pos(47.5 * math.cos(math.radians(a)), 47.5 * math.sin(math.radians(a)), 14)
                         for a in (30, 210)]):
            Hole(4.25, depth=14)
        # M8 set screw over the key (tap drill 6.8), radial at z=40
        with Locations(Location((0, -35, 40), (90, 0, 0))):
            Hole(3.4, depth=23)
    return p.part


if __name__ == "__main__":
    print(save(build(), NAME, sys.argv[1] if len(sys.argv) > 1 else "out"))
