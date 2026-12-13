"""Flanged pump coupling hub (316 stainless).

120 flange with six 11 holes on a 95 PCD and two M10 jacking holes, 60 h7
spigot, a face O-ring groove for a 2.62 section ring (ID 66.0, width 3.6,
depth 2.0), 25 H7 bore with an 8 JS9 keyway (t2 3.3), M8 set screw over the key,
70 hub with chamfers. Turned in two operations, holes and keyway on a mill/broach.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

from build123d import (Axis, Box, BuildPart, BuildSketch, Hole, Location, Locations, Mode,
                       Plane, Polygon, Pos, add, revolve)

try:
    from _common import save, valid
except ImportError:
    _HERE = str(Path(__file__).resolve().parent)
    if _HERE not in sys.path:
        sys.path.append(_HERE)
    from _common import save, valid

NAME = "pump_hub"
VIEW = (0.3, -1.0, 1.7)  # keyway on the far side of the bore, seen end-on
RENDER_ROTATE = [(Axis.X, 180.0)]  # show the sealing face (degrees around Axis.X)

BORE_R = 12.5
HUB_OUTER_R = 35.0
SET_SCREW_MARGIN = 0.5
SET_SCREW_DEPTH = HUB_OUTER_R - BORE_R + SET_SCREW_MARGIN
assert SET_SCREW_DEPTH > HUB_OUTER_R - BORE_R, "set screw must break through into the bore"

METADATA = {
    "name": NAME,
    "units": "mm",
    "material": "316 stainless steel",
    "tolerances": {
        "bore_dia_mm": {"nominal": 25.0, "fit": "H7", "plus": 0.021, "minus": 0.0},
        "spigot_dia_mm": {"nominal": 60.0, "fit": "h7", "plus": 0.0, "minus": 0.030},
        "keyway_width_mm": {"nominal": 8.0, "fit": "JS9", "plus": 0.018, "minus": 0.018},
    },
}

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
    if not valid(hub) or hub.volume <= 0:
        raise RuntimeError(f"{NAME}: invalid revolved hub solid")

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
        # M8 set screw over the key (tap drill 6.8), radial at z=40, breakthroughs bore wall by SET_SCREW_MARGIN
        with Locations(Location((0, -HUB_OUTER_R, 40), (90, 0, 0))):
            Hole(3.4, depth=SET_SCREW_DEPTH)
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
    out_dir = _resolve_out_dir(sys.argv[1] if len(sys.argv) > 1 else None)
    step_path = save(build(), NAME, out_dir)
    (out_dir / f"{NAME}.meta.json").write_text(json.dumps(METADATA, indent=2) + "\n", encoding="utf-8")
    print(step_path)
