"""Adversarial reproducer tests for src/mfgr/families/__init__.py.

Each test asserts the *correct* (safe) behaviour that the current buggy code
violates.  All tests are expected to FAIL on the unfixed codebase and PASS
after the corresponding fix lands.
"""

import math
import re
from unittest.mock import patch

import pytest

from mfgr.model import (
    BBox,
    BUILTIN_WC_KINDS,
    FamilyCheck,
    FamilyStep,
    Material,
    Member,
    PartGeometry,
    PartInput,
    ProcessFamily,
    ShopConfig,
    Vec3,
    WorkCenter,
    WorkCenterKind,
)
from mfgr.families import (
    BUILTIN_FAMILIES,
    BUILTIN_KINDS,
    MACHINED,
    all_kind_ids,
    catalogue,
    is_cored_material,
    is_machined,
    kinds,
    resolve_family,
    stacked_bodies,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _bbox(x0, y0, z0, x1, y1, z1):
    return BBox(min=Vec3(x=x0, y=y0, z=z0), max=Vec3(x=x1, y=y1, z=z1))


def _member(index, kind, bbox, volume, thickness):
    return Member(index=index, kind=kind, bbox=bbox, volume_mm3=volume, thickness_mm=thickness)


def _geo(**overrides):
    """Minimal PartGeometry with sensible defaults; override any field."""
    defaults = dict(
        source_file="test.step",
        units="mm",
        bbox=_bbox(0, 0, 0, 100, 100, 10),
        volume_mm3=100_000.0,
        surface_area_mm2=50_000.0,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock="plate",
        stock_size_mm=(100.0, 100.0, 10.0),
        removed_volume_mm3=0.0,
        features=[],
    )
    defaults.update(overrides)
    return PartGeometry(**defaults)


def _part(**overrides):
    """Minimal PartInput with sensible defaults; override any field."""
    defaults = dict(part_number="TEST-001", step_path="test.step")
    defaults.update(overrides)
    return PartInput(**defaults)


def _shop(**overrides):
    """Minimal ShopConfig with sensible defaults; override any field."""
    defaults = dict(name="Test Shop", work_centers=[], materials=[])
    defaults.update(overrides)
    return ShopConfig(**defaults)


# ===================================================================
# REM-OT-1143 — Assembly kind ids advertised without WorkCenterKind
# ===================================================================

class TestAssemblyKindIdsResolvable:
    """all_kind_ids() must only return ids that are resolvable through
    kinds() or BUILTIN_WC_KINDS, or the assembly seam must register
    WorkCenterKind records for every assembly kind id."""

    def test_all_kind_ids_are_resolvable(self):
        """Every id returned by all_kind_ids must appear in kinds() or
        BUILTIN_WC_KINDS so downstream time-model lookups never KeyError."""
        shop = _shop()
        resolved = set(kinds(shop).keys()) | set(BUILTIN_WC_KINDS)
        advertised = set(all_kind_ids(shop))
        unresolvable = advertised - resolved
        assert unresolvable == set(), (
            f"all_kind_ids advertises ids with no WorkCenterKind or "
            f"BUILTIN_WC_KINDS entry: {unresolvable}"
        )


# ===================================================================
# REM-OT-1140 — Family keyword scan ignores Material.aliases
# ===================================================================

class TestMaterialAliasesInFamilyDetection:
    """_material_family must consider Material.aliases when matching
    family keywords, just as is_cored_material does."""

    def test_alias_triggers_family_detection(self):
        """A Material whose alias matches a family keyword should cause
        resolve_family to select that family, not fall through to machined."""
        # "honeycomb" is a routed_panel material_keyword.
        # A Material with alias "honeycomb" but whose name/code do not
        # contain it should still trigger routed_panel detection.
        mat = Material(
            code="HC-001",
            name="Special Core Material",
            density_g_cm3=0.5,
            machinability=0.5,
            aliases=["honeycomb"],
        )
        shop = _shop(materials=[mat])
        part = _part(material="HC-001")

        family_id, _why = resolve_family(part, None, shop)
        # The alias "honeycomb" should cause routed_panel detection.
        assert family_id == "routed_panel", (
            f"Expected routed_panel via alias 'honeycomb', got {family_id!r}"
        )


# ===================================================================
# REM-OT-1144 — Shop-defined families always matched last
# ===================================================================

class TestShopFamilyPriority:
    """Shop-defined families must be checked before built-ins so they
    can win material detection when they share keywords."""

    def test_shop_family_wins_over_builtin(self):
        """A shop-defined family whose keyword also appears in a built-in
        family should be preferred over the built-in."""
        custom = ProcessFamily(
            id="custom_composite",
            name="Custom composite process",
            steps=[FamilyStep(kind="layup", description="Lay up")],
            material_keywords=["filament-wound"],  # same keyword as wound_tube
        )
        shop = _shop(process_families=[custom])
        part = _part(material="filament-wound tube")

        family_id, _why = resolve_family(part, None, shop)
        assert family_id == "custom_composite", (
            f"Shop-defined family should win over built-in wound_tube, "
            f"got {family_id!r}"
        )


# ===================================================================
# REM-OT-1138 — Unbounded substring keyword match misroutes
# ===================================================================

class TestKeywordWordBoundaryMatching:
    """_material_family must use word-boundary matching for ALL keywords,
    not a len(w) > 4 exception that allows substring hits."""

    def test_short_keyword_does_not_substring_match(self):
        """A keyword like 'abs' (3 chars, <= 4) must NOT match inside
        'absolutely' or 'absorption'.  The len(w) > 4 exception in the
        current code allows 'wound' (5 chars) to substring-match inside
        'rewound' or 'unwound' — this test checks the symmetric case."""
        # "abs" is a printed material_keyword (3 chars).
        # A material named "absolutely-not-printed" should NOT match.
        part = _part(material="absolutely-not-printed")
        family_id, _why = resolve_family(part, None, None)
        # Should be machined (default), not printed.
        assert family_id == MACHINED, (
            f"Short keyword 'abs' should not substring-match 'absolutely', "
            f"got {family_id!r}"
        )

    def test_long_keyword_requires_word_boundary(self):
        """A keyword longer than 4 chars (e.g. 'wound') must not match
        as a substring inside a longer word like 'rewound'."""
        part = _part(material="rewound spool assembly")
        family_id, _why = resolve_family(part, None, None)
        # "wound" is a wound_tube keyword (5 chars).  The current code
        # uses `w in t` for len(w) > 4, so "wound" matches inside
        # " rewound " — this is the bug.
        assert family_id == MACHINED, (
            f"Keyword 'wound' should not substring-match 'rewound', "
            f"got {family_id!r}"
        )


# ===================================================================
# REM-OT-1145 — shell_thickness_mm accepted by truthiness
# ===================================================================

class TestShellThicknessValidation:
    """resolve_family must not accept zero or negative shell_thickness_mm
    as a valid moulded-shell trigger."""

    def test_zero_shell_thickness_not_moulded_shell(self):
        """shell_thickness_mm=0 is falsy in Python, but if the code ever
        changes to `is not None`, zero would trigger moulded_shell.
        Currently 0 is falsy so it falls through — but negative values
        are truthy and would incorrectly trigger moulded_shell."""
        part = _part(shell_thickness_mm=-5.0)
        family_id, _why = resolve_family(part, None, None)
        assert family_id != "moulded_shell", (
            f"Negative shell_thickness_mm=-5.0 should not trigger "
            f"moulded_shell, got {family_id!r}"
        )

    def test_negative_shell_thickness_not_moulded_shell(self):
        """Explicitly test a negative value that is truthy."""
        part = _part(shell_thickness_mm=-1.5)
        family_id, _why = resolve_family(part, None, None)
        assert family_id != "moulded_shell", (
            f"Negative shell_thickness_mm=-1.5 should not trigger "
            f"moulded_shell, got {family_id!r}"
        )


# ===================================================================
# REM-OT-1141 — Planarity guard treats None as planar
# ===================================================================

class TestPlanarityGuardNoneHandling:
    """When is_planar_constant_thickness is None (unknown), the planarity
    guard should NOT treat the part as planar.  A part with curved/tapered
    geometry should not become a flat routed_panel just because the flag
    was never computed."""

    def test_none_planarity_with_material_does_not_default_to_routed_panel(self):
        """A part whose material matches routed_panel keywords but whose
        planarity flag is None should not be silently routed as a flat
        panel — the guard should treat None as non-planar (or flag it)."""
        part = _part(material="GFRP laminate sheet")
        geo = _geo(
            is_planar_constant_thickness=None,  # unknown
            members=[],
        )
        family_id, _why = resolve_family(part, geo, None)
        # With the bug: by_mat == "routed_panel", geo.is_planar_constant_thickness
        # is None (not False), so the guard is skipped and routed_panel is returned.
        # The fix should treat None as non-planar, preventing routed_panel.
        assert family_id != "routed_panel", (
            f"Unknown planarity (None) should not default to routed_panel, "
            f"got {family_id!r} (why: {_why!r})"
        )


# ===================================================================
# REM-OT-1139 — Unknown family id reports non-machined
# ===================================================================

class TestUnknownFamilyIsMachined:
    """is_machined must return True for family ids not present in the
    catalogue, matching resolve_family's MACHINED fallback for unknown
    declared families."""

    def test_unknown_family_id_is_machined(self):
        """resolve_family returns MACHINED for an unknown declared family,
        so is_machined must agree and return True."""
        result = is_machined("totally_unknown_family_xyz")
        assert result is True, (
            f"is_machined('totally_unknown_family_xyz') should be True "
            f"(matching resolve_family's MACHINED fallback), got {result}"
        )

    def test_none_family_is_machined(self):
        """None family should be machined (default)."""
        assert is_machined(None) is True

    def test_machined_family_is_machined(self):
        """The explicit MACHINED id should be machined."""
        assert is_machined(MACHINED) is True

    def test_buy_family_is_not_machined(self):
        """A bought item is not machined."""
        assert is_machined("buy") is False

    def test_known_non_machined_family(self):
        """A known non-machined built-in family should return False."""
        assert is_machined("printed") is False
