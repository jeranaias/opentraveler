// npm run a11y: build the mock app, serve it, run the contrast audit (a11y/contrast.spec.ts) in
// both themes, print findings per screen, exit non-zero on any finding.
//   A11Y_PORT (default 8894), A11Y_SKIP_BUILD=1 to reuse dist-a11y/ (or A11Y_DIST=<dir>, a build to audit),
//   A11Y_SHOTS=<dir> for dark screenshots.
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, rmSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const web = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const out = process.env.A11Y_DIST ? resolve(process.env.A11Y_DIST) : join(web, "dist-a11y");
const port = Number(process.env.A11Y_PORT ?? 8894);

if (process.env.A11Y_SKIP_BUILD !== "1") {
  process.env.VITE_MOCK = "1";
  const { build } = await import("vite");
  await build({ root: web, logLevel: "warn", build: { outDir: out, emptyOutDir: true } });
  console.log(`built the mock app in ${out}`);
}

const server = spawn(process.execPath, [join(web, "scripts", "serve-dist.mjs"), out, String(port), "127.0.0.1"], { stdio: ["ignore", "pipe", "inherit"] });
await new Promise((ok, fail) => {
  server.stdout.on("data", (b) => { if (String(b).includes("serving")) ok(); });
  server.on("exit", (c) => fail(new Error(`server exited (${c})`)));
});

const results = join(web, "test-results", "a11y-results.jsonl");
mkdirSync(dirname(results), { recursive: true });
rmSync(results, { force: true });
const cli = join(web, "node_modules", "@playwright", "test", "cli.js");
const code = await new Promise((ok) => {
  const p = spawn(process.execPath, [cli, "test", "-c", join(web, "a11y", "playwright.config.ts"), ...process.argv.slice(2)], {
    stdio: "inherit", env: { ...process.env, A11Y_BASE: `http://127.0.0.1:${port}`, A11Y_RESULTS: results },
  });
  p.on("exit", (c) => ok(c ?? 1));
});
server.kill();

// findings per screen and theme: axe = text contrast (axe-core), own = non-text and skipped text
const rows = existsSync(results) ? readFileSync(results, "utf8").trim().split(/\r?\n/).filter(Boolean).map((l) => JSON.parse(l)) : [];
const by = new Map();
for (const r of rows) {
  const k = r.screen;
  if (!by.has(k)) by.set(k, {});
  by.get(k)[r.theme] = r;
}
const cell = (r) => (r ? `${r.axe} + ${r.own}` : "-");
const w = Math.max(6, ...[...by.keys()].map((k) => k.length));
console.log("");
console.log("Contrast findings per screen (axe text contrast + own non-text checks)");
console.log(`| ${"screen".padEnd(w)} | light   | dark    |`);
console.log(`|${"-".repeat(w + 2)}|---------|---------|`);
for (const [k, v] of by) console.log(`| ${k.padEnd(w)} | ${cell(v.light).padEnd(7)} | ${cell(v.dark).padEnd(7)} |`);
const total = rows.reduce((s, r) => s + r.axe + r.own, 0);
console.log(`${total} finding(s) on ${rows.length} screen x theme run(s)`);
process.exit(code || (total ? 1 : 0));
