// Performance budgets on the mock app with N synthetic parts (perf/run.mjs builds and serves it).
// CPU throttling 1x (none). The machine may be shared: numbers vary run to run.
import { appendFileSync } from "node:fs";
import { EOL } from "node:os";
import { test, expect, type Page } from "@playwright/test";

import { DEFAULT_PERF_CALIBRATED_GL, resolveGlBackend } from "../scripts/pw-shared.mjs";

const PARTS = Number(process.env.PERF_PARTS ?? 1000);
const EXPECTED_GL = resolveGlBackend(process.env.PERF_GL, DEFAULT_PERF_CALIBRATED_GL);
const BUDGET = {
  fmpMs: 1000,          // first card painted
  fps: 55,              // average during the scroll (target 60)
  droppedPct: 5,        // frames that missed a vsync (> 25 ms)
  domNodes: 3000,       // most DOM nodes at any time while scrolling
  partTtiMs: 500,       // card click -> part page rendered and the main thread quiet
  queueLongTasks: 3,    // long tasks (> 50 ms) in 10 s of use while 4 jobs draft
  queueInputMs: 50,     // slowest input handled (queueing + handlers, before the next frame) while 4 jobs draft
};

// one JSON line per metric; perf/run.mjs prints the table when every test has run
const OUT = process.env.PERF_RESULTS ?? "test-results/perf-results.jsonl";
const record = (metric: string, value: number | string, unit: string, budget: string, ok: boolean) => {
  const v = typeof value === "number"
    ? `${Number.isInteger(value) ? value : value.toFixed(1)} ${unit}`.trim()
    : `${value} ${unit}`.trim();
  appendFileSync(OUT, JSON.stringify({ metric, value: v, budget, gl: EXPECTED_GL, ok }) + EOL);
  return ok;
};

async function noThrottle(page: Page) {
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Emulation.setCPUThrottlingRate", { rate: 1 });
}

/** In-page probes, installed before the app runs: first card time, long tasks, slow events. */
async function probes(page: Page) {
  await page.addInitScript(() => {
    const w = window as unknown as Record<string, unknown>;
    const longs: { start: number; dur: number }[] = [];
    const events: { name: string; dur: number; start: number; main: number }[] = [];
    w.__longs = longs;
    w.__fcp = NaN;
    try { new PerformanceObserver((l) => { for (const e of l.getEntries()) if (e.name === "first-contentful-paint") w.__fcp = e.startTime; }).observe({ type: "paint", buffered: true }); } catch { /* unsupported */ }
    w.__events = events;
    try { new PerformanceObserver((l) => { for (const e of l.getEntries()) longs.push({ start: e.startTime, dur: e.duration }); }).observe({ type: "longtask", buffered: true }); } catch { /* unsupported */ }
    try { new PerformanceObserver((l) => { for (const e of l.getEntries()) { const t = e as PerformanceEventTiming; events.push({ name: e.name, dur: e.duration, start: e.startTime, main: t.processingEnd - t.startTime }); } }).observe({ type: "event", buffered: true, durationThreshold: 16 } as PerformanceObserverInit); } catch { /* unsupported */ }
    const mo = new MutationObserver(() => {
      if (document.querySelector("a.pcard")) {
        mo.disconnect();
        // the frame that paints it
        requestAnimationFrame(() => requestAnimationFrame((t) => { w.__firstCard = t; }));
      }
    });
    document.addEventListener("DOMContentLoaded", () => mo.observe(document.body, { childList: true, subtree: true }));
  });
}

async function openList(page: Page, query = "") {
  const manifestRes = await page.request.get("/.perf-manifest.json").catch(() => null);
  if (manifestRes && manifestRes.ok()) {
    const mf = (await manifestRes.json()) as { parts?: number; viteMock?: string };
    expect(mf.viteMock, "Served bundle must be VITE_MOCK=1").toBe("1");
    expect(Number(mf.parts), `Served bundle parts (${mf.parts}) does not match PERF_PARTS (${PARTS})`).toBe(PARTS);
  }
  await probes(page);
  await noThrottle(page);
  await page.goto(`/${query}#/`);
  await page.waitForSelector("a.pcard");
  await page.waitForFunction(() => (window as unknown as { __firstCard?: number }).__firstCard != null);
}

