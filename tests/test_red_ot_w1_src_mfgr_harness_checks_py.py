"""Regression tests for the wire-harness automated checks (HAR-04, HAR-08).

REM-OT-1300 (HAR-08): the feedthrough allow-set must be scoped to the crossed
bulkhead's own bays. A feedthrough connector declared in an unrelated bay must
not satisfy a bulkhead crossing, whether it is cited via ``via_nodes`` or sits
on the bundle routing graph between the crossing wire's endpoints.

REM-OT-1299 (HAR-04): a bundle that declares a single-point 3D polyline has no
segments, so the minimum-distance computation must guard against an empty
segment generator instead of raising ``ValueError`` from ``min()``. The 2D
branch already skips empty segment lists; the 3D branch must mirror it.
"""

from __future__ import annotations

import pytest

from mfgr.harness.checks import check_bulkhead_feedthroughs, check_harness
from mfgr.harness.model import (
    Bundle,
    Bulkhead,
    BundleBranch,
    Connector,
    Domain,
    HarnessSpec,
    Wire,
)


# ---------------------------------------------------------------------------
# REM-OT-1300: HAR-08 feedthrough allow-set must be scoped to the crossed bays
# ---------------------------------------------------------------------------


def _bulkhead_crossing_spec(via_nodes: list[str]) -> HarnessSpec:
    """Wire W01 crosses bulkhead BH1 between bays A and B; FT-X is a feedthrough
    connector declared in unrelated bay C and is the only candidate pass-through."""
    return HarnessSpec(
        part_number="H-1300",
        domains=[Domain(id="D1", name="Logic domain")],
        connectors=[
            Connector(id="J1", part_number="PN-J1", bay="A"),
            Connector(id="J2", part_number="PN-J2", bay="B"),
            Connector(id="FT-X", part_number="PN-FTX", bay="C", is_feedthrough=True),
        ],
        wires=[
            Wire(
                id="W01",
                from_ref="J1",
                from_pin="1",
                to_ref="J2",
                to_pin="1",
                length_mm=120.0,
                via_nodes=list(via_nodes),
            )
        ],
        bulkheads=[Bulkhead(id="BH1", name="Bulkhead A/B", from_bay="A", to_bay="B")],
    )


def test_har08_unrelated_bay_feedthrough_via_nodes_is_flagged() -> None:
    """Citing a feedthrough that lives in a bay the bulkhead does not cross must
    not satisfy the crossing requirement."""
    spec = _bulkhead_crossing_spec(["FT-X"])

    result = check_bulkhead_feedthroughs(spec)

    assert result.ok is False, (
        "HAR-08 accepted a feedthrough in unrelated bay C as a pass-through for "
        f"bulkhead A/B; findings: {result.findings}"
    )
    assert any("W01" in finding for finding in result.findings)


def test_har08_unrelated_bay_feedthrough_on_bundle_path_is_flagged() -> None:
    """A bundle-graph route that merely passes through an unrelated-bay
    feedthrough node must not count as a valid bulkhead crossing either."""
    spec = _bulkhead_crossing_spec([])
    spec.bundles = [
        Bundle(
            id="B1",
            domain="D1",
            branches=[
                BundleBranch(id="BR1", from_node="J1", to_node="FT-X", wire_ids=["W01"]),
                BundleBranch(id="BR2", from_node="FT-X", to_node="J2", wire_ids=["W01"]),
            ],
        )
    ]

    result = check_bulkhead_feedthroughs(spec)

    assert result.ok is False, (
        "HAR-08 accepted a bundle path through unrelated-bay feedthrough FT-X "
        f"for bulkhead A/B; findings: {result.findings}"
    )
    assert any("W01" in finding for finding in result.findings)


def test_har08_feedthrough_in_crossed_bay_still_satisfies_bulkhead() -> None:
    """Positive control: a feedthrough declared in one of the crossed bays (B)
    remains a valid pass-through, so the scoping fix must not over-reject."""
    spec = HarnessSpec(
        part_number="H-1300-OK",
        domains=[Domain(id="D1", name="Logic domain")],
        connectors=[
            Connector(id="J1", part_number="PN-J1", bay="A"),
            Connector(id="J2", part_number="PN-J2", bay="B"),
            Connector(id="FT-OK", part_number="PN-FTOK", bay="B", is_feedthrough=True),
        ],
        wires=[
            Wire(
                id="W01",
                from_ref="J1",
                from_pin="1",
                to_ref="J2",
                to_pin="1",
                length_mm=120.0,
                via_nodes=["FT-OK"],
            )
        ],
        bulkheads=[Bulkhead(id="BH1", name="Bulkhead A/B", from_bay="A", to_bay="B")],
    )

    result = check_bulkhead_feedthroughs(spec)

    assert result.ok is True, f"valid in-bay feedthrough was rejected: {result.findings}"


# ---------------------------------------------------------------------------
# REM-OT-1299: HAR-04 must guard empty 3D polyline segment lists
# ---------------------------------------------------------------------------


def _segregated_bundle_spec(polyline_1: list[tuple[float, float, float]],
                            polyline_2: list[tuple[float, float, float]]) -> HarnessSpec:
    """Two bundles in segregated domains with a declared separation requirement,
    routed via 3D polylines so HAR-04 takes the 3D distance code path."""
    return HarnessSpec(
        part_number="H-1299",
        domains=[
            Domain(id="D1", name="Power", segregated_from=["D2"], min_separation_mm=10.0),
            Domain(id="D2", name="Signal"),
        ],
        bundles=[
            Bundle(id="B1", domain="D1", polyline_3d_mm=list(polyline_1)),
            Bundle(id="B2", domain="D2", polyline_3d_mm=list(polyline_2)),
        ],
    )


def _har04_result(spec: HarnessSpec):
    results = check_harness(spec)
    return next(r for r in results if r.id == "HAR-04")


@pytest.mark.parametrize(
    "polyline_1, polyline_2",
    [
        ([(0.0, 0.0, 0.0)], [(120.0, 0.0, 0.0)]),
        ([(0.0, 0.0, 0.0)], [(10.0, 0.0, 0.0), (10.0, 120.0, 0.0)]),
    ],
    ids=["both-single-point", "one-single-point"],
)
def test_har04_single_point_3d_polyline_does_not_raise(
    polyline_1: list[tuple[float, float, float]],
    polyline_2: list[tuple[float, float, float]],
) -> None:
    """A single-point 3D polyline yields zero segments; HAR-04 must skip the
    distance comparison instead of crashing on an empty min() generator."""
    spec = _segregated_bundle_spec(polyline_1, polyline_2)

    har04 = _har04_result(spec)  # must not raise ValueError

    assert har04.ok is True, f"single-point polyline produced findings: {har04.findings}"


def test_har04_crossing_3d_polylines_still_flagged() -> None:
    """Control: genuine 3D polyline crossings within the required separation are
    still reported, so the empty-segment guard must not disable the check."""
    spec = _segregated_bundle_spec(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)],
        [(5.0, 0.0, 0.0), (5.0, 10.0, 0.0)],
    )

    har04 = _har04_result(spec)

    assert har04.ok is False
    assert any("B1" in finding and "B2" in finding for finding in har04.findings)
