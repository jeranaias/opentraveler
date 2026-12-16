"""Regression tests for OT-W2-SHOPCONF-VALIDATE-PY.

Covers:
* REM-OT-1567: CUTTING_KINDS / MACHINING_RULES align with and derive from live registries
* REM-OT-1565: deferred imports degrade with structured problems on ImportError
* REM-OT-1562: _wc_data_fields handles non-dataclass WorkCenterData safely
* REM-OT-1564: no fragile private _norm import from mfgr.routing.shop
* REM-OT-1566: token-boundary core detection avoids false positives like Hardcore/Steps/Encore
"""

from __future__ import annotations

import ast
from pathlib import Path
import sys
from types import SimpleNamespace

from pydantic import BaseModel

from mfgr.model import BUILTIN_WC_KINDS, Material
from mfgr.routing import shop as routing_shop
from mfgr.shopconf import validate
from mfgr.shopconf.store import seed_shop


def test_cutting_kinds_and_machining_rules_match_live_registries():
    demo = routing_shop.demo_shop()
    assert set(validate.CUTTING_KINDS) <= set(BUILTIN_WC_KINDS)
    assert set(validate.MACHINING_WC_KINDS) <= set(BUILTIN_WC_KINDS)
    assert set(validate.MACHINING_RULES) <= set(demo.rules)
    live_cutting = validate._live_cutting_kinds(set(BUILTIN_WC_KINDS), routing_shop)
    assert live_cutting == {"mill_3ax", "mill_5ax", "lathe"}


def test_deferred_imports_degrade_gracefully_with_problems_on_import_error(monkeypatch):
    shop = seed_shop()
    monkeypatch.setitem(sys.modules, "mfgr.routing.shop", None)
    probs = validate.problems(shop)
    assert any(p["section"] == "work_centers" and p["field"] == "physics" for p in probs), probs
    assert any(p["section"] == "materials" and p["field"] == "cutting_class" for p in probs), probs


def test_non_dataclass_work_center_data_does_not_raise_attribute_error(monkeypatch):
    shop = seed_shop()

    class PydanticWCData(BaseModel):
        spindle_kw: float = 0.0
        rapid_mm_min: float = 25000.0
        tool_change_min: float = 0.08
        load_unload_min: float = 1.0
        fixture_min: float = 15.0
        tool_load_min: float = 1.5
        prove_out_min: float = 10.0
        mrr_factor: float = 1.0
        max_sheet_mm: dict[str, float] = {}
        overhead_rate_per_hr: float = 25.0
        sub_spindle: bool = False

    monkeypatch.setattr(routing_shop, "WorkCenterData", PydanticWCData)
    assert validate.problems(shop) == []

    # Empty non-dataclass schema emits explicit schema problem rather than AttributeError
    monkeypatch.setattr(routing_shop, "WorkCenterData", SimpleNamespace())
    probs = validate.problems(shop)
    assert any(p["field"] == "physics" and "schema unavailable" in p["message"].lower() for p in probs)


def test_validate_does_not_import_private_norm_from_routing_shop(monkeypatch):
    src = Path(validate.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "mfgr.routing.shop":
            imported = {alias.name for alias in node.names}
            assert "_norm" not in imported
    monkeypatch.delattr(routing_shop, "_norm", raising=False)
    shop = seed_shop()
    dup_mat = Material(
        code="AL6082", name="Al 6082", density_g_cm3=2.7, machinability=0.9, aliases=["6061-T6"],
    )
    probs = validate.problems(shop.model_copy(update={"materials": [*shop.materials, dup_mat]}))
    assert any(p["row"] == "AL6082" and p["field"] == "aliases" for p in probs)


def test_core_density_word_boundary_avoids_substring_false_positives():
    base = seed_shop()
    hardcore = Material(code="HC-STEEL", name="Hardcore Steel", density_g_cm3=0.15, machinability=0.5)
    steps = Material(code="STEPS-AL", name="Steps Alloy", density_g_cm3=0.15, machinability=1.0)
    foam = Material(code="PVC-FOAM-80", name="PVC foam core", density_g_cm3=0.08, machinability=2.0)

    probs = validate.problems(base.model_copy(update={"materials": [*base.materials, hardcore, steps, foam]}))
    bad_dens = {p["row"] for p in probs if p["field"] == "density_g_cm3"}
    assert "HC-STEEL" in bad_dens
    assert "STEPS-AL" in bad_dens
    assert "PVC-FOAM-80" not in bad_dens
