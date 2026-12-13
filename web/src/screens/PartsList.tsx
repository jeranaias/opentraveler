import { lazy, memo, Suspense, type MouseEvent, type ReactElement, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { BASE, MOCK, api, getUser, type DraftPage, type DraftsSummary, type ListSort, type ListStatus } from "../api";
import type { DraftSummary } from "../types";
import { StatusChip } from "../components/Chips";
import { Thumb } from "../components/Thumb";
import { ActiveProjectStrip, ProjectsDashboardGrid } from "../components/ProjectDashboard";
import { useCountUp } from "../components/theme";
import { fmtAgo, fmtMin, fmtTime } from "../format";
import { appendPage, gridMetrics, moveIndex, nextLimit, refreshHead, scrollToRow, visibleRows } from "../paging";
import { pokeQueue, useStoreVersion } from "../live";
import { projectOptionLabel, withProjectHash, type ProjectsOverview } from "../projects";
import { loadUpload, preloadReview, whenIdle } from "../routes";
import { FirstRun } from "./FirstRun";

const UploadDialog = lazy(() => loadUpload().then((m) => ({ default: m.UploadDialog })));

type Filter = Extract<ListStatus, "all" | "review" | "approved" | "released">;
type MakeBuyFilter = "" | "make" | "buy" | "consumable";
const FILTERS: { id: Filter; label: string; count: (s: DraftsSummary) => number }[] = [
  { id: "all", label: "All", count: (s) => s.total + s.pending },
  { id: "review", label: "To review", count: (s) => s.review + s.pending },
  { id: "approved", label: "Approved", count: (s) => s.approved },
  { id: "released", label: "Released", count: (s) => s.released },
];
const MAKE_BUY_FILTERS: { id: MakeBuyFilter; label: string }[] = [
  { id: "", label: "All types" },
  { id: "make", label: "Make" },
  { id: "buy", label: "Buy" },
  { id: "consumable", label: "Consumable" },
];
const FAMILY_FILTERS: { id: string; label: string }[] = [
  { id: "", label: "All families" },
  { id: "machined", label: "Machined" },
  { id: "routed_panel", label: "Routed panel" },
  { id: "printed", label: "Printed" },
  { id: "moulded_shell", label: "Moulded shell" },
  { id: "wound_tube", label: "Wound tube" },
  { id: "cored_control_surface", label: "Cored control surface" },
];
const FAMILY_BADGE: Record<string, string> = {
  routed_panel: "Routed", printed: "Printed", moulded_shell: "Moulded",
  wound_tube: "Wound", cored_control_surface: "Cored airfoil",
};
type Sort = Extract<ListSort, "updated" | "part" | "flags" | "project">;

const PAGE = 60;       // first page: one fast screenful and some
const MAX_PAGE = 240;  // a far scroll asks for more at once
const MIN_COL = 296, GAP = 16, BODY_H = 166, OVERSCAN = 2;

function Stat(props: { n: number; label: string; tone?: "warn" | "ok" | "accent" }) {
  const v = useCountUp(props.n, 650);
  return (
    <div className={`stat${props.tone ? ` ${props.tone}` : ""}`}>
      <span className="v num">{Math.round(v)}</span>
      <span className="l">{props.label}</span>
    </div>
  );
}

function cycle(r: DraftSummary): { v: string; l: string } | null {
  if (r.run_min == null || r.setup_min == null) return null;
  if (r.quantity) return { v: fmtMin(r.setup_min / r.quantity + r.run_min), l: `min/part at lot ${r.quantity}` };
  return { v: fmtMin(r.run_min), l: "min/part run" };
}

const PartCard = memo(function PartCard(props: { r: DraftSummary; idx: number; delay: number | null; activeProject: string }) {
  const { r, activeProject } = props;
  const href = withProjectHash(`#/drafts/${encodeURIComponent(r.id)}`, activeProject);
  const c = cycle(r);
  const open = r.status === "drafted" || r.status === "in_review";
  const work = r.decisions ?? r.flags;
  const drawChecking = !r.pending && (
    !!r.gate_pending
    || (r.drawing_checks_failed ?? 0) > 0
    || ((r.drawing_checks_critical ?? 0) + (r.drawing_checks_major ?? 0)) > 0
  );
  const drawCheckTitle = r.gate_pending
    ? "Drawing generated; acceptance checker is running"
    : `Drawing generated; acceptance checking open (${r.drawing_checks_critical ?? 0} critical, ${r.drawing_checks_major ?? 0} major)`;
  const famBadge = r.family ? FAMILY_BADGE[r.family] ?? null : null;
  return (
    <a className={`pcard s-${r.status}${r.pending ? " pending" : ""}${props.delay != null ? " enter" : ""}`} href={href}
      style={props.delay != null ? { animationDelay: `${props.delay}ms` } : undefined} data-card={r.id} data-idx={props.idx}>
      <div className="pc-media">
        {r.pending ? <div className="thumb sk" /> : <Thumb draftId={r.id} thumb={r.thumb} alt={r.part_number} />}
        <span className="pc-status">
          {r.pending
            ? (r.pending.state === "failed" ? <span className="chip err" title={r.pending.error ?? ""}>Drafting failed</span>
              : <span className="chip accent">{r.pending.stage ? `Drafting: ${r.pending.stage}…` : "Drafting…"}</span>)
            : <StatusChip s={r.status} />}
        </span>
        {open && work != null && !r.pending && (
          <span className={`pc-flags${work ? " has" : ""}`}
            title={r.decisions != null ? `Decisions left: open questions, flagged lines no question explains, draft confirmations${r.flags ? ` (${r.flags} flagged lines)` : ""}` : "Flagged lines"}>
            <span className="dot" />{work ? `${work} ${r.decisions != null ? (work === 1 ? "decision" : "decisions") : "flagged"}` : "Nothing to decide"}
          </span>
        )}
      </div>
      <div className="pc-body">
        <div className="pc-title">
          <span className="pn num">{r.part_number}</span>
          {r.revision && <span className="rev">rev {r.revision}</span>}
          {r.make_buy === "buy" && <span className="rev bought-chip" title="Bought item: receiving inspection and source-control drawing">Buy</span>}
          {r.make_buy === "consumable" && <span className="rev bought-chip" title="Consumable specification sheet">Consumable</span>}
          {r.make_buy !== "buy" && r.make_buy !== "consumable" && famBadge && <span className="rev" title={`Process family: ${r.family}`}>{famBadge}</span>}
          {drawChecking && <span className="chip warn pc-draw-chk" title={drawCheckTitle}>Drawing: checking</span>}
          <span className="spacer" />
          <span className="faint ago" title={fmtTime(r.updated_at)}>{fmtAgo(r.updated_at)}</span>
        </div>
        <div className="pc-desc">{r.description || <span className="faint">No description</span>}</div>
        <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0 }}>
          {!activeProject && r.project && <span className="proj-badge" title={`Project: ${r.project}`}>{r.project}</span>}
          {r.material && <span className="pc-mat" title={r.material}>{r.material}</span>}
        </div>
        {r.pending?.state === "failed" && r.pending.filename && r.pending.filename !== r.part_number && (
          <div className="pc-mat faint" title={r.pending.error ?? ""}>{r.pending.filename}</div>
        )}
        <div className="pc-stats">
          {c && <span className="cyc" title="Labor minutes per part: setup spread over the lot, plus run"><b className="num">{c.v}</b><i>{c.l}</i></span>}
          <span className="spacer" />
          {r.ops != null && <span title="Operations"><b className="num">{r.ops}</b> ops</span>}
          {r.chars != null && <span title="Inspection characteristics"><b className="num">{r.chars}</b> checks</span>}
        </div>
        {!!r.questions && open && <div className="pc-q">{r.questions} open question{r.questions > 1 ? "s" : ""}</div>}
      </div>
    </a>
  );
});

