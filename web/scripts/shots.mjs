// Headless screenshots of the mock build, for review.
// Runs on the test machine from a scratch dir with playwright installed:
//   node shots.mjs http://127.0.0.1:5180 out/
import { chromium } from "playwright";

const base = process.argv[2] ?? "http://127.0.0.1:5180";
const out = process.argv[3] ?? "shots";
const draft = "d-ot1001";

const browser = await chromium.launch({ args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"] });
const errors = [];
const timings = [];

async function session(scheme, fn) {
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 900 }, colorScheme: scheme, deviceScaleFactor: 1 });
  const page = await ctx.newPage();
  page.on("pageerror", (e) => errors.push(`${scheme} pageerror: ${e.message}`));
  page.on("console", (m) => { if (m.type() === "error") errors.push(`${scheme} console: ${m.text()}`); });
  try { await fn(page); } catch (e) { errors.push(`${scheme} script: ${e.message.split("\n")[0]}`); }
  await ctx.close();
}

const mk = (page, prefix) => ({
  shot: async (name, wait = 350) => { await page.waitForTimeout(wait); await page.screenshot({ path: `${out}/${prefix}${name}.png` }); console.log("shot", prefix + name); },
  key: async (k) => { await page.keyboard.press(k); await page.waitForTimeout(200); },
});

await session("light", async (page) => {
  const { shot, key } = mk(page, "");
  await page.goto(`${base}/#/`);
  await shot("00-parts-skeleton", 80);
  await page.waitForSelector("a.pcard");
  await shot("01-parts", 1800);
  await page.hover("a.pcard >> nth=0");
  await shot("01b-parts-hover", 400);
  await page.click("text=Upload STEP…");
  await page.fill(".form label input >> nth=0", "BRK-30112");
  await shot("02-upload");
  await key("Escape");

  await page.goto(`${base}/#/drafts/${draft}`);
  await shot("03-loading-skeleton", 60);
  await page.waitForSelector(".viewer-canvas canvas");
  await shot("04-review-routing", 3200);
  await page.hover('tr[data-key="op:30"]');
  await shot("05-hover-op30", 500);
  await page.mouse.move(5, 5);
  let t0 = Date.now(); await key("j"); timings.push(["j->select", Date.now() - t0 - 200]);
  await shot("06-routing-flagged-selected", 1200);
  await key("c");
  await shot("06b-color-setups", 900);
  await key("c");
  await shot("06c-color-features", 900);
  await key("c");
  await key("2");
  await shot("07-inspection", 2500);
  await page.click("tr[data-key^=\"char:\"] >> nth=2");
  await shot("07b-inspection-selected", 900);
  await key("Enter");
  await shot("08-inspection-editing");
  await key("Escape");
  await key("3");
  await page.waitForSelector(".drawing .sheet svg");
  await shot("09a-drawing-drawin", 900);
  await page.waitForTimeout(3000);
  await page.click('.bl-row >> nth=4');
  await shot("09-drawing", 600);
  await page.hover('.bl-row >> nth=8');
  await shot("10-drawing-hover", 300);
  await key("4");
  await shot("11-questions");
  await key("5");
  await shot("12-history", 500);
  await key("?");
  await shot("13-shortcuts");
  await key("Escape");
  await key("1");
  await key("s");
  await shot("14-setup-1", 1400);
  await key("ArrowRight");
  await shot("14b-setup-flip-mid", 300);
  await key("ArrowRight");
  await shot("15-setup-3", 1400);
  await key("Escape");
  await page.waitForTimeout(800);
  await page.click("text=Section");
  await shot("16-section", 600);
  await page.click("text=Section");
  await page.click("text=Measure");
  const box = await page.locator(".viewer-canvas canvas").boundingBox();
  await page.mouse.click(box.x + box.width * 0.45, box.y + box.height * 0.48);
  await page.mouse.click(box.x + box.width * 0.58, box.y + box.height * 0.55);
  await shot("17-measure", 400);
  await page.click("text=Measure");
  await key("4");
  await page.fill(".q input", "40");
  await page.click(".q button.primary");
  await page.waitForTimeout(900);
  await key("1");
  await shot("18-after-lot-answer", 800);
  // the re-draft moved a value the engineer had edited: a merge to resolve
  if (await page.$(".flagcount.merge")) {
    await page.click(".flagcount.merge");
    await shot("18b-merge", 700);
    await page.click(".mergebox button:has-text('Keep yours') >> nth=0");
    await page.waitForTimeout(500);
  }
  // confirm one line as drafted: asks for a reason
  await key("j");
  await key("a");
  await page.click(".dialog .rchip >> nth=0");
  await shot("18c-confirm-line");
  await page.click(".dialog footer button.primary");
  await page.waitForTimeout(600);
  await page.click("text=Accept flagged…");
  const shared = await page.$(".dialog .acc > .reason input.reason-in");
  if (shared) await shared.fill("Matches shop standard; first article will confirm");
  await shot("19-accept-flagged-dialog");
  for (const row of await page.$$(".dialog .acc-row")) await (await row.$("input.reason-in")).fill("Checked against the print");
  await shot("19b-accept-flagged-ready");
  await page.click(".dialog footer button.primary");
  await shot("20-approved", 900);
  await page.click("text=Release…");
  await shot("21-release-confirm");
  await page.click(".dialog footer button.primary");
  await shot("22-release-progress", 1500);
  await page.waitForTimeout(3600);
  await shot("23-released", 600);
});

await session("dark", async (page) => {
  const { shot, key } = mk(page, "dark-");
  await page.goto(`${base}/#/`);
  await page.waitForSelector("a.pcard");
  await shot("01-parts", 1800);
  await page.goto(`${base}/#/drafts/${draft}`);
  await page.waitForSelector(".viewer-canvas canvas");
  await page.waitForTimeout(3000);
  await key("j");
  await shot("02-routing", 1200);
  await key("c");
  await shot("02b-setups", 900);
  await key("3");
  await page.waitForSelector(".drawing .sheet svg");
  await page.waitForTimeout(3400);
  await page.hover('.bl-row >> nth=6');
  await shot("03-drawing", 400);
  await key("2");
  await shot("04-inspection", 1500);
  await page.goto(`${base}/#/drafts/d-ot1004`);
  await page.waitForSelector(".viewer-canvas canvas");
  await shot("05-released-part", 3200);
  // signed in through the proxy as a reviewer without the approver role
  await page.goto(`${base}/?auth=reviewer#/drafts/${draft}`);
  await page.waitForSelector(".viewer-canvas canvas");
  await page.waitForTimeout(2000);
  await page.hover(".topbar .btn.primary");
  await shot("06-reviewer-role", 500);
});

console.log("TIMINGS", JSON.stringify(timings));
console.log("ERRORS", JSON.stringify(errors));
await browser.close();
