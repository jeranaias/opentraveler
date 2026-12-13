#!/usr/bin/env python3
"""Typed request models for the Carbon operations we call, from Carbon's OpenAPI spec.

Carbon serves its API description at ``GET {base}/api/v1/openapi.json`` (it is
generated at runtime and is not in Carbon's repository). This script reads it
from a file or URL and:

* ``--out FILE``: writes pydantic models (``extra="forbid"``) for every
  operation in ``mfgr.carbon.http_backend.OPERATIONS``;
* ``--check``: compares the hand-written ``REQUEST_MODELS`` with the spec and
  exits 1 on a drift (a field we send that the spec does not have, a required
  field we cannot send, an enum value we use that is no longer allowed);
* ``--manifest FILE``: also checks every operation name against Carbon's
  ``tool-manifest.digest.json`` (names only; the digest holds no schemas).

Usage:
    python scripts/gen_carbon_ops.py --spec openapi.json --check
    CARBON_API_KEY=crbn_... python scripts/gen_carbon_ops.py --spec https://host/api/v1/openapi.json --out ops.py
"""

from __future__ import annotations

import argparse
import copy
import json
import keyword
import os
import re
import sys
import typing
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


# ---------------------------------------------------------------- spec loading

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def load_spec(src: str, api_key: str | None = None) -> dict:
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", src):
        import httpx

        parsed = urlsplit(src)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("https", "http"):
            raise ValueError(f"unsupported spec URL scheme {parsed.scheme!r}")
        if parsed.scheme != "https" and host not in _LOOPBACK_HOSTS:
            raise ValueError(f"refusing non-HTTPS remote spec URL: {src!r}")
        headers = {"Accept": "application/json"}
        if api_key:
            allowed_base = (os.environ.get("CARBON_API_URL") or "").strip()
            if allowed_base:
                allowed = urlsplit(allowed_base)
                if (
                    parsed.scheme == allowed.scheme
                    and parsed.netloc.lower() == allowed.netloc.lower()
                    and (parsed.scheme == "https" or host in _LOOPBACK_HOSTS)
                ):
                    headers["Authorization"] = f"Bearer {api_key}"
                else:
                    print("warning: omitting Carbon bearer token for non-matching --spec origin", file=sys.stderr)
            else:
                print("warning: CARBON_API_URL not set; omitting Carbon bearer token for --spec URL", file=sys.stderr)
        r = httpx.get(src, headers=headers, timeout=30)
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict):
            raise ValueError("spec URL must return a JSON object")
        return data
    return json.loads(Path(src).read_text(encoding="utf-8"))


def _resolve(spec: dict, node: Any, depth: int = 0, _seen_refs: frozenset[str] = frozenset()) -> Any:
    if depth > 50:
        raise ValueError("schema $ref nesting too deep")
    if isinstance(node, dict) and "$ref" in node:
        ref = node["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/"):
            raise ValueError(f"external $ref not supported: {ref}")
        if ref in _seen_refs:
            raise ValueError(f"cyclic $ref detected: {ref}")
        target: Any = spec
        for part in ref[2:].split("/"):
            target = target[part.replace("~1", "/").replace("~0", "~")]
        return _resolve(spec, target, depth + 1, _seen_refs | {ref})
    return node


def _merge_all_of(spec: dict, schema: dict, _seen: frozenset[int] = frozenset()) -> dict:
    schema = _resolve(spec, schema)
    if not isinstance(schema, dict) or "allOf" not in schema:
        return schema
    parts = schema["allOf"]
    if not isinstance(parts, list):
        raise ValueError(f"allOf must be a list, got {type(parts).__name__}")
    out: dict[str, Any] = {
        k: copy.deepcopy(v) if isinstance(v, (dict, list)) else v
        for k, v in schema.items()
        if k != "allOf"
    }
    out.setdefault("type", "object")
    props = dict(out.get("properties") or {})
    req = list(out.get("required") or [])
    for part in parts:
        if not isinstance(part, dict):
            raise ValueError(f"allOf entry must be a schema object, got {type(part).__name__}")
        p = _merge_all_of(spec, part, _seen)
        if not isinstance(p, dict):
            raise ValueError(f"resolved allOf entry must be a schema object, got {type(p).__name__}")
        props.update(p.get("properties", {}))
        for r in p.get("required", []):
            if r not in req:
                req.append(r)
        if "additionalProperties" in p and "additionalProperties" not in out:
            out["additionalProperties"] = p["additionalProperties"]
    out["properties"] = props
    out["required"] = req
    return out


