"""Validation suite for OpenTraveler site/ scripts, TypeScript libs, and .github/ configs."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
GITHUB = ROOT / ".github"

SHA_USES_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._/-]+@[0-9a-f]{40}(?:\s+#\s*v[0-9A-Za-z._-]+)?$")
INJECTION_RE = re.compile(r"\$\{\{[^}]+\}\}")


def _github_yml_files() -> list[Path]:
    files = sorted(GITHUB.rglob("*.yml")) + sorted(GITHUB.rglob("*.yaml"))
    assert files, "expected YAML files under .github/"
    return files


def _workflow_files() -> list[Path]:
    files = sorted((GITHUB / "workflows").glob("*.yml"))
    assert files, "expected workflow files under .github/workflows/"
    return files


def _iter_run_scripts(obj) -> list[str]:
    scripts: list[str] = []
    if isinstance(obj, dict):
        if isinstance(obj.get("run"), str):
            scripts.append(obj["run"])
        for val in obj.values():
            scripts.extend(_iter_run_scripts(val))
    elif isinstance(obj, list):
        for item in obj:
            scripts.extend(_iter_run_scripts(item))
    return scripts


def _iter_uses_values(obj) -> list[str]:
    uses: list[str] = []
    if isinstance(obj, dict):
        if isinstance(obj.get("uses"), str):
            uses.append(obj["uses"])
        for val in obj.values():
            uses.extend(_iter_uses_values(val))
    elif isinstance(obj, list):
        for item in obj:
            uses.extend(_iter_uses_values(item))
    return uses


def test_github_yaml_safe_load_and_schemas():
    yaml = pytest.importorskip("yaml")
    for path in _github_yml_files():
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(data, dict), f"{path} did not parse to a mapping"

    for wf in _workflow_files():
        doc = yaml.safe_load(wf.read_text(encoding="utf-8"))
        # PyYAML parses unquoted `on:` as boolean True.
        assert True in doc or "on" in doc, f"{wf.name} missing 'on' trigger"
        assert doc.get("permissions") == {"contents": "read"}, (
            f"{wf.name} top-level permissions must be strictly contents: read"
        )
        jobs = doc.get("jobs")
        assert isinstance(jobs, dict) and jobs, f"{wf.name} missing jobs"
        for jname, job in jobs.items():
            assert isinstance(job, dict)
            perms = job.get("permissions")
            assert isinstance(perms, dict) and perms, f"{wf.name} job {jname} missing explicit permissions"
            if wf.name == "pages.yml" and jname == "build":
                assert perms == {"contents": "read"}, "pages.yml build job must not inherit write scopes"
            for uses in _iter_uses_values(job):
                assert SHA_USES_RE.match(uses), f"{wf.name} job {jname} has unpinned action: {uses}"
        for script in _iter_run_scripts(doc):
            assert not INJECTION_RE.search(script), f"{wf.name} has ${{{{ ... }}}} inside run script: {script}"

    dep = yaml.safe_load((GITHUB / "dependabot.yml").read_text(encoding="utf-8"))
    assert any(u.get("package-ecosystem") == "github-actions" for u in dep.get("updates", []))

    cfg = yaml.safe_load((GITHUB / "ISSUE_TEMPLATE" / "config.yml").read_text(encoding="utf-8"))
    assert cfg.get("blank_issues_enabled") is False
    links = cfg.get("contact_links", [])
    assert any("security/advisories/new" in str(item.get("url", "")) for item in links)

    valid_types = {"markdown", "textarea", "input", "dropdown", "checkboxes"}
    for form_path in sorted((GITHUB / "ISSUE_TEMPLATE").glob("*.yml")):
        if form_path.name == "config.yml":
            continue
        form = yaml.safe_load(form_path.read_text(encoding="utf-8"))
        assert form.get("name") and form.get("description")
        body = form.get("body")
        assert isinstance(body, list) and body
        for item in body:
            assert item.get("type") in valid_types, f"{form_path.name}: invalid field type {item.get('type')}"


def test_workflows_hardening_invariants():
    for wf in _workflow_files():
        lines = wf.read_text(encoding="utf-8").splitlines()
        for idx, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("uses:") or stripped.startswith("- uses:"):
                val = stripped.split("uses:", 1)[1].strip()
                assert SHA_USES_RE.match(val), f"{wf.name}:{idx}: unpinned uses: {val}"

    ci_text = (GITHUB / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "[ -s all-tests.txt ]" in ci_text
    assert "[ -s shard.txt ]" in ci_text
    assert "uv run --no-sync python scripts/ci_shards.py pick" in ci_text
    assert "testbench/carbon" in ci_text and "uv\\.lock" in ci_text

    pages_text = (GITHUB / "workflows" / "pages.yml").read_text(encoding="utf-8")
    assert "git checkout FETCH_HEAD -- site/public/results || true" not in pages_text
    assert "--ignore-scripts" in pages_text
    assert "site/dist/index.html" in pages_text

    drawings_text = (GITHUB / "workflows" / "drawings.yml").read_text(encoding="utf-8")
    assert "rm -rf baseline" in drawings_text
    assert "github.event.pull_request.head.repo.full_name == github.repository" in drawings_text


def test_site_json_and_package_configs():
    ignore_parts = {"node_modules", "dist", ".astro"}
    json_files = [
        p
        for p in sorted(SITE.rglob("*.json"))
        if not any(part in ignore_parts for part in p.relative_to(SITE).parts)
    ]
    assert json_files, "expected JSON files under site/"
    for jf in json_files:
        json.loads(jf.read_text(encoding="utf-8"))

    pkg = json.loads((SITE / "package.json").read_text(encoding="utf-8"))
    assert pkg.get("type") == "module"
    for script_name in ("sync", "demo", "og", "build"):
        assert script_name in pkg.get("scripts", {}), f"missing npm script {script_name}"

    lock = json.loads((SITE / "package-lock.json").read_text(encoding="utf-8"))
    assert int(lock.get("lockfileVersion", 0)) >= 2

    shop = json.loads((SITE / "src" / "data" / "shop.json").read_text(encoding="utf-8"))
    for grp in shop.get("groups", []):
        for item in grp.get("items", []):
            rel = item.get("path")
            assert rel and (ROOT / rel).exists(), f"shop.json references missing repo path: {rel}"

    astro_cfg = (SITE / "astro.config.mjs").read_text(encoding="utf-8")
    assert "allowedHosts: true" not in astro_cfg
    assert "inlineStylesheets: 'always'" not in astro_cfg


def test_site_mjs_node_check():
    if shutil.which("node") is None:
        pytest.skip("node not installed in this container")
    mjs_files = [SITE / "astro.config.mjs", *sorted((SITE / "scripts").glob("*.mjs"))]
    for path in mjs_files:
        res = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
        assert res.returncode == 0, f"node --check failed on {path}: {res.stderr}"


def test_site_ts_strip_and_syntax_check():
    if shutil.which("node") is None:
        pytest.skip("node not installed in this container")
    ts_files = sorted((SITE / "src").rglob("*.ts"))
    assert ts_files, "expected .ts files under site/src/"
    with tempfile.TemporaryDirectory() as tmp:
        script = (
            "import fs from 'node:fs';"
            "import path from 'node:path';"
            "import { stripTypeScriptTypes } from 'node:module';"
            "const [outDir, ...files] = process.argv.slice(1);"
            "for (let i = 0; i < files.length; i++) {"
            "  const js = stripTypeScriptTypes(fs.readFileSync(files[i], 'utf8'));"
            "  fs.writeFileSync(path.join(outDir, `${i}.mjs`), js);"
            "}"
        )
        res = subprocess.run(
            ["node", "--experimental-strip-types", "-e", script, "--", tmp, *(str(p) for p in ts_files)],
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, f"TypeScript strip failed: {res.stderr}"
        for idx, src_ts in enumerate(ts_files):
            chk = subprocess.run(["node", "--check", str(Path(tmp) / f"{idx}.mjs")], capture_output=True, text=True)
            assert chk.returncode == 0, f"syntax check failed on stripped {src_ts}: {chk.stderr}"


def test_site_ts_libs_behavior():
    if shutil.which("node") is None:
        pytest.skip("node not installed in this container")
    js = r"""
