// Unit + SSR DOM tests for multi-project switcher, URL persistence, project sort/filter,
// project-scoped search, shop row filtering with index preservation, and per-project dashboards.
// Uses strictly synthetic example projects (Atlas Robotics, Boreal Fluidics, Helios Motion).
import { after, before, test } from "node:test";
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { fileURLToPath } from "node:url";
import { createServer, type ViteDevServer } from "vite";
import {
  filterProjects,
  filterShopRows,
  lookupUsage,
  projectOptionLabel,
  readProjectFromUrl,
  setProjectInHash,
  sortProjects,
  withProjectHash,
  type ProjectDashboard,
  type ProjectsOverview,
} from "../src/projects.ts";
import { csvQuery, filterReleases } from "../src/ops/releases.ts";
import type { ReleaseRecord } from "../src/ops/types.ts";

const WEB_DIR = fileURLToPath(new URL("..", import.meta.url));
let vite: ViteDevServer;

before(async () => {
  vite = await createServer({
    root: WEB_DIR,
    server: { middlewareMode: true, hmr: false },
    appType: "custom",
    logLevel: "error",
  });
});

after(async () => {
  if (vite) await vite.close();
});

function makeDashboard(name: string, over: Partial<ProjectDashboard> = {}): ProjectDashboard {
  return {
    name,
    readiness_pct: 75,
    updated_at: "2026-12-01T12:00:00Z",
    parts: {
      total: 10, drafted: 3, in_review: 2, review: 5, approved: 3, releasing: 0, released: 2, failed: 0,
      pending: 0, decisions: 4, questions: 1,
    },
    drawings: {
      total: 10, accepted: 8, attached: 0, not_required: 2, checking: 2, pending: 0, critical: 0, major: 2,
    },
    assemblies: {
      total: 1, drafted: 1, in_review: 0, approved: 0, released: 0, ops: 12, parts: 24,
      checks_total: 12, checks_passed: 11, checks_waived: 0, checks_failed: 1, checks_blocking: 1, open_questions: 0,
      items: [{
        id: "asm_11223344", root: `${name.slice(0, 3).toUpperCase()}-ASM-001`, revision: "A",
        description: `${name} top assembly`, project: name, status: "drafted", ops: 12, parts: 24,
        open_questions: 0, checks_total: 12, checks_passed: 11, checks_waived: 0, checks_failed: 1,
        updated_at: "2026-12-01T12:00:00Z",
        checks: [
          { id: "ASM-01", name: "BOM", ok: true, severity: "critical", findings: 0 },
          { id: "ASM-09", name: "Interference", ok: true, severity: "critical", findings: 0 },
          { id: "ASM-10", name: "Insertion", ok: false, severity: "major", findings: 1 },
        ],
      }],
    },
    releases: { total: 2, released: 2, refused: 0, failed: 0, in_progress: 0 },
    shop: {
      work_centers: ["VMC-01", "QC-01"], materials: ["AL6061-T6"], finishes: ["ANOD-CLR"], families: ["machined"],
      work_center_counts: { "VMC-01": 8, "QC-01": 10 }, material_counts: { "AL6061-T6": 10 }, finish_counts: { "ANOD-CLR": 4 },
    },
    ...over,
  };
}

function makeOverview(): ProjectsOverview {
  const atlas = makeDashboard("Atlas Robotics", { readiness_pct: 82, updated_at: "2026-12-03T10:00:00Z" });
  const boreal = makeDashboard("Boreal Fluidics", {
    readiness_pct: 95, updated_at: "2026-12-02T10:00:00Z",
    parts: { total: 4, drafted: 0, in_review: 0, review: 0, approved: 2, releasing: 0, released: 2, failed: 0, pending: 0, decisions: 0, questions: 0 },
    drawings: { total: 4, accepted: 4, attached: 0, not_required: 0, checking: 0, pending: 0, critical: 0, major: 0 },
  });
  const helios = makeDashboard("Helios Motion", {
    readiness_pct: 40, updated_at: "2026-12-01T10:00:00Z",
    parts: { total: 16, drafted: 10, in_review: 4, review: 14, approved: 2, releasing: 0, released: 0, failed: 0, pending: 0, decisions: 18, questions: 3 },
  });
  const totals = makeDashboard("", {
    readiness_pct: 72,
    parts: { total: 30, drafted: 13, in_review: 6, review: 19, approved: 7, releasing: 0, released: 4, failed: 0, pending: 0, decisions: 22, questions: 4 },
    drawings: { total: 30, accepted: 22, attached: 0, not_required: 4, checking: 8, pending: 0, critical: 0, major: 4 },
    assemblies: { ...atlas.assemblies, total: 3, ops: 36, parts: 72, checks_total: 36, checks_passed: 34, checks_failed: 2 },
  });
  return {
    projects: [atlas, boreal, helios],
    totals,
    unassigned: { parts: 0, assemblies: 0, releases: 0 },
    selected: null,
    count: 3,
  };
}

