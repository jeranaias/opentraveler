// Contrast audit: every screen of the mock app in both themes (a11y/run.mjs builds and serves it).
// axe-core checks text contrast (WCAG 2 AA, 1.4.3); a11y/probe.ts checks what axe cannot see:
// field boundaries, focus rings, placeholder and disabled text, the drawing sheet's lines, and the
// colours the 3D viewer and the charts draw from theme tokens (1.4.11 non-text contrast, 3:1).
// Any finding fails the test: this is the regression gate.
import { appendFileSync, mkdirSync } from "node:fs";
import { EOL } from "node:os";
import { join } from "node:path";
import { test, expect, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { probe, stageContrast, type Finding } from "./probe";
import { MOCK_FIXTURES } from "../scripts/pw-shared.mjs";

type Theme = "light" | "dark";
const THEMES: Theme[] = ["light", "dark"];
const OUT = process.env.A11Y_RESULTS ?? "test-results/a11y-results.jsonl";
const SHOTS = process.env.A11Y_SHOTS; // a folder: dark-mode screenshots of each screen (local only)
const TABS = ["To decide", "Routing", "Inspection", "Drawing", "Part", "History"];
const ASM = MOCK_FIXTURES.primaryAssemblyId; // the mock's sample assembly (src/mock/asm/sample.json)
const ASM_TABS = ["decide", "dfa", "structure", "routing", "kits", "wi", "drawing", "travelers", "history"];
const SHOP = ["work_centers", "materials", "finishes", "tools", "drafting", "time_history", "review_rules", "history"];

const FIELD = "var(--field-line, var(--line-strong))";
const FOCUS = "var(--focus, color-mix(in srgb, var(--accent) 70%, transparent))";
/** Tokens drawn outside the DOM text axe reads: [foreground, background, ratio, foreground opacity]. */
const TOKEN_PAIRS: [string, string, number, (number | string)?][] = [
  // 3D viewer: edge lines (drawn at --edge-opacity) on the model, the model against the viewport
  // (the outline reads when the model fill or its silhouette edge stands off the viewport)
  ["--edge", "--model", 3, "--edge-opacity"], ["--model||--edge", "--vp-1", 3, "--edge-opacity"], ["--model||--edge", "--vp-2", 3, "--edge-opacity"],
  // estimate and timeline chart marks on their panels
  ["--est-p", "--panel", 3], ["--est-h", "--panel", 3], ["--est-n", "--panel", 3],
  ["--tl-neutral", "--panel", 3], ["--tl-neutral", "--panel-2", 3],
  // status text on its chip, accents and the quiet text levels on every surface
  ["--ok", "--ok-bg", 4.5], ["--warn", "--warn-bg", 4.5], ["--err", "--err-bg", 4.5], ["--accent", "--accent-bg", 4.5],
  ["--ok", "--panel", 4.5], ["--warn", "--panel", 4.5], ["--err", "--panel", 4.5], ["--accent", "--panel", 4.5],
  ["--on-accent", "--accent", 4.5], ["--text-2", "--panel-3", 4.5],
  ["--text-3", "--panel", 4.5], ["--text-3", "--panel-2", 4.5], ["--text-3", "--panel-3", 4.5], ["--text-3", "--bg", 4.5],
  // field and focus boundaries
  [FIELD, "--panel", 3], [FIELD, "--panel-2", 3], [FOCUS, "--panel", 3], [FOCUS, "--bg", 3],
];

async function open(page: Page, theme: Theme, hash: string, ready: string) {
  await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
  await page.addInitScript((t) => { try { localStorage.setItem("mfgr.theme", t); } catch { /* blocked */ } }, theme);
  await page.goto(`/${hash}`);
  await page.waitForSelector(ready, { timeout: 30_000 });
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(300);
}

async function firstPart(page: Page, theme: Theme): Promise<string> {
  await open(page, theme, "#/", "a.pcard");
  const href = await page.locator('a.pcard[href*="#/drafts/"]').first().getAttribute("href");
  expect(href).toBeTruthy();
  return href!.slice(href!.indexOf("#"));
}

async function partTab(page: Page, theme: Theme, tab: string) {
  const hash = await firstPart(page, theme);
  await open(page, theme, hash, '[role="tab"]');
  await page.getByRole("tab", { name: new RegExp(`^${tab}`) }).click();
  await page.waitForTimeout(tab === "Drawing" ? 1200 : 500);
}

/** The screens: name -> how to get there. */
const SCREENS: Record<string, (p: Page, t: Theme) => Promise<void>> = {
  "parts list": (p, t) => open(p, t, "#/", "a.pcard"),
  "upload dialog": async (p, t) => { await open(p, t, "#/", "a.pcard"); await p.keyboard.press("u"); await p.waitForSelector('[role="dialog"]'); },
  toasts: async (p, t) => {
    await open(p, t, "#/", "a.pcard");
    // the app's two toast styles, as the app renders them (an info and an error)
    await p.evaluate(() => {
      const app = document.querySelector(".app")!;
      for (const [cls, msg, bottom] of [["toast", "Draft approved", "18px"], ["toast err", "Release failed: the backend refused", "64px"]]) {
        const d = document.createElement("div");
        d.className = cls; d.setAttribute("role", "status"); d.textContent = msg; d.style.bottom = bottom;
        app.appendChild(d);
      }
    });
  },
  ...Object.fromEntries(TABS.map((tab) => [`part: ${tab}`, (p: Page, t: Theme) => partTab(p, t, tab)])),
  "part: 3D setups": async (p, t) => {
    await partTab(p, t, "Routing");
    await p.locator(".split").first().click({ position: { x: 5, y: 5 } }).catch(() => undefined);
    await p.keyboard.press("s");
    await p.waitForTimeout(700);
  },
  "part: keyboard shortcuts": async (p, t) => { await partTab(p, t, "To decide"); await p.keyboard.press("?"); await p.waitForSelector('[role="dialog"]'); },
  // the confirm-line dialog: next flagged line (j), accept it (a) asks for a reason
  "part: confirm dialog": async (p, t) => {
    await partTab(p, t, "Routing");
    await p.keyboard.press("j");
    await p.waitForTimeout(300);
    await p.keyboard.press("a");
    await p.waitForSelector('[role="dialog"]');
  },
  "assemblies list": (p, t) => open(p, t, "#/assemblies", "a.asm-card"),
  // the step player (left) with each review tab (right)
  ...Object.fromEntries(ASM_TABS.map((tab) => [`assembly: ${tab}`, async (p: Page, t: Theme) => {
    await open(p, t, `#/assemblies/${ASM}?tab=${tab}`, ".sp-card");
    await p.waitForTimeout(800);
  }])),
  decisions: (p, t) => open(p, t, "#/decisions", ".page"),
  compare: (p, t) => open(p, t, "#/compare", ".page"),
  releases: (p, t) => open(p, t, "#/releases", ".page"),
  "settings: connections": (p, t) => open(p, t, "#/settings", ".page"),
  "settings: people": (p, t) => open(p, t, "#/settings/people", ".page"),
  ...Object.fromEntries(SHOP.map((s) => [`shop: ${s}`, (p: Page, t: Theme) => open(p, t, `#/shop/${s}`, ".page")])),
};

function record(screen: string, theme: Theme, axe: { id: string; target: string; summary: string }[], own: Finding[]) {
  appendFileSync(OUT, JSON.stringify({ screen, theme, axe: axe.length, own: own.length, findings: [...axe, ...own] }) + EOL);
}

async function focusRings(page: Page, n = 16): Promise<Finding[]> {
  const out: Finding[] = [];
  const seen = new Set<string>();
  if (!(await page.locator('[role="dialog"]').count())) await page.locator("body").click({ position: { x: 1, y: 60 } }).catch(() => undefined);
  for (let i = 0; i < n; i++) {
    await page.keyboard.press("Tab");
    for (const f of await page.evaluate(probe, { kind: "focus" as const })) {
      const k = f.what.replace(/".*"/, "");
      if (!seen.has(k)) { seen.add(k); out.push(f); }
    }
  }
  return out;
}

mkdirSync(join(OUT, ".."), { recursive: true });
if (SHOTS) mkdirSync(SHOTS, { recursive: true });

for (const theme of THEMES) {
  test(`${theme}: theme tokens (3D viewer, charts, chips, fields)`, async ({ page }) => {
    await open(page, theme, "#/", "a.pcard");
    const own = await page.evaluate(probe, { kind: "tokens" as const, pairs: TOKEN_PAIRS });
    record("theme tokens", theme, [], own);
    expect(own, JSON.stringify(own, null, 1)).toEqual([]);
  });
  test(`${theme}: 3D viewer, the part body against the background`, async ({ page }) => {
    // Verify software GL (SwiftShader) is active unless hardware override explicitly requested.
    if (process.env.A11Y_ALLOW_HW_GL !== "1") {
      await open(page, theme, "#/", "a.pcard");
      const glRenderer = await page.evaluate(() => {
        const c = document.createElement("canvas").getContext("webgl");
        const e = c?.getExtension("WEBGL_debug_renderer_info");
        return c ? String(c.getParameter(e ? e.UNMASKED_RENDERER_WEBGL : c.RENDERER)) : "none";
      });
      expect(glRenderer, `Expected SwiftShader software WebGL renderer, got: ${glRenderer}`).toMatch(/SwiftShader/i);
    }
    // thin sample parts (a bent sheet chassis, a thin motor-mount plate) and a machined bracket
    const own: Finding[] = [];
    for (const id of MOCK_FIXTURES.viewerContrastDraftIds) {
      await open(page, theme, `#/drafts/${id}`, ".left canvas");
      await page.waitForFunction(() => !!(window as unknown as { __otStage?: unknown }).__otStage, undefined, { timeout: 20_000 });
      await page.waitForTimeout(2500); // the full model replaces the low-detail one
      const stage = (show: { floor: boolean; model: boolean; edges?: boolean }) =>
        page.evaluate((s) => (window as unknown as { __otStage: (x: typeof s) => Promise<void> }).__otStage(s), show);
      const canvas = page.locator(".left canvas").first();
      // from the default view and from the cube's faces the key light does not reach
      for (const view of ["Isometric view", "Bottom view", "Back view", "Left view", "Top view"]) {
        await page.locator(`button[title="${view}"]`).dispatchEvent("click");
        await page.waitForTimeout(1200);
        await stage({ floor: false, model: false });
        const bg = (await canvas.screenshot()).toString("base64");
        await stage({ floor: false, model: true, edges: false }); // the body: edge lines are checked against the model
        const part = (await canvas.screenshot()).toString("base64");
        await stage({ floor: true, model: true });
        const r = await page.evaluate(stageContrast, { bg, part });
        const v = view.split(" ")[0];
        console.log(`${theme} ${id} ${v}: ${r.n} part pixels, contrast p1 ${r.p1}, p2 ${r.p2}, p5 ${r.p5}, median ${r.p50}`);
        if (r.n < 2000) own.push({ check: "3D part", what: `${id} ${v}: only ${r.n} part pixels drawn`, ratio: 0, need: 3, fg: "", bg: "" });
        // the least-lit faces (2nd percentile of the part's pixels) at 3:1 to the background
        else if (r.p2 < 3) own.push({ check: "3D part", what: `${id} ${v}: least-lit faces (p2)`, ratio: r.p2, need: 3, fg: "", bg: "" });
      }
      await page.locator('button[title="Isometric view"]').dispatchEvent("click");
      await page.waitForTimeout(1200);
      if (SHOTS && theme === "dark") await page.screenshot({ path: join(SHOTS, `viewer_${id}.png`) });
    }
    record("3D viewer: part vs background", theme, [], own);
    expect(own, JSON.stringify(own, null, 1)).toEqual([]);
  });
  for (const [screen, go] of Object.entries(SCREENS)) {
    test(`${theme}: ${screen}`, async ({ page }) => {
      await go(page, theme);
      const res = await new AxeBuilder({ page }).withTags(["wcag2aa", "wcag21aa"]).withRules(["color-contrast", "link-in-text-block"]).analyze();
      const axe = res.violations.flatMap((v) => v.nodes.map((n) => ({ id: v.id, target: String(n.target.join(" ")), summary: (n.failureSummary ?? "").replace(/\s+/g, " ").slice(0, 220) })));
      const own = [
        ...await page.evaluate(probe, { kind: "fields" as const }),
        ...await page.evaluate(probe, { kind: "sheet" as const }),
      ];
      if (SHOTS && theme === "dark") await page.screenshot({ path: join(SHOTS, `${screen.replace(/[^a-z0-9]+/gi, "_")}.png`) });
      own.push(...await focusRings(page));
      record(screen, theme, axe, own);
      expect({ axe, own }, JSON.stringify({ axe, own }, null, 1)).toEqual({ axe: [], own: [] });
    });
  }
}
