// Unit + SSR DOM tests for Assembly UI (RC-CODE-24) and StepPlayer / logic.ts (RC-CODE-25).
// Uses synthetic mock fixtures only (TOP-FRAME, SUB-A, SUB-B, SYN-PANEL-101, TestERP). Run: npm test.
import { after, before, test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { fileURLToPath } from "node:url";
import { createServer, type ViteDevServer } from "vite";
import {
  deltaFixtures, easeOutQuad, formatMoney, hourSplit, isClashWaived, opOwners,
  resolveMoveLeader, signedMassDeltaPct, stepAnimTiming, stepView, TURN_MS, waiversForOp,
} from "../src/asm/logic.ts";
import type { AsmOp, AssemblyView, Scene } from "../src/asm/types.ts";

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

const ID4 = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];

function mkOp(partial: Partial<AsmOp> & { seq: number; title: string }): AsmOp {
  return {
    kind: "bench",
    text: "",
    work_center_id: "WC-ASM",
    consumes: [],
    works_on: [],
    fixtures: [],
    freehand: false,
    fit_min_per_part: 2,
    fixed_min: 5,
    setup_min: 5,
    labour_share: 1,
    inspection: [],
    callouts: [],
    approach: {},
    source: "imported",
    reasons: [],
    ...partial,
  };
}