test("URL persistence reads, writes, preserves sibling params, and clears project cleanly", () => {
  assert.equal(readProjectFromUrl("#/"), "");
  assert.equal(readProjectFromUrl("#/?project=Atlas+Robotics"), "Atlas Robotics");
  assert.equal(readProjectFromUrl("#/shop/materials?row=AL6061&project=Boreal%20Fluidics"), "Boreal Fluidics");
  assert.equal(readProjectFromUrl("#/assemblies", "?project=Helios+Motion"), "Helios Motion");

  const next = setProjectInHash("#/shop/materials?row=AL6061", "Atlas Robotics");
  assert.equal(readProjectFromUrl(next), "Atlas Robotics");
  assert.ok(next.includes("row=AL6061"), "must preserve sibling query params");

  const cleared = setProjectInHash(next, "");
  assert.equal(cleared, "#/shop/materials?row=AL6061");

  assert.equal(withProjectHash("#/decisions", "Atlas Robotics"), "#/decisions?project=Atlas+Robotics");
  assert.equal(withProjectHash("#/decisions?project=Old", ""), "#/decisions");
});

test("project sorting, filtering, and option count formatting work deterministically", () => {
  const ov = makeOverview();
  assert.deepEqual(sortProjects(ov.projects, "name").map((p) => p.name), ["Atlas Robotics", "Boreal Fluidics", "Helios Motion"]);
  assert.deepEqual(sortProjects(ov.projects, "parts").map((p) => p.name), ["Helios Motion", "Atlas Robotics", "Boreal Fluidics"]);
  assert.deepEqual(sortProjects(ov.projects, "readiness").map((p) => p.name), ["Boreal Fluidics", "Atlas Robotics", "Helios Motion"]);
  assert.deepEqual(sortProjects(ov.projects, "decisions").map((p) => p.name), ["Helios Motion", "Atlas Robotics", "Boreal Fluidics"]);
  assert.deepEqual(sortProjects(ov.projects, "updated").map((p) => p.name), ["Atlas Robotics", "Boreal Fluidics", "Helios Motion"]);

  assert.deepEqual(filterProjects(ov.projects, "fluid").map((p) => p.name), ["Boreal Fluidics"]);
  assert.equal(projectOptionLabel(ov.projects[0], "parts"), "Atlas Robotics (10)");
  assert.equal(projectOptionLabel(ov.projects[0], "assemblies"), "Atlas Robotics (1)");
  assert.equal(projectOptionLabel(ov.projects[0], "decisions"), "Atlas Robotics (4)");
  assert.equal(projectOptionLabel(ov.projects[0], "shop"), "Atlas Robotics (2 WC · 1 mat)");
});

test("filterShopRows preserves original row indices for safe editing when filtered and sorted", () => {
  const wcs = [
    { id: "SAW-01", name: "Band saw" },
    { id: "VMC-01", name: "3-axis mill" },
    { id: "LATHE-01", name: "CNC lathe" },
    { id: "QC-01", name: "Inspection bench" },
  ];
  const usage = {
    "VMC-01": { count: 12, parts: 12, assemblies: 0, projects: ["Atlas Robotics", "Helios Motion"], project_count: 5 },
    "QC-01": { count: 20, parts: 18, assemblies: 2, projects: ["Atlas Robotics"], project_count: 8 },
  };
  const filtered = filterShopRows(wcs, {
    project: "Atlas Robotics",
    onlyUsed: true,
    q: "",
    sort: "usage",
    usage,
    getKeys: (r) => [r.id],
    getName: (r) => r.id,
    getSearchText: (r) => `${r.id} ${r.name}`,
  });
  assert.deepEqual(filtered.map((x) => x.row.id), ["QC-01", "VMC-01"]);
  assert.deepEqual(filtered.map((x) => x.origIdx), [3, 1], "original array indices must stay intact for safe mutation");
  assert.equal(lookupUsage(usage, ["vmc-01"])?.count, 12);
});

