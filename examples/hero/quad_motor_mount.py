"""Arm-end motor mount for a 16 mm carbon arm tube (7075-T6).

One block: a split clamp round the tube with a 4 mm motor plate as its top face.
The tube runs along X in a 16.00 H8 through bore; it is flush with the clamp's end
face, and the motor axis (Z) stands 13.5 mm past that face, square to the tube.
The motor plate is a 32 mm disc over the tube end that runs back as the full
22 mm width of the clamp, blended in plan by R4 and under the overhang by R3, so
motor thrust goes straight down into the clamp walls. The clamp is split by a
1.5 slot underneath; a 16 mm wide tab below the bore carries two M3 cap screws
across the slot, counterbored on +Y and tapped in the far ear.

Motor pattern: M3 clearance on 16 and 19 mm PCDs (X pattern), 8 mm shaft
clearance. All four screw heads sit clear of the clamp end face underneath.

Machining, three setups on a 4-axis VMC: Op10 vise, top (seat, outline, motor
holes); Op20 flipped, bottom (clamp profile, tab, slot, underside blend); Op30
seat face down on a fixture plate on the rotary, bolted through the motor holes,
indexing to the back face for the 16 H8 bore and to each side for the clamp
screws, so the bore is made square to the seat it is toleranced to.
"""

from __future__ import annotations

import logging
import math
import sys

from build123d import (BuildPart, BuildSketch, Circle, CounterBoreHole, Hole, Location, Locations, Mode,
                       Plane, Pos, Rectangle, add, chamfer, extrude, fillet)

from _common import gtype, near, save, try_op

LOG = logging.getLogger(__name__)

NAME = "quad_motor_mount"
VIEW = (-1.0, 1.25, 1.1)

SEAT = (0.0, 0.0)            # motor axis (Z); seat face at Z = 0
R_PLATE, PLATE_T = 16.0, 4.0
TUBE_R, WALL = 8.0, 3.0
RING_R = TUBE_R + WALL       # 11
HALF_W = RING_R              # clamp body half width (22 wide)
TUBE_Z = -PLATE_T - 1.5 - TUBE_R   # -13.5: 5.5 of metal over the bore
X1 = -13.5                   # clamp end face (tube end)
X0 = X1 - 28.0               # clamp back face
PLAN_R = 4.0                 # plate-to-clamp blend in plan
UNDER_R = 3.0                # plate underside to clamp end face
TAB_W, TAB_B = 16.0, -32.0   # clamp screw tab below the bore
SLOT_W = 1.5
SCREW_Z = -26.0
SCREW_X = (X0 + 7.0, X1 - 7.0)
CB_R, CB_D = 3.0, 3.2        # M3 SHCS counterbore 6.0 x 3.2
CLEAR_R, TAP_R = 1.7, 1.25   # M3 clearance 3.4, M3 tap drill 2.5

# Motor pattern, every length in mm: M3 clearance holes on a 16 mm PCD (radius
# 8.0 mm) and a 19 mm PCD (radius 9.5 mm), two screws per PCD 180 deg apart, with
# an 8 mm shaft clearance bore on the motor axis.
PCD1_R = 8.0                 # mm - first motor PCD radius (16 mm PCD)
PCD2_R = 9.5                 # mm - second motor PCD radius (19 mm PCD)
PCD1_START_DEG = 45.0        # deg - first PCD start angle
PCD2_START_DEG = 135.0       # deg - second PCD start angle
SHAFT_CLEAR_R = 4.0          # mm - 8 mm motor shaft clearance radius

# Metadata for downstream drawing/inspection consumers: documents the 16/19 mm
# PCD intent so the pattern is never re-derived from bare literals.
MOTOR_PATTERN_SPEC = {
    "units": "mm",
    "pcd_diameters": (2 * PCD1_R, 2 * PCD2_R),      # (16.0, 19.0) mm
    "start_angles_deg": (PCD1_START_DEG, PCD2_START_DEG),
    "screws_per_pcd": 2,
    "shaft_clearance_diameter": 2 * SHAFT_CLEAR_R,  # 8.0 mm
}


def _fillet_any(edges, radii):
    """Fillet `edges` with the first radius OCCT accepts.

    An empty edge set is a deliberate no-op and returns None quietly. A non-empty
    edge set on which every radius fails is a geometric defect, not a no-op: it is
    logged at WARNING (edge count, radii tried, last OCCT error) so try_op and the
    drawing reviewer can tell the two apart (REM-OT-2210). The return value stays
    None so existing callers keep their fallback path.
    """
    if not edges:
        return None
    last = None
    for r in radii:
        try:
            return fillet(edges, r)
        except Exception as exc:  # noqa: BLE001
            last = exc
            continue
    LOG.warning("fillet failed on %d edge(s) at every radius %s: %r",
                len(edges), list(radii), last)
    return None


def _along_x(e) -> bool:
    d = e.end_point() - e.start_point() if hasattr(e, "end_point") else None
    return gtype(e) == "LINE" and d is not None and abs(d.X) > 1.0 and abs(d.Y) < 1e-6 and abs(d.Z) < 1e-6


