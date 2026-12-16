"""Regression coverage for the heatsink hero example's hole sizing constants.

The module docstring documents ``3.4 mm`` lug holes and ``2.5 x 6`` M3 tap-drill
holes, but the geometry code passes bare radii (``1.7`` and ``1.25``) straight
into ``Hole`` with no named constants. The documented dimensions and the
modelled dimensions therefore have two independent sources of truth and can
drift apart silently.

These tests pin the named constants and the ``Hole`` call sites that must
consume them, so the docstring and the model stay synchronised.
"""

from __future__ import annotations

import ast
import importlib
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TARGET = REPO_ROOT / "examples" / "hero" / "heatsink_block.py"

# Dimensions as documented in the module docstring.
LUG_HOLE_D_MM = 3.4
TAP_DRILL_D_MM = 2.5
TAP_DRILL_DEPTH_MM = 6.0


@pytest.fixture(scope="module")
def source() -> str:
    assert TARGET.is_file(), f"missing target module: {TARGET}"
    return TARGET.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def tree(source: str) -> ast.Module:
    return ast.parse(source, filename=str(TARGET))


def module_constants(tree: ast.Module) -> dict[str, object]:
    """Module-level ``NAME = <literal>`` assignments, as written in the source."""
    found: dict[str, object] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name):
            continue
        try:
            found[target.id] = ast.literal_eval(node.value)
        except ValueError:
            continue
    return found


def hole_calls(tree: ast.Module) -> list[ast.Call]:
    """Every ``Hole(...)`` call in the module."""
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "Hole"
    ]


def test_lug_hole_diameter_is_a_named_constant(tree: ast.Module) -> None:
    """The 3.4 mm lug hole diameter is declared once, next to the other sizes."""
    constants = module_constants(tree)
    assert "LUG_HOLE_D" in constants, (
        "heatsink_block.py hardcodes the lug hole radius; declare LUG_HOLE_D "
        "alongside BASE/FIN_H/NFIN so the docstring and the model share one source of truth"
    )
    assert constants["LUG_HOLE_D"] == pytest.approx(LUG_HOLE_D_MM)


def test_tap_drill_diameter_is_a_named_constant(tree: ast.Module) -> None:
    """The 2.5 mm M3 tap-drill diameter is declared once, next to the other sizes."""
    constants = module_constants(tree)
    assert "TAP_DRILL_D" in constants, (
        "heatsink_block.py hardcodes the device tap-drill radius; declare TAP_DRILL_D "
        "alongside BASE/FIN_H/NFIN so the docstring and the model share one source of truth"
    )
    assert constants["TAP_DRILL_D"] == pytest.approx(TAP_DRILL_D_MM)


def test_tap_drill_depth_is_a_named_constant(tree: ast.Module) -> None:
    """The 6 mm tap-drill depth is declared once, next to the other sizes."""
    constants = module_constants(tree)
    assert "TAP_DRILL_DEPTH" in constants, (
        "heatsink_block.py hardcodes the device hole depth; declare TAP_DRILL_DEPTH "
        "alongside the other named constants"
    )
    assert constants["TAP_DRILL_DEPTH"] == pytest.approx(TAP_DRILL_DEPTH_MM)


def test_lug_hole_call_consumes_the_named_diameter(source: str) -> None:
    """The lug hole is cut from LUG_HOLE_D, not from a bare 1.7 radius."""
    assert re.search(r"Hole\(\s*LUG_HOLE_D\s*/\s*2\b", source), (
        "expected the lug hole to be cut as Hole(LUG_HOLE_D / 2, depth=LUG_T)"
    )
    assert "Hole(1.7" not in source, "bare lug hole radius 1.7 is still hardcoded"


def test_lug_hole_call_keeps_its_lug_thickness_depth(source: str) -> None:
    """The lug hole still cuts through the lug thickness (behaviour preserved)."""
    match = re.search(r"Hole\(\s*LUG_HOLE_D\s*/\s*2\s*,\s*depth=([^)]*)\)", source)
    assert match, "lug hole call no longer passes an explicit depth"
    assert match.group(1).strip() == "LUG_T"


def test_device_hole_call_consumes_the_named_tap_drill(source: str) -> None:
    """The device holes are cut from TAP_DRILL_D / TAP_DRILL_DEPTH, not bare literals."""
    assert re.search(
        r"Hole\(\s*TAP_DRILL_D\s*/\s*2\s*,\s*depth=TAP_DRILL_DEPTH\s*\)", source
    ), "expected the device holes to be cut as Hole(TAP_DRILL_D / 2, depth=TAP_DRILL_DEPTH)"
    assert "Hole(1.25, depth=6)" not in source, "bare tap-drill radius/depth are still hardcoded"


def test_no_hole_call_hardcodes_a_numeric_radius(tree: ast.Module) -> None:
    """No ``Hole`` call in the module passes a literal radius any more."""
    offenders = [
        ast.unparse(call)
        for call in hole_calls(tree)
        if call.args and isinstance(call.args[0], ast.Constant)
        and isinstance(call.args[0].value, (int, float))
    ]
    assert not offenders, f"hole calls still hardcode radii: {offenders}"


def test_no_hole_call_hardcodes_a_numeric_depth(tree: ast.Module) -> None:
    """No ``Hole`` call in the module passes a literal depth any more."""
    offenders = [
        ast.unparse(call)
        for call in hole_calls(tree)
        for keyword in call.keywords
        if keyword.arg == "depth" and isinstance(keyword.value, ast.Constant)
    ]
    assert not offenders, f"hole calls still hardcode depths: {offenders}"


def test_docstring_dimensions_match_the_named_constants(source: str, tree: ast.Module) -> None:
    """The documented 3.4 holes and 2.5 x 6 tap drills equal the named constants."""
    docstring = ast.get_docstring(tree) or ""
    lug = re.search(r"(\d+(?:\.\d+)?)\s*holes", docstring)
    tap = re.search(r"tap drill\s+(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)", docstring, re.IGNORECASE)
    assert lug, "docstring no longer documents the lug hole diameter"
    assert tap, "docstring no longer documents the tap-drill size"

    constants = module_constants(tree)
    assert constants.get("LUG_HOLE_D") == pytest.approx(float(lug.group(1)))
    assert constants.get("TAP_DRILL_D") == pytest.approx(float(tap.group(1)))
    assert constants.get("TAP_DRILL_DEPTH") == pytest.approx(float(tap.group(2)))


def test_module_exposes_the_hole_constants() -> None:
    """The imported module publishes the hole constants for callers and docs."""
    pytest.importorskip("build123d")
    hero_dir = str(TARGET.parent)
    if hero_dir not in sys.path:
        sys.path.insert(0, hero_dir)
    module = importlib.import_module("heatsink_block")

    assert getattr(module, "LUG_HOLE_D", None) == pytest.approx(LUG_HOLE_D_MM)
    assert getattr(module, "TAP_DRILL_D", None) == pytest.approx(TAP_DRILL_D_MM)
    assert getattr(module, "TAP_DRILL_DEPTH", None) == pytest.approx(TAP_DRILL_DEPTH_MM)
