"""Adversarial reproducer tests for src/mfgr/families/printing.py.

Each test asserts the *safe* behaviour that the fix must deliver.
All four tests are expected to FAIL on the current buggy code
and PASS once the corresponding fix is applied.
"""

import math

import pytest

from mfgr.families.printing import (
    AXIS_VEC,
    axis_vec,
    load_vec,
    out_of_layer_deg,
    resolve,
)
from mfgr.model import (
    BBox,
    PartGeometry,
    PartInput,
    PrintDefault,
    PrintShop,
    PrintSpec,
    ShopConfig,
    Vec3,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _minimal_geo() -> PartGeometry:
    """Smallest valid PartGeometry that satisfies the model's required fields."""
    return PartGeometry(
        source_file="test.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=10, y=10, z=10)),
        volume_mm3=1000.0,
        surface_area_mm2=600.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock="plate",
        stock_size_mm=(10.0, 10.0, 10.0),
        removed_volume_mm3=0.0,
        features=[],
    )


def _minimal_shop() -> ShopConfig:
    return ShopConfig(name="test-shop", work_centers=[], materials=[])


# ===================================================================
# REM-OT-1162 — axis_vec raises KeyError on unrecognized axis string
# ===================================================================

class TestAxisVecGuardsUnrecognizedInput:
    """axis_vec must raise a typed ValueError (not a bare KeyError) when
    the axis string does not map to a known model axis."""

    @pytest.mark.parametrize("bad_input", [
        "q",           # single letter not in AXIS_VEC
        "+w",          # sign-prefixed but unknown letter
        "-foo",        # sign-prefixed garbage
        "123",         # numeric string
        "xx",          # repeated unknown letter
    ])
    def test_raises_value_error_not_key_error(self, bad_input: str):
        """A bare KeyError is an implementation leak; the public contract
        should be ValueError with a descriptive message."""
        with pytest.raises(ValueError, match="[Uu]nknown.*axis"):
            axis_vec(bad_input)

    def test_valid_axes_still_work(self):
        """Sanity: the six valid axis strings must continue to work."""
        for axis in ("+x", "-x", "+y", "-y", "+z", "-z",
                      "x", "y", "z"):
            v = axis_vec(axis)
            assert len(v) == 3
            assert all(isinstance(c, float) for c in v)

    def test_error_message_includes_bad_input(self):
        """The ValueError message must name the offending input for debuggability."""
        with pytest.raises(ValueError, match="banana"):
            axis_vec("banana")


# ===================================================================
# REM-OT-1164 — Hard-coded powder-bed process list omits new processes
# ===================================================================

class TestPowderBedProcessSetIsAuthoritative:
    """The resolve() function hard-codes ``("SLS", "MJF")`` to strip FDM-only
    settings.  A module-level POWDER_BED_PROCESSES set (or equivalent) must be
    the single source of truth so that adding a new powder-bed process
    (e.g. EBM, DMLS) only requires updating one place."""

    def test_module_exposes_powder_bed_set(self):
        """The module must export a named set/frozenset of powder-bed processes
        so downstream code and tests can reference it without duplicating the
        literal tuple."""
        import mfgr.families.printing as mod
        powder = getattr(mod, "POWDER_BED_PROCESSES", None)
        assert powder is not None, (
            "Expected a module-level POWDER_BED_PROCESSES set/frozenset "
            "to centralise the powder-bed process list"
        )
        assert isinstance(powder, (set, frozenset))
        # Must contain the two currently known powder-bed processes
        assert "SLS" in powder
        assert "MJF" in powder

    def test_resolve_strips_fdm_fields_for_any_powder_bed_process(self):
        """When a powder-bed process is set, FDM-only fields (nozzle, walls,
        infill) sourced from defaults must be stripped.  This must work for
        every member of POWDER_BED_PROCESSES, not just SLS and MJF."""
        import mfgr.families.printing as mod
        powder = getattr(mod, "POWDER_BED_PROCESSES", {"SLS", "MJF"})

        for proc in powder:
            spec = PrintSpec(process=proc)
            shop = ShopConfig(
                name="test",
                work_centers=[],
                materials=[],
                printing=PrintShop(
                    defaults=[
                        PrintDefault(
                            material="NylonPowder",
                            spec=PrintSpec(
                                nozzle_mm=0.4,
                                walls=3,
                                infill_pct=25.0,
                            ),
                        ),
                    ],
                ),
            )
            part = PartInput(
                part_number="PB-TEST",
                material="NylonPowder",
                print_spec=spec,
            )
            geo = _minimal_geo()
            result = resolve(part, geo, shop)
            # FDM-only fields from defaults must be stripped for powder-bed
            assert result.spec.nozzle_mm is None, (
                f"nozzle_mm should be stripped for powder-bed process {proc}"
            )
            assert result.spec.walls is None, (
                f"walls should be stripped for powder-bed process {proc}"
            )


# ===================================================================
# REM-OT-1161 — Bare assert on out_of_layer_deg return value
# ===================================================================

class TestNoBareAssertOnLayerAngle:
    """The production code must not rely on a bare ``assert`` to guard the
    return value of out_of_layer_deg.  An explicit guard (if/else or
    early return) must handle the None case gracefully."""

    def test_source_has_no_bare_assert_for_ang(self):
        """Scan the module source for the pattern ``assert ang is not None``
        which is a bare assert in a production path.  After the fix this
        must be replaced with an explicit guard."""
        import inspect
        import mfgr.families.printing as mod

        source = inspect.getsource(mod)
        # The bare assert pattern: "assert ang is not None"
        # After the fix, this should be replaced with an if-guard.
        assert "assert ang is not None" not in source, (
            "Bare assert on out_of_layer_deg return value found in "
            "production code; replace with an explicit guard"
        )

    def test_structural_part_with_unreadable_load_direction_does_not_crash(self):
        """A structural part whose load_direction cannot be parsed by
        load_vec must not crash the resolve() function.  The current code
        has a branch that calls out_of_layer_deg and then asserts the
        result is not None; if load_direction is a non-None value that
        load_vec cannot parse, the assert fires.  After the fix, the
        function should handle this gracefully (e.g. add a question)."""
        # A load_direction that is not None but load_vec returns None for:
        # a string that is not a model axis and not a vector
        part = PartInput(
            part_number="STRUCT-FAIL",
            material="PA12-CF",  # carbon-fibre nylon → structural
            print_spec=PrintSpec(
                structural=True,
                load_direction="diagonal-ish",  # not a valid axis or vector
                load_n=500.0,
                orientation="+z",
            ),
        )
        geo = _minimal_geo()
        shop = _minimal_shop()

        # Must not raise AssertionError
        try:
            result = resolve(part, geo, shop)
        except AssertionError:
            pytest.fail(
                "resolve() raised AssertionError on a structural part with "
                "an unparseable load_direction; use an explicit guard instead"
            )

        # Should produce a question about the unreadable load direction
        all_text = " ".join(result.questions)
        assert "load" in all_text.lower() or "direction" in all_text.lower(), (
            "Expected a question about the unreadable load direction"
        )


# ===================================================================
# REM-OT-1165 — match_default redundant concatenation on every call
# ===================================================================

class TestMatchDefaultPerformance:
    """match_default rebuilds the concatenation set from the defaults list
    on every invocation.  For large default lists this is wasteful.  The fix
    should precompute normalised keys at module load time (or cache them).
    This test verifies that the module exposes a precomputed structure."""

    def test_module_has_precomputed_default_keys(self):
        """After the fix, the module should expose a precomputed mapping or
        cache so that match_default does not rebuild the concatenation set
        from scratch on every call.  We check for a module-level attribute
        that stores precomputed normalised keys."""
        import mfgr.families.printing as mod

        # The fix should add something like _DEFAULT_KEYS_CACHE or
        # precompute on BUILTIN_DEFAULTS.  We look for any module-level
        # dict/list that maps material keys to defaults.
        precomputed = (
            getattr(mod, "_DEFAULT_KEYS_CACHE", None)
            or getattr(mod, "_PRECOMPUTED_DEFAULTS", None)
            or getattr(mod, "_NORMALIZED_DEFAULTS", None)
        )
        assert precomputed is not None, (
            "Expected a module-level precomputed cache for match_default "
            "normalised keys (e.g. _DEFAULT_KEYS_CACHE, _PRECOMPUTED_DEFAULTS, "
            "or _NORMALIZED_DEFAULTS)"
        )

    def test_match_default_result_unchanged_after_caching(self):
        """The cached version must return the same result as the current
        implementation for all built-in defaults."""
        from mfgr.families.printing import BUILTIN_DEFAULTS, match_default

        for d in BUILTIN_DEFAULTS:
            result = match_default(d.material, BUILTIN_DEFAULTS)
            assert result is not None, f"No match for {d.material}"
            assert result.material == d.material, (
                f"match_default({d.material!r}) returned {result.material!r}"
            )
