// Pure helpers behind the virtualized parts grid and the server-paged list (unit-tested in
// tests/paging.test.ts): column math, the visible row window, and merging cursor pages.

export interface GridMetrics { cols: number; colW: number; cardH: number; rowH: number }

/** Columns that fit `width` at a minimum card width `minCol` with `gap` between them (CSS
 * repeat(auto-fill, minmax(minCol, 1fr))). Card height = 16:10 media + a fixed body. */
export function gridMetrics(width: number, minCol: number, gap: number, bodyH: number): GridMetrics {
  const w = Math.max(0, Number.isFinite(width) ? width : 0);
  const g = Math.max(0, Number.isFinite(gap) ? gap : 0);
  const unit = Math.max(1, (Number.isFinite(minCol) ? minCol : 1) + g);
  const cols = Math.max(1, Math.min(256, Math.floor((w + g) / unit)));
  const colW = (w - g * (cols - 1)) / cols;
  // the media is 16:10 of the card's inner width (1px borders), plus its 1px bottom border
  const cardH = Math.round(Math.max(0, colW - 2) * 10 / 16 + 1 + 2 + bodyH);
  return { cols, colW, cardH, rowH: cardH + g };
}

/** The rows to render: those intersecting [top, top+height] of a grid that starts at `offset`
 * inside the scroller, plus `overscan` rows each side. `end` is exclusive. */
export function visibleRows(scrollTop: number, viewH: number, offset: number, rowH: number, rows: number, overscan: number): { start: number; end: number } {
  if (rows <= 0 || rowH <= 0) return { start: 0, end: 0 };
  const top = scrollTop - offset;
  const first = Math.floor(top / rowH);
  const last = Math.floor((top + viewH) / rowH);
  const start = Math.min(rows, Math.max(0, first - overscan));
  const end = Math.min(rows, Math.max(start, last + 1 + overscan));
  return { start, end };
}

/** The item `i` moved by `key` in a grid of `cols` columns and `n` items (clamped). */
export function moveIndex(i: number, key: string, cols: number, n: number): number | null {
  const c = Number.isFinite(cols) ? cols : 1;
  const d: Record<string, number> = { ArrowRight: 1, j: 1, ArrowLeft: -1, k: -1, ArrowDown: c, ArrowUp: -c };
  if (!Object.prototype.hasOwnProperty.call(d, key) || n <= 0) return null;
  if (i < 0) return 0;
  const next = i + d[key];
  return Number.isFinite(next) ? Math.min(n - 1, Math.max(0, next)) : null;
}

/** The scrollTop that brings row `row` fully into view (or null when it already is). */
export function scrollToRow(row: number, scrollTop: number, viewH: number, offset: number, rowH: number, gap: number): number | null {
  const top = offset + row * rowH, bottom = top + rowH - gap;
  if (top < scrollTop) return Math.max(0, top - gap);
  if (bottom > scrollTop + viewH) return bottom - viewH + gap;
  return null;
}

/** Append a next page to what is loaded: rows already loaded keep their place and take the
 * fresh copy (a row that moved since the last page shows once). */
export function appendPage<T extends { id: string }>(loaded: T[], page: T[]): T[] {
  if (!page.length) return loaded;
  const fresh = new Map(page.map((r) => [r.id, r]));
  const out = loaded.map((r) => fresh.get(r.id) ?? r);
  const have = new Set(loaded.map((r) => r.id));
  for (const r of page) if (!have.has(r.id)) { out.push(r); have.add(r.id); }
  return out;
}

/** A refetched first page replaces the head of the loaded list: the new first page, then the
 * loaded rows it does not contain, in their order (the tail's keyset cursor stays valid).
 * Rows that did not change keep their object identity, so memoized cards do not re-render. */
export function refreshHead<T extends { id: string }>(loaded: T[], first: T[], same: (a: T, b: T) => boolean = shallowSame): T[] {
  const old = new Map(loaded.map((r) => [r.id, r]));
  const inHead = new Set<string>();
  const head: T[] = [];
  for (const r of first) {
    if (inHead.has(r.id)) continue;
    inHead.add(r.id);
    const o = old.get(r.id);
    head.push(o && same(o, r) ? o : r);
  }
  return [...head, ...loaded.filter((r) => !inHead.has(r.id))];
}

function stableEqual(a: unknown, b: unknown, seen = new WeakSet<object>()): boolean {
  if (Object.is(a, b)) return true;
  if (!a || !b || typeof a !== "object" || typeof b !== "object") return false;
  if (seen.has(a)) return false;
  seen.add(a);
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    return a.every((x, i) => stableEqual(x, b[i], seen));
  }
  const ka = Object.keys(a), kb = Object.keys(b);
  if (ka.length !== kb.length) return false;
  for (const k of ka) {
    if (!Object.prototype.hasOwnProperty.call(b, k)) return false;
    if (!stableEqual((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k], seen)) return false;
  }
  return true;
}

/** Same field values (key-order-insensitive, cycle-safe). */
export function shallowSame<T extends object>(a: T, b: T): boolean {
  try {
    return stableEqual(a, b);
  } catch {
    return false;
  }
}

/** How many rows to ask for next: enough to reach the visible end plus a page of headroom. */
export function nextLimit(loaded: number, wantEnd: number, page: number, max: number): number {
  const m = Number.isFinite(max) && max >= 1 ? Math.floor(max) : 1;
  const p = Math.max(1, Number.isFinite(page) ? Math.floor(page) : 1);
  const l = Number.isFinite(loaded) && loaded >= 0 ? loaded : 0;
  const w = Number.isFinite(wantEnd) && wantEnd >= 0 ? wantEnd : 0;
  return Math.min(m, Math.max(p, w - l + p));
}

/** Run `fn` over `items` with at most `n` in flight; `onEach` gets each result as it lands. */
export async function pool<T, R>(items: T[], n: number, fn: (x: T) => Promise<R>, onEach?: (r: R, x: T) => void, signal?: { aborted: boolean }): Promise<R[]> {
  if (!items.length) return [];
  if (!Number.isFinite(n) || n < 1) throw new RangeError(`pool concurrency must be >= 1 (got ${n})`);
  const out: R[] = new Array(items.length);
  let next = 0;
  let failed = false;
  const worker = async () => {
    while (next < items.length && !signal?.aborted && !failed) {
      const i = next++;
      try {
        out[i] = await fn(items[i]);
        if (!signal?.aborted && !failed) onEach?.(out[i], items[i]);
      } catch (err) {
        failed = true;
        throw err;
      }
    }
  };
  await Promise.all(Array.from({ length: Math.min(Math.floor(n), items.length) }, worker));
  return out;
}
