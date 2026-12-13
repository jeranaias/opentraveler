"""Reproducer tests for documentation accuracy in src/mfgr/shopconf/__init__.py.

Each test asserts a property that the module docstring *should* guarantee
but currently does not, causing failures on the unfixed codebase.
"""

import ast
import importlib
import inspect
import pathlib
import textwrap

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_MODULE_PATH = pathlib.Path(__file__).resolve().parents[1] / "src" / "mfgr" / "shopconf" / "__init__.py"
_STORE_PATH = _MODULE_PATH.parent / "store.py"
_RULES_PATH = _MODULE_PATH.parent.parent / "routing" / "rules.py"


def _read(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8")


def _module_docstring() -> str:
    """Return the module-level docstring of mfgr.shopconf."""
    mod = importlib.import_module("mfgr.shopconf")
    doc = mod.__doc__ or ""
    return textwrap.dedent(doc)


def _store_source() -> str:
    return _read(_STORE_PATH)


def _store_ast() -> ast.Module:
    return ast.parse(_store_source())


def _store_class_methods(cls_name: str) -> dict[str, ast.FunctionDef]:
    """Return {method_name: FunctionDef} for *cls_name* in store.py."""
    tree = _store_ast()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == cls_name:
            return {
                item.name: item
                for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
    return {}


def _store_top_level_names() -> set[str]:
    """All top-level function/class/assignment names in store.py."""
    tree = _store_ast()
    names: set[str] = set()
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    names.add(tgt.id)
    return names


# ===================================================================
# REM-OT-1527 — Docstring references ShopFile.save() which does not exist
# ===================================================================

class TestShopFileSaveDoesNotExist:
    """Docstring says ``ShopFile.save()`` but the real mutator is ``write(shop)``."""

    def test_docstring_does_not_reference_nonexistent_save(self):
        """The module docstring must not advertise a ``save()`` method
        that is absent from ``ShopFile``."""
        doc = _module_docstring()
        store_methods = _store_class_methods("ShopFile")

        # The real mutator should be 'write'
        assert "write" in store_methods, (
            "ShopFile is expected to have a 'write' method"
        )

        # If the docstring mentions save() in the context of ShopFile,
        # then ShopFile must actually expose it.
        mentions_save_for_shopfile = (
            "ShopFile" in doc and ".save()" in doc
        )
        if mentions_save_for_shopfile:
            assert "save" in store_methods, (
                "Docstring references ShopFile.save() but ShopFile has no "
                "'save' method — the documented API is broken"
            )

    def test_write_method_exists_on_shopfile(self):
        """ShopFile.write must exist as the canonical mutator."""
        methods = _store_class_methods("ShopFile")
        assert "write" in methods, (
            "ShopFile.write() is the real mutator and must exist"
        )


# ===================================================================
# REM-OT-1528 — Docstring names demo_shop(); store exposes seed_shop
# ===================================================================

class TestDemoShopNaming:
    """Docstring says ``demo_shop()`` but the store may expose ``seed_shop``."""

    def test_docstring_reference_matches_store_surface(self):
        """If the docstring references ``demo_shop()``, that name must
        actually be importable from the store module."""
        doc = _module_docstring()
        store_names = _store_top_level_names()

        if "demo_shop" in doc:
            assert "demo_shop" in store_names, (
                "Docstring references demo_shop() but store.py does not "
                "expose a top-level 'demo_shop' name"
            )

    def test_seed_shop_or_demo_shop_exists_in_store(self):
        """At least one of the two seeding entry points must exist."""
        store_names = _store_top_level_names()
        assert "seed_shop" in store_names or "demo_shop" in store_names, (
            "store.py must expose either seed_shop or demo_shop"
        )


# ===================================================================
# REM-OT-1531 — Resolution order documented without precedence contract
# ===================================================================

class TestResolutionOrderDocumented:
    """The docstring must document the actual precedence for shop_path."""

    def test_docstring_mentions_env_var_precedence(self):
        """The docstring should state the precedence order for resolving
        the shop file path (env var vs data-dir fallback)."""
        doc = _module_docstring().lower()
        # The docstring should mention both resolution sources
        has_env_ref = "mfgr_shop_config" in doc
        has_data_dir_ref = "mfgr_data_dir" in doc or "data_dir" in doc

        # At minimum, both env vars should be mentioned for the contract
        # to be verifiable by consumers
        assert has_env_ref and has_data_dir_ref, (
            "Module docstring must document both MFGR_SHOP_CONFIG and "
            "MFGR_DATA_DIR resolution sources with their precedence order"
        )

    def test_store_shop_path_uses_env_var(self):
        """Verify that store.shop_path actually reads MFGR_SHOP_CONFIG."""
        src = _store_source()
        assert "MFGR_SHOP_CONFIG" in src, (
            "store.py must reference MFGR_SHOP_CONFIG for path resolution"
        )


# ===================================================================
# REM-OT-1532 — Docstring omits unauthenticated mutable config warning
# ===================================================================

class TestUnauthenticatedConfigWarning:
    """The docstring must warn that shop-file edits are unauthenticated."""

    def test_docstring_warns_about_unauthenticated_edits(self):
        """The module docstring should state that shop-file edits are
        unauthenticated local config not covered by release provenance."""
        doc = _module_docstring().lower()
        # Look for security-relevant language
        has_unauth = "unauthenticated" in doc or "unauthorized" in doc
        has_provenance = "sha-256" in doc or "sha256" in doc or "provenance" in doc
        has_review = "validate" in doc or "review" in doc

        assert has_unauth or has_provenance, (
            "Module docstring must warn that shop-file edits are "
            "unauthenticated and not covered by release SHA-256 provenance"
        )


# ===================================================================
# REM-OT-1529 — Two divergent CSV stacks documented as one
# ===================================================================

class TestCsvStackDivergence:
    """The docstring asserts one canonical CSV path; two stacks exist."""

    def test_both_csv_modules_exist(self):
        """Both mfgr.shopconf.csvio and mfgr.shopio must exist as modules."""
        importlib.import_module("mfgr.shopconf.csvio")
        importlib.import_module("mfgr.shopio")

    def test_docstring_acknowledges_multiple_csv_paths(self):
        """If two CSV stacks exist, the docstring should not imply a single
        canonical path without acknowledging the other."""
        doc = _module_docstring().lower()
        # The docstring currently says "csvio -> the mfgr.shopio CSV sheets"
        # implying csvio is the sole bridge. Check if both are mentioned.
        mentions_csvio = "csvio" in doc
        mentions_shopio = "shopio" in doc

        # Both modules exist; docstring should reference both or clarify
        # which is canonical
        assert mentions_csvio and mentions_shopio, (
            "Module docstring references only one CSV stack. Both "
            "mfgr.shopconf.csvio and mfgr.shopio exist and should be "
            "acknowledged or the canonical one should be explicitly stated"
        )


# ===================================================================
# REM-OT-1530 — Import-light claim contradicts routing.rules dependency
# ===================================================================

class TestImportLightClaim:
    """Docstring claims import-light but routing.rules imports match."""

    def test_routing_rules_imports_shopconf_match(self):
        """Verify that mfgr.routing.rules imports from mfgr.shopconf.match."""
        rules_src = _read(_RULES_PATH)
        tree = ast.parse(rules_src)

        imports_match = False
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.module and "shopconf" in node.module and "match" in node.module:
                    imports_match = True
                    break
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if "shopconf" in alias.name and "match" in alias.name:
                        imports_match = True
                        break

        assert imports_match, (
            "Expected mfgr.routing.rules to import from mfgr.shopconf.match"
        )

    def test_docstring_import_light_claim_is_accurate(self):
        """The docstring says 'import-light' and mentions routing.rules
        imports match. Verify the claim is internally consistent:
        __init__.py must NOT re-export match (which would defeat import-light).
        """
        doc = _module_docstring()
        init_src = _read(_MODULE_PATH)
        init_tree = ast.parse(init_src)

        # Check if __init__.py imports match at module level
        init_imports_match = False
        for node in ast.iter_child_nodes(init_tree):
            if isinstance(node, ast.ImportFrom):
                if node.module and "match" in (node.module or ""):
                    init_imports_match = True
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if "match" in alias.name:
                        init_imports_match = True

        # If docstring claims import-light, __init__ must not eagerly import match
        claims_import_light = "import-light" in doc.lower() or "import light" in doc.lower()
        if claims_import_light:
            assert not init_imports_match, (
                "Docstring claims 'import-light' but __init__.py eagerly "
                "imports match, contradicting the stated design goal"
            )

    def test_routing_rules_does_not_trigger_full_shopconf_init(self):
        """Importing mfgr.routing.rules should not pull in the full
        shopconf __init__ surface if the import-light claim holds."""
        # We check that routing.rules imports match directly (not via __init__)
        rules_src = _read(_RULES_PATH)
        # If it does "from mfgr.shopconf import match" that triggers __init__
        # If it does "from mfgr.shopconf.match import ..." it does not
        triggers_init = "from mfgr.shopconf import" in rules_src and "match" in rules_src

        doc = _module_docstring().lower()
        claims_import_light = "import-light" in doc or "import light" in doc

        if claims_import_light and triggers_init:
            pytest.fail(
                "routing.rules imports from mfgr.shopconf (triggering __init__) "
                "which contradicts the import-light claim in the docstring"
            )
