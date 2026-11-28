// README screenshots (docs/media/ui-*.png) and demo-GIF frames from the review UI
// mock build (web/, served by web/scripts/jwinserve.sh on :5180).
// Run with Playwright installed (e.g. on the build server):
//   node ui-shots.mjs http://<host>:5180 out shots   -> out/{light,dark}-*.png at 2x
//   node ui-shots.mjs http://<host>:5180 out gif     -> out/frames/f*.png + frames.json (screencast timestamps, step marks)
// GIF: build an ffconcat list from frames.json (per-frame durations, sped up per step so
// the whole flow is under 15 s), then ffmpeg fps=12, scale=1100, palettegen/paletteuse.
import { chromium } from "playwright";
import { mkdirSync, writeFileSync } from "node:fs";

const base = process.argv[2] ?? "http://127.0.0.1:5180";
const out = process.argv[3] ?? "out";
const mode = process.argv[4] ?? "all";
mkdirSync(out, { recursive: true });
const browser = await chromium.launch({ args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"] });
const errors = [];
const W = 1440, H = 900;

async function ctxFor(scheme, dsf) {
  const ctx = await browser.newContext({ viewport: { width: W, height: H }, colorScheme: scheme, deviceScaleFactor: dsf, reducedMotion: "no-preference" });
  const page = await ctx.newPage();
  page.on("pageerror", (e) => errors.push(`${scheme} pageerror: ${e.message}`));
  page.on("console", (m) => { if (m.type() === "error") errors.push(`${scheme} console: ${m.text()}`); });
  return { ctx, page };
}
const wait = (page, ms) => page.waitForTimeout(ms);
const key = async (page, k, ms = 200) => { await page.keyboard.press(k); await wait(page, ms); };

async function toApproved(page) {
  await key(page, "4", 400);
  if (await page.locator(".q input").count()) {
    await page.fill(".q input >> nth=0", "40");
    await page.click(".q button.primary >> nth=0");
    await wait(page, 900);
  }
  await key(page, "1", 600);
  await page.click("text=Accept flagged…");
  await wait(page, 500);
  await page.check(".dialog input[type=checkbox]");
  await page.click(".dialog footer button.primary");
  await wait(page, 900);
}

async function shots(scheme) {
  const { ctx, page } = await ctxFor(scheme, 2);
  const p = scheme === "dark" ? "dark-" : "light-";
  const shot = async (name, ms = 350) => { await wait(page, ms); await page.screenshot({ path: `${out}/${p}${name}.png` }); console.log("shot", p + name); };
  try {
    await page.goto(`${base}/#/`);
    await page.waitForSelector("a.pcard");
    await page.mouse.move(2, 2);
    await shot("parts", 2200);
    await page.goto(`${base}/#/drafts/d-ot1001`);
    await page.waitForSelector(".viewer-canvas canvas");
    await wait(page, 3500);
    await page.mouse.move(2, 2);
    await shot("review", 400);
    await key(page, "j");
    await shot("review-flagged", 1400);
    await key(page, "s");
    await shot("review-setup1", 1500);
    await key(page, "Escape", 900);
    await key(page, "3");
    await page.waitForSelector(".drawing .sheet svg");
    await wait(page, 3600);
    await page.click(".bl-row >> nth=4");
    await page.mouse.move(2, 2);
    await shot("drawing", 700);
    await key(page, "1", 500);
    await toApproved(page);
    await shot("approved", 400);
    await page.click("text=Release…");
    await shot("release-confirm", 500);
    await page.click(".dialog footer button.primary");
    await shot("release-progress", 1500);
    await wait(page, 4200);
    await page.mouse.move(2, 2);
    await shot("released", 800);
  } catch (e) { errors.push(`${scheme} shots: ${e.message.split("\n")[0]}`); }
  await ctx.close();
}

async function gif() {
  const { ctx, page } = await ctxFor("light", 1);
  const dir = `${out}/frames`;
  mkdirSync(dir, { recursive: true });
  const marks = [];
  const mark = (m) => { marks.push([m, Date.now()]); console.log("mark", m); };
  try {
    await page.goto(`${base}/#/`);
    await page.waitForSelector("a.pcard");
    await wait(page, 1500);
    const cdp = await ctx.newCDPSession(page);
    const frames = [];
    cdp.on("Page.screencastFrame", async (f) => {
      frames.push({ t: f.metadata.timestamp, data: f.data });
      try { await cdp.send("Page.screencastFrameAck", { sessionId: f.sessionId }); } catch {}
    });
    await cdp.send("Page.startScreencast", { format: "png", maxWidth: W, maxHeight: H, everyNthFrame: 1 });
    mark("start");
    await wait(page, 900);
    await page.hover('a.pcard:has-text("OT-1001")');
    await wait(page, 500);
    mark("open");
    await page.click('a.pcard:has-text("OT-1001")');
    await page.waitForSelector(".viewer-canvas canvas");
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
    await page.click("text=Release…");
    await wait(page, 600);
    await page.click(".dialog footer button.primary");
    await wait(page, 5600);
    mark("end");
    await wait(page, 300);
    await cdp.send("Page.stopScreencast");
    frames.forEach((f, i) => writeFileSync(`${dir}/f${String(i).padStart(4, "0")}.png`, Buffer.from(f.data, "base64")));
    writeFileSync(`${dir}/frames.json`, JSON.stringify({ times: frames.map((f) => f.t), marks }, null, 1));
    console.log("frames", frames.length);
  } catch (e) { errors.push(`gif: ${e.message.split("\n")[0]}`); }
  await ctx.close();
}

if (mode === "all" || mode === "shots") { await shots("light"); await shots("dark"); }
if (mode === "all" || mode === "gif") await gif();
console.log("ERRORS", JSON.stringify(errors));
await browser.close();
