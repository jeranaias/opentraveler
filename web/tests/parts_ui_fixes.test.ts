// Unit + SSR DOM tests for Parts Web UI fixes (RC-CODE-23).
// Uses synthetic mock fixtures only (SYN-PANEL-101, SYN-BRKT-201, TestERP). Run: npm test.
import { after, before, test } from "node:test";
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { fileURLToPath } from "node:url";
import { createServer, type ViteDevServer } from "vite";
import type { Draft } from "../src/types.ts";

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

function makeSyntheticDraft(overrides: Partial<Draft> = {}): Draft {
  const base: Draft = {
    id: "d-syn-101",
    status: "drafted",
    part: {
      part_number: "SYN-PANEL-101-F",
      revision: "A",
      description: "Synthetic structural bracket",
      material: "PETG-CF",
      quantity: 10,
      finish: null,
      make_buy: "make",
      project: "PROJ-SYN",
      step_path: "/internal/server/storage/vault/SYN-PANEL-101-F.step",
      cut_dxf_path: "/internal/server/storage/vault/SYN-PANEL-101-F.dxf",
      facility: "Additive Cell 2",
      unit_cost: 24.5,
      currency: "AUD",
      serialized: true,
      notes: ["Synthetic test fixture"],
    },
    geometry: {
      source_file: "/internal/server/storage/vault/SYN-PANEL-101-F.step",
      units: "mm",
      bbox: { min: { x: 0, y: 0, z: 0 }, max: { x: 100, y: 60, z: 12 } },
      volume_mm3: 0,
      surface_area_mm2: 0,
      face_count: 12,
      is_rotational: false,
      is_sheet_metal: false,
      stock: "plate",
      stock_size_mm: [0, 0, 0],
      removed_volume_mm3: 0,
      features: [],
      has_pmi: false,
    },
    routing: {
      part_number: "SYN-PANEL-101-F",
      revision: "A",
      family: "printed",
      operations: [
        {
          seq: 10,
          work_center_id: "PRT-01",
          process_id: "3d_print",
          description: "Print bracket on FDM cell",
          setup_min: 10,
          run_min_per_part: 25,
          machine_min_per_part: 25,
          feature_ids: [],
          inspection_characteristic_ids: ["C1"],
          confidence: { score: 0.85, ready: true, reasons: [], estimates: {} },
        },
      ],
      questions: [
        "Confirm build orientation for structural 3D-printed part",
        "Specify primary load direction and design load (N)",
        "Specify infill percentage for printed part",
      ],
    },
    inspection: {
      part_number: "SYN-PANEL-101-F",
      revision: "A",
      characteristics: [
        {
          id: "C1",
          description: "Part mass",
          nominal: 0.085,
          plus: 0.0025,
          minus: 0.0025,
          unit: "kg",
          gauge: "Scale",
          sampling: { kind: "all" },
          operation_seq: 10,
          critical: false,
          source: "general",
          confidence: { score: 0.9, ready: true, reasons: [], estimates: {} },
        },
      ],
    },
    drawing: {
      part_number: "SYN-PANEL-101-F",
      revision: "A",
      sheet: "A3",
      views: ["front", "top"],
      dimensions: [{ characteristic_id: "C1", view: "front", text: "0.085 kg", balloon: 1 }],
      svg_path: "drawing.svg",
      pdf_path: "drawing.pdf",
      dxf_path: "drawing.dxf",
      checks: { no_overlaps: false, layout_fill: true },
      confidence: { score: 0.4, ready: false, reasons: ["no_overlaps failed"], estimates: {} },
    },
    drawing_checker: {
      ok: false,
      critical: 1,
      major: 0,
      minor: 0,
      findings: [{ code: "LAY-03", severity: "critical", message: "Dimension crosses geometry", view: "front" }],
    },
    flags: [],
    edits: [],
  };
  return { ...base, ...overrides };
}

