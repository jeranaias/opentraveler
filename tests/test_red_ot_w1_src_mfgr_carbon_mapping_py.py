"""Reproducer tests for two defects in src/mfgr/carbon/mapping.py.

REM-OT-0558 (L102): When a shop-file Finish has cost_basis != "per_part", the
``with_shop`` helper silently retains a stale ``unit_cost`` from the mapping file
because the ``None``-filter drops the explicit ``None`` that should overwrite it.

REM-OT-OT-0557 (L243): ``content_hash`` includes machine-local file paths (e.g.
``step_path``, ``drawing_pdf``) in the SHA-256 digest, so the same logical draft
produces different hashes on different machines, breaking cross-machine provenance.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from mfgr.carbon.mapping import (
    CarbonMapping,
    OutsideProcess,
    content_hash,
    with_shop,
)
from mfgr.model import (
    Draft,
    DraftStatus,
    Drawing,
    Feature,
    FeatureKind,
    InspectionPlan,
    PartGeometry,
    PartInput,
    Routing,
    ShopConfig,
    StockKind,
    Vec3,
    BBox,
    Confidence,
    Operation,
    Characteristic,
    SamplingRule,
    Measure,
)


# ---------------------------------------------------------------------------
# Helpers to build minimal valid model instances
# ---------------------------------------------------------------------------

def _bbox() -> BBox:
    return BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=50, z=25))


def _confidence() -> Confidence:
    return Confidence(score=0.95, ready=True, reasons=[])


def _minimal_geometry() -> PartGeometry:
    return PartGeometry(
        source_file="test.step",
        units="mm",
        bbox=_bbox(),
        volume_mm3=125000.0,
        surface_area_mm2=15000.0,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(100.0, 50.0, 25.0),
        removed_volume_mm3=5000.0,
        features=[],
    )


def _minimal_routing() -> Routing:
    return Routing(
        part_number="TEST-001",
        revision="A",
        operations=[
            Operation(
                seq=10,
                work_center_id="VMC-01",
                process_id="PRC-MILL",
                description="Mill top face",
                setup_min=30.0,
                run_min_per_part=5.0,
                machine_min_per_part=5.0,
                confidence=_confidence(),
            ),
        ],
    )


def _minimal_inspection() -> InspectionPlan:
    return InspectionPlan(
        part_number="TEST-001",
        revision="A",
        characteristics=[
            Characteristic(
                id="C001",
                description="Overall length",
                nominal=100.0,
                plus=0.1,
                minus=0.1,
                unit="mm",
                gauge="caliper",
                sampling=SamplingRule(kind="all"),
                confidence=_confidence(),
            ),
        ],
    )


def _minimal_drawing() -> Drawing:
    return Drawing(
        part_number="TEST-001",
        revision="A",
        views=["front", "top", "right", "iso"],
        dimensions=[],
        svg_path="/tmp/test.svg",
        pdf_path="/tmp/test.pdf",
        dxf_path="/tmp/test.dxf",
        confidence=_confidence(),
    )


def _minimal_draft(**part_overrides) -> Draft:
    defaults = dict(
        part_number="TEST-001",
        revision="A",
        description="Test bracket",
        step_path="/home/engineer/parts/test.step",
    )
    defaults.update(part_overrides)
    return Draft(
        id="draft-001",
        part=PartInput(**defaults),
        geometry=_minimal_geometry(),
        routing=_minimal_routing(),
        inspection=_minimal_inspection(),
        drawing=_minimal_drawing(),
        status=DraftStatus.drafted,
    )


# ---------------------------------------------------------------------------
# REM-OT-0558: Non per_part cost basis silently keeps stale mapping-file unit_cost
# ---------------------------------------------------------------------------

class TestRemOt0558StaleUnitCost:
    """When a shop Finish has cost_basis != 'per_part', with_shop must not carry
    forward a stale unit_cost from the mapping file. The resulting OutsideProcess
    should have unit_cost=None (or the key absent) so the release does not
    silently apply a per-part cost to a per-lot or per-kg operation."""

    def test_per_lot_finish_clears_mapping_unit_cost(self):
        """A shop Finish with cost_basis='per_lot' and no unit_cost must produce
        an OutsideProcess whose unit_cost is None, even when the mapping file
        already has a unit_cost for the same work center."""
        from mfgr.model import Finish, WorkCenter, Material

        # Mapping file already has a unit_cost for OSP-ANOD
        mapping = CarbonMapping(
            outside={
                "OSP-ANOD": OutsideProcess(
                    supplier_process_id="sp_123",
                    unit_cost=4.50,  # stale per-part cost from mapping
                ),
            },
        )

        # Shop file declares OSP-ANOD as per_lot with no unit_cost
        shop = ShopConfig(
            name="Test Shop",
            work_centers=[
                WorkCenter(
                    id="OSP-ANOD",
                    name="Outside anodize",
                    process_id="PRC-OSP-ANOD",
                    process_name="Anodize",
                    kind="outside",
                    max_envelope_mm=(2400, 1200, 1200),
                    labor_rate_per_hr=0.0,
                    machine_rate_per_hr=0.0,
                    default_setup_min=0.0,
                ),
            ],
            materials=[
                Material(code="AL6061-T6", name="Al 6061", density_g_cm3=2.70, machinability=1.0),
            ],
            finishes=[
                Finish(
                    id="FIN-ANOD",
                    name="Anodize Type II",
                    keywords=["anodize"],
                    work_center_id="OSP-ANOD",
                    cost_basis="per_lot",  # NOT per_part
                    unit_cost=None,  # shop does not set a per-part cost
                    carbon_supplier_process_id="sp_456",
                ),
            ],
        )

        result = with_shop(mapping, shop)
        outside = result.outside["OSP-ANOD"]

        # The supplier_process_id should be updated from the shop file
        assert outside.supplier_process_id == "sp_456"

        # BUG: unit_cost should be None because cost_basis is per_lot,
        # but the current code retains the stale 4.50 from the mapping file
        # because the None-filter drops the explicit None.
        assert outside.unit_cost is None, (
            f"REM-OT-0558: unit_cost should be None for per_lot cost_basis, "
            f"but got {outside.unit_cost!r} (stale value from mapping file)"
        )

    def test_per_kg_finish_clears_mapping_unit_cost(self):
        """Same defect with cost_basis='per_kg'."""
        from mfgr.model import Finish, WorkCenter, Material

        mapping = CarbonMapping(
            outside={
                "OSP-PCOAT": OutsideProcess(
                    supplier_process_id="sp_789",
                    unit_cost=12.00,
                ),
            },
        )

        shop = ShopConfig(
            name="Test Shop",
            work_centers=[
                WorkCenter(
                    id="OSP-PCOAT",
                    name="Outside powder coat",
                    process_id="PRC-OSP-PCOAT",
                    process_name="Powder coat",
                    kind="outside",
                    max_envelope_mm=(3000, 1500, 2000),
                    labor_rate_per_hr=0.0,
                    machine_rate_per_hr=0.0,
                    default_setup_min=0.0,
                ),
            ],
            materials=[
                Material(code="CS1018", name="Steel 1018", density_g_cm3=7.87, machinability=0.45),
            ],
            finishes=[
                Finish(
                    id="FIN-PCOAT",
                    name="Powder coat",
                    keywords=["powder coat"],
                    work_center_id="OSP-PCOAT",
                    cost_basis="per_kg",
                    unit_cost=None,
                    carbon_supplier_process_id="sp_789",
                ),
            ],
        )

        result = with_shop(mapping, shop)
        outside = result.outside["OSP-PCOAT"]

        assert outside.unit_cost is None, (
            f"REM-OT-0558: unit_cost should be None for per_kg cost_basis, "
            f"but got {outside.unit_cost!r} (stale value from mapping file)"
        )

    def test_per_part_finish_keeps_explicit_unit_cost(self):
        """Sanity: when cost_basis IS per_part and the shop sets unit_cost,
        the value should be carried through (no regression)."""
        from mfgr.model import Finish, WorkCenter, Material

        mapping = CarbonMapping(
            outside={
                "OSP-ANOD": OutsideProcess(
                    supplier_process_id="sp_old",
                    unit_cost=3.00,
                ),
            },
        )

        shop = ShopConfig(
            name="Test Shop",
            work_centers=[
                WorkCenter(
                    id="OSP-ANOD",
                    name="Outside anodize",
                    process_id="PRC-OSP-ANOD",
                    process_name="Anodize",
                    kind="outside",
                    max_envelope_mm=(2400, 1200, 1200),
                    labor_rate_per_hr=0.0,
                    machine_rate_per_hr=0.0,
                    default_setup_min=0.0,
                ),
            ],
            materials=[
                Material(code="AL6061-T6", name="Al 6061", density_g_cm3=2.70, machinability=1.0),
            ],
            finishes=[
                Finish(
                    id="FIN-ANOD",
                    name="Anodize",
                    keywords=["anodize"],
                    work_center_id="OSP-ANOD",
                    cost_basis="per_part",
                    unit_cost=5.50,  # explicit per-part cost
                    carbon_supplier_process_id="sp_new",
                ),
            ],
        )

        result = with_shop(mapping, shop)
        outside = result.outside["OSP-ANOD"]

        # per_part with explicit cost should carry through
        assert outside.unit_cost == 5.50


# ---------------------------------------------------------------------------
# REM-OT-0557: content_hash includes machine-local paths
# ---------------------------------------------------------------------------

class TestRemOt0557ContentHashPaths:
    """content_hash must produce the same SHA-256 for the same logical draft
    regardless of which machine generated it. Machine-local file paths
    (step_path, drawing_pdf, svg_path, pdf_path, dxf_path) must not leak into
    the hash."""

    def test_step_path_does_not_affect_hash(self):
        """Two drafts identical except for step_path (a machine-local path)
        must produce the same content_hash."""
        draft_a = _minimal_draft(step_path="/home/alice/work/part.step")
        draft_b = _minimal_draft(step_path="/home/bob/work/part.step")

        hash_a = content_hash(draft_a)
        hash_b = content_hash(draft_b)

        # BUG: current code includes step_path in the part dump, so these differ.
        # The exclude set only removes step_path from the part dump, but
        # drawing_pdf and other path fields are NOT excluded.
        # Actually, looking at the code: content_hash excludes step_path from
        # the part dump. Let's check drawing_pdf instead.
        assert hash_a == hash_b, (
            "REM-OT-0557: content_hash differs when only step_path changes; "
            "machine-local paths must not affect the hash"
        )

    def test_drawing_pdf_path_does_not_affect_hash(self):
        """Two drafts identical except for drawing_pdf (a machine-local path)
        must produce the same content_hash."""
        draft_a = _minimal_draft(
            step_path="/shared/parts/part.step",
            drawing_pdf="/home/alice/drawings/part_revA.pdf",
        )
        draft_b = _minimal_draft(
            step_path="/shared/parts/part.step",
            drawing_pdf="/home/bob/drawings/part_revA.pdf",
        )

        hash_a = content_hash(draft_a)
        hash_b = content_hash(draft_b)

        # BUG: drawing_pdf is serialized into the part dump and is NOT excluded,
        # so different machines produce different hashes for the same logical draft.
        assert hash_a == hash_b, (
            "REM-OT-0557: content_hash differs when only drawing_pdf changes; "
            "machine-local path fields must not affect the hash"
        )

    def test_cut_dxf_path_does_not_affect_hash(self):
        """Two drafts identical except for cut_dxf_path must produce the same hash."""
        draft_a = _minimal_draft(
            step_path="/shared/parts/part.step",
            cut_dxf_path="/home/alice/cad/part.dxf",
        )
        draft_b = _minimal_draft(
            step_path="/shared/parts/part.step",
            cut_dxf_path="/home/bob/cad/part.dxf",
        )

        hash_a = content_hash(draft_a)
        hash_b = content_hash(draft_b)

        assert hash_a == hash_b, (
            "REM-OT-0557: content_hash differs when only cut_dxf_path changes; "
            "machine-local path fields must not affect the hash"
        )

    def test_dxf_file_path_does_not_affect_hash(self):
        """Two drafts identical except for dxf_file must produce the same hash."""
        draft_a = _minimal_draft(
            step_path="/shared/parts/part.step",
            dxf_file="/home/alice/cad/outline.dxf",
        )
        draft_b = _minimal_draft(
            step_path="/shared/parts/part.step",
            dxf_file="/home/bob/cad/outline.dxf",
        )

        hash_a = content_hash(draft_a)
        hash_b = content_hash(draft_b)

        assert hash_a == hash_b, (
            "REM-OT-0557: content_hash differs when only dxf_file changes; "
            "machine-local path fields must not affect the hash"
        )

    def test_identical_drafts_produce_same_hash(self):
        """Sanity: two truly identical drafts must produce the same hash."""
        draft_a = _minimal_draft(step_path="/shared/parts/part.step")
        draft_b = _minimal_draft(step_path="/shared/parts/part.step")

        assert content_hash(draft_a) == content_hash(draft_b)

    def test_different_operations_produce_different_hash(self):
        """Sanity: drafts with genuinely different content must differ."""
        draft_a = _minimal_draft(step_path="/shared/parts/part.step")

        draft_b = _minimal_draft(step_path="/shared/parts/part.step")
        draft_b.routing.operations[0].description = "Mill bottom face"

        assert content_hash(draft_a) != content_hash(draft_b), (
            "content_hash should differ when operations differ"
        )
