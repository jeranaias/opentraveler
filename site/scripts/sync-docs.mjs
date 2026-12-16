// Site docs pages are generated from the repository's docs/*.md at build time, so
// there is one source and the site cannot drift from it. Nothing under
// site/src/content/docs/docs/<generated slug>.md is edited by hand (they are gitignored).
//
// Per page: the first "# " heading becomes the Starlight title, links to other
// generated pages become site links, every other relative link goes to the file on
// GitHub, and internal host names, user paths and key names are replaced with
// neutral placeholders.
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, posix, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  BASE_SLASH,
  FILE_TO_SLUG,
  HAND_AUTHORED_SLUGS,
  PAGES,
  REPO_ONLY_DOCS,
  REPO_URL,
  SLUG_TO_FILE,
} from './doc-pages.mjs';

const site = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repo = resolve(site, '..');
const docsDir = join(repo, 'docs');
const outDir = join(site, 'src', 'content', 'docs', 'docs');
const BASE = BASE_SLASH;
const GH = `${REPO_URL}/blob/main/`;

const slugOf = FILE_TO_SLUG;
const handAuthored = new Set(HAND_AUTHORED_SLUGS);
if (Object.keys(slugOf).length !== PAGES.length) {
  throw new Error('sync-docs: duplicate source file or slug in PAGES');
}
for (const [, slug] of PAGES) {
  if (handAuthored.has(slug)) {
    throw new Error(`sync-docs: generated slug '${slug}' collides with hand-authored doc`);
  }
}

// Verify docs/ tree matches doc-pages.mjs with exact case sensitivity even on case-insensitive FS.
const actualDocs = existsSync(docsDir)
  ? new Set(readdirSync(docsDir, { withFileTypes: true }).filter((e) => e.isFile() && e.name.endsWith('.md')).map((e) => e.name))
  : new Set();
const missingSources = PAGES.map(([f]) => `${f}.md`).filter((name) => !actualDocs.has(name));
if (missingSources.length > 0) {
  throw new Error(`sync-docs: missing or case-mismatched docs source file(s): ${missingSources.join(', ')}`);
}
const allowedRepoDocs = new Set([...Object.keys(slugOf), ...REPO_ONLY_DOCS]);
for (const docName of actualDocs) {
  if (!allowedRepoDocs.has(docName)) {
    console.warn(`sync-docs: unmapped docs/${docName} is neither in PAGES nor REPO_ONLY_DOCS`);
  }
}