test("first contentful and meaningful paint", async ({ browser }) => {
  // a fresh context each time (empty cache); the first load also pays the browser's cold start
  const runs: { fcp: number; fmp: number }[] = [];
  for (let i = 0; i < 3; i++) {
    const ctx = await browser.newContext();
    const page = await ctx.newPage();
    await openList(page);
    runs.push(await page.evaluate(() => {
      const w = window as unknown as { __firstCard: number; __fcp: number };
      return { fcp: w.__fcp, fmp: w.__firstCard };
    }));
    await ctx.close();
  }
  const med = (k: "fcp" | "fmp") => [...runs.map((r) => r[k])].sort((a, b) => a - b)[1];
  {
    const page = await (await browser.newContext()).newPage();
    const gl = await page.evaluate(() => { const c = document.createElement("canvas").getContext("webgl"); const e = c?.getExtension("WEBGL_debug_renderer_info"); return c ? String(c.getParameter(e ? e.UNMASKED_RENDERER_WEBGL : c.RENDERER)) : "none"; });
    console.log(`WebGL renderer: ${gl}`);
    await page.context().close();
  }
  record("first contentful paint (median of 3)", Math.round(med("fcp")), "ms", `< ${BUDGET.fmpMs} ms`, med("fcp") < BUDGET.fmpMs);
  record("first card painted (cold first load)", Math.round(runs[0].fmp), "ms", "report", true);
  const ok = record("first card painted, FMP (median of 3)", Math.round(med("fmp")), "ms", `< ${BUDGET.fmpMs} ms`, med("fmp") < BUDGET.fmpMs);
  expect(ok, `first card painted at ${JSON.stringify(runs)}`).toBe(true);
});

test(`grid scroll at ${PARTS} parts: frame rate and DOM size`, async ({ page }) => {
  await openList(page);
  await page.waitForTimeout(1200); // entrance animation and idle preloads settle
  const r = await page.evaluate(async () => {
    const s = document.querySelector<HTMLElement>(".main")!;
    const w = window as unknown as { __longs: { start: number; dur: number }[] };
    const longsBefore = w.__longs.length;
    const nodes = () => document.getElementsByTagName("*").length;
    const startNodes = nodes();
    let maxNodes = startNodes;
    const deltas: number[] = [];
    const ms = 10000;
    // down the whole grid and back up a third, at constant speed, like a long smooth scroll
    const target = () => s.scrollHeight - s.clientHeight;
    await new Promise<void>((done) => {
      let t0 = -1, last = -1, frame = 0;
      const step = (t: number) => {
        if (t0 < 0) { t0 = t; last = t; }
        else { deltas.push(t - last); last = t; }
        const k = (t - t0) / ms;
        const down = Math.min(1, k / 0.75);
        const up = k > 0.75 ? (k - 0.75) / 0.25 : 0;
        s.scrollTop = target() * (down - up / 3);
        if (++frame % 15 === 0) maxNodes = Math.max(maxNodes, nodes());
        if (k < 1) requestAnimationFrame(step); else done();
      };
      requestAnimationFrame(step);
    });
    const total = deltas.reduce((a, b) => a + b, 0);
    return {
      fps: (deltas.length / total) * 1000,
      over16: deltas.filter((d) => d > 16.7).length / deltas.length * 100,
      dropped: deltas.filter((d) => d > 25).length / deltas.length * 100,
      worst: Math.max(...deltas),
      startNodes, maxNodes, endNodes: nodes(),
      longs: w.__longs.length - longsBefore,
      cards: document.querySelectorAll("a.pcard").length,
      reached: s.scrollHeight,
    };
  });
  record("scroll: average fps", r.fps, "fps", `>= ${BUDGET.fps} (target 60)`, r.fps >= BUDGET.fps);
  record("scroll: frames > 16.7 ms", r.over16, "%", "report", true);
  record("scroll: dropped frames (> 25 ms)", r.dropped, "%", `< ${BUDGET.droppedPct} %`, r.dropped < BUDGET.droppedPct);
  record("scroll: worst frame", r.worst, "ms", "report", true);
  record("scroll: long tasks", r.longs, "", "report", true);
  record("DOM nodes (start / max)", r.maxNodes, `(start ${r.startNodes})`, `< ${BUDGET.domNodes}`, r.maxNodes < BUDGET.domNodes);
  expect(r.fps).toBeGreaterThanOrEqual(BUDGET.fps);
  expect(r.dropped).toBeLessThan(BUDGET.droppedPct);
  expect(r.maxNodes).toBeLessThan(BUDGET.domNodes);
});

/** Click a card; time until the part page shows (tabs drawn) and until the main thread is quiet
 * (TTI: the end of the last long task before the first 250 ms with none, Lighthouse-style). */
async function openPart(page: Page, nth: number) {
  // timed in the page: from the click event to the frame that paints the part page's tabs
  await page.evaluate(() => {
    const w = window as unknown as { __longs: unknown[]; __clickAt: number | null; __shownAt: number | null };
    w.__longs.length = 0; w.__clickAt = null; w.__shownAt = null;
    window.addEventListener("click", () => { w.__clickAt = performance.now(); }, { capture: true, once: true });
    const mo = new MutationObserver(() => {
      if (!document.querySelector(".tabs[role=tablist]")) return;
      mo.disconnect();
      requestAnimationFrame(() => requestAnimationFrame((t) => { w.__shownAt = t; }));
    });
    mo.observe(document.body, { childList: true, subtree: true });
  });
  await page.locator("a.pcard").nth(nth).click();
  await page.waitForFunction(() => (window as unknown as { __shownAt: number | null }).__shownAt != null);
  const r = await page.evaluate(async () => {
    const w = window as unknown as { __longs: { start: number; dur: number }[]; __clickAt: number; __shownAt: number };
    const start = w.__clickAt, shown = w.__shownAt;
    const QUIET = 250;
    let tti = shown;
    for (let waited = 0; waited < 5000; waited += 50) {
      await new Promise((ok) => setTimeout(ok, 50));
      const ends = w.__longs.filter((l) => l.start >= start).map((l) => l.start + l.dur);
      tti = Math.max(shown, ...ends);
      if (performance.now() - tti >= QUIET) break;
    }
    const longs = w.__longs.filter((l) => l.start >= start);
    return { shown: shown - start, tti: tti - start, longs: longs.length, worst: Math.max(0, ...longs.map((l) => l.dur)) };
  });
  // the model arrives from the worker and draws
  await page.waitForSelector(".viewer-hud", { timeout: 30000 });
  return r;
}

