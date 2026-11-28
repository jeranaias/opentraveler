"""CNC spindle shaft (42CrMo4 / 4140, hardened and ground journals).

Front and rear 30 j5 bearing journals with grinding reliefs, M30x1.5 locknut
thread with a thread undercut, 38 shoulders, 45 body with a 36 A/F wrench flat pair (hold for the locknut),
25 h6 drive end with an 8 x 4 end-milled keyway, 12 through bore for the drawbar.
Axis is Z; turned between centres, keyway and flats milled in a second operation.
"""

from __future__ import annotations

import sys

from build123d import (Axis, BuildPart, BuildSketch, Box, Locations, Mode, Plane, Polygon, Pos,
                       SlotCenterToCenter, add, extrude, revolve)

from _common import save

NAME = "spindle_shaft"
VIEW = (1.25, -1.0, 1.05)
RENDER_ROTATE = [(Axis.Z, 180.0), (Axis.Y, 90.0)]  # horizontal, keyway up, for the picture
FLAT_AF = 36.0  # wrench flats across flats (36 mm spanner)

# (radius, z) outline, front (thread) end at z=0
PROFILE = [
    (7.0, 0.0), (13.5, 0.0), (15.0, 1.5),            # thread lead chamfer
    (15.0, 20.0), (13.6, 20.0), (13.6, 24.0),        # M30x1.5, undercut 27.2 x 4
    (14.5, 24.0), (15.0, 24.5), (15.0, 62.0),        # front journal 30 j5, 0.5 x 45 lead-in
    (14.6, 62.0), (14.6, 64.0),                      # grinding relief
    (19.0, 64.0), (19.0, 72.0),                      # shoulder 38
    (21.5, 72.0), (22.5, 73.0), (22.5, 231.0), (21.5, 232.0),  # body 45
    (19.0, 232.0), (19.0, 240.0),                    # shoulder 38
    (14.6, 240.0), (14.6, 242.0),                    # grinding relief
    (15.0, 242.0), (15.0, 262.0),                    # rear journal 30 j5
    (12.5, 264.5), (12.5, 311.0), (11.5, 312.0),     # drive end 25 h6
    (7.0, 312.0), (6.0, 311.0), (6.0, 1.0),          # drawbar bore 12
]


def build():
    with BuildPart() as p:
        with BuildSketch(Plane.XZ):
            Polygon(*PROFILE, align=None)
        revolve(axis=Axis.Z)
    shaft = p.part

    with BuildPart() as p:
        add(shaft)
        # keyway 8 wide x 4 deep, 32 long, on the drive end
        with BuildSketch(Plane.YZ.offset(12.5 - 4.0)):
            with Locations((0, 288)):
                SlotCenterToCenter(24, 8, rotation=90)
        extrude(amount=10, mode=Mode.SUBTRACT)
        # wrench flat pair, 36 A/F x 30 long: hold the shaft here to torque the front locknut
        for sx in (1, -1):
            with Locations(Pos(sx * (FLAT_AF / 2 + 5), 0, 90)):
                Box(10, 60, 30, mode=Mode.SUBTRACT)
    return p.part


if __name__ == "__main__":
    print(save(build(), NAME, sys.argv[1] if len(sys.argv) > 1 else "out"))