def build():
    yz = Plane(origin=(X0, 0, 0), x_dir=(0, 1, 0), z_dir=(1, 0, 0))   # local (u, v) = (Y, Z)
    with BuildPart() as p:
        # clamp body: square shoulders up to the seat, round under the tube, screw tab below
        with BuildSketch(yz):
            with Locations((0, TUBE_Z / 2)):
                Rectangle(2 * HALF_W, -TUBE_Z)
            with Locations((0, TUBE_Z)):
                Circle(RING_R)
            with Locations((0, (TUBE_Z + TAB_B) / 2)):
                Rectangle(TAB_W, TUBE_Z - TAB_B)
        extrude(amount=X1 - X0)
        # motor plate: 32 disc over the tube end, running back as the full clamp width
        with BuildSketch(Pos(0, 0, -PLATE_T)):
            with Locations(SEAT):
                Circle(R_PLATE)
            with Locations(((X0 - 6.0) / 2, 0)):
                Rectangle(-6.0 - X0, 2 * HALF_W)
        extrude(amount=PLATE_T)
    part = p.part

    # plan blend where the disc leaves the clamp sides
    x_join = -math.sqrt(R_PLATE ** 2 - HALF_W ** 2)

    def plan_blend(s):
        edges = [e for e in s.edges() if near(abs(e.center().Y), HALF_W, 0.05) and near(e.center().X, x_join, 0.05)
                 and near(e.center().Z, -PLATE_T / 2, 0.05)]
        return fillet(edges, PLAN_R) if len(edges) == 2 else None
    part = try_op(plan_blend, part, "plan blend")

    # plate underside into the clamp end face
    def under_blend(s):
        edges = [e for e in s.edges() if near(e.center().X, X1, 0.05) and near(e.center().Z, -PLATE_T, 0.05)
                 and abs(e.center().Y) < 1.0]
        return _fillet_any(edges, (UNDER_R, 2.5, 2.0)) if edges else None
    part = try_op(under_blend, part, "underside blend")

    # tab roots into the ring (inside corners) and the tab's bottom corners
    z_root = TUBE_Z - math.sqrt(RING_R ** 2 - (TAB_W / 2) ** 2)

    def tab_roots(s):
        edges = [e for e in s.edges() if _along_x(e) and near(abs(e.center().Y), TAB_W / 2, 0.05)
                 and near(e.center().Z, z_root, 0.05)]
        return _fillet_any(edges, (2.0, 1.5)) if len(edges) == 2 else None
    part = try_op(tab_roots, part, "tab roots")

    def tab_corners(s):
        edges = [e for e in s.edges() if _along_x(e) and near(abs(e.center().Y), TAB_W / 2, 0.05)
                 and near(e.center().Z, TAB_B, 0.05)]
        return _fillet_any(edges, (1.5, 1.0)) if len(edges) == 2 else None
    part = try_op(tab_corners, part, "tab corners")

    # 0.5 edge break round the whole seat outline (not the holes: they are cut after)
    part = try_op(lambda s: chamfer([e for e in s.edges() if near(e.center().Z, 0.0, 0.01)
                                     and near(e.start_point().Z, 0.0, 0.01)], 0.5), part, "seat chamfer")

    with BuildPart() as p:
        add(part)
        # 16 H8 tube bore, through
        with Locations(Location((X0, 0, TUBE_Z), (0, -90, 0))):
            Hole(TUBE_R, depth=X1 - X0)
        # clamp slot: from the bore down through the tab
        with BuildSketch(yz):
            with Locations((0, (TUBE_Z + TAB_B) / 2 - 0.5)):
                Rectangle(SLOT_W, TUBE_Z - TAB_B + 1.0)
        extrude(amount=X1 - X0, mode=Mode.SUBTRACT)
        # two M3 cap screws across the slot: counterbored clearance in the +Y ear, tapped in the -Y ear
        for x in SCREW_X:
            with Locations(Location((x, TAB_W / 2, SCREW_Z), (-90, 0, 0))):
                CounterBoreHole(CLEAR_R, CB_R, CB_D, depth=TAB_W / 2)
            with Locations(Location((x, -TAB_W / 2, SCREW_Z), (90, 0, 0))):
                Hole(TAP_R, depth=TAB_W / 2)
        # motor pattern: M3 clearance on the 16 and 19 mm PCDs, 8 mm shaft clearance
        pts = []
        for r, start in ((PCD1_R, PCD1_START_DEG), (PCD2_R, PCD2_START_DEG)):
            for k in range(2):
                a = math.radians(start + 180 * k)
                pts.append(Pos(SEAT[0] + r * math.cos(a), SEAT[1] + r * math.sin(a), 0))
        with Locations(*pts):
            Hole(1.6, depth=PLATE_T)
        with Locations(Pos(SEAT[0], SEAT[1], 0)):
            Hole(SHAFT_CLEAR_R, depth=PLATE_T)
    return p.part


if __name__ == "__main__":
    print(save(build(), NAME, sys.argv[1] if len(sys.argv) > 1 else "out"))