function makeSyntheticAssembly(): { view: AssemblyView; scene: Scene } {
  const items = {
    "TOP-FRAME": { part_number: "TOP-FRAME", revision: "A", description: "Top frame assembly", kind: "assembly" as const, make_buy: "make" as const, unit: "ea" },
    "SUB-A": { part_number: "SUB-A", revision: "A", description: "Left frame sub-assembly", kind: "assembly" as const, make_buy: "make" as const, unit: "ea" },
    "SUB-B": { part_number: "SUB-B", revision: "A", description: "Outer wing sub-assembly", kind: "assembly" as const, make_buy: "make" as const, unit: "ea" },
    "SYN-RIB-A": { part_number: "SYN-RIB-A", revision: "A", description: "Left rib", kind: "part" as const, make_buy: "make" as const, unit: "ea" },
    "SYN-PANEL-101": { part_number: "SYN-PANEL-101", revision: "A", description: "Outer panel", kind: "part" as const, make_buy: "make" as const, unit: "ea" },
    "SYN-BRACE-102": { part_number: "SYN-BRACE-102", revision: "A", description: "Top frame brace", kind: "part" as const, make_buy: "make" as const, unit: "ea" },
    "FX-JIG-1": { part_number: "FX-JIG-1", revision: "A", description: "Primary assembly jig", kind: "fixture" as const, make_buy: "make" as const, unit: "ea" },
    "FX-CLAMP-2": { part_number: "FX-CLAMP-2", revision: "A", description: "Bonding clamp set", kind: "fixture" as const, make_buy: "make" as const, unit: "ea" },
  };
  const lines = [
    { id: "L_SUB_A", parent: "TOP-FRAME", child: "SUB-A", find: 1, qty: 1, unit: "ea", phantom: false },
    { id: "L_SUB_B", parent: "TOP-FRAME", child: "SUB-B", find: 2, qty: 1, unit: "ea", phantom: false },
    { id: "L_BRACE", parent: "TOP-FRAME", child: "SYN-BRACE-102", find: 3, qty: 1, unit: "ea", phantom: false },
    { id: "L_RIB_A", parent: "SUB-A", child: "SYN-RIB-A", find: 1, qty: 1, unit: "ea", phantom: false },
    { id: "L_PANEL_B", parent: "SUB-B", child: "SYN-PANEL-101", find: 1, qty: 1, unit: "ea", phantom: false },
  ];
  const operations: AsmOp[] = [
    mkOp({ seq: 10, title: "Fit left rib into SUB-A", consumes: [{ line: "L_RIB_A", qty: 1 }], fixtures: ["FX-JIG-1"] }),
    mkOp({ seq: 20, title: "Cure SUB-A adhesive", kind: "cure", fixtures: ["FX-JIG-1", "FX-CLAMP-2"], unattended_cure_min: 180, labour_share: 0 }),
    mkOp({ seq: 30, title: "Prepare SUB-B bonding jig", kind: "bench", fixtures: ["FX-JIG-1"] }),
    mkOp({ seq: 40, title: "Fit outer panel into SUB-B", consumes: [{ line: "L_PANEL_B", qty: 1 }], fixtures: ["FX-JIG-1", "FX-CLAMP-2"] }),
    mkOp({ seq: 710, title: "Mount SUB-A and top brace", consumes: [{ line: "L_SUB_A", qty: 1 }, { line: "L_BRACE", qty: 1 }], fixtures: ["FX-JIG-1"] }),
    mkOp({ seq: 740, title: "Join SUB-B to TOP-FRAME", consumes: [{ line: "L_SUB_B", qty: 1 }], fixtures: ["FX-CLAMP-2"] }),
    mkOp({ seq: 750, title: "Final torque & inspection", kind: "inspect", works_on: ["L_SUB_B"], fixtures: ["FX-CLAMP-2"] }),
  ];

  const view: AssemblyView = {
    id: "asm-syn-001",
    root: "TOP-FRAME",
    revision: "A",
    project: "PROJ-SYN",
    currency: "AUD",
    ebom: { root: "TOP-FRAME", items, lines },
    mbom: { root: "TOP-FRAME", items, lines },
    changes: [],
    operations,
    questions: [
      {
        id: "q-path-1",
        code: "path_blocked",
        ref: "op:740:L_SUB_B",
        text: "Insertion path for SUB-B hits top brace",
        answer_kind: "op",
        options: [],
        status: "open",
      },
      {
        id: "q-unconsumed-1",
        code: "never_consumed",
        ref: "line:L_BRACE",
        text: "Assign top brace to an operation",
        answer_kind: "op",
        options: [],
        status: "open",
      },
    ],
    checks: [
      { id: "ASM-09", name: "Clearance", ok: true, severity: "critical", findings: [], refs: [], mode: "block" },
      { id: "ASM-10", name: "Insertion path", ok: false, severity: "major", findings: ["Op 740 blocked"], refs: ["op:740:L_SUB_B"], mode: "block", waived: false, waivers: [] },
    ],
    rollup: {
      hours: {
        "WC-ASM": { setup_min: 30, run_min: 210, labour_min: 60, cure_min: 180, ops: [10, 20, 30, 40, 710, 740, 750], kind: "bench", name: "Assembly Bench", hours: 4.0, labour_hours: 1.0, cure_hours: 3.0 },
      },
      total_hours: 4.0,
      labour_hours: 1.0,
      unattended_cure_hours: 3.0,
      cost: { parts: 800, labour: 350, consumables: 100, total: 1250, unpriced: [], currency: "AUD" },
      lead: { material_days: 7, build_hours: 4.0, critical_path: ["SUB-B", "TOP-FRAME"], total_days: 7.5 },
      mass: { kg: 9.62, cg_mm: [120, 0, 40], missing: [] },
      counts: { items: 8, lines: 5, ops: 7, sub_assemblies: 2 },
    },
    sequence_source: "imported",
    placements_source: "step",
    declared_mass_kg: 10.0,
    declared_cg_mm: [120, 0, 40],
    mass_tol_pct: 2.0,
    cg_tol_mm: 5.0,
    status: "drafted",
    serials: [],
    created_at: "2026-01-15T10:00:00Z",
    notes: [],
    bom_rows: { ebom: [], mbom: [] },
    diff: [],
    kits: [],
    approval_valid: false,
    shop_work_centers: [{ id: "WC-ASM", name: "Assembly Bench", kind: "bench" }],
  };

  const scene: Scene = {
    size_mm: 600,
    box: [[0, 0, 0], [600, 300, 150]],
    instances: [
      { id: "L_SUB_A/L_RIB_A", item: "SYN-RIB-A", line: "L_RIB_A", matrix: ID4, step: 10, approach: [0, 0, 50], mesh: true, kind: "part", label: "Left rib", find: 1 },
      { id: "L_SUB_B/L_PANEL_B", item: "SYN-PANEL-101", line: "L_PANEL_B", matrix: ID4, step: 40, approach: [0, 0, 50], mesh: true, kind: "part", label: "Outer panel", find: 1 },
      { id: "L_BRACE", item: "SYN-BRACE-102", line: "L_BRACE", matrix: ID4, step: 710, approach: [0, 0, 50], mesh: true, kind: "part", label: "Top brace", find: 3 },
    ],
    fixtures: {
      "FX-JIG-1": { mesh: false, label: "Primary assembly jig" },
      "FX-CLAMP-2": { mesh: false, label: "Bonding clamp set" },
    },
    ops: operations.map((o) => ({ seq: o.seq, title: o.title, kind: o.kind, fixtures: o.fixtures, works_on: o.works_on })),
  };

  return { view, scene };
}