test("fmtTol preserves 4 decimals for kg mass tolerances and fmtCost formats shop currency", async () => {
  const { fmtCost, fmtTol } = await vite.ssrLoadModule("/src/format.ts");
  assert.equal(fmtTol(0.0025, 0.0025, "kg"), "\u00b10.0025 kg");
  assert.equal(fmtTol(0.0001, 0.0001, "kg"), "\u00b10.0001 kg");
  assert.equal(fmtTol(0.0025, 0.001, "kg"), "+0.0025 / \u22120.0010 kg");
  assert.equal(fmtTol(0.1, 0.1, "mm"), "\u00b10.10");
  assert.equal(fmtCost(42.5, "AUD"), "AUD 42.50");
  assert.equal(fmtCost(1250, "EUR"), "EUR 1,250.00");
});

test("parseFilename preserves -F part number suffix instead of stripping it as revision F", async () => {
  const { parseFilename } = await vite.ssrLoadModule("/src/screens/UploadDialog.tsx") as {
    parseFilename: (name: string) => { part_number: string; revision: string };
  };
  assert.deepEqual(parseFilename("SYN-PANEL-101-F.step"), { part_number: "SYN-PANEL-101-F", revision: "A" });
  assert.deepEqual(parseFilename("SYN-PANEL-101-F_revB.step"), { part_number: "SYN-PANEL-101-F", revision: "B" });
  assert.deepEqual(parseFilename("SYN-BRKT-201-revC.step"), { part_number: "SYN-BRKT-201", revision: "C" });
});

test("print_spec helpers map orientation, load_direction, design_load_n and infill_pct", async () => {
  const { isPrintSpecQuestion, questionField, waiverReasonOk } = await vite.ssrLoadModule("/src/flags.ts");
  assert.equal(questionField("Confirm build orientation for structural part"), "orientation");
  assert.equal(questionField("Specify primary load direction on mount"), "load_direction");
  assert.equal(questionField("Specify design load (N) for printed bracket"), "design_load_n");
  assert.equal(questionField("Confirm infill percentage for print"), "infill_pct");
  assert.equal(isPrintSpecQuestion("Confirm build orientation for structural part"), true);
  assert.equal(isPrintSpecQuestion("What material is this part made from?"), false);
  assert.equal(waiverReasonOk("too short"), false);
  assert.equal(waiverReasonOk("Customer agreed to STEP-only prototype release"), true);
});

test("drawingChecksPassed guards missing SVG, unrun checker, and critical/major findings", async () => {
  const { drawingChecksPassed, drawingNotReady } = await vite.ssrLoadModule("/src/decide.ts");
  const failing = makeSyntheticDraft();
  assert.equal(drawingChecksPassed(failing), false);
  assert.equal(drawingNotReady(failing), true);

  const noChecks = makeSyntheticDraft({
    drawing: {
      part_number: "SYN-PANEL-101-F", revision: "A", sheet: "A3", views: [], dimensions: [],
      svg_path: "", pdf_path: "", dxf_path: "", checks: {},
      confidence: { score: 1, ready: true, reasons: [], estimates: {} },
    },
    drawing_checker: { ok: true, critical: 0, major: 0, minor: 0 },
  });
  assert.equal(drawingChecksPassed(noChecks), false);

  const unrunChecker = makeSyntheticDraft({
    drawing: {
      part_number: "SYN-PANEL-101-F", revision: "A", sheet: "A3", views: ["front"], dimensions: [],
      svg_path: "drawing.svg", pdf_path: "drawing.pdf", dxf_path: "drawing.dxf",
      checks: { no_overlaps: true },
      confidence: { score: 1, ready: true, reasons: [], estimates: {} },
    },
    drawing_checker: { ok: null, error: "not checked" },
  });
  assert.equal(drawingChecksPassed(unrunChecker), false);

  const passing = makeSyntheticDraft({
    drawing: {
      part_number: "SYN-PANEL-101-F", revision: "A", sheet: "A3", views: ["front"], dimensions: [],
      svg_path: "drawing.svg", pdf_path: "drawing.pdf", dxf_path: "drawing.dxf",
      checks: { no_overlaps: true },
      confidence: { score: 1, ready: true, reasons: [], estimates: {} },
    },
    drawing_checker: { ok: true, critical: 0, major: 0, minor: 0 },
  });
  assert.equal(drawingChecksPassed(passing), true);
  assert.equal(drawingNotReady(passing), false);
});

