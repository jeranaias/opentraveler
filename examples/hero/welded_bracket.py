"""Welded clevis bracket (S355 / A572-50 plate), three plate types.

150 x 120 x 10 base with two 11 x 20 slots (9 mm centre-to-centre) and two Ø11
holes for M10. Two 10 mm lug plates stand on it 30 apart (the clevis gap), each
60 wide with a 30 radius head; the 20 H8 pin bore runs through both lugs,
line-bored after welding, its axis 90 above the base underside and parallel to
it. An 8 mm gusset braces each lug on its outside face, with an 8 mm cope at
the heel so the lug-to-base weld runs through. Fillet welds z6 (lugs to base,
both faces) and z5 (gussets to base and to lugs, both faces) are modelled as
beads.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from build123d import (Align, Box, BuildPart, BuildSketch, Circle, Cylinder, Location, Locations, Mode,
                       Pos, SlotCenterToCenter, add, extrude)

try:
    from _common import prism, save, valid
except ImportError:
    _HERE = str(Path(__file__).resolve().parent)
    if _HERE not in sys.path:
        sys.path.append(_HERE)
    from _common import prism, save, valid

NAME = "welded_bracket"
VIEW = (1.15, -1.0, 1.05)

TB, TL, TG = 10.0, 10.0, 8.0     # base, lug and gusset plate
BASE_L, BASE_W = 150.0, 120.0
GAP = 30.0                       # clevis gap between the lugs
LUG_W, LUG_R = 60.0, 30.0        # lug width along X, head radius
PIN_Z, PIN_R = 90.0, 10.0        # pin axis height above the base underside, Ø20 H8 nominal
PIN_DIA_NOM = PIN_R * 2.0
PIN_TOL_H8 = (0.0, 0.033)        # 20.000..20.033 mm H8 bore tolerance band
SLOT_CC, SLOT_W = 9.0, 11.0      # 11 wide x 20 overall slot (9 mm centre-to-centre)
SLOT_LEN = SLOT_CC + SLOT_W
FIXING_HOLE_DIA = 11.0           # Ø11 clearance holes for M10
FIXING_HOLE_R = FIXING_HOLE_DIA / 2.0
G_LEG, G_H, COPE, TOE = 30.0, 55.0, 8.0, 6.0
W_LUG, W_GUS = 6.0, 5.0          # fillet weld legs
G_WELD_TOP = 56.0                # gusset-to-lug weld stops below the gusset tip
Y_IN, Y_OUT = GAP / 2, GAP / 2 + TL  # lug inside and outside faces (|y|)

METADATA = {
    "name": NAME,
    "units": "mm",
    "material": "S355JR / ASTM A572 Gr 50 plate",
    "tolerances": {
        "pin_bore_dia_mm": {
            "nominal": PIN_DIA_NOM,
            "fit": "H8",
            "plus": PIN_TOL_H8[1],
            "minus": PIN_TOL_H8[0],
            "range_mm": [PIN_DIA_NOM - PIN_TOL_H8[0], PIN_DIA_NOM + PIN_TOL_H8[1]],
        }
    },
}


def _gusset_slant_z(u: float) -> float:
    """Z coordinate of the gusset's slanted edge at horizontal offset u from the lug face."""
    return TB + G_H - (G_H - TOE) * (u / G_LEG)


assert G_WELD_TOP < _gusset_slant_z(W_GUS), (
    f"G_WELD_TOP ({G_WELD_TOP}) must stay below gusset slant ({_gusset_slant_z(W_GUS):.3f}) at bead toe"
)


def _gusset(s):
    """Gusset on the outside of the lug at y = s * Y_OUT, in the YZ plane at x = 0."""
    pts = [(COPE, TB), (G_LEG, TB), (G_LEG, TB + TOE), (0.0, TB + G_H), (0.0, TB + COPE)]
    return prism([(-TG / 2, s * (Y_OUT + u), z) for u, z in pts], (TG, 0, 0))


def build():
    assert G_WELD_TOP < _gusset_slant_z(W_GUS)
    with BuildPart() as p:
        Box(BASE_L, BASE_W, TB, align=(Align.CENTER, Align.CENTER, Align.MIN))
        for s in (1, -1):
            # lug: straight sides up to the pin axis, full-radius head
            with Locations(Pos(0, s * (Y_IN + TL / 2), TB)):
                Box(LUG_W, TL, PIN_Z - TB, align=(Align.CENTER, Align.CENTER, Align.MIN))
            with Locations(Location((0, s * (Y_IN + TL / 2), PIN_Z), (90, 0, 0))):
                Cylinder(LUG_R, TL)
            add(_gusset(s))
            # lug to base, both faces of the lug, full lug width
            for yf, d in ((Y_IN, -1), (Y_OUT, 1)):
                y = s * yf
                dy = s * d * W_LUG
                add(prism([(-LUG_W / 2, y, TB), (-LUG_W / 2, y + dy, TB), (-LUG_W / 2, y, TB + W_LUG)], (LUG_W, 0, 0)))
            # gusset to base (along Y, cope to toe) and gusset to lug (along Z, cope to top), both gusset faces
            for xf in (-TG / 2, TG / 2):
                dx = W_GUS if xf > 0 else -W_GUS
                y0 = s * (Y_OUT + COPE)
                add(prism([(xf, y0, TB), (xf + dx, y0, TB), (xf, y0, TB + W_GUS)], (0, s * (G_LEG - COPE), 0)))
                y = s * Y_OUT
                add(prism([(xf, y, TB + COPE), (xf + dx, y, TB + COPE), (xf, y + s * W_GUS, TB + COPE)],
                          (0, 0, G_WELD_TOP - TB - COPE)))
    part = p.part

    with BuildPart() as p:
        add(part)
        # 20 H8 pin bore through both lugs (line-bored after welding)
        with Locations(Location((0, 0, PIN_Z), (90, 0, 0))):
            Cylinder(PIN_R, 2 * Y_OUT + 2, mode=Mode.SUBTRACT)
        # base fixing: two 11 x 20 slots at the front, two Ø11 holes at the back, clear of lugs and gussets
        with BuildSketch(Pos(0, 0, TB)):
            with Locations((55, 40), (55, -40)):
                SlotCenterToCenter(SLOT_CC, SLOT_W)
            with Locations((-55, 40), (-55, -40)):
                Circle(FIXING_HOLE_R)
        extrude(amount=-TB, mode=Mode.SUBTRACT)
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
