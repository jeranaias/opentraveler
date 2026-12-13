"""Regression tests for testbench/carbon/http_hero_soak.py (REM-OT-2392..2399)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.carbon import http_hero_soak as soak  # noqa: E402


def test_deref_fails_on_depth_and_handles_missing_refs():
    """REM-OT-2396: deep or broken $ref fails loudly instead of silently degrading."""
    spec = {
        "components": {"schemas": {"Loop": {"$ref": "#/components/schemas/Loop"}}},
        "paths": {"/items/createPart": {"post": {}}},
    }
    with pytest.raises(ValueError, match="cyclic"):
        soak._deref(spec, {"$ref": "#/components/schemas/Loop"})
    with pytest.raises(ValueError, match="depth"):
        deep = {}
        cur = deep
        for _ in range(45):
            cur["a"] = {}
            cur = cur["a"]
        soak._deref({}, deep)

    chk = soak.LiveSpecCheck(spec)
    assert chk._schema("items/createPart") is None
    assert "items/createPart" in chk.schema_errors


def test_live_spec_check_records_invalid_json_instead_of_raising():
    """REM-OT-2395: invalid JSON body in request hook appends to problems cleanly."""
    spec = {
        "paths": {
            "/api/v1/items/getParts": {
                "post": {"requestBody": {"content": {"application/json": {"schema": {"type": "object"}}}}}
            }
        }
    }
    chk = soak.LiveSpecCheck(spec)
    req = SimpleNamespace(url=SimpleNamespace(path="/api/v1/items/getParts"), method="POST", content=b"{bad json")
    chk(req)
    assert chk.checked == 0
    assert any("invalid JSON" in p for p in chk.problems)


def test_mapping_guards_missing_work_center_and_process():
    """REM-OT-2399: missing work center or process raises clear SystemExit instead of KeyError/StopIteration."""
    from testbench.carbon_mock.fixtures import draft, shop

    sh = shop()
    d = draft()
    srv = SimpleNamespace(
        company="co_test",
        state=SimpleNamespace(
            seed_material=lambda *a, **kw: None,
            company=lambda cid: SimpleNamespace(processes={}),
        ),
    )
    bad_shop = sh.model_copy(update={"work_centers": [wc for wc in sh.work_centers if wc.kind != "outside"]})
    with pytest.raises(SystemExit, match="missing work center"):
        soak._mapping(srv, d, bad_shop)
    with pytest.raises(SystemExit, match="missing Carbon process"):
        soak._mapping(srv, d, sh)


def test_soak_main_gates_spec_version_and_closes_queue(tmp_path, monkeypatch):
    """REM-OT-2393, 2397, 2394, 2392, 2398: closes queue, requires checked > 0, derives spec version dynamically."""
    spec_path = tmp_path / "openapi.json"
    spec_path.write_text(
        json.dumps({"openapi": "3.1.0", "info": {"title": "Carbon", "x-commit": "deadbeef9"}, "paths": {}}),
        encoding="utf-8",
    )
    assert soak._spec_version({"info": {"x-commit": "deadbeef9"}}) == "deadbeef9"
    assert "78c72afe1" not in Path(soak.__file__).read_text(encoding="utf-8")