test("opOwners() assigns 0-part setup op before SUB-B to SUB-B, keeps cure on SUB-A, and honors explicit op.assembly", () => {
  const { view } = makeSyntheticAssembly();
  const owners = opOwners(view);
  assert.equal(owners.get(10), "SUB-A");
  assert.equal(owners.get(20), "SUB-A", "cure op belongs to preceding sub-assembly SUB-A");
  assert.equal(owners.get(30), "SUB-B", "0-part setup op before SUB-B must look ahead to SUB-B");
  assert.equal(owners.get(40), "SUB-B");
  assert.equal(owners.get(710), "TOP-FRAME");
  assert.equal(owners.get(740), "TOP-FRAME");
  assert.equal(owners.get(750), "TOP-FRAME");

  // Explicit op.assembly override takes highest priority
  const overridden = structuredClone(view);
  overridden.operations[2].assembly = "TOP-FRAME";
  assert.equal(opOwners(overridden).get(30), "TOP-FRAME");
});

test("stepView() excludes SUB-B bodies in parent TOP-FRAME before SUB-B join op (740) and includes them at/after 740", () => {
  const { view, scene } = makeSyntheticAssembly();

  // During SUB-B build (Op 40): SUB-B body IS visible inside SUB-B
  const svSubB = stepView(view, scene, 40);
  assert.equal(svSubB.owner, "SUB-B");
  assert.equal(svSubB.pieces.get("L_SUB_B/L_PANEL_B"), "new");

  // During TOP-FRAME Op 710 (BEFORE SUB-B join at Op 740): SUB-B must NOT teleport into TOP-FRAME!
  const sv710 = stepView(view, scene, 710);
  assert.equal(sv710.owner, "TOP-FRAME");
  assert.equal(sv710.pieces.get("L_SUB_A/L_RIB_A"), "new", "SUB-A is joined at 710");
  assert.equal(sv710.pieces.get("L_BRACE"), "new");
  assert.equal(sv710.pieces.has("L_SUB_B/L_PANEL_B"), false, "SUB-B must NOT appear before its join op 740");

  // At Op 740 (SUB-B join op): SUB-B appears as "new"
  const sv740 = stepView(view, scene, 740);
  assert.equal(sv740.pieces.get("L_SUB_B/L_PANEL_B"), "new");
  assert.equal(sv740.pieces.get("L_SUB_A/L_RIB_A"), "done");

  // At Op 750 (after join op, works_on L_SUB_B): SUB-B appears as "worked"
  const sv750 = stepView(view, scene, 750);
  assert.equal(sv750.pieces.get("L_SUB_B/L_PANEL_B"), "worked");
});

test("resolveMoveLeader() stops move_with follower at leader's stopAt fraction and marks it red", () => {
  const consumedNow = new Set(["L_LEADER", "L_FOLLOWER"]);
  const moveWith = { L_FOLLOWER: "L_LEADER" };
  const paths = { L_LEADER: [[0, 0, 120], [0, 0, 0]] };
  const stopAt = new Map([["L_LEADER", 0.35]]);
  const redKeys = new Set(["L_LEADER", "L_OBSTACLE"]);

  const res = resolveMoveLeader("L_FOLLOWER", "L_FOLLOWER", consumedNow, moveWith, paths, stopAt, redKeys);
  assert.equal(res.leadKey, "L_LEADER");
  assert.equal(res.pathKey, "L_LEADER");
  assert.equal(res.blocked, true);
  assert.equal(res.stopFraction, 0.35);
  assert.equal(res.isRed, true);

  // Unblocked pair advances to full travel (stopFraction === null)
  const clean = resolveMoveLeader("L_FOLLOWER", "L_FOLLOWER", consumedNow, moveWith, paths, new Map(), new Set());
  assert.equal(clean.blocked, false);
  assert.equal(clean.stopFraction, null);
  assert.equal(clean.isRed, false);
});

