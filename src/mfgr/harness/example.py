"""Synthetic example wire harness: EX-HRN-504 for the synthetic Example Cart control box.

Two electrical isolation domains (24 V drive power and 5 V logic / CAN sensor bus), four keyed
connectors (J1 Main Controller — mixed-domain controller with PWR_24V pins 1-5 and SIG_5V
pins 6-10 segregated into separate bundles B1/B2, P2 Battery Pack, P3 Drive Actuator, P4 Wheel
Encoder), one inline ground splice (SP1), 12 wires (W01-W12, including shielded twisted CAN pair
W10-W11 plus drain conductor W12 bound to shield group SH1), and two segregated bundles (B1/B2)
with breakout nodes (BK1/BK2), branch wire-routing lists, clamp points, and keep-out EZ1.
Purely synthetic data.
"""

from __future__ import annotations

from .model import (
    Bulkhead,
    Bundle,
    BundleBranch,
    ClampPoint,
    Connector,
    Domain,
    ExclusionZone,
    HarnessSpec,
    Pin,
    Splice,
    Wire,
)


def example_harness() -> HarnessSpec:
    """Build the clean synthetic reference harness EX-HRN-504 (12 wires, 2 segregated bundles)."""
    return HarnessSpec(
        part_number="EX-HRN-504",
        revision="A",
        description="Control & sensor wiring harness",
        project="EXAMPLE CART",
        domains=[
            Domain(id="PWR_24V", name="24V Drive Power", nominal_voltage_v=24.0,
                   return_topology="isolated return", min_separation_mm=25.0,
                   segregated_from=["SIG_5V"]),
            Domain(id="SIG_5V", name="5V Logic & CAN", nominal_voltage_v=5.0,
                   return_topology="single-point GND", min_separation_mm=25.0,
                   segregated_from=["PWR_24V"]),
        ],
        connectors=[
            Connector(
                id="J1", name="Main Controller", part_number="EX-CON-DT12A", mpn="DT06-12SA",
                family="DT-SERIES", gender="plug", key_code="A", cavity_count=12,
                mating_with="EX-PCB-502", domain="PWR_24V", bay="CONTROL BOX",
                station_mm=0.0, formboard_xy=(0.0, 90.0), backshell_pn="EX-BKS-DT12", mass_g=24.0,
                pins=[
                    Pin(pin="1", signal="VBAT_24V", contact_pn="EX-CNT-16S", seal_pn="EX-SL-16"),
                    Pin(pin="2", signal="PWR_GND", contact_pn="EX-CNT-16S", seal_pn="EX-SL-16"),
                    Pin(pin="3", signal="DRV_POS", contact_pn="EX-CNT-16S", seal_pn="EX-SL-16"),
                    Pin(pin="4", signal="DRV_NEG", contact_pn="EX-CNT-16S", seal_pn="EX-SL-16"),
                    Pin(pin="5", signal="DRV_EN", contact_pn="EX-CNT-20S", seal_pn="EX-SL-20"),
                    Pin(pin="6", signal="ENC_5V", contact_pn="EX-CNT-20S", seal_pn="EX-SL-20"),
                    Pin(pin="7", signal="ENC_GND", contact_pn="EX-CNT-20S", seal_pn="EX-SL-20"),
                    Pin(pin="8", signal="CAN_H", contact_pn="EX-CNT-20S", seal_pn="EX-SL-20"),
                    Pin(pin="9", signal="CAN_L", contact_pn="EX-CNT-20S", seal_pn="EX-SL-20"),
                    Pin(pin="10", signal="CAN_SHLD", contact_pn="EX-CNT-20S", seal_pn="EX-SL-20"),
                    Pin(pin="11", signal="SPARE", plugged=True, seal_pn="EX-PLG-DT"),
                    Pin(pin="12", signal="SPARE", plugged=True, seal_pn="EX-PLG-DT"),
                ],
            ),
            Connector(
                id="P2", name="Battery Pack", part_number="EX-CON-DT02B", mpn="DT04-2PB",
                family="DT-SERIES", gender="receptacle", key_code="B", cavity_count=2,
                mating_with="EX-BAT-503", domain="PWR_24V", bay="BATTERY TRAY",
                station_mm=340.0, formboard_xy=(340.0, 180.0), backshell_pn="EX-BKS-DT02", mass_g=14.0,
                pins=[
                    Pin(pin="1", signal="VBAT_24V", contact_pn="EX-CNT-16P", seal_pn="EX-SL-16"),
                    Pin(pin="2", signal="PWR_GND", contact_pn="EX-CNT-16P", seal_pn="EX-SL-16"),
                ],
            ),
            Connector(
                id="P3", name="Drive Actuator", part_number="EX-CON-DT04C", mpn="DT04-4PC",
                family="DT-SERIES", gender="receptacle", key_code="C", cavity_count=4,
                mating_with="EX-DRV-310", domain="PWR_24V", bay="REAR AXLE",
                station_mm=560.0, formboard_xy=(560.0, 120.0), backshell_pn="EX-BKS-DT04", mass_g=18.0,
                pins=[
                    Pin(pin="1", signal="DRV_POS", contact_pn="EX-CNT-16P", seal_pn="EX-SL-16"),
                    Pin(pin="2", signal="DRV_NEG", contact_pn="EX-CNT-16P", seal_pn="EX-SL-16"),
                    Pin(pin="3", signal="DRV_EN", contact_pn="EX-CNT-20P", seal_pn="EX-SL-20"),
                    Pin(pin="4", signal="DRV_GND", contact_pn="EX-CNT-16P", seal_pn="EX-SL-16"),
                ],
            ),
            Connector(
                id="P4", name="Wheel Encoder", part_number="EX-CON-DT06D", mpn="DT04-6PD",
                family="DT-SERIES", gender="receptacle", key_code="D", cavity_count=6,
                mating_with="EX-ENC-320", domain="SIG_5V", bay="FRONT AXLE",
                station_mm=520.0, formboard_xy=(520.0, 0.0), backshell_pn="EX-BKS-DT06", mass_g=16.0,
                pins=[
                    Pin(pin="1", signal="ENC_5V", contact_pn="EX-CNT-20P", seal_pn="EX-SL-20"),
                    Pin(pin="2", signal="ENC_GND", contact_pn="EX-CNT-20P", seal_pn="EX-SL-20"),
                    Pin(pin="3", signal="CAN_H", contact_pn="EX-CNT-20P", seal_pn="EX-SL-20"),
                    Pin(pin="4", signal="CAN_L", contact_pn="EX-CNT-20P", seal_pn="EX-SL-20"),
                    Pin(pin="5", signal="CAN_SHLD", contact_pn="EX-CNT-20P", seal_pn="EX-SL-20"),
                    Pin(pin="6", signal="SPARE", plugged=True, seal_pn="EX-PLG-DT"),
                ],
            ),
        ],
        splices=[
            Splice(id="SP1", name="24V Return Splice", part_number="EX-SPL-16B", mpn="D-436-38",
                   splice_type="inline", domain="PWR_24V", bundle_id="B1",
                   formboard_xy=(260.0, 120.0), station_mm=260.0, mass_g=2.5),
        ],
        wires=[
            Wire(id="W01", from_ref="J1", from_pin="1", to_ref="P2", to_pin="1",
                 domain="PWR_24V", signal="VBAT_24V", gauge_awg=16, color="RD",
                 spec="M22759/32", length_mm=430.0, bundle_id="B1", part_number="EX-WR-16RD"),
            Wire(id="W02", from_ref="J1", from_pin="2", to_ref="SP1",
                 domain="PWR_24V", signal="PWR_GND", gauge_awg=16, color="BK",
                 spec="M22759/32", length_mm=275.0, bundle_id="B1", part_number="EX-WR-16BK"),
            Wire(id="W03", from_ref="SP1", to_ref="P2", to_pin="2",
                 domain="PWR_24V", signal="PWR_GND", gauge_awg=16, color="BK",
                 spec="M22759/32", length_mm=155.0, bundle_id="B1", part_number="EX-WR-16BK"),
            Wire(id="W04", from_ref="SP1", to_ref="P3", to_pin="4",
                 domain="PWR_24V", signal="DRV_GND", gauge_awg=16, color="BK",
                 spec="M22759/32", length_mm=310.0, bundle_id="B1", part_number="EX-WR-16BK"),
            Wire(id="W05", from_ref="J1", from_pin="3", to_ref="P3", to_pin="1",
                 domain="PWR_24V", signal="DRV_POS", gauge_awg=16, color="OG",
                 spec="M22759/32", length_mm=580.0, bundle_id="B1", part_number="EX-WR-16OG"),
            Wire(id="W06", from_ref="J1", from_pin="4", to_ref="P3", to_pin="2",
                 domain="PWR_24V", signal="DRV_NEG", gauge_awg=16, color="BN",
                 spec="M22759/32", length_mm=580.0, bundle_id="B1", part_number="EX-WR-16BN"),
            Wire(id="W07", from_ref="J1", from_pin="5", to_ref="P3", to_pin="3",
                 domain="PWR_24V", signal="DRV_EN", gauge_awg=20, color="YE",
                 spec="M22759/32", length_mm=580.0, bundle_id="B1", part_number="EX-WR-20YE"),
            Wire(id="W08", from_ref="J1", from_pin="6", to_ref="P4", to_pin="1",
                 domain="SIG_5V", signal="ENC_5V", gauge_awg=22, color="RD/WH",
                 spec="M22759/32", length_mm=610.0, bundle_id="B2", part_number="EX-WR-22RW"),
            Wire(id="W09", from_ref="J1", from_pin="7", to_ref="P4", to_pin="2",
                 domain="SIG_5V", signal="ENC_GND", gauge_awg=22, color="BK/WH",
                 spec="M22759/32", length_mm=610.0, bundle_id="B2", part_number="EX-WR-22BW"),
            Wire(id="W10", from_ref="J1", from_pin="8", to_ref="P4", to_pin="3",
                 domain="SIG_5V", signal="CAN_H", gauge_awg=22, color="GN",
                 spec="M27500-22TG2T14", length_mm=610.0, shielded=True,
                 shield_group="SH1", twisted_group="TP1", bundle_id="B2", part_number="EX-WR-22GN"),
            Wire(id="W11", from_ref="J1", from_pin="9", to_ref="P4", to_pin="4",
                 domain="SIG_5V", signal="CAN_L", gauge_awg=22, color="BU",
                 spec="M27500-22TG2T14", length_mm=610.0, shielded=True,
                 shield_group="SH1", twisted_group="TP1", bundle_id="B2", part_number="EX-WR-22BU"),
            Wire(id="W12", from_ref="J1", from_pin="10", to_ref="P4", to_pin="5",
                 domain="SIG_5V", signal="CAN_SHLD", gauge_awg=22, color="GY",
                 spec="M27500-22TG2T14", length_mm=610.0, shielded=True,
                 shield_group="SH1", bundle_id="B2", part_number="EX-WR-22GY"),
        ],
        bundles=[
            Bundle(
                id="B1", name="Power Trunk", domain="PWR_24V",
                protection="PET BRAID Ø10", protection_pn="EX-SLV-10", diameter_mm=10.0,
                min_separation_mm=25.0, clearance_tags=["power_trunk"],
                branches=[
                    BundleBranch(id="BR1", from_node="J1", to_node="BK1",
                                 points_xy=[(0.0, 105.0), (80.0, 120.0), (260.0, 120.0)],
                                 length_mm=265.0, diameter_mm=10.0, protection="PET BRAID Ø10",
                                 protection_pn="EX-SLV-10",
                                 wire_ids=["W01", "W02", "W05", "W06", "W07"]),
                    BundleBranch(id="BR2", from_node="BK1", to_node="P2",
                                 points_xy=[(260.0, 120.0), (260.0, 180.0), (340.0, 180.0)],
                                 length_mm=140.0, diameter_mm=7.0, protection="PET BRAID Ø8",
                                 protection_pn="EX-SLV-08",
                                 wire_ids=["W01", "W03"]),
                    BundleBranch(id="BR3", from_node="BK1", to_node="P3",
                                 points_xy=[(260.0, 120.0), (560.0, 120.0)],
                                 length_mm=300.0, diameter_mm=8.0, protection="PET BRAID Ø8",
                                 protection_pn="EX-SLV-08",
                                 wire_ids=["W04", "W05", "W06", "W07"]),
                ],
                clamps=[
                    ClampPoint(id="CL1", kind="p_clamp", part_number="EX-CLP-10",
                               description="Cushioned P-clamp Ø10", at_xy=(140.0, 120.0),
                               station_mm=140.0, bundle_id="B1", mass_g=4.0),
                    ClampPoint(id="CL2", kind="p_clamp", part_number="EX-CLP-08",
                               description="Cushioned P-clamp Ø8", at_xy=(410.0, 120.0),
                               station_mm=410.0, bundle_id="B1", mass_g=3.5),
                    ClampPoint(id="CL3", kind="cable_tie", part_number="EX-TIE-904",
                               description="Cable tie 100 mm", at_xy=(300.0, 180.0),
                               station_mm=300.0, bundle_id="B1", mass_g=0.8),
                ],
            ),
            Bundle(
                id="B2", name="Signal & CAN Trunk", domain="SIG_5V",
                protection="PET BRAID Ø6", protection_pn="EX-SLV-06", diameter_mm=6.0,
                min_separation_mm=25.0, clearance_tags=["signal_trunk"],
                branches=[
                    BundleBranch(id="BR4", from_node="J1", to_node="BK2",
                                 points_xy=[(0.0, 75.0), (80.0, 0.0), (260.0, 0.0)],
                                 length_mm=300.0, diameter_mm=6.0, protection="PET BRAID Ø6",
                                 protection_pn="EX-SLV-06",
                                 wire_ids=["W08", "W09", "W10", "W11", "W12"]),
                    BundleBranch(id="BR5", from_node="BK2", to_node="P4",
                                 points_xy=[(260.0, 0.0), (520.0, 0.0)],
                                 length_mm=260.0, diameter_mm=6.0, protection="PET BRAID Ø6",
                                 protection_pn="EX-SLV-06",
                                 wire_ids=["W08", "W09", "W10", "W11", "W12"]),
                ],
                clamps=[
                    ClampPoint(id="CL4", kind="p_clamp", part_number="EX-CLP-06",
                               description="Cushioned P-clamp Ø6", at_xy=(180.0, 0.0),
                               station_mm=180.0, bundle_id="B2", mass_g=3.0),
                    ClampPoint(id="CL5", kind="grommet", part_number="EX-GRM-06",
                               description="Bulkhead rubber grommet Ø6", at_xy=(390.0, 0.0),
                               station_mm=390.0, bundle_id="B2", mass_g=2.5),
                ],
            ),
        ],
        exclusion_zones=[
            ExclusionZone(id="EZ1", name="DRIVE MOTOR HEAT SINK", rect_xy=(350.0, 35.0, 470.0, 90.0),
                          reason="HOT SURFACE KEEP-OUT"),
        ],
        notes=[
            "LABEL EVERY WIRE AT BOTH ENDS WITHIN 25 MM OF CONNECTOR BACKSHELL.",
            "100% CONTINUITY AND 500 VDC INSULATION RESISTANCE TEST (> 100 MOHM) REQUIRED.",
        ],
    )


def example_harness_with_bulkhead() -> HarnessSpec:
    """Variant of EX-HRN-504 with an explicit bulkhead feedthrough for HAR-08 gate testing."""
    spec = example_harness().model_copy(deep=True)
    spec.connectors[3].bay = "OUTBOARD AXLE"
    if spec.splices:
        spec.splices[0].bay = "CONTROL BOX"
    spec.bulkheads.append(
        Bulkhead(
            id="BH1",
            name="Control Box Firewall",
            from_bay="CONTROL BOX",
            to_bay="OUTBOARD AXLE",
            pass_through_nodes=["BK2"],
        )
    )
    return spec
