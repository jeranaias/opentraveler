"""REM-OT-0497: CarbonBackend ABC must declare attach_documents and set_release_context.

The ABC in base.py defines the contract every backend must satisfy.  Both
HttpBackend and DbBackend implement ``attach_documents`` and
``set_release_context``, yet the ABC omits them entirely.  This means:

* A new backend can be written without implementing these methods and the
  type-checker / runtime will not complain.
* Callers cannot rely on the interface guarantee that these methods exist.

The fix is to add them to the ABC — either as ``@abstractmethod`` (if every
backend must implement them) or as concrete methods raising
``NotImplementedError`` (matching the assembly capability-probe pattern used
by ``upsert_item``, ``replace_bom``, etc.).

These tests assert the expected post-fix state and will FAIL on the current
buggy code.
"""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod

import pytest

from mfgr.carbon.base import CarbonBackend


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _abstract_method_names(cls: type) -> set[str]:
    """Return the set of abstract-method names declared on *cls*."""
    return {
        name
        for name in dir(cls)
        if getattr(getattr(cls, name, None), "__isabstractmethod__", False)
    }


def _all_public_method_names(cls: type) -> set[str]:
    """Return public method names defined directly on *cls* (not inherited)."""
    return {
        name
        for name, member in inspect.getmembers(cls, predicate=inspect.isfunction)
        if not name.startswith("_") and cls.__qualname__ in (member.__qualname__ or "")
    }


def _declared_on(cls: type, name: str) -> bool:
    """True if *name* is defined directly on *cls* (not inherited)."""
    return name in cls.__dict__


# ---------------------------------------------------------------------------
# Tests: attach_documents
# ---------------------------------------------------------------------------

class TestAttachDocumentsDeclared:
    """CarbonBackend must declare attach_documents so the contract is explicit."""

    def test_method_exists_on_abc(self):
        """attach_documents must be a declared member of CarbonBackend."""
        assert _declared_on(CarbonBackend, "attach_documents"), (
            "CarbonBackend does not declare attach_documents; "
            "both concrete backends implement it but the ABC omits it"
        )

    def test_method_is_callable_on_abc(self):
        """The declared member must be callable (a function or abstractmethod)."""
        attr = getattr(CarbonBackend, "attach_documents", None)
        assert attr is not None, "attach_documents is missing from CarbonBackend"
        assert callable(attr), "attach_documents is not callable"

    def test_method_is_abstract_or_raises_not_implemented(self):
        """attach_documents must be either @abstractmethod or raise NotImplementedError.

        This mirrors the two patterns already used in the ABC:
        - Core methods (ensure_shop, upsert_part, …) are @abstractmethod.
        - Assembly methods (upsert_item, replace_bom, …) raise NotImplementedError.
        """
        attr = getattr(CarbonBackend, "attach_documents", None)
        if attr is None:
            pytest.fail("attach_documents is missing from CarbonBackend")

        is_abstract = getattr(attr, "__isabstractmethod__", False)
        if is_abstract:
            # Good: declared as @abstractmethod — subclasses must implement.
            return

        # Not abstract: verify it raises NotImplementedError when called on the ABC.
        # We cannot instantiate the ABC directly, so we create a minimal concrete
        # subclass that does NOT override attach_documents and call it.
        class _Probe(CarbonBackend):
            def ensure_shop(self, shop):
                return {}
            def upsert_part(self, part):
                return ""
            def draft_make_method(self, item_id):
                return ""
            def replace_operations(self, make_method_id, ops, wc_map):
                return []
            def replace_inspection_plan(self, item_id, chars):
                return ""
            def activate(self, make_method_id, inspection_plan_id):
                pass
            def read_back(self, item_id):
                return {}

        probe = _Probe()
        with pytest.raises(NotImplementedError):
            probe.attach_documents("item-1", {})


# ---------------------------------------------------------------------------
# Tests: set_release_context
# ---------------------------------------------------------------------------

class TestSetReleaseContextDeclared:
    """CarbonBackend must declare set_release_context so the contract is explicit."""

    def test_method_exists_on_abc(self):
        """set_release_context must be a declared member of CarbonBackend."""
        assert _declared_on(CarbonBackend, "set_release_context"), (
            "CarbonBackend does not declare set_release_context; "
            "both concrete backends implement it but the ABC omits it"
        )

    def test_method_is_callable_on_abc(self):
        """The declared member must be callable (a function or abstractmethod)."""
        attr = getattr(CarbonBackend, "set_release_context", None)
        assert attr is not None, "set_release_context is missing from CarbonBackend"
        assert callable(attr), "set_release_context is not callable"

    def test_method_is_abstract_or_raises_not_implemented(self):
        """set_release_context must be either @abstractmethod or raise NotImplementedError."""
        attr = getattr(CarbonBackend, "set_release_context", None)
        if attr is None:
            pytest.fail("set_release_context is missing from CarbonBackend")

        is_abstract = getattr(attr, "__isabstractmethod__", False)
        if is_abstract:
            return

        class _Probe(CarbonBackend):
            def ensure_shop(self, shop):
                return {}
            def upsert_part(self, part):
                return ""
            def draft_make_method(self, item_id):
                return ""
            def replace_operations(self, make_method_id, ops, wc_map):
                return []
            def replace_inspection_plan(self, item_id, chars):
                return ""
            def activate(self, make_method_id, inspection_plan_id):
                pass
            def read_back(self, item_id):
                return {}

        probe = _Probe()
        with pytest.raises(NotImplementedError):
            probe.set_release_context({})


# ---------------------------------------------------------------------------
# Tests: consistency with existing assembly capability-probe pattern
# ---------------------------------------------------------------------------

class TestConsistencyWithExistingPattern:
    """The new methods should follow the same pattern as upsert_item / replace_bom:
    declared on the ABC, raising NotImplementedError by default (optional capability).
    """

    @pytest.mark.parametrize("method_name", ["upsert_item", "replace_bom", "replace_op_tools", "read_back_bom"])
    def test_existing_optional_methods_are_not_abstract(self, method_name: str):
        """Sanity: existing optional assembly methods are NOT @abstractmethod."""
        attr = getattr(CarbonBackend, method_name, None)
        assert attr is not None, f"{method_name} missing (baseline check)"
        assert not getattr(attr, "__isabstractmethod__", False), (
            f"{method_name} should not be abstract (baseline check)"
        )

    def test_attach_documents_follows_optional_pattern(self):
        """attach_documents should be declared like upsert_item (non-abstract, raises NotImplementedError)."""
        attr = getattr(CarbonBackend, "attach_documents", None)
        if attr is None:
            pytest.fail("attach_documents is missing from CarbonBackend")
        # It should NOT be abstract (matching the optional capability pattern)
        assert not getattr(attr, "__isabstractmethod__", False), (
            "attach_documents should follow the optional capability pattern "
            "(concrete method raising NotImplementedError), not @abstractmethod"
        )

    def test_set_release_context_follows_optional_pattern(self):
        """set_release_context should be declared like upsert_item (non-abstract, raises NotImplementedError)."""
        attr = getattr(CarbonBackend, "set_release_context", None)
        if attr is None:
            pytest.fail("set_release_context is missing from CarbonBackend")
        assert not getattr(attr, "__isabstractmethod__", False), (
            "set_release_context should follow the optional capability pattern "
            "(concrete method raising NotImplementedError), not @abstractmethod"
        )
