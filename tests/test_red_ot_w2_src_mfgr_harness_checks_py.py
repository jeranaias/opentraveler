"""Regression tests for OT-W2-HARNESS-CHECKS-PY.

Covers REM-OT-1301, REM-OT-1302, REM-OT-1303, REM-OT-1304, REM-OT-1305,
and REM-OT-1306.
"""

from __future__ import annotations

import pytest

from mfgr.drawing.sheet import Circle, Sheet, Text
from mfgr.harness.checks import (
    _seg_seg_dist_3d,
    check_bulkhead_feedthroughs,
    check_connector_pin_capacity,
    check_formboard_bom_balloons,
    check_harness,
)
from mfgr.harness.model import (
    Bulkhead,
    Bundle,
    BundleBranch,
    ClampPoint,
    Connector,
    Domain,
    HarnessSpec,
    Pin,
    Splice,
    Wire,
)


def test_seg_seg_dist_3d_exact_skew_distance() -> None:
    """REM-OT-1304: Exact 3D closest-point computation finds non-grid crossings."""
    d = _seg_seg_dist_3d(
        (0.0, 0.0, 0.0), (100.0, 0.0, 0.0),
        (50.5, -10.0, 0.0), (50.5, 10.0, 0.0),
    )
    assert d == pytest.approx(0.0, abs=1e-9)


def test_har07_unknown_pin_capacity_and_har08_missing_endpoint_bay() -> None:
    """REM-OT-1306 & 1301: wired 0-capacity connector and undeclared bay fail closed."""
    spec = HarnessSpec(
        part_number="HRN-CHK",
        connectors=[
            Connector(id="J1", part_number="CON-1", cavity_count=0, pins=[], bay=""),
            Connector(id="J2", part_number="CON-2", cavity_count=2, pins=[Pin(pin="1")], bay="B"),
        ],
        wires=[Wire(id="W1", from_ref="J1", from_pin="1", to_ref="J2", to_pin="1",
                    gauge_awg=20, color="RD", spec="M22759/32", length_mm=100.0)],
        bulkheads=[Bulkhead(id="BH1", name="Wall", from_bay="A", to_bay="B")],
    )
    c07 = check_connector_pin_capacity(spec)
    assert c07.ok is False and any("J1" in f for f in c07.findings)

    c08 = check_bulkhead_feedthroughs(spec)
    assert c08.ok is False and any("J1" in f for f in c08.findings)


def test_har09_formboard_sheet_marker_not_positional() -> None:
    """REM-OT-1305: HAR-09 locates formboard by marker even when placed at index 0."""
    spec = HarnessSpec(
        part_number="HRN-FB",
        connectors=[
            Connector(id="J1", part_number="CON-1", formboard_xy=(0.0, 0.0), cavity_count=2, pins=[Pin(pin="1")]),
            Connector(id="J2", part_number="CON-2", formboard_xy=(100.0, 0.0), cavity_count=2, pins=[Pin(pin="1")]),
        ],
        wires=[Wire(id="W1", from_ref="J1", from_pin="1", to_ref="J2", to_pin="1",
                    gauge_awg=20, color="RD", spec="M22759/32", length_mm=100.0)],
    )
    fb_sh = Sheet(width=420.0, height=297.0)
    fb_sh.add(Text(20.0, 280.0, "FORMBOARD ASSEMBLY VIEW", 3.0, kind="title", owner="fb:heading"))
    fb_sh.add(Circle(50.0, 50.0, 4.0, tag={"balloon": "1"}, owner="fb:balloon"))
    fb_sh.add(Circle(80.0, 50.0, 4.0, tag={"balloon": "2"}, owner="fb:balloon"))

    other_sh = Sheet(width=420.0, height=297.0)
    other_sh.add(Text(20.0, 280.0, "WIRING DIAGRAM", 3.0, kind="title", owner="heading"))

    # Formboard at index 0, wrong sheet at index 1!
    c09 = check_formboard_bom_balloons(spec, [fb_sh, other_sh])
    assert c09.ok is True


def test_har02_unknown_awg_miniseal_and_har04_vertical_bundle_clamp_stations() -> None:
    """REM-OT-1303 & 1302: unmapped MiniSeal AWG flagged; vertical bundle arc-length clamps work."""
    spec = HarnessSpec(
        part_number="HRN-MS",
        domains=[Domain(id="D1", name="PWR")],
        connectors=[
            Connector(id="J1", part_number="C1", cavity_count=2, pins=[Pin(pin="1")]),
            Connector(id="J2", part_number="C2", cavity_count=2, pins=[Pin(pin="1"), Pin(pin="2")]),
        ],
        splices=[Splice(id="SP1", part_number="MS-1", mpn="D-436-36")],
        wires=[
            Wire(id="W1", from_ref="J1", from_pin="1", to_ref="SP1", gauge_awg=29,  # unmapped in AWG_TO_CMA!
                 color="RD", spec="M22759", length_mm=50.0),
            Wire(id="W2", from_ref="SP1", to_ref="J2", to_pin="1", gauge_awg=20,
                 color="RD", spec="M22759", length_mm=50.0),
            Wire(id="W3", from_ref="SP1", to_ref="J2", to_pin="2", gauge_awg=20,
                 color="BK", spec="M22759", length_mm=50.0),
        ],
        bundles=[
            Bundle(
                id="BV",
                domain="D1",
                max_clamp_pitch_mm=150.0,
                branches=[BundleBranch(id="BRV", from_node="J1", to_node="J2",
                                       points_xy=[(0.0, 0.0), (0.0, 400.0)], length_mm=400.0)],
                clamps=[
                    ClampPoint(id="CL1", at_xy=(0.0, 100.0)),
                    ClampPoint(id="CL2", at_xy=(0.0, 220.0)),
                    ClampPoint(id="CL3", at_xy=(0.0, 320.0)),
                ],
            )
        ],
    )
    checks = check_harness(spec)
    c02 = next(c for c in checks if c.id == "HAR-02")
    c04 = next(c for c in checks if c.id == "HAR-04")
    assert c02.ok is False and any("29" in f and "MiniSeal" in f for f in c02.findings)
    assert c04.ok is True  # Spans 100, 120, 100, 80 <= 150 mm along vertical branch!

    # Now make vertical clamp span too big (> 150mm) -> must fail HAR-04!
    spec.bundles[0].clamps = [ClampPoint(id="CL1", at_xy=(0.0, 50.0)), ClampPoint(id="CL2", at_xy=(0.0, 350.0))]
    c04_bad = next(c for c in check_harness(spec) if c.id == "HAR-04")
    assert c04_bad.ok is False and any("exceeds max_clamp_pitch_mm=150" in f for f in c04_bad.findings)
