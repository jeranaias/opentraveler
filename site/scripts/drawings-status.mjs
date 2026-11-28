// Write docs/status/drawings.json from the newest drawing review (docs/reviews/round-N.md).
// The site shows a sheet only when it is listed under "passed" here: 0 critical,
// 0 major and at most 2 minor findings. Every other part shows "drawing in progress".
//   node site/scripts/drawings-status.mjs           (from the repo root or site/)
// A passed sheet needs its SVG at docs/samples/drawing_hero_<sheet>.svg or
// examples/hero/out/<sheet>/drawing.svg; the site copies it from there.
import { execSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const repo = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const dir = join(repo, 'docs', 'reviews');
const rounds = existsSync(dir)
  ? readdirSync(dir).map((f) => [f, Number(/^round-(\d+)\.md$/.exec(f)?.[1])]).filter(([, n]) => n).sort((a, b) => b[1] - a[1])
  : [];
const out = join(repo, 'docs', 'status', 'drawings.json');
if (!rounds.length) { console.log('drawings-status: no docs/reviews/round-N.md'); process.exit(0); }
// a hold set by hand (no sheet published until a new passing list) is kept unless --force
if (existsSync(out) && JSON.parse(readFileSync(out, 'utf8')).hold && !process.argv.includes('--force')) {
  console.log('drawings-status: docs/status/drawings.json is on hold; not overwritten (use --force)');
  process.exit(0);
}
const [file, round] = rounds[0];
const rel = `docs/reviews/${file}`;
const md = readFileSync(join(dir, file), 'utf8');

// verdict table rows: | sheet | part | c / M / m | visual | **PASS|FAIL** |
const sheets = [];
for (const line of md.split('\n')) {
  const m = /^\|\s*([a-z0-9_]+)\s*\|\s*([A-Z]{2,4}-\d+)\s*\|\s*(\d+)\s*\/\s*(\d+)\s*\/\s*(\d+)\s*\|\s*([^|]*)\|\s*\**(PASS|FAIL)\**\s*\|/.exec(line);
  if (m) sheets.push({ sheet: m[1], part_number: m[2], critical: +m[3], major: +m[4], minor: +m[5], visual: m[6].trim(), verdict: m[7].toLowerCase() });
}
if (!sheets.length) { console.error(`drawings-status: no verdict rows in ${rel}`); process.exit(1); }

const gate = (s) => s.verdict === 'pass' && s.critical === 0 && s.major === 0 && s.minor <= 2;
const passed = sheets.filter(gate).map((s) => {
  const svg = [`docs/samples/drawing_hero_${s.sheet}.svg`, `examples/hero/out/${s.sheet}/drawing.svg`].find((p) => existsSync(join(repo, p))) ?? null;
  if (!svg) console.warn(`drawings-status: ${s.sheet} passed but no SVG found`);
  return { sheet: s.sheet, part_number: s.part_number, svg };
});
let commit = null, date = null;
try { [commit, date] = execSync(`git log -1 --format=%h%x20%cs -- ${rel}`, { cwd: repo }).toString().trim().split(' '); } catch {}

const status = {
  source: rel, round, commit, date,
  rule: '0 critical, 0 major and at most 2 minor findings per sheet',
  checked: sheets.length,
  passed,
  sheets,
};
writeFileSync(out, JSON.stringify(status, null, 2) + '\n');
console.log(`drawings-status: round ${round}, ${passed.length} of ${sheets.length} sheets passed -> docs/status/drawings.json`);
