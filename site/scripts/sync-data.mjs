// Collect the data the site renders. Every number on the site comes from files
// written by real runs; where a run has not happened yet, a placeholder file with
// the same shape is used and the page says so.
import { execSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const site = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repo = resolve(site, '..');
const pub = join(site, 'public');
const data = join(site, 'src', 'data');
mkdirSync(data, { recursive: true });

let sharp = null;
try { sharp = (await import('sharp')).default; } catch { console.log('sync: sharp not installed, using full-size PNGs'); }
const thumbs = [];
const readJson = (p) => JSON.parse(readFileSync(p, 'utf8'));
const copy = (from, to) => { mkdirSync(dirname(to), { recursive: true }); copyFileSync(from, to); };

// build info for the title block
let commit = process.env.GITHUB_SHA?.slice(0, 7) || 'dev';
try { commit = execSync('git rev-parse --short HEAD', { cwd: repo }).toString().trim(); } catch {}
writeFileSync(join(data, 'build.json'), JSON.stringify({ commit, date: new Date().toISOString().slice(0, 10) }, null, 2));

// drawing checker gate (site/scripts/drawings-status.mjs writes it from docs/reviews/round-N.md)
const drawingFile = join(repo, 'docs', 'status', 'drawings.json');
const drawingStatus = existsSync(drawingFile) ? readJson(drawingFile) : null;
// start clean, so a sheet published by an earlier build never lingers
rmSync(join(pub, 'drawings'), { recursive: true, force: true });

// hero parts: metadata, renders, and any pipeline outputs that exist
const heroDir = join(repo, 'examples', 'hero');
const parts = [];
if (existsSync(heroDir)) {
  for (const f of readdirSync(heroDir).filter((f) => f.endsWith('.meta.json')).sort()) {
    const id = f.replace('.meta.json', '');
    const meta = readJson(join(heroDir, f));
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
    item.geometry = existsSync(join(out, 'geometry.json')) ? readJson(join(out, 'geometry.json')) : null;
    if (existsSync(join(out, 'outline.json'))) { copy(join(out, 'outline.json'), join(pub, 'hero', `${id}.outline.json`)); item.outline = `hero/${id}.outline.json`; }
    else item.outline = null;
    // examples/hero/site_assets.py: routing + inspection drafted by mfgr.pipeline (demo shop, no history)
    const pj = join(out, 'pipeline.json');
    if (existsSync(pj)) {
      const r = readJson(pj);
      // setups: the chosen setup plan when routing priced alternatives, else one per machining op
      const machOps = r.operations.filter((o) => /^(VMC|HMC|LATHE|MILL|5AX)/i.test(o.work_center)).length;
      r.setups = r.setups ?? (machOps || null);
      // print requirements carried into the plan (Characteristic.requirement)
      r.characteristics_from_print = r.inspection.filter((c) => c.requirement).length;
      item.route = {
        ops: r.operations.length, ops_flagged: r.ops_flagged, setups: r.setups, setup_plan: r.setup_plan,
        setup_min: r.setup_min_total, run_min: r.run_min_total, machine_min: r.machine_min_total,
        chars: r.characteristics, chars_critical: r.characteristics_critical, chars_flagged: r.characteristics_flagged,
        chars_print: r.characteristics_from_print, questions: r.questions.length, quantity: r.quantity, shop: r.shop,
        history_rows: r.history_rows,
      };
      item.pipelineFull = r;
    } else item.route = null;
    // a drawing sheet is published only when docs/status/drawings.json lists it as passed
    // nothing is published while the status is on hold (a checker round failed the sheets)
    const pass = drawingStatus?.hold ? null : drawingStatus?.passed?.find((d) => d.sheet === id || d.part_number === meta.part_number);
    if (pass?.svg && existsSync(join(repo, pass.svg))) { copy(join(repo, pass.svg), join(pub, 'drawings', `${id}.svg`)); item.drawing = `drawings/${id}.svg`; }
    const chk = drawingStatus?.sheets?.find((d) => d.sheet === id || d.part_number === meta.part_number);
    item.drawingCheck = drawingStatus ? { round: pass?.round ?? drawingStatus.round, source: pass?.source ?? drawingStatus.source ?? null, date: drawingStatus.date ?? null, checked: !!chk, passed: !!item.drawing, status: chk?.status ?? null } : null;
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
writeFileSync(join(data, 'hero.json'), JSON.stringify(parts, null, 2));

// pipeline: test counts per module (site_assets.py) and the Carbon mock soak result, when recorded
const siteJson = join(heroDir, 'out', 'site.json');
const soakFile = join(repo, 'docs', 'status', 'soak.json');
// release suite against the self-hosted Carbon test instance (written on main by the DB release tests)
const carbonFile = join(repo, 'docs', 'status', 'carbon_db.json');
// HTTP backend against a mock validated request-by-request against Carbon's OpenAPI spec
const carbonHttpFile = join(repo, 'docs', 'status', 'carbon_http.json');
const pipeline = {
  placeholder: !existsSync(siteJson),
  tests: existsSync(siteJson) ? readJson(siteJson).tests : null,
  source_commit: existsSync(siteJson) ? readJson(siteJson).source_commit ?? null : null,
  date: existsSync(siteJson) ? readJson(siteJson).date ?? null : null,
  soak: existsSync(soakFile) ? readJson(soakFile) : null,
  carbon: existsSync(carbonFile) ? readJson(carbonFile) : null,
  // the HTTP suite writes passed + releases (no total key); total = releases attempted
  carbon_http: existsSync(carbonHttpFile) ? (({ total, releases, ...h }) => ({ ...h, releases, total: total ?? releases ?? null }))(readJson(carbonHttpFile)) : null,
  drawings: drawingStatus ? { hold: !!drawingStatus.hold, status: drawingStatus.status ?? null, round: drawingStatus.round, date: drawingStatus.date ?? null, source: drawingStatus.source ?? null, checklist: drawingStatus.checklist ?? 'docs/drawing-checklist.md', rule: drawingStatus.rule, checked: drawingStatus.checked, passed: drawingStatus.hold ? 0 : drawingStatus.passed.length } : null,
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
writeFileSync(join(data, 'pipeline.json'), JSON.stringify(pipeline, null, 2));

// testbench: docs/status/testbench.json on main is the source of truth. While it is absent
// (held until a rerun), every testbench number renders as "rerun in progress" and any
// published gallery index is ignored, so nothing stale is shown. The README badge
// (shields endpoint, public/status/testbench.json) is always written here.
const tbFile = join(repo, 'docs', 'status', 'testbench.json');
const tb = existsSync(tbFile) ? readJson(tbFile) : null;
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
mkdirSync(join(pub, 'status'), { recursive: true });
writeFileSync(join(pub, 'status', 'testbench.json'), JSON.stringify(badgeJson, null, 2));
const resultsIndex = join(pub, 'results', 'index.json');
let results = readJson(join(data, 'results.placeholder.json'));
if (tb) {
  if (existsSync(resultsIndex)) results = readJson(resultsIndex);
  results.wall = existsSync(resultsIndex);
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
  if (headline) results = { ...results, placeholder: false, run: tb.run && typeof tb.run === 'object' ? tb.run : { date: tb.date ?? null, commit: tb.commit ?? null, note: typeof tb.run === 'string' ? tb.run : null }, headline };
}
results.held = !tb;
writeFileSync(join(data, 'results.json'), JSON.stringify(results, null, 2));

// landing-page story: a real run writes public/results/story.json
const storyFile = join(pub, 'results', 'story.json');
let story = existsSync(storyFile) ? readJson(storyFile) : readJson(join(data, 'story.placeholder.json'));
// no published story: build it from the hero pipeline run of the story part (site_assets.py)
const run = !existsSync(storyFile) && fullRuns[story.part];
if (run) {
  const geo = parts.find((p) => p.id === story.part)?.geometry;
  const faces = (ids) => [...new Set((ids ?? []).flatMap((id) => geo?.features?.find((f) => f.id === id)?.face_ids ?? []))];
  story = {
    placeholder: false, part: story.part, source: 'examples/hero/site_assets.py (mfgr.pipeline)',
    source_commit: pipeline.source_commit, date: pipeline.date, shop: run.shop, history_rows: run.history_rows,
    quantity: run.quantity, setups: run.setups, setup_plan: run.setup_plan, questions: run.questions,
    features: [],
    operations: run.operations.map((o) => ({ seq: o.seq, work_center: o.work_center, description: o.description, setup_min: o.setup_min, run_min: o.run_min, machine_min: o.machine_min, ready: o.ready, reason: o.reason, face_ids: faces(o.feature_ids) })),
    totals: { setup_min: run.setup_min_total, run_min: run.run_min_total, machine_min: run.machine_min_total, ops_flagged: run.ops_flagged },
    inspection_from: 'pipeline',
    inspection: run.inspection.map((c) => ({ ...c, face_ids: faces(c.feature_ids) })),
    inspection_totals: { total: run.characteristics, critical: run.characteristics_critical, flagged: run.characteristics_flagged, from_print: run.characteristics_from_print, datums: run.datums },
    drawing: null, release: null,
  };
}
writeFileSync(join(data, 'story.json'), JSON.stringify(story, null, 2));

console.log(`sync: ${parts.length} hero parts (${parts.filter((p) => p.glb).length} GLB, ${parts.filter((p) => p.outline).length} outlines), tests ${pipeline.tests ? pipeline.tests.total : 'none'}, soak ${pipeline.soak ? 'real' : 'none'}, carbon ${pipeline.carbon ? `${pipeline.carbon.passed}/${pipeline.carbon.total}` : 'none'}, drawings ${pipeline.drawings ? `${pipeline.drawings.passed}/${pipeline.drawings.checked} passed (round ${pipeline.drawings.round})` : 'none'}, results ${results.held ? 'held (rerun in progress)' : results.placeholder ? 'placeholder' : 'real'}, badge "${badgeJson.message}", story ${story.placeholder ? 'placeholder' : 'real'}, commit ${commit}`);
