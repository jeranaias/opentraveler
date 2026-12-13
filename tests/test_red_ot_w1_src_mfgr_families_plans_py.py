"""Red reproducer for REM-OT-1153.

``draft_family_plan`` backfills ``operation_seq`` for rows whose shaping step is
ambiguous, but the fallback is applied only to the ``chars`` list produced by
``draft_plan``.  Rows appended to ``extra`` (family thickness checks, mass checks,
print rows) keep whatever ``seq`` they were built with -- which is ``None`` when the
routing has no inspection operation and no feature-linked operation.  The result is a
plan where some rows are linked to the shaping operation and sibling rows added in the
same function are orphaned.

These tests build a routing with a single non-inspection, feature-less operation so
``insp``/``last`` are ``None`` and the shaping fallback fires.  On the buggy code the
``extra`` rows stay ``operation_seq=None`` while ``chars`` rows are backfilled; after
the fix every row must carry the shaping seq.
"""

from __future__ import annotations

import pytest

from mfgr.families.plans import draft_family_plan
from mfgr.model import (
    BBox,
    Confidence,
    Feature,
    FeatureKind,
    Operation,
    PartGeometry,
    PartInput,
    Routing,
    ShopConfig,
    StockKind,
    Vec3,
)


def _shop() -> ShopConfig:
    return ShopConfig(name="red-shop", work_centers=[], materials=[])


def _geo() -> PartGeometry:
    hole = Feature(
        id="F001",
        kind=FeatureKind.through_hole,
        params={"diameter": 10.0, "count": 1},
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=50.0, y=25.0, z=0.0),
    )
    return PartGeometry(
        source_file="red.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=50, z=10)),
        volume_mm3=50_000.0,
        surface_area_mm2=34_000.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(100.0, 50.0, 10.0),
        removed_volume_mm3=0.0,
        features=[hole],
        bodies=1,
    )


def _part(**kw) -> PartInput:
    base = dict(
        part_number="OT-RED-1",
        revision="A",
        description="red reproducer shell",
        material="PETG",
        quantity=10,
        step_path="",
    )
    base.update(kw)
    return PartInput(**base)


def _routing_no_inspect_no_features() -> Routing:
    """One operation, no feature_ids, description without 'inspect'.

    This makes ``last`` and ``insp`` both ``None`` inside ``draft_family_plan`` so the
    shaping fallback (``routing.operations[0].seq``) is the only source of an
    ``operation_seq`` -- and the bug leaves ``extra`` rows behind.
    """
    op = Operation(
        seq=10,
        work_center_id="WC-1",
        process_id="PR-1",
        description="Mould the shell",
        setup_min=0.0,
        run_min_per_part=1.0,
        machine_min_per_part=1.0,
        feature_ids=[],
        confidence=Confidence(score=0.9, ready=True),
    )
    return Routing(
        part_number="OT-RED-1",
        revision="A",
        family="moulded_shell",
        operations=[op],
        questions=[],
    )


class TestOperationSeqFallbackCoversExtraRows:
    def test_mass_extra_row_is_linked_when_shaping_fallback_fires(self):
        """The mass row is built into ``extra`` with ``seq=insp``; when ``insp`` is None
        the shaping fallback must still link it, not leave it orphaned."""
        shop = _shop()
        geo = _geo()
        part = _part(mass_kg=1.25)
        routing = _routing_no_inspect_no_features()

        plan = draft_family_plan(part, geo, routing, "moulded_shell", shop)

        mass_rows = [c for c in plan.characteristics if c.measure and c.measure.what == "mass"]
        assert mass_rows, "expected a mass characteristic from the declared mass"
        orphaned = [c.id for c in mass_rows if c.operation_seq is None]
        assert orphaned == [], (
            f"mass rows orphaned despite shaping fallback: {orphaned}"
        )

    def test_no_characteristic_is_left_without_operation_seq(self):
        """Comprehensive: with a shaping fallback available, every row -- chars and
        extra alike -- must carry a non-None ``operation_seq``."""
        shop = _shop()
        geo = _geo()
        part = _part(mass_kg=2.0, shell_thickness_mm=4.0)
        routing = _routing_no_inspect_no_features()

        plan = draft_family_plan(part, geo, routing, "moulded_shell", shop)

        assert plan.characteristics, "plan should have characteristics"
        none_seq = [(c.id, c.description) for c in plan.characteristics if c.operation_seq is None]
        assert none_seq == [], f"characteristics missing operation_seq: {none_seq}"

    def test_extra_rows_share_the_shaping_seq_with_chars(self):
        """Rows added to ``extra`` must not diverge from the backfilled ``chars`` rows:
        when a shaping seq exists, no row may be None while another is set."""
        shop = _shop()
        geo = _geo()
        part = _part(mass_kg=1.0)
        routing = _routing_no_inspect_no_features()

        plan = draft_family_plan(part, geo, routing, "moulded_shell", shop)

        seqs = {c.operation_seq for c in plan.characteristics}
        assert None not in seqs, (
            f"some rows have operation_seq=None while others are linked: {seqs}"
        )