test("filterReleases and csvQuery support project filter, scoped search, and project sort", () => {
  const base: ReleaseRecord = {
    id: "j1", job_id: "j1", draft_id: "d1", part_number: "ATL-100", part_revision: "A", description: "Servo bracket",
    project: "Atlas Robotics", draft_revision: 1, requested_by: "a.eng", requested_at: "2026-12-01T10:00:00Z",
    approved_by: "b.app", approved_at: "2026-12-01T09:00:00Z", approval_auth: "local", content_sha256: "ab".repeat(32),
    released_at: "2026-12-01T10:01:00Z", finished_at: "2026-12-01T10:01:00Z",
    target: { backend: "mock", instance: null, app_url: null, recorded: true },
    carbon: { item_id: "i1", make_method_id: "m1", inspection_plan_id: "p1", operations: 2 },
    links: { part: null, make_method: null, inspection_plan: null },
    result: "released", reason: null, state: "done", readback_diff: [], warnings: [],
    attachments: { files: [], drawing: "attached", drawing_withheld: null, notes: [] },
  };
  const rows = [
    base,
    { ...base, id: "j2", part_number: "HEL-200", description: "Boom arm", project: "Helios Motion" },
    { ...base, id: "j3", part_number: "BOR-300", description: "Manifold", project: "Boreal Fluidics" },
  ];
  assert.deepEqual(filterReleases(rows, { part: "", approver: "", result: "", project: "Boreal Fluidics" }).map((r) => r.id), ["j3"]);
  assert.deepEqual(filterReleases(rows, { part: "", approver: "", result: "", project: "Atlas Robotics", q: "servo" }).map((r) => r.id), ["j1"]);
  assert.deepEqual(filterReleases(rows, { part: "", approver: "", result: "", sort: "project" }).map((r) => r.project), [
    "Atlas Robotics", "Boreal Fluidics", "Helios Motion",
  ]);
  assert.equal(csvQuery({ part: "", approver: "", result: "", project: "Atlas Robotics", q: "servo", sort: "project" }),
    "?project=Atlas+Robotics&q=servo&sort=project");
});

test("SSR renders global ProjectSwitcher, per-project dashboards, and URL-scoped nav links", async () => {
  const { App } = await vite.ssrLoadModule("/src/App.tsx");
  const ov = makeOverview();

  // All-projects view: switcher shows All projects + total count, dashboard grid shows all 3 synthetic projects
  const allHtml = renderToStaticMarkup(createElement(App, {
    initialHealth: { ok: true, auth_mode: "proxy", erp_label: "TestERP", independent_approval: false },
    initialMe: { user: "j.smith", mode: "proxy", roles: ["reviewer", "approver"], label: null },
    initialProjects: ov,
    initialHash: "#/",
  }));
  assert.ok(allHtml.includes("All projects"), "missing All projects label in switcher");
  assert.ok(allHtml.includes("Project dashboards"), "missing Project dashboards heading");
  for (const name of ["Atlas Robotics", "Boreal Fluidics", "Helios Motion"]) {
    assert.ok(allHtml.includes(name), `missing synthetic project card: ${name}`);
  }
  assert.ok(allHtml.includes("8/10"), "missing drawings accepted ratio on dashboard");
  assert.ok(allHtml.includes("11/12"), "missing assembly checks pass ratio on dashboard");

  // Scoped view: URL ?project=Atlas+Robotics persists onto top-nav links and renders ActiveProjectStrip
  const scopedHtml = renderToStaticMarkup(createElement(App, {
    initialHealth: { ok: true, auth_mode: "proxy", erp_label: "TestERP", independent_approval: false },
    initialMe: { user: "j.smith", mode: "proxy", roles: ["reviewer", "approver"], label: null },
    initialProjects: ov,
    initialHash: "#/?project=Atlas+Robotics",
  }));
  assert.ok(scopedHtml.includes("Active project"), "missing ActiveProjectStrip for scoped project");
  assert.ok(scopedHtml.includes("#/assemblies?project=Atlas+Robotics"), "Assemblies nav link must preserve project URL param");
  assert.ok(scopedHtml.includes("#/decisions?project=Atlas+Robotics"), "Decisions nav link must preserve project URL param");
  assert.ok(scopedHtml.includes("#/releases?project=Atlas+Robotics"), "Releases nav link must preserve project URL param");
  assert.ok(scopedHtml.includes("#/shop?project=Atlas+Robotics"), "Shop nav link must preserve project URL param");
});
