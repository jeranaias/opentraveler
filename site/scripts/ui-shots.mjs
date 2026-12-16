// README screenshots (docs/media/ui-*.png) and demo-GIF frames from the review UI
// mock build (web/, served by web/scripts/jwinserve.sh on :5180).
// Run with Playwright installed (e.g. on the build server):
//   node ui-shots.mjs http://<host>:5180 out shots   -> out/{light,dark}-*.png at 2x
//   node ui-shots.mjs http://<host>:5180 out gif     -> out/frames/f*.png + frames.json (screencast timestamps, step marks)
// GIF: build an ffconcat list from frames.json (per-frame durations, sped up per step so
// the whole flow is under 15 s), then ffmpeg fps=12, scale=1100, palettegen/paletteuse.
import { chromium } from "playwright";
import { mkdirSync, rmSync, writeFileSync } from "node:fs";

const base = process.argv[2] ?? "http://127.0.0.1:5180";
const out = process.argv[3] ?? "out";
const mode = process.argv[4] ?? "all";
const MAX_GIF_FRAMES = Math.max(10, Number(process.env.MAX_GIF_FRAMES || 600));
const LOT_SIZE_ANSWER = process.env.LOT_SIZE_ANSWER ?? "40";

const SELECTORS = {
  partCard: "a.pcard",
  partCardOt1001: 'a.pcard:has-text("OT-1001")',
  viewerCanvas: ".viewer-canvas canvas",
  drawingSvg: ".drawing .sheet svg",
  balloonRow: ".bl-row",
  questionInput: ".q input",
  questionSubmit: ".q button.primary",
  acceptFlaggedBtn: 'button:has-text("Accept flagged")',
  releaseBtn: 'button:has-text("Release")',
  dialogReasonShared: ".dialog .acc > .reason input.reason-in",
  dialogReasonRows: ".dialog .acc-row input.reason-in",
  dialogCheckbox: ".dialog input[type=checkbox]",
  dialogPrimary: ".dialog footer button.primary",
};

mkdirSync(out, { recursive: true });
rmSync(`${out}/FAILED`, { force: true });

const errors = [];
const W = 1440, H = 900;
const browser = await chromium.launch({
  args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"],
});

async function withContext(scheme, dsf, fn) {
  const ctx = await browser.newContext({
    viewport: { width: W, height: H },
    colorScheme: scheme,
    deviceScaleFactor: dsf,
    reducedMotion: "no-preference",
  });
  try {
    const page = await ctx.newPage();
    page.on("pageerror", (e) => errors.push(`${scheme} pageerror: ${e.message}`));
    page.on("console", (m) => { if (m.type() === "error") errors.push(`${scheme} console: ${m.text()}`); });
    await fn(ctx, page);
  } finally {
    await ctx.close();
  }
}

const wait = (page, ms) => page.waitForTimeout(ms);
const key = async (page, k, ms = 200) => { await page.keyboard.press(k); await wait(page, ms); };

async function toApproved(page) {
  await key(page, "4", 400);
  const qCount = await page.locator(SELECTORS.questionInput).count();
  if (qCount === 0) {
    throw new Error("expected lot-size question input on tab 4");
  }
  await page.fill(`${SELECTORS.questionInput} >> nth=0`, LOT_SIZE_ANSWER);
  await page.click(`${SELECTORS.questionSubmit} >> nth=0`);
  await wait(page, 900);
  await key(page, "1", 600);
  await page.click(SELECTORS.acceptFlaggedBtn);
  await wait(page, 500);
  const shared = await page.$(SELECTORS.dialogReasonShared);
  if (shared) await shared.fill("Matches shop standard; first article will confirm");
  for (const rowInput of await page.$$(SELECTORS.dialogReasonRows)) {
    await rowInput.fill("Checked against the print");
  }
  if (await page.locator(SELECTORS.dialogCheckbox).count()) {
    await page.check(SELECTORS.dialogCheckbox);
  }
  await page.click(SELECTORS.dialogPrimary);
  await wait(page, 900);
}

