// npm run a11y: build the mock app, serve it, run the contrast audit (a11y/contrast.spec.ts) in
// both themes, print findings per screen, exit non-zero on any finding.
//   A11Y_PORT (default 8894), A11Y_SKIP_BUILD=1 to reuse dist-a11y/ (or A11Y_DIST=<dir>, a build to audit),
//   A11Y_SHOTS=<dir> for dark screenshots.
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { findFreePort, parsePositiveInt } from "../scripts/pw-shared.mjs";

const web = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const out = process.env.A11Y_DIST ? resolve(web, process.env.A11Y_DIST) : join(web, "dist-a11y");
if (out !== web && !out.startsWith(web + sep)) {
  throw new Error(`Refusing A11Y_DIST outside web root (${web}): ${out}`);
}
const requestedPort = parsePositiveInt(process.env.A11Y_PORT ?? "8894", "A11Y_PORT", 1024, 65535);
const port = await findFreePort(requestedPort, "127.0.0.1");
const manifestPath = join(out, ".a11y-manifest.json");

process.env.VITE_MOCK = "1";
if (process.env.A11Y_SKIP_BUILD !== "1") {
  const { build } = await import("vite");
  await build({ root: web, logLevel: "warn", build: { outDir: out, emptyOutDir: true } });
  writeFileSync(manifestPath, JSON.stringify({ viteMock: "1", builtAt: new Date().toISOString() }, null, 2));
  console.log(`built the mock app in ${out}`);
} else {
  if (!existsSync(join(out, "index.html"))) {
    throw new Error(`A11Y_SKIP_BUILD=1 set, but ${join(out, "index.html")} is missing`);
  }
  const mf = existsSync(manifestPath) ? JSON.parse(readFileSync(manifestPath, "utf8")) : null;
  if (mf?.viteMock !== "1") {
    throw new Error(`A11Y_SKIP_BUILD=1 set, but ${manifestPath} does not verify a VITE_MOCK=1 build`);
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

const artifactDir = join(web, "test-results", "a11y");
const results = join(web, "test-results", `a11y-results-${process.pid}.jsonl`);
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
    const timer = setTimeout(() => finish(new Error(`a11y static server timed out after 30s. stderr:\n${stderrBuf}`)), 30_000);
    const onData = (b) => { if (String(b).includes("serving")) finish(null); };
    const onExit = (c) => finish(new Error(`server exited (${c}). stderr:\n${stderrBuf}`));
    server.stdout.on("data", onData);
    server.on("exit", onExit);
  });

  rmSync(artifactDir, { recursive: true, force: true });
  mkdirSync(dirname(results), { recursive: true });
  rmSync(results, { force: true });
  const cli = join(web, "node_modules", "@playwright", "test", "cli.js");
  code = await new Promise((ok) => {
    const p = spawn(process.execPath, [cli, "test", "-c", join(web, "a11y", "playwright.config.ts"), ...process.argv.slice(2)], {
      stdio: "inherit",
      env: { ...process.env, A11Y_BASE: `http://127.0.0.1:${port}`, A11Y_RESULTS: results },
    });
    p.on("error", () => ok(1));
    p.on("exit", (c) => ok(c ?? 1));
  });
} finally {
  await stopServer();
}

// findings per screen and theme: axe = text contrast (axe-core), own = non-text and skipped text
const rows = [];
let malformedRows = 0;
if (existsSync(results)) {
  for (const rawLine of readFileSync(results, "utf8").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    try {
      const r = JSON.parse(line);
      rows.push({
        screen: String(r?.screen ?? "(unknown)"),
        theme: String(r?.theme ?? "(unknown)"),
        axe: Number(r?.axe) || 0,
        own: Number(r?.own) || 0,
      });
    } catch {
      malformedRows += 1;
      console.warn(`warning: malformed JSONL row in ${results}: ${line.slice(0, 120)}`);
    }
  }
}

const by = new Map();
const themes = new Set(["light", "dark"]);
for (const r of rows) {
  themes.add(r.theme);
  if (!by.has(r.screen)) by.set(r.screen, new Map());
  const perTheme = by.get(r.screen);
  const existing = perTheme.get(r.theme);
  if (existing) {
    perTheme.set(r.theme, { axe: existing.axe + r.axe, own: existing.own + r.own });
  } else {
    perTheme.set(r.theme, { axe: r.axe, own: r.own });
  }
}
const themeList = [...themes];
const cell = (r) => (r ? `${r.axe} + ${r.own}` : "-");
const w = [...by.keys()].reduce((mx, k) => Math.max(mx, k.length), 6);
console.log("");
console.log("Contrast findings per screen (axe text contrast + own non-text checks)");
console.log(`| ${"screen".padEnd(w)} | ${themeList.map((t) => t.padEnd(7)).join(" | ")} |`);
console.log(`|${"-".repeat(w + 2)}|${themeList.map(() => "---------").join("|")}|`);
for (const [k, v] of by) {
  console.log(`| ${k.padEnd(w)} | ${themeList.map((t) => cell(v.get(t)).padEnd(7)).join(" | ")} |`);
}
const total = rows.reduce((s, r) => s + r.axe + r.own, 0);
console.log(`${total} finding(s) on ${rows.length} screen x theme run(s)${malformedRows ? `; ${malformedRows} malformed row(s)` : ""}`);
process.exitCode = code || (total || malformedRows ? 1 : 0);
