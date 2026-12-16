"""Regression tests for scripts/gen_carbon_ops.py (OT-W3-SCRIPTS-GEN-CARBON-OPS-PY)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Literal

import httpx
import pytest
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "scripts" / "gen_carbon_ops.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("scripts_gen_carbon_ops", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["scripts_gen_carbon_ops"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_load_spec_blocks_plaintext_remote_and_protects_bearer_token(monkeypatch):
    gco = _load_mod()
    with pytest.raises(ValueError, match="non-HTTPS"):
        gco.load_spec("http://evil.example.com/openapi.json", api_key="crbn_secret")

    seen_headers: list[dict[str, str]] = []

    def _fake_get(url, headers=None, timeout=30):
        seen_headers.append(dict(headers or {}))
        req = httpx.Request("GET", url, headers=headers)
        return httpx.Response(200, json={"openapi": "3.1.0", "paths": {}}, request=req)

    monkeypatch.setattr(httpx, "get", _fake_get)

    # Without matching CARBON_API_URL, Authorization header is NOT sent even over HTTPS
    monkeypatch.setenv("CARBON_API_URL", "https://carbon.internal.example")
    gco.load_spec("https://other.example.com/openapi.json", api_key="crbn_secret")
    assert "Authorization" not in seen_headers[-1]

    # Matching origin DOES send Authorization
    gco.load_spec("https://carbon.internal.example/api/v1/openapi.json", api_key="crbn_secret")
    assert seen_headers[-1].get("Authorization") == "Bearer crbn_secret"


def test_merge_all_of_cycles_aliases_and_class_prefix():
    gco = _load_mod()
    # allOf keeps sibling properties and rejects non-dict entry
    spec = {
        "components": {
            "schemas": {
                "Base": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
                "Node": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "child": {"$ref": "#/components/schemas/Node"},
                        "kebab-key": {"type": "integer"},
                    },
                    "required": ["kebab-key"],
                },
            }
        },
        "paths": {
            "/api/v1/items/create": {
                "post": {
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {
                                    "allOf": [{"$ref": "#/components/schemas/Base"}],
                                    "properties": {"extra": {"type": "string"}},
                                    "required": ["extra"],
                                }
                            }
                        }
                    }
                }
            },
            "/api/v1/drafts/create": {
                "post": {
                    "requestBody": {
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Node"}}}
                    }
                }
            },
        },
    }
    merged = gco.args_schema(spec, "items/create")
    assert set(merged["properties"]) == {"id", "extra"}
    assert set(merged["required"]) == {"id", "extra"}

    with pytest.raises(ValueError, match="allOf entry"):
        gco._merge_all_of(spec, {"allOf": ["not-a-dict"]})

    # Distinct module-prefixed class names prevent collision
    assert gco.class_name("items/create") == "ItemsCreateArgs"
    assert gco.class_name("drafts/create") == "DraftsCreateArgs"

    # Self-referential schema + non-identifier required field generate valid code without RecursionError
    code = gco.generate(spec, ["items/create", "drafts/create"])
    assert "class ItemsCreateArgs(_Args):" in code
    assert "class DraftsCreateArgs(_Args):" in code
    assert "alias='kebab-key'" in code
    import types

    mod = types.ModuleType("gen_test_mod")
    sys.modules["gen_test_mod"] = mod
    try:
        exec(compile(code, "<gen_test>", "exec"), mod.__dict__)
        inst = mod.DraftsCreateArgs(**{"kebab-key": 5, "child": {"any": 1}})
        assert inst.kebab_key == 5
    finally:
        sys.modules.pop("gen_test_mod", None)


def test_array_enum_drift_and_out_missing_ops_fail(tmp_path):
    gco = _load_mod()

    class _ArrayEnumModel(BaseModel):
        tags: list[Literal["A", "BAD"]]

    spec = {
        "paths": {
            "/api/v1/test/op": {
                "post": {
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "tags": {"type": "array", "items": {"type": "string", "enum": ["A", "B"]}}
                                    },
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    problems = gco.check_model(spec, _ArrayEnumModel, gco.args_schema(spec, "test/op"), "test/op")
    assert any("['BAD']" in p for p in problems)

    # --out alone exits 1 when operations are missing from spec
    spec_file = tmp_path / "empty_spec.json"
    spec_file.write_text(json.dumps({"paths": {}}), encoding="utf-8")
    out_py = tmp_path / "out_ops.py"
    rc = gco.main(["--spec", str(spec_file), "--out", str(out_py)])
    assert rc == 1
