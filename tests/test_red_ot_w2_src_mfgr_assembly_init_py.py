"""Reproducer tests for REM-OT-0168 and REM-OT-0169.

REM-OT-0168: The package docstring in ``src/mfgr/assembly/__init__.py``
             advertises a ``:mod:`.sequence`` module that does not exist
             in the production source tree.

REM-OT-0169: The human-only approval invariant is stated in prose only;
             no enforcing symbols are cited and no code-level guard is
             exercised by the package-level surface.
"""

import importlib
import inspect
import pathlib
import re

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_ASSEMBLY_DIR = pathlib.Path(__file__).resolve().parents[1] / "src" / "mfgr" / "assembly"
_INIT_PY = _ASSEMBLY_DIR / "__init__.py"


def _read_init_docstring() -> str:
    """Return the module-level docstring of ``mfgr.assembly``."""
    mod = importlib.import_module("mfgr.assembly")
    return mod.__doc__ or ""


def _production_tree_modules() -> set[str]:
    """Return the set of ``.py`` stem names present in the assembly package."""
    return {p.stem for p in _ASSEMBLY_DIR.glob("*.py")}


# ---------------------------------------------------------------------------
# REM-OT-0168 — docstring references a non-existent .sequence module
# ---------------------------------------------------------------------------


class TestRemOt0168SequenceModuleReference:
    """The package docstring must not advertise modules absent from the tree."""

    def test_sequence_module_does_not_exist_on_disk(self):
        """Confirm the production tree truly lacks assembly/sequence.py."""
        modules = _production_tree_modules()
        assert "sequence" not in modules, (
            "assembly/sequence.py exists on disk — finding may be stale"
        )

    def test_docstring_does_not_reference_missing_sequence_module(self):
        """The docstring must not contain :mod:`.sequence` when the file is absent."""
        doc = _read_init_docstring()
        # Look for any reST role or plain reference to ".sequence"
        pattern = re.compile(r":mod:`\.sequence`|\.sequence\b")
        matches = pattern.findall(doc)
        assert matches == [], (
            f"Package docstring references non-existent module(s): {matches}. "
            "Retarget to :mod:`.propose` or add assembly/sequence.py."
        )

    def test_all_docstring_module_refs_exist_on_disk(self):
        """Every :mod:`.X` reference in the docstring must resolve to a real file."""
        doc = _read_init_docstring()
        refs = re.findall(r":mod:`\.(\w+)`", doc)
        modules = _production_tree_modules()
        missing = [r for r in refs if r not in modules]
        assert missing == [], (
            f"Docstring references modules not in the production tree: {missing}"
        )


# ---------------------------------------------------------------------------
# REM-OT-0169 — human-only approval invariant lacks code-level anchor
# ---------------------------------------------------------------------------


class TestRemOt0169HumanApprovalInvariant:
    """The human-only approval invariant must cite enforcing symbols."""

    def test_docstring_cites_enforcing_symbols(self):
        """The invariant sentence must reference concrete guard symbols."""
        doc = _read_init_docstring()
        # The docstring should mention at least one of the known guard
        # symbols that enforce the human-only approval rule.
        guard_symbols = [
            "acting",          # api.auth.acting
            "_who",            # api.assembly._who
            "is_human",        # potential guard
            "actor_type",      # potential guard
            "human_only",      # potential guard
        ]
        cited = [s for s in guard_symbols if s in doc]
        assert cited != [], (
            "Package docstring states the human-only approval invariant in "
            "prose but does not cite any enforcing symbol (e.g. "
            "api.auth.acting, api.assembly._who). Add a citation so the "
            "invariant has a code-level anchor."
        )

    def test_assembly_service_exposes_actor_guard(self):
        """The assembly service must expose a callable that gates on actor identity."""
        svc_mod = importlib.import_module("mfgr.assembly.service")
        # Look for a function or method that checks actor identity before
        # allowing approval / release / waiver operations.
        source = inspect.getsource(svc_mod)
        guard_patterns = [
            r"acting",
            r"_who",
            r"is_human",
            r"actor_type",
            r"human_only",
            r"agent",
        ]
        found = any(re.search(p, source) for p in guard_patterns)
        assert found, (
            "mfgr.assembly.service does not contain any actor-identity guard "
            "logic. The human-only approval invariant needs a code-level "
            "enforcement point in the service layer."
        )

    def test_api_assembly_module_has_actor_guard(self):
        """The API assembly endpoint must guard approval against agent actors."""
        api_asm = importlib.import_module("mfgr.api.assembly")
        source = inspect.getsource(api_asm)
        # The API layer should reference actor identity or auth checks
        guard_patterns = [
            r"acting",
            r"_who",
            r"auth",
            r"actor",
            r"agent",
            r"human",
        ]
        found = any(re.search(p, source) for p in guard_patterns)
        assert found, (
            "mfgr.api.assembly does not reference actor identity or auth "
            "guards. Agent actors must be blocked from approve/waive/release "
            "at the API boundary."
        )