import assert from 'node:assert/strict';
import { frame, tolText } from './site/src/lib/gdt.ts';
import { caption, captionFrom, outlineSvg, prepare, segments } from './site/src/lib/outline.ts';
import { MATERIAL_TINTS, family, src, tint } from './site/src/lib/parts.ts';

// --- gdt.ts ---
assert.equal(frame({ feature: 'Journal runout', note: 'total runout 0.003 A-B', nominal: 0, plus: 0.003 })?.symbol, '⌰');
assert.equal(frame({ feature: 'Flange runout', note: 'axial runout 0.02 to datum A', nominal: 0, plus: 0.02 })?.symbol, '↗');
// Nonzero nominal must NOT be turned into a geometric frame even if "true position" appears.
assert.equal(frame({ feature: 'Hole true position bolt circle', nominal: 44, plus: 0.1, minus: 0.1 }), null);
// Missing or NaN plus must NOT render a false 0 tolerance zone.
assert.equal(frame({ feature: 'Flatness pad', nominal: 0 }), null);
assert.equal(frame({ feature: 'Flatness pad', nominal: 0, plus: Number.NaN }), null);
// Multi-letter / numbered datums & pipe parsing.
assert.deepEqual(frame({ feature: 'True position | A1 | AB', nominal: 0, plus: 0.2 })?.datums, ['A1', 'AB']);
assert.deepEqual(frame({ feature: 'Runout', note: 'total runout 0.003 A-B', nominal: 0, plus: 0.003 })?.datums, ['A-B']);
assert.deepEqual(frame({ feature: 'Perp', note: 'perpendicularity 0.02 datum a1, b2', nominal: 0, plus: 0.02 })?.datums, ['A1', 'B2']);
// tolText edge cases: missing bound, negative stored minus, zero/thread classes.
assert.equal(tolText({ plus: 0.5, minus: undefined }), '+0.5 / -0');
assert.equal(tolText({ plus: undefined, minus: 0.2 }), '+0 / -0.2');
assert.equal(tolText({ plus: 0.5, minus: -0.5 }), '±0.5');
assert.equal(tolText({ plus: 0.025, minus: 0 }), '+0.025 / -0');
assert.equal(tolText({ plus: 0, minus: 0 }), 'basic');
assert.equal(tolText({ feature: 'Thread M4x0.7-6H', plus: 0, minus: 0 }), 'thread gauge 6H');
assert.equal(tolText({ feature: 'Thread 1/4-20 UNC-2B', plus: 0, minus: 0 }), 'thread gauge 2B');
assert.equal(tolText({ feature: 'Tapped thread', plus: 0, minus: 0 }), 'thread gauge (class unspecified)');