const SkeletonCard = memo(function SkeletonCard(props: { delay: number | null }) {
  return (
    <div className={`pcard skel${props.delay != null ? " enter" : ""}`} style={props.delay != null ? { animationDelay: `${props.delay}ms` } : undefined} aria-hidden="true">
      <div className="pc-media"><div className="thumb sk" /></div>
      <div className="pc-body">
        <div className="sk-line" style={SK_W[0]} />
        <div className="sk-line" style={SK_W[1]} />
        <div className="sk-line" style={SK_W[2]} />
        <div className="sk-line" style={SK_W[3]} />
      </div>
    </div>
  );
});
const SK_W = [{ width: "46%" }, { width: "88%" }, { width: "62%" }, { width: "100%", marginTop: 10 }];

interface Query { status: Filter; sort: Sort; project: string; q: string; make_buy: MakeBuyFilter; family: string; drawing_failed: boolean }
interface List { key: string; rows: DraftSummary[]; pending: DraftSummary[]; cursor: string | null; total: number; version: number }

const keyOf = (q: Query) => `${q.status}|${q.sort}|${q.project}|${q.make_buy}|${q.family}|${q.drawing_failed ? 1 : 0}|${q.q.trim().toLowerCase()}`;
const isAbort = (e: unknown) => (e as Error)?.name === "AbortError";

