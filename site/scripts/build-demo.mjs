// Build the review UI in mock mode into public/demo/app/. Skips if web/ is absent.
import { execFileSync } from 'node:child_process';
import {
  cpSync,
  existsSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  renameSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { dirname, extname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { BASE_SLASH } from './doc-pages.mjs';

const site = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repo = resolve(site, '..');
const web = resolve(repo, 'web');
const dest = join(site, 'public', 'demo', 'app');
const status = join(site, 'src', 'data', 'demo.json');

function writeJsonAtomic(target, data) {
  mkdirSync(dirname(target), { recursive: true });
  const tmp = `${target}.tmp-${process.pid}`;
  writeFileSync(tmp, JSON.stringify(data));
  renameSync(tmp, target);
}

function readJsonSafe(p, fallback = null) {
  if (!existsSync(p)) return fallback;
  try {
    return JSON.parse(readFileSync(p, 'utf8'));
  } catch (err) {
    console.warn(`demo: failed to parse ${p} (${err instanceof Error ? err.message : String(err)})`);
    return fallback;
  }
}

function safeChildEnv() {
  const allow = [
    'PATH', 'Path', 'PATHEXT', 'COMSPEC', 'SystemRoot', 'TEMP', 'TMP',
    'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'LANG', 'LC_ALL',
    'TZ', 'CI', 'NODE_OPTIONS',
  ];
  const env = { NODE_ENV: 'production', VITE_MOCK: '1' };
  for (const k of allow) {
    if (process.env[k] !== undefined) env[k] = process.env[k];
  }
  return env;
}

function walkFiles(dir) {
  const out = [];
  if (!existsSync(dir)) return out;
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walkFiles(full));
    else if (entry.isFile()) out.push(full);
  }
  return out;
}

function decodeEntities(s) {
  return s
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .trim();
}

function extractTitleBlockPn(svgText) {
  const m = /<text\b[^>]*>\s*PART\s*(?:NUMBER|NO\.?)\s*<\/text>\s*<text\b[^>]*>\s*([^<\s][^<]*?)\s*<\/text>/i.exec(svgText);
  return m ? decodeEntities(m[1]) : null;
}

function isDrawingSheetSvg(svgText) {
  if (!svgText.includes('<svg') || svgText.includes('DRAWING IN PROGRESS')) return false;
  if (extractTitleBlockPn(svgText) !== null) return true;
  return /\b420\b/.test(svgText) && /\b297\b/.test(svgText) && /(?:ASME|TITLE|EXPLODED VIEW|PARTS LIST)/i.test(svgText);
}

// Scan JS string literals ("..." and '...') accurately without regex backtracking.
function* findJsStringLiterals(src) {
  let i = 0;
  const n = src.length;
  while (i < n) {
    const ch = src[i];
    if (ch === '"' || ch === "'") {
      const start = i;
      i++;
      let closed = false;
      while (i < n) {
        const c = src[i];
        if (c === '\\') {
          i += 2;
          continue;
        }
        if (c === ch) {
          i++;
          closed = true;
          break;
        }
        i++;
      }
      if (closed) yield { start, end: i, raw: src.slice(start, i) };
    } else {
      i++;
    }
  }
}

