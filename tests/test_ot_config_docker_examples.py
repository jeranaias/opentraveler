"""Verification checks for opentraveler config, Docker, shell script, and examples."""

from __future__ import annotations

import importlib
import importlib.metadata
import json
import math
import re
import shutil
import subprocess
import sys
import tomllib
from hashlib import sha256
from pathlib import Path
from typing import Any

from packaging.requirements import Requirement as PkgRequirement

from mfgr.model import PartInput, PrintShop, PrintSpec
from mfgr.pipeline import part_from_meta
from mfgr.routing.rules import parse_finish
from mfgr.routing.shop import demo_shop, resolve_material

ROOT = Path(__file__).resolve().parent.parent
HERO_DIR = ROOT / "examples" / "hero"
PRINTED_DIR = ROOT / "examples" / "printed"


def _strict_json_loads(text: str) -> Any:
    """Parse JSON strictly, rejecting NaN/Infinity constants."""

    def _reject_constant(token: str) -> Any:
        raise ValueError(f"Non-standard JSON constant {token!r} is forbidden")

    return json.loads(text, parse_constant=_reject_constant)


def _assert_safe_rel_path(rel_path: str) -> Path:
    """Validate that a metadata asset path is relative and has no parent traversal."""
    assert not rel_path.startswith(("/", "\\")), f"Absolute asset path not allowed: {rel_path!r}"
    path_obj = Path(rel_path)
    assert ".." not in path_obj.parts, f"Parent traversal not allowed in asset path: {rel_path!r}"
    return path_obj


def _resolve_existing_asset(base_dir: Path, rel_path: str) -> Path:
    """Resolve an existing safe relative asset path under base_dir or repository root."""
    _assert_safe_rel_path(rel_path)
    candidate = base_dir / rel_path
    if candidate.is_file():
        return candidate
    repo_candidate = ROOT / rel_path
    assert repo_candidate.is_file(), f"Missing referenced asset {rel_path!r}"
    return repo_candidate


def test_hero_meta_strict_json_and_invariants() -> None:
    """Every hero part metadata JSON must parse strictly and satisfy schema, hash, and routing checks."""
    meta_files = sorted(HERO_DIR.glob("*.meta.json"))
    assert len(meta_files) == 8

    shop = demo_shop()
    by_name: dict[str, dict[str, Any]] = {}

    for meta_path in meta_files:
        data = _strict_json_loads(meta_path.read_text(encoding="utf-8"))
        assert isinstance(data, dict)
        by_name[meta_path.name] = data

        # Top-level singular "unit" is parsed into PartInput.unit by part_from_meta; keep it absent.
        assert "unit" not in data, f"{meta_path.name} must not override PartInput.unit via top-level 'unit'"
        assert data.get("schema") == "opentraveler.part_meta/1"
        assert data.get("units") == "mm"
        assert data.get("quantity_unit") == "pieces"
        assert data.get("asset_root") == "examples/hero"
        assert data.get("step_generated_by") == "examples/hero/make_all.py"
        assert isinstance(data.get("material_code"), str) and data["material_code"]

        step_rel = _assert_safe_rel_path(data["step"])
        assert step_rel.parts[0] == "out" and step_rel.suffix == ".step"
        part = part_from_meta(data, str(HERO_DIR / step_rel))
        assert isinstance(part, PartInput)
        assert part.unit is None
        assert all(req.unit in ("mm", "deg") for req in part.requirements)
        assert resolve_material(part.material, shop) is not None
        assert parse_finish(part.finish) is not None

        if "image" in data:
            img_path = _resolve_existing_asset(HERO_DIR, data["image"])
            digest = sha256(img_path.read_bytes()).hexdigest()
            assert data.get("image_sha256") == digest
        if "image_dark" in data:
            dark_path = _resolve_existing_asset(HERO_DIR, data["image_dark"])
            dark_digest = sha256(dark_path.read_bytes()).hexdigest()
            assert data.get("image_dark_sha256") == dark_digest

        datums = data.get("datums")
        if any("datum" in str(n).lower() for n in data.get("notes", [])):
            assert isinstance(datums, list) and len(datums) > 0, f"{meta_path.name} missing structured datums"
            assert all(isinstance(d.get("letter"), str) and isinstance(d.get("kind"), str) for d in datums)

        tolerances = data.get("tolerances", [])
        assert isinstance(tolerances, list) and len(tolerances) > 0
        seen_ids: set[str] = set()
        for tol in tolerances:
            mid = tol.get("measure_id")
            assert isinstance(mid, str) and re.fullmatch(r"M\d{2,}", mid), (
                f"{meta_path.name} tolerance missing valid measure_id: {tol}"
            )
            assert mid not in seen_ids, f"Duplicate measure_id {mid!r} in {meta_path.name}"
            seen_ids.add(mid)

    heatsink = by_name["heatsink_block.meta.json"]
    assert heatsink.get("geometry_counts") == {
        "fins": 14,
        "mounting_lugs": 4,
        "device_holes": 4,
    }

    elbow = by_name["robot_elbow_bracket.meta.json"]
    m5_tols = [
        t
        for t in elbow["tolerances"]
        if "PCD" in str(t.get("feature", "")) and t.get("nominal") == 44.0
    ]
    assert m5_tols, "Expected M5 PCD 44 tolerance on robot_elbow_bracket"
    assert any(t.get("datum_ref") == "B" or t.get("datum_refs") == ["B"] for t in m5_tols)

    welded = by_name["welded_bracket.meta.json"]
    assert isinstance(welded.get("post_weld_operations"), list) and welded["post_weld_operations"]
    weld_tols = [t for t in welded["tolerances"] if "fillet weld" in str(t.get("feature", "")).lower()]
    assert len(weld_tols) == 2
    assert all(t.get("critical") is True and isinstance(t.get("weld_spec"), dict) for t in weld_tols)