def args_schema(spec: dict, op: str) -> dict | None:
    """The input schema for ``module/operation`` (unwrapping a ``{"args": ...}`` body)."""
    item = spec.get("paths", {}).get(f"/api/v1/{op}") or spec.get("paths", {}).get(f"/{op}")
    if not item or "post" not in item:
        return None
    body = _resolve(spec, item["post"].get("requestBody", {}))
    schema = _resolve(spec, body.get("content", {}).get("application/json", {}).get("schema", {}))
    schema = _merge_all_of(spec, schema)
    props = schema.get("properties", {})
    if set(props) == {"args"} or ("args" in props and "args" in schema.get("required", [])):
        schema = _merge_all_of(spec, props["args"])
    return schema


def _variants(spec: dict, s: dict) -> list[dict]:
    s = _resolve(spec, s)
    for k in ("anyOf", "oneOf"):
        if k in s:
            return [v for sub in s[k] for v in _variants(spec, sub)]
    return [s]


def _non_null(spec: dict, s: dict) -> tuple[list[dict], bool]:
    vs = _variants(spec, s)
    nullable = any(v.get("type") == "null" or (isinstance(v.get("type"), list) and "null" in v["type"])
                   or v.get("nullable") or None in (v.get("enum") or []) for v in vs)
    out = []
    for v in vs:
        t = v.get("type")
        if t == "null":
            continue
        if isinstance(t, list):
            v = {**v, "type": [x for x in t if x != "null"]}
            if len(v["type"]) == 1:
                v["type"] = v["type"][0]
        out.append(v)
    return out, nullable


# ---------------------------------------------------------------- generation


def _py_type(
    spec: dict,
    s: dict,
    name_hint: str,
    extra_models: list[str],
    _seen: frozenset[int] = frozenset(),
    _depth: int = 0,
) -> str:
    if _depth > 20:
        return "dict[str, Any]"
    vs, nullable = _non_null(spec, s)
    parts = []
    for v in vs:
        if "enum" in v:
            vals = [x for x in v["enum"] if x is not None]
            parts.append("Literal[" + ", ".join(json.dumps(x) for x in vals) + "]")
            continue
        t = v.get("type")
        if t == "string":
            parts.append("str")
        elif t == "integer":
            parts.append("int")
        elif t == "number":
            parts.append("float")
        elif t == "boolean":
            parts.append("bool")
        elif t == "array":
            item_schema = _resolve(spec, v.get("items", {}))
            if isinstance(item_schema, dict) and id(item_schema) in _seen:
                parts.append("list[dict[str, Any]]")
            else:
                parts.append(
                    f"list[{_py_type(spec, item_schema, name_hint + 'Item', extra_models, _seen, _depth + 1)}]"
                )
        elif t == "object" and v.get("properties"):
            vid = id(v)
            if vid in _seen:
                parts.append("dict[str, Any]")
            else:
                extra_models.append(_model(spec, name_hint, v, extra_models, _seen | {vid}, _depth + 1))
                parts.append(name_hint)
        elif t == "object":
            parts.append("dict[str, Any]")
        else:
            parts.append("Any")
    parts = list(dict.fromkeys(parts)) or ["Any"]
    out = " | ".join(parts)
    return out + " | None" if nullable and out != "Any" else out


def _field_args(s: dict) -> list[str]:
    s = {k: v for k, v in s.items() if not isinstance(v, (dict, list)) or k == "pattern"}
    out = []
    for key, arg in (("minLength", "min_length"), ("maxLength", "max_length"), ("minimum", "ge"),
                     ("maximum", "le"), ("exclusiveMinimum", "gt"), ("exclusiveMaximum", "lt"),
                     ("pattern", "pattern")):
        if key in s and not isinstance(s[key], bool):
            out.append(f"{arg}={s[key]!r}")
    return out


