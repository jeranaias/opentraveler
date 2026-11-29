"""6-DOF robot arm elbow link bracket (6061-T6).

Bearing boss with a 6204 seat (47 H7 x 15 deep, 38 shoulder bore), a motor/reducer
pilot boss with a counterbored M5 bolt circle, two lightening pockets with R6
corners (10 mm end mill), raised hubs blended into the web with R2 fillets.
"""

from __future__ import annotations

import sys

from build123d import (BuildPart, Kind, add, offset, BuildSketch, Circle, CounterBoreHole, Hole, Locations,
                       Mode, Polygon, PolarLocations, Pos, chamfer, extrude, fillet)

from _common import gtype, inset_polygon, near, save, tangent_hull, try_op

NAME = "robot_elbow_bracket"
VIEW = (1.0, -1.15, 1.35)

A, RA = (0.0, 0.0), 36.0      # bearing boss
B, RB = (150.0, 0.0), 32.0    # pilot boss
HUB_RA, HUB_RB = 33.0, 29.0   # raised hubs, inset 3 from the boss edge
WEB_T = 16.0
HUB_T = 28.0
POCKET_D, POCKET_R = 10.0, 3.0
_T = [(39.0, 30.0), (77.5, 30.0), (116.0, 30.0)]          # top nodes
_B = [(39.0, -30.0), (58.25, -30.0), (96.75, -30.0), (116.0, -30.0)]  # bottom nodes
TRUSS = [
    [_T[0], _B[0], _B[1]], [_T[0], _B[1], _T[1]], [_T[1], _B[1], _B[2]],
    [_T[1], _B[2], _T[2]], [_T[2], _B[2], _B[3]],
]


def build():
    with BuildPart() as p:
        with BuildSketch():
            Circle(RA)
            with Locations(B):
                Circle(RB)
            Polygon(*tangent_hull(A, RA, B, RB), align=None)
        extrude(amount=WEB_T)
        with BuildSketch():
            Circle(HUB_RA)
            with Locations(B):
                Circle(HUB_RB)
        extrude(amount=HUB_T)
    part = p.part

    # blend hubs into the web (concave edges at the web top) and break outer edges
    def blend(s):  # full-circle concave edges where the hubs meet the web
        edges = [e for e in s.edges() if near(e.center().Z, WEB_T, 0.01) and gtype(e) == "CIRCLE"
                 and (near(e.radius, HUB_RA, 0.01) or near(e.radius, HUB_RB, 0.01))]
        return fillet(edges, 2.5) if edges else None
    part = try_op(blend, part, "hub blend")

    def break_top(s):  # R1.5 on the outer profile at the web top
        edges = [e for e in s.edges() if near(e.center().Z, WEB_T, 0.01)
                 and not (gtype(e) == "CIRCLE" and (near(e.radius, HUB_RA + 2.5, 0.05) or near(e.radius, HUB_RB + 2.5, 0.05)))]
        return fillet(edges, 1.5) if edges else None
    part = try_op(break_top, part, "outer profile fillet")

    def break_bottom(s):
        edges = [e for e in s.edges() if near(e.center().Z, 0.0, 0.01)]
        return chamfer(edges, 1.0)
    part = try_op(break_bottom, part, "bottom chamfer")

    with BuildPart() as p:
        add(part)
        # truss lightening pockets that follow the load path between the bores:
        # Warren pattern, 6 mm ribs, R3 corners, 10 deep, 6 mm floor
        with BuildSketch(Pos(0, 0, WEB_T)):
            for tri in TRUSS:
                Polygon(*inset_polygon(tri, 3.0 + POCKET_R), align=None)
            offset(amount=POCKET_R, kind=Kind.ARC)
        extrude(amount=-POCKET_D, mode=Mode.SUBTRACT)
    part = p.part

    def floor_fillet(s):
        edges = [e for e in s.edges() if near(e.center().Z, WEB_T - POCKET_D, 0.01)]
        return fillet(edges, 2.0) if edges else None
    part = try_op(floor_fillet, part, "pocket floor fillet")

    with BuildPart() as p:
        add(part)
        # 6204 bearing seat + shoulder bore
        with Locations(Pos(0, 0, HUB_T)):
            Hole(23.5, depth=15)
        with Locations(Pos(0, 0, HUB_T)):
            Hole(19.0, depth=HUB_T + 1)
        # M4 bearing cover holes (tap drill 3.3 x 10)
        with Locations(Pos(0, 0, HUB_T)):
            with PolarLocations(30, 4, start_angle=45):
                Hole(1.65, depth=10)
        # reducer pilot bore and counterbored M5 bolt circle
        with Locations(Pos(B[0], B[1], HUB_T)):
            Hole(15.0, depth=HUB_T + 1)
        with Locations(Pos(B[0], B[1], HUB_T)):
            with PolarLocations(22, 6, start_angle=30):
                CounterBoreHole(2.75, 4.75, 5.5, depth=HUB_T + 1)
    return p.part


if __name__ == "__main__":
    print(save(build(), NAME, sys.argv[1] if len(sys.argv) > 1 else "out"))