def test_printed_examples_strict_json_and_models() -> None:
    """Printed shop and part configs must parse strictly and validate against Pydantic models."""
    shop_data = _strict_json_loads((PRINTED_DIR / "shop_printing.json").read_text(encoding="utf-8"))
    assert shop_data.get("schema") == "shop_printing/1"
    assert shop_data.get("units") == "mm"
    assert shop_data.get("proof_factor", 0) > 1.0
    assert shop_data.get("sample_every", 0) > 0

    for raw_default in shop_data.get("defaults", []):
        assert isinstance(raw_default.get("aliases"), list) and raw_default["aliases"]
        assert raw_default.get("density_basis") == "g/cm3"

    shop = PrintShop.model_validate(shop_data)
    assert len(shop.printers) > 0
    for printer in shop.printers:
        assert printer.plate_mm[0] > 0 and printer.plate_mm[1] > 0
        assert printer.max_height_mm is not None and printer.max_height_mm > 0
        assert printer.nozzle_mm is not None and printer.nozzle_mm > 0
    assert len(shop.defaults) > 0
    for dflt in shop.defaults:
        assert dflt.density_g_cm3 is not None and dflt.density_g_cm3 > 0
        assert dflt.spec.layer_mm is not None and dflt.spec.layer_mm > 0
        assert dflt.spec.infill_pct is not None and 0.0 < dflt.spec.infill_pct <= 100.0
        assert dflt.spec.walls is not None and dflt.spec.walls > 0

    for filename in ("bracket.meta.json", "cover.meta.json"):
        data = _strict_json_loads((PRINTED_DIR / filename).read_text(encoding="utf-8"))
        assert "unit" not in data
        assert data.get("schema") == "opentraveler.part_meta/1"
        assert data.get("units") == "mm"
        assert data.get("axis_convention") == "z_up_mm"
        assert data.get("quantity_unit") == "pieces"
        assert data.get("material_id")
        assert data.get("source_generator") == "examples/printed/parts.py"

        step_stub = PRINTED_DIR / f"{filename.split('.')[0]}.step"
        part = part_from_meta(data, str(step_stub))
        assert isinstance(part, PartInput)
        assert part.unit is None

        if "print" in data:
            spec = PrintSpec.model_validate(data["print"])
            if filename == "bracket.meta.json":
                assert spec.orientation == "+y"
                assert spec.post


def test_pyproject_toml_integrity_and_bounds() -> None:
    """pyproject.toml must enforce PEP 639 metadata, bounded deps, importable scripts, and clean packaging."""
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]

    assert project.get("license") == "Apache-2.0"
    license_files = project.get("license-files")
    assert isinstance(license_files, list) and len(license_files) >= 3
    for rel in license_files:
        assert (ROOT / rel).is_file(), f"Missing declared license file: {rel!r}"

    dep_groups = list(project.get("dependencies", []))
    for extra_deps in project.get("optional-dependencies", {}).values():
        dep_groups.extend(extra_deps)
    for dep_spec in dep_groups:
        req = PkgRequirement(dep_spec)
        spec_str = str(req.specifier)
        assert "<" in spec_str or "==" in spec_str or "~=" in spec_str, (
            f"Dependency {dep_spec!r} must have an upper bound or exact pin"
        )
        installed_ver = importlib.metadata.version(req.name)
        assert req.specifier.contains(installed_ver, prereleases=True), (
            f"Installed {req.name}=={installed_ver} does not satisfy {dep_spec!r}"
        )

    scripts = project.get("scripts", {})
    for expected in ("mfgr-lint", "mfgr-export", "mfgr-shopio", "mfgr-mcp"):
        assert expected in scripts
        mod_name, attr_name = scripts[expected].split(":", 1)
        module = importlib.import_module(mod_name)
        assert callable(getattr(module, attr_name))

    sdist_include = (
        data.get("tool", {}).get("hatch", {}).get("build", {}).get("targets", {}).get("sdist", {}).get("include", [])
    )
    assert sdist_include, "sdist include allowlist must be explicitly configured"
    for excluded_prefix in ("site", "web", "tests"):
        assert not any(pat.startswith(excluded_prefix) for pat in sdist_include)

    assert "tool" in data and "ruff" in data["tool"]