test("DrawingTab and DecideTab render honest states on failing drawings and demote Release without drawing", async () => {
  const { DrawingTab } = await vite.ssrLoadModule("/src/screens/DrawingTab.tsx");
  const { DecideTab } = await vite.ssrLoadModule("/src/screens/DecideTab.tsx");
  const { decisionCards } = await vite.ssrLoadModule("/src/resolve.ts");
  const draft = makeSyntheticDraft();

  const drawHtml = renderToStaticMarkup(createElement(DrawingTab, {
    draft, selected: null, hovered: null, onSelect: () => {}, onHover: () => {},
  }));
  assert.ok(!drawHtml.includes("All drawing checks passed"), "must not claim checks passed when checker failed");

  const decideHtml = renderToStaticMarkup(createElement(DecideTab, {
    draft,
    cards: decisionCards(draft),
    locked: false,
    focus: null,
    drawingChoice: null,
    onDrawingChoice: () => {},
    erpLabel: "TestERP",
    onApprove: () => {},
    actions: {
      confirm: async () => true,
      edit: async () => true,
      answer: async () => true,
      reasonQuestion: async () => true,
      datums: async () => true,
      pickFace: () => {},
      attachDrawing: async () => true,
      addMissingOp: async () => true,
      addFinish: async () => true,
      show: () => {},
      openTab: () => {},
    },
  }));
  assert.match(decideHtml, /class="btn primary"[^>]*>Attach your own drawing PDF/);
  assert.match(decideHtml, /class="btn danger"[^>]*>Release without drawing/);
  assert.ok(!decideHtml.includes("Carbon"), "hardcoded Carbon brand must not appear when erpLabel is TestERP");
});

test("DraftReview renders all 5 exports, STEP/Cut-DXF/TDP downloads, and never prints NaN% when stock_vol is 0", async () => {
  const { DraftReview } = await vite.ssrLoadModule("/src/screens/DraftReview.tsx");
  const draft = makeSyntheticDraft();
  const html = renderToStaticMarkup(createElement(DraftReview, {
    id: draft.id,
    reviewer: "qa.engineer",
    me: { user: "qa.engineer", mode: "local", roles: ["reviewer", "approver"], label: "Local" },
    erpLabel: "TestERP",
    initialDraft: draft,
    toast: () => {},
  }));

  assert.ok(!html.includes("NaN%"), "zero stock volume must not produce NaN%");
  assert.ok(!html.includes("NaN"), "no NaN values anywhere in DOM");
  for (const label of ["Traveler PDF", "Quote CSV", "TestERP / QIF XML", "Inspection FAI", "Shop Packet", "Download Source STEP", "Download 1:1 Cut DXF", "Download TDP ZIP"]) {
    assert.ok(html.includes(label), `missing export control: ${label}`);
  }
  assert.ok(html.includes("/exports/traveler"), "missing traveler export URL");
  assert.ok(html.includes("/exports/quote"), "missing quote export URL");
  assert.ok(html.includes("/exports/qif"), "missing ERP/QIF export URL");
  assert.ok(html.includes("/exports/fai"), "missing inspection/FAI export URL");
  assert.ok(html.includes("/exports/print"), "missing shop packet export URL");
  assert.ok(html.includes("/files/step"), "missing source STEP download URL");
  assert.ok(html.includes("/files/cut_dxf"), "missing 1:1 cut DXF download URL");
  assert.ok(html.includes("/projects/PROJ-SYN/package.zip"), "missing project TDP ZIP URL");
});

