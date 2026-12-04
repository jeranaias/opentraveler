// Regression guard: bans UTF-8 mojibake sequences (double-encoded punctuation/symbols
// or U+FFFD replacement chars) across web/src/** and web/index.html. Run: npm test.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { extname, join } from "node:path";
import { fileURLToPath } from "node:url";

const WEB_DIR = fileURLToPath(new URL("..", import.meta.url));
const SRC_DIR = join(WEB_DIR, "src");
const EXTENSIONS = new Set([".ts", ".tsx", ".css", ".html"]);

// Common double-encoded UTF-8 sequences (Windows-1252 / Latin-1 decoded UTF-8) + U+FFFD:
// e.g. "\u00e2\u20ac..." (em-dash, ellipsis, quotes), "\u00c2\u00b1" (+/-), "\u00c2\u00b7" (middle dot),
// "\u00c3\u0097" (multiply), "\u00c3\u0098" (diameter), "\ufffd" (replacement character).
const MOJIBAKE_RE = /\u00e2\u20ac|\u00c2[\u00a0-\u00bf]|\u00c3[\u0080-\u00bf]|\ufffd/g;

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    const st = statSync(full);
    if (st.isDirectory()) walk(full, out);
    else if (EXTENSIONS.has(extname(name))) out.push(full);
  }
  return out;
}

test("no UTF-8 mojibake or replacement characters exist in web/src/** or web/index.html", () => {
  const files = [...walk(SRC_DIR), join(WEB_DIR, "index.html")];
  const hits: string[] = [];
  for (const file of files) {
    const lines = readFileSync(file, "utf-8").split(/\r?\n/);
    for (let i = 0; i < lines.length; i++) {
      const m = lines[i].match(MOJIBAKE_RE);
      if (m) hits.push(`${file.slice(WEB_DIR.length + 1)}:${i + 1} (${m.map((s) => JSON.stringify(s)).join(", ")})`);
    }
  }
  assert.deepEqual(hits, [], `Mojibake sequences found:\n${hits.join("\n")}`);
});

test("no literal \\uXXXX escapes appear in TSX JSX text or HTML attributes", () => {
  const files = walk(SRC_DIR).filter((f) => f.endsWith(".tsx"));
  const hits: string[] = [];
  const JSX_ESC = />[^<{\n]*\\u[0-9a-fA-F]{4}|placeholder="[^"]*\\u[0-9a-fA-F]{4}/;
  for (const file of files) {
    const lines = readFileSync(file, "utf-8").split(/\r?\n/);
    for (let i = 0; i < lines.length; i++) {
      if (JSX_ESC.test(lines[i])) hits.push(`${file.slice(WEB_DIR.length + 1)}:${i + 1}: ${lines[i].trim()}`);
    }
  }
  assert.deepEqual(hits, [], `Literal \\uXXXX in JSX text found:\n${hits.join("\n")}`);
});