def _safe_field_name(prop: str, used: set[str]) -> tuple[str, bool]:
    """Return a valid Python identifier for `prop` and whether an alias is needed."""
    if prop.isidentifier() and not keyword.iskeyword(prop) and prop not in used:
        used.add(prop)
        return prop, False
    cand = re.sub(r"\W+", "_", prop).strip("_") or "field"
    if cand[0].isdigit() or keyword.iskeyword(cand):
        cand = f"f_{cand}"
    base = cand
    idx = 2
    while cand in used or keyword.iskeyword(cand):
        cand = f"{base}_{idx}"
        idx += 1
    used.add(cand)
    return cand, True


def _model(
    spec: dict,
    name: str,
    schema: dict,
    extra_models: list[str],
    _seen: frozenset[int] = frozenset(),
    _depth: int = 0,
) -> str:
    schema = _merge_all_of(spec, schema)
    sid = id(schema)
    next_seen = _seen | {sid}
    req = set(schema.get("required", []))
    lines = [f"class {name}(_Args):"]
    props = schema.get("properties", {})
    if not props:
        lines.append("    pass")
    used_names: set[str] = set()
    for prop, ps in props.items():
        py_name, needs_alias = _safe_field_name(prop, used_names)
        sub = name + prop[:1].upper() + prop[1:]
        sub = re.sub(r"\W+", "_", sub)
        t = _py_type(spec, ps, sub, extra_models, next_seen, _depth + 1)
        vs, _ = _non_null(spec, ps)
        fargs = _field_args(vs[0]) if len(vs) == 1 else []
        if needs_alias:
            fargs.append(f"alias={prop!r}")
        if prop in req:
            lines.append(f"    {py_name}: {t}" + (f" = Field({', '.join(fargs)})" if fargs else ""))
        else:
            if "None" not in t and t != "Any":
                t += " | None"
            lines.append(f"    {py_name}: {t} = " + (f"Field(default=None, {', '.join(fargs)})" if fargs else "None"))
    return "\n".join(lines)


def class_name(op: str) -> str:
    if "/" not in op:
        raise ValueError(f"operation must have 'module/name' form, got {op!r}")
    module, name = op.split("/", 1)
    return module[:1].upper() + module[1:] + name[:1].upper() + name[1:] + "Args"


def generate_with_missing(spec: dict, ops: list[str]) -> tuple[str, list[str]]:
    header = [
        '"""Request models generated by scripts/gen_carbon_ops.py from Carbon\'s OpenAPI spec. Do not edit."""',
        "", "from typing import Any, Literal", "",
        "from pydantic import BaseModel, ConfigDict, Field", "", "",
        "class _Args(BaseModel):", '    model_config = ConfigDict(extra="forbid", populate_by_name=True)', "", "",
    ]
    cls_names: dict[str, str] = {}
    for op in ops:
        cname = class_name(op)
        if cname in cls_names:
            raise ValueError(f"class name collision {cname!r} between {cls_names[cname]!r} and {op!r}")
        cls_names[cname] = op

    body: list[str] = []
    missing: list[str] = []
    for op in ops:
        schema = args_schema(spec, op)
        if schema is None:
            missing.append(op)
            continue
        extra: list[str] = []
        main_cls = _model(spec, class_name(op), schema, extra)
        body += extra + [main_cls]
    table = ["REQUEST_MODELS = {"] + [f"    {op!r}: {class_name(op)}," for op in ops if op not in missing] + ["}"]
    text = "\n".join(header) + "\n\n\n".join(body) + "\n\n\n" + "\n".join(table) + "\n"
    if missing:
        text += "\n# operations not in the spec: " + ", ".join(missing) + "\n"
    return text, missing


def generate(spec: dict, ops: list[str]) -> str:
    text, _ = generate_with_missing(spec, ops)
    return text


# ---------------------------------------------------------------- drift check


def _literal_values(annotation: Any) -> set | None:
    vals: set = set()
    found = False
    for a in (typing.get_args(annotation) or ()):
        sub = _literal_values(a)
        if sub is not None:
            vals |= sub
            found = True
    if typing.get_origin(annotation) is typing.Literal:
        return set(typing.get_args(annotation))
    return vals if found else None


