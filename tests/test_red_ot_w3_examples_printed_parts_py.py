"""Regression tests for examples/printed/parts.py (OT-W3-EXAMPLES-PRINTED-PARTS-PY)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "examples" / "printed" / "parts.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("printed_parts_mod", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["printed_parts_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_solid_validity_check_and_meta_allowlist():
    pp = _load_mod()
    bad_empty = SimpleNamespace(is_valid=True, solids=lambda: [], volume=10.0)
    with pytest.raises(RuntimeError, match="invalid exported solid"):
        pp._assert_single_solid(bad_empty, "bad")
    bad_zero_vol = SimpleNamespace(is_valid=True, solids=lambda: [1], volume=0.0)
    with pytest.raises(RuntimeError, match="invalid exported solid"):
        pp._assert_single_solid(bad_zero_vol, "bad")

    assert pp.meta("bracket")["part_number"] == "EX-PRT-101"
    for bad_name in ("../escape", "sub/part", "unknown", "", "a..b"):
        with pytest.raises(ValueError):
            pp.meta(bad_name)


def test_print_shop_validates_and_rejects_duplicate_fdm(monkeypatch):
    from mfgr.routing import shop as shop_mod

    pp = _load_mod()
    s = pp.print_shop()
    assert any(w.id == "FDM-01" for w in s.work_centers)

    monkeypatch.setattr(shop_mod, "demo_shop", lambda: s)
    with pytest.raises(ValueError, match="duplicate work center id"):
        pp.print_shop()


def test_main_writes_steps_sha256_and_shop_printing_provenance(tmp_path):
    pp = _load_mod()
    steps = pp.main(tmp_path)
    assert set(steps) == {"bracket", "cover"}
    for name, path in steps.items():
        assert path.is_file() and path.stat().st_size > 0
        sha_file = tmp_path / f"{name}.step.sha256"
        assert sha_file.is_file()
        expected = hashlib.sha256(path.read_bytes()).hexdigest()
        assert expected in sha_file.read_text(encoding="utf-8")

    prov = json.loads((tmp_path / "shop_printing.json").read_text(encoding="utf-8"))
    assert "shop" in prov and set(prov["parts"]) == {"bracket", "cover"}
    assert prov["parts"]["bracket"]["units"] == "mm"
    assert prov["parts"]["bracket"]["sha256"] == hashlib.sha256(steps["bracket"].read_bytes()).hexdigest()