test("waiversForOp() matches targeted op_seq/part_ref and whole-gate waivers on failing ops only", () => {
  const { view } = makeSyntheticAssembly();
  view.waivers = [
    { id: "W001", gate: "ASM-10", op_seq: 740, part_ref: "L_SUB_B", role: "chief_engineer", reason: "Cleared with chamfered lead-in on fixture", by: "a.lead", at: "2026-01-15T12:00:00Z" },
    { id: "W002", gate: "ASM-09", op_seq: null, part_ref: null, role: "approver", reason: "Whole-gate waiver for ASM-09 (passing gate)", by: "a.lead", at: "2026-01-15T12:00:00Z" },
  ];

  const at740 = waiversForOp(view, 740);
  assert.deepEqual(at740.map((w) => w.id), ["W001"]);
  assert.deepEqual(waiversForOp(view, 710), [], "targeted waiver for Op 740 and passing whole-gate waiver must not leak to Op 710");

  assert.equal(isClashWaived({ kind: "path", a: "L_SUB_B", b: "L_BRACE", depth_mm: 1.2, text: "blocked" }, at740), true);
  assert.equal(isClashWaived({ kind: "path", a: "L_OTHER", b: "L_BRACE", depth_mm: 1.2, text: "blocked" }, at740), false);
});

test("deltaFixtures() computes per-step added and removed fixtures within the same sub-assembly", () => {
  const { view, scene } = makeSyntheticAssembly();
  const d10 = deltaFixtures(view, scene, 10);
  assert.deepEqual(d10.added, ["FX-JIG-1"]);
  assert.deepEqual(d10.removed, []);

  const d20 = deltaFixtures(view, scene, 20);
  assert.deepEqual(d20.added, ["FX-CLAMP-2"]);
  assert.deepEqual(d20.removed, []);

  const d740 = deltaFixtures(view, scene, 740);
  assert.deepEqual(d740.added, ["FX-CLAMP-2"]);
  assert.deepEqual(d740.removed, ["FX-JIG-1"]);
});

test("formatMoney(), signedMassDeltaPct(), and hourSplit() preserve currency, minus sign, and cure separation", () => {
  const { view } = makeSyntheticAssembly();
  assert.equal(formatMoney(1250, "AUD"), "AUD 1,250.00");
  assert.equal(signedMassDeltaPct(9.62, 10.0)!.toFixed(1), "-3.8");
  assert.equal(signedMassDeltaPct(10.42, 10.0)!.toFixed(1), "4.2");
  assert.deepEqual(hourSplit(view), { attended: 1.0, unattended: 3.0, total: 4.0 });
});