def _nested_model(annotation: Any):
    from pydantic import BaseModel
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation, False
    for a in typing.get_args(annotation) or ():
        m, is_list = _nested_model(a)
        if m is not None:
            return m, is_list or typing.get_origin(annotation) is list
    return None, False


def check_model(spec: dict, model, schema: dict, where: str) -> list[str]:
    problems: list[str] = []
    schema = _merge_all_of(spec, schema)
    props = schema.get("properties", {})
    required = set(schema.get("required", []))
    fields = model.model_fields
    if props or schema.get("additionalProperties") is False:
        for name, f in fields.items():
            key = f.alias or name
            if key not in props:
                problems.append(f"{where}: we send {key!r}, the spec has no such field")
    elif fields:
        print(
            f"warning: {where}: unverifiable extra-field check (spec schema has no properties and allows additionalProperties)",
            file=sys.stderr,
        )
    for r in sorted(required - {f.alias or n for n, f in fields.items()}):
        problems.append(f"{where}: the spec requires {r!r}, our model cannot send it")
    for name, f in fields.items():
        key = f.alias or name
        if key not in props:
            continue
        vs, _ = _non_null(spec, props[key])
        allowed: set | None = None
        for v in vs:
            if "enum" in v:
                allowed = (allowed or set()) | {x for x in v["enum"] if x is not None}
            elif v.get("type") == "array":
                items = _resolve(spec, v.get("items", {}))
                if isinstance(items, dict) and "enum" in items:
                    allowed = (allowed or set()) | {x for x in items["enum"] if x is not None}
        ours = _literal_values(f.annotation)
        if allowed is not None and ours is not None and not ours <= allowed:
            problems.append(f"{where}.{key}: we may send {sorted(ours - allowed)}, the spec allows {sorted(allowed)}")
        sub, is_list = _nested_model(f.annotation)
        if sub is not None:
            for v in vs:
                target = _resolve(spec, v.get("items", {})) if v.get("type") == "array" else v
                if target.get("properties"):
                    problems += check_model(spec, sub, target, f"{where}.{key}")
                    break
    return problems


def check(spec: dict) -> list[str]:
    from mfgr.carbon.http_backend import REQUEST_MODELS
    problems: list[str] = []
    for op, model in REQUEST_MODELS.items():
        schema = args_schema(spec, op)
        if schema is None:
            problems.append(f"{op}: not in the spec")
            continue
        problems += check_model(spec, model, schema, op)
    return problems


def check_manifest(path: str) -> list[str]:
    from mfgr.carbon.http_backend import REQUEST_MODELS
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    tools = data.get("tools", []) if isinstance(data, dict) else data
    names = {t.get("name") for t in tools if isinstance(t, dict)}  # "<module>_<operation>"
    out = []
    for op in REQUEST_MODELS:
        module, name = op.split("/")
        if f"{module}_{name}" not in names:
            out.append(f"{op}: not in the tool manifest")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--spec", required=True, help="openapi.json path or URL")
    ap.add_argument("--out", help="write generated models here")
    ap.add_argument("--check", action="store_true", help="compare our request models with the spec")
    ap.add_argument("--manifest", help="Carbon tool-manifest.digest.json to check operation names against")
    a = ap.parse_args(argv)
    spec = load_spec(a.spec, os.environ.get("CARBON_API_KEY"))
    from mfgr.carbon.http_backend import REQUEST_MODELS
    rc = 0
    if a.out:
        text, missing = generate_with_missing(spec, list(REQUEST_MODELS))
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"wrote {a.out} ({len(REQUEST_MODELS)} operations)")
        if missing:
            print(f"error: {len(missing)} operation(s) missing from spec: {', '.join(missing)}", file=sys.stderr)
            rc = 1
    problems: list[str] = []
    if a.check:
        problems += check(spec)
    if a.manifest:
        problems += check_manifest(a.manifest)
    for p in problems:
        print("DRIFT", p)
    if a.check or a.manifest:
        print(f"{len(problems)} problems in {len(REQUEST_MODELS)} operations")
        if problems:
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