def test_dockerfile_hardening() -> None:
    """Dockerfile must pin base images, build web fail-closed, drop root, and avoid mock defaults."""
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "FROM node:22.24.0-slim" in text
    assert "FROM python:3.12.16-slim" in text
    assert "COPY --from=ghcr.io/astral-sh/uv:0.13.12" in text
    assert ":latest" not in text
    assert "uv:0.5" not in text

    assert "CARBON_BACKEND=mock" not in text
    assert "uv sync --frozen --no-dev" in text
    assert "npm ci --no-audit --no-fund" in text
    assert "/src/web/dist/index.html" in text
    assert "THIRD_PARTY_NOTICES.md" in text
    assert "USER app" in text
    assert "--timeout=5s" in text


def test_docker_compose_hardening() -> None:
    """docker-compose.yml must contain safe container defaults, health gating, and zero hardcoded secrets."""
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "\t" not in text, "Tabs are invalid indentation in YAML"

    for required_snippet in (
        "init: true",
        "- ALL",
        "no-new-privileges:true",
        "condition: service_healthy",
        "read_only: true",
        "${CARBON_BACKEND:-http}",
        "${MFGR_INDEPENDENT_APPROVAL:-1}",
        "${MFGR_HISTORY_FILE:-/data/history.jsonl}",
        "${MFGR_HISTORY_EDITS:-0}",
        "${MFGR_MCP_USER:-mcp-assistant}",
        "127.0.0.1:",
    ):
        assert required_snippet in text, f"Missing compose hardening directive: {required_snippet!r}"

    active_lines = [line.strip() for line in text.splitlines() if not line.lstrip().startswith("#")]
    active_body = "\n".join(active_lines)
    assert "CARBON_DB_URL" not in active_body, "CARBON_DB_URL is testbench only"
    # secrets pass through from the shell or .env and are never written here: the only form a
    # secret key may take is a pass-through with an empty default
    for key in ("CARBON_API_KEY", "MFGR_AUTH_PROXY_SECRET"):
        lines = [ln for ln in active_lines if ln.startswith(f"{key}:") or ln.startswith(f"- {key}")]
        assert lines, f"{key} must pass through from the shell (README: {key}=... docker compose up)"
        for ln in lines:
            assert ln == f"{key}: ${{{key}:-}}", f"secret {key} must only pass through, never carry a value: {ln!r}"
    assert active_body.count("MFGR_AUTH_PROXY_SECRET: ${MFGR_AUTH_PROXY_SECRET:-}") == 2, \
        "both the API and the MCP server need the proxy secret"


def test_jtest_win_shell_hardening() -> None:
    """scripts/jtest-win.sh must use strict LF, pipefail, run-name guard, base64 argv, and pass bash -n."""
    sh_path = ROOT / "scripts" / "jtest-win.sh"
    raw = sh_path.read_bytes()
    assert b"\r" not in raw, "scripts/jtest-win.sh must use strict LF line endings"

    text = raw.decode("utf-8")
    assert "set -euo pipefail" in text
    assert "^[A-Za-z0-9][A-Za-z0-9._-]*$" in text
    assert "uv sync --frozen" in text
    assert "base64" in text
    assert "$*" not in text

    bash_bin = shutil.which("bash")
    if bash_bin is not None:
        proc = subprocess.run([bash_bin, "-n", str(sh_path)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stderr


def test_durations_artifact_compatible_with_ci_shards() -> None:
    """.test_durations must stay flat {node_id: non_negative_float} matching scripts/ci_shards.py."""
    durations_path = ROOT / ".test_durations"
    data = _strict_json_loads(durations_path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    assert len(data) == 1113

    for node_id, sec in data.items():
        assert isinstance(node_id, str) and "::" in node_id
        assert isinstance(sec, (int, float)) and not isinstance(sec, bool)
        assert math.isfinite(sec) and sec >= 0.0

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    ci_shards = importlib.import_module("ci_shards")
    loaded = ci_shards.load(durations_path)
    assert len(loaded) == len(data)