// internal names never reach the site. Host names are matched by hash so this file
// does not print them either.
const HOST_HASHES = new Set(['ecc37685456a5e7f']);
const hostCache = new Map();
const isHost = (w) => {
  const key = w.toLowerCase();
  if (!hostCache.has(key)) {
    hostCache.set(key, HOST_HASHES.has(createHash('sha256').update(key).digest('hex').slice(0, 16)));
  }
  return hostCache.get(key);
};
const SCRUB = [
  [/ssh\s+(?:-\w+\s+\S+\s+)*-i\s+\S*id_ed25519\S*\s+\S+@\S+/g, 'ssh <user>@<test-host>'],
  [/\S*id_(?:ed25519|rsa|ecdsa)_[\w.-]+/g, '<ssh-key>'],
  [/[A-Z]:\\[Uu]sers\\[A-Za-z]+\\/g, '<work-dir>\\'],
  [/\/(?:mnt\/c\/)?[Uu]sers\/[A-Za-z]+\//g, '<work-dir>/'],
  // the test machine's run directories
  [/(?:~\/|%USERPROFILE%\\)?mfgr-run[s](?:-win)?/g, '<run-root>'],
  [/\b[\w-]+\.tail[\w-]*\.ts\.net\b/g, '<test-host>'],
  [/\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b/g, '<test-host>'],
  // a bare host name (not the GitHub owner in a URL or a github.io host)
  [/(?<![\w/.@-])([\w.-]+@)?([A-Za-z][\w-]{1,})(?![\w-]|\.github|\/)/g, (m, user, w) => (isHost(w) ? (user ? '<user>@<test-host>' : '<test-host>') : m)],
];
const scrub = (text, code) => {
  let t = text;
  const esc = (v) => (code ? v : v.replace(/</g, '&lt;').replace(/>/g, '&gt;'));
  for (const [re, to] of SCRUB) t = t.replace(re, typeof to === 'function' ? (...a) => esc(to(...a)) : esc(to));
  return t;
};

// Track inline backtick parity across wrapped lines inside a paragraph.
function scrubLineWithParity(line, inCode) {
  const parts = line.split('`');
  let curCode = inCode;
  const out = parts.map((seg, idx) => {
    const scrubbed = scrub(seg, curCode);
    if (idx < parts.length - 1) curCode = !curCode;
    return scrubbed;
  });
  return { text: out.join('`'), inCode: curCode };
}

const SITE_ASSET_PREFIXES = ['docs/media/', 'docs/images/', 'docs/assets/', 'docs/img/'];

const relink = (line, srcDir) =>
  line
    .replace(/(!?)\[([^\]]*)\]\(([^)\s]+)(\s+"[^"]*")?\)/g, (all, bang, text, href, ttl = '') => {
      if (/^(https?:|mailto:|#)/.test(href)) return all;
      const [rawPath, hash] = href.split('#');
      const target = posix.normalize(posix.join(srcDir, rawPath));
      const file = target.startsWith('docs/') ? target.slice(5) : null;
      if (file && slugOf[file] && !bang) {
        const targetSlug = slugOf[file];
        if (!SLUG_TO_FILE[targetSlug]) {
          throw new Error(`sync-docs: unknown target slug '${targetSlug}' for '${file}'`);
        }
        return `${bang}[${text}](${BASE}docs/${targetSlug}/${hash ? `#${hash}` : ''}${ttl})`;
      }
      if (bang && SITE_ASSET_PREFIXES.some((pfx) => target.startsWith(pfx))) {
        const name = posix.basename(target);
        return `![${text}](${BASE}media/${name}${ttl})`;
      }
      const url = `${GH}${target}${bang ? '?raw=true' : ''}${hash ? `#${hash}` : ''}`;
      return `${bang}[${text}](${url}${ttl})`;
    })
    .replace(/(<img\b[^>]*\bsrc=)(["'])(?:docs\/|\.\/)?(?:media|images|assets|img)\/([^"']+)\2/g, `$1$2${BASE}media/$3$2`);

const yaml = (s) => JSON.stringify(s);
mkdirSync(outDir, { recursive: true });
const staged = [];
const written = [];
try {
  for (const [file, slug] of PAGES) {
    const src = join(docsDir, `${file}.md`);
    const lines = readFileSync(src, 'utf8').replace(/\r\n/g, '\n').split('\n');
    const h1 = lines.findIndex((l) => /^# /.test(l));
    const title = h1 >= 0 ? lines[h1].slice(2).trim() : file;
    const body = h1 >= 0 ? lines.slice(h1 + 1) : lines;
    let fence = false;
    let inlineCode = false;
    const out = body.map((l) => {
      if (/^\s*(```|~~~)/.test(l)) {
        fence = !fence;
        inlineCode = false;
        return l;
      }
      if (fence) return scrub(l, true);
      if (l.trim() === '') {
        inlineCode = false;
        return l;
      }
      const res = scrubLineWithParity(l, inlineCode);
      inlineCode = res.inCode;
      return relink(res.text, 'docs');
    });
    const firstPara = out.join('\n').split(/\n\s*\n/).map((p) => p.trim()).find((p) => p && !/^[#|>`<!-]/.test(p)) ?? '';
    const description = firstPara.replace(/\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/[`*_]/g, '').replace(/\s+/g, ' ').slice(0, 200);
    const fm = ['---', `title: ${yaml(title)}`, `description: ${yaml(description)}`, `editUrl: ${yaml(`${GH}docs/${file}.md`)}`, '---', ''];
    const foot = ['', '---', '', `<small>Generated from [docs/${file}.md](${GH}docs/${file}.md) at build time.</small>`, ''];
    const tmpFile = join(outDir, `.${slug}.md.tmp-${process.pid}`);
    const finalFile = join(outDir, `${slug}.md`);
    writeFileSync(tmpFile, [...fm, ...out, ...foot].join('\n'));
    staged.push([tmpFile, finalFile, slug]);
  }
  const activeSlugs = new Set(PAGES.map(([, s]) => `${s}.md`));
  for (const entry of readdirSync(outDir, { withFileTypes: true })) {
    if (!entry.isFile() || !entry.name.endsWith('.md') || entry.name.startsWith('.')) continue;
    const baseSlug = entry.name.slice(0, -3);
    if (!handAuthored.has(baseSlug) && !activeSlugs.has(entry.name)) {
      rmSync(join(outDir, entry.name), { force: true });
    }
  }
  for (const [tmpFile, finalFile, slug] of staged) {
    renameSync(tmpFile, finalFile);
    written.push(slug);
  }
} catch (err) {
  for (const [tmpFile] of staged) rmSync(tmpFile, { force: true });
  throw err;
}
console.log(`sync-docs: ${written.length} pages from docs/*.md (${written.join(', ')})`);