// --- outline.ts ---
// Proper 90 deg rotation preserves chirality (screen-space relative det == +1).
const tall = {
  view: 'along X',
  bbox: [0, 0, 10, 40],
  width_mm: 10,
  height_mm: 40,
  visible: [[0, 0, 2, 0, 0, 40]],
  hidden: [[1, 1], [1, 2, 3]],
};
const prep = prepare(tall);
assert.equal(prep.rotated, true);
assert.equal(prep.width_mm, 40);
assert.equal(prep.height_mm, 10);
assert.deepEqual(prep.visible, [[0, 0, 0, 2, 40, 0]]);
assert.equal(prep.hidden.length, 0);
assert.equal(caption(tall), captionFrom(prep, tall.view));

// Empty / odd-length polylines never cause NaN or RangeError.
const badSegs = segments({ W: 10, H: 10, rotated: false, width_mm: 10, height_mm: 10, visible: [[], [1, 2, 3], [0, 0, 10, 0]], hidden: [] });
assert.equal(badSegs.length, 4);

// Escaped aria-label & degenerate bbox guards.
const svg = outlineSvg({ view: 'front"<x>', bbox: [5, 5, 5, 5], width_mm: 10.04, height_mm: 10.06, visible: [], hidden: [] }, 'P" onclick="alert(1)<script>');
assert.ok(!svg.includes('<script>'));
assert.ok(!svg.includes('onclick="alert'));
assert.ok(!svg.includes('NaN'));
assert.ok(svg.includes('>10<'));
assert.ok(svg.includes('>10.1<'));

