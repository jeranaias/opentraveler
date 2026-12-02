// npm run perf: build the mock app with 1,000 synthetic parts, serve it, run the Playwright
// budgets in perf/perf.spec.ts, print the table, exit non-zero on a miss.
//   PERF_PORT (default 8893), PERF_PARTS (default 1000), PERF_SKIP_BUILD=1 to reuse dist-perf/.
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, rmSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const web = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const out = join(web, "dist-perf");
const port = Number(process.env.PERF_PORT ?? 8893);
const parts = Number(process.env.PERF_PARTS ?? 1000);

if (process.env.PERF_SKIP_BUILD !== "1") {
  process.env.VITE_MOCK = "1";
  process.env.VITE_MOCK_PARTS = String(parts);
  const { build } = await import("vite");
  await build({ root: web, logLevel: "warn", build: { outDir: out, emptyOutDir: true } });
  console.log(`built the mock app with ${parts} synthetic parts in ${out}`);
}

const server = spawn(process.execPath, [join(web, "scripts", "serve-dist.mjs"), out, String(port), "127.0.0.1"], { stdio: ["ignore", "pipe", "inherit"] });
await new Promise((ok, fail) => {
  server.stdout.on("data", (b) => { if (String(b).includes("serving")) ok(); });
  server.on("exit", (c) => fail(new Error(`server exited (${c})`)));
});

const results = join(web, "test-results", "perf-results.jsonl");
mkdirSync(dirname(results), { recursive: true });
rmSync(results, { force: true });
const cli = join(web, "node_modules", "@playwright", "test", "cli.js");
const code = await new Promise((ok) => {
  const p = spawn(process.execPath, [cli, "test", "-c", join(web, "perf", "playwright.config.ts"), ...process.argv.slice(2)], {
    stdio: "inherit", env: { ...process.env, PERF_BASE: `http://127.0.0.1:${port}`, PERF_PARTS: String(parts), PERF_RESULTS: results },
  });
  p.on("exit", (c) => ok(c ?? 1));
});
server.kill();

// the table
const rows = existsSync(results) ? readFileSync(results, "utf8").trim().split(/\r?\n/).filter(Boolean).map((l) => JSON.parse(l)) : [];
const w = [6, 5, 6].map((m, i) => Math.max(m, ...rows.map((r) => [r.metric, r.value, r.budget][i].length)));
const line = (a, b, c, d) => `| ${a.padEnd(w[0])} | ${b.padStart(w[1])} | ${c.padEnd(w[2])} | ${d.padEnd(4)} |`;
console.log("");
console.log(`Performance: ${parts} synthetic parts, CPU throttling 1x, shared machine (numbers vary run to run)`);
console.log(line("metric", "value", "budget", "ok"));
console.log(`|${"-".repeat(w[0] + 2)}|${"-".repeat(w[1] + 2)}|${"-".repeat(w[2] + 2)}|------|`);
for (const r of rows) console.log(line(r.metric, r.value, r.budget, r.ok ? "yes" : "MISS"));
const missed = rows.filter((r) => !r.ok).length;
if (missed) console.log(`${missed} budget(s) missed`);
process.exit(code || (missed ? 1 : 0));
