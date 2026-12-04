"""Synthetic manufacturing nest layout example: EX-NEST-101.

Eight synthetic structural plates, brackets and gussets nested onto a 1200 x 600 x 6 mm
6061-T6 sheet with interior lightening cutouts, drill pilot holes, scribe bend lines and
a salvageable right-hand remnant. Purely synthetic data.
"""

from __future__ import annotations

from .nest import NestInput, NestPart, NestPartRef


def _rect(x: float, y: float, w: float, h: float) -> list[tuple[float, float]]:
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


def _l_bracket(x: float, y: float, w: float, h: float, leg: float) -> list[tuple[float, float]]:
    return [(x, y), (x + w, y), (x + w, y + leg), (x + leg, y + leg), (x + leg, y + h), (x, y + h)]


def _gusset(x: float, y: float, w: float, h: float, flat: float = 20.0) -> list[tuple[float, float]]:
    return [(x, y), (x + w, y), (x + w, y + flat), (x + flat, y + h), (x, y + h)]


def example_nest() -> NestInput:
    part_map = {
        "P01": NestPartRef(part_number="EX-PLT-101", revision="A", description="Deck base plate"),
        "P02": NestPartRef(part_number="EX-PLT-102", revision="A", description="Bulkhead frame"),
        "P03": NestPartRef(part_number="EX-BRK-103", revision="B", description="Corner bracket LH"),
        "P04": NestPartRef(part_number="EX-BRK-104", revision="B", description="Corner bracket RH"),
        "P05": NestPartRef(part_number="EX-GUS-105", revision="A", description="Chassis gusset A"),
        "P06": NestPartRef(part_number="EX-GUS-105", revision="A", description="Chassis gusset B"),
        "P07": NestPartRef(part_number="EX-MNT-106", revision="A", description="Motor mount plate"),
        "P08": NestPartRef(part_number="EX-COV-107", revision="A", description="Access cover"),
    }
    parts = [
        NestPart(
            nest_id="P01",
            outer=_rect(15.0, 15.0, 340.0, 260.0),
            holes=[_rect(65.0, 65.0, 90.0, 160.0), _rect(200.0, 65.0, 90.0, 160.0)],
            drills=[(35.0, 35.0, 6.5), (335.0, 35.0, 6.5), (35.0, 255.0, 6.5), (335.0, 255.0, 6.5)],
            scribes=[[(175.0, 30.0), (175.0, 260.0)]],
        ),
        NestPart(
            nest_id="P02",
            outer=_rect(15.0, 295.0, 340.0, 285.0),
            holes=[_rect(70.0, 350.0, 230.0, 175.0)],
            drills=[(35.0, 315.0, 6.5), (335.0, 315.0, 6.5), (35.0, 560.0, 6.5), (335.0, 560.0, 6.5)],
        ),
        NestPart(
            nest_id="P03",
            outer=_l_bracket(375.0, 15.0, 210.0, 240.0, 75.0),
            drills=[(400.0, 50.0, 8.5), (555.0, 50.0, 8.5), (412.0, 225.0, 8.5)],
        ),
        NestPart(
            nest_id="P04",
            outer=_rect(470.0, 110.0, 150.0, 150.0),
            holes=[_rect(505.0, 145.0, 80.0, 80.0)],
            drills=[(488.0, 128.0, 5.5), (602.0, 128.0, 5.5), (488.0, 242.0, 5.5), (602.0, 242.0, 5.5)],
        ),
        NestPart(
            nest_id="P05",
            outer=_gusset(375.0, 295.0, 175.0, 175.0),
            drills=[(405.0, 325.0, 6.5), (520.0, 325.0, 6.5), (405.0, 440.0, 6.5)],
        ),
        NestPart(
            nest_id="P06",
            outer=_rect(570.0, 295.0, 200.0, 130.0),
            holes=[_rect(615.0, 330.0, 110.0, 60.0)],
            drills=[(590.0, 315.0, 5.5), (750.0, 315.0, 5.5)],
        ),
        NestPart(
            nest_id="P07",
            outer=_rect(640.0, 15.0, 220.0, 245.0),
            holes=[_rect(695.0, 80.0, 110.0, 115.0)],
            drills=[(665.0, 40.0, 8.5), (835.0, 40.0, 8.5), (665.0, 235.0, 8.5), (835.0, 235.0, 8.5)],
            scribes=[[(660.0, 137.5), (685.0, 137.5)]],
        ),
        NestPart(
            nest_id="P08",
            outer=_rect(570.0, 445.0, 290.0, 135.0),
            drills=[(590.0, 465.0, 4.5), (840.0, 465.0, 4.5), (590.0, 560.0, 4.5), (840.0, 560.0, 4.5)],
        ),
    ]
    return NestInput(
        nest_id="EX-NEST-101",
        revision="A",
        description="Chassis plate CNC router nest - Sheet 1",
        project="EXAMPLE CART",
        material_code="6061-T6",
        stock_length_mm=1200.0,
        stock_width_mm=600.0,
        stock_thickness_mm=6.0,
        margin_mm=10.0,
        kerf_mm=6.0,
        bridge_tab_mm=4.0,
        process="cnc_router",
        part_map=part_map,
        parts=parts,
        notes=[
            "VACUUM HOLD-DOWN PLUS 4 MM HOLDING TABS ON PARTS UNDER 200 CM2.",
            "DEBURR ALL CUT EDGES AND TAG EACH PART WITH NEST CODE BEFORE REMOVAL.",
        ],
    )