// what the list showed when the user opened a part: Back shows it at once, where it was
let saved: { query: Query; list: List; sum: DraftsSummary | null; scrollTop: number } | null = null;

const useIsomorphicLayoutEffect = typeof window !== "undefined" ? useLayoutEffect : useEffect;

async function downloadProjectTdp(e: MouseEvent<HTMLAnchorElement>, project: string) {
  if (MOCK) return;
  e.preventDefault();
  try {
    const u = getUser();
    const res = await fetch(`${BASE}/projects/${encodeURIComponent(project)}/package.zip`, {
      credentials: "same-origin",
      headers: u ? { "X-User": u } : {},
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = `${project}-package.zip`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 10000);
  } catch (err) {
    console.warn("TDP download failed:", err);
  }
}

/** The nearest scrolling ancestor (the app's .main), or the document. */
function scrollerOf(el: HTMLElement): HTMLElement {
  for (let n = el.parentElement; n; n = n.parentElement) {
    const o = getComputedStyle(n).overflowY;
    if (o === "auto" || o === "scroll") return n;
  }
  return document.scrollingElement as HTMLElement;
}

export function PartsList(props: {
  erpLabel?: string;
  toast: (m: string, err?: boolean) => void;
  project?: string;
  projectsOverview?: ProjectsOverview | null;
  onProjectChange?: (project: string) => void;
}) {
  const initialProject = props.project !== undefined ? props.project : (saved?.query.project ?? "");
  const validSaved = saved && saved.query.project === initialProject ? saved : null;
  const [list, setList] = useState<List | null>(validSaved?.list ?? null);
  const [sum, setSum] = useState<DraftsSummary | null>(validSaved?.sum ?? null);
  const [sumErr, setSumErr] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [upload, setUpload] = useState<{ file: File | null } | null>(null);
  const [filter, setFilter] = useState<Filter>(validSaved?.query.status ?? "all");
  const [sort, setSort] = useState<Sort>(validSaved?.query.sort ?? "updated");
  const [q, setQ] = useState(validSaved?.query.q ?? "");
  const [qDeb, setQDeb] = useState(validSaved?.query.q ?? "");
  const [localProject, setLocalProject] = useState(validSaved?.query.project ?? "");
  const project = props.project !== undefined ? props.project : localProject;
  const setProject = useCallback((next: string) => {
    if (props.onProjectChange) props.onProjectChange(next);
    else setLocalProject(next);
  }, [props.onProjectChange]);
  const [makeBuy, setMakeBuy] = useState<MakeBuyFilter>(validSaved?.query.make_buy ?? "");
  const [family, setFamily] = useState<string>(validSaved?.query.family ?? "");
  const [drawingFailed, setDrawingFailed] = useState<boolean>(validSaved?.query.drawing_failed ?? false);
  const [pageDrag, setPageDrag] = useState(false);
  const search = useRef<HTMLInputElement>(null);
  const grid = useRef<HTMLDivElement>(null);
  const version = useStoreVersion();

  useEffect(() => { const t = window.setTimeout(() => setQDeb(q), 200); return () => window.clearTimeout(t); }, [q]);
  const query = useMemo<Query>(() => ({
    status: filter, sort, project, q: qDeb, make_buy: makeBuy, family, drawing_failed: drawingFailed,
  }), [filter, sort, project, qDeb, makeBuy, family, drawingFailed]);
  const key = keyOf(query);

  // ---------- data: first page per query, further pages on scroll, head refresh on version ----------
  const listRef = useRef(list);
  listRef.current = list;
  const firstCtl = useRef<AbortController | null>(null);
  const moreCtl = useRef<AbortController | null>(null);

  const fetchPage = useCallback(async (qq: Query, cursor: string | null, limit: number, signal: AbortSignal): Promise<DraftPage> => {
    return (await api()).listPage({
      limit, cursor, sort: qq.sort, status: qq.status, project: qq.project || undefined, q: qq.q || undefined,
      make_buy: qq.make_buy || undefined, family: qq.family || undefined, drawing_failed: qq.drawing_failed || undefined, signal,
    });
  }, []);

  const loadFirst = useCallback(async (qq: Query, mode: "replace" | "refresh") => {
    firstCtl.current?.abort();
    if (mode === "replace") moreCtl.current?.abort();
    const ctl = new AbortController();
    firstCtl.current = ctl;
    const k = keyOf(qq);
    try {
      const p = await fetchPage(qq, null, PAGE, ctl.signal);
      if (ctl.signal.aborted) return;
      setList((cur) => {
        if (mode === "refresh" && cur && cur.key === k) {
          const rows = refreshHead(cur.rows, p.rows);
          // the loaded tail keeps its cursor; a short list takes the new one
          const cursor = cur.rows.length > p.rows.length ? cur.cursor : p.next_cursor;
          return { key: k, rows, pending: refreshHead([], p.pending), cursor, total: p.total, version: p.version };
        }
        return { key: k, rows: p.rows, pending: p.pending, cursor: p.next_cursor, total: p.total, version: p.version };
      });
      setErr(null);
    } catch (e) {
      if (!isAbort(e)) setErr(e instanceof Error ? e.message : String(e));
    }
  }, [fetchPage]);

  const sumSeq = useRef(0);
  const loadSummary = useCallback(async (proj: string) => {
    const seq = ++sumSeq.current;
    try {
      const next = await (await api()).summary(proj || undefined);
      if (seq === sumSeq.current) { setSum(next); setSumErr(null); }
    } catch (e) {
      if (seq === sumSeq.current) setSumErr(e instanceof Error ? e.message : String(e));
    }
  }, []);

  // a new query: the first page (a saved list for the same query shows at once and refreshes)
  const restored = useRef(validSaved && keyOf(validSaved.query) === key ? validSaved.scrollTop : null);
  useEffect(() => {
    const same = listRef.current?.key === key;
    void loadFirst(query, same ? "refresh" : "replace");
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { void loadSummary(project); }, [project, loadSummary]);

  // the store moved (an upload drafted, someone approved): refresh what is on screen
  const seenVersion = useRef<number | null>(null);
  useEffect(() => {
    if (version == null) return;
    const prev = seenVersion.current;
    seenVersion.current = version;
    if (prev == null || prev === version) return;
    if (listRef.current && listRef.current.version === version) return;
    void loadFirst(query, "refresh");
    void loadSummary(project);
  }, [version]); // eslint-disable-line react-hooks/exhaustive-deps

  const loadingMore = useRef(false);
  const loadMore = useCallback(async (wantRows: number) => {
    const cur = listRef.current;
    if (!cur || !cur.cursor || loadingMore.current || cur.key !== key) return;
    loadingMore.current = true;
    const ctl = new AbortController();
    moreCtl.current = ctl;
    try {
      const p = await fetchPage(query, cur.cursor, nextLimit(cur.rows.length, wantRows, PAGE, MAX_PAGE), ctl.signal);
      if (ctl.signal.aborted) return;
      setList((l) => (l && l.key === cur.key && l.cursor === cur.cursor
        ? { ...l, rows: appendPage(l.rows, p.rows), cursor: p.next_cursor, total: p.total } : l));
    } catch (e) {
      if (!isAbort(e)) setErr(String((e as Error).message ?? e));
    } finally { loadingMore.current = false; }
  }, [fetchPage, key, query]);

  useEffect(() => () => { firstCtl.current?.abort(); moreCtl.current?.abort(); }, []);
  // the part page's code, fetched while the user looks at the list
  useEffect(() => (list ? whenIdle(preloadReview) : undefined), [!!list]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---------- items: pending uploads first, loaded rows, placeholders up to the total, the drop card ----------
  const cur = list; // stale rows stay (dimmed) until the new query answers
  const stale = !!list && list.key !== key;
  const pending = cur?.pending ?? [];
  const rawRows = cur?.rows ?? [];
  const rows = useMemo(() => {
    if (!pending.length) return rawRows;
    const pendingIds = new Set(pending.map((x) => x.id));
    return rawRows.filter((r) => !pendingIds.has(r.id));
  }, [pending, rawRows]);
  const known = cur ? (cur.cursor ? Math.max(cur.total, rows.length) : rows.length) : 0;
  const loaded = pending.length + rows.length;
  const firstRun = !MOCK && !!sum && !sumErr && sum.total === 0 && sum.pending === 0 && !err && !!list && !rows.length && !pending.length;
  const empty = !!cur && !stale && !rows.length && !pending.length && (sum == null || sum.total > 0 || !!sumErr);
  const count = cur ? pending.length + known + (empty ? 0 : 1) : 8; // 8 skeletons before the first page

  // ---------- virtual grid ----------
  const [width, setWidth] = useState(0);
  const [range, setRange] = useState({ start: 0, end: 3 });
  const scroller = useRef<HTMLElement | null>(null);
  const lastScroll = useRef(saved?.scrollTop ?? 0);
  const m = useMemo(() => gridMetrics(width || 1200, MIN_COL, GAP, BODY_H), [width]);
  const totalRows = Math.ceil(count / m.cols);
  const mRef = useRef(m);
  mRef.current = m;
  const rowsRef = useRef(totalRows);
  rowsRef.current = totalRows;

  const gridOffset = () => {
    const g = grid.current, s = scroller.current;
    if (!g || !s) return 0;
    return g.getBoundingClientRect().top - s.getBoundingClientRect().top + s.scrollTop;
  };
  const measure = useCallback(() => {
    const s = scroller.current;
    if (!s) return;
    const r = visibleRows(s.scrollTop, s.clientHeight, gridOffset(), mRef.current.rowH, rowsRef.current, OVERSCAN);
    setRange((o) => (o.start === r.start && o.end === r.end ? o : r));
  }, []);

  useIsomorphicLayoutEffect(() => {
    const g = grid.current;
    if (!g) return;
    const s = scrollerOf(g);
    scroller.current = s;
    const ro = new ResizeObserver(() => { setWidth(g.clientWidth); measure(); });
    ro.observe(g);
    ro.observe(s);
    setWidth(g.clientWidth);
    const on = () => { lastScroll.current = s.scrollTop; measure(); };
    s.addEventListener("scroll", on, { passive: true });
    return () => { ro.disconnect(); s.removeEventListener("scroll", on); };
  }, [firstRun, measure]);
  useIsomorphicLayoutEffect(() => { measure(); }, [m, totalRows, measure]);

  // Back from a part: the scroll position it had
  useIsomorphicLayoutEffect(() => {
    if (restored.current != null && scroller.current && list && width > 0) {
      scroller.current.scrollTop = restored.current;
      restored.current = null;
      measure();
    }
  }, [list, width, measure]);
  // remember the list for Back (the scroll position as last scrolled: on unmount the
  // scroller already holds the next page)
  useEffect(() => () => {
    const l = listRef.current;
    if (l) saved = { query: { status: filter, sort, project, q: qDeb, make_buy: makeBuy, family, drawing_failed: drawingFailed }, list: l, sum, scrollTop: lastScroll.current };
  });

  // infinite scroll: ask for more rows before the window reaches the placeholders
  const startIdx = range.start * m.cols;
  const endIdx = Math.min(count, range.end * m.cols);
  useEffect(() => {
    if (!cur || stale || !cur.cursor) return;
    const want = endIdx + m.cols * 2 - pending.length;
    if (want > rows.length) void loadMore(want);
  }, [endIdx, rows.length, cur?.cursor, stale]); // eslint-disable-line react-hooks/exhaustive-deps

  // the first screen fades in once; nothing animates while scrolling
  const [entering, setEntering] = useState(!saved);
  useEffect(() => {
    if (!list || !entering) return;
    const t = window.setTimeout(() => setEntering(false), 900);
    return () => window.clearTimeout(t);
  }, [!!list]); // eslint-disable-line react-hooks/exhaustive-deps
  const delayOf = (i: number) => (entering && range.start === 0 && i < 12 ? i * 35 : null);

  // ---------- keyboard: / filter, u upload, arrows (or j/k) move between cards, Enter opens ----------
  const focusNext = useRef<number | null>(null);
  const focusCard = useCallback((i: number) => {
    const s = scroller.current, mm = mRef.current;
    if (!s) return;
    const row = Math.floor(i / mm.cols);
    const top = scrollToRow(row, s.scrollTop, s.clientHeight, gridOffset(), mm.rowH, GAP);
    if (top != null) s.scrollTop = top;
    const el = grid.current?.querySelector<HTMLElement>(`[data-idx="${i}"]`);
    if (el) el.focus({ preventScroll: true });
    else { focusNext.current = i; measure(); }
  }, [measure]);
  useIsomorphicLayoutEffect(() => {
    const i = focusNext.current;
    if (i == null) return;
    const el = grid.current?.querySelector<HTMLElement>(`[data-idx="${i}"]`);
    if (el) { focusNext.current = null; el.focus({ preventScroll: true }); }
  });

  useEffect(() => {
    if (!pageDrag) return;
    const reset = () => setPageDrag(false);
    window.addEventListener("dragend", reset);
    window.addEventListener("drop", reset);
    return () => { window.removeEventListener("dragend", reset); window.removeEventListener("drop", reset); };
  }, [pageDrag]);

  const loadedRef = useRef(loaded);
  loadedRef.current = loaded;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || upload) return;
      const t = e.target as HTMLElement | null;
      const typing = !!t && (t.isContentEditable || ["INPUT", "SELECT", "TEXTAREA"].includes(t.tagName));
      if (e.key === "/" && !typing) { e.preventDefault(); search.current?.focus(); return; }
      if (typing) return;
      if (t?.closest("button:not([data-idx]), a:not([data-idx])")) return;
      if (e.key === "u") { e.preventDefault(); setUpload({ file: null }); return; }
      const atRaw = (document.activeElement as HTMLElement | null)?.dataset?.idx;
      const curIdx = atRaw == null ? -1 : Number(atRaw);
      const n = moveIndex(curIdx, e.key, mRef.current.cols, loadedRef.current);
      if (n == null || n === curIdx) return;
      e.preventDefault();
      focusCard(n);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [upload, focusCard]);

  const refresh = () => { void loadFirst(query, "refresh"); void loadSummary(project); };
  const onUploaded = (id: string | null) => {
    setUpload(null);
    props.toast("Uploaded. Drafting started.");
    pokeQueue();
    if (id) location.hash = `#/drafts/${encodeURIComponent(id)}`;
    else refresh();
  };

  const items: ReactElement[] = [];
  for (let i = startIdx; i < endIdx; i++) {
    const d = delayOf(i - startIdx);
    if (!cur) { items.push(<SkeletonCard key={`sk${i}`} delay={d} />); continue; }
    if (i < pending.length) { items.push(<PartCard key={`p:${pending[i].id}`} r={pending[i]} idx={i} delay={d} activeProject={project} />); continue; }
    const j = i - pending.length;
    if (j < rows.length) { items.push(<PartCard key={`r:${rows[j].id}`} r={rows[j]} idx={i} delay={d} activeProject={project} />); continue; }
    if (i === count - 1 && !empty) {
      items.push(
        <button key="drop" className="pcard drop-card" onClick={() => setUpload({ file: null })}>
          <svg width="28" height="28" viewBox="0 0 28 28" aria-hidden="true"><path d="M14 19V8M9 12.5L14 7.5l5 5M6 22h16" stroke="currentColor" strokeWidth="1.6" fill="none" strokeLinecap="round" strokeLinejoin="round" /></svg>
          <span>Drop a STEP, mesh or 2D profile anywhere on this page, or click to upload</span>
          <span className="faint num">.step · .stl · .dxf · .svg</span>
        </button>,
      );
      continue;
    }
    items.push(<SkeletonCard key={`sk${i}`} delay={null} />);
  }

  const gridStyle = useMemo(() => ({ height: Math.max(0, totalRows * m.rowH - GAP) }), [totalRows, m.rowH]);
  const winStyle = useMemo(() => ({ transform: `translateY(${range.start * m.rowH}px)`, gridTemplateColumns: `repeat(${m.cols}, minmax(0, 1fr))`,
    gridAutoRows: `${m.cardH}px`, ["--card-h" as string]: `${m.cardH}px` }), [range.start, m]);

  return (
    <div className={`page parts${pageDrag ? " dragging" : ""}`}
      onDragOver={(e) => { if (!upload && e.dataTransfer.types.includes("Files")) { e.preventDefault(); if (!pageDrag) setPageDrag(true); } }}
      onDragLeave={(e) => { if (e.currentTarget === e.target && pageDrag) setPageDrag(false); }}
      onDrop={(e) => { e.preventDefault(); setPageDrag(false); const fl = e.dataTransfer.files[0]; if (fl) setUpload({ file: fl }); }}
    >
      <div className="page-head">
        <div className="ph-title">
          <h1>Parts</h1>
          <span className="muted">
            {project
              ? <>Showing parts in <b>{project}</b>: routing, inspection plan and drawing, each awaiting review before release.</>
              : "Drafts from STEP: routing, inspection plan and drawing, each awaiting review before release."}
          </span>
        </div>
        <div className="stats">
          <Stat n={sum?.total ?? 0} label="Drafts" />
          <Stat n={sum?.review ?? 0} label="To review" tone="accent" />
          <Stat n={sum?.decisions ?? 0} label={!sum || sum.exact ? "Decisions" : "Flagged lines"} tone="warn" />
          <Stat n={sum?.approved ?? 0} label="Approved" tone="ok" />
          <Stat n={sum?.released ?? 0} label="Released" tone="ok" />
        </div>
      </div>
      {props.projectsOverview && project && (() => {
        const dash = props.projectsOverview.projects.find((p) => p.name === project);
        return dash ? <ActiveProjectStrip dashboard={dash} onClear={() => setProject("")} /> : null;
      })()}
      {props.projectsOverview && !project && props.projectsOverview.projects.length > 0 && (
        <ProjectsDashboardGrid overview={props.projectsOverview} onSelect={setProject} />
      )}
      <div className="toolbar">
        <div className="seg" role="tablist" aria-label="Filter by status">
          {FILTERS.map((f) => (
            <button key={f.id} role="tab" aria-selected={filter === f.id} className={filter === f.id ? "on" : ""} onClick={() => setFilter(f.id)}>
              {f.label}
              {sum && <span className="n num">{f.count(sum)}</span>}
            </button>
          ))}
        </div>
        <div className="searchbox">
          <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><circle cx="7" cy="7" r="4.5" stroke="currentColor" strokeWidth="1.5" fill="none" /><path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>
          <input ref={search} placeholder={project ? `Search parts in ${project}…` : "Part number, description, material, project"} value={q} onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") { setQ(""); (e.target as HTMLInputElement).blur(); }
              if (e.key === "Enter") { setQDeb(q); if (loaded) focusCard(0); }
            }} />
          <kbd>/</kbd>
        </div>
        {((props.projectsOverview?.projects.length ?? 0) > 0 || (sum?.projects.length ?? 0) > 0) && (
          <select className="select" value={project} onChange={(e) => setProject(e.target.value)} aria-label="Filter by project">
            <option value="">All projects{props.projectsOverview ? ` (${props.projectsOverview.totals.parts.total})` : ""}</option>
            {props.projectsOverview && props.projectsOverview.projects.length > 0
              ? props.projectsOverview.projects.map((p) => <option key={p.name} value={p.name}>{projectOptionLabel(p, "parts")}</option>)
              : (sum?.projects ?? []).map((x) => <option key={x} value={x}>{x}</option>)}
          </select>
        )}
        <select className="select" value={sort} onChange={(e) => setSort(e.target.value as Sort)} aria-label="Sort">
          <option value="updated">Recently updated</option>
          <option value="part">Part number</option>
          <option value="project">Project (A–Z)</option>
          <option value="flags">Most to decide</option>
        </select>
        <div className="spacer" />
        {project && !MOCK && (
          <a className="btn" href={`${BASE}/projects/${encodeURIComponent(project)}/package.zip`}
            onClick={(e) => void downloadProjectTdp(e, project)}
            download title={`Download full TDP package ZIP for ${project}`}>
            Download TDP ZIP
          </a>
        )}
        <button className="btn ghost" onClick={refresh} title="Refresh">Refresh</button>
        <button className="btn primary" onClick={() => setUpload({ file: null })} title="Upload a STEP, mesh or DXF file (u)">
          <svg width="13" height="13" viewBox="0 0 14 14" aria-hidden="true"><path d="M7 11V3M3.5 6.5L7 3l3.5 3.5M2 12.5h10" stroke="currentColor" strokeWidth="1.6" fill="none" strokeLinecap="round" strokeLinejoin="round" /></svg>
          Upload item…
        </button>
      </div>
      <div className="toolbar parts-subfilters" aria-label="Additional part filters">
        <div className="seg small" role="group" aria-label="Filter by item type">
          {MAKE_BUY_FILTERS.map((mb) => (
            <button key={mb.id || "all"} type="button" className={makeBuy === mb.id ? "on" : ""} onClick={() => setMakeBuy(mb.id)}>{mb.label}</button>
          ))}
        </div>
        <select className="select" value={family} onChange={(e) => setFamily(e.target.value)} aria-label="Filter by process family">
          {FAMILY_FILTERS.map((pf) => <option key={pf.id || "all"} value={pf.id}>{pf.label}</option>)}
        </select>
        <button type="button" className={`btn small${drawingFailed ? " on" : ""}`} aria-pressed={drawingFailed}
          onClick={() => setDrawingFailed((v) => !v)} title="Show only parts whose generated drawing is still in acceptance checking">
          Drawing checking
        </button>
        {(makeBuy || family || drawingFailed || project || filter !== "all" || qDeb.trim()) && (
          <button type="button" className="btn small ghost" onClick={() => {
            setQ(""); setQDeb(""); setFilter("all"); setProject(""); setMakeBuy(""); setFamily(""); setDrawingFailed(false);
          }}>Clear filters</button>
        )}
      </div>
      {sumErr && <div className="warn-box" role="status">Could not load summary statistics: {sumErr}</div>}
      {err && <div className="err-box">Could not load drafts: {err}</div>}
      {/* first run: an empty store (not sample data) gets the setup checklist instead of an empty grid */}
      {firstRun ? <FirstRun erpLabel={props.erpLabel} onUpload={() => setUpload({ file: null })} /> : (
        <div className={`vgrid-wrap${stale ? " stale" : ""}`} ref={grid} style={gridStyle} onPointerOver={preloadReview} aria-busy={!cur || stale}>
          <div className="cards vgrid" style={winStyle}>{items}</div>
        </div>
      )}
      {empty && (
        <div className="empty">
          No drafts match{qDeb.trim() ? <> “{qDeb.trim()}”</> : ""}{filter !== "all" || project || makeBuy || family || drawingFailed ? " in this view" : ""}.{" "}
          <button className="btn small" onClick={() => { setQ(""); setQDeb(""); setFilter("all"); setProject(""); setMakeBuy(""); setFamily(""); setDrawingFailed(false); }}>Show all drafts</button>
        </div>
      )}
      {upload && (
        <Suspense fallback={null}>
          <UploadDialog initialFile={upload.file} defaultProject={project} onClose={() => setUpload(null)} onUploaded={onUploaded} />
        </Suspense>
      )}
    </div>
  );
}
