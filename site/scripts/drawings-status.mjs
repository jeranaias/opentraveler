// Write docs/status/drawings.json from the newest drawing review (docs/reviews/round-N.md).
// The site shows a sheet only when it is listed under "passed" here: 0 critical,
// 0 major and at most 2 minor findings. Every other part shows "drawing in progress".
//   node site/scripts/drawings-status.mjs           (from the repo root or site/)
// A passed sheet needs its SVG at docs/samples/drawing_hero_<sheet>.svg or
// examples/hero/out/<sheet>/drawing.svg; the site copies it from there.
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const repo = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const dir = join(repo, 'docs', 'reviews');
const out = join(repo, 'docs', 'status', 'drawings.json');

function writeJsonAtomic(target, data) {
  mkdirSync(dirname(target), { recursive: true });
  const tmp = `${target}.tmp-${process.pid}`;
  writeFileSync(tmp, JSON.stringify(data, null, 2) + '\n');
  renameSync(tmp, target);
}

const rounds = existsSync(dir)
  ? readdirSync(dir, { withFileTypes: true })
      .filter((e) => e.isFile())
      .map((e) => [e.name, Number(/^round-(\d+)\.md$/.exec(e.name)?.[1])])
      .filter(([, n]) => Number.isFinite(n) && n > 0)
      .sort((a, b) => b[1] - a[1])
  : [];

if (!rounds.length) {
  console.warn('drawings-status: no docs/reviews/round-N.md found; clearing published drawings');
  writeJsonAtomic(out, {
    hold: false,
    source: null,
    round: null,
    commit: null,
    date: null,
    generated_at: new Date().toISOString(),
    rule: '0 critical, 0 major and at most 2 minor findings per sheet',
    checked: 0,
    passed: [],
    sheets: [],
  });
  process.exit(0);
}

// a hold set by hand (no sheet published until a new passing list) is kept unless --force
if (existsSync(out) && !process.argv.includes('--force')) {
  try {
    const existing = JSON.parse(readFileSync(out, 'utf8'));
    if (existing?.hold) {
      console.log('drawings-status: docs/status/drawings.json is on hold; not overwritten (use --force)');
      process.exit(0);
    }
  } catch (err) {
    console.warn(`drawings-status: ignoring corrupt ${out} (${err instanceof Error ? err.message : String(err)})`);
  }
}

const [file, round] = rounds[0];
const rel = `docs/reviews/${file}`;
const md = readFileSync(join(dir, file), 'utf8').replace(/\r\n/g, '\n');

// Support both:
//   | sheet | PART-NO | C / M / m | visual | **PASS|FAIL** |
//   | sheet (PART-NO) | ... | C/M/m | PASS/FAIL |
const SHEET_ID = '[A-Za-z0-9][A-Za-z0-9_-]*';
const PART_NO = '[A-Z][A-Z0-9-]*\\d+';
const RE_5COL = new RegExp(
  `^\\|\\s*(${SHEET_ID})\\s*\\|\\s*(${PART_NO})\\s*\\|\\s*(\\d+)\\s*\\/\\s*(\\d+)\\s*\\/\\s*(\\d+)\\s*\\|\\s*([^|]*)\\|\\s*\\**(PASS|FAIL)\\**\\b[^|]*\\|?\\s*$`,
);
const RE_PAREN = new RegExp(
  `^\\|\\s*(${SHEET_ID})\\s*\\((${PART_NO})\\)[^|]*\\|(?:[^|]*\\|)?\\s*(\\d+)\\s*\\/\\s*(\\d+)\\s*\\/\\s*(\\d+)\\b[^|]*\\|\\s*([^|]*)\\|\\s*\\**(PASS|FAIL)\\**\\b[^|]*\\|?\\s*$`,
);

const sheets = [];
for (const line of md.split('\n')) {
  const m = RE_5COL.exec(line) ?? RE_PAREN.exec(line);
  if (m) {
    sheets.push({
      sheet: m[1],
      part_number: m[2],
      critical: +m[3],
      major: +m[4],
      minor: +m[5],
      visual: m[6].trim(),
      verdict: m[7].toLowerCase(),
    });
  } else if (/^\|/.test(line) && !/^\|[\s-|:]+\|?\s*$/.test(line) && /\b(PASS|FAIL)\b/.test(line) && /\d+\s*\/\s*\d+\s*\/\s*\d+/.test(line)) {
    console.warn(`drawings-status: unparsed verdict row in ${rel}: ${line.trim()}`);
  }
}
if (!sheets.length) {
  console.error(`drawings-status: no verdict rows in ${rel}`);
  process.exit(1);
}

const gate = (s) => s.verdict === 'pass' && s.critical === 0 && s.major === 0 && s.minor <= 2;
const passed = [];
let missingSvg = false;
for (const s of sheets.filter(gate)) {
  const svg = [
    `docs/samples/checked/drawing_hero_${s.sheet}.svg`,
    `docs/samples/drawing_hero_${s.sheet}.svg`,
    `examples/hero/out/${s.sheet}/drawing.svg`,
  ].find((p) => existsSync(join(repo, p))) ?? null;
  if (!svg) {
    console.error(`drawings-status: ${s.sheet} (${s.part_number}) passed gate but no SVG found; excluding from passed`);
    missingSvg = true;
    continue;
  }
  passed.push({ sheet: s.sheet, part_number: s.part_number, svg });
}

let commit = null, date = null;
try {
  const gitOut = execFileSync('git', ['log', '-1', '--format=%h %cs', '--', rel], { cwd: repo }).toString().trim();
  if (gitOut) {
    const parts = gitOut.split(/\s+/);
    commit = parts[0] || null;
    date = parts[1] || null;
  }
} catch (err) {
  console.warn(`drawings-status: git log failed for ${rel} (${err instanceof Error ? err.message : String(err)})`);
}

const status = {
  source: rel,
  round,
  commit,
  date,
  generated_at: new Date().toISOString(),
  rule: '0 critical, 0 major and at most 2 minor findings per sheet',
  checked: sheets.length,
  passed,
  sheets,
};
writeJsonAtomic(out, status);
console.log(`drawings-status: round ${round}, ${passed.length} of ${sheets.length} sheets passed -> docs/status/drawings.json`);
if (missingSvg) process.exit(1);
