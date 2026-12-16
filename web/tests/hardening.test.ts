// Security, state-integrity, parser, UI SSR fail-closed, and static-server tests.
// Run: node --experimental-strip-types --no-warnings --test tests/*.test.ts
import { after, before, test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import http from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { fileURLToPath } from "node:url";
import { createServer, type ViteDevServer } from "vite";
import { createStaticServer } from "../scripts/serve-dist.mjs";
import { DEFAULT_PERF_CALIBRATED_GL, parsePositiveInt, resolveGlBackend, validateLoopbackBase } from "../scripts/pw-shared.mjs";
import type { Draft, Me } from "../src/types.ts";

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

function rawHttpGet(port: number, rawPath: string, headers: Record<string, string> = {}, method = "GET") {
  return new Promise<{ status: number; headers: http.IncomingHttpHeaders; body: string }>((resolve, reject) => {
    const req = http.request({ host: "127.0.0.1", port, path: rawPath, method, headers }, (res) => {
      const chunks: Buffer[] = [];
      res.on("data", (c) => chunks.push(Buffer.from(c)));
      res.on("end", () => resolve({ status: res.statusCode ?? 0, headers: res.headers, body: Buffer.concat(chunks).toString("utf8") }));
    });
    req.on("error", reject);
    req.end();
  });
}

test("serve-dist enforces realpath containment, 400 malformed URI, real 404 for assets, MIME types, and HEAD", async () => {
  const base = mkdtempSync(join(tmpdir(), "ot-servedist-"));
  const distDir = join(base, "dist");
  const siblingSecretDir = join(base, "dist-secrets");
  const outsideFile = join(base, "outside.txt");
  mkdirSync(distDir, { recursive: true });
  mkdirSync(siblingSecretDir, { recursive: true });
  writeFileSync(join(distDir, "index.html"), "<!doctype html><html><body>OK</body></html>");
  writeFileSync(join(distDir, "app.js"), "console.log('ok');\n");
  writeFileSync(join(distDir, "worker.wasm"), "wasm");
  writeFileSync(join(siblingSecretDir, "secret.txt"), "TOP_SECRET");
  writeFileSync(outsideFile, "OUTSIDE_SECRET");
  let symlinkCreated = false;
  try {
    symlinkSync(outsideFile, join(distDir, "leak.txt"));
    symlinkCreated = true;
  } catch {
    // Symlink creation may require elevated privilege on some Windows hosts; skip symlink sub-check if OS denies it.
  }

  const { server } = await createStaticServer(distDir);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const addr = server.address();
  assert.ok(addr && typeof addr === "object");
  const port = addr.port;

  try {
    // Sibling prefix escape (/../dist-secrets/secret.txt and URL-encoded /%2e%2e/dist-secrets/secret.txt) must return 403, never 200.
    const travRaw = await rawHttpGet(port, "/../dist-secrets/secret.txt");
    assert.equal(travRaw.status, 403);
    assert.ok(!travRaw.body.includes("TOP_SECRET"));

    const travEnc = await rawHttpGet(port, "/%2e%2e/dist-secrets/secret.txt");
    assert.equal(travEnc.status, 403);
    assert.ok(!travEnc.body.includes("TOP_SECRET"));

    // Symlink escaping dist root must return 403 if OS created symlink.
    if (symlinkCreated) {
      const sym = await rawHttpGet(port, "/leak.txt");
      assert.equal(sym.status, 403);
      assert.ok(!sym.body.includes("OUTSIDE_SECRET"));
    }

    // Malformed percent encoding must return 400 instead of 500.
    const badPct = await rawHttpGet(port, "/%E0%A4%A");
    assert.equal(badPct.status, 400);

    // Missing static asset must return real 404, never index.html 200.
    const missAsset = await rawHttpGet(port, "/missing-chunk.js");
    assert.equal(missAsset.status, 404);

    // Extensionless SPA HTML route falls back to index.html.
    const spaRoute = await rawHttpGet(port, "/drafts/d-ot1001", { Accept: "text/html" });
    assert.equal(spaRoute.status, 200);
    assert.ok(spaRoute.body.includes("OK"));

    // Full MIME support (.wasm) and HEAD without body.
    const wasmHead = await rawHttpGet(port, "/worker.wasm", {}, "HEAD");
    assert.equal(wasmHead.status, 200);
    assert.equal(wasmHead.headers["content-type"], "application/wasm");
    assert.equal(wasmHead.headers["content-length"], "4");
    assert.equal(wasmHead.body, "");

    // Unsupported method -> 405.
    const postRes = await rawHttpGet(port, "/index.html", {}, "POST");
    assert.equal(postRes.status, 405);
  } finally {
    await new Promise<void>((resolve) => server.close(() => resolve()));
    rmSync(base, { recursive: true, force: true });
  }
});

test("pw-shared validates loopback bases, GL allowlist, and positive integers", () => {
  assert.equal(validateLoopbackBase("http://127.0.0.1:8894/foo", "A11Y_BASE"), "http://127.0.0.1:8894");
  assert.throws(() => validateLoopbackBase("http://evil.example:8894", "A11Y_BASE"), /non-loopback/);
  assert.throws(() => validateLoopbackBase("file:///etc/passwd", "A11Y_BASE"), /non-HTTP/);
  assert.equal(resolveGlBackend(undefined, DEFAULT_PERF_CALIBRATED_GL), "swiftshader");
  assert.equal(resolveGlBackend("D3D11"), "d3d11");
  assert.throws(() => resolveGlBackend("swiftshader; --evil"), /Unsupported GL backend/);
  assert.equal(parsePositiveInt("1000", "PERF_PARTS", 1, 100000), 1000);
  assert.throws(() => parsePositiveInt("10abc", "PERF_PARTS", 1, 100), /Invalid PERF_PARTS/);
  assert.throws(() => parsePositiveInt("0", "PERF_PARTS", 1, 100), /Invalid PERF_PARTS/);
});

test("ShopFixLink blocks non-hash/external href schemes and validates sessionStorage return state", async () => {
  const { ShopFixLink, clearReturn, readReturn, rememberReturn } = await vite.ssrLoadModule("/src/components/ShopFixLink.tsx");
  const { safeShopFixHref } = await vite.ssrLoadModule("/src/shopTypes.ts");

  assert.equal(safeShopFixHref("javascript:alert(1)"), "#/shop");
  assert.equal(safeShopFixHref("https://evil.example/steal"), "#/shop");
  assert.equal(safeShopFixHref("#/shop/materials?row=AL6061"), "#/shop/materials?row=AL6061");

  const htmlUnsafe = renderToStaticMarkup(createElement(ShopFixLink, {
    fix: { section: "materials", row: "X", action: "edit", field: null, label: "Fix", href: "javascript:alert(1)", prefill: null },
  }));
  assert.ok(!htmlUnsafe.includes("<a "), "unsafe shop fix href must not render an anchor");
  assert.ok(htmlUnsafe.includes("shop-fix disabled"), "unsafe shop fix should render disabled indicator");

  const store = new Map<string, string>();
  const prevStorage = (globalThis as Record<string, unknown>).sessionStorage;
  (globalThis as Record<string, unknown>).sessionStorage = {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => { store.set(k, String(v)); },
    removeItem: (k: string) => { store.delete(k); },
  };
  try {
    rememberReturn("#/drafts/d-ot1001", "OT-1001", "PROJ-A");
    assert.deepEqual(readReturn("PROJ-A"), { draftId: "", label: "OT-1001", href: "#/drafts/d-ot1001" });
    assert.equal(readReturn("PROJ-B"), null, "project-scoped return must not leak across projects");

    store.set("mfgr.shop.return", JSON.stringify({ v: 1, kind: "href", draftId: "", project: "", href: "javascript:alert(1)", label: "X", ts: Date.now() }));
    assert.equal(readReturn(), null, "invalid href scheme in sessionStorage must be rejected and purged");

    store.set("mfgr.shop.return", JSON.stringify({ v: 1, kind: "href", draftId: "", project: "", href: "#/drafts/d-1", label: "X", ts: Date.now() - 25 * 3600 * 1000 }));
    assert.equal(readReturn(), null, "expired return payload must be rejected");

    rememberReturn("#/drafts/d-2", "D-2");
    clearReturn();
    assert.equal(readReturn(), null, "clearReturn should wipe stored entry");
  } finally {
    if (prevStorage === undefined) delete (globalThis as Record<string, unknown>).sessionStorage;
    else (globalThis as Record<string, unknown>).sessionStorage = prevStorage;
  }
});

test("Auth/role SSR rendering is fail-closed when me is null or lacks approver", async () => {
  const { App } = await vite.ssrLoadModule("/src/App.tsx");
  const { ApproveDialog } = await vite.ssrLoadModule("/src/screens/ReviewDialogs.tsx");

  const proxyNoMeHtml = renderToStaticMarkup(createElement(App, {
    initialHealth: { ok: true, auth_mode: "proxy", erp_label: "TestERP" },
    initialMe: null,
  }));
  assert.ok(proxyNoMeHtml.includes("Checking sign-in..."), "unresolved identity must stay in checking state");
  assert.ok(!proxyNoMeHtml.includes("Local mode"), "unresolved proxy identity must not grant Local mode");

  // a failed probe says what is known and does not claim a read-only mode nothing enforces
  const probeFailedHtml = renderToStaticMarkup(createElement(App, { initialHealth: null, initialMe: null }));
  assert.ok(probeFailedHtml.includes("SIGN-IN NOT CONFIRMED"), probeFailedHtml.slice(0, 400));
  assert.ok(!/read-only/i.test(probeFailedHtml), "the banner must not promise a read-only mode");

  const draft: Draft = {
    id: "d-auth-1",
    status: "in_review",
    part: { part_number: "SYN-AUTH-1", revision: "A", description: "Bracket", material: "AL6061", quantity: 10, finish: null, notes: [] },
    geometry: {
      source_file: "x.step", units: "mm", bbox: { min: { x: 0, y: 0, z: 0 }, max: { x: 10, y: 10, z: 10 } },
      volume_mm3: 100, surface_area_mm2: 100, face_count: 6, is_rotational: false, is_sheet_metal: false,
      stock: "plate", stock_size_mm: [10, 10, 10], removed_volume_mm3: 0, features: [], has_pmi: false,
    },
    routing: { part_number: "SYN-AUTH-1", revision: "A", family: "machined", operations: [], questions: [] },
    inspection: { part_number: "SYN-AUTH-1", revision: "A", characteristics: [] },
    drawing: {
      part_number: "SYN-AUTH-1", revision: "A", sheet: "A3", views: ["front"], dimensions: [],
      svg_path: "x.svg", pdf_path: null, dxf_path: null, checks: {},
      confidence: { score: 0.9, ready: true, reasons: [], estimates: {} },
    },
    drawing_checker: { ok: true, critical: 0, major: 0, minor: 0 },
    edits: [], flags: [], approved_by: null, approved_at: null,
  };

  const approveNoMe = renderToStaticMarkup(createElement(ApproveDialog, {
    draft, reviewer: "", me: null as Me | null, drawingChoice: null,
    onClose: () => {}, onApprove: async () => null,
  }));
  assert.ok(approveNoMe.includes("Sign in required"));

  const approveReviewerOnly = renderToStaticMarkup(createElement(ApproveDialog, {
    draft, reviewer: "r.only",
    me: { user: "r.only", roles: ["reviewer"], mode: "proxy", label: null },
    drawingChoice: null, onClose: () => {}, onApprove: async () => null,
  }));
  assert.ok(approveReviewerOnly.includes("needs the approver role"));
});

test("Shop leave-guard asks only for in-app hash navigation, never for a download", async () => {
  const { shouldConfirmLeave } = await vite.ssrLoadModule("/src/screens/ShopPage.tsx");
  assert.equal(shouldConfirmLeave("#/decisions", false, ""), true);
  assert.equal(shouldConfirmLeave("#/?project=Atlas%20Robotics", false, null), true);
  assert.equal(shouldConfirmLeave("#/shop/materials", false, ""), false, "moving within the Shop page stays");
  // Export CSV clicks a hidden <a download href="blob:...">: no prompt, and no skip armed
  assert.equal(shouldConfirmLeave("blob:http://127.0.0.1/abc", true, ""), false);
  assert.equal(shouldConfirmLeave("#/decisions", true, ""), false, "any download link stays on the page");
  assert.equal(shouldConfirmLeave("#/decisions", false, "_blank"), false, "a new tab does not leave");
  assert.equal(shouldConfirmLeave("https://example.com/", false, ""), false);
});

test("DrawingTab.prepareSvg strips active SVG payloads and preserves geometric elements", async () => {
  const { prepareSvg } = await vite.ssrLoadModule("/src/screens/DrawingTab.tsx");
  type MockEl = {
    tagName: string;
    localName: string;
    nodeName: string;
    namespaceURI: string;
    attrs: Map<string, string>;
    children: MockEl[];
    parent: MockEl | null;
    parentElement: MockEl | null;
    textContent: string;
    classList: { add: (c: string) => void };
    get attributes(): { name: string; localName: string; value: string }[];
    getAttribute(n: string): string | null;
    setAttribute(n: string, v: string): void;
    removeAttribute(n: string): void;
    querySelectorAll(sel: string): MockEl[];
    querySelector(sel: string): MockEl | null;
    closest(sel: string): MockEl | null;
    remove(): void;
  };
  const mkEl = (tagName: string, attrs: Record<string, string> = {}, children: MockEl[] = [], textContent = ""): MockEl => {
    const classes = new Set<string>();
    const el: MockEl = {
      tagName,
      localName: tagName,
      nodeName: tagName,
      namespaceURI: "http://www.w3.org/2000/svg",
      attrs: new Map(Object.entries(attrs)),
      children,
      parent: null,
      parentElement: null,
      textContent,
      classList: { add: (c: string) => classes.add(c) },
      get attributes() { return [...el.attrs.entries()].map(([name, value]) => ({ name, localName: name, value })); },
      getAttribute(n) { return el.attrs.get(n) ?? null; },
      setAttribute(n, v) { el.attrs.set(n, v); },
      removeAttribute(n) { el.attrs.delete(n); },
      querySelectorAll(sel) {
        const out: MockEl[] = [];
        const walk = (n: MockEl) => {
          for (const c of n.children) {
            if (c.localName === sel) out.push(c);
            walk(c);
          }
        };
        walk(el);
        return out;
      },
      querySelector(sel) {
        if (sel === ":scope > circle") return el.children.find((c) => c.localName === "circle") ?? null;
        return null;
      },
      closest() { return null; },
      remove() {
        if (!el.parent) return;
        const idx = el.parent.children.indexOf(el);
        if (idx >= 0) el.parent.children.splice(idx, 1);
      },
    };
    for (const c of children) { c.parent = el; c.parentElement = el; }
    return el;
  };

  const scriptEl = mkEl("script", {}, []);
  const foEl = mkEl("foreignObject", {}, [mkEl("div", { onclick: "alert(1)" })]);
  const badUse = mkEl("use", { href: "https://evil.example/x.svg#a" });
  const goodUse = mkEl("use", { href: "#datumA" });
  const animEl = mkEl("set", { attributeName: "onload", to: "alert(1)" });
  const pathEl = mkEl("path", { d: "M0 0 L10 10", onload: "alert(1)", style: "stroke:#000;background:url(javascript:alert(1))" });
  const balloonText = mkEl("text", {}, [], "12");
  const balloonGroup = mkEl("g", {}, [mkEl("circle"), balloonText]);
  const rootSvg = mkEl("svg", { viewBox: "0 0 420 297", onload: "alert(1)" }, [scriptEl, foEl, badUse, goodUse, animEl, pathEl, balloonGroup]);

  const prevDOMParser = (globalThis as Record<string, unknown>).DOMParser;
  (globalThis as Record<string, unknown>).DOMParser = class {
    parseFromString() {
      return {
        documentElement: rootSvg,
        querySelector: () => null,
      };
    }
  };
  try {
    const res = prepareSvg("<svg/>");
    assert.ok(res);
    assert.equal(res!.svg.getAttribute("onload"), null);
    assert.ok(!rootSvg.children.includes(scriptEl), "<script> must be stripped");
    assert.ok(!rootSvg.children.includes(foEl), "<foreignObject> must be stripped");
    assert.ok(!rootSvg.children.includes(animEl), "<set> must be stripped");
    assert.ok(rootSvg.children.includes(goodUse), "local #id <use> must remain");
    assert.equal(goodUse.getAttribute("href"), "#datumA");
    assert.equal(badUse.getAttribute("href"), null, "external <use href> must be stripped");
    assert.equal(pathEl.getAttribute("onload"), null, "event handler attr must be stripped");
    assert.equal(pathEl.getAttribute("style"), null, "unsafe url() inline style must be stripped");
    assert.equal(balloonGroup.getAttribute("data-balloon"), "12", "numeric text + circle balloon must be tagged");
    assert.ok(Math.abs(res!.aspect - 420 / 297) < 1e-6);
  } finally {
    if (prevDOMParser === undefined) delete (globalThis as Record<string, unknown>).DOMParser;
    else (globalThis as Record<string, unknown>).DOMParser = prevDOMParser;
  }
});

test("Shop helpers harden SHOP_SEED immutability, diffLines partial diffs, parseEnvelope, problemMap, and strict decimals", async () => {
  const { SHOP_SEED, SHOP_META } = await vite.ssrLoadModule("/src/mock/shopSeed.ts");
  const { diffLines } = await vite.ssrLoadModule("/src/screens/shop/ChangeHistory.tsx");
  const { parseEnvelope } = await vite.ssrLoadModule("/src/screens/shop/sections.tsx");
  const { problemMap } = await vite.ssrLoadModule("/src/screens/shop/SectionEditor.tsx");
  const { rowProblems, toRequest, parsePrint } = await vite.ssrLoadModule("/src/components/PrintRequirements.tsx");

  assert.equal(Object.isFrozen(SHOP_SEED), true);
  assert.equal(Object.isFrozen(SHOP_SEED.work_centers[0]), true);
  assert.equal(Object.isFrozen(SHOP_META.kinds), true);
  assert.throws(() => { (SHOP_SEED as { name: string }).name = "mutated"; }, TypeError);

  assert.deepEqual(diffLines({} as never), []);
  assert.equal(parseEnvelope("500 x 400 x "), null);
  assert.equal(parseEnvelope("0 x 400 x 300"), null);
  assert.deepEqual(parseEnvelope("500 × 400 × 300"), [500, 400, 300]);

  // Nested problemMap avoids '|' collision when row ids contain '|'.
  const probs = problemMap([
    { section: "work_centers", row: "A|B", field: "C", message: "first" },
    { section: "work_centers", row: "A", field: "B|C", message: "second" },
  ]);
  assert.equal(probs.get("A|B")?.get("C")?.[0].message, "first");
  assert.equal(probs.get("A")?.get("B|C")?.[0].message, "second");

  assert.equal(rowProblems({ feature: "Bore", nominal: "10px", plus: "0.1", minus: "0.1", critical: false, note: "" }), "nominal");
  assert.equal(rowProblems({ feature: " ", nominal: "10", plus: "", minus: "", critical: false, note: "" }), "feature name");
  const reqOut = toRequest({
    rows: [{ feature: "Bore", nominal: "10", plus: "-0.05", minus: "-0.02", critical: true, note: "" }],
    datums: [],
    notes: "",
  });
  assert.equal(reqOut.requirements[0].plus, 0.05);
  assert.equal(reqOut.requirements[0].minus, 0.02);

  const parsed = parsePrint("Feature, 12, 0.1, 0.1, false, ok\nCritFeature, 8, 0.05, 0.05, critical");
  assert.equal(parsed.print.rows[0].critical, false);
  assert.equal(parsed.print.rows[1].critical, true);
});

test("flags, format, releases, and sample.ts reject malformed inputs and keep independence fail-closed", async () => {
  const { independenceBlock } = await vite.ssrLoadModule("/src/flags.ts");
  const { fmtTol, parseNum } = await vite.ssrLoadModule("/src/format.ts");
  const { shortHash, outcomeLabel, counts } = await vite.ssrLoadModule("/src/ops/releases.ts");
  const { draftId } = await vite.ssrLoadModule("/src/mock/sample.ts");

  const draft = { independent_approval: true, authors: ["alice"], status: "in_review", flags: [] } as unknown as Draft;
  assert.ok(independenceBlock(draft, ""), "missing user must be blocked");
  assert.ok(independenceBlock(draft, "alice"), "self-approval must be blocked");
  assert.equal(independenceBlock(draft, "bob"), null);
  assert.ok(independenceBlock({ independent_approval: true } as unknown as Draft, "bob"), "missing authors array must be blocked fail-closed");

  assert.equal(fmtTol(Number.NaN, 0.1), "—");
  assert.equal(parseNum("-42.5"), -42.5);
  assert.equal(parseNum("Infinity"), null);

  assert.equal(shortHash(null), "—");
  assert.equal(outcomeLabel("unknown_outcome" as never), "Unknown (unknown_outcome)");
  assert.equal(counts([]).released, 0);

  assert.throws(() => draftId({ part: { part_number: "" } } as unknown as Draft), /missing part_number/);
  const seen = new Set<string>(["d-pn100"]);
  const nextId = draftId({ part: { part_number: "PN-100" } } as unknown as Draft, seen);
  assert.notEqual(nextId, "d-pn100");
  assert.ok(nextId.startsWith("d-pn100-"), `expected collision-disambiguated id, got ${nextId}`);
});

test("asmMock and mockApi reject invalid edits, missing rationales, and duplicate seqs", async () => {
  const { asmMock } = await vite.ssrLoadModule("/src/mock/asmMock.ts");
  const { mockApi } = await vite.ssrLoadModule("/src/mock/mockApi.ts");
  const { setUser } = await vite.ssrLoadModule("/src/api.ts");

  const asms = await asmMock.list();
  assert.ok(asms.length > 0);
  const firstId = asms[0].id;

  // editOp disallows unpermitted fields and negative timing.
  await assert.rejects(() => asmMock.editOp(firstId, 10, { status: "approved" } as never, "valid edit reason"), /cannot be edited/);
  await assert.rejects(() => asmMock.editOp(firstId, 10, { setup_min: -5 }, "valid edit reason"), /non-negative/);

  // reorder rejects unknown or duplicate sequences.
  await assert.rejects(() => asmMock.reorder(firstId, [10, 10], "valid reorder reason"), /every op seq/);

  // mockApi enforces non-negative timing, open questions check, and generic approver names.
  await assert.rejects(() => mockApi.patchOperation("d-ot1001", 10, { setup_min: -1 }), /non-negative/);
  await assert.rejects(() => mockApi.approve("d-ot1001", [], "reviewed everything carefully"), /open questions/i);

  const { guardApproverName, setActing } = await vite.ssrLoadModule("/src/names.ts");
  setActing(true, "");
  assert.throws(() => guardApproverName("<script>"), /Approval needs a person's name/);
  assert.throws(() => guardApproverName("   "), /a name is required/);
  assert.doesNotThrow(() => guardApproverName("j.smith"));

  const { api } = await vite.ssrLoadModule("/src/api.ts");
  const prevUser = "engineer";
  setUser("<script>");
  try {
    const client = await api();
    await assert.rejects(() => client.approve("d-ot1001", [], "reviewed everything carefully"), /Approval needs a person's name/);
  } finally {
    setUser(prevUser);
  }
});

test("asm/logic blocks fx: questions & unknown severities and matches leaf clash waivers", async () => {
  const { approveBlock, isClashWaived } = await vite.ssrLoadModule("/src/asm/logic.ts");
  const base = {
    status: "in_review",
    questions: [{ question: "fx:Missing fixture stop", answer: null }],
    checks: [],
    suggestions: [],
  };
  assert.ok(approveBlock(base), "unresolved fx: question must block approval");
  assert.ok(
    approveBlock({ status: "in_review", questions: [], checks: [{ id: "ASM-99", ok: false, severity: "unknown_sev" }], suggestions: [] }),
    "unknown severity failing check must block fail-closed",
  );

  assert.equal(
    isClashWaived({ kind: "path", a: "SUB/PART-A", b: "PART-B" } as never, [{ id: "w1", gate: "ASM-10", part_ref: "PART-A" }] as never),
    true,
  );
  assert.equal(
    isClashWaived({ kind: "path", a: "PART-A", b: "PART-B" } as never, [{ id: "w1", gate: "ASM-10", part_ref: "OTHER" }] as never),
    false,
  );
});

test("UploadDialog.parseFilename preserves suffixes, ReviewRulesSection is fail-closed, and parseGlbBuffer rejects bad binaries", async () => {
  const { parseFilename, UploadDialog } = await vite.ssrLoadModule("/src/screens/UploadDialog.tsx");
  const { ReviewRulesSection } = await vite.ssrLoadModule("/src/screens/shop/ReviewRules.tsx");
  const { parseGlbBuffer } = await vite.ssrLoadModule("/src/three/glbParse.ts");
  const { moveIndex, nextLimit } = await vite.ssrLoadModule("/src/paging.ts");

  assert.deepEqual(parseFilename("BRK-100-F.step"), { part_number: "BRK-100-F", revision: "A" });
  assert.deepEqual(parseFilename("BRK-100-F_revB.step"), { part_number: "BRK-100-F", revision: "B" });

  const uploadHtml = renderToStaticMarkup(createElement(UploadDialog, {
    onClose: () => {}, onUploaded: () => {}, defaultProject: "PROJ-TEST",
  }));
  assert.ok(uploadHtml.includes("New item"));

  // rules are present in every render, so only the role decides whether Delete shows; the
  // approver render is the control that proves the check can fail
  const rule = { id: "rr-1", name: "General tolerance", cause: "general_tolerance", created_by: "a.approver",
    created_at: "2026-01-01T00:00:00Z" };
  const rr = (initialMe: Me | null) => renderToStaticMarkup(createElement(ReviewRulesSection, {
    refresh: 0, toast: () => {}, initialRules: [rule], initialMe,
  }));
  const rrApprover = rr({ user: "a.approver", roles: ["reviewer", "approver"], mode: "proxy", label: null });
  assert.ok(rrApprover.includes("General tolerance"), "the seeded rule must render");
  assert.ok(rrApprover.includes("Delete rule"), "an approver sees Delete (control)");
  const rrNoMe = rr(null);
  assert.ok(rrNoMe.includes("General tolerance") && !rrNoMe.includes("Delete rule"),
    "ReviewRulesSection must not show Delete without a signed-in identity");
  const rrReviewer = rr({ user: "r.only", roles: ["reviewer"], mode: "proxy", label: null });
  assert.ok(rrReviewer.includes("General tolerance") && !rrReviewer.includes("Delete rule"),
    "ReviewRulesSection must not show Delete to a reviewer without the approver role");
  assert.ok(rrReviewer.includes("needs the approver role"));

  // Empty buffer, invalid edgeAngle, and malformed binary all reject cleanly.
  await assert.rejects(() => parseGlbBuffer(new ArrayBuffer(0), null), /Empty or invalid GLB buffer/);
  await assert.rejects(() => parseGlbBuffer(new ArrayBuffer(20), -5), /edgeAngle/);
  await assert.rejects(() => parseGlbBuffer(new Uint8Array([1, 2, 3, 4]).buffer, null));

  assert.equal(moveIndex(0, "ArrowDown", 3, 0), null);
  assert.equal(nextLimit(10, Number.NaN, 20, 100), 20);
  assert.equal(nextLimit(10, 30, Number.NaN, Number.NaN), 1);
});