// --- parts.ts ---
assert.equal(family('titanium 6Al-4V'), 'unknown');
assert.equal(tint('titanium 6Al-4V'), MATERIAL_TINTS.unknown);
assert.equal(family('6061-T6 aluminium'), 'aluminium');
assert.equal(family('42CrMo4 (AISI 4140)'), 'steel');
assert.equal(family('316 stainless steel'), 'stainless');
assert.equal(src(null, 'img'), null);
assert.equal(src({ imgSm: '', img: 'hero/x.png' }, 'img', 'Sm'), 'hero/x.png');
console.log('TS behavioral assertions passed');
"""
    res = subprocess.run(
        ["node", "--experimental-strip-types", "--input-type=module", "-e", js],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"TS behavior test failed: {res.stderr}\n{res.stdout}"


def test_doc_pages_sync_with_docs_tree():
    if shutil.which("node") is None:
        pytest.skip("node not installed in this container")
    js = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { PAGES, HAND_AUTHORED_SLUGS, DOCS_SIDEBAR, FILE_TO_SLUG, SLUG_TO_FILE } from './site/scripts/doc-pages.mjs';

const docsDir = path.resolve('docs');
const actualDocs = new Set(fs.readdirSync(docsDir));
for (const [file, slug] of PAGES) {
  assert.ok(actualDocs.has(`${file}.md`), `missing exact docs/${file}.md`);
  assert.equal(SLUG_TO_FILE[slug], file);
  assert.equal(FILE_TO_SLUG[`${file}.md`], slug);
}
const siteDocsDir = path.resolve('site/src/content/docs/docs');
for (const slug of HAND_AUTHORED_SLUGS) {
  assert.ok(fs.existsSync(path.join(siteDocsDir, `${slug}.md`)), `missing hand-authored ${slug}.md`);
}
assert.equal(DOCS_SIDEBAR.length, PAGES.length + HAND_AUTHORED_SLUGS.length);
"""
    res = subprocess.run(
        ["node", "--input-type=module", "-e", js],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"doc-pages check failed: {res.stderr}\n{res.stdout}"


def test_site_scripts_static_safety_contracts():
    build_demo = (SITE / "scripts" / "build-demo.mjs").read_text(encoding="utf-8")
    assert "npm ci || npm install" not in build_demo
    assert "shell: true" not in build_demo
    assert "...process.env" not in build_demo
    assert "process.exitCode = 1" in build_demo
    assert "recognized === 0" in build_demo

    sync_data = (SITE / "scripts" / "sync-data.mjs").read_text(encoding="utf-8")
    assert "isInside(" in sync_data
    assert "stale public/results/index.json" in sync_data

    ui_shots = (SITE / "scripts" / "ui-shots.mjs").read_text(encoding="utf-8")
    assert "finally {" in ui_shots
    assert "process.exitCode = 1" in ui_shots
    assert "Promise.allSettled(pendingAcks)" in ui_shots


def test_site_scripts_e2e_temp_sandbox():
    if shutil.which("node") is None:
        pytest.skip("node not installed in this container")

    with tempfile.TemporaryDirectory() as tmp_str:
        tmp = Path(tmp_str)
        scripts_dst = tmp / "site" / "scripts"
        scripts_dst.mkdir(parents=True)
        for mjs in (SITE / "scripts").glob("*.mjs"):
            shutil.copy2(mjs, scripts_dst / mjs.name)

        # Prepare hand-authored doc stubs so sync-docs knows they stay untouched.
        content_dir = tmp / "site" / "src" / "content" / "docs" / "docs"
        content_dir.mkdir(parents=True)
        for slug in ("architecture", "roadmap", "licensing"):
            (content_dir / f"{slug}.md").write_text(f"# {slug}\n", encoding="utf-8")

        # 1. sync-docs.mjs: create all PAGES docs from doc-pages.mjs
        docs_dir = tmp / "docs"
        docs_dir.mkdir()
        pages_json = subprocess.check_output(
            [
                "node",
                "--input-type=module",
                "-e",
                "import { PAGES } from './site/scripts/doc-pages.mjs'; console.log(JSON.stringify(PAGES));",
            ],
            cwd=tmp,
            text=True,
        )
        pages = json.loads(pages_json)
        for fname, _slug in pages:
            body = (
                f"# {fname}\n\n"
                "See [Quickstart](QUICKSTART.md) and ![pic](media/pic.png).\n\n"
                "Inline `a < b\nc > d` stays code.\n"
            )
            (docs_dir / f"{fname}.md").write_text(body, encoding="utf-8")

        r_docs = subprocess.run(["node", str(scripts_dst / "sync-docs.mjs")], cwd=tmp, capture_output=True, text=True)
        assert r_docs.returncode == 0, f"sync-docs failed: {r_docs.stderr}\n{r_docs.stdout}"
        qs_out = (content_dir / "quickstart.md").read_text(encoding="utf-8")
        assert "(/opentraveler/docs/quickstart/)" in qs_out
        assert "![pic](/opentraveler/media/pic.png)" in qs_out
        assert "`a < b\nc > d`" in qs_out

        # 2. drawings-status.mjs: missing rounds clears stale status; missing SVG fails closed
        status_dir = docs_dir / "status"
        status_dir.mkdir()
        (status_dir / "drawings.json").write_text(
            json.dumps({"hold": False, "passed": [{"sheet": "stale", "part_number": "OT-1", "svg": "x.svg"}]}),
            encoding="utf-8",
        )
        r_no_rnd = subprocess.run(["node", str(scripts_dst / "drawings-status.mjs")], cwd=tmp, capture_output=True, text=True)
        assert r_no_rnd.returncode == 0, r_no_rnd.stderr
        cleared = json.loads((status_dir / "drawings.json").read_text(encoding="utf-8"))
        assert cleared["passed"] == [] and cleared["round"] is None

        reviews_dir = docs_dir / "reviews"
        reviews_dir.mkdir()
        svg_dir = docs_dir / "samples" / "checked"
        svg_dir.mkdir(parents=True)
        (svg_dir / "drawing_hero_ex_cart.svg").write_text("<svg/>", encoding="utf-8")
        (reviews_dir / "round-99.md").write_text(
            "# Round 99\n\n"
            "| sheet | part | C/M/m | visual | verdict |\n"
            "|---|---|---|---|---|\n"
            "| ex_cart | EX-CART-100 | 0 / 0 / 1 | ok | **PASS** |\n"
            "| no_svg | OT-9999 | 0 / 0 / 0 | ok | **PASS** |\n",
            encoding="utf-8",
        )
        r_miss_svg = subprocess.run(["node", str(scripts_dst / "drawings-status.mjs")], cwd=tmp, capture_output=True, text=True)
        assert r_miss_svg.returncode == 1
        partial = json.loads((status_dir / "drawings.json").read_text(encoding="utf-8"))
        assert [p["part_number"] for p in partial["passed"]] == ["EX-CART-100"]

        # 3. sync-data.mjs: path traversal rejection, missing passed guard, work-center setup count, stale results rejection
        (status_dir / "drawings.json").write_text(
            json.dumps({
                "hold": False,
                "round": 99,
                "date": "2026-12-01",
                "passed": [{"sheet": "ex_cart", "part_number": "EX-CART-100", "svg": "../../etc/passwd"}],
                "sheets": [{"sheet": "ex_cart", "part_number": "EX-CART-100", "verdict": "pass"}],
            }),
            encoding="utf-8",
        )
        hero_dir = tmp / "examples" / "hero"
        (hero_dir / "out" / "ex_cart").mkdir(parents=True)
        (hero_dir / "ex_cart.meta.json").write_text(
            json.dumps({"part_number": "EX-CART-100", "revision": "A", "description": "Cart", "material": "6061"}),
            encoding="utf-8",
        )
        (hero_dir / "out" / "ex_cart" / "pipeline.json").write_text(
            json.dumps({
                "operations": [
                    {"seq": 10, "work_center": "SAW-01", "description": "Saw"},
                    {"seq": 20, "work_center": "VMC-01", "description": "Mill"},
                    {"seq": 30, "work_center": "DRILL-01", "description": "Drill"},
                    {"seq": 40, "work_center": "WELD-01", "description": "Weld"},
                    {"seq": 50, "work_center": "INSP-01", "description": "Inspect"},
                ],
                "inspection": [],
                "questions": [],
            }),
            encoding="utf-8",
        )
        (status_dir / "testbench.json").write_text(
            json.dumps({"date": "2026-11-29", "parts": 10, "passed": 9, "escaped_errors": 1}),
            encoding="utf-8",
        )
        (tmp / "site" / "public" / "results").mkdir(parents=True)
        (tmp / "site" / "public" / "results" / "index.json").write_text(
            json.dumps({"run": {"date": "2020-01-01"}, "parts": [{"id": "stale"}]}),
            encoding="utf-8",
        )
        env = {"PATH": os.environ.get("PATH", ""), "GITHUB_SHA": "deadbeef123456"}
        r_sync = subprocess.run(["node", str(scripts_dst / "sync-data.mjs")], cwd=tmp, env=env, capture_output=True, text=True)
        assert r_sync.returncode == 0, f"sync-data failed: {r_sync.stderr}\n{r_sync.stdout}"

        build_json = json.loads((tmp / "site" / "src" / "data" / "build.json").read_text(encoding="utf-8"))
        assert build_json["commit"] == "deadbee"
        hero_json = json.loads((tmp / "site" / "src" / "data" / "hero.json").read_text(encoding="utf-8"))
        assert hero_json[0]["drawing"] is None  # path traversal ../../etc/passwd rejected
        assert hero_json[0]["route"]["setups"] == 4  # SAW, VMC, DRILL, WELD
        results_json = json.loads((tmp / "site" / "src" / "data" / "results.json").read_text(encoding="utf-8"))
        assert results_json["wall"] is False  # stale index.json discarded

        # 4. build-demo.mjs: skips cleanly when web/ is absent
        r_demo = subprocess.run(["node", str(scripts_dst / "build-demo.mjs")], cwd=tmp, capture_output=True, text=True)
        assert r_demo.returncode == 0, r_demo.stderr
        demo_json = json.loads((tmp / "site" / "src" / "data" / "demo.json").read_text(encoding="utf-8"))
        assert demo_json["built"] is False