test("AssemblyPage renders negative mass delta (-3.8%), AUD currency, attended vs cure, exports, and hides Remove from MBOM on path_blocked", async () => {
  const { AssemblyPage, Docs, parseAsmTab } = await vite.ssrLoadModule("/src/asm/AssemblyPage.tsx");
  assert.equal(parseAsmTab("#/assemblies/asm-syn-001?tab=gates"), "decide");
  assert.equal(parseAsmTab("#/assemblies/asm-syn-001?tab=docs"), "drawing");
  assert.equal(parseAsmTab("#/assemblies/asm-syn-001?tab=kits"), "kits");
  assert.equal(parseAsmTab("#/assemblies/asm-syn-001"), "decide");

  const { view, scene } = makeSyntheticAssembly();
  const html = renderToStaticMarkup(createElement(AssemblyPage, {
    id: view.id,
    me: { user: "qa.lead", mode: "local", roles: ["reviewer", "approver"], label: "Local" },
    erpLabel: "TestERP",
    toast: () => {},
    initialView: view,
    initialScene: scene,
    initialCurrency: "AUD",
    initialTab: "decide",
  }));

  assert.ok(html.includes("-3.8%"), "negative mass delta must retain minus sign");
  assert.ok(html.includes("AUD 1,250.00"), "cost must format with shop currency AUD");
  assert.ok(html.includes("Attended labour"), "must label attended labour explicitly");
  assert.ok(html.includes("Unattended cure"), "must separate unattended cure explicitly");
  assert.ok(html.includes("EBOM CSV"), "missing EBOM CSV export button");
  assert.ok(html.includes("MBOM CSV"), "missing MBOM CSV export button");
  assert.ok(html.includes("Kit Pick List (PDF)"), "missing Kit Pick List PDF button");
  assert.ok(html.includes("Kit Pick List (CSV)"), "missing Kit Pick List CSV button");
  assert.ok(html.includes("DRAFT Preview Traveler (PDF)"), "missing DRAFT Preview Traveler button");
  assert.ok(html.includes("/traveler/preview.pdf"), "DRAFT Preview Traveler must link to /traveler/preview.pdf");
  assert.ok(html.includes("Edit Path Waypoints"), "path_blocked question must offer inline waypoint editor");
  assert.ok(!html.includes("Carbon"), "hardcoded Carbon brand must not appear when erpLabel is TestERP");

  // Verify Remove from MBOM is hidden on path_blocked (only 1 button rendered, for never_consumed)
  const removeButtons = html.match(/Remove from MBOM/g) ?? [];
  assert.equal(removeButtons.length, 1, "Remove from MBOM must be hidden on path_blocked and shown only on never_consumed");

  // Verify Docs sheet switching produces updated sheet DXF hrefs and includes items/sheet in useEffect deps
  const sheet1Html = renderToStaticMarkup(createElement(Docs, {
    v: view, sheet: 1, items: [["drawing.pdf", "PDF (all sheets)"], ["drawing-1.dxf", "DXF"]],
  }));
  const sheet2Html = renderToStaticMarkup(createElement(Docs, {
    v: view, sheet: 2, items: [["drawing.pdf", "PDF (all sheets)"], ["drawing-2.dxf", "DXF"]],
  }));
  assert.ok(sheet1Html.includes("drawing-1.dxf"), "sheet 1 must link to drawing-1.dxf");
  assert.ok(sheet2Html.includes("drawing-2.dxf"), "sheet 2 must link to drawing-2.dxf");
  const asmPageSrc = readFileSync(new URL("../src/asm/AssemblyPage.tsx", import.meta.url), "utf-8");
  assert.match(asmPageSrc, /\[v\.id,\s*v\.status,\s*v\.approval_sha256,\s*itemsKey,\s*sheet\]/, "Docs useEffect must depend on itemsKey and sheet");
});

test("stepView() splits fixturesDuringInsert vs fixturesAfterInsert and stepAnimTiming() gates reveal + flip delay", () => {
  const { view, scene } = makeSyntheticAssembly();
  scene.support = {
    checked: true,
    ops: {
      "40": {
        context: "SUB-B",
        orientation: "upright",
        orientation_label: "Upright",
        rotation: [1, 0, 0, 0, 1, 0, 0, 0, 1],
        fixtures: ["FX-JIG-1", "FX-CLAMP-2"],
        fixtures_during_insert: ["FX-JIG-1"],
        fixtures_after_insert: ["FX-CLAMP-2"],
        supported_by: {},
        unsupported: {},
        resting: true,
        rests_on: ["FX-JIG-1"],
      },
    },
  };
  const sv = stepView(view, scene, 40);
  assert.deepEqual(sv.fixtures, ["FX-JIG-1", "FX-CLAMP-2"]);
  assert.deepEqual(sv.fixturesDuringInsert, ["FX-JIG-1"]);
  assert.deepEqual(sv.fixturesAfterInsert, ["FX-CLAMP-2"]);

  // Orientation turn completes (TURN_MS) before move 0 starts, and insertDoneMs is after final move seats
  const tTurn = stepAnimTiming(2, true, false);
  assert.equal(tTurn.flipDelayMs, TURN_MS);
  assert.equal(tTurn.moveStartMs(0), TURN_MS);
  assert.ok(tTurn.moveStartMs(1) > tTurn.moveStartMs(0) + tTurn.moveDurationMs);
  assert.equal(tTurn.insertDoneMs, tTurn.moveStartMs(1) + tTurn.moveDurationMs);

  // Without turn, move 0 starts at 0 ms
  const tNoTurn = stepAnimTiming(1, false, false);
  assert.equal(tNoTurn.flipDelayMs, 0);
  assert.equal(tNoTurn.moveStartMs(0), 0);
  assert.equal(tNoTurn.insertDoneMs, tNoTurn.moveDurationMs);

  // Quadratic ease-out matches mfgr.assembly.collide.player_frame_stations()
  assert.equal(easeOutQuad(0), 0);
  assert.equal(easeOutQuad(0.5), 0.75);
  assert.equal(easeOutQuad(1), 1);
  assert.ok(Math.abs(easeOutQuad(0.875) - 0.984375) < 1e-12);
});