test("QuestionsTab renders structured print_spec inputs, strips server step_path directories, and shows Buy metadata", async () => {
  const { QuestionsTab } = await vite.ssrLoadModule("/src/screens/QuestionsTab.tsx");
  const printed = makeSyntheticDraft();
  const html = renderToStaticMarkup(createElement(QuestionsTab, {
    draft: printed,
    onAnswer: async () => {},
    onAnswerBatch: async () => {},
    locked: false,
    focusIndex: null,
  }));

  assert.ok(html.includes('name="orientation"'), "missing orientation select");
  assert.ok(html.includes('name="load_direction"'), "missing load_direction select");
  assert.ok(html.includes('name="design_load_n"'), "missing design_load_n input");
  assert.ok(html.includes('name="infill_pct"'), "missing infill_pct input");
  assert.ok(html.includes("SYN-PANEL-101-F.step"), "expected basename of source file");
  assert.ok(!html.includes("/internal/server/storage/vault"), "must never leak server directory path");

  const bought = makeSyntheticDraft({
    part: {
      part_number: "SYN-BUY-501",
      revision: "A",
      description: "Synthetic actuator",
      material: null,
      quantity: 2,
      finish: null,
      step_path: "/internal/server/storage/vault/SYN-BUY-501.step",
      make_buy: "buy",
      supplier: "Synthetic Motion Co",
      mpn: "SM-501-A",
      unit_cost: 118.5,
      currency: "AUD",
      mass_kg: 0.045,
      notes: [],
    },
    routing: {
      part_number: "SYN-BUY-501", revision: "A", family: "buy",
      operations: [], questions: [],
    },
  });
  const buyHtml = renderToStaticMarkup(createElement(QuestionsTab, {
    draft: bought, onAnswer: async () => {}, locked: false, focusIndex: null,
  }));
  assert.ok(buyHtml.includes("Synthetic Motion Co"), "missing supplier on Buy part");
  assert.ok(buyHtml.includes("SM-501-A"), "missing MPN on Buy part");
  assert.ok(buyHtml.includes("AUD 118.50"), "missing formatted unit cost on Buy part");
  assert.ok(!buyHtml.includes("Removed"), "irrelevant machined removed volume should be hidden on Buy parts");
});

test("ReviewDialogs replaces 'Questions tab' with 'Part tab', guards 'A3 · 0 balloons', and uses erpLabel", async () => {
  const { ApproveDialog, ReleaseDialog } = await vite.ssrLoadModule("/src/screens/ReviewDialogs.tsx");
  const noDraw = makeSyntheticDraft({
    drawing: {
      part_number: "SYN-PANEL-101-F", revision: "A", sheet: "A3", views: [], dimensions: [],
      svg_path: "", pdf_path: "", dxf_path: "", checks: {},
      confidence: { score: 0, ready: false, reasons: [], estimates: {} },
    },
    drawing_checker: { ok: null, error: "not checked" },
  });

  const approveHtml = renderToStaticMarkup(createElement(ApproveDialog, {
    draft: noDraw, reviewer: "qa.engineer", me: null, drawingChoice: null,
    onClose: () => {}, onDone: () => {}, toast: () => {},
  }));
  assert.ok(approveHtml.includes("Part tab"), "must direct user to Part tab");
  assert.ok(!approveHtml.includes("Questions tab"), "stale 'Questions tab' copy must be removed");

  const releaseHtml = renderToStaticMarkup(createElement(ReleaseDialog, {
    draft: noDraw, reviewer: "qa.engineer", erpLabel: "TestERP",
    onClose: () => {}, onDone: () => {}, toast: () => {},
  }));
  assert.ok(!releaseHtml.includes("A3 \u00b7 0 balloons"), "must not print false A3 · 0 balloons when no drawing exists");
  assert.ok(releaseHtml.includes("TestERP"), "must render configured erpLabel");
  assert.ok(!releaseHtml.includes("Carbon"), "must not hardcode Carbon");
});

test("App renders non-production banner when auth_mode === 'local' and hides it when 'proxy'", async () => {
  const { App } = await vite.ssrLoadModule("/src/App.tsx");
  const localHtml = renderToStaticMarkup(createElement(App, {
    initialHealth: { ok: true, auth_mode: "local", erp_label: "TestERP" },
    initialMe: { user: "engineer", mode: "local", roles: ["reviewer", "approver"], label: "Local" },
  }));
  assert.ok(localHtml.includes("LOCAL AUTH \u2014 NOT FOR PRODUCTION RELEASE"), "missing local auth banner");

  const proxyHtml = renderToStaticMarkup(createElement(App, {
    initialHealth: { ok: true, auth_mode: "proxy", erp_label: "TestERP" },
    initialMe: { user: "j.smith", mode: "proxy", roles: ["reviewer"], label: "Proxy" },
  }));
  assert.ok(!proxyHtml.includes("LOCAL AUTH \u2014 NOT FOR PRODUCTION RELEASE"), "banner must hide in proxy auth mode");
});
