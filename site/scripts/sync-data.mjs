// Collect the data the site renders. Every number on the site comes from files
// written by real runs; where a run has not happened yet, a placeholder file with
// the same shape is used and the page says so.
import { execFileSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { dirname, join, relative, resolve, isAbsolute } from 'node:path';
import { fileURLToPath } from 'node:url';

const site = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repo = resolve(site, '..');
const pub = join(site, 'public');
const data = join(site, 'src', 'data');
mkdirSync(data, { recursive: true });

let sharp = null;
try { sharp = (await import('sharp')).default; } catch { console.log('sync: sharp not installed, using full-size PNGs'); }
const thumbs = [];
const readJsonSafe = (p, fallback = null) => {
  if (!existsSync(p)) return fallback;
  try {
    return JSON.parse(readFileSync(p, 'utf8'));
  } catch (err) {
    console.warn(`sync: failed to parse ${p} (${err instanceof Error ? err.message : String(err)})`);
    return fallback;
  }
};
const writeJsonAtomic = (p, obj) => {
  mkdirSync(dirname(p), { recursive: true });
  const tmp = `${p}.tmp-${process.pid}`;
  writeFileSync(tmp, JSON.stringify(obj, null, 2));
  renameSync(tmp, p);
};
const copy = (from, to) => { mkdirSync(dirname(to), { recursive: true }); copyFileSync(from, to); };
const isInside = (parent, target) => {
  const rel = relative(parent, target);
  return rel !== '' && !rel.startsWith('..') && !isAbsolute(rel);
};
const allowedSvgRoots = [resolve(repo, 'docs', 'samples'), resolve(repo, 'examples', 'hero', 'out')];

// build info for the title block: prefer CI-supplied GITHUB_SHA before local git rev-parse
let commit = process.env.GITHUB_SHA?.trim().slice(0, 7) || '';
if (!commit) {
  try { commit = execFileSync('git', ['rev-parse', '--short', 'HEAD'], { cwd: repo }).toString().trim(); } catch {}
}
if (!commit) commit = 'dev';
const builtDate = new Date().toISOString().slice(0, 10);

// drawing checker gate (site/scripts/drawings-status.mjs writes it from docs/reviews/round-N.md)
const drawingFile = join(repo, 'docs', 'status', 'drawings.json');
const drawingStatus = readJsonSafe(drawingFile, null);
if (!drawingStatus) {
  console.warn('sync: docs/status/drawings.json missing or invalid; clearing published drawings');
}
// start clean, so a sheet published by an earlier build never lingers
rmSync(join(pub, 'drawings'), { recursive: true, force: true });

// hero parts: metadata, renders, and any pipeline outputs that exist
const heroDir = join(repo, 'examples', 'hero');
const parts = [];
const SETUP_WC_RE = /^(VMC|HMC|LATHE|MILL|TURN|5AX|3AX|SAW|DRILL|GRIND|EDP|WELD|LASER|BRAKE|BEND|PRESS)/i;
if (existsSync(heroDir)) {
  for (const f of readdirSync(heroDir).filter((f) => f.endsWith('.meta.json')).sort()) {
    const id = f.replace('.meta.json', '');
    const meta = readJsonSafe(join(heroDir, f), null);
    if (!meta) continue;
    const item = { id, ...meta, img: null, imgDark: null, glb: null, drawing: null };
    for (const [key, name] of [['img', `${id}.png`], ['imgDark', `${id}_dark.png`]]) {
      const src = join(heroDir, 'img', name);
      if (existsSync(src)) {
        copy(src, join(pub, 'hero', name));
        item[key] = `hero/${name}`;
        // WebP copies at 480 and 960 px wide for the gallery, marquee and viewport poster
        if (sharp) {
          const stem = name.replace('.png', '');
          item[`${key}Sm`] = `hero/w480/${stem}.webp`;
          item[`${key}Md`] = `hero/w960/${stem}.webp`;
          thumbs.push([src, stem]);
        }
      }
    }
    // pipeline outputs, when a real run has written them: out/<id>/model.glb, out/<id>/drawing.svg
    const out = join(heroDir, 'out', id);
    if (existsSync(join(out, 'model.glb'))) { copy(join(out, 'model.glb'), join(pub, 'hero', `${id}.glb`)); item.glb = `hero/${id}.glb`; }
    // examples/hero/site_assets.py: geometry summary and hidden-line outline from the real STEP
    item.geometry = readJsonSafe(join(out, 'geometry.json'), null);
    if (existsSync(join(out, 'outline.json'))) { copy(join(out, 'outline.json'), join(pub, 'hero', `${id}.outline.json`)); item.outline = `hero/${id}.outline.json`; }
    else item.outline = null;
    // examples/hero/site_assets.py: routing + inspection drafted by mfgr.pipeline (demo shop, no history)
    const pj = join(out, 'pipeline.json');
    const r = readJsonSafe(pj, null);
    if (r) {
      const ops = Array.isArray(r.operations) ? r.operations : [];
      const insp = Array.isArray(r.inspection) ? r.inspection : [];
      const qs = Array.isArray(r.questions) ? r.questions : [];
      const alts = Array.isArray(r.alternatives) ? r.alternatives : [];
      const chosenAlt = alts.find((a) => a?.chosen);
      // setups: the chosen setup plan when routing priced alternatives, else setup-bearing ops
      const machOps = ops.filter((o) => SETUP_WC_RE.test(String(o?.work_center ?? ''))).length;
      const setups = r.setups ?? chosenAlt?.setups ?? (machOps || null);
      // print requirements carried into the plan (Characteristic.requirement)
      const charsFromPrint = insp.filter((c) => c?.requirement).length;
      item.route = {
        ops: ops.length,
        ops_flagged: r.ops_flagged ?? 0,
        setups,
        setup_plan: r.setup_plan ?? chosenAlt?.label ?? null,
        setup_min: r.setup_min_total ?? null,
        run_min: r.run_min_total ?? null,
        machine_min: r.machine_min_total ?? null,
        chars: r.characteristics ?? insp.length,
        chars_critical: r.characteristics_critical ?? 0,
        chars_flagged: r.characteristics_flagged ?? 0,
        chars_print: charsFromPrint,
        questions: qs.length,
        quantity: r.quantity ?? null,
        shop: r.shop ?? null,
        history_rows: r.history_rows ?? 0,
      };
      item.pipelineFull = {
        ...r,
        operations: ops,
        inspection: insp,
        questions: qs,
        setups,
        setup_plan: item.route.setup_plan,
        characteristics_from_print: charsFromPrint,
        datums: r.datums ?? 0,
      };
    } else item.route = null;
    // a drawing sheet is published only when docs/status/drawings.json lists it as passed
    // nothing is published while the status is on hold (a checker round failed the sheets)
    const passedList = Array.isArray(drawingStatus?.passed) ? drawingStatus.passed : [];
    const sheetsList = Array.isArray(drawingStatus?.sheets) ? drawingStatus.sheets : [];
    const pass = drawingStatus?.hold ? null : passedList.find((d) => d?.sheet === id || d?.part_number === meta.part_number);
    if (pass?.svg) {
      const resolvedSvg = resolve(repo, String(pass.svg));
      if (allowedSvgRoots.some((rootDir) => isInside(rootDir, resolvedSvg)) && resolvedSvg.endsWith('.svg') && existsSync(resolvedSvg) && statSync(resolvedSvg).isFile()) {
        copy(resolvedSvg, join(pub, 'drawings', `${id}.svg`));
        item.drawing = `drawings/${id}.svg`;
      } else {
        console.warn(`sync: ignoring unsafe or missing drawing SVG path '${pass.svg}' for ${id}`);
      }
    }
    const chk = sheetsList.find((d) => d?.sheet === id || d?.part_number === meta.part_number);
    item.drawingCheck = drawingStatus ? { round: pass?.round ?? drawingStatus.round ?? null, source: pass?.source ?? drawingStatus.source ?? null, date: drawingStatus.date ?? null, checked: !!chk, passed: !!item.drawing, status: chk?.status ?? null } : null;
    parts.push(item);
  }
}
for (const [src, stem] of thumbs) {
  for (const w of [480, 960]) {
    mkdirSync(join(pub, 'hero', `w${w}`), { recursive: true });
    await sharp(src).resize({ width: w }).webp({ quality: 82, alphaQuality: 90 }).toFile(join(pub, 'hero', `w${w}`, `${stem}.webp`));
  }
}
const fullRuns = Object.fromEntries(parts.filter((p) => p.pipelineFull).map((p) => [p.id, p.pipelineFull]));
for (const p of parts) delete p.pipelineFull;
writeJsonAtomic(join(data, 'hero.json'), parts);

// pipeline: test counts per module (site_assets.py) and the Carbon mock soak result, when recorded
const siteJson = join(heroDir, 'out', 'site.json');
const siteData = readJsonSafe(siteJson, null);
const soakFile = join(repo, 'docs', 'status', 'soak.json');
// release suite against the self-hosted Carbon test instance (written on main by the DB release tests)
const carbonFile = join(repo, 'docs', 'status', 'carbon_db.json');
// HTTP backend against a mock validated request-by-request against Carbon's OpenAPI spec
const carbonHttpFile = join(repo, 'docs', 'status', 'carbon_http.json');
const carbonHttp = readJsonSafe(carbonHttpFile, null);
const pipeline = {
  placeholder: !siteData,
  tests: siteData?.tests ?? null,
  source_commit: siteData?.source_commit ?? null,
  date: siteData?.date ?? null,
  soak: readJsonSafe(soakFile, null),
  carbon: readJsonSafe(carbonFile, null),
  // the HTTP suite writes passed + releases (no total key); total = releases attempted
  carbon_http: carbonHttp ? (({ total, releases, ...h }) => ({ ...h, releases, total: total ?? releases ?? null }))(carbonHttp) : null,
  drawings: drawingStatus
    ? {
        hold: !!drawingStatus.hold,
        status: drawingStatus.status ?? null,
        round: drawingStatus.round ?? null,
        date: drawingStatus.date ?? null,
        source: drawingStatus.source ?? null,
        checklist: drawingStatus.checklist ?? 'docs/drawing-checklist.md',
        rule: drawingStatus.rule ?? null,
        checked: drawingStatus.checked ?? (Array.isArray(drawingStatus.sheets) ? drawingStatus.sheets.length : 0),
        passed: drawingStatus.hold ? 0 : (Array.isArray(drawingStatus.passed) ? drawingStatus.passed.length : 0),
      }
    : null,
};
// screenshots and animated GIFs from current UI captures (docs/images + docs/media) for the site
const media = join(repo, 'docs', 'media');
if (existsSync(media)) {
  for (const f of readdirSync(media).filter((f) => /\.(jpe?g|png|webp|gif)$/i.test(f))) {
    copy(join(media, f), join(pub, 'media', f));
    if (sharp && /\.(jpe?g|png)$/i.test(f)) {
      await sharp(join(media, f)).resize({ width: 1100, withoutEnlargement: true }).webp({ quality: 80 }).toFile(join(pub, 'media', f.replace(/\.\w+$/, '.webp')));
    }
  }
}
const images = join(repo, 'docs', 'images');
if (existsSync(images)) {
  for (const f of readdirSync(images).filter((f) => /\.(jpe?g|png|webp|gif)$/i.test(f))) {
    copy(join(images, f), join(pub, 'media', f));
  }
}
writeJsonAtomic(join(data, 'pipeline.json'), pipeline);

// testbench: docs/status/testbench.json on main is the source of truth. While it is absent
// (held until a rerun), every testbench number renders as "rerun in progress" and any
// published gallery index is ignored, so nothing stale is shown. The README badge
// (shields endpoint, public/status/testbench.json) is always written here.
const tbFile = join(repo, 'docs', 'status', 'testbench.json');
const tb = readJsonSafe(tbFile, null);
const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
let headline = null;
if (tb?.headline && num(tb.headline.total) !== null) headline = tb.headline;
else if (tb && num(tb.parts) !== null && num(tb.passed) !== null) {
  headline = { released: tb.passed, total: tb.parts, escaped_errors: num(tb.escaped_errors), first_pass_yield: num(tb.first_pass_yield), label: 'Passed' };
}
let badgeJson;
if (tb?.schemaVersion) badgeJson = tb;
else if (headline && headline.escaped_errors !== null) {
  const ok = headline.escaped_errors === 0 && headline.released === headline.total;
  badgeJson = { schemaVersion: 1, label: 'testbench', message: `${headline.released}/${headline.total} ${(headline.label ?? 'released').toLowerCase()}, ${headline.escaped_errors} escaped`, color: ok ? 'brightgreen' : headline.escaped_errors === 0 ? 'yellow' : 'red' };
} else badgeJson = { schemaVersion: 1, label: 'testbench', message: 'rerun in progress', color: 'lightgrey' };
writeJsonAtomic(join(pub, 'status', 'testbench.json'), badgeJson);

const defaultResultsPlaceholder = { placeholder: true, held: true, parts: [], run: null, headline: null };
let results = readJsonSafe(join(data, 'results.placeholder.json'), defaultResultsPlaceholder);
const resultsIndex = join(pub, 'results', 'index.json');
const resultsProv = readJsonSafe(join(pub, 'results', '.provenance.json'), null);
if (tb) {
  const idx = readJsonSafe(resultsIndex, null);
  let useIdx = false;
  if (idx) {
    const idxDate = idx.run?.date ?? idx.date ?? null;
    const tbDate = (typeof tb.run === 'object' ? tb.run?.date : null) ?? tb.date ?? null;
    const idxCommit = idx.run?.commit ?? idx.commit ?? null;
    const tbCommit = (typeof tb.run === 'object' ? tb.run?.commit : null) ?? tb.commit ?? null;
    const dateMismatch = idxDate && tbDate && idxDate !== tbDate;
    const commitMismatch = idxCommit && tbCommit && idxCommit.slice(0, 7) !== tbCommit.slice(0, 7);
    if (dateMismatch || commitMismatch) {
      console.warn(`sync: ignoring stale public/results/index.json (date=${idxDate}, commit=${idxCommit}) vs testbench.json (date=${tbDate}, commit=${tbCommit})`);
    } else {
      useIdx = true;
    }
  }
  if (useIdx) results = idx;
  results.wall = useIdx;
  results.detail = {
    escapes: Array.isArray(tb.escapes_by_category) ? tb.escapes_by_category : [],
    escaped_note: tb.escaped_errors_note ?? null,
    fpy_note: tb.first_pass_yield_note ?? null,
    fpy_expected: num(tb.first_pass_yield_expected),
    fpy_expected_note: tb.first_pass_yield_expected_note ?? null,
    flag_rate: num(tb.flag_rate),
    release: tb.release ?? null,
    release_note: tb.release_note ?? null,
    accuracy: tb.accuracy ?? null,
  };
  if (headline) {
    results = {
      ...results,
      placeholder: false,
      run: tb.run && typeof tb.run === 'object' ? tb.run : { date: tb.date ?? null, commit: tb.commit ?? null, note: typeof tb.run === 'string' ? tb.run : null },
      headline,
    };
  }
}
results.held = !tb;
writeJsonAtomic(join(data, 'results.json'), results);

// landing-page story: a real run writes public/results/story.json
const defaultStoryPlaceholder = { placeholder: true, part: 'robot_elbow_bracket', features: [], operations: [], drawing: null, inspection_from: 'meta', release: null };
const storyFile = join(pub, 'results', 'story.json');
let story = existsSync(storyFile)
  ? readJsonSafe(storyFile, defaultStoryPlaceholder)
  : readJsonSafe(join(data, 'story.placeholder.json'), defaultStoryPlaceholder);
// no published story: build it from the hero pipeline run of the story part (site_assets.py)
const run = !existsSync(storyFile) && fullRuns[story.part];
if (run) {
  const geo = parts.find((p) => p.id === story.part)?.geometry;
  const faces = (ids) => [...new Set((ids ?? []).flatMap((id) => geo?.features?.find((f) => f.id === id)?.face_ids ?? []))];
  story = {
    placeholder: false,
    part: story.part,
    source: 'examples/hero/site_assets.py (mfgr.pipeline)',
    source_commit: pipeline.source_commit,
    date: pipeline.date,
    shop: run.shop ?? null,
    history_rows: run.history_rows ?? 0,
    quantity: run.quantity ?? null,
    setups: run.setups ?? null,
    setup_plan: run.setup_plan ?? null,
    questions: run.questions ?? [],
    features: [],
    operations: (run.operations ?? []).map((o) => ({
      seq: o.seq, work_center: o.work_center, description: o.description,
      setup_min: o.setup_min, run_min: o.run_min, machine_min: o.machine_min,
      ready: o.ready, reason: o.reason ?? null, face_ids: faces(o.feature_ids),
    })),
    totals: {
      setup_min: run.setup_min_total ?? null,
      run_min: run.run_min_total ?? null,
      machine_min: run.machine_min_total ?? null,
      ops_flagged: run.ops_flagged ?? 0,
    },
    inspection_from: 'pipeline',
    inspection: (run.inspection ?? []).map((c) => ({ ...c, face_ids: faces(c.feature_ids) })),
    inspection_totals: {
      total: run.characteristics ?? 0,
      critical: run.characteristics_critical ?? 0,
      flagged: run.characteristics_flagged ?? 0,
      from_print: run.characteristics_from_print ?? 0,
      datums: run.datums ?? 0,
    },
    drawing: null,
    release: null,
  };
}
writeJsonAtomic(join(data, 'story.json'), story);

const dataDates = [pipeline.date, drawingStatus?.date, tb?.date, pipeline.carbon?.date].filter((d) => typeof d === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(d)).sort();
const dataDate = dataDates.at(-1) ?? builtDate;
writeJsonAtomic(join(data, 'build.json'), {
  commit,
  date: dataDate,
  built: builtDate,
  results_commit: resultsProv?.results_commit ?? null,
});

console.log(`sync: ${parts.length} hero parts (${parts.filter((p) => p.glb).length} GLB, ${parts.filter((p) => p.outline).length} outlines), tests ${pipeline.tests ? pipeline.tests.total : 'none'}, soak ${pipeline.soak ? 'real' : 'none'}, carbon ${pipeline.carbon ? `${pipeline.carbon.passed}/${pipeline.carbon.total}` : 'none'}, drawings ${pipeline.drawings ? `${pipeline.drawings.passed}/${pipeline.drawings.checked} passed (round ${pipeline.drawings.round})` : 'none'}, results ${results.held ? 'held (rerun in progress)' : results.placeholder ? 'placeholder' : 'real'}, badge "${badgeJson.message}", story ${story.placeholder ? 'placeholder' : 'real'}, commit ${commit}`);