function decodeJsStringLiteral(raw) {
  const quote = raw[0];
  if (quote === '"') {
    try {
      return JSON.parse(raw);
    } catch {
      return null;
    }
  }
  // Single-quoted literal: decode common JS escapes safely without eval.
  const body = raw.slice(1, -1);
  return body.replace(/\\(u\{([0-9a-fA-F]+)\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|n|r|t|\\|'|")/g, (_, seq, uBrace, u4, x2) => {
    if (uBrace) return String.fromCodePoint(parseInt(uBrace, 16));
    if (u4) return String.fromCharCode(parseInt(u4, 16));
    if (x2) return String.fromCharCode(parseInt(x2, 16));
    if (seq === 'n') return '\n';
    if (seq === 'r') return '\r';
    if (seq === 't') return '\t';
    return seq;
  });
}

function collectPassedPartNumbers() {
  const passedPn = new Set();
  const governedHeroPn = new Set();

  // 1. Authoritative hero checker status (docs/status/drawings.json)
  const statusFile = resolve(repo, 'docs', 'status', 'drawings.json');
  const st = readJsonSafe(statusFile, null);
  if (st) {
    for (const s of Array.isArray(st.sheets) ? st.sheets : []) {
      if (s?.part_number) governedHeroPn.add(String(s.part_number));
    }
    if (!st.hold && Array.isArray(st.passed)) {
      for (const d of st.passed) {
        if (!d?.part_number) continue;
        if ((d.critical ?? 0) === 0 && (d.major ?? 0) === 0 && (d.minor ?? 0) <= 2) {
          passedPn.add(String(d.part_number));
        }
      }
    }
  }

  // 2. Synthetic hero/UAV drafts with embedded drawing_checker results (fail-closed if absent/failing)
  const mockHeroDir = join(web, 'src', 'mock', 'hero');
  if (existsSync(mockHeroDir)) {
    for (const entry of readdirSync(mockHeroDir, { withFileTypes: true })) {
      if (!entry.isDirectory()) continue;
      const draft = readJsonSafe(join(mockHeroDir, entry.name, 'draft.json'), null);
      const pn = draft?.part?.part_number;
      if (!pn || governedHeroPn.has(pn)) continue;
      const chk = draft?.drawing_checker;
      if (chk?.ok === true && chk.critical === 0 && chk.major === 0 && (chk.minor ?? 0) <= 2) {
        passedPn.add(String(pn));
      }
    }
  }

  // 3. Synthetic assembly sheets passing all ASM-* gates and approved/released
  const asmDir = join(web, 'src', 'mock', 'asm');
  for (const fname of ['samples.json', 'sample.json']) {
    const asmData = readJsonSafe(join(asmDir, fname), null);
    const list = Array.isArray(asmData?.assemblies) ? asmData.assemblies : asmData?.view ? [asmData] : [];
    for (const asm of list) {
      const view = asm?.view;
      const checks = Array.isArray(view?.checks) ? view.checks : [];
      const gatesPass = checks.length > 0 && checks.every((c) => c?.ok === true);
      const approved = view?.status === 'approved' || view?.status === 'released';
      if (!gatesPass || !approved) continue;
      if (view?.root) passedPn.add(String(view.root));
      const items = view?.mbom?.items;
      if (items && typeof items === 'object') {
        for (const [pn, item] of Object.entries(items)) {
          if (item && typeof item === 'object' && item.kind === 'assembly') passedPn.add(pn);
        }
      }
    }
  }

  return passedPn;
}

if (!existsSync(join(web, 'package.json'))) {
  console.log('demo: web/ not present, skipping');
  writeJsonAtomic(status, { built: false, reason: 'web/ is not in this checkout yet' });
  process.exit(0);
}

const npmCmd = process.platform === 'win32' ? 'npm.cmd' : 'npm';
const tmpDest = `${dest}.tmp-${process.pid}`;
const bakDest = `${dest}.bak-${process.pid}`;

try {
  const env = safeChildEnv();
  if (!existsSync(join(web, 'node_modules'))) {
    execFileSync(npmCmd, ['ci', '--no-audit', '--no-fund', '--ignore-scripts'], { cwd: web, stdio: 'inherit', env });
  }
  execFileSync(npmCmd, ['run', 'build', '--', `--base=${BASE_SLASH}demo/app/`], { cwd: web, stdio: 'inherit', env });

  rmSync(tmpDest, { recursive: true, force: true });
  mkdirSync(dirname(tmpDest), { recursive: true });
  cpSync(join(web, 'dist'), tmpDest, { recursive: true });

  const { recognized, swapped } = holdDrawings(tmpDest);
  if (swapped) console.log(`demo: ${swapped} of ${recognized} drawing sheets replaced by the in-progress sheet`);

  rmSync(bakDest, { recursive: true, force: true });
  if (existsSync(dest)) renameSync(dest, bakDest);
  renameSync(tmpDest, dest);
  rmSync(bakDest, { recursive: true, force: true });

  writeJsonAtomic(status, { built: true });
  console.log('demo: built');
} catch (err) {
  const msg = err instanceof Error ? (err.stack || err.message) : String(err);
  console.error(`demo: build failed (${msg})`);
  rmSync(tmpDest, { recursive: true, force: true });
  rmSync(dest, { recursive: true, force: true });
  if (existsSync(bakDest)) rmSync(bakDest, { recursive: true, force: true });
  writeJsonAtomic(status, { built: false, reason: 'the web build failed in this run' });
  process.exitCode = 1;
}

// Drawing sheets are shown only after they pass the drawing checker (docs/status/drawings.json)
// or derived lint/assembly-gate artifacts. Every other sheet in the mock bundle is replaced
// with an "in progress (checker review)" frame across all emitted JS and SVG assets.
function holdDrawings(dir) {
  const passedPn = collectPassedPartNumbers();
  const statusLabel = 'In progress (checker review)';
  const W = 420, H = 297;
  const sheet = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" width="${W}mm" height="${H}mm" font-family="IBM Plex Mono, monospace">`
    + `<rect width="${W}" height="${H}" fill="#fff"/><rect x="5" y="5" width="${W - 10}" height="${H - 10}" fill="none" stroke="#1a1e23" stroke-width="0.35"/>`
    + `<rect x="10" y="10" width="${W - 20}" height="${H - 20}" fill="none" stroke="#1a1e23" stroke-width="0.7"/>`
    + `<rect x="${W / 2 - 120}" y="${H / 2 - 34}" width="240" height="60" fill="#fff" stroke="#1a1e23" stroke-width="0.4" stroke-dasharray="2.4 1.6"/>`
    + `<circle cx="${W / 2 - 106}" cy="${H / 2 - 19.6}" r="2.2" fill="#b7791f"/>`
    + `<text x="${W / 2 - 99}" y="${H / 2 - 17.4}" font-size="6.2" letter-spacing="1.2" fill="#1a1e23">DRAWING IN PROGRESS</text>`
    + `<text x="${W / 2 - 108}" y="${H / 2 - 4}" font-size="4.2" fill="#1a1e23">${statusLabel}. Published after a hostile checker passes</text>`
    + `<text x="${W / 2 - 108}" y="${H / 2 + 3}" font-size="4.2" fill="#1a1e23">it at full size: 0 critical, 0 major, at most 2 minor.</text>`
    + `<text x="${W / 2 - 108}" y="${H / 2 + 16}" font-size="3.4" fill="#646a73">This demo shows the review flow; checked sheets are on the Drawings page.</text></svg>`;

  const files = walkFiles(dir);
  let recognized = 0;
  let swapped = 0;

  for (const p of files) {
    const ext = extname(p).toLowerCase();
    if (ext === '.svg') {
      const src = readFileSync(p, 'utf8');
      if (!isDrawingSheetSvg(src)) continue;
      recognized++;
      const pn = extractTitleBlockPn(src);
      if (pn && passedPn.has(pn)) continue;
      const tmpFile = `${p}.tmp-${process.pid}`;
      writeFileSync(tmpFile, sheet);
      renameSync(tmpFile, p);
      swapped++;
    } else if (ext === '.js' || ext === '.mjs') {
      const src = readFileSync(p, 'utf8');
      if (!src.includes('<svg')) continue;
      let out = '';
      let last = 0;
      let changed = false;
      for (const lit of findJsStringLiterals(src)) {
        if (!lit.raw.includes('<svg')) continue;
        const decoded = decodeJsStringLiteral(lit.raw);
        if (!decoded || !isDrawingSheetSvg(decoded)) continue;
        recognized++;
        const pn = extractTitleBlockPn(decoded);
        if (pn && passedPn.has(pn)) continue;
        out += src.slice(last, lit.start) + JSON.stringify(sheet);
        last = lit.end;
        changed = true;
        swapped++;
      }
      if (changed) {
        out += src.slice(last);
        const tmpFile = `${p}.tmp-${process.pid}`;
        writeFileSync(tmpFile, out);
        renameSync(tmpFile, p);
      }
    }
  }

  if (recognized === 0) {
    throw new Error('holdDrawings recognized 0 drawing sheets in web/dist; bundler output format may have drifted');
  }

  // Post-swap verification: ensure no unheld drawing sheet survives in any built asset.
  for (const p of walkFiles(dir)) {
    const ext = extname(p).toLowerCase();
    if (!['.svg', '.js', '.mjs', '.css', '.html'].includes(ext)) continue;
    const src = readFileSync(p, 'utf8');
    if (!src.includes('<svg')) continue;
    if (ext === '.js' || ext === '.mjs') {
      for (const lit of findJsStringLiterals(src)) {
        if (!lit.raw.includes('<svg')) continue;
        const decoded = decodeJsStringLiteral(lit.raw);
        if (decoded && isDrawingSheetSvg(decoded)) {
          const pn = extractTitleBlockPn(decoded);
          if (!pn || !passedPn.has(pn)) {
            throw new Error(`unheld drawing sheet (${pn ?? 'unknown'}) survived in ${p}`);
          }
        }
      }
    } else if (isDrawingSheetSvg(src)) {
      const pn = extractTitleBlockPn(src);
      if (!pn || !passedPn.has(pn)) {
        throw new Error(`unheld drawing sheet (${pn ?? 'unknown'}) survived in ${p}`);
      }
    }
  }

  return { recognized, swapped };
}
