"""CNC spindle shaft (42CrMo4 / 4140, hardened and ground journals).

Front and rear 30 j5 bearing journals with grinding reliefs, M30x1.5 locknut
thread with a thread undercut, 38 shoulders, 45 body with a 36 A/F wrench flat pair (hold for the locknut),
25 h6 drive end with an 8 x 4 end-milled keyway, 12 through bore for the drawbar.
Axis is Z; turned between centres, keyway and flats milled in a second operation.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from build123d import (Axis, BuildPart, BuildSketch, Box, Locations, Mode, Plane, Polygon, Pos,
                       SlotCenterToCenter, add, extrude, revolve)

try:
    from _common import save, valid
except ImportError:
    _HERE = str(Path(__file__).resolve().parent)
    if _HERE not in sys.path:
        sys.path.append(_HERE)
    from _common import save, valid

NAME = "spindle_shaft"
VIEW = (1.25, -1.0, 1.05)
# Sequential rotations in DEGREES: first +180 deg around Axis.Z, then +90 deg around Axis.Y,
# orienting the shaft horizontal along +X with the +X keyway facing +Z (up).
RENDER_ROTATE = [(Axis.Z, 180.0), (Axis.Y, 90.0)]
FLAT_AF = 36.0  # wrench flats across flats (36 mm spanner)
FLAT_LEN = 30.0
KEYWAY_W = 8.0
KEYWAY_DEPTH = 4.0
KEYWAY_CC = 24.0  # 24 mm centre-to-centre + 8 mm width = 32 mm overall length
DRIVE_END_R = 12.5

METADATA = {
    "name": NAME,
    "units": "mm",
    "material": "42CrMo4 (AISI 4140)",
    "dims": {
        "flat_af_mm": FLAT_AF,
        "flat_length_mm": FLAT_LEN,
        "keyway_width_mm": KEYWAY_W,
        "keyway_depth_mm": KEYWAY_DEPTH,
        "keyway_length_mm": KEYWAY_CC + KEYWAY_W,
        "drive_end_dia_mm": DRIVE_END_R * 2,
    },
}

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
    if not valid(shaft) or shaft.volume <= 0:
        raise RuntimeError(f"{NAME}: invalid revolved shaft solid")

    with BuildPart() as p:
        add(shaft)
        # keyway 8 wide x 4 deep, 32 long, on the drive end
        with BuildSketch(Plane.YZ.offset(DRIVE_END_R - KEYWAY_DEPTH)):
            with Locations((0, 288)):
                SlotCenterToCenter(KEYWAY_CC, KEYWAY_W, rotation=90)
        extrude(amount=10, mode=Mode.SUBTRACT)
        # wrench flat pair, 36 A/F x 30 long: hold the shaft here to torque the front locknut
        for sx in (1, -1):
            with Locations(Pos(sx * (FLAT_AF / 2 + 5), 0, 90)):
                Box(10, 60, FLAT_LEN, mode=Mode.SUBTRACT)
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
