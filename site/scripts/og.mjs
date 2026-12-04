// Social cards: one small drawing sheet per page (border, zones, title block),
// rasterized to public/og/<page>.png with resvg. Skips quietly if resvg is missing.
import { mkdirSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const site = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const out = join(site, 'public', 'og');
let Resvg;
try {
  ({ Resvg } = await import('@resvg/resvg-js'));
} catch {
  console.log('og: @resvg/resvg-js not installed, skipping social cards');
  process.exit(0);
}
mkdirSync(out, { recursive: true });

const pages = {
  index: ['OpenTraveler', 'CAD & BOM in. Routings, 2D drawings, collision-checked 3D assemblies and travelers out.'],
  parts: ['Example parts', 'Eight synthetic parts with STEP models, metadata, routings and checked 2D drawings.'],
  drawings: ['Drawings', 'All 8 example sheets pass the drawing checker: 0 critical, 0 major, at most 2 minor.'],
  results: ['Testbench results', 'Releases, escaped errors and first-pass yield over 1,000 parts with known answers.'],
  demo: ['Live demo', 'Multi-project switcher, 3D StepPlayer, exact TriBVH collision view, travelers and releases.'],
};
const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;');
const W = 1200, H = 630, m = 28;

function card(title, sub, n) {
  const ticks = [];
  for (let i = 1; i < 8; i++) {
    const x = m + ((W - 2 * m) / 8) * i;
    ticks.push(`<path d="M${x} ${m / 2}V${m}M${x} ${H - m}V${H - m / 2}"/>`);
  }
  for (let i = 1; i < 6; i++) {
    const y = m + ((H - 2 * m) / 6) * i;
    ticks.push(`<path d="M${m / 2} ${y}H${m}M${W - m} ${y}H${W - m / 2}"/>`);
  }
  const words = sub.split(' ');
  const lines = [''];
  for (const w of words) {
    if ((lines.at(-1) + ' ' + w).length > 52) lines.push(w);
    else lines[lines.length - 1] = (lines.at(-1) + ' ' + w).trim();
  }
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
    ${lines.map((l, i) => `<text x="${m + 50}" y="${m + 180 + i * 42}" font-size="30" fill="#a7b3c2">${esc(l)}</text>`).join('')}
    <text x="${W - m - 505}" y="${H - m - 84}" font-size="15" fill="#a7b3c2">PROJECT</text>
    <text x="${W - m - 505}" y="${H - m - 66}" font-size="22">OpenTraveler</text>
    <text x="${W - m - 155}" y="${H - m - 84}" font-size="15" fill="#a7b3c2">SHEET</text>
    <text x="${W - m - 155}" y="${H - m - 66}" font-size="22">${n} OF 6</text>
    <text x="${W - m - 505}" y="${H - m - 24}" font-size="15" fill="#a7b3c2">REPO</text>
    <text x="${W - m - 505}" y="${H - m - 6}" font-size="20">github.com/jeranaias/opentraveler</text>
    <text x="${W - m - 155}" y="${H - m - 24}" font-size="15" fill="#a7b3c2">LICENSE</text>
    <text x="${W - m - 155}" y="${H - m - 6}" font-size="20">Apache-2.0</text>
  </g>
  <rect x="${m + 50}" y="${m + 130}" width="90" height="4" fill="#ff7a45"/>
</svg>`;
}

let n = 1;
for (const [key, [title, sub]] of Object.entries(pages)) {
  const png = new Resvg(card(title, sub, n++), { font: { loadSystemFonts: true }, fitTo: { mode: 'width', value: W } }).render().asPng();
  writeFileSync(join(out, `${key}.png`), png);
}
console.log(`og: wrote ${Object.keys(pages).length} cards`);
