// Site docs pages are generated from the repository's docs/*.md at build time, so
// there is one source and the site cannot drift from it. Nothing under
// site/src/content/docs/docs/<generated slug>.md is edited by hand (they are gitignored).
//
// Per page: the first "# " heading becomes the Starlight title, links to other
// generated pages become site links, every other relative link goes to the file on
// GitHub, and internal host names, user paths and key names are replaced with
// neutral placeholders.
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, posix, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { PAGES } from './doc-pages.mjs';

const site = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repo = resolve(site, '..');
const outDir = join(site, 'src', 'content', 'docs', 'docs');
const BASE = '/opentraveler/';
const GH = 'https://github.com/jeranaias/opentraveler/blob/main/';

const slugOf = Object.fromEntries(PAGES.map(([f, s]) => [`${f}.md`, s]));

// internal names never reach the site. Host names are matched by hash so this file
// does not print them either.
const HOST_HASHES = new Set(['ecc37685456a5e7f']);
const isHost = (w) => HOST_HASHES.has(createHash('sha256').update(w.toLowerCase()).digest('hex').slice(0, 16));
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
  [/(?<![\w/.@-])(\w+@)?([A-Za-z][\w-]{3,})(?![\w-]|\.github|\/)/g, (m, user, w) => (isHost(w) ? (user ? '<user>@<test-host>' : '<test-host>') : m)],
];
const scrub = (text, code) => {
  let t = text;
  const esc = (v) => (code ? v : v.replace(/</g, '&lt;').replace(/>/g, '&gt;'));
  for (const [re, to] of SCRUB) t = t.replace(re, typeof to === 'function' ? (...a) => esc(to(...a)) : esc(to));
  return t;
};
// prose vs inline code: odd backtick segments are code
const scrubLine = (line) => line.split('`').map((seg, i) => scrub(seg, i % 2 === 1)).join('`');

const relink = (line, srcDir) =>
  line
    .replace(/(!?)\[([^\]]*)\]\(([^)\s]+)(\s+"[^"]*")?\)/g, (all, bang, text, href, ttl = '') => {
      if (/^(https?:|mailto:|#)/.test(href)) return all;
      const [path, hash] = href.split('#');
      const target = posix.normalize(posix.join(srcDir, path));
      const file = target.startsWith('docs/') ? target.slice(5) : null;
      if (file && slugOf[file] && !bang) return `${bang}[${text}](${BASE}docs/${slugOf[file]}/${hash ? `#${hash}` : ''}${ttl})`;
      if (bang && (target.startsWith('docs/media/') || target.startsWith('docs/images/'))) {
        const name = posix.basename(target);
        return `![${text}](${BASE}media/${name}${ttl})`;
      }
      const url = `${GH}${target}${bang ? '?raw=true' : ''}${hash ? `#${hash}` : ''}`;
      return `${bang}[${text}](${url}${ttl})`;
    })
    .replace(/(<img\b[^>]*\bsrc=")(?:media|images)\/([^"]+)(")/g, `$1${BASE}media/$2$3`);

const yaml = (s) => JSON.stringify(s);
mkdirSync(outDir, { recursive: true });
const written = [];
for (const [file, slug] of PAGES) {
  const src = join(repo, 'docs', `${file}.md`);
  if (!existsSync(src)) { console.log(`sync-docs: docs/${file}.md missing, page skipped`); continue; }
  const lines = readFileSync(src, 'utf8').replace(/\r\n/g, '\n').split('\n');
  const h1 = lines.findIndex((l) => /^# /.test(l));
  const title = h1 >= 0 ? lines[h1].slice(2).trim() : file;
  const body = h1 >= 0 ? lines.slice(h1 + 1) : lines;
  let fence = false;
  const out = body.map((l) => {
    if (/^\s*(```|~~~)/.test(l)) { fence = !fence; return l; }
    if (fence) return scrub(l, true);
    return relink(scrubLine(l), 'docs');
  });
  const firstPara = out.join('\n').split(/\n\s*\n/).map((p) => p.trim()).find((p) => p && !/^[#|>`<!-]/.test(p)) ?? '';
  const description = firstPara.replace(/\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/[`*_]/g, '').replace(/\s+/g, ' ').slice(0, 200);
  const fm = ['---', `title: ${yaml(title)}`, `description: ${yaml(description)}`, `editUrl: ${yaml(`${GH}docs/${file}.md`)}`, '---', ''];
  const foot = ['', '---', '', `<small>Generated from [docs/${file}.md](${GH}docs/${file}.md) at build time.</small>`, ''];
  writeFileSync(join(outDir, `${slug}.md`), [...fm, ...out, ...foot].join('\n'));
  written.push(slug);
}
console.log(`sync-docs: ${written.length} pages from docs/*.md (${written.join(', ')})`);
