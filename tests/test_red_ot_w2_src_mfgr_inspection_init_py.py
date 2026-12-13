"""Reproducer tests for documentation/signature mismatches in
src/mfgr/inspection/__init__.py.

Three defects are exercised:

1. The module docstring advertises "sampling" but no sampling entry point
   is exported or documented.
2. The documented ``draft_plan`` signature omits ``engineer_tolerances``
   and ``shop`` parameters that the live function accepts.
3. The documented ``coverage_gaps`` signature omits the live ``part``
   parameter.

Each test asserts the *correct* (post-fix) behaviour so that it fails
against the current buggy code and passes once the docstring and/or
exports are repaired.
"""

import inspect
import textwrap

import pytest

import mfgr.inspection as pkg


# ------------------------------------------------------------------ #
# Helpers                                                             #
# ------------------------------------------------------------------ #

def _module_docstring() -> str:
    """Return the module-level docstring, stripped of leading whitespace."""
    return textwrap.dedent(pkg.__doc__ or "")


def _docstring_entry_point_lines() -> list[str]:
    """Return lines from the docstring that look like entry-point signatures."""
    lines = _module_docstring().splitlines()
    return [ln.strip() for ln in lines if "draft_plan" in ln or "coverage_gaps" in ln]


# ------------------------------------------------------------------ #
# REM-OT-1349: "sampling" advertised but not exported                 #
# ------------------------------------------------------------------ #

class TestSamplingAdvertisedButNotExported:
    """The docstring claims a 'sampling' capability that has no
    corresponding export or documented entry point."""

    def test_docstring_should_not_advertise_unexported_sampling(self):
        """If the docstring mentions 'sampling', there must be a
        corresponding public name in ``__all__`` or a module attribute
        whose name contains 'sampling'."""
        doc = _module_docstring().lower()
        if "sampling" not in doc:
            # Docstring was fixed by removing the word — pass.
            return

        # The docstring still advertises sampling.  Verify that at least
        # one public symbol relates to sampling.
        all_names = getattr(pkg, "__all__", [])
        sampling_exports = [n for n in all_names if "sampling" in n.lower()]
        module_attrs = [
            name for name in dir(pkg)
            if "sampling" in name.lower() and not name.startswith("_")
        ]
        assert sampling_exports or module_attrs, (
            "Module docstring advertises 'sampling' but no public name "
            "containing 'sampling' is exported or accessible. "
            "Either remove 'sampling' from the docstring or export a "
            "real sampling entry point."
        )

    def test_all_contains_only_real_symbols(self):
        """Every name listed in ``__all__`` must actually exist on the
        package.  Additionally, if 'sampling' is mentioned in the
        docstring, ``__all__`` must include a sampling-related symbol."""
        all_names = getattr(pkg, "__all__", [])
        for name in all_names:
            assert hasattr(pkg, name), (
                f"__all__ lists '{name}' but the package has no such attribute"
            )

        doc = _module_docstring().lower()
        if "sampling" in doc:
            has_sampling = any("sampling" in n.lower() for n in all_names)
            assert has_sampling, (
                "Docstring advertises 'sampling' but __all__ does not "
                "include any sampling-related symbol."
            )


# ------------------------------------------------------------------ #
# REM-OT-1347: draft_plan docstring signature is incomplete           #
# ------------------------------------------------------------------ #

class TestDraftPlanDocstringSignatureIncomplete:
    """The docstring entry-point line for ``draft_plan`` must reflect
    the full live signature, including ``engineer_tolerances`` and
    ``shop`` parameters."""

    def test_live_draft_plan_has_engineer_tolerances_and_shop(self):
        """The actual ``draft_plan`` function must accept
        ``engineer_tolerances`` and ``shop`` keyword parameters."""
        fn = pkg.draft_plan
        sig = inspect.signature(fn)
        params = sig.parameters

        assert "engineer_tolerances" in params, (
            "draft_plan does not accept 'engineer_tolerances' — "
            "cannot verify docstring completeness"
        )
        assert "shop" in params, (
            "draft_plan does not accept 'shop' — "
            "cannot verify docstring completeness"
        )

    def test_docstring_draft_plan_line_includes_all_params(self):
        """The docstring line documenting ``draft_plan`` must mention
        ``engineer_tolerances`` and ``shop``."""
        ep_lines = _docstring_entry_point_lines()
        draft_lines = [ln for ln in ep_lines if "draft_plan" in ln]
        assert draft_lines, "No docstring entry-point line found for draft_plan"

        combined = " ".join(draft_lines)
        assert "engineer_tolerances" in combined, (
            "Docstring entry-point for draft_plan does not mention "
            "'engineer_tolerances'.  The documented signature is "
            "incomplete."
        )
        assert "shop" in combined, (
            "Docstring entry-point for draft_plan does not mention "
            "'shop'.  The documented signature is incomplete."
        )


# ------------------------------------------------------------------ #
# REM-OT-1346: coverage_gaps docstring signature omits 'part'         #
# ------------------------------------------------------------------ #

class TestCoverageGapsDocstringSignatureIncomplete:
    """The docstring entry-point line for ``coverage_gaps`` must
    reflect the live signature, including the ``part`` parameter."""

    def test_live_coverage_gaps_has_part_parameter(self):
        """The actual ``coverage_gaps`` function must accept a ``part``
        parameter (possibly optional)."""
        fn = pkg.coverage_gaps
        sig = inspect.signature(fn)
        params = sig.parameters

        assert "part" in params, (
            "coverage_gaps does not accept 'part' — "
            "cannot verify docstring completeness"
        )

    def test_docstring_coverage_gaps_line_includes_part(self):
        """The docstring line documenting ``coverage_gaps`` must mention
        ``part``."""
        ep_lines = _docstring_entry_point_lines()
        gap_lines = [ln for ln in ep_lines if "coverage_gaps" in ln]
        assert gap_lines, "No docstring entry-point line found for coverage_gaps"

        combined = " ".join(gap_lines)
        assert "part" in combined, (
            "Docstring entry-point for coverage_gaps does not mention "
            "'part'.  The documented signature is incomplete."
        )

    def test_docstring_coverage_gaps_matches_live_signature_params(self):
        """Every parameter in the live ``coverage_gaps`` signature must
        appear in the docstring entry-point line."""
        fn = pkg.coverage_gaps
        sig = inspect.signature(fn)
        live_params = set(sig.parameters.keys())

        ep_lines = _docstring_entry_point_lines()
        gap_lines = [ln for ln in ep_lines if "coverage_gaps" in ln]
        assert gap_lines, "No docstring entry-point line found for coverage_gaps"

        combined = " ".join(gap_lines)
        missing = [p for p in live_params if p not in combined]
        assert not missing, (
            f"Docstring entry-point for coverage_gaps is missing "
            f"parameter(s): {missing}.  Live signature has: "
            f"{sorted(live_params)}"
        )
