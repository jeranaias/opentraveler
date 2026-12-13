// npm run perf: build the mock app with 1,000 synthetic parts, serve it, run the Playwright
// budgets in perf/perf.spec.ts, print the table, exit non-zero on a miss.
//   PERF_PORT (default 8893), PERF_PARTS (default 1000), PERF_SKIP_BUILD=1 to reuse dist-perf/.
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  DEFAULT_PERF_CALIBRATED_GL,
  findFreePort,
  parsePositiveInt,
  resolveGlBackend,
} from "../scripts/pw-shared.mjs";

const web = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const out = join(web, "dist-perf");
const artifactsDir = join(web, "perf", ".artifacts");
const requestedPort = parsePositiveInt(process.env.PERF_PORT ?? "8893", "PERF_PORT", 1024, 65535);
const port = await findFreePort(requestedPort, "127.0.0.1");
const parts = parsePositiveInt(process.env.PERF_PARTS ?? "1000", "PERF_PARTS", 1, 100_000);
const glBackend = resolveGlBackend(process.env.PERF_GL, DEFAULT_PERF_CALIBRATED_GL);
const manifestPath = join(out, ".perf-manifest.json");

if (glBackend !== DEFAULT_PERF_CALIBRATED_GL) {
  console.warn(
    `warning: running perf with GL backend "${glBackend}" (budgets were calibrated on "${DEFAULT_PERF_CALIBRATED_GL}")`,
  );
}

process.env.VITE_MOCK = "1";
process.env.VITE_MOCK_PARTS = String(parts);

if (process.env.PERF_SKIP_BUILD !== "1") {
  const { build } = await import("vite");
  await build({ root: web, logLevel: "warn", build: { outDir: out, emptyOutDir: true } });
  writeFileSync(
    manifestPath,
    JSON.stringify({ parts, viteMock: "1", builtAt: new Date().toISOString() }, null, 2),
  );
  console.log(`built the mock app with ${parts} synthetic parts in ${out}`);
} else {
  if (!existsSync(join(out, "index.html"))) {
    throw new Error(`PERF_SKIP_BUILD=1 set, but ${join(out, "index.html")} is missing`);
  }
  const mf = existsSync(manifestPath) ? JSON.parse(readFileSync(manifestPath, "utf8")) : null;
  if (!mf || mf.viteMock !== "1" || Number(mf.parts) !== parts) {
    throw new Error(
      `PERF_SKIP_BUILD=1 set, but ${manifestPath} does not match expected parts=${parts} (found ${JSON.stringify(mf)})`,
    );
  }
}

const server = spawn(process.execPath, [join(web, "scripts", "serve-dist.mjs"), out, String(port), "127.0.0.1"], {
  stdio: ["ignore", "pipe", "pipe"],
});

let serverKilled = false;
const stopServer = async () => {
  if (serverKilled || server.exitCode !== null) return;
  serverKilled = true;
  await new Promise((done) => {
    const t = setTimeout(() => {
      try { server.kill("SIGKILL"); } catch { /* ignore */ }
      done();
    }, 3000);
    server.once("exit", () => { clearTimeout(t); done(); });
    try { server.kill("SIGTERM"); } catch { clearTimeout(t); done(); }
  });
};

const results = join(web, "test-results", `perf-results-${process.pid}.jsonl`);
let code = 1;

try {
  let stderrBuf = "";
  server.stderr.on("data", (chunk) => {
    stderrBuf += String(chunk);
    if (stderrBuf.length > 8192) stderrBuf = stderrBuf.slice(-8192);
  });

  await new Promise((ok, fail) => {
    let settled = false;
    const finish = (err) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      server.stdout.off("data", onData);
      server.off("exit", onExit);
      if (err) fail(err);
      else ok();
    };
    const timer = setTimeout(() => finish(new Error(`perf static server timed out after 30s. stderr:\n${stderrBuf}`)), 30_000);
    const onData = (b) => { if (String(b).includes("serving")) finish(null); };
    const onExit = (c) => finish(new Error(`server exited (${c}). stderr:\n${stderrBuf}`));
    server.stdout.on("data", onData);
    server.on("exit", onExit);
  });

  rmSync(artifactsDir, { recursive: true, force: true });
  mkdirSync(dirname(results), { recursive: true });
  rmSync(results, { force: true });
  const cli = join(web, "node_modules", "@playwright", "test", "cli.js");
  code = await new Promise((ok) => {
    const p = spawn(process.execPath, [cli, "test", "-c", join(web, "perf", "playwright.config.ts"), ...process.argv.slice(2)], {
      stdio: "inherit",
      env: {
        ...process.env,
        PERF_BASE: `http://127.0.0.1:${port}`,
        PERF_PARTS: String(parts),
        PERF_GL: glBackend,
        PERF_RESULTS: results,
      },
    });
    p.on("error", () => ok(1));
    p.on("exit", (c) => ok(c ?? 1));
  });
} finally {
  await stopServer();
}

// the table
const rows = [];
let malformedRows = 0;
if (existsSync(results)) {
  for (const rawLine of readFileSync(results, "utf8").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    try {
      const r = JSON.parse(line);
      rows.push({
        metric: String(r?.metric ?? "(unknown)"),
        value: String(r?.value ?? ""),
        budget: String(r?.budget ?? ""),
        ok: Boolean(r?.ok),
      });
    } catch {
      malformedRows += 1;
      console.warn(`warning: malformed JSONL row in ${results}: ${line.slice(0, 120)}`);
    }
  }
}

const maxLen = (m, sel) => rows.reduce((mx, r) => Math.max(mx, String(sel(r) ?? "").length), m);
const w = [maxLen(6, (r) => r.metric), maxLen(5, (r) => r.value), maxLen(6, (r) => r.budget)];
const line = (a, b, c, d) => `| ${String(a).padEnd(w[0])} | ${String(b).padStart(w[1])} | ${String(c).padEnd(w[2])} | ${String(d).padEnd(4)} |`;
console.log("");
console.log(`Performance: ${parts} synthetic parts, GL=${glBackend}, CPU throttling 1x, shared machine (numbers vary run to run)`);
console.log(line("metric", "value", "budget", "ok"));
console.log(`|${"-".repeat(w[0] + 2)}|${"-".repeat(w[1] + 2)}|${"-".repeat(w[2] + 2)}|------|`);
for (const r of rows) console.log(line(r.metric, r.value, r.budget, r.ok ? "yes" : "MISS"));
const missed = rows.filter((r) => !r.ok).length;
if (missed) console.log(`${missed} budget(s) missed`);
if (malformedRows) console.warn(`${malformedRows} malformed JSONL row(s) skipped`);
process.exitCode = code || (missed || malformedRows ? 1 : 0);
