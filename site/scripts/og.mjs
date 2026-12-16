// Social cards: one small drawing sheet per page (border, zones, title block),
// rasterized to public/og/<page>.png with resvg. Skips quietly if resvg is missing.
import { existsSync, mkdirSync, readdirSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const site = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const out = join(site, 'public', 'og');
const outTmp = join(site, 'public', `.og.tmp-${process.pid}`);
const outBak = join(site, 'public', `.og.bak-${process.pid}`);

function writeJsonAtomic(target, data) {
  mkdirSync(dirname(target), { recursive: true });
  const tmp = `${target}.tmp-${process.pid}`;
  writeFileSync(tmp, JSON.stringify(data, null, 2) + '\n');
  renameSync(tmp, target);
}

let Resvg;
try {
  ({ Resvg } = await import('@resvg/resvg-js'));
} catch (err) {
  const code = err?.code;
  if (code === 'ERR_MODULE_NOT_FOUND' || code === 'MODULE_NOT_FOUND') {
    console.log('og: @resvg/resvg-js not installed, skipping social cards');
    mkdirSync(out, { recursive: true });
    writeJsonAtomic(join(out, 'manifest.json'), { skipped: true, reason: 'resvg-not-installed', pages: [] });
    process.exit(0);
  }
  console.error(`og: failed to load @resvg/resvg-js (${err instanceof Error ? err.message : String(err)})`);
  process.exit(1);
}

const pages = {
  index: ['OpenTraveler', 'CAD & BOM in. Routings, 2D drawings, collision-checked 3D assemblies and travelers out.'],
  parts: ['Example parts', 'Eight synthetic parts with STEP models, metadata, routings and checked 2D drawings.'],
  drawings: ['Drawings', 'All 8 example sheets pass the drawing checker: 0 critical, 0 major, at most 2 minor.'],
  results: ['Testbench results', 'Releases, escaped errors and first-pass yield over 1,000 parts with known answers.'],
  demo: ['Live demo', 'Multi-project switcher, 3D StepPlayer, exact TriBVH collision view, travelers and releases.'],
};
const esc = (s) =>
  String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
const W = 1200, H = 630, m = 28;
const MAX_LINE_CHARS = 52;
const LINE_H = 42;
const MAX_LINES = Math.floor((H - m - 120 - (m + 180)) / LINE_H);

function wrapSubtitle(sub) {
  const tokens = String(sub).split(/\s+/).filter(Boolean);
  const words = [];
  for (const w of tokens) {
    if (w.length <= MAX_LINE_CHARS) {
      words.push(w);
    } else {
      for (let i = 0; i < w.length; i += MAX_LINE_CHARS) words.push(w.slice(i, i + MAX_LINE_CHARS));
    }
  }
  const lines = [''];
  for (const w of words) {
    const cur = lines.at(-1);
    if (!cur) {
      lines[lines.length - 1] = w;
    } else if ((cur + ' ' + w).length <= MAX_LINE_CHARS) {
      lines[lines.length - 1] = cur + ' ' + w;
    } else if (lines.length < MAX_LINES) {
      lines.push(w);
    } else {
      const trimmed = cur.slice(0, Math.max(0, MAX_LINE_CHARS - 3)).trimEnd();
      lines[lines.length - 1] = `${trimmed}...`;
      break;
    }
  }
  if (lines.length > 0 && m + 180 + (lines.length - 1) * LINE_H >= H - m - 120) {
    throw new Error('og: wrapped subtitle overflows title block');
  }
  return lines;
}

function discoverFontFiles() {
  const dirs = [join(site, 'fonts'), join(site, 'src', 'assets', 'fonts')];
  const files = [];
  for (const d of dirs) {
    if (!existsSync(d)) continue;
    for (const entry of readdirSync(d, { withFileTypes: true })) {
      if (entry.isFile() && /\.(ttf|otf)$/i.test(entry.name)) files.push(join(d, entry.name));
    }
  }
  return files.sort();
}

function card(title, sub, n, total) {
  const ticks = [];
  for (let i = 1; i < 8; i++) {
    const x = m + ((W - 2 * m) / 8) * i;
    ticks.push(`<path d="M${x} ${m / 2}V${m}M${x} ${H - m}V${H - m / 2}"/>`);
  }
  for (let i = 1; i < 6; i++) {
    const y = m + ((H - 2 * m) / 6) * i;
    ticks.push(`<path d="M${m / 2} ${y}H${m}M${W - m} ${y}H${W - m / 2}"/>`);
  }
  const lines = wrapSubtitle(sub);
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">
  <rect width="${W}" height="${H}" fill="#0d2340"/>
  <g fill="none" stroke="#e6eefb">
    <rect x="${m / 2}" y="${m / 2}" width="${W - m}" height="${H - m}" stroke-width="1.5"/>
    <rect x="${m}" y="${m}" width="${W - 2 * m}" height="${H - 2 * m}" stroke-width="3"/>
    <g stroke-width="1.5">${ticks.join('')}</g>
    <rect x="${W - m - 520}" y="${H - m - 120}" width="520" height="120" stroke-width="2"/>
    <path d="M${W - m - 520} ${H - m - 60}H${W - m}M${W - m - 170} ${H - m - 120}V${H - m}" stroke-width="1.5"/>
  </g>
  <g fill="#e6eefb" font-family="IBM Plex Mono, DejaVu Sans Mono, monospace">
    <text x="${m + 50}" y="${m + 110}" font-size="64" font-family="IBM Plex Sans, DejaVu Sans, sans-serif">${esc(title)}</text>
    ${lines.map((l, i) => `<text x="${m + 50}" y="${m + 180 + i * LINE_H}" font-size="30" fill="#a7b3c2">${esc(l)}</text>`).join('')}
    <text x="${W - m - 505}" y="${H - m - 84}" font-size="15" fill="#a7b3c2">PROJECT</text>
    <text x="${W - m - 505}" y="${H - m - 66}" font-size="22">OpenTraveler</text>
    <text x="${W - m - 155}" y="${H - m - 84}" font-size="15" fill="#a7b3c2">SHEET</text>
    <text x="${W - m - 155}" y="${H - m - 66}" font-size="22">${n} OF ${total}</text>
    <text x="${W - m - 505}" y="${H - m - 24}" font-size="15" fill="#a7b3c2">REPO</text>
    <text x="${W - m - 505}" y="${H - m - 6}" font-size="20">github.com/jeranaias/opentraveler</text>
    <text x="${W - m - 155}" y="${H - m - 24}" font-size="15" fill="#a7b3c2">LICENSE</text>
    <text x="${W - m - 155}" y="${H - m - 6}" font-size="20">Apache-2.0</text>
  </g>
  <rect x="${m + 50}" y="${m + 130}" width="90" height="4" fill="#ff7a45"/>
</svg>`;
}

const fontFiles = discoverFontFiles();
const fontOpts = fontFiles.length > 0
  ? { fontFiles, loadSystemFonts: false }
  : { loadSystemFonts: true };

const entries = Object.entries(pages);
const total = entries.length;
const failed = [];
rmSync(outTmp, { recursive: true, force: true });
mkdirSync(outTmp, { recursive: true });

let n = 1;
for (const [key, [title, sub]] of entries) {
  try {
    const svg = card(title, sub, n++, total);
    const png = new Resvg(svg, { font: fontOpts, fitTo: { mode: 'width', value: W } }).render().asPng();
    writeFileSync(join(outTmp, `${key}.png`), png);
  } catch (err) {
    failed.push(`${key}: ${err instanceof Error ? err.message : String(err)}`);
  }
}

if (failed.length > 0) {
  rmSync(outTmp, { recursive: true, force: true });
  console.error(`og: failed to render cards: ${failed.join('; ')}`);
  process.exit(1);
}

writeFileSync(
  join(outTmp, 'manifest.json'),
  JSON.stringify({ skipped: false, pages: Object.keys(pages), bundled_fonts: fontFiles.length }, null, 2) + '\n',
);
rmSync(outBak, { recursive: true, force: true });
if (existsSync(out)) renameSync(out, outBak);
renameSync(outTmp, out);
rmSync(outBak, { recursive: true, force: true });
console.log(`og: wrote ${total} cards`);
