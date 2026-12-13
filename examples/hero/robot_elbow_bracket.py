"""6-DOF robot arm elbow link bracket (6061-T6).

Bearing boss with a 6204 seat (47 H7 x 15 deep, 38 shoulder bore), a motor/reducer
pilot boss with a counterbored M5 bolt circle, Warren truss pockets with R3
corners (6 mm end mill), raised hubs blended into the web with R2.5 fillets.
"""

from __future__ import annotations

import sys
from pathlib import Path

from build123d import (BuildPart, Kind, add, offset, BuildSketch, Circle, CounterBoreHole, Hole, Locations,
                       Mode, Polygon, PolarLocations, Pos, chamfer, extrude, fillet)

try:
    from _common import gtype, inset_polygon, near, save, tangent_hull, try_op, valid
except ImportError:
    _HERE = str(Path(__file__).resolve().parent)
    if _HERE not in sys.path:
        sys.path.append(_HERE)
    from _common import gtype, inset_polygon, near, save, tangent_hull, try_op, valid

NAME = "robot_elbow_bracket"
VIEW = (1.0, -1.15, 1.35)

A, RA = (0.0, 0.0), 36.0      # bearing boss
B, RB = (150.0, 0.0), 32.0    # pilot boss
HUB_RA, HUB_RB = 33.0, 29.0   # raised hubs, inset 3 from the boss edge
WEB_T = 16.0
HUB_T = 28.0
POCKET_D, POCKET_R = 10.0, 3.0
# build123d Hole / CounterBoreHole take radii (half the nominal diameters):
SEAT_DIA = 47.0               # 6204 bearing seat Ø47 H7
SHOULDER_DIA = 38.0           # shoulder bore Ø38
M4_TAP_DRILL_DIA = 3.3        # M4x0.7 tap drill Ø3.3
PILOT_BORE_DIA = 30.0         # reducer pilot Ø30 H7
M5_CLEAR_DIA = 5.5            # M5 close-fit clearance Ø5.5
M5_CBORE_DIA = 9.5            # M5 SHCS counterbore Ø9.5 (DIN 912 head Ø8.5)
M5_CBORE_DEPTH = 5.5

_T = [(39.0, 30.0), (77.5, 30.0), (116.0, 30.0)]          # top nodes
_B = [(39.0, -30.0), (58.25, -30.0), (96.75, -30.0), (116.0, -30.0)]  # bottom nodes
TRUSS = [
    [_T[0], _B[0], _B[1]], [_T[0], _B[1], _T[1]], [_T[1], _B[1], _B[2]],
    [_T[1], _B[2], _T[2]], [_T[2], _B[2], _B[3]],
]


def _pocket_floor_edges(s):
    floor_z = WEB_T - POCKET_D
    z_edges = [e for e in s.edges() if near(e.center().Z, floor_z, 0.01)]
    if not z_edges:
        return []
    face_info = [
        (
            near(f.center().Z, floor_z, 0.01) and f.normal_at().Z > 0.99,
            abs(f.normal_at().Z) < 0.01,
            [fe.wrapped for fe in f.edges()],
        )
        for f in s.faces()
    ]
    out = []
    for e in z_edges:
        ew = e.wrapped
        adj = [(is_floor, is_wall) for is_floor, is_wall, fw in face_info if any(w.IsSame(ew) for w in fw)]
        if any(is_floor for is_floor, _ in adj) and any(is_wall for _, is_wall in adj):
            out.append(e)
    return out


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
        edges = _pocket_floor_edges(s)
        return fillet(edges, 2.0) if edges else None
    part = try_op(floor_fillet, part, "pocket floor fillet")

    with BuildPart() as p:
        add(part)
        # 6204 bearing seat (Ø47 H7) + shoulder bore (Ø38) — Hole expects radius
        with Locations(Pos(0, 0, HUB_T)):
            Hole(SEAT_DIA / 2, depth=15)
        with Locations(Pos(0, 0, HUB_T)):
            Hole(SHOULDER_DIA / 2, depth=HUB_T + 1)
        # M4 bearing cover holes (tap drill Ø3.3 x 10)
        with Locations(Pos(0, 0, HUB_T)):
            with PolarLocations(30, 4, start_angle=45):
                Hole(M4_TAP_DRILL_DIA / 2, depth=10)
        # reducer pilot bore (Ø30 H7) and counterbored M5 bolt circle
        with Locations(Pos(B[0], B[1], HUB_T)):
            Hole(PILOT_BORE_DIA / 2, depth=HUB_T + 1)
        with Locations(Pos(B[0], B[1], HUB_T)):
            with PolarLocations(22, 6, start_angle=30):
                CounterBoreHole(M5_CLEAR_DIA / 2, M5_CBORE_DIA / 2, M5_CBORE_DEPTH, depth=HUB_T + 1)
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