test("part page time to interactive", async ({ page }) => {
  await openList(page);
  // a few seconds on the list: when idle it preloads the part page's code and opens the shared
  // WebGL stage (the page's first WebGL context takes ~400 ms to open in headless D3D11)
  await page.waitForTimeout(3000);
  const first = await openPart(page, 1);
  record("part page shown (first open)", Math.round(first.shown), "ms", "report", true);
  const ok = record("part page interactive, TTI (first open)", Math.round(first.tti), "ms", `< ${BUDGET.partTtiMs} ms`, first.tti < BUDGET.partTtiMs);
  record("part page long tasks / worst (first open)", first.longs, `/ ${Math.round(first.worst)} ms`, "report", true);
  // Back to the list (it shows where it was), then another part: the WebGL stage is reused
  await page.goBack();
  await page.waitForSelector("a.pcard");
  await page.waitForTimeout(500);
  const second = await openPart(page, 3);
  const ok2 = record("part page interactive, TTI (next open)", Math.round(second.tti), "ms", `< ${BUDGET.partTtiMs} ms`, second.tti < BUDGET.partTtiMs);
  record("part page long tasks / worst (next open)", second.longs, `/ ${Math.round(second.worst)} ms`, "report", true);
  expect(ok, `part page interactive after ${first.tti} ms`).toBe(true);
  expect(ok2, `next part page interactive after ${second.tti} ms`).toBe(true);
});

test("parts list stays responsive while 4 jobs draft", async ({ page }) => {
  await openList(page, "?mockJobs=4");
  // GET /queue reports 4 running; their cards come first, with their stage
  await expect(page.locator("a.pcard.pending")).toHaveCount(4);
  await expect(page.locator("a.pcard.pending").first()).toContainText("Drafting");
  await page.evaluate(() => {
    const w = window as unknown as { __longs: unknown[]; __events: unknown[] };
    w.__longs.length = 0; w.__events.length = 0;
  });
  // ~10 s of use: scroll the grid, type a search and clear it, while /queue polls every 2 s
  // and the store version moves every 3 s (each move refreshes the first page and the stats)
  const main = page.locator(".main");
  const t0 = Date.now();
  while (Date.now() - t0 < 10000) {
    await main.hover();
    for (let i = 0; i < 4; i++) {
      await page.mouse.wheel(0, 900);
      await page.waitForTimeout(200);
      await page.mouse.wheel(0, -500);
      await page.waitForTimeout(200);
    }
    await page.locator(".searchbox input").pressSequentially("shaft 00", { delay: 40 });
    await page.waitForTimeout(400);
    await page.locator(".searchbox input").fill("");
    await page.waitForTimeout(300);
  }
  const r = await page.evaluate(() => {
    const w = window as unknown as { __longs: { dur: number }[]; __events: { name: string; dur: number; main: number }[] };
    const worst = [...w.__events].sort((a, b) => b.main - a.main)[0];
    return { longs: w.__longs.length, tbt: w.__longs.reduce((a, l) => a + Math.max(0, l.dur - 50), 0),
      worstInput: worst?.main ?? 0, worstName: worst?.name ?? "none", worstFull: Math.max(0, ...w.__events.map((e) => e.dur)),
      slow: w.__events.filter((e) => e.dur >= 100).length, events: w.__events.length };
  });
  record("4 jobs: long tasks in 10 s", r.longs, "", `<= ${BUDGET.queueLongTasks}`, r.longs <= BUDGET.queueLongTasks);
  record("4 jobs: total blocking time", Math.round(r.tbt), "ms", "report", true);
  record("4 jobs: input events >= 100 ms to next paint", r.slow, `of ${r.events} over 16 ms`, "report", true);
  record("4 jobs: slowest input to next paint", Math.round(r.worstFull), "ms", "report (GPU/compositor incl.)", true);
  record(`4 jobs: slowest input handled (${r.worstName})`, Math.round(r.worstInput), "ms", `< ${BUDGET.queueInputMs} ms`, r.worstInput < BUDGET.queueInputMs);
  expect(r.longs).toBeLessThanOrEqual(BUDGET.queueLongTasks);
  expect(r.worstInput).toBeLessThan(BUDGET.queueInputMs);
});
