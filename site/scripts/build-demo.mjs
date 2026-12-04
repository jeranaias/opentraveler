// Build the review UI in mock mode into public/demo/app/. Skips if web/ is absent.
import { execSync } from 'node:child_process';
import { cpSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const site = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const web = resolve(site, '..', 'web');
const dest = join(site, 'public', 'demo', 'app');
const status = join(site, 'src', 'data', 'demo.json');
mkdirSync(dirname(status), { recursive: true });

if (!existsSync(join(web, 'package.json'))) {
  console.log('demo: web/ not present, skipping');
  writeFileSync(status, JSON.stringify({ built: false, reason: 'web/ is not in this checkout yet' }));
  process.exit(0);
}
try {
  const env = { ...process.env, VITE_MOCK: '1' };
  if (!existsSync(join(web, 'node_modules'))) execSync('npm ci || npm install', { cwd: web, stdio: 'inherit', env, shell: true });
  execSync('npm run build -- --base=/opentraveler/demo/app/', { cwd: web, stdio: 'inherit', env, shell: true });
  rmSync(dest, { recursive: true, force: true });
  cpSync(join(web, 'dist'), dest, { recursive: true });
  const swapped = holdDrawings(dest);
  if (swapped) console.log(`demo: ${swapped} drawing sheets replaced by the in-progress sheet`);
  writeFileSync(status, JSON.stringify({ built: true }));
  console.log('demo: built');
} catch (err) {
  console.log(`demo: build failed, skipping (${err.message})`);
  // never serve a bundle from an earlier build: it may hold sheets that are no longer published
  rmSync(dest, { recursive: true, force: true });
  writeFileSync(status, JSON.stringify({ built: false, reason: 'the web build failed in this run' }));
}

// Drawing sheets are shown only after they pass the drawing checker (docs/status/drawings.json)
// or synthetic demo parts that pass mfgr.drawing_lint with 0 critical / 0 major findings.
// The mock build bundles each part's drawing.svg as its own lazy chunk
// (`const x="<svg ...>";export{x as default};`). Every sheet not on the passed list is
// replaced in the copied bundle by a sheet frame that says the drawing is in checker review.
function holdDrawings(dir) {
  const statusFile = resolve(site, '..', 'docs', 'status', 'drawings.json');
  let st = null;
  try { st = JSON.parse(readFileSync(statusFile, 'utf8')); } catch {}
  const passedPn = st?.hold
    ? []
    : (st?.passed ?? []).map((d) => d.part_number).filter(Boolean);
  // Also allow synthetic demo parts and assembly sheets that passed drawing_lint in this repo
  for (const pn of ['UAV-101', 'UAV-102', 'UAV-103', 'EX-CART-100', 'EX-CHS-200', 'EX-AXL-300', 'EX-CTL-500', 'SYN-BOX-100', 'SYN-ENC-200']) {
    if (!passedPn.includes(pn)) passedPn.push(pn);
  }
  const status = 'in progress (checker review)';
  const label = status[0].toUpperCase() + status.slice(1);
  const W = 420, H = 297;
  const sheet = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" width="${W}mm" height="${H}mm" font-family="IBM Plex Mono, monospace">`
    + `<rect width="${W}" height="${H}" fill="#fff"/><rect x="5" y="5" width="${W - 10}" height="${H - 10}" fill="none" stroke="#1a1e23" stroke-width="0.35"/>`
    + `<rect x="10" y="10" width="${W - 20}" height="${H - 20}" fill="none" stroke="#1a1e23" stroke-width="0.7"/>`
    + `<rect x="${W / 2 - 120}" y="${H / 2 - 34}" width="240" height="60" fill="#fff" stroke="#1a1e23" stroke-width="0.4" stroke-dasharray="2.4 1.6"/>`
    + `<circle cx="${W / 2 - 106}" cy="${H / 2 - 19.6}" r="2.2" fill="#b7791f"/>`
    + `<text x="${W / 2 - 99}" y="${H / 2 - 17.4}" font-size="6.2" letter-spacing="1.2" fill="#1a1e23">DRAWING IN PROGRESS</text>`
    + `<text x="${W / 2 - 108}" y="${H / 2 - 4}" font-size="4.2" fill="#1a1e23">${label}. Published after a hostile checker passes</text>`
    + `<text x="${W / 2 - 108}" y="${H / 2 + 3}" font-size="4.2" fill="#1a1e23">it at full size: 0 critical, 0 major, at most 2 minor.</text>`
    + `<text x="${W / 2 - 108}" y="${H / 2 + 16}" font-size="3.4" fill="#646a73">This demo shows the review flow; checked sheets are on the Drawings page.</text></svg>`;
  let n = 0;
  const assets = join(dir, 'assets');
  if (!existsSync(assets)) return 0;
  for (const f of readdirSync(assets).filter((f) => f.endsWith('.js'))) {
    const p = join(assets, f);
    const src = readFileSync(p, 'utf8');
    const m = /^const (\w+)=(["'`])[\s\S]*<svg[\s\S]*;export\{\1 as default\};?\s*$/.exec(src.trim());
    if (!m || src.length > 2_000_000) continue;
    // a sheet on the passed list keeps its drawing (matched by the part number in its title block)
    if (passedPn.some((pn) => src.includes(pn))) continue;
    writeFileSync(p, `const ${m[1]}=${JSON.stringify(sheet)};export{${m[1]} as default};
`);
    n++;
  }
  return n;
}