async function shots(scheme) {
  const p = scheme === "dark" ? "dark-" : "light-";
  const written = [];
  await withContext(scheme, 2, async (_ctx, page) => {
    const shot = async (name, ms = 350) => {
      await wait(page, ms);
      const target = `${out}/${p}${name}.png`;
      await page.screenshot({ path: target });
      written.push(target);
      console.log("shot", p + name);
    };
    try {
      await page.goto(`${base}/#/`);
      await page.waitForSelector(SELECTORS.partCard);
      await page.mouse.move(2, 2);
      await shot("parts", 2200);
      await page.goto(`${base}/#/drafts/d-ot1001`);
      await page.waitForSelector(SELECTORS.viewerCanvas);
      await wait(page, 3500);
      await page.mouse.move(2, 2);
      await shot("review", 400);
      await key(page, "j");
      await shot("review-flagged", 1400);
      await key(page, "s");
      await shot("review-setup1", 1500);
      await key(page, "Escape", 900);
      await key(page, "3");
      await page.waitForSelector(SELECTORS.drawingSvg);
      await wait(page, 3600);
      const blCount = await page.locator(SELECTORS.balloonRow).count();
      if (blCount < 1) throw new Error("expected balloon rows on drawing tab");
      await page.click(`${SELECTORS.balloonRow} >> nth=${Math.min(4, blCount - 1)}`);
      await page.mouse.move(2, 2);
      await shot("drawing", 700);
      await key(page, "1", 500);
      await toApproved(page);
      await shot("approved", 400);
      await page.click(SELECTORS.releaseBtn);
      await shot("release-confirm", 500);
      await page.click(SELECTORS.dialogPrimary);
      await shot("release-progress", 1500);
      await wait(page, 4200);
      await page.mouse.move(2, 2);
      await shot("released", 800);
    } catch (e) {
      const msg = e instanceof Error ? (e.stack || e.message) : String(e);
      errors.push(`${scheme} shots: ${msg.split("\n")[0]}`);
      for (const f of written) rmSync(f, { force: true });
    }
  });
}

async function gif() {
  const dir = `${out}/frames`;
  rmSync(dir, { recursive: true, force: true });
  mkdirSync(dir, { recursive: true });
  const marks = [];
  const t0Ms = Date.now();
  const mark = (m) => {
    marks.push([m, Date.now() - t0Ms]);
    console.log("mark", m);
  };
  await withContext("light", 1, async (ctx, page) => {
    try {
      await page.goto(`${base}/#/`);
      await page.waitForSelector(SELECTORS.partCard);
      await wait(page, 1500);
      const cdp = await ctx.newCDPSession(page);
      const frames = [];
      const pendingAcks = new Set();
      let firstCdpTs = null;
      cdp.on("Page.screencastFrame", (f) => {
        const ts = typeof f.metadata?.timestamp === "number" ? f.metadata.timestamp : Date.now() / 1000;
        if (firstCdpTs === null) firstCdpTs = ts;
        if (frames.length < MAX_GIF_FRAMES) {
          frames.push({ tMs: Math.round((ts - firstCdpTs) * 1000), data: f.data });
        } else if (frames.length === MAX_GIF_FRAMES) {
          console.warn(`gif: hit MAX_GIF_FRAMES (${MAX_GIF_FRAMES}); dropping extra frames`);
        }
        const ack = cdp.send("Page.screencastFrameAck", { sessionId: f.sessionId }).catch((err) => {
          errors.push(`gif screencastFrameAck: ${err instanceof Error ? err.message : String(err)}`);
        });
        pendingAcks.add(ack);
        ack.finally(() => pendingAcks.delete(ack));
      });
      await cdp.send("Page.startScreencast", { format: "png", maxWidth: W, maxHeight: H, everyNthFrame: 1 });
      mark("start");
      await wait(page, 900);
      await page.hover(SELECTORS.partCardOt1001);
      await wait(page, 500);
      mark("open");
      await page.click(SELECTORS.partCardOt1001);
      await page.waitForSelector(SELECTORS.viewerCanvas);
      await wait(page, 2200);
      mark("setups");
      await key(page, "s", 1100);
      await key(page, "ArrowRight", 1100);
      await key(page, "ArrowRight", 1100);
      await key(page, "Escape", 600);
      mark("flagged");
      await key(page, "j", 1600);
      mark("approve");
      await toApproved(page);
      mark("release");
      await page.click(SELECTORS.releaseBtn);
      await wait(page, 600);
      await page.click(SELECTORS.dialogPrimary);
      await wait(page, 5600);
      mark("end");
      await wait(page, 300);
      await cdp.send("Page.stopScreencast");
      await Promise.allSettled(pendingAcks);
      if (frames.length === 0) {
        throw new Error("screencast captured 0 frames");
      }
      frames.forEach((f, i) => writeFileSync(`${dir}/f${String(i).padStart(4, "0")}.png`, Buffer.from(f.data, "base64")));
      writeFileSync(`${dir}/frames.json`, JSON.stringify({
        times_ms: frames.map((f) => f.tMs),
        marks_ms: marks,
        times: frames.map((f) => f.tMs / 1000),
        marks,
      }, null, 1));
      console.log("frames", frames.length);
    } catch (e) {
      const msg = e instanceof Error ? (e.stack || e.message) : String(e);
      errors.push(`gif: ${msg.split("\n")[0]}`);
      rmSync(dir, { recursive: true, force: true });
    }
  });
}

try {
  if (mode === "all" || mode === "shots") { await shots("light"); await shots("dark"); }
  if (mode === "all" || mode === "gif") await gif();
} finally {
  await browser.close();
}

console.log("ERRORS", JSON.stringify(errors));
if (errors.length > 0) {
  writeFileSync(`${out}/FAILED`, JSON.stringify({ errors, timestamp: new Date().toISOString() }, null, 2));
  process.exitCode = 1;
}
